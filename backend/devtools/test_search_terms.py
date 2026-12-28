"""Offline test for the topic search words (exact product name) and the Bing web result filter. No network, no LLM calls.

Run from backend/: python devtools/test_search_terms.py
"""
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import feeds  # noqa: E402
from topic_gap import evidence  # noqa: E402

assert evidence.exact_term("dumping hopper", "Self-Dumping Hoppers Market") == "self-dumping hoppers"
assert evidence.exact_term("smart energy", "Smart Energy Market") == ""
assert evidence.exact_term("dumping hopper", "Forklift Market") == ""
assert evidence._swap("dumping hoppers waste recycling demand", "dumping hopper", "material handling equipment") == (
    "material handling equipment waste recycling demand")

def page(title, snippet=""):
    return SimpleNamespace(title=title, snippet=snippet)


assert not feeds._holds_query(page("SELF Definition & Meaning - Merriam-Webster"), "self-dumping hoppers price trends")
assert feeds._holds_query(page("Self Dumping Hopper Prices 2026", "forklift hoppers"), "self-dumping hoppers price trends")
assert feeds._holds_query(page("Material Handling Equipment Market Size Report"), "material handling equipment market")

searched = []


def fake_search(questions, logger):
    out = {}
    for q in questions:
        searched.append(q["question"])
        out[q["id"]] = [SimpleNamespace(url="https://news.test/a", title="", snippet="")]
    return out


evidence.pipeline.run_question_evidence = fake_search
evidence.mining._market_block = lambda *a, **k: ""

topic = {"id": "t1", "topic": "prices", "search_query": "dumping hopper prices", "analyst_question": "q?"}
res = evidence.collect([topic], "dumping hopper", logging.getLogger("test"), exact="self-dumping hoppers")
assert searched and all(q.startswith("self-dumping hoppers") for q in searched), searched
assert len(res["t1"]) == 1
assert "wide" not in topic
print("OK")
