"""Checks for topic-mode drafts: the general SOP checks of run_checks_v2 (no trend, segment, sub-segment or U.S. structure checks) plus topic checks."""
import re

import checks
import clients as clients_mod
import config
import market_names
import planning
import subheads
from checks import CheckResult
from prompts import CMI_LINK_PATTERN, SPONSOR_TOKEN
from topic_gap import keywords

TOPIC_WORDS_MIN, TOPIC_WORDS_MAX = 180, 320
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_OPENING_CAP = 0.20


def _figures(text: str) -> set[str]:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER_RE.finditer(text or "")}


def _cap(items: list[str], n: int) -> str:
    return "; ".join(items[:n]) + (f" (+{len(items) - n} more)" if len(items) > n else "")


def title_problems(title: str, market_name: str, basis: list[str], known_ids) -> tuple[list[str], list[str]]:
    """(hard, soft) title problems for a topic-mode post: the plan's title checks run on the market's name without
    'Market', and a title that carries the report's title (the name followed by 'Market') is a hard problem."""
    name = market_names.bare_name(market_name)
    hard, soft = planning.title_problems(title, name, basis, known_ids)
    if name != " ".join(str(market_name or "").split()) and any(
            re.search(rf"\b{re.escape(f)}\s+markets?\b", title or "", re.IGNORECASE)
            for f in market_names.market_name_forms(name)):
        hard.append("it carries the market report's title (the market's name followed by 'Market'); a blog title uses the name alone")
    return hard, soft


def run_topic_checks(title, title_basis, sections, faq, inp, report, sponsor, topics, report_text="") -> list[CheckResult]:
    faq = list(faq or [])
    sections = subheads.strip_subheads(sections)
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    token_sections = sections
    sponsor_text = getattr(sponsor, "text", "") or ""
    brand_terms: list[str] = []
    if client_list:
        sections = clients_mod.plain_sections(sections)
        sponsor_text = clients_mod.original_text(client_list)
    else:
        import pipeline
        brand_terms = pipeline._brand_terms(sponsor)
    paragraphs = [p for s in sections for p in s["paragraphs"]]
    full = "\n".join(paragraphs)
    report_name = getattr(report, "name", "") or ""
    report_url = getattr(report, "url", None)
    market_name = getattr(inp, "market_name", "") or report_name
    link_report = getattr(inp, "link_report", True)
    results: list[CheckResult] = []

    # ---- client paragraph or the retained sponsor paragraph
    if client_list:
        link_issues = clients_mod.link_problems(token_sections, client_list)
        results.append(CheckResult("Client backlinks: every link present once, with its own words, in the opening",
                                   not link_issues, "; ".join(link_issues)))
        naming_issues = clients_mod.naming_problems(token_sections, client_list)
        results.append(CheckResult("Client not named or promoted: the backlink is its only mention",
                                   not naming_issues, "; ".join(naming_issues)))
    else:
        token_count = full.count(SPONSOR_TOKEN)
        placed = sum(p.count(SPONSOR_TOKEN) for p in paragraphs)
        overlap_run = checks._longest_shared_run(full.replace(SPONSOR_TOKEN, ""), sponsor_text) if sponsor_text else 0
        leaked = placed != 1 and overlap_run >= 6
        results.append(CheckResult(
            "Retained backlink paragraph placed once, unaltered", token_count == 1,
            f"placed {token_count} time(s)" + (" — the model appears to have written out the retained paragraph's own words "
                                              "instead of the placeholder; check the intro manually" if leaked else "")))
        intro_paragraphs = sections[0]["paragraphs"] if sections else []
        in_intro_slot = token_count == 1 and any(SPONSOR_TOKEN in p for p in intro_paragraphs)
        results.append(CheckResult(
            "Retained paragraph sits in the intro, not mid-article", in_intro_slot,
            "" if in_intro_slot else "expected the placeholder exactly once in the unheaded intro section"))

    # ---- CMI report link and market name
    if getattr(inp, "link_report", True):
        cmi_links = re.findall(CMI_LINK_PATTERN, full)
        results.append(CheckResult("CMI report linked exactly once", len(cmi_links) == 1, f"found {len(cmi_links)}"))
        link_offset, link_is_first_mention, _ = checks.cmi_link_placement(sections, sponsor_text, market_name)
        results.append(CheckResult(
            f"CMI link sits within the first {checks.MAX_LINK_WORD_OFFSET} words",
            link_offset is not None and link_offset <= checks.MAX_LINK_WORD_OFFSET,
            "no CMI link found" if link_offset is None else f"the link starts at word {link_offset}"))
        if link_offset is not None:
            results.append(CheckResult(
                "The first mention of the market name is the CMI link", link_is_first_mention,
                "" if link_is_first_mention else f"{market_name!r} appears in plain text before the link"))
        if report_name:
            ok = any(link.strip() == report_name.strip() for link in cmi_links)
            results.append(CheckResult("CMI link anchor names the confirmed report", ok,
                                       "" if ok else f"expected {report_name!r}, found {cmi_links!r}"))
        name_at = checks.market_name_offset(sections, sponsor_text, market_name)
        results.append(CheckResult(
            f"The market name appears within the first {checks.MARKET_NAME_WORDS} words",
            name_at is not None and name_at <= checks.MARKET_NAME_WORDS,
            "" if name_at is not None and name_at <= checks.MARKET_NAME_WORDS else
            (f"{market_name!r} first appears at word {name_at}" if name_at is not None
             else f"{market_name!r} does not appear in any paragraph")))
    else:
        cited = [m.group(0) for s in sections for p in s["paragraphs"] for m in [checks._REPORT_CITED_RE.search(p)] if m]
        results.append(CheckResult(
            "No report is cited (an outside report was used, so no report is named or credited to CMI)",
            not cited, "; ".join(dict.fromkeys(c.lower() for c in cited))))

    domain_issues = checks.link_domain_problems(token_sections, report_url, link_report, client_list)
    results.append(CheckResult("Every link goes to its own page: the report link to the report, each client link to its client",
                               not domain_issues, "; ".join(domain_issues)))

    # ---- title
    title_hard, title_soft = title_problems(title, market_name, list(title_basis or []), set(inp.items.keys()))
    results.append(CheckResult("Title passes the plan's hard title checks", not title_hard, "; ".join(title_hard)))
    if title_soft:
        results.append(CheckResult("Title soft notes (soft)", True, "; ".join(title_soft)))

    # ---- content rules
    vague = checks.v2_vague_reference_problems(sections, faq)
    results.append(CheckResult(checks.V2_VAGUE_CHECK_NAME, not vague, _cap(vague, 6) if vague else ""))

    total = sum(checks._words(checks._sponsor_replacement(p, sponsor_text)) for s in sections for p in s["paragraphs"])
    opening = sum(checks._words(checks._sponsor_replacement(p, sponsor_text)) for s in sections
                  if not s.get("sop") for p in s["paragraphs"])
    share_ok = total <= 0 or opening / total <= _OPENING_CAP
    results.append(CheckResult("Opening is at most 20% of the body", share_ok,
                               "" if share_ok else f"the opening is {opening} words = {opening / total:.0%} of the body (cap 20%)"))

    trace = checks.v2_number_trace_problems(sections, faq, inp, sponsor_text)
    results.append(CheckResult("Every number traces to the fact sheet, evidence, guest points or sponsor",
                               not trace, _cap(trace, 5) if trace else ""))
    source = checks.v2_outside_source_problems(sections, inp, faq)
    results.append(CheckResult("No outside source is named", not source, _cap(source, 5) if source else ""))
    credit = checks.v2_outside_figure_credit_problems(sections, inp)
    results.append(CheckResult("Outside figures are never credited to CMI", not credit, "; ".join(credit)))
    placeholder = checks.v2_placeholder_figure_problems(sections, faq)
    results.append(CheckResult("No placeholder figures reached the draft", not placeholder, "; ".join(placeholder)))
    empty = checks.v2_empty_section_problems(sections)
    results.append(CheckResult("No empty sections or placeholders", not empty, "; ".join(empty)))

    opinions = checks.count_cmi_opinions(paragraphs)
    results.append(CheckResult(
        f"CMI analyst opinion: {checks.CMI_OPINIONS_MIN} to {checks.CMI_OPINIONS_MAX} labelled statements",
        checks.CMI_OPINIONS_MIN <= opinions <= checks.CMI_OPINIONS_MAX, f"found {opinions}"))

    if report_text:
        taxonomy = [n for seg in (getattr(inp, "segments", None) or []) for n in (seg.get("items") or [])]
        pct, examples = checks._verbatim_overlap(paragraphs, [("CMI report", report_text)], report_name=report_name,
                                                 ignore_terms=taxonomy)
        results.append(CheckResult(
            "Verbatim overlap with source material is below 5%", pct <= 5.0,
            f"{pct:.1f}% of draft words fall in a run of >= 10 words copied from a source"
            + (" — e.g. " + " | ".join(examples) if examples else "")))

    stale = checks._stale_event_mentions(sections)
    results.append(CheckResult("Dated events cited are from the last 12 months", not stale,
                               "stale: " + "; ".join(stale) if stale else ""))

    non_sponsor = "\n".join(p for p in paragraphs if p.replace(SPONSOR_TOKEN, " ").strip()).lower()
    leaks = [t for t in brand_terms if t and t.lower() in non_sponsor]
    results.append(CheckResult("Guest brand not mentioned outside the retained paragraph", not leaks, ", ".join(leaks)))

    body_words = checks._words(full.replace(SPONSOR_TOKEN, sponsor_text)) if sponsor_text else checks._words(full)
    from topic_gap import write as _write
    lo, hi = _write.body_total(inp, topics or [])
    results.append(CheckResult(f"Length is {lo:,}-{hi:,} words (soft)", lo <= body_words <= hi, f"{body_words} words"))

    # ---- topic checks
    topic_sections: dict[str, dict] = {}
    for s in sections:
        sop = s.get("sop") or []
        if len(sop) > 1 and sop[0] == "topic":
            topic_sections[str(sop[1])] = s
    topics = list(topics or [])
    missing = [t["id"] for t in topics if t["id"] not in topic_sections]
    results.append(CheckResult("Every picked topic has its own section", not missing,
                               "no section for: " + ", ".join(missing) if missing else ""))

    def text_of(tid: str) -> str:
        return "\n".join(topic_sections[tid]["paragraphs"])

    def heading_of(tid: str) -> str:
        return str(topic_sections[tid].get("heading") or "")

    off = []
    all_items = list(getattr(inp, "items", {}).values())
    for t in topics:
        if t["id"] in topic_sections:
            n = checks._words(text_of(t["id"]))
            lo_t, hi_t = _write.topic_range(_write._fact_weight(all_items, t["id"]))
            if not int(lo_t * 0.8) <= n <= int(hi_t * 1.15):
                off.append(f"{t['id']}: {n} words (target {lo_t}-{hi_t})")
    results.append(CheckResult("Topic sections fit their evidence length (soft)", not off, "; ".join(off)))

    items = list(getattr(inp, "items", {}).values())
    no_own = []
    for t in topics:
        tid = t["id"]
        if tid not in topic_sections:
            continue
        figs = _figures(text_of(tid))
        own = [i for i in items if i.get("topic") == tid]
        if not any(_figures(f"{i.get('text', '')} {i.get('detail') or ''}") & figs for i in own):
            no_own.append(tid)
    results.append(CheckResult("Topic sections use their own evidence (soft)", not no_own,
                               "no own evidence figure in: " + ", ".join(no_own) if no_own else ""))

    no_phrase = []
    for t in topics:
        sec = keywords.planned_secondary(inp, t)
        if t["id"] in topic_sections and sec and not (checks.keyword_used(text_of(t["id"]), sec)
                                                       or checks.keyword_used(heading_of(t["id"]), sec)):
            no_phrase.append(f"{t['id']}: {sec!r}")
    results.append(CheckResult("Secondary keyword (main searched phrase) in its topic section (soft)", not no_phrase, "; ".join(no_phrase)))

    longtails = [lt for lt in getattr(inp, "longtails", []) or [] if lt.get("keyword")]
    if longtails:
        missing = []
        for lt in longtails:
            tid, kw = lt.get("topic"), lt["keyword"]
            if tid in topic_sections and not (checks.longtail_spans(text_of(tid), kw) or checks.keyword_words_in_sentence(text_of(tid), kw)):
                missing.append(f"{tid}: {kw!r}")
        results.append(CheckResult("Long-tail keyword in its topic section (soft)", not missing, "; ".join(missing)))
        piles = checks.longtail_pile_notes(sections, [lt["keyword"] for lt in longtails], sponsor_text)
        results.append(CheckResult("No long-tail keyword pasted as a pile of nouns (soft)", not piles, _cap(piles, 3)))
    return results
