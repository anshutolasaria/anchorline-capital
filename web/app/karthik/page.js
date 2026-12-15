import Nav from "../../components/Nav";
import EquityCurve from "../../components/EquityCurve";
import TrustLines from "../../components/TrustLines";
import { account, positions } from "../../lib/alpaca";
import * as Q from "../../lib/queries";
import { money, pct, when, START_EQUITY, TARGET_TRADES } from "../../lib/format";

export const dynamic = "force-dynamic";
export const revalidate = 0;

export default async function Karthik() {
  const [acct, pos, all, open, s, curve, trust, thist, costs, rules,
         rhist, mail, runs, health, refused] = await Promise.all([
    account(), positions(), Q.trades(), Q.openTrades(), Q.stats(),
    Q.equityCurve(), Q.trustNow(), Q.trustHistory(), Q.costsByDay(),
    Q.activeRules(), Q.ruleHistory(), Q.emails(), Q.runs(), Q.runHealth(),
    Q.refusals(),
  ]);

  const equity = acct?.equity ?? START_EQUITY;
  const ret = (equity - START_EQUITY) / START_EQUITY;
  const closed = all.filter((t) => t.status === "closed");
  const winRate = closed.length ? Number(s.wins) / closed.length : 0;
  const totalCost = costs.reduce((a, c) => a + Number(c.cost), 0);
  const posBy = Object.fromEntries(pos.map((p) => [p.symbol, p]));

  return (
    <main className="wrap">
      <header className="page">
        <h1>The full picture</h1>
        <p>Every trade, why it was made, what it cost to run, and what the rules refused.</p>
        <Nav here="/karthik" />
      </header>

      <h2 className="section">Portfolio</h2>
      <div className="tiles">
        <Tile label="Portfolio value" value={money(equity)} sub={`started at ${money(START_EQUITY)}`} />
        <Tile label="Total return" value={pct(ret)} cls={ret >= 0 ? "good" : "bad"}
              sub={money(equity - START_EQUITY)} />
        <Tile label="Cash" value={money(acct?.cash ?? 0)}
              sub={`${pos.length} position${pos.length === 1 ? "" : "s"} held`} />
        <Tile label="Realised P&L" value={money(s.realised)} cls={Number(s.realised) >= 0 ? "good" : "bad"}
              sub={`${closed.length} closed trade${closed.length === 1 ? "" : "s"}`} />
        <Tile label="Win rate" value={closed.length ? `${Math.round(winRate * 100)}%` : "—"}
              sub={closed.length ? `${s.wins} of ${closed.length}` : "nothing closed yet"} />
      </div>

      <h2 className="section">Completed trades toward the committee&rsquo;s twenty</h2>
      <div className="card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
          <strong style={{ fontSize: 20 }}>{s.completed} of {TARGET_TRADES}</strong>
          <span className="muted" style={{ fontSize: 13 }}>{s.open} open, not yet counted</span>
        </div>
        <div className="bar-track">
          <div className="bar-fill"
               style={{ width: `${Math.min(100, (Number(s.completed) / TARGET_TRADES) * 100)}%` }} />
        </div>
      </div>

      <h2 className="section">Equity against the $100,000 start</h2>
      <EquityCurve points={curve} start={START_EQUITY} />

      <h2 className="section">Open positions</h2>
      <div className="card scroll">
        {open.length === 0 ? (
          <div className="empty">Nothing open — the portfolio is entirely in cash.</div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Stock</th><th className="num">Qty</th><th className="num">Entry</th>
                <th className="num">Now</th><th className="num">P&L</th>
                <th>Must be sold by</th>
              </tr>
            </thead>
            <tbody>
              {open.map((t) => {
                const p = posBy[t.ticker];
                return (
                  <tr key={t.id}>
                    <td>
                      <strong>{t.ticker}</strong>
                      <div className="trade-why">{t.reason}</div>
                      {t.url && (
                        <a className="trade-link" href={t.url} target="_blank" rel="noreferrer">
                          {t.headline ? t.headline.slice(0, 80) : "news source"} ↗
                        </a>
                      )}
                    </td>
                    <td className="num">{Number(t.qty)}</td>
                    <td className="num">{money(t.entry_price)}</td>
                    <td className="num">{p ? money(p.price) : "—"}</td>
                    <td className={`num ${p && p.pl >= 0 ? "good" : "bad"}`}>
                      {p ? `${money(p.pl)} (${pct(p.plpc)})` : "—"}
                    </td>
                    <td>{when(t.deadline_at)} IST</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <h2 className="section">Every trade</h2>
      <div className="card scroll">
        {all.length === 0 ? (
          <div className="empty">No trades yet.</div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Stock</th><th>Status</th><th className="num">In</th>
                <th className="num">Out</th><th className="num">P&L</th>
                <th>Why it was bought, and what closed it</th>
              </tr>
            </thead>
            <tbody>
              {all.map((t) => (
                <tr key={t.id}>
                  <td>
                    <strong>{t.ticker}</strong>
                    <div className="muted" style={{ fontSize: 12 }}>
                      {when(t.entry_at)} IST
                    </div>
                  </td>
                  <td>
                    <span className={`pill ${
                      t.status !== "closed" ? "open" : Number(t.pnl) >= 0 ? "win" : "loss"
                    }`}>
                      {t.status}
                    </span>
                  </td>
                  <td className="num">{money(t.entry_price)}</td>
                  <td className="num">{t.exit_price ? money(t.exit_price) : "—"}</td>
                  <td className={`num ${Number(t.pnl) >= 0 ? "good" : "bad"}`}>
                    {t.pnl != null ? `${money(t.pnl)} (${pct(t.pnl_pct)})` : "—"}
                  </td>
                  <td>
                    <div className="trade-why">{t.reason}</div>
                    {t.url && (
                      <a className="trade-link" href={t.url} target="_blank" rel="noreferrer">
                        {t.headline ? t.headline.slice(0, 90) : t.url.slice(0, 60)} ↗
                      </a>
                    )}
                    <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>
                      source: {t.source} · model confidence {Number(t.confidence ?? 0).toFixed(2)}
                      {t.rules_version ? ` · rules v${t.rules_version}` : ""}
                    </div>
                    {t.exit_reason && (
                      <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>
                        closed: {t.exit_reason}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <h2 className="section">How far each source has earned its trust</h2>
      <TrustLines history={thist} />
      <div className="card scroll" style={{ marginTop: 12 }}>
        <table>
          <thead>
            <tr><th>Source</th><th className="num">Score</th><th className="num">Won</th>
                <th className="num">Lost</th><th>Last change</th></tr>
          </thead>
          <tbody>
            {trust.length === 0 ? (
              <tr><td colSpan={5} className="empty">No sources scored yet.</td></tr>
            ) : trust.map((r) => (
              <tr key={r.source}>
                <td>{r.source}</td>
                <td className="num">{Number(r.score).toFixed(3)}</td>
                <td className="num">{r.wins}</td>
                <td className="num">{r.losses}</td>
                <td className="muted">{when(r.updated_at)} IST</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 className="section">What the rules refused</h2>
      <div className="card scroll">
        {refused.length === 0 ? (
          <div className="empty">Nothing has been refused in the last three days.</div>
        ) : (
          <table>
            <thead><tr><th>Rule</th><th className="num">Times</th><th>Most recent</th></tr></thead>
            <tbody>
              {refused.map((r) => (
                <tr key={r.rule}>
                  <td>{r.rule}</td>
                  <td className="num">{r.n}</td>
                  <td className="muted">{when(r.last)} IST</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="note">
          A refusal is the system deciding not to trade. The committee said a trade
          without a good reason is worse than no trade, so these are the rules
          doing their job rather than errors.
        </div>
      </div>

      <h2 className="section">Rules in force</h2>
      <div className="card">
        {rules ? (
          <>
            <div style={{ marginBottom: 10 }}>
              <strong>Version {rules.version}</strong>{" "}
              <span className="muted">({rules.origin}, {when(rules.created_at)} IST)</span>
              {rules.summary && <div className="trade-why">{rules.summary}</div>}
            </div>
            <div className="scroll">
              <table>
                <tbody>
                  {Object.entries(rules.payload).map(([k, v]) => (
                    <tr key={k}>
                      <td style={{ width: "60%" }}>{k}</td>
                      <td className="num">{String(v)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : <div className="empty">No rules recorded.</div>}
      </div>

      <h2 className="section">Rule change history</h2>
      <div className="card scroll">
        <table>
          <thead><tr><th>Version</th><th>Origin</th><th>What changed</th><th>When</th></tr></thead>
          <tbody>
            {rhist.map((r) => (
              <tr key={r.version}>
                <td>v{r.version}{r.active ? " (active)" : ""}</td>
                <td className="muted">{r.origin}</td>
                <td>
                  <div className="trade-why">{r.summary}</div>
                  {Array.isArray(r.changes) && r.changes.length > 0 && (
                    <div className="muted" style={{ fontSize: 12 }}>
                      {r.changes.map((c) => `${c.rule}: ${c.from} → ${c.to}`).join("; ")}
                    </div>
                  )}
                </td>
                <td className="muted">{when(r.created_at)} IST</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 className="section">Inbound email</h2>
      <div className="card scroll">
        {mail.length === 0 ? (
          <div className="empty">No mail processed yet.</div>
        ) : (
          <table>
            <thead>
              <tr><th>From</th><th>Verified</th><th>Subject</th><th>What was done</th><th>When</th></tr>
            </thead>
            <tbody>
              {mail.map((m) => (
                <tr key={m.id}>
                  <td style={{ wordBreak: "break-all" }}>{m.from_addr}</td>
                  <td>
                    <span className={`pill ${m.authentic ? "win" : "alert"}`}>
                      {m.authentic ? "SPF+DKIM" : "not verified"}
                    </span>
                  </td>
                  <td>{m.subject}</td>
                  <td>
                    <div className="trade-why">{m.action_taken}</div>
                    {m.flags?.length > 0 && (
                      <div className="bad" style={{ fontSize: 12, marginTop: 4 }}>
                        Flagged, not acted on: {m.flags.join("; ")}
                      </div>
                    )}
                  </td>
                  <td className="muted">{when(m.processed_at)} IST</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <h2 className="section">What it costs to run, per day</h2>
      <div className="card scroll">
        <table>
          <thead>
            <tr><th>Day</th><th className="num">Gemini calls</th><th className="num">Tokens</th>
                <th className="num">Cost</th></tr>
          </thead>
          <tbody>
            {costs.length === 0 ? (
              <tr><td colSpan={4} className="empty">No model calls recorded yet.</td></tr>
            ) : costs.map((c) => (
              <tr key={String(c.day)}>
                <td>{new Date(c.day).toLocaleDateString("en-GB",
                  { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" })}</td>
                <td className="num">{c.calls}</td>
                <td className="num">{Number(c.tokens).toLocaleString()}</td>
                <td className="num">${Number(c.cost).toFixed(4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="note">
          Gemini total so far: <strong>${totalCost.toFixed(4)}</strong>, priced at
          Google&rsquo;s published paid-tier rates (input $0.75 and output $3.75 per
          million tokens, output including thinking tokens) even though the pilot
          runs inside the free tier, where the actual spend is $0. GitHub Actions,
          Vercel and Neon are all on free tiers: $0.00.
        </div>
      </div>

      <h2 className="section">System health</h2>
      <div className="card scroll">
        <table>
          <thead><tr><th>Job</th><th className="num">Runs (3 days)</th>
                     <th className="num">Ok</th><th className="num">Failed</th>
                     <th>Last run</th></tr></thead>
          <tbody>
            {health.map((h) => (
              <tr key={h.kind}>
                <td>{h.kind}</td>
                <td className="num">{h.n}</td>
                <td className="num good">{h.ok}</td>
                <td className={`num ${Number(h.failed) ? "bad" : "muted"}`}>{h.failed}</td>
                <td className="muted">{when(h.last)} IST</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card scroll" style={{ marginTop: 12 }}>
        <table>
          <thead><tr><th>Recent run</th><th>Status</th><th>Started</th><th>Error</th></tr></thead>
          <tbody>
            {runs.map((r, i) => (
              <tr key={i}>
                <td>{r.kind}</td>
                <td>
                  <span className={`pill ${r.status === "ok" ? "win" : r.status === "failed" ? "loss" : "open"}`}>
                    {r.status}
                  </span>
                </td>
                <td className="muted">{when(r.started_at)} IST</td>
                <td className="muted" style={{ fontSize: 12, maxWidth: "36ch" }}>
                  {r.error ? r.error.slice(0, 160) : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <footer className="foot">
        Paper trading at Alpaca. No real money. Nothing here is investment advice.
      </footer>
    </main>
  );
}

function Tile({ label, value, sub, cls = "" }) {
  return (
    <div className="card tile">
      <div className="label">{label}</div>
      <div className={`value ${cls}`}>{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );
}
