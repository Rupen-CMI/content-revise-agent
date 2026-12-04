"""Live test: topic recommendation + evidence fetching per market, saved for review.

Usage: python devtools/topic_evidence_test.py [--only <substring>] [--force] [--out topic_evidence_test]
"""
import argparse
import json
import logging
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
import reports  # noqa: E402
import facts  # noqa: E402
from topic_gap import engine, evidence, mining  # noqa: E402

log = logging.getLogger("topic_evidence_test")

MARKETS = [
    "Kombucha Market", "Pickleball Equipment Market", "Vertical Farming Market",
    "Cloud Computing Market", "Sports Nutrition Market", "Electric Bus Market",
]

OUT = Path(__file__).resolve().parent.parent / "output" / "topic_evidence_test"


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def trim(items, n=5):
    out = []
    for t in items or []:
        t = dict(t)
        if isinstance(t.get("phrases"), list):
            t["phrases"] = t["phrases"][:n]
        out.append(t)
    return out


def write_json(path, rec):
    path.write_text(json.dumps(rec, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def run_market(market):
    path = OUT / f"{slug(market)}.json"
    rec = {"market": market}
    try:
        entries = reports.find_named(market)
        if not entries:
            rec["status"] = "no_cmi_report"
            write_json(path, rec)
            return
        e = entries[0]
        rec["cmi"] = {"news_id": e.news_id, "keyword": e.keyword, "url": e.url}
        report = reports.fetch_report(e.news_id, log)
        fact_sheet = facts.run_fact_sheet(report.name, report, log)

        t0 = time.time()
        res = engine.run_topics(market, f"A market research blog post about the {market}.",
                                report, log, refresh=True, rival_mode="fast")
        rec["topics_seconds"] = round(time.time() - t0, 1)
        rec["core"] = res.get("core")
        rec["synonyms"] = res.get("synonyms")
        rec["parents"] = res.get("parents")

        eng_count, kind_count = {}, {}
        for p in res.get("phrases") or []:
            for en in p.get("engines") or []:
                eng_count[en] = eng_count.get(en, 0) + 1
            k = p.get("kind")
            kind_count[k] = kind_count.get(k, 0) + 1
        rec["phrase_engines_count"] = eng_count
        rec["phrase_kind_count"] = kind_count

        pick = res.get("pick") or []
        by_id = {t["id"]: t for t in res["topics"]}
        picked = [by_id[i] for i in pick if i in by_id]

        t1 = time.time()
        hits_by = evidence.collect(picked, fact_sheet, res["core"], log)
        all_topics = evidence._topics_with_players(picked, fact_sheet, res["core"])
        items = evidence.select(all_topics, hits_by, report.name, log)
        rec["evidence_seconds"] = round(time.time() - t1, 1)

        keep = ("id", "topic", "analyst_question", "demand", "status", "recommended",
                "coverage_level", "coverage_summary")
        topics = []
        for t in res["topics"]:
            d = {k: t.get(k) for k in keep}
            d["phrases"] = (t.get("phrases") or [])[:10]
            topics.append(d)
        rec["topics"] = topics
        rec["screened_out"] = trim(res.get("screened_out"), 5)
        rec["picked"] = list(pick)

        hits_out = {}
        for tid, hs in (hits_by or {}).items():
            hits_out[str(tid)] = [
                {"title": getattr(h, "title", None), "source": getattr(h, "source", None),
                 "url": getattr(h, "url", None), "date": str(getattr(h, "date", None))}
                for h in hs or []
            ]
        rec["hits"] = hits_out

        facts_out = {}
        for it in items or []:
            facts_out.setdefault(str(it.get("topic")), []).append(
                {"text": it.get("text"), "source": it.get("source"),
                 "url": it.get("url"), "date": it.get("date")})
        rec["facts"] = facts_out
        rec["status"] = "ok"
    except Exception:
        log.error("market %s failed:\n%s", market, traceback.format_exc())
        rec["status"] = "error"
        rec["error"] = traceback.format_exc()
    write_json(path, rec)


def write_summary():
    head = ("| market | topics | recommended | picked | hits per picked topic | facts per picked topic | "
            "topics_seconds | evidence_seconds | status |\n"
            "|---|---|---|---|---|---|---|---|---|")
    rows = []
    for m in MARKETS:
        p = OUT / f"{slug(m)}.json"
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        topics = d.get("topics") or []
        hits = {k: len(v) for k, v in (d.get("hits") or {}).items()}
        fcts = {k: len(v) for k, v in (d.get("facts") or {}).items()}
        rows.append(
            f"| {m} | {len(topics)} | {sum(1 for t in topics if t.get('recommended'))} | "
            f"{len(d.get('picked') or [])} | {hits or '-'} | {fcts or '-'} | "
            f"{d.get('topics_seconds', '-')} | {d.get('evidence_seconds', '-')} | {d.get('status', '-')} |"
        )
    text = "# Topic evidence test\n\n" + head + "\n" + "\n".join(rows) + "\n"
    (OUT / "summary.md").write_text(text, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out", default="topic_evidence_test")
    a = ap.parse_args()
    global OUT
    OUT = Path(__file__).resolve().parent.parent / "output" / a.out
    OUT.mkdir(parents=True, exist_ok=True)

    fmt = "%(asctime)s %(name)s: %(message)s"
    logging.basicConfig(level=logging.INFO, format=fmt)
    fh = logging.FileHandler(OUT / "run.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter(fmt))
    logging.getLogger().addHandler(fh)

    config.TOPIC_FROZEN = False
    markets = [m for m in MARKETS if not a.only or a.only.lower() in m.lower()]
    for market in markets:
        if (OUT / f"{slug(market)}.json").exists() and not a.force:
            log.info("skip %s (exists)", market)
            continue
        log.info("=== %s ===", market)
        try:
            run_market(market)
        except Exception:
            log.error("unexpected failure:\n%s", traceback.format_exc())
        write_summary()
    write_summary()


if __name__ == "__main__":
    main()
