"""Judge which topics the CMI report page and rival report pages already cover; decide gap topics and recommendations."""
import json, re, hashlib, threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import llm, reports

VERDICTS = ("yes", "partial", "no")
def coverage_level(full: int, part: int) -> str:
    """Rival coverage of one topic: only a rival page that answers the question counts fully; a partial answer counts a quarter."""
    weight = full + part / 4
    if full >= 3 or weight >= 3:
        return "high"
    return "low" if weight <= 1.5 else "medium"


RELATIONS = ("same", "broader", "narrower", "adjacent", "unrelated")

COVER_SYSTEM = (
    "You are a market-research analyst deciding whether a report page directly answers each analyst "
    "question. Judge the question itself, not its subject area. For each topic give a verdict: "
    "\"yes\" (the page text itself states the answer to this question: figures, findings or analysis "
    "a reader could use as the answer), \"partial\" (the page text gives part of the answer, such as "
    "some relevant figures or findings, but leaves the main question open), or \"no\" (the page text "
    "does not answer it). Only answering content counts. The following are NOT an answer and get "
    "\"no\": a heading, table-of-contents entry, chapter or section title, segment or category name, "
    "a list of company names, a list of who the report is for, a description of what the report "
    "contains or offers, a prompt to request a sample or buy, and a statement about the market as a "
    "whole, such as its overall size or growth, that does not address the question. Give a quote "
    "copied EXACTLY from the page, at most 300 characters, that is the answering text itself; the "
    "quote is \"\" when the verdict is \"no\". Also "
    "say which market the page is about (\"page_market\") and its \"relation\" to the target "
    "market: one of same, broader, narrower, adjacent, unrelated. If the page is not a report "
    "on one market (a search-results or listing page of many reports, a category page, a page "
    "about buying reports, or a chart page), set relation \"unrelated\". "
    "Every topic id must appear exactly once. "
    "Return JSON only: {\"page_market\": str, \"relation\": str, "
    "\"coverage\": [[id, verdict, quote], ...]}."
)


def norm(s):
    s = re.sub(r"\s+", " ", (s or "").lower())
    return re.sub(r"[^a-z0-9 ]", "", s)


def quote_ok(quote, text_norm):
    q = norm(quote)
    return bool(q) and (q in text_norm or q[:60] in text_norm)


def judge_call(market, host, text, topics, logger):
    lines = "\n".join(f"{t['id']} | {t['topic']} | {t['analyst_question']} | e.g. " +
                      "; ".join(t["phrases"][:4]) for t in topics)
    user = (f"Market: {market}\nPage host: {host}\n\nPAGE TEXT:\n{text[:30000]}\n\n"
            f"TOPICS (id | topic | analyst_question | examples):\n{lines}")
    return llm.chat_json(COVER_SYSTEM, user, call_name="topic_gap_coverage",
                         logger=logger, temperature=0, max_tokens=10000)


def judge_page(market, host, text, topics, logger):
    ids = {t["id"] for t in topics}
    got, page_market, relation = {}, "", "unrelated"
    todo = list(topics)
    for attempt in range(2):
        if not todo:
            break
        data = judge_call(market, host, text, todo, logger)
        if attempt == 0:
            page_market = str(data.get("page_market", ""))
            r = str(data.get("relation", "")).strip().lower()
            relation = r if r in RELATIONS else "unrelated"
        for e in data.get("coverage", []) or []:
            if not isinstance(e, (list, tuple)) or len(e) < 2:
                continue
            tid, v = str(e[0]).strip(), str(e[1]).strip().lower()
            if tid in ids and tid not in got and v in VERDICTS:
                got[tid] = (v, str(e[2]) if len(e) > 2 and e[2] else "")
        todo = [t for t in topics if t["id"] not in got]
    tn = norm(text)
    verdicts = {}
    for t in topics:
        v, q = got.get(t["id"], ("unknown", ""))
        ok = True
        if v in ("yes", "partial") and q:
            ok = quote_ok(q, tn)
            if not ok and v == "yes":
                v = "partial"
        elif v == "yes":  # a yes with no quote cannot be checked
            ok, v = False, "partial"
        verdicts[t["id"]] = {"verdict": v, "quote": q, "quote_ok": ok}
    return {"page_market": page_market, "relation": relation, "verdicts": verdicts}


def cmi_page_text(report) -> str:
    if report is None:
        return ""
    text = report.sections.get("live_report_page", "")
    text += "\n\nSEGMENTS: " + ", ".join(report.segment_terms)
    text += "\n\nPAGE FAQ: " + " ".join(f.get("question", "") for f in report.page_faq)
    return text


def judge_all(market, topics, pages, logger, cache_path=None) -> list[dict]:
    """pages: [(source, url, text)]. Returns [{"source", "url", **judge_page(...)}] in page order."""
    cache = {}
    if cache_path and Path(cache_path).exists():
        try:
            cache = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    h = hashlib.sha1(json.dumps([COVER_SYSTEM, [[t["id"], t["topic"], t["analyst_question"]]
                                 for t in topics]]).encode("utf-8")).hexdigest()[:10]
    lock = threading.Lock()

    def work(page):
        source, url, text = page
        key = f"{source}|{url}|{h}"
        with lock:
            hit = cache.get(key)
        if hit is None:
            logger.info(f"judging {source} ...")
            hit = judge_page(market, source, text, topics, logger)
            with lock:
                cache[key] = hit
                if cache_path:
                    p = Path(cache_path)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
        return {"source": source, "url": url, **hit}

    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(work, pages))


def decide(topics, results) -> list[dict]:
    cmi_res = next((r for r in results if r["source"] == "cmi"), None)
    rivals = [r for r in results if r["source"] != "cmi"]
    for t in topics:
        tid = t["id"]
        cv = cmi_res["verdicts"][tid]["verdict"] if cmi_res else "unknown"
        ok = [r for r in rivals if r["relation"] != "unrelated"]
        ry = [r["source"] for r in ok if r["verdicts"].get(tid, {}).get("verdict") == "yes"]
        rp = [r["source"] for r in ok if r["verdicts"].get(tid, {}).get("verdict") == "partial"]
        ry = list(dict.fromkeys(ry))
        rp = [s for s in dict.fromkeys(rp) if s not in ry]
        if cv == "yes":
            status, reason = "dropped_cmi", "CMI's own report page already covers this topic."
        elif len(ry) >= 3:
            status, reason = "dropped_rivals", f"{len(ry)} rival research firms already cover it."
        else:
            status = "kept"
            reason = (f"CMI does not cover it (verdict: {cv}) and only {len(ry)} rival(s) fully cover it"
                      f" ({len(rp)} partially).")
        t["coverage_summary"] = {"cmi": cv, "rivals_yes": ry, "rivals_partial": rp,
                                 "rival_pages_checked": len({r["source"] for r in ok})}
        t["status"], t["reason"] = status, reason
        t["coverage_level"] = coverage_level(len(ry), len(rp))

    # recommendations: no CMI coverage at all + low rival coverage; every topic already comes from real searches, so demand
    # ranks the recommendations (the topic list is shown by demand) instead of removing half of them
    for t in topics:
        cs = t["coverage_summary"]
        rec = cs["cmi"] in ("no", "unknown") and t["coverage_level"] == "low"
        t["recommended"] = rec
        if rec:
            why = f"demand {t.get('demand', 0):.1f}"
            t["recommend_reason"] = (f"Searched ({why}). Low coverage: {len(cs['rivals_yes'])} rival(s) "
                                     f"cover it fully, {len(cs['rivals_partial'])} partly; CMI: {cs['cmi']}.")
    return topics
