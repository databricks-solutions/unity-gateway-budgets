"""Spend estimate for the reconcile backstop.

The native budget block is the authoritative "you hit your ceiling" event, and approvals don't
re-check spend. The reconcile job uses this estimate only to notice users who are over their
ceiling but whose client never reported the block, and to clear their state once they are back
under it (for example after the monthly reset).

Spend is measured on the shared tier service(s), month to date, as tokens x the price map. Keep
the price map and `threshold_usd` in line with the budget so the estimate matches the block.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.budget.config import Config, Tier
from app.core.systables import SystemTables


@dataclass
class SpendCheck:
    principal: str
    current_tier: Tier
    spend_usd: float
    threshold_usd: float
    over_threshold: bool


class Verifier:
    def __init__(self, cfg: Config, systables: SystemTables):
        self._cfg = cfg
        self._st = systables

    def spend_usd(self, principal: str) -> float:
        services = sorted({t.service for t in self._cfg.tiers})
        return self._st.token_spend_usd(principal, services, self._cfg.spend.window, self._cfg.spend.price_map)

    def check(self, principal: str, current_tier: Tier) -> SpendCheck:
        spent = self.spend_usd(principal)
        return SpendCheck(
            principal=principal,
            current_tier=current_tier,
            spend_usd=spent,
            threshold_usd=current_tier.threshold_usd,
            over_threshold=spent >= current_tier.threshold_usd,
        )
