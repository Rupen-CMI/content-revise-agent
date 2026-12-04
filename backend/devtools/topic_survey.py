"""Run only the topic-recommendation engine on many markets and save results.

Usage: python devtools/topic_survey.py [--only <substring>] [--batch N/M] [--force] [--rival fast|both] [--frozen | --fetch]
Frozen (reuse saved queries and rival pages, the default) keeps inputs identical between runs; --fetch goes to the web.
"""
import argparse
import concurrent.futures
import threading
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
from topic_gap import engine  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
log = logging.getLogger("topic_survey")

MARKETS = [
    "Cell Line Development Market", "Skin Care Products Market", "Language Services Market",
    "Electric Vehicle Charger Market", "Cold Chain Market", "Industrial Robotics Market",
    "Plant-based Meat Market", "Telemedicine Market", "Cyber Security Market", "Beer Market",
    "Lithium-ion Battery Market", "Dental Implants Market", "Precision Farming Market",
    "Contract Research Organization Market", "Coffee Market", "Commercial Drone Market",
    "Fuel Cell Market", "Medical Tourism Market", "Workforce Management Market",
    "Data Center Cooling Market", "Organic Fertilizer Market", "Clinical Trial Management System Market",
    "Hearing Aids Market", "Last Mile Delivery Market",
]

OUT = Path(__file__).resolve().parent.parent / "output" / "topic_survey"
_summary_lock = threading.Lock()


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def trim(items):
    out = []
    for t in items or []:
        t = dict(t)
        if isinstance(t.get("phrases"), list):
            t["phrases"] = t["phrases"][:8]
        out.append(t)
    return out


def write_summary():
    rows, details = [], []
    for m in MARKETS:
        p = OUT / f"{slug(m)}.json"
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        status = d.get("status", "ok")
        c = d.get("counts", {})
        cmi = (d.get("cmi") or {}).get("keyword", "-")
        rows.append(
            f"| {m} | {cmi} | {c.get('topics', '-')} | {c.get('screened_out', '-')} | "
            f"{c.get('cmi_yes', '-')}/{c.get('cmi_partial', '-')}/{c.get('cmi_no', '-')} | "
            f"{c.get('low', '-')} | {c.get('recommended', '-')} | {d.get('seconds', '-')} | {status} |"
        )
        recs = [t for t in d.get("topics", []) if t.get("recommended")]
        if recs:
            lines = [f"### {m}"]
            for t in recs:
                cs = t.get("coverage_summary") or {}
                lines.append(
                    f"- {t.get('topic')} — {t.get('analyst_question')} "
                    f"(demand {t.get('demand')}, rivals full/partial "
                    f"{cs.get('rivals_yes')}/{cs.get('rivals_partial')})"
                )
            details.append("\n".join(lines))
    head = ("| market | CMI report | topics | screened | CMI yes/partial/no | low-coverage | "
            "recommended | seconds | status |\n|---|---|---|---|---|---|---|---|---|")
    text = "# Topic survey\n\n" + head + "\n" + "\n".join(rows) + "\n\n" + "\n\n".join(details) + "\n"
    (OUT / "summary.md").write_text(text, encoding="utf-8")


def run_market(market, mode):
    path = OUT / f"{slug(market)}.json"
    rec = {"market": market}
    try:
        entries = reports.find_named(market)
        if not entries:
            rec["status"] = "no_cmi_report"
            path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
            return
        e = entries[0]
        rec["cmi"] = {"news_id": e.news_id, "keyword": e.keyword, "url": e.url}
        try:
            report = reports.fetch_report(e.news_id, log)
        except Exception as ex:
            rec["status"] = "cmi_fetch_failed"
            rec["error"] = f"{type(ex).__name__}: {ex}"
            path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
            return
        context = f"A market research blog post about the {market}."
        t0 = time.time()
        res = engine.run_topics(market, context, report, log, rival_mode=mode)
        rec["seconds"] = round(time.time() - t0, 1)
        quotes = {}
        for pg in res.get("coverage", []) or []:
            if pg.get("source") == "cmi":
                for tid, v in (pg.get("verdicts") or {}).items():
                    if v.get("quote") and tid not in quotes:
                        quotes[tid] = v["quote"]
        topics = trim(res.get("topics"))
        for t in topics:
            q = quotes.get(t.get("id"))
            if q:
                t["cmi_quote"] = q
        screened = trim(res.get("screened_out"))
        phrases = res.get("phrases") or []
        phrase_counts = {}
        for p in phrases:
            k = p.get("kind")
            phrase_counts[k] = phrase_counts.get(k, 0) + 1
        cs =[(t.get("coverage_summary") or {}).get("cmi") for t in topics]
        rec.update({
            "status": "ok",
            "queries_total": res.get("queries_total"),
            "queries_research": res.get("queries_research"),
            "pages": res.get("pages"),
            "counts": {
                "topics": len(topics),
                "screened_out": len(screened),
                "cmi_yes": sum(1 for c in cs if c == "yes"),
                "cmi_partial": sum(1 for c in cs if c == "partial"),
                "cmi_no": sum(1 for c in cs if c == "no"),
                "low": sum(1 for t in topics if t.get("coverage_level") == "low"),
                "recommended": sum(1 for t in topics if t.get("recommended")),
            },
            "phrase_counts": phrase_counts,
            "phrase_sample": {
                "research": [[p.get("phrase"), p.get("intel"), round(p.get("score") or 0, 2)]
                             for p in sorted((p for p in phrases if p.get("kind") == "research"),
                                             key=lambda p: p.get("score") or 0, reverse=True)[:60]],
                "rejected": [[p.get("phrase"), p.get("kind"), round(p.get("score") or 0, 2)]
                             for p in sorted((p for p in phrases if p.get("kind") in ("no_value", "noise", "off_market")),
                                             key=lambda p: p.get("score") or 0, reverse=True)[:40]],
            },
            "topics": topics,
            "screened_out": screened,
        })
    except Exception as ex:
        log.error("market %s failed:\n%s", market, traceback.format_exc())
        rec["status"] = "error"
        rec["error"] = f"{type(ex).__name__}: {ex}"
    path.write_text(json.dumps(rec, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--batch")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--rival", default="fast")
    ap.add_argument("--out", default="topic_survey")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--frozen", action="store_true", help="reuse saved queries and rival pages (the default)")
    ap.add_argument("--fetch", action="store_true", help="fetch fresh queries and rival pages instead of reusing saved ones")
    a = ap.parse_args()
    config.TOPIC_FROZEN = not a.fetch
    global OUT
    OUT = Path(__file__).resolve().parent.parent / "output" / a.out
    OUT.mkdir(parents=True, exist_ok=True)
    markets = list(MARKETS)
    if a.batch:
        n, m = (int(x) for x in a.batch.split("/"))
        markets = [x for i, x in enumerate(markets) if i % m == n - 1]
    if a.only:
        markets = [x for x in markets if a.only.lower() in x.lower()]

    def work(market):
        if (OUT / f"{slug(market)}.json").exists() and not a.force:
            log.info("skip %s (exists)", market)
            return
        log.info("=== %s ===", market)
        try:
            run_market(market, a.rival)
        except Exception:
            log.error("unexpected failure:\n%s", traceback.format_exc())
        with _summary_lock:
            write_summary()

    if a.workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            list(ex.map(work, markets))
    else:
        for market in markets:
            work(market)
    with _summary_lock:
        write_summary()


if __name__ == "__main__":
    main()
