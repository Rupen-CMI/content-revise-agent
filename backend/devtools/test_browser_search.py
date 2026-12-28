"""Offline test for the browser Bing search (no network). LIVE=1 adds one real search in the browser.

Run from backend/: python devtools/test_browser_search.py
"""
import base64
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import browser_search
import feeds

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("test_browser_search")

enc = base64.urlsafe_b64encode(b"https://example.com/a").decode().rstrip("=")
assert browser_search._decode_link("https://www.bing.com/ck/a?!&&p=x&u=a1" + enc) == "https://example.com/a"

real_search, real_get = browser_search.search, feeds._Bing._get
calls = []


def _boom(self, query, web=False):
    raise AssertionError("HTTP used")


def _record(self, query, web=False):
    calls.append(query)
    return []


try:
    with httpx.Client() as client:
        browser_search.search = lambda q, lg: []
        feeds._Bing._get = _boom
        assert feeds._Bing(client, logger).search("q", web=True) == []
        browser_search.search = lambda q, lg: None
        feeds._Bing._get = _record
        assert feeds._Bing(client, logger).search("q", web=True) == []
        assert calls == ["q"]
finally:
    browser_search.search, feeds._Bing._get = real_search, real_get
print("OK")

if os.getenv("LIVE") == "1":
    found = browser_search.search("hydraulic self-dumping hoppers", logger)
    assert found, f"no live results: {found!r}"
    for h in found[:5]:
        print(f"{h.title} | {h.source}")
