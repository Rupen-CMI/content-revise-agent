"""A/B of the write step's reasoning effort with the SAME frozen evidence and plan. Drives /upload -> /step1 -> /reports/fetch
-> /reports/confirm -> /step2 -> /step3 once, freezes what step 4 reads, then runs /step4 + /finalize twice: with
config.WRITE_REASONING_EFFORT "" (off) and "high". Writes output/effort_ab/<variant>.md and output/effort_ab/summary.json.

Usage (from backend/): venv/Scripts/python.exe devtools/effort_ab_probe.py "<docx path>::<catalog market>"
"""
import copy
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

import config
import main

OUT = Path(__file__).resolve().parent.parent / "output" / "effort_ab"
VARIANTS = [("off", ""), ("high", "high")]
FROZEN_ATTRS = ("selection", "evidence", "plan", "plan_inputs")


def seg_text(para) -> str:
    if isinstance(para, str):
        return para
    if isinstance(para, dict):
        return str(para.get("text", ""))
    return "".join(f"[{s['text']} -> {s['url']}]" if s.get("url") else s.get("text", "") for s in para)


def setup(c: TestClient, docx: Path, spec: str) -> str:
    """Everything up to and including /step3; returns the run token."""
    up = c.post("/upload", files={"file": (docx.name, docx.read_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert up.status_code == 200, up.text
    article = up.json()["article"]
    sponsors = [p["index"] for p in article["paragraphs"] if any(l.get("isExternal") for l in p.get("links") or [])]
    s1 = c.post("/step1", json={"filename": docx.name, "article": article, "sponsor_index": sponsors[0], "sponsor_indexes": sponsors})
    assert s1.status_code == 200, s1.text
    d1 = s1.json()
    tok, cands = d1["run_token"], d1["candidates"]
    pick = next((x for x in cands if x["keyword"].lower() == spec.lower()), None)
    if pick is not None:
        body = {"run_token": tok, "kind": "cmi", "report_ids": [pick["news_id"]]}
    else:       # the market is not among the suggestions: use its CMI link, as full_probe does
        import reports
        e = next(x for x in reports.catalog() if x.keyword.lower() == spec.lower())
        body = {"run_token": tok, "kind": "cmi", "report_ids": [], "cmi_report_url": reports.report_url(e.news_id, e.slug, e.fmt)}
    for path, payload in (("/reports/fetch", body),
                          ("/reports/confirm", {"run_token": tok, "kind": "cmi", "fact_sheet_edits": {}}),
                          ("/step2", {"run_token": tok}), ("/step3", {"run_token": tok})):
        r = c.post(path, json=payload)
        assert r.status_code == 200, f"{path}: {r.text}"
    return tok


def log_pos(run) -> int:
    try:
        return Path(run.log_path).stat().st_size
    except OSError:
        return 0


def log_slice(run, offset: int) -> str:
    with open(run.log_path, "rb") as f:
        f.seek(offset)
        return f.read().decode("utf-8", errors="replace")


def run_variant(c: TestClient, tok: str, name: str, effort: str, frozen: dict) -> dict:
    run = main._RUNS[tok]
    for k, v in frozen.items():
        setattr(run, k, copy.deepcopy(v))
    config.WRITE_REASONING_EFFORT = effort
    offset = log_pos(run)
    t0 = time.time()
    s4 = c.post("/step4", json={"run_token": tok})
    assert s4.status_code == 200, s4.text
    d4 = s4.json()
    fin = c.post("/finalize", json={"run_token": tok})
    assert fin.status_code == 200, fin.text
    r = fin.json()["result"]
    seconds = round(time.time() - t0)
    sl = log_slice(run, offset)
    costs = [float(x) for x in re.findall(r"cost=\$?\s*([0-9]*\.?[0-9]+)", sl)]
    reasoning = [int(x) for x in re.findall(r"reasoning_tokens=(\d+)", sl)]
    detail = [ln for ln in sl.splitlines() if re.search(r"\[write\] attempt|\[refill_", ln)]
    write_cost = 0.0
    for ln in detail:
        m = re.search(r"cost=\$?\s*([0-9]*\.?[0-9]+)", ln)
        if m:
            write_cost += float(m.group(1))

    lines = [f"# effort variant: {name} (WRITE_REASONING_EFFORT={effort!r})", "", f"## DRAFT: {d4.get('title')}"]
    body_words = 0
    for sec in d4.get("sections") or []:
        lines.append(f"\n### {sec.get('heading')}" if (sec.get("heading") or "").strip() else "")
        for p in sec.get("paragraphs") or []:
            t = seg_text(p)
            body_words += len(t.split())
            lines.append(t)
    lines.append("\n### FAQ")
    for qa in d4.get("faq") or []:
        a = qa.get("answer")
        a = a if isinstance(a, str) else seg_text(a)
        lines.append(f"Q: {qa.get('question')}\nA ({len(a.split())} words): {a}")
    checks = r.get("checks") or []
    failed = [ch for ch in checks if not ch["passed"]]
    lines += ["", f"## Checks: {len(checks) - len(failed)}/{len(checks)} passed"]
    lines += [f"- FAIL {ch['name']}: {str(ch['detail'])[:300]}" for ch in failed]
    lines += ["", "## Numbers", f"total cost: ${sum(costs):.4f}", f"write-call cost: ${write_cost:.4f}",
              f"reasoning tokens: {sum(reasoning)}", f"seconds (step4+finalize): {seconds}", "", "## Per-call detail"]
    lines += detail
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
    return {"words": body_words, "checks_passed": len(checks) - len(failed), "checks_total": len(checks),
            "failed_checks": [ch["name"] for ch in failed], "total_cost": round(sum(costs), 4),
            "write_call_cost": round(write_cost, 4), "reasoning_tokens": sum(reasoning), "seconds": seconds}


def main_() -> None:
    doc, _, spec = sys.argv[1].partition("::")
    c = TestClient(main.app)
    tok = setup(c, Path(doc), spec.strip())
    run = main._RUNS[tok]
    frozen = {k: copy.deepcopy(getattr(run, k)) for k in FROZEN_ATTRS if hasattr(run, k)}
    # /step4 plans afresh every time (planning.run_plan), so freeze the plan too: the first variant's plan is replayed for the rest.
    real_plan = main.planning.run_plan
    plans: list = []

    def frozen_plan(*a, **kw):
        if not plans:
            plans.append(real_plan(*a, **kw))
        return copy.deepcopy(plans[0])

    main.planning.run_plan = frozen_plan
    summary: dict = {}
    try:
        for name, effort in VARIANTS:
            try:
                summary[name] = run_variant(c, tok, name, effort, frozen)
            except Exception as e:      # one failing variant must not stop the other
                print(f"{name}: ERROR {e!r}"[:600], flush=True)
                summary[name] = {"error": repr(e)[:600]}
    finally:
        main.planning.run_plan = real_plan
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    cols = ("words", "checks_passed", "checks_total", "total_cost", "write_call_cost", "reasoning_tokens", "seconds")
    print("variant  " + "  ".join(f"{k:>16}" for k in cols))
    for name, s in summary.items():
        print(f"{name:<8} " + "  ".join(f"{str(s.get(k, '-')):>16}" for k in cols))
        if s.get("failed_checks"):
            print(f"         failed: {', '.join(s['failed_checks'])}")


if __name__ == "__main__":
    main_()
