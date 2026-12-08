"""Step 1 market-name check: a market name is real when research firms publish a report under it.

The orient LLM sometimes invents market names no firm publishes; those would drive the CMI catalog match and become the
agent's own market. check_name() searches the web for one name; verify_orient() checks the orient's names and, when the
own market is not real, re-picks it from names research-firm titles actually show."""
import json
import pickle
import logging
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import config
import llm
import prompts

_MAX_NAMES = 10
_MIN_FIRMS = 2
_POOL_MAX = 20
_EMBED_CAP = 400
_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
_QUALIFIER = re.compile(
    r"^(?:the\s+)?(?:u\.s\.a?\.?|usa?|united\s+states(?:\s+of\s+america)?|north\s+america|global|worldwide|europe|european|"
    r"asia[\s-]pacific|apac|latin\s+america|middle\s+east(?:\s+and\s+africa)?|mea|emea|india|china|japan|uk|canada)\s+",
    re.IGNORECASE)
_STOP = {_w for _w in ("a an and are as at be by for from has have in into is it its of on or our that the their this to we with "
                       "which who will your you can not also more most such than then these those about over under use used using "
                       "provide provides provided based new").split()}
_SMALL = {"and", "of", "for", "in", "the", "by", "to", "&", "a", "an", "on", "with"}

_index_lock = threading.Lock()
_INDEX: dict | None = None


def _title_case(s: str) -> str:
    words = s.split()
    return " ".join(w if w.isupper() and len(w) > 1 else (w.lower() if i and w.lower() in _SMALL else w[:1].upper() + w[1:].lower())
                    for i, w in enumerate(words))


def _build_index(logger: logging.Logger, files: list) -> dict:
    """{frozenset(stemmed non-generic slug tokens): {"hosts": set, "label": str}} over every saved rival sitemap's report URLs."""
    from topic_gap import sitemaps
    t0 = time.time()
    hosts_of: dict[frozenset, set] = {}
    labels: dict[frozenset, Counter] = {}
    n_files = 0
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("status") != "ok":
            continue
        n_files += 1
        host = f.stem.lower().removeprefix("www.")
        for u in data.get("urls") or []:
            if not sitemaps._is_report(u):
                continue
            toks = sitemaps._slug_tokens(u)
            key = frozenset(st for st in (sitemaps._stem(t) for t in toks) if st not in sitemaps.GENERIC)
            if not key:
                continue
            hosts_of.setdefault(key, set()).add(host)
            labels.setdefault(key, Counter())[tuple(t for t in toks if sitemaps._stem(t) not in sitemaps.GENERIC)] += 1
    index = {k: {"hosts": h, "label": " ".join(labels[k].most_common(1)[0][0])} for k, h in hosts_of.items()}
    logger.info(f"[market-check] sitemap index built in {time.time() - t0:.1f}s: {len(index)} market keys from {n_files} host file(s)")
    return index


_CACHE_NAME = "_market_index.pkl"


def _sitemap_files() -> list:
    return sorted(f for f in config.SITEMAP_DIR.glob("*.json") if not f.name.startswith("_"))


def _load_or_build(logger: logging.Logger) -> dict:
    files = _sitemap_files()
    sig = [(f.name, f.stat().st_mtime) for f in files]
    cache = config.SITEMAP_DIR / _CACHE_NAME
    t0 = time.time()
    try:
        with open(cache, "rb") as fh:
            saved = pickle.load(fh)
        if saved.get("sig") == sig:
            logger.info(f"[market-check] sitemap index loaded from cache in {time.time() - t0:.1f}s: {len(saved['index'])} market keys")
            return saved["index"]
    except Exception:  # noqa: BLE001 - missing or stale cache: rebuild
        pass
    index = _build_index(logger, files)
    if index:
        try:
            with open(cache, "wb") as fh:
                pickle.dump({"sig": sig, "index": index}, fh, protocol=pickle.HIGHEST_PROTOCOL)
        except OSError as e:
            logger.warning(f"[market-check] could not save the index cache: {e}")
    return index


def _get_index(logger: logging.Logger) -> dict:
    global _INDEX
    with _index_lock:
        if _INDEX is None:
            _INDEX = _load_or_build(logger)
        return _INDEX


def _key(text: str) -> frozenset:
    from topic_gap import sitemaps
    return frozenset(st for st in (sitemaps._stem(t) for t in re.findall(r"[a-z0-9]+", text.lower()) if not t.isdigit())
                     if st not in sitemaps.GENERIC)


def check_name(name: str, logger: logging.Logger) -> dict:
    """{"name", "firms": [research hosts whose saved sitemap lists a report on this market], "seen": []}. Never raises."""
    result = {"name": name, "firms": [], "seen": []}
    try:
        import external_reports
        core = external_reports._market_core(name)
        keys = {_key(core), _key(_QUALIFIER.sub("", core, count=1))} - {frozenset()}
        index = _get_index(logger)
        hosts: set[str] = set()
        for k in keys:
            hosts |= index.get(k, {}).get("hosts", set())
        result["firms"] = sorted(hosts)
    except Exception as e:  # noqa: BLE001 - a check must never break Step 1
        logger.warning(f"[market-check] check for {name!r} failed: {e}")
        result["firms"] = []
    return result


def related_names(words: set, min_firms: int = _MIN_FIRMS, limit: int = 30, query: str = "",
                  logger: logging.Logger | None = None) -> list[dict]:
    """Index entries used by >= min_firms firms whose key shares a token with the stemmed non-generic words. Ranked by
    closeness in meaning to `query` (embedding cosine, then firms) when a query is given and embedding works, else by shared
    tokens then firms. Returns [{"name", "firms", "score"}]."""
    from topic_gap import sitemaps
    logger = logger or logging.getLogger("market_check")
    w = {sitemaps._stem(x.lower()) for x in words if x and not x.isdigit()} - sitemaps.GENERIC - _STOP
    if not w:
        return []
    rows = []
    for k, v in _get_index(logger).items():
        n = len(v["hosts"])
        shared = len(k & w)
        if n >= min_firms and shared:
            rows.append((shared, n, v["label"]))
    rows.sort(key=lambda r: (-r[0], -r[1], r[2]))
    if query.strip():
        rows = rows[:_EMBED_CAP]
        try:
            import reports
            names = [f"{_title_case(r[2])} Market" for r in rows]
            vecs = reports.embed([_QUERY_PREFIX + query.strip()] + names)
            scores = (vecs[1:] @ vecs[0]).tolist()
            ranked = sorted(zip(scores, rows, names), key=lambda t: (-t[0], -t[1][1]))
            return [{"name": nm, "firms": r[1], "score": round(float(sc), 3)} for sc, r, nm in ranked[:limit]]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[market-check] embedding rank failed, using token rank: {e}")
    return [{"name": f"{_title_case(label)} Market", "firms": n, "score": 0.0} for _, n, label in rows[:limit]]


def _orient_words(orient: dict, names: list[str]) -> set:
    parts = list(names) + [k for k in orient.get("scope_keywords") or [] if isinstance(k, str)]
    parts += [str(orient.get("topic_summary") or ""), str(orient.get("client_offer") or "")]
    return {t for p in parts for t in re.findall(r"[a-z0-9]+", p.lower()) if len(t) > 2 and t not in _STOP}


def _dedupe(names) -> list[str]:
    out, used = [], set()
    for n in names:
        if isinstance(n, str) and n.strip() and n.strip().lower() not in used:
            used.add(n.strip().lower())
            out.append(n.strip())
    return out


def _pick_from_pool(orient: dict, pool: list[tuple[str, int]], logger: logging.Logger) -> dict:
    numbered = "\n".join(f"{i}. {n} ({c} research firms)" for i, (n, c) in enumerate(pool, 1))
    reply = llm.chat_json(prompts.MARKET_PICK_SYSTEM, prompts.MARKET_PICK_USER.format(
        topic_summary=orient.get("topic_summary") or "", client_offer=orient.get("client_offer") or "",
        rejected=orient.get("own_market") or "", pool=numbered,
    ), call_name="market_pick", temperature=0.1, logger=logger)
    return reply if isinstance(reply, dict) else {}


def verify_orient(orient: dict, logger: logging.Logger) -> dict:
    """Check the orient's market names against the rival firms' saved sitemaps and fix the own market when it is not a real, published market.
    Never raises: on any failure the orient is returned unchanged."""
    try:
        own = str(orient.get("own_market") or "").strip()
        cands = [c for c in (orient.get("candidate_markets") or []) if isinstance(c, str)]
        names = _dedupe([own] + cands)[:_MAX_NAMES]
        if not names:
            return orient
        if not _get_index(logger):
            logger.info("[market-check] no saved rival sitemaps; check skipped")
            return orient
        with ThreadPoolExecutor(3) as ex:
            checks = list(ex.map(lambda n: check_name(n, logger), names))
        counts = {c["name"]: len(c["firms"]) for c in checks}
        for n in names:
            logger.info(f"[market-check] {n}: {counts[n]} research firm(s)" + (" — real" if counts[n] >= _MIN_FIRMS else " — not found"))
        real = [n for n in names if counts[n] >= _MIN_FIRMS]
        own_real = bool(own) and own in real
        info = {"checked": counts, "own_market_real": own_real, "replaced": ""}
        orient["market_check"] = info
        if own_real:
            if len(real) >= 3:
                orient["candidate_markets"] = [c for c in cands if c in real or c.lower() == own.lower()]
            return orient
        pool_map: dict[str, tuple[str, int]] = {n.lower(): (n, counts[n]) for n in real}
        query = f'{orient.get("topic_summary") or ""} {orient.get("client_offer") or ""}'.strip()
        related = related_names(_orient_words(orient, names), limit=30, query=query, logger=logger)
        for r in related:
            pool_map.setdefault(r["name"].lower(), (r["name"], r["firms"]))
        # real names first, then the related names in their meaning order
        order = {n.lower(): i for i, n in enumerate(list(real) + [r["name"] for r in related])}
        pool = sorted(pool_map.values(), key=lambda p: order.get(p[0].lower(), 999))[:_POOL_MAX + len(real)]
        logger.info("[market-check] pool for the re-pick: " + "; ".join(f"{n} ({c})" for n, c in pool))
        pool_names = [n for n, _ in pool]
        if not pool_names:
            logger.info("[market-check] own market not real and no real names found; keeping the orient as is")
            return orient
        reply = _pick_from_pool(orient, pool, logger)
        by_low = {n.lower(): n for n, _ in pool}
        picked = by_low.get(str(reply.get("own_market") or "").strip().lower())
        if not picked:
            logger.info("[market-check] the pick returned no usable market; keeping the orient as is")
            return orient
        returned = [by_low[c.strip().lower()] for c in (reply.get("candidate_markets") or [])
                    if isinstance(c, str) and c.strip().lower() in by_low]
        orient["own_market"] = picked
        orient["candidate_markets"] = _dedupe([picked] + returned + real)[:_MAX_NAMES]
        sm = orient.get("suggested_markets")
        if isinstance(sm, dict):
            sm["tier1"] = _dedupe([picked] + [t for t in (sm.get("tier1") or []) if isinstance(t, str)])[:3]
        info["replaced"] = own
        logger.info(f"[market-check] own market {own!r} replaced by {picked!r}")
        return orient
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[market-check] verification failed, keeping the orient as is: {e}")
        return orient
