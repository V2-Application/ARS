#!/usr/bin/env python
"""
History archive — one-time switch per history table, and the by-hand steps
around it. X (runs kept in the history table) and Y (days the archive keeps a
run) are set per table on Settings › History & Archive (ARS_HIST_POLICY).

Run from backend/ (its .env picks the database). Smallest table first, one
table per night, in a quiet window (after the night's approve, before the
first DO update, no listing run / Get Data load / report running):

  1. python scripts/042_history_archive.py status
  2. python scripts/042_history_archive.py prepare ARS_ALLOC_RDC_SPLIT_HISTORY            # prints the SQL + kept runs
     python scripts/042_history_archive.py prepare ARS_ALLOC_RDC_SPLIT_HISTORY --yes      # runs it
        builds <table>_NEW: empty copy + constraints, clustered (SESSION_ID[, MAJ_CAT])
        page-compressed, one minimally-logged copy of the newest X runs (the
        group's list — the approve tables agree on it), APPROVED_AT index.
        Every run of the table goes into the register (ARS_HIST_SESSION).
        The live table is not changed. Reads the whole table once (GROUP BY).
  3. python scripts/042_history_archive.py switch ARS_ALLOC_RDC_SPLIT_HISTORY --yes
        refused if an approve / revert happened since prepare (prepare again
        with --restart). Renames <table> → <table>_OLD and <table>_NEW → <table>
        in one short transaction, creates <table>_ARCHIVE (columnstore) and
        the <table>_ALL view; sets SWITCHED_AT and OLD_DROP_AFTER. Seconds.
  4. Check: status; open Listing parked runs / history; approve one run.
  5. Turn the table on (Settings › History & Archive) and Business Rule
     HIST_ARCHIVE_ON: the prod server then applies X / Y every night (or
     `move --yes` / Run now on the page).
  6. From OLD_DROP_AFTER: python scripts/042_history_archive.py drop-old <table> --yes
        drops <table>_OLD (its runs are past Y days, or all copied).

Date-keyed archives (MODE PURGE_ONLY, e.g. ET_STORE_STOCK_ARCHIVE_DATA) are
not switched. `compress <table> --yes` turns such a heap into a clustered
columnstore once (locks the table while it builds).

Undo (any time while <table>_OLD exists): python scripts/042_history_archive.py undo <table> --yes
  puts runs approved after the switch back into <table>_OLD, drops ones
  reverted after it, renames <table> → <table>_UNDONE_<date>, <table>_ARCHIVE →
  <table>_ARCHIVE_UNDONE_<date> and <table>_OLD → <table>; turns the table off.
  Nothing is deleted.

Sizes on 12 Nov 2026: ARS_ALLOC_RDC_SPLIT_HISTORY 1 GB, ARS_MSA_TOTAL_HISTORY
3.5 GB, ARS_ALLOC_HISTORY 39 GB, ARS_LISTING_WORKING_HISTORY 322 GB (20 runs),
ARS_LISTING_HISTORY empty; ET_STORE_STOCK_ARCHIVE_DATA 75.6 GB.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database.session import get_data_engine           # noqa: E402
from app.services import history_archive as ha             # noqa: E402
from app.services import history_policy as hp              # noqa: E402

TABLE_COMMANDS = ("prepare", "switch", "undo", "drop-old", "compress")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["status", "move", *TABLE_COMMANDS])
    ap.add_argument("table", nargs="?", help="managed table, e.g. ARS_ALLOC_HISTORY")
    ap.add_argument("--yes", action="store_true", help="run it (without: show what would run)")
    ap.add_argument("--restart", action="store_true", help="prepare: drop an earlier <table>_NEW first")
    ap.add_argument("--keep", type=int, default=None, help="prepare: runs to keep hot (default: the table's X)")
    ap.add_argument("--force", action="store_true", help="drop-old: drop before OLD_DROP_AFTER")
    a = ap.parse_args()
    eng = get_data_engine()
    user = f"script:{os.getenv('USERNAME') or os.getenv('USER') or 'unknown'}"

    if a.command == "status":
        with eng.connect() as conn:
            for row in ha.status(conn):
                print(json.dumps({k: row.get(k) for k in (
                    "TABLE_NAME", "MODE", "TABLE_GROUP", "HOT_KEEP_SESSIONS", "ARCHIVE_KEEP_DAYS", "IS_ON",
                    "exists", "switched", "SWITCHED_AT", "OLD_DROP_AFTER", "sizes", "register", "hot_from")},
                    default=str))
            print(json.dumps({"revert_window": ha.revert_window(conn)}))
        return 0

    if a.command == "move":
        res = ha.move_to_archive(eng, deadline=time.time() + ha.budget_seconds(), dry_run=not a.yes,
                                 tables=[a.table] if a.table else None, run_type="RUN_NOW", user=user)
        print(json.dumps(res, default=str, indent=1))
        return 0 if not res.get("error") else 1

    with eng.connect() as conn:
        managed = [p["TABLE_NAME"] for p in hp.policies(conn)]
    if not a.table or a.table not in managed:
        print(f"table must be one of: {', '.join(managed)}")
        return 2

    if a.command == "prepare":
        if not a.yes:
            with eng.connect() as conn:
                plan = ha.prepare_plan(conn, a.table, a.keep)
            plan.pop("sessions", None)
            print(json.dumps(plan, default=str, indent=1))
            return 0 if plan["ok"] else 1
        res = ha.prepare(eng, a.table, a.keep, restart=a.restart)
    elif a.command == "switch":
        if not a.yes:
            print(f"would rename {a.table} → {a.table}_OLD and {a.table}_NEW → {a.table}, "
                  f"create {a.table}_ARCHIVE and the {a.table}_ALL view. Add --yes.")
            return 0
        res = ha.switch(eng, a.table, user)
    elif a.command == "undo":
        if not a.yes:
            print(f"would put {a.table}'s post-switch runs back into {a.table}_OLD and rename it back. Add --yes.")
            return 0
        res = ha.undo(eng, a.table, user)
    elif a.command == "drop-old":
        if not a.yes:
            with eng.connect() as conn:
                p = hp.policy(conn, a.table)
                size = hp.table_size(conn, f"{a.table}_OLD")
            print(f"would DROP {a.table}_OLD ({size}); may be dropped from {p.get('OLD_DROP_AFTER')}. Add --yes.")
            return 0
        res = ha.drop_old(eng, a.table, force=a.force, user=user)
    else:  # compress
        if not a.yes:
            with eng.connect() as conn:
                plan = ha.compress_plan(conn, a.table)
            print(json.dumps(plan, default=str, indent=1))
            return 0 if plan["ok"] else 1
        res = ha.compress(eng, a.table)
    print(json.dumps(res, default=str, indent=1))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
