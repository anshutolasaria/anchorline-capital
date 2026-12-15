"""The pilot's active rule set, and how an email is allowed to change it.

Karthik may email a change to the pilot's conditions and the system follows it
from then on. Three things stand between the email and the running system:

1. The sender must be the controller address, with SPF and DKIM passing
   (checked in ``inbox.py`` before anything here is called).
2. :func:`validate` accepts only the settings in ``guardrails.MUTABLE``, only
   within ``guardrails.BOUNDS``, and never the three immutable ones. The
   bounds are the committee's mandate: the 10% position cap and the three-day
   holding limit are ceilings, so an email can tighten them but not widen them.
3. Each accepted change is written as a NEW rules row with a new version
   number. Nothing is edited in place, so the report and the dashboard can
   always answer "which rules was this trade placed under?".
"""
from __future__ import annotations

import json

from .guardrails import BOUNDS, DEFAULTS, IMMUTABLE, MUTABLE


def validate(proposed: list[dict], current: dict) -> tuple[dict, list[dict], list[str]]:
    """Filter a proposed change down to what the mandate allows.

    Returns the new rule payload, the list of accepted changes, and the list of
    human-readable refusals (which go into the reply and the next report).
    """
    new = dict(current)
    accepted: list[dict] = []
    refused: list[str] = []

    for item in proposed or []:
        name = str(item.get("rule", "")).strip().lower()
        raw = item.get("value")

        if name in IMMUTABLE:
            refused.append(
                f"'{name}' can never be changed by email — it is what keeps this "
                f"pilot on paper, long-only and off margin. Left at "
                f"{current.get(name, DEFAULTS.get(name))}."
            )
            continue
        if name not in MUTABLE:
            refused.append(f"'{name}' is not a setting this pilot has. Ignored.")
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            refused.append(f"'{name}' was given a value I could not read ({raw!r}). Ignored.")
            continue

        lo, hi = BOUNDS[name]
        if value < lo or value > hi:
            clamped = min(max(value, lo), hi)
            refused.append(
                f"'{name}' was asked to be {_fmt(name, value)}, outside the range "
                f"the pilot's mandate allows ({_fmt(name, lo)} to {_fmt(name, hi)}). "
                f"Applied the nearest allowed value, {_fmt(name, clamped)}."
            )
            value = clamped

        if name in {"max_holding_days", "max_open_positions", "max_new_entries_per_cycle"}:
            value = int(round(value))

        if new.get(name) == value:
            continue
        accepted.append({
            "rule": name,
            "from": new.get(name, DEFAULTS.get(name)),
            "to": value,
            "quote": str(item.get("quote", ""))[:400],
            "interpretation": str(item.get("interpretation", ""))[:400],
        })
        new[name] = value

    # Keep the set internally consistent: a default size cannot exceed the cap.
    if new["target_position_pct"] > new["max_position_pct"]:
        accepted.append({
            "rule": "target_position_pct",
            "from": new["target_position_pct"],
            "to": new["max_position_pct"],
            "quote": "",
            "interpretation": "kept at or below the position cap",
        })
        new["target_position_pct"] = new["max_position_pct"]

    # The immutable three are re-asserted on every save, whatever arrived.
    for name in IMMUTABLE:
        new[name] = DEFAULTS[name]

    return new, accepted, refused


def _fmt(name: str, value: float) -> str:
    if name.endswith("_pct"):
        return f"{value:.1%}"
    if name in {"max_holding_days", "max_open_positions", "max_new_entries_per_cycle"}:
        return f"{int(value)}"
    if name == "min_price":
        return f"${value:,.2f}"
    if name == "min_avg_volume":
        return f"{value:,.0f}"
    return f"{value:g}"


def describe(changes: list[dict]) -> str:
    if not changes:
        return "no settings changed"
    return "; ".join(
        f"{c['rule']} {_fmt(c['rule'], float(c['from']))} → {_fmt(c['rule'], float(c['to']))}"
        for c in changes
    )


def save(conn, payload: dict, changes: list[dict], summary: str,
         origin: str, email_id: int | None = None) -> int:
    """Write a new version. Previous versions stay readable, marked inactive."""
    conn.execute("UPDATE rules SET active = FALSE WHERE active")
    row = conn.execute(
        "INSERT INTO rules (payload, changes, summary, origin, email_id, active) "
        "VALUES (%s, %s, %s, %s, %s, TRUE) RETURNING version",
        (json.dumps(payload), json.dumps(changes), summary[:2000], origin, email_id),
    ).fetchone()
    return row["version"]


def history(conn, limit: int = 50) -> list[dict]:
    return conn.execute(
        "SELECT version, summary, changes, origin, created_at, active "
        "FROM rules ORDER BY version DESC LIMIT %s", (limit,)
    ).fetchall()
