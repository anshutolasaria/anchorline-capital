import { q } from "./db";

export const trades = () =>
  q(`SELECT t.*, a.url, a.headline, a.published_at
       FROM trades t LEFT JOIN articles a ON a.id = t.article_id
      ORDER BY COALESCE(t.exit_at, t.entry_at) DESC NULLS LAST, t.id DESC`);

export const openTrades = () =>
  q(`SELECT t.*, a.url, a.headline
       FROM trades t LEFT JOIN articles a ON a.id = t.article_id
      WHERE t.status IN ('open','exiting') ORDER BY t.entry_at`);

export const stats = async () => {
  const [r] = await q(`
    SELECT
      count(*) FILTER (WHERE status = 'closed')                     AS completed,
      count(*) FILTER (WHERE status IN ('open','exiting'))          AS open,
      count(*) FILTER (WHERE status = 'closed' AND pnl > 0)         AS wins,
      COALESCE(sum(pnl) FILTER (WHERE status = 'closed'), 0)        AS realised,
      COALESCE(avg(pnl_pct) FILTER (WHERE status = 'closed'), 0)    AS avg_pct
    FROM trades`);
  return r ?? { completed: 0, open: 0, wins: 0, realised: 0, avg_pct: 0 };
};

export const equityCurve = () =>
  q(`SELECT at, equity, cash FROM equity_snapshots ORDER BY at`);

export const trustNow = () =>
  q(`SELECT source, score, wins, losses, updated_at
       FROM source_trust ORDER BY score DESC, source`);

export const trustHistory = () =>
  q(`SELECT source, score, reason, created_at
       FROM source_trust_history ORDER BY created_at`);

export const costsByDay = () =>
  q(`SELECT date_trunc('day', created_at) AS day,
            sum(cost_usd) AS cost,
            sum(prompt_tokens + completion_tokens) AS tokens,
            count(*) AS calls
       FROM llm_costs GROUP BY 1 ORDER BY 1 DESC LIMIT 14`);

export const activeRules = async () => {
  const [r] = await q(`SELECT version, payload, summary, origin, created_at
                         FROM rules WHERE active ORDER BY version DESC LIMIT 1`);
  return r ?? null;
};

export const ruleHistory = () =>
  q(`SELECT version, summary, changes, origin, created_at, active
       FROM rules ORDER BY version DESC LIMIT 30`);

export const emails = () =>
  q(`SELECT * FROM inbound_emails ORDER BY COALESCE(processed_at, created_at) DESC LIMIT 40`);

export const runs = () =>
  q(`SELECT kind, status, started_at, finished_at, error
       FROM runs ORDER BY id DESC LIMIT 25`);

export const runHealth = () =>
  q(`SELECT kind,
            count(*) AS n,
            count(*) FILTER (WHERE status = 'ok')     AS ok,
            count(*) FILTER (WHERE status = 'failed') AS failed,
            max(started_at) AS last
       FROM runs WHERE started_at > now() - interval '3 days'
      GROUP BY kind ORDER BY kind`);

export const refusals = () =>
  q(`SELECT rule, count(*) AS n, max(created_at) AS last
       FROM refusals WHERE created_at > now() - interval '3 days'
      GROUP BY rule ORDER BY n DESC`);

export const families = () =>
  q(`SELECT id, name, share, contact FROM families ORDER BY id`);

export const family = async (id) => {
  const [r] = await q(`SELECT id, name, share, contact FROM families WHERE id = $1`, [id]);
  return r ?? null;
};

export const articleCount = async () => {
  const [r] = await q(`SELECT count(*) AS n FROM articles`);
  return Number(r?.n ?? 0);
};
