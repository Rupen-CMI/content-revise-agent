"""The one sentence splitter the whole pipeline uses (the write backstops, the FAQ steps and the checks).

A full stop after an abbreviation or a number marker ("Inc.", "No. 36", "U.S.") is not a sentence end. A splitter that
treated it as one cut a sentence in two ("...acquired Centrolingue, that Inc." | "5000-listed Argo Translation...") and the
backstops that remove a sentence then dropped the second half, printing half a sentence. Every splitter in the code base
imports this one, so the abbreviation list lives in a single place. A piece that ends on a dotted initialism ("H.R."), a short capitalised abbreviation ("Sec.") or a middle initial ("F.") and is followed by a number or a lower-case word is joined back to it, so those never split a sentence. Pure; no model call."""
import re

# Each one is a full stop that does NOT end a sentence. "U.S." and "U.K." are listed because they are almost always part of a
# phrase ("U.S. Senators", "the U.S. market"); the cost is that a sentence that really ends on one is not split there.
ABBREVIATIONS = (
    "U.S.", "U.K.", "U.N.", "E.U.", "Inc.", "Ltd.", "Corp.", "Co.", "No.", "Nos.", "St.", "Mt.", "Ft.", "Mr.", "Mrs.", "Ms.",
    "Dr.", "Prof.", "Jr.", "Sr.", "Gen.", "Gov.", "Sen.", "Rep.", "Dept.", "Approx.", "vs.", "e.g.", "i.e.",
    "Jan.", "Feb.", "Aug.", "Sept.", "Oct.", "Nov.", "Dec.",
)

# The text between two sentences: whitespace after . ! ? unless the stop belongs to an abbreviation. A lookbehind is added
# for each abbreviation (each has a fixed width), so Python's re accepts the whole pattern.
BOUNDARY = r"(?<=[.!?])" + "".join(r"(?<!\b" + re.escape(a) + ")" for a in ABBREVIATIONS) + r"\s+"
SPLIT_RE = re.compile(BOUNDARY)

# A piece ending like this is not a finished sentence when the next piece starts as the second regex says.
_INITIALISM_END = re.compile(r"(?:\b[A-Za-z]\.){2,}$")
_SHORT_ABBR_END = re.compile(r"\b[A-Z][a-z]{0,3}\.$")
_INITIAL_END = re.compile(r"\b[A-Z]\.$")


def split(text: str) -> list[str]:
    """The sentences of a line of text, as the plain `re.split` on whitespace after . ! ? would give them but without
    cutting at an abbreviation."""
    merged: list[str] = []
    for piece in SPLIT_RE.split(text or ""):
        if merged and piece and _continues(merged[-1], piece):
            merged[-1] = merged[-1] + " " + piece
        else:
            merged.append(piece)
    return merged


def _continues(prev: str, nxt: str) -> bool:
    """True when `prev` ends on a token that is not a sentence end, judged by how `nxt` starts."""
    first = nxt[0]
    if _INITIALISM_END.search(prev):
        return first.isdigit() or first.islower()
    if _SHORT_ABBR_END.search(prev) and first.isdigit():
        return True
    return first.islower() and bool(_INITIAL_END.search(prev))
