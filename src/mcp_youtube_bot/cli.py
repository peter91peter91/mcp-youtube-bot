"""Unified CLI for YTPost MCP: MCP server, OAuth setup, scheduler daemon, and credit-billing admin."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from .billing import BillingStore
from .config import Settings
from .engine import AutoposterEngine
from .server import run_server

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mcp-youtube-bot",
        description="YouTube MCP (@mcp_youtube_bot) — Zero-Zapier YouTube + Telegram Autoposter MCP Server & Monetization CLI",
    )
    parser.add_argument("--data-dir", type=str, default="", help="Override MCP_YOUTUBE_DATA_DIR path")

    # Server mode
    parser.add_argument(
        "--transport",
        type=str,
        default="stdio",
        choices=["stdio", "streamable-http", "sse"],
        help="MCP transport when running as server (default: stdio)",
    )
    parser.add_argument("--host", type=str, default="0.0.0.0", help="HTTP bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port (default: 8765)")

    # Auth, Scheduler & Passive Billing Bot modes
    parser.add_argument("--auth", action="store_true", help="Run one-time Google OAuth consent flow -> token.json")
    parser.add_argument("--whoami", action="store_true", help="Check connected YouTube channel & stats")
    parser.add_argument("--run-once", action="store_true", help="Publish 1 due scheduled video for today")
    parser.add_argument("--daemon", action="store_true", help="Run 24/7 daily publishing scheduler loop")
    parser.add_argument("--billing-bot", action="store_true", help="Run 24/7 Telegram Stars + YooKassa token-pack sales bot")

    # Billing Admin CLI (for SaaS / token-credit monetization)
    parser.add_argument("--admin-create-key", action="store_true", help="Create a new customer API key with credits")
    parser.add_argument("--admin-topup", type=str, default="", help="Top up credits for key or key_prefix")
    parser.add_argument("--admin-suspend", type=str, default="", help="Suspend an API key or prefix")
    parser.add_argument("--admin-activate", type=str, default="", help="Re-activate a suspended API key or prefix")
    parser.add_argument("--admin-list-keys", action="store_true", help="List all issued API keys and balances")
    parser.add_argument("--admin-stats", action="store_true", help="Show billing usage summary & recent calls")
    parser.add_argument("--owner", type=str, default="customer", help="Customer label/email/telegram for --admin-create-key")
    parser.add_argument("--plan", type=str, default="starter", help="Plan name (starter | pro | unlimited)")
    parser.add_argument("--credits", type=int, default=100, help="Credits amount for create/topup")

    args = parser.parse_args()
    settings = Settings.from_env(data_dir_override=args.data_dir or None)

    if args.auth:
        eng = AutoposterEngine(settings)
        _print_json(eng.authorize_interactive())
        return
    if args.whoami:
        eng = AutoposterEngine(settings)
        _print_json(eng.whoami())
        return
    if args.run_once:
        eng = AutoposterEngine(settings)
        _print_json(eng.run_due())
        return
    if args.daemon:
        print(f"[DAEMON] mcp-youtube-bot scheduler started (data_dir={settings.data_dir})", flush=True)
        while True:
            targets: list[tuple[str, AutoposterEngine]] = [("root", AutoposterEngine(settings))]
            tenants_root = settings.data_dir / "tenants"
            if tenants_root.exists():
                for t_dir in sorted(tenants_root.iterdir()):
                    if t_dir.is_dir() and (t_dir / "schedule.json").exists():
                        targets.append((t_dir.name, AutoposterEngine(settings, tenant_id=t_dir.name)))
            now_hm = datetime.now(settings.tz).strftime("%H:%M")
            for label, eng in targets:
                try:
                    sched = eng.load_schedule()
                    if sched.get("enabled", True):
                        pub_hm = sched.get("publish_time") or sched.get("publish_time_msk", "11:00")
                        if now_hm >= pub_hm:
                            res = eng.run_due()
                            if res.get("uploaded", 0) > 0:
                                _print_json({"tenant": label, **res})
                except Exception as exc:
                    print(f"[DAEMON_ERR:{label}] {exc}", flush=True)
            time.sleep(60)

    store = BillingStore(settings)
    if args.billing_bot:
        from .billing_bot import TokenBillingBot

        TokenBillingBot(settings, store).run_forever()
        return
    if args.admin_create_key:
        _print_json(store.create_key(owner=args.owner, plan=args.plan, credits=args.credits))
        return
    if args.admin_topup:
        _print_json(store.topup_credits(args.admin_topup, amount=args.credits))
        return
    if args.admin_suspend:
        _print_json(store.set_key_active(args.admin_suspend, active=False))
        return
    if args.admin_activate:
        _print_json(store.set_key_active(args.admin_activate, active=True))
        return
    if args.admin_list_keys:
        _print_json({"keys": store.list_keys()})
        return
    if args.admin_stats:
        _print_json(store.usage_summary())
        return

    # Default: launch MCP server
    run_server(
        transport=args.transport,
        host=args.host,
        port=args.port,
        data_dir=args.data_dir or None,
    )


if __name__ == "__main__":
    main()
