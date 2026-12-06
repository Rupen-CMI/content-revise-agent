"""Find rival research firms' report pages for a market: a fast finder (web search + plain fetch), a sitemap finder (rival sitemaps + plain fetch) and a browser finder (off-screen Edge, for the 4 sites that block plain fetches). When the market's own name finds too few rival pages, sub-markets taken from CMI's report segments are searched too."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import config
import external_reports
import llm
from topic_gap import browser_rivals, mining, sitemaps

PARTS_SYSTEM = (
    "You pick the sub-markets of a market from the segment names in its market research report. "
    "A sub-market is a product or technology type that the market is made of and that a market research "
    "firm could publish a separate market report on. Applications, end uses, end users, industries, "
    "regions, countries, sales channels and company names are not sub-markets. A grade, material or form "
    "of the same product is not a sub-market unless buyers treat it as a separate product. "
    "Pick at most {n} sub-markets, the ones with the largest business demand. Copy each name exactly as it "
    "appears in the list. If no segment name is a sub-market, return an empty list. "
    "Return JSON only: {\"parts\": [...]}"
)

HOSTS = "marketsandmarkets fortunebusinessinsights imarcgroup mordorintelligence grandviewresearch marketresearchfuture industryarc researchandmarkets precedenceresearch technavio statista gminsights pristinemarketinsights skyquestt alliedmarketresearch expertmarketresearch custommarketinsights researchnester businessresearchinsights thebusinessresearchcompany verifiedmarketreports futuremarketinsights cognitivemarketresearch credenceresearch".split()

def _max_age_s() -> float:
    return config.TOPIC_RIVAL_CACHE_DAYS * 86400


def _fast(market, parents, folder, logger) -> list[dict]:
    cache = folder / "rivals_fast.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if config.TOPIC_FROZEN or time.time() - float(data.get("saved", 0)) < _max_age_s():
                return data.get("pages", [])
        except Exception:
            pass
    if config.TOPIC_FROZEN:
        return []
    cands = external_reports.find_candidate_pages(
        [market] + list(parents)[:1], ("coherentmarketinsights.com",), logger, per_market=8)
    picked, seen = [], set()
    for c in cands:
        host = external_reports.host_of(c["url"]).removeprefix("www.")
        short = host.removesuffix(".com")
        if short in seen:
            continue
        if short in HOSTS or external_reports.is_research_host(host):
            seen.add(short)
            picked.append((short, c))

    def read(item):
        short, c = item
        return short, c, external_reports.read_page(c["url"], logger)

    pages = []
    with ThreadPoolExecutor(4) as ex:
        for short, c, text in ex.map(read, picked):
            if len(text or "") >= 1500:
                pages.append({"host": short, "url": c["url"], "title": c.get("title", ""), "text": text, "finder": "fast"})
    cache.write_text(json.dumps({"saved": time.time(), "pages": pages}, ensure_ascii=False), encoding="utf-8")
    return pages


def _sitemap(core, folder, skip, logger) -> list[dict]:
    cache = folder / "rivals_sitemap.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if config.TOPIC_FROZEN or time.time() - float(data.get("saved", 0)) < _max_age_s():
                return data.get("pages", [])
        except Exception:
            pass
    if config.TOPIC_FROZEN:
        return []
    pairs = sitemaps.find_pages(core, [h for h in HOSTS if h not in skip], logger)

    def read(item):
        return item, external_reports.read_page(item[1], logger)

    pages = []
    with ThreadPoolExecutor(4) as ex:
        for (host, url), text in ex.map(read, pairs):
            if len(text or "") >= 1500:
                pages.append({"host": host, "url": url, "title": "", "text": text, "finder": "sitemap"})
    cache.write_text(json.dumps({"saved": time.time(), "pages": pages}, ensure_ascii=False), encoding="utf-8")
    return pages


def _browser(core, folder, logger) -> list[dict]:
    cache = folder / "rivals_browser_hosts.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if config.TOPIC_FROZEN or time.time() - float(data.get("saved", 0)) < _max_age_s():
                return data.get("pages", [])
        except Exception:
            pass
    if config.TOPIC_FROZEN:
        return []
    pages = browser_rivals.find_pages(core, logger)
    if pages is None:
        return []
    cache.write_text(json.dumps({"saved": time.time(), "pages": pages}, ensure_ascii=False), encoding="utf-8")
    return pages


def _sub_markets(market, core, terms, folder, logger) -> list[str]:
    if not terms:
        return []
    cache = folder / "sub_markets.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("terms") == terms:
                return data.get("parts", [])
        except Exception:
            pass
    if config.TOPIC_FROZEN:
        return []
    user = f"Market: {market}\n\nSegment names:\n" + "\n".join(f"- {t}" for t in terms)
    try:
        data = llm.chat_json(PARTS_SYSTEM.replace("{n}", str(config.TOPIC_SUB_MARKETS_MAX)), user,
                             call_name="topic_gap_sub_markets", logger=logger, temperature=0, max_tokens=500)
    except Exception as e:
        logger.warning(f"[topic_gap] sub-market pick failed: {e}")
        return []
    known = {t.lower().strip() for t in terms}
    raw = data.get("parts", []) if isinstance(data, dict) else []
    parts = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, str) or item.lower().strip() not in known:
            continue
        name = item.lower().strip()
        for suffix in (" markets", " market"):
            if name.endswith(suffix):
                name = name[:-len(suffix)].strip()
                break
        if name and name != core and name not in parts:
            parts.append(name)
    parts = parts[:config.TOPIC_SUB_MARKETS_MAX]
    cache.write_text(json.dumps({"terms": terms, "parts": parts}, ensure_ascii=False), encoding="utf-8")
    return parts


def find_rival_pages(market, core, parents, logger, mode=None, segment_terms=()) -> list[dict]:
    pages = _find_for(market, core, parents, mode, logger)
    if len(pages) >= config.TOPIC_RIVAL_MIN_PAGES:
        return pages
    parts = _sub_markets(market, core, list(segment_terms), mining.CACHE / mining.slugify(core), logger)
    if not parts:
        return pages
    logger.info(f"[topic_gap] only {len(pages)} rival pages for {core}; also searching sub-markets: {', '.join(parts)}")
    exact_hosts = {p["host"] for p in pages}
    added = set()
    for part in parts:
        for p in _find_for(part, part, (), mode, logger):
            if p["host"] in exact_hosts or (p["host"], part) in added:
                continue
            added.add((p["host"], part))
            pages.append({**p, "part": part})
    return pages


def _find_for(market, core, parents, mode, logger) -> list[dict]:
    mode = (mode or config.TOPIC_RIVAL_MODE or "all").lower()
    if mode not in ("fast", "sitemap", "browser", "all"):
        mode = "all"
    folder = mining.CACHE / mining.slugify(core)
    folder.mkdir(parents=True, exist_ok=True)
    fast, sitemap, browser = [], [], []
    ex = ThreadPoolExecutor(1)
    fut = ex.submit(_browser, core, folder, logger) if mode in ("browser", "all") else None
    try:
        if mode in ("fast", "all"):
            fast = _fast(market, parents, folder, logger)
        if mode in ("sitemap", "all"):
            sitemap = _sitemap(core, folder, {p["host"] for p in fast}, logger)
    finally:
        if fut:
            try:
                browser = fut.result()
            except Exception as e:
                logger.warning(f"[topic_gap] browser finder failed: {e}")
        ex.shutdown()
    pages, have = list(fast), {p["host"] for p in fast}
    for p in sitemap + browser:
        if p["host"] not in have:
            have.add(p["host"])
            pages.append(p)
    return pages
