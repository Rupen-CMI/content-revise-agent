"""End-to-end run of the real API (FastAPI TestClient, live LLM and web search) for the topic chain, over a fixed set of
test documents. Per document: /upload -> /step1 -> pick the CMI report of the document's market -> /step2/find_reports ->
/reports/fetch -> /reports/confirm -> /topics -> /topics/choice -> /step2 -> /step3 -> /step4 -> /finalize. Writes
result.json, coverage.json, phrases.json and draft.md to backend/output/topic_tests/<doc slug>/ and prints a summary table.
A failure in one document is recorded and the next document still runs.

Usage (from backend/): python devtools/run_topic_tests.py [--only <substring>] [--force]
"""
import json
import re
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient

import main

DOCS_DIR = BACKEND.parent / "input_docs"
OUT_ROOT = BACKEND / "output" / "topic_tests"

DOCS = [
    ("Cell Line Development for Biologics - Piramal Pharma Solutions.docx", [7], "Cell Line Development Market", 1286),
    ("TEST 1 - One client (Human Translation).docx", [7], "Translation Services Market", 7605),
    ("TEST 2 - Same client twice and a second client (Human Translation).docx", [0, 4, 7], "Translation Services Market", 7605),
    ("TEST 3 - Client far from the market, essay writing (Human Translation).docx", [31], "Translation Services Market", 7605),
    ("TEST 4 - Skincare article, one client (private label manufacturer).docx", [1], "Skin Care Products Market", 1468),
    ("TEST 5 - Skincare article, essay-writing client (does not match the market).docx", [1], "Skin Care Products Market", 1468),
    ("TEST 6 - Project management article, two clients (Wrike and Teamwork).docx", [1, 11], "Project Management Software Market", 5854),
    ("TEST 7 - EV home charging article, same client in two paragraphs (Emporia).docx", [10, 27], "Home EV Charger Market", 1556),
    ("TEST 8 - On-page SEO article, two agencies and a citation (WebFX, Single Grain, Google).docx", [15, 41], "Search Engine Optimization Services Market", 9977),
    ("What is Human Translation.docx", [0, 7], "Translation Services Market", 7605),
]

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class Stage(Exception):
    def __init__(self, stage: str, error: str):
        super().__init__(f"{stage}: {error}")
        self.stage, self.error = stage, error


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", Path(name).stem.lower()).strip("-")


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def pick_report(cands: list[dict], market: str) -> dict:
    words = [_stem(w) for w in re.findall(r"[a-z0-9]+", market.lower()) if w != "market"]
    for c in cands:
        kw = {_stem(w) for w in re.findall(r"[a-z0-9]+", (c.get("keyword") or "").lower())}
        if all(w in kw for w in words):
            return c
    return cands[0]


def strip_tokens(text: str) -> str:
    text = re.sub(r"\[\[CLIENT_LINK:[^|\]]*\|([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[\[CMI_LINK:([^\]]*)\]\]", r"\1", text)
    return re.sub(r"\[\[([^\]]*)\]\]", r"\1", text)


def para_text(p) -> str:
    if isinstance(p, dict):
        return str(p.get("text", ""))
    if isinstance(p, list):
        return "".join(str(s.get("text", "")) if isinstance(s, dict) else str(s) for s in p)
    return str(p)


def draft_md(title: str, sections: list, faq: list) -> str:
    lines = [f"# {strip_tokens(str(title))}"]
    for sec in sections or []:
        lines.append(f"\n## {strip_tokens(str(sec.get('heading', '')))}\n")
        lines += [strip_tokens(para_text(p)) + "\n" for p in sec.get("paragraphs") or []]
    if faq:
        lines.append("\n## FAQ\n")
        for qa in faq:
            lines.append(f"**{strip_tokens(str(qa.get('question', '')))}**\n")
            lines.append(strip_tokens(str(qa.get("answer", ""))) + "\n")
    return "\n".join(lines)


def run_doc(c: TestClient, name: str, indexes: list[int], market: str, news_id: int, out: Path) -> dict:
    timings: dict[str, float] = {}
    state = {"stage": "start"}

    def call(stage: str, path: str, **kw) -> dict:
        state["stage"] = stage
        t = time.time()
        r = c.post(path, **kw)
        timings[stage] = round(time.time() - t, 1)
        if r.status_code != 200:
            raise Stage(stage, r.text)
        return r.json()

    docx = DOCS_DIR / name
    d = call("upload", "/upload", files={"file": (docx.name, docx.read_bytes(), DOCX_MIME)})
    d1 = call("step1", "/step1", json={"filename": docx.name, "article": d["article"],
                                       "sponsor_index": indexes[0], "sponsor_indexes": indexes})
    token = d1["run_token"]
    cm = d1.get("cmi_match")
    sugg = ([cm] if cm else []) + list(d1.get("candidates") or [])
    chosen = next((s for s in sugg if s and str(s.get("news_id")) == str(news_id)), None) or cm
    print(f"  CMI exact match: {cm['keyword'] if cm else 'none'}; using: {chosen['keyword'] if chosen else 'no CMI report'}")
    call("cmi_choice", "/topics/cmi", json={"run_token": token, "use_cmi": bool(chosen),
                                            "report_id": chosen["news_id"] if chosen else None, "market": ""})
    kw = chosen["keyword"] if chosen else ""
    tp = call("topics", "/topics", json={"run_token": token})
    res = tp.get("result") or {}
    pick = tp.get("pick") or res.get("pick") or []
    result = {"doc": name, "market": market, "cmi_report": {"news_id": chosen["news_id"] if chosen else None, "keyword": kw}}
    (out / "coverage.json").write_text(json.dumps({"coverage": res.get("coverage"), "pages": tp.get("pages")},
                                                  indent=2, default=str), encoding="utf-8")
    (out / "phrases.json").write_text(json.dumps(res.get("phrases"), indent=2, default=str), encoding="utf-8")
    if not pick:
        result.update({"status": "no topics", "timings": timings,
                       "topics": {k: v for k, v in res.items() if k not in ("phrases", "coverage")}, "pick": pick})
        return result
    call("topics_choice", "/topics/choice", json={"run_token": token, "topic_ids": pick})
    d2 = call("step2", "/step2", json={"run_token": token})
    d3 = call("step3", "/step3", json={"run_token": token})
    d4 = call("step4", "/step4", json={"run_token": token})
    fin = call("finalize", "/finalize", json={"run_token": token})
    r = fin["result"]
    topics_all = res.get("topics") or res.get("candidates") or []
    picked = [t for t in topics_all if isinstance(t, dict) and t.get("id") in pick]
    tp2 = d2.get("topics") or {}
    evidence = (d3.get("selection") or {}).get("evidence") or []
    result.update({
        "status": "ok", "timings": timings,
        "topics": {k: v for k, v in res.items() if k not in ("phrases", "coverage")},
        "pick": pick, "picked": picked,
        "hits_per_topic": tp2.get("evidence_counts"),
        "evidence": evidence,
        "items_by_topic": d3.get("items_by_topic") or (d3.get("selection") or {}).get("items_by_topic"),
        "title": r.get("title") or d4.get("title"),
        "sections": r.get("sections"), "faq": r.get("faq"), "checks": r.get("checks"),
        "output_file": r.get("output_filename"), "warnings": d2.get("warnings"),
    })
    (out / "draft.md").write_text(draft_md(result["title"], r.get("sections"), r.get("faq")), encoding="utf-8")
    return result


def main_() -> None:
    args = sys.argv[1:]
    force = "--force" in args
    only = args[args.index("--only") + 1].lower() if "--only" in args else ""
    c = TestClient(main.app)
    rows = []
    for name, indexes, market, news_id in DOCS:
        if only and only not in name.lower():
            continue
        out = OUT_ROOT / slug(name)
        out.mkdir(parents=True, exist_ok=True)
        rj = out / "result.json"
        if rj.exists() and not force:
            print(f"skip {name} (result.json exists)")
            continue
        print(f"== {name}")
        t0 = time.time()
        try:
            result = run_doc(c, name, indexes, market, news_id, out)
        except Stage as e:
            result = {"doc": name, "market": market, "status": "failed", "stage": e.stage, "error": e.error}
        except Exception as e:  # noqa: BLE001 - one doc crashing must not stop the others
            result = {"doc": name, "market": market, "status": "failed", "stage": "exception",
                      "error": f"{type(e).__name__}: {e}"}
        total = round(time.time() - t0, 1)
        result["total_seconds"] = total
        rj.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        picked = [t.get("topic") or t.get("id") for t in result.get("picked") or []]
        failed = [ch for ch in result.get("checks") or [] if not ch.get("passed")]
        row = (result["status"] + (f" @{result['stage']}" if result.get("stage") else ""), name[:40],
               "; ".join(map(str, picked)) or "-", len(result.get("evidence") or []), len(failed), total)
        rows.append(row)
        print("  ->", " | ".join(f"{x}" for x in row))
    print("\nSUMMARY")
    print(f"{'status':<24}{'doc':<42}{'evidence':>9}{'failed':>8}{'secs':>8}  topics")
    for s, n, tps, ev, fc, tot in rows:
        print(f"{s:<24}{n:<42}{ev:>9}{fc:>8}{tot:>8}  {tps}")


if __name__ == "__main__":
    main_()
