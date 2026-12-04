"""Find rival research firms' report pages for a market: a fast finder (web search + plain fetch) and a stealth-browser finder (Google, laptop only)."""
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import config
import external_reports
from topic_gap import mining

HOSTS = "marketsandmarkets fortunebusinessinsights imarcgroup mordorintelligence grandviewresearch marketresearchfuture industryarc researchandmarkets precedenceresearch technavio statista gminsights pristinemarketinsights skyquestt alliedmarketresearch expertmarketresearch custommarketinsights researchnester businessresearchinsights thebusinessresearchcompany verifiedmarketreports futuremarketinsights cognitivemarketresearch credenceresearch".split()

_BROWSER_SCRIPT = Path(__file__).resolve().parent / "browser_fetch.py"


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


def _browser_pages(out, skip) -> list[dict]:
    if not out.exists():
        return []
    try:
        data = json.loads(out.read_text(encoding="utf-8"))
    except Exception:
        return []
    pages = []
    for h, e in data.items():
        if h in skip or not (e.get("text") or "").strip():
            continue
        pages.append({"host": h, "url": e.get("url") or "", "title": e.get("title") or "", "text": e["text"], "finder": "browser"})
    return pages


def _browser(core, parents, folder, skip, logger) -> list[dict]:
    if config.TOPIC_FROZEN:
        return _browser_pages(folder / "rivals_browser.json", skip)
    if not Path(config.TOPIC_BROWSER_PYTHON).exists():
        logger.warning(f"[topic_gap] browser python not found at {config.TOPIC_BROWSER_PYTHON}; skipping the browser finder")
        return []
    out = folder / "rivals_browser.json"
    if out.exists() and time.time() - out.stat().st_mtime >= _max_age_s():
        out.unlink()
    complete = False
    if out.exists():
        try:
            have = json.loads(out.read_text(encoding="utf-8"))
            complete = all(h in have for h in HOSTS if h not in skip)
        except Exception:
            out.unlink()
    if not complete:
        cmd = [config.TOPIC_BROWSER_PYTHON, "-u", str(_BROWSER_SCRIPT), "--core", core,
               "--parents", json.dumps(list(parents)[:2]), "--out", str(out),
               "--profile", str(mining.CACHE / "browser_profile"),
               "--extension", config.TOPIC_BROWSER_EXTENSION, "--skip-hosts", json.dumps(sorted(skip))]
        try:
            r = subprocess.run(cmd, timeout=5400)
            logger.info(f"[topic_gap] browser finder exited with code {r.returncode}"
                        + (" (Google blocked; partial results used)" if r.returncode == 2 else ""))
        except subprocess.TimeoutExpired:
            logger.warning("[topic_gap] browser finder timed out; partial results used")
    return _browser_pages(out, skip)


def find_rival_pages(market, core, parents, logger, mode=None) -> list[dict]:
    mode = (mode or config.TOPIC_RIVAL_MODE or "both").lower()
    folder = mining.CACHE / mining.slugify(core)
    folder.mkdir(parents=True, exist_ok=True)
    fast, browser = [], []
    if mode in ("fast", "both"):
        fast = _fast(market, parents, folder, logger)
    if mode in ("browser", "both"):
        browser = _browser(core, parents, folder, {p["host"] for p in fast}, logger)
    have = {p["host"] for p in fast}
    return fast + [p for p in browser if p["host"] not in have]
