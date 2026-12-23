"""Market-first chain, stage 5: WRITE.

One LLM call turns the validated plan into the whole post: the opening (a guest-article example, the retained sponsor
paragraph and the CMI report link), a short transition, and the seven market sections. The writer is handed each
section's exact heading, its one-line point, its word budget, its few facts (already expanded to text with their source),
its keyword assignments and, at most, one guest example. It may state nothing the plan did not assign.

This module only builds the prompt and assembles the result in the section shape the rest of the app already reads
({"heading", "sop", "paragraphs"}): the opening is untagged, the transition is tagged "transition", every market section
carries its SOP tag. Deterministic checks (block shares, keyword caps, figures traced to facts) live in checks.py and only
log problems, never retry.

Imports pipeline/planning for shared helpers; pipeline never imports this module (main.py does the wiring).
"""
import logging
import re
from datetime import date

import config
import content_rules
import facts
import llm
import clients
import outside_sources
import sentsplit
import subheads
import planning
import prompts
from checks import _words as _check_words
from docx_io import Paragraph
from pipeline import (
    _clean_sections, _evidence_used_ids, _force_sponsor_placeholder, _origin_ok, _link_placement_problems, _market_core, _plain,
    _report_text, _sponsor_location_problem, _sponsor_problems, _sponsor_rule, _starts_sentence,
    sponsor_mode,
)
from pipeline_log import section
import reports

LINK_WORDS = 100        # the SOP wants the report link inside the first 100 words (200 is the hard limit the check uses)
_DETAIL_CHARS = 300
_SHAPES = {
    "report_context": 'One or two paragraphs. State every listed headline figure with its COPY POLICY wording: the market size with its year, the forecast value with its year, the growth rate with its period, then the leading and fastest-growing regions where listed. Say where the market is heading only as far as the listed facts show.',
    "trends": 'A list "paragraphs" of exactly 7 plain-text entries, in this order. Entry 1: a lead-in paragraph of 25 to 40 words that names the market by its full name and states the three trends in one sentence. Then, for each of three distinct trends, two entries: (a) a sub-heading entry, the string "### " followed by the trend\'s heading (6 to 12 words stating what the trend changes in this market; never a bare label, never a question); (b) ONE paragraph of 90 to 115 words in this order. Driver: the broader factor acting on the market, in one or two sentences (the trend\'s report driver or opportunity where listed). Evidence: the trend\'s statistic or real-world instance specific to this market. A statistic keeps its figure, what it measures and its year, and is credited to a source only when its fact is marked "source to name". An instance says who acted, what they did and when, and names no outlet. Impact: how the driver changes demand, adoption, production or consumption in this market, reasoned from the facts above with no new fact. Each trend rests on a different driver; no two share an underlying factor. A trend with no listed statistic or instance keeps its driver and impact from its report facts and adds no figure, example or source. The section ends with the third trend\'s paragraph: no closing or summary paragraph, no bullets anywhere.',
    "segmentation": 'One paragraph string. Start with a lead-in sentence that uses the word "segmentation" or "segments", names the market in that same sentence as the thing the segmentation divides, and states with the report as its actor how many segment types the report uses, in your own words. Then add one line starting with "\\n- " for EVERY listed segment type, none left out. Each line gives one segment type and ALL of its categories, every category named, with your own connective words, never the report\'s own list wording. The section only names segment types and their categories: no line says which category leads, how large or fast-growing it is, or why, and no figure, share, company or statistic appears. The lead-in does not say what the segmentation lets anyone see or do. Write nothing else (the sub-segment analysis that follows carries the leaders, shares and reasons).',
    "subsegment": 'Two entries in "paragraphs", each an object {{"segment": "<split>", "sub_segment": "<category>", "heading": "<heading>", "paragraph": "<text>"}}, for the two sub-segments named below, dominant one first. "heading": 5 to 10 words naming the sub-segment and what drives it in this market (never a bare label, never a question). "paragraph": 90 to 115 words. Open by identifying the sub-segment and, where a listed CMI report fact gives it, its market share with its year (a share marked REQUIRED is always stated; a share comes only from a CMI report fact) and that it leads its split. Then explain the factors behind its dominance or growth (the buyer, the use, the shift in demand), backed by the listed statistic or real-world instance for this sub-segment with its year; name a source only when its fact is marked "source to name". Add no generic explanation that would fit any market, no statement repeated from another section, and no figure, company detail or source that no listed fact states. Name the market\'s full name at least once in the section, and tie every paragraph back to the market.',
    "country_us": 'Prose in one or two short paragraphs, or a lead-in sentence followed by "\\n- " lines when each line rests on its own listed fact. Cover the United States and only the United States: its demand, adoption, drivers and developments from the listed facts, in 100 to 200 words in all. Name no other region or country, not even for comparison. If a listed fact mentions another country, a foreign exchange or a non-U.S. company\'s deal abroad, state only its U.S. part; if it has no U.S. part, leave it out; never name a country other than the United States. Fewer than 100 words is a miss: add your own analytical sentences on what the facts mean for providers and buyers in the U.S.',
    "us_from_report": 'Prose in one or two short paragraphs, 100 to 200 words in all, about the United States and only the United States. The listed facts are the report\'s own statements, drivers and opportunities, so the section opens with the report\'s U.S. statements where listed, then turns each driver, opportunity or leading segment into what it means for U.S. demand, adoption, buyers and providers, as inference. Restate every fact under the COPY POLICY. A figure appears only where a listed fact states it, and no U.S. figure is ever added. A headline figure listed here is the whole market\'s: state it as the market\'s, never as the United States\'. Name no other region or country, not even for comparison, and never say U.S. data is missing. If a listed fact mentions another country, a foreign exchange or a non-U.S. company\'s deal abroad, state only its U.S. part; if it has no U.S. part, leave it out; never name a country other than the United States. Where no fact is listed, write a qualitative U.S. analysis from the market itself (who buys, what drives adoption, how providers compete) with no figure.',
    "na_analysis": 'Prose in one or two short paragraphs, 100 to 200 words in all, about North America: the United States and Canada. Little U.S.-only data exists, so open with the listed North America facts (share, position, developments), then say what they mean for demand, adoption, buyers and providers in the United States and Canada. Restate every fact under the COPY POLICY. A figure appears only where a listed fact states it, and a North America figure is stated as North America\'s, never as the United States\' alone. Name no region outside North America and never say U.S. data is missing. If a listed fact mentions a country outside North America, a foreign exchange or a non-North American company\'s deal abroad, state only its North American part; if it has none, leave it out; never name a country outside North America.',
    "key_players": 'Two entries in "paragraphs", both prose, no bullets. First: a short passage that names all of the report\'s companies together in its opening sentence and says how crowded or concentrated the field is. Second: for each company with a listed fact, one or two complete sentences naming it, saying what it did and what that changes for buyers and the market. A company with no listed fact appears only in the first entry and gets no detail. Every company appears inside a complete sentence that names it; no label fragments, no bullets.',
    "key_players_names_only": 'Two entries in "paragraphs", both prose, no bullets. First: a short passage on how crowded or concentrated the field is, naming the companies the facts name together in its opening sentence, using only what the listed facts say. Second: no company has a listed fact here, so name the companies together in one or two complete sentences and give no company a detail.',
    "conclusion": 'One paragraph that pulls the post together using only points already made. It contains no digits: refer back to earlier numbers in general words, never restating them, and put no pace label on them. Use the market\'s full name once, inside a sentence about the market itself. Restate no fact, region, segment or company from earlier sections, even in other words; look ahead. The last sentence is the CMI analyst\'s view.',
}

# SOPs whose SHAPE text asks for one lead-in sentence followed by "\n- " bullet lines: the bullet lines
# are reserved for the section's listed facts, so a REQUIRED secondary keyword can only be covered
# inside the lead-in sentence (see the extra instruction _keyword_lines appends for these sections).
_LIST_SHAPED = frozenset({"segmentation"})
# The sections whose statistics and instances name their source (the content team's trends and sub-segment spec, 2026-11-19);
# every other section keeps CMI as the only source it names.
NAMED_SOURCE_SECTIONS = frozenset({"trends", "subsegment", "topic"})  # topic sections replace trends/sub-segments in the topic chain
_NAMED_SOURCE_SECTIONS = NAMED_SOURCE_SECTIONS


# ------------------------------------------------------------------------------------------------- prompt

def _trim_detail(detail: str) -> str:
    """The detail cut at the last sentence end (else the last whole word) within _DETAIL_CHARS, so the writer is never handed
    a half-word to repeat as if it were a name."""
    detail = " ".join(str(detail).split())
    if len(detail) <= _DETAIL_CHARS:
        return detail
    cut = detail[:_DETAIL_CHARS]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return cut[:end + 1] if end > _DETAIL_CHARS // 2 else cut[:cut.rfind(" ")].rstrip(",;: ")


REQUIRED_KINDS = frozenset({"size", "forecast", "cagr", "segment_item"})     # the figures every post must state; a segment_item only when its category is one the article analyses (checks.v2_report_figure_problems)


# With an outside report standing in for CMI's, no report is cited anywhere in the post, so a shape never casts "the report" as the
# actor or the owner of a list.
_UNLINKED_SHAPE_WORDS = (
    ("states with the report as its actor how many segment types the report uses", "states how many segment types the market is divided by"),
    ("never the report's own list wording", "never the source's own list wording"),
    ("all of the report's companies", "all of the market's companies"),
    ("are the report's own statements, drivers and opportunities, so the section opens with the report's U.S. statements",
     "are the market's own statements, drivers and opportunities, so the section opens with its U.S. statements"),
)


def _shape_text(key: str, linked: bool) -> str:
    text = _SHAPES[key]
    if not linked:
        for old, new in _UNLINKED_SHAPE_WORDS:
            text = text.replace(old, new)
    return text


def _fact_text(item: dict, name_source: bool = False, required: bool | None = None, must_state: bool = False) -> str:
    """One fact line for the prompt. CMI is the only source the post names, except in the trends and sub-segment sections
    (`name_source`, the content team's rule of 2026-11-20): there a supporting figure published by a public regulatory or
    official-statistics body (its ORIGIN as SELECT read it from the page) is credited to that body; nothing else is. Elsewhere a
    news item carries only its month (the writer needs the date; its actor stays in the wording) and every other non-CMI fact is
    stated plainly. `required` decides a segment share: only a share of a category the article analyses is required (the rule
    checks.v2_report_figure_problems enforces); any other kind in REQUIRED_KINDS is always required."""
    note = " [historical: state its year, never as current]" if item.get("historical") else ""
    must = item["kind"] in REQUIRED_KINDS and (item["kind"] != "segment_item" or bool(required))
    if must:
        note += " [REQUIRED: state this figure in the section]"
    if item["kind"] == "evidence":
        month = planning._event_month(item)
        when = 'news from ' + month if month else 'undated news'
        named = _source_to_name(item) if name_source else ""
        credit = f"source to name: {named}" if named else "no publication is named"
        if must_state:      # the one news item a trend or a sub-segment stands on is stated, never left to the writer's taste
            note += " [REQUIRED: state this development or figure in its trend / sub-segment, without naming its source]"
        line = f"- [{item['id']}] {item['text']} ({when}; {credit}){note}"
        if item.get("detail"):
            line += f"\n    detail: {_trim_detail(item['detail'])}"
        return line
    if item["source"] != "CMI report":
        return f"- [{item['id']}] {item['text']} (stated plainly as the market's own fact: no source is named, and never CMI){note}"
    return f"- [{item['id']}] {item['text']} (CMI report){note}"


def _source_to_name(item: dict) -> str:
    """Who a trends or sub-segment fact is credited to (the content team's rule of 2026-11-20): only a supporting figure (the fact
    carries a number) whose ORIGIN, the body that published it, is a public regulatory or official-statistics body. An instance, a
    figure from anyone else and the outlet that reported it name no source ('' then); an instance still names its actor."""
    name = " ".join(str(item.get("origin") or "").split())
    # a figure is a number other than a year: "approved remote testing in March 2026" is an instance
    figure = re.sub(r"\b(?:19|20)\d\d\b", "", str(item.get("text") or ""))
    if not name or not re.search(r"\d", figure):
        return ""
    return name if _origin_ok(name) and outside_sources.regulatory_body(name) else ""


def restore_caps(phrase: str, corpus: str) -> str:
    """A keyword as the search engine stores it is lower case ("ai assisted clone selection"); the model pastes it as given. A lower-case
    word is changed only to an all-caps acronym the corpus (the section's facts, the market's name) writes ("AI", "CHO", also inside
    "AI-assisted") or to a mixed-case form with a capital after its first letter ("iCellOmics", "mAb", "McKinsey"). A form that is
    merely Capitalised ("Line", "Amgen") is never applied, so ordinary words stay lower case. Checks compare keywords case-insensitively, so credit is
    unaffected."""
    def fix(m: re.Match) -> str:
        w = m.group(0)
        if not w.islower():
            return w
        # a capital at a sentence's start is grammar, not a proper noun: only a capital inside a sentence counts
        forms = [m2.group(2) for m2 in re.finditer(r"(^|[.!?:]\s+|-\s+)?(?<![A-Za-z0-9])(" + re.escape(w) + r")(?![A-Za-z0-9])", corpus, re.IGNORECASE)
                 if not (m2.group(1) is not None or m2.start(2) == 0) or m2.group(2).isupper() or m2.group(2).islower()]
        caps = next((x for x in forms if len(x) >= 2 and x.isupper()), None)
        if caps:
            return caps
        # a mixed-case brand or term ("iCellOmics", "mAb", "McKinsey"): a capital after the first letter; a merely Capitalised form never applies
        return next((x for x in forms if not x.isupper() and any(c.isupper() for c in x[1:])), w)
    out = re.sub(r"[A-Za-z0-9]+", fix, phrase)
    if re.search(r"\bus\b", out) and "U.S." in corpus:
        out = re.sub(r"\bus\b", "U.S.", out)
    return out


def _keyword_corpus(s: dict, inp: planning.PlanInputs, extra: str = "") -> str:
    ids = list(s.get("facts") or []) + [f for g in (s.get("trend_groups") or []) for f in g.get("facts", [])]
    return " ".join([inp.market_name or "", extra] + [str(inp.items[f]["text"]) for f in ids if f in inp.items])


def _keyword_lines(s: dict, inp: planning.PlanInputs) -> str:
    """The keywords assigned to one section, as assignments only. How a keyword is used (one sentence, any order and form, no synonym,
    its slot in the sentence, one section only) is stated once in the KEYWORDS rules of the prompt; it used to be repeated in full under
    every section, which is most of why the prompt carried 55 keyword instructions. Capitals are restored (restore_caps)."""
    lines = []
    corpus = _keyword_corpus(s, inp)
    if s["secondary"]:
        lines.append(f'  - REQUIRED secondary keyword: "{restore_caps(s["secondary"], corpus)}".')
        if s["sop"] in _LIST_SHAPED:
            lines.append("  - This section is list-shaped: put the keyword's words in the LEAD-IN sentence with the market's own name; "
                         "its bullet lines are reserved for the listed facts alone.")
    if s["longtail"]:
        lt = next(x for x in inp.longtails if x["id"] == s["longtail"])
        corpus = _keyword_corpus(s, inp, str(inp.items[lt["fact"]]["text"]) if lt["fact"] in inp.items else "")
        lines.append(f'  - REQUIRED long-tail search: "{restore_caps(lt["keyword"], corpus)}" (rests on {lt["fact"]}).')
    if s["terms"]:
        lines.append("  - Related terms (optional): " + ", ".join(restore_caps(t, corpus) for t in s["terms"]) + ".")
    return "\n".join(lines) or "  - No keyword is assigned to this section beyond the primary keyword."


def _analysed_segment_items(inp: planning.PlanInputs, s: dict) -> set[str]:
    """The ids of the segment shares the article analyses: the picks' categories' stated figures. Only these are REQUIRED in
    the sub-segment section, so a split the article does not analyse never carries a required figure (checks agrees)."""
    picks = s.get("sub_segments") or []
    want = {(facts._norm(str(v.get("split") or "")), facts._norm(str(v.get("name") or ""))) for v in picks}
    return {f"{g['id']}.i{k}" for g in inp.segments for k, name in enumerate(g["items"])
            if (facts._norm(g["type"]), facts._norm(name)) in want}


def _section_block(i: int, s: dict, inp: planning.PlanInputs, points: dict[str, str]) -> str:
    msq = next((q for q in inp.questions if q["id"] == s["msq"]), None)
    rows = [f'### {i}. {s["sop"]}  |  heading: "{s["heading"]}"  |  about {s["words"]} words']
    rows.append(f'Purpose (a note on what the reader learns here; never copy its words):{s["point"] or "(the section\'s ordinary job)"}')
    if msq:
        rows.append("The heading is a question people search. Answer it directly in the first one or two sentences (about 40 to 60 words), then continue.")
    if s["length"] == "short" and s["sop"] != "trends":
        rows.append("This section has few facts: state them, then add the analysis they support (what they mean for buyers and providers) "
                    "without adding a fact. It may land under the budget.")
    elif s["length"] == "na_analysis":
        rows.append("This section is a North America analysis (the United States and Canada) from the North America facts below and what "
                    "they mean for buyers and providers there. Add no figure that no listed fact states; name no region outside North America.")
    elif s["length"] == "us_from_report":
        rows.append("This section is written from the market's own facts below (U.S. statements first, then drivers, opportunities and leading "
                    "segments), each framed as what it means for U.S. demand, adoption, buyers and providers. Add no U.S. figure that no "
                    "listed fact states; name no other region or country. With no fact listed, reason qualitatively and add no figure.")
    named = s["sop"] in _NAMED_SOURCE_SECTIONS
    required_ids = _analysed_segment_items(inp, s) if s["sop"] == "subsegment" else set()
    stated: set[str] = set()      # the first news item of each sub-segment is stated, like each trend's first (see the trends rows below)
    if s["sop"] == "subsegment":
        picks = s.get("sub_segments") or []
        for v in picks:
            first = next((f for f in s["facts"] if inp.items[f]["kind"] == "evidence" and planning._about_subsegment(inp.items[f], v, picks)), None)
            if first:
                stated.add(first)
    facts_rows = [_fact_text(inp.items[f], named, f in required_ids, must_state=f in stated) for f in s["facts"]]
    if s["length"] in ("us_from_report", "na_analysis"):     # a headline figure here is the market's own, so the section is never obliged to state it
        facts_rows = [r.replace(" [REQUIRED: state this figure in the section]", "") for r in facts_rows]
    if s["sop"] == "trends" and s.get("trend_groups"):
        parts = []
        for n, g in enumerate(s["trend_groups"], 1):
            name = g["trend"] or "(the planner gave this trend no name: name it from its facts)"
            first_news = next((f for f in g["facts"] if inp.items[f]["kind"] == "evidence"), None)
            body = "\n".join(_fact_text(inp.items[f], True, must_state=(f == first_news)) for f in g["facts"]) or "- (no listed fact: state the driver in general terms and its impact on this market; add no figure, example or source)"
            # A trend whose facts are all the report's own (no news item survived SELECT for it) is
            # told so on its own trend line: built from the report driver, not padded with a generic
            # definition of the technology.
            head = f"Trend {n}: {name}"
            if g["facts"] and not any(inp.items[f]["kind"] == "evidence" for f in g["facts"]):
                head += (" — This trend has no statistic or instance: open with the report driver, then give its impact on this market "
                         "(who buys, uses or makes what differently, and why). Add no figure, example or source; no textbook definitions.")
            parts.append(f"{head}\n{body}")
        rows.append("Facts to use, by trend (each trend is written only from its own facts, and its sub-heading states that trend):\n" + "\n".join(parts))
    elif s["sop"] == "subsegment" and s.get("sub_segments"):
        picks = s["sub_segments"]
        groups: list[list[str]] = [[] for _ in picks]
        shared: list[str] = []
        analysed = [_analysed_segment_items(inp, {"sub_segments": [v]}) for v in picks]
        for f in s["facts"]:
            it = inp.items[f]
            k = next((n for n, v in enumerate(picks)
                      if (it["kind"] == "evidence" and planning._about_subsegment(it, v, picks))
                      or f in analysed[n]
                      or planning.ev_sections.match_subsegment(it.get("text", ""), picks) == v["name"]), None)
            (shared if k is None else groups[k]).append(f)

        def rows_of(ids: list[str]) -> str:
            return "\n".join(_fact_text(inp.items[f], named, f in required_ids, must_state=f in stated) for f in ids) or "- (no listed fact)"
        parts = [f'Sub-segment {n}: {v["name"]} (split "{v["split"]}")\n{rows_of(groups[n - 1])}' for n, v in enumerate(picks, 1)]
        if shared:
            parts.append("The split as a whole (use each at most once, in one paragraph):\n" + rows_of(shared))
        rows.append("Facts to use, by sub-segment (each sub-segment paragraph uses only its own facts; no fact appears in both paragraphs):\n"
                    + "\n".join(parts))
    else:
        rows.append("Facts to use:\n" + ("\n".join(facts_rows) if facts_rows else "- (none)"))
    if s["sop"] == "subsegment" and s.get("sub_segments"):
        rows.append("Sub-segments to cover: " + "; ".join(f'{x["name"]} (from the split "{x["split"]}")' for x in s["sub_segments"]) + ".")
    if s["sop"] == "trends":
        rows.append("Keep all three trends, one paragraph each (driver, evidence, impact), however few facts are listed; a trend with few facts "
                    "stays shorter. Each trend uses only its own facts, none twice.")
    if s["sop"] == "key_players" and any(it["kind"] == "evidence" and "key_players" in it["sections"] and f not in s["facts"]
                                         for f, it in inp.items.items()):
        rows.append("A company whose development another section tells (a trend or a sub-segment) is named here with the others, by name only; "
                    "never restate the development.")
    rows.append("Keywords:\n" + _keyword_lines(s, inp))
    if s["snippet"]:
        rows.append(f'Guest example (optional, at most one sentence, only if it makes the point clearer): "{points[s["snippet"]]}"')
    names_only = s["sop"] == "key_players" and not any(inp.items[f]["kind"] == "evidence" for f in s["facts"])
    shape = s["length"] if s["length"] in ("us_from_report", "na_analysis") else "key_players_names_only" if names_only else s["sop"]
    rows.append("SHAPE: " + _shape_text(shape, getattr(inp, "link_report", True)))
    return "\n".join(rows)


def build_write_prompt(plan: dict, inp: planning.PlanInputs, sponsor: Paragraph, report: reports.Report, today: str | None = None) -> str:
    points = {p["id"]: p["text"] for p in inp.points}
    blocks = [_section_block(i, s, inp, points) for i, s in enumerate(plan["sections"], 1)]
    mode = sponsor_mode(sponsor.text)
    linked = getattr(inp, "link_report", True)
    total = plan["budgets"]["target"]
    # The transition band is 5-10% of the body (checks.block_share_problems). A transition that slides
    # under the band floor brings the whole draft down with it, so the prompt carries a floor in words:
    # about three quarters of the planned transition budget, and never below 65.
    transition_words = int(plan["transition"]["words"])
    transition_floor = max(65, int(transition_words * 0.75))
    lead = "the lead-in paragraph with the report link" if linked else "the lead-in paragraph that names the market"
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    if client_list:
        opening_shape = (
            "a lead-in paragraph that sets the scene with the subject; "
            "then one paragraph, of the opening's own explanation, that carries every client link (see THE CLIENT LINKS); then, only "
            "if the budget has room, one short closing paragraph that leads towards the market."
        )
        intro_shape = f'["<{lead}>", "<the paragraph that carries the [[CLIENT_LINK:...]] link(s), without naming any client>", "<an optional short closing paragraph>"]'
    elif mode == "phrase":
        opening_shape = (
            "a lead-in paragraph that sets the scene with the subject; "
            "then a second paragraph of your own in which the placeholder sits INSIDE one of your sentences, with your own words before and after it "
            "(the retained text is a short linked phrase, not a paragraph, so it never stands alone on a line). Nothing else is needed."
        )
        # The output template must MATCH that shape: showing the placeholder as a paragraph of its own here made the
        # model return exactly that, which breaks the phrase-mode placement rule.
        intro_shape = f'["<{lead}>", "<a paragraph of your own that embeds {prompts.SPONSOR_TOKEN} inside one of its sentences>"]'
    else:
        opening_shape = (
            "a lead-in paragraph that sets the scene with the subject; "
            "then the retained paragraph's slot; then, only if the budget has room, one short closing paragraph."
        )
        intro_shape = f'["<{lead}>", "{prompts.SPONSOR_TOKEN}", "<an optional short closing paragraph>"]'
    if client_list:
        client_block = clients.client_block(client_list)
        opening_limit = (f"at most {plan['intro']['own_words']} words of your own lead-in and closing, plus the paragraph that carries "
                         f"the client links, of about {clients.paragraph_words(client_list)} words")
    else:
        client_block = (
            "- The retained paragraph is written by someone else and is placed by code. Never write its words or a paraphrase of them. "
            "Read it, so that your lead-in prepares the reader for whatever it takes for granted (a term, a comparison, something it "
            f'refers back to). Its words are: "{sponsor.text}"\n- {_sponsor_rule(mode, sponsor.text)}')
        opening_limit = f"at most {plan['intro']['own_words']} words of your own, plus the retained text"
    text = _format_write_user(plan, inp, sponsor, report, today, mode, linked, total, transition_words, transition_floor,
                              opening_shape, intro_shape, blocks, points, client_block, opening_limit)
    return text


def _format_write_user(plan, inp, sponsor, report, today, mode, linked, total, transition_words, transition_floor,
                       opening_shape, intro_shape, blocks, points, client_block, opening_limit) -> str:
    return prompts.WRITE_USER.format(
        title=plan["title"], market_name=report.name, today=today or date.today().isoformat(),
        intro_own=plan["intro"]["own_words"], intro_angle=inp.intro_angle or "(the guest article's title)",
        intro_points="\n".join(f"  - {points[p]}" for p in plan["intro"]["points"]) or "  - (none)",
        sponsor_rule=_sponsor_rule(mode, sponsor.text), opening_shape=opening_shape,
        link_rule=(f'Write it in the lead-in paragraph, inside the first {LINK_WORDS} words of the post (in the first two sentences), exactly once as the link '
                   f"[[CMI_LINK:{report.name}]]. This is the market's first appearance in the post."
                   if linked else f'Write it in plain text in the lead-in paragraph, inside the first {LINK_WORDS} words of the post (in the first two sentences). '
                   "The opening carries no link. No report is cited anywhere in the post: never write 'CMI's report', 'the report', 'the research' "
                   "or 'according to a report' (state each fact plainly, as the market's own fact), and name no research firm."),
        intro_shape=intro_shape,
        transition_words=transition_words,
        transition_floor=transition_floor,
        transition_point=plan["transition"]["point"] or "explain why the guest article's subject belongs to this wider market and what the reader will learn next",
        sections="\n\n".join(blocks), total_words=total, sponsor_token=prompts.SPONSOR_TOKEN,
        sponsor_text=sponsor.text, client_block=client_block, opening_limit=opening_limit,
    )


# ------------------------------------------------------------------------------------------------- code backstops

# Sentences that talk about the writing process or about what the sources lack. A prompt rule against them is not reliable,
# so they are removed in code (the sentence goes; nothing is rewritten).
_META_RE = re.compile(
    r"\b(?:listed|supplied|provided)\s+facts?\b|\bfacts?\s+(?:listed|supplied|provided|given)\b"
    r"|\bthe\s+facts?\s+(?:say|carry|show|give|do not|does not|don't)\b"
    r"|\b(?:according\s+to|per|following|in\s+line\s+with)\s+the\s+(?:plan|brief)\b"
    r"|\bthe\s+(?:plan|brief)\s+(?:says|calls|requires|asks|states|gives|lists|specif\w+)\b"
    r"|\b(?:report|source|sources)\s+(?:does|do)\s+not\s+(?:put|break|give|say|state|list|name)\b"
    r"|\bnot\s+(?:broken\s+out|listed|stated|given|provided)\s+(?:in|by)\b"
    r"|\b(?:says|say)\s+little\s+more\b|\bstays?\s+(?:broad|at\s+the\s+regional\s+level)\b"
    r"|\bno\s+(?:further|more|specific)\s+(?:detail|data|figures?)\s+(?:is|are|was|were)\b"
    r"|\bthe\s+(?:observation|finding|statement|source|figure)\s+(?:is\s+(?:qualitative|descriptive)|does\s+not\s+(?:quantify|state|measure|give))\b"
    r"|\brather\s+than\s+any\s+measured\b|\bdoes\s+not\s+quantify\b"
    # the post saying what its sources lack: "No specific U.S. data is available", "we could not find ...", "figures were not available"
    r"|\bno\s+(?:specific|verified|separate|dedicated|reliable)\s+(?:(?:u\.s\.|us|united\s+states)\s+)?(?:data|figures?|statistics|facts?|numbers)\b"
    r"|\b(?:we|i)\s+(?:could|can|did|were|was)\s*(?:not|n['’]t)\s+(?:able\s+to\s+)?(?:find|locate|verify|identify)\b"
    r"|\b(?:could|can)\s*(?:not|n['’]t)\s+be\s+(?:found|located|verified)\b"
    r"|\b(?:data|figures?|statistics|numbers|facts?|information|details?)\b[^.;]{0,40}\b(?:(?:is|are|was|were)\s+(?:not|n['’]t)\s+available|unavailable|not\s+(?:yet\s+)?(?:published|disclosed))\b"
    # the post explaining a figure it does not have (canvas, live 2026-11-19): "No figure for the number of U.S. patients ... appears in
    # the evidence available for this section, so the trend is set out qualitatively"
    r"|\bno\s+(?:figure|data|statistic|number|estimate)s?\b[^.;]{0,80}?\b(?:appears?|is\s+(?:given|stated|available|listed|provided)|exists?)\b"
    r"|\b(?:in|from|among)\s+the\s+(?:evidence|facts?|sources?|data)\s+(?:available|provided|listed|supplied|given|at\s+hand)\b"
    r"|\b(?:set\s+out|described|treated|kept|presented)\s+qualitatively\b"
    # the post announcing itself: "The sections that follow set out...", "this article explains..."
    r"|\b(?:sections?|parts?)\s+(?:that\s+)?(?:follow|ahead|below)\b|\b(?:the\s+)?following\s+(?:sections?|parts?)\b"
    r"|\b(?:this|the)\s+(?:article|post|piece)\s+(?:explains|examines|sets\s+out|covers|outlines|looks\s+at|will)\b",
    re.IGNORECASE,
)
# The post describing the company list instead of the companies: "X and Y are the key players named in the ... market", "identifies as
# leading", "the market's own account". Only a sentence that does not list three or more companies is that (an empty description); one
# that lists them ("The companies CMI identifies as leading the Language Services Market are RWS, Appen, Acolad, ...") IS the key-players
# content and stays (live 2026-11-19: it was cut, and the sentence after it was dropped as its orphan).
_LIST_DESCRIPTION_RE = re.compile(
    r"\bkey\s+players\s+(?:named|identified|listed)\s+(?:in|for|by)\b|\bidentif(?:y|ies|ied)\s+as\s+(?:the\s+)?(?:leading|key|major)\b"
    r"|\bthe\s+market['’]s\s+own\s+account\b", re.IGNORECASE)
_SENTENCE_SPLIT_RE = sentsplit.SPLIT_RE
# "..., and the sections below examine how demand is changing." : the clause after the last comma only announces the post
_TRAILING_ROADMAP_RE = re.compile(
    r",\s+(?:and\s+|while\s+|so\s+)?(?:the\s+)?(?:(?:sections?|parts?)\s+(?:that\s+)?(?:follow|ahead|below)|following\s+(?:sections?|parts?)"
    r"|(?:this|the)\s+(?:article|post|piece))\b[^,;]*(?P<end>[.!?])\s*$", re.IGNORECASE)


def _trim_roadmap_clause(sentence: str) -> str:
    """The sentence without a trailing clause that only announces the post, when what is left is a real statement (six words or more)."""
    m = _TRAILING_ROADMAP_RE.search(sentence)
    if m and len(sentence[:m.start()].split()) >= 6 and not _holds_link(sentence):
        return sentence[:m.start()].rstrip() + m.group("end")
    return sentence


def _holds_link(sentence: str) -> bool:
    """A sentence carrying the retained-paragraph placeholder, a client link token or the CMI report link: the backstops
    never cut, reword or remove it, because a lost link is a lost backlink (the checks report anything wrong with such a
    sentence). Precedent: a sentence "CMI's analysis of the [[CMI_LINK:...]] examines how vendors..." was removed as a
    coverage advert and the post went out with no report link at all."""
    return prompts.SPONSOR_TOKEN in sentence or "[[CLIENT_LINK:" in sentence or "[[CMI_LINK:" in sentence


# A sentence that does nothing but advertise what a study, survey, report or site covers — no figure and no finding of
# its own — tells the reader nothing and is removed (precedent: _META_RE above). A coverage-verb sentence that carries a
# real figure or a real reported result is left alone by design: it states a finding, not mere coverage. The rule also
# stays conservative about sentences that already do name work: one carrying the sponsor placeholder, one naming the
# key players, and one holding a comma-separated list of proper names (the publication naming who or what is in its
# pages) are never removed.
_COVERAGE_SUBJECT_RE = re.compile(
    r"\b(?:report|study|survey|research|publication|analysis|index|website|magazine|whitepaper|white paper)"
    r"s?(?:[\u2019']s)?\b", re.IGNORECASE)
_COVERAGE_VERB_RE = re.compile(
    r"\b(?:tracks?|examines?|studies|studied|covers?|looks? at|explores?|analy[sz]es?|surveys?|charts?|maps?|"
    r"monitors?|follows?)\b", re.IGNORECASE)
_FINDING_VERB_RE = re.compile(
    r"\b(?:found|finds|reported|reports that|shows that|showed|said|says|estimates|estimated|projects|"
    r"projected|expects|expected|concluded)\b", re.IGNORECASE)
_NAME_LIST_RE = re.compile(
    r"\b[A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*)*(?:, [A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*)*){2,}\b")


def _is_meta_sentence(sent: str) -> bool:
    """A sentence about the writing process or the sources (_META_RE), or one that only describes the company list without
    listing three or more companies (_LIST_DESCRIPTION_RE)."""
    return bool(_META_RE.search(sent) or (_LIST_DESCRIPTION_RE.search(sent) and not _NAME_LIST_RE.search(sent)))


def _is_coverage_ad(sent: str) -> bool:
    """Whether a sentence only advertises a publication's coverage: a publication-type subject word inside its first
    8 words (possessives included), a coverage verb, and neither a figure (checks._fact_numbers) nor a finding verb in
    the sentence itself."""
    if _holds_link(sent):
        return False
    lowered = sent.lower()
    if "key players" in lowered or re.search(r"\bnames\b", lowered):
        return False
    if _NAME_LIST_RE.search(sent):
        return False
    if not _COVERAGE_SUBJECT_RE.search(" ".join(sent.split()[:8])):
        return False
    if not _COVERAGE_VERB_RE.search(sent):
        return False
    import checks
    if checks._fact_numbers(sent):
        return False
    return not _FINDING_VERB_RE.search(sent)


# A sentence the backstops remove can be the one a following sentence refers to ("Apertera announced ... ." then "Its chief executive
# observed ..."). Without its antecedent that sentence reads as damage, so it goes with it: a sentence that opens on a reference
# directly after a removed sentence is removed too, and so on down the run (the whole-text check reports any that still get through).
_ORPHAN_OPENER_RE = re.compile(
    r"^(?:(?:it|its|they|their|he|she|this|that|these|those|such|on that|in that|from that|at that|by that)\b"
    r"|the (?:company|firm|provider|vendor|group|deal|acquisition|merger|move|launch|announcement|partnership|result|study|survey|"
    r"finding|figure|plan|system|platform|tool)\b)", re.I)


def _drop_orphans(kept: list[str], removed: set[int]) -> list[str]:
    """`kept` is a line's sentences in order and `removed` the indexes the caller removed: the sentences left, minus any that open
    on a reference directly after a removed one."""
    out: list[str] = []
    gap = False
    for i, sent in enumerate(kept):
        if i in removed:
            gap = True
            continue
        if gap and not _holds_link(sent) and _ORPHAN_OPENER_RE.match(sent.strip()):
            continue
        gap = False
        out.append(sent)
    return out


def keep_emptied_sections(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """The sections that still have paragraphs, plus every planned market section left with none: it keeps its heading and an
    empty paragraph list, and refill_empty_sections writes it again at the end of the strips (an article never carries a
    placeholder). The opening and the transition, which have no heading to keep, are dropped. Logged as a warning."""
    out = []
    for s in sections:
        if s["paragraphs"]:
            out.append(s)
        elif s.get("sop") and s["sop"][0] in planning.BODY_TAGS:
            logger.warning(f"[write] every paragraph of the {s['sop'][0]} section was removed; it keeps its heading and is written again")
            out.append(s)
    return out


def strip_meta_sentences(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Remove sentences that describe the facts or the plan instead of the market, or that advertise a publication's
    coverage without reporting any finding from it. Works line by line so bullet lists keep
    their shape; a line left empty is dropped, and a paragraph left empty is dropped with a warning."""
    for s in sections:
        paragraphs = []
        for p in s["paragraphs"]:
            lines = []
            for line in p.split("\n"):
                kept = [_trim_roadmap_clause(x) for x in _SENTENCE_SPLIT_RE.split(line) if x.strip()]
                gone = {i for i, x in enumerate(kept) if not _holds_link(x) and (_is_meta_sentence(x) or _is_coverage_ad(x))}
                good = _drop_orphans(kept, gone)
                if len(good) != len(kept):
                    logger.info(f"[write] removed {len(kept) - len(good)} process-language sentence(s) from {s['sop'] or 'the opening'}: "
                                + " | ".join(x[:110] for x in kept if x not in good))
                if good:
                    lines.append(" ".join(good))
            if lines:
                paragraphs.append("\n".join(lines))
        s["paragraphs"] = paragraphs
    return keep_emptied_sections(sections, logger)


# The sentence-end bar `_sponsor_problems` applies to the text before an inline placeholder: trailing
# closing quotes and brackets after . ! ? still count as a complete sentence ending.
_ENDS_SENTENCE_RE = re.compile(r"[.!?][\"'”’)\]]*\s*$")


def repair_sponsor_placement(sections: list[dict], logger: logging.Logger, sponsor_text: str = "") -> list[dict]:
    """Move the retained paragraph's placeholder out of a sentence it was written into. There is no
    retry: `_sponsor_problems` reports a mid-sentence placement after the call, but nothing fixes it,
    and straight substitution (checks._sponsor_replacement) then garbles the sentence it was spliced
    into. So the sentence holding the token is dropped here (its words cannot be salvaged
    mechanically) and the token becomes its own paragraph — a placement the write prompt explicitly
    allows ("the placeholder alone and nothing else"). Only the untagged opening sections are
    touched, only the first token occurrence is repaired (extras are left where they are), and valid
    placements come back byte for byte. A PHRASE sponsor is exempt entirely: there the prompt
    REQUIRES the token inside a sentence, so an inline placement is correct, not a fault."""
    if sponsor_text and sponsor_mode(sponsor_text) == "phrase":
        return sections
    for s in sections:
        if s.get("sop"):        # only the untagged opening (the intro) may hold the token
            continue
        for pi, p in enumerate(s["paragraphs"]):
            if prompts.SPONSOR_TOKEN not in p:
                continue
            if p.strip() == prompts.SPONSOR_TOKEN:
                return sections     # valid: the token is the whole paragraph
            cut = p.index(prompts.SPONSOR_TOKEN)
            before, after = p[:cut], p[cut + len(prompts.SPONSOR_TOKEN):]
            before_ok = not before.strip() or bool(_ENDS_SENTENCE_RE.search(before))
            if before_ok and (not after.strip() or _starts_sentence(after)):
                return sections     # valid: the token sits between two complete sentences
            # invalid (mid-sentence): the whole sentence that holds the token goes, the other
            # sentences keep their order, and the token gets its own paragraph right after them.
            sents = [x for x in _SENTENCE_SPLIT_RE.split(p) if x.strip()]
            hi = next(i for i, x in enumerate(sents) if prompts.SPONSOR_TOKEN in x)
            remaining = " ".join(x for i, x in enumerate(sents) if i != hi)
            logger.info(f"[write] moved the sponsor placeholder out of a sentence to its own paragraph: {sents[hi][:80]}")
            s["paragraphs"][pi] = remaining if remaining else prompts.SPONSOR_TOKEN
            if remaining:
                s["paragraphs"].insert(pi + 1, prompts.SPONSOR_TOKEN)
            return sections
    return sections


# A sentence that opens with a pointing word nearly always points straight at a noun that already names the thing
# ("That skill matters..."), and a hard check rejects every such opener. A pointing word that stands alone ("That
# is why...") cannot be fixed mechanically, so the word after the demonstrative decides: only a noun is rewritten.
_DEMONSTRATIVE_RE = re.compile(r"^(?P<lead>[\"'\u201c\u2018(\s]*)(?P<dem>This|That|These|Those)(?P<gap>\s+)(?P<next>[A-Za-z][A-Za-z'-]*)", re.IGNORECASE)
_NOT_A_NOUN = frozenset({
    "is", "are", "was", "were", "be", "been", "being", "will", "would", "can", "could", "may", "might", "must",
    "shall", "should", "has", "have", "had", "does", "did", "do", "means", "mean", "shows", "show", "makes", "make",
    "leads", "lead", "points", "point", "suggests", "suggest", "implies", "imply", "explains", "explain", "matters",
    "matter", "helps", "help", "keeps", "keep", "gives", "give", "adds", "add", "reflects", "reflect", "reveals",
    "reveal", "signals", "signal", "indicates", "indicate", "drives", "drive", "raises", "raise", "pushes", "push",
    "creates", "create", "lets", "let", "allows", "allow", "leaves", "leave", "puts", "put", "brings", "bring",
    "supports", "support", "feeds", "feed", "fits", "fit", "covers", "cover", "said", "also", "only", "alone",
    "then", "now", "too", "as", "because", "which", "who", "when", "where", "while", "and", "but", "so", "if",
    "for", "to", "of", "in", "on", "at", "by", "with", "from", "not", "never", "always", "still", "even", "just",
    "really", "simply", "often",
})
_TIME_WORDS = frozenset({"year", "years", "month", "months", "week", "weeks", "day", "days", "time", "times",
                         "morning", "evening", "quarter", "decade", "season", "way", "moment", "point"})
_ED_NOUNS = frozenset({
    "bed", "beds", "breed", "breeds", "creed", "creeds", "deed", "deeds", "feed", "feeds", "greed", "greeds",
    "need", "needs", "seed", "seeds", "shed", "sheds", "speed", "speeds", "steed", "steeds", "weed", "weeds",
})
_IRREGULAR_PAST = frozenset({"led", "made", "meant", "kept", "gave", "came", "went", "took", "saw", "got", "set",
                             "put", "ran", "began", "grew", "drove", "rose", "fell", "held", "left", "brought",
                             "became", "was", "were", "had", "did", "said", "told", "found", "thought", "knew",
                             "felt", "seemed"})
# These/Those before a number word or a small quantifier are followed by a plural noun one word further on,
# so the word right after the demonstrative is no longer the one that decides: the pair quantifier + plural
# noun does ("Those two figures", "These few buyers"). Same lead/captures as _DEMONSTRATIVE_RE.
_DEMONSTRATIVE_QUANT_RE = re.compile(
    r"^(?P<lead>[\"'\u201c\u2018(\s]*)(?P<dem>These|Those)(?P<gap>\s+)(?P<quant>[A-Za-z0-9][A-Za-z0-9'-]*)(?P<gap2>\s+)(?P<next>[A-Za-z][A-Za-z'-]*)",
    re.IGNORECASE)
_QUANTIFIER_WORDS = frozenset({"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                               "both", "several", "few", "many", "other", "same", "first", "last", "main", "key"})


def _quantified_plural_follows(quant: str, nxt: str) -> bool:
    """True when the word after a quantified demonstrative opener is a plural noun-shaped word (ends in s,
    not ss, and not one of the verbs/antecedents _NOT_A_NOUN holds), so 'Those two figures' may become
    'The two figures'. Bare openers never reach here: a number word or quantifier is required."""
    if not (quant.isdigit() or quant.lower() in _QUANTIFIER_WORDS):
        return False
    w = nxt.lower()
    return w.endswith("s") and not w.endswith("ss") and w not in _NOT_A_NOUN


def _noun_follows(dem: str, nxt: str) -> bool:
    """Decide, by grammar shape alone, whether the word after a leading demonstrative is a noun/adjective
    (so 'That skill' may become 'The skill') or a verb ('That changes' stays). A mangled sentence is worse
    than the pointing word, so anything not clearly noun-shaped is left alone. A small set of nouns whose
    shape ends in "ed" (need, speed, deed...) passes before the -ed test, branch by branch: a singular
    noun goes with This/That, its plural with These/Those, so the verb reading ("That feeds...") keeps."""
    w, d = nxt.lower(), dem.lower()
    if w in _ED_NOUNS:
        if d in ("this", "that"):
            return not w.endswith("s") or w.endswith(("ss", "sis", "us"))
        if d in ("these", "those"):
            return w.endswith("s") and not w.endswith("ss")
        return False
    if w in _NOT_A_NOUN or w in _TIME_WORDS or w in _IRREGULAR_PAST or w.endswith("ed"):
        return False
    if d in ("this", "that"):  # a singular verb ends in -s, so noun/adjective only without -s (or ss/sis/us)
        return not w.endswith("s") or w.endswith(("ss", "sis", "us"))
    if d in ("these", "those"):  # a plural noun ends in -s; a verb after a plural subject never does
        return w.endswith("s") and not w.endswith("ss")
    return False


def fix_pointing_determiners(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Turn a leading 'That/This/These/Those + noun' into 'The + noun' (the noun already names the thing); leave bare pointing words alone."""
    for s in sections:
        n, originals = 0, []
        for pi, p in enumerate(s["paragraphs"]):
            lines = []
            for line in p.split("\n"):
                marker, text = "", line
                if text.startswith("- ") or text.startswith("• "):
                    marker, text = text[:2], text[2:]
                out = []
                for sent in [x for x in _SENTENCE_SPLIT_RE.split(text) if x.strip()]:
                    m = _DEMONSTRATIVE_RE.match(sent)
                    mq = _DEMONSTRATIVE_QUANT_RE.match(sent)
                    noun_plain = m and _noun_follows(m.group("dem"), m.group("next"))
                    noun_after = noun_plain or (mq and _quantified_plural_follows(mq.group("quant"), mq.group("next")))
                    if (noun_after and prompts.SPONSOR_TOKEN not in sent
                            and len(sent.split()) >= 4):
                        opener = m if noun_plain else mq
                        originals.append(sent[:80])
                        sent = sent[:opener.start("dem")] + "The" + sent[opener.end("dem"):]
                        n += 1
                    out.append(sent)
                lines.append(marker + " ".join(out) if out else line)
            if lines:
                s["paragraphs"][pi] = "\n".join(lines)
            else:
                s["paragraphs"][pi] = p
        if n:
            label = s["sop"][0] if s.get("sop") else "the opening"
            logger.info(f"[write] replaced {n} leading pointing word(s) with 'The' in {label}: "
                        + " | ".join(originals))
    return sections


# A sentence that opens with a bare pointing word ("That works out to...", "It suggests that...") points backwards
# across a sentence boundary, which no single-word swap can fix. Such a sentence is attached to the one before it
# with ", which": the pointing word is dropped and the verb continues the previous sentence's thought, so the
# reference lives inside one sentence ("Forecasters expect USD 910 million by 2034, which works out to 7.3% a year.").
_BARE_POINTER_RE = re.compile(r"^(?P<dem>This|That|It)\s+(?P<verb>[A-Za-z']+)\b", re.IGNORECASE)
_BARE_VERBS_THAT = frozenset({"is","was","will","would","can","could","may","might","makes","means","shows","leads","points","suggests","implies","explains","matters","helps","keeps","gives","adds","reflects","reveals","signals","indicates","works","comes","puts","brings","raises","drives","pushes","creates","lets","allows","leaves","supports","fits","covers","remains","becomes","seems","looks","translates","amounts","equates"})
_BARE_VERBS_IT = frozenset({"means","shows","points","suggests","implies","explains","matters","leads","signals","reflects","reveals","indicates","helps","makes","keeps","gives","adds"})
_MERGE_MAX_WORDS = 45


def join_bare_pointers(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Join a sentence that opens with a bare pointing word (That/This + verb, or It + a pointing verb) to the sentence before it with ', which'."""
    for s in sections:
        n, originals = 0, []
        for pi, p in enumerate(s["paragraphs"]):
            lines = []
            for line in p.split("\n"):
                marker, text = "", line
                if text.startswith("- ") or text.startswith("• "):
                    marker, text = text[:2], text[2:]
                out = []
                for sent in [x for x in _SENTENCE_SPLIT_RE.split(text) if x.strip()]:
                    m = _BARE_POINTER_RE.match(sent)
                    prev = out[-1].rstrip() if out else ""
                    verb_ok = (m and m.group("verb").lower() in (
                        _BARE_VERBS_IT if m.group("dem").lower() == "it" else _BARE_VERBS_THAT))
                    joined = ""
                    if (m and prev and verb_ok and prev.endswith(".") and not prev.endswith("..")
                            and len(prev.split()) >= 4 and prompts.SPONSOR_TOKEN not in prev
                            and prompts.SPONSOR_TOKEN not in sent):
                        joined = prev[:-1] + ", which " + sent[m.start("verb"):]
                        if len(joined.split()) <= _MERGE_MAX_WORDS:
                            originals.append(sent[:80])
                            out[-1] = joined
                            n += 1
                            continue
                    out.append(sent)
                lines.append(marker + " ".join(out) if out else line)
            s["paragraphs"][pi] = "\n".join(lines)
        if n:
            label = s["sop"][0] if s.get("sop") else "the opening"
            logger.info(f"[write] joined {n} sentence(s) that opened with a bare pointing word to the sentence before in {label}: "
                        + " | ".join(originals))
    return sections


# A trailing clause that only narrates what the reader will see, understand or learn ("..., so readers can see ...",
# "..., to help buyers understand ...", "..., which helps investors judge ...") adds no information: it announces why
# the reader is being told the fact instead of stating anything. It is cut, from the comma before it to the end of
# the sentence; the final punctuation is kept. A consequence clause built on any other verb (a clause that says what
# actually happens next) is never touched.
_READER_TAIL_RE = re.compile(
    r",\s+(?:(?:so|so that)\s+(?:\w+\s+){1,3}?(?:can|could|may|might|will|would|get to)\s+(?:\w+ly\s+)?"
    r"(?:see|understand|know|grasp|follow|judge|tell|learn|gauge|appreciate|picture|get a (?:sense|feel|picture|view))\b"
    r"|(?:to help|helping|which helps?|which lets?|letting|which allows?|allowing)\s+(?:\w+\s+){1,3}?"
    r"(?:see|understand|know|grasp|follow|judge|tell|learn|gauge|appreciate|picture)\b)"
    r".*",
    re.IGNORECASE,
)


# Unnamed reporting tells ("as reported in March 2026", "reportedly", "it was reported that"): the post states the development itself.
_MONTHS_RE = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_AS_REPORTED_RE = re.compile(r"(,\s*)?\bas reported(?:\s+in\s+(?:" + _MONTHS_RE + r"\s+)?(?:19|20)\d\d)?(\s*,)?", re.IGNORECASE)
_REPORT_TELL_RES = [re.compile(x, re.IGNORECASE) for x in (
    r"\bit\s+was\s+reported\s+that\s+", r"\baccording\s+to\s+(?:media\s+|press\s+|industry\s+)?reports,?\s+",
    r"\breports\s+indicate\s+that\s+", r"\breportedly,?\s+")]


def _strip_report_tells(text: str) -> str:
    """One line without its unnamed reporting tells; the sentence is rewritten minimally (clause dropped, capital and spacing fixed)."""
    def as_reported(m: re.Match) -> str:
        return "," if (m.group(1) and m.group(2)) else (" " if not m.group(1) and not m.group(2) else "")
    out = _AS_REPORTED_RE.sub(as_reported, text)
    for rx in _REPORT_TELL_RES:
        out = rx.sub("", out)
    if out == text:
        return text
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([,.;])", r"\1", out)
    out = re.sub(r"^((?:[-*]\s+)?)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    return re.sub(r"([.!?][\"')\]]*\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)


def strip_reported_tells(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Remove unnamed reporting tells from every section (market sections and the opening/transition): ", as reported in <Month YYYY>",
    "as reported", "reportedly", "it was reported that", "according to reports", "reports indicate that". Each change is logged."""
    for s in sections:
        for k, p in enumerate(s["paragraphs"]):
            if subheads.is_subhead(p):
                continue
            new = "\n".join(_strip_report_tells(line) for line in p.split("\n"))
            if new != p:
                logger.info(f"[write] removed an unnamed reporting tell in {s['sop'] or 'the opening'}: {p[:110]!r} -> {new[:110]!r}")
                s["paragraphs"][k] = new
    return sections


def drop_repeated_transition_sentences(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Backstop: a transition sentence that shares a run of 8 or more consecutive words with a sentence of the intro (the untagged
    sections before the transition) is removed; a paragraph left empty is dropped. Each removal is logged."""
    def words(t: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", t.lower())

    def runs(ws: list[str]) -> set[tuple]:
        return {tuple(ws[i:i + 8]) for i in range(len(ws) - 7)}

    def is_tr(s: dict) -> bool:
        return s.get("sop") in ("transition", ["transition"])

    ti = next((n for n, s in enumerate(sections) if is_tr(s)), None)
    if ti is None:
        return sections
    seen: set[tuple] = set()
    for s in sections[:ti]:
        if s.get("sop") in ("", None, []):
            for p in s["paragraphs"]:
                for sent in _SENTENCE_SPLIT_RE.split(p):
                    seen |= runs(words(sent))
    if not seen:
        return sections
    tr = sections[ti]
    kept = []
    for p in tr["paragraphs"]:
        if subheads.is_subhead(p):
            kept.append(p)
            continue
        out = []
        for sent in [x for x in _SENTENCE_SPLIT_RE.split(p) if x.strip()]:
            if runs(words(sent)) & seen:
                logger.warning(f"[write] removed a transition sentence repeating the intro: {sent[:110]!r}")
            else:
                out.append(sent)
        if out:
            kept.append(" ".join(out))
    tr["paragraphs"] = kept
    return sections


def strip_reader_filler(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """Cut the earliest trailing reader-narration clause from each sentence, from the comma before it to the end of
    the sentence. Only a sentence that keeps at least five words before that comma is touched, and a sentence
    carrying the sponsor placeholder is never touched."""
    for s in sections:
        n, originals = 0, []
        for pi, p in enumerate(s["paragraphs"]):
            lines = []
            for line in p.split("\n"):
                marker, text = "", line
                if text.startswith("- ") or text.startswith("• "):
                    marker, text = text[:2], text[2:]
                out = []
                for sent in [x for x in _SENTENCE_SPLIT_RE.split(text) if x.strip()]:
                    m = _READER_TAIL_RE.search(sent)
                    if (m and not _holds_link(sent) and len(sent[:m.start()].split()) >= 5):
                        originals.append(m.group(0)[:80])
                        sent = sent[:m.start()].rstrip() + (sent[-1] if sent[-1] in ".!?" else "")
                        n += 1
                    out.append(sent)
                lines.append(marker + " ".join(out) if out else line)
            s["paragraphs"][pi] = "\n".join(lines)
        if n:
            label = s["sop"][0] if s.get("sop") else "the opening"
            logger.info(f"[write] cut {n} reader-narration clause(s) that only announced what the reader "
                        f"would do with the fact from {label}: " + " | ".join(originals))
    return sections


def strip_untraced_figures(sections: list[dict], inp: planning.PlanInputs, sponsor_text: str, logger: logging.Logger,
                           extra_allowed: set[str] | frozenset = frozenset()) -> list[dict]:
    """An invented or rounded figure ("near 7%" from a 7.3% CAGR) must never print. The write prompt bans
    rounding and the trace check flags a number that no fact-sheet entry, evidence item, guest point, the
    sponsor text or the market name carries, but a prompt rule alone did not hold in every replay — so the
    sentence goes, in code, exactly like the FAQ answers' own strip_unsupported (§3.8) and like
    strip_meta_sentences above: the whole sentence is removed, nothing is rewritten. `extra_allowed` adds figures that are allowed
    besides the facts' (the canvas: numbers the editor typed)."""
    if inp is None:
        return sections
    import checks
    allowed: set[str] = set(extra_allowed)     # the canvas passes the figures the editor typed
    for i in inp.items.values():
        allowed |= checks.item_numbers(i)
        for pt in inp.points:
            allowed |= checks._fact_numbers_with_words(pt["text"])
        allowed |= checks._fact_numbers_with_words(sponsor_text) | checks._fact_numbers_with_words(inp.market_name)
    for s in sections:
        label = s["sop"][0] if s.get("sop") else "the opening"
        paragraphs: list[str] = []
        for p in s["paragraphs"]:
            lines: list[str] = []
            for line in p.split("\n"):
                kept = [x for x in _SENTENCE_SPLIT_RE.split(line) if x.strip()]
                gone_ix: set[int] = set()
                for si, sent in enumerate(kept):
                    text = checks._sponsor_replacement(sent, sponsor_text) if sponsor_text else sent
                    bad = sorted(n for n in checks._fact_numbers(text)
                                 if n not in allowed and not re.fullmatch(r"(?:19|20)\d\d", n))
                    if bad and not _holds_link(sent):
                        gone_ix.add(si)
                good = _drop_orphans(kept, gone_ix)
                gone = [x for x in kept if x not in good]
                if gone:
                    logger.info(f"[write] removed {len(gone)} untraced-figure sentence(s) from {label}: "
                                + " | ".join(x[:110] for x in gone))
                if good:
                    lines.append(" ".join(good))
            if lines:
                paragraphs.append("\n".join(lines))
        s["paragraphs"] = paragraphs
    return keep_emptied_sections(sections, logger)


# A figure's identity is its value together with the unit that gives it one ("$635 million", "48.5%",
# "1,500 kW"): the number plus, when present, a currency mark before it and a scale, percent or power unit
# after it. A bare small integer ("42 locations", "30 states", "48 amps", "Level 2") is a count, a rating
# or a label that unrelated facts share — like a year, never a figure whose identity a sentence must carry
# — so only a number that carries such a unit counts, and a bare one only from four digits up ("55,000"),
# the word that follows it standing in for its unit. Found live: the repeat-figure strip deleted whole
# evidence-bearing sentences because their $25 million, 42 locations, 30 stations, 32-48 amps and Level 2s
# had already been printed from other facts' unrelated numbers (€25 billion, 30 states, 10-80%, "Level 2
# charger").
_FIGURE_RE = re.compile(
    r"(?:(?P<cur>[$€£₹]|\b(?:USD|EUR|GBP|INR|CAD|AUD)\b)\s*)?"
    r"(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*[-–—]?\s*(?P<unit>%|percent|thousand|million|billion|trillion|bn|mn|"
    r"(?:kilo|mega|giga)watts?(?:-?hours?)?|kwh|mwh|gwh|kw|mw|gw)(?![A-Za-z]))?",
    re.IGNORECASE,
)


def _figure_keys(text: str) -> set[tuple[str, str]]:
    """(value, unit) for every figure `text` states, normalized like checks._fact_numbers ('1,500' ->
    '1500'): a number is identified only together with its unit, so "$25 million" and "€25 billion" are
    different figures. A full date's day is dropped first and a year is never a figure; a bare small
    integer is a count and returns nothing (see _FIGURE_RE), a bare four-digit-plus number takes the word
    that follows it as its unit."""
    import checks
    text = checks.drop_date_days(text)
    out: set[tuple[str, str]] = set()
    for m in _FIGURE_RE.finditer(text):
        value = m.group("num").replace(",", "").rstrip(".")
        if re.fullmatch(r"(?:19|20)\d\d", value):
            continue
        unit = (m.group("unit") or "").lower().replace("-", "").rstrip("s")
        if not unit and not m.group("cur"):
            if len(value.replace(".", "")) < 4:
                continue    # a bare small integer is a count, a rating or a label, never a figure
            word = re.match(r"\s*[-–—]?\s*([A-Za-z]+)", text[m.end():])
            unit = (word.group(1) if word else "").lower()
        out.add((value, " ".join(x for x in [(m.group("cur") or "").lower(), unit] if x)))
    return out


def strip_repeat_figures(sections: list[dict], inp: planning.PlanInputs, logger: logging.Logger) -> list[dict]:
    """The write prompt says a figure is stated in one section only and later sections refer back in words;
    four replay rounds still returned conclusions that reprint a non-CMI figure. Those sentences are removed in code, like
    strip_meta_sentences: a sentence that repeats a FIGURE already printed in an earlier sentence goes (no source is named in the
    post, so a repeat can never be excused by a name). A figure's identity is its value with its unit (_figure_keys), so only the
    same figure FROM THE SAME FACT/SOURCE repeats, never two unrelated facts' counts that share bare digits. Years never count.
    Identity is (value, unit) AND the fact it comes from: a figure that two facts share is attributed by the sentence's citation
    (content_rules._sentence_citations), and a sentence that can't be attributed is never removed as a repeat (found live: a
    different fact's "15%" or "150 kW" was deleted as a repeat of the first fact's).
    And like strip_repeat_evidence, the strip never takes a section's evidence wholesale: when the removals would leave the section
    without its every evidence citation, they stay for the checks to report (found live: the strip left a U.S. section at 68 words
    by deleting its own evidence sentences)."""
    if inp is None:
        return sections
    owners: dict[tuple[str, str], set[str]] = {}    # figure (value, unit) -> ids of the outside facts that state it
    for i in inp.items.values():
        if i["kind"] not in ("size", "forecast", "cagr", "evidence") or i.get("source") in ("", "CMI report"):
            continue
        # Ownership uses digits only: a spelled small number ("two") is prose, not an identifying figure.
        for n in _figure_keys(i["text"]) | _figure_keys(i.get("detail", "")):
            owners.setdefault(n, set()).add(i["id"])
    if not owners:
        return sections
    items = [{"id": i["id"], "fact": i["text"]} for i in inp.items.values() if i["kind"] == "evidence"]
    facts_of, own = content_rules._fact_stems(items, inp.market_name)

    def resolve(sent: str) -> dict[tuple[str, str], set[str]]:
        """Each owned figure the sentence states -> the fact(s) it is stated from: the only owner, or when facts share the
        figure the owners the sentence cites. A figure that can't be attributed is left out (never a repeat)."""
        out: dict[tuple[str, str], set[str]] = {}
        cited: set[str] | None = None
        for n in _figure_keys(sent):
            if n not in owners:
                continue
            if len(owners[n]) == 1:
                out[n] = set(owners[n])
                continue
            if cited is None:
                cited = set(content_rules._sentence_citations(sent, items, facts_of, own))
            if owners[n] & cited:
                out[n] = owners[n] & cited
        return out

    printed: set[tuple[tuple[str, str], str]] = set()   # (figure, fact id) pairs printed anywhere in the market block so far
    for s in sections:
        if not s.get("sop") or s["sop"][0] not in planning.BODY_TAGS:
            continue    # the opening and the transition state no market figures (write prompt rule)
        label = s["sop"][0]
        paragraphs: list[str] = []
        gone_all: list[str] = []
        for p in s["paragraphs"]:
            lines: list[str] = []
            for line in p.split("\n"):
                kept = [x for x in _SENTENCE_SPLIT_RE.split(line) if x.strip()]
                good, gone, gone_ix = [], [], set()
                for si, sent in enumerate(kept):
                    strong = resolve(sent)
                    if any(ids and all((n, fid) in printed for fid in ids) for n, ids in strong.items()):
                        gone.append(sent)
                        gone_ix.add(si)
                        continue
                    good.append(sent)
                    printed.update((n, fid) for n, ids in strong.items() for fid in ids)
                if gone_ix:       # a sentence that refers to a removed one goes with it
                    kept_after = _drop_orphans(kept, gone_ix)
                    gone += [x for x in good if x not in kept_after]
                    good = [x for x in good if x in kept_after]
                if gone:
                    gone_all += gone
                if good:
                    lines.append(" ".join(good))
            if lines:
                paragraphs.append("\n".join(lines))
        if gone_all and not content_rules.evidence_cited_ids("\n".join(paragraphs), items, inp.market_name):
            logger.warning(f"[write] the {label} section keeps {len(gone_all)} sentence(s) that repeat figures printed "
                           "earlier: removing them would take the section's every evidence citation, so they stay "
                           "for the checks to report")
            printed |= {(n, fid) for sent in gone_all for n, ids in resolve(sent).items() for fid in ids}   # they stay, so they are printed
            continue
        if gone_all:
            logged = "; ".join(f"{n[0]} ({fid} printed earlier)" for n, fid in sorted(
                {(n, fid) for sent in gone_all for n, ids in resolve(sent).items() for fid in ids
                 if (n, fid) in printed}))
            logger.info(f"[write] removed {len(gone_all)} repeat-figure sentence(s) from {label} — {logged}: "
                        + " | ".join(x[:110] for x in gone_all))
            s["paragraphs"] = paragraphs
    return keep_emptied_sections(sections, logger)



def strip_repeat_evidence(sections: list[dict], inp: planning.PlanInputs, logger: logging.Logger,
                          plan: dict | None = None) -> list[dict]:
    """A piece of news evidence is cited in one section and in one trend only (the write prompt says so; a prompt rule alone
    did not hold). A sentence that cites one already cited earlier in another section, or in another trend block, goes, with
    the sentences that refer to it, exactly like the other strips; the first citation stays. Found with
    content_rules.evidence_reuse, the same function the check uses, given the plan's own placement of each item (`plan`):
    a sentence that cites an item planned for its own section or trend block is never a repeat; only one that cites
    nothing of its own place and an item already cited elsewhere is. A section whose removals would take its every evidence
    citation keeps them instead: the strip never strips a section's evidence wholesale — a misdetection, or a true repeat
    the writer left no other backing for, then costs a reported check, not the section's text (found live: two phantom
    "first citations" built from the market's own name gutted the U.S., sub-segment and key-players sections)."""
    if inp is None:
        return sections
    items = [{"id": i["id"], "fact": i["text"]} for i in inp.items.values() if i["kind"] == "evidence"]
    rows = [r for r in content_rules.evidence_reuse(sections, items, market_name=inp.market_name,
                                           homes=content_rules.evidence_homes(plan))
            if not _holds_link(r["sentence"])]
    if not rows:
        return sections
    flagged = {r["at"] for r in rows}
    for si, s in enumerate(sections):
        here = {at for at in flagged if at[0] == si}
        if not here:
            continue
        stripped, removed = [], []
        for pi, p in enumerate(s["paragraphs"]):
            lines = []
            for li, line in enumerate(p.split("\n")):
                kept = [x for x in _SENTENCE_SPLIT_RE.split(line) if x.strip()]
                gone = {ci for ci in range(len(kept)) if (si, pi, li, ci) in here}
                good = _drop_orphans(kept, gone)
                removed += [x for x in kept if x not in good]
                if good:
                    lines.append(" ".join(good))
            if lines:
                stripped.append("\n".join(lines))
        label = s['sop'][0] if s.get("sop") else "the opening"
        if removed and not content_rules.evidence_cited_ids("\n".join(stripped), items, inp.market_name):
            logger.warning(f"[write] the {label} section keeps {len(removed)} sentence(s) that cite news evidence already "
                           "cited elsewhere: removing them would take the section's every evidence citation, so they stay "
                           "for the evidence-reuse check to report")
            continue
        if removed:
            logger.info(f"[write] removed {len(removed)} sentence(s) that cite news evidence already cited elsewhere from "
                        f"{label}: " + " | ".join(x[:110] for x in removed))
            s["paragraphs"] = stripped
    return keep_emptied_sections(sections, logger)


def _and_list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def ensure_segment_names(sections: list[dict], inp: planning.PlanInputs, logger: logging.Logger) -> list[dict]:
    """Every category of every segment split is named in the segmentation section (SOP). A split the writer left out gets a line
    of its own; a split whose line misses categories has them added to that line. Names are matched the way the report-figures
    check matches them (checks._category_words), so what this repairs is what that check reads."""
    import checks
    sec = next((s for s in sections if s.get("sop") and s["sop"][0] == "segmentation"), None)
    if sec is None or not inp.segments:
        return sections
    idx = next((i for i, p in enumerate(sec["paragraphs"]) if isinstance(p, str) and "\n- " in p),
               next((i for i, p in reversed(list(enumerate(sec["paragraphs"]))) if isinstance(p, str)), None))
    if idx is None:
        return sections
    seen = checks._stems(" ".join(p for s in sections if s.get("sop") and s["sop"][0] in ("segmentation", "subsegment")
                                  for p in s["paragraphs"] if isinstance(p, str)))
    lines = sec["paragraphs"][idx].split("\n")
    for seg in inp.segments:
        missing = [c for c in seg["items"] if checks._category_stems(c) and not checks.category_named(c, seen)]
        if not missing:
            continue
        label = re.sub(r"^\s*by\s+", "", seg["type"], flags=re.I).strip() or seg["type"]
        type_words = checks._category_stems(label)
        at = next((i for i, l in enumerate(lines) if l.startswith("- ") and type_words and type_words <= checks._stems(l)), None)
        if at is None:
            # the writer named the split in its own words ("by mailer format" for "Type"): the line already listing most of the
            # split's categories is that split's line
            named = [(sum(1 for c in seg["items"] if checks.category_named(c, checks._stems(l))), i)
                     for i, l in enumerate(lines) if l.startswith("- ")]
            best = max(named, default=(0, None))
            if best[0] * 2 >= len(seg["items"]):
                at = best[1]
        if at is None:
            lines.append(f"- By {label}: {_and_list(seg['items'])}.")
            logger.info(f"[segments] the segmentation section left out the split {seg['type']!r}; a line naming its categories was added")
        else:
            lines[at] = lines[at].rstrip().rstrip(".") + f"; the split also covers {_and_list(missing)}."
            logger.info(f"[segments] the {seg['type']!r} line missed {missing}; they were added to it")
        seen |= {w for c in seg["items"] for w in checks._category_stems(c)}
    sec["paragraphs"][idx] = "\n".join(lines)
    return sections


def enforce_trend_shape(sections: list[dict], logger: logging.Logger) -> list[dict]:
    """The trends section is a lead-in and three trends of one paragraph each (the content team's spec). A model sometimes writes a
    fourth trend or a closing summary: those are cut here and logged. A trend written as two or more paragraphs is joined into
    one (its driver, evidence and impact belong together; cutting the extra paragraph would drop its evidence). A section with
    fewer trends than the shape needs is left as written, for the trend check to report."""
    for s in sections:
        if "trends" not in (s.get("sop") or []):
            continue
        lead, blocks = subheads.split_blocks(s["paragraphs"])
        if not blocks:
            continue
        kept = blocks[:subheads.TRENDS_PER_SECTION]
        out = lead[:1]
        joined = 0
        for heading, paras in kept:
            out.append(subheads.make_subhead(heading))
            paras = [p for p in paras if p.strip()]
            if len(paras) > subheads.PARAGRAPHS_PER_TREND:
                joined += len(paras) - subheads.PARAGRAPHS_PER_TREND
                paras = [" ".join(" ".join(p.split()) for p in paras)]
            out += paras
        extra_trends, extra_lead = len(blocks) - len(kept), max(0, len(lead) - 1)
        if joined:
            logger.info(f"[write] trends: {joined} extra paragraph(s) joined into their trend's one paragraph")
        if extra_trends or extra_lead:
            logger.info(f"[write] trends: cut {extra_trends} extra trend(s) and {extra_lead} extra lead-in paragraph(s) so the section "
                        "keeps its shape of three trends with one paragraph each")
        s["paragraphs"] = out
    return sections


def evidence_citations(sections: list[dict], inp: planning.PlanInputs) -> list[dict]:
    """Which news evidence each market paragraph used, found in code with the pipeline's own usage detector."""
    items =[{"id": i["id"], "fact": i["text"]} for i in inp.items.values() if i["kind"] == "evidence"]
    out = []
    for s in sections:
        if not s["sop"] or s["sop"][0] not in planning.BODY_TAGS:
            continue
        for p in s["paragraphs"]:
            for eid in sorted(_evidence_used_ids(p, items)):
                out.append({"id": eid, "paragraph": p})
    return out


def strip_outside_sources(sections: list[dict], inp: planning.PlanInputs, logger: logging.Logger) -> list[dict]:
    """The post names no outside source (CMI is the only one; the write prompt says so, and a prompt rule alone is not reliable, the
    way it was not for the other strips). An attribution clause that can be cut out cleanly ("According to X, ", ", per X",
    ", X reported", "(X, 2026)", "a survey by X") is cut and the sentence stays; a sentence that names a source in a way that cannot
    be cut (a subject-verb citation, a research firm's name written into the sentence) goes, with the sentences that refer to it,
    exactly like the other strips. A company that is the actor of its own development stays named (outside_sources.allowed_names).
    A sentence crediting a rival research firm is removed whole (cutting only the name would leave the rival's figure in the post).
    A sentence that carries a link is cleaned where it can be and never removed. Like strip_repeat_evidence, the strip never takes a
    section's evidence wholesale: when the removals would leave a market section without its every evidence citation, the sentences
    stay for the check to report."""
    if inp is None:
        return sections
    allowed = outside_sources.allowed_names(inp)
    srcs = outside_sources.source_names(inp, allowed)
    items = [{"id": i["id"], "fact": i["text"]} for i in inp.items.values() if i["kind"] == "evidence"]
    # a name that opens a listed fact is the actor of its own result ("Amgen reported that ... cut its timeline"), never an outside source
    own = outside_sources.subject_names(i["fact"] for i in items)
    for s in sections:
        label = s["sop"][0] if s.get("sop") else "the opening"
        named = label in NAMED_SOURCE_SECTIONS      # these sections may credit a figure to a regulatory body: only that name stays
        cut: list[str] = []
        gone_all: list[str] = []

        def build(drop: bool) -> list[str]:
            paragraphs: list[str] = []
            for p in s["paragraphs"]:
                if subheads.is_subhead(p):
                    paragraphs.append(p)    # a trend's sub-heading is structure, not prose to clean
                    continue
                lines: list[str] = []
                for line in p.split("\n"):
                    kept = [x for x in _SENTENCE_SPLIT_RE.split(line) if x.strip()]
                    cleaned, gone = [], set()
                    for i, sent in enumerate(kept):
                        text, dropped, names = outside_sources.clean_sentence(sent, allowed, srcs, keep=_holds_link(sent),
                                                                              regulatory_ok=named, own=own)
                        if (names and not dropped and not _holds_link(sent)
                                and any(outside_sources.firm_shaped(n) or outside_sources.rival_brand(n) for n in names)):
                            dropped = True    # cutting only a rival's name would leave its figure in the post
                        if names and not dropped and text != sent:
                            cut.append(f"{names[0]} (in: {sent[:90]})")
                        if dropped and drop:
                            gone.add(i)
                        cleaned.append(text)
                    good = _drop_orphans(cleaned, gone)
                    gone_all.extend(x for x in cleaned if x not in good)
                    if good:
                        lines.append(" ".join(good))
                if lines:
                    paragraphs.append("\n".join(lines))
            return paragraphs

        paragraphs = build(True)
        market = bool(s.get("sop")) and s["sop"][0] in planning.BODY_TAGS
        if gone_all and market and not content_rules.evidence_cited_ids("\n".join(paragraphs), items, inp.market_name):
            logger.warning(f"[write] the {label} section keeps {len(gone_all)} sentence(s) that name an outside source: removing them "
                           "would take the section's every evidence citation, so they stay for the check to report")
            cut.clear()
            gone_all.clear()
            paragraphs = build(False)
        if cut:
            logger.info(f"[write] cut the outside source from {len(cut)} sentence(s) of {label}: " + " | ".join(cut))
        if gone_all:
            logger.info(f"[write] removed {len(gone_all)} sentence(s) naming an outside source from {label}: "
                        + " | ".join(x[:110] for x in gone_all))
        s["paragraphs"] = paragraphs
    return keep_emptied_sections(sections, logger)


# ------------------------------------------------------------------------------------------------- refilling emptied sections

# The neutral qualitative paragraph a section falls back to when the fact sheet holds nothing for it at all: no figure, no claim
# about missing data, just what shapes the market on that topic. {m} is the market's full name.
_NEUTRAL = {
    "report_context": "The {m} is shaped by demand from its core buyers, by the pace at which providers bring new offerings to market and by the way adoption spreads across end uses. Together these forces set how the market grows and where providers compete for share.",
    "trends": "Demand in the {m} is moving with changes in how buyers choose and use what the market offers, and providers are adjusting their offerings to follow. Where adoption deepens, competition shifts from availability towards quality, integration and service.",
    "segmentation": "The {m} divides along the lines buyers and providers use to organise it: what is offered, how it is delivered and who uses it. Each division reflects a different pattern of demand and a different set of competitive priorities.",
    "subsegment": "Within the {m}, the leading sub-segments are those where buyer demand is most established and providers have the clearest offer. Their position rests on how directly they answer a recurring need and on how readily buyers adopt them.",
    "country_us": "In the United States, demand in the {m} is shaped by buyers that expect proven performance, by an active base of providers and by a steady pace of adoption. For U.S. providers the priority is to match offerings closely to what these buyers value and to compete on quality and service.",
    "key_players": "The {m} is served by a field of established and emerging providers that compete on the strength of their offerings, their reach and their service. Buyers weigh these factors when they choose between them, and providers keep refining their positions as demand develops.",
    "conclusion": "Looking ahead, the {m} is positioned to keep developing as buyer demand matures and providers refine their offerings. Providers that stay close to what buyers value, and that keep their offerings current, are best placed to benefit from that development.",
}
_OUTLOOK_KINDS = ("drivers", "opportunities")


def _own_sentence(text: str) -> str:
    """One fact's text as a plain sentence: whitespace folded and a closing full stop added."""
    t = " ".join(str(text).split()).strip()
    return t if t[-1:] in ".!?" else t + "."


def _fact_sentence(item: dict) -> str:
    """A fact as a sentence of the article. A headline fact ("Market size: USD 5 billion (2025)") is turned into a statement;
    an evidence fact that names an outside source keeps that source's name, as the attribution rules ask."""
    text = " ".join(str(item["text"]).split())
    if item["kind"] in ("size", "forecast", "cagr") and ": " in text:
        label, value = text.split(": ", 1)
        return f"{label} stands at {value}."
    src = re.sub(r",\s*(?:\d{4}-\d{2}|undated)\s*$", "", item.get("source") or "").strip()
    sentence = _own_sentence(text)
    if item["kind"] == "evidence" and src and src != "CMI report" and src.lower() not in text.lower():
        sentence = f"{sentence[:-1]}, according to {src}."
    return sentence


def _us_safe(sentences: list[str]) -> list[str]:
    """The sentences that name no region or country other than the United States."""
    import content_rules
    return [x for x in sentences
            if not content_rules.us_only_problems([{"sop": ["country_us"], "paragraphs": [x]}])]


def _refill_item_ids(ps: dict, inp: planning.PlanInputs) -> list[str]:
    """The facts a section is written from when it is written again: its planned facts first, then the fact sheet's others that
    belong to this section (the report's company list and any evidence about the companies for key players, the drivers and
    opportunities for the conclusion, the U.S. fact pool for the U.S. section, the facts a section may hold for the rest). News
    evidence another section's plan already holds (ps["taken_elsewhere"], set by refill_empty_sections) is never added: a fact is
    stated in one place, and a company's news told in a trend leaves key players with the company's name only."""
    sop = ps["sop"]
    taken = ps.get("taken_elsewhere") or ()
    ids = [f for f in ps["facts"] if f in inp.items]
    if sop == "country_us":
        rank = {k: n for n, k in enumerate(planning._US_REPORT_KINDS)}
        extra = sorted((f for f, it in inp.items.items() if (it["kind"] in rank or planning._is_us_fact(it)) and not it.get("auto")),
                       key=lambda f: (0 if planning._is_us_fact(inp.items[f]) else 1, rank.get(inp.items[f]["kind"], 0)))
    elif sop == "conclusion":
        extra = [f for f, it in inp.items.items() if it["kind"] in _OUTLOOK_KINDS + ("forecast", "cagr")]
    elif sop == "key_players":
        extra = [f for f, it in inp.items.items() if sop in it["sections"] and it["kind"] in ("players", "evidence")]
    else:
        extra = [f for f, it in inp.items.items() if sop in it["sections"] and not it.get("auto")]
    extra = [f for f in extra if f not in taken or inp.items[f]["kind"] != "evidence"]
    return list(dict.fromkeys(ids + extra))[:max(planning._FACTS_MAX.get(sop, 4), len(ids))]


def _fallback_paragraphs(ps: dict, inp: planning.PlanInputs) -> list[str]:
    """The section built in code from the fact sheet when even the refill call gave nothing: plain statements of the section's own
    facts, in words and with no claim about missing data. With nothing in the fact sheet for the section, a neutral qualitative
    paragraph about the market on that topic."""
    sop, market = ps["sop"], inp.market_name
    items = [inp.items[f] for f in _refill_item_ids(ps, inp)]
    neutral = _NEUTRAL[sop].format(m=market)
    if sop == "key_players":
        names: list[str] = []
        for it in items:
            if it["kind"] == "players" and ": " in it["text"]:
                names = [n.strip() for n in it["text"].split(": ", 1)[1].split(",") if n.strip()]
        if not names:
            return [neutral]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"
        field = "a small field" if len(names) <= 3 else "a field of moderate size" if len(names) <= 6 else "a broad and active field"
        out = [f"Companies active in the {market} include {listed}. Together they make up {field}, in which providers compete on the strength of their offerings and their reach."]
        evidence = [_fact_sentence(it) for it in items if it["kind"] == "evidence"][:2]
        return out + ([" ".join(evidence)] if evidence else [])
    if sop == "conclusion":
        # the conclusion carries no digit: only statements without one are used, and it looks ahead in words
        said = [_own_sentence(it["text"]) for it in items if it["kind"] in _OUTLOOK_KINDS and not re.search(r"\d", it["text"])][:2]
        if not said:
            return [neutral]
        return [f"Looking ahead, the {market} is positioned to keep developing as its demand drivers carry on. " + " ".join(said)
                + " Providers that align their offerings with these directions are best placed to benefit."]
    if sop == "country_us":
        us = [_fact_sentence(it) for it in items if planning._is_us_fact(it)]
        rest = [_own_sentence(it["text"]) for it in items
                if not planning._is_us_fact(it) and it["kind"] in ("drivers", "opportunities", "segment_drivers") and not re.search(r"\d", it["text"])]
        said = _us_safe(us)[:3] or _us_safe([f"U.S. buyers and providers in the {market} are influenced by the following. {x}" for x in rest[:2]])
        return [" ".join(said)] if said else [neutral]
    said = [_fact_sentence(it) for it in items if it["kind"] != "players"][:3]
    return [" ".join(said)] if said else [neutral]


def _refill_block(ps: dict, inp: planning.PlanInputs, ids: list[str]) -> tuple[str, str]:
    """(the section's block from the write prompt, built over `ids`; the extra instruction for the section). The section block is the
    write prompt's own, so the voice, keyword and shape rules stay one set."""
    sop = ps["sop"]
    length = (ps["length"] if sop == "country_us" and ps.get("length") == "na_analysis"
              else "us_from_report" if sop == "country_us" and ps.get("length") != "normal" else ps.get("length", "normal"))
    s = {**ps, "facts": ids, "length": length, "words": ps.get("words", 120)}
    points = {p["id"]: p["text"] for p in inp.points}
    extra = ""
    if sop == "conclusion":
        extra = ("\nThe conclusion looks ahead from the listed drivers and opportunities, in words only: it contains no digit and restates "
                 "no fact, region, segment or company of the earlier sections.")
    elif sop == "key_players":
        extra = "\nName the companies the facts name, each inside a complete sentence."
    return _section_block(1, s, inp, points), extra


def refill_empty_sections(sections: list[dict], plan: dict, inp: planning.PlanInputs, report: reports.Report,
                          logger: logging.Logger, sponsor_text: str = "") -> list[dict]:
    """Every planned market section with no paragraph is written, never given a placeholder. Step 1: one small LLM call writes that
    section alone from its planned facts plus the fact sheet's other facts for it, and the code backstops run again over the whole
    post. Step 2: a section still empty (or whose call failed) is built in code from the fact sheet (_fallback_paragraphs). One
    call per emptied section and no loop; each refill is logged as a warning."""
    plan_by_sop = {ps["sop"]: ps for ps in plan["sections"]}
    empty = [s for s in sections if s.get("sop") and s["sop"][0] in plan_by_sop and not s["paragraphs"]]
    if not empty:
        return sections
    headings = "; ".join(f'"{s["heading"]}"' for s in sections if s.get("sop") and s["sop"][0] in planning.ORDER)
    for s in empty:
        sop = s["sop"][0]
        ps = {**plan_by_sop[sop], "heading": s["heading"],
              "taken_elsewhere": {f for o, p in plan_by_sop.items() if o != sop for f in p["facts"]}}
        logger.warning(f"[write] the {sop} section is empty: one targeted call writes it from the fact sheet")
        try:
            block, extra = _refill_block(ps, inp, _refill_item_ids(ps, inp))
            prompt = prompts.REFILL_USER.format(sop=sop, title=plan["title"], market_name=report.name, today=date.today().isoformat(),
                                                other_headings=headings, block=block, extra=extra)
            raw = llm.chat_json(prompts.WRITE_SYSTEM, prompt, temperature=0.3, call_name=f"refill_{sop}", logger=logger,
                               max_tokens=24000 if config.WRITE_REASONING_EFFORT else 2500, reasoning_effort=config.WRITE_REASONING_EFFORT)
            cleaned = _clean_sections([{**(raw if isinstance(raw, dict) else {}), "heading": s["heading"], "sop": [sop]}])
            s["paragraphs"] = cleaned[0]["paragraphs"] if cleaned else []
        except Exception as exc:        # a failed call falls through to the code fallback, never to a placeholder
            logger.warning(f"[write] the targeted call for the {sop} section failed ({exc}); it is built from the fact sheet")
    if any(s["paragraphs"] for s in empty):
        sections = strip_meta_sentences(sections, logger)
        sections = strip_reported_tells(sections, logger)
        sections = drop_repeated_transition_sentences(sections, logger)
        sections = strip_outside_sources(sections, inp, logger)
        sections = strip_untraced_figures(sections, inp, sponsor_text, logger)
        sections = strip_repeat_figures(sections, inp, logger)
        sections = strip_repeat_evidence(sections, inp, logger, plan)
    for s in sections:
        if s.get("sop") and s["sop"][0] in plan_by_sop and not s["paragraphs"]:
            sop = s["sop"][0]
            s["paragraphs"] = _fallback_paragraphs({**plan_by_sop[sop], "heading": s["heading"]}, inp)
            logger.warning(f"[write] the {sop} section is still empty after the targeted call; it is built in code from the fact sheet")
    return sections


# ------------------------------------------------------------------------------------------------- assembly

def assemble_sections(written: dict, plan: dict, logger: logging.Logger) -> list[dict]:
    """The model's answer as the app's section list: intro (untagged), transition (tagged "transition"), then the market
    sections in the plan's order with the plan's exact headings. A section the model left out, or returned empty, keeps its
    heading with no paragraphs (logged); refill_empty_sections writes it later."""
    intro = _clean_sections([{"heading": "", "sop": [], "paragraphs": (written.get("intro") or {}).get("paragraphs", [])}], force_untagged=True)
    trans_raw = [{"heading": "", "sop": ["transition"], "paragraphs": (written.get("transition") or {}).get("paragraphs", [])}]
    transition = _clean_sections(trans_raw)
    by_sop = {}
    for s in written.get("sections") or []:
        if isinstance(s, dict) and s.get("sop") in planning.ORDER and s["sop"] not in by_sop:
            by_sop[s["sop"]] = s
    market: list[dict] = []
    for ps in plan["sections"]:
        raw = by_sop.get(ps["sop"])
        cleaned = _clean_sections([{**raw, "heading": ps["heading"], "sop": [ps["sop"]]}]) if raw is not None else []
        if not cleaned:
            # a planned section never vanishes: it keeps its heading and is written again by refill_empty_sections
            logger.warning(f"[write] the model {'left out' if raw is None else 'returned an empty'} {ps['sop']} section; "
                           "it keeps its heading and is written again")
            market.append({"heading": ps["heading"], "sop": [ps["sop"]], "paragraphs": []})
            continue
        if str(raw.get("heading") or "").strip() != ps["heading"]:
            logger.info(f"[write] {ps['sop']}: the heading was set to the plan's ({raw.get('heading')!r} -> {ps['heading']!r})")
        market.append(cleaned[0])
    return intro + transition + market


def _carries_figure(sentence: str) -> bool:
    """Does the sentence state a figure or carry a link token? A digit, a cardinal spelled in words ('sixty-three
    percent') and a [[...]] token all count: the U.S. section's point is its stated numbers, and a link token is a
    required link, so neither may be the text a trim takes away."""
    return bool(re.search(r"\d", sentence) or "[[" in sentence or facts.spelled_numbers(sentence))


def clamp_section_words(
    sections: list[dict], sop_tag: str, max_words: int, min_words: int, logger: logging.Logger,
) -> list[dict]:
    """A section over its SOP ceiling loses closing sentences until it fits, because the U.S. length is a hard check and
    the writer overshoots its budget a little (206 words against a 200 ceiling, seen live). Whole sentences only, never
    below `min_words`, and a sentence carrying a figure is never dropped: when only figure sentences are left the trim
    stops and the section stays over the ceiling for the check to report (a U.S. section lost its closing '55.9% ... by
    2026' to a fallback that cut the last sentence even when every one of them stated a figure)."""
    for s in sections:
        if sop_tag not in (s.get("sop") or []):
            continue
        paragraphs = s.get("paragraphs") or []
        # count exactly as the check does: "U.S." is two word-like tokens there, so a split() count drifts under it
        words = sum(_check_words(p) for p in paragraphs)
        if words <= max_words:
            continue
        dropped: list[str] = []
        for i in range(len(paragraphs) - 1, -1, -1):
            if subheads.is_subhead(paragraphs[i]):
                continue
            sentences = [x for x in sentsplit.split(paragraphs[i]) if x.strip()]
            while len(sentences) > 1 and words > max_words:
                # take the last sentence that carries no figure, so a stated number is not what gets cut; with none left
                # the section stays over the ceiling rather than losing a figure
                k = next((j for j in range(len(sentences) - 1, 0, -1) if not _carries_figure(sentences[j])), None)
                if k is None:
                    break
                if words - _check_words(sentences[k]) < min_words:
                    break
                words -= _check_words(sentences[k])
                dropped.append(sentences.pop(k))
            paragraphs[i] = " ".join(sentences).strip()
        s["paragraphs"] = [p for p in paragraphs if p.strip()]
        if dropped:
            logger.info(f"[write] {sop_tag} section trimmed to {words} words (ceiling {max_words}); dropped: "
                        + " | ".join(d[:90] for d in dropped))
    return sections


def run_write_v2(
    plan: dict, inp: planning.PlanInputs, sponsor: Paragraph, report: reports.Report, logger: logging.Logger,
) -> tuple[dict, str, list[dict], list[dict]]:
    """CALL: write the post from the validated plan. Returns (raw_json, title, sections, evidence_citations), the same shape
    pipeline.run_write returns, so finalize and the UI read it unchanged. No quality retry: problems are logged."""
    section(logger, "CALL: WRITE")
    prompt = build_write_prompt(plan, inp, sponsor, report)
    # With thinking on, reasoning tokens count inside max_tokens; at high effort the draft prompt used a
    # whole 16000 allowance on reasoning and returned no answer.
    written = llm.chat_json(prompts.WRITE_SYSTEM, prompt, temperature=0.3, call_name="write", logger=logger,
                           max_tokens=60000 if config.WRITE_REASONING_EFFORT else 7000, reasoning_effort=config.WRITE_REASONING_EFFORT)
    sections = strip_meta_sentences(assemble_sections(written, plan, logger), logger)
    sections = strip_reported_tells(sections, logger)
    sections = drop_repeated_transition_sentences(sections, logger)
    sections = strip_outside_sources(sections, inp, logger)
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    if client_list:
        # the writer restated the client paragraph: every link is one correct token in the opening (the URLs stay in code)
        sections = clients.normalize_tokens(sections, client_list, logger)
        allowed_text = clients.original_text(client_list)
    else:
        # the placement repair runs before the other strips so they all see the token in the shape the checks expect
        sections = repair_sponsor_placement(sections, logger, sponsor.text)
        allowed_text = sponsor.text
    sections = strip_untraced_figures(sections, inp, allowed_text, logger)
    sections = strip_repeat_figures(sections, inp, logger)
    sections = strip_repeat_evidence(sections, inp, logger, plan)
    sections = refill_empty_sections(sections, plan, inp, report, logger, allowed_text)
    sections = strip_reader_filler(sections, logger)
    sections = enforce_trend_shape(sections, logger)
    sections = ensure_segment_names(sections, inp, logger)
    # the U.S. analysis has a hard 100-200 word check, so the ceiling is enforced last
    sections = clamp_section_words(sections, "country_us", 200, 100, logger)
    if not any(s["sop"] and s["sop"][0] in planning.ORDER for s in sections):
        raise RuntimeError("the writer returned no market sections")
    title = _plain(plan["title"])
    if client_list:
        problems = clients.link_problems(sections, client_list) + (
            _link_placement_problems(clients.plain_sections(sections), "", report.name) if getattr(inp, "link_report", True) else [])
    else:
        problems = _sponsor_problems(sections, sponsor.text) + (
            _link_placement_problems(sections, sponsor.text, report.name) if getattr(inp, "link_report", True) else [])
    if problems:
        logger.warning(f"[write] placement problems found (no retry is run): {'; '.join(problems)}")
    if not client_list and _sponsor_location_problem(sections):
        logger.warning("[write] inserting the sponsor placeholder as intro paragraph 2 so the paid link is not lost")
        sections = _force_sponsor_placeholder(sections)
    citations = evidence_citations(sections, inp)
    logger.info(f"[write] news evidence used (found in code): {sorted({c['id'] for c in citations})}")
    return written, title, sections, citations
