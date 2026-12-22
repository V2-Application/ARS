#!/usr/bin/env python
"""
Migration 047 — index IX_ET_C_ARTICLE_DATA_ARTICLE_CD on ET_C_ARTICLE_DATA (ARTICLE_CD) (2026-12-11 speed fix).

vw_master_product joins ET_C_ARTICLE_DATA (580k rows, a heap) by ARTICLE_CD. Without this index every article
lookup scanned the whole table: a 10,000-line manual upload read 2.57 billion rows in 45 min on prod. The index was
made by hand on the prod database on 2026-12-11 18:30; this script makes the same one on any other database
(DEV first). From now on Get Data adds it on every load of ET_C_ARTICLE_DATA (get_data_sync_service.EXTRA_INDEXES),
so a full reload no longer loses it.

  python scripts/047_ix_et_c_article_data.py status          # is it there? (read only)
  python scripts/047_ix_et_c_article_data.py apply --yes     # make it when missing (no row changes)

Nothing else changes. CREATE INDEX reads the table once (seconds on 580k rows) and takes a short schema lock on it:
run it when no Get Data load of ET_C_ARTICLE_DATA is running. Run from backend/ (its .env picks the database).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.database.session import get_data_engine  # noqa: E402
from app.services.get_data_sync_service import EXTRA_INDEXES, _extra_indexes  # noqa: E402

TABLE = "ET_C_ARTICLE_DATA"


def status() -> bool:
    with get_data_engine().connect() as c:
        db = c.execute(text("SELECT @@SERVERNAME + ' / ' + DB_NAME()")).scalar()
        print(f"database: {db}")
        if c.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": f"dbo.{TABLE}"}).scalar() is None:
            print(f"{TABLE}: table not found")
            return False
        ok = True
        for name, cols in EXTRA_INDEXES[TABLE]:
            have = c.execute(text("SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(:t) AND name = :n"),
                             {"t": f"dbo.{TABLE}", "n": name}).scalar()
            print(f"{name} ({', '.join(cols)}): {'there' if have else 'MISSING — run apply'}")
            ok = ok and bool(have)
        return ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["status", "apply"])
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    if a.action == "status":
        status()
        return
    if not a.yes:
        sys.exit("apply needs --yes")
    for note in _extra_indexes(TABLE, TABLE) or ["nothing to do"]:
        print(note)
    status()


if __name__ == "__main__":
    main()
