"""Add newly published CMI reports to catalog.sqlite in the background at app startup.

INSERTs new rows only; the one UPDATE fills embeddings that are still NULL. New rows match
scripts/catalog_sync/sync_new_reports.py, embeddings match embed_missing_reports.py.
Set CATALOG_SYNC=0 to turn it off.
"""

import logging
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing

import httpx
import numpy as np

import reports

API_URL = "https://api.coherentmarketinsights.com/api/reports"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
PAGE_SIZE = 100
TRIES = 3
PAGE_PAUSE = 0.5
BATCH_SIZE = 32
EMBED_BYTES = 1024 * 4  # float32

_started = False
_start_lock = threading.Lock()


def start_background_sync(logger) -> None:
    global _started
    if os.getenv("CATALOG_SYNC", "1") == "0":
        return
    with _start_lock:
        if _started:
            return
        _started = True
        threading.Thread(target=sync, args=(logger,), name="catalog-sync", daemon=True).start()


def _fetch_page(page: int) -> dict:
    for attempt in range(1, TRIES + 1):
        try:
            resp = httpx.get(API_URL, params={"page": page, "pageSize": PAGE_SIZE}, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            if attempt == TRIES:
                raise
            time.sleep(2 * attempt)


def _fetch_new(known: set) -> list[tuple]:
    """Rows for reports not in the DB. A page that fails for good raises, so nothing is inserted:
    saving only the newest pages would make the next run stop before the ones it missed."""
    rows, seen, page = [], set(), 1
    while True:
        payload = _fetch_page(page)
        items = payload.get("data") or []
        ids = [int(r["newsId"]) for r in items]
        for nid, r in zip(ids, items):
            if nid in known or nid in seen:
                continue
            seen.add(nid)
            keyword = (r.get("keyword") or "").strip()
            slug = (r.get("customName") or "").strip()
            if keyword and slug:
                rows.append((nid, keyword, slug, 2, 0, r.get("newsSubject") or None, None, None))
        if not (payload.get("meta") or {}).get("hasMore") or all(i in known for i in ids):
            return rows
        page += 1
        time.sleep(PAGE_PAUSE)


def _clear_caches() -> None:
    reports.catalog.cache_clear()
    reports._catalog_tokens.cache_clear()
    search = sys.modules.get("search")  # its word frequencies are built from the catalog too
    if search is not None:
        search._catalog_token_freq.cache_clear()


def _embed_missing(logger) -> None:
    with closing(sqlite3.connect(reports.CATALOG_DB, timeout=30)) as db:
        rows = db.execute("SELECT news_id, keyword FROM reports WHERE embedding IS NULL ORDER BY news_id").fetchall()
        if not rows:
            return
        t0 = time.time()
        model = reports._get_embedder()
        for i in range(0, len(rows), BATCH_SIZE):
            batch = rows[i:i + BATCH_SIZE]
            vecs = model.encode([kw for _, kw in batch], show_progress_bar=False)
            blobs = [np.asarray(v, dtype="<f4").tobytes() for v in vecs]
            if any(len(b) != EMBED_BYTES for b in blobs):
                raise ValueError(f"embedding is not {EMBED_BYTES} bytes")
            with db:
                db.executemany(
                    "UPDATE reports SET embedding = ? WHERE news_id = ? AND embedding IS NULL",
                    [(blob, nid) for blob, (nid, _) in zip(blobs, batch)],
                )
        logger.info(f"[catalog-sync] embedded {len(rows)} report(s) in {time.time() - t0:.1f}s")


def sync(logger) -> int:
    """Returns the number of rows added. Never raises."""
    added = 0
    try:
        t0 = time.time()
        with closing(sqlite3.connect(f"file:{reports.CATALOG_DB}?mode=ro", uri=True)) as db:
            known = {row[0] for row in db.execute("SELECT news_id FROM reports")}
        new_rows = _fetch_new(known)
        if new_rows:
            with closing(sqlite3.connect(reports.CATALOG_DB, timeout=30)) as db:
                with db:
                    db.executemany(
                        "INSERT INTO reports (news_id, keyword, name, fmt, has_summary, subject, segmentation, embedding) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        new_rows,
                    )
            added = len(new_rows)
            _clear_caches()
        fetched = time.time() - t0
        try:
            _embed_missing(logger)
        except Exception:
            logger.warning("[catalog-sync] embedding failed; will retry on the next start", exc_info=True)
        total = len(known) + added
        if added:
            newest = ", ".join(r[1] for r in sorted(new_rows, reverse=True)[:5])
            logger.info(f"[catalog-sync] added {added} new CMI report(s) (newest: {newest}); catalog now {total} reports "
                        f"(fetch {fetched:.1f}s, total {time.time() - t0:.1f}s)")
        else:
            logger.info(f"[catalog-sync] catalog is up to date ({total} reports)")
    except Exception:
        logger.warning("[catalog-sync] sync failed", exc_info=True)
    return added
