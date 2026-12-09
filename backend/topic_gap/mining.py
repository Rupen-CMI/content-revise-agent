"""Mine the most-searched topics for a market (Google, Bing and DuckDuckGo autocomplete), label, group and screen them."""
import json, re, time, string, logging, threading, hashlib, os
from datetime import date
import httpx
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import config, llm, pipeline, reports, google_pacer
from topic_gap import query_rules
from keyword_research import _names_market, _HEADERS

_CLIENT = httpx.Client(headers=_HEADERS, follow_redirects=True)  # one pooled connection set for all suggest lookups

log = logging.getLogger("topic_gap")
CACHE = Path(__file__).resolve().parent.parent / ".topic_cache"
QUESTION_PREFIXES = ("what is", "how does", "how to", "how much does", "why", "is", "are",
                     "can", "does", "which", "when", "will", "who")
_GOOGLE = "https://suggestqueries.google.com/complete/search?client=chrome&hl=en&gl={gl}&q={q}"
ENGINES = {
    "google-us": _GOOGLE.replace("{gl}", "us"),
    "google-gb": _GOOGLE.replace("{gl}", "gb"),
    "bing": "https://api.bing.com/qsonhs.aspx?type=cb&q={q}",
    "ddg": "https://duckduckgo.com/ac/?type=list&q={q}",
}
NO_ALPHA = {"google-gb"}
MAX_STRIKES = 5
TOPIC_LIMIT = 40
QUERY_LIMIT = 1000   # at most this many searched phrases per market, the most-searched first (score order)
GROUP_LIMIT = 250  # popularity cut: the most-searched research phrases go to grouping
MODIFIERS = ("vs", "cost", "price", "challenges", "regulation", "ai", "technology",
             "future", "companies", "software", "best", str(date.today().year),
             "industry", "trends", "statistics", "competitors", "competitive landscape",
             "market share", "demand", "outlook", "analysis", "pricing", "adoption",
             "growth", "investment", "funding", "acquisition", "leaders", "report", "data")

WINDOW_DAYS = 182


def is_stale(phrase):
    """True if the phrase names a year that ended more than 182 days ago."""
    today = date.today()
    for m in re.finditer(r"(?<!\d)(20\d\d)(?!\d)", phrase):
        if (today - date(int(m.group(1)), 12, 31)).days > WINDOW_DAYS:
            return True
    return False


INTEL = ("market_research", "market_intelligence", "competitor_intelligence",
         "business_intelligence")

ANGLES = ("pricing_costs", "adoption", "effectiveness_roi", "regulation", "technology_shift",
          "comparison", "industry_adoption", "input_costs", "investment", "barriers",
          "competitive_landscape", "demand_outlook")

STANDARD_RE = re.compile(r"\b(size|forecast|cagr|growth rate|market value|market worth)\b")
KINDS = ("research", "report_standard", "no_value", "noise")

LABEL_SYSTEM = (
    "You are an excellent market research and intelligence expert. Your task is to sort search phrases about one market for a market research and intelligence firm. Keep the phrases that are contextually valuable to the given market's intelligence and aligned with our firm's value proposition: market research, market intelligence, business intelligence and competitor intelligence.\n"
    "\n"
    "Input: the market, the blog it is for, and lines \"#id | rung | phrase\". Rung 1 is the market itself; rung 2 is its broader category or one of its segments; rung 3 a comparison with an alternative.\n"
    "\n"
    "Judge what the phrase asks about, not who typed it. Give each phrase one kind:\n"
    "- \"research\": the phrase asks about the market as a business: its demand, buyers and the industries or settings that use it; prices, costs and spending; the companies competing in it as a group, their positioning, share and deals; trends, technology shifts, regulation and investment; adoption, benchmarks and returns. Answered for the whole market, it would help a company that sells into, buys from, invests in or competes in this market make a decision. A rung 2 or 3 phrase counts only if its answer plainly bears on this market.\n"
    "- \"report_standard\": it asks only for the market's headline size, forecast or growth rate.\n"
    "- \"no_value\": the answer only helps one person with their own task, tool, definition, job, course or single purchase.\n"
    "- \"noise\": the words mean something else, it looks up a place, or it is about one named company.\n"
    "\n"
    "A phrase about a listed part of this market is about this market.\n"
    "\n"
    "Decide each phrase on this test alone; do not lean towards keeping or dropping.\n"
    "\n"
    "For \"research\" also give \"intel\" (market_research, market_intelligence, competitor_intelligence or business_intelligence: the need it serves) and \"angle\" (one of: " + ", ".join(ANGLES) + ").\n"
    "\n"
    "Return JSON only: {\"labels\": [[id, kind, angle, intel], ...]}, one entry per id; angle and intel are \"\" unless kind is \"research\"."
)

RELEVANCE_SYSTEM = (
    "You are an excellent market research and intelligence expert. Your task is to check search phrases against one market for a market research and intelligence firm, before they are sorted. Remove only the phrases that are not about the given market at all; whether a phrase is valuable is decided later.\n"
    "\n"
    "Input: the market, the blog it is for, and lines \"#id | phrase\".\n"
    "\n"
    "Judge what the phrase is about. A phrase is:\n"
    "- \"on\" the market: its words mean the given market's product, service or industry, in the same sense, whatever aspect of it the phrase asks about.\n"
    "- \"off\" the market: its words mean something else, it is about a different product or industry that only shares a word, or the market's words are incidental to what it asks.\n"
    "A phrase about a listed part of this market is \"on\".\n"
    "\n"
    "Decide each phrase on this test alone; mark a phrase \"off\" only when it is clearly off.\n"
    "\n"
    "Return JSON only: {\"off\": [ids of the phrases that are off the market]}; an empty list is fine."
)
RELEVANCE_BATCH = 200
LABEL_BATCH = 100
LLM_WORKERS = 4

GROUP_SYSTEM = (
    "You group search phrases about a market into research topics for a market research firm's blog. Every phrase is already judged worth researching.\n"
    "\n"
    "Input: the market, the blog it is for, and lines \"#id | score | rung | angle | intel | phrase\". A higher score means more interest.\n"
    "\n"
    "Rules:\n"
    "- One topic is one business question. Put phrases together when they ask the same question, also when they differ only in wording, country, language, provider type or product variant. Keep phrases apart when their answers would differ.\n"
    "- Every id goes into exactly one topic. Make one topic per distinct question, at most 40.\n"
    "\n"
    "For each topic return: \"topic\" (short name), \"analyst_question\" (one question of at most 25 words that its phrases ask, asked about the market as a whole from the market's side: the demand or spending the topic creates, who buys and why, how it is changing and what drives that, or what it means for the providers, buyers or investors in this market; ask one thing, never a chain of questions; keep the topic's own subject in the question; never a definition, a how-it-works question, or what one buyer pays or how one buyer picks a provider), \"search_query\" (a web search query of 3 to 8 words that a researcher would type to find recent news and figures on this topic in this market; it names the market's product), \"angle\" (one of: " + ", ".join(ANGLES) + "), \"intel\" (one of: " + ", ".join(INTEL) + "; the need most of its phrases serve), \"niche_link\" (one sentence: why it matters to this market) and \"ids\".\n"
    "\n"
    "Return JSON only: {\"topics\": [{\"topic\": ..., \"analyst_question\": ..., \"search_query\": ..., \"angle\": ..., \"intel\": ..., \"niche_link\": ..., \"ids\": [phrase numbers]}]}. List phrase numbers, never the phrase text."
)


_GENERIC = {"market", "markets", "global"}
_WEAK = {"services", "service", "solutions", "software", "systems", "products", "platform",
         "platforms", "technology", "technologies", "industry", "management"}


def _words(text):
    text = re.sub(r"(?<=\w)-(?=\w)", "", text.lower())      # e-commerce -> ecommerce
    return [w for w in re.findall(r"[a-z0-9]+", text) if w not in _GENERIC]


def _stem_hit(w, words):
    return any(t == w or (len(w) > 3 and len(t) > 3
                          and (t.startswith(w[:5]) or w.startswith(t[:5]))) for t in words)


def names(phrase, term):
    tw, pw = _words(pipeline._market_core(term)), _words(phrase)
    if not tw:
        return False
    if "".join(tw) in "".join(pw):
        return True
    return all(_stem_hit(w, pw) for w in tw) or _names_market(phrase, term)


def same_name(a, b):
    """Equal once every non-alphanumeric is removed."""
    return "".join(_words(a)) == "".join(_words(b))


def slugify(core):
    return re.sub(r"[^a-z0-9]+", "-", core.lower()).strip("-")


def build_seeds(core):
    """(seed, weight, kind) with kind "plain" | "q" | "alpha"."""
    seeds = [(f"{p} {core}", 1.0, "q") for p in QUESTION_PREFIXES]
    seeds += [(f"{core} {m}", 1.0, "q") for m in MODIFIERS]
    seeds += [(f"best {core}", 1.0, "q"), (core, 2.0, "plain"), (f"{core} ", 2.0, "plain")]
    seeds += [(f"{core} {c}", 0.5, "alpha") for c in string.ascii_lowercase]
    return seeds


def build_term_seeds(term):
    return [(s, w, k) for s, w, k in build_seeds(term) if k != "alpha"]


def build_compare_seeds(core, synonyms, parents, alternatives):
    seeds = [f"{x} vs" for x in [core] + synonyms + parents]
    seeds += [f"{x} vs {alt}" for x in [core] + parents for alt in alternatives]
    return [(s, 1.0, "q") for s in dict.fromkeys(seeds)]


def fetch(engine, seed, logger):
    """Phrases list (maybe empty) if the engine answered, None if it failed."""
    url = ENGINES[engine].format(q=quote(seed))
    is_google = engine.startswith("google-")
    try:
        if is_google:
            for attempt in (1, 2):
                with google_pacer.slot():
                    r = _CLIENT.get(url, timeout=6)
                if google_pacer.is_refusal(r.status_code):
                    google_pacer.refused()
                    continue
                break
        else:
            r = _CLIENT.get(url, timeout=6)
        if r.status_code == 204 or not r.content.strip():
            return []
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        data = r.json()
        if engine == "bing":
            return [s["Txt"] for res in (data.get("AS") or {}).get("Results", [])
                    for s in res.get("Suggests", [])]
        return list(data[1])
    except Exception as e:
        logger.info(f"[suggest] {engine} failed: {e}")
        return None
    finally:
        if not is_google:
            time.sleep(0.1)


def finalize(phrases):
    """Sort phrases by score, most-searched first."""
    for d in phrases:
        d["engines"] = sorted(d["engines"])
    phrases.sort(key=lambda d: -d["score"])
    return phrases


def plan_terms(market, context, logger, segments_text=None, want_related=False, ask_segments=False):
    """{"synonyms", "parents", "alternatives", "segments", "related"}: other names, broader categories,
    substitutes, product types from the report's segments (or, with ask_segments and no report, the model's own
    split of the market) and closely related markets (the last two only when asked)."""
    ask_segments = bool(segments_text) or ask_segments
    keys = ["synonyms", "parents", "alternatives"] + (["segments"] if ask_segments else []) \
        + (["related"] if want_related else [])
    system = ("You name search terms for a market. Return JSON only: {"
              + ", ".join(f"\"{k}\": [...]" for k in keys) + "}.")
    lines = [f"Market: {market}",
             "The blog this is for (use it only to tell which meaning of the market's name is meant; "
             "never narrow the market to the product, use or segment the blog discusses):\n" + context]
    if segments_text:
        lines.append("The market's segments, from its research report:\n" + segments_text)
    ask = ["- synonyms: up to 4 other names that buyers and the industry use for this whole market, as broad "
           "as the market's name; never the name of one product type, segment or use.",
           "- parents: 1 to 2 broader categories this market is a kind of, from a business buyer's view; not "
           "neighbouring products, not end users; they keep the market's defining word(s).",
           "- alternatives: 2 to 3 substitutes buyers compare it with."]
    if segments_text:
        ask.append("- segments: up to 5 product or service types from the segment list, each written the way "
                   "people type it into a search engine (2-4 words, naming the product or service itself); skip "
                   "end-user industries, deployment modes, regions, pricing models, company sizes and group headings.")
    elif ask_segments:
        ask.append("- segments: up to 5 sub-segments of this market, the way a market research firm would split "
                   "it, by service or product type or by buyer or end use, each written the way people type it "
                   "into a search engine (2-4 words, naming the product or service itself); skip regions, "
                   "pricing models, company sizes and group headings.")
    if want_related:
        ask.append("- related: up to 4 closely related markets: markets that serve the same buyers for the same "
                   "job, or whose product is a direct part of, input to or companion of this market's product; "
                   "named the way people search for them; never this market under another name and never a "
                   "broader category.")
    user = "\n\n".join(lines) + "\n\nGive:\n" + "\n".join(ask) + "\nAll lowercase, and do not use the word \"market\"."
    data = llm.chat_json(system, user, call_name="topic_gap_terms",
                         logger=logger, temperature=0.1)
    core = pipeline._market_core(market)
    seen = [core]
    lists = {}
    for key, cap in (("synonyms", 4), ("parents", 2), ("alternatives", 3), ("segments", 5), ("related", 4)):
        out = []
        for t in data.get(key, []) or []:
            t = " ".join(str(t).lower().split())
            if (not t or "market" in t or names(t, market)
                    or any(same_name(t, s) for s in seen)):
                continue
            seen.append(t)
            out.append(t)
        lists[key] = out[:cap]
    core_w = [w for w in _words(core) if w not in _WEAK]
    keep, drop = [], []
    for p in lists["parents"]:
        pw = _words(p)
        ok = len(p.split()) <= 4 and any(_stem_hit(w, pw) for w in core_w)
        (keep if ok else drop).append(p)
    if drop:
        log.info(f"Parents dropped (too far from the market): {drop}")
    lists["parents"] = keep
    return lists


def validate_terms(terms, logger, label="Synonyms"):
    """Keep a term unless Google answered and suggested nothing naming it. A term whose lookup failed is kept, not checked."""
    kept, dropped, unchecked = [], [], []
    for t in terms:
        res = fetch("google-us", t + " ", logger)
        if res is None:
            kept.append(t)
            unchecked.append(t)
        elif any(names(" ".join(p.lower().split()), t) for p in res):
            kept.append(t)
        else:
            dropped.append(t)
    log.info(f"{label} kept: {kept} | dropped: {dropped} | not checked: {unchecked}")
    return kept, dropped


validate_synonyms = validate_terms


def harvest(market, core, synonyms, parents, alternatives, logger, extra_terms=()):
    """Groups: (via, rung, multiplier, seeds, accept(p))."""
    cmp_terms = [market] + synonyms + parents

    def cmp_ok(p):
        return (" vs " in p or "versus" in p or " or " in p) and any(
            names(p, t) for t in cmp_terms)
    groups = [(core, 1, 1.0, build_seeds(core), _acc(market))]
    groups += [(s, 1, 1.0, build_term_seeds(s), _acc(s)) for s in synonyms]
    groups += [(t, 2, 0.5, build_term_seeds(t), _acc(t)) for t in parents]
    groups += [(t, 2, 0.5, build_term_seeds(t), _acc(t)) for t in extra_terms]
    groups.append(("comparisons", 3, 0.5,
                   build_compare_seeds(core, synonyms, parents, alternatives), cmp_ok))
    return _harvest_groups(groups, logger)


def harvest_terms(terms, logger):
    """Harvest suggestions for extra terms only (rung 2): (phrases, counts, answered, total)."""
    return _harvest_groups([(t, 2, 0.5, build_term_seeds(t), _acc(t)) for t in terms], logger)


def _acc(term):
    return lambda p: names(p, term)


def _harvest_groups(groups, logger):
    jobs = [(seed, w * mult, eng, via, rung, accept) for via, rung, mult, seeds, accept in groups
            for seed, w, kind in seeds for eng in ENGINES
            if not (kind == "alpha" and eng in NO_ALPHA)]
    strikes = {e: 0 for e in ENGINES}
    lock = threading.Lock()
    start = google_pacer.refusal_count()

    def work(job):
        seed, w, eng, via, rung, accept = job
        with lock:
            if strikes[eng] >= MAX_STRIKES:
                return job, None
        res = fetch(eng, seed, logger)
        if res is None:
            with lock:
                strikes[eng] += 1
                if (eng.startswith("google-") and google_pacer.refusal_count() - start >= 2
                        and any(strikes[e] < MAX_STRIKES for e in ENGINES if e.startswith("google-"))):
                    for e in ENGINES:
                        if e.startswith("google-"):
                            strikes[e] = MAX_STRIKES
                    log.info("Google is refusing lookups; skipping the rest of the Google lookups for this search.")
        return job, res

    found = {}
    counts = {e: [0, 0] for e in ENGINES}
    results = {}
    with ThreadPoolExecutor(4) as gex, ThreadPoolExecutor(4) as oex:
        futs = [(i, (gex if job[2].startswith("google-") else oex).submit(work, job))
                for i, job in enumerate(jobs)]
        for i, f in futs:
            results[i] = f.result()
    for i in range(len(jobs)):
        (seed, w, eng, via, rung, accept), phrases = results[i]
        counts[eng][1] += 1
        if phrases is None:
            continue
        counts[eng][0] += 1
        for rank, raw in enumerate(phrases):
            p = " ".join(raw.lower().split())
            if p == seed.strip() or not accept(p):
                continue
            d = found.setdefault(p, {"phrase": p, "score": 0.0, "engines": [],
                                     "seeds": [], "via": via, "rung": rung, "best": {}})
            d["rung"] = min(d["rung"], rung)
            v = w / (rank + 1)
            if v > d["best"].get(eng, 0.0):
                d["best"][eng] = v
            if seed not in d["seeds"]:
                d["seeds"].append(seed)
    out = []
    for d in found.values():
        best = d.pop("best")
        fam = {k: v for k, v in best.items() if k.startswith("google-")}
        if "bing" in best or "ddg" in best:
            fam["bing"] = max(best.get("bing", 0.0), best.get("ddg", 0.0))
        d["sources"] = sorted(best)
        d["countries"] = sum(1 for k in best if k.startswith("google-"))
        d["engines"] = sorted(({"google"} if d["countries"] else set())
                              | ({"bing"} if "bing" in fam else set()))
        d["score"] = round(sum(fam.values()), 4)
        out.append(d)
    out.sort(key=lambda d: -d["score"])
    for e, (a, t) in counts.items():
        log.info(f"  {e}: answered {a}/{t}")
    for e in ENGINES:
        if strikes[e] >= MAX_STRIKES:
            log.info(f"WARNING: {e} was cut off after {MAX_STRIKES} failures; results are incomplete.")
    return out, counts, sum(c[0] for c in counts.values()), len(jobs)


def _to_id(raw):
    if isinstance(raw, bool):
        return 0
    try:
        return int(str(raw).strip().lstrip("#"))
    except (ValueError, TypeError):
        return 0


def _market_block(market, scope):
    """The market line plus, when given, the parts of the market searched as it."""
    out = f"Market: {market}"
    parts = [x for x in ((scope or {}).get("parts") or []) if x]
    if parts:
        out += f"\nPart of this market (searched as this market): {', '.join(parts)}"
    return out


MEMO_VERSION = 1


def _memo_key(*parts) -> str:
    """Short hash of everything a saved model answer depends on."""
    raw = json.dumps([MEMO_VERSION, *parts], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _memo_dir(market) -> Path:
    return CACHE / slugify(pipeline._market_core(market)) / "memo"


def _memo_read(market, name) -> dict | None:
    """A saved model answer, or None when missing or unreadable."""
    try:
        data = json.loads((_memo_dir(market) / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _memo_write(market, name, data):
    d = _memo_dir(market)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _label_call(market, context, items, logger, scope=None):
    """items: [(id, dict)]. Returns {id: (kind, angle, intel)} for valid entries only."""
    user = (f"{_market_block(market, scope)}\n\nThe blog this is for:\n{context}\n\n"
            "Phrases (#id | rung | phrase):\n" +
            "\n".join(f"#{i} | {d.get('rung', 1)} | {d['phrase']}" for i, d in items))
    data = llm.chat_json(LABEL_SYSTEM, user, call_name="topic_gap_label",
                         logger=logger, temperature=0,
                         reasoning_effort=config.TOPIC_REASONING_EFFORT,
                         max_tokens=32000 if config.TOPIC_REASONING_EFFORT else 4000,
                         timeout_s=config.TOPIC_LLM_TIMEOUT_S if config.TOPIC_REASONING_EFFORT else None)
    wanted = {i for i, _ in items}
    got = {}
    for e in data.get("labels", []) or []:
        if not isinstance(e, (list, tuple)) or len(e) < 2:
            continue
        n = _to_id(e[0])
        kind = str(e[1]).strip().lower()
        angle = str(e[2]).strip().lower() if len(e) > 2 and e[2] else ""
        intel = str(e[3]).strip().lower() if len(e) > 3 and e[3] else ""
        if n not in wanted or n in got or kind not in KINDS:
            continue
        if kind == "research":
            if angle not in ANGLES or intel not in INTEL:
                continue
        else:
            angle, intel = "", ""
        got[n] = (kind, angle, intel)
    return got


def _relevance_call(market, context, items, logger, scope=None):
    """items: [(id, dict)]. Returns the set of ids judged NOT about this market (empty set on a bad answer)."""
    user = (f"{_market_block(market, scope)}\n\nThe blog this is for:\n{context}\n\nPhrases (#id | phrase):\n" +
            "\n".join(f"#{i} | {d['phrase']}" for i, d in items))
    data = llm.chat_json(RELEVANCE_SYSTEM, user, call_name="topic_gap_relevance", logger=logger,
                         temperature=0, max_tokens=4000)
    wanted = {i for i, _ in items}
    return {n for n in (_to_id(x) for x in (data.get("off") or [])) if n in wanted}


def label_phrases(market, phrases, context, logger, scope=None):
    """Filter and label phrases in place (kind, angle, intel): stale, off-market, headline figure, domain label.
    Returns the number sent to the domain label."""
    fresh = []
    stale_n = 0
    for d in phrases:
        if is_stale(d["phrase"]):
            d["kind"], d["angle"], d["intel"] = "stale", "", ""
            stale_n += 1
        else:
            fresh.append(d)
    log.info(f"Stale phrases (year older than {WINDOW_DAYS} days): {stale_n}")
    name_words = {w for w in re.split(r"[^a-z0-9]+", pipeline._market_core(market).lower()) if w}
    kept, junk_counts = [], {}
    for d in fresh:
        reason = query_rules.junk_reason(d["phrase"], name_words)
        if reason:
            d["kind"], d["angle"], d["intel"] = "junk", "", ""
            d["junk"] = reason
            junk_counts[reason] = junk_counts.get(reason, 0) + 1
        else:
            kept.append(d)
    log.info(f"Rule junk: {sum(junk_counts.values())} ({junk_counts})")
    fresh = kept
    sig = _memo_key(market, context, sorted((scope or {}).get("parts") or []), LABEL_SYSTEM, RELEVANCE_SYSTEM)
    memo = _memo_read(market, f"labels_{sig}") or {}
    numbered = list(enumerate(fresh, 1))
    todo = []
    for i, d in numbered:
        if d["phrase"] in memo:
            d["kind"], d["angle"], d["intel"] = memo[d["phrase"]]
        else:
            todo.append((i, d))
    log.info(f"Phrases reused from saved labels: {len(numbered) - len(todo)}")

    def _relevance_batch(batch):
        try:
            return _relevance_call(market, context, batch, logger, scope)
        except llm.LLMError as e:
            logger.warning(f"[relevance] batch failed, treating as nothing off: {e}")
            return set()

    rel_batches = [todo[s:s + RELEVANCE_BATCH] for s in range(0, len(todo), RELEVANCE_BATCH)]
    off = set()
    if rel_batches:
        with ThreadPoolExecutor(LLM_WORKERS) as ex:
            for res in ex.map(_relevance_batch, rel_batches):
                off |= res
    rest = []
    for i, d in todo:
        if i in off:
            d["kind"], d["angle"], d["intel"] = "off_market", "", ""
        else:
            rest.append((i, d))
    log.info(f"Off-market phrases: {len(off)}")

    llm_items = []
    for i, d in rest:
        if STANDARD_RE.search(d["phrase"]):
            d["kind"], d["angle"], d["intel"] = "report_standard", "", ""
        else:
            llm_items.append((i, d))

    failed_batches = []

    def _label_batch(batch):
        try:
            got = _label_call(market, context, batch, logger, scope)
            missing = [(i, d) for i, d in batch if i not in got]
            if missing:
                logger.info(f"[label] re-sending {len(missing)} missing/invalid ids")
                got.update(_label_call(market, context, missing, logger, scope))
        except llm.LLMError as e:
            logger.warning(f"[label] batch failed, marking unlabeled: {e}")
            got = {}
            failed_batches.append(1)
        for i, d in batch:
            d["kind"], d["angle"], d["intel"] = got.get(i, ("unlabeled", "", ""))

    label_batches = [llm_items[s:s + LABEL_BATCH] for s in range(0, len(llm_items), LABEL_BATCH)]
    if label_batches:
        with ThreadPoolExecutor(LLM_WORKERS) as ex:
            list(ex.map(_label_batch, label_batches))
        if len(failed_batches) == len(label_batches):
            raise llm.LLMError("The model server could not be reached while sorting the search phrases; "
                               "try the step again.")
    saved = {d["phrase"]: [d["kind"], d["angle"], d["intel"]] for _, d in todo
             if d["kind"] in ("off_market", "report_standard", "research", "no_value", "noise")}
    if saved:
        _memo_write(market, f"labels_{sig}", {**memo, **saved})
    counts = {"stale": stale_n}
    for _, d in numbered:
        counts[d["kind"]] = counts.get(d["kind"], 0) + 1
    log.info(f"Labels per kind: {counts}")
    return len(llm_items)


def group_research(market, research_phrases, context, logger, scope=None):
    top = sorted(research_phrases, key=lambda d: -d["score"])[:GROUP_LIMIT]
    by_phrase = {d["phrase"]: d for d in top}
    user = (f"{_market_block(market, scope)}\n\nThe blog this is for:\n{context}\n\n"
            "Phrases (#id | score | rung | angle | intel | phrase):\n" +
            "\n".join(f"#{i} | {d['score']:.2f} | {d.get('rung', 1)} | {d['angle']} | "
                      f"{d.get('intel', '')} | {d['phrase']}"
                      for i, d in enumerate(top, 1)))
    key = _memo_key(user, GROUP_SYSTEM)
    data = _memo_read(market, f"group_{key}")
    if data is None:
        data = llm.chat_json(GROUP_SYSTEM, user, call_name="topic_gap_group",
                             logger=logger, temperature=0,
                             reasoning_effort=config.TOPIC_REASONING_EFFORT,
                             max_tokens=32000 if config.TOPIC_REASONING_EFFORT else 8000,
                             timeout_s=config.TOPIC_LLM_TIMEOUT_S if config.TOPIC_REASONING_EFFORT else None)
        if isinstance(data.get("topics"), list) and data["topics"]:
            _memo_write(market, f"group_{key}", data)
    placed = set()
    raw_topics = []
    for t in data.get("topics", []) or []:
        members = []
        for raw_id in t.get("ids", []) or []:
            n = _to_id(raw_id)
            if 1 <= n <= len(top):
                p = top[n - 1]["phrase"]
                if p not in placed:
                    placed.add(p)
                    members.append(p)
        if members:
            raw_topics.append((t, members))
    rest = [d["phrase"] for d in top if d["phrase"] not in placed]
    if rest:
        raw_topics.append(({"topic": "Ungrouped research phrases"}, rest))
    topics = []
    for t, members in raw_topics:
        aq = str(t.get("analyst_question") or "")
        intel = str(t.get("intel") or "").strip().lower()
        if intel not in INTEL:
            member_intel = [by_phrase[p].get("intel", "") for p in members
                            if by_phrase[p].get("intel", "") in INTEL]
            intel = max(set(member_intel), key=member_intel.count) if member_intel else ""
        topics.append({
            "intel": intel,
            "topic": t.get("topic", ""), "question": aq,
            "kind": "research",
            "rung": min(by_phrase[p].get("rung", 1) for p in members),
            "angle": str(t.get("angle") or ""),
            "analyst_question": aq,
            "search_query": " ".join(str(t.get("search_query") or "").split()),
            "niche_link": str(t.get("niche_link") or ""),
            "demand": round(sum(by_phrase[p]["score"] for p in members), 4),
            "engines": sorted({e for p in members for e in by_phrase[p]["engines"]}),
            "phrases": sorted(members, key=lambda p: -by_phrase[p]["score"]),
            "phrase_engines": {p: list(by_phrase[p]["engines"]) for p in members},
        })
    topics.sort(key=lambda t: -t["demand"])
    return topics


SCREEN_SYSTEM = """You screen candidate blog topics for a market research blog about one market. The blog's readers are businesses that need market research, market intelligence, competitor intelligence or business intelligence about this market. You get the market name, the blog context, and a numbered list of topics. Each line reads: #n | topic | analyst_question | intel | up to 5 member phrases.

Give every topic exactly one verdict. "keep" is the only positive verdict. All other verdicts mark negative topics the blog must avoid.

"keep": the member phrases are about THIS market, meaning this market's own product or service, including any listed part of it (the blog only shows which meaning of the market's name is meant), and the answer would help a company that competes in, supplies, invests in or buys from this market make a business decision: demand and growth, buyers and their needs, prices and costs at business scale, competitors and their moves, technology and regulation that change the market, deals and investment.

Negative topics:
- "off_market": the phrases are about something other than this market. This covers a different product or industry that only shares a word with this market's name; a broader parent category where the phrases do not narrow down to this market; and a neighbouring category that the same buyers also use but that is a separate product or service. A topic about a listed part of this market is never "off_market".
- "individual": the person typing the phrases acts as a private consumer for themselves or their family, not for an organisation. This covers what they personally pay, whether they personally qualify, how they apply or sign up, how to read their own result, and finding a provider near them for personal use. It stays "individual" even when the service belongs to this market.
- "career": the phrases are about a person's work in the field rather than the market. This covers jobs, salaries, hiring of individuals, qualifications, courses, training, certifications and exam preparation for a person.
- "how_to": the phrases ask how to carry out the work or operate a tool, ask for a basic definition, or ask how two terms or categories differ, and the answer would be instructions, a glossary entry or a definition with nothing about the market's demand, players, prices or direction.
- "brand_support": the phrases are a customer's or user's lookup for one named company: its login, contact details, account, customer service, product manual, or complaints about it. A named company's business performance, strategy, share, deals or competitive position is not this verdict; that is "keep".
- "duplicate": the topic asks the same underlying question as another topic in the list, even when it is worded differently or narrowed to a different provider type, product variant or channel. Give the number of the topic it duplicates in the note; the topic with the higher demand-bearing phrases stays "keep".
- "fixed_section": every post on this market already answers the topic's question in its fixed parts, so a topic section would repeat them. The fixed parts are a market snapshot (the market's overall size, forecast and growth rate) and a key-players section (which companies lead the market, hold share, or provide its product or service, in the market as a whole or in any region, segment or provider type). A question about one specific business matter of those companies, such as their prices, deals, investment, technology or capacity, is not this verdict.

Rules:
- Every topic number must appear exactly once.
- The note is a short reason of at most 15 words. For "duplicate" it must name the duplicated topic's number.
- Judge by WHO would type the member phrases and WHY, not by the topic name or the analyst_question. The analyst_question is a rewrite and can make a negative topic look like a business one.
- When the member phrases are mixed, give the verdict that fits most of them.
- A price or cost topic is "keep" only when its phrases reflect a business buying or providing at business scale; when they reflect one person paying for themselves it is "individual".
- When unsure between "keep" and a negative verdict, choose the negative verdict.

Return only JSON of this shape: {"screen": [[n, verdict, note], ...]}"""

SCREEN_VERDICTS = ("keep", "off_market", "individual", "career", "how_to", "brand_support", "duplicate", "fixed_section")


def _screen_call(market, context, items, logger, scope=None):
    """items: [(n, topic dict)]. Returns {n: (verdict, note)} for valid entries only."""
    lines = []
    for n, t in items:
        lines.append(f"#{n} | {t['topic']} | {t['analyst_question']} | {t['intel']} | "
                     + "; ".join(t["phrases"][:5]))
    user = (f"{_market_block(market, scope)}\n\nThe blog this is for:\n{context}\n\n"
            "Topics (#n | topic | analyst_question | intel | member phrases):\n" + "\n".join(lines))
    data = llm.chat_json(SCREEN_SYSTEM, user, call_name="topic_gap_screen",
                         logger=logger, temperature=0, max_tokens=6000)
    wanted = {n for n, _ in items}
    got = {}
    for e in data.get("screen", []) or []:
        if not isinstance(e, (list, tuple)) or len(e) < 2:
            continue
        n = _to_id(e[0])
        verdict = str(e[1]).strip().lower()
        note = str(e[2]).strip() if len(e) > 2 and e[2] else ""
        if n not in wanted or n in got or verdict not in SCREEN_VERDICTS:
            continue
        got[n] = (verdict, note)
    return got


def screen_topics(market, context, topics, logger, scope=None):
    """Screen grouped topics. Returns (kept, screened_out); sets t['screen'] on every topic."""
    pool = [t for t in topics if t.get("topic") != "Ungrouped research phrases"]
    items = list(enumerate(pool, 1))
    key = _memo_key(market, context, sorted((scope or {}).get("parts") or []), SCREEN_SYSTEM,
                    [[t["topic"], t["analyst_question"], t["intel"], t["phrases"][:5]] for _, t in items])
    saved = _memo_read(market, f"screen_{key}")
    if saved is not None:
        got = {int(k): tuple(v) for k, v in saved.items()}
    else:
        got = _screen_call(market, context, items, logger, scope) if items else {}
        missing = [(n, t) for n, t in items if n not in got]
        if missing:
            logger.info(f"[screen] re-sending {len(missing)} missing/invalid topics")
            got.update(_screen_call(market, context, missing, logger, scope))
        if items and all(n in got for n, _ in items):
            _memo_write(market, f"screen_{key}", {str(n): [v, note] for n, (v, note) in got.items()})
    for n, t in items:
        v, note = got.get(n, ("keep", "not screened"))
        t["screen"] = {"verdict": v, "note": note}
    kept = sorted((t for t in pool if t["screen"]["verdict"] == "keep"),
                  key=lambda t: -t["demand"])
    for t in kept[TOPIC_LIMIT:]:
        t["screen"] = {"verdict": "over_limit", "note": f"below the top {TOPIC_LIMIT} by demand"}
    kept = kept[:TOPIC_LIMIT]
    screened_out = [t for t in pool if t["screen"]["verdict"] != "keep"]
    counts = {}
    for t in pool:
        v = t["screen"]["verdict"]
        counts[v] = counts.get(v, 0) + 1
    log.info(f"Screen verdicts: {counts}")
    return kept, screened_out


CACHE_VERSION = 3


def mine(market: str, context: str, logger, refresh: bool = False, segments_text: str | None = None,
         has_report: bool = False) -> dict:
    """Mine, label, group and screen the searched topics for `market`. `context` is the blog's title plus opening text.
    Searching is driven by the market's own name; with a CMI report its segments are searched only when the
    market's own names give too few topics.
    Returns the same dict the prototype wrote to step1.json."""
    core = pipeline._market_core(market)
    slug = slugify(core)
    cache = CACHE / slug / ("suggestions_cmi.json" if has_report else "suggestions_nocmi.json")
    raw = None
    frozen = config.TOPIC_FROZEN
    if cache.exists() and (frozen or (not refresh
                                      and time.time() - cache.stat().st_mtime < 7 * 86400)):
        raw = json.loads(cache.read_text(encoding="utf-8"))
        if "parents" not in raw or raw.get("version") != CACHE_VERSION:
            raw = None
    if frozen and raw is None:
        raise RuntimeError(f"frozen mode: no saved search queries for {market} at {cache}")
    if raw is not None:
        phrases, answered, total = raw["phrases"], raw["answered"], raw["total"]
        synonyms, parents = raw["synonyms"], raw["parents"]
        alternatives, dropped = raw["alternatives"], raw.get("dropped_synonyms", [])
        segments = raw.get("segments", [])
        counts = raw["engine_counts"]
        logger.info(f"Reusing cached suggestions ({len(phrases)} phrases).")
    else:
        plan = plan_terms(market, context, logger,
                          segments_text=segments_text if has_report else None)
        parents, alternatives = plan["parents"], plan["alternatives"]
        synonyms, dropped = validate_terms(plan["synonyms"], logger, label="Synonyms")
        segments, _ = validate_terms(plan["segments"], logger, label="Segments")
        phrases, counts, answered, total = harvest(market, core, synonyms, parents, alternatives, logger)
        cache.parent.mkdir(parents=True, exist_ok=True)
        raw = {"version": CACHE_VERSION, "phrases": phrases, "answered": answered, "total": total,
               "synonyms": synonyms, "dropped_synonyms": dropped,
               "parents": parents, "alternatives": alternatives,
               "segments": segments,
               "engine_counts": counts}
        if total and answered >= 0.9 * total:
            cache.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        else:
            logger.info(f"Search was incomplete ({answered}/{total} lookups answered); not saving it, so the next run searches again.")
    phrases = finalize(phrases)
    if len(phrases) > QUERY_LIMIT:
        logger.info(f"Query limit: keeping the {QUERY_LIMIT} most-searched of {len(phrases)} phrases")
        phrases = phrases[:QUERY_LIMIT]
    scope = {"parts": list(synonyms)}
    label_phrases(market, phrases, context, logger, scope=scope)
    research_ph = [d for d in phrases if d.get("kind") == "research"]
    topics = group_research(market, research_ph, context, logger, scope=scope)
    topics, screened_out = screen_topics(market, context, topics, logger, scope=scope)
    segments_searched = False
    if not has_report and len(topics) < config.TOPIC_MIN_KEPT and not segments:
        segments = list(raw.get("llm_segments") or [])
        if not segments and "llm_segments" not in raw and not frozen:
            plan = plan_terms(market, context, logger, ask_segments=True)
            segments, _ = validate_terms(plan["segments"], logger, label="Segments")
            raw["llm_segments"] = segments
            if cache.exists():
                fresh = json.loads(cache.read_text(encoding="utf-8"))
                fresh["llm_segments"] = list(segments)
                cache.write_text(json.dumps(fresh, indent=2), encoding="utf-8")
        if segments:
            logger.info(f"[mining] no CMI report and only {len(topics)} topic(s); "
                        f"also searching segments the model named: {segments}")
    if segments and len(topics) < config.TOPIC_MIN_KEPT:
        if has_report:
            logger.info(f"Only {len(topics)} topic(s) from the market's own names; "
                        f"also searching its segments: {segments}")
        seg_raw = raw.get("segment_phrases") if raw else None
        if seg_raw is None:
            seg_raw, _c, _a, _t = harvest_terms(segments, logger)
            if not frozen and cache.exists():
                fresh = json.loads(cache.read_text(encoding="utf-8"))
                fresh["segment_phrases"] = json.loads(json.dumps(seg_raw))
                cache.write_text(json.dumps(fresh, indent=2), encoding="utf-8")
        have = {d["phrase"] for d in phrases}
        new = finalize([d for d in seg_raw if d["phrase"] not in have])
        if len(new) > QUERY_LIMIT:
            new = new[:QUERY_LIMIT]
        scope["parts"] = list(synonyms) + list(segments)
        label_phrases(market, new, context, logger, scope=scope)
        phrases = phrases + new
        research_ph = [d for d in phrases if d.get("kind") == "research"]
        topics = group_research(market, research_ph, context, logger, scope=scope)
        topics, screened_out = screen_topics(market, context, topics, logger, scope=scope)
        segments_searched = True
    result = {"market": market, "core": core, "requests_answered": answered,
              "requests_total": total, "synonyms": synonyms, "dropped_synonyms": dropped,
              "parents": parents, "alternatives": alternatives,
              "segments": segments, "segments_searched": segments_searched,
              "scope": scope,
              "engine_counts": counts, "phrases": phrases, "topics": topics,
              "screened_out": screened_out}
    return result
