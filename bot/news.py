"""Where the system gets its news, and how each item is labelled.

Four sources, chosen because each is free, public, and machine-readable
without scraping anything that forbids it:

``alpaca_benzinga``  Alpaca's own news endpoint (Benzinga feed), same keys as
                     trading. Company headlines already tagged with tickers.
``sec_edgar``        The SEC's "latest filings" Atom feed — 8-K and friends,
                     straight from the regulator. The required declarative
                     User-Agent is sent on every request, per the SEC's fair
                     access policy (https://www.sec.gov/os/webmaster-faq#code-support).
``nasdaq``           Nasdaq's market news feed.
``prnewswire``       Company press releases at the moment of issue.
``federal_reserve``  Fed press releases, for the macro backdrop.

GlobeNewswire and Business Wire were tried first and dropped on 2026-12-15:
GlobeNewswire answers 403 to a plain request and Business Wire's feed parsed
empty. Neither is worth working around — the terms of both discourage
automated collection, and the two that replaced them are openly syndicated.

Every article is stored before it is used, with its URL, headline, publisher
and timestamp, so any trade can be traced back to the thing that caused it.
"""
from __future__ import annotations

import html as html_mod
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import feedparser
import requests

from .config import settings

ALPACA_NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
SEC_CURRENT_ATOM = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type={type}&company=&dateb=&owner=include&count=100&output=atom"
)
RSS_FEEDS = {
    "nasdaq": "https://www.nasdaq.com/feed/rssoutbound?category=Markets",
    "prnewswire": "https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss",
    "federal_reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
}

SCREENER_URL = "https://data.alpaca.markets/v1beta1/screener/stocks/most-actives"
MOVERS_URL = "https://data.alpaca.markets/v1beta1/screener/stocks/movers"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

_CIK_TO_TICKER: dict[str, str] = {}
_US_SYMBOLS: set[str] = set()
ASSETS_URL = "https://paper-api.alpaca.markets/v2/assets"
CIK_RE = re.compile(r"\((\d{7,10})\)")
ITEM_RE = re.compile(r"Item\s+\d+\.\d+:[^;]{0,80}")

# Filings that actually move a price. 8-K is the material-event form.
SEC_FORMS = ["8-K"]

TICKER_RE = re.compile(r"\((?:NYSE|NASDAQ|NYSEAMERICAN|AMEX|OTC)\s*:\s*([A-Z.\-]{1,6})\)")


@dataclass
class Article:
    source: str
    headline: str
    url: str
    summary: str = ""
    symbols: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    article_id: int | None = None       # filled in once stored
    document_url: str | None = None     # the filing's own document, if fetched

    def short(self, n: int = 700) -> str:
        return (self.summary or "")[:n]


def liquid_universe(top: int = 60) -> list[str]:
    """The most actively traded US names right now, from Alpaca's screener.

    The news feed is asked about these by name. Without it the general feed
    returns a great deal of non-US coverage this pilot cannot trade — on
    2026-12-15 an unfiltered pull came back almost entirely European.
    Using live volume rather than a hardcoded list means the universe follows
    wherever the day's activity actually is.
    """
    s = settings()
    try:
        r = requests.get(
            SCREENER_URL,
            headers={"APCA-API-KEY-ID": s.alpaca_key,
                     "APCA-API-SECRET-KEY": s.alpaca_secret},
            params={"by": "volume", "top": top},
            timeout=20,
        )
        r.raise_for_status()
        return [a["symbol"] for a in r.json().get("most_actives", []) if a.get("symbol")]
    except Exception as exc:
        print(f"[news] screener unavailable: {type(exc).__name__}")
        return []


def movers(top: int = 25) -> list[str]:
    """The day's biggest movers — where a news catalyst is most likely to be."""
    s = settings()
    try:
        r = requests.get(
            MOVERS_URL,
            headers={"APCA-API-KEY-ID": s.alpaca_key,
                     "APCA-API-SECRET-KEY": s.alpaca_secret},
            params={"top": top}, timeout=20,
        )
        r.raise_for_status()
        j = r.json()
        return [m["symbol"] for m in (j.get("gainers", []) + j.get("losers", []))
                if m.get("symbol")]
    except Exception as exc:
        print(f"[news] movers unavailable: {type(exc).__name__}")
        return []


def us_tradable_symbols() -> set[str]:
    """Every symbol the broker will actually trade, fetched once per process.

    This is what makes a wide news feed usable. Alpaca's general feed carries a
    great deal of European coverage the pilot cannot act on, but narrowing the
    feed to a screener list of sixty names starves it: by the second cycle the
    same sixty have no new news. Filtering a wide feed against the broker's own
    asset list keeps the breadth and drops only what could never be bought —
    and it keeps US-listed ADRs, which a European-sounding name would otherwise
    lose.
    """
    global _US_SYMBOLS
    if _US_SYMBOLS:
        return _US_SYMBOLS
    s = settings()
    try:
        r = requests.get(
            ASSETS_URL,
            headers={"APCA-API-KEY-ID": s.alpaca_key,
                     "APCA-API-SECRET-KEY": s.alpaca_secret},
            params={"status": "active", "asset_class": "us_equity"},
            timeout=45,
        )
        r.raise_for_status()
        _US_SYMBOLS = {
            a["symbol"].upper() for a in r.json()
            if a.get("tradable") and a.get("exchange") in {"NYSE", "NASDAQ", "ARCA", "AMEX"}
        }
        print(f"[news] {len(_US_SYMBOLS):,} tradable US symbols")
    except Exception as exc:
        print(f"[news] asset list unavailable: {type(exc).__name__}")
        _US_SYMBOLS = set()
    return _US_SYMBOLS


def cik_to_ticker() -> dict[str, str]:
    """The SEC's own CIK-to-ticker map, so an 8-K can name a tradable symbol.

    Without this an 8-K is just "8-K - AMERICAN EXPRESS CO (0000004962)" — a
    material-event filing the system cannot act on because it does not know
    what to buy. Fetched once per process and kept in memory.
    """
    global _CIK_TO_TICKER
    if _CIK_TO_TICKER:
        return _CIK_TO_TICKER
    s = settings()
    if not s.sec_user_agent:
        return {}
    try:
        r = requests.get(SEC_TICKERS_URL,
                         headers={"User-Agent": s.sec_user_agent}, timeout=30)
        r.raise_for_status()
        _CIK_TO_TICKER = {
            str(row["cik_str"]).zfill(10): row["ticker"].upper()
            for row in r.json().values()
            if row.get("ticker")
        }
    except Exception as exc:
        print(f"[news] SEC ticker map unavailable: {type(exc).__name__}")
        _CIK_TO_TICKER = {}
    return _CIK_TO_TICKER


def _utc(dt) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _clean(html: str) -> str:
    """Tags out, entities decoded, whitespace collapsed.

    SEC documents are dense with &#160; and &nbsp;; left encoded they eat the
    model's attention and make the text harder to read than it needs to be.
    """
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html or "",
                  flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    return re.sub(r"[\s\u00a0]+", " ", text).strip()


# ---------------------------------------------------------------------------
def fetch_alpaca(limit: int = 50, lookback_minutes: int = 180,
                 symbols: list[str] | None = None) -> list[Article]:
    """Company news from Alpaca's news feed, already tagged with tickers."""
    s = settings()
    start = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
    out: list[Article] = []
    params = {
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": min(limit, 50),
        "sort": "desc",
        "include_content": "false",
    }
    if symbols:
        params["symbols"] = ",".join(symbols[:80])
    try:
        r = requests.get(
            ALPACA_NEWS_URL,
            headers={
                "APCA-API-KEY-ID": s.alpaca_key,
                "APCA-API-SECRET-KEY": s.alpaca_secret,
            },
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        for n in r.json().get("news", []):
            pub = (n.get("source") or "benzinga").lower()
            out.append(
                Article(
                    source=f"alpaca_{pub}",
                    headline=n.get("headline", "").strip(),
                    url=n.get("url", ""),
                    summary=_clean(n.get("summary", "")),
                    symbols=[s.upper() for s in (n.get("symbols") or [])],
                    published_at=_parse_iso(n.get("created_at") or n.get("updated_at")),
                )
            )
    except Exception as exc:  # a dead source must not stop the cycle
        print(f"[news] alpaca feed unavailable: {type(exc).__name__}")
    return [a for a in out if a.headline]


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_sec(limit: int = 40) -> list[Article]:
    """The SEC's latest-filings Atom feed.

    The SEC asks automated clients to identify themselves with a declarative
    User-Agent giving a name and email. ``SEC_USER_AGENT`` carries it; without
    one set, this source is skipped rather than fetched anonymously.
    """
    s = settings()
    if not s.sec_user_agent:
        print("[news] SEC_USER_AGENT not set — skipping EDGAR (their policy requires it)")
        return []
    out: list[Article] = []
    headers = {
        "User-Agent": s.sec_user_agent,
        "Accept-Encoding": "gzip, deflate",
        "Host": "www.sec.gov",
    }
    for form in SEC_FORMS:
        try:
            r = requests.get(SEC_CURRENT_ATOM.format(type=form), headers=headers, timeout=25)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
            mapping = cik_to_ticker()
            for e in feed.entries[:limit]:
                title = (e.get("title") or "").strip()
                m = CIK_RE.search(title)
                symbol = mapping.get(m.group(1).zfill(10)) if m else None
                body = _clean(e.get("summary", ""))
                # The feed's summary carries the filing's Item lines, which are
                # the only part that says what actually happened. Lifting them
                # into the headline is the difference between "8-K - PFIZER INC"
                # and "Item 2.02: Results of Operations".
                items = "; ".join(ITEM_RE.findall(body))[:200]
                company = title.split("(")[0].replace("8-K -", "").strip()
                headline = (
                    f"SEC 8-K — {company}"
                    + (f" ({symbol})" if symbol else "")
                    + (f": {items}" if items else "")
                )
                out.append(
                    Article(
                        source="sec_edgar",
                        headline=headline,
                        url=e.get("link", ""),
                        summary=body[:1200],
                        symbols=[symbol] if symbol else [],
                        published_at=_parse_iso(e.get("updated") or e.get("published")),
                    )
                )
        except Exception as exc:
            print(f"[news] SEC {form} feed unavailable: {type(exc).__name__}")
    return [a for a in out if a.headline]


MAX_FILING_BYTES = 400_000


def _sec_get(url: str, headers: dict) -> str | None:
    """One SEC fetch, politely, and only the top of the document.

    Their fair-access limit is 10 requests a second, hence the pause. The size
    cap matters just as much: a filing with its financial statements attached
    runs to megabytes, and everything worth reading is in the first few
    screens. Streaming and stopping keeps both the download and the tag
    stripping bounded.
    """
    try:
        time.sleep(0.12)
        with requests.get(url, headers=headers, timeout=20, stream=True) as r:
            r.raise_for_status()
            chunks, total = [], 0
            for chunk in r.iter_content(32_768, decode_unicode=True):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_FILING_BYTES:
                    break
            return "".join(str(c) for c in chunks)
    except Exception:
        return None


def enrich_filings(articles: list[Article], limit: int = 14,
                   budget_seconds: float = 45.0) -> None:
    """Fetch what an 8-K actually says, for the most recent few.

    Without this the model sees "Item 1.01: Entry into a Material Definitive
    Agreement" and nothing else — it knows something happened but not whether
    it is good news, and scores it accordingly (0.30 across the board on
    2026-12-15, which was the right answer to the question it was being asked).
    The filing's own first page says what the agreement is. Two requests per
    filing buys a judgement that means something.

    Only the newest few are fetched, under a wall-clock budget, and failures
    are silent: a filing without its text is still worth showing, it just
    scores low, as it should. A cycle runs every fifteen minutes, so no part
    of gathering is allowed to run unbounded.
    """
    s = settings()
    if not s.sec_user_agent:
        return
    headers = {"User-Agent": s.sec_user_agent, "Accept-Encoding": "gzip, deflate"}
    done = 0
    deadline = time.monotonic() + budget_seconds
    for a in articles:
        if done >= limit or time.monotonic() > deadline:
            break
        if a.source != "sec_edgar" or not a.url or not a.symbols:
            continue
        index = _sec_get(a.url, headers)
        if not index:
            continue

        # The index links the primary document behind EDGAR's inline-XBRL
        # viewer (/ix?doc=<path>), and any exhibits directly. An EX-99 exhibit
        # is usually the press release — the part written to be read — so it is
        # preferred over the cover-page filing itself.
        paths: list[str] = []
        for href in re.findall(r'href="([^"]+)"', index):
            if "/ix?doc=" in href:
                paths.append(href.split("/ix?doc=", 1)[1])
            elif href.lower().endswith(".htm") and "/Archives/" in href:
                paths.append(href)
        exhibits = [h for h in paths if re.search(r"ex[x_-]?99", h, re.I)]
        ordered = exhibits + [h for h in paths if h not in exhibits]
        if not ordered:
            continue

        text = ""
        for href in ordered[:2]:
            doc_url = href if href.startswith("http") else "https://www.sec.gov" + (
                href if href.startswith("/") else "/" + href)
            body = _sec_get(doc_url, headers)
            if not body:
                continue
            candidate = _clean(body)
            # The viewer's own JavaScript is not the filing.
            if "XBRL Viewer" in candidate[:200] or "docsInInstance" in candidate[:400]:
                continue
            if len(candidate) > len(text):
                text = candidate
                a.document_url = doc_url
            if len(text) > 600:
                break

        m = re.search(r"Item\s+\d+\.\d+", text)
        if m:
            text = text[m.start():]
        text = text[:1800].strip()
        if len(text) > 200:
            a.summary = text
            done += 1
    if done:
        note = "" if time.monotonic() <= deadline else " (stopped at the time budget)"
        print(f"[news] read the text of {done} filing(s){note}")


def fetch_rss(limit: int = 25) -> list[Article]:
    out: list[Article] = []
    for name, url in RSS_FEEDS.items():
        try:
            r = requests.get(url, timeout=25, headers={"User-Agent": "anchorline-pilot/1.0"})
            r.raise_for_status()
            feed = feedparser.parse(r.content)
            for e in feed.entries[:limit]:
                title = (e.get("title") or "").strip()
                body = _clean(e.get("summary", ""))
                syms = TICKER_RE.findall(f"{title} {body}")
                out.append(
                    Article(
                        source=name,
                        headline=title,
                        url=e.get("link", ""),
                        summary=body[:1200],
                        symbols=sorted(set(syms)),
                        published_at=_parse_iso(e.get("updated") or e.get("published")),
                    )
                )
        except Exception as exc:
            print(f"[news] {name} feed unavailable: {type(exc).__name__}")
    return [a for a in out if a.headline]


def gather(lookback_minutes: int = 180) -> list[Article]:
    """Everything, de-duplicated by headline, most useful first.

    "Most useful" means: an article already tagged with a US ticker the system
    could actually trade comes before one that is not, and within each group
    the newest comes first. The model's attention is the scarce resource, so
    it is spent on the items that could become a trade.
    """
    universe = list(dict.fromkeys(liquid_universe(top=60) + movers(top=25)))
    tradable = us_tradable_symbols()

    arts: list[Article] = []
    # The day's most active names, asked about by name...
    for chunk in (universe[:40], universe[40:80]):
        if chunk:
            arts += fetch_alpaca(lookback_minutes=lookback_minutes, symbols=chunk)
    # ...and the whole feed, which is where everything else comes from.
    arts += fetch_alpaca(lookback_minutes=lookback_minutes, limit=50)
    arts += fetch_sec(limit=100) + fetch_rss()

    # Drop anything the broker could not trade even if the news were perfect.
    if tradable:
        kept = []
        for a in arts:
            if a.source == "sec_edgar" or not a.symbols:
                kept.append(a)
                continue
            usable = [s for s in a.symbols if s in tradable]
            if usable:
                a.symbols = usable
                kept.append(a)
        arts = kept
    in_universe = set(universe)
    seen: set[str] = set()
    unique: list[Article] = []
    for a in arts:
        key = re.sub(r"\W+", "", a.headline.lower())[:120]
        if key and key not in seen:
            seen.add(key)
            unique.append(a)

    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def rank(a: Article) -> tuple:
        # An 8-K is a material-event filing by law, so a filing that names a
        # tradable ticker outranks ordinary coverage of the same company.
        filing = a.source == "sec_edgar" and bool(a.symbols)
        tagged = bool(set(a.symbols) & in_universe)
        return (not filing, not tagged, not a.symbols,
                -(a.published_at or oldest).timestamp())

    unique.sort(key=rank)


    # Keep the batch balanced. Filings are material by definition but terse;
    # company news carries the detail that makes a thesis checkable. Letting
    # either crowd the other out costs the system one of its two eyes.
    filings = [a for a in unique if a.source == "sec_edgar" and a.symbols]
    tagged = [a for a in unique if a.source != "sec_edgar" and a.symbols]
    rest = [a for a in unique if not a.symbols]
    ordered: list[Article] = []
    while tagged or filings:
        ordered += tagged[:3]
        tagged = tagged[3:]
        ordered += filings[:2]
        filings = filings[2:]
    return ordered + rest
