"""Command line entry point. Every GitHub Actions job runs one of these."""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m bot.main",
                                description="Anchorline Capital paper-trading pilot")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("cycle", help="one trading cycle (exits, then entries)")
    c.add_argument("--dry-run", action="store_true",
                   help="read everything and decide, but place no orders")
    c.add_argument("--lookback", type=int, default=180,
                   help="minutes of news to read")

    sub.add_parser("premarket", help="pre-open news scan, no orders")
    co = sub.add_parser("closeout", help="sell every open position now")
    co.add_argument("--dry-run", action="store_true",
                    help="work out what would be sold, but place no orders")
    for name, helptext in (("report", "build and send the daily report"),
                           ("wrapup", "the final report after the pilot's last close")):
        r = sub.add_parser(name, help=helptext)
        r.add_argument("--to", default=None,
                       help="send to this address instead of REPORT_TO")
    sub.add_parser("inbox", help="read and act on inbound email")
    sub.add_parser("init", help="create the database schema")
    t = sub.add_parser("test-email", help="send a test report to one address")
    t.add_argument("--to", required=True)

    args = p.parse_args(argv)

    if args.cmd == "init":
        from . import db
        db.init()
        print("schema ready")
        return 0

    if args.cmd == "cycle":
        from .cycle import run_cycle
        s = run_cycle(lookback_minutes=args.lookback, dry_run=args.dry_run)
        print(f"\nbought {len(s['bought'])}, sold {len(s['sold'])}, "
              f"settled {len(s['closed'])}"
              + (f" | skipped: {s['skipped']}" if s.get("skipped") else ""))
        return 0

    if args.cmd == "premarket":
        from .cycle import run_cycle
        run_cycle(lookback_minutes=900, dry_run=True)
        return 0

    if args.cmd == "closeout":
        # The close-out is the one job that cannot be skipped. It fires at 20:45
        # on the last Friday, and so does an ordinary trading cycle, so the lock
        # may well be held when it arrives. An ordinary cycle that loses the
        # lock exits quietly and tries again in fifteen minutes; this one has no
        # next time, so it waits -- in half-minute steps, for up to eight
        # minutes, which still leaves seven before the close.
        import time
        from .cycle import run_cycle, log
        deadline = time.monotonic() + 8 * 60
        while True:
            s = run_cycle(force_close=True, dry_run=args.dry_run)
            if s.get("skipped") != "another cycle holds the lock":
                break
            if time.monotonic() >= deadline:
                log("CLOSE-OUT NEVER GOT THE LOCK — positions may still be open")
                return 1
            time.sleep(30)
        print(f"close-out: sold {len(s['sold'])}"
              + (" (dry run - nothing was sold)" if args.dry_run else ""))
        return 0

    if args.cmd in {"report", "wrapup"}:
        from .report import send_daily_report
        ok = send_daily_report(final=args.cmd == "wrapup", to_override=args.to)
        return 0 if ok else 1

    if args.cmd == "test-email":
        from .report import send_daily_report
        ok = send_daily_report(to_override=args.to)
        return 0 if ok else 1

    if args.cmd == "inbox":
        from .inbox import process_inbox
        n = process_inbox()
        print(f"processed {n} message(s)")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
