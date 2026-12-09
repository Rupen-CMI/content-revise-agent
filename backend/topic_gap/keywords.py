"""Topic-mode SEO keywords: each picked topic's secondary keyword (its most-searched phrase) and long-tail keyword (a longer real search phrase from the same topic)."""
import re

import checks
import outside_sources
import us_states
from topic_gap import mining

_FOREIGN = re.compile(r"\b(?:" + "|".join([
    "india", "indian", "uk", "britain", "british", "england", "scotland", "wales", "ireland", "europe", "european", "eu",
    "germany", "france", "spain", "italy", "netherlands", "australia", "australian", "nsw", "qld", "victoria", "canada",
    "canadian", "ontario", "quebec", "china", "chinese", "japan", "korea", "singapore", "malaysia", "philippines",
    "indonesia", "pakistan", "bangladesh", "nigeria", "kenya", "south africa", "uae", "dubai", "saudi", "qatar",
    "new zealand", "nz", "mexico", "brazil"]) + r")\b", re.IGNORECASE)


# A phrase naming a place is a search for a local vendor, not a market topic.
_CITIES = ["new york", "los angeles", "chicago", "houston", "phoenix", "philadelphia", "san antonio", "san diego",
           "dallas", "san jose", "austin", "jacksonville", "fort worth", "columbus", "charlotte", "san francisco",
           "indianapolis", "seattle", "denver", "washington dc", "boston", "el paso", "nashville", "detroit",
           "oklahoma city", "portland", "las vegas", "memphis", "louisville", "baltimore", "milwaukee", "albuquerque",
           "tucson", "fresno", "sacramento", "kansas city", "atlanta", "omaha", "colorado springs", "raleigh", "miami",
           "long beach", "virginia beach", "oakland", "minneapolis", "tulsa", "tampa", "new orleans",
           "wichita", "cleveland", "bakersfield", "honolulu", "anaheim", "pittsburgh", "cincinnati", "st louis",
           "saint louis", "orlando", "irvine", "newark", "salt lake city", "buffalo", "scottsdale"]
_STATE_RE = re.compile(us_states.STATE_RE.pattern, re.IGNORECASE)  # the shared pattern is case-sensitive; phrases are lowercase
_CITY_RE = re.compile(r"\b(?:" + "|".join(re.escape(c) for c in sorted(_CITIES, key=len, reverse=True)) + r")\b",
                      re.IGNORECASE)


def _content(phrase) -> set[str]:
    return {w.lower() for w in checks._keyword_content_words(phrase)}


def _clean(p) -> str:
    return " ".join(p.split())


def _names_firm(phrase: str) -> bool:
    """The phrase names a rival research firm or statistics portal (a run of 1-3 of its words is one's brand): the post never names one."""
    return outside_sources.mentions_rival_firm(phrase)


def _usable(p: str) -> bool:
    return (not mining.is_stale(p) and not _FOREIGN.search(p) and not _names_firm(p)
            and not _STATE_RE.search(p) and not _CITY_RE.search(p))


def secondary_for(topic) -> str:
    """The topic's most-searched phrase that names no place outside the U.S., no past year and no research firm (the first phrase when none passes)."""
    phrases = [_clean(p) for p in topic.get("phrases") or [] if isinstance(p, str)]
    return next((p for p in phrases if _usable(p)), phrases[0] if phrases else "")


def _covered(words: set[str], support: str) -> bool:
    """Every word appears in the support text, matched by a shared stem (one starts with the other, or they share their first 5 letters)."""
    sw = set(re.findall(r"[a-z0-9]+", (support or "").lower()))
    return all(any(s.startswith(w) or (len(s) >= 3 and w.startswith(s)) or (len(w) >= 5 and len(s) >= 5 and w[:5] == s[:5]) for s in sw)
               for w in (x.lower() for x in words))


def longtail_for(topic, support: str | None = None) -> str | None:
    """A longer real phrase from the topic that adds content words beyond the secondary keyword; prefers one seen on 2+ engines.
    When support (the topic's fact text) is given, the words it adds must all be covered by that text."""
    main = secondary_for(topic)
    base = _content(main)
    kept = []
    for p in [_clean(p) for p in (topic.get("phrases") or []) if isinstance(p, str)]:
        c = _content(p)
        if p != main and 4 <= len(p.split()) <= 10 and _usable(p) and c and c - base:
            if support is None or _covered(c - base, support):
                kept.append(p)
    engines = topic.get("phrase_engines") or {}
    return next((p for p in kept if len(engines.get(p) or []) >= 2), kept[0] if kept else None)


def planned_secondary(inp, topic) -> str:
    """The secondary keyword the plan kept for this topic (inp.secondary_pool = [(phrase, topic_id)]); "" when it has none."""
    tid = topic.get("id") if hasattr(topic, "get") else topic
    return next((p for p, t in (getattr(inp, "secondary_pool", None) or []) if t == tid and p), "")


def plan(topics, items=None, market: str = "") -> list[dict]:
    """One {topic, secondary, longtail} per topic; a long-tail repeating an earlier keyword's words is dropped.
    When items (fact dicts) are given, a long-tail is chosen only if that topic's facts cover its added words, and the secondary
    is "" unless its content words (beyond the market's own words) are covered by that topic's facts."""
    support = None
    if items is not None:
        support = {}
        for it in items:
            parts = [str(it.get(k) or "") for k in ("text", "quote", "passage")]
            support.setdefault(it.get("topic"), []).append(" ".join(parts))
        support = {k: " ".join(v) for k, v in support.items()}
    out, seen = [], []
    for t in topics:
        sec = secondary_for(t)
        if sec and support is not None and not _covered(_content(sec) - _content(market), support.get(t["id"], "")):
            sec = ""
        lt = longtail_for(t, None if support is None else support.get(t["id"], ""))
        seen.append(_content(secondary_for(t)))
        if lt and _content(lt) in seen:
            lt = None
        if lt:
            seen.append(_content(lt))
        out.append({"topic": t["id"], "secondary": sec, "longtail": lt})
    return out
