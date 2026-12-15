"""Settings, loaded from the environment only.

Secrets live in .env (gitignored) locally and in GitHub / Vercel secrets in CI.
Nothing here is ever printed: ``repr`` on a Settings object redacts every secret,
and :func:`redact` is used anywhere a value might reach a log.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is optional at runtime (GitHub Actions injects real env vars)
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:  # pragma: no cover - dotenv missing is fine in CI
    pass

# Alpaca's paper endpoint. The live endpoint must never appear in this codebase;
# tests/test_guardrails.py greps the source to prove it does not.
PAPER_TRADING_HOST = "https://paper-api.alpaca.markets"
DATA_HOST = "https://data.alpaca.markets"

SECRET_KEYS = {
    "ALPACA_SECRET",
    "GEMINI_API_KEY",
    "GMAIL_APP_PASSWORD",
    "DATABASE_URL",
    "ALPACA_KEY",
}


def redact(text: str) -> str:
    """Replace any secret value that appears in *text* with ``***``."""
    out = str(text)
    for key in SECRET_KEYS:
        value = os.environ.get(key)
        if value and len(value) >= 8:
            out = out.replace(value, f"***{key}_REDACTED***")
    return out


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default or "")
    if required and not value.strip():
        raise RuntimeError(
            f"{name} is not set. Add it to .env locally, or to the GitHub Actions "
            f"secrets for this repository. Never paste it into a chat or a file "
            f"that is committed."
        )
    return value.strip()


@dataclass
class Settings:
    alpaca_key: str = field(default_factory=lambda: _env("ALPACA_KEY"))
    alpaca_secret: str = field(default_factory=lambda: _env("ALPACA_SECRET"))
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(
        default_factory=lambda: _env("GEMINI_MODEL", "gemini-3.1-flash-lite")
    )
    gmail_address: str = field(default_factory=lambda: _env("GMAIL_ADDRESS"))
    gmail_app_password: str = field(default_factory=lambda: _env("GMAIL_APP_PASSWORD"))
    report_to: str = field(
        default_factory=lambda: _env("REPORT_TO", "squad_1@pg27.mesaschool.co")
    )
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL"))
    sec_user_agent: str = field(default_factory=lambda: _env("SEC_USER_AGENT"))
    dashboard_url: str = field(
        default_factory=lambda: _env("DASHBOARD_URL", "https://anchorline-capital.vercel.app")
    )

    # The one address whose instructions may change the pilot's conditions.
    controller_address: str = field(
        default_factory=lambda: _env("CONTROLLER_ADDRESS", "squad_1@pg27.mesaschool.co")
    )

    def require(self, *names: str) -> None:
        """Raise unless every named setting has a value."""
        missing = [n for n in names if not getattr(self, n, "")]
        if missing:
            raise RuntimeError(
                "Missing required settings: "
                + ", ".join(sorted(n.upper() for n in missing))
            )

    def __repr__(self) -> str:  # never leak a secret through a traceback
        def show(name: str, value: str) -> str:
            if not value:
                return f"{name}=<unset>"
            if name in {"alpaca_secret", "gemini_api_key", "gmail_app_password",
                        "database_url", "alpaca_key"}:
                return f"{name}=<set:{len(value)} chars>"
            return f"{name}={value!r}"

        inner = ", ".join(show(k, str(v)) for k, v in self.__dict__.items())
        return f"Settings({inner})"

    __str__ = __repr__


def settings() -> Settings:
    return Settings()
