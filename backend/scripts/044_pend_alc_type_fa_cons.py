#!/usr/bin/env python
"""
Migration 044 — ARS_PEND_ALC takes FA & CONS lines (central pending, 2026-11-30).

Migration 018 put a CHECK on ARS_PEND_ALC.ALLOC_TYPE: NULL / FRESH / GRT. FA & CONS lines carry ALLOC_TYPE
'FA' / 'CONS', so the first FA & CONS approve on the live database failed with
"The INSERT statement conflicted with the CHECK constraint CK_ARS_PEND_ALC_alloc_type" (nothing was written).

This widens that one rule to NULL / FRESH / GRT / FA / CONS. Nothing else changes: no row is touched, the
APP / GM values stay allowed exactly as before, no other table or rule is changed.

  python scripts/044_pend_alc_type_fa_cons.py status          # the rule now + rows per type (read only)
  python scripts/044_pend_alc_type_fa_cons.py apply --yes     # widen it
  python scripts/044_pend_alc_type_fa_cons.py undo --yes      # back to FRESH / GRT (refused while FA / CONS rows exist)

apply, in ONE transaction: DROP the rule, ADD it again WITH NOCHECK — every existing row already passed the
narrower rule, so re-checking 31 M rows (a long schema lock on the busiest table) is not needed. LOCK_TIMEOUT 5 s:
if a long query holds the table it stops with an error instead of making everyone wait behind it — run it again.
Run from backend/ (its .env picks the database).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.database.session import get_data_engine  # noqa: E402
from app.services.pend_types import (  # noqa: E402
    TYPE_RULE, TYPE_RULE_NEW, TYPE_RULE_OLD, rule_allows_fa_cons, type_rule)

TABLE = "ARS_PEND_ALC"


def status(c) -> None:
    d = type_rule(c)
    trusted = c.execute(text("SELECT is_not_trusted FROM sys.check_constraints WHERE name = :n"), {"n": TYPE_RULE}).scalar()
    print(f"{TYPE_RULE}: {d or '(none)'}" + ("" if d is None else f"  trusted={'no' if trusted else 'yes'}"))
    print("takes FA / CONS:", "yes" if rule_allows_fa_cons(d) else "NO — run apply")
    for t, n in c.execute(text(f"SELECT ISNULL(ALLOC_TYPE, '<blank>'), COUNT_BIG(*) FROM {TABLE} WITH (NOLOCK) "
                               f"GROUP BY ISNULL(ALLOC_TYPE, '<blank>') ORDER BY 1")).fetchall():
        print(f"  {t:<8} {n:>14,} rows")


def swap(c, rule: str) -> None:
    c.execute(text("SET LOCK_TIMEOUT 5000"))
    c.execute(text(f"ALTER TABLE {TABLE} DROP CONSTRAINT {TYPE_RULE}"))
    c.execute(text(f"ALTER TABLE {TABLE} WITH NOCHECK ADD CONSTRAINT {TYPE_RULE} CHECK ({rule})"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("status", "apply", "undo"))
    ap.add_argument("--yes", action="store_true", help="really do it (else: show the state only)")
    a = ap.parse_args()
    eng = get_data_engine()
    with eng.connect() as c:
        status(c)
    if a.action == "status" or not a.yes:
        return 0
    with eng.begin() as c:
        d = type_rule(c)
        if d is None:
            print(f"No {TYPE_RULE} on this database — nothing to do.")
            return 0
        if a.action == "apply":
            if rule_allows_fa_cons(d):
                print("Already takes FA / CONS — nothing to do.")
                return 0
            swap(c, TYPE_RULE_NEW)
        else:
            n = c.execute(text(f"SELECT COUNT_BIG(*) FROM {TABLE} WITH (NOLOCK) "
                               f"WHERE UPPER(ISNULL(ALLOC_TYPE, '')) IN ('FA', 'CONS')")).scalar()
            if n:
                print(f"Refused: {n:,} FA / CONS rows exist — the old rule would not hold for them.")
                return 1
            swap(c, TYPE_RULE_OLD)
    print("done —", a.action)
    with eng.connect() as c:
        status(c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
