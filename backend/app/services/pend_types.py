"""Line types on the central pending ledger ARS_PEND_ALC (user 2026-11-30: "pending allocation can manage this also
in central just like apps and gm" — step 1 of moving FA & CONS pending into the central Pending Allocation).

ALLOC_TYPE on a pending line names the pool it was allocated from:

* ``''`` / NULL / ``FRESH`` / ``GRT`` — clothing (APP / GM), the listing's pools. Every line written so far.
* ``FA`` / ``CONS`` — an FA & CONS line (its own warehouse pool, its own BDC type). Written from step 2 on.

A new SEG column was not used: product SEG already means something else (FA / CO articles are SEG 'NT'),
ARS_PEND_ALC holds ~31 M rows that would need filling, and ALLOC_TYPE is already in the open-row
indexes, the BDC type, ARS_BDC_HISTORY and the type-wise pending reports.

Clothing calculations — MSA, the allocation pools, the grid, the manual-entry stock check, the gap
report, the dashboard, MSA vs Alloc, UPC excess, 1SZ / BIN2BIN obligations — read only clothing lines
through :func:`clothing_sql`. The pending tools (DO upload, adhoc close, reconciliation, trend,
operations, BDC by type) see every type: an FA / CONS line is its own type there.
"""
from __future__ import annotations

FA_CONS_TYPES = ("FA", "CONS")
CLOTHING_TYPES = ("FRESH", "GRT")
ALL_TYPES = CLOTHING_TYPES + FA_CONS_TYPES      # every type a line, a BDC, a DO or a manual row may carry
TYPES_TEXT = "FRESH, GRT, FA, CONS or blank"
FA_CONS_SESSION_PREFIX = "FACONS-"                  # every FA & CONS line's SESSION_ID starts with it (the FA & CONS page lists by it)
STREAM_DIV = {"FA": "FA", "CONS": "CO"}         # product master DIV of each FA & CONS type


def fa_cons_session(session_id: str) -> str:
    """The SESSION_ID an FA / CONS row of a Manual Entry upload gets: FACONS-<the upload's session> (once)."""
    s = str(session_id or "")
    return s if s.startswith(FA_CONS_SESSION_PREFIX) else FA_CONS_SESSION_PREFIX + s


# The CHECK on ARS_PEND_ALC.ALLOC_TYPE (migration 018: NULL / FRESH / GRT). FA & CONS lines need it widened by
# migration 044 (scripts/044_pend_alc_type_fa_cons.py) — found live 30-Nov-2026 when the first FA & CONS approve hit
# "CHECK constraint CK_ARS_PEND_ALC_alloc_type". The old values stay allowed, so APP / GM writes are unchanged.
TYPE_RULE = "CK_ARS_PEND_ALC_alloc_type"
TYPE_RULE_OLD = "ALLOC_TYPE IS NULL OR ALLOC_TYPE IN ('FRESH','GRT')"
TYPE_RULE_NEW = "ALLOC_TYPE IS NULL OR ALLOC_TYPE IN ('FRESH','GRT','FA','CONS')"
_RULE_OK = {"ok": False}


def type_rule(conn):
    """The rule's definition on this database (None = no such rule: every type may be written)."""
    from sqlalchemy import text
    return conn.execute(text("SELECT definition FROM sys.check_constraints WHERE name = :n"), {"n": TYPE_RULE}).scalar()


def rule_allows_fa_cons(definition) -> bool:
    d = str(definition or "")
    return not d or ("'FA'" in d and "'CONS'" in d)


def require_fa_cons_allowed(conn) -> None:
    """Before an FA / CONS line is written to ARS_PEND_ALC: a plain error when this database still has the old
    type rule (migration 044 not run), instead of the SQL CHECK error half way through. Read once per process."""
    if _RULE_OK["ok"]:
        return
    if not rule_allows_fa_cons(type_rule(conn)):
        raise ValueError("This database does not take FA / CONS lines in Pending Allocation yet: its ALLOC_TYPE rule "
                         f"({TYPE_RULE}) allows only FRESH / GRT. Run migration 044 "
                         "(python scripts/044_pend_alc_type_fa_cons.py apply --yes) once, then try again. Nothing was written.")
    _RULE_OK["ok"] = True


def clothing_sql(col: str = "ALLOC_TYPE") -> str:
    """WHERE predicate: the line is clothing (not an FA & CONS line). NULL / blank = clothing."""
    return f"UPPER(ISNULL({col}, '')) NOT IN ('FA', 'CONS')"


def is_fa_cons(alloc_type) -> bool:
    return str(alloc_type or "").strip().upper() in FA_CONS_TYPES
