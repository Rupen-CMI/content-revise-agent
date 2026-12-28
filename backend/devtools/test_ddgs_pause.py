"""Offline test for the DDGS pause rule (no network).

Run from backend/: python devtools/test_ddgs_pause.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ddgs.exceptions import DDGSException  # noqa: E402

import search  # noqa: E402

log = logging.getLogger("test")
search.cache_lookup = lambda kind, query: None
search.cache_store = lambda kind, query, hits: None


def reset():
    search._ddgs_disabled_until = 0.0
    search._ddgs_empty_in_a_row.update(news=0, text=0)


def raising(message):
    def fn(d, query):
        raise DDGSException(message)
    return fn


def run(fn, kind="text"):
    return search._attempt(fn, None, "q", kind, log)


reset()
empty = raising("No results found.")
for _ in range(2):
    assert run(empty) == []
assert search.ddgs_available()
assert search._ddgs_empty_in_a_row["text"] == 2

# a news success leaves the text count alone
assert run(lambda d, query: [], "news") == []
assert search._ddgs_empty_in_a_row == {"news": 0, "text": 2}

assert run(lambda d, query: []) == []
assert search._ddgs_empty_in_a_row["text"] == 0

for _ in range(2):
    run(empty)
assert search.ddgs_available()
run(empty)
assert not search.ddgs_available()
assert search._ddgs_empty_in_a_row["text"] == 0

reset()
assert run(raising("Ratelimit")) == []
assert not search.ddgs_available()

reset()
print("OK")
