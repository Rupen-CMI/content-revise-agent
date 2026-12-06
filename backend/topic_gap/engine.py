"""Topic-gap engine: mined topics -> coverage by CMI and rival report pages -> gap topics and recommendations."""
import config
from topic_gap import coverage, mining, rivals

_LEVEL = {"low": 0, "medium": 1, "high": 2}


def run_topics(market, context, cmi_report, logger, refresh=False, rival_mode=None) -> dict:
    mined = mining.mine(market, context, logger, refresh)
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
    }


def _candidates(topics) -> list[dict]:
    def demand(t):
        return t.get("demand") or 0

    def cmi(t):
        return (t.get("coverage_summary") or {}).get("cmi")

    def level(t):
        return _LEVEL.get(t.get("coverage_level"), 3)

    ordered = sorted([t for t in topics if t.get("recommended")], key=lambda t: -demand(t))
    by_level = lambda t: (level(t), -demand(t))
    by_demand = lambda t: -demand(t)
    none, part = ("no", "unknown"), ("partial",)
    for status, verdicts, key in (("kept", none, by_level), ("dropped_rivals", none, by_demand),
                                  ("kept", part, by_level), ("dropped_rivals", part, by_demand)):
        group = [t for t in topics if t.get("status") == status and cmi(t) in verdicts]
        ordered += sorted(group, key=key)
    out, seen = [], set()
    for t in ordered:
        if t["id"] not in seen:
            seen.add(t["id"])
            out.append(t)
    return out


def default_pick(topics, n=None) -> list[str]:
    n = config.TOPIC_PICK_MAX if n is None else n
    return [t["id"] for t in _candidates(topics)][:n]

