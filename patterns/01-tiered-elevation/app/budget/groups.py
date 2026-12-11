"""Tier membership management via ACCOUNT SCIM.

Tier groups are Unity Catalog account groups, so their membership can only be
managed through the account SCIM API (workspace SCIM refuses: "group can only be
managed in account"). This uses an account-scoped client authenticated as a
dedicated account SP with the group-manager role on the tier groups only.

Least privilege: the kit only ever changes the tier groups named in config; the
allowed-set guard refuses writes to any group outside it.

Principals are matched by account ID, never by display name: a caller is a user
(Databricks Apps sends their email, matched to userName) or a service principal
(Apps sends its application ID). Group member lists are cached for a short time so
the UI's auto-refresh doesn't turn into one account API call per member. Group and principal
IDs are cached for a few minutes, so a group that is deleted and recreated under the same name
is picked up again without a restart.

Membership checks look at direct members only: a member of a nested group (for example an
IdP-synced group inside the stewards group) is not recognised. That fails closed.
"""
from __future__ import annotations

import time

MEMBERS_TTL_SECONDS = 30
ID_TTL_SECONDS = 300


class GroupManager:
    def __init__(self, tier_group_names: list[str], client=None, members_ttl: float = MEMBERS_TTL_SECONDS,
                 id_ttl: float = ID_TTL_SECONDS):
        # `client` is an AccountClient; built lazily so importing / app startup does
        # not require account credentials until a membership op actually runs.
        self._client = client
        self._allowed = {g for g in tier_group_names if g}   # guard: never write to groups outside the tier set
        self._group_ids: dict[str, tuple[float, str]] = {}     # displayName -> (fetched_at, group id)
        self._principal_ids: dict[str, tuple[float, str]] = {} # email / application id -> (fetched_at, account id)
        self._ttl = members_ttl
        self._id_ttl = id_ttl
        self._members: dict[str, tuple[float, set[str]]] = {}  # group id -> (fetched_at, member ids)

    @property
    def _a(self):
        if self._client is None:
            from app.core.account import account_client
            self._client = account_client()
        return self._client

    # --- lookups -----------------------------------------------------------
    def _fresh(self, cache: dict, key: str) -> str | None:
        hit = cache.get(key)
        return hit[1] if hit and time.monotonic() - hit[0] < self._id_ttl else None

    def _find_group_id(self, name: str) -> str | None:
        gid = self._fresh(self._group_ids, name)
        if gid is None:
            matches = list(self._a.groups.list(filter=f'displayName eq "{_scim(name)}"'))
            if not matches:
                self._group_ids.pop(name, None)
                return None
            gid = matches[0].id
            self._group_ids[name] = (time.monotonic(), gid)
        return gid

    def _group_id(self, name: str) -> str:
        """Group ID for a membership write; refuses groups outside the tier set."""
        if name not in self._allowed:
            raise ValueError(f"refusing to manage group outside tier set: {name}")
        gid = self._find_group_id(name)
        if gid is None:
            raise LookupError(f"tier group not found (operator must create it): {name}")
        return gid

    def _find_principal_id(self, principal: str) -> str | None:
        """Account ID of a user (by userName) or a service principal (by application ID)."""
        pid = self._fresh(self._principal_ids, principal)
        if pid is None:
            users = list(self._a.users.list(filter=f'userName eq "{_scim(principal)}"'))
            if users:
                pid = users[0].id
            else:
                sps = list(self._a.service_principals.list(filter=f'applicationId eq "{_scim(principal)}"'))
                if not sps:
                    self._principal_ids.pop(principal, None)
                    return None
                pid = sps[0].id
            self._principal_ids[principal] = (time.monotonic(), pid)
        return pid

    def _principal_id(self, principal: str) -> str:
        pid = self._find_principal_id(principal)
        if pid is None:
            raise LookupError(f"principal not found: {principal}")
        return pid

    def _member_ids(self, gid: str) -> set[str]:
        cached = self._members.get(gid)
        if cached and time.monotonic() - cached[0] < self._ttl:
            return cached[1]
        g = self._a.groups.get(gid)
        ids = {m.value for m in (g.members or []) if m.value}
        self._members[gid] = (time.monotonic(), ids)
        return ids

    # --- reads -------------------------------------------------------------
    def is_member(self, group_name: str, principal: str) -> bool:
        """Read-only: is `principal` (email or SP application ID) a direct member of `group_name`?

        Used for the steward check and to derive the caller's tier, so it is not limited to the
        tier set. Unknown groups or principals are not members.
        """
        if not group_name:
            return False
        gid = self._find_group_id(group_name)
        pid = self._find_principal_id(principal)
        return bool(gid and pid and pid in self._member_ids(gid))

    def members(self, name: str) -> set[str]:
        """Member principals of a tier group as they appear in usage.requester.

        Users resolve to userName (email) and service principals to their application ID.
        Empty name (the default tier has no override group) -> no members.
        """
        if not name:
            return set()
        gid = self._group_id(name)
        g = self._a.groups.get(gid)
        out: set[str] = set()
        for m in (g.members or []):
            if not m.value:
                continue
            ref = (m.ref or "").lower()
            try:
                if ref.startswith("serviceprincipals/"):
                    out.add(self._a.service_principals.get(m.value).application_id)
                else:
                    out.add(self._a.users.get(m.value).user_name)
            except Exception:
                continue   # nested groups and deleted principals have no tier of their own
        return out

    # --- writes ------------------------------------------------------------
    def add(self, principal: str, group: str) -> None:
        """Raise a principal's ceiling by adding them to an override group."""
        from databricks.sdk.service import iam
        gid = self._group_id(group)
        pid = self._principal_id(principal)
        self._a.groups.patch(
            gid,
            operations=[iam.Patch(op=iam.PatchOp.ADD, path="members", value=[{"value": pid}])],
            schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP],
        )
        self._members.pop(gid, None)

    def remove(self, principal: str, group: str) -> None:
        """Remove a principal from an override group (used by the demo reset only)."""
        from databricks.sdk.service import iam
        gid = self._group_id(group)
        pid = self._principal_id(principal)
        self._a.groups.patch(
            gid,
            operations=[iam.Patch(op=iam.PatchOp.REMOVE, path=f'members[value eq "{pid}"]')],
            schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP],
        )
        self._members.pop(gid, None)


def _scim(value: str) -> str:
    """Escape a value for a double-quoted SCIM filter string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')
