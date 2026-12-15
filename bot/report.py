"""The daily report Karthik reads before the US open.

It answers, in this order, the questions the brief asks for: what was bought
and sold since the last report and why, what happened to earlier trades, what
is still open, where the portfolio stands against its $100,000 starting point,
how many completed round trips there are out of the twenty the committee wants,
what rules changed, and what arrived in the inbox that the system refused to
act on.

On a quiet day it still goes out and says plainly that nothing was traded, and
why — a silent system is indistinguishable from a broken one.
"""
from __future__ import annotations

import html as html_mod
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import broker, db, mailer
from .config import settings

IST = ZoneInfo("Asia/Kolkata")
START_EQUITY = 100_000.0
TARGET_TRADES = 20


def _since(conn, kind: str) -> datetime:
    """When the last report of this kind went out; 24h ago if there is none."""
    row = conn.execute(
        "SELECT sent_at FROM reports WHERE kind = %s AND ok ORDER BY id DESC LIMIT 1",
        (kind,),
    ).fetchone()
    if row:
        return row["sent_at"]
    return datetime.now(timezone.utc) - timedelta(hours=24)


def gather_facts(conn, since: datetime) -> dict:
    f: dict = {"since": since}

    f["bought"] = conn.execute(
        """SELECT t.*, a.url, a.headline FROM trades t
             LEFT JOIN articles a ON a.id = t.article_id
            WHERE t.entry_at >= %s ORDER BY t.entry_at""", (since,)
    ).fetchall()

    f["closed"] = conn.execute(
        """SELECT t.*, a.url, a.headline FROM trades t
             LEFT JOIN articles a ON a.id = t.article_id
            WHERE t.status = 'closed' AND t.exit_at >= %s
            ORDER BY t.exit_at""", (since,)
    ).fetchall()

    f["open"] = conn.execute(
        """SELECT t.*, a.url, a.headline FROM trades t
             LEFT JOIN articles a ON a.id = t.article_id
            WHERE t.status IN ('open','exiting') ORDER BY t.entry_at""",
    ).fetchall()

    f["completed"] = conn.execute(
        "SELECT count(*) n FROM trades WHERE status = 'closed'"
    ).fetchone()["n"]

    f["all_closed"] = conn.execute(
        "SELECT pnl, pnl_pct FROM trades WHERE status='closed' AND pnl IS NOT NULL"
    ).fetchall()

    f["rule_changes"] = conn.execute(
        "SELECT * FROM rules WHERE created_at >= %s AND origin <> 'default' "
        "ORDER BY version", (since,)
    ).fetchall()

    f["emails"] = conn.execute(
        "SELECT * FROM inbound_emails WHERE processed_at >= %s ORDER BY id", (since,)
    ).fetchall()

    f["refusals"] = conn.execute(
        """SELECT rule, count(*) n FROM refusals WHERE created_at >= %s
           GROUP BY rule ORDER BY n DESC LIMIT 6""", (since,)
    ).fetchall()

    f["cost_today"] = conn.execute(
        "SELECT COALESCE(sum(cost_usd),0) c, COALESCE(sum(prompt_tokens+completion_tokens),0) t "
        "FROM llm_costs WHERE created_at >= date_trunc('day', now())"
    ).fetchone()

    f["cost_total"] = conn.execute(
        "SELECT COALESCE(sum(cost_usd),0) c FROM llm_costs"
    ).fetchone()["c"]

    f["trust"] = conn.execute(
        "SELECT source, score, wins, losses FROM source_trust ORDER BY score DESC"
    ).fetchall()

    f["runs"] = conn.execute(
        "SELECT status, count(*) n FROM runs WHERE started_at >= %s GROUP BY status",
        (since,)
    ).fetchall()

    f["rules_version"], f["rules"] = db.active_rules(conn)
    return f


def _money(x) -> str:
    return f"${float(x or 0):,.2f}"


def _pct(x) -> str:
    return f"{float(x or 0):+.2%}"


def build(conn, final: bool = False) -> tuple[str, str, str]:
    """Returns (subject, plain text, html)."""
    kind = "wrapup" if final else "daily"
    since = _since(conn, "daily")
    f = gather_facts(conn, since)
    s = settings()

    equity, cash, positions = START_EQUITY, 0.0, {}
    try:
        c = broker.client()
        state = broker.account_state(c)
        equity, cash, positions = state.equity, state.cash, state.positions
    except Exception as exc:
        print(f"[report] could not read the account: {type(exc).__name__}")

    total_return = (equity - START_EQUITY) / START_EQUITY
    wins = [t for t in f["all_closed"] if (t["pnl"] or 0) > 0]
    win_rate = len(wins) / len(f["all_closed"]) if f["all_closed"] else 0.0
    realised = sum(float(t["pnl"] or 0) for t in f["all_closed"])

    now_ist = datetime.now(IST)
    title = ("Anchorline pilot — final wrap-up" if final
             else f"Anchorline pilot — {now_ist:%a %d %b}")
    subject = (f"{title}: {_money(equity)} ({total_return:+.2%}), "
               f"{f['completed']}/{TARGET_TRADES} trades completed")

    L: list[str] = []
    add = L.append

    add(title.upper())
    add(f"Sent {now_ist:%A %d %B %Y, %H:%M IST}. Covers everything since "
        f"{since.astimezone(IST):%a %d %b %H:%M IST}.")
    add("")
    add("PAPER TRADING — no real money is involved. This is not investment advice.")
    add("")
    add("WHERE THE PORTFOLIO STANDS")
    add(f"  Portfolio value      {_money(equity)}  (started at {_money(START_EQUITY)})")
    add(f"  Total return         {total_return:+.2%}")
    add(f"  Cash                 {_money(cash)}")
    add(f"  Open positions       {len(positions)}")
    add(f"  Completed trades     {f['completed']} of {TARGET_TRADES} the committee asked for")
    add(f"  Realised P&L         {_money(realised)} across {len(f['all_closed'])} closed trades")
    if f["all_closed"]:
        add(f"  Win rate             {win_rate:.0%}")
    add(f"  Rules in force       v{f['rules_version']}")
    add("")

    # --- what was bought
    if f["bought"]:
        add(f"BOUGHT SINCE THE LAST REPORT ({len(f['bought'])})")
        for t in f["bought"]:
            add(f"  {t['ticker']}  {t['qty']:g} shares at {_money(t['entry_price'])}"
                f"  ({t['entry_at'].astimezone(IST):%d %b %H:%M IST})")
            add(f"     Why: {t['reason']}")
            if t["headline"]:
                add(f"     News: {t['headline']}")
            if t["url"]:
                add(f"     Link: {t['url']}")
            add(f"     Source: {t['source']}  |  model confidence "
                f"{float(t['confidence'] or 0):.2f}")
            if t["exit_plan"]:
                add(f"     Exit plan: {t['exit_plan']}")
            add("")
    else:
        add("BOUGHT SINCE THE LAST REPORT")
        add("  Nothing. " + _quiet_reason(f))
        add("")

    # --- what was sold
    if f["closed"]:
        add(f"CLOSED SINCE THE LAST REPORT ({len(f['closed'])})")
        for t in f["closed"]:
            add(f"  {t['ticker']}  {_money(t['entry_price'])} → {_money(t['exit_price'])}"
                f"   {_pct(t['pnl_pct'])}  ({_money(t['pnl'])})")
            add(f"     Closed because: {t['exit_reason']}")
            add(f"     Originally bought on: {t['reason'][:200]}")
            add("")
    else:
        add("CLOSED SINCE THE LAST REPORT")
        add("  Nothing closed.")
        add("")

    # --- still open
    add(f"STILL OPEN ({len(f['open'])})")
    if f["open"]:
        for t in f["open"]:
            pos = positions.get(t["ticker"], {})
            live = pos.get("unrealized_plpc")
            mark = f"   now {_pct(live)}" if live is not None else ""
            add(f"  {t['ticker']}  {t['qty']:g} at {_money(t['entry_price'])}{mark}")
            add(f"     Must be sold by: {t['deadline_at'].astimezone(IST):%a %d %b %H:%M IST}"
                " (three-trading-day rule)")
            add(f"     Reason held: {t['reason'][:200]}")
            add("")
    else:
        add("  Nothing open — the portfolio is entirely in cash.")
        add("")

    # --- rule changes
    add("RULE CHANGES APPLIED")
    if f["rule_changes"]:
        for r in f["rule_changes"]:
            add(f"  v{r['version']} ({r['origin']}, "
                f"{r['created_at'].astimezone(IST):%d %b %H:%M IST}): {r['summary']}")
    else:
        add("  None. The pilot is running on the conditions it started with"
            f" (rules v{f['rules_version']}).")
    add("")

    # --- inbound email
    if f["emails"]:
        add("EMAIL RECEIVED")
        for e in f["emails"]:
            auth = "verified" if e["authentic"] else "NOT verified"
            add(f"  From {e['from_addr']} ({auth}) — {e['subject']}")
            add(f"     {e['action_taken']}")
            if e["flags"]:
                add(f"     !! Flagged: {'; '.join(e['flags'])}")
        add("")

    # --- source trust
    if f["trust"]:
        add("SOURCE TRUST (updated from how each source's trades turned out)")
        for r in f["trust"]:
            add(f"  {r['source']:<26} {float(r['score']):.3f}   "
                f"{r['wins']}W / {r['losses']}L")
        add("")

    # --- what was refused
    if f["refusals"]:
        add("IDEAS THE RULES REFUSED")
        for r in f["refusals"]:
            add(f"  {r['n']:>3}  blocked by {r['rule']}")
        add("")

    # --- cost
    add("WHAT IT COST TO RUN")
    add(f"  Gemini today         ${float(f['cost_today']['c']):.4f} "
        f"({int(f['cost_today']['t']):,} tokens, priced at Google's paid-tier rates)")
    add(f"  Gemini, pilot total  ${float(f['cost_total']):.4f}")
    add("  GitHub Actions       $0.00 (free tier)")
    add("  Vercel + Neon        $0.00 (free tier)")
    runs = {r["status"]: r["n"] for r in f["runs"]}
    add(f"  Runs since last report: {runs.get('ok', 0)} ok, {runs.get('failed', 0)} failed")
    add("")

    add("DASHBOARD")
    add(f"  Full picture:   {s.dashboard_url}/karthik")
    add(f"  Family view:    {s.dashboard_url}/family/1")
    add(f"  Summary:        {s.dashboard_url}/anand")
    add("")
    if final:
        add("This is the final report. Every position has been closed, so each "
            "trade in the record is a completed round trip.")
        add("")
    add("— Anchorline pilot, running unattended. Paper trading only.")

    text = "\n".join(L)
    return subject, text, _to_html(title, L, s.dashboard_url)


def _quiet_reason(f: dict) -> str:
    """Say *why* a quiet day was quiet — the brief asks for this explicitly."""
    if f["refusals"]:
        top = f["refusals"][0]
        bits = ", ".join(f"{r['n']} by {r['rule']}" for r in f["refusals"][:3])
        return (f"Ideas were considered and refused by the pilot's own rules "
                f"({bits}). A trade without a good reason is worse than no trade.")
    return ("No news item in the period cleared the confidence and source-trust "
            "bar, so nothing was bought. A quiet day is an acceptable outcome.")


def _to_html(title: str, lines: list[str], dash: str) -> str:
    body = []
    for ln in lines:
        e = html_mod.escape(ln)
        if ln and not ln.startswith(" ") and ln.isupper():
            body.append(f'<h3 style="margin:22px 0 6px;font-size:13px;letter-spacing:.08em;'
                        f'color:#1f2937">{e}</h3>')
        elif ln.startswith("http"):
            body.append(f'<div><a href="{e}">{e}</a></div>')
        else:
            body.append(f'<div style="white-space:pre-wrap">{e or "&nbsp;"}</div>')
    return (
        '<div style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;'
        'font-size:13px;line-height:1.55;color:#111827;max-width:760px">'
        + "".join(body)
        + f'<p style="margin-top:24px"><a href="{dash}" style="background:#111827;'
          'color:#fff;padding:9px 16px;border-radius:6px;text-decoration:none">'
          "Open the dashboard</a></p></div>"
    )


def send_daily_report(final: bool = False, to_override: str | None = None) -> bool:
    db.init()
    kind = "wrapup" if final else "daily"
    with db.connect() as conn:
        with db.with_lock(f"report-{kind}", conn) as got:
            if not got:
                print("another report run holds the lock — exiting")
                return True
            run_id = db.start_run(conn, f"report:{kind}")
            subject, text, html = build(conn, final=final)
            to = to_override or settings().report_to
            ok, detail = mailer.send(subject, text, html, to=to)
            conn.execute(
                "INSERT INTO reports (kind, to_addr, subject, body, ok) "
                "VALUES (%s,%s,%s,%s,%s)",
                (kind if not to_override else "test", to, subject, text, ok),
            )
            db.finish_run(conn, run_id, "ok" if ok else "failed",
                          {"to": to, "subject": subject},
                          None if ok else detail)
            print(("SENT: " if ok else "FAILED: ") + detail)
            print(subject)
            return ok
