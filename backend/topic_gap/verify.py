"""Post-write check: every sentence is judged against the facts the post was written from; unsupported ones are cut, contradicting ones corrected."""
from __future__ import annotations

import re

import checks
import llm
import prompts
import sentsplit

ENABLED = True

VERIFY_SYSTEM = "You check a market research blog post sentence by sentence against the sources it was written from. You return JSON only."

VERIFY_USER = """TASK
Judge every numbered sentence of the post against the sources below.

SOURCES
{report_label}:
{report_facts}

Evidence facts, each with the source's own words:
{evidence}

The guest article (the opening block may draw on it):
{article}

THE POST (numbered sentences, grouped by block):
{sentences}

VERDICTS
- "supported": every factual claim in the sentence is stated by the sources, with the same actor, product, place, scope, date and direction.
- "inference": a judgement built on facts already in the post: what they mean, why they matter, who gains, where the market is heading, or what its companies or investors should weigh, worded as a judgement or as the view of CMI, its analysts or its research team. It adds no fact, figure, date, name, event, requirement, promise or guarantee. A confident or forward-looking judgement is still an inference.
- "general": common background that names no figure, date, organisation, law or product and makes no requirement, promise or guarantee.
- "unsupported": states as fact something the sources do not state (an event, figure, date, name, action or rule), or turns a judgement into a certainty, a requirement, a guarantee or a promise.
- "wrong": conflicts with the sources: a different figure, name, date, scope, product, place or direction.
For "wrong", "fix" is the same sentence corrected to match the sources, changing as little as possible and keeping every [[...]] token exactly; otherwise "fix" is "".
For "unsupported" and "wrong", "why" names the problem in a few words; otherwise "why" is "".

OUTPUT
{{"sentences": [{{"n": <number>, "verdict": "<supported|inference|general|unsupported|wrong>", "fix": "<sentence or empty>", "why": "<few words or empty>"}}]}}"""

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_TOKEN = re.compile(r"\[\[.*?\]\]")
_CAP = r"[A-Z][A-Za-z0-9\-']*"
_LOW = r"(?:of|and|for|the|on|in|&)"
_WORD = rf"(?:{_CAP}|{_LOW})"
_EXPANSION = re.compile(rf"\b({_CAP}(?:\s+{_WORD}){{0,6}}?\s+{_CAP})\s+\(([A-Z&0-9]{{2,8}})\)")


def _collapse(s: str) -> str:
    return " ".join(str(s).lower().split())


def _nums(s: str) -> set[str]:
    return {m.replace(",", "") for m in _NUM.findall(s)}


def sources_text(inp, article_text) -> str:
    parts = []
    for item in (getattr(inp, "items", None) or {}).values():
        parts.append(str(item.get("text") or ""))
        parts.append(str(item.get("quote") or ""))
        parts.append(str(item.get("passage") or ""))
    parts.append(str(article_text or ""))
    return "\n".join(p for p in parts if p)


def fix_expansions(sections, sources_text, logger):
    src = _collapse(sources_text)

    def repl(m):
        name, abbr = m.group(1), m.group(2)
        core = name[4:] if name.startswith("The ") else name
        if len(name.split()) > 8 or _collapse(name) in src or _collapse(core) in src:
            return m.group(0)
        logger.info(f"[verify] dropped an unsourced spelled-out name: {name} ({abbr})")
        return abbr

    out = []
    for sec in sections:
        new = dict(sec)
        new["paragraphs"] = [_EXPANSION.sub(repl, p) for p in sec.get("paragraphs") or []]
        out.append(new)
    return out


def verify_post(sections, inp, article_text, logger):
    if not ENABLED:
        return sections
    from topic_gap.write import _fact_line

    # pieces[si][pi] = list of (n or None, sentence)
    pieces, numbered, lines = [], {}, []
    n = 0
    for si, sec in enumerate(sections):
        label = "opening" if not sec.get("heading") else sec["heading"]
        lines.append(f"BLOCK: {label}")
        sp = []
        for p in sec.get("paragraphs") or []:
            ps = []
            for s in sentsplit.split(p):
                if prompts.SPONSOR_TOKEN in s:
                    ps.append((None, s))
                    continue
                n += 1
                numbered[n] = (si, s, label)
                ps.append((n, s))
                lines.append(f"{n}. {s}")
            sp.append(ps)
        pieces.append(sp)
    if not numbered:
        return sections

    items = (getattr(inp, "items", None) or {}).values()
    report = [i for i in items if "report_context" in (i.get("sections") or ())]
    report_label = "CMI report facts" if getattr(inp, "link_report", True) else "Market facts (stated plainly in the post; no source is named for them)"
    evid = [i for i in items if i.get("kind") == "evidence"]
    report_facts = "\n".join(f"- [{i.get('id')}] {i.get('text', '')}" for i in report) or "(none)"
    evidence = "\n".join(_fact_line(i) for i in evid) or "(none)"
    user = VERIFY_USER.format(report_label=report_label, report_facts=report_facts, evidence=evidence,
                              article=(article_text or "")[:4000] or "(none)", sentences="\n".join(lines))
    try:
        data = llm.chat_json(VERIFY_SYSTEM, user, call_name="verify_post", logger=logger, temperature=0, max_tokens=8000)
    except llm.LLMError:
        logger.warning("[verify] the check call failed; the post is left unchecked", exc_info=True)
        return sections
    if not isinstance(data, dict):
        logger.warning("[verify] the check answer was not usable; the post is left unchecked")
        return sections

    verdicts = {}
    for e in data.get("sentences") or []:
        if isinstance(e, dict):
            try:
                verdicts[int(e.get("n"))] = e
            except (TypeError, ValueError):
                pass

    allowed_nums = _nums(sources_text(inp, article_text))
    action = {}  # n -> ("drop", why) | ("fix", why, new)
    counts: dict[str, int] = {}
    for k, (si, s, label) in numbered.items():
        e = verdicts.get(k) or {}
        v = str(e.get("verdict") or "").strip().lower()
        counts[v or "missing"] = counts.get(v or "missing", 0) + 1
        why = str(e.get("why") or "").strip() or "no reason given"
        has_tok = "[[" in s
        is_view = bool(checks._CMI_OPINION_RE.search(s))
        if v == "unsupported":
            if is_view:
                logger.info(f"[verify] {label}: kept a CMI view sentence: {s[:140]}")
            elif has_tok:
                logger.info(f"[verify] {label}: kept an unsupported sentence that carries a link token: {s[:140]}")
            else:
                action[k] = ("drop", why)
        elif v == "wrong":
            fix = str(e.get("fix") or "").strip()
            if " ".join(fix.split()) == " ".join(s.split()):
                continue                      # the "fix" is the sentence itself: treat as keep
            ok = bool(fix)
            if ok and _TOKEN.findall(s) != _TOKEN.findall(fix):
                ok = False
            if ok and not _nums(fix) <= (_nums(s) | allowed_nums):
                ok = False
            if ok and is_view and not checks._CMI_OPINION_RE.search(fix):
                ok = False
            if ok:
                action[k] = ("fix", why, fix)
            elif is_view:
                logger.info(f"[verify] {label}: kept a CMI view sentence: {s[:140]}")
            elif not has_tok:
                action[k] = ("drop", why)
            else:
                logger.info(f"[verify] {label}: kept a wrong sentence that carries a link token: {s[:140]}")

    drops = [k for k, a in action.items() if a[0] == "drop"]
    if len(drops) > 0.4 * len(numbered):
        logger.warning(f"[verify] {len(drops)} of {len(numbered)} sentences would be dropped; too many, so only corrections are applied")
        action = {k: a for k, a in action.items() if a[0] == "fix"}

    for k, a in sorted(action.items()):
        _, s, label = numbered[k]
        if a[0] == "drop":
            logger.info(f"[verify] {label}: dropped ({a[1]}): {s[:140]}")
        else:
            logger.info(f"[verify] {label}: corrected ({a[1]}): {s[:100]} -> {a[2][:100]}")
    logger.info("[verify] verdicts: " + ", ".join(f"{v}={c}" for v, c in sorted(counts.items())))
    total_w = sum(len(s.split()) for _, s, _ in numbered.values())
    view_w = sum(len(numbered[k][1].split()) for k in numbered
                 if str((verdicts.get(k) or {}).get("verdict") or "").strip().lower() == "inference")
    if total_w:
        logger.info(f"[verify] view share: {view_w / total_w:.0%} of checked words are CMI view (inference)")

    out = []
    for si, sec in enumerate(sections):
        paras = []
        for ps in pieces[si]:
            kept = []
            for k, s in ps:
                a = action.get(k) if k is not None else None
                if a and a[0] == "drop":
                    continue
                kept.append(a[2] if a else s)
            text = " ".join(kept).strip()
            if text:
                paras.append(text)
        if not paras and sec.get("heading"):
            logger.warning(f"[verify] section {sec.get('heading')!r} lost all its paragraphs and is removed")
            continue
        new = dict(sec)
        new["paragraphs"] = paras
        out.append(new)
    return out
