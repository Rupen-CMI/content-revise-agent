"""The instruction library for the generation prompts (PLAN, WRITE, FAQ answers).

Every instruction lives here ONCE, in the group it belongs to; a prompt picks the groups (and, for the FAQ, the individual rules) it
needs and prints them under a labelled heading. Before this module the same instruction was stated in several places inside one prompt
(the write prompt told the model about keywords 55 times, repeated one 70-word keyword paragraph under every section, and spread
"do not repeat" over 24 places), and the rules sat after all the data. Scattered, partly overlapping instructions are what the model
follows unevenly; one statement per rule, grouped by topic, in a fixed order, is the fix.

The groups, in the order a prompt prints them:
  PRECEDENCE         what wins when two instructions pull against each other
  FACTS AND SOURCES  what may be stated, how a source is credited, how a figure is written
  NO REPEATS         one piece of evidence appears once in the whole article
  ANALYSIS           what a fact is made to mean, and the one opinion
  LANGUAGE           register, sentences, grammar, continuity
  KEYWORDS           the primary keyword, secondary keywords, long-tail phrases
  LENGTH AND FLOW    word budgets, paragraph size, how sections follow one another

A rule is a short title and a text; a prompt that needs a rule in a different strength (the FAQ) takes the id of the rule, not a copy
of its words. Rule texts may carry {placeholders} that the prompt's own .format fills (only {total_words} here). Pure; no model call."""

import polarity

# The flagged vocabulary, built from polarity.py (the single source of truth) so the prompt and the code check never drift apart.
_NEGATIVE_VOCAB = (
    "Never use any word beginning with: " + ", ".join(polarity.NEGATIVE_STEMS) + ". "
    "Never use these words or phrases: " + ", ".join(polarity.NEGATIVE_WORDS) + ".").replace("{", "{{").replace("}", "}}")

# ------------------------------------------------------------------------------------------------ the rules
# id -> (group, title, text)
_RULES: dict[str, tuple[str, str, str]] = {
    # ---- PRECEDENCE
    "precedence": ("PRECEDENCE", "PRECEDENCE", (
        "When two rules conflict, the earlier wins: (1) facts and sources; (2) required items (REQUIRED figures, links and keywords, given "
        "headings, the section shape); (3) no repeats; (4) language; (5) optional keywords and terms; (6) length. A required figure is "
        "never dropped to meet a budget. A sentence is never broken to fit a keyword.")),

    # ---- FACTS AND SOURCES
    "facts_only": ("FACTS AND SOURCES", "Only listed facts", (
        "State only the facts listed for a section. Never add a figure, company detail or claim that no listed fact supports. A section "
        "with few facts stays short. The \"Purpose\" line and the transition's \"It must do\" line are notes on what the reader learns: never a source of facts and never text to copy; write those ideas in your own sentences. Never mention the "
        "writing process or its material (\"the facts\", \"the evidence\", \"the sources\", \"the plan\", what a fact shows, what is missing or not found). Leave out what you cannot support, silently.")),
    "credit": ("FACTS AND SOURCES", "SOURCE POLICY", (
        "Name CMI (\"CMI\", never \"CMI's report\") only for facts marked (CMI report). Name a public regulatory or official-statistics body "
        "only for a fact marked \"source to name: <name>\", and only that name. Name no other source: no outlet, news site, research firm, "
        "association, consultancy, data provider, website or survey brand. Never write \"according to\", \"reported by\", \"data from\" "
        "or \"a ... survey\" with an outside name. A company or body may appear as the actor of its own development; that is not naming a source. Date a news item by when its fact says the event happened.A fact with no named source is stated plainly "
        "as a fact about the market and never credited to CMI. Never give a fact an actor it does not list. Never write \"reported\", \"reportedly\", "
        "\"as reported\" or \"according to reports\", even with no name: state the development itself. Never frame a fact as what a company or body said, stated, reported or announced: state what happened or what it did.")),
    "figures": ("FACTS AND SOURCES", "FIGURE POLICY", (
        "Every figure comes from a listed fact, with its unit and year or period, and the sentence says what it measures. At most two "
        "figures per sentence. A dated event keeps its month and year. Call something recent, new or current only if it is within 12 "
        "months of today's date. A fact marked historical keeps its year and is never presented as current. A fact's \"detail\" line is "
        "optional: use at most one specific from it, and only if the budget allows. Never calculate or describe multiples, ratios, differences or "
        "percentage changes between figures; state each figure as listed.")),
    "own_words": ("FACTS AND SOURCES", "COPY POLICY", (
        "Copy exactly, never reworded: figures (numbers, units, currencies, percentages, years, periods); proper names (companies, "
        "products, people, regulators, places, programmes); the market name; segment and category names; given headings; linked words; "
        "the words of an assigned keyword (their order and form may change). Write everything else in your own words and sentence "
        "shapes. Never reuse a run of 8 or more consecutive words from a fact, the report or the guest article; names, figures and "
        "category lists do not count toward that run. A fact written as a full statement (a driver, an opportunity, a company note) is "
        "research wording: restate its meaning in new words and keep only its figures and names. A figure stated \"exactly\" means its "
        "figure, unit, year and scope are unchanged, never that its sentence is copied. Name at most six companies in any section, "
        "chosen for relevance and ordered your own way.")),
    "kp_names": ("FACTS AND SOURCES", "COPY POLICY", (
        "The key_players section is the exception to the six-company limit: it names every listed company.")),

    # ---- NO REPEATS
    "no_repeats": ("NO REPEATS", "NO-REPEAT POLICY", (
        "State each listed fact once in the whole post, in the section that lists it. Later sections may point back in a few words "
        "and add new reasoning, without restating the figure, name or finding. A figure appears once in "
        "the whole post, the conclusion included. The sub-segment analysis adds what the segmentation list does not say.")),
    "kp_repeat": ("NO REPEATS", "NO-REPEAT POLICY", (
        "Exception: the key_players section names every listed company, including companies whose development another section told "
        "(name only, never the development again).")),
    "phrase_once": ("NO REPEATS", "Signature phrases", (
        "Never open two sentences in the post with the same words.")),

    # ---- ANALYSIS
    "analysis": ("ANALYSIS", "Analysis after a fact", (
        "After a fact, say what it means for this market: the demand it creates, who benefits, how buyers or the value chain shift, what "
        "providers or buyers can do. Phrase it as inference drawn from the fact. Add no figure, name, date, study, "
        "ranking or cross-market comparison that no listed fact states. Never describe what a source covers or omits. This is how a "
        "section with few facts still reads as full.")),
    "positive": ("ANALYSIS", "POSITIVE POLICY", (
        "Interpretation points in the market's favour: demand, opportunity, adoption, advantage. " + _NEGATIVE_VOCAB + " These words "
        "are banned even inside a positive sentence: say the favourable outcome directly. When a listed fact itself "
        "contains one of them, state only its favourable side in other words, or leave that part out. A scope limit a fact states (a "
        "pilot, a sample size, one region) is kept as neutral scope, never framed as a weakness. Never reverse what a fact shows to make it favourable: leave such a fact out.")),
    "specificity": ("ANALYSIS", "Specificity", (
        "Write about this market, not the wider industry. Name the segment, buyer type or service line in the facts' own terms. Rewrite "
        "any sentence that would fit an article on the wider industry.")),
    "opinion": ("ANALYSIS", "CMI analyst opinion", (
        "Write one or two analyst-opinion sentences in the whole post; the conclusion's last sentence is always one. Attribute by role "
        "(\"a CMI analyst\", \"CMI's research team\"), never by name or quotation marks. It is a debatable judgement built only from "
        "facts already in the post, with no new fact. Both sides of any contrast in it are of the same kind, or the contrast is dropped.")),

    # ---- LANGUAGE
    "voice": ("LANGUAGE", "Voice and register", (
        "Write in formal market-research language, third person, consistent throughout. Use precise, specific verbs; market actors (providers, buyers, regulators, institutions) are the subjects. "
        "No contractions, slang, hype, calls to action or \"you\". Use sector terms correctly. Spell out an abbreviation only when a listed fact or the report spells it out; otherwise write it as given. "
        "Where a fact gives no figure, stay qualitative but exact: name the segment, buyer or mechanism; avoid big, huge, boom, a lot, "
        "very, \"a major shift\", \"significant growth\", \"plays a key role\". A bullet is one or two complete sentences.")),
    "sentences": ("LANGUAGE", "Sentence length", (
        "Average about 18 words per sentence; most run 12 to 24; at most one in ten passes 30; none passes 38. One main idea per "
        "sentence; put a fact's supporting detail in the next sentence. Vary length; avoid runs of fragments.")),
    "grammar": ("LANGUAGE", "Grammar", (
        "Every sentence is complete, with a subject and a finite verb in agreement. Keep tense consistent within a paragraph: present for "
        "the market now, past with a date for reported events. List items are parallel. No dangling modifiers: the subject must be the "
        "thing an opening phrase describes. A comparison names both sides in full, of the same kind. Write units and currency one way. "
        "Start every sentence with a capital letter, even before a lower-case company name.")),
    "continuity": ("LANGUAGE", "Continuity", (
        "Each sentence builds on the previous one or two. Never open a sentence with a pointing word (\"this\", \"that\", \"these\", "
        "\"those\", \"such\") or with \"it\" or \"they\" followed by a verb such as means, shows or suggests: open with the noun "
        "itself, named again. Inside a sentence, use a term, company, figure, abbreviation or pointing word only if its referent "
        "appeared in the previous two sentences or the heading; otherwise name it again. Open a paragraph with its claim.")),
    "active": ("LANGUAGE", "Active voice", (
        "Make the actor the subject with a concrete verb. Use the passive only when the actor is unknown or unimportant (at most one "
        "sentence in six). Name a firm, institution or group as the actor, not an abstract noun.")),
    "filler": ("LANGUAGE", "No filler", (
        "Every clause carries information. No sentence exists only to praise or summarise; no trailing clause "
        "explains why a sentence was written; no stacked synonyms or vague intensifiers. Never label a rate's pace (\"modest\", "
        "\"rapid\", \"steady\", \"strong\"): the figure says it. A list lead-in states the division plainly (who divides what, into how "
        "many parts) and nothing about its purpose.")),

    # ---- KEYWORDS
    "primary": ("KEYWORDS", "Primary keyword", (
        "Write the full market name exactly as given, once in every market section (the conclusion included) and never twice in one "
        "paragraph; the sentence carrying a section's secondary keyword may be that use. Elsewhere say \"the market\", \"this market\" or "
        "\"it\". It is plain text except the link in the opening. The market is an industry category: never call it a product, software "
        "or a company.")),
    "keyword_topic": ("KEYWORDS", "How an assigned keyword is used", (
        "For a REQUIRED secondary keyword or long-tail phrase, put every content word of it in ONE sentence of its section, in any order "
        "and grammatical form, with no synonym and no dropped word and with your own words between them. The sentence carrying a "
        "secondary keyword also carries the market name's words (without \"Market\") and the word \"market\". Write acronyms and proper "
        "nouns in their normal capitals. Terms the plan does not require may be covered by meaning.")),
    "keyword_slot": ("KEYWORDS", "Where an assigned keyword sits", (
        "Put a keyword only in an ordinary slot: an object of a verb or preposition, or a subject whose head noun is one of its nouns. "
        "Never make it the subject of a sentence about itself, a label, a row of topic words, or a phrase after a colon or comma. In a "
        "lead-in plus bullets section, the keyword goes in the lead-in; the bullets hold the listed facts only.")),
    "keyword_scope": ("KEYWORDS", "Each keyword belongs to its own section", (
        "A secondary keyword's words sit in one paragraph of its own section only. Elsewhere say the idea in other words. A paragraph "
        "never hosts two sections' keywords. Use optional related terms only where a sentence you would write anyway takes them.")),

    # ---- LENGTH AND FLOW
    "length": ("LENGTH AND FLOW", "LENGTH POLICY", (
        "The post totals at most {total_words} words and at least nine tenths of that. Land each block or section between 90% and 100% "
        "of its budget; a section with too few facts may land short rather than invent. A word range inside a shape is that block's "
        "budget. If a section lists more facts than its budget holds, state the strongest in full and give the rest a clause or omit "
        "them. Paragraphs run 40 to 100 words unless the shape gives its own length.")),
    "flow": ("LENGTH AND FLOW", "Flow", (
        "Each section's first sentence picks up from the section before. Keep the guest article's context in the opening; a market "
        "section uses a guest point only if it lists one, in one sentence.")),
    "no_roadmap": ("LENGTH AND FLOW", "The post never announces itself", (
        "Never say what later sections cover or what the article will do (\"The sections that follow...\", \"This article examines...\"). "
        "A block ends when its content ends; the next block opens with its own content. The transition leads into the market by saying "
        "what the market is and why it belongs with the opening.")),
}

GROUP_ORDER = ("PRECEDENCE", "FACTS AND SOURCES", "NO REPEATS", "ANALYSIS", "LANGUAGE", "KEYWORDS", "LENGTH AND FLOW")


def rule(rule_id: str) -> str:
    """The text of one rule."""
    return _RULES[rule_id][2]


def render(groups=GROUP_ORDER, only: tuple[str, ...] = (), skip: tuple[str, ...] = (), heading_prefix: str = "RULES") -> str:
    """The rules of the given groups as labelled sections, each rule numbered inside its group, in the library's order. `only` keeps just
    those rule ids (a prompt that needs a smaller set, such as the FAQ); `skip` leaves ids out."""
    out: list[str] = []
    for group in groups:
        rows = [(rid, title, text) for rid, (g, title, text) in _RULES.items()
                if g == group and (not only or rid in only) and rid not in skip]
        if not rows:
            continue
        out.append(f"{heading_prefix}: {group}")
        for n, (_, title, text) in enumerate(rows, 1):
            out.append(f"{n}. {title}. {text}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def ids(group: str) -> list[str]:
    return [rid for rid, (g, _, _) in _RULES.items() if g == group]
