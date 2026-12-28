"""Offline test: a client page that refuses plain fetches is read in the agent's browser (no network, no real browser).

Run from backend/: python devtools/test_client_browser.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import clients
from topic_gap import browser_rivals

logger = logging.getLogger("test_client_browser")


def refused(*args, **kwargs):
    raise Exception("403 Forbidden")


HTML = ('<html><head><title>Acme Hoppers</title><meta name="description" content="Maker of self-dumping hoppers"></head>'
        '<body><p>' + ("Acme builds self-dumping hoppers for scrap and bulk material handling. " * 5)[:300] + "</p></body></html>")

clients.httpx.get = refused
browser_rivals.page_html = lambda url, logger: HTML
result = clients._read_home("https://acme.test/", logger)
assert "Acme Hoppers" in result, result
assert "HOMEPAGE TEXT" in result, result

browser_rivals.page_html = lambda url, logger: ""
clients._search_identity = lambda url, logger: "LISTING"
result = clients._read_home("https://acme.test/", logger)
assert result == "LISTING", result

print("OK")
