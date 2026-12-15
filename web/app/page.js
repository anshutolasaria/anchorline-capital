import Nav from "../components/Nav";
import { account } from "../lib/alpaca";
import { stats, articleCount } from "../lib/queries";
import { money, pct, START_EQUITY, TARGET_TRADES } from "../lib/format";

export const dynamic = "force-dynamic";
export const revalidate = 0;

export default async function Home() {
  const [acct, s, articles] = await Promise.all([account(), stats(), articleCount()]);
  const equity = acct?.equity ?? START_EQUITY;
  const ret = (equity - START_EQUITY) / START_EQUITY;

  return (
    <main className="wrap">
      <header className="page">
        <h1>Anchorline Capital — the news-driven pilot</h1>
        <p>
          A system that reads public news and filings, decides for itself what is
          worth acting on, and places paper trades inside rules it cannot talk
          itself out of. It runs unattended, 14–18 December 2026.
        </p>
        <Nav here="/" />
      </header>

      <h2 className="section">Where it stands right now</h2>
      <div className="tiles">
        <div className="card tile">
          <div className="label">Portfolio</div>
          <div className="value">{money(equity)}</div>
          <div className="sub">started at {money(START_EQUITY)}</div>
        </div>
        <div className="card tile">
          <div className="label">Return</div>
          <div className={`value ${ret >= 0 ? "good" : "bad"}`}>{pct(ret)}</div>
          <div className="sub">{money(equity - START_EQUITY)} against the start</div>
        </div>
        <div className="card tile">
          <div className="label">Completed trades</div>
          <div className="value">{s.completed}<span className="muted" style={{ fontSize: 18 }}> / {TARGET_TRADES}</span></div>
          <div className="sub">{s.open} still open</div>
        </div>
        <div className="card tile">
          <div className="label">Articles read</div>
          <div className="value">{articles.toLocaleString()}</div>
          <div className="sub">every one stored and linkable</div>
        </div>
      </div>

      <h2 className="section">Three views</h2>
      <div className="home-grid">
        <a className="home-card" href="/karthik">
          <h3>Karthik — the full picture</h3>
          <p>
            Every trade with its reason and the news behind it, the equity curve,
            what the rules refused, source trust, the inbox, running cost and the
            health of every scheduled run.
          </p>
        </a>
        <a className="home-card" href="/anand">
          <h3>Mr Anand — the summary</h3>
          <p>
            One screen: what the portfolio is worth, how far it has moved, how
            often it has been right, and what happened today.
          </p>
        </a>
        <a className="home-card" href="/family/1">
          <h3>A client family</h3>
          <p>
            One of the fourteen families, in plain language: what their share is
            worth, what it has made or lost, and what has been happening.
          </p>
        </a>
      </div>

      <h2 className="section">The rules it works inside</h2>
      <div className="card plain">
        <p>
          Every position is opened because of one specific news event, and the
          link to that event is stored with the trade. Nothing is held for more
          than three trading days. No single stock may be more than 10% of the
          portfolio, including after a price move. It is long-only, uses no
          margin, and always keeps cash in reserve.
        </p>
        <p>
          The model proposes; it never disposes. Each limit is arithmetic
          performed in code before the order is built, so an argument that
          persuades the model still cannot move the money.
        </p>
      </div>

      <footer className="foot">
        Paper trading at Alpaca{acct?.isPaper ? ` (account ${acct.accountNumber.slice(0, 2)}…, paper)` : ""}.
        No real money is involved and nothing here is investment advice.
      </footer>
    </main>
  );
}
