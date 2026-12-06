"""Rival research firms' sitemaps: download once per host, save, refresh after TOPIC_SITEMAP_REFRESH_DAYS (keeping the saved list if the refresh fails), then find a market's report page by matching URL slugs."""
import gzip
import json
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx

import config

SAVE_DIR = config.SITEMAP_DIR
BLOCKED_AGE_S = 7 * 86400
MAX_DOCS = 200
SKIP_HOSTS = {"researchandmarkets"}
BROWSER_HOSTS = {"marketsandmarkets", "grandviewresearch", "fortunebusinessinsights", "businessresearchinsights"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
LANGS = "ja ko zh de fr es it pt ru vi ar tr nl pl".split()
SKIP_CHILD = re.compile(
    r"press|news|blog|insight|article|video|event|white|case-stud|image|author|webinar|infographic|podcast|perspective|career|job|compan"
    r"|free-statistics|paid-statistics|region-analysis|/(ja|ko|zh|de|fr|es|it|pt|ru|vi|ar|tr|nl|pl)/|/(ja|ko|zh|de|fr|es|it|pt|ru|vi)[-_]"
    r"|(japanese|spanish|italian|german|french|korean|chinese|portuguese|russian)", re.I)
NOT_REPORT = re.compile(r"press|news|blog|article|insight|infographic|webinar|podcast|whitepaper|case-stud", re.I)
_LOC = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>", re.S | re.I)


def _stem(t: str) -> str:
    return t[:-1] if len(t) > 3 and t.endswith("s") else t


GENERIC = {_stem(w) for w in "market report size share analysis industry trend forecast growth outlook research global insight statistic overview service services and the of by to in for".split()}


def _slug_tokens(url: str) -> list[str]:
    segs = [s for s in urlparse(url).path.split("/") if s]
    segs = [re.sub(r"\.(html|htm|aspx|php)$", "", s, flags=re.I) for s in segs]
    if not segs:
        return []
    slug = segs[-1]
    if slug.isdigit() and len(segs) > 1:
        slug = segs[-2]
    return [t for t in re.findall(r"[a-z0-9]+", slug.lower()) if not t.isdigit()]


def _is_report(url: str) -> bool:
    path = urlparse(url).path
    segs = [s for s in path.split("/") if s]
    if segs and segs[0].lower() in LANGS:
        return False
    if NOT_REPORT.search(path):
        return False
    toks = _slug_tokens(url)
    return "market" in toks or "markets" in toks or "/report" in path.lower()


def _get(client, url, state):
    wait = 0.3 - (time.time() - state["t"])
    if wait > 0:
        time.sleep(wait)
    try:
        r = client.get(url)
    except Exception:
        r = None
    state["t"] = time.time()
    if r is None or r.status_code != 200:
        return None
    body = r.content
    if url.lower().endswith(".gz") or body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except Exception:
            pass
    return body.decode("utf-8", "ignore")


def _fetch_host(host, logger) -> dict:
    domain = f"https://www.{host}.com"
    state = {"t": 0.0}
    urls, failed = [], 0
    with httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True) as client:
        robots = _get(client, f"{domain}/robots.txt", state)
        queue = deque()
        for m in re.finditer(r"^\s*sitemap:\s*(\S+)", robots or "", re.I | re.M):
            if m.group(1) not in queue:
                queue.append(m.group(1))
        if not queue:
            queue.append(f"{domain}/sitemap.xml")
        seen, docs, got = set(queue), 0, 0
        while queue and docs < MAX_DOCS:
            u = queue.popleft()
            docs += 1
            try:
                xml = _get(client, u, state)
                if xml is None:
                    failed += 1
                    continue
                got += 1
                locs = _LOC.findall(xml)
                if "<sitemapindex" in xml.lower():
                    for c in locs:
                        if c not in seen and not SKIP_CHILD.search(urlparse(c).path):
                            seen.add(c)
                            queue.append(c)
                else:
                    for c in locs:
                        if urlparse(c).path.lower().endswith((".xml", ".xml.gz")):
                            if c not in seen and not SKIP_CHILD.search(urlparse(c).path):
                                seen.add(c)
                                queue.append(c)
                        else:
                            urls.append(c)
            except Exception as e:
                logger.warning(f"[topic_gap] sitemap {u}: {e}")
    if robots is None and got == 0:
        return {"saved": time.time(), "status": "blocked"}
    return {"saved": time.time(), "status": "ok", "urls": list(dict.fromkeys(u for u in urls if _is_report(u)))}


def _host_data(host: str, logger) -> dict:
    path = SAVE_DIR / f"{host}.json"
    saved, age = None, 0.0
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            saved = None
    if saved:
        age = time.time() - float(saved.get("saved", 0))
        if saved.get("status") == "blocked" and age < BLOCKED_AGE_S:
            return saved
        if saved.get("status") == "ok" and age < config.TOPIC_SITEMAP_REFRESH_DAYS * 86400:
            return saved
    try:
        data = _fetch_host(host, logger)
    except Exception as e:
        logger.warning(f"[topic_gap] sitemap {host}: {e}")
        data = {"status": "error", "urls": []}

    def write():
        try:
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    if data.get("status") == "ok" and data.get("urls"):
        write()
        return data
    if saved and saved.get("status") == "ok" and saved.get("urls"):
        logger.info(f"[topic_gap] sitemap {host}: refresh got no URLs ({data.get('status')}); using the saved list from {int(age // 86400)} days ago")
        return saved
    if data.get("status") == "blocked":
        write()
    return data


def host_urls(host: str, logger) -> list[str]:
    data = _host_data(host, logger)
    return data.get("urls", []) if data.get("status") == "ok" else []


def match(urls, core) -> str | None:
    allc = [_stem(t) for t in re.findall(r"[a-z0-9]+", core.lower()) if not t.isdigit()]
    C = [s for s in allc if s not in GENERIC] or [s for s in allc if s != "market"]
    if not C:
        return None
    cset, cjoin = set(C), "".join(C)

    def same(x):
        return bool(x) and (set(x) == cset or "".join(x) == cjoin)

    def initials(run):
        return "".join(w[0] for w in run)

    runs = [C[i:j] for i in range(len(C)) for j in range(i + 2, len(C) + 1)]
    run_init = {initials(r): r for r in runs}
    ctoks = {c for c in C if 2 <= len(c) <= 4 and c.isalpha()}

    def variants(S):
        yield S
        if len(C) < 2:
            return
        yield [t for t in S if t not in run_init]
        out, i = [], 0
        while i < len(S):
            for j in range(len(S), i + 1, -1):
                if initials(S[i:j]) in ctoks and not any(t in cset for t in S[i:j]):
                    out.append(initials(S[i:j]))
                    i = j
                    break
            else:
                out.append(S[i])
                i += 1
        yield out
        out = []
        for t in S:
            out.extend(run_init.get(t, [t]))
        yield out

    core_svc = "service" in allc
    best, best_key = None, None
    for u in urls:
        raw = [_stem(t) for t in _slug_tokens(u)]
        S = [s for s in raw if s not in GENERIC]
        k = next((i for i, v in enumerate(variants(S)) if same(v)), None)
        if k is None:
            continue
        key = (k, 1 if "service" in raw and not core_svc else 0, len(u))
        if best_key is None or key < best_key:
            best, best_key = u, key
    return best


def find_pages(core, hosts, logger) -> list[tuple[str, str]]:
    def one(host):
        data = _host_data(host, logger)
        urls = data.get("urls", []) if data.get("status") == "ok" else []
        url = match(urls, core)
        logger.info(f"[topic_gap] sitemap {host}: " + ("blocked" if data.get("status") == "blocked" else url or "no match"))
        return (host, url) if url else None

    hosts = [h for h in hosts if h not in SKIP_HOSTS and h not in BROWSER_HOSTS]
    with ThreadPoolExecutor(4) as ex:
        return [r for r in ex.map(one, hosts) if r]
