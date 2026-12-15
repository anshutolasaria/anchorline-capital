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
    sub.add_parser("report-if-due",
                   help="send today's report, unless one has already gone out")
    sub.add_parser("seconds-to-open",
                   help="print 0 if the market is open, else seconds until it is")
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

    if args.cmd == "report-if-due":
        # The committee is promised a report before each open, and the cron that
        # sends it is the same cron that has not been firing. The session runner
        # asks this on every pass; it sends at most one report a day, because
        # the reports table remembers what has already gone out.
        from datetime import datetime, timezone
        from . import db
        from .report import send_daily_report
        now = datetime.now(timezone.utc)
        if now.hour < 13 or (now.hour == 13 and now.minute < 30):
            print("too early — the report goes out at 13:30 UTC")
            return 0
        db.init()
        with db.connect() as conn:
            already = conn.execute(
                "SELECT 1 FROM reports WHERE kind='daily' AND ok "
                "AND sent_at >= date_trunc('day', now() at time zone 'utc') "
                "LIMIT 1").fetchone()
        if already:
            print("today's report has already gone out")
            return 0
        return 0 if send_daily_report() else 1

    if args.cmd == "seconds-to-open":
        # The session runner asks this before it sleeps. Looping every fifteen
        # minutes through the night would wake a runner three hundred times to
        # be told the market is shut; asking the broker when it opens costs one
        # request and answers it once.
        from datetime import datetime, timezone
        from . import broker
        clock = broker.client().get_clock()
        if clock.is_open:
            print(0)
        else:
            wait = (clock.next_open - datetime.now(timezone.utc)).total_seconds()
            print(max(0, int(wait)))
        return 0

    if args.cmd == "inbox":
        from .inbox import process_inbox
        n = process_inbox()
        print(f"processed {n} message(s)")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
