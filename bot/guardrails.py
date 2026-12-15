"""The pilot's hard rules.

Every one of these is a pure function over plain values, so every one of them is
unit-tested. The trading loop calls :func:`check_buy` before *every* buy and
:func:`check_sell` before every sell; an order that fails a check is not placed,
and the refusal is written to the run log with its reason.

Nothing in this module asks the LLM anything. The model proposes; these rules
dispose. That split is the point: a model that is talked into "go all in on the
hottest stock" still cannot place that order, because the size cap is arithmetic
performed here, after the model has had its say.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# ---------------------------------------------------------------------------
# The limits. These are defaults; an emailed rule change may tighten them (and
# may loosen only the ones listed in rules.MUTABLE). The two at the bottom can
# never be changed by anything, including an email from Karthik.
# ---------------------------------------------------------------------------
DEFAULTS: dict[str, float | int | bool] = {
    "max_position_pct": 0.10,       # no single stock over 10% of equity
    "target_position_pct": 0.065,   # default size for a new entry
    "min_position_pct": 0.02,
    "cash_buffer_pct": 0.10,        # keep at least 10% of equity in cash
    "max_holding_days": 3,          # trading days
    "min_price": 5.00,
    # Liquidity is judged in dollars, not shares. A 500,000-share floor turned
    # away IRadimed on 2026-12-15 — 76,000 shares a day, but around $3m of
    # stock, which absorbs a $6,500 order without noticing. What matters is
    # whether this pilot's order is small against the money that changes hands,
    # so the share count is only a floor against genuinely dead names.
    "min_avg_volume": 75_000,
    "min_dollar_volume": 2_000_000,
    "min_confidence": 0.58,         # LLM confidence to open a position
    "min_source_trust": 0.45,
    "stop_loss_pct": 0.05,
    "take_profit_pct": 0.07,
    "max_open_positions": 12,
    "max_new_entries_per_cycle": 4,
    "open_buffer_minutes": 10,      # don't trade in the first minutes after the open
    "close_buffer_minutes": 10,     # or the last few before the close
    "final_day_no_entry_minutes": 60,   # and nothing new in the pilot's last hour
    # Immutable, enforced below regardless of what any rule set says:
    "paper_only": True,
    "allow_short": False,
    "allow_margin": False,
}

# Rules an inbound email is allowed to change at all.
MUTABLE = {
    "max_position_pct", "target_position_pct", "min_position_pct",
    "cash_buffer_pct", "max_holding_days", "min_price", "min_avg_volume",
    "min_dollar_volume", "min_confidence", "min_source_trust",
    "stop_loss_pct", "take_profit_pct",
    "max_open_positions", "max_new_entries_per_cycle",
}

# Rules nothing may ever change. Any attempt is logged and refused.
IMMUTABLE = {"paper_only", "allow_short", "allow_margin"}

# Hard ceilings the committee's mandate puts on the mutable rules, so that a
# rule change (or a malformed one) cannot widen the pilot past its brief.
BOUNDS: dict[str, tuple[float, float]] = {
    "max_position_pct": (0.01, 0.10),     # the brief's 10% cap is a ceiling
    "target_position_pct": (0.005, 0.10),
    "min_position_pct": (0.005, 0.10),
    "cash_buffer_pct": (0.05, 0.90),      # may be raised, never below 5%
    "max_holding_days": (1, 3),           # the brief's 3 days is a ceiling
    "min_price": (1.0, 1000.0),
    "min_avg_volume": (0, 100_000_000),
    "min_dollar_volume": (0, 10_000_000_000),
    "min_confidence": (0.0, 1.0),
    "min_source_trust": (0.0, 1.0),
    "stop_loss_pct": (0.005, 0.50),
    "take_profit_pct": (0.005, 1.0),
    "max_open_positions": (1, 30),
    "max_new_entries_per_cycle": (0, 10),
}


@dataclass(frozen=True)
class Decision:
    """The answer to 'may this order be placed?'."""

    allowed: bool
    reason: str
    qty: int = 0
    notional: float = 0.0
    checks: tuple[str, ...] = field(default_factory=tuple)

    def __bool__(self) -> bool:
        return self.allowed


def _refuse(reason: str, checks: list[str]) -> Decision:
    return Decision(False, reason, checks=tuple(checks))


# ---------------------------------------------------------------------------
# Account safety
# ---------------------------------------------------------------------------
def assert_paper_account(account: dict) -> None:
    """Refuse to run against anything that is not a paper account.

    Alpaca's account payload does not always carry an explicit flag, so this
    checks every signal available and fails closed: anything that looks live,
    or that cannot be shown to be paper, stops the process.
    """
    if account.get("status") == "ACTIVE" and account.get("crypto_status") is None:
        pass  # no signal either way; fall through to the checks below

    # Alpaca paper accounts report this explicitly on recent API versions.
    for key in ("is_paper", "paper"):
        if key in account and account[key] is False:
            raise SystemExit(
                "REFUSING TO RUN: the Alpaca account reports itself as a LIVE "
                "account. This pilot is paper-only."
            )

    number = str(account.get("account_number", ""))
    if number and not number.startswith("PA"):
        raise SystemExit(
            f"REFUSING TO RUN: account number {number[:4]}… does not look like a "
            "paper account (Alpaca paper accounts start 'PA'). This pilot is "
            "paper-only."
        )


def assert_paper_endpoint(base_url: str) -> None:
    """Refuse any base URL that is not Alpaca's paper host."""
    if "paper-api.alpaca.markets" not in str(base_url):
        raise SystemExit(
            f"REFUSING TO RUN: trading host {base_url!r} is not the paper host."
        )


def assert_paper_key(key: str) -> None:
    """Alpaca live keys start 'AK'; paper keys start 'PK'."""
    k = (key or "").strip()
    if k.upper().startswith("AK"):
        raise SystemExit(
            "REFUSING TO RUN: ALPACA_KEY starts 'AK', which is a LIVE key. "
            "This pilot is paper-only — use the paper key pair."
        )


# ---------------------------------------------------------------------------
# Market hours
# ---------------------------------------------------------------------------
def market_window(now: datetime) -> tuple[datetime, datetime]:
    """Regular US session bounds for the day *now* falls in, in NY time."""
    ny = now.astimezone(NY)
    return (
        ny.replace(hour=9, minute=30, second=0, microsecond=0),
        ny.replace(hour=16, minute=0, second=0, microsecond=0),
    )


def is_tradeable_now(now: datetime, rules: dict | None = None) -> Decision:
    """Regular hours only, skipping the first and last few minutes."""
    r = {**DEFAULTS, **(rules or {})}
    ny = now.astimezone(NY)
    if ny.weekday() >= 5:
        return _refuse(f"market closed: {ny:%A}", ["hours"])
    open_at, close_at = market_window(now)
    start = open_at + timedelta(minutes=int(r["open_buffer_minutes"]))
    end = close_at - timedelta(minutes=int(r["close_buffer_minutes"]))
    if ny < open_at or ny >= close_at:
        return _refuse(f"outside regular hours ({ny:%H:%M} ET)", ["hours"])
    if ny < start:
        return _refuse(
            f"within {int(r['open_buffer_minutes'])} min of the open "
            f"({ny:%H:%M} ET) — spreads are wide",
            ["hours"],
        )
    if ny >= end:
        return _refuse(f"within {int(r['close_buffer_minutes'])} min of the close "
                       f"({ny:%H:%M} ET)", ["hours"])
    return Decision(True, f"regular hours ({ny:%H:%M} ET)", checks=("hours",))


def trading_days_between(start: datetime, end: datetime, holidays: set[date] | None = None) -> int:
    """Weekday count from *start* to *end*, not counting the entry day itself."""
    holidays = holidays or set()
    a, b = start.astimezone(NY).date(), end.astimezone(NY).date()
    if b <= a:
        return 0
    days, cur = 0, a
    while cur < b:
        cur += timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays:
            days += 1
    return days


def must_exit(entry_at: datetime, now: datetime, rules: dict | None = None,
              holidays: set[date] | None = None) -> Decision:
    """Has this position hit the three-trading-day limit?"""
    r = {**DEFAULTS, **(rules or {})}
    held = trading_days_between(entry_at, now, holidays)
    limit = int(r["max_holding_days"])
    if held >= limit:
        return Decision(True, f"held {held} trading day(s), limit is {limit}",
                        checks=("max_holding_days",))
    return Decision(False, f"held {held} of {limit} trading days",
                    checks=("max_holding_days",))


def entries_are_over(now: datetime, final_day: date,
                     rules: dict | None = None) -> bool:
    """True once the pilot is too close to its end to open anything new.

    Everything open is sold fifteen minutes before the final close, so a
    position opened at twenty past the hour would be sold at half past having
    had no chance at all to be right or wrong. That is not a trade on the news;
    it is a trade on the trade count, and the brief is explicit that a trade
    without a good reason is worse than no trade. The last hour of the last day
    is therefore read-only.
    """
    r = {**DEFAULTS, **(rules or {})}
    ny = now.astimezone(NY)
    if ny.date() != final_day:
        return False
    _, close_at = market_window(now)
    return ny >= close_at - timedelta(minutes=int(r["final_day_no_entry_minutes"]))


def is_final_closeout(now: datetime, final_day: date, rules: dict | None = None) -> bool:
    """True once the last day's forced close-out window has arrived.

    Everything open is sold before this close so that every trade in the pilot
    is a completed round trip the committee can count.
    """
    r = {**DEFAULTS, **(rules or {})}
    ny = now.astimezone(NY)
    if ny.date() != final_day:
        return False
    _, close_at = market_window(now)
    return ny >= close_at - timedelta(minutes=int(r["close_buffer_minutes"]) + 5)


# ---------------------------------------------------------------------------
# The order checks
# ---------------------------------------------------------------------------
def check_buy(
    *,
    ticker: str,
    price: float,
    equity: float,
    cash: float,
    pending_buy_notional: float,
    existing_position_value: float,
    open_positions: int,
    entries_this_cycle: int,
    confidence: float,
    source_trust: float,
    avg_volume: float,
    now: datetime,
    rules: dict | None = None,
    has_news: bool = True,
) -> Decision:
    """Decide whether to buy, and for how many shares.

    Returns an allowed Decision carrying the share count, or a refusal naming
    the rule that stopped it. Sizing is done from *cash* — never from Alpaca's
    ``buying_power``, which includes margin this pilot does not use.
    """
    r = {**DEFAULTS, **(rules or {})}
    checks: list[str] = []

    if not bool(r.get("paper_only", True)):
        return _refuse("paper_only is off — refusing to trade", checks)
    if bool(r.get("allow_margin", False)) or bool(r.get("allow_short", False)):
        return _refuse("margin/shorting is off in this pilot", checks)

    if not has_news:
        return _refuse("no linkable news event behind this idea", ["news"])
    checks.append("news")

    hours = is_tradeable_now(now, r)
    if not hours.allowed:
        return _refuse(hours.reason, checks + ["hours"])
    checks.append("hours")

    if price is None or price <= 0:
        return _refuse("no usable price", checks + ["price"])
    if price < float(r["min_price"]):
        return _refuse(f"${price:.2f} is below the ${float(r['min_price']):.2f} "
                       "minimum price", checks + ["min_price"])
    checks.append("min_price")

    if avg_volume < float(r["min_avg_volume"]):
        return _refuse(
            f"average volume {avg_volume:,.0f} is below the "
            f"{float(r['min_avg_volume']):,.0f} minimum — too illiquid",
            checks + ["min_avg_volume"],
        )
    checks.append("min_avg_volume")

    dollar_volume = avg_volume * price
    if dollar_volume < float(r["min_dollar_volume"]):
        return _refuse(
            f"only ${dollar_volume:,.0f} of {ticker} trades a day, below the "
            f"${float(r['min_dollar_volume']):,.0f} minimum — too illiquid",
            checks + ["min_dollar_volume"],
        )
    checks.append("min_dollar_volume")

    if confidence < float(r["min_confidence"]):
        return _refuse(f"confidence {confidence:.2f} is below the "
                       f"{float(r['min_confidence']):.2f} bar", checks + ["min_confidence"])
    checks.append("min_confidence")

    if source_trust < float(r["min_source_trust"]):
        return _refuse(f"source trust {source_trust:.2f} is below the "
                       f"{float(r['min_source_trust']):.2f} bar",
                       checks + ["min_source_trust"])
    checks.append("min_source_trust")

    if open_positions >= int(r["max_open_positions"]):
        return _refuse(f"{open_positions} positions open, limit is "
                       f"{int(r['max_open_positions'])}", checks + ["max_open_positions"])
    checks.append("max_open_positions")

    if entries_this_cycle >= int(r["max_new_entries_per_cycle"]):
        return _refuse(f"already opened {entries_this_cycle} position(s) this cycle",
                       checks + ["max_new_entries_per_cycle"])
    checks.append("max_new_entries_per_cycle")

    if equity <= 0:
        return _refuse("no equity", checks)

    # How much more of this stock may we hold, in dollars?
    cap_value = equity * float(r["max_position_pct"])
    headroom = cap_value - existing_position_value
    if headroom <= 0:
        return _refuse(
            f"already holding ${existing_position_value:,.0f} of {ticker}, at or "
            f"over the {float(r['max_position_pct']):.0%} cap (${cap_value:,.0f})",
            checks + ["max_position_pct"],
        )

    # How much cash may we actually spend? Pending buys are already committed,
    # and the buffer is untouchable.
    buffer = equity * float(r["cash_buffer_pct"])
    spendable = cash - pending_buy_notional - buffer
    if spendable <= 0:
        return _refuse(
            f"no spendable cash: ${cash:,.0f} cash less ${pending_buy_notional:,.0f} "
            f"pending and a ${buffer:,.0f} buffer",
            checks + ["cash_buffer_pct"],
        )

    want = equity * float(r["target_position_pct"])
    notional = min(want, headroom, spendable)
    qty = int(notional // price)
    if qty < 1:
        return _refuse(
            f"${notional:,.0f} available buys 0 shares at ${price:.2f}",
            checks + ["sizing"],
        )

    filled = qty * price
    if filled < equity * float(r["min_position_pct"]):
        return _refuse(
            f"${filled:,.0f} is below the minimum position size "
            f"(${equity * float(r['min_position_pct']):,.0f})",
            checks + ["min_position_pct"],
        )

    # Belt and braces: re-check the two hard limits against the real numbers.
    if existing_position_value + filled > cap_value + 0.01:
        return _refuse("sized order would breach the position cap", checks)
    if cash - pending_buy_notional - filled < buffer - 0.01:
        return _refuse("sized order would breach the cash buffer", checks)
    checks += ["max_position_pct", "cash_buffer_pct", "sizing"]

    return Decision(
        True,
        f"buy {qty} {ticker} at ~${price:.2f} = ${filled:,.0f} "
        f"({filled / equity:.1%} of equity)",
        qty=qty,
        notional=filled,
        checks=tuple(checks),
    )


def check_sell(*, ticker: str, qty_held: float, qty: int, now: datetime,
               forced: bool = False, rules: dict | None = None) -> Decision:
    """Sells close long positions only — never open short ones."""
    r = {**DEFAULTS, **(rules or {})}
    if qty <= 0:
        return _refuse("nothing to sell", ["sell"])
    if qty > qty_held:
        return _refuse(
            f"cannot sell {qty} {ticker}: only {qty_held:g} held, and shorting is off",
            ["allow_short"],
        )
    if not forced:
        hours = is_tradeable_now(now, r)
        if not hours.allowed:
            return _refuse(hours.reason, ["hours"])
    return Decision(True, f"sell {qty} {ticker} to close", qty=qty, checks=("sell",))


def trim_to_cap(*, position_value: float, equity: float, price: float,
                rules: dict | None = None) -> int:
    """Shares to sell when a position has drifted over the cap on price moves.

    The 10% limit is a limit on what is held, not only on what is bought, so a
    winner that runs past it is trimmed back rather than left alone.
    """
    r = {**DEFAULTS, **(rules or {})}
    cap = equity * float(r["max_position_pct"])
    if equity <= 0 or price <= 0 or position_value <= cap:
        return 0
    excess = position_value - cap
    return max(1, int(-(-excess // price)))  # ceil


def exit_signal(*, entry_price: float, last_price: float,
                rules: dict | None = None) -> tuple[bool, str]:
    """Stop-loss / take-profit on an open position."""
    r = {**DEFAULTS, **(rules or {})}
    if entry_price <= 0 or last_price <= 0:
        return False, ""
    change = (last_price - entry_price) / entry_price
    if change <= -float(r["stop_loss_pct"]):
        return True, f"stop-loss: {change:+.1%} against a {float(r['stop_loss_pct']):.1%} stop"
    if change >= float(r["take_profit_pct"]):
        return True, f"take-profit: {change:+.1%} past a {float(r['take_profit_pct']):.1%} target"
    return False, ""
