import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

# Explicit path (not a bare load_dotenv() search) so this resolves correctly regardless of
# the working directory the server process was launched from.
load_dotenv(Path(__file__).parent.parent / ".env")

# DB_URL is only needed by dev/export scripts (reembed_catalog.py, export_catalog_sqlite.py);
# the packaged backend ships catalog.sqlite instead and never touches Postgres.
DB_URL = os.getenv("DB_URL", "")

# DeepSeek is the only supported model: no provider/model overrides and no fallback. If it is
# unreachable or errors, the pipeline surfaces an LLMError instead of trying anything else.
LLM_BASE_URL = "https://api.deepseek.com"
LLM_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
LLM_MODEL = "deepseek-chat"
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "180"))
# Reasoning effort for the main draft call ("write", "refill_*" and the topic chain's "write_topics"). DeepSeek treats effort and thinking as one switch: any value turns thinking on and makes temperature ineffective. Default "low" (2026-12-02, on request); set the env var to "" to turn thinking off.
WRITE_REASONING_EFFORT = os.getenv("WRITE_REASONING_EFFORT", "low").strip().lower()
# The thinking write gets this long before it is dropped and the write is asked again with thinking off. Kept below the
# usage proxy's 290 s upstream limit so the client gives up first; DeepSeek is slower at busy hours and a long think can pass 5 min.
WRITE_THINK_TIMEOUT_S = float(os.getenv("WRITE_THINK_TIMEOUT_S", "270"))
# The forecast period every article states; report figures for other years are moved to it (forecast_period.py).
FORECAST_START = int(os.getenv("FORECAST_START", "2027"))
FORECAST_END = int(os.getenv("FORECAST_END", "2034"))
# Step 1 web-checks that each market name the LLM proposes is one research firms really publish; set CMI_MARKET_CHECK=0 to skip.
MARKET_CHECK = os.getenv("CMI_MARKET_CHECK", "1") != "0"

# Evidence search. Bing News RSS + curated publisher RSS (feeds.py) are the primary sources. DDGS is the
# fallback: "fallback" runs it only when the primary stage keeps fewer than SEARCH_PRIMARY_MIN_HITS articles
# (or Bing was abandoned), "always" runs it every time, "off" never does.
SEARCH_DDGS_MODE = os.getenv("SEARCH_DDGS_MODE", "fallback").strip().lower()
SEARCH_PRIMARY_MIN_HITS = int(os.getenv("SEARCH_PRIMARY_MIN_HITS", "12"))
# 10 -> 4 (2026-10): DDGS is the slowest path in this pipeline (~9s + a 4s politeness gap per query,
# serialized across all streams by its gate), and its historical usefulness is poor — most runs'
# usable evidence comes from Bing + the publisher feeds. Four queries still gives a thin market a
# real fallback (one engine's worth of coverage); raising this costs minutes when it fires.
SEARCH_DDGS_MAX_QUERIES = int(os.getenv("SEARCH_DDGS_MAX_QUERIES", "4"))
# Trimmed from 80/60 (2026-10): the evidence emphasis shifts toward the CMI report's own claims
# (trends/subsegment/country_us via the report-claim backing stream), so the general market stream
# feeds fewer articles into SELECT instead of flooding the same evidence groups.
SEARCH_KEEP_HITS = int(os.getenv("SEARCH_KEEP_HITS", "80"))  # articles handed to SELECT (was 50; the trends/sub-segment Google News reads, up to 48, would otherwise be re-cut here)
SEARCH_MAX_SELECTED = int(os.getenv("SEARCH_MAX_SELECTED", "40"))  # most articles SELECT may pick as evidence
SEARCH_MAX_PER_HOST = int(os.getenv("SEARCH_MAX_PER_HOST", "8"))  # per site, so one prolific publisher cannot fill the shortlist
# Claim backing: Step 1 extracts the original article's unbacked claims, DDGS text search looks for backing, SELECT keeps
# at most two sources per claim. DISABLED (default "false"): the publisher block's evidence was scaled back down to
# just the guest article and the retained paragraph, so this whole path (ORIENT's claims_to_back, the claim-backing
# search, SELECT's claim_backing, the publisher prompt's ARTICLE EVIDENCE/CLAIMS handling) sits unused but intact —
# set true to turn it back on, nothing else needs to change (orient_claims() returns [] everywhere while this is off).
SEARCH_CLAIMS_ENABLED = os.getenv("SEARCH_CLAIMS_ENABLED", "false").strip().lower() not in ("0", "false", "no", "off")

# Market-first chain switch (docs/restructure_plan.md §4 phase 8): when true (default) the backend runs the
# new chain — Step 2 builds the fact sheet (+ figure gap backing), search demand and publisher points, Step 3
# selects evidence and marks the MSQs answerable, and Step 4 plans, writes and answers the FAQ, with
# finalize running run_checks_v2. When false the original chain stays wired and running exactly as it was
# (old Step 2 prep, old write + revise, old FAQ, old checks) — this only flips which Step 2/3/4 branches run.
CMI_CHAIN_V2 = os.getenv("CMI_CHAIN_V2", "true").strip().lower() not in ("0", "false", "no", "off")

# The Evidence step's three preparation calls (publisher points, search demand, market search queries) as ONE call
# (evidence_call.py). EVIDENCE_ONE_CALL=false brings back the three separate parallel calls: the one call is longer, and the
# web search waits for all of it, where the separate queries call used to finish first.
EVIDENCE_ONE_CALL = os.getenv("EVIDENCE_ONE_CALL", "true").strip().lower() not in ("0", "false", "no", "off")

# The Evidence step's query-writing style. "natural" (default): the evidence-prep call writes every section's Bing queries —
# trends, the two sub-segments, the U.S. and the key players — as natural news-search phrasings (everyday wording, 3-7
# words, quotes only around true names; prompts._QUERY_RULES_NATURAL). "terse" restores the previous behaviour for an A/B
# live run against the same article: the old stiff anchored rules, and the U.S./key-player queries built in code
# (sections.budgeted_queries ignores the model's for those two sections).
QUERY_STYLE = os.getenv("QUERY_STYLE", "natural").strip().lower()

# The client's paragraph (the paid backlink) is restated by the writer in the opening's own flow, keeping its meaning and its
# links, instead of being copied word for word. CLIENT_REWRITE=false brings back the word-for-word placeholder (one client only).
CLIENT_REWRITE = os.getenv("CLIENT_REWRITE", "true").strip().lower() not in ("0", "false", "no", "off")
CLIENT_MAX = int(os.getenv("CLIENT_MAX", "4"))        # most clients one post can carry

CMI_SITE = "https://www.coherentmarketinsights.com"
CMI_HOST = "coherentmarketinsights.com"


def same_url(a: str, b: str) -> bool:
    """True when two links point at the same page: scheme, 'www.', host case, a port-less host, a fragment and a trailing
    slash do not matter; the path and the query string do."""
    def key(url: str) -> tuple[str, str, str]:
        url = (url or "").strip()
        u = urlparse(url if "//" in url else "//" + url)
        return ((u.hostname or "").lower().removeprefix("www.").rstrip("."), u.path.rstrip("/"), u.query)
    return bool(key(a)[0]) and key(a) == key(b)


def is_cmi_url(url: str) -> bool:
    """True when the link (or a bare host) is on CMI's own site: the host, lower-cased and without its port, is the CMI
    host or a subdomain of it. A look-alike such as notcoherentmarketinsights.com is not CMI."""
    url = (url or "").strip()
    host = (urlparse(url if "//" in url else "//" + url).hostname or "").rstrip(".")
    return host == CMI_HOST or host.endswith("." + CMI_HOST)

# DEV-ONLY search cache (CMI_SEARCH_CACHE=1): reuse a previous run's engine results (Bing news/web
# queries, DDGS news/text) for an identical query instead of re-hitting the rate-limited engines.
# Exists purely so repeated dev runs of the same market iterate in seconds, not minutes; production
# runs must leave it off (default), since cached coverage grows stale and evidence must reflect the
# live web. Cache files live under backend/.search_cache (delete the directory to invalidate).
SEARCH_CACHE = os.getenv("CMI_SEARCH_CACHE", "").strip().lower() not in ("", "0", "false", "no", "off")
SEARCH_CACHE_TTL_S = float(os.getenv("CMI_SEARCH_CACHE_TTL_S", str(12 * 3600)))
SEARCH_CACHE_DIR = Path(os.getenv("CMI_SEARCH_CACHE_DIR") or (Path(__file__).parent / ".search_cache"))

# ---- Topic-gap chain (docs/TOPIC_GAP_PLAN.md)
CHAIN_MODE = os.getenv("CHAIN_MODE", "topics").strip().lower()          # "topics" or "sections"
TOPIC_RIVAL_MODE = os.getenv("TOPIC_RIVAL_MODE", "all").strip().lower()  # "fast", "sitemap", "browser" or "all"
TOPIC_RIVAL_CACHE_DAYS = int(os.getenv("TOPIC_RIVAL_CACHE_DAYS", "30"))
TOPIC_SITEMAP_REFRESH_DAYS = int(os.getenv("TOPIC_SITEMAP_REFRESH_DAYS", "30"))
# Saved rival sitemaps (report URL lists per rival host); kept outside .topic_cache so clearing caches does not lose them.
SITEMAP_DIR = Path(os.getenv("CMI_SITEMAP_DIR") or (Path(__file__).parent / "data" / "sitemaps"))
# Topics searched up front (spares cover topics that find no facts); the draft covers TOPIC_WRITE_COUNT of them.
TOPIC_PICK_MAX = int(os.getenv("TOPIC_PICK_MAX", "6"))
TOPIC_WRITE_COUNT = int(os.getenv("TOPIC_WRITE_COUNT", "4"))
# A topic is "thin" (picked only when too few solid topics exist) when its demand is under TOPIC_MIN_DEMAND
# or it rests on a single search phrase.
TOPIC_MIN_DEMAND = float(os.getenv("TOPIC_MIN_DEMAND", "0.5"))
# Fewer kept topics than this from the market's own names -> also search the CMI report's segments.
TOPIC_MIN_KEPT = int(os.getenv("TOPIC_MIN_KEPT", "5"))
TOPIC_RIVAL_MIN_PAGES = int(os.getenv("TOPIC_RIVAL_MIN_PAGES", "3"))   # fewer rival pages than this -> also search sub-markets
TOPIC_SUB_MARKETS_MAX = int(os.getenv("TOPIC_SUB_MARKETS_MAX", "3"))
# The market fact sheet of a run with no CMI report, read from the rival report pages the topic step fetched: at most
# TOPIC_SHEET_PAGES pages are read (one LLM call each), and the sheet keeps at most TOPIC_SHEET_DRIVERS drivers.
TOPIC_SHEET_PAGES = int(os.getenv("TOPIC_SHEET_PAGES", "4"))
TOPIC_SHEET_DRIVERS = int(os.getenv("TOPIC_SHEET_DRIVERS", "3"))
# Thinking for the topic engine's query labelling and topic grouping calls ("" = off). DeepSeek treats any effort value as
# thinking on (temperature is then ignored). Note: the deployed proxy's allow-list must accept this field for client builds.
TOPIC_REASONING_EFFORT = os.getenv("TOPIC_REASONING_EFFORT", "high").strip().lower()
# Per-call timeout for the topic engine's thinking calls (labelling, grouping), which run well past the default LLM_TIMEOUT_S.
TOPIC_LLM_TIMEOUT_S = float(os.getenv("TOPIC_LLM_TIMEOUT_S", "480"))
# Frozen inputs for tests: reuse the saved search queries and rival pages under .topic_cache whatever their age and never
# fetch new ones (a market with nothing saved fails clearly). Off in the app.
TOPIC_FROZEN = os.getenv("TOPIC_FROZEN", "").strip().lower() in ("1", "true", "yes")
