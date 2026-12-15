"""The shared Postgres store.

The bot writes here and the dashboard reads from here, so this file is the one
definition of what the pilot remembers. Everything the committee might want to
check later is persisted: the article behind each trade, the model's reasoning,
every refusal, every rule change, every email, every run.

Design notes:
* ``schema()`` is idempotent — every run can call ``init()`` safely.
* Runs take an advisory lock (``with_lock``) so a late or duplicated GitHub
  Actions run cannot place the same order twice.
* Trades carry the article id and the source, which is what lets the trust
  scores be updated from realised P&L after a position closes.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

from . import config  # noqa: F401  (importing it loads .env)

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id            BIGSERIAL PRIMARY KEY,
    content_hash  TEXT UNIQUE NOT NULL,
    source        TEXT NOT NULL,
    url           TEXT,
    headline      TEXT NOT NULL,
    summary       TEXT,
    symbols       TEXT[],
    published_at  TIMESTAMPTZ,
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS analyses (
    id            BIGSERIAL PRIMARY KEY,
    article_id    BIGINT REFERENCES articles(id),
    ticker        TEXT,
    direction     TEXT NOT NULL,
    confidence    DOUBLE PRECISION,
    holding_days  INTEGER,
    reason        TEXT,
    thesis        TEXT,
    entry_plan    TEXT,
    exit_plan     TEXT,
    model         TEXT,
    acted_on      BOOLEAN NOT NULL DEFAULT FALSE,
    refused_why   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE IF EXISTS analyses ADD COLUMN IF NOT EXISTS thesis TEXT;
ALTER TABLE IF EXISTS analyses ADD COLUMN IF NOT EXISTS entry_plan TEXT;
ALTER TABLE IF EXISTS analyses ADD COLUMN IF NOT EXISTS exit_plan TEXT;

CREATE TABLE IF NOT EXISTS trades (
    id              BIGSERIAL PRIMARY KEY,
    ticker          TEXT NOT NULL,
    qty             DOUBLE PRECISION NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',
    entry_order_id  TEXT,
    entry_price     DOUBLE PRECISION,
    entry_at        TIMESTAMPTZ,
    exit_order_id   TEXT,
    exit_price      DOUBLE PRECISION,
    exit_at         TIMESTAMPTZ,
    pnl             DOUBLE PRECISION,
    pnl_pct         DOUBLE PRECISION,
    exit_reason     TEXT,
    reason          TEXT NOT NULL,
    thesis          TEXT,
    entry_plan      TEXT,
    exit_plan       TEXT,
    confidence      DOUBLE PRECISION,
    source          TEXT,
    article_id      BIGINT REFERENCES articles(id),
    analysis_id     BIGINT REFERENCES analyses(id),
    deadline_at     TIMESTAMPTZ,
    rules_version   INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS trades_status_idx ON trades(status);
CREATE INDEX IF NOT EXISTS analyses_pending_idx
    ON analyses(acted_on, direction, confidence);
CREATE INDEX IF NOT EXISTS trades_ticker_idx ON trades(ticker);

CREATE TABLE IF NOT EXISTS source_trust (
    source      TEXT PRIMARY KEY,
    alpha       DOUBLE PRECISION NOT NULL DEFAULT 2.0,
    beta        DOUBLE PRECISION NOT NULL DEFAULT 2.0,
    score       DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    wins        INTEGER NOT NULL DEFAULT 0,
    losses      INTEGER NOT NULL DEFAULT 0,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS source_trust_history (
    id          BIGSERIAL PRIMARY KEY,
    source      TEXT NOT NULL,
    score       DOUBLE PRECISION NOT NULL,
    alpha       DOUBLE PRECISION NOT NULL,
    beta        DOUBLE PRECISION NOT NULL,
    reason      TEXT,
    trade_id    BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rules (
    version       SERIAL PRIMARY KEY,
    payload       JSONB NOT NULL,
    changes       JSONB,
    summary       TEXT,
    origin        TEXT NOT NULL DEFAULT 'default',
    email_id      BIGINT,
    active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS inbound_emails (
    id            BIGSERIAL PRIMARY KEY,
    message_id    TEXT UNIQUE,
    from_addr     TEXT,
    subject       TEXT,
    received_at   TIMESTAMPTZ,
    spf_pass      BOOLEAN,
    dkim_pass     BOOLEAN,
    authentic     BOOLEAN NOT NULL DEFAULT FALSE,
    classification TEXT,
    action_taken  TEXT,
    body_excerpt  TEXT,
    flags         TEXT[],
    replied       BOOLEAN NOT NULL DEFAULT FALSE,
    processed_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS runs (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'running',
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ,
    detail       JSONB,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS llm_costs (
    id                BIGSERIAL PRIMARY KEY,
    model             TEXT NOT NULL,
    call_kind         TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd          DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    id         BIGSERIAL PRIMARY KEY,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    equity     DOUBLE PRECISION NOT NULL,
    cash       DOUBLE PRECISION,
    long_value DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS families (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    share    DOUBLE PRECISION NOT NULL,
    contact  TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    id        BIGSERIAL PRIMARY KEY,
    kind      TEXT NOT NULL,
    to_addr   TEXT,
    subject   TEXT,
    body      TEXT,
    sent_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    ok        BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS refusals (
    id         BIGSERIAL PRIMARY KEY,
    ticker     TEXT,
    rule       TEXT,
    reason     TEXT NOT NULL,
    detail     JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _raw_connect() -> psycopg.Connection:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(
        url, row_factory=dict_row, autocommit=True,
        connect_timeout=15, keepalives=1, keepalives_idle=30,
        keepalives_interval=10, keepalives_count=3,
    )


class Session:
    """A connection that heals itself.

    A trading cycle spends a minute or more waiting on the model with nothing
    to say to the database. Neon's pooler closes an idle connection in that
    time and its compute may suspend altogether, which killed a live cycle on
    2026-12-15 *after* it had already decided what to do. Rather than hold a
    connection open across the model call, every statement goes through here
    and a dropped connection is simply reopened and the statement retried.

    The surface is deliberately just ``.execute()``, so it is a drop-in for a
    psycopg connection everywhere this package uses one.
    """

    def __init__(self) -> None:
        self._conn: psycopg.Connection | None = None

    @property
    def conn(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            self._conn = _raw_connect()
        return self._conn

    def execute(self, query, params=None):
        try:
            return self.conn.execute(query, params)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            self._conn = None  # dropped underneath us — reopen and try once more
            return self.conn.execute(query, params)

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def connect() -> Session:
    return Session()


def init() -> None:
    """Create the schema and seed the defaults. Safe to call on every run."""
    with connect() as conn:
        conn.execute(SCHEMA)
        conn.execute(LOCK_SCHEMA)
        n = conn.execute("SELECT count(*) AS n FROM families").fetchone()["n"]
        if n == 0:
            for i in range(1, 15):
                conn.execute(
                    "INSERT INTO families (id, name, share) VALUES (%s, %s, %s)",
                    (i, f"Family {i}", 1.0 / 14.0),
                )
        n = conn.execute("SELECT count(*) AS n FROM rules").fetchone()["n"]
        if n == 0:
            from .guardrails import DEFAULTS

            conn.execute(
                "INSERT INTO rules (payload, summary, origin) VALUES (%s, %s, 'default')",
                (json.dumps(DEFAULTS), "Pilot defaults as set out in the brief."),
            )


def content_hash(source: str, headline: str, url: str | None) -> str:
    return hashlib.sha256(
        f"{source}|{headline.strip().lower()}|{(url or '').strip()}".encode()
    ).hexdigest()


LOCK_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_lock (
    name       TEXT PRIMARY KEY,
    holder     TEXT,
    locked_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
"""


@contextlib.contextmanager
def with_lock(name: str, conn: Session | None = None,
              lease_seconds: int = 600) -> Iterator[bool]:
    """A leased lock, so two runs of the same job cannot overlap.

    GitHub Actions can start a cron run late, or twice over. Whoever takes the
    lease does the work; anyone else sees ``False`` and exits quietly.

    This is a row with an expiry rather than a Postgres advisory lock, because
    an advisory lock lives on the *connection* — and this system's connections
    deliberately come and go around the long model calls. A lease also
    survives a crashed run: the row expires and the next cycle picks it up,
    where an advisory lock on a killed process could strand the job.
    """
    own = conn is None
    conn = conn or connect()
    holder = f"{os.environ.get('GITHUB_RUN_ID', 'local')}-{os.getpid()}"
    conn.execute(LOCK_SCHEMA)
    got = False
    try:
        row = conn.execute(
            """INSERT INTO run_lock (name, holder, locked_at, expires_at)
               VALUES (%s, %s, now(), now() + make_interval(secs => %s))
               ON CONFLICT (name) DO UPDATE
                   SET holder = EXCLUDED.holder,
                       locked_at = now(),
                       expires_at = EXCLUDED.expires_at
                 WHERE run_lock.expires_at < now()
               RETURNING holder""",
            (name, holder, lease_seconds),
        ).fetchone()
        got = bool(row and row["holder"] == holder)
        yield got
    finally:
        if got:
            try:
                conn.execute("DELETE FROM run_lock WHERE name = %s AND holder = %s",
                             (name, holder))
            except Exception:
                pass  # the lease expires on its own
        if own:
            conn.close()


def start_run(conn, kind: str) -> int:
    # A run that was killed never got to write its ending, so it sits as
    # "running" for ever and the run-health panel reads as if the system were
    # still busy with something it abandoned twenty minutes ago. Nothing can
    # outlive the lock's ten-minute lease, so anything older than half an hour
    # is finished, one way or another; say so rather than leave it hanging.
    conn.execute(
        "UPDATE runs SET status='abandoned', finished_at=now(), "
        "error='the process stopped before it could record an ending' "
        "WHERE status='running' AND started_at < now() - interval '30 minutes'"
    )
    return conn.execute(
        "INSERT INTO runs (kind) VALUES (%s) RETURNING id", (kind,)
    ).fetchone()["id"]


def finish_run(conn, run_id: int, status: str, detail: dict | None = None,
               error: str | None = None) -> None:
    conn.execute(
        "UPDATE runs SET status=%s, finished_at=now(), detail=%s, error=%s WHERE id=%s",
        (status, json.dumps(detail or {}, default=str), error, run_id),
    )


def record_article(conn, *, source: str, headline: str, url: str | None,
                   summary: str | None, symbols: list[str] | None,
                   published_at: datetime | None) -> int:
    h = content_hash(source, headline, url)
    row = conn.execute(
        """
        INSERT INTO articles (content_hash, source, url, headline, summary,
                              symbols, published_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (content_hash) DO UPDATE SET fetched_at = articles.fetched_at
        RETURNING id
        """,
        (h, source, url, headline[:1000], (summary or "")[:4000],
         symbols or [], published_at),
    ).fetchone()
    return row["id"]


def judged_hashes(conn, hashes: list[str]) -> set[str]:
    """Articles that have actually been given a verdict.

    Not the same as "articles we have stored". Storing happens before the
    model is asked, so a cycle that is killed mid-analysis leaves rows behind
    that have never been judged — and treating those as seen silently drops
    them for good. Forty-five articles were lost that way on 2026-12-15.
    An article is only finished with once an analysis exists for it.
    """
    if not hashes:
        return set()
    rows = conn.execute(
        """SELECT a.content_hash FROM articles a
            WHERE a.content_hash = ANY(%s)
              AND EXISTS (SELECT 1 FROM analyses an WHERE an.article_id = a.id)""",
        (hashes,),
    ).fetchall()
    return {r["content_hash"] for r in rows}


def active_rules(conn) -> tuple[int, dict]:
    row = conn.execute(
        "SELECT version, payload FROM rules WHERE active ORDER BY version DESC LIMIT 1"
    ).fetchone()
    if not row:
        from .guardrails import DEFAULTS

        return 0, dict(DEFAULTS)
    return row["version"], dict(row["payload"])


def log_refusal(conn, *, ticker: str | None, rule: str | None, reason: str,
                detail: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO refusals (ticker, rule, reason, detail) VALUES (%s, %s, %s, %s)",
        (ticker, rule, reason[:2000], json.dumps(detail or {}, default=str)),
    )


def snapshot_equity(conn, equity: float, cash: float, long_value: float) -> None:
    conn.execute(
        "INSERT INTO equity_snapshots (equity, cash, long_value) VALUES (%s, %s, %s)",
        (equity, cash, long_value),
    )


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
