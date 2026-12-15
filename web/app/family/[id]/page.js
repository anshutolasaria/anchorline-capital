import Nav from "../../../components/Nav";
import { account } from "../../../lib/alpaca";
import * as Q from "../../../lib/queries";
import { money, pct, when, START_EQUITY } from "../../../lib/format";

export const dynamic = "force-dynamic";
export const revalidate = 0;

export default async function Family({ params }) {
  const { id } = await params;
  // A family is a whole number between 1 and 14. Anything else -- a typo, a
  // word -- is no family at all, and saying so is better than quietly showing
  // someone family 1's money under the address they asked for.
  const famId = /^\d+$/.test(id) ? Number(id) : 0;

  const [acct, fam, families, all, s] = await Promise.all([
    account(), Q.family(famId), Q.families(), Q.trades(), Q.stats(),
  ]);

  if (!fam) {
    return (
      <main className="wrap">
        <header className="page">
          <h1>No such family</h1>
          <p>There are fourteen families, numbered 1 to 14.</p>
          <Nav here="/family/1" />
        </header>
      </main>
    );
  }

  const share = Number(fam.share);
  const equity = acct?.equity ?? START_EQUITY;
  const myValue = equity * share;
  const myStart = START_EQUITY * share;
  const myChange = myValue - myStart;
  const ret = (equity - START_EQUITY) / START_EQUITY;

  const closed = all.filter((t) => t.status === "closed");
  const open = all.filter((t) => t.status !== "closed");
  const recent = all.slice(0, 6);

  return (
    <main className="wrap">
      <header className="page">
        <h1>{fam.name}&rsquo;s share of the pilot</h1>
        <p>
          One of fourteen families, each holding an equal {(share * 100).toFixed(1)}%
          of the practice portfolio.
        </p>
        <Nav here="/family/1" />
      </header>

      <h2 className="section">Your share</h2>
      <div className="tiles">
        <div className="card tile hero">
          <div className="label">What your share is worth</div>
          <div className="value">{money(myValue)}</div>
          <div className="sub">out of a {money(equity)} portfolio</div>
        </div>
        <div className="card tile hero">
          <div className="label">Up or down</div>
          <div className={`value ${myChange >= 0 ? "good" : "bad"}`}>
            {money(myChange)}
          </div>
          <div className="sub">{pct(ret)} — your share started at {money(myStart)}</div>
        </div>
      </div>

      <h2 className="section">What this means</h2>
      <div className="card plain">
        <p>
          Your family&rsquo;s money is pooled with thirteen others in a practice
          portfolio of {money(START_EQUITY)}. It is <strong>pretend money</strong>:
          the prices are real and the trades are placed with a real broker, but
          nothing is bought or sold with anyone&rsquo;s savings. The point is to
          find out whether a system like this is worth trusting before it is ever
          given anything real.
        </p>
        <p>
          {myChange >= 0
            ? `So far the pool has gained ${money(equity - START_EQUITY)}, and your
               fourteenth of that is ${money(myChange)}.`
            : `So far the pool is down ${money(Math.abs(equity - START_EQUITY))}, and
               your fourteenth of that is ${money(myChange)}.`}{" "}
          {closed.length > 0
            ? `${closed.length} trade${closed.length === 1 ? " has" : "s have"} been
               completed and ${open.length} ${open.length === 1 ? "is" : "are"} still open.`
            : "No trade has been completed yet."}
        </p>
        <p>
          Every purchase has to be justified by a specific piece of news, nothing is
          held for more than three trading days, and no single company may ever be
          more than a tenth of the pool. The system is not allowed to borrow, and it
          is not allowed to bet against anything.
        </p>
      </div>

      <h2 className="section">What has been happening</h2>
      <div className="card scroll">
        {recent.length === 0 ? (
          <div className="empty">
            Nothing has been traded yet. The system waits for news worth acting on
            rather than trading for the sake of it.
          </div>
        ) : (
          <table>
            <thead>
              <tr><th>Company</th><th>What happened</th>
                  <th className="num">Your share of it</th><th>When</th></tr>
            </thead>
            <tbody>
              {recent.map((t) => (
                <tr key={t.id}>
                  <td><strong>{t.ticker}</strong></td>
                  <td>
                    <div className="trade-why">
                      {t.status === "closed"
                        ? `Bought and sold again. ${t.exit_reason || ""}`
                        : "Bought and still held."}
                    </div>
                    <div className="trade-why">{(t.thesis || t.reason || "").slice(0, 150)}</div>
                  </td>
                  <td className={`num ${Number(t.pnl) >= 0 ? "good" : "bad"}`}>
                    {t.pnl != null ? money(Number(t.pnl) * share) : "still open"}
                  </td>
                  <td className="muted">{when(t.exit_at || t.entry_at)} IST</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <h2 className="section">The other families</h2>
      <div className="card">
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {families.map((f) => (
            <a key={f.id} href={`/family/${f.id}`}
               className="pill"
               style={{ textDecoration: "none",
                        borderColor: f.id === famId ? "var(--accent)" : undefined,
                        color: f.id === famId ? "var(--text-primary)" : undefined }}>
              {f.name}
            </a>
          ))}
        </div>
        <div className="note">
          Shares are held in a table in the database and are equal by default. To
          change them, edit the <code>families</code> table — every view here reads
          from it.
        </div>
      </div>

      <footer className="foot">
        Paper trading at Alpaca — real prices, pretend money. Nothing here is
        investment advice.
      </footer>
    </main>
  );
}
