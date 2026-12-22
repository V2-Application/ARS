"""
parked_history.py

Park-then-promote history for /listing/generate runs.

After every successful listing run, the contents of the live working tables
are snapshotted into matching `*_PARKED` tables tagged with the run's
SESSION_ID. The user reviews those rows in the UI; on Approve they are
promoted to matching `*_HISTORY` tables (the permanent record); on Reject
they stay in `*_PARKED` with PARK_STATUS='REJECTED' for audit.

Six source tables are parked in lock-step:

    ARS_ALLOC_WORKING    →  ARS_ALLOC_PARKED            →  ARS_ALLOC_HISTORY
    ARS_LISTING_WORKING  →  ARS_LISTING_WORKING_PARKED  →  ARS_LISTING_WORKING_HISTORY
    ARS_LISTING          →  ARS_LISTING_PARKED          →  ARS_LISTING_HISTORY
                            (only when LST_AUDIT_ALL_TO_WORKING is OFF)
    ARS_MSA_TOTAL        →  ARS_MSA_TOTAL_PARKED        →  ARS_MSA_TOTAL_HISTORY
    ARS_MSA_GEN_ART      →  ARS_MSA_GEN_ART_PARKED      →  ARS_MSA_GEN_ART_HISTORY
    ARS_MSA_VAR_ART      →  ARS_MSA_VAR_ART_PARKED      →  ARS_MSA_VAR_ART_HISTORY

Both tables drift their schema between runs (dynamic H_*, GH_*, ALLOC_FLAG,
PRI_CT%, SEC_CT%, … columns are added by the orchestrator). The parked /
history tables are auto-reconciled at every snapshot / approve via
INFORMATION_SCHEMA introspection — `ALTER TABLE … ADD <new col> NULL` is
issued for any column that's on the source but not yet on the target.

Approve and Reject are atomic across the two source-table-pairs: a single
SQLAlchemy connection is opened and the data movement for both targets is
committed once. Idempotency: a second Approve on the same SESSION_ID
returns {already_approved: True} without inserting duplicates (early
SELECT COUNT against each history table + a NOT EXISTS guard inside the
INSERT).
"""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine
from app.services.pend_alc_service import (
    write_pend_alc,
    apply_pend_alc_delta_by_session,
    bootstrap_msa_hold_sync,
    log_operation,
    OPERATIONS_TABLE,
    _table_exists,
)


# ---------------------------------------------------------------------------
# Snapshot configuration — list of (source, parked, history) triples
# ---------------------------------------------------------------------------
# Each triple defines a source table whose contents get parked + promoted on
# Approve. Adding a third triple here is enough to make the whole pipeline
# (snapshot, approve, reject, purge, list, detail) cover it too.
_SNAPSHOT_TARGETS: List[Dict[str, str]] = [
    {
        "label":   "alloc",
        "source":  "ARS_ALLOC_WORKING",
        "parked":  "ARS_ALLOC_PARKED",
        "history": "ARS_ALLOC_HISTORY",
    },
    {
        "label":   "listing_working",
        "source":  "ARS_LISTING_WORKING",
        "parked":  "ARS_LISTING_WORKING_PARKED",
        "history": "ARS_LISTING_WORKING_HISTORY",
    },
    # ARS_LISTING is parked ONLY when audit mode is OFF (2026-10-09). With
    # LST_AUDIT_ALL_TO_WORKING ON, Part 7 copies every ARS_LISTING row and
    # column into ARS_LISTING_WORKING, so this snapshot duplicated
    # ARS_LISTING_WORKING_HISTORY row for row (40/40 sessions, 258 GB on
    # HOPC866) and nothing reads ARS_LISTING after Part 7. With audit OFF,
    # WORKING keeps only ELIG_FLAG=1 rows and this snapshot is the only record
    # of the ineligible rows, so it is still taken. Approve / reject / revert /
    # purge keep looping over it — a no-op when nothing was parked.
    {
        "label":   "listing",
        "source":  "ARS_LISTING",
        "parked":  "ARS_LISTING_PARKED",
        "history": "ARS_LISTING_HISTORY",
        "park_only_when_audit_off": "1",
    },
    {
        "label":   "msa_total",
        "source":  "ARS_MSA_TOTAL",
        "parked":  "ARS_MSA_TOTAL_PARKED",
        "history": "ARS_MSA_TOTAL_HISTORY",
    },
    # Central RDC Pool picklist (2026-10-03). Promoted to a full target so it
    # reverts like everything else: a revert now demotes HISTORY→PARKED and the
    # run can be re-approved with its per-warehouse breakdown intact. Before
    # this it was a durable session-keyed table that reject/revert DELETED, so
    # re-approval lost the breakdown of every 'MULTI' line and wrote the wrong
    # per-source pending. Empty on Own/Cross runs — nothing to park.
    {
        "label":   "rdc_split",
        "source":  "ARS_ALLOC_RDC_SPLIT",
        "parked":  "ARS_ALLOC_RDC_SPLIT_PARKED",
        "history": "ARS_ALLOC_RDC_SPLIT_HISTORY",
    },
]

SESSIONS_TABLE = "ARS_LISTING_SESSIONS"

# Parking-flow control columns added on top of the source-table columns.
# Order matters for the explicit INSERT column list.
_PARKED_CONTROL_COLS:  List[str] = ["SESSION_ID", "PARKED_AT", "PARK_STATUS"]
_HISTORY_CONTROL_COLS: List[str] = [
    "SESSION_ID", "PARKED_AT", "PARK_STATUS", "APPROVED_AT", "APPROVED_BY",
]

# Tables touched by /listing/generate (for the post-run sweep).
_AFFECTED_TABLES: List[str] = [
    "ARS_LISTING",
    "ARS_LISTING_WORKING",
    "ARS_LISTED_OPT",
    "ARS_ALLOC_WORKING",
    "ARS_ALLOC_RDC_SPLIT",
    "ARS_MSA_TOTAL",
    "ARS_MSA_GEN_ART",
    "ARS_MSA_VAR_ART",
]

# Default TTL (days) — overridden by app_settings.json "allocation.history_retention_days".
TTL_PARKED_DAYS            = 14   # stale PARKED rows (never approved/rejected)
TTL_REJECTED_DAYS          = 30   # REJECTED parked rows
TTL_HISTORY_DAYS_DEFAULT   = 30   # approved history rows (0 = keep forever)


def _get_history_retention_days() -> int:
    """Return the approved-history retention window from app_settings.json.
    Falls back to TTL_HISTORY_DAYS_DEFAULT if the file is missing or the key
    is absent. 0 means keep forever."""
    try:
        from app.core.config import APP_SETTINGS_FILE
        if os.path.exists(APP_SETTINGS_FILE):
            with open(APP_SETTINGS_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            val = (cfg.get("allocation") or {}).get("history_retention_days")
            if val is not None:
                return max(0, int(val))
    except Exception:
        pass
    return TTL_HISTORY_DAYS_DEFAULT


def _slot_tables(action: str, session_id: Optional[str] = None, user: Optional[str] = None, **kw) -> None:
    """Slot counter tables (option slot plan Phase 3) follow the run's park /
    approve / reject / revert / purge on their own — they are not snapshot
    targets, so an Off run (no slot tables) changes nothing here. A no-op when
    the tables were never made; never fails the caller."""
    try:
        from app.services import slot_counter_run
        slot_counter_run.history_action(action, session_id, user, **kw)
    except Exception as e:
        logger.warning(f"[parked_history] slot tables {action} {session_id or ''} skipped: {e}")


def _get_target(label: str) -> Optional[Dict[str, str]]:
    for t in _SNAPSHOT_TARGETS:
        if t["label"] == label:
            return t
    return None


# ---------------------------------------------------------------------------
# DDL helpers (idempotent) — operate on a single (source, parked, history)
# triple so we can loop over _SNAPSHOT_TARGETS for everything below.
# ---------------------------------------------------------------------------
def _ensure_parked_table(conn, tgt: Dict[str, str]) -> None:
    """Create <tgt.parked> with the three control columns if it does not
    exist yet. Source-table columns are added by `_reconcile_parked_columns`
    just before each snapshot."""
    parked = tgt["parked"]
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{parked}','U') IS NULL
        CREATE TABLE dbo.{parked} (
            SESSION_ID   NVARCHAR(50)  NOT NULL,
            PARKED_AT    DATETIME      NOT NULL DEFAULT GETDATE(),
            PARK_STATUS  NVARCHAR(20)  NOT NULL DEFAULT 'PARKED'
        )
    """))
    conn.execute(text(f"""
        IF NOT EXISTS (SELECT 1 FROM sys.indexes
                       WHERE name='IX_{parked}_session_status'
                         AND object_id=OBJECT_ID('dbo.{parked}'))
        CREATE INDEX IX_{parked}_session_status
            ON dbo.{parked} (SESSION_ID, PARK_STATUS)
    """))
    conn.commit()


def _ensure_history_table(conn, tgt: Dict[str, str]) -> None:
    """Create <tgt.history> with the five control columns + indexes.

    NOTE: SESSION_ID is **not** unique here. Each history table is row-grain
    (one row per allocation / one row per working row), so an approved
    session contributes thousands of rows that all share the same
    SESSION_ID. A UNIQUE constraint on SESSION_ID alone would reject every
    row past the first, breaking the very first approval. Duplicate-approval
    protection lives in `approve_parked` (early SELECT COUNT + NOT EXISTS
    guard inside the INSERT).
    """
    history = tgt["history"]
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{history}','U') IS NULL
        CREATE TABLE dbo.{history} (
            SESSION_ID   NVARCHAR(50)  NOT NULL,
            PARKED_AT    DATETIME      NOT NULL,
            PARK_STATUS  NVARCHAR(20)  NOT NULL,
            APPROVED_AT  DATETIME      NOT NULL,
            APPROVED_BY  NVARCHAR(200) NOT NULL
        )
    """))
    # Migration: drop the broken unique index from older deployments before
    # creating its non-unique replacement. Idempotent — no-op when absent.
    conn.execute(text(f"""
        IF EXISTS (SELECT 1 FROM sys.indexes
                   WHERE name='UX_{history}_session'
                     AND object_id=OBJECT_ID('dbo.{history}'))
        DROP INDEX UX_{history}_session ON dbo.{history}
    """))
    conn.execute(text(f"""
        IF NOT EXISTS (SELECT 1 FROM sys.indexes
                       WHERE name='IX_{history}_session'
                         AND object_id=OBJECT_ID('dbo.{history}'))
        CREATE INDEX IX_{history}_session
            ON dbo.{history} (SESSION_ID)
    """))
    conn.execute(text(f"""
        IF NOT EXISTS (SELECT 1 FROM sys.indexes
                       WHERE name='IX_{history}_approved_at'
                         AND object_id=OBJECT_ID('dbo.{history}'))
        CREATE INDEX IX_{history}_approved_at
            ON dbo.{history} (APPROVED_AT DESC)
    """))
    conn.commit()


def _get_columns_with_types(conn, table_name: str) -> List[Dict[str, Any]]:
    """Return [{name, dtype_sql}, …] for every column in `table_name`.
    Empty list if the table doesn't exist."""
    rows = conn.execute(text("""
        SELECT COLUMN_NAME,
               DATA_TYPE,
               CHARACTER_MAXIMUM_LENGTH,
               NUMERIC_PRECISION,
               NUMERIC_SCALE
          FROM INFORMATION_SCHEMA.COLUMNS
         WHERE TABLE_NAME = :t
         ORDER BY ORDINAL_POSITION
    """), {"t": table_name}).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        name, dt, ml, prec, scale = r[0], (r[1] or "").upper(), r[2], r[3], r[4]
        if dt in ("NVARCHAR", "VARCHAR", "NCHAR", "CHAR"):
            length = "MAX" if (ml is None or int(ml) < 0) else str(int(ml))
            dtype_sql = f"{dt}({length})"
        elif dt in ("DECIMAL", "NUMERIC"):
            dtype_sql = f"{dt}({prec or 18},{scale or 2})"
        else:
            dtype_sql = dt
        out.append({"name": name, "dtype_sql": dtype_sql})
    return out


def _reconcile_parked_columns(conn, tgt: Dict[str, str],
                              source_cols: List[Dict[str, Any]]
                              ) -> List[str]:
    """Make sure <tgt.parked> has every column in `source_cols`. Adds
    missing ones as NULLABLE. Returns the list of source column names (in
    source order) for the explicit INSERT column list."""
    parked = tgt["parked"]
    parked_existing = {c["name"].upper(): c["name"]
                       for c in _get_columns_with_types(conn, parked)}
    control_upper = {x.upper() for x in _PARKED_CONTROL_COLS}
    for c in source_cols:
        if c["name"].upper() in control_upper:
            # Don't let a source column collide with our control columns.
            continue
        if c["name"].upper() not in parked_existing:
            try:
                conn.execute(text(
                    f"ALTER TABLE [{parked}] "
                    f"ADD [{c['name']}] {c['dtype_sql']} NULL"
                ))
                conn.commit()
                logger.debug(
                    f"[parked_history] reconcile: added "
                    f"{parked}.{c['name']} ({c['dtype_sql']})"
                )
            except Exception as e:
                # Race-safe: column added concurrently between check and ALTER.
                logger.debug(
                    f"[parked_history] reconcile add skipped for "
                    f"{c['name']} on {parked}: {e}"
                )
    return [c["name"] for c in source_cols
            if c["name"].upper() not in control_upper]


def _reconcile_history_columns(conn, tgt: Dict[str, str],
                               source_col_names: List[str],
                               direction: str = "to_history") -> List[str]:
    """Mirror columns between PARKED and HISTORY in either direction.

    direction='to_history' (default): add to HISTORY any column that's on
        PARKED but not yet on HISTORY. Used by Approve (parked → history).
    direction='to_parked': add to PARKED any column that's on HISTORY but
        not yet on PARKED. Used by Revert-Approve (history → parked).

    Returns the list of column names to copy (excluding control cols that
    the SELECT supplies explicitly).
    """
    if direction == "to_parked":
        src_tbl  = tgt["history"]
        dest_tbl = tgt["parked"]
    else:
        src_tbl  = tgt["parked"]
        dest_tbl = tgt["history"]

    src_types = {c["name"].upper(): c
                 for c in _get_columns_with_types(conn, src_tbl)}
    dest_existing = {c["name"].upper(): c["name"]
                     for c in _get_columns_with_types(conn, dest_tbl)}
    control_upper = {x.upper() for x in _HISTORY_CONTROL_COLS}
    payload_cols: List[str] = []
    for name in source_col_names:
        if name.upper() in control_upper:
            continue
        payload_cols.append(name)
        if name.upper() not in dest_existing:
            src = src_types.get(name.upper())
            if not src:
                continue
            try:
                conn.execute(text(
                    f"ALTER TABLE [{dest_tbl}] "
                    f"ADD [{name}] {src['dtype_sql']} NULL"
                ))
                conn.commit()
            except Exception as e:
                logger.debug(
                    f"[parked_history] {direction} reconcile skipped for "
                    f"{name} on {dest_tbl}: {e}"
                )
    return payload_cols


def _audit_all_to_working() -> bool:
    """LST_AUDIT_ALL_TO_WORKING, with the same legacy app_settings fallback
    listing.py Part 7 uses."""
    legacy = False
    try:
        from app.core.config import APP_SETTINGS_FILE
        if os.path.exists(APP_SETTINGS_FILE):
            with open(APP_SETTINGS_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            legacy = bool((cfg.get("application") or {}).get("shift_all_to_working", False))
    except Exception:
        pass
    from app.services.business_rules import rule_flag
    return rule_flag("LST_AUDIT_ALL_TO_WORKING", legacy)


def _listing_contained_in_working(source: str) -> bool:
    """True when parking `source` (ARS_LISTING) would only duplicate
    ARS_LISTING_WORKING: audit mode is ON *and* the working table really holds
    every listing row. The row-count check covers a rule toggled between
    Part 7 and parking — any doubt returns False, so the snapshot is taken."""
    if not _audit_all_to_working():
        return False
    try:
        with get_data_engine().connect() as conn:
            n_src = conn.execute(text(
                f"SELECT COUNT_BIG(*) FROM [{source}] WITH (NOLOCK)"
            )).scalar()
            n_wrk = conn.execute(text(
                "SELECT COUNT_BIG(*) FROM [ARS_LISTING_WORKING] WITH (NOLOCK)"
            )).scalar()
    except Exception as e:
        logger.warning(f"[parked_history] listing/working row check failed, parking anyway: {e}")
        return False
    if n_src != n_wrk:
        logger.warning(
            f"[parked_history] audit mode ON but {source}={n_src} rows vs "
            f"ARS_LISTING_WORKING={n_wrk} — parking {source} to keep the excluded rows"
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Snapshot — called from listing.py right after Part 8 finishes
# ---------------------------------------------------------------------------
def _snapshot_one_target(session_id: str, tgt: Dict[str, str]
                         ) -> Dict[str, Any]:
    """Park one source table for this session. Returns
    {parked_rows, skipped, error}. Never raises."""
    label  = tgt["label"]
    source = tgt["source"]
    parked = tgt["parked"]
    if tgt.get("park_only_when_audit_off") and _listing_contained_in_working(source):
        logger.info(
            f"[parked_history:{label}] skipped for session {session_id} — "
            f"LST_AUDIT_ALL_TO_WORKING is ON and ARS_LISTING_WORKING holds "
            f"every {source} row"
        )
        return {"parked_rows": 0, "skipped": True, "error": None,
                "reason": "audit_mode_on"}
    engine = get_data_engine()
    try:
        with engine.connect() as conn:
            _ensure_parked_table(conn, tgt)

            # Idempotency: rows already parked for this session?
            already = conn.execute(text(
                f"SELECT COUNT(*) FROM {parked} WHERE SESSION_ID = :sid"
            ), {"sid": session_id}).scalar() or 0
            if already > 0:
                logger.info(
                    f"[parked_history:{label}] session {session_id} "
                    f"already parked ({already} rows) — skip"
                )
                return {"parked_rows": int(already), "skipped": True,
                        "error": None}

            source_cols = _get_columns_with_types(conn, source)
            if not source_cols:
                msg = f"{source} does not exist — nothing to park"
                logger.warning(f"[parked_history:{label}] {msg}")
                return {"parked_rows": 0, "skipped": True, "error": msg}

            source_count = conn.execute(text(
                f"SELECT COUNT(*) FROM [{source}]"
            )).scalar() or 0
            if source_count == 0:
                logger.info(
                    f"[parked_history:{label}] {source} is empty for "
                    f"session {session_id} — nothing to park"
                )
                return {"parked_rows": 0, "skipped": False, "error": None}

            payload_cols = _reconcile_parked_columns(conn, tgt, source_cols)
            cols_sql = ", ".join(f"[{c}]" for c in payload_cols)
            sql = (
                f"INSERT INTO [{parked}] "
                f"({cols_sql}, [SESSION_ID], [PARKED_AT], [PARK_STATUS]) "
                f"SELECT {cols_sql}, :sid, GETDATE(), 'PARKED' "
                f"FROM [{source}]"
            )
            res = conn.execute(text(sql), {"sid": session_id})
            conn.commit()
            inserted = int(res.rowcount or 0)
            logger.info(
                f"[parked_history:{label}] parked {inserted} rows from "
                f"{source} for session {session_id}"
            )
            return {"parked_rows": inserted, "skipped": False, "error": None}
    except Exception as e:
        logger.exception(
            f"[parked_history:{label}] snapshot failed for {session_id}"
        )
        return {"parked_rows": 0, "skipped": False, "error": str(e)}


def snapshot_session_to_parked(session_id: str) -> Dict[str, Any]:
    """Park every configured source table for this session. Returns
    {by_table: {label: {parked_rows, skipped, error}},
     total_parked_rows, any_error, any_parked}.

    Never raises — caller treats parking as bookkeeping."""
    by_table: Dict[str, Dict[str, Any]] = {}
    total = 0
    any_error = False
    any_parked = False
    empty_targets: List[str] = []
    for tgt in _SNAPSHOT_TARGETS:
        r = _snapshot_one_target(session_id, tgt)
        by_table[tgt["label"]] = r
        rows = int(r.get("parked_rows", 0) or 0)
        total += rows
        if r.get("error"):
            any_error = True
        if (not r.get("skipped")) and rows > 0:
            any_parked = True
        # Expected-but-empty: the source table existed and we weren't
        # skipping (already-parked), yet it held 0 rows. This is how MSA_TOTAL
        # silently missed history on session 20260713_164356_383 — a
        # concurrent MSA rebuild had emptied ARS_MSA_TOTAL mid-run, so park
        # captured nothing and Approve promoted nothing. Surface it so the
        # caller can warn instead of reporting a clean success.
        if (not r.get("skipped")) and not r.get("error") and rows == 0:
            empty_targets.append(tgt["label"])
    if empty_targets:
        logger.warning(
            f"[parked_history] session {session_id}: expected snapshot "
            f"target(s) parked 0 rows — {empty_targets}. These will NOT "
            f"appear in *_HISTORY on Approve. Source table(s) were empty at "
            f"park time (check for a concurrent MSA rebuild / reset)."
        )
    return {"by_table": by_table,
            "total_parked_rows": total,
            "any_error": any_error,
            "any_parked": any_parked,
            "empty_targets": empty_targets}


# Backward-compatible wrapper for the old single-target call site.
def snapshot_alloc_to_parked(session_id: str) -> Dict[str, Any]:
    """DEPRECATED — kept for callers that haven't migrated to
    snapshot_session_to_parked yet. Returns the alloc subset of the new
    aggregate result."""
    aggregate = snapshot_session_to_parked(session_id)
    alloc = aggregate["by_table"].get("alloc", {})
    return {
        "parked_rows": alloc.get("parked_rows", 0),
        "skipped":     alloc.get("skipped", False),
        "error":       alloc.get("error"),
    }


# ---------------------------------------------------------------------------
# Approve / Reject — atomic across all configured targets
# ---------------------------------------------------------------------------
def _promote_one_within_conn(conn, tgt: Dict[str, str],
                             session_id: str, user: str) -> int:
    """Inside an existing connection: INSERT parked → history + DELETE from
    parked for one target. Returns the row count promoted. Caller is
    responsible for committing."""
    parked  = tgt["parked"]
    history = tgt["history"]
    label   = tgt["label"]

    # Anything to promote?
    parked_count = conn.execute(text(
        f"SELECT COUNT(*) FROM {parked} "
        f"WHERE SESSION_ID = :sid AND PARK_STATUS = 'PARKED'"
    ), {"sid": session_id}).scalar() or 0
    if parked_count == 0:
        return 0

    parked_cols = [
        c["name"]
        for c in _get_columns_with_types(conn, parked)
        if c["name"].upper() not in
            {x.upper() for x in _HISTORY_CONTROL_COLS}
    ]
    payload = _reconcile_history_columns(conn, tgt, parked_cols)
    cols_sql = ", ".join(f"[{c}]" for c in payload)

    # NOT EXISTS guard against races with another concurrent Approve.
    sql = (
        f"INSERT INTO [{history}] "
        f"({cols_sql}, [SESSION_ID], [PARKED_AT], [PARK_STATUS], "
        f" [APPROVED_AT], [APPROVED_BY]) "
        f"SELECT {cols_sql}, [SESSION_ID], [PARKED_AT], 'PARKED', "
        f"       GETDATE(), :who "
        f"FROM [{parked}] P "
        f"WHERE P.[SESSION_ID] = :sid AND P.[PARK_STATUS] = 'PARKED' "
        f"  AND NOT EXISTS ("
        f"    SELECT 1 FROM [{history}] H WHERE H.[SESSION_ID] = :sid"
        f"  )"
    )
    res = conn.execute(
        text(sql), {"sid": session_id, "who": (user or "")[:200]}
    )
    inserted = int(res.rowcount or 0)
    conn.execute(text(
        f"DELETE FROM [{parked}] "
        f"WHERE SESSION_ID = :sid AND PARK_STATUS = 'PARKED'"
    ), {"sid": session_id})
    logger.info(
        f"[parked_history:{label}] approved {inserted} rows for "
        f"session {session_id}"
    )
    return inserted


def _demote_one_within_conn(conn, tgt: Dict[str, str],
                            session_id: str) -> int:
    """Inverse of _promote_one_within_conn: move a session's rows out of
    HISTORY and back into PARKED with PARK_STATUS='PARKED' so the parked
    runs UI resurfaces it for re-review.

    Used by `_revert_approve` to put the session back in front of the user
    after an "approved by mistake" revert. Caller commits.

    Returns the row count demoted.
    """
    parked  = tgt["parked"]
    history = tgt["history"]
    label   = tgt["label"]

    history_count = conn.execute(text(
        f"SELECT COUNT(*) FROM [{history}] WHERE SESSION_ID = :sid"
    ), {"sid": session_id}).scalar() or 0
    if history_count == 0:
        return 0

    history_cols = [
        c["name"]
        for c in _get_columns_with_types(conn, history)
        if c["name"].upper() not in
            {x.upper() for x in _HISTORY_CONTROL_COLS}
    ]
    # Reconcile in the OTHER direction (history → parked) — adds any
    # column to PARKED that's on HISTORY but not yet on PARKED.
    _reconcile_history_columns(conn, tgt, history_cols, direction="to_parked")
    cols_sql = ", ".join(f"[{c}]" for c in history_cols)

    # NOT EXISTS guard so we never double-insert if the user clicks revert
    # twice (idempotent).
    res = conn.execute(text(
        f"INSERT INTO [{parked}] "
        f"({cols_sql}, [SESSION_ID], [PARKED_AT], [PARK_STATUS]) "
        f"SELECT {cols_sql}, [SESSION_ID], [PARKED_AT], 'PARKED' "
        f"FROM [{history}] H "
        f"WHERE H.[SESSION_ID] = :sid "
        f"  AND NOT EXISTS ("
        f"    SELECT 1 FROM [{parked}] P "
        f"    WHERE P.[SESSION_ID] = :sid AND P.[PARK_STATUS] = 'PARKED'"
        f"  )"
    ), {"sid": session_id})
    restored = int(res.rowcount or 0)

    conn.execute(text(
        f"DELETE FROM [{history}] WHERE SESSION_ID = :sid"
    ), {"sid": session_id})

    logger.info(
        f"[parked_history:{label}] demoted {restored} rows back to parked "
        f"for session {session_id}"
    )
    return restored


# ---------------------------------------------------------------------------
# Batched move (Business Rule ALC_APPROVE_BATCHED)
# ---------------------------------------------------------------------------
# One approve moved ~8.4 M rows PARKED → HISTORY in one transaction: other
# users waited on its locks for tens of minutes and big sessions filled the
# 16 GB log (Msg 9002; docs/superpowers/specs/2026-08-10-approve-promote-
# chunking-prompt.md). The batched path moves MOVE_BATCH_ROWS rows at a time:
# each batch leaves the source and lands in the destination in ONE
# transaction, so a stop at any point loses nothing and duplicates nothing,
# and running it again carries on with the rows that are left.
MOVE_BATCH_ROWS = 50000


def _approve_batched() -> bool:
    from app.services.business_rules import rule_flag
    return rule_flag("ALC_APPROVE_BATCHED", default=False)


def _batched_order() -> List[Dict[str, str]]:
    """alloc last: the new-run guard (has_pending_parked) reads
    ARS_ALLOC_PARKED, so a new Listing run stays blocked until every other
    target has moved, as with the one-transaction approve."""
    return ([t for t in _SNAPSHOT_TARGETS if t["label"] != "alloc"]
            + [t for t in _SNAPSHOT_TARGETS if t["label"] == "alloc"])


def _move_rows_batched(conn, src: str, dst: str, carry_cols: List[str],
                       extra: List[tuple], where: str, where_params: Dict[str, Any],
                       insert_params: Dict[str, Any], batch: int = 0,
                       on_batch=None) -> int:
    """Move the rows of `src` matching `where` into `dst`, `batch` rows per
    transaction: DELETE TOP (n) … OUTPUT DELETED.* INTO a #temp table, then
    INSERT INTO dst from it, then COMMIT. (OUTPUT straight INTO dst is not
    allowed: the PARKED / HISTORY tables carry CHECK constraints.)

    carry_cols — columns copied as they are; extra — (dst column, SQL
    expression) pairs added on insert. Returns the rows moved."""
    batch = int(batch or MOVE_BATCH_ROWS)
    tmp = f"#mv_{uuid.uuid4().hex[:8]}"
    carry_sql = ", ".join(f"[{c}]" for c in carry_cols)
    deleted_sql = ", ".join(f"DELETED.[{c}]" for c in carry_cols)
    ins_cols = carry_sql + "".join(f", [{c}]" for c, _ in extra)
    ins_sel = carry_sql + "".join(f", {e}" for _, e in extra)
    conn.execute(text(f"SELECT TOP 0 {carry_sql} INTO {tmp} FROM [{src}]"))
    conn.commit()
    moved = 0
    try:
        while True:
            conn.execute(text(
                f"DELETE TOP ({batch}) FROM [{src}] "
                f"OUTPUT {deleted_sql} INTO {tmp} ({carry_sql}) "
                f"WHERE {where}"), where_params)
            n = int(conn.execute(text(f"SELECT COUNT(*) FROM {tmp}")).scalar() or 0)
            if n:
                conn.execute(text(f"INSERT INTO [{dst}] ({ins_cols}) SELECT {ins_sel} FROM {tmp}"),
                             insert_params)
                conn.execute(text(f"TRUNCATE TABLE {tmp}"))
            conn.commit()
            moved += n
            if n and on_batch:
                on_batch(moved)
            if n < batch:
                break
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"))
            conn.commit()
        except Exception:
            pass
    return moved


def _delete_in_batches(conn, table: str, where: str, params: Dict[str, Any],
                       batch: int = 0) -> int:
    """DELETE TOP (batch) … WHERE `where`, committing after each batch, until
    nothing matches. Same rows deleted as one DELETE; the log truncates and
    locks are released between batches. Returns the rows deleted."""
    batch = int(batch or MOVE_BATCH_ROWS)
    total = 0
    while True:
        res = conn.execute(text(f"DELETE TOP ({batch}) FROM {table} WHERE {where}"), params)
        n = res.rowcount
        conn.commit()
        if n is None or n < 0:      # count not reported (SET NOCOUNT ON left on a pooled connection)
            if not conn.execute(text(f"SELECT TOP 1 1 FROM {table} WHERE {where}"), params).scalar():
                return total
            continue
        total += n
        if n < batch:
            return total


def _promote_batched(conn, tgt: Dict[str, str], session_id: str, user: str,
                     approved_at, on_batch=None) -> int:
    """Batched PARKED → HISTORY for one target. Picks up whatever is still
    parked, so a stopped approve resumes. One APPROVED_AT for every batch."""
    parked, history = tgt["parked"], tgt["history"]
    left = conn.execute(text(
        f"SELECT COUNT(*) FROM [{parked}] WHERE SESSION_ID = :sid AND PARK_STATUS = 'PARKED'"
    ), {"sid": session_id}).scalar() or 0
    if not left:
        return 0
    control = {x.upper() for x in _HISTORY_CONTROL_COLS}
    parked_cols = [c["name"] for c in _get_columns_with_types(conn, parked)
                   if c["name"].upper() not in control]
    payload = _reconcile_history_columns(conn, tgt, parked_cols)   # DDL, commits
    moved = _move_rows_batched(
        conn, parked, history, payload + ["SESSION_ID", "PARKED_AT"],
        [("PARK_STATUS", "'PARKED'"), ("APPROVED_AT", ":at"), ("APPROVED_BY", ":who")],
        "[SESSION_ID] = :sid AND [PARK_STATUS] = 'PARKED'", {"sid": session_id},
        {"at": approved_at, "who": (user or "")[:200]}, on_batch=on_batch)
    logger.info(f"[parked_history:{tgt['label']}] approved {moved} rows for session "
                f"{session_id} in batches of {MOVE_BATCH_ROWS}")
    return moved


def _demote_batched(conn, tgt: Dict[str, str], session_id: str, on_batch=None) -> int:
    """Batched HISTORY → PARKED for one target (revert of an approve).
    Commits per batch; running it again carries on with what is left."""
    parked, history = tgt["parked"], tgt["history"]
    left = conn.execute(text(
        f"SELECT COUNT(*) FROM [{history}] WHERE SESSION_ID = :sid"), {"sid": session_id}).scalar() or 0
    if not left:
        return 0
    control = {x.upper() for x in _HISTORY_CONTROL_COLS}
    history_cols = [c["name"] for c in _get_columns_with_types(conn, history)
                    if c["name"].upper() not in control]
    _reconcile_history_columns(conn, tgt, history_cols, direction="to_parked")
    moved = _move_rows_batched(
        conn, history, parked, history_cols + ["SESSION_ID", "PARKED_AT"],
        [("PARK_STATUS", "'PARKED'")], "[SESSION_ID] = :sid", {"sid": session_id}, {},
        on_batch=on_batch)
    logger.info(f"[parked_history:{tgt['label']}] demoted {moved} rows back to parked for "
                f"session {session_id} in batches of {MOVE_BATCH_ROWS}")
    return moved


def _register_reverted(conn, session_id: str) -> None:
    """History & Archive register: the run's HOT rows → REVERTED, inside the
    revert's transaction (guarded SQL; a failure is logged, never raised)."""
    try:
        from app.services.history_policy import mark_reverted
        mark_reverted(conn, session_id)
    except Exception as e:
        logger.warning(f"[parked_history] register revert of {session_id} skipped: {e}")


def revert_approved_to_parked(conn, session_id: str) -> Dict[str, int]:
    """Demote every configured target's rows from HISTORY back to PARKED
    for `session_id`. One transaction, caller commits — or, with
    ALC_APPROVE_BATCHED on, committed batch by batch here.

    Counterpart to `approve_parked`'s six `_promote_one_within_conn` calls.
    """
    out: Dict[str, int] = {}
    if _approve_batched():
        for tgt in _SNAPSHOT_TARGETS:
            out[tgt["label"]] = _demote_batched(conn, tgt, session_id)
        _register_reverted(conn, session_id)
        _slot_tables("revert", session_id)
        return out
    for tgt in _SNAPSHOT_TARGETS:
        out[tgt["label"]] = _demote_one_within_conn(conn, tgt, session_id)
    _register_reverted(conn, session_id)
    _slot_tables("revert", session_id)
    # Central RDC Pool: `rdc_split` is one of the targets above since
    # 2026-10-03, so its rows demote HISTORY→PARKED with the rest. The run
    # still retracts its picking record (nothing readable sits in history any
    # more) but the breakdown survives, so a re-approve restores it exactly.
    # Deleting here, as this function used to, made revert→re-approve write
    # the wrong per-source pending for every split line.
    return out


# ---------------------------------------------------------------------------
# R-08 — only a run that finished and parked cleanly can be approved
# ---------------------------------------------------------------------------
# A run that fails still parks its snapshot: Parts 8.35 – 8.4 run after an
# engine error. So PARKED rows alone do not make a run safe to approve. On
# 2026-12-10 run 20261210_160737_349 lost its database link in Stage D. It
# ended FAILED with 0 alloc rows and still parked 8.2 M rows as PARKED.
# Approving it would have pushed allocation rows that never went through
# Stage D. (Blueprint: docs/obsidian/Listing run FAILED - lost DB link in
# Stage D (fix blueprint).md › Fix 2; FSD R-08.)
APPROVABLE_RUN_STATUS = "SUCCESS"
APPROVABLE_PARKED_STATUS = "PARKED"


def fail_stage(error_msg: Optional[str]) -> Optional[str]:
    """Where a failed run stopped, when its ERROR_MSG says so, else None.

    The generate thread writes 'rule engine (<mode>) raised: …' when the
    engine (Stages A – D) raises, and 'rule engine (<mode>): N MAJ_CAT(s)
    failed' when MAJ_CATs fail. Other errors carry no stage on the session
    row."""
    msg = (error_msg or "").strip()
    m = re.match(r"rule engine \([^)]*\):\s*(\d+)\s+MAJ_CAT", msg, re.I)
    if m:
        return f"Part 8 (allocation, {m.group(1)} MAJ_CAT(s) failed)"
    if msg.lower().startswith("rule engine"):
        return "Part 8 (allocation)"
    return None


def approve_block_reason(status: Optional[str], parked_status: Optional[str],
                         error_msg: Optional[str] = None,
                         found: bool = True) -> Optional[str]:
    """R-08: the plain reason a run must not be approved, or None when it may
    be (STATUS = SUCCESS and PARKED_STATUS = PARKED).

    One rule for the approve endpoints, approve_parked and the Parked Runs
    list (the reason the page shows on hover). found=False: no session row."""
    if not found:
        return "This run has no session record. It cannot be approved. Rerun it."
    st = (status or "").strip().upper()
    ps = (parked_status or "").strip().upper()
    if st == APPROVABLE_RUN_STATUS and ps == APPROVABLE_PARKED_STATUS:
        return None
    if st == "FAILED":
        stage = fail_stage(error_msg)
        head = f"This run failed at {stage}." if stage else "This run failed."
        return f"{head} It cannot be approved. Resume or rerun it."
    if st == "CANCELLED":
        return "This run was cancelled. It cannot be approved. Rerun it."
    if st == "RUNNING":
        return "This run is still running. It cannot be approved yet."
    if st != APPROVABLE_RUN_STATUS:
        return f"This run's status is {st or 'unknown'}. It cannot be approved. Rerun it."
    return (f"This run was not parked in full (park status {ps or 'none'}). "
            f"It cannot be approved. Rerun it.")


def approve_refusal(session_id: str) -> Optional[str]:
    """R-08 guard for one session: the reason it must not be approved, or None.

    A session that is already approved (an active APPROVE op) gives None, so
    a repeat approve still gets its `already_approved` answer. A read error
    is raised: the approve does not run (fail closed)."""
    from app.services.listing_sessions import SESSIONS_TABLE
    with get_data_engine().connect() as conn:
        approved = conn.execute(text(f"""
            SELECT TOP 1 1
              FROM {OPERATIONS_TABLE}
             WHERE OP_TYPE = 'APPROVE'
               AND OP_KEY  = :sid
               AND REVERTED_AT IS NULL
        """), {"sid": session_id}).scalar()
        if approved:
            return None
        row = conn.execute(text(f"""
            SELECT STATUS, PARKED_STATUS, ERROR_MSG
              FROM {SESSIONS_TABLE}
             WHERE SESSION_ID = :sid
        """), {"sid": session_id}).fetchone()
    if row is None:
        return approve_block_reason(None, None, found=False)
    return approve_block_reason(row[0], row[1], row[2])


def approve_parked(session_id: str, user: str, progress=None) -> Dict[str, Any]:
    """Promote a parked session into history for every configured target.

    One transaction per call (not truly all-or-nothing: the column reconcile
    commits DDL between targets). With ALC_APPROVE_BATCHED on, rows move in
    committed batches instead — each batch atomic, alloc last, and a stopped
    approve carries on from the rows still parked when run again.
    Idempotent: a duplicate call returns {already_approved: True} without
    inserting duplicates (applock + the APPROVE op row).

    `progress(text)`, when given, is told each step (background approve).
    Returns {approved_rows, by_table, already_approved, error}.
    """
    engine = get_data_engine()
    batched = _approve_batched()

    def _say(msg: str) -> None:
        if progress:
            try:
                progress(msg)
            except Exception:
                pass

    # Serialise concurrent approve calls for the same SESSION_ID. Without
    # this, two parallel POSTs can both pass the idempotency check, both
    # promote history atomically, and both run write_pend_alc / hold tracking
    # / MSA delta — producing 2× PEND_ALC rows + 2× MSA deduction. Observed
    # on session 20260606_180459_639 (2026-06-07: two POSTs 3 min apart, no
    # server-side guard). sp_getapplock @LockOwner='Session' binds the lock
    # to lock_conn, which we hold open for the duration of the approve and
    # release explicitly in the finally block below.
    lock_resource = f"approve_parked:{session_id}"
    lock_conn = engine.connect()
    acquired = False
    try:
        res = lock_conn.execute(text("""
            DECLARE @r INT;
            EXEC @r = sp_getapplock
                @Resource = :resource,
                @LockMode = 'Exclusive',
                @LockOwner = 'Session',
                @LockTimeout = 60000;
            SELECT @r;
        """), {"resource": lock_resource}).scalar()
        # -1 timeout / -2 cancelled / -3 deadlock victim / -999 validation
        if res is not None and int(res) < 0:
            logger.warning(
                f"[approve] sp_getapplock returned {res} for session "
                f"{session_id} — another approve already in progress"
            )
            try:
                lock_conn.close()
            except Exception:
                pass
            return {
                "approved_rows":    0,
                "by_table":         {},
                "already_approved": False,
                "error":            f"Approve already in progress for session {session_id}",
            }
        acquired = True
    except Exception as lock_err:
        # If the lock primitive itself fails (permission denied on
        # sp_getapplock, etc.), fall back to running unguarded so the
        # approve still completes. The race window remains but a normal
        # single-click approve still works.
        logger.warning(
            f"[approve] sp_getapplock failed (proceeding without lock): {lock_err}"
        )

    try:
        # 1. Ensure all schemas exist (each helper commits internally).
        with engine.connect() as conn:
            for tgt in _SNAPSHOT_TARGETS:
                _ensure_parked_table(conn, tgt)
                _ensure_history_table(conn, tgt)

        # 1b. DURABLE ONCE-ONLY GUARD — a session may be approved exactly once.
        #     The authoritative record of "this session is approved" is an
        #     active (non-reverted) APPROVE row in ARS_PEND_ALC_OPERATIONS,
        #     NOT the per-table history counts. Running INSIDE the applock, a
        #     serialized second POST sees the first approve's committed op row
        #     and bails here — no second promotion, no duplicate op row.
        #
        #     This replaces the fragile count-based check below as the primary
        #     gate. That check only concluded "already approved" when EVERY
        #     target had history rows; when a target was parked empty (e.g.
        #     ARS_MSA_TOTAL on a FRESH run) it never did, so a duplicate
        #     approve fell through and logged a second APPROVE op — the exact
        #     inconsistency observed on session 20260713_164356_383 (two
        #     APPROVE rows 35s apart, only one reverted, history then empty).
        with engine.connect() as conn:
            prior = conn.execute(text(f"""
                SELECT TOP 1 CREATED_BY, OP_DATE
                  FROM {OPERATIONS_TABLE}
                 WHERE OP_TYPE = 'APPROVE'
                   AND OP_KEY  = :sid
                   AND REVERTED_AT IS NULL
                 ORDER BY OP_DATE ASC
            """), {"sid": session_id}).fetchone()
            if prior:
                approver    = prior[0] or "another user"
                approved_at = prior[1].isoformat() if prior[1] else None
                by_table_existing: Dict[str, int] = {}
                for tgt in _SNAPSHOT_TARGETS:
                    cnt = conn.execute(text(
                        f"SELECT COUNT(*) FROM {tgt['history']} "
                        f"WHERE SESSION_ID = :sid"
                    ), {"sid": session_id}).scalar() or 0
                    if cnt:
                        by_table_existing[tgt["label"]] = int(cnt)
                logger.info(
                    f"[approve] session {session_id} already approved by "
                    f"{approver} at {approved_at} — refusing duplicate approve"
                )
                return {
                    "approved_rows":    sum(by_table_existing.values()),
                    "by_table":         by_table_existing,
                    "already_approved": True,
                    "approved_by":      approver,
                    "approved_at":      approved_at,
                    "message":          (
                        f"Session already approved by {approver}"
                        + (f" at {approved_at}" if approved_at else "")
                        + ". Each session can be approved only once."
                    ),
                    "error":            None,
                }

        # 1c. R-08 — only a run that finished (STATUS SUCCESS) and parked
        #     cleanly (PARKED_STATUS PARKED) is approved. Checked inside the
        #     lock, after the once-only guard, so a repeat approve of an
        #     approved run still answers `already_approved`. `blocked` tells
        #     the endpoint to answer HTTP 409.
        refusal = approve_refusal(session_id)
        if refusal:
            logger.warning(f"[approve] session {session_id} refused: {refusal}")
            return {
                "approved_rows":    0,
                "by_table":         {},
                "already_approved": False,
                "blocked":          True,
                "error":            refusal,
            }

        # 2. Idempotency check across every target.
        already_in_history: Dict[str, int] = {}
        with engine.connect() as conn:
            for tgt in _SNAPSHOT_TARGETS:
                cnt = conn.execute(text(
                    f"SELECT COUNT(*) FROM {tgt['history']} "
                    f"WHERE SESSION_ID = :sid"
                ), {"sid": session_id}).scalar() or 0
                if cnt > 0:
                    already_in_history[tgt["label"]] = int(cnt)

        # Batched: a target can have history AND rows still parked (a stopped
        # approve) — that is not "approved", it is half moved; carry on.
        parked_left = 0
        if batched:
            with engine.connect() as conn:
                for tgt in _SNAPSHOT_TARGETS:
                    parked_left += conn.execute(text(
                        f"SELECT COUNT(*) FROM {tgt['parked']} "
                        f"WHERE SESSION_ID = :sid AND PARK_STATUS = 'PARKED'"
                    ), {"sid": session_id}).scalar() or 0

        # If every configured target already has rows in history → fully
        # approved; return the existing counts.
        if len(already_in_history) == len(_SNAPSHOT_TARGETS) and not parked_left:
            total = sum(already_in_history.values())
            return {
                "approved_rows":    total,
                "by_table":         already_in_history,
                "already_approved": True,
                "error":            None,
            }

        # 3. Promote any target that doesn't yet have history rows. Single
        #    connection + single commit for atomicity. Targets already in
        #    history are skipped (this handles the upgrade case where an
        #    older deployment had only alloc parking).
        approved_by_table: Dict[str, int] = {}
        with engine.connect() as conn:
            if batched:
                # Every target with rows still parked moves, history or not;
                # counts already in history are reported separately below.
                approved_at = conn.execute(text("SELECT GETDATE()")).scalar()
                conn.commit()
                for tgt in _batched_order():
                    label = tgt["label"]
                    _say(f"moving {label} to history")
                    approved_by_table[label] = _promote_batched(
                        conn, tgt, session_id, user, approved_at,
                        on_batch=lambda n, label=label: _say(f"moving {label} to history: {n:,} rows"))
            else:
                for tgt in _SNAPSHOT_TARGETS:
                    if tgt["label"] in already_in_history:
                        approved_by_table[tgt["label"]] = 0
                        continue
                    approved_by_table[tgt["label"]] = _promote_one_within_conn(
                        conn, tgt, session_id, user
                    )
            conn.commit()
            _say("writing pending allocation")

            # Write approved ALLOC_QTY to ARS_PEND_ALC so MSA can deduct
            # pending-but-not-yet-DO'd units from available stock.
            try:
                pend_rows = write_pend_alc(conn, session_id)
                logger.info(
                    f"[pend_alc] session={session_id}: "
                    f"{pend_rows} rows written to ARS_PEND_ALC"
                )
                approved_by_table["pend_alc_rows"] = pend_rows
            except Exception as pe:
                logger.warning(f"[pend_alc] write failed for {session_id}: {pe}")
                approved_by_table["pend_alc_rows"] = 0

            _say("updating hold tracking")
            # Snapshot ARS_NL_TBL_HOLD_TRACKING BEFORE we modify it so any
            # future "undo approve" tooling can restore the pre-approval
            # state. Idempotent — second call for the same session is a no-op.
            #
            # SCOPED snapshot (May 2026): only rows whose (WERKS, VAR_ART, SZ)
            # are touched by this session's alloc are captured. The full-table
            # copy used to dominate approve latency on production datasets
            # (50k–100k rows × every approve). Step A/B only modify keys that
            # appear in ARS_ALLOC_HISTORY for this session, so a scoped
            # snapshot is sufficient for the revert path to restore them.
            try:
                _ensure_hold_snapshot_tables(conn)
                already = conn.execute(text(
                    f"SELECT COUNT(*) FROM [{_HOLD_SNAPSHOT_SESSIONS}] "
                    f"WHERE SESSION_ID = :sid"
                ), {"sid": session_id}).scalar() or 0
                if already == 0:
                    res = conn.execute(text(f"""
                        ;WITH touched AS (
                            SELECT DISTINCT
                                   A.[WERKS],
                                   TRY_CAST(A.[VAR_ART] AS BIGINT) AS VAR_ART,
                                   A.[SZ]
                            FROM [ARS_ALLOC_HISTORY] A
                            WHERE A.[SESSION_ID] = :sid
                              AND A.[OPT_TYPE] IN ('RL','TBC','TBL','NL')
                        )
                        INSERT INTO [{_HOLD_SNAPSHOT_TABLE}]
                            (SESSION_ID, WERKS, RDC, SRC_RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                             VAR_ART, SZ, OPT_STATUS, LISTED_DATE,
                             HOLD_QTY_INITIAL, HOLD_REM,
                             LAST_UPDATED, IS_CLOSED, CLOSED_DATE, ALLOC_TYPE)
                        SELECT :sid, H.WERKS, H.RDC, H.SRC_RDC, H.MAJ_CAT, H.GEN_ART_NUMBER, H.CLR,
                               H.VAR_ART, H.SZ, H.OPT_STATUS, H.LISTED_DATE,
                               H.HOLD_QTY_INITIAL, H.HOLD_REM,
                               H.LAST_UPDATED, H.IS_CLOSED, H.CLOSED_DATE,
                               ISNULL(H.ALLOC_TYPE, '')
                        FROM [ARS_NL_TBL_HOLD_TRACKING] H
                        INNER JOIN touched T
                            ON  T.WERKS   = H.WERKS
                            AND T.VAR_ART = H.VAR_ART
                            AND T.SZ      = H.SZ
                    """), {"sid": session_id})
                    conn.execute(text(f"""
                        INSERT INTO [{_HOLD_SNAPSHOT_SESSIONS}]
                            (SESSION_ID, SNAPSHOTTED_AT, ROW_COUNT)
                        VALUES (:sid, GETDATE(), :rc)
                    """), {"sid": session_id, "rc": int(res.rowcount or 0)})
                    conn.commit()
                    logger.info(
                        f"[hold] pre-approve snapshot (scoped): "
                        f"session={session_id} rows={int(res.rowcount or 0)}"
                    )
            except Exception as _se:
                logger.warning(f"[hold] pre-approve snapshot failed: {_se}")

            # Apply the hold-tracking changes (Step A: decrement consumed
            # by RL/TBC, Step B: MERGE new TBL holds). Reads from
            # ARS_ALLOC_HISTORY for this session — symmetric with how
            # write_pend_alc reads ALLOC_QTY from history. Used to live in
            # listing.py Part 8.6 (during generate); moved here so HOLD
            # commits at the same lifecycle event as PEND.
            try:
                hold_applied = _apply_hold_tracking_from_history(conn, session_id)
                logger.info(
                    f"[hold] tracking applied session={session_id}: "
                    f"step_a={hold_applied['step_a_rows']} "
                    f"step_b={hold_applied['step_b_rows']}"
                )
                approved_by_table["hold_tracking_applied"] = hold_applied
            except Exception as he:
                logger.warning(f"[hold] tracking apply failed (non-fatal): {he}")
                approved_by_table["hold_tracking_applied"] = {"error": str(he)}

            _say("adjusting MSA and grid stock")
            # Immediately adjust MSA + Grid so the next alloc run sees the
            # updated available stock without requiring a full MSA / grid
            # rebuild. Symmetric +1 delta — the revert path passes -1.
            try:
                msa_adjusted = apply_pend_alc_delta_by_session(
                    conn, session_id, sign=+1,
                )
                logger.info(
                    f"[pend_alc] msa_adjusted session={session_id}: "
                    f"total={msa_adjusted['msa_total']} "
                    f"var={msa_adjusted['msa_var_art']} gen={msa_adjusted['msa_gen_art']}"
                )
                approved_by_table["msa_adjusted"] = msa_adjusted
            except Exception as mp:
                logger.warning(f"[pend_alc] msa_adjusted failed (non-fatal): {mp}")
                approved_by_table["msa_adjusted"] = {"error": str(mp)}

            # Sync MSA HOLD_QTY/FNL_Q to current ARS_NL_TBL_HOLD_TRACKING.
            # Pass session_id so the reseed is SCOPED to (RDC, ARTICLE) keys
            # touched by this listing only — turns a 100K-row full-table
            # update into a few-hundred-row scoped update. Massive win on
            # approve latency.
            try:
                hold_synced = bootstrap_msa_hold_sync(conn, session_id=session_id)
                logger.info(
                    f"[hold] msa hold synced session={session_id} (scoped): "
                    f"total={hold_synced['msa_total']} "
                    f"var={hold_synced['msa_var_art']} gen={hold_synced['msa_gen_art']}"
                )
                approved_by_table["msa_hold_synced"] = hold_synced
            except Exception as he:
                logger.warning(f"[hold] msa hold sync failed (non-fatal): {he}")
                approved_by_table["msa_hold_synced"] = {"error": str(he)}

        # Sum new + pre-existing for the headline number.
        # Skip non-int values (e.g. msa_patch dict, pend_alc_rows dict).
        total = (
            sum(v for v in approved_by_table.values() if isinstance(v, int)) +
            sum(already_in_history.values())
        )
        # Merge for the by_table response so the caller always sees both.
        merged: Dict[str, int] = {**already_in_history, **approved_by_table}

        _say("logging the approve")
        # Log an APPROVE op row so this session shows up in the Operations /
        # Undo UI alongside BDC / DO / MANUAL. Revert dispatches to
        # _revert_approve which deletes the inserted PEND_ALC rows, applies
        # the -1 MSA/Grid delta, and restores ARS_NL_TBL_HOLD_TRACKING from
        # the snapshot taken above. Best-effort — a logging failure must not
        # roll back a successful approve.
        try:
            pend_rows_int = (
                approved_by_table.get("pend_alc_rows")
                if isinstance(approved_by_table.get("pend_alc_rows"), int)
                else 0
            )
            with engine.connect() as conn2:
                # Sum the actual ALLOC_QTY this approve wrote into PEND_ALC
                # so the Operations Log shows the right total (was hardcoded
                # to 0 and rendered as "0" in the QTY column).
                qty_total = float(conn2.execute(text("""
                    SELECT ISNULL(SUM(ALLOC_QTY), 0)
                    FROM ARS_PEND_ALC
                    WHERE SESSION_ID = :sid
                """), {"sid": session_id}).scalar() or 0)

                log_operation(
                    conn2,
                    op_type="APPROVE",
                    op_key=session_id,
                    payload={
                        "session_id":  session_id,
                        "by_table":    {k: v for k, v in merged.items()
                                        if isinstance(v, (int, float))},
                    },
                    summary=(f"Approve {session_id}: {pend_rows_int} pend rows, "
                             f"{int(qty_total)} units, by {user}")[:500],
                    rows_affected=int(pend_rows_int or 0),
                    qty_total=qty_total,
                    created_by=user,
                )
        except Exception as le:
            logger.warning(f"[approve] log_operation(APPROVE) skipped: {le}")

        _slot_tables("approve", session_id, user)

        # History & Archive register: the run is now in every approve table's
        # hot history (best effort — the nightly move re-reads the tables).
        from app.services.history_policy import register_approved
        register_approved(session_id)

        return {
            "approved_rows":    total,
            "by_table":         merged,
            "already_approved": False,
            "error":            None,
        }
    except Exception as e:
        logger.exception(f"[parked_history] approve failed for {session_id}")
        return {
            "approved_rows":    0,
            "by_table":         {},
            "already_approved": False,
            "error":            str(e),
        }
    finally:
        if acquired:
            try:
                lock_conn.execute(text(
                    "EXEC sp_releaseapplock @Resource = :resource, "
                    "@LockOwner = 'Session'"
                ), {"resource": lock_resource})
            except Exception as rel_err:
                logger.warning(f"[approve] sp_releaseapplock failed: {rel_err}")
        try:
            lock_conn.close()
        except Exception:
            pass


def reject_parked(session_id: str, user: str,
                  note: Optional[str] = None) -> Dict[str, Any]:
    """Reject a parked session. With ALC_APPROVE_BATCHED on, a batched approve
    can run for minutes, so reject first takes the session's approve lock
    (no wait) and refuses while an approve holds it — otherwise it would
    delete the rows of a half-approved session."""
    if not _approve_batched():
        return _reject_parked_unlocked(session_id, user, note)
    resource = f"approve_parked:{session_id}"
    lock_conn = get_data_engine().connect()
    try:
        r = lock_conn.execute(text("""
            DECLARE @r INT;
            EXEC @r = sp_getapplock @Resource = :resource, @LockMode = 'Exclusive',
                                    @LockOwner = 'Session', @LockTimeout = 0;
            SELECT @r;
        """), {"resource": resource}).scalar()
        if r is not None and int(r) < 0:
            return {"rejected_rows": 0, "by_table": {},
                    "error": f"Session {session_id} is being approved right now. "
                             f"Reject it after the approve finishes (or revert the approve)."}
        try:
            return _reject_parked_unlocked(session_id, user, note)
        finally:
            try:
                lock_conn.execute(text("EXEC sp_releaseapplock @Resource = :resource, "
                                       "@LockOwner = 'Session'"), {"resource": resource})
            except Exception:
                pass
    finally:
        try:
            lock_conn.close()
        except Exception:
            pass


def _reject_parked_unlocked(session_id: str, user: str,
                            note: Optional[str] = None) -> Dict[str, Any]:
    """Delete every parked target row for this session AND revert
    ARS_NL_TBL_HOLD_TRACKING to its pre-run state. Atomic across
    targets. The audit_log entry preserves the reject event.

    Returns {rejected_rows, by_table, hold_revert, error}.
    """
    engine = get_data_engine()
    rejected_by_table: Dict[str, Any] = {}
    # Chunk size for parked DELETEs. A single 6.4M-row DELETE filled
    # Rep_Data's transaction log on session 20260606_153242_920 (2026-06-07,
    # ARS_LISTING_PARKED ~3.4M rows alone), rolling back the entire reject.
    # 50000 keeps each batch's log growth bounded and lets SQL Server
    # truncate between commits — measured ok on the ~3.4M-row table.
    BATCH = 50000
    try:
        with engine.connect() as conn:
            # 1. Delete parked snapshot rows for all configured targets in
            # chunks. Each TOP-N batch commits independently so the log can
            # be reclaimed between iterations. The PARK_STATUS='PARKED'
            # filter keeps the loop idempotent — a retry after partial
            # failure picks up exactly the rows the previous run didn't
            # finish deleting.
            for tgt in _SNAPSHOT_TARGETS:
                tbl = tgt["parked"]
                total = 0
                while True:
                    res = conn.execute(text(
                        f"DELETE TOP ({BATCH}) FROM [{tbl}] "
                        f" WHERE SESSION_ID = :sid AND PARK_STATUS = 'PARKED'"
                    ), {"sid": session_id})
                    n = int(res.rowcount or 0)
                    conn.commit()
                    total += n
                    if n < BATCH:
                        break
                rejected_by_table[tgt["label"]] = total
                logger.info(
                    f"[parked_history:reject] {tbl}: {total} rows deleted "
                    f"in chunks of {BATCH}"
                )

            # 1b. Central RDC Pool: a rejected run must leave NO picking
            # record behind. Since 2026-10-03 `rdc_split` is a snapshot target,
            # so its parked rows are deleted by the loop above along with every
            # other target's — no special case needed here.

            # 2. Revert ARS_NL_TBL_HOLD_TRACKING to its pre-run snapshot.
            _ensure_hold_snapshot_tables(conn)
            hold_revert = _revert_hold_tracking(conn, session_id)
            rejected_by_table["hold_revert"] = hold_revert

            conn.commit()

        # Best-effort audit_log row in the System DB.
        try:
            from app.database.session import get_system_engine
            with get_system_engine().connect() as sysc:
                sysc.execute(text("""
                    INSERT INTO audit_log
                        (username, action, resource_type, resource_id,
                         notes, created_at)
                    VALUES (:u, 'REJECT_PARKED_ALLOC', 'parked_session',
                            :sid, :note, GETDATE())
                """), {"u": (user or "")[:200], "sid": session_id,
                       "note": (note or "")[:1000]})
                sysc.commit()
        except Exception:
            pass

        _slot_tables("reject", session_id, user)

        total = sum(v for k, v in rejected_by_table.items()
                    if k != "hold_revert" and isinstance(v, int))
        logger.info(
            f"[parked_history] rejected session {session_id} "
            f"({total} rows total, hold_revert={hold_revert}, by {user})"
        )
        return {
            "rejected_rows": total,
            "by_table":      rejected_by_table,
            "hold_revert":   hold_revert,
            "error":         None,
        }
    except Exception as e:
        logger.exception(f"[parked_history] reject failed for {session_id}")
        return {
            "rejected_rows": 0,
            "by_table":      rejected_by_table,
            "hold_revert":   {},
            "error":         str(e),
        }


# ---------------------------------------------------------------------------
# Read-side
# ---------------------------------------------------------------------------
def list_parked_runs(include_rejected: bool = False) -> List[Dict[str, Any]]:
    """Return one row per parked SESSION_ID with row counts from BOTH
    parked tables, joined with ARS_LISTING_SESSIONS metadata. Default
    filter: only PARK_STATUS='PARKED'.

    `approve_block` (R-08) is the plain reason the run cannot be approved
    (STATUS not SUCCESS or PARKED_STATUS not PARKED), else None — the page
    turns Approve off and shows it on hover. `fail_stage` = where a failed
    run stopped, when known."""
    status_clause = "" if include_rejected else "WHERE PARK_STATUS = 'PARKED'"
    alloc_p   = _get_target("alloc")["parked"]          # ARS_ALLOC_PARKED
    listing_p = _get_target("listing_working")["parked"] # ARS_LISTING_WORKING_PARKED

    engine = get_data_engine()
    with engine.connect() as conn:
        for tgt in _SNAPSHOT_TARGETS:
            _ensure_parked_table(conn, tgt)
        rows = conn.execute(text(f"""
            ;WITH alloc_p AS (
                SELECT SESSION_ID,
                       MAX(PARK_STATUS) AS park_status,
                       MAX(PARKED_AT)   AS parked_at,
                       COUNT(*)         AS parked_rows
                  FROM {alloc_p}
                  {status_clause}
                 GROUP BY SESSION_ID
            ),
            listing_p AS (
                SELECT SESSION_ID,
                       MAX(PARK_STATUS) AS park_status,
                       MAX(PARKED_AT)   AS parked_at,
                       COUNT(*)         AS parked_rows
                  FROM {listing_p}
                  {status_clause}
                 GROUP BY SESSION_ID
            )
            SELECT
                COALESCE(a.SESSION_ID, l.SESSION_ID)            AS session_id,
                COALESCE(a.park_status, l.park_status)          AS park_status,
                COALESCE(a.parked_at,   l.parked_at)            AS parked_at,
                ISNULL(a.parked_rows, 0)                        AS alloc_parked_rows,
                ISNULL(l.parked_rows, 0)                        AS listing_parked_rows,
                s.STARTED_AT                                    AS started_at,
                s.COMPLETED_AT                                  AS completed_at,
                s.USER_NAME                                     AS user_name,
                s.STATUS                                        AS run_status,
                s.ALLOC_ROWS                                    AS alloc_rows,
                s.SHIP_QTY_TOTAL                                AS ship_qty_total,
                s.HOLD_QTY_TOTAL                                AS hold_qty_total,
                s.ALLOC_TYPE                                    AS alloc_type,
                s.SESSION_ID                                    AS session_row,
                s.PARKED_STATUS                                 AS session_parked_status,
                s.ERROR_MSG                                     AS error_msg
            FROM alloc_p a
            FULL OUTER JOIN listing_p l ON a.SESSION_ID = l.SESSION_ID
            LEFT JOIN {SESSIONS_TABLE} s
                   ON s.SESSION_ID = COALESCE(a.SESSION_ID, l.SESSION_ID)
            ORDER BY COALESCE(a.parked_at, l.parked_at) DESC
        """)).fetchall()
    return [
        {
            "session_id":          r[0],
            "park_status":         r[1],
            "parked_at":           r[2].isoformat() if r[2] else None,
            "alloc_parked_rows":   int(r[3]) if r[3] is not None else 0,
            "listing_parked_rows": int(r[4]) if r[4] is not None else 0,
            # Back-compat: existing UI expects `parked_rows`. Surface the
            # alloc count there since alloc was the original scope.
            "parked_rows":         int(r[3]) if r[3] is not None else 0,
            "started_at":          r[5].isoformat() if r[5] else None,
            "completed_at":        r[6].isoformat() if r[6] else None,
            "user_name":           r[7],
            "run_status":          r[8],
            "alloc_rows":          int(r[9])  if r[9]  is not None else None,
            "ship_qty_total":      float(r[10]) if r[10] is not None else None,
            "hold_qty_total":      float(r[11]) if r[11] is not None else None,
            "alloc_type":          r[12],
            "parked_status":       r[14],
            "fail_stage":          fail_stage(r[15]) if r[8] == "FAILED" else None,
            "approve_block":       approve_block_reason(r[8], r[14], r[15],
                                                        found=r[13] is not None),
        }
        for r in rows
    ]


def get_parked_detail(session_id: str, page: int = 1,
                      page_size: int = 100,
                      which: str = "alloc") -> Dict[str, Any]:
    """Paginated detail rows for one parked session. `which` selects which
    parked table to read: 'alloc' (default, ARS_ALLOC_PARKED) or 'listing'
    (ARS_LISTING_WORKING_PARKED). Column list is whatever the parked table
    has at read time."""
    page = max(1, int(page))
    page_size = max(1, min(5000, int(page_size)))
    offset = (page - 1) * page_size

    tgt = _get_target((which or "alloc").lower())
    if tgt is None:
        return {"columns": [], "rows": [], "total": 0,
                "page": page, "page_size": page_size,
                "which": which, "error": f"unknown which='{which}'"}
    parked = tgt["parked"]

    engine = get_data_engine()
    with engine.connect() as conn:
        _ensure_parked_table(conn, tgt)
        cols = [c["name"] for c in _get_columns_with_types(conn, parked)]
        if not cols:
            return {"columns": [], "rows": [], "total": 0,
                    "page": page, "page_size": page_size, "which": which}
        cols_sql = ", ".join(f"[{c}]" for c in cols)
        total = int(conn.execute(text(
            f"SELECT COUNT(*) FROM {parked} WHERE SESSION_ID = :sid"
        ), {"sid": session_id}).scalar() or 0)
        rows = conn.execute(text(f"""
            SELECT {cols_sql}
              FROM {parked}
             WHERE SESSION_ID = :sid
             ORDER BY PARKED_AT
             OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
        """), {"sid": session_id, "off": offset, "lim": page_size}).fetchall()
    data = [
        {c: (v.isoformat() if hasattr(v, "isoformat") else v)
         for c, v in zip(cols, r)}
        for r in rows
    ]
    return {"columns": cols, "rows": data, "total": total,
            "page": page, "page_size": page_size, "which": which}


def _list_history(tgt: Dict[str, str],
                  session_id: Optional[str] = None,
                  date_from: Optional[str] = None,
                  date_to:   Optional[str] = None,
                  page: int = 1, page_size: int = 100
                  ) -> Dict[str, Any]:
    """Internal: paginated read from one history table."""
    page = max(1, int(page))
    page_size = max(1, min(5000, int(page_size)))
    offset = (page - 1) * page_size
    history = tgt["history"]

    where: List[str] = []
    params: Dict[str, Any] = {"off": offset, "lim": page_size}
    if session_id:
        where.append("SESSION_ID = :sid"); params["sid"] = session_id
    if date_from:
        where.append("APPROVED_AT >= :fr"); params["fr"] = date_from
    if date_to:
        where.append("APPROVED_AT <= :to"); params["to"] = date_to
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    engine = get_data_engine()
    with engine.connect() as conn:
        _ensure_history_table(conn, tgt)
        # History archive (HIST_ARCHIVE_ON): a request reaching past the hot
        # 7 days reads <history>_ALL (hot + archive + old heap).
        from app.services.history_archive import read_source
        history = read_source(conn, history, session_id, date_from)
        cols = [c["name"] for c in _get_columns_with_types(conn, history)]
        if not cols:
            return {"columns": [], "rows": [], "total": 0,
                    "page": page, "page_size": page_size}
        cols_sql = ", ".join(f"[{c}]" for c in cols)
        total = int(conn.execute(text(
            f"SELECT COUNT(*) FROM {history} {where_sql}"
        ), params).scalar() or 0)
        rows = conn.execute(text(f"""
            SELECT {cols_sql}
              FROM {history}
              {where_sql}
             ORDER BY APPROVED_AT DESC
             OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
        """), params).fetchall()
    data = [
        {c: (v.isoformat() if hasattr(v, "isoformat") else v)
         for c, v in zip(cols, r)}
        for r in rows
    ]
    return {"columns": cols, "rows": data, "total": total,
            "page": page, "page_size": page_size}


def list_alloc_history(session_id: Optional[str] = None,
                       date_from: Optional[str] = None,
                       date_to:   Optional[str] = None,
                       page: int = 1, page_size: int = 100
                       ) -> Dict[str, Any]:
    """Query approved alloc history (ARS_ALLOC_HISTORY)."""
    return _list_history(_get_target("alloc"),
                         session_id=session_id,
                         date_from=date_from, date_to=date_to,
                         page=page, page_size=page_size)


def list_listing_history(session_id: Optional[str] = None,
                         date_from: Optional[str] = None,
                         date_to:   Optional[str] = None,
                         page: int = 1, page_size: int = 100
                         ) -> Dict[str, Any]:
    """Query approved listing-working history
    (ARS_LISTING_WORKING_HISTORY)."""
    return _list_history(_get_target("listing_working"),
                         session_id=session_id,
                         date_from=date_from, date_to=date_to,
                         page=page, page_size=page_size)


# ---------------------------------------------------------------------------
# TTL purge — across every configured parked target
# ---------------------------------------------------------------------------
def purge_old_parked() -> Dict[str, Any]:
    """Delete PARKED rows older than TTL_PARKED_DAYS and REJECTED rows
    older than TTL_REJECTED_DAYS, across every configured parked target.
    Also purges approved history rows older than history_retention_days
    (0 = keep forever)."""
    engine = get_data_engine()
    by_table: Dict[str, Dict[str, int]] = {}
    total_parked = 0
    total_rejected = 0
    with engine.connect() as conn:
        for tgt in _SNAPSHOT_TARGETS:
            _ensure_parked_table(conn, tgt)
            # In 50,000-row batches with a commit each: the parked tables
            # hold tens of millions of rows (24.3 M, 65 GB on 29 Oct) and one
            # DELETE would fill the log and lock the table to the end.
            d_p = _delete_in_batches(
                conn, tgt['parked'],
                "PARK_STATUS = 'PARKED' AND PARKED_AT < DATEADD(day, -:n, GETDATE())",
                {"n": TTL_PARKED_DAYS})
            d_r = _delete_in_batches(
                conn, tgt['parked'],
                "PARK_STATUS = 'REJECTED' AND PARKED_AT < DATEADD(day, -:n, GETDATE())",
                {"n": TTL_REJECTED_DAYS})
            by_table[tgt["label"]] = {
                "deleted_parked":   d_p,
                "deleted_rejected": d_r,
            }
            total_parked += d_p
            total_rejected += d_r
        conn.commit()
    logger.info(
        f"[parked_history] purge: parked={total_parked} "
        f"rejected={total_rejected} by_table={by_table}"
    )
    _slot_tables("purge", parked_days=TTL_PARKED_DAYS, rejected_days=TTL_REJECTED_DAYS,
                 history_days=_get_history_retention_days())
    # Purge approved history rows beyond the retention window.
    history_result = purge_old_history()
    return {
        "deleted_parked":   total_parked,
        "deleted_rejected": total_rejected,
        "by_table":         by_table,
        "history_purge":    history_result,
    }


def purge_old_history() -> Dict[str, Any]:
    """Delete approved history rows older than history_retention_days
    (read from app_settings.json → allocation.history_retention_days).
    Returns {deleted_total, by_table, retention_days}. No-op when retention_days=0."""
    retention = _get_history_retention_days()
    if retention <= 0:
        return {"deleted_total": 0, "by_table": {}, "retention_days": 0}

    engine = get_data_engine()
    by_table: Dict[str, int] = {}
    total = 0
    try:
        with engine.connect() as conn:
            for tgt in _SNAPSHOT_TARGETS:
                hist = tgt["history"]
                # Skip if history table doesn't exist yet.
                exists = conn.execute(text(
                    f"SELECT CASE WHEN OBJECT_ID('dbo.{hist}','U') IS NULL "
                    f"THEN 0 ELSE 1 END"
                )).scalar() or 0
                if not exists:
                    by_table[tgt["label"]] = 0
                    continue
                d = _delete_in_batches(
                    conn, hist, "APPROVED_AT < DATEADD(day, -:n, GETDATE())", {"n": retention})
                by_table[tgt["label"]] = d
                total += d

            # Central RDC Pool: `rdc_split` is a snapshot target since
            # 2026-10-03, so the loop above ages its HISTORY rows on
            # APPROVED_AT and purge_old_parked ages its PARKED rows on
            # PARKED_AT — the same windows as every other target. The bespoke
            # CREATED_AT sweep that used to live here is gone: it aged parked
            # and approved rows on one window, and it would now hit the
            # working table, which is rebuilt each run and must not be purged.

            conn.commit()
        logger.info(
            f"[parked_history] history purge: retention={retention}d "
            f"deleted={total} by_table={by_table}"
        )
    except Exception as e:
        logger.warning(f"[parked_history] history purge failed: {e}")
    return {"deleted_total": total, "by_table": by_table, "retention_days": retention}


# ---------------------------------------------------------------------------
# Tables-affected sweep — single chokepoint, called once at end of run
# ---------------------------------------------------------------------------
def capture_pre_existence() -> Dict[str, bool]:
    """Snapshot whether each tracked table exists at the start of a run.
    Used by `tables_affected_summary` to classify the action as CREATED
    vs. RECREATED / TRUNCATED."""
    engine = get_data_engine()
    out: Dict[str, bool] = {}
    with engine.connect() as conn:
        for tbl in _AFFECTED_TABLES:
            try:
                v = conn.execute(text(
                    f"SELECT CASE WHEN OBJECT_ID('dbo.{tbl}','U') IS NULL "
                    f"THEN 0 ELSE 1 END"
                )).scalar()
                out[tbl] = bool(v)
            except Exception:
                out[tbl] = False
    return out


def tables_affected_summary(pre_existence: Dict[str, bool]
                            ) -> List[Dict[str, Any]]:
    """For each tracked table, count current rows and classify the action
    relative to its pre-run state.

    Action labels:
      CREATED   — table did not exist pre-run, exists now.
      RECREATED — existed before AND owned by a DROP/CREATE pattern.
      TRUNCATED — existed before AND owned by a TRUNCATE+INSERT pattern.
      MISSING   — doesn't exist post-run.
    """
    drop_create = {
        "ARS_LISTING", "ARS_LISTING_WORKING",
        "ARS_LISTED_OPT", "ARS_ALLOC_WORKING",
    }
    truncate_pattern = {
        "ARS_MSA_TOTAL", "ARS_MSA_GEN_ART", "ARS_MSA_VAR_ART",
    }

    engine = get_data_engine()
    out: List[Dict[str, Any]] = []
    with engine.connect() as conn:
        for tbl in _AFFECTED_TABLES:
            existed_before = bool(pre_existence.get(tbl, False))
            try:
                exists_now = bool(conn.execute(text(
                    f"SELECT CASE WHEN OBJECT_ID('dbo.{tbl}','U') IS NULL "
                    f"THEN 0 ELSE 1 END"
                )).scalar())
            except Exception:
                exists_now = False

            if not exists_now:
                out.append({"table": tbl, "action": "MISSING", "rows": 0})
                continue

            try:
                rows = int(conn.execute(text(
                    f"SELECT COUNT(*) FROM [{tbl}]"
                )).scalar() or 0)
            except Exception:
                rows = 0

            if not existed_before:
                action = "CREATED"
            elif tbl in drop_create:
                action = "RECREATED"
            elif tbl in truncate_pattern:
                action = "TRUNCATED"
            else:
                action = "UPSERTED"
            out.append({"table": tbl, "action": action, "rows": rows})
    return out


# ---------------------------------------------------------------------------
# Hold-tracking snapshot — snapshot ARS_NL_TBL_HOLD_TRACKING before Part 8.6
# writes it so that reject_parked() can restore the pre-run state.
# ---------------------------------------------------------------------------
_HOLD_SNAPSHOT_TABLE    = "ARS_NL_TBL_HOLD_TRACKING_SNAPSHOT"
_HOLD_SNAPSHOT_SESSIONS = "ARS_NL_TBL_HOLD_SNAPSHOT_SESSIONS"


def _ensure_hold_snapshot_tables(conn) -> None:
    """Create the two hold-snapshot helper tables if they don't exist."""
    conn.execute(text(f"""
        IF OBJECT_ID('{_HOLD_SNAPSHOT_TABLE}','U') IS NULL
        CREATE TABLE [{_HOLD_SNAPSHOT_TABLE}] (
            [SESSION_ID]       NVARCHAR(50)  NOT NULL,
            [WERKS]            NVARCHAR(50)  NOT NULL,
            [RDC]              NVARCHAR(20)  NULL,
            [MAJ_CAT]          NVARCHAR(200) NULL,
            [GEN_ART_NUMBER]   BIGINT        NULL,
            [CLR]              NVARCHAR(200) NULL,
            [VAR_ART]          BIGINT        NOT NULL,
            [SZ]               NVARCHAR(50)  NOT NULL,
            [OPT_STATUS]       NVARCHAR(10)  NULL,
            [LISTED_DATE]      DATETIME      NULL,
            [HOLD_QTY_INITIAL] FLOAT         NULL,
            [HOLD_REM]         FLOAT         NULL,
            [LAST_UPDATED]     DATETIME      NULL,
            [IS_CLOSED]        BIT           NULL,
            [CLOSED_DATE]      DATETIME      NULL,
            [ALLOC_TYPE]       NVARCHAR(10)  NOT NULL DEFAULT '',
            CONSTRAINT [PK_{_HOLD_SNAPSHOT_TABLE}]
                PRIMARY KEY CLUSTERED ([SESSION_ID], [WERKS], [VAR_ART], [SZ],
                                       [ALLOC_TYPE])
        )
    """))
    # Idempotent ALTER for older deployments that already have the snapshot
    # table without the RDC column.
    conn.execute(text(f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.columns
            WHERE object_id = OBJECT_ID('{_HOLD_SNAPSHOT_TABLE}')
              AND name = 'RDC'
        )
        ALTER TABLE [{_HOLD_SNAPSHOT_TABLE}] ADD [RDC] NVARCHAR(20) NULL
    """))
    # (2026-10-14) The snapshot mirrors the tracking table: RDC = the store's
    # own warehouse, SRC_RDC = the warehouse reserving the hold.
    conn.execute(text(f"""
        IF COL_LENGTH('dbo.{_HOLD_SNAPSHOT_TABLE}', 'SRC_RDC') IS NULL
            ALTER TABLE [{_HOLD_SNAPSHOT_TABLE}] ADD [SRC_RDC] NVARCHAR(20) NULL
    """))
    conn.execute(text("""
        IF COL_LENGTH('dbo.ARS_NL_TBL_HOLD_TRACKING', 'SRC_RDC') IS NULL
            ALTER TABLE [ARS_NL_TBL_HOLD_TRACKING] ADD [SRC_RDC] NVARCHAR(20) NULL
    """))
    # Idempotent ALTER for older deployments without the typed-pool column
    # (Fresh/GRT approve chain, Jul 2026). '' = legacy/untyped row.
    conn.execute(text(f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.columns
            WHERE object_id = OBJECT_ID('{_HOLD_SNAPSHOT_TABLE}')
              AND name = 'ALLOC_TYPE'
        )
        ALTER TABLE [{_HOLD_SNAPSHOT_TABLE}]
            ADD [ALLOC_TYPE] NVARCHAR(10) NOT NULL DEFAULT ''
    """))
    conn.execute(text(f"""
        IF OBJECT_ID('{_HOLD_SNAPSHOT_SESSIONS}','U') IS NULL
        CREATE TABLE [{_HOLD_SNAPSHOT_SESSIONS}] (
            [SESSION_ID]     NVARCHAR(50) NOT NULL,
            [SNAPSHOTTED_AT] DATETIME     NOT NULL DEFAULT GETDATE(),
            [ROW_COUNT]      INT          NOT NULL DEFAULT 0,
            CONSTRAINT [PK_{_HOLD_SNAPSHOT_SESSIONS}] PRIMARY KEY ([SESSION_ID])
        )
    """))
    conn.commit()


def snapshot_hold_tracking(session_id: str) -> None:
    """Snapshot ARS_NL_TBL_HOLD_TRACKING BEFORE Part 8.6 modifies it.

    A lightweight session-marker row is always inserted into
    ARS_NL_TBL_HOLD_SNAPSHOT_SESSIONS even when the tracking table is
    empty — this lets reject_parked() distinguish "snapshot was taken on
    an empty table" from "snapshot was never taken" and prevents it from
    accidentally deleting everything on old sessions.
    """
    engine = get_data_engine()
    try:
        with engine.connect() as conn:
            _ensure_hold_snapshot_tables(conn)
            # Idempotency — already snapshotted for this session?
            already = conn.execute(text(
                f"SELECT COUNT(*) FROM [{_HOLD_SNAPSHOT_SESSIONS}] WHERE SESSION_ID = :sid"
            ), {"sid": session_id}).scalar() or 0
            if already > 0:
                return
            # Snapshot all current rows.
            res = conn.execute(text(f"""
                INSERT INTO [{_HOLD_SNAPSHOT_TABLE}]
                    (SESSION_ID, WERKS, RDC, SRC_RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                     VAR_ART, SZ, OPT_STATUS, LISTED_DATE, HOLD_QTY_INITIAL,
                     HOLD_REM, LAST_UPDATED, IS_CLOSED, CLOSED_DATE, ALLOC_TYPE)
                SELECT :sid, WERKS, RDC, SRC_RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                       VAR_ART, SZ, OPT_STATUS, LISTED_DATE, HOLD_QTY_INITIAL,
                       HOLD_REM, LAST_UPDATED, IS_CLOSED, CLOSED_DATE,
                       ISNULL(ALLOC_TYPE, '')
                FROM [ARS_NL_TBL_HOLD_TRACKING]
            """), {"sid": session_id})
            row_count = int(res.rowcount or 0)
            # Session marker — always written so reject knows a snapshot exists.
            conn.execute(text(f"""
                INSERT INTO [{_HOLD_SNAPSHOT_SESSIONS}] (SESSION_ID, SNAPSHOTTED_AT, ROW_COUNT)
                VALUES (:sid, GETDATE(), :rc)
            """), {"sid": session_id, "rc": row_count})
            conn.commit()
            logger.info(
                f"[parked_history] hold tracking snapshot: "
                f"session={session_id} rows={row_count}"
            )
    except Exception as e:
        logger.warning(f"[parked_history] hold tracking snapshot failed for {session_id}: {e}")


def _apply_hold_tracking_from_history(conn, session_id: str) -> Dict[str, Any]:
    """Apply Step A + Step B hold-tracking changes for an approved listing.

    Mirrors the SQL that used to live in listing.py Part 8.6 (during
    generate), but moved here so the writes happen at APPROVE time —
    symmetric with PEND_ALC, which is also written on approve. Reads from
    ARS_ALLOC_HISTORY (post-promotion) filtered by SESSION_ID.

    Step A: RL/TBC alloc rows consumed existing hold → decrement HOLD_REM.
    Step B: TBL alloc rows created new hold → MERGE (insert / accumulate /
            re-open); RDC = the store's warehouse, SRC_RDC = the reserving one.

    Returns: {step_a_rows, step_b_rows, error}.
    """
    result: Dict[str, Any] = {"step_a_rows": 0, "step_b_rows": 0, "error": None}
    tmp_a = f"#hold_step_a_{uuid.uuid4().hex[:8]}"
    try:
        # STEP A — RL/TBC consumed warehouse hold.
        #
        # Typed pools (Jul 2026): the tracking key is now (WERKS, VAR_ART,
        # SZ, ALLOC_TYPE), so a 3-part key can carry BOTH a legacy row
        # (ALLOC_TYPE='') and a typed row ('FRESH'/'GRT'). The consumed
        # FROM_HOLD_QTY of a typed run drains LEGACY-FIRST: pass 1
        # decrements the '' row up to the consumed qty; pass 2 applies the
        # remainder (consumed − legacy absorbed) to the run-type row.
        # One session = one type, so MAX(ALLOC_TYPE) per key is safe.
        #
        # Stage consumed qty + the legacy row's open HOLD_REM per key so
        # the two set-based UPDATEs share consistent remainder math.
        # NB: CREATE TABLE must be a separate, parameterless execute —
        # a parameterised SELECT INTO runs under sp_prepexec and its
        # #temp table is dropped when that inner scope exits.
        conn.execute(text(f"""
            CREATE TABLE {tmp_a} (
                [WERKS]         NVARCHAR(50) COLLATE DATABASE_DEFAULT NULL,
                [VAR_ART]       BIGINT       NULL,
                [SZ]            NVARCHAR(50) COLLATE DATABASE_DEFAULT NULL,
                [ALLOC_TYPE]    NVARCHAR(10) COLLATE DATABASE_DEFAULT NULL,
                [from_hold_qty] FLOAT        NULL,
                [legacy_open]   FLOAT        NULL
            )
        """))
        conn.execute(text(f"""
            INSERT INTO {tmp_a}
                ([WERKS], [VAR_ART], [SZ], [ALLOC_TYPE],
                 [from_hold_qty], [legacy_open])
            SELECT R.[WERKS], R.[VAR_ART], R.[SZ], R.[ALLOC_TYPE],
                   R.from_hold_qty,
                   CAST(ISNULL(L.[HOLD_REM], 0) AS FLOAT) AS legacy_open
            FROM (
                SELECT A.[WERKS],
                       TRY_CAST(A.[VAR_ART] AS BIGINT) AS VAR_ART,
                       A.[SZ],
                       ISNULL(MAX(A.[ALLOC_TYPE]), '') AS ALLOC_TYPE,
                       SUM(ISNULL(TRY_CAST(A.[FROM_HOLD_QTY] AS FLOAT), 0)) AS from_hold_qty
                FROM [ARS_ALLOC_HISTORY] A
                WHERE A.[SESSION_ID] = :sid
                  AND A.[OPT_TYPE] IN ('RL', 'TBC')
                  AND ISNULL(TRY_CAST(A.[FROM_HOLD_QTY] AS FLOAT), 0) > 0
                GROUP BY A.[WERKS], TRY_CAST(A.[VAR_ART] AS BIGINT), A.[SZ]
            ) R
            LEFT JOIN [ARS_NL_TBL_HOLD_TRACKING] L
                ON  L.[WERKS]   = R.[WERKS]
                AND L.[VAR_ART] = R.[VAR_ART]
                AND L.[SZ]      = R.[SZ]
                AND ISNULL(L.[ALLOC_TYPE], '') = ''
                AND L.[IS_CLOSED] = 0
        """), {"sid": session_id})

        # Pass 1 — drain the legacy ('') row up to the consumed qty.
        r_a1 = conn.execute(text(f"""
            UPDATE T SET
                T.[HOLD_REM] = CASE
                    WHEN T.[HOLD_REM] - R.from_hold_qty <= 0 THEN 0
                    ELSE T.[HOLD_REM] - R.from_hold_qty
                END,
                T.[IS_CLOSED] = CASE
                    WHEN T.[HOLD_REM] - R.from_hold_qty <= 0 THEN 1
                    ELSE 0
                END,
                T.[CLOSED_DATE] = CASE
                    WHEN T.[HOLD_REM] - R.from_hold_qty <= 0 THEN GETDATE()
                    ELSE NULL
                END,
                T.[LAST_UPDATED] = GETDATE()
            FROM [ARS_NL_TBL_HOLD_TRACKING] T
            INNER JOIN {tmp_a} R
                ON  T.[WERKS]   = R.[WERKS]
                AND T.[VAR_ART] = R.[VAR_ART]
                AND T.[SZ]      = R.[SZ]
                AND ISNULL(T.[ALLOC_TYPE], '') = ''
            WHERE T.[IS_CLOSED] = 0
        """))

        # Pass 2 — apply the remainder (consumed − legacy absorbed) to the
        # typed row of the run's own type. Skipped entirely for legacy runs
        # (ALLOC_TYPE='') — pass 1 already handled those rows.
        r_a2 = conn.execute(text(f"""
            UPDATE T SET
                T.[HOLD_REM] = CASE
                    WHEN T.[HOLD_REM] - R.rem_qty <= 0 THEN 0
                    ELSE T.[HOLD_REM] - R.rem_qty
                END,
                T.[IS_CLOSED] = CASE
                    WHEN T.[HOLD_REM] - R.rem_qty <= 0 THEN 1
                    ELSE 0
                END,
                T.[CLOSED_DATE] = CASE
                    WHEN T.[HOLD_REM] - R.rem_qty <= 0 THEN GETDATE()
                    ELSE NULL
                END,
                T.[LAST_UPDATED] = GETDATE()
            FROM [ARS_NL_TBL_HOLD_TRACKING] T
            INNER JOIN (
                SELECT [WERKS], [VAR_ART], [SZ], [ALLOC_TYPE],
                       CASE WHEN from_hold_qty - legacy_open > 0
                            THEN from_hold_qty - legacy_open
                            ELSE 0 END AS rem_qty
                FROM {tmp_a}
                WHERE [ALLOC_TYPE] <> ''
            ) R
                ON  T.[WERKS]   = R.[WERKS]
                AND T.[VAR_ART] = R.[VAR_ART]
                AND T.[SZ]      = R.[SZ]
                AND ISNULL(T.[ALLOC_TYPE], '') = R.[ALLOC_TYPE]
            WHERE T.[IS_CLOSED] = 0
              AND R.rem_qty > 0
        """))
        result["step_a_rows"] = int(r_a1.rowcount or 0) + int(r_a2.rowcount or 0)

        # STEP B — TBL created a new warehouse hold.
        #
        # RDC     = the store's own warehouse (store master).
        # SRC_RDC = the warehouse PHYSICALLY RESERVING the hold — what MSA
        #           deducts HOLD_QTY from. Resolved like write_pend_alc:
        #           split rows that carry the hold (history, else the parked
        #           copy), then ARS_ALLOC_HISTORY.SRC_RDC unless 'MULTI', then
        #           the RDC the run allocated from, then the store master.
        # BR-RDC-12 guarantees a hold is never split, so MAX() over the split
        # rows that carry a hold yields one warehouse per (WERKS, VAR_ART, SZ)
        # and the tracker's primary key still holds.
        split_parts = []
        has_split_hist = _table_exists(conn, "ARS_ALLOC_RDC_SPLIT_HISTORY")
        if has_split_hist:
            split_parts.append(
                "SELECT [WERKS], [VAR_ART], [SZ], [SRC_RDC], [HOLD_QTY] "
                "FROM [ARS_ALLOC_RDC_SPLIT_HISTORY] WHERE [SESSION_ID] = :sid")
        if _table_exists(conn, "ARS_ALLOC_RDC_SPLIT_PARKED"):
            guard = (" AND NOT EXISTS (SELECT 1 FROM [ARS_ALLOC_RDC_SPLIT_HISTORY] X "
                     "WHERE X.[SESSION_ID] = :sid)") if has_split_hist else ""
            split_parts.append(
                "SELECT [WERKS], [VAR_ART], [SZ], [SRC_RDC], [HOLD_QTY] "
                f"FROM [ARS_ALLOC_RDC_SPLIT_PARKED] WHERE [SESSION_ID] = :sid{guard}")
        hold_src_join = ""
        if split_parts:
            hold_src_join = f"""
                LEFT JOIN ({' UNION ALL '.join(split_parts)}) SPL
                    ON  SPL.[WERKS]   = A.[WERKS]
                    AND SPL.[VAR_ART] = TRY_CAST(A.[VAR_ART] AS BIGINT)
                    AND SPL.[SZ]      = A.[SZ]
                    AND ISNULL(SPL.[HOLD_QTY],0) > 0"""
        has_hist_src = bool(conn.execute(text(
            "SELECT CASE WHEN COL_LENGTH('dbo.ARS_ALLOC_HISTORY','SRC_RDC') "
            "IS NULL THEN 0 ELSE 1 END")).scalar())
        src_parts = []
        if split_parts:
            src_parts.append("MAX(NULLIF(SPL.[SRC_RDC],''))")
        if has_hist_src:
            src_parts.append("MAX(NULLIF(NULLIF(A.[SRC_RDC],''),'MULTI'))")
        src_parts += ["MAX(NULLIF(A.[RDC],''))", "MAX(SM.[RDC])"]
        src_expr = f"COALESCE({', '.join(src_parts)})"

        # On MATCHED, a hold that is still open keeps the warehouse it is
        # reserved at: one tracker row can name only one warehouse, and its
        # existing pieces are physically there. A closed row being re-opened
        # takes this session's warehouse. Right-hand T.* values in SET are the
        # pre-update ones, so rows written before SRC_RDC existed (warehouse
        # in RDC) keep that warehouse as their SRC_RDC.
        r_b = conn.execute(text(f"""
            MERGE [ARS_NL_TBL_HOLD_TRACKING] AS T
            USING (
                SELECT A.[WERKS],
                       COALESCE(MAX(SM.[RDC]), MAX(NULLIF(A.[RDC],'')), A.[WERKS]) AS RDC,
                       {src_expr} AS SRC_RDC,
                       A.[MAJ_CAT], A.[GEN_ART_NUMBER], A.[CLR],
                       TRY_CAST(A.[VAR_ART] AS BIGINT) AS VAR_ART,
                       A.[SZ],
                       ISNULL(MAX(A.[ALLOC_TYPE]), '') AS ALLOC_TYPE,
                       SUM(ISNULL(TRY_CAST(A.[HOLD_QTY] AS FLOAT), 0)) AS hold_qty
                FROM [ARS_ALLOC_HISTORY] A
                LEFT JOIN [Master_ALC_INPUT_ST_MASTER] SM
                    ON SM.[ST_CD] = A.[WERKS]
                {hold_src_join}
                WHERE A.[SESSION_ID] = :sid
                  AND A.[OPT_TYPE] = 'TBL'
                  AND ISNULL(TRY_CAST(A.[HOLD_QTY] AS FLOAT), 0) > 0
                GROUP BY A.[WERKS], A.[MAJ_CAT], A.[GEN_ART_NUMBER], A.[CLR],
                         TRY_CAST(A.[VAR_ART] AS BIGINT), A.[SZ]
            ) AS R
                ON T.[WERKS]   = R.[WERKS]
               AND T.[VAR_ART] = R.[VAR_ART]
               AND T.[SZ]      = R.[SZ]
               AND ISNULL(T.[ALLOC_TYPE], '') = ISNULL(R.[ALLOC_TYPE], '')
            WHEN MATCHED THEN
                UPDATE SET
                    T.[RDC] = ISNULL(R.[RDC], T.[RDC]),
                    T.[SRC_RDC] = CASE
                        WHEN T.[IS_CLOSED] = 0 AND ISNULL(T.[HOLD_REM], 0) > 0
                             AND COALESCE(NULLIF(T.[SRC_RDC],''), NULLIF(T.[RDC],'')) IS NOT NULL
                        THEN COALESCE(NULLIF(T.[SRC_RDC],''), T.[RDC])
                        ELSE R.[SRC_RDC]
                    END,
                    T.[HOLD_QTY_INITIAL] = CASE
                        WHEN T.[IS_CLOSED] = 1 THEN R.hold_qty
                        ELSE T.[HOLD_QTY_INITIAL] + R.hold_qty
                    END,
                    T.[HOLD_REM] = CASE
                        WHEN T.[IS_CLOSED] = 1 THEN R.hold_qty
                        ELSE T.[HOLD_REM] + R.hold_qty
                    END,
                    T.[IS_CLOSED]        = 0,
                    T.[CLOSED_DATE]      = NULL,
                    T.[LAST_UPDATED]     = GETDATE()
            WHEN NOT MATCHED THEN
                INSERT (
                    [WERKS], [RDC], [SRC_RDC],
                    [MAJ_CAT], [GEN_ART_NUMBER], [CLR],
                    [VAR_ART], [SZ], [OPT_STATUS],
                    [LISTED_DATE], [HOLD_QTY_INITIAL], [HOLD_REM],
                    [LAST_UPDATED], [IS_CLOSED], [ALLOC_TYPE]
                )
                VALUES (
                    R.[WERKS], R.[RDC], R.[SRC_RDC],
                    R.[MAJ_CAT], R.[GEN_ART_NUMBER], R.[CLR],
                    R.[VAR_ART], R.[SZ], 'TBL',
                    GETDATE(), R.hold_qty, R.hold_qty,
                    GETDATE(), 0, ISNULL(R.[ALLOC_TYPE], '')
                );
        """), {"sid": session_id})
        result["step_b_rows"] = int(r_b.rowcount or 0)

        conn.commit()
        logger.info(
            f"[hold] hold-tracking applied from history session={session_id}: "
            f"step_a_rows={result['step_a_rows']} step_b_rows={result['step_b_rows']}"
        )
    except Exception as e:
        result["error"] = str(e)
        logger.warning(f"[hold] _apply_hold_tracking_from_history failed: {e}")
        try: conn.rollback()
        except Exception: pass
    finally:
        try:
            conn.execute(text(
                f"IF OBJECT_ID('tempdb..{tmp_a}') IS NOT NULL DROP TABLE {tmp_a}"
            ))
        except Exception:
            pass
    return result


def _revert_hold_tracking(conn, session_id: str) -> Dict[str, Any]:
    """Inside an existing connection: restore ARS_NL_TBL_HOLD_TRACKING to
    its pre-run state using the snapshot for `session_id`.

    Returns {reverted: bool, deleted_new: int, restored: int, error: str|None}.
    """
    result: Dict[str, Any] = {"reverted": False, "deleted_new": 0, "restored": 0, "error": None}
    try:
        # Only revert if a snapshot was actually taken for this session.
        snapped = conn.execute(text(
            f"SELECT COUNT(*) FROM [{_HOLD_SNAPSHOT_SESSIONS}] WHERE SESSION_ID = :sid"
        ), {"sid": session_id}).scalar() or 0
        if snapped == 0:
            # No snapshot — this session predates the feature; don't touch the table.
            return result

        # 1. Delete rows inserted by this run (present in live table but NOT
        # in snapshot). Scoped to (WERKS, VAR_ART, SZ) keys actually touched
        # by this session — without this scope, a scoped snapshot (May 2026
        # change) would cause this DELETE to wipe every row not in the
        # snapshot's session, including rows that pre-existed and were
        # never touched by this session. We resolve the touched keys from
        # ARS_ALLOC_HISTORY for this session (matches the symmetric scope
        # used by approve_parked's snapshot INSERT).
        r_del = conn.execute(text(f"""
            ;WITH touched AS (
                SELECT DISTINCT
                       A.[WERKS],
                       TRY_CAST(A.[VAR_ART] AS BIGINT) AS VAR_ART,
                       A.[SZ]
                FROM [ARS_ALLOC_HISTORY] A
                WHERE A.[SESSION_ID] = :sid
                  AND A.[OPT_TYPE] IN ('RL','TBC','TBL','NL')
            )
            DELETE T FROM [ARS_NL_TBL_HOLD_TRACKING] T
            INNER JOIN touched K
                ON  K.WERKS   = T.WERKS
                AND K.VAR_ART = T.VAR_ART
                AND K.SZ      = T.SZ
            WHERE NOT EXISTS (
                SELECT 1 FROM [{_HOLD_SNAPSHOT_TABLE}] S
                WHERE S.SESSION_ID = :sid
                  AND S.WERKS   = T.WERKS
                  AND S.VAR_ART = T.VAR_ART
                  AND S.SZ      = T.SZ
                  AND S.ALLOC_TYPE = ISNULL(T.ALLOC_TYPE, '')
            )
        """), {"sid": session_id})
        result["deleted_new"] = int(r_del.rowcount or 0)

        # 2. Restore rows that existed before the run to their snapshot values.
        r_upd = conn.execute(text(f"""
            UPDATE T SET
                T.[RDC]              = S.[RDC],
                T.[SRC_RDC]          = S.[SRC_RDC],
                T.[MAJ_CAT]          = S.[MAJ_CAT],
                T.[GEN_ART_NUMBER]   = S.[GEN_ART_NUMBER],
                T.[CLR]              = S.[CLR],
                T.[OPT_STATUS]       = S.[OPT_STATUS],
                T.[LISTED_DATE]      = S.[LISTED_DATE],
                T.[HOLD_QTY_INITIAL] = S.[HOLD_QTY_INITIAL],
                T.[HOLD_REM]         = S.[HOLD_REM],
                T.[LAST_UPDATED]     = S.[LAST_UPDATED],
                T.[IS_CLOSED]        = S.[IS_CLOSED],
                T.[CLOSED_DATE]      = S.[CLOSED_DATE]
            FROM [ARS_NL_TBL_HOLD_TRACKING] T
            INNER JOIN [{_HOLD_SNAPSHOT_TABLE}] S
                ON S.WERKS   = T.WERKS
               AND S.VAR_ART = T.VAR_ART
               AND S.SZ      = T.SZ
               AND S.ALLOC_TYPE = ISNULL(T.ALLOC_TYPE, '')
            WHERE S.SESSION_ID = :sid
        """), {"sid": session_id})
        result["restored"] = int(r_upd.rowcount or 0)

        # 3. Clean up this session's snapshot rows.
        conn.execute(text(
            f"DELETE FROM [{_HOLD_SNAPSHOT_TABLE}] WHERE SESSION_ID = :sid"
        ), {"sid": session_id})
        conn.execute(text(
            f"DELETE FROM [{_HOLD_SNAPSHOT_SESSIONS}] WHERE SESSION_ID = :sid"
        ), {"sid": session_id})

        result["reverted"] = True
        logger.info(
            f"[parked_history] hold tracking reverted: session={session_id} "
            f"deleted_new={result['deleted_new']} restored={result['restored']}"
        )
    except Exception as e:
        result["error"] = str(e)
        logger.warning(f"[parked_history] hold tracking revert failed for {session_id}: {e}")
    return result


# ---------------------------------------------------------------------------
# Helper for /listing/generate concurrency guard
# ---------------------------------------------------------------------------
def has_running_session() -> bool:
    """True if any ARS_LISTING_SESSIONS row is still STATUS='RUNNING'."""
    engine = get_data_engine()
    try:
        with engine.connect() as conn:
            v = conn.execute(text(
                f"SELECT COUNT(*) FROM {SESSIONS_TABLE} "
                f"WHERE STATUS = 'RUNNING'"
            )).scalar() or 0
            return int(v) > 0
    except Exception:
        return False


def has_pending_parked() -> bool:
    """True if any session is parked and awaiting approve/reject.

    Blocks new /listing/generate runs until the user resolves the pending
    parked session — only one parked session at a time is allowed.

    Queries ARS_ALLOC_PARKED (the actual parked-rows table) so the check
    stays consistent with list_parked_runs() and is cleared correctly after
    reject_parked() deletes those rows.
    """
    alloc_p = _get_target("alloc")["parked"]  # ARS_ALLOC_PARKED
    engine = get_data_engine()
    try:
        with engine.connect() as conn:
            v = conn.execute(text(
                f"SELECT COUNT(*) FROM {alloc_p} WHERE PARK_STATUS = 'PARKED'"
            )).scalar() or 0
            return int(v) > 0
    except Exception:
        return False
