"""Topic-mode writer: one call writes the whole post (title, opening, market snapshot, one section per picked topic, conclusion, FAQ) from per-topic evidence; the CMI report facts feed only the market snapshot."""
from __future__ import annotations

import logging
import re
from datetime import date

import clients
import config
import llm
import market_names
import prompt_rules
import prompts
import sentsplit
import writer
from topic_gap import keywords

WRITE_TOPIC_SYSTEM = (
    "You write market research blog posts for Coherent Market Insights (CMI). You use only the facts the prompt hands you. "
    "You return JSON only, in exactly the shape the prompt gives."
)

_KEYWORDS = """KEYWORDS
1. The market name is the primary keyword. It appears in the lead-in and in the snapshot block, and in a topic section only where the sentence is about the market as a whole. It is never added to a sentence just to place it, and appears at most once per paragraph. The title is the one exception: it carries the market's name without the word Market (see the title rule).
2. Each topic's main searched phrase, where one is given, is its secondary keyword; a topic showing (none) has no secondary keyword and none is added. It appears once in that topic's own section, where it reads as natural prose: its words may change order and form and take joining words, or it may be the heading when written as a question.
3. Each topic's long-tail keyword, where one is given, is placed the same way, in a different sentence from its secondary keyword. Its content words sit in one sentence that reads as ordinary prose. It is never pasted in as a run of nouns.
4. When a keyword cannot be written as natural prose in that section, leave it out. Never bend a sentence, invent a claim or add a sentence to fit a keyword.
5. A topic's secondary and long-tail keywords belong to its own section only (the title may still use TOPIC 1's main searched phrase); elsewhere say the idea in other words.
6. The market's synonyms may replace the market name elsewhere."""

_ACCURACY = """RULES: FACT ACCURACY
1. Figures. Every figure comes from a listed fact, with its unit and year or period, and keeps the scope the fact gives it. At most two figures per sentence. Never calculate or describe multiples, ratios, differences or percentage changes between figures. Every figure a block's facts give is stated in that block: a fact that carries a figure is never told without it.
2. Dates. Date an event only by when its fact says it happened. A fact whose event date is not stated gets no date, and its published month is never written as the date of the event. Write every date with the month's name in letters and the day and year in digits; never write a date as digits alone.
3. Names and scope. Write every organisation, product, programme and law name exactly as the fact's source words write it. Keep each fact's actor, product, place, scope and time limits: a part is never the whole, a temporary measure is never permanent, an option is never a requirement.
4. Evidence and inference. A fact supports only what its "shows" note says. Never stretch a fact to a different product, place, market or period, and never state as fact a requirement, cause, consequence, promise or guarantee that no fact states. CMI's view (see CMI VIEW) is a judgement, never a new fact: it adds no figure, date, name, event or study, and it reads as CMI's judgement, never as something that happened. A block with few facts stays short. A fact marked background only is stated with its own subject, as the setting around the market, and never as proof of a claim about this market."""

_VIEW = """CMI VIEW
1. CMI's analysts are experts on this market, and the post carries their view. The opening and the snapshot state facts only, so at least half of the words of every topic section, the countries section and the conclusion are CMI's view, which makes CMI's view at least 40% of the whole post; the rest states the facts.
2. A view sentence makes a clear, committed judgement built on the facts in its own block: what the facts mean for the market, why they matter, which providers, buyers or countries gain and how, where the market is heading over the next few years, and what the market's companies or investors should weigh. It takes a position that an informed reader could disagree with, and gives its reason. A sentence that only describes, summarises or generalises the facts, or says that something matters or is being weighed, is not a view.
3. Word the view as judgement: confident and direct, never hedged into saying nothing, and never written as an event that happened, a certainty or a guarantee. Vary how each view is phrased: no two views in the post open with the same words or the same sentence pattern, and the views do not all address the same audience. Attribute a view to CMI's analysts by role in only one or two sentences of the whole post.
4. A view adds no figure, date, name, event, study or source that the facts do not give, and never advises a single buyer."""



def _title_rule(bare: str, full_name: str) -> str:
    return (f'50-65 characters, never over 70, no figure and no year. It names the market as "{bare}" and starts with or very near '
            "that name. It is built from the picked topics: it leads with the subject of TOPIC 1 in the words of its main searched "
            "phrase, and adds the subject of one more picked topic only when both fit in the length. It names what the post answers, "
            f'never a general phrase that could title any post about the market. Never write "{full_name}" or the word Market after '
            "the name: the title is this post's own title about its topics, and it must not repeat or resemble the title of the market "
            "report.")


def _fact_line(item: dict) -> str:
    quote = " ".join(str(item.get("quote") or "").split())
    if item.get("kind") == "evidence" and quote:
        from topic_gap.evidence import when_words
        ev = when_words(item.get("event_date") or "")
        rep_ = when_words(item.get("reported") or "")
        shows = str(item.get("shows") or "").strip()
        role = ("\n    role: background only (about a wider or neighbouring area, not this market itself)"
                if item.get("role") == "context" else "")
        psg = " ".join(str(item.get("passage") or "").split())
        psg_line = ('    the source passage around it, for its date, subject and limits, never copied: "' + psg + '"\n'
                    if psg and psg.lower() != quote.lower() else "")
        return (f"- [{item['id']}] {item.get('text', '')} (happened: {ev or 'not stated, so state it with no date'}; "
                f"published: {rep_ or 'undated'})\n    source's words, for accuracy only, never copied: \"{quote}\"\n"
                f"{psg_line}    shows: {shows or '(not given)'}{role}")
    line = writer._fact_text(item)
    return line.replace(" [REQUIRED: state this figure in the section]", "")


def _fact_block(items: list[dict]) -> str:
    return "\n".join(_fact_line(i) for i in items) or "- (none)"


def _opening(inp, sponsor, report) -> tuple[str, str, str, str]:
    """Opening shape, intro output template, client/sponsor block and own-word limit, chosen as writer.build_write_prompt chooses them."""
    mode = writer.sponsor_mode(sponsor.text)
    linked = getattr(inp, "link_report", True)
    lead = "the lead-in paragraph with the report link" if linked else "the lead-in paragraph that names the market"
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    own = 150
    if client_list:
        shape = ("a lead-in paragraph that sets the scene with the subject; then one paragraph that carries every client link "
                 "(see THE CLIENT LINKS); then, only if there is room, one short closing paragraph that leads towards the market.")
        tmpl = (f'["<{lead}>", "<the paragraph that carries the [[CLIENT_LINK:...]] link(s), without naming any client>", '
                '"<an optional short closing paragraph>"]')
        block = clients.client_block(client_list)
        limit = (f"at most {own} words of your own lead-in and closing, plus the paragraph that carries the client links, "
                 f"of about {clients.paragraph_words(client_list)} words")
    else:
        if mode == "phrase":
            shape = ("a lead-in paragraph that sets the scene with the subject; then a second paragraph of your own in which the "
                     "placeholder sits INSIDE one of your sentences, with your own words before and after it (the retained text is a "
                     "short linked phrase, not a paragraph, so it never stands alone on a line).")
            tmpl = f'["<{lead}>", "<a paragraph of your own that embeds {prompts.SPONSOR_TOKEN} inside one of its sentences>"]'
        else:
            shape = ("a lead-in paragraph that sets the scene with the subject; then the retained paragraph's slot; "
                     "then, only if there is room, one short closing paragraph.")
            tmpl = f'["<{lead}>", "{prompts.SPONSOR_TOKEN}", "<an optional short closing paragraph>"]'
        block = (
            "- The retained paragraph is written by someone else and is placed by code. Never write its words or a paraphrase of them. "
            "Read it, so that your lead-in prepares the reader for whatever it takes for granted (a term, a comparison, something it "
            f'refers back to). Its words are: "{sponsor.text}"\n- {writer._sponsor_rule(mode, sponsor.text)}')
        limit = f"at most {own} words of your own, plus the retained text"
    return shape, tmpl, block, limit


def body_range(n_topics: int) -> tuple[int, int]:
    """The body word range for a post with n_topics picked topics (1300-1700 at four or more)."""
    k = max(0, 4 - int(n_topics))
    return 1300 - 260 * k, 1700 - 260 * k


def topic_range(n_facts: int) -> tuple[int, int]:
    """Word range of one topic section, by how many facts the topic has."""
    if n_facts <= 1:
        return 100, 140
    if n_facts == 2:
        return 140, 190
    if n_facts == 3:
        return 180, 240
    return 220, 300


def geo_range(n_countries: int) -> tuple[int, int]:
    """Word range of the countries section: 70-100 words per country with facts."""
    return 70 * n_countries, 100 * n_countries


def _countries(items: list[dict]) -> list[str]:
    """Countries with facts for the countries section, in the order their facts come."""
    return list(dict.fromkeys(str(i["country"]) for i in items if i.get("topic") == "geo" and i.get("country")))


def _fact_weight(items: list[dict], tid: str) -> int:
    """Facts of one topic as the length rule counts them: direct facts whole, background facts half (rounded down)."""
    own = [i for i in items if i.get("topic") == tid]
    ctx = sum(1 for i in own if i.get("role") == "context")
    return len(own) - ctx + ctx // 2


def body_total(inp, topics) -> tuple[int, int]:
    """Total body word range: the sum of the blocks the post actually has."""
    items = list(inp.items.values())
    has_snapshot = _has_snapshot(inp)
    lo, hi = 80, 150
    if has_snapshot:
        backed = any(i.get("topic") == "why" and (i.get("reason") or "reason" not in i) for i in items)
        a, b = (150, 190) if backed else (100, 130)
        lo, hi = lo + a, hi + b
    lo, hi = lo + 80, hi + 120
    for t in topics:
        a, b = topic_range(_fact_weight(items, t["id"]))
        lo, hi = lo + a, hi + b
    n_geo = len(_countries(items))
    if n_geo:
        a, b = geo_range(n_geo)
        lo, hi = lo + a, hi + b
    return lo, hi


def _has_snapshot(inp) -> bool:
    """Whether the post has a market snapshot block (it has report facts)."""
    return any("report_context" in (i.get("sections") or ()) for i in inp.items.values())


def build_prompt(market_name, report, inp, topics, sponsor, today=None, growth=None) -> str:
    linked = getattr(inp, "link_report", True)
    full_name = " ".join(str(market_name or report.name).split())
    bare = market_names.bare_name(full_name)
    shape, intro_tmpl, client_block, limit = _opening(inp, sponsor, report)
    if linked:
        link_rule = (f"Write it in the lead-in paragraph, inside the first {writer.LINK_WORDS} words of the post (in the first two "
                     f"sentences), exactly once as the link [[CMI_LINK:{report.name}]]. This is the market's first appearance in the post.")
    else:
        link_rule = (f"Write the market name in plain text in the lead-in paragraph, inside the first {writer.LINK_WORDS} words of the post "
                     "(in the first two sentences). The opening carries no link. No report is cited anywhere in the post: never write "
                     "'CMI's report', 'the report', 'the research' or 'according to a report' (state each fact plainly, as the market's "
                     "own fact), and name no research firm.")
    items = list(inp.items.values())
    report_facts = [i for i in items if "report_context" in (i.get("sections") or ()) and not i.get("historical")]
    growth_facts = [i for i in items if i.get("topic") == "why"]
    labels = list((growth or {}).get("reasons") or [])
    has_snapshot = _has_snapshot(inp)
    credit = ("given as CMI's own estimates (CMI is the subject and \"estimates\" is the verb for the market size; never write that "
              "a report values, states or shows them)") if linked else "stated plainly, with no report, firm or source named"
    credit += "; the size and the forecast are written in the present or future tense, never the past tense"
    facts_label = "CMI report facts" if linked else "Market facts"
    facts_ref = "the CMI report facts" if linked else "the market facts"
    backed = []
    for n, label in enumerate(labels, 1):
        if any("reason" not in g for g in growth_facts):
            backed.append((label, growth_facts))
            break
        own_g = [g for g in growth_facts if g.get("reason") == n]
        if own_g:
            backed.append((label, own_g))
    if growth_facts and backed:
        snapshot_rule = ("snapshot: {\"heading\", \"paragraphs\", \"facts\"}, 150-190 words in one or two paragraphs. First the market's size, "
                         "forecast and growth rate, from " + facts_ref + " only, " + credit + ". Then why the market is growing, only through "
                         "the growth reasons listed under FACTS: name each in a few words of your own and state its facts as the events and figures themselves, "
                         "as far as their source's words go. Never retell the report's own explanation of a reason, and never state how many "
                         "reasons there are.")
    else:
        snapshot_rule = ("snapshot: {\"heading\", \"paragraphs\", \"facts\"}, 100-130 words: the market's size, forecast and growth, "
                         "from " + facts_ref + " only, " + credit + ".")
    layout_snapshot = (
        snapshot_rule
        if has_snapshot else
        "snapshot: null. This post has no market figures, so it has no snapshot block and states no market size, forecast or growth figure.")
    shape_snapshot = ('  "snapshot": {"heading": "<heading>", "paragraphs": ["<paragraph>", "..."], "facts": ["<fact ids>"]},'
                      if has_snapshot else '  "snapshot": null,')
    facts_snapshot = (f"{facts_label} (for the snapshot block only; no other block uses them):\n{_fact_block(report_facts)}"
                      + ("\n\nGrowth reasons and the evidence for each (the snapshot only):\n"
                         + "\n\n".join(f"Growth reason: {l}\n{_fact_block(g)}" for l, g in backed)
                         if growth_facts and backed else "")
                      if has_snapshot else f"{facts_label}: none (this post states no market size, forecast or growth figure).")
    mode = writer.sponsor_mode(sponsor.text)
    lo, hi = body_total(inp, topics)

    countries = _countries(items)
    if countries:
        g_lo, g_hi = geo_range(len(countries))
        layout_countries = (
            f'countries: {{"heading", "paragraphs", "facts"}}, {g_lo}-{g_hi} words: how the market behaves differently in its major countries. '
            "One paragraph per country listed under COUNTRIES, in the given order, with the country named in its first sentence. Each paragraph "
            "states that country's facts, figures first, and then CMI's view of what sets the country apart from the others: why its market "
            "behaves as it does and what that means for the providers selling there. Compare the countries only through their own facts; a "
            "country's market size, growth or share is stated only when its facts give it. The heading names the market and says what differs between its countries.")
        shape_countries = '  "countries": {"heading": "<heading>", "paragraphs": ["<paragraph>", "..."], "facts": ["<fact ids>"]},'
        countries_block = "\n\nCOUNTRIES\n" + "\n\n".join(
            f"Country: {c}\n{_fact_block([i for i in items if i.get('topic') == 'geo' and i.get('country') == c])}" for c in countries)
    else:
        layout_countries = "countries: null. This post has no countries section."
        shape_countries = '  "countries": null,'
        countries_block = ""
    topic_blocks = []
    lt_by_topic = {lt.get("topic"): lt["keyword"] for lt in getattr(inp, "longtails", []) or []}
    for n, t in enumerate(topics, 1):
        phrases = [str(p) for p in (t.get("phrases") or [])]
        lt = lt_by_topic.get(t["id"])
        sec = keywords.planned_secondary(inp, t)
        skip = {sec, " ".join((lt or "").split())}
        own = [i for i in items if i.get("topic") == t["id"]]
        topic_blocks.append(
            f"TOPIC {n}\n"
            f"id: {t['id']}\n"
            f"topic: {t.get('topic', '')}\n"
            f"analyst question: {t.get('analyst_question', '')}\n"
            f"length: {topic_range(_fact_weight(own, t['id']))[0]}-{topic_range(_fact_weight(own, t['id']))[1]} words\n"
            f"main searched phrase (its secondary keyword): {sec or '(none)'}\n"
            f"long-tail keyword: {lt or '(none)'}\n"
            f"other searched phrases (context): {'; '.join([p for p in phrases if ' '.join(p.split()) not in skip][:4]) or '(none)'}\n"
            f"Facts for this topic:\n{_fact_block(own)}")
    ids = [t["id"] for t in topics]
    tmpl_topics = ",\n    ".join(
        f'{{"id": "{i}", "heading": "<heading>", "paragraphs": ["<paragraph>", "..."], "facts": ["<fact ids>"]}}' for i in ids)

    rules = prompt_rules.render(skip=("primary", "keyword_topic", "keyword_slot", "keyword_scope", "length", "figures", "analysis", "kp_names", "kp_repeat", "opinion"))
    return f"""Today's date is {today or date.today().isoformat()}.

TASK
Write a market research blog post for CMI (Coherent Market Insights) about the market "{report.name}". The post is built around the picked topics below. Each topic is a question that buyers of market research search for and that CMI's report and rival reports barely answer, so the post must answer each one with the evidence given.

LAYOUT (in this order), returned as JSON
1. title: {_title_rule(bare, full_name)} title_basis: the ids of 1-2 facts the title rests on, taken from the topics the title names.
2. intro: the opening paragraphs. Shape: {shape} The opening states no market figure. Length: {limit}.
   The market name: {link_rule}
   Retained text and client rules:
{client_block}
3. {layout_snapshot}
4. topics: one object per picked topic, in the given order: {{"id", "heading", "paragraphs", "facts"}}, each as long as the length its topic block gives, written in paragraphs of 40 to 100 words, so a section longer than 100 words has two or more paragraphs. The heading answers the reader's search: for about half of the topic headings (at least one) use a question as people search it; the others a short topic phrase. The section answers the analyst question with one claim, stated in its first two sentences and no more strongly than the topic's facts show. The rest of the section states the facts behind that claim, each as the event, figure or action itself and no further than its "shows" note, in the order that builds the case. Where facts differ in place, scale or date, keep them apart rather than adding them up into one trend; when they come from different countries, say what the difference between the countries means. CMI's view runs through the section, about 40% of its words (see CMI VIEW): after a fact or a pair of facts, say what they mean for the market, and close the section with CMI's judgement on where this subject is heading. Write it from the market's side, never as a buyer's guide: never explain how a product or service works and never advise a single buyer. Use only that topic's facts; {facts_ref} belong to the snapshot alone and the country facts to the countries block alone.
5. {layout_countries}
6. conclusion: {{"heading", "paragraphs"}}, 80-120 words, no digits, restates no figure. It is mostly CMI's view of where the market is heading and what that means for its providers and investors; its last sentence is a CMI analyst view.
7. faq_questions: one question per picked topic, in the topic order. Each asks what a reader of market research wants to know about that topic in this market: the demand or spending it creates and how fast that is changing, who buys and why, which companies lead or compete, how prices are moving, what regulation or technology is changing, or the outlook. Never how something works, how to do something, or what one buyer or provider does or should do. Word it the way people type a question into Google: plain words, no jargon or acronyms the public would not use, 6 to 14 words, naming the topic's subject, ending with a question mark. No two questions ask the same thing, none repeats a topic heading word for word, and the post you write must answer each one with its facts. Write the questions only, no answers.
"facts" lists the ids of the facts each block used. Total body: {lo}-{hi} words.

OUTPUT SHAPE
{{
  "title": "<title>",
  "title_basis": ["<fact ids>"],
  "intro": {intro_tmpl},
{shape_snapshot}
  "topics": [
    {tmpl_topics}
  ],
{shape_countries}
  "conclusion": {{"heading": "<heading>", "paragraphs": ["<paragraph>", "..."]}},
  "faq_questions": ["<question>", "..."]
}}

FACTS
{facts_snapshot}

TOPICS
{chr(10).join(chr(10) + b for b in topic_blocks).lstrip()}{countries_block}

{rules}
{_ACCURACY}
{_VIEW}
{_KEYWORDS}
"""


def _paras(block) -> list[str]:
    return [p for p in ((block or {}).get("paragraphs") or []) if isinstance(p, str) and p.strip()]


_CMI = r"(?P<name>CMI|Coherent Market Insights)(?:['’]s)?"
_WORK = r"(?:\s+(?:own|latest|market))*\s+(?:report|research|analysis|data)"
_CREDIT_RE = re.compile(
    rf"(?P<lead>\baccording to\s+){_CMI}(?:{_WORK}\b|(?=,))"
    rf"|(?:\bthe\s+(?=(?:CMI|Coherent Market Insights)(?:['’]s)?{_WORK}))?\b{_CMI.replace('<name>', '<subject>')}(?:{_WORK})?"
    r"\s+(?:values|sizes|puts|places|pegs|measures|assesses|shows|states|reports|finds|says|indicates|estimates|projects)\b",
    re.I)
_MARKER_RE = re.compile(r"(\[\[.*?\]\])")


def _estimates_credit(m: re.Match) -> str:
    return f"{m['lead'] or ''}{m['name'] or m['subject']} estimates"


def _credit_sentence(sentence: str) -> str:
    parts = _MARKER_RE.split(sentence)
    for k in range(0, len(parts), 2):
        parts[k], n = _CREDIT_RE.subn(_estimates_credit, parts[k], count=1)
        if n:
            break
    return "".join(parts)


def as_estimates(paragraphs: list[str], figures: list[str]) -> list[str]:
    """In sentences stating the size or forecast figure, CMI "estimates" it: the rolled-forward figures are not printed in the report."""
    if not figures:
        return list(paragraphs)
    has_figure = re.compile(r"(?<!\d)(?<!\d[.,])(?:" + "|".join(map(re.escape, figures)) + r")(?![.,]?\d)")
    out = []
    for p in paragraphs:
        pieces = re.split(f"({sentsplit.BOUNDARY})", p)
        out.append("".join(_credit_sentence(x) if has_figure.search(x) else x for x in pieces))
    return out


def _estimate_figures(inp) -> list[str]:
    found = []
    for i in inp.items.values():
        if i.get("kind") in ("size", "forecast"):
            value = re.sub(r"\([^)]*\)", "", str(i.get("text") or "").partition(":")[2])
            m = re.search(r"\d+(?:,\d+)*(?:\.\d+)?", value)
            if m:
                found.append(m.group())
    return found


TITLE_FIX_SYSTEM = ("You write the title of a market research blog post for Coherent Market Insights (CMI). "
                    "You return JSON only, in exactly the shape the prompt gives.")


def retitle(title: str, basis: list, market_name: str, inp, topics: list[dict], logger) -> tuple[str, list]:
    """One title-only call when the post's title fails the hard title checks; the new title is kept only when it has fewer hard problems."""
    from topic_gap import checks as topic_checks
    known = set(inp.items.keys())
    hard, _ = topic_checks.title_problems(title, market_name, basis, known)
    if not hard:
        return title, basis
    full_name = " ".join(str(market_name).split())
    bare = market_names.bare_name(full_name)
    items = list(inp.items.values())
    blocks = []
    for n, t in enumerate(topics, 1):
        own = [i for i in items if i.get("topic") == t["id"]]
        blocks.append(f"TOPIC {n}\ntopic: {t.get('topic', '')}\nmain searched phrase: {keywords.planned_secondary(inp, t) or '(none)'}\n"
                      f"Facts for this topic:\n{_fact_block(own)}")
    prompt = (f"The market: {full_name}\n\nThe post's current title fails these checks:\n- " + "\n- ".join(hard) +
              f"\nCurrent title: {title}\n\nWrite a new title. The title: {_title_rule(bare, full_name)}\n"
              "title_basis: the ids of 1-2 facts the title rests on, taken from the topics the title names.\n\n"
              "PICKED TOPICS\n" + "\n\n".join(blocks) +
              '\n\nOUTPUT SHAPE\n{"title": "<title>", "title_basis": ["<fact ids>"]}')
    try:
        out = llm.chat_json(TITLE_FIX_SYSTEM, prompt, temperature=0.3, call_name="retitle_topics", logger=logger, max_tokens=2000)
    except Exception as e:
        logger.warning(f"[retitle] title call failed ({e}); the original title is kept")
        return title, basis
    new = writer._plain(str((out or {}).get("title") or ""))
    nb = (out or {}).get("title_basis") or []
    nb = [nb] if isinstance(nb, str) else list(nb)
    new_hard, _ = topic_checks.title_problems(new, market_name, nb, known)
    if len(new_hard) < len(hard):
        logger.info(f"[retitle] {title!r} -> {new!r} (was: {'; '.join(hard)})")
        return new, nb
    logger.warning(f"[retitle] the new title {new!r} is no better ({'; '.join(new_hard)}); the original is kept")
    return title, basis


def run_write(market_name, report, inp, topics, sponsor, logger, growth=None, article_text: str = "") -> dict:
    prompt = build_prompt(market_name, report, inp, topics, sponsor, growth=growth)
    has_snapshot = _has_snapshot(inp)
    try:
        written = llm.chat_json(WRITE_TOPIC_SYSTEM, prompt, temperature=0.3, call_name="write_topics", logger=logger,
                                max_tokens=100000 if config.WRITE_REASONING_EFFORT else 9000,
                                reasoning_effort=config.WRITE_REASONING_EFFORT,
                                timeout_s=config.WRITE_THINK_TIMEOUT_S if config.WRITE_REASONING_EFFORT else None,
                                retry_timeouts=not config.WRITE_REASONING_EFFORT)
    except llm.LLMTimeout:
        if not config.WRITE_REASONING_EFFORT:
            raise
        logger.warning(f"[write_topics] the thinking write took over {config.WRITE_THINK_TIMEOUT_S:.0f}s; it is asked again with thinking off")
        written = llm.chat_json(WRITE_TOPIC_SYSTEM, prompt, temperature=0.3, call_name="write_topics_nothink", logger=logger,
                                max_tokens=9000)
    sections: list[dict] = []
    used: dict[str, list] = {}

    def add(label, heading, sop, paragraphs, facts=None):
        if not paragraphs:
            logger.warning(f"[write_topics] the writer left {label} empty; it is skipped")
            return
        sections.append({"heading": str(heading or "").strip(), "sop": sop, "paragraphs": paragraphs})
        if facts is not None:
            used[label] = list(facts or [])

    intro = written.get("intro") or []
    intro = [intro] if isinstance(intro, str) else [p for p in intro if isinstance(p, str) and p.strip()]
    add("intro", "", [], intro)
    snap = written.get("snapshot")
    snap = snap if isinstance(snap, dict) else {}
    if not has_snapshot:
        logger.info("[write_topics] no snapshot block (no report facts)")
    else:
        paragraphs = _paras(snap)
        if getattr(inp, "link_report", True):
            fixed = as_estimates(paragraphs, _estimate_figures(inp))
            if fixed != paragraphs:
                logger.info("[write_topics] snapshot: the size/forecast figures are now given as CMI's estimates")
            paragraphs = fixed
        add("snapshot", snap.get("heading"), ["report_context"], paragraphs, snap.get("facts"))
    by_id = {str(b.get("id")): b for b in (written.get("topics") or []) if isinstance(b, dict)}
    for t in topics:
        b = by_id.get(str(t["id"])) or {}
        add(str(t["id"]), b.get("heading"), ["topic", t["id"]], _paras(b), b.get("facts"))
    if _countries(list(inp.items.values())):
        geo_b = written.get("countries")
        geo_b = geo_b if isinstance(geo_b, dict) else {}
        add("geo", geo_b.get("heading"), ["topic", "geo"], _paras(geo_b), geo_b.get("facts"))
    con = written.get("conclusion")
    con = con if isinstance(con, dict) else {}
    add("conclusion", con.get("heading"), ["conclusion"], _paras(con))

    sections = writer.strip_meta_sentences(sections, logger)
    sections = writer.strip_reported_tells(sections, logger)
    sections = writer.strip_outside_sources(sections, inp, logger)
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    if client_list:
        sections = clients.normalize_tokens(sections, client_list, logger)
        allowed_text = clients.original_text(client_list)
    else:
        sections = writer.repair_sponsor_placement(sections, logger, sponsor.text)
        allowed_text = sponsor.text
    sections = writer.strip_untraced_figures(sections, inp, allowed_text, logger)
    sections = writer.strip_repeat_figures(sections, inp, logger)
    sections = writer.strip_reader_filler(sections, logger)
    sections = writer.fix_pointing_determiners(sections, logger)
    sections = writer.join_bare_pointers(sections, logger)
    if not client_list and writer._sponsor_location_problem(sections):
        logger.warning("[write_topics] inserting the sponsor placeholder as intro paragraph 2 so the paid link is not lost")
        sections = writer._force_sponsor_placeholder(sections)

    from topic_gap import verify
    src = verify.sources_text(inp, article_text)
    sections = verify.fix_expansions(sections, src, logger)
    sections = verify.verify_post(sections, inp, article_text, logger)

    raw_q = written.get("faq_questions") or []
    kept: list[str] = []
    seen: set[str] = set()
    for q in raw_q if isinstance(raw_q, list) else []:
        if not isinstance(q, str) or not q.strip():
            continue
        q = " ".join(q.split())
        if not q.endswith("?"):
            q += "?"
        if q.lower() in seen:
            continue
        seen.add(q.lower())
        kept.append(q)
    faq = [{"question": q, "answer": "", "id": f"F{i}", "intent": "topic"} for i, q in enumerate(kept, 1)]
    basis = written.get("title_basis") or []
    basis = [basis] if isinstance(basis, str) else list(basis)
    title, basis = retitle(writer._plain(str(written.get("title") or "")), basis,
                           getattr(inp, "market_name", "") or report.name, inp, topics, logger)
    return {"raw": written, "title": title, "title_basis": basis,
            "sections": sections, "faq": faq, "facts_used": used}


FAQ_ANSWER_SYSTEM = ("You are an editor at Coherent Market Insights (CMI) answering reader questions about one market blog post. "
                     "You answer only from the post's own text. You return JSON only.")


def answer_faq(market_name: str, sections: list[dict], faq: list[dict], logger) -> list[dict]:
    """Answer the FAQ questions from the finished post text alone; a question the post does not answer is dropped."""
    if not faq:
        return []
    import faqs

    def clean(p: str) -> str:
        return clients.plain(str(p).replace(prompts.SPONSOR_TOKEN, " "))

    parts, all_paras = [], []
    for sec in sections:
        if (sec.get("heading") or "").strip():
            parts.append(f"## {sec['heading'].strip()}")
        for p in sec.get("paragraphs") or []:
            c = clean(p)
            parts.append(c)
            all_paras.append(c)
    post_text = "\n\n".join(parts)
    draft_text = " ".join(all_paras)
    numbered = "\n".join(f"{n}. {q['question']}" for n, q in enumerate(faq, 1))
    lang = prompt_rules.render(groups=("LANGUAGE",), only=("voice", "grammar", "continuity", "active", "filler", "sentences"))
    prompt = f"""TASK
Answer each question below using only the blog post given.

INPUT
THE MARKET: {market_name}

THE POST:
{post_text}

QUESTIONS:
{numbered}

RULES
1. Answer in the first words, in one or two sentences, 40 to 60 words in all.
2. Use only what the post says: no figure, year, company or claim the post does not state.
3. Write in your own words: never reuse a run of eight or more words from the post; figures and names are copied exactly.
4. The first sentence names its subject in full (the market or the topic) and never opens with "This", "That", "It", "Its" or "These".
5. Name no research firm or outside source and never write "according to".
6. If the post does not answer a question, leave its answer empty.

{lang}

OUTPUT
{{"faq": [{{"question": "<the question, word for word as given>", "answer": "<answer>"}}]}}
"""
    try:
        data = llm.chat_json(FAQ_ANSWER_SYSTEM, prompt, temperature=0.3, call_name="faq_answers", logger=logger, max_tokens=4000)
    except llm.LLMError:
        logger.warning("[faq] the answer call failed; the FAQ is left out", exc_info=True)
        return []
    items = [e for e in (data.get("faq") or []) if isinstance(e, dict)] if isinstance(data, dict) else []
    by_text = {" ".join(str(e.get("question") or "").split()): e for e in items}

    def wrap(fn, answer):
        res = fn([{"sop": [], "paragraphs": [answer]}], logging.getLogger("faq"))
        return res[0]["paragraphs"][0] if res else answer

    out = []
    for pos, item in enumerate(faq):
        e = by_text.get(" ".join(item["question"].split()))
        if e is None and pos < len(items):
            e = items[pos]
        answer = writer._plain(str((e or {}).get("answer") or "")).strip()
        if answer:
            answer = faqs.strip_unsupported({"id": item["id"], "question": item["question"]}, [], writer._plain(answer), draft_text, logger)
        if answer:
            answer = wrap(writer.fix_pointing_determiners, answer)
            answer = wrap(writer.join_bare_pointers, answer)
            answer = wrap(writer.strip_reader_filler, answer)
            res = writer.strip_meta_sentences([{"sop": [], "paragraphs": [answer]}], logging.getLogger("faq"))
            answer = res[0]["paragraphs"][0] if res else ""
            answer = faqs._trim_answer(answer, logger, drop_dated=False)
        if not answer:
            logger.info(f"[faq] {item['id']}: the post does not answer {item['question']!r}; dropped")
            continue
        out.append({"question": item["question"], "answer": answer, "id": item["id"], "intent": item.get("intent", "topic")})
    logger.info(f"[faq] {len(out)} of {len(faq)} questions answered from the post")
    return out
