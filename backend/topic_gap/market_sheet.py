"""Builds the run's short market fact sheet (size, forecast, growth rate, a few drivers, key players) from rival report pages the topic step already fetched, with no new search unless none of them states a figure."""
import logging
import re
from datetime import date

import config
import facts
import external_reports

_AMOUNT = re.compile(r"(?:usd|us\$|\$|€|£)\s?\d[\d.,]*\s?(?:million|billion|trillion|mn|bn)\b|\d[\d.,]*\s?(?:million|billion|trillion)\s+(?:usd|us dollars|dollars)", re.I)
_RATE = re.compile(r"\bcagr\b|compound annual growth", re.I)


def figure_signal(text: str) -> int:
    """How many market-value amounts and growth-rate mentions a page carries (0 = it states no market figure)."""
    text = text or ""
    return len(_AMOUNT.findall(text)) + len(_RATE.findall(text))


def select_pages(rival_pages: list[dict], relations: dict[str, str], limit: int | None = None) -> list[dict]:
    """The rival pages worth reading for the sheet: about this very market (relation "same", never a sub-market page), not
    a CMI page, and stating figures; most figures first, at most `limit` (config.TOPIC_SHEET_PAGES)."""
    n = config.TOPIC_SHEET_PAGES if limit is None else limit
    kept = [p for p in rival_pages
            if relations.get(p["url"]) == "same" and not p.get("part")
            and not external_reports.is_cmi_url(p["url"]) and figure_signal(p["text"]) > 0]
    kept.sort(key=lambda p: figure_signal(p["text"]), reverse=True)
    return kept[:n]


def reduce_sheet(fs: dict, drivers: int | None = None, players: int | None = None) -> dict:
    """Cut a fact sheet IN PLACE down to what the post uses from a report: size, forecast, growth rate, the first `drivers`
    drivers (config.TOPIC_SHEET_DRIVERS) and the first `players` key players (config.TOPIC_SHEET_PLAYERS). Segments, regions,
    U.S. facts, opportunities and segment drivers are dropped, and so are their variance audit rows. Returns fs."""
    n = config.TOPIC_SHEET_DRIVERS if drivers is None else drivers
    m = config.TOPIC_SHEET_PLAYERS if players is None else players
    fs["segments"] = []
    fs["regions"] = {"leader": None, "fastest": None}
    for k in ("us", "opportunities", "segment_drivers"):
        fs[k] = []
    fs["drivers"] = [{**e, "id": f"fs.drivers.{i}"} for i, e in enumerate((fs.get("drivers") or [])[:n])]
    fs["players"] = list(fs.get("players") or [])[:m]
    fs["variance"] = [r for r in fs.get("variance") or [] if r.get("field") in facts.HEADLINE_KEYS]
    fs["gaps"] = facts.headline_gaps(fs)
    return fs


def build(market: str, rival_pages: list[dict], relations: dict[str, str], logger: logging.Logger,
          exclude_hosts=(), today: date | None = None) -> dict:
    """The short market fact sheet for a run with no CMI report. Reads the selected rival pages (external_reports.build_external_sheet:
    every figure verified against its page and moved 3-5%; size, forecast and growth rate from one page). When no page states
    a headline figure, one web search for the market's own figures fills them (facts.fill_headline_from_web, also moved 3-5%).
    The result is marked report_mode "external" (written plainly, no firm named, never credited to CMI), carries
    "market_name" and "warnings" (strings for the editor), and is cut down by reduce_sheet. Never raises for a page or LLM failure."""
    pages = select_pages(rival_pages, relations)
    logger.info(f"[market-sheet] {market}: {len(pages)} of {len(rival_pages)} rival page(s) about this market state figures: {[p['url'] for p in pages]}")
    if pages:
        # vouched: the topic step's page judge already found each selected page to be about this market.
        fs, sources, _ = external_reports.build_external_sheet(market, [(p["url"], p["text"]) for p in pages], logger, today, vouched=True)
    else:
        fs = facts._empty_fact_sheet()
        fs.update({"sources": [], "variance": []})
    warnings = []
    filled = []
    if len(facts.headline_gaps(fs)) == 3:
        try:
            filled = facts.fill_headline_from_web(fs, market, list(exclude_hosts), logger)
            warnings += filled
        except Exception:
            logger.warning(f"[market-sheet] {market}: web fill failed", exc_info=True)
    fs["report_mode"] = "external"
    fs["market_name"] = market
    reduce_sheet(fs)
    if len(fs["gaps"]) == 3:
        warnings.append("No competitor report page or web page states this market's size, forecast or growth rate. Enter them yourself if you have them; without them the post has no market paragraph.")
    elif fs.get("sources") and not filled:
        warnings.insert(0, "These figures come from competitor reports and were adjusted by 3-5%. They are written without naming any firm. Verify them before continuing.")
    fs["warnings"] = warnings
    logger.info(f"[market-sheet] {market}: gaps {fs['gaps'] or 'none'}, {len(fs['drivers'])} driver(s), {len(fs['players'])} player(s), sources {[s.get('url') for s in fs.get('sources') or []]}")
    return fs
