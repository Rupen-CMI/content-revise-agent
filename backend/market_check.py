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
_POOL_MAX = 30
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


_LABEL_DROP = {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in (
    "market markets report reports size share analysis industry forecast global trend trends outlook growth statistic statistics "
    "research insight insights overview").split()}
_LABEL_SMALL = {"and", "the", "of", "by", "to", "in", "for"}
# Words report addresses always carry ("market-size-share-trends-analysis"), so the sitemap check drops them. When a market's own
# name has one of them as part of its meaning, a near match (one extra word) is not counted for it, as it can be a different market.
_UNCHECKABLE = {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in (
    "trend trends insight insights research analysis statistic statistics forecast outlook overview growth report reports "
    "share size").split()}


def _label_tokens(toks: list) -> tuple:
    """Slug tokens for the display label: keep product/offer words (services, software ...), drop report boilerplate and edge small words."""
    out = [t for t in toks if (t[:-1] if len(t) > 3 and t.endswith("s") else t) not in _LABEL_DROP]
    while out and out[0] in _LABEL_SMALL:
        out.pop(0)
    while out and out[-1] in _LABEL_SMALL:
        out.pop()
    return tuple(out)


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
            lab = _label_tokens(toks) or tuple(t for t in toks if sitemaps._stem(t) not in sitemaps.GENERIC)
            labels.setdefault(key, Counter())[lab] += 1
    index = {k: {"hosts": h, "label": " ".join(labels[k].most_common(1)[0][0])} for k, h in hosts_of.items()}
    logger.info(f"[market-check] sitemap index built in {time.time() - t0:.1f}s: {len(index)} market keys from {n_files} host file(s)")
    return index


_CACHE_NAME = "_market_index_v2.pkl"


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
            index = _load_or_build(logger)
            if not index:
                return index        # an empty index is not kept, so a later call retries
            _INDEX = index
        return _INDEX


def _key(text: str) -> frozenset:
    from topic_gap import sitemaps
    return frozenset(st for st in (sitemaps._stem(t) for t in re.findall(r"[a-z0-9]+", text.lower()) if not t.isdigit())
                     if st not in sitemaps.GENERIC)


def check_name(name: str, logger: logging.Logger) -> dict:
    """{"name", "firms": [hosts listing a report on exactly this market], "near_firms": [hosts listing a report whose market key is
    this one plus ONE extra non-generic word], "seen": []}. When the name itself holds a word report addresses always carry (trend,
    insight ...), the check cannot tell it apart: "unverifiable" lists those words and near_firms stays empty (exact matches still counted). Never raises."""
    result = {"name": name, "firms": [], "near_firms": [], "seen": []}
    try:
        import external_reports
        core = external_reports._market_core(name)
        words = re.findall(r"[a-z0-9]+", _QUALIFIER.sub("", core, count=1).lower())
        stems = [t[:-1] if len(t) > 3 and t.endswith("s") else t for t in words if not t.isdigit()]
        lost = sorted(w for w in stems if w in _UNCHECKABLE)
        if lost:
            result["unverifiable"] = lost
            logger.info(f"[market-check] {name}: no near matches counted (its word(s) {lost} are dropped from report addresses, so a near match can be a different market)")
        keys = {_key(core), _key(_QUALIFIER.sub("", core, count=1))} - {frozenset()}
        index = _get_index(logger)
        hosts: set[str] = set()
        for k in keys:
            hosts |= index.get(k, {}).get("hosts", set())
        near: set[str] = set()
        if not lost:
            for ik, v in index.items():
                if any(k < ik and len(ik - k) == 1 for k in keys):
                    near |= v.get("hosts", set())
        result["firms"] = sorted(hosts)
        result["near_firms"] = sorted(near - hosts)
    except Exception as e:  # noqa: BLE001 - a check must never break Step 1
        logger.warning(f"[market-check] check for {name!r} failed: {e}")
        result["firms"], result["near_firms"] = [], []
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
    parts.append(str(orient.get("client_offer") or "") or str(orient.get("topic_summary") or ""))
    return {t for p in parts for t in re.findall(r"[a-z0-9]+", p.lower()) if len(t) > 2 and t not in _STOP}


def _dedupe(names) -> list[str]:
    out, used = [], set()
    for n in names:
        if isinstance(n, str) and n.strip() and n.strip().lower() not in used:
            used.add(n.strip().lower())
            out.append(n.strip())
    return out


_SELF_WORDS = frozenset({"solution", "solutions", "provider", "providers", "company", "companies", "leading", "global",
                         "innovation", "innovations", "partner", "partners"})


def plain_variants(name: str) -> list[str]:
    """Plainer forms of a self-described market name, for when the name as written is not published: each side of a slash or of
    ' and ' taken alone, and every form with the words that describe a company rather than a category dropped. Pure; never returns
    `name` itself; each result ends in ' Market'."""
    core = re.sub(r"\s+markets?\s*$", "", name.strip(), flags=re.I).strip()
    if not core:
        return []
    cores = [core]
    words = core.split()
    for i, w in enumerate(words):
        if "/" in w:
            for side in w.split("/"):
                if side.strip():
                    cores.append(" ".join(words[:i] + [side.strip()] + words[i + 1:]))
            break
    cores += [p.strip() for p in re.split(r"\s+and\s+", core, flags=re.I) if p.strip()]
    parts = list(cores)
    for c in parts:
        cores.append(" ".join(w for w in c.split() if w.lower() not in _SELF_WORDS))
    out, used = [], {name.strip().lower()}
    for c in cores:
        c = " ".join(c.split())
        if not c:
            continue
        v = f"{c} Market"
        if v.lower() not in used:
            used.add(v.lower())
            out.append(v)
    return out[:4]


def verify_orient(orient: dict, logger: logging.Logger) -> dict:
    """Check the orient's market names against the rival firms' saved sitemaps. Never replaces the own market (the exact market of
    what the client sells) EXCEPT by the client's own self-described market (identity_market, or its plainer published form) when the own market is not a published name. When the own market is real, unpublished candidate names are dropped; when it is not, it is kept and the
    closest published names are added as alternatives. Never raises: on any failure the orient is returned unchanged."""
    try:
        own = str(orient.get("own_market") or "").strip()
        cands = [c for c in (orient.get("candidate_markets") or []) if isinstance(c, str)]
        tiers = [t for k in ("tier1", "tier2", "tier3") for t in ((orient.get("suggested_markets") or {}).get(k) or [])
                 if isinstance(t, str)] if isinstance(orient.get("suggested_markets"), dict) else []
        identity = str(orient.get("identity_market") or "").strip()
        variants = plain_variants(identity) if identity else []
        names = _dedupe([own, identity] + variants + cands + tiers)[:_MAX_NAMES]
        if not names:
            return orient
        if not _get_index(logger):
            logger.info("[market-check] no saved rival sitemaps; check skipped")
            return orient
        with ThreadPoolExecutor(3) as ex:
            checks = list(ex.map(lambda n: check_name(n, logger), names))
        counts = {c["name"]: len(set(c["firms"]) | set(c.get("near_firms") or [])) for c in checks}
        for c in checks:
            n = c["name"]
            logger.info(f"[market-check] {n}: {len(c['firms'])} exact + {len(c.get('near_firms') or [])} near research firm(s)"
                        + (" — real" if counts[n] >= _MIN_FIRMS else " — not found"))
        real = [n for n in names if counts[n] >= _MIN_FIRMS]
        own_real = bool(own) and own in real
        info = {"checked": counts, "own_market_real": own_real, "replaced": ""}
        orient["market_check"] = info
        identity_pick = next((n for n in [identity] + variants if n and n in real), "")
        if not own_real and identity_pick and identity_pick.lower() != own.lower():
            logger.info(f"[market-check] own market {own!r} is not a published name; the client's self-described market {identity_pick!r} is ({counts[identity_pick]} firms): used as the own market")
            orient["own_market"] = identity_pick
            orient["identity_market"] = identity_pick
            orient["candidate_markets"] = _dedupe([identity_pick] + cands)
            sm = orient.get("suggested_markets")
            if isinstance(sm, dict):
                sm["tier1"] = _dedupe([identity_pick] + [t for t in (sm.get("tier1") or []) if isinstance(t, str)])[:3]
                for k in ("tier2", "tier3"):
                    if isinstance(sm.get(k), list):
                        sm[k] = [t for t in sm[k] if not (isinstance(t, str) and t.strip().lower() == identity_pick.lower())]
            info["replaced"] = own
            info["own_market_real"] = True
            return orient
        if own_real:
            if len(real) >= 3:
                orient["candidate_markets"] = [c for c in cands if c in real or c.lower() == own.lower()]
            return orient
        pool_map: dict[str, tuple[str, int]] = {n.lower(): (n, counts[n]) for n in real}
        query = str(orient.get("client_offer") or orient.get("topic_summary") or "").strip()
        related = None
        extra_pool: list[dict] = []
        if vectors_ready():
            try:
                related = meaning_names(query, min_firms=1, limit=_POOL_MAX, min_score=0, prefix=True) if query else []
                own_core = re.sub(r"\bmarkets?$", "", own, flags=re.I).strip()
                own_rel = (meaning_names(own_core, min_firms=1, limit=10, min_score=0) or []) if own_core else []
                best_of: dict[str, dict] = {}
                for r in (related or []) + own_rel:
                    if r["name"].lower() not in best_of or r["score"] > best_of[r["name"].lower()]["score"]:
                        best_of[r["name"].lower()] = r
                extra_pool = sorted(best_of.values(), key=lambda r: -r["score"])
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[market-check] meaning pool failed, using the word pool: {e}")
                related = None
        if related is None:
            related = related_names(_orient_words(orient, names), min_firms=1, limit=_POOL_MAX, query=query, logger=logger)
            extra_pool = related
        for r in extra_pool:
            pool_map.setdefault(r["name"].lower(), (r["name"], r["firms"]))
        # real names first, then the related names in their meaning order
        order = {n.lower(): i for i, n in enumerate(list(real) + [r["name"] for r in extra_pool])}
        pool = sorted(pool_map.values(), key=lambda p: order.get(p[0].lower(), 999))[:_POOL_MAX]
        logger.info("[market-check] pool for the re-pick: " + "; ".join(f"{n} ({c})" for n, c in pool))
        pool_names = [n for n, _ in pool]
        if not pool_names:
            logger.info("[market-check] own market not a published name and no published names found; kept as is")
            return orient
        alts = [n for n in pool_names if n.lower() != own.lower()][:6]
        orient["candidate_markets"] = _dedupe([own] + cands + alts)[:_MAX_NAMES]
        info["kept_exact"] = True
        info["published_alternatives"] = alts
        logger.info(f"[market-check] own market {own!r} is not a name rival firms publish; kept as the exact market of the client's offer. Closest published names: {alts}")
        return orient
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[market-check] verification failed, keeping the orient as is: {e}")
        return orient


# ---- meaning-based name suggestions: every real market name embedded once (name vs name, no query prefix) ----
_VECS_NAME = "_market_vecs.npz"
_VECS: dict | None = None
_build_lock = threading.Lock()


def _sig() -> list:
    return [(f.name, f.stat().st_mtime) for f in _sitemap_files()]


def _try_load() -> bool:
    """Load the saved name vectors into memory when their source signature matches the current sitemap files."""
    global _VECS
    try:
        import numpy as np
        path = config.SITEMAP_DIR / _VECS_NAME
        if not path.exists():
            return False
        with np.load(path, allow_pickle=False) as z:
            if json.loads(str(z["sig"])) != json.loads(json.dumps(_sig())):
                return False
            _VECS = {"vecs": z["vecs"], "labels": [str(x) for x in z["labels"]], "firms": z["firms"].astype(int)}
        return True
    except Exception:  # noqa: BLE001 - missing, stale or unreadable: not ready
        return False


def vectors_ready() -> bool:
    return _VECS is not None or _try_load()


def build_vectors(logger: logging.Logger, batch: int = 512) -> bool:
    """Embed the label of every index entry with >= 2 firms and save them. Skips when a current file exists. One build at a time."""
    global _VECS
    if not _build_lock.acquire(blocking=False):
        logger.info("[market-check] name vectors are already being built")
        return False
    try:
        if _try_load():
            logger.info("[market-check] name vectors loaded from file")
            return True
        import numpy as np
        import reports
        t0 = time.time()
        sig = _sig()
        logger.info("[market-check] building name vectors ...")
        rows = [(v["label"], len(v["hosts"])) for v in _get_index(logger).values() if len(v["hosts"]) >= _MIN_FIRMS and v["label"].strip()]
        labels = [r[0] for r in rows]
        parts = []
        for i in range(0, len(labels), batch):
            parts.append(reports.embed(labels[i:i + batch]).astype(np.float16))
        vecs = np.concatenate(parts) if parts else np.zeros((0, 1), dtype=np.float16)
        firms = np.asarray([r[1] for r in rows], dtype=np.int32)
        path = config.SITEMAP_DIR / _VECS_NAME
        tmp = path.with_name(path.name + ".tmp.npz")
        np.savez(tmp, vecs=vecs, labels=np.asarray(labels), firms=firms, sig=np.asarray(json.dumps(sig)))
        tmp.replace(path)
        _VECS = {"vecs": vecs, "labels": labels, "firms": firms}
        logger.info(f"[market-check] name vectors built in {time.time() - t0:.0f}s: {len(labels)} names")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[market-check] could not build the name vectors: {e}")
        return False
    finally:
        _build_lock.release()


def start_vectors_build(logger: logging.Logger) -> threading.Thread:
    t = threading.Thread(target=build_vectors, args=(logger,), name="market-vecs", daemon=True)
    t.start()
    return t


def meaning_names(query: str, min_firms: int = _MIN_FIRMS, limit: int = 8, min_score: float = 0.65,
                  prefix: bool = False) -> list[dict] | None:
    """Real market names closest in meaning to the query, [{"name","firms","score"}] best first; None when the vectors are not ready."""
    if not vectors_ready():
        return None
    import numpy as np
    import reports
    q = (_QUERY_PREFIX if prefix else "") + str(query or "").strip()
    qv = np.asarray(reports.embed([q])[0], dtype=np.float32)
    data = _VECS
    scores = data["vecs"].astype(np.float32) @ qv
    out, seen = [], set()
    for i in np.argsort(-scores):
        sc = float(scores[i])
        if sc < min_score:
            break
        if int(data["firms"][i]) < min_firms:
            continue
        name = f"{_title_case(data['labels'][i])} Market"
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({"name": name, "firms": int(data["firms"][i]), "score": round(sc, 3)})
        if len(out) >= limit:
            break
    return out
