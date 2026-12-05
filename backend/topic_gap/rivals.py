"""Find rival research firms' report pages for a market: a fast finder (web search + plain fetch), a sitemap finder (rival sitemaps + plain fetch) and a browser finder (off-screen Edge, for the 4 sites that block plain fetches)."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import config
import external_reports
from topic_gap import browser_rivals, mining, sitemaps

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


def find_rival_pages(market, core, parents, logger, mode=None) -> list[dict]:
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
