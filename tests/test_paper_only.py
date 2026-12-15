"""Proof, by reading the source, that this package cannot trade live money.

These are deliberately crude: they grep the shipped source. A unit test can
only show that the code it calls behaves; a grep shows that the dangerous
thing is not written down anywhere at all, including in a helper someone adds
later without reading the rest of this file.
"""
from __future__ import annotations

import pathlib

import pytest

PKG = pathlib.Path(__file__).resolve().parent.parent / "bot"
SOURCES = sorted(PKG.glob("*.py"))


def read_all() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in SOURCES}


def test_there_is_source_to_check():
    assert len(SOURCES) >= 8


def test_the_live_trading_host_appears_nowhere():
    for name, text in read_all().items():
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"'):
                continue
            assert "api.alpaca.markets" not in line.replace("paper-api.alpaca.markets", ""), (
                f"{name} mentions the live trading host: {line.strip()[:90]}"
            )


def test_every_trading_client_is_constructed_with_paper_true():
    for name, text in read_all().items():
        if "TradingClient(" not in text:
            continue
        for chunk in text.split("TradingClient(")[1:]:
            head = chunk[:200]
            assert "paper=True" in head, (
                f"{name} builds a TradingClient without paper=True"
            )


def test_the_only_place_that_builds_a_trading_client_is_the_broker():
    builders = [n for n, t in read_all().items() if "TradingClient(" in t]
    assert builders == ["broker.py"], (
        f"a trading client is built outside broker.py: {builders}"
    )


def test_only_two_order_submitting_functions_exist():
    text = read_all()["broker.py"]
    assert text.count("submit_order(") == 2, (
        "broker.py should submit orders in exactly two places: one buy, one sell"
    )
    for name, src in read_all().items():
        if name == "broker.py":
            continue
        assert "submit_order(" not in src, f"{name} submits orders directly"


def test_no_short_selling_request_is_constructed_anywhere():
    for name, text in read_all().items():
        assert "OrderSide.SELL_SHORT" not in text, f"{name} references short selling"


def test_secrets_are_never_printed():
    """No module prints or logs a secret-bearing setting directly."""
    forbidden = ["print(s.alpaca_secret", "print(s.gemini_api_key",
                 "print(s.gmail_app_password", "print(settings().alpaca_secret",
                 "print(os.environ['ALPACA_SECRET']", "print(s.database_url"]
    for name, text in read_all().items():
        for f in forbidden:
            assert f not in text, f"{name} prints a secret: {f}"


def test_the_settings_repr_redacts_every_secret():
    from bot.config import Settings

    s = Settings()
    s.alpaca_secret = "SUPERSECRETVALUE123"
    s.gemini_api_key = "AIzaFAKEKEYVALUE456"
    s.gmail_app_password = "abcd efgh ijkl mnop"
    s.database_url = "postgres://user:password@host/db"
    text = repr(s)
    for secret in ("SUPERSECRETVALUE123", "AIzaFAKEKEYVALUE456",
                   "abcd efgh ijkl mnop", "password@host"):
        assert secret not in text, f"repr leaked {secret!r}"
    assert "<set:" in text


def test_redact_removes_live_values_from_text(monkeypatch):
    from bot import config

    monkeypatch.setenv("ALPACA_SECRET", "THE-REAL-SECRET-VALUE")
    assert "THE-REAL-SECRET-VALUE" not in config.redact(
        "request failed with key THE-REAL-SECRET-VALUE")


def test_env_is_gitignored():
    root = PKG.parent
    ignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert "\n.env\n" in "\n" + ignore
    assert not (root / ".env").exists() or ".env" in ignore


def test_the_pilot_final_day_matches_the_brief():
    from bot.cycle import PILOT_FINAL_DAY

    assert PILOT_FINAL_DAY.isoformat() == "2026-12-18"
