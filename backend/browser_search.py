"""Bing web search in the agent's own browser. It uses a profile separate from the rival/client browser, so the two
never collide. One browser worker thread is shared by all callers and is closed after it idles.

Bing answers plain HTTP requests for uncommon queries with unrelated popular pages; a real browser gets proper results.
"""
from __future__ import annotations
import base64
import logging
import queue
import random
import threading
import time
from concurrent.futures import Future
from urllib.parse import parse_qs, quote_plus, urlparse

import config
import search as search_mod
from topic_gap import browser_rivals, mining

PROFILE = mining.CACHE / "edge_profile_search"

_IDLE_CLOSE_S = 90
_GAP_S = 2.0               # minimum seconds between two searches (+ random 0-1.5 s)
_PAUSE_S = 30 * 60         # after a challenge or launch failure the browser search is off process-wide
_PER_QUERY = 10
_WAIT_S = 60

_RESULTS_JS = """(max) => [...document.querySelectorAll('li.b_algo')].slice(0, max).map(li => {
  const a = li.querySelector('h2 a');
  let snippet = '';
  for (const s of ['.b_caption p', '.b_lineclamp2', '.b_lineclamp3', '.b_lineclamp4', 'p']) {
    const e = li.querySelector(s);
    if (e) { snippet = e.innerText || e.textContent; break; }
  }
  return a ? {title: a.innerText || a.textContent, href: a.href, snippet: snippet || ''} : null;
}).filter(Boolean)"""
_CHALLENGE_MARKS = ("captcha", "verify you are", "unusual traffic", "are you a robot")

_lock = threading.Lock()
_jobs: queue.Queue = queue.Queue()
_worker: threading.Thread | None = None
_paused_until = 0.0


class _Challenged(Exception):
    pass


class _LaunchFailed(Exception):
    pass


def _decode_link(href: str) -> str | None:
    """The real address behind a Bing tracking link; other links unchanged; None when it cannot be decoded."""
    parts = urlparse(href)
    host = parts.hostname or ""
    if not (host == "bing.com" or host.endswith(".bing.com")):
        return href
    u = (parse_qs(parts.query).get("u") or [""])[0]
    if not u.startswith("a1"):
        return href
    raw = u[2:]
    try:
        url = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return url if url.startswith(("http://", "https://")) else None


def _run_query(page, query: str) -> list[dict]:
    page.goto("https://www.bing.com/search?q=" + quote_plus(query) + "&setlang=en&cc=US", timeout=45000)
    page.wait_for_timeout(1200)
    rows = page.evaluate(_RESULTS_JS, _PER_QUERY)
    if not rows:
        text = (page.evaluate("() => document.body ? document.body.innerText : ''") or "").lower()[:5000]
        if any(m in text for m in _CHALLENGE_MARKS):
            raise _Challenged("Bing asked for a human check")
    return rows


def _work() -> None:
    """The browser thread: the only place Playwright objects are touched."""
    global _worker
    pw = ctx = page = None
    last = 0.0
    try:
        while True:
            try:
                query, fut = _jobs.get(timeout=_IDLE_CLOSE_S)
            except queue.Empty:
                with _lock:
                    if _jobs.empty():
                        break
                continue
            if not fut.set_running_or_notify_cancel():
                continue   # the caller gave up waiting
            try:
                if time.monotonic() < _paused_until:
                    raise _Challenged("paused")
                if ctx is None:
                    try:
                        from patchright.sync_api import sync_playwright
                        pw = pw or sync_playwright().start()
                        ctx = browser_rivals._launch(pw, profile=PROFILE)
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    except Exception as e:
                        raise _LaunchFailed(f"browser did not start ({type(e).__name__})") from e
                wait = last + _GAP_S + random.uniform(0, 1.5) - time.monotonic() if last else 0
                if wait > 0:
                    time.sleep(wait)
                try:
                    fut.set_result(_run_query(page, query))
                finally:
                    last = time.monotonic()
            except Exception as e:
                fut.set_exception(e)
                page_load = "net::ERR_" in str(e) or type(e).__name__ == "TimeoutError"   # the browser itself is fine
                if not isinstance(e, _Challenged) and not page_load:
                    # a closed or crashed browser must not fail every later search: start a fresh one next time
                    _close(ctx, None)
                    ctx = page = None
    finally:
        _close(ctx, pw)
        with _lock:
            if _worker is threading.current_thread():
                _worker = None
                if not _jobs.empty():
                    _start_locked()


def _close(ctx, pw) -> None:
    for closer in (ctx and ctx.close, pw and pw.stop):
        if closer:
            try:
                closer()
            except Exception:
                pass


def _start_locked() -> None:
    global _worker
    _worker = threading.Thread(target=_work, name="bing-browser", daemon=True)
    _worker.start()


def _submit(query: str) -> Future:
    fut: Future = Future()
    with _lock:
        _jobs.put((query, fut))
        if _worker is None or not _worker.is_alive():
            _start_locked()
    return fut


def _pause(why: str, logger: logging.Logger) -> None:
    global _paused_until
    with _lock:
        first = time.monotonic() >= _paused_until
        if first:
            _paused_until = time.monotonic() + _PAUSE_S
    if first:
        logger.warning(f"[bing browser] off for 30 minutes: {why}")


def search(query: str, logger: logging.Logger) -> list[search_mod.SearchHit] | None:
    """Bing web results for the query, or None when the browser cannot answer (the caller then uses the RSS feed)."""
    if config.TOPIC_FROZEN or time.monotonic() < _paused_until:
        return None
    cached = search_mod.cache_lookup("bing_browser", query)
    if cached is not None:
        logger.info(f"[cache] bing_browser {query!r}: {len(cached)} cached result(s)")
        return cached
    try:
        import patchright.sync_api  # noqa: F401
    except ImportError:
        return None
    fut = _submit(query)
    try:
        rows = fut.result(timeout=_WAIT_S)
    except (_Challenged, _LaunchFailed) as e:
        _pause(str(e), logger)
        return None
    except Exception as e:
        fut.cancel()
        line = (str(e).splitlines() or [""])[0][:200]
        logger.info(f"[bing browser] {query!r}: {type(e).__name__}: {line}")
        return None
    hits = []
    for row in rows:
        url = _decode_link(row.get("href") or "")
        if not url:
            continue
        host = (urlparse(url).hostname or "").removeprefix("www.")
        hits.append(search_mod.SearchHit(title=(row.get("title") or "").strip(), snippet=(row.get("snippet") or "").strip(),
                                         url=url, source=host, date=None, query=query))
    search_mod.cache_store("bing_browser", query, hits)
    logger.info(f"[bing browser] {query!r} -> {len(hits)} result(s)")
    return hits
