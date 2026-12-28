"""Evidence per picked topic: web searches driven by each topic's short search query and searched phrases, then one selection call per topic that keeps recent, sourced facts."""
from __future__ import annotations

import calendar
import difflib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import external_reports
import facts
import llm
import outside_sources
import pipeline
import planning
import search
import sentsplit
from topic_gap import keywords, mining, passages


def _stems(text: str) -> list[str]:
    return [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in re.findall(r"[a-z0-9]+", str(text or "").lower())]


def exact_term(core: str, own_market: str) -> str:
    """The client's own market when it names the core's product more exactly (it holds every core word plus more,
    e.g. a qualifier), else ''."""
    core = str(core or "").strip()
    exact = re.sub(r"\s+markets?\s*$", "", str(own_market or "").strip(), flags=re.I).lower().strip()
    core_words, exact_words = set(_stems(core)), set(_stems(exact))
    if not (core and core_words <= exact_words and len(exact_words) > len(core_words)):
        return ""
    return exact


_NEWS_GENERIC = frozenset({"trend", "trends", "market", "markets", "statistics", "stats", "data", "analysis", "growth", "demand",
                           "industry", "companies", "company", "best", "top", "types", "type", "vs", "versus", "news", "report",
                           "latest", "global", "future", "outlook", "overview", "guide"})


def news_query(topic: dict, name: str, core: str) -> str:
    """A short query for news search: the product name plus the topic's first distinctive word, or the name alone. News
    engines match every word, so the 5-6 word topic queries find no stories."""
    country = topic.get("country")
    if country:
        return f"{name} {country}"
    if topic.get("id") == "why":
        return name
    text = str(topic.get("search_query") or topic.get("topic") or "")
    known = set(_stems(name)) | set(_stems(core))
    stopwords = getattr(search, "_STOPWORDS", ())
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if len(tok) < 4 or tok in _NEWS_GENERIC or tok in stopwords or set(_stems(tok)) & known:
            continue
        return f"{name} {tok}"
    return name


def _core_re(core: str) -> str:
    return rf"\b{re.escape(core)}(?:es|s)?\b"


def _swap(text: str, core: str, new: str) -> str:
    if not core or not new:
        return text
    return re.sub(_core_re(core), lambda _: new, text, flags=re.I)


def topic_queries(topic: dict, core: str) -> list[dict]:
    tid = topic["id"]
    phrases = topic.get("phrases") or []
    q = " ".join(str(topic.get("search_query") or "").split())
    if not q or len(q.split()) > 12:
        q = " ".join(f"{core} {topic.get('topic') or ''}".replace(",", " ").split())
    purpose = topic.get("analyst_question") or topic.get("topic") or q
    out = [{"id": f"{tid}|q", "question": q, "section": "topic", "purpose": purpose}]
    if phrases:
        # The phrase as people searched it: topic words differ from the market's name, and gluing the
        # name on makes engines return unrelated pages. The LLM pick step gets the market block as context.
        phrase = " ".join(str(phrases[0]).split())
        out.append({"id": f"{tid}|p", "question": phrase, "section": "topic", "purpose": purpose})
    # a search aimed at figures: news queries alone return mostly descriptive stories
    out.append({"id": f"{tid}|s", "question": f"{q} statistics", "section": "topic", "purpose": purpose})
    return out


GROWTH_SYSTEM = "You choose which of a market report's growth reasons best explain the market's growth, for a market research blog. Respond with JSON only."

GROWTH_USER = """Market: {core}
Growth figures from the report: {figures}

The report's growth reasons, numbered:
{reasons}

RULES
1. Pick the 2 or 3 reasons that most directly explain the growth figures. Reasons that describe the same cause are one reason: merge them.
2. "reason": a short label of 3-8 plain words naming the cause.
3. "query": a web search query of 3-8 words that finds recent news showing this cause at work in this market: the market's subject plus the cause's key terms, typed as a person types into a search engine. No year, no quotes, no "OR".
4. "ids": the numbers of the reasons it covers.
5. Use only the reasons given. Add no cause of your own.

OUTPUT: {{"reasons": [{{"reason": "<label>", "query": "<search query>", "ids": [<numbers>]}}]}}"""

_FIGURE_LABELS = (("size", "Market size"), ("forecast", "Market forecast"), ("cagr", "Growth rate (CAGR)"))


def growth_topic(fact_sheet: dict, core: str, logger: logging.Logger) -> dict | None:
    reasons = [str(e["text"]).strip() for key in ("drivers", "opportunities") for e in (fact_sheet.get(key) or [])
               if isinstance(e, dict) and str(e.get("text") or "").strip()]
    parts = []
    for key, label in _FIGURE_LABELS:
        e = fact_sheet.get(key)
        if isinstance(e, dict) and e.get("value"):
            parts.append(f"{label}: {e['value']}" + (f" ({e['when']})" if e.get("when") else ""))
    figures = "; ".join(parts)
    if not figures or not reasons:
        logger.info("[topic-evidence] growth reasons: skipped (no growth figures or no report growth reasons)")
        return None
    try:
        res = llm.chat_json(GROWTH_SYSTEM, GROWTH_USER.format(
            core=core, figures=figures, reasons="\n".join(f"{n}. {r}" for n, r in enumerate(reasons, 1))),
            call_name="growth_reasons", logger=logger, temperature=0, max_tokens=800)
    except Exception as e:
        logger.warning(f"[topic-evidence] growth reasons: call failed ({e}); no growth evidence")
        return None
    labels, queries, seen = [], [], set()
    for r in ((res or {}).get("reasons") or []):
        if len(labels) >= 3:
            break
        if not isinstance(r, dict):
            continue
        reason = " ".join(str(r.get("reason") or "").split())
        if not reason:
            continue
        q = " ".join(str(r.get("query") or "").split())
        if not q or len(q.split()) > 10 or '"' in q:
            q = f"{core} {reason}"
        if q.lower() in seen:
            continue
        seen.add(q.lower())
        labels.append(reason)
        queries.append(q)
    if not labels:
        return None
    logger.info(f"[topic-evidence] growth reasons: {labels}; queries: {queries}")
    return {"id": "why", "topic": "Growth drivers", "reasons": labels, "queries": queries,
            "analyst_question": f"What recent developments in the {core} market show these growth reasons at work: "
                                + "; ".join(f"{n}. {l}" for n, l in enumerate(labels, 1)) + "?"}


GEO_SYSTEM = "You choose the countries that matter most to one market, for a market research blog. Respond with JSON only."

GEO_USER = """Market: {core}
{regions}
RULES
1. Pick the 3 or 4 countries where this market is most active today: the largest buyers or makers of its products or services. When the report's leading or fastest-growing region is given, at least one country comes from each.
2. "country": the country's common English name.
3. "query": a web search query of 3-8 words that finds recent news about this market's products or services in that country: their own words in English plus the country's English name written in full, typed as a person types into a search engine. Never the words market, industry, report or news. No year, no quotes, no "OR".
4. Name countries only, never a region, a continent or a group of countries.

OUTPUT: {{"countries": [{{"country": "<name>", "query": "<search query>"}}]}}"""


def geo_topic(fact_sheet: dict, core: str, logger: logging.Logger) -> dict | None:
    """The countries section's pseudo-topic: 3-4 major countries for this market, one news query each."""
    regs = (fact_sheet or {}).get("regions") or {}
    lines = []
    for which, label in (("leader", "Leading region in the report"), ("fastest", "Fastest-growing region in the report")):
        r = regs.get(which)
        if isinstance(r, dict) and r.get("name"):
            lines.append(f"{label}: {r['name']}")
    try:
        res = llm.chat_json(GEO_SYSTEM, GEO_USER.format(core=core, regions="\n".join(lines)),
                            call_name="geo_countries", logger=logger, temperature=0, max_tokens=800)
    except Exception as e:
        logger.warning(f"[topic-evidence] countries: call failed ({e}); no countries section")
        return None
    countries, queries, seen = [], [], set()
    for c in ((res or {}).get("countries") or []):
        if len(countries) >= 4:
            break
        if not isinstance(c, dict):
            continue
        name = " ".join(str(c.get("country") or "").split())
        if not name or name.lower() in seen:
            continue
        q = " ".join(str(c.get("query") or "").split())
        if not q or len(q.split()) > 10 or '"' in q:
            q = f"{core} {name}"
        elif name.lower() not in q.lower():
            q = f"{q} {name}"  # the model sometimes drops the country or writes it in another form
        seen.add(name.lower())
        countries.append(name)
        queries.append(q)
    if len(countries) < 2:
        logger.info("[topic-evidence] countries: fewer than 2 countries; no countries section")
        return None
    logger.info(f"[topic-evidence] countries: {countries}; queries: {queries}")
    listed = ", ".join(countries[:-1]) + " and " + countries[-1]
    parts = [{"id": f"geo{n}", "topic": c, "country": c, "queries": [q],
              "analyst_question": f"How is the {core} market changing in {c}: its demand, adoption, rules, prices, supply "
                                  "or the moves of its companies there?"}
             for n, (c, q) in enumerate(zip(countries, queries), 1)]
    return {"id": "geo", "topic": "Major countries", "countries": countries, "queries": queries, "parts": parts,
            "analyst_question": f"How does the {core} market behave differently in {listed}?"}


def _queries_for(topic: dict, core: str) -> list[dict]:
    if topic["id"] == "kp":
        purpose = topic.get("analyst_question") or topic.get("topic") or ""
        qs = [{"id": f"kp|{i}", "question": ph, "section": "topic", "purpose": purpose}
              for i, ph in enumerate(topic["phrases"])]
        qs.append({"id": "kp|q", "question": topic["analyst_question"], "section": "topic", "purpose": purpose})
        return qs
    if topic["id"] == "why" or topic.get("country"):
        purpose = topic.get("analyst_question") or topic.get("topic") or ""
        return [{"id": f"{topic['id']}|{i}", "question": q, "section": "topic", "purpose": purpose}
                for i, q in enumerate(topic["queries"])]
    return topic_queries(topic, core)


def _topics_with_growth(topics: list[dict], growth: dict | None = None, geo: dict | None = None) -> list[dict]:
    topics = list(topics)
    extras = [growth] if isinstance(growth, dict) else []
    if isinstance(geo, dict):
        extras += list(geo.get("parts") or [])
    for extra in extras:
        if isinstance(extra, dict) and not any(t["id"] == extra["id"] for t in topics):
            topics.append(extra)
    return topics


def collect(topics: list[dict], core: str, logger: logging.Logger,
            growth: dict | None = None, geo: dict | None = None, scope=None, market=None,
            exact: str = "", exclude: tuple = ()) -> dict[str, list]:
    """``exclude``: client names and hosts (lowercase). The post never names a client, so its pages and stories about
    it are never evidence."""
    all_topics = _topics_with_growth(topics, growth, geo)
    block = mining._market_block(market or core, scope)

    def gather(questions: list[dict], seen: set[str], kept: list) -> None:
        for q in questions:
            q["market_block"] = block
        pool = pipeline.run_question_evidence(questions, logger)
        lists = list(pool.values())
        skipped = about_client = 0
        for rank in range(max((len(x) for x in lists), default=0)):
            for hits in lists:
                if rank >= len(hits):
                    continue
                h = hits[rank]
                if h.url in seen:
                    continue
                seen.add(h.url)
                host = external_reports.host_of(h.url)
                if external_reports.is_market_report_page(h.url, h.title) or "coherentmarketinsights" in host:
                    skipped += 1
                    continue
                page_text = f"{h.title} {h.snippet}"
                if any(x and (x.lower() in str(host or "").lower()
                              or re.search(rf"\b{re.escape(x)}\b", page_text, re.I)) for x in exclude):
                    about_client += 1
                    continue
                kept.append(h)
        if skipped:
            logger.info(f"[topic-evidence] skipped {skipped} market report page(s)")
        if about_client:
            logger.info(f"[topic-evidence] skipped {about_client} page(s) about the client")

    def run(topic: dict) -> tuple[str, list]:
        base = _queries_for(topic, core)
        questions = [dict(q, question=_swap(q["question"], core, exact)) if exact else dict(q) for q in base]
        short = news_query(topic, exact or core, core)
        if short.lower() not in {q["question"].lower() for q in questions}:
            questions.append({"id": f"{topic['id']}|n", "question": short, "section": "topic",
                              "purpose": topic.get("analyst_question") or topic.get("topic") or ""})
        seen: set[str] = set()
        kept: list = []
        gather(questions, seen, kept)
        return topic["id"], kept[:12]

    with ThreadPoolExecutor(max_workers=3) as ex:
        return dict(ex.map(run, all_topics))


SELECT_SYSTEM = """You pick, from numbered passages of web pages, the facts that answer one analyst question about one market, for a market research blog, and you judge what each fact proves.

Rules:
- Return at most {max_facts} facts.
- "quote": the page's own words that state the fact, copied exactly from one numbered passage, one or two consecutive sentences.
- "text": one sentence that restates only what the quote says. Keep its figures, units, names, places, product names and scope exactly as the quote gives them. Never widen the scope: a part stays a part, a pilot stays a pilot, one product stays one product, a temporary measure stays temporary. Never attach a figure to a different subject than the quote attaches it to.
- "about": the product, service, organisation or group the fact is about, in a few words.
- "shows": at most 15 words on what this fact on its own directly shows about the analyst question. A note, never text to copy.
- "link": "direct" when the fact is about this market's own products, services, buyers, providers or rules and shows something about the analyst question; "context" when it is about a wider industry, another market, a general trend or a policy that does not name this market's products or services, or when it relates to the question only loosely.
- "event_date": when the event the fact describes happened, as the quote or the page states it, written "YYYY-MM-DD", "YYYY-MM" or "YYYY"; "" when the page does not say. The article's date in its header is never the event date.
- Keep the country, state or city a fact applies to whenever the page names it.
- Prefer facts that state a figure (an amount, a share, a count, a rate, a price, a volume or a survey result) over facts that only describe. When the passages hold figures that answer the analyst question, at least half of the facts you return carry one, each with the subject, place and period its quote gives it.
- Use only what the numbered passages say. Add nothing from memory.
- An article marked "headline and search summary only" gives only its headline and summary: take nothing from it that they do not state.
- Only facts whose event happened within the 12 months before the given date, or, when the page does not state the event date, from pages published within those 12 months.
- Skip facts about other markets (a listed part of this market is not another market), unsourced opinions, advertising claims and negative framing of the market. Skip a fact whose plain meaning works against the market; never turn its meaning around.
- Skip anything taken from market research firms' reports.
- "source_name": the publication or organisation the fact comes from. "passage": the id of the passage the quote comes from.
{reason_rule}{country_rule}
Then judge the facts together. "answers": "yes" when the direct facts together answer the analyst question, "partly" when they answer part of it, "no" when they do not answer it.

Return JSON only: {"facts": [{"passage": str, "quote": str, "text": str, "about": str, "shows": str, "link": "direct" or "context", "event_date": str, "source_name": str}], "answers": "yes" or "partly" or "no"}"""

REASON_RULE = '- "reason": the number of the growth reason, from the analyst question, that this fact shows at work in this market. Leave out a fact that shows none of them.\n'
COUNTRY_RULE = ("- Every fact is about {country} itself: leave out a fact about another country, the whole world or a region. "
                "A figure for the size, growth or share of a whole market in {country} is kept only when its source is a government body, a regulator or a trade or industry association; leave it out when it comes from a company or a market research firm. "
                "Fill in \"country\" with {country}.\n")

_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def _norm(s: str) -> str:
    s = str(s or "").lower().translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-"})
    return " ".join(s.split())


def _quote_ok(quote: str, hay: str) -> bool:
    """True when the quote is (nearly) word for word in the haystack text (the passage and its article title)."""
    q = _norm(quote)
    if not q:
        return False
    page = _norm(hay)
    if len(q) >= 20 and q in page:
        return True
    qt, pt = re.findall(r"\w+", q), re.findall(r"\w+", page)
    if not qt or not pt:
        return False
    m = difflib.SequenceMatcher(None, qt, pt, autojunk=False).find_longest_match(0, len(qt), 0, len(pt))
    return m.size / len(qt) >= 0.85


def _rival_context(quote: str, passage: str) -> str:
    """The quote plus the passage sentence just before it (where an attribution usually sits); the quote alone when not found."""
    q, nq = quote, _norm(quote)
    if not nq:
        return quote
    prev = ""
    for s in sentsplit.split(passage or ""):
        ns = _norm(s)
        if ns and (nq.startswith(ns) or ns.startswith(nq) or nq in ns):
            return f"{prev} {q}".strip()
        prev = s
    return q


def _numbers_ok(text: str, hay: str) -> bool:
    """Every figure in the text (years aside) must appear in the haystack, normally the quote."""
    hay_nc = hay.replace(",", "")
    for m in _NUM_RE.findall(text):
        num = m.replace(",", "").rstrip(".")
        if re.fullmatch(r"\d{4}", num) and 1900 <= int(num) <= 2100:
            continue
        if not num:
            continue
        if not re.search(rf"(?<![\d.]){re.escape(num)}(?!\d)", hay_nc) and not re.search(rf"(?<![\d.]){re.escape(m)}(?!\d)", hay):
            return False
    return True


def _parse_event(value) -> tuple[datetime | None, str]:
    """(last day of the period, precision) for "YYYY-MM-DD", "YYYY-MM" or "YYYY"; (None, "") otherwise."""
    v = str(value or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            return datetime.strptime(v, "%Y-%m-%d"), "day"
        if re.fullmatch(r"\d{4}-\d{2}", v):
            d = datetime.strptime(v, "%Y-%m")
            return d.replace(day=calendar.monthrange(d.year, d.month)[1]), "month"
        if re.fullmatch(r"\d{4}", v):
            return datetime(int(v), 12, 31), "year"
    except ValueError:
        pass
    return None, ""


_BASELINE_YEAR = re.compile(
    r"\b(since|from|between|than|compared|versus|vs\.?|baseline|base year|over)\b((?:\W+[A-Za-z]+){0,3}?)\W+(?:19|20)\d{2}\b",
    re.I)


def _without_baseline_years(text: str) -> str:
    """The text with years used as a comparison baseline ("since 2006", "compared with 2019") taken out, so they
    do not make a current statement look old."""
    return _BASELINE_YEAR.sub(lambda m: m.group(1) + m.group(2), text or "")


def _quote_states_date(quote: str, event: datetime) -> bool:
    """Does the quote itself carry the event's date: a month name next to the year, or the year in a numeric date?"""
    y = str(event.year)
    months = "|".join(m[:3] for m in _MONTHS)
    if re.search(rf"\b(?:{months})[a-z]*\.?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?{y}\b", quote, re.I):
        return True
    if re.search(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{months})[a-z]*\.?,?\s+{y}\b", quote, re.I):
        return True
    return bool(re.search(rf"\b{y}[-/.]\d{{1,2}}\b|\b\d{{1,2}}[-/.]\d{{1,2}}[-/.]{y}\b|\b\d{{1,2}}[-/.]{y}\b", quote))


def _event_is_page_date(event: datetime | None, precision: str, reported: datetime | None, quote: str) -> bool:
    """The model often copies the article's header date as the event date. True when the event date is the page's
    publish date (same day, or same month for month precision) and the quote does not itself state it."""
    if not event or not reported:
        return False
    if precision == "day":
        same = event.date() == reported.date()
    elif precision == "month":
        same = (event.year, event.month) == (reported.year, reported.month)
    else:
        return False
    return same and not _quote_states_date(quote, event)


def when_words(value: str) -> str:
    """"2025-10-24" -> "24 October 2025", "2025-10" -> "October 2025", "2025" -> "2025", else ""."""
    v = str(value or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            d = datetime.strptime(v, "%Y-%m-%d")
            return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"
        if re.fullmatch(r"\d{4}-\d{2}", v):
            d = datetime.strptime(v, "%Y-%m")
            return f"{_MONTHS[d.month - 1]} {d.year}"
    except ValueError:
        return ""
    return v if re.fullmatch(r"\d{4}", v) else ""


MIN_DIRECT = 2
MAX_CONTEXT = 2


def _select_topic(topic: dict, hits: list, psg: list, market: str, today: datetime, logger: logging.Logger,
                  scope: dict | None = None) -> list[dict]:
    tid = topic["id"]
    if not psg:
        logger.info(f"[topic-evidence] {tid}: no source passages; topic dropped")
        return []
    by_pid = {str(p["pid"]).strip().upper(): p for p in psg}
    groups: dict[int, list] = {}
    for p in psg:
        groups.setdefault(p["hit"], []).append(p)
    pages = []
    for hi, plist in groups.items():
        p0 = plist[0]
        d = p0.get("date")
        date = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else ""
        head = f"{p0['title']} | {p0['source']} | {date} | {p0['url']}"
        if not p0.get("full"):
            head += " | headline and search summary only"
        pages.append("\n".join([head] + [f"({p['pid']}) {p['text']}" for p in plist]))
    user = (f"Today's date: {today:%Y-%m-%d}\n{mining._market_block(market, scope)}\nTopic: {topic.get('topic', tid)}\n"
            f"Analyst question: {topic['analyst_question']}\n\nPassages:\n\n" + "\n\n".join(pages))
    country = topic.get("country")
    system = (SELECT_SYSTEM.replace("{max_facts}", "3" if country else "6")
              .replace("{country_rule}", COUNTRY_RULE.replace("{country}", country) if country else ""))
    if tid == "why":
        system = (system.replace("{reason_rule}", REASON_RULE)
                  .replace('"source_name": str}', '"source_name": str, "reason": int}'))
    else:
        system = system.replace("{reason_rule}", "")
    try:
        res = llm.chat_json(system, user, call_name="topic_evidence_select", logger=logger,
                            temperature=0, max_tokens=3000)
    except Exception as e:
        logger.warning(f"[topic-evidence] {tid}: selection call failed ({e}); no facts for this topic")
        return []
    res = res if isinstance(res, dict) else {}
    if str(res.get("answers") or "").strip().lower() == "no" and not topic.get("country"):
        logger.info(f"[topic-evidence] {tid}: the facts do not answer the question; topic dropped")
        return []
    now = today.replace(tzinfo=None)
    out, context, seen = [], [], set()
    drop = {"context": 0, "quote": 0, "numbers": 0, "sizing": 0, "rival": 0, "old": 0, "reason": 0, "country": 0, "other": 0}
    for f in res.get("facts") or []:
        if not isinstance(f, dict):
            drop["other"] += 1
            continue
        p = by_pid.get(str(f.get("passage") or "").strip().upper())
        text = str(f.get("text") or "").strip()
        if p is None or not text or text in seen:
            drop["other"] += 1
            continue
        h = hits[p["hit"]]
        role = "direct" if str(f.get("link")).strip().lower() == "direct" else "context"
        if role == "context" and (tid in ("why", "kp") or country):
            drop["context"] += 1
            continue
        quote = str(f.get("quote") or "").strip()
        if not _quote_ok(quote, f"{p['title']} {p['text']}"):
            drop["quote"] += 1
            continue
        # The old section chain enforced both bans in code (pipeline._drop_market_sizing_facts / attributes_to_outside);
        # the prompt rule alone let rival figures through.
        if pipeline._MARKET_SIZING_RE.search(quote) or pipeline._MARKET_SIZING_RE.search(text):
            drop["sizing"] += 1
            continue
        if (outside_sources.attributes_to_outside(_rival_context(quote, p["text"]))
                or external_reports.is_rival_host(external_reports.host_of(h.url))
                or outside_sources.mentions_rival_firm(quote) or outside_sources.mentions_rival_firm(text)):
            drop["rival"] += 1
            continue
        if not _numbers_ok(text, quote):
            drop["numbers"] += 1
            continue
        reason = None
        if tid == "why":
            r = f.get("reason")
            if isinstance(r, bool) or not isinstance(r, int) or not 1 <= r <= len(topic.get("reasons") or []):
                drop["reason"] += 1
                continue
            reason = r
        event, precision = _parse_event(f.get("event_date"))
        reported = h.date.replace(tzinfo=None) if h.date else None
        if _event_is_page_date(event, precision, reported, quote):
            event, precision = None, ""
        ref = event or reported
        if ref and (now - ref).days > 365:
            drop["old"] += 1
            continue
        # a recent page can still state an outdated fact in its own words (old month/quarter event, or a past year)
        if facts._has_stale_event(quote, now.date()) or facts._is_historical(_without_baseline_years(quote), now.date()):
            drop["old"] += 1
            continue
        raw_event = _norm(f.get("event_date")) if event else ""
        rep_month = reported.strftime("%Y-%m") if reported else ""
        date = event.strftime("%Y-%m") if event and precision in ("day", "month") else rep_month
        seen.add(text)
        (out if role == "direct" else context).append({"role": role, "text": text, "quote": quote, "shows": str(f.get("shows") or "").strip(),
                    "about": str(f.get("about") or "").strip(), "url": h.url, "event_date": raw_event,
                    "reported": rep_month, "date": date,
                    "source_name": str(f.get("source_name") or h.source or ""), "reason": reason,
                    "country": country,
                    "passage": p["text"], "title": p["title"]})
    used = 0
    if len(out) < MIN_DIRECT:
        used = len(context[:MAX_CONTEXT])
        out.extend(context[:MAX_CONTEXT])
        drop["context"] += len(context) - used
    else:
        drop["context"] += len(context)
    if not any(f["role"] == "direct" for f in out):
        logger.info(f"[topic-evidence] {tid}: no direct fact; topic dropped")
        return []
    logger.info(f"[topic-evidence] {tid}: kept {len(out)}, context_used={used}, dropped: "
                + ", ".join(f"{k}={v}" for k, v in drop.items()))
    return out


def select(topics: list[dict], hits_by_topic: dict[str, list], market: str, logger: logging.Logger,
           today: datetime | None = None, scope: dict | None = None, anchors: list[str] | None = None) -> list[dict]:
    today = today or datetime.now()
    work = [t for t in topics if hits_by_topic.get(t["id"])]
    ranked = passages.rank(work, hits_by_topic, market, logger, anchors=anchors)
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda t: _select_topic(t, hits_by_topic[t["id"]], ranked.get(t["id"]) or [], market, today, logger, scope),
                              work))
    geo_with = [t["country"] for t, r in zip(work, results) if t.get("country") and r]
    if 0 < len(geo_with) < 2:
        logger.info(f"[topic-evidence] countries: facts for {geo_with} only; no countries section")
        results = [[] if t.get("country") else r for t, r in zip(work, results)]
    elif geo_with:
        logger.info(f"[topic-evidence] countries with facts: {geo_with}")
    items, n, seen_texts = [], 0, set()
    for t, facts_ in zip(work, results):
        tid = "geo" if t.get("country") else t["id"]
        for f in facts_:
            norm = " ".join(str(f["text"]).lower().split())
            if norm in seen_texts:
                continue
            seen_texts.add(norm)
            n += 1
            month = str(f.get("reported") or "")[:7]
            month = month if re.fullmatch(r"\d{4}-\d{2}", month) else ""
            name = (f.get("source_name") or "").strip() or "web"
            items.append({"id": f"E{n}", "kind": "evidence", "tags": [], "text": f["text"], "detail": "",
                          "source": f"{name}, {month}" if month else name, "origin": "topic", "historical": False,
                          "sections": {tid}, "subsegment": None, "topic": tid, "url": f["url"],
                          "date": f["date"], "quote": f["quote"], "shows": f["shows"], "about": f["about"],
                          "event_date": f["event_date"], "reported": f["reported"], "reason": f["reason"], "country": f.get("country"),
                          "role": f.get("role") or "direct", "passage": f.get("passage", ""), "title": f.get("title", "")})
    return items


def build_inputs(market_name: str, fact_sheet: dict, items: list[dict], clients=(), topics=()) -> planning.PlanInputs:
    kw = keywords.plan(topics, items, market_name)
    allitems: dict[str, dict] = {}
    for f in facts.flatten_fact_sheet(fact_sheet):
        if f.get("kind") == "players":
            continue  # topic posts take only market figures and drivers, never a company list
        allitems[f["id"]] = {**f, "tags": [], "detail": "", "sections": {"report_context"}}
    for e in items:
        allitems[e["id"]] = e
    return planning.PlanInputs(
        market_name=market_name, intro_angle="", points=[], questions=[], items=allitems,
        segments=[], terms=[],
        longtails=[{"id": f"L{n}", "keyword": k["longtail"], "topic": k["topic"], "intent": "topic", "fact": "", "why": ""}
                   for n, k in enumerate((k for k in kw if k["longtail"]), 1)],
        secondary_pool=[(k["secondary"], k["topic"]) for k in kw if k["secondary"]],
        subsegments=[],
        clients=list(clients),
        link_report=fact_sheet.get("report_mode", "cmi") != "external",
        report_mode=fact_sheet.get("report_mode", "cmi"),
    )
