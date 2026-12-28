import hashlib
import json
import logging
import os
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from urllib.parse import unquote, urlparse

from ddgs import DDGS
from ddgs.exceptions import DDGSException, TimeoutException

import sources
import config
import freshness
from config import CMI_HOST

_null_logger = logging.getLogger("revamp.null")
_null_logger.addHandler(logging.NullHandler())
_null_logger.propagate = False

# Rival research firms (their market sizes contradict CMI's) and press-release wires that mostly
# carry those firms' report announcements.
_BLOCKED_HOSTS = (
    CMI_HOST, "marketsandmarkets.com", "grandviewresearch.com", "fortunebusinessinsights.com",
    "mordorintelligence.com", "precedenceresearch.com", "verifiedmarketresearch.com",
    "alliedmarketresearch.com", "researchandmarkets.com", "imarcgroup.com", "marketresearchfuture.com",
    "transparencymarketresearch.com", "futuremarketinsights.com", "factmr.com", "persistencemarketresearch.com",
    "technavio.com", "expertmarketresearch.com", "databridgemarketresearch.com", "polarismarketresearch.com",
    "skyquestt.com", "straitsresearch.com", "zionmarketresearch.com", "maximizemarketresearch.com",
    "marketresearch.com", "giiresearch.com", "towardsfnb.com", "towardshealthcare.com", "novaoneadvisor.com",
    "gminsights.com", "reportlinker.com", "einpresswire.com", "openpr.com", "linkedin.com", "youtube.com", "reddit.com", "quora.com", "facebook.com",
    "instagram.com", "pinterest.com", "tiktok.com",
    # More rival-research/report-PR mills surfaced testing niche B2B markets (chemicals, medical
    # device outsourcing) — same "Market Size, Share, Growth" SEO-report pattern as the firms above.
    "kenresearch.com", "morganreedinsights.com", "markwideresearch.com", "techsciresearch.com",
    "sphericalinsights.com", "procurementresource.com", "syndicatedanalytics.com", "dragonsourcing.com",
    "custommarketinsights.com", "marketdigits.com", "statsmarketresearch.com", "coherentsolutions.com",
    "valuemarketresearch.com", "marketgrowthreports.com", "businessresearchinsights.com",
    "researchnreports.com", "marketinsightsreports.com", "globalgrowthinsights.com",
    "emergenresearch.com", "thebusinessresearchcompany.com",
    # Encyclopedia / dictionary / finance-explainer sites: they answer "what is X", never "what
    # happened in X lately" — a "Wealth - Meaning, Types…" page is not market evidence.
    "wikipedia.org", "grokipedia.com", "wallstreetmojo.com", "investopedia.com", "britannica.com",
    "merriam-webster.com", "dictionary.com", "corporatefinanceinstitute.com",
) + tuple(sources.JUNK_HOSTS)

# Title shapes that are never a reported event, whatever the host — including news hits, which the
# regexes below skip. Found in 138 real run logs: finance.yahoo.com alone supplied ~750 hits, mostly
# earnings-call transcripts and stock-pick pieces; rival report ads slipped through on unlisted hosts
# ("Loyalty Management Market worth $23.11 billion by 2032 - Report by MarketsandMarkets").
_JUNK_ANY_TITLE_RE = re.compile(
    r"\bstocks?\b|\bearnings (call|season|preview|report)\b|\bq[1-4]\b.{0,20}\b(earnings|results|scorecard|deep dive)\b"
    r"|\b(call|transcript) highlights\b|\bprice target\b|\bbuy, hold or sell\b|\bzacks\b|\bsaid on its\b"
    r"|\bmarket\b.{0,40}\b(worth|to reach|to hit|projected to|valued at|set to reach)\b.{0,30}\b(billion|million|by 20\d\d)\b"
    r"|\b(report|study) by (marketsandmarkets|grand view|fortune business|mordor|imarc|allied market|"
    r"research and markets|precedence research)\b"
    r"|\bmarket (size|share|forecast|analysis|outlook|report)\b.{0,60}\b20[2-4]\d\b",
    re.IGNORECASE,
)
# Section hubs, home pages, company-profile and event-session pages — "Marketing News | <Site>", "Home
# Page", "Latest ... News", "Company Profile and News". Surfaced by site-restricted text queries, which
# return a site's own landing pages far more often than its articles.
_HUB_TITLE_RE = re.compile(
    r"\b(home ?page|company profile|session details|the home of|coverage of|search results|all (articles|news))\b"
    r"|\blatest\b.{0,40}\bnews\b|\bnews (and|&) (insights|analysis|updates)\b"
    r"|^[^|–]{0,60}\bnews\b\s*[|–-]",
    re.IGNORECASE,
)
# Buyer-guide listicles ("The Best X for 2026"). Dropped on the word-overlap path; kept for the LLM pick.
_BEST_OF_TITLE_RE = re.compile(r"\bthe best\b.{0,60}\b(in|for) 20\d\d\b", re.IGNORECASE)
# A bare company name ("SEI Investments Co.", "Zeta Global Holdings Corp.") is a quote/profile page.
_BARE_COMPANY_TITLE_RE = re.compile(
    r"^[\w .,&'’-]{2,70}\b(corp|corporation|co|inc|ltd|llc|plc|holdings?|group|ag|sa|se|nv)\.?$", re.IGNORECASE
)
# A market-report page: a research firm's (or a report mill's) own listing of a market's size, share, forecast and trends. The CMI report is
# fetched on its own, so another firm's report page is never evidence. It is recognised by its SHAPE, not by a list of sites, because new
# report mills appear faster than any list can be kept: a title that says "<...> Market" followed by a report word ("Market Size, Share, Trends &
# Growth", "Market Research Report", "Market Analysis") or by a year ("Market (2026 - 2033)", "Market 2026", "Market by 2034"), or a host named
# like a report mill ("allmarketanalysis", "dirmarketresearch", "futuremarketreport", "marketintelo"). Dated news gets the narrower title rule.
_REPORT_WORDS = (r"size|share|forecasts?|analysis|outlook|reports?|insights?|trends|growth|statistics|segmentation|opportunit\w*|cagr|study|overview")
_REPORT_YEAR_TAIL = r"|\bmarkets?\b\W{0,8}20[2-4]\d\b|\bmarkets?\b[^|]{0,40}\b(?:by|to|through|till|until)\s+20[2-4]\d\b"
_REPORT_PAGE_TITLE_RE = re.compile(r"\bmarkets?\b(?:\W+\w+){0,3}?\W+(?:" + _REPORT_WORDS + r")\b" + _REPORT_YEAR_TAIL, re.IGNORECASE)
_REPORT_NEWS_TITLE_RE = re.compile(r"\bmarkets?\b(?:\W+\w+){0,3}?\W+(?:size|share|forecasts?|reports?|cagr|outlook)\b" + _REPORT_YEAR_TAIL, re.IGNORECASE)
_REPORT_MILL_HOST_RE = re.compile(
    r"markets?(?:research|reports?|analysis|insights?|intelo|intelligence|size|study|studies|data|stats|trends|growth|decipher|digits|future)"
    r"|(?:research|insights?|reports?|analysis|intelligence)markets?|researchandmarkets")


def report_page_reason(hit: "SearchHit") -> str | None:
    """Why this hit is a market-report page (so not evidence), or None. Trusted trade press is exempt from the title rule."""
    if _REPORT_MILL_HOST_RE.search(re.sub(r"[^a-z0-9]", "", hit.host)):
        return "a market-report site"
    if sources.is_trusted(hit.host):
        return None
    pattern = _REPORT_NEWS_TITLE_RE if hit.is_news else _REPORT_PAGE_TITLE_RE
    return "a market-report page" if pattern.search(hit.title) else None


def listing_page_reason(hit: "SearchHit") -> str | None:
    """Why this hit is a directory, review aggregator, listicle, ranking, guide or webinar page (so not evidence), or None."""
    if sources.is_listing(hit.host):
        return "a directory or review listing site"
    if _RANKING_TITLE_RE.search(hit.title):
        return "an analyst recognition or ranking title"
    return "a listicle, ranking, guide or webinar title" if _LISTING_TITLE_RE.search(hit.title) else None


# Section/landing pages and profile pages ("Newsroom", "Nasdaq Watch", "United States", "Ross Allardice")
# are 1-3 words; real headlines carrying a fact are longer.
_MIN_TITLE_WORDS = 4

# Titles of definition/explainer/directory pages — reference material, not a reported event. Applied to
# text (background) hits only; news hits are dated articles about events and don't need it. "Market Size,
# Share, Growth" is the report-PR SEO pattern itself (a page titled exactly that is a rival firm's own
# report landing page even when its own domain isn't blocklisted yet — found live on markwideresearch.com,
# techsciresearch.com, etc.). The listicle, guide and webinar titles are in _LISTING_TITLE_RE instead.
_DEFINITIONAL_TITLE_RE = re.compile(
    r"\b(meaning|definitions?|glossary)\b|\b(introduction|intro) to\b"
    r"|\bexplained\b|\bfor beginners\b|\b(types|examples|benefits|advantages) of\b"
    r"|\bmarket (size|share),?\s*(share,?\s*)?growth\b|\blist of\b|\b(news|articles?) (archive|index|hub)\b"
    r"|^\s*[\w\s&]+\s(articles|news)\s*$",
    re.IGNORECASE,
)
# Titles of listicles, rankings, directories, comparisons, guides and webinar/eBook promotions — never a reported development
# ("Top 10 Best X Reviewed for 2026", "Top 10 Best X (2026 Review)", "32 Best X Tools", "100 top skin care companies",
# "Best X of 2026"). Applied to every hit, news included, because a dated headline that is itself a roundup or a "vs." piece is
# not a development either. Confirmed live: 7 of 19 kept hits for one run were product roundups, all still rejected by SELECT,
# but they crowded out the real candidates and wasted the match budget.
_LISTING_TITLE_RE = re.compile(
    r"\btop\s+\d+\b|\b\d+\+?\s+(?:top|best|tools|apps|platforms|solutions)\b|\bbest\b.{0,60}?\b(?:of|in|for) 20\d\d\b"
    r"|\bhow to\b|\bguide to\b|\bwhat (?:is|are)\b|\bultimate guide\b|\beverything you need to know\b"
    r"|\bvs\b|\bcomparisons?\b|\balternatives?\b|^\s*reviews?:|\(\d{4}\s*review\)"
    r"|\bwebinars?\b|\be-?books?\b|\bwhite ?papers?\b",
    re.IGNORECASE,
)
# Analyst recognitions and resemblance rankings are never market evidence: a vendor's "named a Leader",
# "recognized as a Leader" or "positioned as a Leader", or the analyst-firm product itself ("PEAK Matrix",
# "Magic Quadrant", "MarketScape", "Forrester Wave"), scores the vendor against a report's criteria — no
# development happened in the market. Recognised by SHAPE, not by a list of firms: new analyst houses and new
# report brands appear constantly, while the phrasing ("named a ... Leader", "positioned as a Leader") is fixed.
# Confirmed live: "UiPath Named a Leader in Everest Group's 2026 Agentic Process Automation PEAK Matrix
# Assessments" was kept for an assessment-services market on the word "Assessments" in its own title, which the
# single-word gate now treats as a market signal (see filter_hits). The patterns pin the ranking phrasing or the
# report brand, so ordinary news is untouched: "Wiz launches new cloud leader for security teams" and
# "Acme, a market leader, acquires Beta" carry neither.
_RANKING_TITLE_RE = re.compile(
    r"\bnamed\s+(?:an?\s+|the\s+)?(?:leader|visionary|challenger|niche player)\b"
    r"|\b(?:recogni[sz]ed|positioned|rated|ranked|cited)\s+as\s+(?:an?\s+|the\s+)?(?:leader|visionary|challenger)\b"
    r"|\b(?:peak matrix|magic quadrant|marketscape|forrester wave)\b",
    re.IGNORECASE,
)

# A vendor's own homepage, login page, or product-marketing page — not a reported event. Found
# live once key-player-name queries became common (LLM-generated queries lean on real company
# names much more than the old fixed templates did): a hit naming a key player plus a generic
# category word was being kept even when the page was just that company's own "Sign in to Zoho
# CRM" or "Zoho | Cloud Software Suite for Businesses" — true, on-topic, and utterly useless as a
# citable fact. Applied only to non-news hits; a dated news article's title legitimately mentioning
# "sign in" or similar would be unusual, but non-news (background) hits are exactly where a
# search engine surfaces a brand's own site for a query built around that brand's name.
_VENDOR_PAGE_TITLE_RE = re.compile(
    r"\bsign(ing)?[\s-]?in\b|\blog[\s-]?in\b|\bcreate (an |your )?account\b"
    r"|^\s*[\w\s&.'-]+\s[|–-]\s*(cloud|software|platform|suite|solutions?)\b",
    re.IGNORECASE,
)

_ADULT_TITLE_RE = re.compile(r"\b(porn\w*|xxx|nsfw|hentai)\b", re.IGNORECASE)
_ADULT_HOST_TOKENS = frozenset({
    "porn", "xxx", "xnxx", "xhamster", "xvideos", "hentai", "redtube", "youporn",
    "brazzers", "pornhub", "sexvid", "anysex", "helloporn", "hqporner", "pussyspace",
})
_ADULT_TLDS = frozenset({"xxx", "porn", "sex", "adult"})


def _is_adult(hit) -> bool:
    # Bare "sex"/"sexual" is deliberately not matched: legitimate coverage (e.g. CMI's
    # Sexual Wellness market) must not be filtered.
    labels = (hit.host or "").split(".")
    if labels and labels[-1] in _ADULT_TLDS:
        return True
    if any(tok in label for label in labels for tok in _ADULT_HOST_TOKENS):
        return True
    return bool(_ADULT_TITLE_RE.search(hit.title or ""))


_STOPWORDS = frozenset({
    "market", "markets", "global", "industry", "the", "and", "of", "for", "by", "in", "on", "a", "an",
    "to", "with", "based", "services", "service", "solutions", "solution", "systems", "system", "other",
})

# Deterministic cutoff for DDGS NEWS evidence, enforced here before SELECT sees the hit so no LLM
# judges freshness. One year — the same 365-day rule freshness.STALE_AFTER applies to the report's
# facts, so nothing the filter keeps is older than the window the rest of the pipeline enforces.
# (The old 6-month window discarded relevant items such as a BARDA cell-line project agreement or
# an EV-charging partnership from four to seven months back.) The writer still has to state each
# dated fact's month and year, so an older item is never passed off as "this week's" news.
_MAX_NEWS_AGE = freshness.STALE_AFTER
# Ordinary web-search (non-news) hits are not held to the news window, since they carry only
# a snippet date at best — but a hit with a visible date older than the pipeline's 12-month
# freshness window (freshness.STALE_AFTER) must not reach SELECT either, or a stale event can end
# up cited in the draft (seen live: a July 2025 acquisition cited as a current development).
_MAX_WEB_AGE = timedelta(days=365)
_PER_QUERY = 8

# Measured success rate per underlying ddgs engine across 63 real run logs (primp response
# codes + "Error in engine" timeouts, tallied directly from backend/logs/*.log):
#   startpage 93%, yahoo(news) 100%, bing 99.5%, grokipedia 100%, wikipedia 99.7%,
#   yahoo(text) 97%  — all kept.
#   brave 0% (429 on literally every one of 525 requests), duckduckgo 37% (403 or timeout on
#   most requests), mojeek 51% (403/timeout on about half) — all cut. These three contributed
#   no usable results while each timeout/retry on them cost up to the full 20s timeout, so they
#   were pure wasted wall-clock time, not just a minor drag.
# ddgs has no "news" engine for grokipedia/wikipedia/startpage, so the news-category backend
# list is narrower than the text-category one. This installed ddgs version also doesn't
# register "bing" as an available TEXT backend (confirmed live: "bing - backends do not exist
# or are disabled" — bing.py exists but isn't wired up for the text category here), even though
# bing_news works fine for the news category.
#
# grokipedia and wikipedia were later cut as well, despite their ~100% success rate: they are
# encyclopedia TITLE lookups (limit=1), so a query like "wealth management platform …" returns the
# dictionary-style "Wealth" entry — reliable, but never evidence of a market development.
# startpage was cut as well: bot-challenged (0 results on 16/16 calls in a 2026-10-13 test),
# so it added only latency.
_NEWS_BACKENDS = "bing,yahoo"
# Re-tested live 2026-10-18 (ddgs 9.15.0). "bing" is NOT a registered text engine here: passing it makes
# ddgs silently fan out to every text engine (brave 429 on all calls, grokipedia 502, mojeek 403, plus
# wikipedia/grokipedia title lookups). Single engines are flaky (yahoo alone: plain queries only; startpage,
# mojeek, duckduckgo alone: nothing), but this explicit combination returned 7 hits for both plain and
# site:-restricted queries in 2-4s, without the engines that only fail or add encyclopedia entries.
# Re-tested live 2026-12-28 (8 real topic queries): startpage, yahoo, duckduckgo alone answer "No results found" and mojeek times out (10 s) on every query, while google returns real pages; this list returned 5-8 relevant pages for 5 of 8 queries in 1-3 s. mojeek is cut for its timeouts.
_TEXT_BACKENDS = "google,yahoo,startpage,duckduckgo"

# Search providers throttle rapid-fire bursts from one IP (we watched DDG stall every
# query after several runs in quick succession, and logs show Brave 429-ing and DuckDuckGo's
# own endpoint 403-ing on nearly every query even at the old pacing). So: never parallel,
# a wide randomized politeness gap between queries (comfortably under the ~30 req/min figure
# commonly cited as DDG's unofficial throttling threshold — DDG publishes no official number),
# and retries with backoff on timeouts instead of instant zero-results.
_QUERY_TIMEOUT_S = 6   # short on purpose: a blocked network must cost seconds, not minutes (see ddgs_disable)
_QUERY_DELAY_S = 4.0  # base gap between queries (+ up to 2.5s jitter)
_INTRA_QUERY_DELAY_S = 2.0  # base gap between the news and text calls of one query (+ jitter)
_QUERY_RETRIES = 0     # no retries: the first timeout or challenge turns DDGS off instead (see ddgs_disable)
DDGS_PAUSE_S = 30 * 60  # how long DDGS stays off, process-wide, once a call has hit a challenge or a timeout, or DDGS_EMPTY_LIMIT empty answers in a row
# At most this many zero-result QUOTED queries a run are retried without their quotes (and only while their section, or for
# the DDGS lanes the whole lane, has no hit yet): every retry is one more request on a throttled engine.
UNQUOTED_RETRIES = 3


@dataclass
class SearchHit:
    title: str
    snippet: str
    url: str
    source: str
    date: datetime | None
    # True for d.news() results (carry a real, verifiable date) vs d.text() results (ddgs returns
    # no date field for these at all — see _ddgs below). Only is_news hits can ever be cited as
    # "ongoing trend" evidence; text hits are background/definitional context only.
    is_news: bool = False
    # Query-relevant paragraphs from the article page itself (feeds.attach_excerpts), when the page was
    # readable. Empty for hits that only have a headline and snippet.
    excerpt: str = ""
    # The article page's full text split into paragraphs (feeds.ExcerptReader); empty when the page was not readable.
    paragraphs: list[str] = field(default_factory=list)
    # "claim" for pages retrieved to back one claim of the original article (claim_id), else "market".
    scope: str = "market"
    claim_id: str = ""
    # The rules that kept this hit in filter_hits ("tokens", "topic_terms", ...), set when it passes.
    # strong_hit_count reads them to judge how strongly the kept pool actually names the market.
    keep_rules: list[str] | None = None
    # The evidence sections whose queries found this hit (sections.SECTIONS); a hit found by two sections' queries keeps both.
    sections: list[str] = field(default_factory=list)
    # The Bing query string that found this hit (set in feeds._Bing.search; empty for RSS-feed and DDGS hits, which no
    # query owns). The query-yield measurement reads it; on a duplicate the first query wins.
    query: str = ""

    def __post_init__(self) -> None:
        # a feed can hand the publisher's name percent-encoded ("Morningstar%2c Inc."); it is written into the article as a name
        if self.source and "%" in self.source:
            self.source = unquote(self.source)

    @property
    def host(self) -> str:
        return urlparse(self.url).netloc.lower().removeprefix("www.")

    def add_sections(self, names) -> None:
        for n in names:
            if n not in self.sections:
                self.sections.append(n)


# --------------------------------------------------------------- dev-only disk cache (config.SEARCH_CACHE)
# See config.SEARCH_CACHE — enabled only via CMI_SEARCH_CACHE=1, for iterating on dev runs of the
# same market without re-hitting rate-limited engines. One tiny JSON file per (kind, query) under
# config.SEARCH_CACHE_DIR; live fetch paths are untouched when disabled. scope/claim_id/excerpt are
# deliberately NOT stored: they are set by the caller AFTER the search, so a cached hit must arrive
# blank and get its caller-side annotations exactly at a fresh hit would.
def _cache_path(kind: str, query: str):
    h = hashlib.sha256(f"{kind}|{query}".encode("utf-8")).hexdigest()[:24]
    return config.SEARCH_CACHE_DIR / f"{h}.json"


def _hit_to_cache(h: SearchHit) -> dict:
    return {"title": h.title, "snippet": h.snippet, "url": h.url, "source": h.source,
            "date": h.date.isoformat() if h.date else None, "is_news": h.is_news}


def _hit_from_cache(d: dict) -> SearchHit:
    date = None
    if d.get("date"):
        try:
            date = datetime.fromisoformat(d["date"])
        except ValueError:
            pass
    return SearchHit(d.get("title", ""), d.get("snippet", ""), d.get("url", ""), d.get("source", ""), date, bool(d.get("is_news")))


def cache_lookup(kind: str, query: str) -> list[SearchHit] | None:
    """The cached results for one (kind, query), or None on a miss/expiry/corruption (which callers
    treat exactly like needing a live fetch). Never raises."""
    if not config.SEARCH_CACHE:
        return None
    try:
        blob = json.loads(_cache_path(kind, query).read_text(encoding="utf-8"))
        if time.time() - blob["t"] <= config.SEARCH_CACHE_TTL_S:
            return [_hit_from_cache(h) for h in blob.get("hits") or []]
    except OSError:
        pass  # absent cache behaves like a miss
    except Exception:
        logging.getLogger("revamp.cachecorrupt").debug("corrupt cache entry ignored", exc_info=True)
    return None


def cache_store(kind: str, query: str, hits: list[SearchHit]) -> None:
    """Record one successful engine answer to disk. Best-effort: any cache bookkeeping failure is
    swallowed — search must never break because the cache could not write. Atomic via temp+replace
    (concurrent writes to the same key come from the parallel evidence threads)."""
    if not config.SEARCH_CACHE:
        return
    try:
        path = _cache_path(kind, query)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}{threading.get_ident()}")
        tmp.write_text(json.dumps(
            {"t": time.time(), "hits": [_hit_to_cache(h) for h in hits]}, ensure_ascii=False,
        ), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _parse_date(raw) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw) if "T" in raw or "-" in raw[:5] else parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_REL_UNITS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}
_ABS_DATE_RE = re.compile(r"^\s*([A-Za-z]{3,9})\.? (\d{1,2}), (\d{4})\s*[·\-–—]")
_REL_DATE_RE = re.compile(r"^\s*(\d+)\s+(minute|hour|day|week|month|year)s?\s+ago\s*[·\-–—]", re.IGNORECASE)


def _snippet_date(snippet: str) -> datetime | None:
    """Text results carry no date field, but search engines often prefix the snippet with one
    ("Mar 3, 2025 · …", "3 days ago · …"). Only a date at the very START of the snippet counts —
    a date mentioned mid-sentence is about the content, not when the page was published."""
    m = _ABS_DATE_RE.match(snippet or "")
    if m:
        try:
            return datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}", "%b %d %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    m = _REL_DATE_RE.match(snippet or "")
    if m:
        return datetime.now(timezone.utc) - timedelta(days=int(m.group(1)) * _REL_UNITS[m.group(2).lower()])
    return None


def _news(d: DDGS, query: str) -> list[SearchHit]:
    # DDGS only offers d/w/m/y, so "y" is the narrowest limit that covers the 12-month window;
    # _MAX_NEWS_AGE then trims it to 365 days. Without any limit the engines return
    # relevance-ranked news from any time and most per-query slots go to years-old items.
    return [
        SearchHit(r["title"], r.get("body", ""), r["url"], r.get("source", ""), _parse_date(r.get("date")), is_news=True)
        for r in d.news(query, max_results=_PER_QUERY, backend=_NEWS_BACKENDS, timelimit="y")
    ]


def _text(d: DDGS, query: str, logger: logging.Logger = _null_logger) -> list[SearchHit]:
    hits = [
        SearchHit(r["title"], r.get("body", ""), r["href"], "", _snippet_date(r.get("body", "")), is_news=False)
        for r in d.text(query, max_results=_PER_QUERY, backend=_TEXT_BACKENDS)
    ]
    query_tokens = _content_tokens(query)
    if hits and query_tokens and not any(
        shared_words(query_tokens, _content_tokens(f"{hit.title} {hit.snippet}")) for hit in hits
    ):
        logger.warning(f"[search] text {query!r}: engine returned {len(hits)} result(s) unrelated to the query — batch discarded")
        return []
    return hits


# DDGS is only a last fallback, and on a blocked network every failing query used to cost ~75 s (three attempts of ~20 s) while
# the run waited. A timeout, challenge page or any other error switches DDGS off at once for the rest of the run and for
# DDGS_PAUSE_S after it, process-wide, so the next runs do not pay for it again either. "No results found" is a normal answer to a
# niche query, so it pauses DDGS only after DDGS_EMPTY_LIMIT of them in a row (counted per kind; a successful search resets its kind's count).
DDGS_EMPTY_LIMIT = 3  # "No results found" this many times in a row means the engines are refusing this network
_ddgs_empty_in_a_row = {"news": 0, "text": 0}  # per kind: news answering says nothing about the text engines
_ddgs_disabled_until = 0.0
_DDGS_FLAG_LOCK = threading.Lock()


def ddgs_available() -> bool:
    return time.monotonic() >= _ddgs_disabled_until


def ddgs_disable(logger: logging.Logger, why: str) -> None:
    """Stop using DDGS for DDGS_PAUSE_S; logged once per pause, however many calls fail together."""
    global _ddgs_disabled_until
    with _DDGS_FLAG_LOCK:
        was_on = ddgs_available()
        _ddgs_disabled_until = time.monotonic() + DDGS_PAUSE_S
    if was_on:
        logger.warning(f"[search] DDGS is blocked or empty here ({why}); not using it again for {DDGS_PAUSE_S // 60} minutes")


def _attempt(fn, d: DDGS, query: str, kind: str, logger: logging.Logger) -> list[SearchHit]:
    """One search call (news OR text) with timeout retries. Never raises: the two calls for a
    query must fail independently — previously a text-search "No results found." escaped from the
    shared function and discarded the news hits already collected, wiping out every query.

    With the dev-only cache on (config.SEARCH_CACHE), the successful result of each (kind, query)
    is reused instead of re-hitting DDGS; the retry loop stays outside the cache, so a transient
    engine failure inside fn is never recorded as an empty answer."""
    for attempt in range(_QUERY_RETRIES + 1):
        try:
            cached = cache_lookup(kind, query)
            if cached is not None:
                logger.info(f"[cache] {kind} {query!r}: {len(cached)} cached result(s)")
                return cached
            hits = fn(d, query)
            with _DDGS_FLAG_LOCK:
                _ddgs_empty_in_a_row[kind] = 0
            cache_store(kind, query, hits)
            return hits
        except TimeoutException as e:
            if attempt < _QUERY_RETRIES:
                wait = 3.0 * (attempt + 1)
                logger.warning(f"[search] {kind} {query!r} timed out (attempt {attempt + 1}); retrying in {wait:.0f}s")
                time.sleep(wait)
            else:
                ddgs_disable(logger, f"{kind} {query!r} timed out")
                return []
        except DDGSException as e:
            # Challenges and other errors pause at once. "No results found" is what a blocked engine says too, but also a
            # niche query's honest answer, so it pauses only after DDGS_EMPTY_LIMIT of them in a row.
            if "no results found" not in str(e).lower():
                ddgs_disable(logger, f"{kind} {query!r}: {type(e).__name__}: {str(e)[:120]}")
                return []
            with _DDGS_FLAG_LOCK:
                _ddgs_empty_in_a_row[kind] += 1
                refused = _ddgs_empty_in_a_row[kind] >= DDGS_EMPTY_LIMIT
                if refused:
                    _ddgs_empty_in_a_row[kind] = 0
            if refused:  # outside the lock: ddgs_disable takes it too
                ddgs_disable(logger, f"{DDGS_EMPTY_LIMIT} searches in a row found nothing; last: {kind} {query!r}")
            else:
                logger.info(f"[search] {kind} {query!r}: no results")
            return []
        except Exception as e:  # one failed provider/query must not sink the run; search is best-effort
            ddgs_disable(logger, f"{kind} {query!r}: {type(e).__name__}: {str(e)[:120]}")
            return []
    return []


# DDGS politeness is per REQUEST, per kind. News calls go to the news engines (bing, yahoo) and text calls to the text
# engines (startpage, mojeek, yahoo, duckduckgo), so the two kinds can run side by side without either engine seeing more
# than one request per gap; within a kind, any two requests, from the market fallback or the claim stage, are spaced by
# the gap. (The old single lock, held for a whole run, made the claim stage wait for the entire market fallback and made
# every query do its news call, a pause, then its text call, one after the other.)
_DDGS_LOCKS = {"news": threading.Lock(), "text": threading.Lock()}
_ddgs_last_end = {"news": 0.0, "text": 0.0}


@contextmanager
def _ddgs_gate(kind: str):
    with _DDGS_LOCKS[kind]:
        wait = _ddgs_last_end[kind] + _QUERY_DELAY_S + random.uniform(0, 2.5) - time.monotonic()
        if _ddgs_last_end[kind] and wait > 0:
            time.sleep(wait)
        try:
            yield
        finally:
            _ddgs_last_end[kind] = time.monotonic()


def _lane(kind: str, fn, queries: list[str], logger: logging.Logger) -> list[SearchHit]:
    """One kind of DDGS call (news or text) for every query, in order, each request through that kind's gate."""
    out: list[SearchHit] = []
    retries = UNQUOTED_RETRIES
    with DDGS(timeout=_QUERY_TIMEOUT_S) as d:
        for q in queries:
            if not ddgs_available():
                break
            with _ddgs_gate(kind):
                batch = _attempt(fn, d, q, kind, logger)
            if not batch and not out and retries > 0 and ddgs_available() and '"' in q and "site:" not in q:
                # A quoted phrase plus extra words is the most over-constrained shape there is
                # (15 of 24 Bing queries in one run found nothing): retry once unquoted, where a
                # multi-word term is an implicit AND rather than a hard requirement. filter_hits
                # re-checks relevance, so widening the query is safe. Each retry is an extra request, so it is
                # spent only while the lane has found nothing at all yet, and at most UNQUOTED_RETRIES times.
                retries -= 1
                unquoted = " ".join(q.replace('"', "").split())
                logger.info(f"[search] {kind} {q!r} gave 0 result(s); retrying without the quotes: {unquoted!r}")
                with _ddgs_gate(kind):
                    batch = _attempt(fn, d, unquoted, kind, logger)
            logger.info(f"[search] {kind} {q!r}: {len(batch)} raw result(s)")
            out += batch
    return out


def run_searches(queries: list[str], logger: logging.Logger = _null_logger) -> list[SearchHit]:
    """DDGS news and text searches for every query. The two kinds run concurrently, each one query at a time with a
    politeness gap, so the wall time is that of the slower kind, not the sum of both."""
    if not ddgs_available():
        return []
    with ThreadPoolExecutor(2) as ex:
        news_f = ex.submit(_lane, "news", _news, queries, logger)
        text_f = ex.submit(_lane, "text", lambda d, q: _text(d, q, logger), queries, logger)
        news, text = news_f.result(), text_f.result()
    logger.info(f"[search] DDGS: {len(news)} news + {len(text)} text raw result(s) from {len(queries)} queries")
    return news + text


def run_text_searches(queries: list[str], logger: logging.Logger = _null_logger) -> list[SearchHit]:
    """Text-only DDGS queries (no news call): used for CLAIM BACKING, whose useful sources are explainers,
    encyclopedias and reference pages — kinds of pages that never appear in a news index. Same per-request text gate as
    the market fallback's text lane."""
    hits: list[SearchHit] = []
    if not ddgs_available():
        return hits
    with DDGS(timeout=_QUERY_TIMEOUT_S) as d:
        for q in queries:
            if not ddgs_available():
                break
            with _ddgs_gate("text"):
                batch = _attempt(lambda d, q: _text(d, q, logger), d, q, "text", logger)
            logger.info(f"[claim-search] query {q!r} -> {len(batch)} raw result(s)")
            hits += batch
    return hits


def _content_tokens(text: str) -> set[str]:
    """The text's content words, plus each short word joined to its neighbour ('healthcare_it', see _identity_words),
    so a market named with a short word can be matched by the pair."""
    words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _STOPWORDS}
    return words | _short_word_pairs(text)


# ---------------------------------------------------------------------------------------- word forms
# ONE notion of "the same word" for every market-word comparison (the hit gate, topic-term patterns, key-player vs
# market words, claim overlap, publisher-feed stems). Comparing exact surface tokens made a "charger" market miss
# "EV charging demand grew 8%" (charging != charger) and made required ['electric', 'vehicle'] miss "EV": 166 hits of
# one live run were dropped as "no topical overlap", many of them on-target.
#
# word_keys(w) is the set of family keys of one word; two words are the same word when their key sets intersect:
#   - a plain word (or its plural) has the key  stem            ("charge", "charges" -> {"charg"})
#   - an -ing / -ed form has both               stem and stem+  ("charging"          -> {"charg", "charg+"})
#   - an agentive / -ation form has only        stem+           ("charger", "chargers" -> {"charg+"})
# so charger ~ charging ~ charge-ing, printer ~ printing, scanner ~ scanning, translation ~ translator ~ translated,
# testing ~ tests — but a bare word never equals its agentive derivative: "marketer" is not "market" coverage, and -or is
# never stripped, so "projector" is not a "project" word. Every stripped form must leave a stem of >= 4 letters (-ing, -ed)
# or >= 5 (-er, -ation), so "string", "bring", "order", "station" and short words stay whole.
_AGENT_SUFFIXES = ("ator", "ation", "er")  # a plural -s is stripped before these are tried
_INFLECT_SUFFIXES = ("ing", "ed")


@lru_cache(maxsize=8192)
def word_keys(word: str) -> frozenset[str]:
    w = word.lower()
    if len(w) <= 3 or not w.isalpha():
        return frozenset({w})
    if w.endswith("ies") and len(w) > 5:
        w = w[:-3] + "y"
    elif w.endswith(("ches", "shes", "xes", "sses", "zzes")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]

    def clean(stem: str) -> str:
        if len(stem) >= 5 and stem[-1] == stem[-2] and stem[-1] not in "aeiouls":
            stem = stem[:-1]  # "scann" -> "scan", "runn" -> "run"
        return stem[:-1] if len(stem) >= 5 and stem.endswith("e") else stem

    for suf in _AGENT_SUFFIXES:
        if w.endswith(suf):
            # "-ation"/"-ator" keep the 'at' of the verb they came from: translation/translator -> "translat"
            stem = w[:-len(suf)] + ("at" if suf in ("ation", "ator") else "")
            if len(stem) >= 5:
                return frozenset({clean(stem) + "+"})
    for suf in _INFLECT_SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            stem = clean(w[:-len(suf)])
            return frozenset({stem, stem + "+"})
    return frozenset({clean(w)})


def same_word(a: str, b: str) -> bool:
    return a == b or bool(word_keys(a) & word_keys(b))


def has_word(word: str, tokens) -> bool:
    """`word` is among `tokens` as the same word (whole word, plural, -ing/-er family, abbreviation expansion)."""
    if word in tokens:
        return True
    keys = word_keys(word)
    return any(keys & word_keys(t) for t in tokens)


def shared_words(words, tokens) -> set[str]:
    """The `words` that `tokens` carry as the same word (the family-aware form of `words & tokens`)."""
    return {w for w in words if has_word(w, tokens)}


# Abbreviations that stand for words of a market name. Besides these well-known ones, abbreviations are DERIVED from the
# market's own name (abbreviations_for): the initials of consecutive words, 'electric vehicle' -> 'ev'.
_KNOWN_ABBREVIATIONS = {
    "ev": ("electric", "vehicle"), "ai": ("artificial", "intelligence"), "iot": ("internet", "things"),
    "ml": ("machine", "learning"), "crm": ("customer", "relationship", "management"),
    "erp": ("enterprise", "resource", "planning"), "hr": ("human", "resources"), "vr": ("virtual", "reality"),
    "ar": ("augmented", "reality"), "bi": ("business", "intelligence"), "sme": ("small", "medium", "enterprise"),
}
# Uppercase letter pairs that are everyday words / times, never a market's abbreviation.
_NOT_ABBREVIATIONS = frozenset({"am", "pm", "us", "uk", "eu", "tv", "or", "an", "as", "at", "be", "by", "do", "go",
                                "he", "if", "in", "is", "it", "me", "my", "no", "of", "on", "so", "to", "up", "we"})


def abbreviations_for(phrases: list[str]) -> dict[str, tuple[str, ...]]:
    """abbreviation -> the words it stands for: the well-known ones plus the initials of every run of 2-4 consecutive
    content words of the market names ('electric vehicle charger' -> 'ev' = electric vehicle). Initials of a run that
    is an everyday word or time ('pm', 'tv') are skipped."""
    out = dict(_KNOWN_ABBREVIATIONS)
    for p in phrases:
        words = [w for w in re.findall(r"[a-z0-9]+", p.lower()) if w not in _STOPWORDS and w not in _REGION_LETTERS
                 and w not in ("global", "market", "markets")]
        for n in (2, 3, 4):
            for i in range(len(words) - n + 1):
                run = words[i:i + n]
                abbr = "".join(w[0] for w in run)
                if all(w.isalpha() and len(w) > 2 for w in run) and abbr not in _NOT_ABBREVIATIONS:
                    out.setdefault(abbr, tuple(run))
    return out


_ABBR_IN_TEXT_RE = re.compile(r"\b([A-Z]{2,5})s?\b")


def abbreviation_words(raw_text: str, abbrs: dict[str, tuple[str, ...]]) -> set[str]:
    """The words that abbreviations written in the CASED text stand for ("EV charging" -> electric, vehicle). Only an
    uppercase token counts: 'ev'/'pm' in lower case are ordinary letter pairs."""
    out: set[str] = set()
    for m in _ABBR_IN_TEXT_RE.finditer(raw_text):
        out.update(abbrs.get(m.group(1).lower(), ()))
    return out


def gate_terms(phrases: list[str]) -> tuple[set[str], list[str]]:
    """Single-word and full-phrase vocabulary derived from curated market/segment names."""
    tokens: set[str] = set()
    for p in phrases:
        tokens |= _content_tokens(p)
    full = [p.lower() for p in phrases if len(p.split()) >= 2]
    return tokens, full


# Category words real coverage swaps for the market name's head noun ("software" ->
# "platform", "martech", "agentic", …). A hit naming any of these still names the same kind
# of thing, so they count as the head matching.
_TECH_HEAD_SYNONYMS = frozenset({
    "software", "platform", "platforms", "saas", "app", "apps", "application",
    "applications", "tool", "tools", "technology", "technologies", "tech",
    "martech", "adtech", "cloud", "automation", "agentic",
})

# Product words that mark a software market's own story beyond the market's tokens and topic terms: a
# headline naming a key player together with one of these ("monday.com brings voice and AI agents into
# its work management platform", "Asana completes acquisition of StackAI, a no-code AI workflow
# platform", "Asana launches Dash, a personal AI chief of staff") is this market's news even when it
# holds no market token and no topic term — one live run kept only 1 of 3 such player stories for an
# Agile project management market and the sub-segments went unbacked. Chosen so a Patch Tuesday /
# Windows-update story ("fixes for Windows enterprise users") still carries none of them, and so a
# non-software market (a "services" head, say) gains nothing.
_PLAYER_PRODUCT_RE = re.compile(
    r"\b(?:platforms?|apps?|applications?|software|suites?|workflows?|saas|ai|productivity)\b", re.IGNORECASE)

# A market-name modifier seen in this share of catalog keywords or more is too common to
# identify one market, so the gate doesn't require it. Kept at 0.5%: at 1% "digital"
# (71 of 9,564 catalog names, 0.74%) counted as specific and became required, which
# dropped real market news phrased as e.g. "agentic marketing" or "marketing platform".
_GENERIC_DF_THRESHOLD = 0.005


def _ordered_market_tokens(phrase: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", phrase.lower())
    while words and words[0] == "global":
        words.pop(0)
    while words and words[-1] in ("market", "markets"):
        words.pop()
    return [w for w in _identity_words(" ".join(words)) if len(w) > 2]


# Region letters ("US Healthcare IT", "UK fintech") qualify where a market is, not which market it is.
_REGION_LETTERS = frozenset({"us", "uk", "eu"})


def _identity_words(text: str) -> list[str]:
    """The words of `text` that can identify a market, in order: stopwords dropped, and a short word ('it', 'ai', '5g',
    'ev') joined to the word before it, or after it when it comes first ('healthcare_it', 'ai_healthcare'). On its own a
    short word is a pronoun or a letter pair any text carries, so dropping it turned the Healthcare IT Market into the
    healthcare market; joined, it names the market only where the text writes the pair (_short_word_pairs)."""
    words = _plain_words(text)
    out: list[str] = []
    for i, w in enumerate(words):
        if len(w) > 2:
            tok = w
        elif i:
            tok = words[i - 1] + "_" + w
        else:
            tok = w + "_" + words[i + 1] if len(words) > 1 else w
        if tok not in out:
            out.append(tok)
    return out


def _plain_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS and w not in _REGION_LETTERS]


def _short_word_pairs(text: str) -> set[str]:
    """Every short word of the text joined to the word before it and to the word after it, so whichever way a market name
    joins its short word (_identity_words) the text's pair is there when the text writes the name."""
    words = _plain_words(text)
    out: set[str] = set()
    for i, w in enumerate(words):
        if len(w) <= 2:
            out |= {words[i - 1] + "_" + w} if i else set()
            out |= {w + "_" + words[i + 1]} if i + 1 < len(words) else set()
    return out


@lru_cache(maxsize=1)
def _catalog_token_freq() -> dict[str, float]:
    """Share of catalog report keywords containing each word. A market-name word found across
    many catalog keywords ("management", "digital") can't discriminate one market from another,
    so the gate doesn't require it; a rare word ("propionate", "tourette") is the market's
    actual identity and is always required."""
    import reports
    entries = reports.catalog()
    if not entries:
        return {}
    df: dict[str, int] = {}
    for e in entries:
        for w in {w for w in re.findall(r"[a-z0-9]+", (e.keyword or "").lower())
                  if len(w) > 2 and w not in _STOPWORDS}:
            df[w] = df.get(w, 0) + 1
    return {w: c / len(entries) for w, c in df.items()}


def _gate_for_phrase(phrase: str, freq: dict[str, float]) -> tuple[str, list[str], set[str], list[str]] | None:
    """(head, required, generic, non_head) for one market phrase. English noun phrases put the
    head noun last ("digital marketing SOFTWARE"); the modifiers before it are required only
    when rare enough in the catalog to actually identify this market."""
    toks = _ordered_market_tokens(phrase)
    if not toks:
        return None
    head, non_head = toks[-1], toks[:-1]
    generic = {t for t in non_head if freq.get(t, 0.0) >= _GENERIC_DF_THRESHOLD}
    required = [t for t in non_head if t not in generic] or list(non_head)
    return head, required, generic, non_head


def _word_or_compound(token: str, hit_tokens: set[str]) -> bool:
    """The market word as a whole word, or at the start of a short compound built on it ("wealth" -> "wealthtech").
    Whole-word matching alone dropped "Leading Wealthtech Platform for Independent Advisors" for a wealth-platform market."""
    return has_word(token, hit_tokens) or (len(token) >= 5 and any(
        w.startswith(token) and len(w) - len(token) <= 5 for w in hit_tokens
    ))


def stem_hit(word: str, stem: str) -> bool:
    """A word matches a market-identity stem as the same word (word_keys: plural, -ing/-er family), or by prefix only
    when the stem is long enough to identify something ("wealth" -> "wealthtech"). A 3-letter stem such as "web" must
    not match by prefix: it matches "website" in every press release's boilerplate and "web shells" in every security
    story."""
    return same_word(word, stem) or (len(stem) >= 5 and word.startswith(stem))


def _word_plural_or_compound(token: str, hit_tokens: set[str]) -> bool:
    """The market word as a whole word, its plural, or the first half of a compound built on it
    ("wealth" -> "wealthtech"). Unlike the prefix stem match, a derived word is NOT a match:
    "projector" is a different product from a "project" market and "marketer" is not market
    coverage, so the extension must be long enough to be a word of its own rather than a
    grammatical ending."""
    if has_word(token, hit_tokens):
        return True
    return len(token) >= 5 and any(
        w.startswith(token) and 4 <= len(w) - len(token) <= 8 for w in hit_tokens
    )


def compile_topic_terms(terms: list[str]) -> list[tuple[str, re.Pattern]]:
    """(term, pattern) pairs for the topic vocabulary the query-writing step produced. A pattern
    matches the term as a whole word/phrase (plural allowed). A TWO-word term also gets proximity
    patterns, both word orders, with at most two words between them: "EV smart charging" must
    count for the topic term "EV charging", whose words appear one word apart, and a plain
    phrase match misses that word order."""
    out: list[tuple[str, re.Pattern]] = []
    for t in terms:
        t = re.sub(r"\s+", " ", str(t).strip().lower())
        if len(t) < 3:
            continue
        words = t.split()
        alts = [_word_alternation(w) for w in words]
        out.append((t, re.compile(r"\b" + " ".join(alts) + r"\b", re.IGNORECASE)))
        if len(words) == 2:
            gap = r"(?:\W+\w+){0,2}\W+"
            out.append((t, re.compile(r"\b" + alts[0] + gap + alts[1] + r"\b", re.IGNORECASE)))
            out.append((t, re.compile(r"\b" + alts[1] + gap + alts[0] + r"\b", re.IGNORECASE)))
    return out


_FORM_SUFFIXES = ("", "s", "es", "ing", "ings", "ed", "er", "ers", "ation", "ations")


def _word_alternation(word: str) -> str:
    """Regex alternation of the written forms of one topic-term word that are the SAME word (word_keys): "charger" ->
    charger|chargers|charging|charged ... so the term "ev charger" also matches "EV charging". Candidates are generated
    from the word's stem and kept only when same_word agrees, so the patterns can never match more than the shared
    comparison does. A word that is not plain letters keeps just an optional plural."""
    if not word.isalpha() or len(word) <= 3:
        return re.escape(word) + "s?"
    stems = {word, word.rstrip("s")}
    for k in word_keys(word):
        base = k.rstrip("+")
        stems |= {base, base + "e", base + base[-1], base + "at"}
    forms = {s + suf for s in stems for suf in _FORM_SUFFIXES if s and same_word(s + suf, word)}
    forms.add(word)
    return "(?:" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + ")"


def _head_matched(head: str, hit_tokens: set[str]) -> bool:
    if has_word(head, hit_tokens):
        return True
    return head in _TECH_HEAD_SYNONYMS and bool(_TECH_HEAD_SYNONYMS & hit_tokens)


def _title_has_market_word(head: str, title_tokens: set[str]) -> bool:
    """The market's identity word is in the HEADLINE itself — whole word, plural, short compound built on it, or a
    category synonym of a software head. A snippet-only match does not count (the title, not the snippet, is what the
    publisher wrote as the story). Google News hits carry no snippet at all (feeds._gnews_hit blanks it), so for a
    one-word market the title is often the ONLY market signal a hit has; requiring a topic term or the full phrase on
    top of it dropped five on-market assessment headlines in a replay while the SAME rule was still needed to drop
    "Trump Has Grown Angrier With Vance Since Midterms, Report Says", whose only 'assessment' was in its snippet."""
    return _head_matched(head, title_tokens) or _word_plural_or_compound(head, title_tokens)


# A key player whose name is also an ordinary English word — a weekday or month ("Monday",
# "March") or a common noun ("Apple", "Square", "Target", "Box", "Slack", "Zoom", "Notion") —
# matched case-insensitively keeps every headline that merely mentions the word: one real run kept
# "Boston University misses revenue projections by $42M … Monday" because the market's key player
# was Monday.com. Such a name is therefore matched case-sensitively as a proper name AND only when
# a company marker follows (see _player_patterns).
_COMMON_PLAYER_WORDS = frozenset({
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
    "apple", "square", "target", "box", "notion", "slack", "zoom",
})
# Corporate suffixes at the end of a key player's name name no company on their own, and the same
# for generic business words inside one ("Pivotal Software" must not add a bare "Software" matcher).
_PLAYER_CORP_SUFFIXES = frozenset({
    "inc", "ltd", "limited", "llc", "plc", "sa", "ag", "nv", "gmbh", "co", "corp",
    "corporation", "company", "holdings", "group", "bv", "llp", "pvt", "pty", "oy",
})
_GENERIC_NAME_WORDS = frozenset({
    "software", "solutions", "systems", "technologies", "technology", "platform", "platforms",
    "cloud", "labs", "data", "digital", "network", "networks", "security", "analytics",
    "global", "international", "partners", "consulting", "industries", "media", "ai",
})
# A single word taken out of a multi-word player name ("The Body Shop International" -> "Body",
# "Shop", "International") is a matcher only when it is DISTINCTIVE: a word that ordinary
# headlines carry anyway ("body", "shop", "beauty", "health", "energy") matched "The Booming
# Business of Beauty on TikTok Shop" and "Appleton-area shoppers can now experience Target Beauty
# Studio" for a Body Shop market. A word on this list — a dictionary-common word, a generic
# business word, or a function word — never becomes a standalone variant; the full name still
# matches, and distinctive single words keep working ("Atlassian JIRA" -> "Atlassian", "JIRA").
_PLAYER_NON_DISTINCTIVE_WORDS = frozenset({
    "body", "shop", "international", "global", "group", "line", "health", "energy", "power",
    "care", "beauty", "life", "home", "first", "general", "united", "american", "national",
    "digital", "smart", "data", "cloud", "software", "systems", "solutions", "services",
    "technologies", "products", "industries", "the", "of", "and",
})


def player_name_variants(player: str) -> list[str]:
    """Every form one key player's name may be matched by, cleaned: corporate suffixes are dropped
    and a multi-word name also matches by its significant words alone ("Atlassian JIRA" ->
    "Atlassian JIRA", "Atlassian", "JIRA"), so coverage naming the vendor or its product counts
    either way — but only words that are DISTINCTIVE: a dictionary-common or generic-business word
    ("body", "shop", "health" out of "The Body Shop Health & Beauty International") is never a
    variant on its own, or it matches every headline that merely carries the word. A trailing
    non-distinctive word is instead trimmed from the full name into a phrase variant ("The Body
    Shop International" -> also "The Body Shop" — how coverage actually writes it). A name that is
    also an ordinary English word gains its unambiguous domain form ("Monday" -> also
    "monday.com"). Both the hit filter and the query builder start here."""
    name = " ".join(str(player).split()).rstrip(",.")
    words = name.split()
    while len(words) > 1 and words[-1].lower().rstrip(".,") in _PLAYER_CORP_SUFFIXES:
        words.pop()
    name = " ".join(words).rstrip(",.")
    if not name:
        return []
    variants = [name]
    lowered = name.lower()
    if lowered.endswith(".com") and len(name) > 4:
        variants.append(name[:-4].rstrip(",."))
    elif lowered in _COMMON_PLAYER_WORDS:
        variants.append(lowered + ".com")
    # the trimmed phrase: the full name without a trailing non-distinctive word ("The Body Shop
    # International" -> "The Body Shop"). A phrase pattern can't match unrelated headlines the way
    # the bare words ("Body", "Shop") did, and a distinctively-named brand ("Atlassian JIRA")
    # gains nothing here because no trailing word qualifies. One word only — the remaining phrase
    # must keep at least two words, or a generic name ("Body Group") would shed down to the very
    # bare word this rule exists to exclude.
    trimmed = words[:-1]
    if len(trimmed) >= 2 and words[-1].lower().strip(".,") in (
            _PLAYER_CORP_SUFFIXES | _GENERIC_NAME_WORDS | _COMMON_PLAYER_WORDS
            | _PLAYER_NON_DISTINCTIVE_WORDS):
        variants.append(" ".join(trimmed))
    for w in words:
        wl = w.lower().strip(".,")
        if (len(wl) >= 4 and wl not in _PLAYER_CORP_SUFFIXES and wl not in _GENERIC_NAME_WORDS
                and wl not in _COMMON_PLAYER_WORDS and wl not in _PLAYER_NON_DISTINCTIVE_WORDS):
            variants.append(w.strip(".,"))
    return list(dict.fromkeys(variants))


def clean_player_names(key_players: list[str]) -> list[str]:
    """Key players as usable QUERY subjects (not match patterns): corporate suffixes are gone, and
    a name that is also an ordinary English word is replaced by its unambiguous domain form — as a
    query, "Monday" finds the weekday's news, "monday.com" finds the company's. Deduplicated, order
    kept. The query-writing prompt and the in-code key-player queries both use this."""
    out: list[str] = []
    for player in key_players:
        variants = player_name_variants(player)
        if not variants:
            continue
        name = variants[0]
        if name.lower() in _COMMON_PLAYER_WORDS:
            name = name.lower() + ".com"
        if name.lower() not in [x.lower() for x in out]:
            out.append(name)
    return out


def _player_patterns(
    key_players: list[str], market_words: frozenset[str] | set[str] = frozenset(),
) -> list[tuple[str, re.Pattern]]:
    """(player, pattern) for every cleaned variant of every key player (player_name_variants). A
    variant that is also an ordinary English word or weekday/month ("Monday") is matched only as a
    proper name followed by a company marker — a domain, a possessive, a corporate suffix, or a
    word from the market's own vocabulary ("Monday launches a work management platform") — so the
    bare weekday in an unrelated headline never counts as the company. Every other variant matches
    case-insensitively."""
    corp = r"\s+(?i:(?:inc|corp|corporation|ltd|llc|plc|gmbh)\b)"
    product = ""
    words = sorted(w for w in market_words if len(w) >= 3)
    if words:
        product = r"\s+(?i:(?:" + "|".join(re.escape(w) for w in words) + r")\b)"
    marker = r"(?:\.com|['’]s|" + corp + (f"|{product}" if product else "") + ")"
    out: list[tuple[str, re.Pattern]] = []
    market_word_norms = [str(w).lower() for w in market_words]
    for player in key_players:
        for variant in player_name_variants(player):
            # A single-word variant that is the market's own word ("Assessment" out of "Open
            # Assessment Technologies" for an assessment-services market) names the player in every
            # headline carrying that word, so it must not count as a player signal on its own.
            if len(variant.split()) == 1 and any(same_word(variant.lower(), w) for w in market_word_norms):
                continue
            if variant.lower().endswith(".com"):  # the domain IS the marker: nothing may follow it
                rx = re.compile(r"\b" + re.escape(variant), re.IGNORECASE)
            elif variant.lower() in _COMMON_PLAYER_WORDS:
                rx = re.compile(r"\b" + re.escape(variant) + marker)
            else:
                rx = re.compile(r"\b" + re.escape(variant), re.IGNORECASE)
            out.append((player, rx))
    return out


def _is_key_player_own_site(host: str, key_players: list[str]) -> str | None:
    """A host named after one of the market's key players ("temenos.com", "investor.fisglobal.com",
    "broadridge.com") is that company's own site — product pages, docs, investor relations — which is
    its marketing, not a third-party reported fact. Generic: driven by the report's own key players,
    so it needs no per-vendor list. Returns the matched player, or None."""
    label = host.removeprefix("www.").split(".")
    label = label[-3] if len(label) >= 3 and label[-2] in ("co", "com", "org", "net", "gov") else (label[-2] if len(label) >= 2 else label[0])
    label = re.sub(r"[^a-z0-9]", "", label)
    for player in key_players:
        full = re.sub(r"[^a-z0-9]", "", player.lower())
        first = re.sub(r"[^a-z0-9]", "", (player.split() or [""])[0].lower())
        for cand in {full, first}:
            short, long_ = sorted((cand, label), key=len)
            if len(short) >= 4 and long_.startswith(short):
                return player
    return None


def filter_hits(
    hits: list[SearchHit], phrases: list[str], blocked_hosts: tuple[str, ...] = (),
    limit: int = 30, logger: logging.Logger = _null_logger,
    key_players: list[str] = (), max_per_host: int = 0, sector_hosts: frozenset[str] = frozenset(),
    topic_terms: list[str] = (),
) -> list[SearchHit]:
    """Dedup, drop blocked/stale sources, and keep hits sharing vocabulary with the market.
    topic_terms is the market's own vocabulary as the query-writing step produced it (technologies, activities,
    what vendors and buyers do): a dated news item that uses one is on-topic even when its headline lacks the
    market NAME, and a sector-source item that uses none is not kept on the strength of its host alone.
    max_per_host (0 = unlimited) keeps one prolific site from filling the whole shortlist.
    sector_hosts are the trade-press sites of the market's own industry: a dated news item from one is on-topic by
    SOURCE, so it reaches SELECT (the LLM judge) even when its headline lacks the market's words
    ("SEI taps IBM for agentic AI growth" in a wealth-platform run). Measured live: the strict word gate dropped about
    ten such relevant items per run."""
    tokens, full_phrases = gate_terms(phrases)
    freq = _catalog_token_freq()
    gates = [(p, g) for p in phrases if (g := _gate_for_phrase(p, freq)) is not None]
    for p, (head, required, generic, _) in gates:
        logger.info(f"[filter] gate {p!r}: head={head!r} required={required} generic={sorted(generic)}")
    logger.info(f"[filter] gate phrases ({len(full_phrases)}): {full_phrases}")
    logger.info(f"[filter] key players ({len(key_players)}): {list(key_players)}")
    player_res = _player_patterns(list(key_players), {
        t for _, (head, required, generic, non_head) in gates for t in (head, *non_head)
    })
    topic_res = compile_topic_terms(list(topic_terms))
    abbrs = abbreviations_for(list(phrases))
    logger.info(f"[filter] topic terms ({len(topic_terms)}): {list(topic_terms)}")
    cutoff = datetime.now(timezone.utc) - _MAX_NEWS_AGE
    web_cutoff = datetime.now(timezone.utc) - _MAX_WEB_AGE
    blocked = _BLOCKED_HOSTS + tuple(h.lower() for h in blocked_hosts)

    seen: set[str] = set()
    scored: list[tuple[int, SearchHit]] = []
    kept = dropped = 0
    for hit in hits:
        if _is_adult(hit):
            dropped += 1
            logger.info("[filter] DROP (adult content)")
            continue
        if not hit.title or not hit.url:
            dropped += 1
            logger.info("[filter] DROP (missing title/url)")
            continue
        if any(hit.host == b or hit.host.endswith("." + b) for b in blocked):
            dropped += 1
            logger.info(f"[filter] DROP (blocked host {hit.host}): {hit.title!r}")
            continue
        reason = report_page_reason(hit) or listing_page_reason(hit)
        if reason:
            dropped += 1
            logger.info(f"[filter] DROP ({reason}) [{hit.host}] {hit.title!r}")
            continue
        own_site = _is_key_player_own_site(hit.host, list(key_players))
        if own_site and not sources.is_trusted(hit.host):
            dropped += 1
            logger.info(f"[filter] DROP (company's own site: {own_site}) [{hit.host}] {hit.title!r}")
            continue
        title_words = len(hit.title.split())
        if title_words < _MIN_TITLE_WORDS:
            dropped += 1
            logger.info(f"[filter] DROP (landing/profile page, {title_words}-word title) [{hit.host}] {hit.title!r}")
            continue
        if (_JUNK_ANY_TITLE_RE.search(hit.title) or _HUB_TITLE_RE.search(hit.title)
                or _BEST_OF_TITLE_RE.search(hit.title)
                or (title_words <= 5 and _BARE_COMPANY_TITLE_RE.match(hit.title))):
            dropped += 1
            logger.info(f"[filter] DROP (stock/earnings/report-ad/quote page) [{hit.host}] {hit.title!r}")
            continue
        if not hit.is_news and _DEFINITIONAL_TITLE_RE.search(hit.title):
            dropped += 1
            logger.info(f"[filter] DROP (definition/explainer page) [{hit.host}] {hit.title!r}")
            continue
        if not hit.is_news and _VENDOR_PAGE_TITLE_RE.search(hit.title):
            dropped += 1
            logger.info(f"[filter] DROP (vendor homepage/login page) [{hit.host}] {hit.title!r}")
            continue
        if hit.date and hit.is_news and hit.date < cutoff:
            dropped += 1
            logger.info(f"[filter] DROP (stale, {hit.date:%Y-%m-%d}): {hit.title!r}")
            continue
        if hit.date and not hit.is_news and hit.date < web_cutoff:
            dropped += 1
            logger.info(f"[filter] DROP (stale web result, {hit.date:%Y-%m-%d}): {hit.title!r}")
            continue
        fingerprint = hashlib.sha256(re.sub(r"\W+", " ", hit.title.lower()).strip().encode()).hexdigest()
        if fingerprint in seen or hit.url in seen:
            dropped += 1
            logger.info(f"[filter] DROP (duplicate): {hit.title!r}")
            continue
        seen.update((fingerprint, hit.url))

        text = f"{hit.title} {hit.snippet}".lower()
        matched_phrase = next((p for p in full_phrases if p in text), None)
        # An abbreviation written in the hit ("EV") stands for the market words it abbreviates ("electric vehicle").
        hit_tokens = _content_tokens(text) | abbreviation_words(f"{hit.title} {hit.snippet}", abbrs)
        title_tokens = _content_tokens(hit.title) | abbreviation_words(hit.title, abbrs)
        matched_tokens = shared_words(tokens, hit_tokens)
        # Each DISTINCT topic term the hit uses (a two-word term carries an exact and a proximity
        # pattern — see compile_topic_terms — so the terms are counted, not the patterns).
        matched_topic_terms = {t for t, rx in topic_res if rx.search(text)}
        topic_hit = next(iter(matched_topic_terms), None)
        token_ok = any(
            # Modifier gate (non_head non-empty): unchanged — market head plus its required modifiers.
            (non_head and _head_matched(head, hit_tokens)
             and all(_word_or_compound(t, hit_tokens) for t in required))
            # Single-word gate (no modifiers): the market's identity is one word.
            or (not non_head and (
                # In the HEADLINE it is a market signal by itself, whole word, plural or compound. Google News
                # hits carry no snippet (feeds._gnews_hit blanks it), so demanding a topic term or the full
                # phrase on top dropped on-market headlines such as "Maryland selects Pearson to deliver new
                # statewide assessment system" and "CodeSignal Launches Agentic Coding Assessments for Hiring"
                # (a replay: 318 raw -> 2 kept).
                _title_has_market_word(head, title_tokens)
                # Found only in the SNIPPET, it still needs the second signal once a topic vocabulary exists:
                # "Trump Has Grown Angrier With Vance Since Midterms, Report Says" (forbes.com) was kept on the
                # 'assessment' of "an assessment of the vice president" in its snippet.
                or (_head_matched(head, hit_tokens)
                    and (not topic_res or topic_hit is not None or matched_phrase is not None))
            ))
            for _, (head, required, _, non_head) in gates
        )
        named_player = next((p for p, rx in player_res if rx.search(text)), None)
        # With a topic vocabulary, one market-identity word is not enough on its own either: a market named by a
        # generic word plus a specific one ("web" + "scraping") would otherwise pass every story that merely
        # contains the generic word ("web shells", "web apps"). The item must also use the market's head noun
        # or one of its topic terms.
        # A trusted source already vouches that this is real reporting, so the topical bar drops
        # from "market identity AND head noun, as whole words" to "a market-identity word, matched
        # as a whole word, a plural or the head of a compound". That is what lets "Wealthtech" /
        # "Martech" count for wealth / marketing — but the old prefix stem match also let
        # "projector" count for "project" (22 unrelated items kept on trusted hosts in one real
        # run), so a derived word is no longer a match. SELECT still judges relevance afterwards.
        trusted_ok = hit.is_news and sources.is_trusted(hit.host) and any(
            any(_word_plural_or_compound(t, hit_tokens) for t in (required or [head]))
            and (
                # Modifier gate: keep today's behaviour (head match still suffices).
                (non_head and (not topic_res or topic_hit is not None or _head_matched(head, hit_tokens)))
                # Single-word gate: same split as token_ok above. The word only in the snippet still needs the
                # second signal ("Trump Has Grown Angrier With Vance Since Midterms, Report Says" on forbes.com,
                # 'assessment' only in its snippet); the word in the HEADLINE is a market signal on its own,
                # because a Google News hit has no snippet to fall back on.
                or (not non_head and (not topic_res or topic_hit is not None or matched_phrase is not None
                                      or _title_has_market_word(head, title_tokens)))
            )
            for _, (head, required, _, non_head) in gates
        )
        # A key-player name alone never keeps a hit: with the old rule any dated news on a trusted
        # host that merely named the player passed — "Microsoft" carried every Patch Tuesday story
        # (one real run kept 70 items by that rule alone, and 46 of its 47 kept hits were noise),
        # and the weekday-named player "Monday" matched the weekday in unrelated headlines. The
        # name must come with a MARKET signal in the title+snippet: a topic term, or the market's
        # head noun / a required market token as a whole word — or, for a software market
        # (_TECH_HEAD_SYNONYMS head), a product word the headline itself carries
        # (_PLAYER_PRODUCT_RE): "Asana completes acquisition of StackAI, a no-code AI workflow
        # platform" and "Asana launches Dash, a personal AI chief of staff" are this market's news
        # though they hold no market token and no topic term, while "Microsoft rolls out November
        # Patch Tuesday fixes for Windows enterprise users" still carries no product word, and the
        # weekday-name rule below is untouched.
        product_ok = any(h in _TECH_HEAD_SYNONYMS for _, (h, _, _, _) in gates) \
            and bool(_PLAYER_PRODUCT_RE.search(text))
        market_signal = topic_hit is not None or product_ok or any(
            _head_matched(head, hit_tokens) or any(has_word(t, hit_tokens) for t in required)
            for _, (head, required, _, _) in gates
        )
        player_ok = hit.is_news and named_player is not None and market_signal
        # A sector-source item needs a topical signal beyond its host once the topic vocabulary exists: the trade press
        # of a broad industry (security, enterprise IT) publishes mostly stories that have nothing to do with this
        # market (patch notices, earnings dates, breaches). Without a vocabulary (the LLM step failed) the old
        # host-only rule stands.
        sector_ok = hit.is_news and any(hit.host == h or hit.host.endswith("." + h) for h in sector_hosts) and (
            topic_hit is not None or not topic_res
        )
        # A hit kept ONLY by the topic_terms rule (no market token, no full phrase, no player, not a
        # trusted-source keep) must show a SECOND signal that it is this market's story, or a single
        # common word carries it: "CRISPR cuts at wheat centromeres rewrite the karyotype" matched
        # only "crispr" and was kept for a cell line development market. The second signal is
        # another distinct topic term, a market-identity token, or the topic term itself being a
        # multi-word phrase ("EV charging" — the EV keeps below pass on it).
        topic_second_signal = (
            len(matched_topic_terms) >= 2
            or bool(matched_tokens)
            or any(" " in t for t in matched_topic_terms)
        )
        topic_ok = hit.is_news and topic_hit is not None and topic_second_signal
        rules = "|".join(
            r for ok, r in (
                (matched_phrase, "phrase"), (token_ok, "tokens"), (player_ok, "key_player"), (trusted_ok, "trusted_source"),
                (sector_ok, "sector_source"), (topic_ok, "topic_terms"),
            ) if ok
        )
        if rules:
            hit.keep_rules = rules.split("|")
            kept += 1
            logger.info(
                f"[filter] KEEP (rule={rules}, tokens={sorted(matched_tokens)}, phrase={matched_phrase!r}"
                + (f", player={named_player!r}" if player_ok else "") + f") "
                f"[{hit.host}] {hit.title!r}"
            )
            scored.append((len(matched_tokens), hit))
        else:
            dropped += 1
            logger.info(f"[filter] DROP (no topical overlap) [{hit.host}] {hit.title!r}")

    scored.sort(key=lambda x: (x[0], x[1].date or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    final: list[SearchHit] = []
    per_host: dict[str, int] = {}
    for _, hit in scored:
        if len(final) >= limit:
            break
        if max_per_host and per_host.get(hit.host, 0) >= max_per_host:
            continue
        per_host[hit.host] = per_host.get(hit.host, 0) + 1
        final.append(hit)
    logger.info(f"[filter] kept {kept}, dropped {dropped}, returning top {len(final)} of {kept}")
    return final


# Rules that show the hit ITSELF names the market or uses its vocabulary. "key_player" only vouches
# for the player (a Patch-Tuesday story names Microsoft), "trusted_source" and "sector_source" only
# vouch for the host (a wire brief on a trusted site shares one market word at best) — none of the
# three says anything about the market. The thin-evidence check counts the strong rules alone.
STRONG_RULES = frozenset({"phrase", "tokens", "topic_terms"})


def strong_hit_count(hits: list[SearchHit]) -> int:
    """How many kept hits carry a STRONG rule (STRONG_RULES). The raw kept count can look healthy
    while nearly everything in it is noise — one real run kept 47 hits and 46 were noise — so the
    thin-evidence broader round (pipeline.run_search_evidence) and the editor's Step 2 summary both
    count this instead."""
    return sum(1 for h in hits if STRONG_RULES & set(h.keep_rules or ()))


# ------------------------------------------------------------------------------- claim backing
# Claim-backing searches judge a DIFFERENT question than market news does: does any outside page
# support, qualify, or contradict one factual claim made in the original article? That changes the
# filter profile in four deliberate ways (each one reuses filter_hits's reasoning, inverted for the
# different purpose — see filter_claim_hits for the per-rule notes):
#   - no recency cutoff at all: "commission-free apps are regulated like brokers" is backed just as
#     well by a 2021 regulator explainer as by this month's news, and stale-dating a BACKGROUND
#     claim's source is wrong, not cautious;
#   - encyclopedia/dictionary/explainer hosts (wikipedia, investopedia, …) are ALLOWED here — for
#     market news they are useless, but for backing a definition/practice/comparison claim they are
#     exactly the useful kind, so they must not sit in the blocked list;
#   - DEFINITIONAL_TITLE_RE does not apply: a "What is X?" page is the prize here, not junk —
#     still dropped: adult, PR wires/social/content farms, vendor login/landing pages, section
#     hubs, bare company quote pages, and the market-report-SEO ad pattern (a page titled
#     "<Market> Size, Share, Growth…" advertises a rival report; it is not claim backing);
#   - the topical bar is overlap with THE CLAIM's own vocabulary (not the market's), verified
#     token-wise, because these hits were retrieved BY the claim's queries — the gate only has to
#     catch a stray irrelevant result from the same engine, not re-derive the market.

# Encyclopedia / dictionary / reference hosts the market filter bans (they answer "what is X",
# never "what happened in X") — re-listed so filter_claim_hits can un-block them.
_ENC_REFS = frozenset({
    "wikipedia.org", "grokipedia.com", "wallstreetmojo.com", "investopedia.com", "britannica.com",
    "merriam-webster.com", "dictionary.com", "corporatefinanceinstitute.com",
})
# The big software vendors' own sites are blocked for MARKET evidence (a vendor blog is not reporting) but they are
# the primary source for exactly the claims this stage backs: what a product category is ("What is marketing
# automation?"), what a named company offers, how a named product works. Vendor login/landing pages are still
# caught by _VENDOR_PAGE_TITLE_RE; whether a page SUPPORTS the claim is SELECT's stance call, not the host list's.
_CLAIM_ALLOWED_VENDORS = frozenset({
    "microsoft.com", "learn.microsoft.com", "oracle.com", "ibm.com", "adobe.com", "business.adobe.com",
    "salesforce.com", "hubspot.com", "academy.hubspot.com", "blog.hubspot.com", "knowledge.hubspot.com",
    "aws.amazon.com", "g2.com", "learn.g2.com",
})
_CLAIM_BLOCKED_HOSTS = tuple(h for h in _BLOCKED_HOSTS if h not in _ENC_REFS and h not in _CLAIM_ALLOWED_VENDORS)

# A 2-word title ("Robinhood") is a ticker/quote page; for claim backing even a short page title
# naming the claim's subject can be fine, so the floor sits between filter_hits's 4 and 0.
_MIN_CLAIM_TITLE_WORDS = 3

# Distinctive claim words that must survive into a hit's text for the hit to be judged related.
# Two tokens minimum: one token is almost always a category word the claim shares with half the web
# (different token sets per claim keep this honest), two is the loosest bar that still discriminates.
_CLAIM_OVERLAP_MIN = 2
_CLAIM_MAX_PER_HOST = 2


def _site_of(host: str) -> str:
    """The site a host belongs to ("blog.converted.in" -> "converted.in", "news.bbc.co.uk" -> "bbc.co.uk")."""
    parts = host.split(".")
    keep = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and len(parts[-2]) <= 3 else 2
    return ".".join(parts[-keep:])


def filter_claim_hits(
    hits: list[SearchHit], claim: str, logger: logging.Logger = _null_logger, limit: int = 6,
    gate: bool = True,
) -> list[SearchHit]:
    """The claim-backing filter profile (see the block comment above for how and why it differs
    from filter_hits). Ranks by overlap with the claim's own vocabulary; `limit` caps the handful
    handed to SELECT per claim, which only ever picks at most two."""
    claim_tokens = _content_tokens(claim)
    logger.info(f"[filter:claim] gate ({len(claim_tokens)} tokens): {sorted(claim_tokens)}")
    seen: set[str] = set()
    scored: list[tuple[int, SearchHit]] = []
    dropped = 0
    for hit in hits:
        if _is_adult(hit) or not hit.title or not hit.url:
            dropped += 1
            continue
        if any(hit.host == b or hit.host.endswith("." + b) for b in _CLAIM_BLOCKED_HOSTS):
            dropped += 1
            logger.info(f"[filter:claim] DROP (blocked host {hit.host}): {hit.title!r}")
            continue
        reason = report_page_reason(hit)
        if reason:
            dropped += 1
            logger.info(f"[filter:claim] DROP ({reason}) [{hit.host}] {hit.title!r}")
            continue
        title_words = len(hit.title.split())
        if (
            title_words < _MIN_CLAIM_TITLE_WORDS
            or _HUB_TITLE_RE.search(hit.title)
            or (gate and _BEST_OF_TITLE_RE.search(hit.title))
            or _JUNK_ANY_TITLE_RE.search(hit.title)
            or (title_words <= 5 and _BARE_COMPANY_TITLE_RE.match(hit.title))
            or (not hit.is_news and _VENDOR_PAGE_TITLE_RE.search(hit.title))
        ):
            dropped += 1
            logger.info(f"[filter:claim] DROP (junk shape) [{hit.host}] {hit.title!r}")
            continue
        fingerprint = hashlib.sha256(re.sub(r"\W+", " ", hit.title.lower()).strip().encode()).hexdigest()
        if fingerprint in seen or hit.url in seen:
            dropped += 1
            continue
        seen.update((fingerprint, hit.url))
        overlap = shared_words(claim_tokens, _content_tokens(f"{hit.title} {hit.snippet} {hit.excerpt}"))
        if gate and len(overlap) < _CLAIM_OVERLAP_MIN:
            dropped += 1
            logger.info(f"[filter:claim] DROP (no claim overlap) [{hit.host}] {hit.title!r}")
            continue
        scored.append((len(overlap), hit))
    scored.sort(key=lambda x: x[0], reverse=True)
    # Independent sources back a claim; one site's five pages on the same topic are one opinion. Bing's web feed
    # in particular fills a result list with a single site's pages, so each host supplies at most two.
    per_host: dict[str, int] = {}
    ranked: list[tuple[int, SearchHit]] = []
    for n, h in scored:
        site = _site_of(h.host)
        if per_host.get(site, 0) >= _CLAIM_MAX_PER_HOST:
            continue
        per_host[site] = per_host.get(site, 0) + 1
        ranked.append((n, h))
    final = [h for _, h in ranked[:limit]]
    logger.info(
        f"[filter:claim] kept {len(scored)}, dropped {dropped}, returning top {len(final)}; "
        + "; ".join(f"{n}:{h.host}" for n, h in ranked[:limit])
    )
    return final
