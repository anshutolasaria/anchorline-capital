import Nav from "../../components/Nav";
import EquityCurve from "../../components/EquityCurve";
import { account } from "../../lib/alpaca";
import * as Q from "../../lib/queries";
import { money, pct, when, START_EQUITY, TARGET_TRADES } from "../../lib/format";

export const dynamic = "force-dynamic";
export const revalidate = 0;

export default async function Anand() {
  const [acct, s, all, curve] = await Promise.all([
    account(), Q.stats(), Q.trades(), Q.equityCurve(),
  ]);

  const equity = acct?.equity ?? START_EQUITY;
  const ret = (equity - START_EQUITY) / START_EQUITY;
  const closed = all.filter((t) => t.status === "closed");
  const winRate = closed.length ? Number(s.wins) / closed.length : 0;

  const startOfDay = new Date();
  startOfDay.setUTCHours(0, 0, 0, 0);
  const todayIn = all.filter((t) => t.entry_at && new Date(t.entry_at) >= startOfDay);
  const todayOut = all.filter((t) => t.exit_at && new Date(t.exit_at) >= startOfDay);

  return (
    <main className="wrap">
      <header className="page">
        <h1>How the portfolio is doing</h1>
        <p>The whole pilot on one screen.</p>
        <Nav here="/anand" />
      </header>

      <h2 className="section">The headline</h2>
      <div className="tiles">
        <div className="card tile hero">
          <div className="label">Portfolio value</div>
          <div className="value">{money(equity)}</div>
          <div className="sub">
            started at {money(START_EQUITY)} on 14 December
          </div>
        </div>
        <div className="card tile hero">
          <div className="label">Total return</div>
          <div className={`value ${ret >= 0 ? "good" : "bad"}`}>{pct(ret)}</div>
          <div className="sub">{money(equity - START_EQUITY)} {ret >= 0 ? "ahead" : "behind"}</div>
        </div>
      </div>

      <div className="tiles" style={{ marginTop: 12 }}>
        <div className="card tile">
          <div className="label">Trades completed</div>
          <div className="value">{s.completed}<span className="muted" style={{ fontSize: 18 }}> / {TARGET_TRADES}</span></div>
          <div className="sub">the committee asked for twenty</div>
        </div>
        <div className="card tile">
          <div className="label">Win rate</div>
          <div className="value">{closed.length ? `${Math.round(winRate * 100)}%` : "—"}</div>
          <div className="sub">
            {closed.length ? `${s.wins} of ${closed.length} closed trades made money`
                           : "nothing has closed yet"}
          </div>
        </div>
        <div className="card tile">
          <div className="label">Still open</div>
          <div className="value">{s.open}</div>
          <div className="sub">each sold within three trading days</div>
        </div>
      </div>

      <h2 className="section">The portfolio over time</h2>
      <EquityCurve points={curve} start={START_EQUITY} height={210} />

      <h2 className="section">Today</h2>
      <div className="card plain">
        {todayIn.length === 0 && todayOut.length === 0 ? (
          <p>
            Nothing has been bought or sold today. The system only opens a position
            when a specific news event justifies it, and a quiet day passing without
            a trade is the behaviour the committee asked for.
          </p>
        ) : (
          <>
            {todayIn.length > 0 && (
              <p>
                <strong>Bought {todayIn.length}:</strong>{" "}
                {todayIn.map((t) => t.ticker).join(", ")}. Each came from a specific
                news item, and the reasoning behind every one is on{" "}
                <a href="/karthik">Karthik&rsquo;s view</a>.
              </p>
            )}
            {todayOut.length > 0 && (
              <p>
                <strong>Closed {todayOut.length}:</strong>{" "}
                {todayOut.map((t) =>
                  `${t.ticker} ${pct(t.pnl_pct)}`).join(", ")}.
              </p>
            )}
          </>
        )}
      </div>

      <h2 className="section">The last few trades</h2>
      <div className="card scroll">
        {closed.length === 0 ? (
          <div className="empty">No completed trades yet.</div>
        ) : (
          <table>
            <thead>
              <tr><th>Stock</th><th>Why</th><th className="num">Result</th><th>Closed</th></tr>
            </thead>
            <tbody>
              {closed.slice(0, 12).map((t) => (
                <tr key={t.id}>
                  <td><strong>{t.ticker}</strong></td>
                  <td><div className="trade-why">{(t.thesis || t.reason || "").slice(0, 160)}</div></td>
                  <td className={`num ${Number(t.pnl) >= 0 ? "good" : "bad"}`}>
                    {pct(t.pnl_pct)}<br />
                    <span className="muted" style={{ fontSize: 12 }}>{money(t.pnl)}</span>
                  </td>
                  <td className="muted">{when(t.exit_at)} IST</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <footer className="foot">
        Paper trading at Alpaca — real prices, pretend money. Nothing here is
        investment advice.
      </footer>
    </main>
  );
}
