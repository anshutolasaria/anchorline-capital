"""One trading cycle: look after what is open, then consider what is new.

Run every 15 minutes while the US market is open. The order matters — exits
are handled before entries, so the three-day limit and the stop-loss are never
skipped because the cycle ran out of cash or attention earlier.

Every cycle is idempotent and safe to run late or twice:
* a Postgres advisory lock means a second concurrent run exits at once;
* positions are reconciled against the broker, which is the source of truth,
  before anything is decided;
* an article already in the store is never analysed again.
"""
from __future__ import annotations

import json
import traceback
from datetime import date, datetime, timedelta, timezone

from . import broker, db, guardrails, llm, news, trust
from .config import redact, settings

# The committee's window. Everything open is closed before this day's close so
# that every trade in the pilot is a completed round trip.
PILOT_FINAL_DAY = date(2026, 12, 18)

MAX_ARTICLES_PER_CYCLE = 36

# How long a news item stays actionable. Past this the catalyst is stale and
# the idea is dropped rather than traded late.
IDEA_MAX_AGE_HOURS = 10

# Refusals that describe the stock rather than the moment. These settle an idea
# for good; everything else leaves it open to be reconsidered next cycle.
PERMANENT_REFUSALS = (
    "below the $", "minimum price", "average volume", "too illiquid",
    "not a tradable",
)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {redact(msg)}", flush=True)


# ---------------------------------------------------------------------------
# Reconciliation — the broker is the truth, the database is the memory
# ---------------------------------------------------------------------------
def reconcile(conn, c, state: broker.AccountState) -> list[dict]:
    """Settle any open trade whose shares are no longer held, and learn from it.

    A trade is considered closed when the broker no longer reports the
    position. The exit price comes from the filled sell order, so the P&L in
    the report is the P&L the account actually realised.
    """
    closed: list[dict] = []
    open_trades = conn.execute(
        "SELECT * FROM trades WHERE status IN ('open','exiting') ORDER BY id"
    ).fetchall()

    for t in open_trades:
        held = state.positions.get(t["ticker"], {}).get("qty", 0)

        # Entry price may not have been known when the order was placed.
        if t["entry_price"] in (None, 0) and t["entry_order_id"]:
            try:
                o = broker.order(c, t["entry_order_id"])
                if o["filled_avg_price"]:
                    conn.execute(
                        "UPDATE trades SET entry_price=%s, qty=%s WHERE id=%s",
                        (o["filled_avg_price"], o["filled_qty"] or t["qty"], t["id"]),
                    )
                    t = conn.execute("SELECT * FROM trades WHERE id=%s",
                                     (t["id"],)).fetchone()
            except Exception as exc:
                log(f"  could not read entry order for {t['ticker']}: {exc}")

        if held >= t["qty"] - 1e-6:
            continue  # still fully held, nothing to settle

        exit_price = None
        if t["exit_order_id"]:
            try:
                o = broker.order(c, t["exit_order_id"])
                exit_price = o["filled_avg_price"]
            except Exception:
                pass
        if exit_price is None:
            px = broker.latest_prices([t["ticker"]]).get(t["ticker"])
            exit_price = px
        if exit_price is None or not t["entry_price"]:
            log(f"  {t['ticker']}: position gone but no exit price yet — leaving open")
            continue

        qty = float(t["qty"])
        pnl = (exit_price - float(t["entry_price"])) * qty
        pnl_pct = (exit_price - float(t["entry_price"])) / float(t["entry_price"])
        conn.execute(
            """UPDATE trades SET status='closed', exit_price=%s, exit_at=now(),
                   pnl=%s, pnl_pct=%s,
                   exit_reason = COALESCE(exit_reason, 'closed at broker')
             WHERE id=%s""",
            (exit_price, pnl, pnl_pct, t["id"]),
        )
        if t["source"]:
            change = trust.update_from_trade(conn, t["source"], pnl_pct, t["id"])
            log(f"  trust: {change['reason']}")
        closed.append({"ticker": t["ticker"], "pnl": pnl, "pnl_pct": pnl_pct,
                       "id": t["id"]})
        log(f"  CLOSED {t['ticker']}: {pnl_pct:+.2%} (${pnl:+,.2f})")
    return closed


# ---------------------------------------------------------------------------
# Exits
# ---------------------------------------------------------------------------
def handle_exits(conn, c, state: broker.AccountState, rules: dict,
                 now: datetime, force_all: bool = False,
                 dry_run: bool = False) -> list[dict]:
    """Sell anything that has hit a limit. Runs before any new buying."""
    sold: list[dict] = []
    open_trades = conn.execute(
        "SELECT * FROM trades WHERE status = 'open' ORDER BY entry_at"
    ).fetchall()

    prices = broker.latest_prices([t["ticker"] for t in open_trades]) if open_trades else {}

    for t in open_trades:
        pos = state.positions.get(t["ticker"])
        if not pos or pos["qty"] <= 0:
            continue
        # The broker's own mark on the position comes off the consolidated
        # tape and is what the account is valued at; the quote mid is a
        # fallback for when it is missing. It used to be the other way round,
        # which is how a stop fired at "-6.5%" on a position that closed flat.
        last = pos["current_price"] or prices.get(t["ticker"])
        if not last:
            continue
        entry = float(t["entry_price"] or pos["avg_entry_price"] or 0)
        reason = None

        if force_all:
            reason = ("pilot ends today — closing every position before the final "
                      "close so each trade counts as a completed round trip")
        else:
            deadline = guardrails.must_exit(t["entry_at"], now, rules)
            if deadline.allowed:
                reason = f"three-day rule: {deadline.reason}"
            else:
                hit, why = guardrails.exit_signal(entry_price=entry, last_price=last,
                                                  rules=rules)
                if hit:
                    reason = why

        if not reason:
            continue

        qty = int(pos["qty"])
        check = guardrails.check_sell(ticker=t["ticker"], qty_held=pos["qty"], qty=qty,
                                      now=now, forced=force_all, rules=rules)
        if not check.allowed:
            log(f"  not selling {t['ticker']}: {check.reason}")
            db.log_refusal(conn, ticker=t["ticker"], rule="check_sell",
                           reason=check.reason)
            continue
        if dry_run:
            log(f"  WOULD SELL {qty} {t['ticker']} — {reason}")
            sold.append({"ticker": t["ticker"], "qty": qty, "reason": reason,
                         "dry_run": True})
            continue

        try:
            o = broker.submit_sell(c, t["ticker"], qty)
            conn.execute(
                "UPDATE trades SET status='exiting', exit_order_id=%s, exit_reason=%s "
                "WHERE id=%s",
                (o["id"], reason[:500], t["id"]),
            )
            log(f"  SELL {qty} {t['ticker']} — {reason}")
            sold.append({"ticker": t["ticker"], "qty": qty, "reason": reason})
        except Exception as exc:
            log(f"  sell failed for {t['ticker']}: {exc}")
            db.log_refusal(conn, ticker=t["ticker"], rule="broker",
                           reason=f"sell failed: {exc}"[:500])

    # A winner that has run past the 10% cap is trimmed back to it.
    if not force_all:
        for sym, pos in state.positions.items():
            extra = guardrails.trim_to_cap(
                position_value=pos["market_value"], equity=state.equity,
                price=pos["current_price"] or 1, rules=rules,
            )
            if extra <= 0:
                continue
            extra = min(extra, int(pos["qty"]))
            check = guardrails.check_sell(ticker=sym, qty_held=pos["qty"], qty=extra,
                                          now=now, rules=rules)
            if not check.allowed:
                continue
            try:
                broker.submit_sell(c, sym, extra)
                log(f"  TRIM {extra} {sym} — position drifted over the "
                    f"{rules['max_position_pct']:.0%} cap")
                sold.append({"ticker": sym, "qty": extra, "reason": "trimmed to the cap"})
            except Exception as exc:
                log(f"  trim failed for {sym}: {exc}")
    return sold


# ---------------------------------------------------------------------------
# Entries
# ---------------------------------------------------------------------------
def gather_new_articles(conn, lookback_minutes: int) -> list[news.Article]:
    """Everything published recently that this system has not already read."""
    arts = news.gather(lookback_minutes=lookback_minutes)
    if not arts:
        return []
    hashes = [db.content_hash(a.source, a.headline, a.url) for a in arts]
    judged = db.judged_hashes(conn, hashes)
    fresh = [a for a, h in zip(arts, hashes) if h not in judged][:MAX_ARTICLES_PER_CYCLE]
    log(f"  news: {len(arts)} items, {len(fresh)} not yet judged")

    # Only now, on the handful that will actually be read, is it worth spending
    # two SEC requests each to find out what the filing says. Doing this before
    # de-duplication re-fetched the same filings every cycle.
    news.enrich_filings(fresh)
    return fresh


def consider_entries(conn, c, state: broker.AccountState, rules: dict,
                     now: datetime, rules_version: int,
                     lookback_minutes: int = 180,
                     dry_run: bool = False) -> tuple[list[dict], list[str]]:
    """Read the new news and open positions where every rule allows it."""
    articles = gather_new_articles(conn, lookback_minutes)
    if not articles:
        # No new news is not the same as nothing to do: ideas from earlier
        # cycles may now fit where they did not before.
        return act_on_pending(conn, c, state, rules, now, rules_version,
                              dry_run=dry_run), []

    for a in articles:
        a.article_id = db.record_article(
            conn, source=a.source, headline=a.headline, url=a.url,
            summary=a.summary, symbols=a.symbols, published_at=a.published_at,
        )

    result = llm.analyse_articles(articles, min_price=float(rules["min_price"]))
    llm.log_cost(conn, result, "analyse")
    if result.error and not result.ideas:
        log(f"  model unavailable: {result.error}")
        return act_on_pending(conn, c, state, rules, now, rules_version,
                              dry_run=dry_run), result.injection_flags
    if result.injection_flags:
        for f in result.injection_flags:
            log(f"  !! instruction-like text inside a news item, NOT acted on: {f}")

    buys = [i for i in result.ideas if i.direction == "buy"]
    log(f"  model: {len(result.ideas)} judged, {len(buys)} worth buying "
        f"({result.model}, ${result.cost_usd:.5f})")

    # Record what the model thought, acted on or not. A "skip" is settled at
    # once; a "buy" stays open for action until it is either taken or ages out.
    for idea in result.ideas:
        art = articles[idea.article_index] if 0 <= idea.article_index < len(articles) else None
        conn.execute(
            """INSERT INTO analyses (article_id, ticker, direction, confidence,
                   holding_days, reason, model, acted_on, thesis, entry_plan,
                   exit_plan)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (art.article_id if art else None, idea.ticker, idea.direction,
             idea.confidence, idea.holding_days, idea.reason, result.model,
             idea.direction != "buy", idea.thesis, idea.entry_plan, idea.exit_plan),
        )

    return act_on_pending(conn, c, state, rules, now, rules_version,
                          dry_run=dry_run), result.injection_flags


def act_on_pending(conn, c, state: broker.AccountState, rules: dict, now: datetime,
                   rules_version: int, dry_run: bool = False) -> list[dict]:
    """Act on every buy idea that is still open for action, newest first.

    An idea is not consumed by the cycle that produced it. A buy the rules
    refused because the cash was tied up, or because the cycle had already
    opened its quota, is still a good idea twenty minutes later — so it stays
    in ``analyses`` with ``acted_on`` false and is reconsidered every cycle
    until it is taken, or refused for a reason that will not change, or until
    the news behind it is too old to trade on.

    This also means the pipeline is not a funnel that throws away everything it
    cannot use immediately: the binding constraint is capital and the rules,
    not the moment a headline happened to arrive.
    """
    bought: list[dict] = []
    max_age = int(rules.get("idea_max_age_hours", IDEA_MAX_AGE_HOURS))

    pending = conn.execute(
        """SELECT an.id, an.ticker, an.confidence, an.reason, an.thesis,
                  an.entry_plan, an.exit_plan, an.holding_days,
                  ar.id AS article_id, ar.url, ar.headline, ar.source
             FROM analyses an JOIN articles ar ON ar.id = an.article_id
            WHERE an.direction = 'buy'
              AND NOT an.acted_on
              AND an.confidence >= %s
              AND an.created_at > now() - make_interval(hours => %s)
            ORDER BY an.confidence DESC, an.created_at DESC
            LIMIT 40""",
        (float(rules["min_confidence"]), max_age),
    ).fetchall()

    if not pending:
        return bought
    log(f"  {len(pending)} idea(s) open for action")

    entries_this_cycle = 0
    already_open = {
        r["ticker"] for r in
        conn.execute("SELECT ticker FROM trades WHERE status IN ('open','exiting')").fetchall()
    }

    def settle(analysis_id: int, why: str) -> None:
        """Close an idea off for good — this refusal will not change."""
        conn.execute("UPDATE analyses SET acted_on = TRUE, refused_why = %s WHERE id = %s",
                     (why[:500], analysis_id))

    for idea in pending:
        art = idea

        if idea["ticker"] in already_open:
            db.log_refusal(conn, ticker=idea["ticker"], rule="one_trade_per_ticker",
                           reason="already holding an open trade in this stock")
            continue

        ticker = idea["ticker"]
        confidence = float(idea["confidence"] or 0)

        asset = broker.tradable(c, ticker)
        if not asset:
            settle(idea["id"], "not a tradable US equity at the broker")
            db.log_refusal(conn, ticker=ticker, rule="tradable",
                           reason="not a tradable US equity at the broker")
            continue

        liq = broker.liquidity([ticker]).get(ticker, {})
        price = broker.latest_prices([ticker]).get(ticker) or liq.get("last_close", 0)
        source_trust = trust.get(conn, idea["source"])

        pos_value = state.positions.get(ticker, {}).get("market_value", 0.0)
        decision = guardrails.check_buy(
            ticker=ticker,
            price=float(price or 0),
            equity=state.equity,
            cash=state.cash,
            pending_buy_notional=state.pending_buy_notional,
            existing_position_value=pos_value,
            open_positions=len(state.positions),
            entries_this_cycle=entries_this_cycle,
            confidence=confidence,
            source_trust=source_trust,
            avg_volume=float(liq.get("avg_volume", 0)),
            now=now,
            rules=rules,
            has_news=bool(idea["url"]),
        )
        if not decision.allowed:
            log(f"  no {ticker}: {decision.reason}")
            db.log_refusal(conn, ticker=ticker, rule="check_buy",
                           reason=decision.reason,
                           detail={"confidence": confidence,
                                   "source_trust": source_trust, "price": price})
            # A refusal about the stock itself will never change, so the idea is
            # closed off; one about this moment's cash, hours or quota will, so
            # the idea stays open and is reconsidered next cycle.
            if any(phrase in decision.reason for phrase in PERMANENT_REFUSALS):
                settle(idea["id"], decision.reason)
            continue

        if dry_run:
            log(f"  WOULD BUY {decision.qty} {ticker} — {decision.reason} "
                f"| conf {confidence:.2f}, trust {source_trust:.2f}")
            bought.append({"id": None, "ticker": ticker, "qty": decision.qty,
                           "price": price, "reason": idea["reason"], "url": idea["url"],
                           "headline": idea["headline"], "source": idea["source"],
                           "confidence": confidence, "dry_run": True})
            entries_this_cycle += 1
            already_open.add(ticker)
            continue

        try:
            o = broker.submit_buy(c, ticker, decision.qty)
        except Exception as exc:
            log(f"  buy failed for {ticker}: {exc}")
            db.log_refusal(conn, ticker=ticker, rule="broker",
                           reason=f"buy failed: {exc}"[:500])
            continue

        filled = broker.await_fill(c, o["id"], seconds=20)
        entry_price = filled["filled_avg_price"] or price
        deadline = now + timedelta(days=int(rules["max_holding_days"]))
        row = conn.execute(
            """INSERT INTO trades (ticker, qty, status, entry_order_id, entry_price,
                   entry_at, reason, thesis, entry_plan, exit_plan, confidence,
                   source, article_id, analysis_id, deadline_at, rules_version)
               VALUES (%s,%s,'open',%s,%s,now(),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING id""",
            (ticker, decision.qty, o["id"], entry_price, idea["reason"],
             idea["thesis"], idea["entry_plan"], idea["exit_plan"], confidence,
             idea["source"], idea["article_id"], idea["id"], deadline, rules_version),
        ).fetchone()
        settle(idea["id"], "")

        entries_this_cycle += 1
        already_open.add(ticker)
        state.cash -= decision.notional
        log(f"  BOUGHT {decision.qty} {ticker} @ ~${entry_price or 0:.2f} — "
            f"{decision.reason} | conf {confidence:.2f}, trust {source_trust:.2f}")
        bought.append({
            "id": row["id"], "ticker": ticker, "qty": decision.qty,
            "price": entry_price, "reason": idea["reason"], "url": idea["url"],
            "headline": idea["headline"], "source": idea["source"],
            "confidence": confidence,
        })

    return bought


# ---------------------------------------------------------------------------
def run_cycle(lookback_minutes: int = 180, dry_run: bool = False,
              force_close: bool = False) -> dict:
    """One pass. Returns a summary dict; everything is also written to the store."""
    db.init()
    summary: dict = {"bought": [], "sold": [], "closed": [], "flags": [],
                     "dry_run": dry_run, "skipped": None}

    with db.connect() as conn:
        with db.with_lock("trading-cycle", conn) as got:
            if not got:
                log("another cycle is already running — exiting quietly")
                summary["skipped"] = "another cycle holds the lock"
                return summary

            run_id = db.start_run(conn, "cycle")
            try:
                rules_version, rules = db.active_rules(conn)
                c = broker.client()
                state = broker.account_state(c)
                now = datetime.now(timezone.utc)
                db.snapshot_equity(conn, state.equity, state.cash, state.long_value)

                log(f"equity ${state.equity:,.2f} | cash ${state.cash:,.2f} | "
                    f"{len(state.positions)} positions | rules v{rules_version} | "
                    f"market {'open' if state.is_open else 'closed'}")

                summary["closed"] = reconcile(conn, c, state)
                state = broker.account_state(c)

                final = force_close or guardrails.is_final_closeout(
                    now, PILOT_FINAL_DAY, rules)
                if final:
                    log("FINAL CLOSE-OUT: selling everything before the pilot ends")

                if dry_run:
                    log("DRY RUN — everything is decided, nothing is ordered")
                    summary["skipped"] = "dry run"
                elif not state.is_open:
                    log("market is closed — no orders this cycle")
                    summary["skipped"] = "market closed"

                if state.is_open or dry_run:
                    summary["sold"] = handle_exits(conn, c, state, rules, now,
                                                   force_all=final, dry_run=dry_run)
                    quiet = guardrails.entries_are_over(now, PILOT_FINAL_DAY, rules)
                    if quiet and not final:
                        log("the pilot's last hour — exits only, nothing new is opened")
                    if not final and not quiet:
                        if not dry_run:
                            state = broker.account_state(c)
                        bought, flags = consider_entries(
                            conn, c, state, rules, now, rules_version,
                            lookback_minutes, dry_run=dry_run)
                        summary["bought"] = bought
                        summary["flags"] = flags

                db.finish_run(conn, run_id, "ok", summary)
            except SystemExit:
                raise
            except Exception as exc:
                err = redact(f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
                log(f"CYCLE FAILED: {err[:400]}")
                db.finish_run(conn, run_id, "failed", summary, err[:4000])
                raise
    return summary
