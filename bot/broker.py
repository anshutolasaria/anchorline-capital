"""Alpaca, paper only.

Every entry point here goes through :func:`client`, which refuses to hand back
a trading client unless the key, the endpoint and the account itself all say
paper. There is no code path in this package that can reach the live host:
``paper=True`` is hardcoded, the live hostname appears nowhere, and
``tests/test_readonly.py`` greps the source to prove both.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestQuoteRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOrdersRequest, MarketOrderRequest

from . import guardrails
from .config import PAPER_TRADING_HOST, settings


def client() -> TradingClient:
    """A paper trading client, or an exit.

    Three independent checks, all of which must pass: the key looks like a
    paper key, the host is the paper host, and the account number is a paper
    account number.
    """
    s = settings()
    s.require("alpaca_key", "alpaca_secret")
    guardrails.assert_paper_key(s.alpaca_key)
    guardrails.assert_paper_endpoint(PAPER_TRADING_HOST)
    c = TradingClient(s.alpaca_key, s.alpaca_secret, paper=True)
    acct = c.get_account()
    guardrails.assert_paper_account(
        {"account_number": str(acct.account_number), "status": str(acct.status)}
    )
    return c


def data_client() -> StockHistoricalDataClient:
    s = settings()
    return StockHistoricalDataClient(s.alpaca_key, s.alpaca_secret)


@dataclass
class AccountState:
    equity: float
    cash: float
    long_value: float
    pending_buy_notional: float
    positions: dict[str, dict]
    is_open: bool
    next_close: datetime | None


def account_state(c: TradingClient) -> AccountState:
    """Everything the guardrails need, read fresh from the broker.

    ``cash`` is the real cash balance, not ``buying_power``: this pilot does
    not use margin, so buying power (which is 2x cash on a margin account) is
    exactly the number that must never be used for sizing.
    """
    a = c.get_account()
    positions = {}
    for p in c.get_all_positions():
        positions[p.symbol] = {
            "symbol": p.symbol,
            "qty": float(p.qty),
            "avg_entry_price": float(p.avg_entry_price),
            "market_value": float(p.market_value or 0),
            "current_price": float(p.current_price or 0),
            "unrealized_pl": float(p.unrealized_pl or 0),
            "unrealized_plpc": float(p.unrealized_plpc or 0),
        }

    pending = 0.0
    for o in c.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=200)):
        if o.side == OrderSide.BUY:
            qty = float(o.qty or 0)
            px = float(o.limit_price or o.notional or 0) or 0.0
            if px == 0 and o.symbol in positions:
                px = positions[o.symbol]["current_price"]
            pending += qty * px if qty else float(o.notional or 0)

    clock = c.get_clock()
    return AccountState(
        equity=float(a.equity),
        cash=float(a.cash),
        long_value=float(a.long_market_value or 0),
        pending_buy_notional=pending,
        positions=positions,
        is_open=bool(clock.is_open),
        next_close=clock.next_close,
    )


# A quote wider than this is not telling us what the stock is worth.
MAX_SPREAD = 0.02


def latest_prices(symbols: list[str]) -> dict[str, float]:
    """Mid price per symbol, from the latest quote."""
    if not symbols:
        return {}
    dc = data_client()
    out: dict[str, float] = {}
    try:
        quotes = dc.get_stock_latest_quote(
            StockLatestQuoteRequest(symbol_or_symbols=symbols)
        )
    except Exception:
        return out
    for sym, q in quotes.items():
        bid, ask = float(q.bid_price or 0), float(q.ask_price or 0)
        if bid <= 0 or ask <= 0 or ask < bid:
            # Half a quote is not a price. Say nothing rather than guess.
            continue
        mid = (bid + ask) / 2
        if (ask - bid) / mid > MAX_SPREAD:
            # On the free feed a thinly quoted name can show a bid and an ask
            # several percent apart, and their midpoint is a number no trade
            # would ever happen at. Two stop-losses fired on exactly that on
            # 2026-12-15 -- "down 6.5%" on a stock that sold a minute later
            # within a tenth of a percent of where it was bought. A quote this
            # wide is not information, so it is not returned.
            continue
        out[sym] = mid
    return out


def liquidity(symbols: list[str], days: int = 10) -> dict[str, dict]:
    """Average daily volume and last close, used for the liquidity screen."""
    if not symbols:
        return {}
    dc = data_client()
    end = datetime.now(timezone.utc) - timedelta(minutes=20)  # free tier delay
    start = end - timedelta(days=days * 2 + 5)
    out: dict[str, dict] = {}
    try:
        bars = dc.get_stock_bars(
            StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Day,
                             start=start, end=end)
        )
    except Exception:
        return out
    data = getattr(bars, "data", {}) or {}
    for sym, rows in data.items():
        rows = list(rows)[-days:]
        if not rows:
            continue
        out[sym] = {
            "avg_volume": sum(float(b.volume) for b in rows) / len(rows),
            "last_close": float(rows[-1].close),
            "bars": len(rows),
        }
    return out


def tradable(c: TradingClient, symbol: str) -> dict | None:
    """Is this a real, tradable, non-fractional-only US equity?"""
    try:
        a = c.get_asset(symbol)
    except Exception:
        return None
    if not a.tradable:
        return None
    return {
        "symbol": a.symbol,
        "exchange": str(a.exchange),
        "shortable": bool(a.shortable),
        "fractionable": bool(a.fractionable),
        "name": a.name,
    }


def submit_buy(c: TradingClient, symbol: str, qty: int) -> dict:
    """A plain market buy, day order. Long only — this is the only buy path."""
    if qty <= 0:
        raise ValueError("refusing to submit a non-positive quantity")
    o = c.submit_order(
        MarketOrderRequest(symbol=symbol, qty=qty, side=OrderSide.BUY,
                           time_in_force=TimeInForce.DAY)
    )
    return _order_dict(o)


def submit_sell(c: TradingClient, symbol: str, qty: int) -> dict:
    """A plain market sell to close. Never opens a short: the caller has already
    checked the held quantity through ``guardrails.check_sell``."""
    if qty <= 0:
        raise ValueError("refusing to submit a non-positive quantity")
    o = c.submit_order(
        MarketOrderRequest(symbol=symbol, qty=qty, side=OrderSide.SELL,
                           time_in_force=TimeInForce.DAY)
    )
    return _order_dict(o)


def _order_dict(o) -> dict:
    return {
        "id": str(o.id),
        "symbol": o.symbol,
        "qty": float(o.qty or 0),
        "side": str(o.side).split(".")[-1].lower(),
        "status": str(o.status).split(".")[-1].lower(),
        "filled_qty": float(o.filled_qty or 0),
        "filled_avg_price": float(o.filled_avg_price) if o.filled_avg_price else None,
        "submitted_at": o.submitted_at,
    }


def order(c: TradingClient, order_id: str) -> dict:
    return _order_dict(c.get_order_by_id(order_id))


def await_fill(c: TradingClient, order_id: str, seconds: int = 25) -> dict:
    """Poll briefly for a fill so the report can quote a real entry price."""
    import time

    last = order(c, order_id)
    for _ in range(seconds):
        if last["status"] in {"filled", "canceled", "rejected", "expired"}:
            return last
        time.sleep(1)
        last = order(c, order_id)
    return last


def closed_orders(c: TradingClient, since: datetime) -> list[dict]:
    reqs = GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=since, limit=500)
    return [_order_dict(o) for o in c.get_orders(reqs)]
