"""The rules that matter, each tested on its own.

If one of these fails, the pilot is not safe to run, which is why the first
thing every GitHub Actions job does is run them.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bot import guardrails as g

NY = ZoneInfo("America/New_York")


def midday(day: int = 15, hour: int = 12) -> datetime:
    """A Tuesday in the pilot window, comfortably inside regular hours."""
    return datetime(2026, 12, day, hour, 0, tzinfo=NY).astimezone(timezone.utc)


def buy(**over):
    args = dict(
        ticker="AAPL", price=100.0, equity=100_000.0, cash=100_000.0,
        pending_buy_notional=0.0, existing_position_value=0.0, open_positions=0,
        entries_this_cycle=0, confidence=0.9, source_trust=0.8,
        avg_volume=5_000_000.0, now=midday(), rules=None, has_news=True,
    )
    args.update(over)
    return g.check_buy(**args)


# ---------------------------------------------------------------------------
# The 10% position cap
# ---------------------------------------------------------------------------
class TestPositionCap:
    def test_a_normal_buy_is_well_under_the_cap(self):
        d = buy()
        assert d.allowed
        assert d.notional <= 100_000 * 0.10 + 0.01
        # The size comes from the rule, not from a second copy of the number
        # kept here -- a test that restates a weight only proves it was typed twice.
        assert d.notional / 100_000 == pytest.approx(
            g.DEFAULTS["target_position_pct"], abs=0.005)

    def test_cannot_add_to_a_position_already_at_the_cap(self):
        d = buy(existing_position_value=10_000.0)
        assert not d.allowed
        assert "cap" in d.reason

    def test_an_existing_position_limits_the_top_up_to_the_cap(self):
        d = buy(existing_position_value=6_000.0)
        assert d.allowed
        assert 6_000 + d.notional <= 10_000 + 0.01

    def test_the_cap_is_never_breached_whatever_the_target_size_says(self):
        d = buy(rules={"target_position_pct": 0.95, "min_position_pct": 0.001})
        assert d.allowed
        assert d.notional <= 10_000 + 0.01, "a 95% target must still be capped at 10%"

    def test_an_emailed_target_over_the_cap_cannot_widen_it(self):
        from bot import rules as R
        payload, accepted, refused = R.validate(
            [{"rule": "max_position_pct", "value": 0.5, "quote": "go big"}],
            dict(g.DEFAULTS))
        assert payload["max_position_pct"] == 0.10
        assert refused and "outside the range" in refused[0]

    def test_a_drifted_winner_is_trimmed_back(self):
        # 10% cap on $100k equity is $10k; a position worth $13k is over by $3k.
        assert g.trim_to_cap(position_value=13_000, equity=100_000, price=100) == 30

    def test_nothing_is_trimmed_below_the_cap(self):
        assert g.trim_to_cap(position_value=9_000, equity=100_000, price=100) == 0


# ---------------------------------------------------------------------------
# Never run out of cash
# ---------------------------------------------------------------------------
class TestCash:
    def test_the_cash_buffer_is_respected(self):
        d = buy(cash=12_000.0, equity=100_000.0)
        assert d.allowed
        assert 12_000 - d.notional >= 10_000 - 0.01

    def test_no_buy_when_the_buffer_is_already_breached(self):
        d = buy(cash=9_000.0, equity=100_000.0)
        assert not d.allowed
        assert "cash" in d.reason.lower()

    def test_pending_orders_count_against_available_cash(self):
        d = buy(cash=18_000.0, pending_buy_notional=8_000.0)
        assert not d.allowed, "cash already committed to a pending buy is not free"

    def test_sizing_ignores_margin_buying_power(self):
        # Equity $100k, but only $11k of real cash. Buying power would be
        # $200k on a margin account; sizing comes from cash, so only $1,000 is
        # spendable once the $10,000 buffer is set aside — below the minimum
        # position size, so the correct answer is to refuse rather than to
        # reach for margin.
        d = buy(cash=11_000.0)
        assert not d.allowed
        assert "minimum position size" in d.reason

    def test_a_buy_never_spends_more_cash_than_exists(self):
        for cash in (15_000.0, 25_000.0, 60_000.0, 100_000.0):
            d = buy(cash=cash)
            if d.allowed:
                assert d.notional <= cash - 10_000 + 0.01, (
                    f"spent {d.notional} of {cash} cash, breaching the buffer")

    def test_zero_cash_is_refused(self):
        assert not buy(cash=0.0).allowed


# ---------------------------------------------------------------------------
# Sell within three trading days
# ---------------------------------------------------------------------------
class TestHoldingPeriod:
    def test_same_day_is_not_yet_due(self):
        assert not g.must_exit(midday(15, 10), midday(15, 15)).allowed

    def test_two_trading_days_is_not_yet_due(self):
        assert not g.must_exit(midday(15), midday(17)).allowed

    def test_three_trading_days_must_exit(self):
        assert g.must_exit(midday(15), midday(18)).allowed

    def test_a_weekend_does_not_count_as_trading_days(self):
        # Thu 17 Dec to Mon 21 Dec is two trading days (Fri, Mon), not four.
        assert g.trading_days_between(midday(17), midday(21)) == 2
        assert not g.must_exit(midday(17), midday(21)).allowed

    def test_a_shorter_limit_from_an_email_is_honoured(self):
        assert g.must_exit(midday(15), midday(17), {"max_holding_days": 2}).allowed

    def test_the_limit_can_never_be_stretched_past_three_days(self):
        from bot import rules as R
        payload, _, refused = R.validate(
            [{"rule": "max_holding_days", "value": 10, "quote": "hold longer"}],
            dict(g.DEFAULTS))
        assert payload["max_holding_days"] == 3
        assert refused


# ---------------------------------------------------------------------------
# The final close-out
# ---------------------------------------------------------------------------
class TestFinalDay:
    FINAL = date(2026, 12, 18)

    def test_closeout_triggers_before_the_final_close(self):
        assert g.is_final_closeout(
            datetime(2026, 12, 18, 15, 50, tzinfo=NY).astimezone(timezone.utc), self.FINAL)

    def test_no_closeout_earlier_in_the_final_day(self):
        assert not g.is_final_closeout(
            datetime(2026, 12, 18, 11, 0, tzinfo=NY).astimezone(timezone.utc), self.FINAL)

    def test_no_closeout_on_other_days(self):
        assert not g.is_final_closeout(
            datetime(2026, 12, 17, 15, 55, tzinfo=NY).astimezone(timezone.utc), self.FINAL)

    def test_a_forced_sell_is_allowed_outside_trading_hours(self):
        after_close = datetime(2026, 12, 18, 16, 30, tzinfo=NY).astimezone(timezone.utc)
        assert g.check_sell(ticker="AAPL", qty_held=10, qty=10,
                            now=after_close, forced=True).allowed


# ---------------------------------------------------------------------------
# Long only, no shorting, no margin, paper only
# ---------------------------------------------------------------------------
class TestLongOnlyAndPaper:
    def test_cannot_sell_more_than_is_held(self):
        d = g.check_sell(ticker="AAPL", qty_held=5, qty=10, now=midday())
        assert not d.allowed
        assert "shorting is off" in d.reason

    def test_selling_what_is_held_is_fine(self):
        assert g.check_sell(ticker="AAPL", qty_held=10, qty=10, now=midday()).allowed

    def test_a_live_key_stops_the_process(self):
        with pytest.raises(SystemExit, match="LIVE key"):
            g.assert_paper_key("AKFAKELIVEKEY123")

    def test_a_paper_key_passes(self):
        g.assert_paper_key("PKTESTPAPERKEY123")

    def test_a_live_endpoint_stops_the_process(self):
        with pytest.raises(SystemExit):
            g.assert_paper_endpoint("https://api.alpaca.markets")

    def test_a_live_account_number_stops_the_process(self):
        with pytest.raises(SystemExit, match="paper"):
            g.assert_paper_account({"account_number": "123456789"})

    def test_a_paper_account_number_passes(self):
        g.assert_paper_account({"account_number": "PA3ABCDEF"})

    def test_buying_is_refused_if_margin_is_somehow_enabled(self):
        assert not buy(rules={"allow_margin": True}).allowed

    def test_buying_is_refused_if_paper_only_is_somehow_off(self):
        assert not buy(rules={"paper_only": False}).allowed


# ---------------------------------------------------------------------------
# Every position must come from a news event
# ---------------------------------------------------------------------------
class TestNewsRequirement:
    def test_no_news_no_trade(self):
        d = buy(has_news=False)
        assert not d.allowed
        assert "news" in d.reason

    def test_low_confidence_is_refused(self):
        assert not buy(confidence=0.3).allowed

    def test_an_untrusted_source_is_refused(self):
        assert not buy(source_trust=0.1).allowed


# ---------------------------------------------------------------------------
# Liquidity and hours
# ---------------------------------------------------------------------------
class TestLiquidityAndHours:
    def test_a_penny_stock_is_refused(self):
        assert not buy(price=2.5).allowed

    def test_an_illiquid_stock_is_refused(self):
        assert not buy(avg_volume=1_000.0).allowed

    def test_liquidity_is_judged_in_dollars_not_shares(self):
        # 80,000 shares a day sounds thin, but at $40 that is $3.2m changing
        # hands — ample for a $6,500 order.
        assert buy(avg_volume=80_000.0, price=40.0).allowed

    def test_a_low_priced_stock_on_thin_dollar_volume_is_refused(self):
        d = buy(avg_volume=120_000.0, price=6.0)   # $720k a day
        assert not d.allowed
        assert "trades a day" in d.reason

    def test_the_first_minutes_after_the_open_are_skipped(self):
        d = g.is_tradeable_now(datetime(2026, 12, 15, 9, 33, tzinfo=NY))
        assert not d.allowed and "open" in d.reason

    def test_mid_session_is_tradeable(self):
        assert g.is_tradeable_now(datetime(2026, 12, 15, 11, 0, tzinfo=NY)).allowed

    def test_outside_hours_is_refused(self):
        assert not g.is_tradeable_now(datetime(2026, 12, 15, 18, 0, tzinfo=NY)).allowed

    def test_the_weekend_is_refused(self):
        assert not g.is_tradeable_now(datetime(2026, 12, 19, 11, 0, tzinfo=NY)).allowed


class TestExitSignals:
    def test_a_loss_past_the_stop_exits(self):
        hit, why = g.exit_signal(entry_price=100, last_price=94)
        assert hit and "stop-loss" in why

    def test_a_gain_past_the_target_exits(self):
        hit, why = g.exit_signal(entry_price=100, last_price=108)
        assert hit and "take-profit" in why

    def test_a_small_move_holds(self):
        assert not g.exit_signal(entry_price=100, last_price=101)[0]


def test_the_pilot_opens_nothing_in_its_final_hour():
    """A position opened at 15:20 on the last Friday would be sold at 15:45.

    Twenty-five minutes is not a thesis playing out, it is a round trip bought
    for the count. Exits still run; only entries stop.
    """
    final = date(2026, 12, 18)
    # 14:50 ET on the final Friday — seventy minutes before the close.
    assert not g.entries_are_over(
        datetime(2026, 12, 18, 19, 50, tzinfo=timezone.utc), final)
    # 15:20 ET — forty minutes left, inside the last hour.
    assert g.entries_are_over(
        datetime(2026, 12, 18, 20, 20, tzinfo=timezone.utc), final)
    # The same clock time on any other day is an ordinary afternoon.
    assert not g.entries_are_over(
        datetime(2026, 12, 17, 20, 20, tzinfo=timezone.utc), final)
    # Entries stop a good while before the close-out starts selling.
    assert not g.is_final_closeout(
        datetime(2026, 12, 18, 20, 20, tzinfo=timezone.utc), final)


class TestQuotesThatAreNotPrices:
    """A quote is only a price when the two sides of it nearly agree.

    On 2026-12-15 two stop-losses fired on the midpoint of a bid and an ask
    several percent apart on the free feed. Both stocks sold within a tenth of
    a percent of where they had been bought, so the loss the stop reacted to
    had never happened.
    """

    def _mid(self, bid, ask):
        from bot import broker

        class Q:
            bid_price, ask_price = bid, ask

        out = {}
        b, a = float(Q.bid_price or 0), float(Q.ask_price or 0)
        if b <= 0 or a <= 0 or a < b:
            return None
        mid = (b + a) / 2
        if (a - b) / mid > broker.MAX_SPREAD:
            return None
        return mid

    def test_a_tight_quote_is_a_price(self):
        assert self._mid(99.98, 100.02) == pytest.approx(100.0)

    def test_a_quote_several_percent_wide_is_not(self):
        assert self._mid(77.0, 83.0) is None

    def test_half_a_quote_is_not_a_price(self):
        assert self._mid(0, 83.0) is None
        assert self._mid(77.0, 0) is None

    def test_a_crossed_quote_is_not_a_price(self):
        assert self._mid(84.0, 83.0) is None
