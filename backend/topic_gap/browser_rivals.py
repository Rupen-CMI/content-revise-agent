"""Finds report pages on the rival sites that block plain fetches, using a small Edge window in the bottom-right corner of the screen (no Google)."""
import json
import logging
import random
import re
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import config
from topic_gap import mining, sitemaps

log = logging.getLogger(__name__)

SITEMAP_HOSTS = ("marketsandmarkets", "grandviewresearch")
SEARCH_HOSTS = ("fortunebusinessinsights", "businessresearchinsights")
PROFILE = mining.CACHE / "edge_profile"
FETCH = "async (u) => { try { const r = await fetch(u, {credentials:'include'}); return [r.status, await r.text()]; } catch(e) { return [0, String(e)]; } }"
HAS_SEARCH = r"() => { const f = [...document.querySelectorAll('form')].find(f => /\/search$/.test(f.action)); return !!(f && f.querySelector('input[name=search]')); }"
SUBMIT = r"(q) => { const f = [...document.querySelectorAll('form')].find(f => /\/search$/.test(f.action)); const i = f && f.querySelector('input[name=search]'); if (!i) return false; i.value = q; f.submit(); return true; }"
LINKS = "() => [...document.querySelectorAll('a')].map(a => a.href)"
TEXT = "() => { for (const s of ['nav','footer','header','script','style','noscript']) document.querySelectorAll(s).forEach(e => e.remove()); return document.body.innerText }"


_WINDOW_W, _WINDOW_H = 420, 320


def _corner_args() -> list[str]:
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            raise OSError("work area unavailable")
        return [f"--window-size={_WINDOW_W},{_WINDOW_H}",
                f"--window-position={rect.right - _WINDOW_W - 10},{rect.bottom - _WINDOW_H - 10}"]
    except Exception:
        return ["--window-size=420,320", "--window-position=0,0"]


_PROFILE_FILES = ("Local State", "Default/Preferences", "Default/Secure Preferences")
_IN_USE_MARKS = ("existing browser session", "ProcessSingleton")
_working_channel = None   # the browser that last started in this process


def _readable(folder) -> bool:
    for name in _PROFILE_FILES:
        p = Path(folder) / name
        try:
            if p.exists():
                with open(p, "r+b"):
                    pass
        except OSError:
            return False
    return True


def _launch(pw, profile=None):
    global _working_channel
    base = Path(profile or PROFILE)
    err = None
    for ch in sorted(("msedge", "chrome"), key=lambda c: c != _working_channel):
        # each browser has its own folder: one must never open the other's profile
        first = base if ch == "msedge" else base.with_name(base.name + "_chrome")
        folders = []
        for folder in (first, first.with_name(first.name + "_2"), first.with_name(first.name + "_3")):
            if _readable(folder):
                folders.append(folder)
            else:
                log.warning(f"[browser] profile folder {folder.name} is locked or unreadable; skipped")
        for folder in folders or [first]:
            try:
                # --noerrdialogs: a browser error dialog must never reach the user; failures are in the log
                ctx = pw.chromium.launch_persistent_context(
                    str(folder), channel=ch, headless=False, no_viewport=True, args=_corner_args() + ["--noerrdialogs"])
                _working_channel = ch
                return ctx
            except Exception as e:
                err = e
                line = (str(e).splitlines() or [""])[0][:300]
                log.warning(f"[browser] {ch} did not start on {folder.name}: {type(e).__name__}: {line}")
                if not any(m in str(e) for m in _IN_USE_MARKS):
                    break
    raise err


def _open(page, url) -> bool:
    try:
        page.goto(url, timeout=60000)
    except Exception:
        return False
    for _ in range(20):
        page.wait_for_timeout(1500)
        try:
            content = page.content()
        except Exception:
            continue
        if "just a moment" not in content.lower()[:5000]:
            return True
    return False


def _sitemap_urls(page, host, logger) -> list[str]:
    cache = sitemaps.SAVE_DIR / f"{host}.json"
    saved_urls = []
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("status") == "ok":
                saved_urls = data.get("urls", [])
                if time.time() - float(data.get("saved", 0)) < config.TOPIC_SITEMAP_REFRESH_DAYS * 86400:
                    return saved_urls
        except Exception:
            pass
    domain = f"https://www.{host}.com"
    status, robots = page.evaluate(FETCH, f"{domain}/robots.txt")
    queue = deque()
    for m in re.finditer(r"^\s*sitemap:\s*(\S+)", robots if status == 200 else "", re.I | re.M):
        if m.group(1) not in queue:
            queue.append(m.group(1))
    if not queue:
        queue.append(f"{domain}/sitemap.xml")
    seen, docs, urls = set(queue), 0, []
    while queue and docs < sitemaps.MAX_DOCS:
        u = queue.popleft()
        docs += 1
        try:
            status, xml = page.evaluate(FETCH, u)
            if status != 200 or "<loc" not in xml.lower():
                continue
            locs = sitemaps._LOC.findall(xml)
            index = "<sitemapindex" in xml.lower()
            for c in locs:
                if index or urlparse(c).path.lower().endswith((".xml", ".xml.gz")):
                    if c not in seen and not sitemaps.SKIP_CHILD.search(urlparse(c).path):
                        seen.add(c)
                        queue.append(c)
                else:
                    urls.append(c)
        except Exception as e:
            logger.warning(f"[topic_gap] browser sitemap {u}: {e}")
        time.sleep(0.3)
    urls = list(dict.fromkeys(u for u in urls if sitemaps._is_report(u)))
    if urls:
        try:
            sitemaps.SAVE_DIR.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"saved": time.time(), "status": "ok", "urls": urls}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return urls
    if saved_urls:
        logger.info(f"[topic_gap] browser sitemap {host}: refresh got no URLs; using the saved list")
        return saved_urls
    return urls


def _search_urls(page, host, core) -> list[str]:
    for attempt in range(2):
        if page.evaluate(HAS_SEARCH):
            break
        if attempt:
            return []
        _open(page, f"https://www.{host}.com/")
        page.wait_for_timeout(3000)
    with page.expect_navigation(timeout=45000):
        page.evaluate(SUBMIT, core)
    page.wait_for_timeout(3000)
    links = page.evaluate(LINKS)
    out = []
    for u in dict.fromkeys(links):
        p = urlparse(u)
        if host in p.netloc and "/enquiry/" not in p.path and "select-license" not in p.path and sitemaps._is_report(u):
            out.append(u)
    return out


def find_pages(core, logger, hosts=None) -> list[dict] | None:
    hosts = [h for h in SITEMAP_HOSTS + SEARCH_HOSTS if not hosts or h in hosts]
    if config.TOPIC_FROZEN:
        return []
    try:
        from patchright.sync_api import sync_playwright
    except Exception as e:
        logger.warning(f"[topic_gap] browser finder unavailable: {e}")
        return None
    pages, reached = [], 0
    with sync_playwright() as pw:
        try:
            ctx = _launch(pw)
        except Exception as e:
            logger.warning(f"[topic_gap] browser finder unavailable: {e}")
            return None
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for i, host in enumerate(hosts):
                if i:
                    time.sleep(random.uniform(2, 4))
                try:
                    if not _open(page, f"https://www.{host}.com/"):
                        logger.info(f"[topic_gap] browser {host}: blocked")
                        continue
                    reached += 1
                    cands = _sitemap_urls(page, host, logger) if host in SITEMAP_HOSTS else _search_urls(page, host, core)
                    url = sitemaps.match(cands, core)
                    if not url:
                        logger.info(f"[topic_gap] browser {host}: no match")
                        continue
                    _open(page, url)
                    page.wait_for_timeout(2000)
                    text = page.evaluate(TEXT)
                    text = re.sub(r"\n\s*\n+", "\n", "\n".join(l.strip() for l in text.splitlines())).strip()
                    if len(text) >= 1500 and not any(b in text.lower()[:2500] for b in ("just a moment", "access denied", "verify you are human")):
                        pages.append({"host": host, "url": url, "title": "", "text": text, "finder": "browser"})
                        logger.info(f"[topic_gap] browser {host}: {url} ({len(text)} chars)")
                    else:
                        logger.info(f"[topic_gap] browser {host}: {url} unreadable")
                except Exception as e:
                    logger.warning(f"[topic_gap] browser {host}: {e}")
        finally:
            ctx.close()
    return pages if reached else None


_PAGE_LOCK = threading.Lock()   # one browser at a time: the persistent profile cannot be opened twice
_HTML_CACHE: dict[str, tuple[float, str]] = {}


def page_html(url: str, logger) -> str:
    """The page's HTML as a real browser sees it, once any bot-check screen has cleared; '' when it does not open. For sites that
    refuse plain fetches. Never raises."""
    if config.TOPIC_FROZEN:
        return ""
    cached = _HTML_CACHE.get(url)
    if cached and time.time() - cached[0] < 1800:
        return cached[1]
    try:
        from patchright.sync_api import sync_playwright
    except Exception as e:
        logger.info(f"[browser] {url}: browser unavailable: {e}")
        return ""
    try:
        with _PAGE_LOCK:
            with sync_playwright() as pw:
                ctx = _launch(pw)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    if not _open(page, url):
                        logger.info(f"[browser] {url}: the page did not open or its bot check did not clear")
                        return ""
                    page.wait_for_timeout(1500)
                    html = page.content()
                finally:
                    ctx.close()
    except Exception as e:
        logger.info(f"[browser] {url}: {e}")
        return ""
    _HTML_CACHE[url] = (time.time(), html)
    logger.info(f"[browser] {url}: opened in the browser ({len(html)} chars of HTML)")
    return html
