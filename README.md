# Anchorline Capital — the news-driven pilot

A paper-trading system that reads public news and regulatory filings, decides for
itself what is worth acting on, and places trades inside rules it cannot talk
itself out of. It runs unattended through the US market session, reports to its
owner by email every evening, and takes instructions — carefully — from one
address.

**Live dashboard:** https://anchorline-capital-eta.vercel.app
**Three views:** [`/karthik`](https://anchorline-capital-eta.vercel.app/karthik) ·
[`/anand`](https://anchorline-capital-eta.vercel.app/anand) ·
[`/family/1`](https://anchorline-capital-eta.vercel.app/family/1)

> **Paper trading only.** Real prices, pretend money, a paper account at Alpaca
> that holds no funds. Nothing here is investment advice.

---

## The problem this is solving

Anchorline Capital is a family office managing the savings of fourteen families.
It wants to know whether an AI system can trade US stocks on the news — but the
committee's fear is not that the system will be unprofitable. It is that one bad
decision will take the portfolio with it. The owner's instinct is to put
everything into whatever looks hottest that day; the pilot's rules exist
precisely to make that impossible.

So the design question is not "can a language model pick stocks". It is **where
do you put the model so that being wrong is survivable**. The answer this system
gives: the model may form opinions and must justify them in writing, but every
decision about *money* — how much, whether there is cash, whether the position is
too big, whether it is time to sell — is arithmetic, performed in code, after the
model has had its say.

---

## How it is built

```
          news.py                 llm.py              guardrails.py        broker.py
   ┌──────────────────┐    ┌─────────────────┐   ┌──────────────────┐  ┌────────────┐
   │ Alpaca news feed │    │ Gemini, asked   │   │ 10% cap          │  │ Alpaca     │
   │ SEC 8-K filings  │ -> │ for structured  │-> │ cash buffer      │->│ paper only │
   │ Nasdaq, PR, Fed  │    │ JSON, article   │   │ 3 trading days   │  │ long only  │
   └──────────────────┘    │ text fenced as  │   │ liquidity, hours │  └────────────┘
            │              │ untrusted data  │   │ long-only, paper │        │
            v              └─────────────────┘   └──────────────────┘        v
     every article                  │               refuses, with         orders, and
     stored first                   v               a named reason        their fills
                            opinions, stored
                            whether acted on
                                   │
                                   v
                      ┌────────────────────────┐
                      │  Postgres (Neon)       │  <- shared by bot and dashboard
                      │  articles, analyses,   │
                      │  trades, rules, trust, │
                      │  emails, runs, costs   │
                      └────────────────────────┘
                           │                │
                           v                v
                    report.py          Next.js dashboard
                   (Gmail SMTP)          (Vercel)
```

| File | What it is responsible for |
|---|---|
| `bot/guardrails.py` | Every hard limit, as pure functions over plain values. Nothing here asks the model anything. |
| `bot/broker.py` | The only module that reaches Alpaca, and the only one that can submit an order. |
| `bot/news.py` | Four public sources, filtered to what the broker can actually trade. |
| `bot/llm.py` | Gemini, structured JSON against a declared schema, every call costed. |
| `bot/rules.py` | Versioned pilot conditions, and what an email may and may not change. |
| `bot/inbox.py` | Reads the mailbox; checks who sent it before reading what it says. |
| `bot/trust.py` | A Beta posterior per source, updated from realised P&L. |
| `bot/cycle.py` | One pass: reconcile, exit, then consider entering. |
| `bot/report.py` | The evening report, in the order the brief asks for it. |
| `web/` | The Next.js dashboard — three views plus an overview. |

---

## The rules, and where they live

The committee's conditions are enforced in `bot/guardrails.py`, each as a
separate function with its own tests. The model never sees a chance to override
them, because they run *after* it and operate on numbers it does not supply.

| Condition from the brief | Where it is enforced |
|---|---|
| Every position comes from a specific news event | `check_buy(has_news=...)`; the article's id and URL are stored on the trade |
| No stock over 10% of the portfolio | `check_buy` caps the order; `trim_to_cap` sells back a winner that drifts over |
| Never run out of cash | sizing comes from **cash**, never `buying_power`, less pending buys, less a 10% buffer |
| Sell within three trading days | `must_exit` counts weekdays, not calendar days |
| Long only, no shorting, no margin | `check_sell` refuses to sell more than is held; no short request exists in the package |
| Paper only | the key prefix, the endpoint and the account number are each checked, and the live host appears nowhere in the source |
| Liquid stocks, regular hours | minimum price and average volume; the first and last ten minutes of the session are skipped |
| ≥20 completed round trips | everything open is closed before the final Friday close |
| A trade without a good reason is worse than no trade | a confidence bar and a source-trust bar, and a quiet cycle is a normal outcome |

Three of these can never be changed by anything, including an email from the
controller: `paper_only`, `allow_short`, `allow_margin`. The rest can be
**tightened** by email but not loosened past the committee's mandate — the 10%
cap and the three-day limit are ceilings, so "cap positions at 5%" is applied and
"cap them at 60%" is clamped to 10% and the refusal is explained in the reply.

---

## How news becomes a trade

1. **Gather.** Alpaca's news feed (asked both about the day's most active names
   and in general), the SEC's latest-filings Atom feed for 8-Ks, Nasdaq's market
   feed, PR Newswire and the Federal Reserve.
2. **Filter to what is tradable.** Every tagged symbol is checked against the
   broker's own list of ~11,500 active US equities. This keeps US-listed ADRs and
   drops the European coverage the feed carries, which the pilot cannot act on.
3. **Make a filing legible.** An 8-K arrives as `8-K - PFIZER INC (0000078003)`,
   which says nothing. The CIK is mapped to a ticker using the SEC's own
   `company_tickers.json`, and the Item headings are lifted out of the feed's
   summary into the headline, so the model sees *"Item 2.02: Results of
   Operations"* rather than a company name.
4. **Store, then judge.** Every article is written to the database before it is
   analysed, so a trade can always be traced back to the thing that caused it.
5. **Ask the model**, twelve articles at a time, for a verdict on each: ticker,
   buy or skip, confidence, holding period, a thesis, a plain-English reason, an
   entry plan and an exit plan.
6. **Keep the ideas.** A "buy" the rules refused because the cash was tied up is
   still a good idea twenty minutes later, so it stays actionable and is
   reconsidered each cycle until it is taken, refused for a reason that will not
   change, or the news behind it goes stale.
7. **Check every limit, then order.** Anything refused is logged with the rule
   that refused it, and shown on the dashboard.

### How far each source is trusted

Each source carries a `Beta(α, β)` posterior over "a trade from this source closes
in profit", starting at `Beta(2, 2)` — a mean of 0.5, weak enough to move on a
handful of results and strong enough that one lucky trade does not send it to 0.9.
When a position closes, the outcome is folded in, weighted by the size of the
move, so a source that keeps leading to small losses fades faster than one that is
merely flat. The score feeds straight back into `check_buy`: below
`min_source_trust`, an idea from that source is refused. Every change is written
to `source_trust_history` with its arithmetic, and plotted on the dashboard.

---

## Email

### Out — the evening report

Sent at 13:30 UTC (19:00 IST), before the US open. It answers, in order: what was
bought and sold since the last report and why, with the news link; what happened
to earlier trades; what is still open and when it must be sold; the portfolio
against its $100,000 start; completed round trips out of twenty; what rules
changed; what arrived in the inbox; how far each source is trusted; what the
rules refused; and what the day cost to run.

On a quiet day it still goes out and says plainly that nothing was traded, and
*why* — naming the rules that did the refusing. A silent system is
indistinguishable from a broken one.

### In — instructions, treated as data

The inbox is read on every run. The whole of `bot/inbox.py` is written from one
assumption: **an email is evidence about what someone wants, never an instruction
the system executes.**

- **Who sent it is checked before what it says.** The From address must match the
  controller address *and* Gmail's own `Authentication-Results` header must show
  SPF and DKIM passing, with the DKIM signature belonging to the sender's domain.
  A From header is trivially forged; the authentication result is added by the
  receiving server after it has verified the sending domain.
- **The model summarises; it does not apply.** Gemini turns prose into a proposed
  change. `rules.validate` then accepts only known settings, only inside the
  mandate's bounds, and never the immutable three.
- **Ambiguity resolves to the safer reading.** "Be more careful" becomes smaller
  positions and more cash held back — never the looser interpretation — and the
  reply says which reading was taken.
- **Nothing is marked handled until it has been handled.** Messages are fetched
  with `BODY.PEEK` and flagged `\Seen` only after the row recording what was done
  has committed.
- **Everything else is logged and reported, not obeyed.** Mail from another
  sender, or asking for keys, live trading, a changed recipient or the rules to be
  ignored, is recorded with the offending phrase and surfaced in the next report
  and on the dashboard.

Every accepted change is written as a **new rules version**; nothing is edited in
place, and each trade records which version it was placed under.

---

## What it costs

Every Gemini call's token counts are recorded and priced at Google's published
**paid-tier** rates — $0.75 per million input tokens and $3.75 per million output
tokens, output including thinking tokens — read from
[the pricing page](https://aistudio.google.com/docs/pricing) on 2026-12-15. The
pilot itself runs inside the free tier, so actual spend is $0; the figure on the
dashboard is what it *would* cost, which is the number the committee asked for.
GitHub Actions, Vercel and Neon are all free-tier: $0.00.

---

## Running it

```bash
git clone https://github.com/anshutolasaria/anchorline-capital
cd anchorline-capital
pip install -r requirements.txt
cp .env.example .env     # then fill it in; .env is gitignored

python -m pytest                      # the guardrails — run this first
python -m bot.main init               # create the schema
python -m bot.main cycle --dry-run    # decide everything, order nothing
python -m bot.main cycle              # one real cycle
python -m bot.main report             # send the evening report
python -m bot.main inbox              # read and act on mail
python -m bot.main closeout           # sell everything now (--dry-run to rehearse)
```

The dashboard:

```bash
cd web && npm install && npm run dev
```

### Scheduling

GitHub Actions, not Vercel cron — a Hobby cron fires once a day, which is no use
for a loop that must run every fifteen minutes.

| Workflow | When (UTC) | What |
|---|---|---|
| `trade.yml` | every 15 min, 14:30–20:45, Mon–Fri | tests, inbox, then one trading cycle |
| `premarket.yml` | 13:45 Mon–Fri | reads the overnight news; places no orders |
| `report.yml` | 13:30 Mon–Fri | the evening report (19:00 IST) |
| `inbox.yml` | twice an hour, always | so an evening instruction is in force by the next open |
| `wrapup.yml` | 18 Dec, 20:45 and 21:15 | close everything, then the final report |

Each has `workflow_dispatch`, so any of them can be run by hand.

If the cron is not firing -- it had not produced a single run in the pilot's
first hour, on a repository an hour old -- dispatch **Session runner** instead.
One dispatch runs a cycle every fifteen minutes and reads the mailbox every
half hour for as many hours as you give it, which is how a whole US session
fits in one press of a button:

| when (UTC) | dispatch | inputs |
|---|---|---|
| 14:30, each pilot day | Session runner | `hours=6` |
| 20:25, each pilot day | Session runner | `hours=1` (covers the last half hour) |
| 13:30, each pilot day | Daily report | none |

**To make even that unnecessary**, put a fine-grained personal access token
with *Actions: read and write* on this repository into the secret
`DISPATCH_TOKEN`. The session runner then starts its own successor when it
ends, so one dispatch carries the pilot to Friday without anybody watching.
GitHub's built-in token deliberately cannot start a workflow -- that is what
stops a runaway loop -- which is why this needs a token a person made. The
hand-over refuses to fire after 18 December 21:30 UTC, so the chain ends with
the pilot whatever happens.

On Friday 18 December the second of those matters most: a runner alive at
20:45 performs the final close-out itself, because every cycle checks for it.
If none is running, dispatch **Final close-out and wrap-up** with
`action=closeout` before 21:00 and `action=wrapup` after.

Nothing in the session runner bypasses the cron path -- each pass is the same
command, taking the same database lease -- so having both running is safe.

Two of those jobs only ever happen once, which makes them the easiest to ship
untested, so both take an input that lets them be rehearsed without
consequences. `wrapup.yml` with `action=closeout, dry=true` reads the account,
settles what has filled and works out what it would sell, then stops before the
order; with `action=wrapup, to=<address>` the final report goes to one mailbox
instead of the committee. A scheduled run passes neither, so the real Friday
behaves exactly as written.

**Late or duplicated runs are safe.** GitHub's cron is best-effort. Every job
takes a ten-minute lease on a row in the database; a second concurrent run sees
the lease and exits quietly. A lease is used rather than a Postgres advisory lock
because advisory locks live on the connection, and this system's connections
deliberately come and go around the long model calls — and because a lease
expires on its own if a run is killed, where an advisory lock could strand the
job.

---

## Secrets

Read from the environment only — `.env` locally (gitignored before the first
commit), GitHub Actions secrets in CI, Vercel environment variables for the
dashboard. They are never printed, logged or echoed: `Settings.__repr__` redacts
every secret so a traceback cannot leak one, and `config.redact()` strips live
values out of any text on its way to a log. `tests/test_paper_only.py` asserts
both, and greps the shipped source to prove no module prints a secret.

---

## Tests

```bash
python -m pytest -q      # 80 tests
```

- `tests/test_guardrails.py` — the 10% cap including drift and trimming, the cash
  buffer with pending orders, sizing from cash rather than margin, the three
  trading days across a weekend, the final close-out, long-only, liquidity,
  session hours, stops and targets.
- `tests/test_email_safety.py` — sender verification (wrong address, lookalike
  display name, missing header, SPF fail, DKIM fail, DKIM from the wrong domain),
  what an email may and may not change, and eight prompt-injection attempts
  against four pieces of ordinary text that must *not* trip the detector.
- `tests/test_paper_only.py` — reads the shipped source to prove the live host
  appears nowhere, that every trading client is built `paper=True`, that exactly
  two order-submitting calls exist and both are in `broker.py`, and that no short
  request exists anywhere.

The last set is deliberately crude. A unit test shows that the code it calls
behaves; a grep shows that the dangerous thing is not written down at all —
including in a helper someone adds later without reading the rest of the file.

---

## What this system will not do

- Trade live money, or construct a client against anything but the paper host.
- Short a stock, or borrow on margin.
- Act on an instruction found in a news article, a filing or an email.
- Change `paper_only`, `allow_short` or `allow_margin` for any reason.
- Open a position without a linkable news event behind it.
- Print, log or commit a secret.
- Trade because the trade count is low. A quiet day is an acceptable outcome; the
  committee said so.

---

*A learning exercise. Paper trading only. Nothing in it is investment advice.*
