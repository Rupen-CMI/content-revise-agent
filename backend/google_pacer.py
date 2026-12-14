"""One shared pacer for every Google autocomplete request, so Google never sees a burst.

Requests get evenly spaced slots with a little random delay on top, at most a few wait for a reply at once,
and after Google refuses a request all Google lookups fail at once (GoogleBlocked) for the pause instead of
waiting. Bing and DuckDuckGo do not use this.
"""
import contextlib
import logging
import os
import random
import threading
import time

GOOGLE_INTERVAL_S = float(os.getenv("GOOGLE_INTERVAL_S", 0.33))
GOOGLE_JITTER_S = float(os.getenv("GOOGLE_JITTER_S", 0.33))
GOOGLE_MAX_INFLIGHT = int(os.getenv("GOOGLE_MAX_INFLIGHT", 2))
# a block measured in our logs lasts 2.5-22 minutes, so retrying sooner only lands inside it
GOOGLE_BACKOFF_S = float(os.getenv("GOOGLE_BACKOFF_S", 1500))

log = logging.getLogger("google_pacer")
_lock = threading.Lock()
_next = 0.0
_paused_until = 0.0
_refusals = 0
_inflight = threading.BoundedSemaphore(GOOGLE_MAX_INFLIGHT)


class GoogleBlocked(RuntimeError):
    """Google refused us recently and the pause is still running."""


def blocked() -> bool:
    return time.monotonic() < _paused_until


def turn():
    """Wait for this request's slot; raise GoogleBlocked at once if Google is paused (never waits out a pause)."""
    global _next
    with _lock:
        now = time.monotonic()
        if now < _paused_until:
            raise GoogleBlocked("Google lookups are paused after a refusal")
        start = max(now, _next)
        _next = start + GOOGLE_INTERVAL_S
        fire_at = start + random.uniform(0, GOOGLE_JITTER_S)
    delay = fire_at - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    if blocked():
        raise GoogleBlocked("Google lookups are paused after a refusal")


def refused():
    """Google refused a request: pause every Google lookup for a while."""
    global _paused_until, _next, _refusals
    with _lock:
        _refusals += 1
        now = time.monotonic()
        fresh = _paused_until <= now
        _paused_until = max(_paused_until, now + GOOGLE_BACKOFF_S)
        _next = max(_next, _paused_until)
    if fresh:
        log.info(f"Google refused a request; pausing Google lookups for {GOOGLE_BACKOFF_S / 60:g} min")


def refusal_count() -> int:
    return _refusals


@contextlib.contextmanager
def slot():
    turn()
    _inflight.acquire()
    try:
        yield
    finally:
        _inflight.release()


def is_refusal(status_code) -> bool:
    return status_code in (403, 429, 503)
