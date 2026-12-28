"""Offline test for the short news queries and the client-page exclusion (no network, no LLM calls).

Run from backend/: python devtools/test_news_queries.py
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topic_gap import evidence  # noqa: E402

NAME, CORE = "self-dumping hoppers", "dumping hopper"

assert evidence.news_query({"id": "t1", "search_query": "dumping hopper price trends"}, NAME, CORE) == "self-dumping hoppers price"
assert evidence.news_query({"id": "t2", "search_query": "hydraulic electric dumping hopper technology trends"}, NAME, CORE) == "self-dumping hoppers hydraulic"
assert evidence.news_query({"id": "why"}, NAME, CORE) == "self-dumping hoppers"
assert evidence.news_query({"id": "geo1", "country": "Germany"}, NAME, CORE) == "self-dumping hoppers Germany"


class Hit:
    def __init__(self, url, title):
        self.url, self.title, self.snippet = url, title, ""


asked = []


def fake_run(questions, logger):
    asked.extend(q["question"] for q in questions)
    return {q["id"]: [Hit("https://ibullmfg.com/x", "Hoppers"),
                      Hit("https://news.test/a", "Iron Bull launches hopper"),
                      Hit("https://news.test/b", "Hopper safety rules")] for q in questions}


evidence.pipeline.run_question_evidence = fake_run
evidence.mining._market_block = lambda *a, **k: ""
got = evidence.collect([{"id": "t1", "topic": "prices", "search_query": "dumping hopper price trends", "analyst_question": "q?"}],
                       CORE, logging.getLogger("test"), exact=NAME, exclude=("iron bull", "ibullmfg", "ibullmfg.com"))
assert [h.url for h in got["t1"]] == ["https://news.test/b"], got
assert "self-dumping hoppers price" in asked, asked
print("OK")
