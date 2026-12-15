"""Topic-gap engine: mined topics -> coverage by CMI and rival report pages -> gap topics and recommendations."""
import config
import reports
from topic_gap import coverage, market_sheet, mining, rivals


def run_topics(market, context, cmi_report, logger, refresh=False, rival_mode=None, sheet_exclude_hosts=()) -> dict:
    segments_text = None
    if cmi_report is not None:
        segments_text = "; ".join(cmi_report.segment_terms) or reports.coverage(
            [cmi_report.news_id]).get(cmi_report.news_id, "")
    mined = mining.mine(market, context, logger, refresh, segments_text=segments_text,
                        has_report=cmi_report is not None)
    topics = [{"id": f"t{i}", **t} for i, t in enumerate(mined["topics"], 1)]
    pages = []
    if cmi_report is not None:
        text = coverage.cmi_page_text(cmi_report)
        if text:
            pages.append(("cmi", cmi_report.url, text))
    rival_pages = rivals.find_rival_pages(market, mined["core"], mined["parents"], logger, rival_mode,
                                         segment_terms=cmi_report.segment_terms if cmi_report is not None else ())
    pages += [(p["host"], p["url"], p["text"]) for p in rival_pages]
    finder_by_host = {p["host"]: p["finder"] for p in rival_pages}
    part_by_url = {p["url"]: p.get("part") for p in rival_pages}
    results = coverage.judge_all(
        market, topics, pages, logger,
        cache_path=mining.CACHE / mining.slugify(mined["core"]) / "coverage_cache.json")
    coverage.decide(topics, results)
    market_sheet_fs = None
    if cmi_report is None:
        # No CMI report: the market paragraph's figures come from the rival pages just judged to be about this market.
        relations = {r["url"]: r.get("relation") for r in results}
        try:
            market_sheet_fs = market_sheet.build(market, rival_pages, relations, logger, exclude_hosts=sheet_exclude_hosts)
        except Exception:
            logger.warning("[topic_gap] the market sheet could not be built", exc_info=True)
    screened = [{"id": f"s{i}", **t, "status": "screened_out", "recommended": False, "coverage_level": None}
                for i, t in enumerate(mined["screened_out"], 1)]
    return {
        "market": market, "core": mined["core"], "synonyms": mined["synonyms"], "parents": mined["parents"],
        "topics": topics, "screened_out": screened,
        "pages": [{"source": r["source"], "url": r["url"], "page_market": r.get("page_market"),
                   "relation": r.get("relation"),
                   "finder": "cmi" if r["source"] == "cmi" else finder_by_host.get(r["source"], "fast"),
                   "part": part_by_url.get(r["url"])}
                  for r in results],
        "coverage": results, "phrases": mined["phrases"], "queries_total": len(mined["phrases"]),
        "queries_research": sum(1 for p in mined["phrases"] if p.get("kind") == "research"),
        "pick": default_pick(topics),
        "scope": mined.get("scope"),
        "market_sheet": market_sheet_fs,
    }


# Only kept topics (fewer than 3 rivals cover them fully) that CMI does not cover at all. Low rival coverage always
# comes before higher partial coverage; within each tier solid topics come first, then demand.
# Last resort only: when fewer than TOPIC_WRITE_COUNT qualify, CMI-partial kept topics fill up; CMI "yes" topics never.
def _candidates(topics) -> list[dict]:
    summ = lambda t: t.get("coverage_summary") or {}
    demand = lambda t: t.get("demand") or 0
    pool = [t for t in topics if t.get("status") == "kept" and summ(t).get("cmi") in ("no", "unknown", None)]
    thin = lambda t: demand(t) < config.TOPIC_MIN_DEMAND or len(t.get("phrases") or []) < 2
    tier_a = sorted([t for t in pool if t.get("coverage_level") == "low"], key=lambda t: (thin(t), -demand(t)))
    rest = [t for t in pool if t.get("coverage_level") != "low"]
    tier_b = sorted(rest, key=lambda t: (thin(t), -(len(summ(t).get("rivals_yes") or []) + len(summ(t).get("rivals_partial") or [])),
                                         -demand(t)))
    out = tier_a + tier_b
    if len(out) < config.TOPIC_WRITE_COUNT:
        partial = [t for t in topics if t.get("status") == "kept" and summ(t).get("cmi") == "partial"]
        out += sorted(partial, key=lambda t: (len(summ(t).get("rivals_yes") or []) + len(summ(t).get("rivals_partial") or []),
                                              thin(t), -demand(t)))
    return out


def default_pick(topics, n=None) -> list[str]:
    n = config.TOPIC_PICK_MAX if n is None else n
    return [t["id"] for t in _candidates(topics)][:n]

