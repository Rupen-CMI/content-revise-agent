"""A/B of two code copies' prompts on the SAME frozen run state (evidence + selection after /step3), so search noise is gone.

Copy this one file into each backend copy's devtools/ and run it there from that backend/ folder.

  prep : python devtools/frozen_prompt_ab.py prep "<docx path>::<catalog market>" <state_file.pkl>
         drives /upload -> /step1 -> /reports/fetch -> /reports/confirm -> /step2 -> /step3 (as full_probe does), then pickles
         every RunState field run_store saves (run_store.values) to <state_file.pkl>. Prints the token.
  write: python devtools/frozen_prompt_ab.py write <state_file.pkl> <label> <n> <out_dir>
         rebuilds the RunState from the pickle (the way main._restore_run does), then n times: restores the frozen
         attributes, POSTs /step4 and /finalize, writes <out_dir>/<label>_<i>.md and appends <out_dir>/<label>_summary.json.

Set AB_FREEZE_PLAN=1 to also replay the first run's plan (planning.run_plan) for the later runs; by default /step4 plans afresh,
so the planning prompts are part of what is compared.
Set AB_EFFORTS="off,high,off,high" to run one run per entry with config.WRITE_REASONING_EFFORT set to it ("off" = none); n is then
ignored, rows are labelled with their effort and printed grouped by effort. Combine with AB_FREEZE_PLAN=1 so all runs share one plan.
"""
import copy
import json
import os
import pickle
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

import config
import main
import run_store

# What /step3 leaves on the run and /step4 reads; re-applied (deep-copied) before every write run so runs cannot leak into each other.
FROZEN_ATTRS = ("selection", "evidence", "plan", "plan_inputs", "subsegments", "section_plan", "section_queries",
                "search_groups", "fact_sheet", "report", "report_mode", "report_tabs", "hits", "claim_pool",
                "question_evidence", "report_claims", "report_claim_evidence", "demand", "publisher", "gap_pages",
                "longtails", "questions", "clients", "client_notes", "warnings")


def seg_text(para) -> str:
    if isinstance(para, str):
        return para
    if isinstance(para, dict):
        return str(para.get("text", ""))
    return "".join(f"[{s['text']} -> {s['url']}]" if s.get("url") else s.get("text", "") for s in para)


def prep(docx: Path, spec: str, state_file: Path) -> None:
    c = TestClient(main.app)
    up = c.post("/upload", files={"file": (docx.name, docx.read_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert up.status_code == 200, up.text
    article = up.json()["article"]
    sponsors = [p["index"] for p in article["paragraphs"] if any(l.get("isExternal") for l in p.get("links") or [])]
    s1 = c.post("/step1", json={"filename": docx.name, "article": article, "sponsor_index": sponsors[0], "sponsor_indexes": sponsors})
    assert s1.status_code == 200, s1.text
    d1 = s1.json()
    tok, cands = d1["run_token"], d1["candidates"]
    if spec.startswith("link="):
        body = {"run_token": tok, "kind": "cmi", "report_ids": [], "cmi_report_url": spec[5:]}
    else:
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
    run = main._RUNS[tok]
    data = run_store.values(run)        # the same dict run_store.save pickles (all fields but logger/log_path/timers/futures)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    with state_file.open("wb") as fh:
        pickle.dump(data, fh, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"saved {len(data)} fields to {state_file}")
    print(f"token: {tok}")


def rebuild_run(data: dict):
    """Same as main._restore_run, but from a dict (not runs/<token>.pkl): a RunState with a fresh logger."""
    data = dict(data)
    new_logger = getattr(main, "new_run_logger", None)
    if new_logger is None:
        import pipeline_log
        new_logger = pipeline_log.new_run_logger
    logger, log_path = new_logger(label="frozen_ab")
    run = main.RunState(
        filename=data.pop("filename", "restored.docx"),
        article=data.pop("article", None) or main.SourceArticle(title="", paragraphs=[]),
        sponsor=data.pop("sponsor", None) or main.Paragraph(index=0, text=""),
        orient=data.pop("orient", None) or {},
        candidates=data.pop("candidates", None) or [],
        logger=logger, log_path=log_path,
    )
    for name, value in data.items():
        setattr(run, name, value)
    return run


def log_pos(run) -> int:
    try:
        return Path(run.log_path).stat().st_size
    except OSError:
        return 0


def log_slice(run, offset: int) -> str:
    with open(run.log_path, "rb") as f:
        f.seek(offset)
        return f.read().decode("utf-8", errors="replace")


def one_run(c: TestClient, tok: str, frozen: dict, label: str, i: int, out_dir: Path, effort: str | None = None) -> dict:
    run = main._RUNS[tok]
    for k, v in frozen.items():
        setattr(run, k, copy.deepcopy(v))
    for k in ("title", "sections", "faq", "evidence_citations"):     # step 4's own products start empty each time
        setattr(run, k, [] if k != "title" else "")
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

    lines = [f"# {label} run {i}" + (f" (effort: {effort or 'off'})" if effort is not None else ""), "", f"## DRAFT: {d4.get('title')}"]
    words = 0
    for sec in d4.get("sections") or []:
        lines.append(f"\n### {sec.get('heading')}" if (sec.get("heading") or "").strip() else "")
        for p in sec.get("paragraphs") or []:
            t = seg_text(p)
            words += len(t.split())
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
    lines += ["", f"cost: ${sum(costs):.4f}; reasoning tokens: {sum(reasoning)}; seconds (step4+finalize): {seconds}"]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{label}_{i}.md").write_text("\n".join(lines), encoding="utf-8")
    neg = next((str(ch["detail"]) for ch in failed if ch["name"].lower().startswith("positive only")), "")
    return {"run": i, "words": words, "checks_passed": len(checks) - len(failed), "checks_total": len(checks),
            "failed_checks": [ch["name"] for ch in failed], "negative_wording_hits": neg,
            "total_cost": round(sum(costs), 4), "reasoning_tokens": sum(reasoning), "seconds": seconds}


def write(state_file: Path, label: str, n: int, out_dir: Path) -> None:
    with state_file.open("rb") as fh:
        data = pickle.load(fh)
    run = rebuild_run(data)
    tok = "ab" + os.urandom(10).hex()        # a fresh hex token; the run lives in main._RUNS only
    main._RUNS[tok] = run
    frozen = {k: copy.deepcopy(getattr(run, k)) for k in FROZEN_ATTRS if hasattr(run, k)}
    c = TestClient(main.app)
    real_plan = main.planning.run_plan
    if os.environ.get("AB_FREEZE_PLAN") == "1":
        plans: list = []

        def frozen_plan(*a, **kw):
            if not plans:
                plans.append(real_plan(*a, **kw))
            return copy.deepcopy(plans[0])
        main.planning.run_plan = frozen_plan
    out_dir.mkdir(parents=True, exist_ok=True)
    summ_path = out_dir / f"{label}_summary.json"
    summary = json.loads(summ_path.read_text(encoding="utf-8")) if summ_path.exists() else []
    rows = []
    # AB_EFFORTS="off,high,off,high": one run per entry, each with that WRITE_REASONING_EFFORT ("off" = ""); n is then ignored.
    # Use it with AB_FREEZE_PLAN=1 so every run (the first computes it) writes from the SAME plan.
    efforts = [("" if e.strip().lower() == "off" else e.strip().lower())
               for e in os.environ.get("AB_EFFORTS", "").split(",") if e.strip()]
    if efforts and os.environ.get("AB_FREEZE_PLAN") != "1":
        print("note: AB_EFFORTS is set without AB_FREEZE_PLAN=1, so each run plans afresh")
    original_effort = config.WRITE_REASONING_EFFORT
    try:
        for i in range(1, (len(efforts) or n) + 1):
            effort = efforts[i - 1] if efforts else None
            if effort is not None:
                config.WRITE_REASONING_EFFORT = effort
            try:
                row = one_run(c, tok, frozen, label, i, out_dir, effort)
            except Exception as e:      # one failing run must not stop the rest
                print(f"run {i}: ERROR {e!r}"[:600], flush=True)
                row = {"run": i, "error": repr(e)[:600]}
            if effort is not None:
                row["effort"] = effort or "off"
            rows.append(row)
            summary.append(row)
            summ_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    finally:
        main.planning.run_plan = real_plan
        config.WRITE_REASONING_EFFORT = original_effort
    cols = ("words", "checks_passed", "checks_total", "total_cost", "seconds")
    if efforts:      # grouped by effort, runs in their order within a group
        rows = sorted(rows, key=lambda r: (r.get("effort", ""), r["run"]))
    print("effort " + "run  " + "  ".join(f"{k:>14}" for k in cols))
    for row in rows:
        print(f"{row.get('effort', '-'):<6} {row['run']:<4} " + "  ".join(f"{str(row.get(k, '-')):>14}" for k in cols))
        if row.get("failed_checks"):
            print(f"     failed: {', '.join(row['failed_checks'])}")
        if row.get("negative_wording_hits"):
            print(f"     negative wording: {row['negative_wording_hits'][:300]}")
        if row.get("error"):
            print(f"     error: {row['error']}")


def usage() -> None:
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "prep":
        doc, _, spec = a[1].partition("::")
        prep(Path(doc), spec.strip(), Path(a[2]))
    elif len(a) == 5 and a[0] == "write":
        write(Path(a[1]), a[2], int(a[3]), Path(a[4]))
    else:
        usage()
