"""How far to trust each source, learned from what its ideas actually did.

Each source carries a Beta(alpha, beta) posterior over "a trade from this
source closes in profit". Everything starts at Beta(2, 2) — a mean of 0.5,
weak enough that a handful of results move it, strong enough that one lucky
trade does not send a source to 0.9.

After a position closes, :func:`update_from_trade` adds the outcome, weighted
by how big the move was, so a source that keeps leading the system into small
losses fades faster than one that is merely flat. Every change is written to
``source_trust_history`` with its reason, which is what the dashboard plots.

The score feeds straight back into the entry decision: ``min_source_trust`` in
the guardrails refuses an idea from a source that has earned too little.
"""
from __future__ import annotations

PRIOR_ALPHA = 2.0
PRIOR_BETA = 2.0
MAX_WEIGHT = 2.0


def score(alpha: float, beta: float) -> float:
    """Posterior mean of Beta(alpha, beta)."""
    total = alpha + beta
    return alpha / total if total > 0 else 0.5


def weight_for(pnl_pct: float) -> float:
    """How much one result counts.

    A 0.5% wobble is mostly noise and barely moves the score; a 5% move is a
    real signal about whether the source saw something. Capped so that one
    outlier cannot dominate.
    """
    magnitude = abs(pnl_pct)
    return max(0.25, min(MAX_WEIGHT, magnitude / 0.02))


def ensure(conn, source: str) -> dict:
    row = conn.execute(
        "SELECT * FROM source_trust WHERE source = %s", (source,)
    ).fetchone()
    if row:
        return row
    conn.execute(
        "INSERT INTO source_trust (source, alpha, beta, score) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (source) DO NOTHING",
        (source, PRIOR_ALPHA, PRIOR_BETA, score(PRIOR_ALPHA, PRIOR_BETA)),
    )
    conn.execute(
        "INSERT INTO source_trust_history (source, score, alpha, beta, reason) "
        "VALUES (%s, %s, %s, %s, %s)",
        (source, score(PRIOR_ALPHA, PRIOR_BETA), PRIOR_ALPHA, PRIOR_BETA,
         "opening prior Beta(2, 2) — no evidence yet"),
    )
    return conn.execute(
        "SELECT * FROM source_trust WHERE source = %s", (source,)
    ).fetchone()


def get(conn, source: str) -> float:
    return float(ensure(conn, source)["score"])


def all_scores(conn) -> dict[str, float]:
    return {
        r["source"]: float(r["score"])
        for r in conn.execute("SELECT source, score FROM source_trust").fetchall()
    }


def update_from_trade(conn, source: str, pnl_pct: float, trade_id: int | None = None) -> dict:
    """Fold one closed trade into the source's posterior."""
    row = ensure(conn, source)
    alpha, beta = float(row["alpha"]), float(row["beta"])
    w = weight_for(pnl_pct)
    won = pnl_pct > 0
    if won:
        alpha += w
    else:
        beta += w
    new = score(alpha, beta)
    conn.execute(
        """UPDATE source_trust
           SET alpha=%s, beta=%s, score=%s,
               wins = wins + %s, losses = losses + %s, updated_at = now()
         WHERE source=%s""",
        (alpha, beta, new, 1 if won else 0, 0 if won else 1, source),
    )
    reason = (
        f"trade closed {pnl_pct:+.2%} — {'win' if won else 'loss'} "
        f"counted with weight {w:.2f}; score {float(row['score']):.3f} → {new:.3f}"
    )
    conn.execute(
        "INSERT INTO source_trust_history (source, score, alpha, beta, reason, trade_id) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (source, new, alpha, beta, reason, trade_id),
    )
    return {"source": source, "score": new, "alpha": alpha, "beta": beta, "reason": reason}
