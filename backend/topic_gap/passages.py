"""Ranks source passages per blog topic: a word filter, then sentence embeddings against the topic question."""
import logging
import re
import time
import types
from urllib.parse import urlparse

import numpy as np

import search
import sentsplit

MIN_WORDS = 6        # shorter pieces (headings, bylines, "subscribe" lines) are never scored
LEX_KEEP = 300      # sentences per topic that go on to embedding, after the word filter
MIN_SCORE = 0.50     # cosine floor (bge-small) for a passage's best sentence; it screens out junk only, article relevance is judged by the selection call
WINDOW = 2           # sentences kept on each side of a top sentence, inside its paragraph
MAX_WINDOW = 8       # a merged passage never grows past this many sentences
MAX_PER_ARTICLE = 2
MAX_PASSAGES = 10
DUP_COS = 0.95       # a top sentence this close to an already used one is syndicated copy
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_DIGIT = re.compile(r"\d")

_END = re.compile(r"""[.!?]["'”’)\]]*\s*$""")
_BADCH = set("»›|©·")
_URLRE = re.compile(r"http|www\.|doi\.org|\S+@\S+\.\w+")
_CIT1 = re.compile(r"[A-Z][a-z]+,? [A-Z]\.")
_CIT2A = re.compile(r"\(\d{4}\)")
_CIT2B = re.compile(r"\d+\s*[,:]\s*\d+")
_EXCL = ("end", "user", "application", "industry", "vertical", "region", "country", "channel", "mode", "deployment",
         "organization")


def _awords(s: str) -> list[str]:
    """Lower-case words; hyphens, slashes, underscores and other punctuation separate words, so "Pre-Employment" and
    "pre employment" give the same words. Anchors and sentences both go through this."""
    s = re.sub(r"[-‐-―/_]+", " ", s.lower())
    return re.findall(r"[a-z0-9]+", s)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()


def anchor_terms(market: str, scope: dict | None, fact_sheet: dict | None, extra: list[str] = ()) -> list[str]:
    """The words that show a sentence is about this market: its name, scope parts, players and segment names, plus any
    extra phrases (the run's scope keywords and candidate market names)."""
    rep = (market or "").lower().strip()
    anchors = [rep]
    if rep.endswith(" market"):
        anchors.append(rep[:-7].strip())
    anchors += [str(a).lower() for a in ((scope or {}).get("parts") or [])]
    fs = fact_sheet or {}
    anchors += [str(p).lower() for p in fs.get("players", [])]
    for seg in fs.get("segments", []):
        if any(k in str(seg.get("type", "")).lower() for k in _EXCL):
            continue
        for it in seg.get("items", []):
            if str(it).lower() in ("others", "other"):
                continue
            anchors.append(str(it).lower())
    anchors += [str(e).lower().strip() for e in (extra or ()) if e]
    return list(dict.fromkeys(a for a in anchors if a.strip()))


_TOPIC_STOP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "how", "what", "why", "who", "which", "when",
    "where", "does", "can", "will", "has", "have", "into", "about", "your", "you", "our", "their", "its", "any",
    "best", "top", "new", "near", "market", "markets", "global", "industry", "report", "reports",
    "analysis", "size", "share", "trends", "trend", "growth", "forecast", "overview", "guide", "2024", "2025", "2026"})


def topic_anchor_terms(topic: dict) -> list[str]:
    """Two-word phrases from the topic's own words (its search phrases, name and query): every pair of consecutive
    content words. A lone generic word would match anything, so only pairs are used."""
    texts = [p for p in (topic.get("phrases") or []) if isinstance(p, str)]
    texts += [str(topic.get(k) or "") for k in ("topic", "search_query")]
    out: list[str] = []
    for t in texts:
        words = [w for w in _awords(t) if len(w) > 2 and w not in _TOPIC_STOP]
        out += [f"{a} {b}" for a, b in zip(words, words[1:])]
    return list(dict.fromkeys(out))


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def _anchored_fn(anchors: list[str]):
    """A predicate: does a sentence contain a multi-word anchor (matched word by word on stems, so a plural matches
    its singular), or a word starting like a single-word anchor."""
    multi = [tuple(_stem(w) for w in _awords(a)) for a in anchors if len(_awords(a)) > 1]
    stems = {_awords(a)[0][:6] for a in anchors if len(_awords(a)) == 1}

    def anchored(sent: str) -> bool:
        words = _awords(sent)
        sw = [_stem(w) for w in words]
        for m in multi:
            n = len(m)
            if any(tuple(sw[i:i + n]) == m for i in range(len(sw) - n + 1)):
                return True
        return any(w[:6] in stems for w in words)
    return anchored


def _anchored(sent: str, anchors: list[str]) -> bool:
    return _anchored_fn(anchors)(sent)


def prose_fail(s: str) -> str | None:
    """Why a sentence is not running prose (heading, menu, link, citation), or None when it is prose."""
    if not _END.search(s):
        return "no-end-punct"
    words = s.split()
    if len(words) < 6:
        return "short"
    ns = re.sub(r"\s", "", s)
    if sum(c.isalpha() for c in ns) / max(1, len(ns)) < 0.7:
        return "letters<70%"
    if any(c in _BADCH for c in s):
        return "bad-char"
    lw = [w for w in words[1:] if any(c.isalpha() for c in w)]
    if lw and sum(1 for w in lw if w[0].isupper()) / len(lw) >= 0.6:
        return "title-case"
    if _URLRE.search(s):
        return "url"
    if len(_CIT1.findall(s)) >= 2 or (_CIT2A.search(s) and _CIT2B.search(s)):
        return "citation"
    return None


def clean(hits_by_topic: dict[str, list], anchors_by_topic: "dict[str, list[str]] | list[str] | None",
          logger: logging.Logger) -> dict[str, list]:
    """Stand-ins for the hits with page clutter removed (the input hits are not changed). Each stand-in keeps its
    index in the original list as `_orig`; articles that are not about the market (or the topic's own words) are left
    out. anchors_by_topic maps topic id to its anchors; a plain list is used for every topic."""
    def anchors_of(tid: str):
        a = anchors_by_topic.get(tid) if isinstance(anchors_by_topic, dict) else anchors_by_topic
        return _anchored_fn(a) if a else None
    # pass 1: prose filter, and which URLs of one site carry each sentence (site templates repeat everywhere)
    prepared: dict[tuple[str, int], list[list[str]]] = {}
    removed: dict[str, dict[str, int]] = {}
    urls_of: dict[tuple[str, str], set[str]] = {}
    for tid, hits in hits_by_topic.items():
        rem = removed.setdefault(tid, {})
        for i, h in enumerate(hits):
            paras = getattr(h, "paragraphs", None)
            if not paras:
                continue
            host = urlparse(h.url).netloc
            recs = []
            for para in paras:
                keep = []
                for s in (x.strip() for x in sentsplit.split(para)):
                    if not s:
                        continue
                    why = prose_fail(s)
                    if why:
                        rem["not-prose:" + why] = rem.get("not-prose:" + why, 0) + 1
                        continue
                    keep.append(s)
                    urls_of.setdefault((host, _norm(s)), set()).add(h.url)
                recs.append(keep)
            prepared[(tid, i)] = recs
    out: dict[str, list] = {}
    for tid, hits in hits_by_topic.items():
        rem = removed.get(tid, {})
        kept, dropped_articles = _build(tid, hits, prepared, urls_of, rem, anchors_of(tid))
        if anchors_of(tid) is not None and len(kept) < 3:
            all_kept, _ = _build(tid, hits, prepared, urls_of, {}, None)
            if len(all_kept) > len(kept):
                logger.info(f"[passages] {tid}: anchor rules would leave {len(kept)} article(s); "
                            f"kept all {len(all_kept)} prose-filtered")
                kept = all_kept
        out[tid] = kept
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(rem.items())) or "none"
        logger.info(f"[passages] {tid}: clutter filter kept {len(kept)}/{len(hits)} article(s); sentences removed: "
                    f"{reasons}; articles dropped by anchor rules: {dropped_articles}")
    return out


def _build(tid: str, hits: list, prepared: dict, urls_of: dict, rem: dict, anchored) -> tuple[list, int]:
    """The stand-ins for one topic's hits under the anchor predicate (None = no anchor rules), and how many articles
    the anchor rules or an empty text dropped."""
    kept: list = []
    dropped_articles = 0
    for i, h in enumerate(hits):
        recs = prepared.get((tid, i))
        if recs is None:  # page not read: title + snippet (or excerpt) stands in
            text = getattr(h, "excerpt", "") or f"{h.title}. {h.snippet}".strip()
            if anchored is None or any(anchored(x) for x in sentsplit.split(text)):
                paras = []
            else:
                dropped_articles += 1
                continue
        else:
            host = urlparse(h.url).netloc
            new_recs = []
            for keep in recs:
                k2 = []
                for s in keep:
                    if len(urls_of[(host, _norm(s))]) >= 2:
                        rem["template"] = rem.get("template", 0) + 1
                    else:
                        k2.append(s)
                new_recs.append(k2)
            if anchored is not None:
                flags = [any(anchored(s) for s in r) for r in new_recs]
                if sum(1 for r in new_recs for s in r if anchored(s)) < 2:
                    dropped_articles += 1
                    continue
                paras = [" ".join(r) for j, r in enumerate(new_recs)
                         if r and (flags[j] or (j > 0 and flags[j - 1]) or (j + 1 < len(new_recs) and flags[j + 1]))]
            else:
                paras = [" ".join(r) for r in new_recs if r]
            if not paras:
                dropped_articles += 1
                continue
        kept.append(types.SimpleNamespace(
            title=h.title, snippet=h.snippet, url=h.url, source=getattr(h, "source", ""),
            host=getattr(h, "host", ""), date=getattr(h, "date", ""),
            excerpt=getattr(h, "excerpt", "") if recs is None else "", paragraphs=paras, _orig=i))
    return kept, dropped_articles


def _default_embed(texts: list[str]):
    import reports
    return reports.embed(texts)


def _units(hits: list) -> tuple[dict[tuple[int, int], list[str]], dict[int, bool]]:
    """Sentences per (hit index, paragraph index), and whether each hit has its full text."""
    paras_of: dict[tuple[int, int], list[str]] = {}
    fulls: dict[int, bool] = {}
    for i, h in enumerate(hits):
        paras = getattr(h, "paragraphs", None) or ([h.excerpt] if getattr(h, "excerpt", "") else [])
        full = bool(getattr(h, "paragraphs", None))
        if not paras:
            fallback = f"{h.title}. {h.snippet}".strip()
            paras = [fallback] if fallback else []
            full = False
        fulls[i] = full
        for p, para in enumerate(paras):
            sents = [s.strip() for s in sentsplit.split(para) if s.strip()]
            if sents:
                paras_of[(i, p)] = sents
    return paras_of, fulls


def _rank_topic(topic: dict, hits: list, market: str, embed) -> tuple[list[dict], int, int]:
    question = topic["analyst_question"]
    paras_of, fulls = _units(hits)
    n_sent = sum(len(s) for s in paras_of.values())
    query_words = search._content_tokens(f"{question} {market}")
    lexed: list[tuple[int, tuple[int, int, int]]] = []
    always: list[tuple[int, int, int]] = []
    for (i, p), sents in paras_of.items():
        for s, sent in enumerate(sents):
            if len(sent.split()) < MIN_WORDS:
                continue
            if not fulls[i]:
                always.append((i, p, s))
                continue
            lex = 2 * len(search._content_tokens(sent) & query_words) + (1 if _DIGIT.search(sent) else 0)
            if lex > 0:
                lexed.append((lex, (i, p, s)))
    lexed.sort(key=lambda x: -x[0])
    kept = always + [k for _, k in lexed[:LEX_KEEP]]
    if not kept:
        return [], n_sent, 0
    texts = [QUERY_PREFIX + f"{question} {market}"] + [paras_of[(i, p)][s] for i, p, s in kept]
    vecs = np.asarray(embed(texts), dtype=np.float32)
    scores = vecs[1:] @ vecs[0]
    order = sorted(range(len(kept)), key=lambda k: -float(scores[k]))

    chosen: list[dict] = []
    used_vecs: list = []
    for k in order:
        if len(chosen) >= MAX_PASSAGES:
            break
        score = float(scores[k])
        if score < MIN_SCORE:
            break
        v = vecs[1 + k]
        if any(float(v @ u) >= DUP_COS for u in used_vecs):
            continue
        i, p, s = kept[k]
        last = len(paras_of[(i, p)]) - 1
        lo, hi = max(0, s - WINDOW), min(last, s + WINDOW)
        merged = None
        for c in chosen:
            if c["hit"] == i and c["para"] == p and lo <= c["end"] + 1 and hi >= c["start"] - 1:
                merged = c
                break
        if merged is not None:
            nlo, nhi = min(lo, merged["start"]), max(hi, merged["end"])
            if nhi - nlo + 1 > MAX_WINDOW:
                continue
            merged["start"], merged["end"] = nlo, nhi
            merged["score"] = max(merged["score"], score)
        else:
            if sum(1 for c in chosen if c["hit"] == i) >= MAX_PER_ARTICLE:
                continue
            chosen.append({"hit": i, "para": p, "start": lo, "end": hi, "score": score})
        used_vecs.append(v)

    chosen.sort(key=lambda c: (c["hit"], c["para"], c["start"]))
    out = []
    for n, c in enumerate(chosen, 1):
        h = hits[c["hit"]]
        sents = paras_of[(c["hit"], c["para"])]
        out.append({
            "pid": f"P{n}",
            "hit": getattr(h, "_orig", c["hit"]),  # index into the topic's original hit list
            "url": h.url,
            "source": getattr(h, "source", "") or getattr(h, "host", ""),
            "title": h.title,
            "date": getattr(h, "date", ""),
            "text": " ".join(sents[c["start"]:c["end"] + 1]),
            "score": round(c["score"], 3),
            "full": fulls[c["hit"]],
        })
    return out, n_sent, len(kept)


def rank(topics: list[dict], hits_by_topic: dict[str, list], market: str, logger: logging.Logger,
         embed=None, anchors: list[str] | None = None) -> dict[str, list[dict]]:
    """Best source passages per topic id (sorted by article and position); never raises."""
    embed = embed or _default_embed
    try:
        by_topic = None
        if anchors:
            by_topic = {t["id"]: list(dict.fromkeys(list(anchors) + topic_anchor_terms(t))) for t in topics}
        hits_by_topic = clean(hits_by_topic, by_topic, logger)
    except Exception as e:
        logger.warning("[passages] clutter filter failed (%s); using the pages as read", e)
    result: dict[str, list[dict]] = {}
    for t in topics:
        tid = t["id"]
        hits = hits_by_topic.get(tid) or []
        result[tid] = []
        if not hits:
            continue
        t0 = time.time()
        try:
            out, n_sent, n_kept = _rank_topic(t, hits, market, embed)
        except Exception as e:
            logger.warning("[passages] %s: failed (%s)", tid, e)
            continue
        result[tid] = out
        scores = [p["score"] for p in out]
        rng = f"{max(scores):.2f}-{min(scores):.2f}" if scores else "none"
        logger.info("[passages] %s: %d sentence(s), %d scored, %d passage(s) from %d article(s), scores %s, %.1fs",
                    tid, n_sent, n_kept, len(out), len({p["hit"] for p in out}), rng, time.time() - t0)
    return result
