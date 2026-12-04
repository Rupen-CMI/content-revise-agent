"""Offline test: topic-mode titles use the market's name without 'Market'."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import market_names
from topic_gap import checks as tc

for full, bare in [("Assessment Services Market", "Assessment Services"),
                   ("Cell Line Development Market", "Cell Line Development"),
                   ("Electric Vehicle Markets", "Electric Vehicle"),
                   ("Market", "Market"),
                   ("Search Engine Optimization (SEO) Services Market", "Search Engine Optimization (SEO) Services")]:
    assert market_names.bare_name(full) == bare, (full, market_names.bare_name(full))

M = "Assessment Services Market"
h, _ = tc.title_problems("Why Demand for Assessment Services Is Surging Among Employers", M, ["F1"], {"F1"})
assert h == [], h
h, _ = tc.title_problems("Assessment Services Market Trends: What Is Driving Growth Now", M, ["F1"], {"F1"})
assert any("report's title" in x for x in h), h
h, _ = tc.title_problems("Pre-Employment Testing Demand Is Surging Across Hiring Teams", M, ["F1"], {"F1"})
assert any("primary keyword" in x for x in h), h

S = "Search Engine Optimization (SEO) Services Market"
h, _ = tc.title_problems("SEO Services Market Shifts Toward AI Answers and Buyers", S, ["F1"], {"F1"})
assert any("report's title" in x for x in h), h
h, _ = tc.title_problems("How AI Answers Are Reshaping Demand for SEO Services Today", S, ["F1"], {"F1"})
assert h == [], h

import logging
import types

import llm
from topic_gap import write as tw

_log = logging.getLogger("test_topic_title")
_inp = types.SimpleNamespace(market_name=M, items={"F1": {"id": "F1", "topic": "t1", "text": "x", "kind": "evidence",
                                                          "source": "news", "sections": ()}})
_topics = [{"id": "t1", "topic": "Pre-employment testing demand", "phrases": ["pre employment testing demand"]}]
_good = "Why Demand for Assessment Services Is Surging Among Employers"
_bad = "Assessment Services Market Trends Are Shifting Across Employers"
_orig = llm.chat_json
_seen = {}
try:
    def _boom(*a, **k):
        raise AssertionError("llm must not be called for a good title")
    llm.chat_json = _boom
    assert tw.retitle(_good, ["F1"], M, _inp, _topics, _log) == (_good, ["F1"])

    def _fix(system, prompt, **k):
        _seen["prompt"] = prompt
        return {"title": _good, "title_basis": ["F1"]}
    llm.chat_json = _fix
    assert tw.retitle(_bad, ["F1"], M, _inp, _topics, _log) == (_good, ["F1"])
    assert "report's title" in _seen["prompt"], _seen["prompt"]
    assert "Pre-Employment and Skills" not in _seen["prompt"]

    llm.chat_json = lambda *a, **k: {"title": "Assessment Services Market Outlook Changes Across Employers", "title_basis": ["F1"]}
    assert tw.retitle(_bad, ["F1"], M, _inp, _topics, _log) == (_bad, ["F1"])
finally:
    llm.chat_json = _orig
print("OK")
