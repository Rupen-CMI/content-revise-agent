"""Offline test of catalog_sync on a temporary copy of catalog.sqlite.

    backend\\venv\\Scripts\\python.exe backend/devtools/test_catalog_sync.py
"""

import logging
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import catalog_sync  # noqa: E402
import reports  # noqa: E402


class Resp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class Embedder:
    def encode(self, texts, **kwargs):
        return np.zeros((len(texts), 1024), dtype=np.float32)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    real = reports.CATALOG_DB
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "catalog.sqlite"
        shutil.copy(real, copy)
        reports.CATALOG_DB = copy
        assert reports.CATALOG_DB != real

        with closing(sqlite3.connect(copy)) as db:
            total = db.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
            top = db.execute("SELECT news_id, keyword, name, subject FROM reports ORDER BY news_id DESC LIMIT 5").fetchall()
            gone, kept = top[:3], top[3:]
            with db:
                db.executemany("DELETE FROM reports WHERE news_id = ?", [(r[0],) for r in gone])

        item = lambda r: {"newsId": r[0], "keyword": r[1], "customName": r[2], "newsSubject": r[3]}
        pages = {
            1: {"data": [item(r) for r in gone + kept], "meta": {"hasMore": True}},
            2: {"data": [item(r) for r in kept], "meta": {"hasMore": True}},
        }
        asked = []

        def fake_get(url, params=None, **kwargs):
            asked.append(params["page"])
            return Resp(pages[params["page"]])

        catalog_sync.httpx.get = fake_get
        reports._get_embedder = lambda: Embedder()

        reports.catalog.cache_clear()
        assert len(reports.catalog()) == total - 3
        log = logging.getLogger("test")
        assert catalog_sync.sync(log) == 3
        assert asked == [1, 2], asked
        assert len(reports.catalog()) == total

        with closing(sqlite3.connect(copy)) as db:
            assert db.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == total
            for nid, *_ in gone:
                fmt, size = db.execute("SELECT fmt, LENGTH(embedding) FROM reports WHERE news_id = ?", (nid,)).fetchone()
                assert (fmt, size) == (2, 4096), (nid, fmt, size)

        assert catalog_sync.sync(log) == 0
        reports.CATALOG_DB = real
    print("OK")


if __name__ == "__main__":
    main()
