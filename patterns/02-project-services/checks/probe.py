"""Call a Unity Gateway model service as one identity and report what happens.

Use it to run the pilot test matrix (see ../README.md, "Pilot tests"): a member's call succeeds,
a non-member is denied, a user is blocked at the per-user limit or at the project total.

  python probe.py --profile <identity-profile> --service <catalog>.<schema>.<service> \
      [--calls 20] [--max-tokens 64] [--stop-on-error]

Each call is a tiny chat completion through the unified API
(<workspace>/ai-gateway/mlflow/v1/chat/completions). To reach a budget block quickly, set a very
low threshold on a test budget (for example $0.01) rather than making many calls. Budget
enforcement is near-real-time, so a few calls may pass after the limit.
"""
from __future__ import annotations

import argparse
import sys
import time


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="profile of the identity to test as")
    ap.add_argument("--service", required=True, help="<catalog>.<schema>.<model-service>")
    ap.add_argument("--calls", type=int, default=1)
    ap.add_argument("--max-tokens", type=int, default=64)
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between calls")
    ap.add_argument("--stop-on-error", action="store_true")
    args = ap.parse_args(argv)

    import requests
    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient(profile=args.profile)
    me = w.current_user.me().user_name
    url = f"{w.config.host.rstrip('/')}/ai-gateway/mlflow/v1/chat/completions"
    body = {
        "model": args.service,
        "messages": [{"role": "user", "content": "Reply with one word: ok"}],
        "max_tokens": args.max_tokens,
    }
    print(f"as {me} -> {args.service}")

    worst = 0
    for i in range(1, args.calls + 1):
        r = requests.post(url, json=body, headers={**w.config.authenticate(), "Content-Type": "application/json"}, timeout=120)
        if r.ok:
            usage = (r.json().get("usage") or {})
            print(f"{i:3} {r.status_code} ok   in={usage.get('prompt_tokens')} out={usage.get('completion_tokens')}")
        else:
            worst = max(worst, r.status_code)
            print(f"{i:3} {r.status_code} {r.text[:300]}")
            if args.stop_on_error:
                break
        time.sleep(args.pause)
    return 0 if worst == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
