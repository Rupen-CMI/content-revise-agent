import re
from dataclasses import dataclass
from datetime import date

import market_names
import sentsplit
import subheads
import freshness
from prompts import CMI_LINK_PATTERN, FAQ_ANSWER_MAX_WORDS, SPONSOR_TOKEN

# A sentence that gives a view in the voice of a CMI analyst ("A CMI analyst expects...", "An analyst at CMI believes...",
# "CMI's research team suggests..."). The post carries one or two of them, no more.
_CMI_NAME = r"(?:CMI|Coherent Market Insights)"
_CMI_OPINION_RE = re.compile(
    r"\b(?:an?|one)\s+(?:senior |lead |market |industry )?(?:analyst|expert|researcher|strategist)s?\s+(?:at|from|with)\s+" + _CMI_NAME + r"\b"
    r"|\banalysts?\s+(?:at|from|with)\s+" + _CMI_NAME + r"\b"
    r"|\b" + _CMI_NAME + r"(?:'s|\u2019s)?\s+(?:senior |lead |market )?(?:analysts?|experts?|researchers?|research team|analyst team)\b",
    re.IGNORECASE,
)
CMI_OPINIONS_MIN, CMI_OPINIONS_MAX = 1, 2


def count_cmi_opinions(paragraphs: list[str]) -> int:
    """Sentences that attribute a view to a CMI analyst/expert/research team."""
    n = 0
    for p in paragraphs:
        for sentence in sentsplit.split(p):
            if _CMI_OPINION_RE.search(sentence):
                n += 1
    return n


_FIGURE = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|percent|bn\b|billion|mn\b|million|tn\b|trillion)", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")

# A secondary keyword's words are not frozen in ORDER ("wealth management platform market size" may
# become "the size of the Wealth Management Platform Market" for natural, non-repetitive prose), but
# every one of its own words must still appear — the writer may REORDER, not substitute a synonym or
# paraphrase. So "used" is judged by whether every content word of the phrase appears close together
# in the text, in any order and any inflection — not by an exact substring match (which would force
# the same rigid wording every time it's used), and not by a looser "same idea" match either (which
# was tried and let the model swap "segmentation" for "axes", "size" for "how big", defeating the
# keyword's actual SEO purpose).
_KEYWORD_STOPWORDS = frozenset({
    "the", "a", "an", "of", "in", "for", "and", "is", "to", "this", "that", "its", "on", "at", "as",
})
_KEYWORD_MATCH_WINDOW = 8  # base window; scaled up for longer phrases, see count_keyword_uses


def _keyword_content_words(phrase: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", phrase.lower()) if w not in _KEYWORD_STOPWORDS]


def _stem(word: str) -> str:
    """Light inflection-folding (plural/verb endings only) — not a real stemmer, just enough to
    match "segments"/"segment" or "sized"/"sizing" without a dependency. A trailing silent "e" is
    then also stripped (see below) so a base word and its suffixed forms always land on the same
    stem regardless of whether the base itself ends in "e" ("size") or not ("box") — stemming
    "sizes" to "siz" while "size" stays "size" would otherwise leave the two never matching as the
    same keyword concept, which is what originally happened here."""
    for suf, repl in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suf) and len(word) - len(suf) + len(repl) >= 3:
            word = word[: -len(suf)] + repl
            break
    if word.endswith("e") and len(word) >= 4:
        word = word[:-1]
    return word


def word_stem(word: str) -> str:
    """Derivational fold alongside _stem's inflection fold: strips (lowercased, longest suffix
    first while the remaining stem keeps at least four letters — a strip that would cut below
    that is skipped and the next shorter suffix applies) the suffixes that turn a base word into
    its nominal/participial forms, so a keyword's -ation noun and the sentence's verb or plural
    form land on the same stem ("segmentation", "segments", "segmented" and "segment" all fold
    to "segment"). A word no suffix applies to keeps its shape ("regional"), so unrelated words
    that merely share a prefix never collapse into one — no special cases for any word family.
    Read as an ADDITIONAL way for keyword_words_in_sentence to match; the existing _stem
    behaviour is untouched."""
    word = word.lower().strip()
    for suf in ("ations", "ation", "ments", "ment", "ings", "ing", "ions", "ion", "ied", "ies", "ed", "es", "s", "ly"):
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[:-len(suf)]
    return word


def count_keyword_uses(text: str, phrase: str, window: int | None = None) -> int:
    """How many times `phrase`'s meaning appears in `text`: every content word of the phrase
    (stemmed) must appear within a window of `window` words of each other, in any order. Matches
    are non-overlapping (each word position counts toward at most one use), so a paragraph that
    uses the same keyword twice over counts as 2, not more. The window scales with the phrase's own
    length (base + 2 per content word) — a short phrase like "market size" needs little slack, but
    a longer one like "<market> market competitive landscape" (6 content words) needs more room for
    the connecting words a natural rewording inserts between its parts."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    stems = [_stem(w) for w in words]
    target = {_stem(w) for w in _keyword_content_words(phrase)}
    if not target:
        return 0
    if window is None:
        window = _KEYWORD_MATCH_WINDOW + 2 * max(0, len(target) - 2)
    n = len(words)
    count = 0
    i = 0
    while i < n:
        seen: set[str] = set()
        matched_end = None
        for j in range(i, min(i + window, n)):
            if stems[j] in target:
                seen.add(stems[j])
            if seen == target:
                matched_end = j
                break
        if matched_end is not None:
            count += 1
            i = matched_end + 1
        else:
            i += 1
    return count


def keyword_used(text: str, phrase: str, window: int | None = None) -> bool:
    return count_keyword_uses(text, phrase, window) > 0


def _market_name_in_text(text: str, market_name: str) -> bool:
    """The market's own content words all appear somewhere in `text` — the same market-side gate
    secondary_keyword_in_paragraph uses, kept here for a plain "the market name is missing" verdict."""
    stems = {_stem(w) for w in re.findall(r"[a-z0-9']+", text.lower())}
    words = _keyword_content_words(market_name)
    return bool(words) and all(_stem(w) in stems for w in words)


def secondary_keyword_in_paragraph(paragraph_text: str, market_name: str, suffix: str,
                                   use_stems: bool = True) -> bool:
    """A secondary keyword is built as "<market core> market <suffix>" (e.g. "Wealth Management
    Platform Market size"). count_keyword_uses' fixed word-window (~12-14 words for a keyword this
    long) is too narrow for how real analysis writing actually reads: a paragraph often names the
    market once, then discusses several sentences' worth of its drivers/share/competitive landscape
    without repeating the market name in every single sentence — exactly the natural variation the
    REORDER rule in WRITE_USER is trying to produce, not a miss. This checks the market's own words
    and the suffix's own words each appear SOMEWHERE in the paragraph (not clustered together),
    which is the right-sized unit: still ties the concept to this market (not a bare "the
    competitive landscape" that could belong to any industry), but doesn't demand the market's full
    name repeat inside every sentence that touches one of its secondary concepts."""
    low = paragraph_text.lower()
    market_words = _keyword_content_words(market_name)
    suffix_words = _keyword_content_words(suffix)
    if not market_words or not suffix_words:
        return False
    text_stems = {_stem(w) for w in re.findall(r"[a-z0-9']+", low)}
    market_ok = all(_stem(w) in text_stems for w in market_words)
    if not market_ok:
        return False
    # The suffix's non-market words: the paragraph-anywhere presence test stays (its strictness is the
    # anchor rule's own standard and must not change), and keyword_words_in_sentence's loose verdict is
    # accepted on top of it — a keyword whose content words all sit in one sentence, in any order and any
    # natural inflection with ordinary words between them, is a use however the sentence was reworded.
    # use_stems also gates the derivational word_stem fold below (off for the stuffing count, on by default).
    if keyword_words_in_sentence(paragraph_text, suffix, use_stems=use_stems) is not None:
        return True
    return all(_stem(w) in text_stems for w in suffix_words)


def secondary_keyword_spans_in_paragraph(paragraph_text: str, market_name: str, suffix: str) -> list[tuple[int, int]]:
    """Like secondary_keyword_in_paragraph, but returns the character span(s) of the SUFFIX word's
    own occurrence(s) in the paragraph (for UI highlighting) rather than just a yes/no — only
    returns spans at all if the market's own words are ALSO present somewhere in the paragraph
    (same gate as secondary_keyword_in_paragraph), so a bare suffix word that isn't actually tied
    to this market anywhere nearby is never highlighted as if it were a confirmed keyword use."""
    low = paragraph_text.lower()
    market_words = _keyword_content_words(market_name)
    suffix_words = _keyword_content_words(suffix)
    if not market_words or not suffix_words:
        return []
    tokens = list(re.finditer(r"[a-z0-9']+", low))
    stems = [_stem(m.group(0)) for m in tokens]
    text_stems = set(stems)
    if not all(_stem(w) in text_stems for w in market_words):
        return []
    target = {_stem(w) for w in suffix_words}
    if not target.issubset(text_stems):
        return []
    window = _KEYWORD_MATCH_WINDOW + 2 * max(0, len(target) - 2)
    return find_keyword_spans(paragraph_text, suffix, window=window)


def secondary_keyword_loose_spans(paragraph_text: str, market_name: str, suffix: str) -> list[tuple[int, int]]:
    """UI-highlight fallback when the strict span match above finds nothing: same gate as
    secondary_keyword_in_paragraph (the market's own words must be present somewhere in the paragraph —
    the anchor rule is unchanged), then instead of find_keyword_spans' one-stretch window the loose
    matcher keyword_words_in_sentence supplies EACH content word's own span in the one sentence where the
    suffix's words all appear, in any order and any inflection, so the highlight shows the same loose use
    the coverage check credits. Returns [] when the strict match still holds elsewhere (the caller runs it
    only after the strict finder came up empty) or when the paragraph doesn't clear the gate."""
    if not secondary_keyword_in_paragraph(paragraph_text, market_name, suffix):
        return []
    return keyword_words_in_sentence(paragraph_text, suffix) or []


def phrase_partially_named(text: str, phrase: str, min_fraction: float = 0.5) -> bool:
    """True if at least `min_fraction` of `phrase`'s own content words (stemmed) appear close
    together in `text`, without requiring every single one — used where a shorter, equally
    specific stand-in should count as naming the same thing (e.g. "customer data" standing in for
    "customer data management systems"), unlike count_keyword_uses/keyword_used which require all
    of a secondary keyword's content words since those are judged as a single SEO phrase."""
    content_words = _keyword_content_words(phrase)
    if not content_words:
        return False
    need = max(1, round(len(content_words) * min_fraction))
    window = _KEYWORD_MATCH_WINDOW + 2 * max(0, len(content_words) - 2)
    return count_keyword_uses(text, " ".join(content_words[:need]), window=window) > 0


def find_keyword_spans(text: str, phrase: str, window: int | None = None) -> list[tuple[int, int]]:
    """Same concept-matching algorithm as count_keyword_uses, but returns each match's own
    (start_char, end_char) span in `text` — from its first matched content word to its last —
    instead of just a count. Used to highlight a reworded keyword's actual words in the UI, since
    the keyword is a concept the writer may reorder/reword freely (see module docstring above), so
    a literal substring search for the phrase would miss almost every real use."""
    tokens = list(re.finditer(r"[a-z0-9']+", text.lower()))
    stems = [_stem(m.group(0)) for m in tokens]
    target = {_stem(w) for w in _keyword_content_words(phrase)}
    if not target:
        return []
    if window is None:
        window = _KEYWORD_MATCH_WINDOW + 2 * max(0, len(target) - 2)
    n = len(tokens)
    spans: list[tuple[int, int]] = []
    i = 0
    while i < n:
        seen: set[str] = set()
        first_idx = None
        matched_end = None
        for j in range(i, min(i + window, n)):
            if stems[j] in target:
                if first_idx is None:
                    first_idx = j
                seen.add(stems[j])
            if seen == target:
                matched_end = j
                break
        if matched_end is not None:
            spans.append((tokens[first_idx].start(), tokens[matched_end].end()))
            i = matched_end + 1
        else:
            i += 1
    return spans


_LONGTAIL_GLUE_WORDS = frozenset({
    "a", "an", "the", "in", "for", "of", "to", "with", "on", "at", "by", "from", "and", "vs", "versus", "or",
    "that", "is", "are", "its", "their", "s",
})


def longtail_spans(text: str, phrase: str) -> list[tuple[int, int]]:
    """Each use of a long-tail phrase in `text`, as (start_char, end_char). A long-tail phrase is a concept like a
    secondary keyword: the writer may REORDER its words to fit a sentence (and inflect them), but every content
    word of it must be there, close together — so the same concept matcher is used, not a literal substring search
    (the one place highlighting, the used/not-used verdict and the SOP check all agree)."""
    target = {_stem(w) for w in _keyword_content_words(phrase)}
    out: list[tuple[int, int]] = []
    # Tighter than a secondary keyword's window: a long-tail phrase is a specific multi-word search phrase, and its
    # words scattered across a clause ("the <market name>, the software layer that banks ...") are not a use of it.
    window = len(target) + 3
    for start, end in find_keyword_spans(text, phrase, window=window):
        # find_keyword_spans starts a match at the FIRST target word it meets, which can be an earlier,
        # unrelated use of one of the phrase's words; tighten to the shortest stretch that holds all of them
        # (each word's last occurrence inside the match), so the highlight covers just the phrase's own words.
        tokens = [m for m in re.finditer(r"[a-z0-9']+", text[start:end].lower())]
        last = {}
        for m in tokens:
            if _stem(m.group(0)) in target:
                last[_stem(m.group(0))] = m
        if len(last) == len(target):
            start, end = start + min(m.start() for m in last.values()), start + max(m.end() for m in last.values())
        # a use lives in ONE sentence: words scattered across a sentence end or a line break are not the phrase
        # (or a comma/colon/dash: a phrase's own words are not split by a clause boundary)
        if re.search(r"[.!?;:,]\s|\n|\s[-—–]\s", text[start:end]):
            continue
        # and between the phrase's own words only light grammatical glue may sit (an article, a preposition, "vs"):
        # "an AI-driven wealth management platform" is a different thing from "AI in wealth management platforms"
        between = [m.group(0) for m in re.finditer(r"[a-z0-9']+", text[start:end].lower()) if _stem(m.group(0)) not in target]
        if any(w not in _LONGTAIL_GLUE_WORDS for w in between):
            continue
        out.append((start, end))
    return out


# The existing sentence splitter (every other place in this file splits inline); lifted here so the
# loose matcher below and its callers agree on where a sentence ends.
_SENT_SPLIT_RE = sentsplit.SPLIT_RE


def keyword_words_in_sentence(text: str, phrase: str, use_stems: bool = True) -> list[tuple[int, int]] | None:
    """The loose per-word match the REORDER rule asks the checks to accept: `phrase` is a TOPIC to cover, and
    its content words count as covered when EVERY one of them appears somewhere in ONE sentence of `text`, in
    any order and in any natural grammatical form (the same _stem folding the tight matcher applies,
    plus the derivational word_stem fold: a keyword word also matches a sentence word whose word_stem
    equals its own — segmentation matches segments/segmented — while synonyms still never count), with
    ordinary words of the sentence sitting between them — never across a sentence boundary (the text is split
    with the paragraph's own sentence splitter first). The window between the first and last of the phrase's
    words is max(len(content words) + 8, 12) tokens; synonyms and dropped content words still do not count.
    use_stems=False turns the derivational word_stem fold off (the inflectional _stem fold stays on), so
    only the phrase's own word shapes count — the keyword-stuffing count needs the exact words, not every
    form the topic folds to.
    Returns the character span of ONE occurrence of each content word (its last occurrence inside the matched
    window), or None when the sentence covers none of the phrase in that loose sense. The tight match still
    wins: where longtail_spans already finds the phrase's words as one light-glued stretch, that occurrence's
    own per-word spans come back."""
    words = _keyword_content_words(phrase)
    target = {_stem(w) for w in words}
    if not target:
        return None
    target_stems = {word_stem(w) for w in words} if use_stems else set()
    offsets = [0] + [m.end() for m in _SENT_SPLIT_RE.finditer(text)]
    for si, sentence in enumerate(_SENT_SPLIT_RE.split(text)):
        found = _keyword_words_in_one_sentence(sentence, phrase, target, target_stems)
        if found is not None:
            base = offsets[si] if si < len(offsets) else 0
            return [(start + base, end + base) for start, end in found]
    return None


def _keyword_words_in_one_sentence(sentence: str, phrase: str, target: set[str], target_stems: set[str]) -> list[tuple[int, int]] | None:
    """One sentence's verdict for keyword_words_in_sentence: the tight longtail_spans match first (each of its
    content words' own span inside the tight stretch), else the loose token window, where each token matches
    on _stem or — additionally — on the derivational word_stem fold (an empty target_stems turns the fold off)."""
    for start, end in longtail_spans(sentence, phrase):
        last: dict[str, tuple[int, int]] = {}
        for m in re.finditer(r"[a-z0-9']+", sentence[start:end].lower()):
            st = _stem(m.group(0))
            if st in target:
                last[st] = (start + m.start(), start + m.end())
        if len(last) == len(target):
            return list(last.values())
    tokens = list(re.finditer(r"[a-z0-9']+", sentence.lower()))
    stems = [_stem(m.group(0)) for m in tokens]
    dstems = [word_stem(m.group(0)) for m in tokens]
    n = len(stems)
    window = max(len(target) + 8, 12)
    i = 0
    while i < n:
        seen: dict[str, int] = {}
        for j in range(i, min(i + window, n)):
            if stems[j] in target:
                seen[stems[j]] = j
            elif dstems[j] in target_stems:
                seen[dstems[j]] = j
            if len(seen) == len(target):
                return [(tokens[pos].start(), tokens[pos].end()) for pos in sorted(seen.values())]
        i += 1
    return None


LONGTAIL_MIN_USED, LONGTAIL_MAX_USED = 2, 3  # how many long-tail phrases a finished post should use


def longtail_pile_notes(sections: list[dict], phrases: list[str], sponsor_text: str = "") -> list[str]:
    """Soft notes for a long-tail phrase pasted in as a pile of nouns: for each span of a
    phrase that longtail_spans finds inside one body sentence, flag the sentence when the span STARTS it and the
    span itself holds five or more content words with fewer than two joining words inside — the listed order pasted
    in as the sentence's subject. Also flag a sentence where five or more CONSECUTIVE non-function words all
    belong to one phrase's content words, wherever in the sentence the run sits — the phrase pushed into the
    sentence as one unbroken noun pile without the REORDER rule applying. Each sentence is flagged at most once.
    Log-only (soft): without grammatical data the flag is a signal to read, never a
    strip, so a note carries the offending sentence (truncated) and nothing is removed from the draft."""
    out: list[str] = []
    for kw in phrases:
        target = {_stem(w) for w in _keyword_content_words(kw)}
        for s in sections:
            label = (s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro")
            for p in s.get("paragraphs") or []:
                for sentence in sentsplit.split(_sponsor_replacement(p, sponsor_text)):
                    sentence = sentence.strip()
                    if not sentence:
                        continue
                    lead = re.match(r"[a-z0-9']+", sentence.lower())
                    flagged = False
                    for start, end in longtail_spans(sentence, kw):
                        if lead is None or start != lead.start():
                            continue
                        span_words = [m.group(0) for m in re.finditer(r"[a-z0-9']+", sentence[start:end].lower())]
                        content = [w for w in span_words if w not in _LONGTAIL_GLUE_WORDS]
                        glue = [w for w in span_words if w in _LONGTAIL_GLUE_WORDS]
                        if len(content) >= 5 and len(glue) < 2:
                            out.append(f"{label}: the long-tail phrase is pasted as a pile of nouns at the head of "
                                       f'"{sentence[:90]}"')
                            flagged = True
                    if not flagged:
                        # Extended pile condition: a run of >= 5 consecutive non-function tokens whose stems all
                        # belong to this phrase, anywhere in the sentence — same pasted-noun-pile shape, just not
                        # opening the sentence.
                        run = best = 0
                        for m in re.finditer(r"[a-z0-9']+", sentence.lower()):
                            tok = m.group(0)
                            if tok in _LONGTAIL_GLUE_WORDS or _stem(tok) not in target:
                                run = 0
                            else:
                                run += 1
                                best = max(best, run)
                        if best >= 5:
                            out.append(f"{label}: a keyword's own words run together as a pile of nouns inside "
                                       f'"{sentence[:90]}"')
    return out


# A paragraph can hold a short lead-in sentence followed by parallel items (3 trends, a
# segmentation breakdown) as "\n- " lines within the SAME paragraph string, instead of as separate
# paragraph objects — this is a presentation convention (docx_io/app.js render it as a real
# bulleted list) that every existing text-based check (word counts, keyword matching, figure
# detection) already tolerates unchanged, since they all operate on plain text where "\n" is just
# more whitespace. The one place that needs to know about the convention is anything that counts
# how many of a repeated item (trends, sub-segments) a section provides — see count_items_in.
_BULLET_LINE_RE = re.compile(r"^-\s+")


def split_bullet_lines(para_text: str) -> tuple[str, list[str]]:
    """(lead-in text, [bullet item, ...]) if para_text contains "\n- " bullet lines, else
    (para_text, []). The one place that owns this convention — docx_io and app.js both render it,
    and long_paragraph_problems below measures a bulleted paragraph's pieces, not its whole length."""
    lines = para_text.split("\n")
    lead = []
    items = []
    for line in lines:
        if _BULLET_LINE_RE.match(line):
            items.append(_BULLET_LINE_RE.sub("", line, count=1))
        elif items:
            # a non-bullet line after bullets started: treat the whole thing as plain text
            # instead, rather than silently dropping a line that didn't fit the pattern.
            return para_text, []
        else:
            lead.append(line)
    return "\n".join(lead), items


def count_items_in(paragraphs: list[str]) -> int:
    """How many 'items' a list of paragraph strings contains, counting a paragraph with bullet
    lines as one item per bullet rather than one item for the whole paragraph."""
    total = 0
    for p in paragraphs:
        _, items = split_bullet_lines(p)
        total += len(items) if items else 1
    return total


_MAX_PARAGRAPH_WORDS = 100  # readability ceiling for a single flowing chunk of prose
# DISCONNECTED (False): the "no paragraph over 100 words" SOP no longer runs — neither in run_checks nor in the
# write-time problem log (pipeline._write_problems). long_paragraph_problems below is kept intact; set True to
# turn the check back on, nothing else needs to change.
LONG_PARAGRAPH_CHECK_ENABLED = False


def long_paragraph_problems(sections: list[dict]) -> list[str]:
    """Flags any paragraph whose own prose runs past _MAX_PARAGRAPH_WORDS. A bulleted paragraph's
    lead-in and each bullet are measured separately, never the whole concatenated string, since a
    real bulleted list is already broken into short, readable pieces by the time it renders."""
    problems = []
    for s in sections:
        for p in s.get("paragraphs") or []:
            lead, items = split_bullet_lines(str(p))
            pieces = ([lead] if lead.strip() else []) + items
            for piece in pieces:
                n = _words(piece)
                if n > _MAX_PARAGRAPH_WORDS:
                    problems.append(
                        f'"{(s.get("heading") or "intro").strip() or "intro"}" has a paragraph of {n} words (over '
                        f"{_MAX_PARAGRAPH_WORDS}) — split it into shorter paragraphs, or turn parallel items into a "
                        "bulleted list"
                    )
    return problems


def question_heading_problems(sections: list[dict], questions: list[dict]) -> list[str]:
    """For each chosen subheading question with a section assignment (see pipeline.run_select_questions),
    flags the assigned section (found by its sop tag) if its heading doesn't read as that question —
    doesn't end in "?", or shares too little vocabulary with the question to plausibly be it. A loose,
    soft check: the model may legitimately smooth grammar, so this does not require an exact match."""
    problems = []
    by_tag = {tag: s for s in sections for tag in (s.get("sop") or [])}
    for q in questions or []:
        sec_tag = q.get("section")
        s = by_tag.get(sec_tag)
        if not s:
            continue
        heading = (s.get("heading") or "").strip()
        if not heading.endswith("?"):
            problems.append(
                f'the {sec_tag} section was assigned the question "{q["question"]}" but its heading '
                f'("{heading}") does not end in "?" — the heading must be that question (or a lightly '
                "grammar-smoothed version of it), not an ordinary descriptive heading"
            )
            continue
        q_tokens = _market_tokens(q["question"])
        overlap = q_tokens & _market_tokens(heading)
        if q_tokens and len(overlap) < max(1, len(q_tokens) // 2):
            problems.append(
                f'the {sec_tag} section\'s heading ("{heading}") shares too little wording with its assigned '
                f'question ("{q["question"]}") to plausibly be it'
            )
    return problems

# Mirrors search.py's gate-token approach: strip words too generic to identify a specific
# market, so "market"/"services" matching everywhere doesn't make every section look on-topic.
_GENERIC_MARKET_WORDS = frozenset({
    "market", "markets", "global", "industry", "the", "and", "of", "for", "by", "in", "on", "a", "an",
    "to", "with", "based", "services", "service", "solutions", "solution", "systems", "system", "other",
})


def _market_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _GENERIC_MARKET_WORDS}


# Words that make a title SOUND like market intelligence without saying what the article is about
# (plus ordinary filler), ignored when judging whether a title names the article's real subject.
_GENERIC_TITLE_WORDS = frozenset({
    "intelligence", "outlook", "trends", "trend", "analysis", "insights", "insight", "overview",
    "forecast", "growth", "report", "reports", "research", "guide", "future", "how", "what", "why",
    "when", "your", "you", "like", "from", "with", "into", "that", "this", "are", "can", "new",
    "start", "tips", "best", "top", "key", "behind", "about", "inside", "look", "role", "rise",
    "pro", "year", "ahead", "next", "ultimate", "complete",
})


# Single words from CMI's own offering vocabulary (prompts.CMI_KEYWORDS) that read as market
# intelligence when they appear in a title; "market" itself is excluded since every title has it.
_CMI_TITLE_TERMS = frozenset({
    "trends", "trend", "intelligence", "analysis", "landscape", "forecast", "forecasting", "drivers",
    "research", "segmentation", "insights", "sizing", "competitive", "players",
})


def _title_subject_stems(title: str, market_name: str) -> set[str]:
    """4-letter stems of a title's content words, minus the market's own name and generic
    market-intelligence filler. 4-letter stems let 'teen' match 'teenager' and 'calendars' match
    'calendar' without a stemming library."""
    skip = _market_tokens(market_name) | _GENERIC_TITLE_WORDS | _GENERIC_MARKET_WORDS
    return {w[:4] for w in re.findall(r"[a-z]+", title.lower()) if len(w) >= 4 and w not in skip}


# Capitalized words common enough in business writing that matching ONE alone proves nothing (a
# first word like "Global" or "Services" recurs across unrelated facts/paragraphs) — only a run of
# TWO OR MORE consecutive capitalized words ("Acme Group", "Orbit Holdings") is treated as a real
# proper-noun signature; a lone generic-sounding capitalized word is excluded entirely rather than
# risk a coincidental match. Generic English function/structure words and universal company-name
# suffix words only — no industry nouns, since the same check runs for any market.
_FACT_GENERIC_CAPS = frozenset({
    "the", "a", "an", "to", "of", "in", "on", "for", "by", "its", "it", "as", "with", "and", "or",
    "company", "companies", "firm", "firms",
    "management", "new", "group", "global",
    "market", "service", "services", "solutions", "solution", "capital",
    "partners", "partnership", "head", "united", "states",
    "research", "holdings", "international", "custom", "model",
    # Nationality/region adjectives — common enough that one coincidentally recurring elsewhere
    # proves nothing (found live: "Indian" from a Zomint fact false-matched a draft sentence about
    # a different, unrelated company, "South Indian Bank").
    "indian", "irish", "nordic", "european", "american", "asian", "chinese", "japanese", "korean",
    "british", "german", "french", "canadian", "australian", "african", "india", "ireland", "asia",
    # Ordinary sentence-opening adjectives, the same shape (found live: "Public charging networks" from a
    # U.S. evidence fact false-matched a market-trends paragraph written from a CMI report driver, whose
    # repeat then stripped the section's real citations).
    "public",
})


def _fact_signature_tokens(fact: str) -> set[str]:
    """Distinctive signatures for one selected-evidence fact: each non-generic capitalized word
    (company/person name fragments — "Kestrel", "Paul", "Arnold") plus the first
    two-word slice of each capitalized run ("acme group", "orbit holdings") so a paraphrase that keeps
    just the entity's own name, without the generic words following it ("Global Partners", "Group"),
    still matches — any number/percentage counts too. A single GENERIC capitalized word ("Global",
    "Group") is excluded even alone, since business prose is full of them and matching one
    in isolation proved nothing about whether THIS specific fact was used (an earlier version of
    this check false-positived on exactly that)."""
    runs = re.findall(r"\b[A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*)*\b", fact)
    sigs: set[str] = set()
    for r in runs:
        words = r.split()
        for w in words:
            if w.lower() not in _FACT_GENERIC_CAPS and len(w) > 1:
                sigs.add(w.lower())
        if len(words) >= 2:
            sigs.add(" ".join(words[:2]).lower())
    numbers = set(re.findall(r"\d[\d.,]*%?", fact))
    sigs |= numbers
    if sigs:
        return sigs
    # Fallback for a fact with no proper noun and no number at all (e.g. a plain trend statement
    # like "suppliers and distributors keep pushing their work out to outside partners")
    # — found live: such a fact can be genuinely, clearly used (even near-verbatim) in the draft,
    # but with an empty signature set the check always reported it as unused regardless of reality,
    # since "bool(sig) and ..." short-circuits to False whenever sig is empty. Fall back to
    # content-word bigrams (two consecutive non-generic words) — distinctive enough to avoid
    # matching unrelated sentences, unlike a single common word, while not requiring a proper noun.
    words = [w for w in re.findall(r"[a-zA-Z']+", fact.lower()) if w not in _FACT_GENERIC_CAPS and len(w) > 2]
    return {f"{a} {b}" for a, b in zip(words, words[1:])}

_SOP_TAGS = (
    ("trends", "Market trends section"),
    ("report_context", "CMI report context"),
    ("segmentation", "Market segmentation"),
    ("country_us", "U.S. country analysis"),
    ("key_players", "Key players section"),
    ("conclusion", "Conclusion section"),
)


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


def _words(text: str) -> int:
    return len(re.findall(r"\b\w[\w'-]*\b", text))


def _count_syllables(word: str) -> int:
    """Vowel-group heuristic (standard approximation used by Flesch scoring tools): count runs
    of consecutive vowels, drop a silent trailing "e", floor of 1 per word. Not linguistically
    exact, but Flesch Reading Ease itself is only ever an approximation — this avoids adding a
    pip dependency (e.g. pyphen/textstat) that start.bat would have to install on a non-technical
    user's laptop with no admin rights, for a score whose own formula is already a rough proxy."""
    word = word.lower()
    groups = re.findall(r"[aeiouy]+", word)
    count = len(groups)
    if word.endswith("e") and not word.endswith("le") and count > 1:
        count -= 1
    return max(1, count)


def _flesch_reading_ease(text: str) -> float | None:
    """Standard Flesch Reading Ease: 206.835 - 1.015*(words/sentences) - 84.6*(syllables/words).
    Higher = easier to read (90-100 very easy / 5th grade, 60-70 plain English / 8th-9th grade,
    0-30 very difficult / graduate level). Returns None if there's no text to score."""
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    words = re.findall(r"\b[a-zA-Z'-]+\b", text)
    if not sentences or not words:
        return None
    syllables = sum(_count_syllables(w) for w in words)
    return 206.835 - 1.015 * (len(words) / len(sentences)) - 84.6 * (syllables / len(words))


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in _NUMBER.findall(text)}


def _longest_shared_run(a: str, b: str, n: int = 8) -> int:
    """Longest run of shared n-grams (word-level) between two texts — a cheap plagiarism-style
    signal for "the model wrote out the real sponsor paragraph instead of the placeholder"."""
    words_a = re.findall(r"\w+", a.lower())
    words_b = re.findall(r"\w+", b.lower())
    grams_b = {tuple(words_b[i:i + n]) for i in range(len(words_b) - n + 1)}
    return sum(1 for i in range(len(words_a) - n + 1) if tuple(words_a[i:i + n]) in grams_b)


def _mask_unavoidable(text: str, report_name: str, ignore_terms=()) -> str:
    """Blank what the article is REQUIRED to say verbatim before an n-gram comparison: the report's own
    name (the CMI link anchor) and the report's taxonomy terms (a segment list must call its categories
    by the report's names). Replacing each with a non-word separator keeps the surrounding prose
    comparable while a list of category names can no longer count as a copied line."""
    if report_name:
        text = re.sub(re.escape(report_name), " | ", text, flags=re.IGNORECASE)
    for term in sorted({str(t).strip() for t in ignore_terms if str(t).strip()}, key=len, reverse=True):
        text = re.sub(r"(?<!\w)" + re.escape(term) + r"(?!\w)", " | ", text, flags=re.IGNORECASE)
    return text


def _source_grams(
    sources: list[tuple[str, str]], report_name: str, ignore_terms, n: int,
) -> dict[str, set[tuple[str, ...]]]:
    grams: dict[str, set[tuple[str, ...]]] = {}
    for label, text in sources:
        words = re.findall(r"\w+", _mask_unavoidable(text, report_name, ignore_terms).lower())
        grams[label] = {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}
    return grams


def copied_runs(
    text: str, sources: list[tuple[str, str]], report_name: str = "", ignore_terms=(), n: int = 10,
) -> list[str]:
    """The maximal runs of >= n consecutive words in `text` that also appear verbatim in a source."""
    grams_by_label = _source_grams(sources, report_name, ignore_terms, n)
    words = re.findall(r"\w+", _mask_unavoidable(text, report_name, ignore_terms).lower())
    runs: list[str] = []
    i = 0
    while i <= len(words) - n:
        if any(tuple(words[i:i + n]) in grams for grams in grams_by_label.values()):
            j = i
            while j <= len(words) - n and any(tuple(words[j:j + n]) in grams for grams in grams_by_label.values()):
                j += 1
            runs.append(" ".join(words[i:j + n - 1]))
            i = j
        else:
            i += 1
    return runs


def _verbatim_overlap(
    paragraphs: list[str], sources: list[tuple[str, str]], report_name: str = "", n: int = 10,
    ignore_terms=(),
) -> tuple[float, list[str]]:
    """Originality check against one or more source texts (the original guest article, the
    CMI report text). Returns (overlap_pct, example_snippets): overlap_pct is the percentage
    of draft words (excluding the sponsor placeholder) that fall inside some run of >= n
    consecutive words also found verbatim in at least one source. A reused NUMBER or a short
    shared phrase does not trip this — numeric facts from the CMI report are allowed reuse —
    only a long run of identical consecutive words does, which is what "copied a line" (not
    "reused a figure") actually looks like. report_name is stripped from both the draft
    paragraph and the source text before comparing: the report's own name is REQUIRED to
    appear verbatim as the CMI_LINK anchor text (see the "CMI link anchor names the confirmed
    report" check above), so that one unavoidable, intentional overlap must not count here.
    `ignore_terms` are the report's own taxonomy terms (segment and category names), which the
    segmentation section must list as the report names them; they are masked the same way."""

    source_grams = _source_grams(sources, report_name, ignore_terms, n)

    total_words = 0
    covered_words = 0
    examples: list[str] = []
    for p in paragraphs:
        own = p.replace(SPONSOR_TOKEN, " ")
        if not own.strip():
            continue
        words = re.findall(r"\w+", _mask_unavoidable(own, report_name, ignore_terms).lower())
        total_words += len(words)
        covered = [False] * len(words)
        matched_labels: set[str] = set()
        for i in range(len(words) - n + 1):
            gram = tuple(words[i:i + n])
            for label, grams in source_grams.items():
                if gram in grams:
                    for k in range(i, i + n):
                        covered[k] = True
                    matched_labels.add(label)
        covered_words += sum(covered)
        if matched_labels and len(examples) < 5:
            examples.append(f"[{', '.join(sorted(matched_labels))}] " + own[:100] + ("…" if len(own) > 100 else ""))

    overlap_pct = (covered_words / total_words * 100) if total_words else 0.0
    return overlap_pct, examples


MAX_LINK_WORD_OFFSET = 200


def _sponsor_replacement(text: str, sponsor_text: str) -> str:
    """The token stands for the retained paragraph's real words: substituting it back in lets word
    counts account for those real words where they actually sit (inline or as their own paragraph).
    The retained text itself is then blanked for the FIRST-MENTION test, since the guest author's
    wording cannot be changed and must never count as a plain-text mention the article controls."""
    return text.replace(SPONSOR_TOKEN, sponsor_text) if sponsor_text else text


def cmi_link_placement(sections: list[dict], sponsor_text: str, market_name: str) -> tuple[int | None, bool, tuple[int, int] | None]:
    """Where the CMI report link sits: (word offset at which it starts counting the retained
    paragraph at its real length, whether it is the FIRST mention of the market's full name in the
    article, (section index, paragraph index) of the paragraph holding it). The offset is None when
    there is no link. The retained paragraph's own text is ignored for the first-mention test: it is
    the guest author's wording and cannot be changed. The token may be inline in a paragraph or its
    own paragraph; either way its real words count toward the offset where they actually sit."""
    words_before = 0
    text_before: list[str] = []
    for si, s in enumerate(sections):
        for pi, p in enumerate(s["paragraphs"]):
            if not p.replace(SPONSOR_TOKEN, " ").strip():
                words_before += len(sponsor_text.split())
                continue
            m = re.search(CMI_LINK_PATTERN, p)
            if m:
                prefix = p[:m.start()]
                before = "\n".join(text_before + [prefix.replace(SPONSOR_TOKEN, " ")])
                first = not market_name or market_name.lower() not in before.lower()
                return words_before + len(_sponsor_replacement(prefix, sponsor_text).split()), first, (si, pi)
            text_before.append(p.replace(SPONSOR_TOKEN, " "))
            words_before += len(_sponsor_replacement(p, sponsor_text).split())
    return None, True, None


_REPORT_CITED_RE = re.compile(
    r"\b(?:CMI|Coherent Market Insights)(?:['’]s)?\s+(?:own\s+)?(?:report|research(?!\s+team)|analysis|estimates?|data|forecasts?)\b"
    r"|\b(?:the|this|that)\s+(?:market\s+)?(?:report|research)\b"
    r"|\baccording to (?:the|this) (?:report|research|study)\b", re.I)

MARKET_NAME_WORDS = 100     # the SOP: the market's full name appears within the first 100 words of the post, linked or in plain text


def market_name_offset(sections: list[dict], sponsor_text: str, market_name: str) -> int | None:
    """The word at which the market's full name first appears in the post (a CMI link counts as its anchor words; the retained
    paragraph counts at its real length), or None when the name never appears in a paragraph. Headings are not read."""
    if not market_name:
        return None
    needle = market_name.lower()
    words_before = 0
    for s in sections:
        for p in s["paragraphs"]:
            if not p.replace(SPONSOR_TOKEN, " ").strip():
                words_before += len(sponsor_text.split())
                continue
            plain = re.sub(CMI_LINK_PATTERN, lambda m: m.group(1), p)
            i = plain.lower().find(needle)
            if i >= 0:
                return words_before + len(_sponsor_replacement(plain[:i], sponsor_text).split())
            words_before += len(_sponsor_replacement(plain, sponsor_text).split())
    return None


def _stale_event_mentions(sections: list[dict], today: date | None = None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for section in sections:
        for paragraph in section.get("paragraphs", []):
            own = paragraph.replace(SPONSOR_TOKEN, " ")
            if not own.strip():
                continue
            for m in freshness.INLINE_EVENT_DATE_RE.finditer(own):
                d = freshness.event_date(m)
                if d is not None and freshness.is_stale(d, today):
                    s = f"{m.group(0)} ({section.get('heading') or 'intro'})"
                    if s not in seen:
                        seen.add(s)
                        out.append(s)
    return out


def _layout_stats(sections: list[dict], sponsor_text: str = "") -> tuple[str, int, int, int]:
    """(section order string, topic switches, publisher words, total words). A section is P
    (publisher) when it is the unheaded intro or carries no SOP tag; every tagged section is M
    (market), including the conclusion. A topic switch is an adjacent pair whose class differs, so
    the intended layout (intro + publisher block, then market block) has exactly one. The sponsor
    placeholder counts as the retained paragraph's real words, which belong to the publisher."""
    classes = ["M" if s.get("sop") else "P" for s in sections]
    switches = sum(1 for a, b in zip(classes, classes[1:]) if a != b)
    order_parts: list[str] = []
    publisher = total = 0
    for s, cls in zip(sections, classes):
        order_parts.append(f'{(s.get("heading") or "").strip() or "intro"} {cls}')
        for p in s.get("paragraphs") or []:
            words = _words(_sponsor_replacement(p, sponsor_text).replace(SPONSOR_TOKEN, " "))
            total += words
            if cls == "P":
                publisher += words
    return " | ".join(order_parts), switches, publisher, total


def run_checks(
    title: str, sections: list[dict], source_text: str, sponsor_brand_terms: list[str],
    sponsor_text: str = "", original_body: str = "", report_name: str = "",
    selection: dict | None = None, hits: list | None = None, report_text: str = "",
    primary_keyword: str = "", secondary_keywords: list[str] = (), original_title: str = "",
    questions: list[dict] = (), longtails: list[str] = (),
) -> list[CheckResult]:
    paragraphs = [p for s in sections for p in s["paragraphs"]]
    full = "\n".join(paragraphs)
    results: list[CheckResult] = []

    token_count = full.count(SPONSOR_TOKEN)
    placed = sum(p.count(SPONSOR_TOKEN) for p in paragraphs)
    non_token_overlap = _longest_shared_run(full.replace(SPONSOR_TOKEN, ""), sponsor_text) if sponsor_text else 0
    leaked = placed != 1 and non_token_overlap >= 6
    results.append(CheckResult(
        "Retained backlink paragraph placed once, unaltered",
        token_count == 1,
        (f"placed {token_count} time(s)" + (" — the model appears to have written out the retained "
         "paragraph's own words instead of the placeholder; check the intro manually" if leaked else "")),
    ))

    intro = sections[0]["paragraphs"] if sections else []
    in_intro_slot = token_count == 1 and any(SPONSOR_TOKEN in p for p in intro)
    results.append(CheckResult(
        "Retained paragraph sits in the intro, not mid-article",
        in_intro_slot,
        "" if in_intro_slot else "expected the placeholder exactly once in the unheaded intro section, as its own paragraph or inside a sentence",
    ))

    cmi_links = re.findall(CMI_LINK_PATTERN, full)
    results.append(CheckResult("CMI report linked exactly once", len(cmi_links) == 1, f"found {len(cmi_links)}"))

    # The report link belongs at the very start of the article (the first 100-200 words) and the
    # link itself must be the first time the market is named — so the first mention of the primary
    # keyword is the hyperlink back to the CMI report.
    link_offset, link_is_first_mention, _ = cmi_link_placement(sections, sponsor_text, report_name or primary_keyword)
    results.append(CheckResult(
        f"CMI link sits within the first {MAX_LINK_WORD_OFFSET} words",
        link_offset is not None and link_offset <= MAX_LINK_WORD_OFFSET,
        "no CMI link found" if link_offset is None else f"the link starts at word {link_offset}",
    ))
    if link_offset is not None:
        results.append(CheckResult(
            "The first mention of the market name is the CMI link",
            link_is_first_mention,
            "" if link_is_first_mention else
            f"{(report_name or primary_keyword)!r} appears in plain text before the link",
        ))

    # Catches the model citing a DIFFERENT market's name in the anchor text than the report it
    # was actually given and fetched for — a real failure seen in production: correct report
    # content/figures, but an anchor naming an unrelated market mentioned elsewhere in its prompt
    # (e.g. a name the original source article happened to reference). Exact match only, since
    # the WRITE prompt instructs the model to copy report_name verbatim into the anchor.
    if report_name:
        anchor_matches_report = any(link.strip() == report_name.strip() for link in cmi_links)
        results.append(CheckResult(
            "CMI link anchor names the confirmed report",
            anchor_matches_report,
            "" if anchor_matches_report else f"expected {report_name!r}, found {cmi_links!r}",
        ))

        # Catches a whole SECTION drifting onto a different market than the one confirmed —
        # the anchor-text check above only looks at the one CMI_LINK sentence; this looks at
        # every SOP-tagged section's actual prose. "conclusion" is excluded: it may legitimately
        # synthesize in broader language without repeating the market name itself.
        market_tokens = _market_tokens(report_name)
        if market_tokens:
            off_topic_sections = []
            for s in sections:
                section_tags = [t for t in s["sop"] if t != "conclusion"]
                if not section_tags:
                    continue
                section_text = " ".join(s["paragraphs"])
                if not (market_tokens & _market_tokens(section_text)):
                    off_topic_sections.append(s.get("heading") or "/".join(section_tags))
            results.append(CheckResult(
                "Every section discusses the confirmed market",
                not off_topic_sections,
                "" if not off_topic_sections else f"no mention of {report_name!r} in: {', '.join(off_topic_sections)}",
            ))

    # A fact used for "trends" must come from a source with a verified publish date (search.py
    # already drops dated hits older than the freshness window, and run_select strips "trends"
    # from undated ones) — an undated page has no verified recency and must never be cited as an
    # "ongoing trend". This re-derives the W<n> -> hit link the same way run_build_evidence does,
    # as a last line of defence for a selection that bypassed run_select's normalisation.
    if selection is not None and hits is not None:
        bad_trend_sources = []
        for e in selection.get("evidence") or []:
            if "trends" not in (e.get("use_for_all") or [e.get("use_for")]):
                continue
            m = re.fullmatch(r"W(\d+)", str(e.get("id", "")).strip())
            if not m or not 1 <= int(m.group(1)) <= len(hits):
                continue
            hit = hits[int(m.group(1)) - 1]
            if getattr(hit, "date", None) is None:
                bad_trend_sources.append(e.get("id"))
        results.append(CheckResult(
            "\"Trends\" facts are sourced from dated results, not undated pages",
            not bad_trend_sources,
            "" if not bad_trend_sources else f"background (undated) source(s) used as trends: {', '.join(bad_trend_sources)}",
        ))

        # Soft check: SELECT can vet a dozen real, specific facts and the writer can still ignore
        # most of them with no visibility into it (found in production: 12 selected, only 4
        # actually used). A fact counts as "used" if at least one of its proper-noun phrases or
        # numbers (see _fact_signature_tokens) appears in the draft — a whole phrase, not just any
        # one word of it, so a generic word two facts happen to share can't cause a false match.
        # This survives paraphrasing without requiring a verbatim sentence match. It does not fail
        # the run — a writer skipping some vetted facts for length/flow reasons is a normal
        # editorial choice — it only surfaces how much of the vetted evidence pool made it in, so a
        # run that uses almost none of it is visible instead of silent.
        evidence_items = [e for e in (selection.get("evidence") or []) if e.get("fact")]
        if evidence_items:
            full_tokens = _market_tokens(full)  # word tokens only — a plain substring check let
            # "ping" match inside "shaping" and "uma" match inside "human" in production testing.
            unused = []
            for e in evidence_items:
                sig = _fact_signature_tokens(e["fact"])
                used = bool(sig) and any(
                    (s in full_tokens) if " " not in s else (s in full.lower()) for s in sig
                )
                if not used:
                    unused.append(e.get("id") or e["fact"][:40])
            used_count = len(evidence_items) - len(unused)
            results.append(CheckResult(
                f"Selected evidence used in the draft ({used_count}/{len(evidence_items)})",
                not unused,
                "" if not unused else f"selected but not found in the draft: {', '.join(unused)}",
            ))

    # Stale report developments are stripped before writing, so this catches a stale date that
    # still reached the draft (e.g. from the original guest article or model memory).
    stale = _stale_event_mentions(sections)
    results.append(CheckResult(
        "Dated events cited are from the last 12 months",
        not stale,
        "stale: " + "; ".join(stale) if stale else "",
    ))

    tags = [t for s in sections for t in s["sop"]]
    for tag, label in _SOP_TAGS:
        results.append(CheckResult(label, tag in tags))

    # A "subsegment" tag marks a paragraph as a sub-segment deep-dive, independent of how many
    # such paragraphs share one section — two tagged paragraphs satisfy the SOP even in one section.
    sub = sum(len(s["paragraphs"]) for s in sections if "subsegment" in s["sop"])
    results.append(CheckResult("Two sub-segment analyses", sub >= 2, f"found {sub} sub-segment paragraph(s)"))

    trend_paras = sum(count_items_in(s["paragraphs"]) for s in sections if "trends" in s["sop"])
    results.append(CheckResult("Three trends (at least 3 trend paragraphs)", trend_paras >= 3, f"{trend_paras} paragraph(s)"))

    conclusion_paras = sum(len(s["paragraphs"]) for s in sections if "conclusion" in s["sop"])
    is_last = bool(sections) and "conclusion" in sections[-1]["sop"]
    results.append(CheckResult(
        "Conclusion is the closing section",
        conclusion_paras >= 1 and is_last,
        f"{conclusion_paras} paragraph(s)" + ("" if is_last else ", not in the final section"),
    ))

    us_words = sum(_words(p) for s in sections if "country_us" in s["sop"] for p in s["paragraphs"])
    results.append(CheckResult("U.S. analysis is 100-200 words", 100 <= us_words <= 200, f"{us_words} words"))

    # Soft target: the title has a preferred range (40-75 chars), but a small overshoot is a
    # trivial human edit, not a correctness problem — only flag an outlier far outside the range, so
    # this doesn't cry wolf on every normal run.
    results.append(CheckResult("Title length reasonable (~40-75 characters, soft)", 25 <= len(title) <= 100, f"{len(title)} characters"))

    # A title like "<Market> Market Intelligence: Growth Outlook" is on-brand but says nothing about
    # what the article covers — it must share at least one subject word with the original title
    # once the market's own name and generic filler are stripped from both.
    if original_title and report_name:
        original_stems = _title_subject_stems(original_title, report_name)
        title_stems = _title_subject_stems(title, report_name)
        shared = original_stems & title_stems
        results.append(CheckResult(
            "Title names the article's subject, not just the market (soft)",
            bool(shared) or not original_stems,
            f"shares {sorted(shared)} with the original title" if shared
            else f"no subject word from the original title {original_title!r} survives in {title!r}",
        ))
    title_cmi_terms = sorted(w for w in re.findall(r"[a-z]+", title.lower()) if w in _CMI_TITLE_TERMS)
    results.append(CheckResult(
        "Title carries CMI market-intelligence vocabulary (soft)",
        bool(title_cmi_terms),
        f"uses {title_cmi_terms}" if title_cmi_terms else f"none of {sorted(_CMI_TITLE_TERMS)} appear in the title",
    ))

    if primary_keyword:
        forms = market_names.market_name_forms(primary_keyword)
        ok = any(f.lower() in title.lower() for f in forms)
        results.append(CheckResult(
            "Title contains the full primary keyword (soft)",
            ok,
            "" if ok else f"{primary_keyword!r} not in the title",
        ))

    total = _words(full.replace(SPONSOR_TOKEN, sponsor_text)) if sponsor_text else _words(full)
    results.append(CheckResult("Length is 1,200-1,500 words (soft)", 1200 <= total <= 1500, f"{total} words"))

    order, switches, publisher_words, layout_total = _layout_stats(sections, sponsor_text)
    publisher_pct = (publisher_words / layout_total * 100) if layout_total else 0.0
    results.append(CheckResult(
        "Publisher content is about a fifth of the post (soft)",
        15 <= publisher_pct <= 25,
        f"{publisher_pct:.0f}% publisher / {100 - publisher_pct:.0f}% market "
        f"({publisher_words} of {layout_total} words; soft target 15-25% publisher)",
    ))
    results.append(CheckResult(
        "Topics are grouped: publisher block, then market block",
        switches <= 2,
        f"{switches} topic switch(es) — order: {order}",
    ))

    if LONG_PARAGRAPH_CHECK_ENABLED:
        long_paras = long_paragraph_problems(sections)
        results.append(CheckResult(
            f"No paragraph over {_MAX_PARAGRAPH_WORDS} words (soft)",
            not long_paras,
            "; ".join(long_paras) if long_paras else "",
        ))

    if longtails:
        body = "\n".join(" ".join(s["paragraphs"]) for s in sections)
        used_longtails = [kw for kw in longtails if longtail_spans(body, kw)]
        results.append(CheckResult(
            f"Uses {LONGTAIL_MIN_USED}-{LONGTAIL_MAX_USED} long-tail keywords (soft)",
            LONGTAIL_MIN_USED <= len(used_longtails) <= LONGTAIL_MAX_USED,
            f"{len(used_longtails)} of {len(longtails)} used: " + (", ".join(used_longtails) or "none"),
        ))

    if questions:
        question_problems = question_heading_problems(sections, questions)
        results.append(CheckResult(
            "Question-headed sections ask and answer their assigned question (soft)",
            not question_problems,
            "; ".join(question_problems) if question_problems else "",
        ))

    # Soft check: flags prose dense enough that a reader could lose the thread, without demanding
    # dumbed-down writing — this is still meant to read as a professional analyst brief, not a
    # children's book. Floor of 30 (~"difficult/graduate-level") is the bar; below that, sentences
    # are long enough and jargon-stacked enough on average that the article likely reads as a wall
    # of report-speak rather than a blog a reader can follow section to section.
    score = _flesch_reading_ease(full)
    if score is not None:
        results.append(CheckResult(
            "Readability not too dense (Flesch Reading Ease, soft)",
            score >= 30,
            f"score {score:.0f}/100 (below 30 = very difficult to read; aim for 40-60)",
        ))

    # Soft checks: verify the SEO keyword plan (see pipeline._seo_keyword_plan) actually landed at
    # roughly the instructed rates, without failing the run — a miss here is a tuning signal for
    # the prompt, not a defect worth blocking a publish over. Counts are case-insensitive substring
    # matches, same approach as _longest_shared_run elsewhere in this file; a keyword is a short,
    # specific phrase so substring counting doesn't have the "ping" inside "shaping" false-positive
    # risk that plain word-level matching caused for single generic words elsewhere.
    if primary_keyword and total:
        # WRITE_USER's minimum target is one full use of the primary keyword per section (the
        # unheaded intro counts as a section too) — len(sections) is this draft's own actual
        # section count, so the floor always matches what was actually asked for regardless of how
        # many original-topic/market-analysis sections this particular run produced. The ceiling
        # stays a loose sanity check, not a target: it only flags outright stuffing (several uses
        # crammed into one paragraph), which the per-paragraph "do NOT stack" rule already forbids.
        needed = 1 + sum(1 for sec in sections if sec.get('sop'))
        primary_count = sum(full.lower().count(f.lower())
                            for f in market_names.market_name_forms(primary_keyword))
        primary_pct = primary_count / total * 100
        results.append(CheckResult(
            "Primary keyword present, not stuffed (soft)",
            needed <= primary_count and primary_pct <= 3.0,
            f"{primary_keyword!r} used {primary_count}x ({primary_pct:.1f}% of {total} words); at least {needed} expected "
            "(the intro's link plus every market section)",
        ))

    if secondary_keywords:
        # WRITE_USER deliberately tells the model each secondary keyword is only used where it
        # fits naturally — using well under the full list is an expected, correct outcome, not a
        # miss. This check isn't "did every keyword get used" (that would reward forcing them in),
        # it's "did the category get a genuine effort at all" — a floor catching the case where
        # almost none landed, not a ceiling demanding all of them.
        secondary_counts = {kw: count_keyword_uses(full, kw) for kw in secondary_keywords}
        unused = [kw for kw, c in secondary_counts.items() if c == 0]
        used = len(secondary_keywords) - len(unused)
        min_expected = max(1, len(secondary_keywords) // 3)
        results.append(CheckResult(
            f"Secondary keywords: genuine effort made ({used}/{len(secondary_keywords)}, soft)",
            used >= min_expected,
            f"used {used} of {len(secondary_keywords)} (expected at least {min_expected}); "
            f"not found: {', '.join(unused)}" if unused else f"used {used} of {len(secondary_keywords)}",
        ))

    non_sponsor = "\n".join(p for p in paragraphs if p.replace(SPONSOR_TOKEN, " ").strip()).lower()
    leaked = [t for t in sponsor_brand_terms if t and t.lower() in non_sponsor]
    results.append(CheckResult(
        "Guest brand not mentioned outside the retained paragraph",
        not leaked,
        ", ".join(leaked),
    ))

    opinions = count_cmi_opinions(paragraphs)
    results.append(CheckResult(
        f"CMI analyst opinion: {CMI_OPINIONS_MIN} to {CMI_OPINIONS_MAX} labelled statements in the article",
        CMI_OPINIONS_MIN <= opinions <= CMI_OPINIONS_MAX,
        f"found {opinions}",
    ))

    sources = []
    # Only the CMI report is a copy risk; the publisher's article is edited, so its wording may be reused.
    if report_text:
        sources.append(("CMI report", report_text))
    if sources:
        overlap_pct, overlap_examples = _verbatim_overlap(paragraphs, sources, report_name=report_name)
        results.append(CheckResult(
            "Verbatim overlap with source material is below 5%",
            overlap_pct <= 5.0,
            f"{overlap_pct:.1f}% of draft words fall in a run of >= 10 words copied from a source"
            + (" — e.g. " + " | ".join(overlap_examples) if overlap_examples else ""),
        ))

    return results
# ===================================================================================================
# Market-first chain (v2) checks — plan sections 3.9, 3.6a and 3.6b. The old run_checks stays intact
# above (the old chain keeps running behind its flag); the v2 chain calls run_checks_v2, which keeps
# the checks the plan keeps (CMI link, sponsor, SOP sections, U.S. length, opinions, report overlap,
# recency, guest brand) and replaces the retired ones ("Title names the article's subject", "Title
# carries CMI vocabulary", the soft publisher-fifth and the grouped-topics pair) with the hard
# block-share and block-order checks. Helper modules that import pipeline (`planning`, `facts`, `faqs`)
# are imported inside the functions: pipeline imports this module, so module-level imports would cycle.
# ===================================================================================================

_V2_INTRO_CAP = 0.20
_V2_TRANSITION_MIN, _V2_TRANSITION_MAX = 0.05, 0.10
_V2_MARKET_MIN = 0.70
_V2_SENTENCE_MAX_WORDS = 30
_V2_FLESCH_MIN = 50

# A sentence that credits a figure to CMI in so many words.
_CMI_NAMED_RE = re.compile(_CMI_NAME, re.IGNORECASE)

# Placeholder figures that must never print (§3.9): "USD 2024", "a stated rate", a bare "%" with no
# number in front of it, and a leftover bracketed sample shape.
_V2_PLACEHOLDER_RES = (
    re.compile(r"\bUSD\s*20[12]\d\b", re.IGNORECASE),
    re.compile(r"\ba\s+stated\s+rate\b", re.IGNORECASE),
    re.compile(r"(?<![\d.,])%"),
    re.compile(r"<[A-Z][a-z]+(?: [A-Za-z]+)*>"),
)


def _is_market_section(s: dict) -> bool:
    import planning
    return bool(s.get("sop")) and s["sop"][0] in planning.BODY_TAGS


_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
          r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?")
# A day of month in the three shapes a date is written: "15, 2026", "15th of September", "September 15th". The month
# name is capitalised on purpose, so the verb "may" never matches; "March 15%" and "June 1,500" are figures, not dates.
_DATE_DAY_RE = re.compile(
    r"\b\d{1,2}, (?=20\d{2}\b)"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?={_MONTH}\b)"
    rf"|(?P<month>\b{_MONTH} )\d{{1,2}}(?:st|nd|rd|th)?\b(?![\d%]|\.\d|,\d)"
)


def drop_date_days(text: str) -> str:
    """`text` without the day number of any date, in either order ("September 18, 2026", "18 September 2026",
    "18th of September", "September 18th"); the month and year stay. A day-of-month is calendar context the same way a
    year is, never a figure whose identity a sentence must carry."""
    return _DATE_DAY_RE.sub(lambda m: m.group("month") or "", text or "")


def _fact_numbers(text: str) -> set[str]:
    """facts._numbers, normalized numeric tokens ('561.7', '6.4') — imported lazily (see block comment).
    A date's day ("September 15, 2026" or "15 September 2026") is dropped first (drop_date_days): a
    day-of-month is calendar context the same way a year is, never a figure whose identity a sentence must carry."""
    import facts
    return set(facts._numbers(drop_date_days(text)))


def _fact_numbers_with_words(text: str) -> set[str]:
    """`_fact_numbers` plus the cardinals a fact spells in words ("Sixty-three percent" carries "63"), for every
    place a FACT's own text/detail/source builds the reference set. Never applied to a draft sentence: a draft's
    spelled "three trends" is prose, not a figure it must trace."""
    import facts
    return set(facts.fact_numbers(drop_date_days(text)))   # a date's day is dropped in either order


def item_numbers(item: dict) -> set[str]:
    """Every figure an item allows a draft to state: its text, detail, source label and source passage, plus the day, month and year of its event date (no leading zeros)."""
    return (_fact_numbers_with_words(item.get("text", "")) | _fact_numbers_with_words(item.get("detail", ""))
            | _fact_numbers_with_words(item.get("source", "")) | _fact_numbers_with_words(item.get("passage", ""))
            | {str(int(p)) for p in re.findall(r"\d+", str(item.get("event_date") or ""))})


def _v2_block_words(sections: list[dict], sponsor_text: str = "") -> dict:
    """Words per block, measured on the real text with the sponsor paragraph substituted in (§3.6b):
    {intro, transition, market, per_section, total}."""
    blocks = {"intro": 0, "transition": 0, "market": 0}
    per_section: dict[str, int] = {}
    for s in sections:
        tag = s["sop"][0] if _is_market_section(s) else ("transition" if s.get("sop") == ["transition"] else "intro")
        n = sum(_words(_sponsor_replacement(p, sponsor_text)) for p in s["paragraphs"])
        if tag == "intro":
            blocks["intro"] += n
        elif tag == "transition":
            blocks["transition"] += n
        else:
            blocks["market"] += n
            per_section[tag] = n
    blocks["per_section"] = per_section
    blocks["total"] = blocks["intro"] + blocks["transition"] + blocks["market"]
    return blocks


def block_share_problems(sections: list[dict], sponsor_text: str = "") -> list[str]:
    """Hard caps on each block's share of the body words (§3.6b): intro <= 20%, transition 5-10%,
    market >= 70%. There is no repair call and no retry (user decision, §3.6b): a miss is reported for
    the content team to trim by hand."""
    b = _v2_block_words(sections, sponsor_text)
    total = b["total"]
    out: list[str] = []
    if total > 0:
        if b["intro"] / total > _V2_INTRO_CAP:
            out.append(f"the publisher intro is {b['intro']} words = {b['intro'] / total:.0%} of the body (cap 20%)")
        t_share = b["transition"] / total
        if not (_V2_TRANSITION_MIN <= t_share <= _V2_TRANSITION_MAX):
            out.append(f"the transition is {b['transition']} words = {t_share:.0%} of the body (band 5-10%)")
        if b["market"] / total < _V2_MARKET_MIN:
            out.append(f"the market block is {b['market']} words = {b['market'] / total:.0%} of the body (minimum 70%)")
    return out


def block_order_problems(sections: list[dict]) -> list[str]:
    """The body runs intro -> transition -> market with zero switches back to the publisher's subject
    (§3.6b). The class sequence must be monotone: some P (untagged), then some T, then only M."""
    seen_trans = seen_market = False
    for s in sections:
        cls = "T" if s.get("sop") == ["transition"] else ("P" if not _is_market_section(s) else "M")
        if cls == "M":
            seen_market = True
        elif cls == "T" and seen_market:
            return ["the article returns to the transition after the market block has started"]
        elif cls == "P" and (seen_trans or seen_market):
            return ["the article returns to the publisher's opening after the transition or the market block has started"]
        if cls == "T":
            seen_trans = True
    return []


def v2_structure_problems(title: str, sections: list[dict], plan: dict, inp) -> list[str]:
    """The written draft carries the plan's validated structure: the plan's exact title, every SOP
    section present in the plan's order with the plan's exact heading, and exactly the plan's 2-3 MSQ
    headings, each the MSQ's own text (§3.9 hard check 1)."""
    problems: list[str] = []
    if title.strip() != str(plan.get("title") or "").strip():
        problems.append(f"the title is not the plan's validated title ({title!r} vs {plan.get('title')!r})")
    got_sops = [s["sop"][0] for s in sections if _is_market_section(s)]
    want_sops = [p["sop"] for p in plan["sections"]]
    if got_sops != want_sops:
        problems.append(f"market sections appear as {got_sops}, the plan's order is {want_sops}")
    question_headings: list[str] = []
    for s in sections:
        if not _is_market_section(s):
            continue
        heading = (s.get("heading") or "").strip()
        planned = next((p["heading"] for p in plan["sections"] if p["sop"] == s["sop"][0]), None)
        if planned is not None and heading != planned.strip():
            problems.append(f'the {s["sop"][0]} heading is {heading!r}, the plan\'s was {planned!r}')
        if heading.endswith("?"):
            question_headings.append(heading)
    msqs = {q["question"].strip() for q in inp.questions if q.get("answerable")}
    for h in question_headings:
        if h not in msqs:
            problems.append(f"the question heading {h!r} is not one of the MSQs")
    for p in plan["sections"]:
        if p.get("msq") and p["heading"].strip() not in [h.strip() for h in question_headings]:
            problems.append(f'the planned question heading {p["heading"]!r} is missing from the draft')
    if not 2 <= len(question_headings) <= 3:
        problems.append(f"{len(question_headings)} heading(s) are questions, want 2-3")
    return problems


def v2_placeholder_figure_problems(sections: list[dict], faq: list[dict] = ()) -> list[str]:
    """Placeholder shapes must never print (§3.9): "USD <year>", "a stated rate", a bare "%", a leftover
    bracketed sample shape."""
    out: list[str] = []
    for s in sections:
        label = (s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro")
        for p in s["paragraphs"]:
            for rx in _V2_PLACEHOLDER_RES:
                m = rx.search(p)
                if m:
                    out.append(f"a placeholder figure {m.group(0)!r} appears in {label}")
    for qa in faq:
        for rx in _V2_PLACEHOLDER_RES:
            m = rx.search(str(qa.get("answer") or ""))
            if m:
                out.append(f"a placeholder figure {m.group(0)!r} appears in the FAQ answer to {str(qa.get('question', ''))[:60]!r}")
    return out


def v2_number_trace_problems(sections: list[dict], faq: list[dict], inp, sponsor_text: str) -> list[str]:
    """Every number in the draft and the FAQ traces to a fact-sheet entry, a selected evidence item, a
    guest publisher point, the sponsor text or the market name (§3.9, per §3.2's "nothing third")."""
    allowed: set[str] = set()
    if inp is not None:
        for i in inp.items.values():
            allowed |= item_numbers(i)  # a source domain can carry digits ("zz8020.com"); an event date gives its day
        for pt in inp.points:
            allowed |= _fact_numbers_with_words(pt["text"])
        allowed |= _fact_numbers_with_words(sponsor_text) | _fact_numbers_with_words(inp.market_name)
    drafts: list[tuple[str, str]] = [
        (str((s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro")), p)
        for s in sections for p in s["paragraphs"]
    ]
    drafts += [(f"FAQ: {str(qa.get('question', ''))[:50]}", str(qa.get("answer") or "")) for qa in faq]
    out: list[str] = []
    for label, text in drafts:
        if sponsor_text:
            text = _sponsor_replacement(text, sponsor_text)
        for n in sorted(_fact_numbers(text)):
            if re.fullmatch(r"(?:19|20)\d\d", n):
                continue        # a plain year is context; the figure it dates is checked in its own sentence
            if n not in allowed:
                out.append(f"{label}: the number {n} appears in no fact-sheet entry, evidence item or guest point")
    return out


def v2_outside_source_problems(sections: list[dict], inp, faq: list[dict] = ()) -> list[str]:
    """No outside source is named anywhere in the post (the product owner's rule: CMI is the only source an article names). A sentence is
    reported when it names a non-CMI source: an attribution frame ("according to X", "per X", "X reported that", "a survey by X",
    "(X, 2026)"), a research-firm-shaped name, or the bare name of a source the fact sheet lists (a two-word publication, a host). A
    company that is the actor of its own development ("Adobe forecast that its own traffic ...", "Netcore Unbxd launched ...") is the
    actor and never trips it: only attribution contexts count (outside_sources.allowed_names). The FAQ answers are held to the same
    rule. The retained paragraph's own words are not the writer's and are blanked out first."""
    import outside_sources
    allowed = outside_sources.allowed_names(inp)
    srcs = outside_sources.source_names(inp, allowed)
    out: list[str] = []
    # the trends and sub-segment sections may credit a supporting figure to the public regulatory or statistics body that
    # published it (the content team's rule, 2026-11-20): there every other outside name is still a problem
    named = {"trends", "subsegment"}
    drafts = [(str((s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro")), p,
               bool(s.get("sop")) and s["sop"][0] in named)
              for s in sections for p in s["paragraphs"]]
    drafts += [(f"FAQ: {str(qa.get('question', ''))[:50]}", str(qa.get("answer") or ""), False) for qa in faq]
    for label, p, regulatory_ok in drafts:
        for line in _sponsor_replacement(p, " ").split("\n"):
            for sentence in sentsplit.split(line):
                names = outside_sources.attributing_names(sentence, allowed, srcs, regulatory_ok=regulatory_ok)
                if names:
                    out.append(f"{label}: names an outside source ({', '.join(names)}): {sentence.strip()[:100]!r}")
    return out


def v2_outside_figure_credit_problems(sections: list[dict], inp) -> list[str]:
    """A figure taken from an outside report or news item (a gap-filled headline, an evidence figure) is never credited to CMI (§3.2):
    a sentence that names CMI and carries a figure that only an outside fact owns is reported. A figure CMI's own facts also carry is
    CMI's."""
    out: list[str] = []
    if inp is None:
        return out
    cmi_figs: set[str] = set()
    outside: list[tuple[str, set[str]]] = []
    for i in inp.items.values():
        # digits only: a spelled small number ("two") is prose, not an identifying figure
        figs = {n for n in _fact_numbers(i["text"]) | _fact_numbers(i.get("detail", "")) if not re.fullmatch(r"(?:19|20)\d\d", n)}
        if i.get("source") in ("CMI report", "", None):
            cmi_figs |= figs
        elif i["kind"] in ("size", "forecast", "cagr", "evidence") and figs:
            outside.append((i["id"], figs))
    if not outside:
        return out
    for s in sections:
        label = str((s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro"))
        for p in s["paragraphs"]:
            for sentence in sentsplit.split(_sponsor_replacement(p, " ").replace("\n", " ")):
                if not _CMI_NAMED_RE.search(sentence):
                    continue
                nums = {n for n in _fact_numbers(sentence) if not re.fullmatch(r"(?:19|20)\d\d", n)} - cmi_figs
                for fid, figs in outside:
                    if nums & figs:
                        out.append(f"{label}: figures from an outside fact ({fid}) sit in a sentence that credits CMI")
                        break
    return out


def v2_faq_problems(faq: list[dict], plan: dict, inp, sections: list[dict], planned_only: bool = True) -> list[str]:
    """The FAQ is MSQs only (§3.8): every question is the verbatim text of a planned, answerable MSQ from
    the plan's faq list, every figure in an answer traces to that question's own facts or the draft, and an
    answer is one or two sentences of 40 to 60 words."""
    out: list[str] = []
    planned_questions: set[str] = set()
    if inp is not None:
        q_by_id = {q["id"]: q for q in inp.questions}
        planned_questions = {q_by_id[qid]["question"].strip() for qid in (plan.get("faq") or []) if qid in q_by_id}
    for qa in faq if planned_only else ():
        if str(qa.get("question") or "").strip() not in planned_questions:
            out.append(f"the FAQ question {str(qa.get('question'))[:70]!r} is not a planned MSQ")
    if inp is None:
        return out
    import faqs
    draft_nums: set[str] = set()
    for s in sections:
        for p in s["paragraphs"]:
            draft_nums |= _fact_numbers(_sponsor_replacement(p, " "))
    for qa in faq:
        answer = str(qa.get("answer") or "")
        words = len(answer.split())
        sentences = [s for s in sentsplit.split(answer) if s.strip()]
        if words > FAQ_ANSWER_MAX_WORDS:
            out.append(f"the FAQ answer to {str(qa.get('question'))[:50]!r} runs {words} words; an MSQ answer is "
                       "40 to 60 words in all")
        if len(sentences) > 2:
            out.append(f"the FAQ answer to {str(qa.get('question'))[:50]!r} holds {len(sentences)} sentences; an MSQ "
                       "answer is one or two")
        q = next((q for q in inp.questions if q["id"] == qa.get("id")), None)
        if q is None:
            continue
        src_nums: set[str] = set()
        for i in faqs.sources_for_question(q, inp):
            src_nums |= item_numbers(i)  # a source domain can carry digits ("zz8020.com"); an event date gives its day
        for n in sorted(_fact_numbers(str(qa.get("answer") or ""))):
            if re.fullmatch(r"(?:19|20)\d\d", n):
                continue
            if n not in src_nums and n not in draft_nums:
                out.append(f"the FAQ answer to {str(qa.get('question'))[:50]!r} states {n}, which neither its facts nor "
                           "the draft carry")
    return out
# Product rule: every sentence must be understandable by itself — no sentence may open with a
# pointing word that leans on an earlier sentence for its subject.
_VAGUE_OPENER_RE = re.compile(r"^(?:this|that|these|those|such)\b|^(?:it|they)\s+(?:means|shows|points|suggests|implies|explains|matters|leads|signals|reflects|reveals|indicates|helps|makes|keeps|gives|adds)\b", re.IGNORECASE)
_VAGUE_LEADING_CHARS = "\"' \u201c\u2018()"
_VAGUE_BULLET_MARKERS = ("- ", "• ")


def v2_vague_reference_problems(sections: list[dict], faq: list[dict] = ()) -> list[str]:
    """Sentences that open with a pointing word, in EVERY section (opening, transition, market) and
    every FAQ answer: read alone, the sentence never says what "this/that/these/those/it" refers to.
    The retained sponsor paragraph is exempt — the token is blanked, since the sponsor's wording is
    not ours to judge — as are FAQ questions (only answers are judged)."""
    out: list[str] = []

    def flagged(label: str, text: str) -> list[str]:
        hits: list[str] = []
        for line in text.split("\n"):
            line = line.strip()
            for marker in _VAGUE_BULLET_MARKERS:
                if line.startswith(marker):
                    line = line[len(marker):].strip()
                    break
            for sentence in sentsplit.split(line):
                sentence = sentence.lstrip(_VAGUE_LEADING_CHARS).strip()
                if len(sentence.split()) < 3:
                    continue
                if _VAGUE_OPENER_RE.search(sentence):
                    hits.append(f'{label}: "{sentence[:70]}" opens with a pointing word')
        return hits

    for s in sections:
        label = (s.get("heading") or "").strip() or (
            "the opening" if not s.get("sop")
            else "the transition" if s.get("sop") == ["transition"] else s["sop"][0])
        for p in s.get("paragraphs") or []:
            out.extend(flagged(label, _sponsor_replacement(p, " ")))
    for qa in faq:
        label = f"FAQ answer to {str(qa.get('question') or '')[:40]!r}"
        out.extend(flagged(label, str(qa.get("answer") or "")))
    return out


_CATEGORY_FILLER = frozenset({"and", "the", "of", "for", "other", "others"})


def _category_words(name: str) -> set[str]:
    """The words a category must show in the article. A parenthesis only lists what the category holds ("Others (Banking and
    Finance, ...)"), so it is not required, and "Others" itself names no category."""
    import facts
    name = re.sub(r"\([^)]*\)", " ", name)
    return {w for w in facts._norm(name).split() if w not in _CATEGORY_FILLER and len(w) > 1}


def _stems(text: str) -> set[str]:
    """The stemmed words of a text ("enterprises" and "enterprise" read the same)."""
    import facts
    return {facts._stem(w) for w in facts._norm(text).split()}


def _category_stems(name: str) -> set[str]:
    import facts
    return {facts._stem(w) for w in _category_words(name)}


def category_named(name: str, seen: set[str]) -> bool:
    """Every word of the category shows in `seen` (stemmed words). A report's cut-off category word ("Letters And Envelop")
    counts when a seen word starts with it, and a seen word counts when the category word starts with it."""
    def has(w: str) -> bool:
        return w in seen or (len(w) >= 5 and any(s.startswith(w) or (len(s) >= 5 and w.startswith(s)) for s in seen))
    words = _category_stems(name)
    return bool(words) and all(has(w) for w in words)


def _analysed_subsegments(inp, plan) -> list[dict]:
    """The two sub-segments the article analyses, {"split", "name"}: the plan's own (validate_plan's sub_segments), else the pair
    fixed before the news search (inp.subsegments), else the pair validate_plan's defaults would pick (planning.default_subsegments),
    so the figure rule and the plan can never disagree about which categories are analysed."""
    for p in (plan.get("sections") or []) if isinstance(plan, dict) else []:
        if p.get("sop") == "subsegment" and p.get("sub_segments"):
            return list(p["sub_segments"])
    fixed = list(getattr(inp, "subsegments", None) or [])
    if fixed:
        return fixed
    import planning
    return planning.default_subsegments(list(getattr(inp, "segments", None) or []))


def v2_report_figure_problems(sections: list[dict], inp, plan: dict | None = None) -> list[str]:
    """The market's main CMI figures reach the article: the size, forecast and growth rate and the leading and fastest-growing
    regions in the market-size section, the stated share or value of each analysed sub-segment in the sub-segment section, and
    every segment split's categories by name. The segmentation section only names segment types and their sub-segments, so a
    split's leader and shares are required only for the sub-segments the article analyses (in the sub-segment section), never for
    a split it does not analyse. A figure counts when its number is in its own section (a year does not count); a category counts
    when all its words sit in the segmentation or sub-segment text."""
    import facts
    import planning
    if inp is None:
        return []
    market = " ".join(p for s in sections if _is_market_section(s) for p in s["paragraphs"])
    market_numbers = _fact_numbers(market)
    ctx_raw = " ".join(p for s in sections if s.get("sop") and s["sop"][0] == "report_context" for p in s["paragraphs"])
    ctx_words = {facts._stem(w) for w in facts._norm(ctx_raw).split()}
    sub_raw = " ".join(p for s in sections if s.get("sop") and s["sop"][0] == "subsegment" for p in s["paragraphs"])
    sub_numbers = _fact_numbers(sub_raw)
    seg_text = facts._norm(" ".join(p for s in sections if s.get("sop") and s["sop"][0] in ("segmentation", "subsegment")
                                    for p in s["paragraphs"]))
    seg_words = {facts._stem(w) for w in seg_text.split()}
    analysed = _analysed_subsegments(inp, plan)
    analysed_items = {f"{g['id']}.i{k}" for g in inp.segments for v in analysed
                      if facts._norm(g["type"]) == facts._norm(v.get("split", ""))
                      for k, name in enumerate(g["items"]) if facts._norm(name) == facts._norm(v.get("name", ""))}
    out: list[str] = []
    for fid, it in inp.items.items():
        if it["kind"] in ("size", "forecast", "cagr"):
            figures = {n for n in _fact_numbers_with_words(it["text"]) if not re.fullmatch(r"(?:19|20)\d\d", n)}
            missing = sorted(figures - market_numbers)
            if missing:
                out.append(f"{it['text']}: the figure {', '.join(missing)} is not stated in the article")
        elif it["kind"] == "segment_item":
            if fid not in analysed_items:
                continue
            figures = {n for n in _fact_numbers_with_words(it["text"].split(":", 1)[-1]) if not re.fullmatch(r"(?:19|20)\d\d", n)}
            missing = sorted(figures - sub_numbers)          # the analysed sub-segment's share belongs to its own section
            if missing:
                out.append(f"{it['text']}: the figure {', '.join(missing)} is not stated in the sub-segment section")
        elif it["kind"] == "regions" and "report_context" in it["sections"] and not it.get("auto"):
            m = re.match(r"(?:Leading|Fastest-growing) region:\s*([^()]+?)\s*(?:\(|$)", it["text"])
            if m and _category_stems(m.group(1)) and not category_named(m.group(1), ctx_words):
                out.append(f"{m.group(1)} (the {it['text'].split(':', 1)[0].lower()}) is not named in the market-size section")
    for seg in inp.segments:
        absent = [c for c in seg["items"] if _category_stems(c) and not category_named(c, seg_words)]
        if absent:
            out.append(f"segmentation by {seg['type']}: {', '.join(absent)} not named in the segmentation or sub-segment text")
    sub_words = {facts._stem(w) for w in facts._norm(sub_raw).split()}
    for v in analysed:
        name = v.get("name", "")
        if _category_stems(name) and not category_named(name, sub_words):
            out.append(f"sub-segment {name} ({v.get('split', '')}) is not named in the sub-segment section")
    return out


def v2_trend_shape_problems(sections: list[dict]) -> list[str]:
    """The trends section is a lead-in paragraph, then three trends, each a sub-heading followed by one paragraph (the content
    team's spec, 2026-11-19). Reads the sections WITH their sub-headings. (A trend need not open with a figure or a year: dropped
    from the SOP 2026-11-18.)"""
    sec = next((s for s in sections if "trends" in (s.get("sop") or [])), None)
    if sec is None:
        return ["there is no trends section"]
    lead, blocks = subheads.split_blocks(sec.get("paragraphs") or [])
    out: list[str] = []
    if not lead:
        out.append("the trends section has no lead-in paragraph")
    if len(blocks) != subheads.TRENDS_PER_SECTION:
        out.append(f"the trends section has {len(blocks)} sub-headed trend(s), not {subheads.TRENDS_PER_SECTION}")
    for i, (heading, paras) in enumerate(blocks, 1):
        if len(paras) != subheads.PARAGRAPHS_PER_TREND:
            out.append(f"trend {i} ({heading[:50]!r}) has {len(paras)} paragraph(s), not {subheads.PARAGRAPHS_PER_TREND}")
    return out


SPEC_PARAGRAPH_WORDS = (70, 140)     # "approximately 100 words" per trend and per sub-segment, with room either side


def spec_paragraph_length_notes(sections: list[dict]) -> list[str]:
    """Soft notes: a trend's paragraph or a sub-segment's paragraph far from the spec's approximately 100 words. Reads the
    sections WITH their sub-headings."""
    lo, hi = SPEC_PARAGRAPH_WORDS
    out: list[str] = []
    for s in sections:
        sop = (s.get("sop") or [""])[0]
        if sop not in ("trends", "subsegment"):
            continue
        _, blocks = subheads.split_blocks(s.get("paragraphs") or [])
        for heading, paras in blocks:
            words = sum(len(p.split()) for p in paras)
            if not lo <= words <= hi:
                out.append(f"{sop} {heading[:50]!r}: {words} words (about 100 expected)")
    return out


def v2_subsegment_shape_problems(sections: list[dict]) -> list[str]:
    """The sub-segment section is two sub-segments, each under its own descriptive sub-heading with one paragraph (the content
    team's spec, 2026-11-19). Reads the sections WITH their sub-headings."""
    sec = next((s for s in sections if "subsegment" in (s.get("sop") or [])), None)
    if sec is None:
        return ["there is no sub-segment section"]
    _, blocks = subheads.split_blocks(sec.get("paragraphs") or [])
    out: list[str] = []
    if len(blocks) != 2:
        out.append(f"the sub-segment section has {len(blocks)} sub-headed sub-segment(s), not 2")
    for heading, paras in blocks:
        if len(paras) != 1:
            out.append(f"sub-segment {heading[:50]!r} has {len(paras)} paragraph(s), not 1")
    return out


def v2_heading_shape_problems(sections: list[dict], plan: dict, inp, market_name: str) -> list[str]:
    """The shape of every market section's heading (§3.9): a planned MSQ's heading IS its question's
    text, and any other heading is a short SOP-topic phrase naming the market — never a question."""
    import planning
    out: list[str] = []
    for s in sections:
        if not _is_market_section(s):
            continue
        sop = s["sop"][0]
        p = next((p for p in plan["sections"] if p["sop"] == sop), None)
        if p is None:
            continue
        heading = (s.get("heading") or "").strip()
        if p.get("msq"):
            question = next(q["question"] for q in inp.questions if q["id"] == p["msq"])
            if heading != question:
                out.append(f"the {sop} heading {heading!r} is not its planned question")
        else:
            reason = planning.heading_problem(heading, sop, market_name, [q["question"] for q in inp.questions])
            if reason is not None:
                out.append(f"the {sop} heading {heading!r} is not a clean topic heading ({reason})")
    return out


# A deliberate copy of the publisher module's _JARGON_RE measurement pattern — checks cannot import publisher
# (a circular import), so the two must be kept in step by hand.
_OPENING_JARGON_RE = re.compile(r"\d+(?:[.,]\d+)?\s?(?:kb|mb|gb|tb|ms|hz|khz|mhz|ghz|mg|mcg|kg|km|kph|mph|mm|cm|ml|kw|kwh|mw|gw|psi|rpm|bpm|hp)\b|\b(?:kilobytes?|megabytes?|gigabytes?|terabytes?|milliseconds?|kilograms?|kilometres?|kilometers?|kilowatts?|megawatts?|gigawatts?|horsepower|milligrams?)\b", re.IGNORECASE)


def v2_opening_jargon_notes(sections: list[dict]) -> list[str]:
    """Soft notes: the opening and the transition must be plain-English blocks (the publisher's voice),
    so any measurement that reaches them is surfaced — the market sections may keep their measurements."""
    out: list[str] = []
    for s in sections:
        sop = s.get("sop") or []
        if sop and sop != ["transition"]:
            continue
        label = "the opening" if not sop else "the transition"
        for p in s.get("paragraphs") or []:
            for m in _OPENING_JARGON_RE.finditer(_sponsor_replacement(p, " ")):
                note = f"{label} holds the measurement {m.group(0).lower()!r}"
                if note not in out:
                    out.append(note)
    return out


# Passive voice, measured for the soft active-voice check: a form of be, an optional adverb ending in -ly, then a
# past participle — a word ending in -ed or -en, or one of the irregular participles listed beside them.
# Participles that read as plain adjectives (a state, not an agentless passive) are kept out of the count, so
# ordinary descriptive sentences are not flagged.
_V2_PASSIVE_ADJ_WORDS = frozenset({
    "based", "limited", "related", "interested", "concerned", "expected", "estimated", "projected", "forecast",
    "named", "listed", "called", "located", "focused", "positioned", "fragmented", "mixed", "established",
    "advanced", "connected", "integrated", "designed",
})
_V2_PASSIVE_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+(?:\w+ly\s+)?(?P<part>built|made|done|seen|known|given|held|led|run"
    r"|set|put|paid|sold|bought|found|shown|taken|chosen|driven|spent|kept|won|lost|brought|\w+(?:ed|en))\b",
    re.IGNORECASE,
)


def v2_active_voice_notes(sections: list[dict]) -> list[str]:
    """Soft notes for the active-voice rule: a body sentence is passive when a form of be sits beside a past
    participle with no actor in the verb group, and at most one sentence in six may be such a sentence. The
    judgement is grammatical only, so a participle that reads as a plain adjective is not counted, and the
    retained sponsor paragraph's own wording is blanked the way the other sentence checks blank it. The notes
    carry the offending sentences so the rate can be tuned against real drafts."""
    sentences = [s2.strip() for s in sections for p in s.get("paragraphs") or []
                 for s2 in sentsplit.split(_sponsor_replacement(p, " ")) if s2.strip()]
    passive = [s2 for s2 in sentences
               if (m := _V2_PASSIVE_RE.search(s2)) is not None
               and m.group("part").lower() not in _V2_PASSIVE_ADJ_WORDS]
    if not sentences or len(passive) <= len(sentences) / 6:
        return []
    return [s2[:90] for s2 in passive[:4]]


# Names of the soft checks DISCONNECTED from run_checks_v2's results, on the owner's instruction
# ('remove all these SOPs'): the code that produces them is kept untouched above, the results just no
# longer surface in the draft's checks list. Re-enable by emptying this set. The names are derived
# from the same constants that build them inside run_checks_v2, so the strings keep matching there.
def v2_empty_section_problems(sections: list[dict]) -> list[str]:
    """Market sections with no text, and any paragraph carrying an editor placeholder ("[EDITOR: ...]"). A section that would be
    empty is written again by writer.refill_empty_sections, so a hit here means that step was skipped or failed."""
    import planning
    out = []
    for s in sections:
        label = (s.get("heading") or "").strip() or (s.get("sop") or ["the opening"])[0]
        if s.get("sop") and s["sop"][0] in planning.BODY_TAGS and not any(str(p).strip() for p in s["paragraphs"]):
            out.append(f"{label}: the section has no text")
        out += [f"{label}: carries an editor placeholder: {str(p).strip()[:70]!r}" for p in s["paragraphs"] if "[EDITOR" in str(p)]
    return out


V2_US_EVIDENCE_CHECK_NAME = "U.S. section rests on report facts (thin U.S. evidence): verify (soft)"
V2_VAGUE_CHECK_NAME = "Every sentence names what it refers to (none opens with this, that, these, those or a bare pronoun)"

V2_DISCONNECTED_CHECKS = frozenset({
    V2_VAGUE_CHECK_NAME,
    f"Uses {LONGTAIL_MIN_USED}-{LONGTAIL_MAX_USED} long-tail keywords (soft)",
    "Every assigned long-tail is used in its own section (soft)",
    "No long-tail phrase is pasted as a noun pile (soft)",
    f"No sentence over {_V2_SENTENCE_MAX_WORDS} words (soft)",
    f"Readability Flesch >= {_V2_FLESCH_MIN} (soft)",
})


# ===================================================================================================
# run_checks_v2 — the v2 chain's check list (§3.9): the kept checks from the old run_checks, the new
# hard checks (the plan's validated structure, block shares and order, placeholder figures, number
# traces, outside-source attribution, FAQ = MSQs, planning's title problems) and the new soft checks
# (body length, long-tail, sentence length, Flesch, tertiary terms). A failed hard check is a
# problem report for the content team — there is no repair call and no retry.
# ===================================================================================================


def link_domain_problems(sections: list[dict], report_url: str | None, link_report: bool, client_list: list) -> list[str]:
    """What is wrong with where the link tokens of the sections would render (pipeline.expand_segments resolves them the same
    way): a [[CMI_LINK]] must resolve to the report's own URL, and there must be none when no report is linked; a
    [[CLIENT_LINK]] must resolve to a URL on its own client's domain, never CMI's or another client's. `sections` carry the tokens."""
    import clients as clients_mod
    import config
    import pipeline
    table = clients_mod.link_table(client_list)
    owner = {l["id"]: c for c in client_list for l in c.links}
    out: list[str] = []
    for s in sections:
        for p in s["paragraphs"]:
            for m in pipeline._LINK_TOKEN_RE.finditer(p):
                url = pipeline._cmi_link_segments(m.group(0), report_url, table)[0][1]
                if m.group(1) is not None:
                    if not link_report:
                        out.append(f"the CMI link {m.group(1)!r} is present although no report is linked")
                    elif report_url is not None and not (url and config.same_url(url, report_url)):
                        out.append(f"the CMI link {m.group(1)!r} goes to {url!r}, not the report {report_url!r}")
                    continue
                client = owner.get(m.group(2))
                if client is None:
                    continue    # an unknown link id renders as plain words; link_problems reports it
                if not url or config.is_cmi_url(url) or clients_mod.registrable_host(url) != client.host:
                    out.append(f"the link {m.group(3)!r} of {client.host} goes to {url!r}, not to {client.host}")
    return out


def run_checks_v2(
    title: str, sections: list[dict], plan: dict, inp, faq: list[dict] | None = None,
    sponsor_brand_terms: list[str] = (), sponsor_text: str = "",
    report_text: str = "", report_name: str = "",
    selection: dict | None = None, hits: list | None = None,
    include_disconnected: bool = False, humanized: bool = False, report_url: str | None = None,
) -> list[CheckResult]:
    """`report_url` is the page the CMI link must render to (the link-domain check skips that half when it is None). `humanized` is for a draft a person has edited after the run: the checks that only prove the generator
    followed its own plan (the plan's title, headings and order, planned FAQ questions, a keyword in its assigned
    section) are replaced by the SOP rules they stand for — 2-3 question headings, every keyword used somewhere —
    because an editor may legitimately change any of those. Every content rule runs unchanged."""
    import planning

    faq = list(faq or [])
    # the trends' sub-headings live inside `paragraphs`; every check below reads the sections without them, and only
    # the trend-shape check reads the raw ones
    raw_sections = sections
    sections = subheads.strip_subheads(sections)
    import clients as clients_mod
    import config
    client_list = list(getattr(inp, "clients", None) or []) if config.CLIENT_REWRITE else []
    token_sections = sections
    if client_list:
        # the writer restated the client paragraph and wrote each link as a token: every check below reads the linked words as plain
        # text, and only the client-link checks read the tokens
        sections = clients_mod.plain_sections(sections)
        sponsor_text = clients_mod.original_text(client_list)       # the guest paragraph's own figures, never the client website's
        sponsor_brand_terms = []
    paragraphs = [p for s in sections for p in s["paragraphs"]]
    full = "\n".join(paragraphs)
    market_name = getattr(inp, "market_name", "") or report_name
    results: list[CheckResult] = []

    # ---- the client paragraph: restated by the writer, with every client link kept once, in the opening
    if client_list:
        link_issues = clients_mod.link_problems(token_sections, client_list)
        results.append(CheckResult("Client backlinks: every link present once, with its own words, in the opening",
                                   not link_issues, "; ".join(link_issues)))
        naming_issues = clients_mod.naming_problems(token_sections, client_list)
        results.append(CheckResult("Client not named or promoted: the backlink is its only mention",
                                   not naming_issues, "; ".join(naming_issues)))
        feature_issues = clients_mod.feature_problems(token_sections, client_list, market_name, getattr(inp, "intro_angle", "") or "",
                                                      [p.get("text", "") for p in getattr(inp, "points", None) or []])
        results.append(CheckResult("Client's offer not described: the opening speaks of the market, not of what the client sells",
                                   not feature_issues, "; ".join(feature_issues)))
    else:
        # ---- kept: the retained sponsor paragraph, placed once, unaltered, in the intro slot
        token_count = full.count(SPONSOR_TOKEN)
        placed = sum(p.count(SPONSOR_TOKEN) for p in paragraphs)
        non_token_overlap = _longest_shared_run(full.replace(SPONSOR_TOKEN, ""), sponsor_text) if sponsor_text else 0
        leaked = placed != 1 and non_token_overlap >= 6
        results.append(CheckResult(
            "Retained backlink paragraph placed once, unaltered",
            token_count == 1,
            (f"placed {token_count} time(s)" + (" — the model appears to have written out the retained "
             "paragraph's own words instead of the placeholder; check the intro manually" if leaked else "")),
        ))
        intro_paragraphs = sections[0]["paragraphs"] if sections else []
        in_intro_slot = token_count == 1 and any(SPONSOR_TOKEN in p for p in intro_paragraphs)
        results.append(CheckResult(
            "Retained paragraph sits in the intro, not mid-article",
            in_intro_slot,
            "" if in_intro_slot else "expected the placeholder exactly once in the unheaded intro section",
        ))


    # ---- kept: the CMI report link — exactly once, early, the market's first mention, correct anchor
    if getattr(inp, "link_report", True):
        cmi_links = re.findall(CMI_LINK_PATTERN, full)
        results.append(CheckResult("CMI report linked exactly once", len(cmi_links) == 1, f"found {len(cmi_links)}"))
        link_offset, link_is_first_mention, _ = cmi_link_placement(sections, sponsor_text, market_name)
        results.append(CheckResult(
            f"CMI link sits within the first {MAX_LINK_WORD_OFFSET} words",
            link_offset is not None and link_offset <= MAX_LINK_WORD_OFFSET,
            "no CMI link found" if link_offset is None else f"the link starts at word {link_offset}",
        ))
        if link_offset is not None:
            results.append(CheckResult(
                "The first mention of the market name is the CMI link",
                link_is_first_mention,
                "" if link_is_first_mention else f"{market_name!r} appears in plain text before the link",
            ))
        if report_name:
            anchor_matches_report = any(link.strip() == report_name.strip() for link in cmi_links)
            results.append(CheckResult(
                "CMI link anchor names the confirmed report",
                anchor_matches_report,
                "" if anchor_matches_report else f"expected {report_name!r}, found {cmi_links!r}",
            ))
    else:
        # An outside report stood in for CMI's: its figures are stated plainly, and neither CMI's report nor any other report is cited.
        cited = [m.group(0) for s in sections for p in s["paragraphs"] for m in [_REPORT_CITED_RE.search(p)] if m]
        results.append(CheckResult(
            "No report is cited (an outside report was used, so no report is named or credited to CMI)",
            not cited, "; ".join(dict.fromkeys(c.lower() for c in cited)),
        ))

    # ---- where each link goes once the tokens are resolved: the report link to the report, each client link to its own client
    domain_issues = link_domain_problems(
        token_sections, report_url, getattr(inp, "link_report", True), client_list)
    results.append(CheckResult("Every link goes to its own page: the report link to the report, each client link to its client",
                               not domain_issues, "; ".join(domain_issues)))

    # ---- the SOP's own rule, whether or not a report is linked: the market's full name is in the first 100 words
    name_at = market_name_offset(sections, sponsor_text, market_name)
    results.append(CheckResult(
        f"The market name appears within the first {MARKET_NAME_WORDS} words",
        name_at is not None and name_at <= MARKET_NAME_WORDS,
        "" if name_at is not None and name_at <= MARKET_NAME_WORDS else
        (f"{market_name!r} first appears at word {name_at}" if name_at is not None
         else f"{market_name!r} does not appear in any paragraph"),
    ))

    # ---- hard (§3.6a): the title passes planning's own hard title checks
    title_hard, title_soft = planning.title_problems(
        title, market_name, [b for b in (plan.get("title_basis") or [])], set(inp.items))
    results.append(CheckResult(
        "Title passes the plan's hard title checks",
        not title_hard,
        "; ".join(title_hard) if title_hard else "",
    ))
    if title_soft:
        results.append(CheckResult(
            "Title soft notes (soft)", True, "; ".join(title_soft),
        ))

    if humanized:
        # the SOP's own rule behind the plan's structure: 2-3 of the market headings are questions (MSQs)
        question_headings = [s for s in sections if _is_market_section(s) and (s.get("heading") or "").strip().endswith("?")]
        results.append(CheckResult(
            "2-3 headings are questions (most searched questions)",
            2 <= len(question_headings) <= 3, f"{len(question_headings)} question heading(s)"))
    else:
        # ---- hard (§3.9): the draft carries the plan's validated structure ...
        structure = v2_structure_problems(title, sections, plan, inp)
        results.append(CheckResult(
            "Draft structure matches the validated plan (title, SOP order, 2-3 MSQ headings)",
            not structure,
            "; ".join(structure) if structure else "",
        ))

        # ---- hard (§3.9): the SHAPE of each heading — question headings are their planned MSQ's text,
        # every other heading a short SOP-topic phrase naming the market and never a question
        heading_problems = v2_heading_shape_problems(sections, plan, inp, market_name)
        results.append(CheckResult(
            "Headings: question headings are planned MSQs, every other heading names its SOP topic and the market",
            not heading_problems,
            "; ".join(heading_problems) if heading_problems else "",
        ))

    # ---- hard (§3.9): every sentence names what it refers to — none opens with a pointing word
    vague_problems = v2_vague_reference_problems(sections, faq)
    results.append(CheckResult(
        V2_VAGUE_CHECK_NAME,
        not vague_problems,
        "; ".join(vague_problems[:6]) + (f" (+{len(vague_problems) - 6} more)" if len(vague_problems) > 6 else "")
        if vague_problems else "",
    ))

    # ---- soft (§3.9): the opening and transition are the publisher's plain-English blocks
    jargon_notes = v2_opening_jargon_notes(sections)
    results.append(CheckResult(
        "The opening and transition hold no measurements or units (soft)",
        not jargon_notes,
        "; ".join(jargon_notes) if jargon_notes else "",
    ))

    # ---- hard (§3.6b): intro -> transition -> market, with no switches back to the publisher's topic
    order_problems = block_order_problems(sections)
    results.append(CheckResult(
        "Block order: publisher intro, transition, then only market sections",
        not order_problems,
        "; ".join(order_problems) if order_problems else "",
    ))

    # ---- hard (§3.6b): intro <= 20%, transition 5-10%, market >= 70% of the body words
    share_problems = block_share_problems(sections, sponsor_text)
    results.append(CheckResult(
        "Block shares: intro <= 20%, transition 5-10%, market >= 70%",
        not share_problems,
        "; ".join(share_problems) if share_problems else "",
    ))

    # ---- hard (§3.9): every number in the draft and the FAQ traces to an allowed source
    trace_problems = v2_number_trace_problems(sections, faq, inp, sponsor_text)
    trace_bad = [p for p in trace_problems]
    results.append(CheckResult(
        "Every number traces to the fact sheet, evidence, guest points or sponsor",
        not trace_bad,
        "; ".join(trace_bad[:5]) + (f" (+{len(trace_bad) - 5} more)" if len(trace_bad) > 5 else "")
        if trace_bad else "",
    ))

    # ---- hard (§3.2): no outside source is named, and an outside figure is never credited to CMI
    source_problems = v2_outside_source_problems(sections, inp, faq)
    results.append(CheckResult(
        "No outside source is named",
        not source_problems,
        "; ".join(source_problems[:5]) + (f" (+{len(source_problems) - 5} more)" if len(source_problems) > 5 else "")
        if source_problems else "",
    ))
    credit_problems = v2_outside_figure_credit_problems(sections, inp)
    results.append(CheckResult(
        "Outside figures are never credited to CMI", not credit_problems, "; ".join(credit_problems),
    ))

    # ---- hard (§3.9): placeholder figures ("USD <year>", "a stated rate", bare "%") never print
    placeholder_problems = v2_placeholder_figure_problems(sections, faq)
    results.append(CheckResult(
        "No placeholder figures reached the draft",
        not placeholder_problems,
        "; ".join(placeholder_problems) if placeholder_problems else "",
    ))

    # ---- hard (§3.8): every FAQ question is a planned answerable MSQ, its figures traced
    faq_problems = v2_faq_problems(faq, plan, inp, sections, planned_only=not humanized)
    results.append(CheckResult(
        "FAQ answers' figures trace" if humanized else "FAQ questions are planned MSQs and their figures trace",
        not faq_problems,
        "; ".join(faq_problems) if faq_problems else "",
    ))

    # ---- kept: the market sections carry the SOPs' own requirements
    empty_problems = v2_empty_section_problems(sections)
    results.append(CheckResult("No empty sections or placeholders", not empty_problems, "; ".join(empty_problems)))
    sub_paragraphs = sum(len(s["paragraphs"]) for s in sections if "subsegment" in s["sop"])
    results.append(CheckResult("Two sub-segment analyses", sub_paragraphs >= 2, f"found {sub_paragraphs} sub-segment paragraph(s)"))
    trend_problems = v2_trend_shape_problems(raw_sections)
    results.append(CheckResult("Trends: three sub-headed trends, one paragraph each", not trend_problems, "; ".join(trend_problems)))
    sub_shape = v2_subsegment_shape_problems(raw_sections)
    results.append(CheckResult("Sub-segments: two, each under its own heading with one paragraph", not sub_shape, "; ".join(sub_shape)))
    spec_notes = spec_paragraph_length_notes(raw_sections)
    results.append(CheckResult("Trend and sub-segment paragraphs about 100 words (soft)", not spec_notes, "; ".join(spec_notes)))
    figure_problems = v2_report_figure_problems(sections, inp, plan)
    results.append(CheckResult("Report figures stated: market size, forecast, growth rate, the regions and the analysed sub-segments' figures",
                               not figure_problems, "; ".join(figure_problems[:8])))
    us_words = sum(_words(p) for s in sections if "country_us" in s["sop"] for p in s["paragraphs"])
    results.append(CheckResult("U.S. analysis is 100-200 words", 100 <= us_words <= 200, f"{us_words} words"))
    us_plan = next((p for p in (plan.get("sections") or []) if p.get("sop") == "country_us"), None) if isinstance(plan, dict) else None
    if us_plan is not None:
        n_us = len(planning.us_fact_ids(us_plan.get("facts") or [], inp.items))
        thin = n_us < planning._US_MIN_FACTS
        detail = ""
        if thin and us_plan.get("length") == "na_analysis":
            detail = (f"{n_us} verified U.S. fact(s): the section is a North America analysis built on the North America facts. "
                      "Check that it stays on North America and adds no figure")
        elif thin:
            detail = (f"{n_us} verified U.S. fact(s): the section is written from the report's own facts, framed for the U.S. Check that it "
                      "stays on the United States and adds no U.S. figure")
        results.append(CheckResult(V2_US_EVIDENCE_CHECK_NAME, not thin, detail))
    import content_rules
    us_problems = content_rules.us_only_problems(sections)
    results.append(CheckResult(
        "U.S. section covers the United States only (no other region or country)",
        not us_problems, "; ".join(us_problems[:4]) if us_problems else ""))
    negative = content_rules.negative_wording_problems(sections, faq, market_name)
    results.append(CheckResult(
        "Positive only: no restraint, challenge, risk or setback wording",
        not negative, "; ".join(negative[:4]) + (f" (+{len(negative) - 4} more)" if len(negative) > 4 else "") if negative else ""))
    whole = content_rules.text_reads_whole_problems(raw_sections, faq or [])
    results.append(CheckResult(
        "Text reads whole: no cut-off sentence, fragment, process wording or unresolved opening reference",
        not whole, "; ".join(whole[:4]) + (f" (+{len(whole) - 4} more)" if len(whole) > 4 else "") if whole else ""))
    repeated = content_rules.repeated_point_problems(
        sections, market_name=market_name,
        # every split and category name: the segmentation section lists them all and the sub-segment analysis names its own
        own_terms=[s.get("name", "") for s in (getattr(inp, "subsegments", None) or [])]
        + [i["text"].split(":", 1)[-1] + " " + i["text"].split(":", 1)[0].replace("Segmentation", "")
           for i in getattr(inp, "items", {}).values() if i.get("kind") == "segments"])
    results.append(CheckResult(
        "No point is made twice across sections",
        not repeated, "; ".join(repeated[:3]) + (f" (+{len(repeated) - 3} more)" if len(repeated) > 3 else "") if repeated else ""))

    news_items = [{"id": i["id"], "fact": i["text"]} for i in getattr(inp, "items", {}).values() if i.get("kind") == "evidence"]
    reuse = content_rules.evidence_reuse_problems(raw_sections, news_items, market_name, content_rules.evidence_homes(plan)) if news_items else []
    results.append(CheckResult(
        "Each piece of news evidence is cited in one section and in one trend only",
        not reuse, "; ".join(reuse[:3]) + (f" (+{len(reuse) - 3} more)" if len(reuse) > 3 else "") if reuse else ""))

    # ---- kept: CMI analyst opinion voice, 1-2 labelled statements
    opinions = count_cmi_opinions(paragraphs)
    results.append(CheckResult(
        f"CMI analyst opinion: {CMI_OPINIONS_MIN} to {CMI_OPINIONS_MAX} labelled statements",
        CMI_OPINIONS_MIN <= opinions <= CMI_OPINIONS_MAX,
        f"found {opinions}",
    ))

    # ---- kept: verbatim overlap with the report stays below 5%
    if report_text:
        # The segmentation section must list each split's categories by the report's own names, so the
        # report's taxonomy terms are masked: a segment list is required wording, not a copied line.
        taxonomy = [n for seg in (getattr(inp, "segments", None) or []) for n in (seg.get("items") or [])]
        overlap_pct, overlap_examples = _verbatim_overlap(
            paragraphs, [("CMI report", report_text)], report_name=report_name, ignore_terms=taxonomy)
        results.append(CheckResult(
            "Verbatim overlap with source material is below 5%",
            overlap_pct <= 5.0,
            f"{overlap_pct:.1f}% of draft words fall in a run of >= 10 words copied from a source"
            + (" — e.g. " + " | ".join(overlap_examples) if overlap_examples else ""),
        ))

    # ---- kept: recency — stale dated events and undated "trends" sources
    stale = _stale_event_mentions(sections)
    results.append(CheckResult(
        "Dated events cited are from the last 12 months",
        not stale,
        "stale: " + "; ".join(stale) if stale else "",
    ))
    if selection is not None and hits is not None:
        bad_trend_sources = []
        for e in selection.get("evidence") or []:
            if "trends" not in (e.get("use_for_all") or [e.get("use_for")]):
                continue
            m = re.fullmatch(r"W(\d+)", str(e.get("id", "")).strip())
            if not m or not 1 <= int(m.group(1)) <= len(hits):
                continue
            hit = hits[int(m.group(1)) - 1]
            if getattr(hit, "date", None) is None:
                bad_trend_sources.append(e.get("id"))
        results.append(CheckResult(
            "\"Trends\" facts are sourced from dated results, not undated pages",
            not bad_trend_sources,
            "" if not bad_trend_sources else f"background (undated) source(s) used as trends: {', '.join(bad_trend_sources)}",
        ))

    # ---- kept: the guest brand is never mentioned outside the retained paragraph
    non_sponsor = "\n".join(p for p in paragraphs if p.replace(SPONSOR_TOKEN, " ").strip()).lower()
    if client_list:
        # the client is named nowhere (the "Client not named" check reads the whole post, the link's words aside)
        sponsor_brand_terms = []
    brand_leaks = [t for t in sponsor_brand_terms if t and t.lower() in non_sponsor]
    results.append(CheckResult(
        "Guest brand not mentioned outside the retained paragraph",
        not brand_leaks,
        ", ".join(brand_leaks),
    ))

    # ---- soft (§3.9): body length 1,300-1,700 words (the trends carry three detailed paragraphs each)
    total = _words(full.replace(SPONSOR_TOKEN, sponsor_text)) if sponsor_text else _words(full)
    results.append(CheckResult("Length is 1,300-1,700 words (soft)", 1300 <= total <= 1700, f"{total} words"))

    # ---- soft (§3.9): 2-3 long-tail keywords used — counted against the phrases the PLAN assigned when it assigned at
    # least one (the writer is only on the hook for its own sections; the pool holds spares the plan never handed out).
    # With no assignment (or no plan) the whole pool is counted, as before.
    longtail_phrases = [lt["keyword"] for lt in getattr(inp, "longtails", [])]
    if longtail_phrases:
        lt_by_id = {lt["id"]: lt["keyword"] for lt in getattr(inp, "longtails", [])}
        plan_sections = (plan.get("sections") if isinstance(plan, dict) else None) or []
        assigned_ids = [s.get("longtail") for s in plan_sections if s.get("longtail")]
        assigned_phrases = [lt_by_id[lid] for lid in assigned_ids if lid in lt_by_id]
        pool = assigned_phrases or longtail_phrases
        body = full.replace(SPONSOR_TOKEN, " ")
        # A phrase counts as used when either the tight longtail_spans match or the loose per-word matcher
        # finds it: a keyword is a topic to cover, so its content words spread across one sentence (any
        # order, any inflection, ordinary words between) is a real use, same as the REORDER rule asks.
        used_lt = [kw for kw in pool if longtail_spans(body, kw) or keyword_words_in_sentence(body, kw)]
        if assigned_phrases:
            detail = (f"{len(used_lt)} of {len(assigned_phrases)} assigned used ({len(longtail_phrases)} in pool): "
                      + (", ".join(used_lt) or "none"))
        else:
            detail = f"{len(used_lt)} of {len(longtail_phrases)} used: " + (", ".join(used_lt) or "none")
        results.append(CheckResult(
            f"Uses {LONGTAIL_MIN_USED}-{LONGTAIL_MAX_USED} long-tail keywords (soft)",
            LONGTAIL_MIN_USED <= len(used_lt) <= LONGTAIL_MAX_USED,
            detail,
        ))
        # and each assigned phrase must appear in the section the plan gave it, not only somewhere in the post
        assigned_by_sop = {s["sop"]: s["longtail"] for s in plan_sections
                           if isinstance(s.get("sop"), str) and s.get("longtail")}
        missing_in_section = []
        for s in sections:
            tag = s["sop"][0] if _is_market_section(s) else ""
            kw = lt_by_id.get(assigned_by_sop.get(tag, ""))
            if kw is None:
                continue
            section_text = "\n".join(s["paragraphs"])
            if not (longtail_spans(section_text, kw) or keyword_words_in_sentence(section_text, kw)):
                missing_in_section.append(kw)
        results.append(CheckResult(
            "Every assigned long-tail is used in its own section (soft)",
            not missing_in_section,
            ", ".join(missing_in_section),
        ))
        pile_notes = longtail_pile_notes(sections, pool, sponsor_text)
        results.append(CheckResult(
            "No long-tail phrase is pasted as a noun pile (soft)",
            not pile_notes,
            "; ".join(pile_notes) if pile_notes else "",
        ))

    # ---- soft (§3.9): no sentence over the word ceiling
    long_sentences: list[str] = []
    for s in sections:
        label = (s.get("heading") or "").strip() or (s["sop"][0] if s.get("sop") else "intro")
        for p in s["paragraphs"]:
            for sentence in sentsplit.split(_sponsor_replacement(p, sponsor_text)):
                n = _words(sentence)
                if n > _V2_SENTENCE_MAX_WORDS:
                    long_sentences.append(f"{label}: a sentence runs {n} words")
    results.append(CheckResult(
        f"No sentence over {_V2_SENTENCE_MAX_WORDS} words (soft)",
        not long_sentences,
        "; ".join(long_sentences[:5]) + (f" (+{len(long_sentences) - 5} more)" if len(long_sentences) > 5 else "")
        if long_sentences else "",
    ))

    # ---- soft: active voice — at most one sentence in six is passive (the Actors rule, measured)
    passive_notes = v2_active_voice_notes(sections)
    results.append(CheckResult(
        "Active voice: at most 1 sentence in 6 is passive (soft)",
        not passive_notes,
        "; ".join(passive_notes) if passive_notes else "",
    ))

    # ---- soft (§3.9): readability — plain prose, Flesch at least the v2 floor
    score = _flesch_reading_ease(full.replace(SPONSOR_TOKEN, sponsor_text) if sponsor_text else full)
    if score is None:
        results.append(CheckResult(
            f"Readability (Flesch Reading Ease, soft)", True,
            "draft too short to measure a reading score",
        ))
    else:
        results.append(CheckResult(
            f"Readability Flesch >= {_V2_FLESCH_MIN} (soft)",
            score >= _V2_FLESCH_MIN,
            f"score {score:.0f}/100",
        ))

    # ---- soft (§3.9): the search demand's tertiary terms are used
    terms = [t for t in getattr(inp, "terms", []) if t]
    if terms:
        used_terms = [t for t in terms if keyword_used(full, t)]
        floor = max(1, len(terms) // 2)
        results.append(CheckResult(
            "Tertiary terms used (soft)",
            len(used_terms) >= floor,
            f"used {len(used_terms)} of {len(terms)} (expected at least {floor}); "
            f"not found: {', '.join(t for t in terms if t not in used_terms)}",
        ))

    # The disconnected soft checks stay out of the results unless the caller asks for them again.
    if include_disconnected:
        return results
    return [r for r in results if r.name not in V2_DISCONNECTED_CHECKS]
