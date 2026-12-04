"""Evidence per picked topic: web searches driven by each topic's short search query and searched phrases, then one selection call per topic that keeps recent, sourced facts."""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import external_reports
import facts
import llm
import pipeline
import planning


def topic_queries(topic: dict, core: str) -> list[dict]:
    tid = topic["id"]
    phrases = topic.get("phrases") or []
    q = " ".join(str(topic.get("search_query") or "").split())
    if not q or len(q.split()) > 12:
        q = " ".join(f"{core} {topic.get('topic') or ''}".replace(",", " ").split())
    out = [{"id": f"{tid}|q", "question": q, "section": "topic"}]
    if phrases:
        phrase = str(phrases[0])
        if core.lower() not in phrase.lower():
            phrase = f"{core} {phrase}"
        out.append({"id": f"{tid}|p", "question": phrase, "section": "topic"})
    return out


def players_topic(fact_sheet: dict, core: str) -> dict | None:
    names = []
    for p in fact_sheet.get("players") or []:
        name = p.get("name") if isinstance(p, dict) else p
        if name and str(name).strip():
            names.append(str(name).strip())
    if not names:
        return None
    return {"id": "kp", "topic": "Key players",
            "analyst_question": f"What recent moves have leading {core} companies made?",
            "phrases": [f"{n} {core}" for n in names[:3]]}


def _queries_for(topic: dict, core: str) -> list[dict]:
    if topic["id"] == "kp":
        qs = [{"id": f"kp|{i}", "question": ph, "section": "topic"} for i, ph in enumerate(topic["phrases"])]
        qs.append({"id": "kp|q", "question": topic["analyst_question"], "section": "topic"})
        return qs
    return topic_queries(topic, core)


def _topics_with_players(topics: list[dict], fact_sheet: dict, core: str) -> list[dict]:
    topics = list(topics)
    kp = players_topic(fact_sheet, core)
    if kp is not None and not any(t["id"] == "kp" for t in topics):
        topics.append(kp)
    return topics


def collect(topics: list[dict], fact_sheet: dict, core: str, logger: logging.Logger) -> dict[str, list]:
    all_topics = _topics_with_players(topics, fact_sheet, core)

    def run(topic: dict) -> tuple[str, list]:
        pool = pipeline.run_question_evidence(_queries_for(topic, core), logger)
        seen: set[str] = set()
        kept = []
        for hits in pool.values():
            for h in hits:
                if h.url in seen:
                    continue
                seen.add(h.url)
                host = external_reports.host_of(h.url)
                if external_reports.is_research_host(host) or "coherentmarketinsights" in host:
                    continue
                kept.append(h)
        return topic["id"], kept[:10]

    with ThreadPoolExecutor(max_workers=3) as ex:
        return dict(ex.map(run, all_topics))


SELECT_SYSTEM = """You pick facts from web pages that help answer one analyst question about one market, for a market research blog.

Rules:
- Return at most 6 facts.
- Each fact is ONE sentence in your own words that keeps the source's exact figures, names and units.
- Use only what the numbered page text says. Add nothing from memory.
- Prefer facts with figures, named organisations, dates, deals, launches, regulations, adoption or pricing data.
- Only facts dated within the 12 months before the given date.
- Skip facts about other markets, unsourced opinions, advertising claims and negative framing of the market.
- Skip anything taken from market research firms' reports.
- Give the publication or organisation the fact comes from as source_name.
- Give the page number as hit.

Return JSON only: {"facts": [{"hit": int, "text": str, "date": "YYYY-MM" or "", "source_name": str}]}"""

_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_PAGE_CHARS = 2500


def _page_text(h) -> str:
    return (h.excerpt or h.snippet or "")[:_PAGE_CHARS]


def _numbers_ok(text: str, h) -> bool:
    hay = f"{h.title} {h.snippet} {h.excerpt}"
    hay_nc = hay.replace(",", "")
    for m in _NUM_RE.findall(text):
        num = m.replace(",", "").rstrip(".")
        if re.fullmatch(r"\d{4}", num) and 1900 <= int(num) <= 2100:
            continue
        if not num:
            continue
        if num not in hay_nc and m not in hay:
            return False
    return True


def _select_topic(topic: dict, hits: list, market: str, today: datetime, logger: logging.Logger) -> list[dict]:
    tid = topic["id"]
    pages = []
    for n, h in enumerate(hits, 1):
        date = h.date.strftime("%Y-%m-%d") if h.date else ""
        pages.append(f"[{n}] {h.title} | {h.source} | {date} | {h.url}\n{_page_text(h)}")
    user = (f"Today's date: {today:%Y-%m-%d}\nMarket: {market}\nTopic: {topic.get('topic', tid)}\n"
            f"Analyst question: {topic['analyst_question']}\n\nPages:\n\n" + "\n\n".join(pages))
    try:
        res = llm.chat_json(SELECT_SYSTEM, user, call_name="topic_evidence_select", logger=logger,
                            temperature=0, max_tokens=2500)
    except Exception as e:
        logger.warning(f"[topic-evidence] {tid}: selection call failed ({e}); no facts for this topic")
        return []
    out, seen, dropped = [], set(), 0
    for f in (res or {}).get("facts") or []:
        try:
            n = int(f.get("hit"))
        except (TypeError, ValueError, AttributeError):
            dropped += 1
            continue
        text = str(f.get("text") or "").strip()
        if not 1 <= n <= len(hits) or not text or text in seen:
            dropped += 1
            continue
        h = hits[n - 1]
        if not _numbers_ok(text, h):
            dropped += 1
            continue
        date = str(f.get("date") or "").strip()
        try:
            d = datetime.strptime(date, "%Y-%m")
            if (today - d).days > 365:
                dropped += 1
                continue
        except ValueError:
            pass
        seen.add(text)
        out.append({"text": text, "url": h.url, "date": date, "source_name": str(f.get("source_name") or h.source or "")})
    logger.info(f"[topic-evidence] {tid}: kept {len(out)}, dropped {dropped}")
    return out


def select(topics: list[dict], hits_by_topic: dict[str, list], market: str, logger: logging.Logger,
           today: datetime | None = None) -> list[dict]:
    today = today or datetime.now()
    work = [t for t in topics if hits_by_topic.get(t["id"])]
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda t: _select_topic(t, hits_by_topic[t["id"]], market, today, logger), work))
    items, n = [], 0
    for t, facts_ in zip(work, results):
        for f in facts_:
            n += 1
            month = str(f.get("date") or "")[:7]
            month = month if re.fullmatch(r"\d{4}-\d{2}", month) else ""
            name = (f.get("source_name") or "").strip() or "web"
            items.append({"id": f"E{n}", "kind": "evidence", "tags": [], "text": f["text"], "detail": "",
                          "source": f"{name}, {month}" if month else name, "origin": "topic", "historical": False,
                          "sections": {t["id"]}, "subsegment": None, "topic": t["id"], "url": f["url"],
                          "date": f["date"]})
    return items


def build_inputs(market_name: str, fact_sheet: dict, items: list[dict], clients=()) -> planning.PlanInputs:
    allitems: dict[str, dict] = {}
    for f in facts.flatten_fact_sheet(fact_sheet):
        allitems[f["id"]] = {**f, "tags": [], "detail": "", "sections": {"report_context"}}
    for e in items:
        allitems[e["id"]] = e
    return planning.PlanInputs(
        market_name=market_name, intro_angle="", points=[], questions=[], items=allitems,
        segments=[], terms=[], longtails=[], secondary_pool=[], subsegments=[],
        clients=list(clients),
        link_report=fact_sheet.get("report_mode", "cmi") != "external",
        report_mode=fact_sheet.get("report_mode", "cmi"),
    )
