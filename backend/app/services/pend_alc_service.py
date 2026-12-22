"""
pend_alc_service.py
Manages the ARS_PEND_ALC table — tracks allocation quantities that are
approved but not yet Delivery-Order'd in SAP.

Lifecycle:
    approve_parked         → write_pend_alc         → PENDING rows (IS_CLOSED=0)
    Manual upload          → write_manual_pend_alc  → PENDING rows (SOURCE=MANUAL)
    BDC scheduled export   → stamp_bdc_qty          → BDC_QTY updated per row
    SAP DO upload back     → apply_do_deductions    → DO_QTY incremented; IS_CLOSED=1 when fully covered
    After PEND_ALC INSERTs → apply_pend_alc_delta(+1)  → MSA FNL_Q/PEND_QTY adjusted by SRC_RDC
                              (approve + manual upload. NOT after DO updates — STK_QTY in MSA is a
                              daily snapshot, refreshed by the next full MSA run.)
    MSA run                → _load_ars_pending      → PEND_QTY deducted from available stock

Table grain: (SESSION_ID, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOC_MODE)
  — one row per approved-session × dispatch-warehouse × destination-store × variant-article × alloc-mode
  RDC     = the destination store's own warehouse (Master_ALC_INPUT_ST_MASTER.RDC
            for ST_CD); descriptive only
  SRC_RDC = the warehouse the qty is dispatched FROM. MSA deduction, BDC
            VENDOR / allocation number, the open-BDC lock, DO matching and
            adhoc close all key on it — always via src_rdc_sql()
  ST_CD   = destination store (WERKS in ARS_ALLOC_HISTORY)
ARS_BDC_HISTORY carries the same RDC / SRC_RDC pair.

PEND_QTY = ALLOC_QTY − DO_QTY  (persisted computed column)
BDC_QTY  = cumulative qty included in BDC files sent to SAP (audit only, not used by MSA)
"""
from __future__ import annotations

import datetime
import io
import uuid
from typing import Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.utils.step_timer import StepTimer
from app.services.pend_types import (ALL_TYPES, FA_CONS_TYPES, TYPES_TEXT, clothing_sql, fa_cons_session,
                                     require_fa_cons_allowed)


# Module-level latch flipped on by prewarm_pend_alc_tables(engine) at startup.
# Once True, ensure_*_table() short-circuits — schema/DDL work no longer runs
# inside user transactions, so /pend-alc/bdc-generate never takes a Sch-M
# lock during the hot path (which is what was blocking other sessions during
# "Generate BDC").
_TABLES_PREWARMED = False


def prewarm_pend_alc_tables(engine) -> None:
    """Run every ensure_*_table once at startup on a dedicated connection, then
    flip _TABLES_PREWARMED so per-request callers skip the DDL/INFORMATION_SCHEMA
    round-trips entirely.

    Call this from main.py's lifespan startup after enable_rcsi().
    """
    global _TABLES_PREWARMED
    # Reset latch so the ensure_* calls below actually run (they early-return
    # when _TABLES_PREWARMED is True).
    was_warm = _TABLES_PREWARMED
    _TABLES_PREWARMED = False
    try:
        with engine.connect() as conn:
            ensure_pend_alc_table(conn)
            ensure_bdc_history_table(conn)
            ensure_operations_table(conn)
        _TABLES_PREWARMED = True
        logger.info("[pend_alc] tables prewarmed — hot-path DDL disabled")
    except Exception as e:
        _TABLES_PREWARMED = was_warm
        logger.warning(f"[pend_alc] prewarm failed (will fall back to per-request ensure): {e}")


PEND_ALC_TABLE = "ARS_PEND_ALC"


# ── RDC vs SRC_RDC (2026-10-14) ──────────────────────────────────────────
# RDC is the store's own warehouse; SRC_RDC is the warehouse that ships.
# Every query that matches, groups or deducts by warehouse goes through this
# expression, on ARS_PEND_ALC and ARS_BDC_HISTORY alike, so no reader can
# drift onto the store's warehouse again (that drift is what put 7,653 of
# 12,730 pcs of session 20261003_130926_698 on the wrong pool).
#
# The fallback covers rows written before SRC_RDC existed, or by a server
# still running the old code: on those rows RDC held the dispatch warehouse
# (the 2026-10-05 contract), so falling back to it is exact.
def src_rdc_sql(alias: Optional[str] = None) -> str:
    """SQL for a row's dispatch warehouse. `alias` is a table alias or name."""
    p = f"{alias}." if alias else ""
    return f"COALESCE(NULLIF({p}[SRC_RDC], ''), {p}[RDC])"


_DDL = f"""
IF OBJECT_ID('dbo.{PEND_ALC_TABLE}','U') IS NULL
CREATE TABLE dbo.{PEND_ALC_TABLE} (
    ID             BIGINT IDENTITY(1,1),
    SESSION_ID     NVARCHAR(50)   NOT NULL,
    RDC            NVARCHAR(20)   NOT NULL,
    SRC_RDC        NVARCHAR(20)   NULL,
    ST_CD          NVARCHAR(20)   NULL,
    ARTICLE_NUMBER NVARCHAR(30)   NOT NULL,
    MAJ_CAT        NVARCHAR(50)   NULL,
    GEN_ART_NUMBER NVARCHAR(30)   NULL,
    CLR            NVARCHAR(20)   NULL,
    ALLOC_MODE     NVARCHAR(10)   NOT NULL DEFAULT 'AUTO',
    SOURCE         NVARCHAR(20)   NOT NULL DEFAULT 'AUTO',
    ALLOC_TYPE     NVARCHAR(10)   NULL,
    ALLOC_QTY      FLOAT          NOT NULL DEFAULT 0,
    BDC_QTY        FLOAT          NOT NULL DEFAULT 0,
    DO_QTY         FLOAT          NOT NULL DEFAULT 0,
    PEND_QTY       AS (ALLOC_QTY - DO_QTY) PERSISTED,
    APPROVED_AT    DATETIME       NOT NULL DEFAULT GETDATE(),
    LAST_BDC_AT    DATETIME       NULL,
    DO_NUMBER      NVARCHAR(100)  NULL,
    DO_UPLOADED_AT DATETIME       NULL,
    LAST_DO_AT     DATETIME       NULL,
    IS_CLOSED      BIT            NOT NULL DEFAULT 0,
    REMARKS        NVARCHAR(500)  NULL,
    CONSTRAINT PK_ARS_PEND_ALC PRIMARY KEY (ID)
)
"""

_INDEXES = [
    ("IX_ARS_PEND_ALC_lookup",
     f"ON dbo.{PEND_ALC_TABLE} (RDC, ARTICLE_NUMBER, IS_CLOSED)"),
    ("IX_ARS_PEND_ALC_session",
     f"ON dbo.{PEND_ALC_TABLE} (SESSION_ID)"),
    ("IX_ARS_PEND_ALC_mode",
     f"ON dbo.{PEND_ALC_TABLE} (ALLOC_MODE, IS_CLOSED)"),
    ("IX_ARS_PEND_ALC_source",
     f"ON dbo.{PEND_ALC_TABLE} (SOURCE, IS_CLOSED)"),
    # Covering index for /pend-alc/bdc-generate aggregation + stamp_bdc_qty
    # JOIN. The aggregation walks (RDC, ST_CD, ARTICLE) for IS_CLOSED=0 and
    # only needs PEND_QTY, BDC_QTY, MAJ_CAT — so a covering index turns the
    # full scan into a seek and removes the table-lock escalation risk.
    ("IX_ARS_PEND_ALC_bdc_lookup",
     f"ON dbo.{PEND_ALC_TABLE} (IS_CLOSED, RDC, ST_CD, ARTICLE_NUMBER) "
     f"INCLUDE (PEND_QTY, BDC_QTY, MAJ_CAT, LAST_BDC_AT)"),
    # Open-row index for the SRC_RDC readers (MSA sums, BDC generate, DO
    # FIFO). They filter IS_CLOSED = 0 and read src_rdc_sql(), so the seek is
    # on IS_CLOSED and every column they touch is included. Built by
    # scripts/041_src_rdc_concept.py on large tables; listed here so a fresh
    # install gets it too.
    ("IX_ARS_PEND_ALC_open_src",
     f"ON dbo.{PEND_ALC_TABLE} (IS_CLOSED, SRC_RDC, ST_CD, ARTICLE_NUMBER) "
     f"INCLUDE (RDC, ALLOC_QTY, DO_QTY, PEND_QTY, BDC_QTY, MAJ_CAT, "
     f"GEN_ART_NUMBER, CLR, ALLOC_TYPE, LAST_BDC_AT, APPROVED_AT)"),
]

# ---------------------------------------------------------------------------
# ARS_BDC_HISTORY — audit trail of every BDC generation event
# Each row = one (SRC_RDC, ST_CD, ARTICLE) line within a BDC file send.
# SRC_RDC is the dispatch warehouse (the file's VENDOR); RDC is the receiving
# store's own warehouse. Rows written before 2026-10-14 have SRC_RDC NULL and
# RDC = VENDOR, which src_rdc_sql() resolves correctly.
# Tracks: qty sent, allocation no, qty received via DO, current status.
# Used to answer "show me every BDC ever sent for this store/article and
# how much SAP confirmed".
# ---------------------------------------------------------------------------
BDC_HISTORY_TABLE = "ARS_BDC_HISTORY"

_BDC_HISTORY_DDL = f"""
IF OBJECT_ID('dbo.{BDC_HISTORY_TABLE}','U') IS NULL
CREATE TABLE dbo.{BDC_HISTORY_TABLE} (
    ID                BIGINT IDENTITY(1,1),
    BDC_DATE          DATETIME       NOT NULL DEFAULT GETDATE(),
    ALLOCATION_NUMBER NVARCHAR(50)   NOT NULL,
    RDC               NVARCHAR(20)   NOT NULL,
    SRC_RDC           NVARCHAR(20)   NULL,
    ST_CD             NVARCHAR(20)   NULL,
    ARTICLE_NUMBER    NVARCHAR(30)   NOT NULL,
    MAJ_CAT           NVARCHAR(50)   NULL,
    BDC_QTY           FLOAT          NOT NULL DEFAULT 0,
    DO_RECEIVED       FLOAT          NOT NULL DEFAULT 0,
    STATUS            NVARCHAR(20)   NOT NULL DEFAULT 'OPEN',
    LAST_DO_AT        DATETIME       NULL,
    CREATED_BY        NVARCHAR(100)  NULL,
    CONSTRAINT PK_ARS_BDC_HISTORY PRIMARY KEY (ID)
)
"""

_BDC_HISTORY_INDEXES = [
    ("IX_ARS_BDC_HISTORY_alloc",
     f"ON dbo.{BDC_HISTORY_TABLE} (ALLOCATION_NUMBER)"),
    ("IX_ARS_BDC_HISTORY_lookup",
     f"ON dbo.{BDC_HISTORY_TABLE} (RDC, ST_CD, ARTICLE_NUMBER)"),
    ("IX_ARS_BDC_HISTORY_status",
     f"ON dbo.{BDC_HISTORY_TABLE} (STATUS, BDC_DATE)"),
    # The pend↔history matches compare src_rdc_sql() on both sides, which
    # cannot seek on a leading RDC; this one seeks on store + article and
    # resolves the warehouse from the included columns.
    ("IX_ARS_BDC_HISTORY_store_art",
     f"ON dbo.{BDC_HISTORY_TABLE} (ARTICLE_NUMBER, ST_CD) "
     f"INCLUDE (SRC_RDC, RDC, STATUS, BDC_QTY, DO_RECEIVED, BDC_DATE)"),
]


def ensure_bdc_history_table(conn) -> None:
    """Idempotent: create ARS_BDC_HISTORY if missing + ensure indexes."""
    if _TABLES_PREWARMED:
        return  # hot-path skip — startup already verified the schema
    conn.execute(text(_BDC_HISTORY_DDL))
    # SRC_RDC on tables that predate 2026-10-14. Nullable, so the ALTER is
    # metadata-only; scripts/041_src_rdc_concept.py backfills it.
    conn.execute(text(f"""
        IF COL_LENGTH('dbo.{BDC_HISTORY_TABLE}', 'SRC_RDC') IS NULL
            ALTER TABLE dbo.{BDC_HISTORY_TABLE} ADD [SRC_RDC] NVARCHAR(20) NULL
    """))
    for idx_name, idx_def in _BDC_HISTORY_INDEXES:
        conn.execute(text(f"""
            IF NOT EXISTS (
                SELECT 1 FROM sys.indexes
                WHERE name = '{idx_name}'
                  AND object_id = OBJECT_ID('dbo.{BDC_HISTORY_TABLE}')
            )
            CREATE INDEX {idx_name} {idx_def}
        """))
    conn.commit()


# ---------------------------------------------------------------------------
# ARS_PEND_ALC_OPERATIONS — audit log for soft-revert support.
# Every write to ARS_PEND_ALC (BDC stamp, DO upload, manual upload) creates
# one row here with a JSON payload describing the exact deltas. A revert
# replays the deltas in reverse without touching the operation row itself —
# the row's REVERTED_AT field is set so the audit trail is preserved.
# ---------------------------------------------------------------------------
OPERATIONS_TABLE = "ARS_PEND_ALC_OPERATIONS"

_OPERATIONS_DDL = f"""
IF OBJECT_ID('dbo.{OPERATIONS_TABLE}','U') IS NULL
CREATE TABLE dbo.{OPERATIONS_TABLE} (
    OP_ID         BIGINT IDENTITY(1,1),
    OP_TYPE       NVARCHAR(20)   NOT NULL,   -- 'BDC' / 'DO' / 'MANUAL' / 'APPROVE'
    OP_KEY        NVARCHAR(100)  NOT NULL,   -- ALLOCATION_NUMBER / SESSION_ID / DO batch UUID
    OP_DATE       DATETIME       NOT NULL DEFAULT GETDATE(),
    CREATED_BY    NVARCHAR(100)  NULL,
    SUMMARY       NVARCHAR(500)  NULL,       -- one-line human description for the UI
    ROWS_AFFECTED INT            NOT NULL DEFAULT 0,
    QTY_TOTAL     FLOAT          NOT NULL DEFAULT 0,
    PAYLOAD       NVARCHAR(MAX)  NOT NULL,   -- JSON deltas needed to revert
    REVERTED_AT   DATETIME       NULL,
    REVERTED_BY   NVARCHAR(100)  NULL,
    REVERT_NOTE   NVARCHAR(500)  NULL,
    CONSTRAINT PK_ARS_PEND_ALC_OPERATIONS PRIMARY KEY (OP_ID)
)
"""

_OPERATIONS_INDEXES = [
    ("IX_ARS_PEND_ALC_OPS_type_date",
     f"ON dbo.{OPERATIONS_TABLE} (OP_TYPE, OP_DATE DESC)"),
    ("IX_ARS_PEND_ALC_OPS_key",
     f"ON dbo.{OPERATIONS_TABLE} (OP_KEY)"),
    ("IX_ARS_PEND_ALC_OPS_active",
     f"ON dbo.{OPERATIONS_TABLE} (REVERTED_AT) WHERE REVERTED_AT IS NULL"),
]


def ensure_operations_table(conn) -> None:
    """Idempotent: create ARS_PEND_ALC_OPERATIONS + indexes."""
    if _TABLES_PREWARMED:
        return  # hot-path skip — startup already verified the schema
    conn.execute(text(_OPERATIONS_DDL))
    for idx_name, idx_def in _OPERATIONS_INDEXES:
        conn.execute(text(f"""
            IF NOT EXISTS (
                SELECT 1 FROM sys.indexes
                WHERE name = '{idx_name}'
                  AND object_id = OBJECT_ID('dbo.{OPERATIONS_TABLE}')
            )
            CREATE INDEX {idx_name} {idx_def}
        """))
    conn.commit()


def log_operation(
    conn, op_type: str, op_key: str, payload: Dict,
    summary: str = "", rows_affected: int = 0, qty_total: float = 0,
    created_by: Optional[str] = None,
) -> int:
    """Insert one operation row + return OP_ID. Caller must commit."""
    import json as _json
    ensure_operations_table(conn)
    res = conn.execute(text(f"""
        INSERT INTO {OPERATIONS_TABLE}
            (OP_TYPE, OP_KEY, CREATED_BY, SUMMARY,
             ROWS_AFFECTED, QTY_TOTAL, PAYLOAD)
        OUTPUT INSERTED.OP_ID
        VALUES (:t, :k, :by, :s, :n, :q, :p)
    """), {
        "t":  op_type, "k": str(op_key)[:100], "by": created_by,
        "s":  (summary or "")[:500],
        "n":  int(rows_affected or 0),
        "q":  float(qty_total or 0),
        "p":  _json.dumps(payload, default=str),
    })
    op_id = res.scalar()
    conn.commit()
    return int(op_id)


def log_operation_upsert(
    conn, op_type: str, op_key: str, payload: Dict,
    summary: str = "", rows_affected: int = 0, qty_total: float = 0,
    created_by: Optional[str] = None, is_first: bool = True,
    merge_payload_lists: Optional[List[str]] = None,
) -> int:
    """Multi-chunk-aware variant of log_operation.

    - is_first=True  → INSERT a brand-new ops_log row (chunk 1 of an upload).
    - is_first=False → UPDATE the existing row identified by (op_type, op_key),
      accumulating rows_affected and qty_total. Used for chunks 2..N so the
      whole upload appears as ONE entry in the ops log.

    merge_payload_lists: list of payload field names whose values are lists
      that should be APPENDED to the chunk-1 payload (read-modify-write).
      Used for DO uploads where pend_updates / history_updates accumulate
      across chunks and must all be present for revert to work end-to-end.
      Omit (or pass None) for callers like manual-upload that revert via
      a SESSION_ID query and don't need the per-chunk payload preserved.

    If is_first=False but no existing row is found (caller error or upstream
    failure on chunk 1), falls through to a regular INSERT so we never lose
    the audit trail.

    Returns the OP_ID of the row (new or existing).
    """
    import json as _json
    ensure_operations_table(conn)

    if is_first:
        return log_operation(conn, op_type, op_key, payload, summary,
                             rows_affected, qty_total, created_by)

    if merge_payload_lists:
        # Read-modify-write so chunks 2..N append their list deltas to the
        # existing chunk-1 payload. Single ops_log row, complete revert.
        existing = conn.execute(text(f"""
            SELECT OP_ID, PAYLOAD FROM {OPERATIONS_TABLE}
             WHERE OP_TYPE = :t AND OP_KEY = :k
               AND ISNULL(REVERTED_AT, '') = ''
        """), {"t": op_type, "k": str(op_key)[:100]}).fetchone()

        if existing:
            op_id = int(existing[0])
            try:
                doc = _json.loads(existing[1]) if existing[1] else {}
            except Exception:
                doc = {}
            for field in merge_payload_lists:
                incoming = payload.get(field) or []
                if not incoming:
                    continue
                doc.setdefault(field, []).extend(incoming)
            conn.execute(text(f"""
                UPDATE {OPERATIONS_TABLE}
                   SET ROWS_AFFECTED = ISNULL(ROWS_AFFECTED, 0) + :n,
                       QTY_TOTAL     = ISNULL(QTY_TOTAL, 0)     + :q,
                       SUMMARY       = :s,
                       PAYLOAD       = :p
                 WHERE OP_ID = :id
            """), {
                "n":  int(rows_affected or 0),
                "q":  float(qty_total or 0),
                "s":  (summary or "")[:500],
                "p":  _json.dumps(doc, default=str),
                "id": op_id,
            })
            conn.commit()
            return op_id

        # Fallthrough to INSERT below
        logger.warning(
            f"[ops_log] upsert: no existing row for {op_type}/{op_key} on chunk N "
            f"(merge_payload mode); falling back to INSERT"
        )
        return log_operation(conn, op_type, op_key, payload, summary,
                             rows_affected, qty_total, created_by)

    res = conn.execute(text(f"""
        UPDATE {OPERATIONS_TABLE}
           SET ROWS_AFFECTED = ISNULL(ROWS_AFFECTED, 0) + :n,
               QTY_TOTAL     = ISNULL(QTY_TOTAL, 0)     + :q,
               SUMMARY       = :s
         OUTPUT INSERTED.OP_ID
         WHERE OP_TYPE = :t AND OP_KEY = :k AND ISNULL(REVERTED_AT, '') = ''
    """), {
        "n": int(rows_affected or 0),
        "q": float(qty_total or 0),
        "s": (summary or "")[:500],
        "t": op_type, "k": str(op_key)[:100],
    })
    rows = res.fetchall()
    conn.commit()
    if rows:
        return int(rows[0][0])

    # Fallback: existing row not found — recover by inserting a fresh row so
    # we don't lose the audit trail for this chunk.
    logger.warning(
        f"[ops_log] upsert: no existing row for {op_type}/{op_key} on chunk N; "
        f"falling back to INSERT"
    )
    return log_operation(conn, op_type, op_key, payload, summary,
                         rows_affected, qty_total, created_by)


def list_operations(
    conn, op_type: Optional[str] = None,
    include_reverted: bool = True, limit: int = 200,
) -> List[Dict]:
    """List recent operations for the UI."""
    ensure_operations_table(conn)
    where = []
    params = {"lim": limit}
    if op_type:
        where.append("OP_TYPE = :t"); params["t"] = op_type
    if not include_reverted:
        where.append("REVERTED_AT IS NULL")
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(text(f"""
        SELECT TOP (:lim)
            OP_ID, OP_TYPE, OP_KEY, OP_DATE, CREATED_BY,
            SUMMARY, ROWS_AFFECTED, QTY_TOTAL,
            REVERTED_AT, REVERTED_BY, REVERT_NOTE
        FROM {OPERATIONS_TABLE} WITH (NOLOCK)
        {where_sql}
        ORDER BY OP_DATE DESC, OP_ID DESC
    """), params).fetchall()
    return [
        {
            "op_id":         int(r[0]),
            "op_type":       r[1],
            "op_key":        r[2],
            "op_date":       r[3].isoformat() if r[3] else None,
            "created_by":    r[4],
            "summary":       r[5],
            "rows_affected": int(r[6] or 0),
            "qty_total":     float(r[7] or 0),
            "reverted_at":   r[8].isoformat() if r[8] else None,
            "reverted_by":   r[9],
            "revert_note":   r[10],
        }
        for r in rows
    ]


def _load_operation(conn, op_id: int) -> Optional[Dict]:
    """Fetch one operation including its PAYLOAD as parsed JSON."""
    import json as _json
    row = conn.execute(text(f"""
        SELECT OP_ID, OP_TYPE, OP_KEY, OP_DATE, CREATED_BY,
               SUMMARY, ROWS_AFFECTED, QTY_TOTAL, PAYLOAD,
               REVERTED_AT, REVERTED_BY
        FROM {OPERATIONS_TABLE} WHERE OP_ID = :id
    """), {"id": op_id}).fetchone()
    if not row:
        return None
    return {
        "op_id":         int(row[0]),
        "op_type":       row[1],
        "op_key":        row[2],
        "op_date":       row[3],
        "created_by":    row[4],
        "summary":       row[5],
        "rows_affected": int(row[6] or 0),
        "qty_total":     float(row[7] or 0),
        "payload":       _json.loads(row[8]) if row[8] else {},
        "reverted_at":   row[9],
        "reverted_by":   row[10],
    }


# --- Revert dispatchers ----------------------------------------------------

def backfill_bdc_operations(conn, dry_run: bool = True) -> Dict:
    """Create ARS_PEND_ALC_OPERATIONS rows for BDCs generated before the
    operations-log feature existed.

    For every distinct ALLOCATION_NUMBER in ARS_BDC_HISTORY that has no
    matching op row (OP_TYPE='BDC'), build a synthetic op:
      - history_ids = all history rows for that allocation_number
      - stamped_rows = current PEND_ALC rows matching those (rdc, st_cd, art)
        that have BDC_QTY > 0 today. We assume `old_bdc_qty=0` and
        `old_last_bdc_at=null` (the legitimate pre-stamp state — anything
        else would have been a recursive event already in history).

    The synthetic op carries `"_backfilled": true` in its payload so audits
    can tell it apart from natively-logged ops.

    dry_run=True → only reports the count.
    """
    ensure_operations_table(conn)
    ensure_bdc_history_table(conn)

    # Allocation numbers needing backfill
    missing = conn.execute(text(f"""
        SELECT DISTINCT H.ALLOCATION_NUMBER
        FROM {BDC_HISTORY_TABLE} H
        WHERE NOT EXISTS (
            SELECT 1 FROM {OPERATIONS_TABLE} O
            WHERE O.OP_TYPE = 'BDC' AND O.OP_KEY = H.ALLOCATION_NUMBER
        )
        ORDER BY H.ALLOCATION_NUMBER
    """)).fetchall()
    found = len(missing)

    if dry_run or found == 0:
        return {"found": found, "ops_created": 0, "applied": False}

    import json as _json
    ops_created = 0

    # For each allocation_number needing backfill, do TWO bulk queries:
    #   1) all ARS_BDC_HISTORY rows (for history_ids + meta)
    #   2) all currently-stamped ARS_PEND_ALC rows joined to those keys
    # This replaces the previous N×row loop that ran 100k+ SELECTs serially.
    for (alloc_no,) in missing:
        # 1) History rows in one shot
        h_rows = conn.execute(text(f"""
            SELECT ID, {src_rdc_sql()} AS SRC_RDC, ISNULL(ST_CD,'') AS ST_CD,
                   ARTICLE_NUMBER, BDC_QTY, BDC_DATE, CREATED_BY, DO_RECEIVED
            FROM {BDC_HISTORY_TABLE}
            WHERE ALLOCATION_NUMBER = :a
        """), {"a": alloc_no}).fetchall()
        if not h_rows:
            continue

        history_ids = [int(h[0]) for h in h_rows]
        bdc_date    = h_rows[0][5]
        created_by  = h_rows[0][6]
        total_qty   = sum(float(h[4] or 0) for h in h_rows)
        any_do      = any(float(h[7] or 0) > 0 for h in h_rows)

        # 2) Currently-stamped PEND_ALC rows that match the (rdc, st_cd, art)
        #    keys from this allocation. Done in ONE query via a temp-table
        #    JOIN — handles 100k+ keys efficiently.
        tmp = f"#bf_keys_{uuid.uuid4().hex[:8]}"
        conn.execute(text(
            f"CREATE TABLE {tmp} ("
            f"rdc NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
            f"st_cd NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
            f"art NVARCHAR(30) COLLATE DATABASE_DEFAULT)"
        ))
        # Bulk insert keys
        conn.execute(
            text(f"INSERT INTO {tmp} VALUES (:r, :s, :a)"),
            [{"r": h[1], "s": h[2] or "", "a": h[3]} for h in h_rows]
        )
        p_rows = conn.execute(text(f"""
            SELECT P.ID, P.BDC_QTY
            FROM {PEND_ALC_TABLE} P
            JOIN {tmp} k
              ON {src_rdc_sql('P')} = k.rdc
             AND P.ARTICLE_NUMBER = k.art
             AND ISNULL(P.ST_CD,'') = k.st_cd
            WHERE P.BDC_QTY > 0
        """)).fetchall()
        try:
            conn.execute(text(
                f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"
            ))
        except Exception:
            pass

        stamped_rows = [
            {"pend_alc_id": int(p[0]), "old_bdc_qty": 0,
             "old_last_bdc_at": None}
            for p in p_rows
        ]

        marker = " (DO already received)" if any_do else ""
        conn.execute(text(f"""
            INSERT INTO {OPERATIONS_TABLE}
                (OP_TYPE, OP_KEY, OP_DATE, CREATED_BY, SUMMARY,
                 ROWS_AFFECTED, QTY_TOTAL, PAYLOAD)
            VALUES ('BDC', :k, :d, :by, :s, :n, :q, :p)
        """), {
            "k":  str(alloc_no)[:100],
            "d":  bdc_date,
            "by": created_by,
            "s":  (f"BDC {alloc_no}: {len(h_rows)} lines, "
                   f"{int(total_qty)} units (backfilled){marker}")[:500],
            "n":  len(h_rows),
            "q":  total_qty,
            "p":  _json.dumps({
                "allocation_number":     alloc_no,
                "history_ids":           history_ids,
                "stamped_rows":          stamped_rows,
                "_backfilled":           True,
                "_had_do_at_backfill":   any_do,
            }),
        })
        ops_created += 1

    conn.commit()
    return {"found": found, "ops_created": ops_created, "applied": True}


def recover_bdc_history_from_active_ops(conn, dry_run: bool = True) -> Dict:
    """Rebuild ARS_BDC_HISTORY rows for active BDC ops whose history was
    wiped by a colliding-alloc revert (see insert_bdc_history's prev-MAX
    fix). Without this, PEND_ALC.BDC_QTY stays stamped but
    _NO_OPEN_BDC_PREDICATE has nothing to match against, and the next
    /bdc-generate re-stamps everything.

    For each ACTIVE BDC op:
      1. Skip if its `history_ids` all exist in ARS_BDC_HISTORY (healthy).
      2. Otherwise, for every (rdc, st_cd, article) in the op's
         `stamped_rows`, read the LIVE PEND_ALC.BDC_QTY (= residual
         unconfirmed) and INSERT one ARS_BDC_HISTORY row with that qty,
         STATUS='OPEN', DO_RECEIVED = max(BDC_QTY - PEND_ALC.DO_QTY -
         residual, 0). Skip rows where BDC_QTY=0 (already shipped /
         orphan-cleaned).
      3. UPDATE the op's payload.history_ids to point at the new IDs so a
         future revert undoes the correct rows.

    dry_run=True → reports what would change without writing.
    """
    import json as _json
    ensure_operations_table(conn)
    ensure_bdc_history_table(conn)

    ops = conn.execute(text(f"""
        SELECT OP_ID, OP_KEY, CREATED_BY, PAYLOAD
        FROM {OPERATIONS_TABLE}
        WHERE OP_TYPE = 'BDC' AND REVERTED_AT IS NULL
        ORDER BY OP_DATE
    """)).fetchall()

    found = 0
    rebuilt = 0
    history_rows_inserted = 0

    for op_id, op_key, created_by, payload_json in ops:
        try:
            payload = _json.loads(payload_json) if payload_json else {}
        except Exception:
            continue
        history_ids = payload.get("history_ids") or []
        stamped_rows = payload.get("stamped_rows") or []
        if not stamped_rows:
            continue

        # Healthy? all history_ids still exist. Bulk-load via #tmp + JOIN
        # — STRING_SPLIT rejects the >4000-char NVARCHAR cast to ntext on
        # large payloads (op #6 has 221,547 ids → ~1.5 MB string).
        if history_ids:
            tmp_h = _bulk_load_ids(conn, [int(i) for i in history_ids])
            try:
                existing = conn.execute(text(f"""
                    SELECT COUNT(*) FROM {BDC_HISTORY_TABLE} H
                    JOIN {tmp_h} t ON t.id = H.ID
                """)).scalar() or 0
            finally:
                _drop_tmp(conn, tmp_h)
            if int(existing) >= len(history_ids):
                continue  # nothing missing

        found += 1
        if dry_run:
            continue

        # Pull live PEND state for the stamped pend_alc_ids and rebuild
        # one BDC_HISTORY row per (rdc, st_cd, article) with the CURRENT
        # BDC_QTY (= residual). MAJ_CAT comes from PEND_ALC.
        pend_ids = [int(s["pend_alc_id"]) for s in stamped_rows
                    if s.get("pend_alc_id") is not None]
        if not pend_ids:
            continue
        tmp = _bulk_load_ids(conn, pend_ids)
        try:
            live = conn.execute(text(f"""
                SELECT {src_rdc_sql('P')} AS SRC_RDC, ISNULL(P.ST_CD,'') AS ST_CD,
                       P.ARTICLE_NUMBER, P.MAJ_CAT, P.BDC_QTY
                FROM {PEND_ALC_TABLE} P
                JOIN {tmp} t ON t.id = P.ID
                WHERE P.BDC_QTY > 0
            """)).fetchall()
        finally:
            _drop_tmp(conn, tmp)
        if not live:
            continue

        # Group by (rdc, st_cd, article) — one history row per combo.
        grouped: Dict = {}
        for r in live:
            k = (r[0], r[1], r[2])
            cur = grouped.setdefault(k, {"maj_cat": r[3], "qty": 0.0})
            cur["qty"] += float(r[4] or 0)

        rebuild_payload = [
            {"alloc": str(op_key)[:50],
             "rdc":   k[0],
             "st_cd": k[1] or None,
             "art":   k[2],
             "mc":    v["maj_cat"],
             "qty":   v["qty"],
             "by":    created_by}
            for k, v in grouped.items()
            if v["qty"] > 0
        ]
        if not rebuild_payload:
            continue

        prev_max_id = conn.execute(text(f"""
            SELECT ISNULL(MAX(ID), 0) FROM {BDC_HISTORY_TABLE}
            WHERE ALLOCATION_NUMBER = :a
        """), {"a": str(op_key)[:50]}).scalar() or 0

        conn.execute(text(f"""
            INSERT INTO {BDC_HISTORY_TABLE}
                (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                 BDC_QTY, DO_RECEIVED, STATUS, CREATED_BY)
            SELECT :alloc, {store_rdc_sql(conn, ':st_cd', ':rdc')}, :rdc,
                   :st_cd, :art, :mc, :qty, 0, 'OPEN', :by
        """), rebuild_payload)
        conn.commit()

        new_ids = [int(r[0]) for r in conn.execute(text(f"""
            SELECT ID FROM {BDC_HISTORY_TABLE}
            WHERE ALLOCATION_NUMBER = :a AND ID > :prev
            ORDER BY ID
        """), {"a": str(op_key)[:50], "prev": int(prev_max_id)}).fetchall()]

        payload["history_ids"] = new_ids
        payload["_recovered"]  = True
        conn.execute(text(f"""
            UPDATE {OPERATIONS_TABLE} SET PAYLOAD = :p WHERE OP_ID = :id
        """), {"p": _json.dumps(payload, default=str), "id": int(op_id)})
        conn.commit()

        rebuilt += 1
        history_rows_inserted += len(new_ids)
        logger.info(
            f"[recover_bdc_history] op_id={op_id} key={op_key}: "
            f"inserted {len(new_ids)} history rows, payload patched"
        )

    return {"found": found, "rebuilt": rebuilt,
            "history_rows_inserted": history_rows_inserted,
            "applied": not dry_run}


def close_orphan_open_bdc_history(conn, dry_run: bool = True) -> Dict:
    """Close stale OPEN rows in ARS_BDC_HISTORY whose underlying PEND_ALC
    state says the units have already shipped (or were never going to).

    Why it's needed: `apply_do_deductions` closes PEND_ALC.IS_CLOSED=1 when
    DO_QTY >= ALLOC_QTY but never touches BDC_HISTORY.STATUS. Likewise,
    `update_bdc_history_with_do` only matches by allocation_number or
    (RDC, ST_CD, ARTICLE) FIFO — if a DO file references a specific
    allocation_number, OTHER open BDC history rows for the same combo are
    not touched and stay OPEN forever. The dashboard "Pending DO (Open
    BDC)" tile then over-counts by 5-10× on systems with multiple BDC
    cycles per article.

    Strategy (set-based via a single SQL UPDATE..FROM with a CASE for the
    target STATUS):

        For each OPEN BDC_HISTORY row, look up the live PEND_ALC sums per
        (RDC, ST_CD, ARTICLE):
          - has_open       = COUNT(*) where IS_CLOSED=0
          - sum_alloc      = SUM(ALLOC_QTY) where IS_CLOSED=0
          - sum_bdc_open   = SUM(BDC_QTY)   where IS_CLOSED=0
          - sum_do_open    = SUM(DO_QTY)    where IS_CLOSED=0
          - had_adhoc      = 1 if any row's REMARKS LIKE 'ADHOC:%' (even closed)

        Decide:
          - has_open=0 AND sum_do >= sum_bdc on the closed pend → CONFIRMED
          - has_open=0 AND sum_do > 0  → CLOSED_PARTIAL
          - has_open=0 AND sum_do = 0 AND had_adhoc=1 → CANCELLED
          - has_open=0 AND sum_do = 0 → CANCELLED (PEND_ALC reverted/deleted)
          - has_open>0 AND sum_bdc_open <= sum_do_open → CONFIRMED
          - else → leave OPEN (legitimately in-flight)

    Args:
        dry_run: if True (default), returns the bucket counts that WOULD
                 close without writing anything.

    Returns: {found, closed_confirmed, closed_partial, cancelled,
              left_open, applied}.
    """
    ensure_bdc_history_table(conn)

    # Build a temp table with one row per OPEN BDC_HISTORY row + the live
    # PEND_ALC sums for its key. Doing it as a CTE inside a single UPDATE
    # would also work but separating makes the dry-run preview easy.
    tmp = f"#orphan_close_{uuid.uuid4().hex[:8]}"
    try:
        conn.execute(text(f"""
            CREATE TABLE {tmp} (
                history_id      BIGINT      NOT NULL,
                old_status      NVARCHAR(20) NOT NULL,
                new_status      NVARCHAR(20) NULL,
                has_open        INT         NOT NULL,
                sum_alloc_open  FLOAT       NOT NULL,
                sum_bdc_open    FLOAT       NOT NULL,
                sum_do_open     FLOAT       NOT NULL,
                sum_alloc_all   FLOAT       NOT NULL,
                sum_do_all      FLOAT       NOT NULL,
                had_adhoc       BIT         NOT NULL
            )
        """))

        # Populate. Aggregate PEND_ALC once per (RDC, ST_CD, ARTICLE), then
        # join every OPEN history row to that aggregate.
        conn.execute(text(f"""
            ;WITH agg AS (
                SELECT {src_rdc_sql('P')}                       AS SRC_RDC,
                       ISNULL(P.ST_CD,'')                       AS ST_CD,
                       P.ARTICLE_NUMBER,
                       SUM(CASE WHEN P.IS_CLOSED=0 THEN 1   ELSE 0   END) AS has_open,
                       SUM(CASE WHEN P.IS_CLOSED=0 THEN ISNULL(P.ALLOC_QTY,0) ELSE 0 END) AS sum_alloc_open,
                       SUM(CASE WHEN P.IS_CLOSED=0 THEN ISNULL(P.BDC_QTY,0)   ELSE 0 END) AS sum_bdc_open,
                       SUM(CASE WHEN P.IS_CLOSED=0 THEN ISNULL(P.DO_QTY,0)    ELSE 0 END) AS sum_do_open,
                       SUM(ISNULL(P.ALLOC_QTY,0))                                          AS sum_alloc_all,
                       SUM(ISNULL(P.DO_QTY,0))                                             AS sum_do_all,
                       MAX(CASE WHEN P.REMARKS LIKE 'ADHOC:%' THEN 1 ELSE 0 END)           AS had_adhoc
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                GROUP BY {src_rdc_sql('P')}, ISNULL(P.ST_CD,''), P.ARTICLE_NUMBER
            )
            INSERT INTO {tmp} (history_id, old_status, new_status,
                               has_open, sum_alloc_open, sum_bdc_open, sum_do_open,
                               sum_alloc_all, sum_do_all, had_adhoc)
            SELECT H.ID,
                   H.STATUS,
                   CASE
                       -- No live PEND_ALC at all → CANCELLED (history orphan).
                       WHEN agg.SRC_RDC IS NULL THEN 'CANCELLED'
                       -- All matching PEND_ALC closed.
                       WHEN ISNULL(agg.has_open, 0) = 0 THEN
                           CASE
                               WHEN ISNULL(agg.sum_do_all, 0) >= ISNULL(agg.sum_alloc_all, 0)
                                    AND ISNULL(agg.sum_alloc_all, 0) > 0 THEN 'CONFIRMED'
                               WHEN ISNULL(agg.sum_do_all, 0) > 0 THEN 'CLOSED_PARTIAL'
                               WHEN ISNULL(agg.had_adhoc, 0) = 1 THEN 'CANCELLED'
                               ELSE 'CANCELLED'
                           END
                       -- PEND_ALC still has open rows, but DO has caught up.
                       WHEN ISNULL(agg.sum_bdc_open, 0) <= ISNULL(agg.sum_do_open, 0)
                            AND ISNULL(agg.sum_bdc_open, 0) > 0 THEN 'CONFIRMED'
                       ELSE NULL
                   END AS new_status,
                   ISNULL(agg.has_open, 0),
                   ISNULL(agg.sum_alloc_open, 0),
                   ISNULL(agg.sum_bdc_open, 0),
                   ISNULL(agg.sum_do_open, 0),
                   ISNULL(agg.sum_alloc_all, 0),
                   ISNULL(agg.sum_do_all, 0),
                   ISNULL(agg.had_adhoc, 0)
            FROM {BDC_HISTORY_TABLE} H WITH (NOLOCK)
            LEFT JOIN agg
              ON agg.SRC_RDC = {src_rdc_sql('H')}
             AND agg.ST_CD = ISNULL(H.ST_CD,'')
             AND agg.ARTICLE_NUMBER = H.ARTICLE_NUMBER
            WHERE H.STATUS = 'OPEN'
        """))

        # Bucket counts (dry-run + post-apply both use this).
        buckets = conn.execute(text(f"""
            SELECT
                COUNT(*)                                                AS found,
                SUM(CASE WHEN new_status = 'CONFIRMED'      THEN 1 ELSE 0 END) AS closed_confirmed,
                SUM(CASE WHEN new_status = 'CLOSED_PARTIAL' THEN 1 ELSE 0 END) AS closed_partial,
                SUM(CASE WHEN new_status = 'CANCELLED'      THEN 1 ELSE 0 END) AS cancelled,
                SUM(CASE WHEN new_status IS NULL            THEN 1 ELSE 0 END) AS left_open
            FROM {tmp}
        """)).fetchone()

        result = {
            "found":             int(buckets[0] or 0),
            "closed_confirmed":  int(buckets[1] or 0),
            "closed_partial":    int(buckets[2] or 0),
            "cancelled":         int(buckets[3] or 0),
            "left_open":         int(buckets[4] or 0),
            "applied":           False,
        }

        if dry_run:
            return result

        # Apply: one set-based UPDATE for each non-OPEN new_status. Avoids
        # touching the "left_open" rows entirely.
        res = conn.execute(text(f"""
            UPDATE H
               SET H.STATUS = t.new_status,
                   H.LAST_DO_AT = CASE
                       WHEN t.new_status IN ('CONFIRMED', 'CLOSED_PARTIAL')
                            AND H.LAST_DO_AT IS NULL THEN GETDATE()
                       ELSE H.LAST_DO_AT
                   END
            FROM {BDC_HISTORY_TABLE} H
            JOIN {tmp} t ON t.history_id = H.ID
            WHERE t.new_status IS NOT NULL
        """))
        conn.commit()
        result["applied"]      = True
        result["rows_updated"] = int(res.rowcount or 0)

        # One synthetic ops_log row so the cleanup is auditable (and
        # recoverable for a window — though revert of a bulk close like
        # this is rarely meaningful; the safety belt is the ops_log entry
        # alone).
        try:
            log_operation(
                conn,
                op_type="ADHOC_CLOSE",
                op_key=f"orphan-cleanup-{datetime.date.today().strftime('%Y%m%d')}",
                payload={
                    "reason":           "Auto-closed orphan OPEN BDC history "
                                        "from close_orphan_open_bdc_history",
                    "rows_updated":     result["rows_updated"],
                    "closed_confirmed": result["closed_confirmed"],
                    "closed_partial":   result["closed_partial"],
                    "cancelled":        result["cancelled"],
                },
                summary=(f"Orphan BDC history cleanup: "
                         f"{result['rows_updated']} rows closed "
                         f"({result['closed_confirmed']} CONFIRMED, "
                         f"{result['closed_partial']} CLOSED_PARTIAL, "
                         f"{result['cancelled']} CANCELLED)")[:500],
                rows_affected=result["rows_updated"],
                qty_total=0,
            )
        except Exception as le:
            logger.warning(f"[close_orphan_bdc] ops_log skipped: {le}")

        return result
    finally:
        _drop_tmp(conn, tmp)


def backfill_approve_qty(conn, dry_run: bool = True) -> Dict:
    """Backfill QTY_TOTAL + SUMMARY on legacy APPROVE rows that were logged
    with qty_total=0 (the field was hardcoded before the fix). Reads
    SUM(ALLOC_QTY) from ARS_PEND_ALC by SESSION_ID for each affected op.

    Only touches active (non-reverted) APPROVE ops with QTY_TOTAL = 0.
    Idempotent — re-running after a fix only updates rows still at 0.
    """
    ensure_operations_table(conn)
    rows = conn.execute(text(f"""
        SELECT OP_ID, OP_KEY, ROWS_AFFECTED, CREATED_BY
        FROM {OPERATIONS_TABLE}
        WHERE OP_TYPE = 'APPROVE'
          AND ISNULL(QTY_TOTAL, 0) = 0
          AND REVERTED_AT IS NULL
    """)).fetchall()
    found = len(rows)
    if dry_run or found == 0:
        return {"found": found, "updated": 0, "applied": False}

    updated = 0
    for op_id, op_key, n_rows, by in rows:
        qty = float(conn.execute(text(f"""
            SELECT ISNULL(SUM(ALLOC_QTY), 0)
            FROM {PEND_ALC_TABLE} WHERE SESSION_ID = :sid
        """), {"sid": op_key}).scalar() or 0)
        if qty <= 0:
            continue
        conn.execute(text(f"""
            UPDATE {OPERATIONS_TABLE}
               SET QTY_TOTAL = :q,
                   SUMMARY   = :s
             WHERE OP_ID = :id
        """), {
            "q":  qty,
            "s":  (f"Approve {op_key}: {int(n_rows or 0)} pend rows, "
                   f"{int(qty)} units, by {by or '?'}")[:500],
            "id": int(op_id),
        })
        updated += 1
    conn.commit()
    return {"found": found, "updated": updated, "applied": True}


def _bulk_load_ids(conn, ids) -> str:
    # Bulk-load ids into a fresh #tmp table and return its name. Caller
    # must DROP it in a finally block. Replaces literal `WHERE ID IN (lit,
    # lit, ...)` which trips SQL Server error 8623 past ~few-thousand items.
    tmp = f"#ids_{uuid.uuid4().hex[:8]}"
    conn.execute(text(f"CREATE TABLE {tmp} (id BIGINT NOT NULL)"))
    cur = conn.connection.cursor()
    try:
        try:
            cur.fast_executemany = True
        except Exception:
            pass
        cur.executemany(
            f"INSERT INTO {tmp} (id) VALUES (?)",
            [(int(x),) for x in ids],
        )
    finally:
        cur.close()
    return tmp


def _drop_tmp(conn, tmp: str) -> None:
    try:
        conn.execute(text(
            f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"
        ))
    except Exception:
        pass


def _check_bdc_revert(conn, op: Dict) -> List[str]:
    """Block BDC revert if any history row has DO_RECEIVED > 0."""
    errors = []
    history_ids = op["payload"].get("history_ids") or []
    if not history_ids:
        return errors
    tmp = _bulk_load_ids(conn, history_ids)
    try:
        rows = conn.execute(text(f"""
            SELECT H.ID, H.ALLOCATION_NUMBER, H.DO_RECEIVED, H.STATUS
            FROM {BDC_HISTORY_TABLE} H
            JOIN {tmp} t ON t.id = H.ID
            WHERE H.DO_RECEIVED > 0
        """)).fetchall()
    finally:
        _drop_tmp(conn, tmp)
    for r in rows:
        errors.append(
            f"BDC history #{r[0]} (alloc {r[1]}) already has DO={r[2]:.0f} — "
            f"cannot revert without first reversing the DO upload"
        )
    # Lines closed on the Open BDC Report (2026-11-27) may have been sent again in a newer
    # BDC — this revert would put back stamps over it. Undo the close first.
    from app.services.bdc_close_service import bdc_revert_blockers
    errors.extend(bdc_revert_blockers(conn, history_ids))
    return errors


def _check_do_revert(conn, op: Dict) -> List[str]:
    """Block DO revert only if a STRICTLY LATER non-reverted DO upload has
    touched any of the affected pend rows.

    Why not compare LAST_DO_AT > op_date directly?  OP_DATE is stamped at
    log_operation INSERT time, but the apply later sets LAST_DO_AT =
    GETDATE() inside the same op — so this op's own writes always satisfy
    LAST_DO_AT > OP_DATE and get flagged as a "newer DO event" against
    themselves.  Threshold must be the next op's OP_DATE, not this one's.
    """
    errors = []
    pend_updates = op["payload"].get("pend_updates") or []
    # Dedup — multi-chunk uploads can repeat the same pend_alc_id across
    # chunks when several input lines hit the same row.
    pend_ids = {int(u["pend_alc_id"]) for u in pend_updates if u.get("pend_alc_id") is not None}
    if not pend_ids:
        return errors

    next_op_date = conn.execute(text(f"""
        SELECT MIN(OP_DATE) FROM {OPERATIONS_TABLE}
        WHERE OP_TYPE = 'DO'
          AND REVERTED_AT IS NULL
          AND OP_ID <> :this_id
          AND OP_DATE > :this_date
    """), {"this_id": op["op_id"], "this_date": op["op_date"]}).scalar()

    if next_op_date is None:
        return errors  # no later DO → nothing could have touched these rows

    tmp = _bulk_load_ids(conn, pend_ids)
    try:
        cnt = conn.execute(text(f"""
            SELECT COUNT(DISTINCT P.ID)
            FROM {PEND_ALC_TABLE} P
            JOIN {tmp} t ON t.id = P.ID
            WHERE P.LAST_DO_AT > :d
        """), {"d": next_op_date}).scalar() or 0
    finally:
        _drop_tmp(conn, tmp)

    if cnt > 0:
        errors.append(
            f"{cnt} row(s) have a newer DO event after this upload — "
            f"revert the newer DO upload first to keep FIFO integrity"
        )
    return errors


def _check_manual_revert(conn, op: Dict) -> List[str]:
    """Block MANUAL revert if any inserted row already has BDC_QTY or DO_QTY."""
    errors = []
    inserted_ids = op["payload"].get("inserted_ids") or []
    if not inserted_ids:
        return errors
    tmp = _bulk_load_ids(conn, inserted_ids)
    try:
        rows = conn.execute(text(f"""
            SELECT P.ID, P.BDC_QTY, P.DO_QTY
            FROM {PEND_ALC_TABLE} P
            JOIN {tmp} t ON t.id = P.ID
            WHERE P.BDC_QTY > 0 OR P.DO_QTY > 0
        """)).fetchall()
    finally:
        _drop_tmp(conn, tmp)
    for r in rows:
        errors.append(
            f"Row #{r[0]} has BDC_QTY={r[1]:.0f} DO_QTY={r[2]:.0f} — "
            f"this manual upload was already actioned, revert BDC/DO first"
        )
    return errors


def _check_approve_revert(conn, op: Dict) -> List[str]:
    """Block APPROVE revert if any PEND row from this session has already
    been actioned (BDC stamped or DO received). Same rationale as MANUAL —
    silently nuking a row that's already downstream would orphan the BDC /
    DO history. The user must revert those downstream ops first.

    APPROVE rows are identified by SESSION_ID (write_pend_alc keys every
    inserted row to the approved session_id). Returns a small set of
    representative offending rows — not the full list — to keep the
    response readable when thousands are affected.
    """
    errors: List[str] = []
    session_id = op["payload"].get("session_id") or op.get("op_key")
    if not session_id:
        return errors
    cnt_row = conn.execute(text(f"""
        SELECT COUNT(*),
               SUM(CASE WHEN BDC_QTY > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN DO_QTY  > 0 THEN 1 ELSE 0 END)
        FROM {PEND_ALC_TABLE}
        WHERE SESSION_ID = :sid
          AND (BDC_QTY > 0 OR DO_QTY > 0)
    """), {"sid": session_id}).fetchone()
    bad = int((cnt_row and cnt_row[0]) or 0)
    bdc = int((cnt_row and cnt_row[1]) or 0)
    do  = int((cnt_row and cnt_row[2]) or 0)
    try:
        from app.services.history_archive import revert_blocked_message
        msg = revert_blocked_message(conn, session_id)
        if msg:
            errors.append(msg)
    except Exception as e:
        logger.debug(f"[revert] archive check skipped: {e}")
    if bad > 0:
        errors.append(
            f"Cannot revert this approve — {bad} row(s) already actioned "
            f"(BDC_QTY > 0: {bdc}, DO_QTY > 0: {do}). "
            f"Revert the downstream DO upload(s) first, then the BDC "
            f"generation(s), then come back and revert this approve."
        )
    return errors


# FA & CONS writes into this ledger (2026-11-30): an approved allocation session (APPROVE_FACONS, key FACONS-<n>) and
# approved manual-add requests (MANUAL_FACONS). Their check / revert live in facons_pend_service: lines out of the
# ledger, the session back to SUBMITTED / the requests back to REQUESTED; refused while a line is in a BDC,
# delivered or closed. FA / CONS lines never touch the clothing MSA / grids, so no re-sync runs after them.
FACONS_OPS = ("APPROVE_FACONS", "MANUAL_FACONS")


def _facons_check(conn, op: Dict) -> List[str]:
    from app.services import facons_pend_service as F
    return (F.check_revert_approve if op["op_type"] == F.OP_APPROVE else F.check_revert_manual)(conn, op)


def _facons_revert(conn, op_type: str, payload: Dict, **kw) -> Dict:
    from app.services import facons_pend_service as F
    return (F.revert_approve if op_type == F.OP_APPROVE else F.revert_manual)(conn, payload, **kw)


def preview_revert(conn, op_id: int) -> Dict:
    """Dry-run: returns what would change + any safety errors."""
    op = _load_operation(conn, op_id)
    if not op:
        return {"error": f"Operation {op_id} not found"}
    if op["reverted_at"]:
        return {"error": f"Already reverted at {op['reverted_at'].isoformat()}"}

    errors: List[str] = []
    if op["op_type"] == "BDC":
        errors = _check_bdc_revert(conn, op)
    elif op["op_type"] == "DO":
        errors = _check_do_revert(conn, op)
    elif op["op_type"] == "ADHOC_CLOSE":
        errors = _check_adhoc_close_revert(conn, op)
    elif op["op_type"] == "MANUAL":
        errors = _check_manual_revert(conn, op)
    elif op["op_type"] == "APPROVE":
        errors = _check_approve_revert(conn, op)
    elif op["op_type"] == "HOLD_CLEAR":
        errors = _check_hold_clear_revert(conn, op)
    elif op["op_type"] == "HOLD_REVISE":
        errors = _check_hold_revise_revert(conn, op)
    elif op["op_type"] == "APPROVE_1SZ":
        errors = _check_approve_1sz_revert(conn, op)
    elif op["op_type"] == "APPROVE_BBA":
        errors = _check_approve_bba_revert(conn, op)
    elif op["op_type"] == "BDC_CLOSE":
        from app.services.bdc_close_service import check_revert as _check_bdc_close_revert
        errors = _check_bdc_close_revert(conn, op)
    elif op["op_type"] in FACONS_OPS:
        errors = _facons_check(conn, op)
    else:
        errors = [f"Unknown op_type: {op['op_type']}"]

    return {
        "op_id":         op_id,
        "op_type":       op["op_type"],
        "op_key":        op["op_key"],
        "op_date":       op["op_date"].isoformat() if op["op_date"] else None,
        "summary":       op["summary"],
        "rows_affected": op["rows_affected"],
        "qty_total":     op["qty_total"],
        "blockers":      errors,
        "can_revert":    len(errors) == 0,
    }


def revert_operation(
    conn, op_id: int, reverted_by: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict:
    """Apply the reverse, mark op as reverted. Idempotent — already-reverted
    ops return an error instead of being applied twice."""
    op = _load_operation(conn, op_id)
    if not op:
        return {"success": False, "error": f"Operation {op_id} not found"}
    if op["reverted_at"]:
        return {"success": False, "error": "Already reverted"}

    # Re-check safety
    if op["op_type"] == "BDC":
        errors = _check_bdc_revert(conn, op)
    elif op["op_type"] == "DO":
        errors = _check_do_revert(conn, op)
    elif op["op_type"] == "ADHOC_CLOSE":
        errors = _check_adhoc_close_revert(conn, op)
    elif op["op_type"] == "MANUAL":
        errors = _check_manual_revert(conn, op)
    elif op["op_type"] == "APPROVE":
        errors = _check_approve_revert(conn, op)
    elif op["op_type"] == "HOLD_CLEAR":
        errors = _check_hold_clear_revert(conn, op)
    elif op["op_type"] == "HOLD_REVISE":
        errors = _check_hold_revise_revert(conn, op)
    elif op["op_type"] == "APPROVE_1SZ":
        errors = _check_approve_1sz_revert(conn, op)
    elif op["op_type"] == "APPROVE_BBA":
        errors = _check_approve_bba_revert(conn, op)
    elif op["op_type"] == "BDC_CLOSE":
        from app.services.bdc_close_service import check_revert as _check_bdc_close_revert
        errors = _check_bdc_close_revert(conn, op)
    elif op["op_type"] in FACONS_OPS:
        errors = _facons_check(conn, op)
    else:
        return {"success": False, "error": f"Unknown op_type: {op['op_type']}"}
    if errors:
        return {"success": False, "error": "; ".join(errors)}

    # Apply the reverse
    payload = op["payload"]
    if op["op_type"] == "BDC":
        result = _revert_bdc(conn, payload)
    elif op["op_type"] == "DO":
        result = _revert_do(conn, payload)
    elif op["op_type"] == "ADHOC_CLOSE":
        result = _revert_adhoc_close(conn, payload)
    elif op["op_type"] == "MANUAL":
        result = _revert_manual(conn, payload)
    elif op["op_type"] == "APPROVE":
        result = _revert_approve(conn, payload)
    elif op["op_type"] == "HOLD_CLEAR":
        result = _revert_hold_clear(conn, payload)
    elif op["op_type"] == "HOLD_REVISE":
        result = _revert_hold_revise(conn, payload)
    elif op["op_type"] == "APPROVE_1SZ":
        result = _revert_approve_1sz(conn, payload, reverted_by=reverted_by, op_id=op_id)
    elif op["op_type"] == "APPROVE_BBA":
        result = _revert_approve_bba(conn, payload, reverted_by=reverted_by, op_id=op_id)
    elif op["op_type"] == "BDC_CLOSE":
        from app.services.bdc_close_service import revert as _revert_bdc_close
        result = _revert_bdc_close(conn, payload, op_id)
    elif op["op_type"] in FACONS_OPS:
        result = _facons_revert(conn, op["op_type"], payload, reverted_by=reverted_by, op_id=op_id, note=note)

    # Stamp the audit fields on the op row
    conn.execute(text(f"""
        UPDATE {OPERATIONS_TABLE}
           SET REVERTED_AT = GETDATE(),
               REVERTED_BY = :by,
               REVERT_NOTE = :note
         WHERE OP_ID = :id
    """), {"by": reverted_by, "note": (note or "")[:500], "id": op_id})
    conn.commit()

    # Re-sync grid + MSA PEND_ALC/PEND_QTY from current ARS_PEND_ALC.
    # This corrects any residual mismatch in grid rows whose +1 was applied
    # by an older code revision (with a narrower hierarchy resolver) and
    # whose -1 with the current resolver can't perfectly undo. The bootstrap
    # rewrites PEND_ALC = SUM(open PA.PEND_QTY) per grain, which is the
    # canonical state regardless of upload/revert history.
    #
    # Handlers that already produce a canonically-correct state (e.g. the
    # set-based APPROVE revert) set `_skip_post_bootstrap=True` so we skip
    # these two full-table scans — they were dominating revert latency for
    # APPROVE (multi-minute on large MSA tables).
    skip_bootstrap = bool(result.pop("_skip_post_bootstrap", False))
    if not skip_bootstrap:
        try:
            bg = bootstrap_grid_pend_sync(conn)
            result["grid_resync"] = bg
            logger.info(
                f"[revert] post-sync grids: var={bg.get('grid_var',0)} "
                f"gen={bg.get('grid_gen',0)} rollups={bg.get('grid_rollup',0)}"
            )
        except Exception as e:
            logger.warning(f"[revert] post-sync bootstrap_grid_pend_sync failed: {e}")
            result["grid_resync_error"] = str(e)

        try:
            bm = bootstrap_msa_pend_sync(conn)
            result["msa_resync"] = bm
        except Exception as e:
            logger.warning(f"[revert] post-sync bootstrap_msa_pend_sync failed: {e}")
            result["msa_resync_error"] = str(e)

    return {"success": True, **result}


def _revert_bdc(conn, payload: Dict) -> Dict:
    """Restore BDC_QTY/LAST_BDC_AT on stamped rows + delete history rows.

    Set-based: stamped_rows is bulk-loaded into a temp table via
    fast_executemany, then one UPDATE..JOIN restores every row in a single
    pass. Replaces the per-row Python loop (N round-trips → minutes on
    50K-row BDCs) with one bulk write.

    `old_last_bdc_at` was serialized by stamp_bdc_qty as an ISO-8601 string
    with a 'T' separator. SQL Server's implicit string→datetime cast
    rejects that (SQLSTATE 22007), so we parse it to a Python `datetime`
    here and pyodbc binds it as a real DATETIME2 parameter.
    """
    import datetime as _datetime

    stamped = payload.get("stamped_rows") or []
    history_ids = payload.get("history_ids") or []

    rows_restored = 0
    if stamped:
        tmp = f"#bdc_unstamp_{uuid.uuid4().hex[:8]}"
        conn.execute(text(f"""
            CREATE TABLE {tmp} (
                pend_alc_id     BIGINT      NOT NULL,
                old_bdc_qty     FLOAT       NOT NULL,
                old_last_bdc_at DATETIME2   NULL
            )
        """))
        try:
            def _parse_dt(v):
                if not v:
                    return None
                if isinstance(v, _datetime.datetime):
                    return v
                try:
                    # fromisoformat handles '2026-06-03T10:21:12.397000'.
                    # Strip trailing 'Z' if present (UTC indicator — Python
                    # 3.10 doesn't parse it; we treat it as naive UTC).
                    s = str(v).rstrip("Z")
                    return _datetime.datetime.fromisoformat(s)
                except Exception:
                    return None

            params = [
                (
                    int(s["pend_alc_id"]),
                    float(s.get("old_bdc_qty") or 0),
                    _parse_dt(s.get("old_last_bdc_at")),
                )
                for s in stamped
                if s.get("pend_alc_id") is not None
            ]

            cur = conn.connection.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp} (pend_alc_id, old_bdc_qty, old_last_bdc_at) "
                    f"VALUES (?, ?, ?)",
                    params,
                )
            finally:
                cur.close()

            res = conn.execute(text(f"""
                UPDATE P
                   SET P.BDC_QTY     = t.old_bdc_qty,
                       P.LAST_BDC_AT = t.old_last_bdc_at
                FROM {PEND_ALC_TABLE} P
                JOIN {tmp} t ON t.pend_alc_id = P.ID
            """))
            rows_restored = int(res.rowcount or 0)
        finally:
            _drop_tmp(conn, tmp)

    history_deleted = 0
    if history_ids:
        tmp = _bulk_load_ids(conn, history_ids)
        try:
            # A GRT BDC's bin lines (ARS_BDC_HISTORY_BIN, 2026-11-23) go with its history.
            conn.execute(text(f"""
                IF OBJECT_ID('dbo.ARS_BDC_HISTORY_BIN', 'U') IS NOT NULL
                    DELETE B FROM dbo.ARS_BDC_HISTORY_BIN B JOIN {tmp} t ON t.id = B.HISTORY_ID
            """))
            res = conn.execute(text(f"""
                DELETE H
                FROM {BDC_HISTORY_TABLE} H
                JOIN {tmp} t ON t.id = H.ID
            """))
            history_deleted = int(res.rowcount or 0)
        finally:
            _drop_tmp(conn, tmp)

    # BDC revert only writes BDC_QTY / LAST_BDC_AT. PEND_QTY is the
    # computed column (ALLOC_QTY - DO_QTY) and is untouched here, so the
    # post-revert bootstrap_grid_pend_sync / bootstrap_msa_pend_sync rewrite
    # Grid PEND_ALC and MSA PEND_QTY/FNL_Q from values that didn't change —
    # full-table scans that produce no diff. Skip them.
    return {"pend_alc_rows_restored":    rows_restored,
            "bdc_history_rows_deleted":  history_deleted,
            "_skip_post_bootstrap":      True}


def _revert_do(conn, payload: Dict) -> Dict:
    """Subtract DO_QTY from PEND rows + restore IS_CLOSED + roll back history.

    Set-based: bulk-loads pend_updates / history_updates into temp tables,
    then runs one UPDATE..JOIN per side. Replaces the prior per-row loop
    (5K updates = 5K SQL round-trips → minutes on the same upload size as
    the apply path) with two bulk passes (sub-second).

    Restore semantics are IDENTICAL to the prior loop:
      • DO_QTY decremented by recorded qty_added.
      • IS_CLOSED reset to 0 only if the original apply just-closed the row.
      • LAST_DO_AT restored to the pre-apply value (NULL if it was NULL).
      • BDC_HISTORY.DO_RECEIVED / STATUS / LAST_DO_AT restored to the
        pre-apply values captured at apply time.
    """
    import datetime as _datetime

    def _parse_dt(v):
        # Payload stores DATETIMEs as ISO-8601 with 'T' separator. SQL Server's
        # implicit string→datetime cast rejects that (SQLSTATE 22007), so we
        # parse to a Python datetime and let pyodbc bind it as DATETIME2.
        if not v:
            return None
        if isinstance(v, _datetime.datetime):
            return v
        try:
            return _datetime.datetime.fromisoformat(str(v).rstrip("Z"))
        except Exception:
            return None

    pend_updates = payload.get("pend_updates") or []
    history_updates = payload.get("history_updates") or []

    pend_rows = 0
    history_rows = 0

    if pend_updates:
        tmp_pa = f"#do_rev_pa_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(
                f"CREATE TABLE {tmp_pa} ("
                "  id          BIGINT  NOT NULL,"
                "  qty_added   FLOAT   NOT NULL,"
                "  was_closed  BIT     NOT NULL,"
                "  prev_do_at  DATETIME NULL"
                ")"
            ))
            raw = conn.connection
            cur = raw.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp_pa} (id, qty_added, was_closed, prev_do_at) "
                    f"VALUES (?, ?, ?, ?)",
                    [(int(u["pend_alc_id"]),
                      float(u.get("qty_added") or 0),
                      1 if u.get("was_just_closed") else 0,
                      _parse_dt(u.get("prev_last_do_at")))
                     for u in pend_updates],
                )
            finally:
                cur.close()

            conn.execute(text(f"""
                UPDATE P
                   SET P.DO_QTY     = P.DO_QTY - u.qty_added,
                       P.IS_CLOSED  = CASE WHEN u.was_closed = 1 THEN 0 ELSE P.IS_CLOSED END,
                       P.LAST_DO_AT = u.prev_do_at
                FROM {PEND_ALC_TABLE} P
                JOIN {tmp_pa} u ON P.ID = u.id
            """))
            pend_rows = len(pend_updates)
        finally:
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_pa}') IS NOT NULL DROP TABLE {tmp_pa}"))
            except Exception:
                pass

    if history_updates:
        tmp_h = f"#do_rev_h_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(
                f"CREATE TABLE {tmp_h} ("
                "  id      BIGINT       NOT NULL,"
                "  got     FLOAT        NOT NULL,"
                "  status  NVARCHAR(20) NOT NULL,"
                "  last_at DATETIME     NULL"
                ")"
            ))
            raw = conn.connection
            cur = raw.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp_h} (id, got, status, last_at) "
                    f"VALUES (?, ?, ?, ?)",
                    [(int(h["history_id"]),
                      float(h.get("old_do_received") or 0),
                      (h.get("old_status") or "OPEN")[:20],
                      _parse_dt(h.get("old_last_do_at")))
                     for h in history_updates],
                )
            finally:
                cur.close()

            conn.execute(text(f"""
                UPDATE H
                   SET H.DO_RECEIVED = u.got,
                       H.STATUS      = u.status,
                       H.LAST_DO_AT  = u.last_at
                FROM {BDC_HISTORY_TABLE} H
                JOIN {tmp_h} u ON H.ID = u.id
            """))
            history_rows = len(history_updates)
        finally:
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_h}') IS NOT NULL DROP TABLE {tmp_h}"))
            except Exception:
                pass

    # Uploads before 2026-12-15 logged the lines they closed without a qty apart, in
    # `auto_history_closes`. An OPEN line never has a DO qty, so it goes back to 0 —
    # the correction of 2026-12-15 wrote the real DO qty on these lines.
    # Newer uploads have every line in history_updates.
    auto_history_closes = payload.get("auto_history_closes") or []
    auto_closes_reverted = 0
    if auto_history_closes:
        tmp_a = f"#do_rev_auto_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(
                f"CREATE TABLE {tmp_a} ("
                "  id          BIGINT       NOT NULL,"
                "  old_status  NVARCHAR(20) NOT NULL,"
                "  prev_do_at  DATETIME     NULL"
                ")"
            ))
            raw = conn.connection
            cur = raw.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp_a} (id, old_status, prev_do_at) "
                    f"VALUES (?, ?, ?)",
                    [(int(h["history_id"]),
                      (h.get("old_status") or "OPEN")[:20],
                      _parse_dt(h.get("prev_last_do_at")))
                     for h in auto_history_closes],
                )
            finally:
                cur.close()

            res = conn.execute(text(f"""
                UPDATE H
                   SET H.STATUS      = u.old_status,
                       H.DO_RECEIVED = 0,
                       H.LAST_DO_AT  = u.prev_do_at
                FROM {BDC_HISTORY_TABLE} H
                JOIN {tmp_a} u ON H.ID = u.id
            """))
            auto_closes_reverted = int(res.rowcount or 0)
        finally:
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_a}') IS NOT NULL DROP TABLE {tmp_a}"))
            except Exception:
                pass

    return {"pend_alc_rows_reverted":      pend_rows,
            "bdc_history_rows_reverted":   history_rows,
            "auto_history_closes_reverted": auto_closes_reverted}


def _revert_manual(conn, payload: Dict) -> Dict:
    """Delete every PEND_ALC row from the upload + apply symmetric -1 delta
    to MSA/Grid.

    Reverts by SESSION_ID (preferred) so multi-chunk uploads are undone in
    full — even though the ops_log payload only carries chunk 1's
    inserted_ids, the session_id covers every row from every chunk. Falls
    back to inserted_ids for legacy single-chunk entries that pre-date the
    session_id field.

    The delta function is symmetric — same rows × sign=-1 produces byte-for-
    byte the inverse of the +1 call that was made when the rows were
    originally inserted.
    """
    session_id = payload.get("session_id")
    inserted_ids = payload.get("inserted_ids") or []

    # Build the WHERE clause: prefer session_id (covers all chunks), fall
    # back to inserted_ids for older log entries that didn't carry session_id.
    # inserted_ids uses a #tmp JOIN — literal IN(...) trips SQL Server 8623
    # past a few-thousand entries (same fix as the _check_* helpers above).
    tmp_ids = None
    if session_id:
        # + the upload's FA / CONS rows, written under FACONS-<session> (step 3)
        where_sql = "SESSION_ID IN (:sid, :fsid)"
        where_params = {"sid": session_id, "fsid": fa_cons_session(session_id)}
    elif inserted_ids:
        tmp_ids = _bulk_load_ids(conn, inserted_ids)
        where_sql = f"ID IN (SELECT id FROM {tmp_ids})"
        where_params = {}
    else:
        return {"pend_alc_rows_deleted": 0}

    try:
        # Read the rows BEFORE deleting so we can apply the -1 delta against
        # the same grain the +1 used: dispatch warehouse, store, article,
        # MAJ_CAT, GEN_ART, CLR, qty AND alloc_type — without the type a GRT
        # row was reverted against the FRESH MSA row.
        rows_to_revert = [
            {
                "rdc":            r[0],
                "st_cd":          r[1],
                "article_number": r[2],
                "maj_cat":        r[3],
                "gen_art_number": r[4],
                "clr":            r[5],
                "alloc_qty":      float(r[6] or 0),
                "do_qty":         float(r[7] or 0),
                "alloc_type":     r[8],
            }
            for r in conn.execute(text(f"""
                SELECT {src_rdc_sql()}, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                       GEN_ART_NUMBER, CLR, ALLOC_QTY, ISNULL(DO_QTY, 0),
                       ALLOC_TYPE
                FROM {PEND_ALC_TABLE}
                WHERE {where_sql}
            """), where_params).fetchall()
        ]

        res = conn.execute(text(
            f"DELETE FROM {PEND_ALC_TABLE} WHERE {where_sql}"
        ), where_params)
        deleted = int(res.rowcount or 0)
    finally:
        if tmp_ids:
            _drop_tmp(conn, tmp_ids)

    if rows_to_revert:
        try:
            apply_pend_alc_delta(conn, rows_to_revert, sign=-1)
        except Exception as e:
            logger.warning(f"[revert] -1 delta skipped: {e}")

    logger.info(
        f"[revert] manual: deleted {deleted} rows "
        f"(by {'session_id=' + session_id if session_id else 'inserted_ids'})"
    )
    return {"pend_alc_rows_deleted": deleted}


def _revert_approve(conn, payload: Dict) -> Dict:
    """Reverse `approve_parked` end-to-end so the session lands back in the
    Parked Runs queue as if approve never happened.

    Steps (must run in this order — delta reads PEND_ALC before DELETE):
      1. Apply -1 MSA/Grid delta straight from PEND_ALC by SESSION_ID
         (set-based — no Python round-trip).
      2. DELETE FROM ARS_PEND_ALC by SESSION_ID.
      3. Restore ARS_NL_TBL_HOLD_TRACKING from the pre-approve snapshot via
         `_revert_hold_tracking`.
      4. Demote HISTORY → PARKED for all six snapshot targets via
         `revert_approved_to_parked` so the user can re-Approve or Reject.

    Returns `_skip_post_bootstrap: True` so `revert_operation` skips its
    full-table bootstrap_grid/msa_pend_sync — the scoped delta above is
    already correct and the bootstraps were the slow part of revert.
    """
    session_id = payload.get("session_id")
    if not session_id:
        return {"pend_alc_rows_deleted": 0,
                "error":                 "missing session_id in payload"}

    result: Dict = {"_skip_post_bootstrap": True}

    # 1. -1 MSA/Grid delta — set-based, reads PEND_ALC directly.
    try:
        result["msa_delta"] = apply_pend_alc_delta(
            conn, sign=-1, from_session_id=session_id,
        )
    except Exception as e:
        logger.warning(f"[revert] APPROVE -1 delta skipped: {e}")
        result["msa_delta_error"] = str(e)

    # 2. Delete the PEND rows.
    res = conn.execute(text(
        f"DELETE FROM {PEND_ALC_TABLE} WHERE SESSION_ID = :sid"
    ), {"sid": session_id})
    result["pend_alc_rows_deleted"] = int(res.rowcount or 0)
    conn.commit()

    # 3. Restore HOLD tracking.
    try:
        from app.services.parked_history import _revert_hold_tracking
        result["hold_revert"] = _revert_hold_tracking(conn, session_id)
    except Exception as e:
        logger.warning(f"[revert] APPROVE hold-tracking revert skipped: {e}")
        result["hold_revert_error"] = str(e)

    # 3b. Re-seed MSA HOLD_QTY/FNL_Q from the restored tracking rows
    # (type-aware, session-scoped). Without this the hold-driven share of
    # FNL_Q stayed deducted after a revert until the next sync/regeneration
    # (observed 2026-07-10: ~1.3k residual on the FRESH pool after the E2E
    # approve→revert round-trip). _skip_post_bootstrap only suppresses the
    # heavy FULL bootstraps; this scoped re-sync is cheap and closes the gap.
    try:
        result["hold_resync"] = bootstrap_msa_hold_sync(conn, session_id=session_id)
    except Exception as e:
        logger.warning(f"[revert] APPROVE scoped hold re-sync skipped: {e}")
        result["hold_resync_error"] = str(e)

    # 4. Demote HISTORY → PARKED for all six targets so the session
    #    reappears in the Parked Runs UI for re-review.
    try:
        from app.services.parked_history import revert_approved_to_parked
        result["demoted_by_table"] = revert_approved_to_parked(conn, session_id)
        conn.commit()
    except Exception as e:
        logger.warning(f"[revert] APPROVE history→parked demote failed: {e}")
        result["demote_error"] = str(e)

    # 5. Clear EVERY active (non-reverted) APPROVE op for this session, not
    #    just the one clicked. The once-only guard in approve_parked now
    #    keeps it to one op per session going forward, but this also heals
    #    sessions double-approved before that guard existed (e.g.
    #    20260713_164356_383, whose sibling OP stayed "active" after its twin
    #    was reverted, blocking a legitimate re-approve). Idempotent — the
    #    clicked op is re-stamped by revert_operation afterward, harmlessly.
    try:
        sib = conn.execute(text(f"""
            UPDATE {OPERATIONS_TABLE}
               SET REVERTED_AT = GETDATE(),
                   REVERTED_BY = ISNULL(REVERTED_BY, 'system'),
                   REVERT_NOTE = ISNULL(REVERT_NOTE,
                       'auto-cleared: sibling APPROVE reverted for same session')
             WHERE OP_TYPE = 'APPROVE'
               AND OP_KEY  = :sid
               AND REVERTED_AT IS NULL
        """), {"sid": session_id})
        result["sibling_approve_ops_cleared"] = int(sib.rowcount or 0)
        conn.commit()
    except Exception as e:
        logger.warning(f"[revert] APPROVE sibling-op cleanup skipped: {e}")

    logger.info(
        f"[revert] APPROVE session={session_id}: "
        f"deleted {result['pend_alc_rows_deleted']} pend rows, "
        f"demoted {result.get('demoted_by_table')}"
    )
    return result


# ---------------------------------------------------------------------------
# APPROVE_1SZ — a 1SZ ALC session approved into the ledger
# (sz1_approve_service.approve). SESSION_ID = '1SZ-<1SZ session id>',
# SOURCE / ALLOC_MODE = '1SZ'. Its revert touches ONLY the ledger, MSA / grid
# and the 1SZ session: there is no listing hold tracking or listing history
# behind a 1SZ approval, so none of _revert_approve's steps 3-4 apply.
# ---------------------------------------------------------------------------
def _check_approve_1sz_revert(conn, op: Dict) -> List[str]:
    """Same gate as APPROVE: refused once any of its rows has BDC_QTY > 0 or
    DO_QTY > 0. Also refused when the 1SZ session is no longer APPROVED."""
    errors = _check_approve_revert(conn, op)
    sz1_sid = op["payload"].get("sz1_session_id")
    if sz1_sid:
        st = conn.execute(text(
            "SELECT STATUS FROM ARS_SZ1_SESSION WHERE SESSION_ID = :s"
        ), {"s": sz1_sid}).scalar()
        if st is not None and st != "APPROVED":
            errors.append(f"1SZ session {sz1_sid} is {st}, not APPROVED.")
    return errors


def _revert_approve_1sz(conn, payload: Dict, reverted_by: Optional[str] = None,
                        op_id: Optional[int] = None) -> Dict:
    """Undo a 1SZ approval in ONE transaction (revert_operation commits it):
      1. lock the 1SZ session; re-check no row was BDC'd / DO'd (U-locked);
      2. -1 MSA / grid delta from the session's PEND rows;
      3. DELETE those PEND rows;
      4. 1SZ session back to PARKED + 1SZ balances re-applied.
    Raises instead of swallowing, so a failure rolls everything back."""
    from app.services import sz1_approve_service as A
    session_id = payload.get("session_id")
    if not session_id or not str(session_id).startswith(A.PEND_PREFIX):
        raise ValueError(f"APPROVE_1SZ payload has no 1SZ session id: {session_id!r}")
    sz1_sid = payload.get("sz1_session_id") or str(session_id)[len(A.PEND_PREFIX):]

    A.lock_session(conn, sz1_sid)
    bad = conn.execute(text(f"""
        SELECT COUNT(*) FROM {PEND_ALC_TABLE} WITH (UPDLOCK, HOLDLOCK)
         WHERE SESSION_ID = :sid AND (BDC_QTY > 0 OR DO_QTY > 0)
    """), {"sid": session_id}).scalar() or 0
    if bad:
        raise ValueError(f"{bad} row(s) of {session_id} were BDC'd or DO'd meanwhile; revert refused.")

    result: Dict = {"_skip_post_bootstrap": True}     # the scoped delta is exact
    delta = apply_pend_alc_delta(A.NoCommit(conn), sign=-1, from_session_id=session_id)
    if delta.get("error"):
        raise RuntimeError(f"APPROVE_1SZ -1 delta failed: {delta['error']}")
    A.assert_txn_alive(conn)
    result["msa_delta"] = delta

    res = conn.execute(text(
        f"DELETE FROM {PEND_ALC_TABLE} WHERE SESSION_ID = :sid"
    ), {"sid": session_id})
    result["pend_alc_rows_deleted"] = int(res.rowcount or 0)

    result["sz1"] = A.reopen_after_revert(conn, sz1_sid, session_id, reverted_by, op_id)

    # Any other still-active APPROVE_1SZ op for the same key goes with it.
    sib = conn.execute(text(f"""
        UPDATE {OPERATIONS_TABLE}
           SET REVERTED_AT = GETDATE(), REVERTED_BY = ISNULL(REVERTED_BY, 'system'),
               REVERT_NOTE = ISNULL(REVERT_NOTE, 'auto-cleared: sibling APPROVE_1SZ reverted')
         WHERE OP_TYPE = 'APPROVE_1SZ' AND OP_KEY = :sid AND REVERTED_AT IS NULL
           AND OP_ID <> ISNULL(:op, -1)
    """), {"sid": session_id, "op": op_id})
    result["sibling_ops_cleared"] = int(sib.rowcount or 0)
    A.assert_txn_alive(conn)
    logger.info(
        f"[revert] APPROVE_1SZ {session_id}: deleted "
        f"{result['pend_alc_rows_deleted']} pend rows; 1SZ {sz1_sid} re-parked"
    )
    return result


# ---------------------------------------------------------------------------
# APPROVE_BBA — a BIN2BIN ALC session approved into the ledger
# (bba_approve_service.approve). SESSION_ID = 'BBA-<BIN2BIN session id>',
# SOURCE / ALLOC_MODE = 'BIN2BIN'. Its revert touches the ledger, MSA / grid,
# the BIN2BIN session and its bin locks (ACTIVE → RELEASED). Same shape as
# APPROVE_1SZ above.
# ---------------------------------------------------------------------------
def _check_approve_bba_revert(conn, op: Dict) -> List[str]:
    """Same gate as APPROVE (no row BDC'd or DO'd), plus the BIN2BIN side: the
    session must still be APPROVED and none of its bins DISPATCHED."""
    from app.services import bba_approve_service as A
    errors = _check_approve_revert(conn, op)
    sid = op["payload"].get("bba_session_id")
    if sid:
        errors += A.revert_blockers(conn, sid)
    return errors


def _revert_approve_bba(conn, payload: Dict, reverted_by: Optional[str] = None,
                        op_id: Optional[int] = None) -> Dict:
    """Undo a BIN2BIN approval in ONE transaction (revert_operation commits it):
      1. lock the BIN2BIN session; re-check no row was BDC'd / DO'd (U-locked);
      2. -1 MSA / grid delta from the session's PEND rows;
      3. DELETE those PEND rows;
      4. its ACTIVE bin locks → RELEASED, the session back to PARKED.
    Raises instead of swallowing, so a failure rolls everything back."""
    from app.services import bba_approve_service as A
    session_id = payload.get("session_id")
    if not session_id or not str(session_id).startswith(A.PEND_PREFIX):
        raise ValueError(f"APPROVE_BBA payload has no BIN2BIN session id: {session_id!r}")
    bba_sid = payload.get("bba_session_id") or str(session_id)[len(A.PEND_PREFIX):]

    A.lock_session(conn, int(bba_sid))
    bad = conn.execute(text(f"""
        SELECT COUNT(*) FROM {PEND_ALC_TABLE} WITH (UPDLOCK, HOLDLOCK)
         WHERE SESSION_ID = :sid AND (BDC_QTY > 0 OR DO_QTY > 0)
    """), {"sid": session_id}).scalar() or 0
    if bad:
        raise ValueError(f"{bad} row(s) of {session_id} were BDC'd or DO'd meanwhile; revert refused.")

    result: Dict = {"_skip_post_bootstrap": True}     # the scoped delta is exact
    delta = apply_pend_alc_delta(A.NoCommit(conn), sign=-1, from_session_id=session_id)
    if delta.get("error"):
        raise RuntimeError(f"APPROVE_BBA -1 delta failed: {delta['error']}")
    A.assert_txn_alive(conn)
    result["msa_delta"] = delta

    res = conn.execute(text(
        f"DELETE FROM {PEND_ALC_TABLE} WHERE SESSION_ID = :sid"
    ), {"sid": session_id})
    result["pend_alc_rows_deleted"] = int(res.rowcount or 0)

    result["bba"] = A.reopen_after_revert(conn, bba_sid, session_id, reverted_by, op_id)

    sib = conn.execute(text(f"""
        UPDATE {OPERATIONS_TABLE}
           SET REVERTED_AT = GETDATE(), REVERTED_BY = ISNULL(REVERTED_BY, 'system'),
               REVERT_NOTE = ISNULL(REVERT_NOTE, 'auto-cleared: sibling APPROVE_BBA reverted')
         WHERE OP_TYPE = 'APPROVE_BBA' AND OP_KEY = :sid AND REVERTED_AT IS NULL
           AND OP_ID <> ISNULL(:op, -1)
    """), {"sid": session_id, "op": op_id})
    result["sibling_ops_cleared"] = int(sib.rowcount or 0)
    A.assert_txn_alive(conn)
    logger.info(
        f"[revert] APPROVE_BBA {session_id}: deleted "
        f"{result['pend_alc_rows_deleted']} pend rows; BIN2BIN {bba_sid} re-parked, "
        f"{result['bba'].get('locks_released', 0)} bin locks released"
    )
    return result


# ---------------------------------------------------------------------------
# ARS_STORE_BDC_SCHEDULE — Mon-Sat schedule for BDC generation per store.
# Each store has 6 boolean columns: stores marked 1 for a given day will be
# picked up by the schedule-aware /bdc-generate endpoint when the user picks
# that day.  Sunday is intentionally absent.
# ---------------------------------------------------------------------------
SCHEDULE_TABLE = "ARS_STORE_BDC_SCHEDULE"

_SCHEDULE_DDL = f"""
IF OBJECT_ID('dbo.{SCHEDULE_TABLE}','U') IS NULL
CREATE TABLE dbo.{SCHEDULE_TABLE} (
    ST_CD       NVARCHAR(20)  NOT NULL,
    ST_NAME     NVARCHAR(100) NULL,
    MON         BIT           NOT NULL DEFAULT 0,
    TUE         BIT           NOT NULL DEFAULT 0,
    WED         BIT           NOT NULL DEFAULT 0,
    THU         BIT           NOT NULL DEFAULT 0,
    FRI         BIT           NOT NULL DEFAULT 0,
    SAT         BIT           NOT NULL DEFAULT 0,
    IS_ACTIVE   BIT           NOT NULL DEFAULT 1,
    UPDATED_AT  DATETIME      NOT NULL DEFAULT GETDATE(),
    UPDATED_BY  NVARCHAR(100) NULL,
    CONSTRAINT PK_ARS_STORE_BDC_SCHEDULE PRIMARY KEY (ST_CD)
)
"""

# weekday() returns 0=Mon ... 6=Sun. Use this to pick the column.
DOW_COLUMNS = ["MON", "TUE", "WED", "THU", "FRI", "SAT"]


def ensure_schedule_table(conn) -> None:
    """Idempotent: create ARS_STORE_BDC_SCHEDULE if missing."""
    conn.execute(text(_SCHEDULE_DDL))
    conn.commit()


def get_stores_for_date(conn, date_str: str) -> List[str]:
    """Return list of ST_CD scheduled to receive BDC for the given date.

    date_str: 'YYYY-MM-DD'. Sunday returns empty list (we don't run BDC on Sun).
    """
    import datetime as _dt
    try:
        d = _dt.date.fromisoformat(date_str)
    except Exception:
        return []
    dow = d.weekday()  # 0=Mon, 6=Sun
    if dow >= 6:
        return []
    col = DOW_COLUMNS[dow]
    ensure_schedule_table(conn)
    rows = conn.execute(text(f"""
        SELECT ST_CD FROM {SCHEDULE_TABLE}
        WHERE IS_ACTIVE = 1 AND [{col}] = 1
        ORDER BY ST_CD
    """)).fetchall()
    return [r[0] for r in rows]


STORE_MASTER_TABLE = "Master_ALC_INPUT_ST_MASTER"


def list_schedules(conn) -> List[Dict]:
    """Return all schedule rows joined with Master_ALC_INPUT_ST_MASTER.

    Each row carries a `master_status`:
      - 'OK'      : exists in both schedule + master
      - 'EXTRA'   : in schedule but not in master (manual entry / typo)
      - 'MISSING' : in master but no schedule row yet (needs config)

    Master fields (RDC, HUB, ST_STATUS, ST_NM, LISTING, OP_DT) are also included
    when present; the page shows the store name from the master (master_name).
    st_name is the schedule's own stored name, unchanged (the page sends it back
    as it is, so a Save never rewrites it). Sorting: HUB asc, then ST_CD asc.
    Missing-from-master rows show last within each HUB group.
    """
    ensure_schedule_table(conn)

    # Detect master table + the optional columns it has; if absent fall back to
    # schedule-only listing.
    mcols = {r[0].upper() for r in conn.execute(text("""
        SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t
    """), {"t": STORE_MASTER_TABLE}).fetchall()}
    has_master = "ST_CD" in mcols

    if not has_master:
        rows = conn.execute(text(f"""
            SELECT ST_CD, ST_NAME, MON, TUE, WED, THU, FRI, SAT,
                   IS_ACTIVE, UPDATED_AT, UPDATED_BY,
                   NULL AS RDC, NULL AS HUB, NULL AS ST_STATUS,
                   NULL AS MASTER_NAME, 'OK' AS STATUS_FLAG,
                   NULL AS LISTING, NULL AS OP_DT
            FROM {SCHEDULE_TABLE}
            ORDER BY ST_CD
        """)).fetchall()
    else:
        def mcol(c: str, alias: str = "M") -> str:
            return f"{alias}.[{c}]" if c in mcols else "NULL"
        # FULL OUTER JOIN — covers MISSING (in master, not in schedule),
        # EXTRA (in schedule, not in master), and OK (both).
        rows = conn.execute(text(f"""
            SELECT
                ISNULL(S.ST_CD, M.ST_CD)       AS ST_CD,
                S.ST_NAME, S.MON, S.TUE, S.WED, S.THU, S.FRI, S.SAT,
                S.IS_ACTIVE, S.UPDATED_AT, S.UPDATED_BY,
                {mcol('RDC')}, {mcol('HUB')}, {mcol('ST_STATUS')}, {mcol('ST_NM')} AS MASTER_NAME,
                CASE
                    WHEN M.ST_CD IS NULL THEN 'EXTRA'
                    WHEN S.ST_CD IS NULL THEN 'MISSING'
                    ELSE 'OK'
                END                              AS STATUS_FLAG,
                {mcol('LISTING')} AS LISTING, {mcol('OP_DT')} AS OP_DT
            FROM {SCHEDULE_TABLE} S
            FULL OUTER JOIN dbo.{STORE_MASTER_TABLE} M
                ON S.ST_CD = M.ST_CD
            ORDER BY {"ISNULL(M.HUB, 'zzz_NO_HUB')," if "HUB" in mcols else ""}
                     ISNULL(S.ST_CD, M.ST_CD)
        """)).fetchall()

    def _day(v):
        if v is None or v == "":
            return None
        return v.date().isoformat() if hasattr(v, "date") and callable(v.date) else str(v)[:10]

    def _listing(v):
        if v is None or v == "":
            return None
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None

    return [
        {
            "st_cd":         r[0],
            "st_name":       r[1],            # the schedule's own name, as stored
            "mon":           bool(r[2]) if r[2] is not None else False,
            "tue":           bool(r[3]) if r[3] is not None else False,
            "wed":           bool(r[4]) if r[4] is not None else False,
            "thu":           bool(r[5]) if r[5] is not None else False,
            "fri":           bool(r[6]) if r[6] is not None else False,
            "sat":           bool(r[7]) if r[7] is not None else False,
            "is_active":     bool(r[8]) if r[8] is not None else True,
            "updated_at":    r[9].isoformat() if r[9] else None,   # GETDATE() on HOPC866 = IST
            "updated_by":    r[10],
            "rdc":           r[11],
            "hub":           r[12],
            "st_status":     r[13],
            "master_status": r[15],
            "master_name":   r[14],
            "listing":       _listing(r[16]),
            "op_dt":         _day(r[17]),
        }
        for r in rows
    ]


def schedule_sources(conn, sys_conn=None) -> Dict:
    """Where the BDC Schedule page's figures come from, with live counts and the
    last change of each source — the page's "Where this data comes from" panel.

    conn     = Rep_Data (schedule + store master).
    sys_conn = the system database, for the store master's upload / edit log
               (audit_log, written by Data Management › Upload Data and Data Editor).
               audit_log.changed_at is still UTC (Time Standard T-09, not switched):
               it is turned into IST here — drop that when T-09 switches.
    """
    from app.core.ist_time import utc_to_ist

    ensure_schedule_table(conn)

    def one(sql: str, **p):
        try:
            return conn.execute(text(sql), p).fetchone()
        except Exception as e:                      # a source missing must not hide the others
            logger.warning(f"[schedule_sources] {e}")
            return None

    def iso(v):
        return v.isoformat() if v is not None and hasattr(v, "isoformat") else (str(v) if v is not None else None)

    s = one(f"""SELECT COUNT(*), SUM(CASE WHEN IS_ACTIVE = 1 THEN 1 ELSE 0 END)
                FROM dbo.{SCHEDULE_TABLE}""")
    last = one(f"""SELECT TOP 1 UPDATED_AT, UPDATED_BY FROM dbo.{SCHEDULE_TABLE}
                   ORDER BY UPDATED_AT DESC""")
    aud = one(f"""IF OBJECT_ID('dbo.{SCHEDULE_AUDIT_TABLE}','U') IS NOT NULL
                  SELECT TOP 1 CHANGE_TIME, USER_NAME, SOURCE,
                         (SELECT COUNT(*) FROM dbo.{SCHEDULE_AUDIT_TABLE})
                  FROM dbo.{SCHEDULE_AUDIT_TABLE} ORDER BY CHANGE_TIME DESC, LOG_ID DESC""")
    schedule = {
        "table": SCHEDULE_TABLE,
        "rows": int(s[0] or 0) if s else 0,
        "active": int(s[1] or 0) if s else 0,
        "last_change_at": iso(last[0]) if last else None,
        "last_change_by": last[1] if last else None,
        "audit_table": SCHEDULE_AUDIT_TABLE,
        "audit_rows": int(aud[3] or 0) if aud else 0,
        "last_audit_source": aud[2] if aud else None,
    }

    mcols = {r[0].upper() for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"),
        {"t": STORE_MASTER_TABLE}).fetchall()}
    master: Dict = {"table": STORE_MASTER_TABLE, "exists": "ST_CD" in mcols}
    if master["exists"]:
        has = lambda c: c in mcols                                  # noqa: E731
        m = one(f"""SELECT COUNT(*),
                           {"COUNT(DISTINCT HUB)" if has("HUB") else "0"},
                           {"COUNT(DISTINCT RDC)" if has("RDC") else "0"},
                           {"SUM(CASE WHEN LISTING = 1 THEN 1 ELSE 0 END)" if has("LISTING") else "NULL"}
                    FROM dbo.{STORE_MASTER_TABLE}""")
        sched_not_master = one(f"""SELECT COUNT(*) FROM dbo.{SCHEDULE_TABLE} S WHERE NOT EXISTS
                                   (SELECT 1 FROM dbo.{STORE_MASTER_TABLE} M WHERE M.ST_CD = S.ST_CD)""")
        master_not_sched = one(f"""SELECT COUNT(*) FROM dbo.{STORE_MASTER_TABLE} M WHERE NOT EXISTS
                                   (SELECT 1 FROM dbo.{SCHEDULE_TABLE} S WHERE S.ST_CD = M.ST_CD)""")
        master.update({
            "rows": int(m[0] or 0) if m else 0,
            "hubs": int(m[1] or 0) if m else 0,
            "rdcs": int(m[2] or 0) if m else 0,
            "listed": (int(m[3]) if m and m[3] is not None else None),
            "extra": int(sched_not_master[0] or 0) if sched_not_master else 0,
            "missing": int(master_not_sched[0] or 0) if master_not_sched else 0,
        })

    # the store master's last upload and last single-cell edit (audit_log, UTC → IST)
    def _ist(v):
        if v is None:
            return None
        return utc_to_ist(v).replace(tzinfo=None).isoformat()

    master["last_upload"] = None
    master["last_edit"] = None
    if sys_conn is not None and master["exists"]:
        try:
            up = sys_conn.execute(text("""
                SELECT TOP 1 changed_at, changed_by, row_count, notes FROM audit_log
                WHERE table_name = :t AND action_type = 'BULK_UPLOAD'
                ORDER BY changed_at DESC, id DESC"""), {"t": STORE_MASTER_TABLE}).fetchone()
            ed = sys_conn.execute(text("""
                SELECT TOP 1 changed_at, changed_by, changed_columns, record_primary_key FROM audit_log
                WHERE table_name = :t AND action_type = 'UPDATE'
                ORDER BY changed_at DESC, id DESC"""), {"t": STORE_MASTER_TABLE}).fetchone()
            if up:
                master["last_upload"] = {"at": _ist(up[0]), "by": up[1], "rows": up[2], "note": up[3]}
            if ed:
                master["last_edit"] = {"at": _ist(ed[0]), "by": ed[1], "columns": ed[2], "key": ed[3]}
        except Exception as e:
            logger.warning(f"[schedule_sources] audit_log not read: {e}")

    return {"schedule": schedule, "store_master": master}


# ---------------------------------------------------------------------------
# ARS_STORE_BDC_SCHEDULE_AUDIT — field-level audit log for the schedule.
# One row per (FIELD changed) per (store touched in a save). A single Save
# button click might write 24 stores × 4 changed fields = 96 audit rows,
# all sharing the same BATCH_ID so the UI can group them as one event.
# ---------------------------------------------------------------------------
SCHEDULE_AUDIT_TABLE = "ARS_STORE_BDC_SCHEDULE_AUDIT"

_SCHEDULE_AUDIT_DDL = f"""
IF OBJECT_ID('dbo.{SCHEDULE_AUDIT_TABLE}','U') IS NULL
CREATE TABLE dbo.{SCHEDULE_AUDIT_TABLE} (
    LOG_ID        BIGINT IDENTITY(1,1),
    CHANGE_TIME   DATETIME       NOT NULL DEFAULT GETDATE(),
    ST_CD         NVARCHAR(20)   NOT NULL,
    ACTION        NVARCHAR(10)   NOT NULL,   -- INSERT / UPDATE / DELETE
    SOURCE        NVARCHAR(20)   NOT NULL DEFAULT 'API',
    BATCH_ID      NVARCHAR(50)   NULL,
    USER_NAME     NVARCHAR(100)  NULL,
    FIELD         NVARCHAR(50)   NOT NULL,
    OLD_VALUE     NVARCHAR(100)  NULL,
    NEW_VALUE     NVARCHAR(100)  NULL,
    NOTE          NVARCHAR(500)  NULL,
    CONSTRAINT PK_ARS_STORE_BDC_SCHEDULE_AUDIT PRIMARY KEY (LOG_ID)
)
"""

_SCHEDULE_AUDIT_INDEXES = [
    ("IX_ARS_SCHED_AUDIT_time",
     f"ON dbo.{SCHEDULE_AUDIT_TABLE} (CHANGE_TIME DESC)"),
    ("IX_ARS_SCHED_AUDIT_st_cd",
     f"ON dbo.{SCHEDULE_AUDIT_TABLE} (ST_CD, CHANGE_TIME DESC)"),
    ("IX_ARS_SCHED_AUDIT_batch",
     f"ON dbo.{SCHEDULE_AUDIT_TABLE} (BATCH_ID)"),
    ("IX_ARS_SCHED_AUDIT_user",
     f"ON dbo.{SCHEDULE_AUDIT_TABLE} (USER_NAME, CHANGE_TIME DESC)"),
]


def ensure_schedule_audit_table(conn) -> None:
    """Idempotent: create ARS_STORE_BDC_SCHEDULE_AUDIT + indexes."""
    conn.execute(text(_SCHEDULE_AUDIT_DDL))
    for idx_name, idx_def in _SCHEDULE_AUDIT_INDEXES:
        conn.execute(text(f"""
            IF NOT EXISTS (
                SELECT 1 FROM sys.indexes
                WHERE name = '{idx_name}'
                  AND object_id = OBJECT_ID('dbo.{SCHEDULE_AUDIT_TABLE}')
            )
            CREATE INDEX {idx_name} {idx_def}
        """))
    conn.commit()


# Fields tracked by the audit log. Order matches the table.
_SCHED_AUDIT_FIELDS = [
    "ST_NAME", "MON", "TUE", "WED", "THU", "FRI", "SAT", "IS_ACTIVE",
]

def _sched_audit_value(v) -> Optional[str]:
    """Stringify a value for OLD_VALUE / NEW_VALUE storage."""
    if v is None: return None
    if isinstance(v, bool): return "1" if v else "0"
    return str(v)

def _insert_audit_rows(conn, audit_rows: List[Dict]) -> None:
    """Bulk-insert audit rows in one round-trip."""
    if not audit_rows:
        return
    conn.execute(text(f"""
        INSERT INTO {SCHEDULE_AUDIT_TABLE}
            (ST_CD, ACTION, SOURCE, BATCH_ID, USER_NAME,
             FIELD, OLD_VALUE, NEW_VALUE, NOTE)
        VALUES
            (:st_cd, :action, :source, :batch, :user,
             :field, :old, :new, :note)
    """), audit_rows)


def upsert_schedules(
    conn, rows: List[Dict],
    updated_by: Optional[str] = None,
    source: str = "API",
    note: Optional[str] = None,
) -> Dict:
    """Bulk upsert store schedules + write per-field audit rows.

    For each input row we SELECT the existing values, diff per field, and
    write one audit row per changed field. A single BATCH_ID groups all
    audit rows from one call so the UI can show "Bulk save: 96 changes".

    Returns:
        { touched: int, inserted: int, updated: int,
          batch_id: str, audit_rows_written: int }
    """
    if not rows:
        return {"touched": 0, "inserted": 0, "updated": 0,
                "batch_id": None, "audit_rows_written": 0}
    ensure_schedule_table(conn)
    ensure_schedule_audit_table(conn)

    batch_id = uuid.uuid4().hex[:12]
    audit_rows: List[Dict] = []
    touched = inserted = updated = 0

    for r in rows:
        st_cd = str(r.get("st_cd") or "").strip()
        if not st_cd:
            continue

        # Normalize incoming values
        new_vals = {
            "ST_NAME":   (r.get("st_name") or None),
            "MON":       1 if r.get("mon") else 0,
            "TUE":       1 if r.get("tue") else 0,
            "WED":       1 if r.get("wed") else 0,
            "THU":       1 if r.get("thu") else 0,
            "FRI":       1 if r.get("fri") else 0,
            "SAT":       1 if r.get("sat") else 0,
            "IS_ACTIVE": 0 if r.get("is_active") is False else 1,
        }

        # Read current state
        existing = conn.execute(text(f"""
            SELECT ST_NAME, MON, TUE, WED, THU, FRI, SAT, IS_ACTIVE
            FROM {SCHEDULE_TABLE} WHERE ST_CD = :st
        """), {"st": st_cd}).fetchone()

        action = "INSERT" if existing is None else "UPDATE"

        # Diff per field
        old_vals = {}
        if existing is not None:
            for i, f in enumerate(_SCHED_AUDIT_FIELDS):
                old_vals[f] = existing[i]
        for f in _SCHED_AUDIT_FIELDS:
            new_v = new_vals[f]
            old_v = old_vals.get(f)
            # Coerce bit columns from DB to int for compare
            if isinstance(old_v, bool):
                old_v = 1 if old_v else 0
            if action == "INSERT":
                # Skip logging "False/empty" defaults on insert — only log
                # actually-set fields so the audit trail isn't noisy.
                if new_v in (None, 0, "", False):
                    continue
            else:
                if old_v == new_v:
                    continue
            audit_rows.append({
                "st_cd":  st_cd,
                "action": action,
                "source": source,
                "batch":  batch_id,
                "user":   updated_by,
                "field":  f,
                "old":    _sched_audit_value(old_v),
                "new":    _sched_audit_value(new_v),
                "note":   (note or "")[:500] or None,
            })

        # Apply the upsert
        params = {
            "st_cd":   st_cd,
            "name":    new_vals["ST_NAME"],
            "mon":     new_vals["MON"],   "tue": new_vals["TUE"],
            "wed":     new_vals["WED"],   "thu": new_vals["THU"],
            "fri":     new_vals["FRI"],   "sat": new_vals["SAT"],
            "active":  new_vals["IS_ACTIVE"],
            "by":      updated_by,
        }
        conn.execute(text(f"""
            MERGE {SCHEDULE_TABLE} AS T
            USING (SELECT :st_cd AS ST_CD) AS S ON T.ST_CD = S.ST_CD
            WHEN MATCHED THEN UPDATE SET
                ST_NAME=:name, MON=:mon, TUE=:tue, WED=:wed,
                THU=:thu, FRI=:fri, SAT=:sat, IS_ACTIVE=:active,
                UPDATED_AT=GETDATE(), UPDATED_BY=:by
            WHEN NOT MATCHED THEN INSERT
                (ST_CD, ST_NAME, MON, TUE, WED, THU, FRI, SAT, IS_ACTIVE, UPDATED_BY)
                VALUES (:st_cd, :name, :mon, :tue, :wed, :thu, :fri, :sat, :active, :by);
        """), params)
        touched += 1
        if action == "INSERT": inserted += 1
        else:                  updated  += 1

    _insert_audit_rows(conn, audit_rows)
    conn.commit()

    return {
        "touched":            touched,
        "inserted":           inserted,
        "updated":            updated,
        "batch_id":           batch_id,
        "audit_rows_written": len(audit_rows),
    }


def delete_schedule(
    conn, st_cd: str,
    user: Optional[str] = None,
    source: str = "API",
    note: Optional[str] = None,
) -> Dict:
    """Hard-delete a schedule row + write per-field audit rows so the
    deleted state can be reconstructed later from the audit log."""
    ensure_schedule_table(conn)
    ensure_schedule_audit_table(conn)

    existing = conn.execute(text(f"""
        SELECT ST_NAME, MON, TUE, WED, THU, FRI, SAT, IS_ACTIVE
        FROM {SCHEDULE_TABLE} WHERE ST_CD = :s
    """), {"s": st_cd}).fetchone()

    if existing is None:
        return {"deleted": 0, "batch_id": None, "audit_rows_written": 0}

    batch_id = uuid.uuid4().hex[:12]
    audit_rows = []
    for i, f in enumerate(_SCHED_AUDIT_FIELDS):
        v = existing[i]
        if isinstance(v, bool): v = 1 if v else 0
        if v in (None, 0, ""):
            continue  # skip logging fields that were already at default
        audit_rows.append({
            "st_cd":  st_cd,
            "action": "DELETE",
            "source": source,
            "batch":  batch_id,
            "user":   user,
            "field":  f,
            "old":    _sched_audit_value(v),
            "new":    None,
            "note":   (note or "")[:500] or None,
        })

    res = conn.execute(text(
        f"DELETE FROM {SCHEDULE_TABLE} WHERE ST_CD = :s"
    ), {"s": st_cd})
    _insert_audit_rows(conn, audit_rows)
    conn.commit()
    return {
        "deleted":            int(res.rowcount or 0),
        "batch_id":           batch_id,
        "audit_rows_written": len(audit_rows),
    }


def list_schedule_audit(
    conn, st_cd: Optional[str] = None,
    user: Optional[str] = None,
    source: Optional[str] = None,    # CSV: 'UI,CSV_IMPORT'
    action: Optional[str] = None,    # CSV
    field:  Optional[str] = None,    # CSV
    batch_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to:   Optional[str] = None,
    page: int = 1, page_size: int = 100,
    sort_by: str = "change_time", sort_dir: str = "desc",
) -> Dict:
    """Paged audit log query."""
    ensure_schedule_audit_table(conn)

    sortable = {
        "change_time": "CHANGE_TIME",
        "st_cd":       "ST_CD",
        "user":        "USER_NAME",
        "source":      "SOURCE",
        "action":      "ACTION",
        "field":       "FIELD",
        "batch_id":    "BATCH_ID",
    }
    order_col = sortable.get(sort_by, "CHANGE_TIME")
    order_dir = "ASC" if sort_dir == "asc" else "DESC"

    where = ["1=1"]
    params: dict = {}

    def _multi(col, csv, prefix):
        if not csv: return
        vals = [v.strip() for v in csv.split(",") if v.strip()]
        if not vals: return
        phs = ",".join(f":{prefix}{i}" for i in range(len(vals)))
        where.append(f"{col} IN ({phs})")
        for i, v in enumerate(vals):
            params[f"{prefix}{i}"] = v

    if st_cd:
        where.append("ST_CD = :st"); params["st"] = st_cd
    if user:
        where.append("USER_NAME LIKE :u"); params["u"] = f"%{user}%"
    if batch_id:
        where.append("BATCH_ID = :b"); params["b"] = batch_id
    if date_from:
        where.append("CHANGE_TIME >= :df"); params["df"] = date_from
    if date_to:
        where.append("CHANGE_TIME < DATEADD(day,1,:dt)"); params["dt"] = date_to
    _multi("SOURCE", source, "fsrc")
    _multi("ACTION", action, "fact")
    _multi("FIELD",  field,  "ffld")

    where_sql = "WHERE " + " AND ".join(where)
    offset = (page - 1) * page_size
    params["offset"] = offset
    params["psize"]  = page_size

    total = conn.execute(text(f"""
        SELECT COUNT(*) FROM {SCHEDULE_AUDIT_TABLE} {where_sql}
    """), params).scalar() or 0

    rows = conn.execute(text(f"""
        SELECT LOG_ID, CHANGE_TIME, ST_CD, ACTION, SOURCE, BATCH_ID,
               USER_NAME, FIELD, OLD_VALUE, NEW_VALUE, NOTE
        FROM {SCHEDULE_AUDIT_TABLE}
        {where_sql}
        ORDER BY {order_col} {order_dir}, LOG_ID DESC
        OFFSET :offset ROWS FETCH NEXT :psize ROWS ONLY
    """), params).fetchall()

    total_pages = max(1, (int(total) + page_size - 1) // page_size)

    return {
        "total_rows":  int(total),
        "page":        page,
        "page_size":   page_size,
        "total_pages": total_pages,
        "data": [
            {
                "log_id":      int(r[0]),
                "change_time": r[1].isoformat() if r[1] else None,
                "st_cd":       r[2],
                "action":      r[3],
                "source":      r[4],
                "batch_id":    r[5],
                "user":        r[6],
                "field":       r[7],
                "old_value":   r[8],
                "new_value":   r[9],
                "note":        r[10],
            }
            for r in rows
        ],
    }

# All non-computed columns that must exist; order matters for NOT NULL + DEFAULT
_ENSURE_COLS = [
    ("SESSION_ID",     "NVARCHAR(50)   NOT NULL DEFAULT ''"),
    # RDC     = the store's own warehouse (store master, by ST_CD).
    # SRC_RDC = the dispatch warehouse; MSA, BDC and DO key on it through
    #           src_rdc_sql(). Nullable so adding it to a 22M-row table is a
    #           metadata-only change; rows that predate it are backfilled by
    #           scripts/041_src_rdc_concept.py and resolve through the
    #           fallback in the meantime.
    # History: SRC_RDC first existed 2026-09-21 → 2026-10-03, written but
    # never read, so MSA kept deducting the store's warehouse; 8274ede then
    # made RDC mean the dispatch warehouse instead. Reversed 2026-10-14.
    ("RDC",            "NVARCHAR(20)   NOT NULL DEFAULT ''"),
    ("SRC_RDC",        "NVARCHAR(20)   NULL"),
    ("ST_CD",          "NVARCHAR(20)   NULL"),
    ("ARTICLE_NUMBER", "NVARCHAR(30)   NOT NULL DEFAULT ''"),
    ("MAJ_CAT",        "NVARCHAR(50)   NULL"),
    ("GEN_ART_NUMBER", "NVARCHAR(30)   NULL"),
    ("CLR",            "NVARCHAR(20)   NULL"),
    ("ALLOC_MODE",     "NVARCHAR(10)   NOT NULL DEFAULT 'AUTO'"),
    ("SOURCE",         "NVARCHAR(20)   NOT NULL DEFAULT 'AUTO'"),
    ("ALLOC_TYPE",     "NVARCHAR(10)   NULL"),
    ("ALLOC_QTY",      "FLOAT          NOT NULL DEFAULT 0"),
    ("BDC_QTY",        "FLOAT          NOT NULL DEFAULT 0"),
    ("DO_QTY",         "FLOAT          NOT NULL DEFAULT 0"),
    ("APPROVED_AT",    "DATETIME       NOT NULL DEFAULT GETDATE()"),
    ("LAST_BDC_AT",    "DATETIME       NULL"),
    ("DO_NUMBER",      "NVARCHAR(100)  NULL"),
    ("DO_UPLOADED_AT", "DATETIME       NULL"),
    ("LAST_DO_AT",     "DATETIME       NULL"),
    ("IS_CLOSED",      "BIT            NOT NULL DEFAULT 0"),
    ("REMARKS",        "NVARCHAR(500)  NULL"),
]


def ensure_pend_alc_table(conn) -> None:
    """Idempotent: create ARS_PEND_ALC with full schema if missing, or add any
    missing columns to an existing table (handles old-schema upgrades)."""
    if _TABLES_PREWARMED:
        return  # hot-path skip — startup already verified the schema
    # 1. Create table if it doesn't exist at all
    conn.execute(text(_DDL))

    # 2. Add any missing non-computed columns
    existing = {
        str(r[0]).upper()
        for r in conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_NAME = '{PEND_ALC_TABLE}'"
        )).fetchall()
    }

    # 2a. Add ID IDENTITY column + PK if missing (legacy tables predate it)
    if "ID" not in existing:
        try:
            conn.execute(text(
                f"ALTER TABLE dbo.{PEND_ALC_TABLE} "
                f"ADD [ID] BIGINT IDENTITY(1,1) NOT NULL"
            ))
            logger.info("[pend_alc] ensure_table: added IDENTITY column ID")
            # Add PK only if no PK exists yet
            has_pk = conn.execute(text(f"""
                SELECT COUNT(*) FROM sys.key_constraints
                WHERE parent_object_id = OBJECT_ID('dbo.{PEND_ALC_TABLE}')
                  AND type = 'PK'
            """)).scalar() or 0
            if not has_pk:
                conn.execute(text(
                    f"ALTER TABLE dbo.{PEND_ALC_TABLE} "
                    f"ADD CONSTRAINT PK_{PEND_ALC_TABLE} PRIMARY KEY (ID)"
                ))
                logger.info(f"[pend_alc] ensure_table: added PK_{PEND_ALC_TABLE}")
            existing.add("ID")
        except Exception as e:
            logger.warning(f"[pend_alc] ensure_table: add ID failed: {e}")

    for col_name, col_def in _ENSURE_COLS:
        if col_name.upper() not in existing:
            try:
                conn.execute(text(
                    f"ALTER TABLE dbo.{PEND_ALC_TABLE} ADD [{col_name}] {col_def}"
                ))
                logger.info(f"[pend_alc] ensure_table: added column {col_name}")
            except Exception as e:
                logger.warning(f"[pend_alc] ensure_table: add {col_name} failed: {e}")

    # 3. Add PEND_QTY computed column only after ALLOC_QTY and DO_QTY exist
    if "PEND_QTY" not in existing:
        # Re-check existing after step 2 additions
        existing2 = {
            str(r[0]).upper()
            for r in conn.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                f"WHERE TABLE_NAME = '{PEND_ALC_TABLE}'"
            )).fetchall()
        }
        if "ALLOC_QTY" in existing2 and "DO_QTY" in existing2:
            try:
                conn.execute(text(
                    f"ALTER TABLE dbo.{PEND_ALC_TABLE} "
                    f"ADD [PEND_QTY] AS (ALLOC_QTY - DO_QTY) PERSISTED"
                ))
                logger.info("[pend_alc] ensure_table: added computed column PEND_QTY")
            except Exception as e:
                logger.warning(f"[pend_alc] ensure_table: add PEND_QTY failed: {e}")

    conn.commit()

    # 4. Create missing indexes
    for idx_name, idx_def in _INDEXES:
        try:
            conn.execute(text(
                f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='{idx_name}') "
                f"CREATE INDEX {idx_name} {idx_def}"
            ))
        except Exception as e:
            logger.warning(f"[pend_alc] index {idx_name}: {e}")
    conn.commit()


_ST_MASTER = "Master_ALC_INPUT_ST_MASTER"


def _probe_rdc_col(conn) -> Optional[str]:
    """Return the RDC column name on the store master, or None.

    The store master maps a store (ST_CD / WERKS) to its own warehouse (RDC).
    The column name varies by deployment.
    """
    for candidate in ("RDC", "WAREHOUSE", "HUB", "WH_CD"):
        found = conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = :t AND COLUMN_NAME = :c"
        ), {"t": _ST_MASTER, "c": candidate}).scalar() or 0
        if found:
            return candidate
    return None


_STORE_RDC_COL: Dict[str, Optional[str]] = {}


def store_rdc_sql(conn, st_cd_expr: str, fallback_expr: str) -> str:
    """SQL for the store's own warehouse (the RDC column on every ledger):
    the store master's RDC for `st_cd_expr`, else `fallback_expr`."""
    if "col" not in _STORE_RDC_COL:
        _STORE_RDC_COL["col"] = _probe_rdc_col(conn)
    col = _STORE_RDC_COL["col"]
    if not col:
        return fallback_expr
    return (f"COALESCE((SELECT TOP 1 SMX.[{col}] FROM [{_ST_MASTER}] SMX "
            f"WHERE SMX.[ST_CD] = {st_cd_expr}), {fallback_expr})")


def _table_exists(conn, name: str) -> bool:
    return bool(conn.execute(text(
        f"SELECT CASE WHEN OBJECT_ID('dbo.{name}','U') IS NULL THEN 0 ELSE 1 END"
    )).scalar())


def write_pend_alc(conn, session_id: str) -> int:
    """Insert approved ALLOC_QTY into ARS_PEND_ALC at grain
    (SESSION_ID, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOC_MODE).

    WERKS in ARS_ALLOC_HISTORY is the destination store (ST_CD).
      - RDC     = that store's own warehouse, from the store master.
      - SRC_RDC = the warehouse the line ships from — what MSA deducts and
                  what the BDC names as VENDOR. Resolved per line, first hit:
          1. ARS_ALLOC_RDC_SPLIT_HISTORY rows for the session (All RDCs);
          2. ARS_ALLOC_RDC_SPLIT_PARKED rows, when the session has none in
             history — an approve that never promoted the split triple
             (session 20261010_163031_450: 7,892 open rows / 40,890 pcs
             landed on the store's warehouse that way);
          3. ARS_ALLOC_HISTORY.SRC_RDC when it names one warehouse ('MULTI'
             means split and is only resolvable from the split rows);
          4. the RDC the run allocated from (ARS_ALLOC_HISTORY.RDC) — Own and
             Cross runs consume the store's own warehouse pool, so this is
             exact for them; then the store master; then WERKS.
    A split line yields one row per source warehouse, which is why SRC_RDC is
    part of the GROUP BY and the NOT EXISTS guard. Split rows are joined on
    (WERKS, MAJ_CAT, VAR_ART) so an article listed under two MAJ_CATs cannot
    receive the other category's quantity.

    Idempotent via the NOT EXISTS guard. Returns count of rows inserted.
    """
    ensure_pend_alc_table(conn)

    has_lwh = _table_exists(conn, "ARS_LISTING_WORKING_HISTORY")
    has_hist_src = bool(conn.execute(text(
        "SELECT CASE WHEN COL_LENGTH('dbo.ARS_ALLOC_HISTORY','SRC_RDC') "
        "IS NULL THEN 0 ELSE 1 END"
    )).scalar())

    # Split rows: history first; the parked copy only when history has none
    # for this session.
    split_parts = []
    has_split_hist = _table_exists(conn, "ARS_ALLOC_RDC_SPLIT_HISTORY")
    if has_split_hist:
        split_parts.append(
            "SELECT [WERKS], [MAJ_CAT], [VAR_ART], [SRC_RDC], [SHIP_QTY] "
            "FROM [ARS_ALLOC_RDC_SPLIT_HISTORY] WHERE [SESSION_ID] = :sid")
    if _table_exists(conn, "ARS_ALLOC_RDC_SPLIT_PARKED"):
        guard = (" AND NOT EXISTS (SELECT 1 FROM [ARS_ALLOC_RDC_SPLIT_HISTORY] X "
                 "WHERE X.[SESSION_ID] = :sid)") if has_split_hist else ""
        split_parts.append(
            "SELECT [WERKS], [MAJ_CAT], [VAR_ART], [SRC_RDC], [SHIP_QTY] "
            f"FROM [ARS_ALLOC_RDC_SPLIT_PARKED] WHERE [SESSION_ID] = :sid{guard}")
    if split_parts:
        src_join = f"""
            LEFT JOIN (
                SELECT S.[WERKS], ISNULL(S.[MAJ_CAT],'') AS MAJ_CAT,
                       CAST(S.[VAR_ART] AS NVARCHAR(30)) AS VAR_ART,
                       S.[SRC_RDC], SUM(ISNULL(S.[SHIP_QTY],0)) AS SRC_QTY
                FROM ({' UNION ALL '.join(split_parts)}) S
                WHERE NULLIF(S.[SRC_RDC],'') IS NOT NULL
                GROUP BY S.[WERKS], ISNULL(S.[MAJ_CAT],''),
                         CAST(S.[VAR_ART] AS NVARCHAR(30)), S.[SRC_RDC]
                HAVING SUM(ISNULL(S.[SHIP_QTY],0)) > 0
            ) SPL
                ON  SPL.[WERKS]   = H.[WERKS]
                AND SPL.[MAJ_CAT] = ISNULL(H.[MAJ_CAT],'')
                AND SPL.[VAR_ART] = CAST(H.[VAR_ART] AS NVARCHAR(30))"""
        # The LEFT JOIN multiplies the history row once per source, so the
        # per-source quantity must come from the split row.
        qty_expr = ("ISNULL(MAX(SPL.SRC_QTY), "
                    "SUM(ISNULL(TRY_CAST(H.[ALLOC_QTY] AS FLOAT), 0)))")
        spl_first = "NULLIF(SPL.[SRC_RDC],''), "
    else:
        src_join = ""
        qty_expr = "SUM(ISNULL(TRY_CAST(H.[ALLOC_QTY] AS FLOAT), 0))"
        spl_first = ""

    hist_src = "NULLIF(NULLIF(H.[SRC_RDC],''),'MULTI'), " if has_hist_src else ""
    rdc_col = _probe_rdc_col(conn)
    if rdc_col:
        st_join = f"LEFT JOIN [{_ST_MASTER}] M ON M.[ST_CD] = H.[WERKS]"
        master = f"M.[{rdc_col}], "
    else:
        st_join = ""
        master = ""
        logger.warning("[pend_alc] write_pend_alc: store master RDC col not "
                       "found — RDC falls back to the run's RDC / WERKS")
    # COALESCE, not ISNULL: T-SQL's ISNULL takes exactly two arguments.
    src_expr = (f"COALESCE({spl_first}{hist_src}NULLIF(H.[RDC],''), "
                f"{master}H.[WERKS])")
    store_expr = f"COALESCE({master}NULLIF(H.[RDC],''), H.[WERKS])"

    if has_lwh:
        mode_join = """
            LEFT JOIN [ARS_LISTING_WORKING_HISTORY] W
                ON  W.[SESSION_ID]                = H.[SESSION_ID]
                AND W.[WERKS]                     = H.[WERKS]
                AND ISNULL(W.[MAJ_CAT],'')        = ISNULL(H.[MAJ_CAT],'')
                AND ISNULL(W.[GEN_ART_NUMBER],'') = ISNULL(H.[GEN_ART_NUMBER],'')
                AND ISNULL(W.[CLR],'')             = ISNULL(H.[CLR],'')"""
        mode_expr = "ISNULL(W.[OPT_TYPE], 'AUTO')"
        # MAJ_CAT is a real grouping key (2026-07-16): an article/colour listed
        # under two MAJ_CATs is two pend rows, never a fanned-out one.
        maj_sel, gen_sel = "H.[MAJ_CAT]", "H.[GEN_ART_NUMBER]"
        group_tail = f", H.[MAJ_CAT], H.[GEN_ART_NUMBER], {mode_expr}"
    else:
        # No working history: one row per (SRC_RDC, store, article), mode AUTO.
        mode_join = ""
        mode_expr = "'AUTO'"
        maj_sel, gen_sel = "MAX(H.[MAJ_CAT])", "MAX(H.[GEN_ART_NUMBER])"
        group_tail = ""

    sql = f"""
        INSERT INTO {PEND_ALC_TABLE}
            (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
             GEN_ART_NUMBER, CLR, ALLOC_QTY, ALLOC_MODE, SOURCE, ALLOC_TYPE)
        SELECT :sid, src.RDC, src.SRC_RDC, src.ST_CD, src.VAR_ART, src.MAJ_CAT,
               src.GEN_ART_NUMBER, src.CLR, src.ALLOC_QTY, src.ALLOC_MODE,
               'AUTO', src.ALLOC_TYPE
        FROM (
            SELECT MAX({store_expr})   AS RDC,
                   {src_expr}          AS SRC_RDC,
                   H.[WERKS]           AS ST_CD,
                   H.[VAR_ART],
                   {maj_sel}           AS MAJ_CAT,
                   {gen_sel}           AS GEN_ART_NUMBER,
                   MAX(H.[CLR])        AS CLR,
                   {qty_expr}          AS ALLOC_QTY,
                   {mode_expr}         AS ALLOC_MODE,
                   MAX(H.[ALLOC_TYPE]) AS ALLOC_TYPE
            FROM [ARS_ALLOC_HISTORY] H
            {st_join}{src_join}{mode_join}
            WHERE H.[SESSION_ID] = :sid
              AND ISNULL(TRY_CAST(H.[ALLOC_QTY] AS FLOAT), 0) > 0
            GROUP BY {src_expr}, H.[WERKS], H.[VAR_ART]{group_tail}
        ) src
        WHERE src.ALLOC_QTY > 0
          AND NOT EXISTS (
            SELECT 1 FROM {PEND_ALC_TABLE} P
            WHERE P.SESSION_ID       = :sid
              AND {src_rdc_sql('P')} = src.SRC_RDC
              AND ISNULL(P.ST_CD,'') = ISNULL(src.ST_CD,'')
              AND P.ARTICLE_NUMBER   = src.VAR_ART
              AND P.ALLOC_MODE       = src.ALLOC_MODE
          )
    """

    # A 'MULTI' line with no split rows cannot be resolved to its warehouses;
    # it falls back to the run's RDC. Say so loudly — it means the split
    # snapshot is missing for this session.
    if has_hist_src:
        try:
            unresolved = conn.execute(text(f"""
                SELECT COUNT(*) FROM [ARS_ALLOC_HISTORY] H{src_join}
                WHERE H.[SESSION_ID] = :sid AND H.[SRC_RDC] = 'MULTI'
                  AND ISNULL(TRY_CAST(H.[ALLOC_QTY] AS FLOAT), 0) > 0
                  {"AND SPL.[SRC_RDC] IS NULL" if split_parts else ""}
            """), {"sid": session_id}).scalar() or 0
            if unresolved:
                logger.warning(
                    f"[pend_alc] write_pend_alc: {unresolved} MULTI line(s) in "
                    f"{session_id} have no split rows — SRC_RDC falls back to "
                    f"the run's RDC for them")
        except Exception as e:
            logger.warning(f"[pend_alc] write_pend_alc MULTI check skipped: {e}")

    res = conn.execute(text(sql), {"sid": session_id})
    conn.commit()
    inserted = int(res.rowcount or 0)
    logger.info(f"[pend_alc] write_pend_alc: {inserted} rows for session {session_id}")
    return inserted


def _norm_alloc_type(v) -> Optional[str]:
    """Normalize a caller-supplied alloc_type. None/'' → None (legacy row —
    the typed MSA delta folds it into FRESH); 'FRESH'/'GRT'/'FA'/'CONS' (any case,
    padded) pass through — FA / CONS since central pending step 3 (2026-11-30: DO
    upload and Manual Entry take FA & CONS lines). Anything else raises ValueError."""
    if v is None:
        return None
    s = str(v).strip().upper()
    if s == "":
        return None
    if s in ALL_TYPES:
        return s
    raise ValueError(f"Invalid alloc_type {v!r} — must be {TYPES_TEXT}")


def write_manual_pend_alc(
    conn,
    rows: List[Dict],
    session_id: Optional[str] = None,
    on_saved=None,
) -> Dict:
    """Insert manually-uploaded allocation rows into ARS_PEND_ALC.

    Direct INSERT via fast_executemany — simple, fast, lock-light because
    pyodbc's fast_executemany binds the row array as one parameterised batch
    and the target lock is only held during the executemany call (~100-500 ms
    for 10K rows). No staging table, no MERGE.

    Args:
      rows:        list of row dicts (rdc, article_number, alloc_qty, ...).
                   The uploaded `rdc` (or `src_rdc`) is the DISPATCH
                   warehouse and is stored as SRC_RDC; RDC is then set to
                   the store's own warehouse from the store master (it stays
                   = SRC_RDC when the row has no ST_CD or the store is not in
                   the master).
                   Optional per-row `alloc_type` ∈ {None,'','FRESH','GRT','FA','CONS'}
                   (normalized UPPER/TRIM; None/'' stored as NULL → the MSA
                   delta folds it into the FRESH row; 'FRESH'/'GRT' stored
                   as-is and deduct the matching typed MSA row). 'FA'/'CONS'
                   rows (step 3, checked by manual_pend_check against the FA &
                   CONS Store Master + MBQ) go in under SESSION_ID FACONS-<session>
                   — the FA & CONS page lists its lines by that prefix — and
                   never touch the clothing MSA / grid.
      session_id:  if provided, all rows are tagged with this session_id
                   (multi-chunk uploads share one session_id and roll up to
                   one operations_log entry, which makes revert atomic).
                   If omitted, a fresh MANUAL-YYYYMMDD-<6hex> id is generated.
      on_saved:    optional callback(inserted_ids) run after the INSERT and BEFORE the MSA / Grid
                   adjustment, on the same uncommitted transaction; it writes the operations-log row and
                   commits (2026-12-14, hand-off B.6: the rows and their log entry are saved together, so
                   a request that dies during the adjustment still leaves a revertable upload). Without it
                   the rows are committed here as before.

    Returns: {
        "inserted":     int,
        "session_id":   str,
        "inserted_ids": List[int],   # ids inserted by THIS call
    }
    """
    ensure_pend_alc_table(conn)
    valid = [r for r in rows if float(r.get("alloc_qty", 0) or 0) > 0]
    if not valid:
        return {"inserted": 0, "session_id": session_id or "", "inserted_ids": []}

    if not session_id:
        import datetime
        session_id = (
            f"MANUAL-{datetime.date.today().strftime('%Y%m%d')}-"
            f"{uuid.uuid4().hex[:6]}"
        )

    # Snapshot the highest existing ID for this session BEFORE insert so the
    # post-insert SELECT picks up only rows from this call (multi-chunk uploads
    # reuse the same session_id, and we don't want chunk N to claim chunk N-1's
    # ids).
    fc_session_id = fa_cons_session(session_id)        # FA / CONS rows of this upload (step 3)
    if any(_norm_alloc_type(r.get("alloc_type")) in FA_CONS_TYPES for r in valid):
        require_fa_cons_allowed(conn)                   # the live ALLOC_TYPE rule must take FA / CONS (migration 044)
    prev_max_id = conn.execute(text(
        f"SELECT ISNULL(MAX(ID), 0) FROM {PEND_ALC_TABLE} WHERE SESSION_ID IN (:sid, :fsid)"
    ), {"sid": session_id, "fsid": fc_session_id}).scalar() or 0

    # Build parameter tuples in fixed column order. RDC is written as the
    # dispatch warehouse here and re-pointed to the store's warehouse below.
    def _src(r: Dict) -> str:
        return str(r.get("src_rdc") or r.get("rdc") or "").strip()

    params = [
        (
            fc_session_id if _norm_alloc_type(r.get("alloc_type")) in FA_CONS_TYPES else session_id,
            _src(r),
            _src(r),
            (str(r.get("st_cd")).strip() if r.get("st_cd") else None) or None,
            str(r["article_number"]),
            r.get("maj_cat") or None,
            r.get("gen_art_number") or None,
            r.get("clr") or None,
            float(r["alloc_qty"]),
            r.get("remarks") or None,
            _norm_alloc_type(r.get("alloc_type")),
        )
        for r in valid
    ]

    # ── Direct INSERT via fast_executemany.  Drop down to the raw pyodbc
    # cursor so we can flip on fast_executemany — SQLAlchemy executemany
    # without it sends one round-trip per row, which is 100x slower.
    raw = conn.connection
    cursor = raw.cursor()
    try:
        try:
            cursor.fast_executemany = True
        except Exception:
            pass

        sql = (
            f"INSERT INTO {PEND_ALC_TABLE} "
            "(SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,"
            " GEN_ART_NUMBER, CLR, ALLOC_QTY, ALLOC_MODE, SOURCE, REMARKS,"
            " ALLOC_TYPE) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'MANUAL', 'MANUAL', ?, ?)"
        )

        # Internal chunk to keep the parameter array manageable in memory and
        # to avoid hitting any single-statement parameter cap. With
        # fast_executemany the lock on ARS_PEND_ALC is held only while one
        # batch flushes — sub-second for 10K rows.
        CHUNK = 10000
        inserted = 0
        for i in range(0, len(params), CHUNK):
            batch = params[i:i + CHUNK]
            cursor.executemany(sql, batch)
            inserted += len(batch)
            logger.info(
                f"[pend_alc] manual upload: {inserted}/{len(params)} rows inserted "
                f"(session_id={session_id})"
            )
    finally:
        cursor.close()

    # RDC = the store's own warehouse for every row whose store is in the
    # master; rows without a store keep RDC = SRC_RDC.
    rdc_col = _probe_rdc_col(conn)
    if rdc_col:
        conn.execute(text(f"""
            UPDATE P SET P.RDC = M.[{rdc_col}]
            FROM {PEND_ALC_TABLE} P
            JOIN [{_ST_MASTER}] M ON M.[ST_CD] = P.ST_CD
            WHERE P.SESSION_ID IN (:sid, :fsid) AND P.ID > :prev
              AND NULLIF(M.[{rdc_col}], '') IS NOT NULL
              AND P.RDC <> M.[{rdc_col}]
        """), {"sid": session_id, "fsid": fc_session_id, "prev": int(prev_max_id)})

    # Read back ONLY the IDs inserted by this call (ID > prev_max_id) — on this
    # transaction, so the operations-log row (on_saved) is committed with them.
    inserted_ids = [
        int(r[0]) for r in conn.execute(text(f"""
            SELECT ID FROM {PEND_ALC_TABLE}
            WHERE SESSION_ID IN (:sid, :fsid) AND ID > :prev
            ORDER BY ID
        """), {"sid": session_id, "fsid": fc_session_id, "prev": int(prev_max_id)}).fetchall()
    ]
    inserted = len(inserted_ids)
    if on_saved is not None:
        on_saved(inserted_ids)          # writes the operations-log row and commits (rows + log together)
    conn.commit()

    # M-2 / M-3 fix: apply the MSA + grid delta PER CHUNK, scoped to the rows
    # we just inserted (ID > prev_max_id). Previously the delta was deferred
    # to is_last_chunk=True in the endpoint and operated on the whole session
    # — if the client never sent is_last_chunk, MSA stayed stale; if it sent
    # it twice, the delta double-applied. Per-chunk delta closes both holes.
    # Per-chunk delta — relies on caller chunk de-dup; identical retried chunks will double-apply
    msa_adjusted: Optional[Dict] = None
    if inserted_ids:
        try:
            tmp_ids = f"#manual_ids_{uuid.uuid4().hex[:8]}"
            conn.execute(text(f"CREATE TABLE {tmp_ids} (id BIGINT NOT NULL)"))
            cur = conn.connection.cursor()
            try:
                try: cur.fast_executemany = True
                except Exception: pass
                cur.executemany(
                    f"INSERT INTO {tmp_ids} (id) VALUES (?)",
                    [(int(i),) for i in inserted_ids],
                )
            finally:
                cur.close()

            delta_rows = [
                {
                    "rdc":            r[0],
                    "st_cd":          r[1] or "",
                    "article_number": r[2],
                    "maj_cat":        r[3] or "",
                    "gen_art_number": r[4] or "",
                    "clr":            r[5] or "",
                    "alloc_qty":      float(r[6] or 0),
                    "do_qty":         float(r[7] or 0),
                    # Typed pend: apply_pend_alc_delta folds None/'' → FRESH
                    # so a typed manual row deducts the matching typed MSA
                    # row and a legacy row keeps folding into FRESH.
                    "alloc_type":     r[8],
                }
                for r in conn.execute(text(f"""
                    SELECT {src_rdc_sql('P')}, P.ST_CD, P.ARTICLE_NUMBER, P.MAJ_CAT,
                           P.GEN_ART_NUMBER, P.CLR,
                           P.ALLOC_QTY, ISNULL(P.DO_QTY, 0), P.ALLOC_TYPE
                    FROM {PEND_ALC_TABLE} P
                    JOIN {tmp_ids} t ON t.id = P.ID
                """)).fetchall()
            ]
            try:
                conn.execute(text(
                    f"IF OBJECT_ID('tempdb..{tmp_ids}') IS NOT NULL "
                    f"DROP TABLE {tmp_ids}"
                ))
            except Exception:
                pass

            if delta_rows:
                msa_adjusted = apply_pend_alc_delta(conn, delta_rows, sign=+1)
        except Exception as e:
            logger.warning(
                f"[pend_alc] manual upload: per-chunk delta failed "
                f"(non-fatal — rows are inserted, MSA may be stale): {e}"
            )
            msa_adjusted = {"error": str(e)}

    logger.info(
        f"[pend_alc] manual upload complete: {inserted} rows inserted, "
        f"session_id={session_id}, "
        f"delta_applied={msa_adjusted is not None and not msa_adjusted.get('error')}"
    )
    return {
        "inserted":     inserted,
        "session_id":   session_id,
        "inserted_ids": inserted_ids,
        "msa_adjusted": msa_adjusted,
    }


def recover_orphan_bdc_stamps(conn, dry_run: bool = True) -> Dict:
    """Reset BDC_QTY=0 on rows that were stamped but have no matching
    ARS_BDC_HISTORY entry (orphans). These were stamped by the pre-fix
    `stamp_bdc_qty(...)` call when the code passed `None` (stamp-all)
    instead of scoped pairs.

    A row is an orphan if:
        BDC_QTY > 0
        AND IS_CLOSED = 0
        AND no ARS_BDC_HISTORY row exists for (SRC_RDC, ST_CD, ARTICLE_NUMBER)

    dry_run=True → returns {found, total_qty} without changes.
    dry_run=False → also performs the UPDATE.
    """
    ensure_pend_alc_table(conn)
    ensure_bdc_history_table(conn)

    summary = conn.execute(text(f"""
        SELECT COUNT(*), ISNULL(SUM(BDC_QTY), 0)
        FROM {PEND_ALC_TABLE} P
        WHERE P.BDC_QTY > 0 AND P.IS_CLOSED = 0
          AND NOT EXISTS (
              SELECT 1 FROM {BDC_HISTORY_TABLE} H
              WHERE {src_rdc_sql('H')} = {src_rdc_sql('P')}
                AND ISNULL(H.ST_CD,'') = ISNULL(P.ST_CD,'')
                AND H.ARTICLE_NUMBER = P.ARTICLE_NUMBER
          )
    """)).fetchone()
    found = int(summary[0] or 0)
    qty   = float(summary[1] or 0)

    out = {"found": found, "qty_to_clear": qty, "applied": False}
    if not dry_run and found > 0:
        res = conn.execute(text(f"""
            UPDATE P
               SET P.BDC_QTY    = 0,
                   P.LAST_BDC_AT = NULL
            FROM {PEND_ALC_TABLE} P
            WHERE P.BDC_QTY > 0 AND P.IS_CLOSED = 0
              AND NOT EXISTS (
                  SELECT 1 FROM {BDC_HISTORY_TABLE} H
                  WHERE {src_rdc_sql('H')} = {src_rdc_sql('P')}
                    AND ISNULL(H.ST_CD,'') = ISNULL(P.ST_CD,'')
                    AND H.ARTICLE_NUMBER = P.ARTICLE_NUMBER
              )
        """))
        conn.commit()
        out["applied"] = True
        out["rows_updated"] = int(res.rowcount or 0)
    return out


def insert_bdc_history(
    conn,
    allocation_number: str,
    rows: List[Dict],
    created_by: Optional[str] = None,
    alloc_type: Optional[str] = None,
    file_date=None,
) -> List[int]:
    """Append one row per (SRC_RDC, ST_CD, ARTICLE) line in a BDC file to
    ARS_BDC_HISTORY. Each call = one BDC generation event.

    rows: list of dicts with keys rdc (or src_rdc) = the DISPATCH warehouse
    (the file's VENDOR), st_cd, article_number, maj_cat, bdc_qty. SRC_RDC is
    stored from it; RDC is then set to the receiving store's own warehouse.
    alloc_type / file_date (Generate BDC, 2026-11-23): the BDC's type (FRESH /
    GRT) and the BDC DATE printed in the file; left out = the columns are not
    written (callers before 2026-11-23, tables without the columns).
    Returns list of inserted IDs (used by the operations log to revert later).
    """
    if not rows:
        return []
    ensure_bdc_history_table(conn)
    alloc = str(allocation_number or "").strip()
    extra = {}
    if alloc_type is not None:
        extra["ALLOC_TYPE"] = str(alloc_type).strip().upper()
    if file_date is not None:
        extra["FILE_DATE"] = file_date
    payload = [
        {
            "alloc": alloc,
            "rdc":   str(r.get("src_rdc") or r.get("rdc") or "").strip(),
            "st_cd": str(r.get("st_cd") or "").strip() or None,
            "art":   str(r.get("article_number") or "").strip(),
            "mc":    (r.get("maj_cat") or None),
            "qty":   float(r.get("bdc_qty") or 0),
            "by":    created_by,
            **{f"x_{k.lower()}": v for k, v in extra.items()},
        }
        for r in rows
    ]
    extra_cols = "".join(f", {k}" for k in extra)
    extra_vals = "".join(f", :x_{k.lower()}" for k in extra)
    # Snapshot the highest existing ID for THIS allocation_number BEFORE
    # insert so the post-insert SELECT picks up only rows from this call.
    # Older code read back by `WHERE ALLOCATION_NUMBER = :a` alone — that
    # was correct ONLY if alloc_no was unique per BDC. The generator
    # (_get_next_allocation_no) used to collide on '{FY}-001' whenever
    # ARS_ALLOCATION_MASTER was empty, and the collision caused this
    # readback to grab PRIOR ops' history_ids into the new op's payload.
    # Reverting the new op then deleted the prior op's history too,
    # leaving PEND_ALC stamped with BDC_QTY > 0 but no history to gate
    # `_NO_OPEN_BDC_PREDICATE` — every subsequent BDC re-stamped the
    # same rows. Mirror the prev-MAX pattern from write_manual_pend_alc.
    prev_max_id = conn.execute(text(f"""
        SELECT ISNULL(MAX(ID), 0) FROM {BDC_HISTORY_TABLE}
        WHERE ALLOCATION_NUMBER = :a
    """), {"a": alloc}).scalar() or 0

    conn.execute(text(f"""
        INSERT INTO {BDC_HISTORY_TABLE}
            (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
             BDC_QTY, DO_RECEIVED, STATUS, CREATED_BY{extra_cols})
        VALUES (:alloc, :rdc, :rdc, :st_cd, :art, :mc, :qty, 0, 'OPEN', :by{extra_vals})
    """), payload)
    # RDC = the receiving store's own warehouse (one set-based UPDATE rather
    # than a per-row lookup in the INSERT).
    rdc_col = _probe_rdc_col(conn)
    if rdc_col:
        conn.execute(text(f"""
            UPDATE H SET H.RDC = M.[{rdc_col}]
            FROM {BDC_HISTORY_TABLE} H
            JOIN [{_ST_MASTER}] M ON M.[ST_CD] = H.ST_CD
            WHERE H.ALLOCATION_NUMBER = :a AND H.ID > :prev
              AND NULLIF(M.[{rdc_col}], '') IS NOT NULL
              AND H.RDC <> M.[{rdc_col}]
        """), {"a": alloc, "prev": int(prev_max_id)})
    conn.commit()

    ids = conn.execute(text(f"""
        SELECT ID FROM {BDC_HISTORY_TABLE}
        WHERE ALLOCATION_NUMBER = :a AND ID > :prev
        ORDER BY ID
    """), {"a": alloc, "prev": int(prev_max_id)}).fetchall()
    return [int(r[0]) for r in ids]


def _resolve_blank_do_store(conn, tmp_in: str) -> None:
    """Fill the store of staged DO rows that carry an ALLOCATION_NUMBER but no store.

    The store in the DO file always wins (2026-12-15). A BDC NO covers every store of
    its warehouse, so it can name the store only when just one store has the article in
    that BDC; with several the row keeps a blank store (= any store). `tmp_in` needs the
    columns rdc, st_cd, art, alloc_no. Until 2026-12-15 the BDC's store replaced the
    file's store, and the first store of the BDC was taken when the file had none.
    """
    conn.execute(text(f"""
        UPDATE T
           SET T.st_cd = B.st_cd
          FROM {tmp_in} T
         CROSS APPLY (
            SELECT MIN(ISNULL(H.ST_CD,'')) AS st_cd
              FROM {BDC_HISTORY_TABLE} H
             WHERE H.ALLOCATION_NUMBER = T.alloc_no
               AND {src_rdc_sql('H')} = T.rdc
               AND H.ARTICLE_NUMBER   = T.art
            HAVING COUNT(DISTINCT ISNULL(H.ST_CD,'')) = 1
         ) B
         WHERE T.alloc_no <> '' AND T.st_cd = ''
    """))


def update_bdc_history_with_do(conn, do_rows: List[Dict], pend_updates: List[Dict],
                               commit: bool = True) -> Dict:
    """Write a DO upload on the BDC lines: DO_RECEIVED, STATUS, LAST_DO_AT.

    Runs AFTER apply_do_deductions, whose `pend_updates` it needs, and is the ONLY
    place a DO changes ARS_BDC_HISTORY. A BDC line = (ALLOCATION_NUMBER, SRC_RDC,
    ST_CD, ARTICLE_NUMBER).

    Status of a line the DO settles:
      full DO  (DO_RECEIVED >= BDC_QTY) → CONFIRMED
      short DO                          → CLOSED_PARTIAL (terminal; the rest of the
                                          pending is free for the next BDC)
      no DO    (DO qty 0)               → CANCELLED (ARS_PEND_ALC untouched, the line
                                          is sent again in the next BDC)
    DO_RECEIVED never goes above BDC_QTY; more than that is the upload's overflow.

    Steps, each on lines still OPEN (legacy PARTIAL too):
      1. cancel   qty 0 with a store → that store's line only (by BDC NO when given,
                  else every open line of SRC_RDC + store + article). Skipped when the
                  same line also has a DO qty in this upload.
      2. credit   qty > 0 with a store → BDC NO + SRC_RDC + store + article, or
                  SRC_RDC + store + article oldest first when there is no BDC NO.
      3. settle   what ARS_PEND_ALC took but step 2 could not place: a DO without a
                  store (credited to the stores whose pending it drew down) and a DO
                  whose BDC NO is not the open line's. Only keys the upload closed, or
                  articles that came without a store. A closed key's line with nothing
                  to credit is CANCELLED: no pending is left for it.
      4. cancel   qty 0 without a store → the remaining open lines of the BDC NO (or
                  warehouse) and article.

    Before 2026-12-15 apply_do_deductions set CONFIRMED first, so step 2 found no OPEN
    line and DO_RECEIVED stayed 0; and the BDC NO match had no store, so a DO was
    credited to other stores and one store's qty 0 cancelled every store's line.

    do_rows: dicts with rdc / src_rdc, article_number, do_qty (>= 0),
             optional st_cd, optional allocation_number.
    Returns {touched, history_updates, auto_closed}; auto_closed = lines of step 3.
    history_updates holds each line's old and new values, so _revert_do can undo it.
    """
    nothing = {"touched": 0, "history_updates": [], "auto_closed": 0}
    if not do_rows:
        return nothing
    if commit:                      # commit=False (DO preview): the caller made the table; ensure_* COMMITs
        ensure_bdc_history_table(conn)

    staged = []
    for r in do_rows:
        rdc = str(r.get("src_rdc") or r.get("rdc") or "").strip()  # dispatch WH
        art = str(r.get("article_number") or "").strip()
        qty = float(r.get("do_qty") or 0)
        if not rdc or not art or qty < 0:
            continue
        staged.append((rdc, str(r.get("st_cd") or "").strip(), art,
                       str(r.get("allocation_number") or "").strip(), qty))
    if not staged:
        return nothing

    tag      = uuid.uuid4().hex[:8]
    tmp_in   = f"#bdc_in_{tag}"
    tmp_out  = f"#bdc_out_{tag}"
    tmp_pend = f"#bdc_pend_{tag}"
    tmp_key  = f"#bdc_key_{tag}"
    history_updates: List[Dict] = []
    auto_closed = 0

    def load(sql: str, rows: list) -> None:
        cur = conn.connection.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            cur.executemany(sql, rows)
        finally:
            cur.close()

    try:
        # COLLATE DATABASE_DEFAULT: the temp tables take the user DB's collation, not
        # tempdb's, else the joins fail with "Cannot resolve the collation conflict".
        conn.execute(text(
            f"CREATE TABLE {tmp_in} ("
            "  rdc      NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  st_cd    NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  art      NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  alloc_no NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  qty      FLOAT        NOT NULL"
            ")"
        ))
        load(f"INSERT INTO {tmp_in} (rdc, st_cd, art, alloc_no, qty) VALUES (?, ?, ?, ?, ?)", staged)
        _resolve_blank_do_store(conn, tmp_in)
        conn.execute(text(f"CREATE CLUSTERED INDEX cx ON {tmp_in} (art, st_cd, rdc, alloc_no)"))

        conn.execute(text(
            f"CREATE TABLE {tmp_out} ("
            "  history_id      BIGINT       NOT NULL,"
            "  qty_added       FLOAT        NOT NULL,"
            "  old_do_received FLOAT        NOT NULL,"
            "  new_do_received FLOAT        NOT NULL,"
            "  old_status      NVARCHAR(20) NOT NULL,"
            "  new_status      NVARCHAR(20) NOT NULL,"
            "  old_last_do_at  DATETIME     NULL"
            ")"
        ))
        output = f"""
            OUTPUT INSERTED.ID,
                   INSERTED.DO_RECEIVED - DELETED.DO_RECEIVED,
                   DELETED.DO_RECEIVED,
                   INSERTED.DO_RECEIVED,
                   ISNULL(DELETED.STATUS, 'OPEN'),
                   INSERTED.STATUS,
                   DELETED.LAST_DO_AT
              INTO {tmp_out} (history_id, qty_added, old_do_received,
                              new_do_received, old_status, new_status,
                              old_last_do_at)"""
        # The DO's rdc is the dispatch warehouse, so every step keys on the history
        # row's SRC_RDC (src_rdc_sql), never on the store's RDC.
        h_src  = src_rdc_sql("H")
        h_key  = f"{{a}}.rdc = {h_src} AND {{a}}.st_cd = ISNULL(H.ST_CD,'') AND {{a}}.art = H.ARTICLE_NUMBER"
        h_open = "H.STATUS IN ('OPEN','PARTIAL')"

        # 1. DO qty 0 with a store: that store's line only.
        conn.execute(text(f"""
            UPDATE H
               SET H.STATUS = 'CANCELLED'
            {output}
            FROM {BDC_HISTORY_TABLE} H
            WHERE H.STATUS = 'OPEN'
              AND (EXISTS (SELECT 1 FROM {tmp_in} z
                            WHERE z.qty = 0 AND z.alloc_no <> '' AND z.alloc_no = H.ALLOCATION_NUMBER
                              AND {h_key.format(a='z')}
                              AND NOT EXISTS (SELECT 1 FROM {tmp_in} p
                                               WHERE p.qty > 0 AND p.alloc_no = z.alloc_no AND p.rdc = z.rdc
                                                 AND p.st_cd = z.st_cd AND p.art = z.art))
                OR EXISTS (SELECT 1 FROM {tmp_in} z
                            WHERE z.qty = 0 AND z.alloc_no = '' AND z.st_cd <> ''
                              AND {h_key.format(a='z')}
                              AND NOT EXISTS (SELECT 1 FROM {tmp_in} p
                                               WHERE p.qty > 0 AND p.rdc = z.rdc
                                                 AND p.st_cd = z.st_cd AND p.art = z.art)))
        """))

        # 2. DO qty with a store. The group keys and the join keys are the same columns,
        # so one history row meets at most one agg row.
        for by_bdc in (True, False):
            no_grp  = ", alloc_no" if by_bdc else ""
            no_part = "H.ALLOCATION_NUMBER, " if by_bdc else ""
            no_join = " AND agg.alloc_no = o.ALLOCATION_NUMBER" if by_bdc else ""
            conn.execute(text(f"""
                ;WITH agg AS (
                    SELECT rdc, st_cd, art{no_grp}, SUM(qty) AS qty
                    FROM {tmp_in}
                    WHERE qty > 0 AND st_cd <> '' AND alloc_no {'<>' if by_bdc else '='} ''
                    GROUP BY rdc, st_cd, art{no_grp}
                ),
                open_ranked AS (
                    SELECT H.ID, {h_src} AS SRC_KEY, ISNULL(H.ST_CD,'') AS ST_KEY, H.ARTICLE_NUMBER,
                           H.ALLOCATION_NUMBER,
                           (H.BDC_QTY - H.DO_RECEIVED) AS need,
                           SUM(H.BDC_QTY - H.DO_RECEIVED) OVER (
                               PARTITION BY {no_part}{h_src}, ISNULL(H.ST_CD,''), H.ARTICLE_NUMBER
                               ORDER BY H.BDC_DATE, H.ID
                               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_after
                    FROM {BDC_HISTORY_TABLE} H
                    WHERE {h_open} AND (H.BDC_QTY - H.DO_RECEIVED) > 0
                ),
                plan_ AS (
                    SELECT o.ID,
                           CASE WHEN agg.qty >= o.cum_after THEN o.need
                                ELSE agg.qty - (o.cum_after - o.need) END AS apply_qty
                    FROM open_ranked o
                    JOIN agg ON agg.rdc = o.SRC_KEY AND agg.st_cd = o.ST_KEY
                            AND agg.art = o.ARTICLE_NUMBER{no_join}
                )
                UPDATE H
                   SET H.DO_RECEIVED = H.DO_RECEIVED + p.apply_qty,
                       H.STATUS      = CASE WHEN H.DO_RECEIVED + p.apply_qty >= H.BDC_QTY
                                            THEN 'CONFIRMED' ELSE 'CLOSED_PARTIAL' END,
                       H.LAST_DO_AT  = GETDATE()
                {output}
                FROM {BDC_HISTORY_TABLE} H
                JOIN plan_ p ON p.ID = H.ID
                WHERE p.apply_qty > 0
            """))

        # 3. What ARS_PEND_ALC took and step 2 did not place.
        any_blank = conn.execute(text(
            f"SELECT TOP 1 1 FROM {tmp_in} WHERE qty > 0 AND st_cd = ''")).scalar()
        if pend_updates and (any_blank or any(u["was_just_closed"] for u in pend_updates)):
            conn.execute(text(
                f"CREATE TABLE {tmp_pend} (id BIGINT NOT NULL, qty FLOAT NOT NULL, closed INT NOT NULL)"))
            load(f"INSERT INTO {tmp_pend} (id, qty, closed) VALUES (?, ?, ?)",
                 [(int(u["pend_alc_id"]), float(u["qty_added"] or 0), 1 if u["was_just_closed"] else 0)
                  for u in pend_updates])
            p_src = src_rdc_sql("P")
            # One row per (SRC_RDC, store, article) the upload drew down: the DO qty not
            # on a BDC line yet, and whether a pending line of it was closed.
            conn.execute(text(f"""
                SELECT t.rdc, t.st_cd, t.art, t.closed,
                       CASE WHEN t.qty > ISNULL(c.qty, 0) THEN t.qty - ISNULL(c.qty, 0) ELSE 0 END AS left_qty
                INTO {tmp_key}
                FROM (SELECT {p_src} AS rdc, ISNULL(P.ST_CD,'') AS st_cd, P.ARTICLE_NUMBER AS art,
                             SUM(u.qty) AS qty, MAX(u.closed) AS closed
                        FROM {tmp_pend} u JOIN {PEND_ALC_TABLE} P ON P.ID = u.id
                       GROUP BY {p_src}, ISNULL(P.ST_CD,''), P.ARTICLE_NUMBER) t
                LEFT JOIN (SELECT {h_src} AS rdc, ISNULL(H.ST_CD,'') AS st_cd, H.ARTICLE_NUMBER AS art,
                                  SUM(o.qty_added) AS qty
                             FROM {tmp_out} o JOIN {BDC_HISTORY_TABLE} H ON H.ID = o.history_id
                            GROUP BY {h_src}, ISNULL(H.ST_CD,''), H.ARTICLE_NUMBER) c
                       ON c.rdc = t.rdc AND c.st_cd = t.st_cd AND c.art = t.art
                WHERE t.closed = 1
                   OR EXISTS (SELECT 1 FROM {tmp_in} b
                               WHERE b.qty > 0 AND b.st_cd = '' AND b.rdc = t.rdc AND b.art = t.art)
            """))
            conn.execute(text(f"CREATE CLUSTERED INDEX cx ON {tmp_key} (art, st_cd, rdc)"))
            res = conn.execute(text(f"""
                ;WITH open_ranked AS (
                    SELECT H.ID, k.closed, k.left_qty,
                           (H.BDC_QTY - H.DO_RECEIVED) AS need,
                           SUM(H.BDC_QTY - H.DO_RECEIVED) OVER (
                               PARTITION BY k.rdc, k.st_cd, k.art ORDER BY H.BDC_DATE, H.ID
                               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_after
                    FROM {BDC_HISTORY_TABLE} H
                    JOIN {tmp_key} k ON {h_key.format(a='k')}
                    WHERE {h_open}
                ),
                plan_ AS (
                    SELECT ID, closed,
                           CASE WHEN left_qty >= cum_after        THEN need
                                WHEN left_qty >  cum_after - need THEN left_qty - (cum_after - need)
                                ELSE 0 END AS apply_qty
                    FROM open_ranked
                )
                UPDATE H
                   SET H.DO_RECEIVED = H.DO_RECEIVED + p.apply_qty,
                       H.STATUS      = CASE WHEN H.DO_RECEIVED + p.apply_qty <= 0         THEN 'CANCELLED'
                                            WHEN H.DO_RECEIVED + p.apply_qty >= H.BDC_QTY THEN 'CONFIRMED'
                                            ELSE 'CLOSED_PARTIAL' END,
                       H.LAST_DO_AT  = CASE WHEN p.apply_qty > 0 THEN GETDATE() ELSE H.LAST_DO_AT END
                {output}
                FROM {BDC_HISTORY_TABLE} H
                JOIN plan_ p ON p.ID = H.ID
                WHERE p.apply_qty > 0 OR p.closed = 1
            """))
            auto_closed = max(int(res.rowcount or 0), 0)

        # 4. DO qty 0 without a store: the rest of that BDC NO (or warehouse) + article.
        conn.execute(text(f"""
            UPDATE H
               SET H.STATUS = 'CANCELLED'
            {output}
            FROM {BDC_HISTORY_TABLE} H
            WHERE H.STATUS = 'OPEN'
              AND EXISTS (SELECT 1 FROM {tmp_in} z
                           WHERE z.qty = 0 AND z.st_cd = '' AND z.rdc = {h_src} AND z.art = H.ARTICLE_NUMBER
                             AND z.alloc_no IN ('', H.ALLOCATION_NUMBER))
        """))

        for r in conn.execute(text(
            f"SELECT history_id, qty_added, old_do_received, new_do_received, "
            f"old_status, new_status, old_last_do_at FROM {tmp_out}"
        )).fetchall():
            history_updates.append({
                "history_id":      int(r[0]),
                "qty_added":       float(r[1] or 0),
                "old_do_received": float(r[2] or 0),
                "new_do_received": float(r[3] or 0),
                "old_status":      r[4] or "OPEN",
                "new_status":      r[5] or "OPEN",
                "old_last_do_at":  r[6].isoformat() if r[6] else None,
            })
    finally:
        for t in (tmp_in, tmp_out, tmp_pend, tmp_key):
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
            except Exception:       # a failed statement already broke the transaction; keep its error
                pass

    if commit:                      # commit=False: the DO preview rolls everything back (2026-12-14)
        conn.commit()
    return {"touched": len(history_updates), "history_updates": history_updates,
            "auto_closed": auto_closed}


class AdhocCloseInputError(ValueError):
    """Adhoc close input that cannot be applied (bad QTY, unknown session …).
    `errors` holds one plain line per problem; the API returns them as a 400."""

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors[:10])
                         + (f" (+{len(self.errors) - 10} more)" if len(self.errors) > 10 else ""))


def _adhoc_qty(v, row_no: int, errors: List[str]) -> Optional[float]:
    """QTY cell → None (blank = close all pending) or a whole number > 0."""
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s == "" or s.lower() in ("nan", "none", "null"):
        return None
    try:
        q = float(s)
    except ValueError:
        errors.append(f"Row {row_no}: QTY '{v}' is not a number")
        return None
    if q != q or q <= 0:           # NaN or not above 0
        errors.append(f"Row {row_no}: QTY must be more than 0 "
                      f"(leave it blank to close all pending)")
        return None
    if abs(q - round(q)) > 1e-9:
        errors.append(f"Row {row_no}: QTY {s} must be a whole number of pieces")
        return None
    return float(round(q))


ADHOC_SESSION_REQUIRED = (
    "SESSION_ID is required — the session the allocation came from "
    "(Fill sessions gives one row per session that has pending)")


def normalise_adhoc_close_rows(rows: List[Dict], require_session: bool = True
                               ) -> Tuple[List[Dict], List[str]]:
    """Clean and check adhoc close input rows.

    Each input row: src_rdc (or rdc) = the dispatch warehouse, article_number,
    optional st_cd (blank = every store), session_id (REQUIRED since
    2026-11-26 — a close always names the allocation it cancels; Fill sessions
    passes require_session=False to find them), qty (blank = all pending), reason.

    Returns (lines, errors). A line is one key
    (rdc, st_cd, art, sid) with qty None (close all pending) or the pieces to
    cancel. Repeated keys are merged: their QTYs add up, and a blank QTY on
    any of them means close all. `row_no` is the first input row of the key
    (1-based), `rows_merged` how many input rows it stands for.
    """
    errors: List[str] = []
    no_session: List[int] = []
    by_key: Dict[Tuple[str, str, str, str], Dict] = {}
    order: List[Tuple[str, str, str, str]] = []
    for n, r in enumerate(rows or [], start=1):
        i = int(r.get("row_no") or n)          # the file's own row number when given
        rdc = str(r.get("src_rdc") or r.get("rdc") or "").strip()   # dispatch WH
        art = str(r.get("article_number") or "").strip()
        if not rdc or not art:
            continue
        st_cd = str(r.get("st_cd") or "").strip()
        sid = str(r.get("session_id") or r.get("session") or "").strip()
        reason = str(r.get("reason") or "").strip()[:400]
        qty = _adhoc_qty(r.get("qty"), i, errors)
        if qty is not None and not st_cd:
            errors.append(
                f"Row {i}: QTY needs a store code (ST_CD) — a blank store means "
                f"every store, which can only close all pending (leave QTY blank)")
            continue
        if len(sid) > 50:
            errors.append(f"Row {i}: SESSION '{sid[:60]}…' is longer than 50 characters")
            continue
        if require_session and not sid:
            no_session.append(i)
            continue
        key = (rdc, st_cd, art, sid)
        cur = by_key.get(key)
        if cur is None:
            by_key[key] = {"row_no": i, "rdc": rdc, "st_cd": st_cd, "art": art,
                           "sid": sid, "qty": qty, "reason": reason,
                           "rows_merged": 1}
            order.append(key)
        else:
            cur["rows_merged"] += 1
            if not cur["reason"] and reason:
                cur["reason"] = reason
            # blank QTY anywhere on the key = close all pending
            cur["qty"] = None if (cur["qty"] is None or qty is None) else cur["qty"] + qty
    if no_session:
        # one line for all of them: a whole file without the column would
        # otherwise list thousands of rows
        shown = ", ".join(str(i) for i in no_session[:10])
        more = f" … +{len(no_session) - 10} more" if len(no_session) > 10 else ""
        errors.insert(0, f"{ADHOC_SESSION_REQUIRED}; missing on {len(no_session):,} "
                         f"row(s): {shown}{more}")
    return [by_key[k] for k in order], errors


_ADHOC_DETAIL_MAX = 5000   # pending rows listed back per close / check


def _adhoc_candidates(conn, t_in: str, t_cand: str, with_source: bool = False) -> None:
    """Read the ledger ONCE for an adhoc close / check / fill: every open row
    (IS_CLOSED = 0) of the input's articles into #temp `t_cand` — ID, sid,
    rdc (dispatch WH), st_cd, art, pend (PEND_QTY), APPROVED_AT (+ source when
    `with_source` — Fill sessions shows it; the close does not need the column).
    ARS_PEND_ALC is ~30.8 M rows (live 2026-11-26) and each plan step used to
    read it whole (~10 s a step; a Check of one row took 37 s on main): the
    steps now read `t_cand`; only the final UPDATE goes back to the ledger, by
    ID, re-checking the pending. `t_in` needs an `art` column."""
    src = src_rdc_sql("P")
    src_col = ", ISNULL(P.SOURCE, 'AUTO') AS source" if with_source else ""
    conn.execute(text(f"""
        SELECT P.ID, P.SESSION_ID AS sid, {src} AS rdc, ISNULL(P.ST_CD,'') AS st_cd,
               P.ARTICLE_NUMBER AS art, P.PEND_QTY AS pend, P.APPROVED_AT{src_col}
          INTO {t_cand}
          FROM {PEND_ALC_TABLE} P
         WHERE P.IS_CLOSED = 0
           AND P.ARTICLE_NUMBER IN (SELECT DISTINCT art FROM {t_in})
    """))
    conn.execute(text(f"CREATE CLUSTERED INDEX IX_c ON {t_cand} (art, rdc, st_cd)"))


def apply_adhoc_close(
    conn,
    rows: List[Dict],
    reason: str = "",
    created_by: Optional[str] = None,
    dry_run: bool = False,
) -> Dict:
    """Adhoc-close PEND_ALC rows for keys whose BDC should be abandoned
    (e.g. bot-generated BDC for an article with no MSA stock).

    Each input line is a key (SRC_RDC, ST_CD, ARTICLE) of ONE session:
      - SESSION_ID: required (user 2026-11-26 — a cancel names the allocation
        it cancels); only that session's pending rows are touched. A line
        whose session has nothing pending for the key while other sessions
        do comes back NOT_IN_SESSION with those sessions (`other_sessions`).
      - QTY: cancel only that many pieces; blank = all pending. Open rows of
        the key give up their pending oldest first (APPROVED_AT, ID — the
        DO upload's FIFO order): a row whose whole pending is cancelled is
        closed; the row where the QTY runs out keeps the rest, its ALLOC_QTY
        cut by the cancelled pieces (PEND_QTY = ALLOC_QTY − DO_QTY follows).
        QTY above the pending is ignored — only what is pending is cancelled.
        QTY needs a store code (normalise_adhoc_close_rows refuses it with a
        blank ST_CD).

    Closing a row: IS_CLOSED=1, REMARKS prefixed `ADHOC: <reason>`. Cutting a
    row: ALLOC_QTY − cut, REMARKS prefixed `ADHOC CUT <n> OF <pending>: <reason>`.
    The reason is the line's own, else `reason`.

    Open BDC: an OPEN ARS_BDC_HISTORY line of an input key is CANCELLED only
    when nothing stays pending for its (SRC_RDC, ST_CD, ARTICLE) afterwards —
    so a full close cancels it as before, while a part cut, or a close of one
    session while another still has pending, leaves it OPEN for the qty still
    pending (the next DO confirms it).

    dry_run=True works out the same plan and returns it without writing.

    Pre-images go into `pend_updates` / `history_updates` for the operations
    log, so the close can be reverted.
    Raises AdhocCloseInputError for bad input or a session that does not exist.
    """
    lines, errors = normalise_adhoc_close_rows(rows)
    if errors:
        raise AdhocCloseInputError(errors)
    empty = {"dry_run": bool(dry_run), "touched_pend": 0, "touched_history": 0,
             "pend_updates": [], "history_updates": [], "lines": [], "line_rows": [],
             "qty_asked": 0.0, "qty_cancelled": 0.0, "extra_ignored": 0.0,
             "rows_closed": 0, "rows_cut": 0, "lines_nothing_pending": 0,
             "lines_not_in_session": 0, "sessions": []}
    if not lines:
        return empty

    ensure_pend_alc_table(conn)
    ensure_bdc_history_table(conn)

    global_reason = (reason or "").strip()[:400]
    for seq, ln in enumerate(lines):
        ln["seq"] = seq
        ln["reason"] = ln["reason"] or global_reason

    h = uuid.uuid4().hex[:8]
    t_in, t_plan, t_rows, t_still, t_cand = (f"#adhoc_in_{h}", f"#adhoc_plan_{h}", f"#adhoc_rows_{h}",
                                             f"#adhoc_still_{h}", f"#adhoc_cand_{h}")
    src_h = src_rdc_sql("H")
    # C = an open ledger row of the input's articles (_adhoc_candidates); u = an input line
    key_match = "C.rdc = u.rdc AND C.art = u.art AND (u.st_cd = '' OR C.st_cd = u.st_cd)"
    match = f"{key_match} AND C.sid = u.sid"          # the key's rows of the line's session
    pend_updates: List[Dict] = []
    history_updates: List[Dict] = []
    line_out: List[Dict] = []
    line_rows: List[Dict] = []
    planned_rows = 0
    planned_hist = 0
    try:
        conn.execute(text(
            f"CREATE TABLE {t_in} ("
            "  seq    INT           NOT NULL,"
            "  rdc    NVARCHAR(20)  COLLATE DATABASE_DEFAULT NOT NULL,"
            "  st_cd  NVARCHAR(20)  COLLATE DATABASE_DEFAULT NOT NULL,"   # '' = every store
            "  art    NVARCHAR(30)  COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sid    NVARCHAR(50)  COLLATE DATABASE_DEFAULT NOT NULL,"   # always set
            "  qty    FLOAT         NULL,"                                 # NULL = all pending
            "  reason NVARCHAR(400) COLLATE DATABASE_DEFAULT NOT NULL"
            ")"
        ))
        cur = conn.connection.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            cur.executemany(
                f"INSERT INTO {t_in} (seq, rdc, st_cd, art, sid, qty, reason) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(ln["seq"], ln["rdc"], ln["st_cd"], ln["art"], ln["sid"],
                  ln["qty"], ln["reason"]) for ln in lines],
            )
        finally:
            cur.close()

        # Validate first: every session must exist in the ledger.
        unknown = [r[0] for r in conn.execute(text(f"""
            SELECT DISTINCT u.sid FROM {t_in} u
             WHERE NOT EXISTS (SELECT 1 FROM {PEND_ALC_TABLE} P WHERE P.SESSION_ID = u.sid)
        """)).fetchall()]
        if unknown:
            raise AdhocCloseInputError(
                [f"Session {s} has no pending allocation rows" for s in sorted(unknown)])

        _adhoc_candidates(conn, t_in, t_cand)
        conn.execute(text(
            f"CREATE TABLE {t_plan} ("
            "  id         BIGINT NOT NULL,"
            "  seq        INT    NOT NULL,"
            "  pend       FLOAT  NOT NULL,"
            "  cut        FLOAT  NOT NULL,"
            "  full_close BIT    NOT NULL"
            ")"
        ))
        # Pass A — lines without QTY: every open row of the key closes (a row
        # two such lines reach belongs to the first).
        conn.execute(text(f"""
            INSERT INTO {t_plan} (id, seq, pend, cut, full_close)
            SELECT C.ID, MIN(u.seq), MAX(C.pend),
                   MAX(CASE WHEN C.pend > 0 THEN C.pend ELSE 0 END), 1
              FROM {t_cand} C
              JOIN {t_in} u ON {match}
             WHERE u.qty IS NULL
             GROUP BY C.ID
        """))
        # Pass B — lines with QTY: the session's open rows of the key give up
        # pending oldest first until the QTY is used up. `avail` leaves out
        # what pass A already took.
        conn.execute(text(f"""
            ;WITH cand AS (
                SELECT C.ID, u.seq, u.qty AS want, C.pend, C.APPROVED_AT,
                       C.pend - ISNULL(pl.cut, 0) AS avail
                  FROM {t_cand} C
                  JOIN {t_in} u ON {match}
                 OUTER APPLY (SELECT SUM(x.cut) AS cut FROM {t_plan} x
                               WHERE x.id = C.ID) pl
                 WHERE u.qty IS NOT NULL
            ), ranked AS (
                SELECT ID, seq, want, pend, avail,
                       SUM(avail) OVER (PARTITION BY seq ORDER BY APPROVED_AT, ID
                                        ROWS UNBOUNDED PRECEDING) AS run
                  FROM cand
                 WHERE avail > 0
            )
            INSERT INTO {t_plan} (id, seq, pend, cut, full_close)
            SELECT ID, seq, pend,
                   CASE WHEN run <= want THEN avail ELSE want - (run - avail) END, 0
              FROM ranked
             WHERE run - avail < want
        """))
        conn.execute(text(f"""
            SELECT id, MIN(seq) AS seq, MAX(pend) AS pend, SUM(cut) AS cut,
                   CAST(CASE WHEN MAX(CAST(full_close AS INT)) = 1
                              OR SUM(cut) >= MAX(pend) - 0.0001 THEN 1 ELSE 0 END AS BIT) AS closes
              INTO {t_rows}
              FROM {t_plan}
             GROUP BY id
        """))
        planned_rows = int(conn.execute(text(f"SELECT COUNT(*) FROM {t_rows}")).scalar() or 0)

        # Per line: the key's open pending in OTHER sessions (left as it is) —
        # tells a wrong session apart from nothing pending at all.
        others: Dict[int, List[Dict]] = {}
        for r in conn.execute(text(f"""
            SELECT u.seq, C.sid, SUM(C.pend), MIN(C.APPROVED_AT)
              FROM {t_in} u
              JOIN {t_cand} C ON {key_match} AND C.sid <> u.sid
             WHERE C.pend > 0
             GROUP BY u.seq, C.sid
        """)).fetchall():
            others.setdefault(int(r[0]), []).append(
                {"session_id": r[1], "pending": float(r[2] or 0), "_at": r[3]})
        for v in others.values():
            v.sort(key=lambda o: (o["_at"] is None, o["_at"], o["session_id"]))   # oldest first
            for o in v:
                o.pop("_at", None)

        # Per line: pending now, what this close takes, rows closed / cut. One grouped join per
        # side (2026-11-25: a per-line OUTER APPLY over ARS_PEND_ALC took 92 s for 8,859 lines
        # on live — the pending vs MSA gap close; now one pass, on #adhoc_cand since 2026-11-26).
        for r in conn.execute(text(f"""
            ;WITH pn AS (
                SELECT u.seq, SUM(C.pend) AS pend, COUNT(*) AS n
                  FROM {t_in} u
                  JOIN {t_cand} C ON {match}
                 WHERE C.pend > 0
                 GROUP BY u.seq
            ), pl AS (
                SELECT x.seq, SUM(x.cut) AS cut, COUNT(*) AS n,
                       SUM(CASE WHEN r.closes = 1 THEN 1 ELSE 0 END) AS closes
                  FROM {t_plan} x JOIN {t_rows} r ON r.id = x.id
                 GROUP BY x.seq
            )
            SELECT u.seq, ISNULL(pn.pend, 0), ISNULL(pn.n, 0),
                   ISNULL(pl.cut, 0), ISNULL(pl.n, 0), ISNULL(pl.closes, 0)
              FROM {t_in} u
              LEFT JOIN pn ON pn.seq = u.seq
              LEFT JOIN pl ON pl.seq = u.seq
             ORDER BY u.seq
        """)).fetchall():
            ln = lines[int(r[0])]
            pend_now, cancel = float(r[1] or 0), float(r[3] or 0)
            n_rows, n_close = int(r[4] or 0), int(r[5] or 0)
            asked = ln["qty"]
            extra = max((asked or 0) - cancel, 0.0) if asked is not None else 0.0
            other = others.get(int(r[0]), [])
            other_pend = sum(o["pending"] for o in other)
            if pend_now <= 0 and cancel <= 0 and n_rows == 0 and other_pend > 0:
                status = "NOT_IN_SESSION"
            elif pend_now <= 0 and cancel <= 0 and n_rows == 0:
                status = "NOTHING_PENDING"
            elif cancel <= 0 and n_rows == 0:
                status = "TAKEN_BY_OTHER_LINE"
            elif asked is None:
                status = "CLOSED_ALL"
            elif extra > 0:
                status = "EXTRA_IGNORED"
            else:
                status = "QTY_CANCELLED"
            line_out.append({
                "row":            ln["row_no"],
                "rows_merged":    ln["rows_merged"],
                "src_rdc":        ln["rdc"],
                "st_cd":          ln["st_cd"],
                "article_number": ln["art"],
                "session_id":     ln["sid"],
                "qty":            asked,
                "pending_now":    pend_now,
                "cancel_qty":     cancel,
                "extra_ignored":  extra,
                "rows_closed":    n_close,
                "rows_cut":       max(n_rows - n_close, 0),
                "status":         status,
                "reason":         ln["reason"],
                # the key's pending in other sessions, oldest first (not touched)
                "other_pending":  other_pend,
                "other_sessions": other[:10],
            })

        # The pending rows each line takes (values before this close).
        by_seq = {ln["seq"]: ln for ln in lines}
        for r in conn.execute(text(f"""
            SELECT TOP {_ADHOC_DETAIL_MAX}
                   x.seq, P.ID, P.SESSION_ID, P.APPROVED_AT, ISNULL(P.ST_CD,''),
                   P.ALLOC_QTY, P.DO_QTY, x.pend, x.cut, CAST(r.closes AS INT)
              FROM {t_plan} x
              JOIN {t_rows} r ON r.id = x.id
              JOIN {PEND_ALC_TABLE} P ON P.ID = x.id
             ORDER BY x.seq, P.APPROVED_AT, P.ID
        """)).fetchall():
            ln = by_seq[int(r[0])]
            line_rows.append({
                "row":            ln["row_no"],
                "pend_alc_id":    int(r[1]),
                "session_id":     r[2],
                "approved_at":    r[3].isoformat(sep=" ") if r[3] else None,   # IST wall time
                "src_rdc":        ln["rdc"],
                "st_cd":          r[4],
                "article_number": ln["art"],
                "alloc_qty":      float(r[5] or 0),
                "do_qty":         float(r[6] or 0),
                "pending":        float(r[7] or 0),
                "cancel":         float(r[8] or 0),
                "result":         "CLOSED" if int(r[9] or 0) else "CUT",
            })

        # Keys that keep pending after this close — their OPEN BDC stays.
        conn.execute(text(f"""
            SELECT DISTINCT C.rdc, C.st_cd, C.art
              INTO {t_still}
              FROM {t_cand} C
              JOIN (SELECT DISTINCT rdc, st_cd, art FROM {t_in}) u ON {key_match}
             WHERE C.pend > 0
               AND NOT EXISTS (SELECT 1 FROM {t_rows} r WHERE r.id = C.ID AND r.closes = 1)
        """))
        hist_where = f"""
             WHERE H.STATUS = 'OPEN'
               AND EXISTS (SELECT 1 FROM {t_in} u
                            WHERE {src_h} = u.rdc AND H.ARTICLE_NUMBER = u.art
                              AND (u.st_cd = '' OR ISNULL(H.ST_CD,'') = u.st_cd))
               AND NOT EXISTS (SELECT 1 FROM {t_still} s
                                WHERE s.rdc = {src_h} AND s.art = H.ARTICLE_NUMBER
                                  AND s.st_cd = ISNULL(H.ST_CD,''))
        """

        if dry_run:
            planned_hist = int(conn.execute(text(
                f"SELECT COUNT(*) FROM {BDC_HISTORY_TABLE} H {hist_where}")).scalar() or 0)
        else:
            # Apply. Whether a row closes is checked again on its pending now,
            # so a DO landing in between can never drive PEND_QTY below 0.
            closes_now = "(r.closes = 1 OR r.cut >= P.PEND_QTY - 0.0001)"
            for r in conn.execute(text(f"""
                UPDATE P
                   SET P.IS_CLOSED = CASE WHEN {closes_now} THEN 1 ELSE 0 END,
                       P.ALLOC_QTY = CASE WHEN {closes_now} THEN P.ALLOC_QTY
                                          ELSE P.ALLOC_QTY - r.cut END,
                       P.REMARKS   = LEFT(
                           CASE WHEN {closes_now} THEN N'ADHOC'
                                ELSE N'ADHOC CUT ' + FORMAT(r.cut, '0.###')
                                     + N' OF ' + FORMAT(P.PEND_QTY, '0.###') END
                           + CASE WHEN u.reason <> '' THEN N': ' + u.reason ELSE N'' END
                           + CASE WHEN P.REMARKS IS NULL OR P.REMARKS = '' THEN N''
                                  ELSE N' | ' + P.REMARKS END, 500)
                OUTPUT INSERTED.ID, DELETED.IS_CLOSED, DELETED.REMARKS,
                       DELETED.ALLOC_QTY, INSERTED.ALLOC_QTY, INSERTED.IS_CLOSED,
                       DELETED.PEND_QTY
                  FROM {PEND_ALC_TABLE} P
                  JOIN {t_rows} r ON r.id = P.ID
                  JOIN {t_in} u ON u.seq = r.seq
                 WHERE P.IS_CLOSED = 0
            """)).fetchall():
                old_alloc, new_alloc = float(r[3] or 0), float(r[4] or 0)
                closed_now = int(r[5] or 0) == 1
                cut = round(old_alloc - new_alloc, 6)
                pend_updates.append({
                    "pend_alc_id":   int(r[0]),
                    "was_closed":    int(r[1] or 0),
                    "old_remarks":   r[2],
                    "old_alloc_qty": old_alloc,
                    "new_alloc_qty": new_alloc,
                    "is_closed_now": int(closed_now),
                    # ALLOC_QTY taken off a row left open (0 when the row closed)
                    "alloc_cut":     cut,
                    "qty":           max(float(r[6] or 0), 0.0) if closed_now else cut,
                })
            for r in conn.execute(text(f"""
                UPDATE H
                   SET H.STATUS = 'CANCELLED'
                OUTPUT INSERTED.ID, DELETED.STATUS
                  FROM {BDC_HISTORY_TABLE} H
                {hist_where}
            """)).fetchall():
                history_updates.append({
                    "history_id": int(r[0]),
                    "old_status": r[1] or "OPEN",
                })
    finally:
        for t in (t_in, t_plan, t_rows, t_still, t_cand):
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
            except Exception:
                pass

    if dry_run:
        try:
            conn.rollback()
        except Exception:
            pass
    else:
        conn.commit()

    # A-2 fix: re-sync MSA/grid PEND after adhoc close — they previously stayed inflated until next bootstrap
    msa_resync: Dict = {}
    grid_resync: Dict = {}
    if pend_updates:
        try:
            msa_resync = bootstrap_msa_pend_sync(conn)
        except Exception as e:
            logger.warning(f"[pend_alc] adhoc-close: bootstrap_msa_pend_sync failed: {e}")
            msa_resync = {"error": str(e)}
        try:
            grid_resync = bootstrap_grid_pend_sync(conn)
        except Exception as e:
            logger.warning(f"[pend_alc] adhoc-close: bootstrap_grid_pend_sync failed: {e}")
            grid_resync = {"error": str(e)}

    qty_asked = sum(ln["qty"] or 0 for ln in line_out if ln["qty"] is not None)
    if dry_run:
        qty_cancelled = sum(ln["cancel_qty"] for ln in line_out)
        rows_closed = sum(ln["rows_closed"] for ln in line_out)
        rows_cut = sum(ln["rows_cut"] for ln in line_out)
    else:
        qty_cancelled = sum(u["qty"] for u in pend_updates)
        rows_closed = sum(1 for u in pend_updates if u["is_closed_now"])
        rows_cut = len(pend_updates) - rows_closed
    extra_ignored = sum(ln["extra_ignored"] for ln in line_out)

    if created_by and not dry_run:
        logger.info(
            f"[pend_alc] adhoc-close by {created_by}: lines={len(lines)} "
            f"pend_touched={len(pend_updates)} (closed={rows_closed}, cut={rows_cut}) "
            f"qty={qty_cancelled:g} extra_ignored={extra_ignored:g} "
            f"hist_touched={len(history_updates)} reason={global_reason!r}"
        )
    return {
        "dry_run":         bool(dry_run),
        "touched_pend":    planned_rows if dry_run else len(pend_updates),
        "touched_history": planned_hist if dry_run else len(history_updates),
        "pend_updates":    pend_updates,
        "history_updates": history_updates,
        "lines":           line_out,
        "line_rows":       line_rows,
        "qty_asked":       qty_asked,
        "qty_cancelled":   qty_cancelled,
        "extra_ignored":   extra_ignored,
        "rows_closed":     rows_closed,
        "rows_cut":        rows_cut,
        "lines_nothing_pending": sum(1 for ln in line_out if ln["status"] == "NOTHING_PENDING"),
        "lines_not_in_session":  sum(1 for ln in line_out if ln["status"] == "NOT_IN_SESSION"),
        "sessions":        sorted({ln["sid"] for ln in lines}),
        "msa_resync":      msa_resync,
        "grid_resync":     grid_resync,
    }


# The Adhoc Close upload, column for column as the page's template; columns
# after these are notes the upload ignores.
ADHOC_FILE_COLS = ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]


def _qty_out(q: Optional[float]):
    """A QTY for a file / the page: blank for None, a whole number when it is one."""
    if q is None:
        return None
    return int(round(q)) if abs(q - round(q)) < 1e-9 else round(q, 3)


def fill_adhoc_sessions(conn, rows: List[Dict]) -> Dict:
    """Fill sessions (2026-11-26): READ ONLY. Every row with SESSION_ID blank
    becomes one row per session that has open pending for its key (SRC_RDC,
    ST_CD, ARTICLE; a blank ST_CD = every store, kept blank), oldest session
    first. A QTY is shared out oldest session first — what a blank-session
    close used to do — and sessions the QTY does not reach are left out; QTY
    above the key's pending is reported as extra. Rows that already name a
    session are kept as they are (with that session's pending). Rows whose key
    has nothing pending in any session go to `nothing_pending`.
    Repeated rows of one key are merged first, as the close does."""
    lines, errors = normalise_adhoc_close_rows(rows, require_session=False)
    if errors:
        raise AdhocCloseInputError(errors)
    out = {"rows": [], "nothing_pending": [], "rows_in": len(lines),
           "rows_kept": 0, "rows_filled": 0, "extra_ignored": 0.0}
    if not lines:
        return out
    ensure_pend_alc_table(conn)
    h = uuid.uuid4().hex[:8]
    t_in, t_cand = f"#adhoc_fill_{h}", f"#adhoc_fcand_{h}"
    found: Dict[int, List[Dict]] = {}
    try:
        conn.execute(text(
            f"CREATE TABLE {t_in} (seq INT NOT NULL,"
            " rdc NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"
            " st_cd NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"
            " art NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            " sid NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL)"))
        cur = conn.connection.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            cur.executemany(f"INSERT INTO {t_in} (seq, rdc, st_cd, art, sid) VALUES (?, ?, ?, ?, ?)",
                            [(i, ln["rdc"], ln["st_cd"], ln["art"], ln["sid"])
                             for i, ln in enumerate(lines)])
        finally:
            cur.close()
        _adhoc_candidates(conn, t_in, t_cand, with_source=True)
        for r in conn.execute(text(f"""
            SELECT u.seq, C.sid, SUM(C.pend), MIN(C.APPROVED_AT), MAX(C.source)
              FROM {t_in} u
              JOIN {t_cand} C
                ON C.rdc = u.rdc AND C.art = u.art
               AND (u.st_cd = '' OR C.st_cd = u.st_cd)
               AND (u.sid = '' OR C.sid = u.sid)
             WHERE C.pend > 0
             GROUP BY u.seq, C.sid
        """)).fetchall():
            found.setdefault(int(r[0]), []).append({
                "session_id": r[1], "pending": float(r[2] or 0), "_at": r[3],
                "approved_at": r[3].isoformat(sep=" ", timespec="minutes") if r[3] else None,
                "source": r[4]})
    finally:
        for t in (t_in, t_cand):
            try:
                conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
            except Exception:
                pass

    def row(ln, s, qty, pending, approved_at=None, source=None):
        return {"row": ln["row_no"], "src_rdc": ln["rdc"], "st_cd": ln["st_cd"],
                "article_number": ln["art"], "session_id": s, "qty": _qty_out(qty),
                "reason": ln["reason"], "pending": pending,
                "approved_at": approved_at, "source": source}

    for i, ln in enumerate(lines):
        sess = sorted(found.get(i, []), key=lambda o: (o["_at"] is None, o["_at"], o["session_id"]))
        if ln["sid"]:
            out["rows_kept"] += 1
            o = sess[0] if sess else {}
            out["rows"].append(row(ln, ln["sid"], ln["qty"], o.get("pending", 0.0),
                                   o.get("approved_at"), o.get("source")))
            continue
        if not sess:
            out["nothing_pending"].append(row(ln, "", ln["qty"], 0.0))
            continue
        out["rows_filled"] += 1
        left = ln["qty"]
        for o in sess:
            if left is None:
                take = None
            else:
                take = min(left, o["pending"])
                if take <= 0:
                    break
                left -= take
            out["rows"].append(row(ln, o["session_id"], take, o["pending"],
                                   o["approved_at"], o["source"]))
        if left:
            out["extra_ignored"] += left
    return out


def adhoc_close_xlsx(rows: List[Dict], note_cols: Optional[Dict[str, str]] = None,
                     extra_sheets: Optional[Dict[str, Tuple[List[Dict], Dict[str, str]]]] = None) -> bytes:
    """A ready Adhoc Close upload: first sheet = ADHOC_FILE_COLS (what the upload
    reads), then the note columns `note_cols` {COLUMN: row key}; `extra_sheets`
    {name: (rows, {COLUMN: row key})} follow it (the upload reads the first sheet
    only). Rows use the page's keys: src_rdc, st_cd, article_number, session_id,
    qty, reason."""
    import pandas as pd
    base = {"SRC_RDC": "src_rdc", "ST_CD": "st_cd", "ARTICLE_NUMBER": "article_number",
            "SESSION_ID": "session_id", "QTY": "qty", "REASON": "reason"}

    def frame(rs, cols):
        return pd.DataFrame([{c: ("" if r.get(k) is None else r.get(k)) for c, k in cols.items()}
                             for r in rs], columns=list(cols))

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        sheets = {"AdhocClose": (rows, {**base, **(note_cols or {})}), **(extra_sheets or {})}
        for name, (rs, cols) in sheets.items():
            frame(rs, cols).to_excel(w, index=False, sheet_name=name[:31])
            ws = w.sheets[name[:31]]
            ws.freeze_panes = "A2"
            for i, c in enumerate(cols, start=1):
                ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = (
                    60 if c in ("REASON", "NOTE") else max(9, min(len(c) + 3, 24)))
    return buf.getvalue()


def _check_adhoc_close_revert(conn, op: Dict) -> List[str]:
    """Block ADHOC_CLOSE revert if a downstream op has already touched any
    of the affected PEND_ALC rows after this close (would be re-opened into
    an inconsistent state), or — for a row whose ALLOC_QTY was cut — if its
    ALLOC_QTY is no longer what this close left (a later adhoc close).
    """
    errors: List[str] = []
    pend_updates = op["payload"].get("pend_updates") or []
    pend_ids = {int(u["pend_alc_id"]) for u in pend_updates
                if u.get("pend_alc_id") is not None}
    if not pend_ids:
        return errors
    tmp = _bulk_load_ids(conn, pend_ids)
    try:
        cnt = conn.execute(text(f"""
            SELECT COUNT(DISTINCT P.ID)
            FROM {PEND_ALC_TABLE} P
            JOIN {tmp} t ON t.id = P.ID
            WHERE P.LAST_DO_AT > :d OR P.LAST_BDC_AT > :d
        """), {"d": op["op_date"]}).scalar() or 0
    finally:
        _drop_tmp(conn, tmp)
    if cnt > 0:
        errors.append(
            f"{cnt} row(s) have a newer BDC/DO event after this adhoc close — "
            f"revert the newer op first"
        )
    cuts = {int(u["pend_alc_id"]): float(u.get("new_alloc_qty") or 0)
            for u in pend_updates if float(u.get("alloc_cut") or 0) > 0}
    if cuts:
        tmp = _bulk_load_ids(conn, set(cuts))
        try:
            now = {int(r[0]): float(r[1] or 0) for r in conn.execute(text(f"""
                SELECT P.ID, P.ALLOC_QTY FROM {PEND_ALC_TABLE} P JOIN {tmp} t ON t.id = P.ID
            """)).fetchall()}
        finally:
            _drop_tmp(conn, tmp)
        moved = sum(1 for i, q in cuts.items() if i in now and abs(now[i] - q) > 0.0001)
        if moved:
            errors.append(
                f"{moved} row(s) had their quantity changed after this adhoc close "
                f"(a later adhoc close?) — revert the newer one first"
            )
    return errors


def _revert_adhoc_close(conn, payload: Dict) -> Dict:
    """Restore IS_CLOSED + REMARKS on PEND_ALC (and give back the ALLOC_QTY a
    QTY close cut) and STATUS on BDC_HISTORY."""
    pend_updates = payload.get("pend_updates") or []
    history_updates = payload.get("history_updates") or []
    pend_rows = 0
    hist_rows = 0

    if pend_updates:
        tmp = f"#adhoc_rev_pa_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(
                f"CREATE TABLE {tmp} ("
                "  id          BIGINT        NOT NULL,"
                "  was_closed  BIT           NOT NULL,"
                "  old_remarks NVARCHAR(500) NULL,"
                "  alloc_cut   FLOAT         NOT NULL"
                ")"
            ))
            cur = conn.connection.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp} (id, was_closed, old_remarks, alloc_cut) "
                    f"VALUES (?, ?, ?, ?)",
                    [(int(u["pend_alc_id"]),
                      int(u.get("was_closed") or 0),
                      u.get("old_remarks"),
                      float(u.get("alloc_cut") or 0))
                     for u in pend_updates],
                )
            finally:
                cur.close()
            res = conn.execute(text(f"""
                UPDATE P
                   SET P.IS_CLOSED = u.was_closed,
                       P.REMARKS   = u.old_remarks,
                       P.ALLOC_QTY = P.ALLOC_QTY + u.alloc_cut
                FROM {PEND_ALC_TABLE} P
                JOIN {tmp} u ON u.id = P.ID
            """))
            pend_rows = int(res.rowcount or 0)
        finally:
            _drop_tmp(conn, tmp)

    if history_updates:
        tmp = f"#adhoc_rev_h_{uuid.uuid4().hex[:8]}"
        try:
            conn.execute(text(
                f"CREATE TABLE {tmp} ("
                "  id     BIGINT       NOT NULL,"
                "  status NVARCHAR(20) NOT NULL"
                ")"
            ))
            cur = conn.connection.cursor()
            try:
                try:
                    cur.fast_executemany = True
                except Exception:
                    pass
                cur.executemany(
                    f"INSERT INTO {tmp} (id, status) VALUES (?, ?)",
                    [(int(h["history_id"]), (h.get("old_status") or "OPEN")[:20])
                     for h in history_updates],
                )
            finally:
                cur.close()
            res = conn.execute(text(f"""
                UPDATE H
                   SET H.STATUS = u.status
                FROM {BDC_HISTORY_TABLE} H
                JOIN {tmp} u ON u.id = H.ID
            """))
            hist_rows = int(res.rowcount or 0)
        finally:
            _drop_tmp(conn, tmp)

    return {"pend_alc_rows_reverted": pend_rows,
            "bdc_history_rows_reverted": hist_rows}


# ---------------------------------------------------------------------------
# HOLD_CLEAR / HOLD_REVISE revert handlers — restore ARS_NL_TBL_HOLD_TRACKING
# rows to their pre-image and re-sync MSA HOLD_QTY/FNL_Q.
#
# Critical #1 fix: apply_hold_clear / apply_hold_revise already log to
# ARS_PEND_ALC_OPERATIONS with op_type='HOLD_CLEAR' / 'HOLD_REVISE', so the
# UI surfaces a Revert button — but revert_operation had no dispatch, so the
# button returned "Unknown op_type". These handlers wire that up.
#
# Tracker grain: (WERKS, VAR_ART, SZ) — no ID column, so revert joins on those
# three columns. The payload captures old_hold_rem, new_hold_rem, was_closed,
# is_closed_now, old_closed_date (clear) or old_initial / new_initial (revise),
# which is enough to drive a clean restore.
# ---------------------------------------------------------------------------


def _check_hold_clear_revert(conn, op: Dict) -> List[str]:
    """Refuse revert if any tracker row touched by this clear has been
    further modified since (HOLD_REM differs from the new_hold_rem we wrote).
    Blocks the case where another adhoc clear/revise re-touched the row;
    revert here would restore stale state on top of the newer change.
    """
    errors: List[str] = []
    hold_updates = op["payload"].get("hold_updates") or []
    if not hold_updates:
        return errors
    # Compare current HOLD_REM vs the new_hold_rem we wrote. A mismatch means
    # someone (or another op) changed the row after our clear.
    tmp = f"#chk_hc_{uuid.uuid4().hex[:8]}"
    try:
        # COLLATE DATABASE_DEFAULT so the temp table inherits the user DB
        # collation, not tempdb's — without this the JOIN to
        # ARS_NL_TBL_HOLD_TRACKING raises SQL 468 (collation conflict). Same
        # pattern apply_pend_alc_delta uses.
        conn.execute(text(
            f"CREATE TABLE {tmp} ("
            "  werks         NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  var_art       NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sz            NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  expected_rem  FLOAT NOT NULL"
            ")"
        ))
        cur = conn.connection.cursor()
        try:
            try: cur.fast_executemany = True
            except Exception: pass
            cur.executemany(
                f"INSERT INTO {tmp} (werks, var_art, sz, expected_rem) "
                "VALUES (?, ?, ?, ?)",
                [(str(u.get("werks") or ""),
                  str(u.get("var_art") or ""),
                  str(u.get("sz") or ""),
                  float(u.get("new_hold_rem") or 0))
                 for u in hold_updates
                 if u.get("werks") and u.get("var_art") is not None],
            )
        finally:
            cur.close()
        cnt = conn.execute(text(f"""
            SELECT COUNT(*)
            FROM [{HOLD_TRACKING_TABLE}] H
            JOIN {tmp} u
              ON  H.WERKS = u.werks
             AND CAST(H.VAR_ART AS NVARCHAR(30)) = u.var_art
             AND ISNULL(H.SZ,'') = u.sz
            WHERE ABS(ISNULL(H.HOLD_REM, 0) - u.expected_rem) > 0.001
        """)).scalar() or 0
    finally:
        _drop_tmp(conn, tmp)
    if cnt > 0:
        errors.append(
            f"{cnt} hold row(s) have been modified after this clear — "
            f"revert the newer op first"
        )
    return errors


def _check_hold_revise_revert(conn, op: Dict) -> List[str]:
    """Symmetric check for HOLD_REVISE: refuse if HOLD_REM diverged from the
    new_hold_rem we wrote at revise time."""
    return _check_hold_clear_revert(conn, op)


def _revert_hold_clear(conn, payload: Dict) -> Dict:
    """Restore HOLD_REM / IS_CLOSED / CLOSED_DATE on tracker rows from the
    clear's pre-image, then re-sync MSA HOLD_QTY / FNL_Q.

    Joins on (WERKS, VAR_ART, SZ) — there's no tracker PK ID.
    """
    hold_updates = payload.get("hold_updates") or []
    if not hold_updates:
        return {"hold_rows_reverted": 0, "msa_resync": {}, "_skip_post_bootstrap": True}

    tmp = f"#hc_rev_{uuid.uuid4().hex[:8]}"
    rows_reverted = 0
    try:
        conn.execute(text(
            f"CREATE TABLE {tmp} ("
            "  werks            NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  var_art          NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sz               NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  alloc_type       NVARCHAR(10) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  old_hold_rem     FLOAT        NOT NULL,"
            "  old_is_closed    BIT          NOT NULL,"
            "  old_closed_date  DATETIME     NULL"
            ")"
        ))
        import datetime as _dt
        def _parse_dt(v):
            if not v: return None
            if isinstance(v, _dt.datetime): return v
            try:
                return _dt.datetime.fromisoformat(str(v).rstrip("Z"))
            except Exception:
                return None
        cur = conn.connection.cursor()
        try:
            try: cur.fast_executemany = True
            except Exception: pass
            cur.executemany(
                f"INSERT INTO {tmp} (werks, var_art, sz, alloc_type, "
                "                    old_hold_rem, old_is_closed, "
                "                    old_closed_date) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(str(u.get("werks") or ""),
                  str(u.get("var_art") or ""),
                  str(u.get("sz") or ""),
                  str(u.get("alloc_type") or ""),
                  float(u.get("old_hold_rem") or 0),
                  int(u.get("was_closed") or 0),
                  _parse_dt(u.get("old_closed_date")))
                 for u in hold_updates
                 if u.get("werks") and u.get("var_art") is not None],
            )
        finally:
            cur.close()
        res = conn.execute(text(f"""
            UPDATE H
               SET H.HOLD_REM    = u.old_hold_rem,
                   H.IS_CLOSED   = u.old_is_closed,
                   H.CLOSED_DATE = u.old_closed_date,
                   H.LAST_UPDATED = GETDATE()
            FROM [{HOLD_TRACKING_TABLE}] H
            JOIN {tmp} u
              ON  H.WERKS = u.werks
             AND CAST(H.VAR_ART AS NVARCHAR(30)) = u.var_art
             AND ISNULL(H.SZ,'') = u.sz
             AND ISNULL(H.ALLOC_TYPE,'') = u.alloc_type
        """))
        rows_reverted = int(res.rowcount or 0)
    finally:
        _drop_tmp(conn, tmp)

    conn.commit()

    # Re-sync MSA HOLD_QTY / FNL_Q full-table — the post-revert bootstrap in
    # revert_operation handles PEND, not HOLD, so we run it here.
    msa_resync: Dict = {}
    try:
        msa_resync = bootstrap_msa_hold_sync(conn)
    except Exception as e:
        logger.warning(f"[revert_hold_clear] bootstrap_msa_hold_sync failed: {e}")
        msa_resync = {"error": str(e)}

    return {
        "hold_rows_reverted": rows_reverted,
        "msa_resync":         msa_resync,
        # Skip the PEND post-bootstrap in revert_operation — hold-clear didn't
        # touch PEND_ALC and a PEND bootstrap here is pure overhead.
        "_skip_post_bootstrap": True,
    }


def _revert_hold_revise(conn, payload: Dict) -> Dict:
    """Restore HOLD_REM / HOLD_QTY_INITIAL / IS_CLOSED on tracker rows from
    the revise's pre-image, then re-sync MSA HOLD_QTY / FNL_Q.

    A revise can either accumulate (was_closed=0, both REM and INITIAL went
    up by add_qty) or re-open (was_closed=1, REM and INITIAL set to add_qty,
    IS_CLOSED flipped 1→0). Restoring old_hold_rem + old_initial + was_closed
    reverses both branches symmetrically.
    """
    hold_updates = payload.get("hold_updates") or []
    if not hold_updates:
        return {"hold_rows_reverted": 0, "msa_resync": {}, "_skip_post_bootstrap": True}

    tmp = f"#hr_rev_{uuid.uuid4().hex[:8]}"
    rows_reverted = 0
    try:
        conn.execute(text(
            f"CREATE TABLE {tmp} ("
            "  werks         NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  var_art       NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sz            NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  alloc_type    NVARCHAR(10) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  old_hold_rem  FLOAT        NOT NULL,"
            "  old_initial   FLOAT        NOT NULL,"
            "  was_closed    BIT          NOT NULL"
            ")"
        ))
        cur = conn.connection.cursor()
        try:
            try: cur.fast_executemany = True
            except Exception: pass
            cur.executemany(
                f"INSERT INTO {tmp} (werks, var_art, sz, alloc_type, "
                "                    old_hold_rem, old_initial, was_closed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(str(u.get("werks") or ""),
                  str(u.get("var_art") or ""),
                  str(u.get("sz") or ""),
                  str(u.get("alloc_type") or ""),
                  float(u.get("old_hold_rem") or 0),
                  float(u.get("old_initial") or 0),
                  int(u.get("was_closed") or 0))
                 for u in hold_updates
                 if u.get("werks") and u.get("var_art") is not None],
            )
        finally:
            cur.close()
        res = conn.execute(text(f"""
            UPDATE H
               SET H.HOLD_REM         = u.old_hold_rem,
                   H.HOLD_QTY_INITIAL = u.old_initial,
                   H.IS_CLOSED        = u.was_closed,
                   H.CLOSED_DATE      = CASE WHEN u.was_closed = 1
                                             THEN ISNULL(H.CLOSED_DATE, GETDATE())
                                             ELSE NULL END,
                   H.LAST_UPDATED     = GETDATE()
            FROM [{HOLD_TRACKING_TABLE}] H
            JOIN {tmp} u
              ON  H.WERKS = u.werks
             AND CAST(H.VAR_ART AS NVARCHAR(30)) = u.var_art
             AND ISNULL(H.SZ,'') = u.sz
             AND ISNULL(H.ALLOC_TYPE,'') = u.alloc_type
        """))
        rows_reverted = int(res.rowcount or 0)
    finally:
        _drop_tmp(conn, tmp)

    conn.commit()

    msa_resync: Dict = {}
    try:
        msa_resync = bootstrap_msa_hold_sync(conn)
    except Exception as e:
        logger.warning(f"[revert_hold_revise] bootstrap_msa_hold_sync failed: {e}")
        msa_resync = {"error": str(e)}

    return {
        "hold_rows_reverted": rows_reverted,
        "msa_resync":         msa_resync,
        "_skip_post_bootstrap": True,
    }


def stamp_bdc_qty(
    conn, article_rdc_pairs: Optional[List[Dict]] = None,
    store_scoped: bool = False,
    alloc_type: Optional[str] = None,
) -> List[Dict]:
    """Set BDC_QTY = current PEND_QTY and LAST_BDC_AT = now for open rows.

    Returns a list of {pend_alc_id, old_bdc_qty, old_last_bdc_at} for every row
    touched — the caller persists this in the operations log so the BDC stamp
    can be reverted later. `new_bdc_qty` is not stored (it's recomputed at
    revert time from the live PEND_QTY) — that alone cuts the JSON payload by
    ~25 % when stamping hundreds of thousands of rows.

    article_rdc_pairs: list of dicts with rdc (= the DISPATCH warehouse, the
        BDC file's VENDOR), article_number, optional st_cd.
        - If `st_cd` is provided, scoped to that exact destination store row.
        - If `st_cd` omitted, falls back to (SRC_RDC, ARTICLE) matching.
    If article_rdc_pairs is None, stamps ALL open rows globally.

    store_scoped: pass True when the caller filtered by store (st_cd list
        non-empty on the generate request). Drops the legacy `u.st_cd = ''`
        wildcard branch so a pair whose pend row has an empty ST_CD can never
        stamp EVERY store's rows for that (RDC, ARTICLE) — FS-13 defect #3.
        With the wildcard dropped, `u.st_cd = ''` matches only pend rows whose
        own ST_CD is empty (exact-key semantics). Default False preserves
        legacy behaviour for callers without a store filter.

    alloc_type: 'FRESH' / 'GRT' (Generate BDC, 2026-11-23) — stamp only open rows
        of that type (blank / NULL ALLOC_TYPE counts as FRESH), so a FRESH BDC never
        stamps a GRT row of the same (SRC_RDC, ST_CD, ARTICLE). None = any type.
    """
    ensure_pend_alc_table(conn)
    type_params: Dict = {}
    type_pred = ""
    if alloc_type:
        type_pred = (" AND (CASE WHEN ISNULL(P.ALLOC_TYPE,'') = '' THEN 'FRESH' "
                     "ELSE UPPER(P.ALLOC_TYPE) END) = :stamp_atype")
        type_params["stamp_atype"] = str(alloc_type).strip().upper()

    # First, capture current state of rows that WILL be stamped.  We use
    # OUTPUT INSERTED.* on the UPDATE so we get pre-image and post-image in
    # one round-trip.
    if article_rdc_pairs:
        tmp = f"#bdc_stamp_{uuid.uuid4().hex[:8]}"
        conn.execute(text(
            f"CREATE TABLE {tmp} "
            f"(rdc NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
            f"st_cd NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
            f"art NVARCHAR(30) COLLATE DATABASE_DEFAULT)"
        ))
        conn.execute(
            text(f"INSERT INTO {tmp} VALUES (:r, :s, :a)"),
            [{
                "r": str(p["rdc"]),
                "s": (str(p.get("st_cd") or "").strip() or ""),
                "a": str(p["article_number"]),
            } for p in article_rdc_pairs]
        )
        # store_scoped=True → exact ST_CD match only (empty matches empty);
        # legacy default keeps the empty-st_cd wildcard for callers that pass
        # pairs without store scoping and mean "any store".
        st_pred = (
            "ISNULL(P.ST_CD,'') = u.st_cd" if store_scoped
            else "(u.st_cd = '' OR ISNULL(P.ST_CD,'') = u.st_cd)"
        )
        rows = conn.execute(text(f"""
            UPDATE P
               SET P.BDC_QTY    = P.PEND_QTY,
                   P.LAST_BDC_AT = GETDATE()
            OUTPUT INSERTED.ID, DELETED.BDC_QTY, DELETED.LAST_BDC_AT
            FROM {PEND_ALC_TABLE} P
            JOIN {tmp} u
              ON {src_rdc_sql('P')} = u.rdc
             AND P.ARTICLE_NUMBER = u.art
             AND {st_pred}
            WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0{type_pred}
        """), type_params).fetchall()
        try:
            conn.execute(text(
                f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"
            ))
        except Exception:
            pass
    else:
        rows = conn.execute(text(f"""
            UPDATE P
               SET P.BDC_QTY     = P.PEND_QTY,
                   P.LAST_BDC_AT  = GETDATE()
            OUTPUT INSERTED.ID, DELETED.BDC_QTY, DELETED.LAST_BDC_AT
            FROM {PEND_ALC_TABLE} P
            WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0{type_pred}
        """), type_params).fetchall()

    conn.commit()
    return [
        {
            "pend_alc_id":     int(r[0]),
            "old_bdc_qty":     float(r[1] or 0),
            "old_last_bdc_at": r[2].isoformat() if r[2] else None,
        }
        for r in rows
    ]


def apply_do_deductions(conn, rows: List[Dict],
                        deduction_method: str = "FIFO",
                        target_session_id: Optional[str] = None,
                        commit: bool = True) -> Dict:
    """Increment DO_QTY in ARS_PEND_ALC for each DO row using FIFO across
    multiple open session rows for the same (RDC, ST_CD, ARTICLE).

    deduction_method (FS-12):
      • 'FIFO' (default)   — byte-identical to the original behaviour:
        open rows drain in APPROVED_AT ASC, ID ASC order.
      • 'SESSION_FIRST'    — rows of `target_session_id` drain to zero
        before any other session's oldest row is touched; the remainder
        then follows plain FIFO.
      • 'SESSION_ONLY'     — deduct exclusively from `target_session_id`
        rows; DO qty exceeding that session's open capacity surfaces in
        `overflow_rows` as unapplied.
    target_session_id is REQUIRED when deduction_method != 'FIFO' — this is
    the PEND_ALC SESSION_ID (allocation session), not the upload session_id
    used as the ops-log key.

    Set-based implementation: input rows are bulk-loaded into a temp table,
    aggregated by (RDC, ST_CD, ARTICLE), then one UPDATE..JOIN uses a windowed
    running-sum CTE to assign the FIFO apply-qty across all open PEND_ALC
    rows in a single statement. Replaces the prior per-row Python loop
    (5K input rows = 10K+ round-trips → minutes) with one bulk pass
    (5K input rows = sub-second).

    Returns: {
        "touched":      int,         # rows actually updated
        "pend_updates": [             # per-row deltas for the operations log
            {"pend_alc_id", "qty_added", "was_just_closed",
             "prev_last_do_at"}
        ],
    }
    The caller writes `pend_updates` into the audit payload so a future
    revert can subtract those exact qtys from those exact rows.

    rows: list of dicts with keys rdc, article_number, do_qty.
          Optional: st_cd, do_number, allocation_number, alloc_type.
          `rdc` (or `src_rdc`) is the DISPATCH warehouse on the SAP DO and
          is matched against each pend row's SRC_RDC.

    Typed scoping (Package 3): a row carrying alloc_type ∈ {FRESH, GRT}
    only drains PEND rows whose *folded* type matches — folded =
    CASE WHEN ISNULL(ALLOC_TYPE,'')='' THEN 'FRESH' ELSE ALLOC_TYPE END,
    i.e. legacy (NULL/'') pend rows count as FRESH. Rows without an
    alloc_type behave exactly as before: when NO input row is typed the
    SQL executed is byte-identical to the untyped implementation; in a
    mixed upload the typed buckets drain first (within each st_cd scope),
    then untyped input absorbs residual capacity across all types.

    FIFO and matching semantics:
      • Open rows ordered by APPROVED_AT ASC, ID ASC.
      • Rows with a store use that store, whatever their allocation_number says
        (2026-12-15; before, the BDC's store replaced it). A row with an
        allocation_number and NO store takes the BDC's store when only one store
        has the article in that BDC, else it stays store-less (any store).
      • st_cd-scoped input (after alloc-resolve) matches only rows with
        that ST_CD; empty-st_cd input matches any row regardless of ST_CD.
      • st_cd-scoped input is applied first (in its own pass), then
        empty-st_cd input absorbs residual capacity. This matches the
        original input-order behavior in every realistic CSV (templates
        always include st_cd uniformly).

    Does NOT touch ARS_NL_TBL_HOLD_TRACKING. Hold release was decoupled
    from DO upload by product decision — HOLD_REM stays at its post-listing
    value regardless of DO shipping. Hold Dashboard, MSA HOLD_QTY (via
    bootstrap_msa_hold_sync), and listing RL_HOLD_QTY all consume HOLD_REM
    directly and will over-state held qty until a separate process releases
    the hold.
    """
    method = (deduction_method or "FIFO").strip().upper()
    if method not in ("FIFO", "SESSION_FIRST", "SESSION_ONLY"):
        raise ValueError(f"Unknown deduction_method: {deduction_method!r}")
    if method != "FIFO" and not (target_session_id or "").strip():
        raise ValueError(
            f"target_session_id is required when deduction_method={method}"
        )
    # SQL fragments injected into the windowed CTE below. Both are empty
    # strings for FIFO so the default SQL stays byte-identical.
    sess_order  = ""   # prefix for both window ORDER BYs (SESSION_FIRST)
    sess_filter = ""   # extra open-rows WHERE predicate (SESSION_ONLY)
    sess_params: Dict = {}
    if method == "SESSION_FIRST":
        sess_order  = "CASE WHEN P.SESSION_ID = :tsid THEN 0 ELSE 1 END, "
        sess_params = {"tsid": str(target_session_id).strip()}
    elif method == "SESSION_ONLY":
        sess_filter = " AND P.SESSION_ID = :tsid"
        sess_params = {"tsid": str(target_session_id).strip()}

    valid = [r for r in rows if float(r.get("do_qty", 0) or 0) > 0]
    if not valid:
        return {"touched": 0, "pend_updates": []}

    ensure_pend_alc_table(conn)

    # Build input tuples with a stable sequence index so STRING_AGG can
    # rebuild DO_NUMBER concatenation in the original input order.
    input_rows = []
    for seq, r in enumerate(valid):
        input_rows.append({
            "seq":      seq,
            "rdc":      str(r.get("src_rdc") or r["rdc"]).strip(),  # dispatch WH
            "st_cd":    (str(r.get("st_cd") or "").strip() or ""),
            "art":      str(r["article_number"]).strip(),
            "alloc_no": (str(r.get("allocation_number") or "").strip() or ""),
            "qty":      float(r["do_qty"]),
            "do_num":   (str(r.get("do_number") or "").strip() or None),
            # '' = untyped (today's behaviour); FRESH/GRT scopes the FIFO
            # to PEND rows whose folded ALLOC_TYPE matches.
            "alloc_type": _norm_alloc_type(r.get("alloc_type")) or "",
        })

    tmp_in   = f"#do_in_{uuid.uuid4().hex[:8]}"
    tmp_out  = f"#do_out_{uuid.uuid4().hex[:8]}"
    pend_updates: List[Dict] = []
    # D-2 fix: per-agg-key over-ship — input do_qty minus applied qty per
    # (rdc, st_cd, art). Surfaced in the response + ops_log so the user can
    # see what didn't land. Audit-only; we don't auto-correct since the DO
    # already happened in SAP.
    overflow_rows: List[Dict] = []
    touched = 0
    timings = StepTimer()

    try:
        # Stage input rows. Use fast_executemany for the bulk load.
        # alloc_no carries the user-supplied ALLOCATION_NUMBER (or '') so the
        # alloc-resolve pass below can look it up against ARS_BDC_HISTORY and
        # pin the deduction to the BDC's destination store.
        # NVARCHAR columns are declared COLLATE DATABASE_DEFAULT so the temp
        # table inherits the user DB's collation instead of tempdb's. Without
        # this, joins against ARS_BDC_HISTORY / ARS_PEND_ALC fail with
        # "Cannot resolve the collation conflict" on servers where tempdb
        # (Latin1_General_CI_AS) differs from the user DB
        # (SQL_Latin1_General_CP1_CI_AS).
        conn.execute(text(
            f"CREATE TABLE {tmp_in} ("
            "  seq      INT          NOT NULL,"
            "  rdc      NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  st_cd    NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL,"   # '' means no-store-scope
            "  art      NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  alloc_no NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"   # '' means no allocation match
            "  qty      FLOAT        NOT NULL,"
            "  do_num   NVARCHAR(50) COLLATE DATABASE_DEFAULT NULL,"
            "  alloc_type NVARCHAR(10) COLLATE DATABASE_DEFAULT NOT NULL"  # '' means no type scope
            ")"
        ))
        raw = conn.connection
        cur = raw.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            cur.executemany(
                f"INSERT INTO {tmp_in} (seq, rdc, st_cd, art, alloc_no, qty, do_num, alloc_type) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(r["seq"], r["rdc"], r["st_cd"], r["art"], r["alloc_no"],
                  r["qty"], r["do_num"], r["alloc_type"])
                 for r in input_rows],
            )
        finally:
            cur.close()
        timings.lap("stage")

        # A row with a BDC NO but no store: the BDC gives the store when only one
        # store has the article there. The store in the file always wins (2026-12-15).
        _resolve_blank_do_store(conn, tmp_in)
        timings.lap("resolve_store")

        # Output capture table for OUTPUT INSERTED/DELETED → pend_updates.
        conn.execute(text(
            f"CREATE TABLE {tmp_out} ("
            "  pend_alc_id     BIGINT  NOT NULL,"
            "  qty_added       FLOAT   NOT NULL,"
            "  was_just_closed BIT     NOT NULL,"
            "  prev_last_do_at DATETIME NULL"
            ")"
        ))

        # Type buckets (Package 3). When no input row carries an alloc_type
        # the single (None) bucket adds NO SQL fragments — the statements
        # below are byte-identical to the untyped implementation. When typed
        # rows exist, each typed bucket filters its input agg to that type
        # AND restricts open_ranked to PEND rows whose folded ALLOC_TYPE
        # matches (folded: NULL/'' → FRESH), so the FIFO running sums are
        # computed within the type. The '' bucket (untyped input in a mixed
        # upload) runs last within each scope and matches any type — exactly
        # today's behaviour on whatever capacity the typed passes left.
        typed_vals  = sorted({r["alloc_type"] for r in input_rows if r["alloc_type"]})
        has_untyped = any(not r["alloc_type"] for r in input_rows)
        # The DO's rdc is the dispatch warehouse: FIFO partitions, matching,
        # overflow and the BDC auto-close below all key on the row's SRC_RDC.
        p_src = src_rdc_sql("P")
        if typed_vals:
            type_buckets = [(t, True) for t in typed_vals]
            if has_untyped:
                type_buckets.append(("", True))
        else:
            type_buckets = [(None, False)]

        # One pass per scope-bucket. Scoped (st_cd != '') first so it claims
        # its targeted PEND_ALC rows before empty-st_cd input can absorb them
        # — preserves the original input-order behavior in mixed CSVs.
        for scope in ("scoped", "global"):
            if scope == "scoped":
                scope_pred = "agg.st_cd <> ''"
                join_pred  = "agg.st_cd = ISNULL(o.ST_CD,'')"
                fifo_part  = f"{p_src}, ISNULL(P.ST_CD,''), P.ARTICLE_NUMBER"
            else:
                scope_pred = "agg.st_cd = ''"
                join_pred  = "1 = 1"
                # One queue over all stores: with a queue per store (until 2026-12-15)
                # every store's pending was drawn down by the full qty.
                fifo_part  = f"{p_src}, P.ARTICLE_NUMBER"

            # Typed buckets first (they pin their PEND rows), '' bucket last.
            for dtype, type_aware in type_buckets:
                if type_aware:
                    agg_type_pred = " AND alloc_type = :dtype"
                    # '' bucket = untyped input → no open-rows restriction.
                    open_type_pred = (
                        " AND (CASE WHEN ISNULL(P.ALLOC_TYPE,'') = '' "
                        "THEN 'FRESH' ELSE P.ALLOC_TYPE END) = :dtype"
                        if dtype else ""
                    )
                else:
                    agg_type_pred  = ""
                    open_type_pred = ""

                # Aggregate input within the current scope by (rdc, st_cd, art).
                # do_numbers preserves input order via STRING_AGG WITHIN GROUP.
                sql = f"""
                ;WITH agg AS (
                    SELECT rdc, st_cd, art,
                           SUM(qty) AS qty,
                           STRING_AGG(do_num, ', ') WITHIN GROUP (ORDER BY seq) AS do_numbers
                    FROM {tmp_in}
                    WHERE qty > 0{agg_type_pred}
                    GROUP BY rdc, st_cd, art
                ),
                open_ranked AS (
                    SELECT P.ID,
                           P.ALLOC_QTY,
                           P.DO_QTY,
                           (P.ALLOC_QTY - P.DO_QTY) AS need,
                           SUM(P.ALLOC_QTY - P.DO_QTY) OVER (
                               PARTITION BY {fifo_part}
                               ORDER BY {sess_order}P.APPROVED_AT, P.ID
                               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                           ) AS cum_after,
                           ISNULL(SUM(P.ALLOC_QTY - P.DO_QTY) OVER (
                               PARTITION BY {fifo_part}
                               ORDER BY {sess_order}P.APPROVED_AT, P.ID
                               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                           ), 0) AS cum_before,
                           {p_src} AS SRC_KEY, P.ST_CD, P.ARTICLE_NUMBER
                    FROM {PEND_ALC_TABLE} P
                    WHERE P.IS_CLOSED = 0 AND (P.ALLOC_QTY - P.DO_QTY) > 0{sess_filter}{open_type_pred}
                ),
                alloc_plan AS (
                    SELECT o.ID,
                           agg.do_numbers,
                           CASE
                               WHEN agg.qty <= o.cum_before THEN 0
                               WHEN agg.qty >= o.cum_after  THEN o.need
                               ELSE agg.qty - o.cum_before
                           END AS apply_qty
                    FROM open_ranked o
                    JOIN agg
                      ON agg.rdc = o.SRC_KEY
                     AND agg.art = o.ARTICLE_NUMBER
                     AND {join_pred}
                    WHERE {scope_pred}
                )
                UPDATE P
                   SET P.DO_QTY         = P.DO_QTY + alloc_plan.apply_qty,
                       P.IS_CLOSED      = CASE WHEN P.DO_QTY + alloc_plan.apply_qty >= P.ALLOC_QTY THEN 1 ELSE 0 END,
                       P.LAST_DO_AT     = GETDATE(),
                       P.DO_UPLOADED_AT = GETDATE(),
                       P.DO_NUMBER      = CASE
                           WHEN alloc_plan.do_numbers IS NULL OR alloc_plan.do_numbers = '' THEN P.DO_NUMBER
                           WHEN P.DO_NUMBER IS NULL OR P.DO_NUMBER = ''         THEN alloc_plan.do_numbers
                           ELSE P.DO_NUMBER + ', ' + alloc_plan.do_numbers
                       END
                OUTPUT INSERTED.ID,
                       INSERTED.DO_QTY - DELETED.DO_QTY AS qty_added,
                       CASE WHEN INSERTED.IS_CLOSED = 1 AND DELETED.IS_CLOSED = 0 THEN 1 ELSE 0 END AS was_just_closed,
                       DELETED.LAST_DO_AT AS prev_last_do_at
                  INTO {tmp_out} (pend_alc_id, qty_added, was_just_closed, prev_last_do_at)
                FROM {PEND_ALC_TABLE} P
                JOIN alloc_plan ON P.ID = alloc_plan.ID
                WHERE alloc_plan.apply_qty > 0
                """
                # sess_params only exists for SESSION_FIRST / SESSION_ONLY;
                # dtype only for type-aware buckets. Plain FIFO with untyped
                # input executes the statement exactly as before.
                exec_params = dict(sess_params)
                if type_aware:
                    exec_params["dtype"] = dtype
                if exec_params:
                    conn.execute(text(sql), exec_params)
                else:
                    conn.execute(text(sql))
        timings.lap("fifo")

        # Pull captured deltas for the audit payload.
        for r in conn.execute(text(
            f"SELECT pend_alc_id, qty_added, was_just_closed, prev_last_do_at "
            f"FROM {tmp_out}"
        )).fetchall():
            pend_updates.append({
                "pend_alc_id":     int(r[0]),
                "qty_added":       float(r[1] or 0),
                "was_just_closed": bool(r[2]),
                "prev_last_do_at": r[3].isoformat() if r[3] else None,
            })
        touched = len(pend_updates)
        timings.lap("capture")

        # ---- D-2 fix: compute over-ship per agg key ----------------------
        # For each (rdc, st_cd, art) input agg key, overflow = input_qty -
        # SUM(qty_added across matching PEND rows). The FIFO inside the
        # alloc_plan CTE caps apply_qty at o.need per row, so anything past
        # the total open PEND capacity for the key vanishes — without this
        # report the user has no way to see it.
        try:
            # 2026-12-11 speed fix: aggregate the applied qty ONCE into a temp
            # table (tmp_out -> ARS_PEND_ALC by ID = clustered-key seeks). The old
            # CTE sat inside two correlated sub-queries and could be rebuilt per
            # input key over all 32M ARS_PEND_ALC rows (a 102,044-row DO hung
            # 40+ min here). Same rows out: blank-store input matches every
            # store's applied qty for (rdc, art); a store input matches its own.
            tmp_applied = f"#do_applied_{uuid.uuid4().hex[:8]}"
            conn.execute(text(f"""
                SELECT {p_src}               AS rdc,
                       ISNULL(P.ST_CD,'')    AS st_cd,
                       P.ARTICLE_NUMBER      AS art,
                       SUM(o.qty_added)      AS applied_qty
                INTO {tmp_applied}
                FROM {tmp_out} o
                JOIN {PEND_ALC_TABLE} P ON P.ID = o.pend_alc_id
                GROUP BY {p_src}, ISNULL(P.ST_CD,''), P.ARTICLE_NUMBER
            """))
            overflow_sql = f"""
                ;WITH input_agg AS (
                    SELECT rdc, st_cd, art, SUM(qty) AS do_qty
                    FROM {tmp_in}
                    WHERE qty > 0
                    GROUP BY rdc, st_cd, art
                ),
                a_store AS (
                    SELECT rdc, st_cd, art, SUM(applied_qty) AS q
                    FROM {tmp_applied} GROUP BY rdc, st_cd, art
                ),
                a_all AS (
                    SELECT rdc, art, SUM(applied_qty) AS q
                    FROM {tmp_applied} GROUP BY rdc, art
                ),
                joined AS (
                    SELECT i.rdc, i.st_cd, i.art, i.do_qty,
                           CASE WHEN i.st_cd = '' THEN ISNULL(aa.q, 0)
                                ELSE ISNULL(s.q, 0) END AS applied_qty
                    FROM input_agg i
                    LEFT JOIN a_store s
                           ON i.st_cd <> '' AND s.rdc = i.rdc AND s.art = i.art
                          AND s.st_cd = i.st_cd
                    LEFT JOIN a_all aa
                           ON i.st_cd = '' AND aa.rdc = i.rdc AND aa.art = i.art
                )
                SELECT rdc, st_cd, art, do_qty, applied_qty,
                       (do_qty - applied_qty) AS overflow_qty
                FROM joined
                WHERE (do_qty - applied_qty) > 0.001
            """
            try:
                overflow_found = conn.execute(text(overflow_sql)).fetchall()
            finally:
                _drop_tmp(conn, tmp_applied)
            for r in overflow_found:
                overflow_rows.append({
                    "rdc":          r[0],
                    "st_cd":        r[1] or "",
                    "art":          r[2],
                    "do_qty":       float(r[3] or 0),
                    "applied_qty":  float(r[4] or 0),
                    "overflow_qty": float(r[5] or 0),
                })
        except Exception as e:
            logger.warning(f"[do] overflow computation skipped: {e}")
        timings.lap("overflow")

        # ARS_BDC_HISTORY is NOT changed here (2026-12-15). Closing the BDC line in this
        # step made it CONFIRMED before its DO qty was written, so DO_RECEIVED stayed 0.
        # update_bdc_history_with_do(conn, rows, pend_updates) writes qty and status together.

        # Hold tracking (ARS_NL_TBL_HOLD_TRACKING) is intentionally NOT
        # touched here. DO upload only updates PEND_ALC + BDC_HISTORY.
        # Holds are released by a different lifecycle event (or never, per
        # current product decision) — see the team's notes on hold release.
    except Exception:
        # Drop temp tables, re-raise to bubble up to endpoint
        try:
            conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_in}')   IS NOT NULL DROP TABLE {tmp_in}"))
            conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_out}')  IS NOT NULL DROP TABLE {tmp_out}"))
        except Exception:
            pass
        raise
    else:
        try:
            conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_in}')   IS NOT NULL DROP TABLE {tmp_in}"))
            conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp_out}')  IS NOT NULL DROP TABLE {tmp_out}"))
        except Exception:
            pass

    if commit:                      # commit=False: the DO preview rolls everything back (2026-12-14)
        conn.commit()
    timings.lap("commit")
    return {
        "touched":             touched,
        "pend_updates":        pend_updates,
        # D-2 fix: surface over-ship for ops/audit.
        "overflow_rows":       overflow_rows,
        "overflow_total_qty":  sum(o["overflow_qty"] for o in overflow_rows),
        # Seconds per step, so a slow DO update shows which step is slow.
        "timings":             timings.as_dict(),
    }


# ---------------------------------------------------------------------------
# Adhoc hold-clear — release qty from ARS_NL_TBL_HOLD_TRACKING and re-sync
# MSA HOLD_QTY/FNL_Q so the released qty is immediately allocatable.
#
# Symmetric with apply_adhoc_close: takes a list of {werks, var_art, sz,
# release_qty?}, captures before-image for each, updates HOLD_REM/IS_CLOSED,
# then re-aggregates HOLD_QTY on ARS_MSA_TOTAL (and FNL_Q rolldown to
# VAR_ART / GEN_ART) for affected (RDC, ARTICLE) keys.
# ---------------------------------------------------------------------------
HOLD_TRACKING_TABLE = "ARS_NL_TBL_HOLD_TRACKING"


def _has_col(conn, table: str, col: str) -> bool:
    return bool(conn.execute(text(
        "SELECT CASE WHEN COL_LENGTH(:t, :c) IS NULL THEN 0 ELSE 1 END"
    ), {"t": f"dbo.{table}", "c": col}).scalar())


def hold_src_rdc_sql(alias: Optional[str] = None,
                     master_rdc: Optional[str] = None) -> str:
    """SQL for the warehouse a hold is reserved at (MSA deducts HOLD_QTY
    there). Same contract as src_rdc_sql: RDC is the store's own warehouse,
    SRC_RDC the reserving one; rows that predate SRC_RDC held the reserving
    warehouse in RDC (2026-10-05 contract). `master_rdc` is an optional last
    fallback, e.g. a store-master column for rows with no RDC at all."""
    p = f"{alias}." if alias else ""
    parts = [f"NULLIF({p}[SRC_RDC], '')", f"NULLIF({p}[RDC], '')"]
    if master_rdc:
        parts.append(master_rdc)
    return f"COALESCE({', '.join(parts)})"


def _ensure_hold_audit_columns(conn) -> None:
    """Idempotent ALTER: add LAST_REMARKS + LAST_UPDATED_BY to the hold
    tracker. Adhoc clear/revise stamp these so the dashboard can show who
    manually touched a row and why — the normal Step A/B flow leaves them
    NULL. Also guarantees SRC_RDC, which every hold reader resolves through
    hold_src_rdc_sql().
    """
    conn.execute(text(f"""
        IF COL_LENGTH('dbo.{HOLD_TRACKING_TABLE}', 'SRC_RDC') IS NULL
            ALTER TABLE [{HOLD_TRACKING_TABLE}] ADD [SRC_RDC] NVARCHAR(20) NULL
    """))
    conn.execute(text(f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.columns
            WHERE object_id = OBJECT_ID('{HOLD_TRACKING_TABLE}')
              AND name = 'LAST_REMARKS'
        )
        ALTER TABLE [{HOLD_TRACKING_TABLE}] ADD [LAST_REMARKS] NVARCHAR(500) NULL
    """))
    conn.execute(text(f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.columns
            WHERE object_id = OBJECT_ID('{HOLD_TRACKING_TABLE}')
              AND name = 'LAST_UPDATED_BY'
        )
        ALTER TABLE [{HOLD_TRACKING_TABLE}] ADD [LAST_UPDATED_BY] NVARCHAR(100) NULL
    """))
    conn.commit()


def apply_hold_clear(
    conn,
    rows: List[Dict],
    reason: str = "",
    created_by: Optional[str] = None,
) -> Dict:
    """Clear (full or partial) hold rows for the given (WERKS, VAR_ART, SZ)
    keys. Each input may carry an optional `release_qty`:
      * omitted / >= HOLD_REM → full close (HOLD_REM = 0, IS_CLOSED = 1).
      * 0 < release_qty < HOLD_REM → partial release (HOLD_REM -= release_qty).

    After tracker mutation, re-aggregates HOLD_QTY on MSA_TOTAL from the
    tracker (open rows only) for the affected (RDC, ARTICLE) keys and
    recomputes FNL_Q = max(STK_QTY - PEND_QTY - HOLD_QTY, 0). FNL_Q is
    then rolled up to ARS_MSA_VAR_ART / ARS_MSA_GEN_ART using the same
    SQL shape as apply_pend_alc_delta.

    Returns: {touched_hold, hold_updates, msa_total, msa_var_art, msa_gen_art}.
    `hold_updates` is the audit list for the operations log.
    """
    result: Dict = {
        "touched_hold": 0, "hold_updates": [],
        "msa_total": 0, "msa_var_art": 0, "msa_gen_art": 0,
        "error": None,
    }

    # Normalise input — accept ints/strings for VAR_ART.
    norm_rows: List[Dict] = []
    for r in rows or []:
        werks = str(r.get("werks") or "").strip()
        var_art = str(r.get("var_art") or "").strip().split(".")[0]
        sz = str(r.get("sz") or "").strip()
        if not werks or not var_art:
            continue
        rq = r.get("release_qty")
        try:
            rq_val = float(rq) if rq not in (None, "", "null") else None
        except (TypeError, ValueError):
            rq_val = None
        norm_rows.append({"werks": werks, "var_art": var_art, "sz": sz,
                          "release_qty": rq_val})
    if not norm_rows:
        return result

    safe_reason = (reason or "").strip()[:500]
    safe_user   = (created_by or "")[:100]
    tmp_in   = f"#hold_clear_in_{uuid.uuid4().hex[:8]}"
    tmp_keys = f"#hold_clear_keys_{uuid.uuid4().hex[:8]}"
    try:
        _ensure_hold_audit_columns(conn)
        # 1. Stage the input keys + their release_qty.
        conn.execute(text(
            f"CREATE TABLE {tmp_in} ("
            "  werks       NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  var_art     NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sz          NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  release_qty FLOAT NULL"
            ")"
        ))
        raw = conn.connection
        cur = raw.cursor()
        try:
            try: cur.fast_executemany = True
            except Exception: pass
            cur.executemany(
                f"INSERT INTO {tmp_in} (werks, var_art, sz, release_qty) "
                "VALUES (?, ?, ?, ?)",
                [(k["werks"], k["var_art"], k["sz"], k["release_qty"])
                 for k in norm_rows],
            )
        finally:
            cur.close()

        # 2. Capture before-image + apply update in one OUTPUT clause so audit
        # is consistent with what changed.
        #
        # SZ semantics: blank in the input means "every size for this
        # (WERKS, VAR_ART)" — symmetric with apply_adhoc_close where blank
        # ST_CD means "every store for this (RDC, ARTICLE)". With a real SZ
        # value the join is exact.
        #
        # When release_qty is given on a multi-size match, the qty is the
        # PER-ROW release — so a release_qty=5 on a 3-size match releases
        # up to 5 from each size (capped at that size's HOLD_REM). For a
        # full close, the SZ=blank case closes every size at once.
        #
        # Typed pools (Jul 2026): the tracker key is (WERKS, VAR_ART, SZ,
        # ALLOC_TYPE), so one actual size can carry a legacy ('') row plus
        # 'FRESH'/'GRT' rows. The per-size release_qty drains ACROSS those
        # rows as an ordered running total — legacy ('') first, then oldest
        # LISTED_DATE — instead of granting each row the full qty.
        updates = conn.execute(text(f"""
            ;WITH ordered AS (
                SELECT H.WERKS, H.VAR_ART, H.SZ, H.RDC, H.SRC_RDC, H.ALLOC_TYPE,
                       H.HOLD_REM, H.IS_CLOSED, H.CLOSED_DATE,
                       H.LAST_UPDATED, H.LAST_REMARKS, H.LAST_UPDATED_BY,
                       u.release_qty,
                       SUM(ISNULL(H.HOLD_REM, 0)) OVER (
                           PARTITION BY H.WERKS,
                                        CAST(H.VAR_ART AS NVARCHAR(30)),
                                        ISNULL(H.SZ,'')
                           ORDER BY CASE WHEN ISNULL(H.ALLOC_TYPE,'') = ''
                                         THEN 0 ELSE 1 END,
                                    H.LISTED_DATE,
                                    ISNULL(H.ALLOC_TYPE,'')
                           ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                       ) AS prior_rem
                FROM [{HOLD_TRACKING_TABLE}] H
                JOIN {tmp_in} u
                  ON  H.WERKS  = u.werks
                 AND CAST(H.VAR_ART AS NVARCHAR(30)) = u.var_art
                 AND (u.sz = '' OR ISNULL(H.SZ,'') = u.sz)
                WHERE ISNULL(H.IS_CLOSED, 0) = 0
                  AND ISNULL(H.HOLD_REM, 0)  > 0
            ), calc AS (
                SELECT *,
                       CASE
                           WHEN release_qty IS NULL THEN ISNULL(HOLD_REM, 0)
                           WHEN release_qty - ISNULL(prior_rem, 0) <= 0 THEN 0
                           WHEN release_qty - ISNULL(prior_rem, 0)
                                >= ISNULL(HOLD_REM, 0) THEN ISNULL(HOLD_REM, 0)
                           ELSE release_qty - ISNULL(prior_rem, 0)
                       END AS apply_qty
                FROM ordered
            )
            UPDATE calc
               SET HOLD_REM = ISNULL(HOLD_REM, 0) - apply_qty,
                   IS_CLOSED = CASE
                       WHEN ISNULL(HOLD_REM, 0) - apply_qty <= 0 THEN 1
                       ELSE IS_CLOSED
                   END,
                   CLOSED_DATE = CASE
                       WHEN ISNULL(HOLD_REM, 0) - apply_qty <= 0 THEN GETDATE()
                       ELSE CLOSED_DATE
                   END,
                   LAST_UPDATED    = GETDATE(),
                   LAST_REMARKS    = :rmk,
                   LAST_UPDATED_BY = :usr
            OUTPUT INSERTED.WERKS, INSERTED.VAR_ART, INSERTED.SZ,
                   {hold_src_rdc_sql('INSERTED')} AS RDC,
                   DELETED.HOLD_REM   AS OLD_HOLD_REM,
                   INSERTED.HOLD_REM  AS NEW_HOLD_REM,
                   DELETED.IS_CLOSED  AS OLD_IS_CLOSED,
                   INSERTED.IS_CLOSED AS NEW_IS_CLOSED,
                   DELETED.CLOSED_DATE AS OLD_CLOSED_DATE,
                   INSERTED.ALLOC_TYPE AS ALLOC_TYPE
            WHERE apply_qty > 0
        """), {"rmk": (f"CLEAR: {safe_reason}" if safe_reason else "CLEAR"),
                "usr": safe_user or None}).fetchall()

        for r in updates:
            result["hold_updates"].append({
                "werks":           r[0],
                "var_art":         int(r[1]) if r[1] is not None else None,
                "sz":              r[2],
                "rdc":             r[3],
                "old_hold_rem":    float(r[4] or 0),
                "new_hold_rem":    float(r[5] or 0),
                "was_closed":      bool(r[6]),
                "is_closed_now":   bool(r[7]),
                "old_closed_date": r[8].isoformat() if r[8] else None,
                "alloc_type":      (r[9] or ""),
            })
        result["touched_hold"] = len(updates)

        # 3. MSA sync — only meaningful if MSA_TOTAL exists and we know the
        # RDC for the touched keys. Aggregates remaining HOLD per (RDC, VAR_ART)
        # straight from the tracker (open rows), updates MSA_TOTAL.HOLD_QTY +
        # FNL_Q, then rolls FNL_Q + HOLD_QTY down to VAR_ART / GEN_ART.
        msa_exists = conn.execute(text(
            "SELECT CASE WHEN OBJECT_ID('dbo.ARS_MSA_TOTAL','U') IS NULL "
            "            THEN 0 ELSE 1 END"
        )).scalar() or 0
        if msa_exists and result["touched_hold"] > 0:
            # Probe article column name on MSA_TOTAL — same logic as
            # apply_pend_alc_delta.
            def _col(*candidates):
                for c in candidates:
                    found = conn.execute(text(
                        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                        "WHERE TABLE_NAME='ARS_MSA_TOTAL' AND COLUMN_NAME=:c"
                    ), {"c": c}).scalar() or 0
                    if found: return c
                return candidates[0]
            total_art = _col("ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
            var_art_c = conn.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME='ARS_MSA_VAR_ART' "
                "  AND COLUMN_NAME IN ('VAR_ART','ARTICLE_NUMBER','ARTICLE')"
            )).scalar() or "VAR_ART"

            # Affected (RDC, ARTICLE) keys, deduped.
            conn.execute(text(
                f"CREATE TABLE {tmp_keys} ("
                f"rdc NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
                f"art NVARCHAR(30) COLLATE DATABASE_DEFAULT)"
            ))
            # The OUTPUT clause already populated `rows_updates` with RDC.
            # Skip rows where RDC is NULL — can't match to MSA without it.
            distinct = {
                (r["rdc"], r["var_art"])
                for r in result["hold_updates"]
                if r["rdc"] and r["var_art"] is not None
            }
            if distinct:
                cur = raw.cursor()
                try:
                    try: cur.fast_executemany = True
                    except Exception: pass
                    cur.executemany(
                        f"INSERT INTO {tmp_keys} (rdc, art) VALUES (?, ?)",
                        [(str(rdc), str(art)) for rdc, art in distinct],
                    )
                finally:
                    cur.close()

                # MSA_TOTAL: refresh HOLD_QTY from tracker + recompute FNL_Q.
                r1 = conn.execute(text(f"""
                    UPDATE T
                       SET T.HOLD_QTY = ISNULL(H.HOLD_TOTAL, 0),
                           T.FNL_Q   = CASE
                               WHEN T.STK_QTY
                                    - ISNULL(T.PEND_QTY, 0)
                                    - ISNULL(H.HOLD_TOTAL, 0) < 0
                               THEN 0
                               ELSE T.STK_QTY
                                    - ISNULL(T.PEND_QTY, 0)
                                    - ISNULL(H.HOLD_TOTAL, 0)
                           END
                    FROM ARS_MSA_TOTAL T
                    JOIN {tmp_keys} x
                      ON T.RDC = x.rdc AND T.[{total_art}] = x.art
                    LEFT JOIN (
                        SELECT {hold_src_rdc_sql()} AS RDC,
                               CAST(VAR_ART AS NVARCHAR(30)) AS ART_KEY,
                               SUM(HOLD_REM) AS HOLD_TOTAL
                        FROM [{HOLD_TRACKING_TABLE}]
                        WHERE ISNULL(IS_CLOSED, 0) = 0
                        GROUP BY {hold_src_rdc_sql()}, CAST(VAR_ART AS NVARCHAR(30))
                    ) H ON T.RDC = H.RDC AND T.[{total_art}] = H.ART_KEY
                """))
                result["msa_total"] = int(r1.rowcount or 0)
                conn.commit()

                # VAR_ART rollup — FNL_Q + HOLD_QTY (if VAR_ART has HOLD_QTY).
                has_hold_var = conn.execute(text(
                    "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_NAME='ARS_MSA_VAR_ART' AND COLUMN_NAME='HOLD_QTY'"
                )).scalar() or 0
                hold_set_var = ", V.HOLD_QTY = agg.HOLD_SUM" if has_hold_var else ""
                hold_sum_var = ", SUM(HOLD_QTY) AS HOLD_SUM" if has_hold_var else ""
                try:
                    r2 = conn.execute(text(f"""
                        UPDATE V
                           SET V.FNL_Q    = agg.FNL_Q_SUM,
                               V.PEND_QTY = agg.PEND_SUM
                               {hold_set_var}
                        FROM ARS_MSA_VAR_ART V
                        JOIN (
                            SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                   [{total_art}] AS ART_KEY,
                                   SUM(FNL_Q)    AS FNL_Q_SUM,
                                   SUM(PEND_QTY) AS PEND_SUM
                                   {hold_sum_var}
                            FROM ARS_MSA_TOTAL
                            WHERE [{total_art}] IN (SELECT art FROM {tmp_keys})
                            GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                     [{total_art}]
                        ) agg ON V.RDC = agg.RDC
                             AND ISNULL(V.MAJ_CAT,'')        = ISNULL(agg.MAJ_CAT,'')
                             AND ISNULL(V.GEN_ART_NUMBER,'') = ISNULL(agg.GEN_ART_NUMBER,'')
                             AND ISNULL(V.CLR,'')             = ISNULL(agg.CLR,'')
                             AND V.[{var_art_c}]              = agg.ART_KEY
                    """))
                    result["msa_var_art"] = int(r2.rowcount or 0)
                    conn.commit()
                except Exception as e2:
                    logger.warning(f"[hold-clear] VAR_ART rollup skipped: {e2}")
                    try: conn.rollback()
                    except Exception: pass

                # GEN_ART rollup — same pattern at gen-art grain.
                has_hold_gen = conn.execute(text(
                    "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_NAME='ARS_MSA_GEN_ART' AND COLUMN_NAME='HOLD_QTY'"
                )).scalar() or 0
                hold_set_gen = ", G.HOLD_QTY = agg.HOLD_SUM" if has_hold_gen else ""
                hold_sum_gen = ", SUM(HOLD_QTY) AS HOLD_SUM" if has_hold_gen else ""
                try:
                    r3 = conn.execute(text(f"""
                        UPDATE G
                           SET G.FNL_Q    = agg.FNL_Q_SUM,
                               G.PEND_QTY = agg.PEND_SUM
                               {hold_set_gen}
                        FROM ARS_MSA_GEN_ART G
                        JOIN (
                            SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                   SUM(FNL_Q)    AS FNL_Q_SUM,
                                   SUM(PEND_QTY) AS PEND_SUM
                                   {hold_sum_gen}
                            FROM ARS_MSA_TOTAL
                            WHERE [{total_art}] IN (SELECT art FROM {tmp_keys})
                            GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR
                        ) agg ON G.RDC = agg.RDC
                             AND ISNULL(G.MAJ_CAT,'')        = ISNULL(agg.MAJ_CAT,'')
                             AND ISNULL(G.GEN_ART_NUMBER,'') = ISNULL(agg.GEN_ART_NUMBER,'')
                             AND ISNULL(G.CLR,'')             = ISNULL(agg.CLR,'')
                    """))
                    result["msa_gen_art"] = int(r3.rowcount or 0)
                    conn.commit()
                except Exception as e3:
                    logger.warning(f"[hold-clear] GEN_ART rollup skipped: {e3}")
                    try: conn.rollback()
                    except Exception: pass

    finally:
        for t in (tmp_in, tmp_keys):
            try:
                conn.execute(text(
                    f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"
                ))
            except Exception:
                pass

    if created_by:
        logger.info(
            f"[hold-clear] by {created_by}: input={len(norm_rows)} "
            f"touched={result['touched_hold']} "
            f"msa_total={result['msa_total']} "
            f"reason={safe_reason!r}"
        )
    return result


# ---------------------------------------------------------------------------
# Adhoc hold-revise — increase HOLD_REM (and HOLD_QTY_INITIAL by the same
# delta) on existing tracker rows. Mirrors the MERGE / MATCHED branch of
# _apply_hold_tracking_from_history's Step B: a re-open if the row was
# previously closed.
#
# Doesn't INSERT new tracker rows — adding a brand-new hold needs RDC /
# MAJ_CAT / GEN_ART / CLR that the file can't easily carry. Use the normal
# MSA → listing → approve flow for new holds.
# ---------------------------------------------------------------------------
def apply_hold_revise(
    conn,
    rows: List[Dict],
    reason: str = "",
    created_by: Optional[str] = None,
) -> Dict:
    """Increase HOLD_REM and HOLD_QTY_INITIAL by `add_qty` on matching
    tracker rows. Rows that are currently closed are re-opened with the
    incoming qty as their new INITIAL / REM (same convention Step B uses
    when a TBL alloc lands on a previously-closed key).

    rows: `[{ werks, var_art, sz, add_qty }]`. Blank `sz` = every size for
    that `(WERKS, VAR_ART)` — symmetric with apply_hold_clear.

    After tracker mutation, the same MSA HOLD_QTY/FNL_Q resync runs so the
    extra hold immediately reduces FNL_Q in the next allocation.
    """
    result: Dict = {
        "touched_hold": 0, "hold_updates": [],
        "msa_total": 0, "msa_var_art": 0, "msa_gen_art": 0,
        "error": None,
    }

    norm_rows: List[Dict] = []
    for r in rows or []:
        werks = str(r.get("werks") or "").strip()
        var_art = str(r.get("var_art") or "").strip().split(".")[0]
        sz = str(r.get("sz") or "").strip()
        if not werks or not var_art:
            continue
        try:
            add_qty = float(r.get("add_qty"))
        except (TypeError, ValueError):
            continue
        if add_qty <= 0:
            continue
        norm_rows.append({"werks": werks, "var_art": var_art, "sz": sz,
                          "add_qty": add_qty})
    if not norm_rows:
        return result

    safe_reason = (reason or "").strip()[:500]
    safe_user   = (created_by or "")[:100]
    tmp_in   = f"#hold_rev_in_{uuid.uuid4().hex[:8]}"
    tmp_keys = f"#hold_rev_keys_{uuid.uuid4().hex[:8]}"
    try:
        _ensure_hold_audit_columns(conn)
        conn.execute(text(
            f"CREATE TABLE {tmp_in} ("
            "  werks   NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  var_art NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  sz      NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,"
            "  add_qty FLOAT NOT NULL"
            ")"
        ))
        raw = conn.connection
        cur = raw.cursor()
        try:
            try: cur.fast_executemany = True
            except Exception: pass
            cur.executemany(
                f"INSERT INTO {tmp_in} (werks, var_art, sz, add_qty) "
                "VALUES (?, ?, ?, ?)",
                [(k["werks"], k["var_art"], k["sz"], k["add_qty"])
                 for k in norm_rows],
            )
        finally:
            cur.close()

        # Update HOLD_REM/HOLD_QTY_INITIAL with re-open semantics: if the
        # row was closed, treat add_qty as the new initial; otherwise
        # accumulate on top of the existing values.
        #
        # Typed pools (Jul 2026): the tracker key is (WERKS, VAR_ART, SZ,
        # ALLOC_TYPE), so a size can carry a legacy ('') row plus typed
        # rows. A revise (no explicit type) applies to exactly ONE row per
        # actual size: the legacy row if one exists, else the typed row
        # with the largest HOLD_REM (deterministic; ALLOC_TYPE breaks
        # remaining ties).
        updates = conn.execute(text(f"""
            ;WITH pick AS (
                SELECT H.WERKS, H.VAR_ART, H.SZ, H.RDC, H.SRC_RDC, H.ALLOC_TYPE,
                       H.HOLD_REM, H.HOLD_QTY_INITIAL, H.IS_CLOSED,
                       H.CLOSED_DATE, H.LAST_UPDATED, H.LAST_REMARKS,
                       H.LAST_UPDATED_BY,
                       u.add_qty,
                       ROW_NUMBER() OVER (
                           PARTITION BY H.WERKS,
                                        CAST(H.VAR_ART AS NVARCHAR(30)),
                                        ISNULL(H.SZ,'')
                           ORDER BY CASE WHEN ISNULL(H.ALLOC_TYPE,'') = ''
                                         THEN 0 ELSE 1 END,
                                    ISNULL(H.HOLD_REM, 0) DESC,
                                    ISNULL(H.ALLOC_TYPE,'')
                       ) AS rn
                FROM [{HOLD_TRACKING_TABLE}] H
                JOIN {tmp_in} u
                  ON  H.WERKS  = u.werks
                 AND CAST(H.VAR_ART AS NVARCHAR(30)) = u.var_art
                 AND (u.sz = '' OR ISNULL(H.SZ,'') = u.sz)
            )
            UPDATE pick
               SET HOLD_QTY_INITIAL = CASE
                       WHEN ISNULL(IS_CLOSED, 0) = 1 THEN add_qty
                       ELSE ISNULL(HOLD_QTY_INITIAL, 0) + add_qty
                   END,
                   HOLD_REM = CASE
                       WHEN ISNULL(IS_CLOSED, 0) = 1 THEN add_qty
                       ELSE ISNULL(HOLD_REM, 0) + add_qty
                   END,
                   IS_CLOSED      = 0,
                   CLOSED_DATE    = NULL,
                   LAST_UPDATED   = GETDATE(),
                   LAST_REMARKS   = :rmk,
                   LAST_UPDATED_BY = :usr
            OUTPUT INSERTED.WERKS, INSERTED.VAR_ART, INSERTED.SZ,
                   {hold_src_rdc_sql('INSERTED')} AS RDC,
                   DELETED.HOLD_REM         AS OLD_HOLD_REM,
                   INSERTED.HOLD_REM        AS NEW_HOLD_REM,
                   DELETED.HOLD_QTY_INITIAL AS OLD_INITIAL,
                   INSERTED.HOLD_QTY_INITIAL AS NEW_INITIAL,
                   DELETED.IS_CLOSED        AS WAS_CLOSED,
                   INSERTED.ALLOC_TYPE      AS ALLOC_TYPE
            WHERE rn = 1
        """), {"rmk": (f"REVISE: {safe_reason}" if safe_reason else "REVISE"),
                "usr": safe_user or None}).fetchall()

        for r in updates:
            result["hold_updates"].append({
                "werks":        r[0],
                "var_art":      int(r[1]) if r[1] is not None else None,
                "sz":           r[2],
                "rdc":          r[3],
                "old_hold_rem": float(r[4] or 0),
                "new_hold_rem": float(r[5] or 0),
                "old_initial":  float(r[6] or 0),
                "new_initial":  float(r[7] or 0),
                "was_closed":   bool(r[8]),
                "alloc_type":   (r[9] or ""),
            })
        result["touched_hold"] = len(updates)

        # MSA sync — same as clear-hold path. Increasing HOLD_QTY reduces
        # FNL_Q for the affected (RDC, ARTICLE) so the freshly-added hold
        # is honoured in the next allocation immediately.
        msa_exists = conn.execute(text(
            "SELECT CASE WHEN OBJECT_ID('dbo.ARS_MSA_TOTAL','U') IS NULL "
            "            THEN 0 ELSE 1 END"
        )).scalar() or 0
        if msa_exists and result["touched_hold"] > 0:
            def _col(*candidates):
                for c in candidates:
                    found = conn.execute(text(
                        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                        "WHERE TABLE_NAME='ARS_MSA_TOTAL' AND COLUMN_NAME=:c"
                    ), {"c": c}).scalar() or 0
                    if found: return c
                return candidates[0]
            total_art = _col("ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
            var_art_c = conn.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME='ARS_MSA_VAR_ART' "
                "  AND COLUMN_NAME IN ('VAR_ART','ARTICLE_NUMBER','ARTICLE')"
            )).scalar() or "VAR_ART"

            conn.execute(text(
                f"CREATE TABLE {tmp_keys} ("
                f"rdc NVARCHAR(20) COLLATE DATABASE_DEFAULT, "
                f"art NVARCHAR(30) COLLATE DATABASE_DEFAULT)"
            ))
            distinct = {
                (r["rdc"], r["var_art"])
                for r in result["hold_updates"]
                if r["rdc"] and r["var_art"] is not None
            }
            if distinct:
                cur = raw.cursor()
                try:
                    try: cur.fast_executemany = True
                    except Exception: pass
                    cur.executemany(
                        f"INSERT INTO {tmp_keys} (rdc, art) VALUES (?, ?)",
                        [(str(rdc), str(art)) for rdc, art in distinct],
                    )
                finally:
                    cur.close()

                r1 = conn.execute(text(f"""
                    UPDATE T
                       SET T.HOLD_QTY = ISNULL(H.HOLD_TOTAL, 0),
                           T.FNL_Q   = CASE
                               WHEN T.STK_QTY
                                    - ISNULL(T.PEND_QTY, 0)
                                    - ISNULL(H.HOLD_TOTAL, 0) < 0
                               THEN 0
                               ELSE T.STK_QTY
                                    - ISNULL(T.PEND_QTY, 0)
                                    - ISNULL(H.HOLD_TOTAL, 0)
                           END
                    FROM ARS_MSA_TOTAL T
                    JOIN {tmp_keys} x
                      ON T.RDC = x.rdc AND T.[{total_art}] = x.art
                    LEFT JOIN (
                        SELECT {hold_src_rdc_sql()} AS RDC,
                               CAST(VAR_ART AS NVARCHAR(30)) AS ART_KEY,
                               SUM(HOLD_REM) AS HOLD_TOTAL
                        FROM [{HOLD_TRACKING_TABLE}]
                        WHERE ISNULL(IS_CLOSED, 0) = 0
                        GROUP BY {hold_src_rdc_sql()}, CAST(VAR_ART AS NVARCHAR(30))
                    ) H ON T.RDC = H.RDC AND T.[{total_art}] = H.ART_KEY
                """))
                result["msa_total"] = int(r1.rowcount or 0)
                conn.commit()

                has_hold_var = conn.execute(text(
                    "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_NAME='ARS_MSA_VAR_ART' AND COLUMN_NAME='HOLD_QTY'"
                )).scalar() or 0
                hold_set_var = ", V.HOLD_QTY = agg.HOLD_SUM" if has_hold_var else ""
                hold_sum_var = ", SUM(HOLD_QTY) AS HOLD_SUM" if has_hold_var else ""
                try:
                    r2 = conn.execute(text(f"""
                        UPDATE V
                           SET V.FNL_Q    = agg.FNL_Q_SUM,
                               V.PEND_QTY = agg.PEND_SUM
                               {hold_set_var}
                        FROM ARS_MSA_VAR_ART V
                        JOIN (
                            SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                   [{total_art}] AS ART_KEY,
                                   SUM(FNL_Q)    AS FNL_Q_SUM,
                                   SUM(PEND_QTY) AS PEND_SUM
                                   {hold_sum_var}
                            FROM ARS_MSA_TOTAL
                            WHERE [{total_art}] IN (SELECT art FROM {tmp_keys})
                            GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                     [{total_art}]
                        ) agg ON V.RDC = agg.RDC
                             AND ISNULL(V.MAJ_CAT,'')        = ISNULL(agg.MAJ_CAT,'')
                             AND ISNULL(V.GEN_ART_NUMBER,'') = ISNULL(agg.GEN_ART_NUMBER,'')
                             AND ISNULL(V.CLR,'')             = ISNULL(agg.CLR,'')
                             AND V.[{var_art_c}]              = agg.ART_KEY
                    """))
                    result["msa_var_art"] = int(r2.rowcount or 0)
                    conn.commit()
                except Exception as e2:
                    logger.warning(f"[hold-revise] VAR_ART rollup skipped: {e2}")
                    try: conn.rollback()
                    except Exception: pass

                has_hold_gen = conn.execute(text(
                    "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_NAME='ARS_MSA_GEN_ART' AND COLUMN_NAME='HOLD_QTY'"
                )).scalar() or 0
                hold_set_gen = ", G.HOLD_QTY = agg.HOLD_SUM" if has_hold_gen else ""
                hold_sum_gen = ", SUM(HOLD_QTY) AS HOLD_SUM" if has_hold_gen else ""
                try:
                    r3 = conn.execute(text(f"""
                        UPDATE G
                           SET G.FNL_Q    = agg.FNL_Q_SUM,
                               G.PEND_QTY = agg.PEND_SUM
                               {hold_set_gen}
                        FROM ARS_MSA_GEN_ART G
                        JOIN (
                            SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                   SUM(FNL_Q)    AS FNL_Q_SUM,
                                   SUM(PEND_QTY) AS PEND_SUM
                                   {hold_sum_gen}
                            FROM ARS_MSA_TOTAL
                            WHERE [{total_art}] IN (SELECT art FROM {tmp_keys})
                            GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR
                        ) agg ON G.RDC = agg.RDC
                             AND ISNULL(G.MAJ_CAT,'')        = ISNULL(agg.MAJ_CAT,'')
                             AND ISNULL(G.GEN_ART_NUMBER,'') = ISNULL(agg.GEN_ART_NUMBER,'')
                             AND ISNULL(G.CLR,'')             = ISNULL(agg.CLR,'')
                    """))
                    result["msa_gen_art"] = int(r3.rowcount or 0)
                    conn.commit()
                except Exception as e3:
                    logger.warning(f"[hold-revise] GEN_ART rollup skipped: {e3}")
                    try: conn.rollback()
                    except Exception: pass

    finally:
        for t in (tmp_in, tmp_keys):
            try:
                conn.execute(text(
                    f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"
                ))
            except Exception:
                pass

    if created_by:
        logger.info(
            f"[hold-revise] by {created_by}: input={len(norm_rows)} "
            f"touched={result['touched_hold']} "
            f"msa_total={result['msa_total']} "
            f"reason={safe_reason!r}"
        )
    return result


# ---------------------------------------------------------------------------
# PEND_ALC ↔ MSA/Grid synchronisation — symmetric incremental delta + bootstrap
# ---------------------------------------------------------------------------
#
# Why this exists
# ===============
# Every INSERT into ARS_PEND_ALC must immediately reduce FNL_Q (and increase
# PEND_QTY) on ARS_MSA_TOTAL/VAR_ART/GEN_ART, and increase PEND_ALC on each
# ARS_GRID_* table. Conversely, every revert/delete must undo the same delta.
# `apply_pend_alc_delta` does both — the same call with sign=+1 or sign=-1
# produces symmetric, reversible state changes.
#
# Bootstrap functions seed the same columns from a full ARS_PEND_ALC scan; a
# correctly-built bootstrap + every incremental delta = the same column values
# you'd get by running bootstrap from scratch.
#
# Invariants (enforced by these functions):
#   MSA.FNL_Q     = max(STK_QTY − PEND_QTY − HOLD_QTY, 0)
#   MSA.PEND_QTY  = SUM(ARS_PEND_ALC.PEND_QTY where IS_CLOSED=0)  per (RDC, ARTICLE)
#   GRID.PEND_ALC = SUM(ARS_PEND_ALC.PEND_QTY where IS_CLOSED=0)  per (WERKS, MAJ_CAT, ...)
#   GRID.STK_TTL  = unchanged by pend_alc (physical stock)
# ---------------------------------------------------------------------------


def _probe_col(conn, table: str, *candidates: str) -> str:
    """Return the first candidate column that exists on `table`. Falls back
    to the first candidate so callers always get a usable name. Used because
    article-column names vary across deployments (VAR_ART vs ARTICLE_NUMBER
    vs ARTICLE — see CLAUDE.md note about prior renames)."""
    for c in candidates:
        found = conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = :t AND COLUMN_NAME = :c"
        ), {"t": table, "c": c}).scalar() or 0
        if found:
            return c
    return candidates[0]


# Attribute-rollup grids that aggregate PEND_ALC at (WERKS, MAJ_CAT) level.
# Each such table has columns (WERKS, MAJ_CAT, <attribute>, ..., PEND_ALC, ...).
# The set of grid tables changes whenever the grid builder runs (new attribute
# grids can be added or old ones dropped) so the list is discovered at runtime
# from INFORMATION_SCHEMA rather than hardcoded.
#
# Variant- and gen_art-grain grids (ARS_GRID_MJ_VAR_ART, ARS_GRID_MJ_GEN_ART)
# are excluded here — they have additional join keys (article / gen_art / clr)
# and are handled by their own dedicated UPDATE blocks.
# Grids excluded from the auto-discovered rollup loop. The article-grain
# grids ARS_GRID_MJ_VAR_ART and ARS_GRID_MJ_GEN_ART now flow through the
# same rollup builder (their article column is handled via delta_native),
# making the path fully dynamic — any future grid the user creates with
# columns from vw_master_product is auto-handled without code changes.
_EXCLUDED_FROM_ROLLUP = {
    "ARS_GRID_MJ_VND_CD",   # zombie grid (legacy, superseded by M_VND_CD)
}


def _discover_grid_rollup_tables(conn) -> List[str]:
    """Return every dbo.ARS_GRID_MJ* table that has the columns we update
    (WERKS, MAJ_CAT, PEND_ALC) and isn't a variant/gen_art grain table.

    Auto-adapts to whatever the grid builder created on this deployment —
    if a new attribute grid is added (e.g. ARS_GRID_MJ_NEW_DIM) the delta
    picks it up automatically. If an old grid is dropped, it's silently
    excluded instead of raising 'table not found'.

    Grids whose registry row in ARS_GRID_BUILDER has status='Inactive' are
    excluded — neither manual upload (+1 delta), revert (-1 delta), nor the
    post-op bootstrap re-sync touches their PEND_ALC. Grids absent from the
    registry are treated as active (back-compat with hand-created tables).
    """
    rows = conn.execute(text("""
        SELECT t.TABLE_NAME
        FROM INFORMATION_SCHEMA.TABLES t
        LEFT JOIN ARS_GRID_BUILDER g
               ON g.output_table = t.TABLE_NAME
        WHERE t.TABLE_TYPE = 'BASE TABLE'
          AND t.TABLE_NAME LIKE 'ARS_GRID_MJ%'
          AND EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS c
                      WHERE c.TABLE_NAME = t.TABLE_NAME AND c.COLUMN_NAME = 'WERKS')
          AND EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS c
                      WHERE c.TABLE_NAME = t.TABLE_NAME AND c.COLUMN_NAME = 'MAJ_CAT')
          AND EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS c
                      WHERE c.TABLE_NAME = t.TABLE_NAME AND c.COLUMN_NAME = 'PEND_ALC')
          AND (g.status IS NULL OR UPPER(g.status) <> 'INACTIVE')
        ORDER BY t.TABLE_NAME
    """)).fetchall()
    return [r[0] for r in rows if r[0] not in _EXCLUDED_FROM_ROLLUP]


# Hierarchy columns held in ARS_PEND_ALC directly — for these, the rollup
# can read straight from the delta / pend_alc table without a MSA join.
_PEND_ALC_NATIVE = {"MAJ_CAT", "GEN_ART_NUMBER", "CLR"}

# Columns we always exclude from "hierarchy" detection.
# Note: ARTICLE_NUMBER / VAR_ART / ARTICLE are included as valid hier cols
# (they're the article axis used by VAR_ART-style grids) — resolved via the
# delta payload's `t.art` field, not via master lookup.
_NON_HIER_COLS = {
    "WERKS", "RDC", "ST_CD",
    "PEND_ALC",
    "ID", "CREATED_AT", "UPDATED_AT", "LAST_UPDATED",
}

# Article-column aliases handled directly from the delta payload (t.art).
# Any column matching one of these names in a grid's hierarchy is read
# from the delta row instead of via a vw_master_product lookup.
_ARTICLE_NATIVE_COLS = {"ARTICLE_NUMBER", "VAR_ART", "ARTICLE"}


def _discover_grid_hierarchy(conn, grid_table: str) -> List[str]:
    """Discover the hierarchy columns of a rollup grid.

    Hierarchy columns = columns that exist on the grid table AND can be
    resolved per article via vw_master_product, minus the store/article
    axes and metric columns.

    Resolution sources:
      • Direct match in vw_master_product (e.g., MAJ_CAT, FAB, MICRO_MVGR,
        WEAVE_2, M_YARN_02, or any new master attribute added later)
      • Derived MERGE_<col> whose parent (e.g., RNG_SEG for MERGE_RNG_SEG)
        exists in vw_master_product — the CASE expression from
        derived_masters is applied at delta time.

    We use vw_master_product (NOT ARS_MSA_TOTAL) as the discovery source
    because:
      1. MSA only carries the allocation-eligible universe — pend-only
         articles aren't in MSA, so MSA-side lookup would miss them.
      2. The rollup delta SQL now JOINs vw_master_product as its master
         source, so the discovered hier_cols must match what MP can
         resolve. This keeps the path fully dynamic: any new attribute
         column added to MP flows automatically.

    Examples:
      ARS_GRID_MJ                 → ['MAJ_CAT']
      ARS_GRID_MJ_FAB             → ['FAB', 'MAJ_CAT']
      ARS_GRID_MJ_WEAVE_2         → ['MAJ_CAT', 'WEAVE_2']
      ARS_GRID_MJ_M_YARN_02       → ['M_YARN_02', 'MAJ_CAT']
      ARS_GRID_MJ_MERGE_RNG_SEG   → ['MAJ_CAT', 'MERGE_RNG_SEG']
    """
    grid_cols = {r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"
    ), {"t": grid_table}).fetchall()}

    mp_cols = {r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = 'vw_master_product'"
    )).fetchall()}

    # Native master match (direct column in vw_master_product)
    candidates = (grid_cols & mp_cols) - _NON_HIER_COLS

    # MAJ_CAT is always a valid hier col even if absent from MP (it's part
    # of every grid's grain and is carried natively by ARS_PEND_ALC).
    if "MAJ_CAT" in grid_cols:
        candidates.add("MAJ_CAT")

    # Derived MERGE_<col>: include if the parent column lives in MP so we
    # can compute the merged value via CASE at delta time.
    try:
        from app.services import derived_masters as _dm
        for col in grid_cols - _NON_HIER_COLS:
            if col in candidates:
                continue
            if _dm.is_merge_col(col):
                parent = _dm.parent_col(col) or ""
                if parent and parent in mp_cols:
                    candidates.add(col)
    except Exception as e:
        logger.warning(f"derived_masters detection failed for {grid_table}: {e}")

    return sorted(candidates)


def _build_rollup_delta_sql(
    grid_table: str,
    hier_cols: List[str],
    delta_table: str,
    msa_article_col: str,
    conn=None,
    mp_source: str = "dbo.vw_master_product",
    hash_join: bool = False,
    pre_agg: Optional[str] = None,
) -> str:
    """Build an UPDATE statement that rolls up qty from a delta temp table
    into a rollup grid, joined on the grid's full hierarchy.

    Hierarchy columns present in ARS_PEND_ALC (MAJ_CAT, GEN_ART_NUMBER, CLR)
    are read directly from the delta. Master-lookup attrs (FAB, RNG_SEG,
    MACRO_MVGR, MICRO_MVGR, VND_CD, M_VND_CD, ...) come from
    vw_master_product joined on ARTICLE_NUMBER. Derived MERGE_<col> attrs
    are computed via the CASE expression from derived_masters, applied to
    the MP-joined parent column (e.g., MERGE_RNG_SEG = CASE MP.RNG_SEG ... END).

    NOTE: master attributes are sourced from `vw_master_product` (not
    ARS_MSA_TOTAL) because MSA only carries the allocation-eligible
    universe — pend-only articles aren't in MSA, so a MSA-side lookup
    would return NULL for those and the rollup UPDATE would silently miss
    ~130K units of pend that landed via INSERT. Master has every article.
    """
    delta_native = {
        "MAJ_CAT":         "t.maj_cat",
        "GEN_ART_NUMBER":  "t.gen_art",
        "CLR":             "t.clr",
        # Article axis (BIGINT) — VAR_ART-style grids include this in hier
        "ARTICLE_NUMBER":  "t.art",
        "VAR_ART":         "t.art",
        "ARTICLE":         "t.art",
    }

    # Resolve any derived MERGE_<col> in hier_cols to its parent + CASE expr
    merge_resolved: Dict[str, Tuple[str, str]] = {}  # col -> (parent_col, case_expr_on_MP)
    if conn is not None:
        try:
            from app.services import derived_masters as _dm
            for col in hier_cols:
                if _dm.is_merge_col(col):
                    parent = _dm.parent_col(col)
                    if not parent:
                        continue
                    expr = _dm.build_case_expr(conn, col, table_alias="MP")
                    if expr:
                        merge_resolved[col] = (parent, expr)
        except Exception as e:
            logger.warning(f"derived_masters resolution failed for {grid_table}: {e}")

    select_parts = ["t.st_cd AS werks"]
    group_parts  = ["t.st_cd"]
    join_clauses = ["X.WERKS = d.werks"]
    mp_lookup_cols: List[str] = []

    for col in hier_cols:
        bracketed = f"[{col}]"
        if col in delta_native:
            expr = delta_native[col]
            select_parts.append(f"{expr} AS {bracketed}")
            group_parts.append(expr)
        elif col in merge_resolved:
            # Derived MERGE_<col>: ensure the PARENT col is on the MP join,
            # then apply the CASE expression (already MP-rooted from derived_masters).
            parent, case_expr = merge_resolved[col]
            if parent not in mp_lookup_cols:
                mp_lookup_cols.append(parent)
            select_parts.append(f"{case_expr} AS {bracketed}")
            group_parts.append(case_expr)
        else:
            mp_lookup_cols.append(col)
            select_parts.append(f"MP.{bracketed} AS {bracketed}")
            group_parts.append(f"MP.{bracketed}")
        join_clauses.append(
            f"ISNULL(X.{bracketed}, '') = ISNULL(d.{bracketed}, '')"
        )

    select_parts.append("SUM(t.qty) AS qty")

    msa_join_sql = ""
    if mp_lookup_cols:
        # Source attributes from vw_master_product — same source as INSERT —
        # so pend-only articles (not in MSA) still get their attrs resolved.
        msa_join_sql = f"LEFT JOIN {mp_source} MP ON MP.ARTICLE_NUMBER = t.art"

    # STK_TTL = physical_stock + PEND_ALC (user-chosen contract). PEND_ALC has
    # KPI='STK' in ARS_STORE_SLOC_SETTINGS, so pending units count toward total
    # committed stock for allocation planning. The delta must keep both columns
    # in step: PEND_ALC tracks just the pending portion, STK_TTL tracks the
    # combined total. Without `STK_TTL += d.qty`, STK_TTL drifts behind pend
    # activity between rebuilds.
    if pre_agg:
        # 2026-12-11: group the delta into a temp table FIRST, then join. With the
        # grouped sub-query inline, SQL Server joined every delta row to the whole
        # store slice before grouping (10,000 x 6,951 = 69M rows sorted on
        # ARS_GRID_MJ_CLR, 5+ min); pre-grouped, the same join takes < 1 s.
        # NOCOUNT around the SELECT INTO keeps rowcount = the UPDATE's rows.
        return f"""
        SET NOCOUNT ON;
        SELECT {', '.join(select_parts)}
        INTO {pre_agg}
        FROM {delta_table} t
        {msa_join_sql}
        GROUP BY {', '.join(group_parts)};
        SET NOCOUNT OFF;
        UPDATE X SET
            X.PEND_ALC = ISNULL(X.PEND_ALC, 0) + d.qty,
            X.STK_TTL  = ISNULL(X.STK_TTL,  0) + d.qty
        FROM [{grid_table}] X
        JOIN {pre_agg} d
          ON {' AND '.join(join_clauses)};
        """

    return f"""
        UPDATE X SET
            X.PEND_ALC = ISNULL(X.PEND_ALC, 0) + d.qty,
            X.STK_TTL  = ISNULL(X.STK_TTL,  0) + d.qty
        FROM [{grid_table}] X
        JOIN (
            SELECT {', '.join(select_parts)}
            FROM {delta_table} t
            {msa_join_sql}
            GROUP BY {', '.join(group_parts)}
        ) d
          ON {' AND '.join(join_clauses)}
        {'OPTION (HASH JOIN)' if hash_join else ''}
    """


def _build_rollup_insert_sql(
    grid_table: str,
    hier_cols: List[str],
    delta_table: str,
    conn=None,
    mp_source: str = "dbo.vw_master_product",
) -> str:
    """Build INSERT-WHERE-NOT-EXISTS for one rollup grid.

    For a pend-only article that doesn't yet have a row in this rollup
    grid, this inserts a placeholder (WERKS, hier_cols..., STK_TTL=0,
    PEND_ALC=0). The existing UPDATE built by `_build_rollup_delta_sql`
    then lands the qty on that fresh row.

    Hierarchy columns held on ARS_PEND_ALC directly (MAJ_CAT,
    GEN_ART_NUMBER, CLR) come from the delta payload; master-lookup attrs
    (FAB, RNG_SEG, MACRO_MVGR, MICRO_MVGR, M_VND_CD, VND_CD, ...) come
    from `vw_master_product` on ARTICLE_NUMBER. Derived MERGE_<col> attrs
    are computed via the CASE expression from derived_masters applied to
    the MP-side parent column (e.g., MERGE_RNG_SEG = CASE MP.RNG_SEG ... END).
    """
    delta_native = {
        "MAJ_CAT":        "d.maj_cat",
        "GEN_ART_NUMBER": "d.gen_art",
        "CLR":            "d.clr",
        # Article axis (BIGINT) — VAR_ART-style grids include this in hier
        "ARTICLE_NUMBER": "d.art",
        "VAR_ART":        "d.art",
        "ARTICLE":        "d.art",
    }

    # Resolve any derived MERGE_<col> in hier_cols → CASE on MP-side parent
    merge_resolved: Dict[str, str] = {}  # col -> case_expr_on_MP
    if conn is not None:
        try:
            from app.services import derived_masters as _dm
            for col in hier_cols:
                if _dm.is_merge_col(col):
                    expr = _dm.build_case_expr(conn, col, table_alias="MP")
                    if expr:
                        merge_resolved[col] = expr
        except Exception as e:
            logger.warning(f"derived_masters resolution failed for insert {grid_table}: {e}")

    insert_cols  = ["WERKS"] + [f"[{c}]" for c in hier_cols] + ["STK_TTL", "PEND_ALC"]
    select_parts = ["d.st_cd"]
    where_match  = ["g.WERKS = d.st_cd"]
    needs_mp     = False

    for col in hier_cols:
        if col in delta_native:
            expr = delta_native[col]
            select_parts.append(f"{expr}")
            where_match.append(
                f"ISNULL(g.[{col}], '') = ISNULL({expr}, '')"
            )
        elif col in merge_resolved:
            needs_mp = True
            case_expr = merge_resolved[col]
            select_parts.append(case_expr)
            where_match.append(
                f"ISNULL(g.[{col}], '') = ISNULL({case_expr}, '')"
            )
        else:
            needs_mp = True
            select_parts.append(f"MP.[{col}]")
            where_match.append(
                f"ISNULL(g.[{col}], '') = ISNULL(MP.[{col}], '')"
            )

    # INSERT seeds STK_TTL=0, PEND_ALC=0. The subsequent UPDATE built by
    # _build_rollup_delta_sql bumps BOTH columns by +qty, producing the
    # final state STK_TTL=qty, PEND_ALC=qty for newly-inserted rows
    # (matches the user-chosen contract: STK_TTL = physical + PEND_ALC).
    select_parts += ["0", "0"]  # STK_TTL, PEND_ALC

    mp_join = ""
    if needs_mp:
        mp_join = (
            f"LEFT JOIN {mp_source} MP "
            "ON MP.ARTICLE_NUMBER = d.art"
        )

    return f"""
        INSERT INTO [{grid_table}] ({", ".join(insert_cols)})
        SELECT DISTINCT {", ".join(select_parts)}
        FROM (
            SELECT DISTINCT st_cd, art, maj_cat, gen_art, clr
            FROM {delta_table}
        ) d
        {mp_join}
        WHERE NOT EXISTS (
            SELECT 1 FROM [{grid_table}] g
            WHERE {" AND ".join(where_match)}
        )
    """


def _build_rollup_bootstrap_sql(
    grid_table: str,
    hier_cols: List[str],
    msa_article_col: str,
    conn=None,
) -> str:
    """Build an UPDATE that reseeds a rollup grid's PEND_ALC column from a
    fresh scan of ARS_PEND_ALC. Idempotent — SETs PEND_ALC, doesn't add.

    Resolution sources (same as `_build_rollup_delta_sql`):
      • MAJ_CAT, GEN_ART_NUMBER, CLR → from ARS_PEND_ALC directly
      • Other master attrs (FAB, RNG_SEG, WEAVE_2, M_YARN_02, ...) → from
        vw_master_product joined on ARTICLE_NUMBER
      • Derived MERGE_<col> → CASE expression on MP-side parent column

    Uses vw_master_product (NOT ARS_MSA_TOTAL) because MSA only carries the
    allocation-eligible universe — pend-only articles aren't in MSA, so
    MSA-side lookup would silently miss them. Master has every article.
    """
    pend_native = {
        "MAJ_CAT":         "P.MAJ_CAT",
        "GEN_ART_NUMBER":  "P.GEN_ART_NUMBER",
        "CLR":             "P.CLR",
        # Article axis — VAR_ART-style grids include this in hier
        "ARTICLE_NUMBER":  "P.ARTICLE_NUMBER",
        "VAR_ART":         "P.ARTICLE_NUMBER",
        "ARTICLE":         "P.ARTICLE_NUMBER",
    }

    # Resolve derived MERGE_<col> to (parent_col, MP-side CASE expression).
    merge_resolved: Dict[str, Tuple[str, str]] = {}
    if conn is not None:
        try:
            from app.services import derived_masters as _dm
            for col in hier_cols:
                if _dm.is_merge_col(col):
                    parent = _dm.parent_col(col)
                    if not parent:
                        continue
                    expr = _dm.build_case_expr(conn, col, table_alias="MP")
                    if expr:
                        merge_resolved[col] = (parent, expr)
        except Exception as e:
            logger.warning(f"derived_masters resolution failed for bootstrap {grid_table}: {e}")

    select_parts = ["P.ST_CD AS werks"]
    group_parts  = ["P.ST_CD"]
    join_clauses = ["agg.werks = X.WERKS"]
    mp_lookup_cols: List[str] = []

    for col in hier_cols:
        bracketed = f"[{col}]"
        if col in pend_native:
            expr = pend_native[col]
            select_parts.append(f"{expr} AS {bracketed}")
            group_parts.append(expr)
        elif col in merge_resolved:
            parent, case_expr = merge_resolved[col]
            if parent not in mp_lookup_cols:
                mp_lookup_cols.append(parent)
            select_parts.append(f"{case_expr} AS {bracketed}")
            group_parts.append(case_expr)
        else:
            mp_lookup_cols.append(col)
            select_parts.append(f"MP.{bracketed} AS {bracketed}")
            group_parts.append(f"MP.{bracketed}")
        join_clauses.append(
            f"ISNULL(X.{bracketed}, '') = ISNULL(agg.{bracketed}, '')"
        )

    select_parts.append("SUM(CAST(P.PEND_QTY AS FLOAT)) AS qty")

    mp_join_sql = ""
    if mp_lookup_cols:
        # vw_master_product is the canonical attribute source — has every
        # article (pend-only too), unlike ARS_MSA_TOTAL.
        mp_join_sql = (
            "LEFT JOIN dbo.vw_master_product MP "
            "ON MP.ARTICLE_NUMBER = P.ARTICLE_NUMBER"
        )

    return f"""
        UPDATE X SET X.PEND_ALC = ISNULL(agg.qty, 0)
        FROM [{grid_table}] X
        LEFT JOIN (
            SELECT {', '.join(select_parts)}
            FROM {PEND_ALC_TABLE} P
            {mp_join_sql}
            WHERE P.IS_CLOSED = 0
              AND {clothing_sql('P.ALLOC_TYPE')}     -- FA & CONS lines never feed the clothing grids (2026-11-30)
            GROUP BY {', '.join(group_parts)}
        ) agg
          ON {' AND '.join(join_clauses)}
    """


def apply_pend_alc_delta(
    conn,
    rows: Optional[List[Dict]] = None,
    sign: int = +1,
    from_session_id: Optional[str] = None,
) -> Dict:
    """Apply a +qty (insert) or -qty (revert) delta across MSA + Grid for each
    ARS_PEND_ALC row. Symmetric: the same source rows with sign=-1 exactly
    reverses a prior sign=+1 call.

    Two source modes:
      - `rows`: list of dicts (legacy path — used by insert callers that
        already have the source rows in Python).
      - `from_session_id`: load the delta source directly from PEND_ALC
        rows tagged with this SESSION_ID via a single SQL INSERT..SELECT.
        Skips the Python round-trip + executemany overhead, which is the
        bottleneck on large reverts (50K+ rows = 30 s saved). Used by
        _revert_approve.

    rows[i] keys: rdc (= the DISPATCH warehouse, i.e. the row's SRC_RDC —
                  callers read it through src_rdc_sql()), st_cd,
                  article_number, maj_cat, gen_art_number, clr,
                  alloc_qty, do_qty (default 0), alloc_type
    Effective qty per row = (alloc_qty - do_qty) * sign

    Returns counts of rows updated per target table (best-effort — missing
    tables are skipped silently and recorded as 0).

    FA / CONS lines (ALLOC_TYPE FA / CONS, central pending 2026-11-30) are left out
    in both modes: their stock is the FA & CONS Stock & MSA run, never the clothing
    MSA / grid (an untyped MSA would otherwise sum them in).
    """
    assert sign in (+1, -1), "sign must be +1 (insert) or -1 (revert)"
    if rows:
        rows = [r for r in rows if str(r.get("alloc_type") or "").strip().upper() not in FA_CONS_TYPES]
    result: Dict = {
        "msa_total":   0, "msa_var_art": 0, "msa_gen_art": 0,
        "grid_var":    0, "grid_gen":    0, "grid_rollup": 0,
        "error":       None,
        "skipped":     [],        # every table the delta could not update, MSA too (2026-12-14)
    }

    if from_session_id is None and not rows:
        return result

    skipped_tables: List[str] = result["skipped"]
    tmp = f"#delta_{uuid.uuid4().hex[:8]}"
    mp_tmp = f"#mp_{uuid.uuid4().hex[:8]}"
    try:
        # NVARCHAR columns are pinned to DATABASE_DEFAULT so the temp table
        # inherits the *user* database collation (SQL_Latin1_General_CP1_CI_AS
        # on this server) instead of tempdb's (Latin1_General_CI_AS). Without
        # this, every JOIN to ARS_MSA_TOTAL / ARS_MSA_VAR_ART / ARS_MSA_GEN_ART
        # and the ARS_GRID_MJ* rollup grids raises SQL error 468 "Cannot
        # resolve the collation conflict" and the delta block is silently
        # swallowed, leaving MSA + grid rollups stale until the next full
        # rebuild.
        conn.execute(text(f"""
            CREATE TABLE {tmp} (
                rdc      NVARCHAR(20)  COLLATE DATABASE_DEFAULT,
                st_cd    NVARCHAR(20)  COLLATE DATABASE_DEFAULT,
                art      NVARCHAR(30)  COLLATE DATABASE_DEFAULT,
                maj_cat  NVARCHAR(200) COLLATE DATABASE_DEFAULT,
                gen_art  NVARCHAR(30)  COLLATE DATABASE_DEFAULT,
                clr        NVARCHAR(50)  COLLATE DATABASE_DEFAULT,
                alloc_type NVARCHAR(10)  COLLATE DATABASE_DEFAULT,
                qty        FLOAT
            )
        """))

        if from_session_id is not None:
            # Set-based load: read straight from PEND_ALC into the temp
            # table, sign-applied. One round-trip, no Python loop. Empty
            # session is a no-op (zero rows inserted → all UPDATEs match 0).
            conn.execute(text(f"""
                INSERT INTO {tmp} (rdc, st_cd, art, maj_cat, gen_art, clr, alloc_type, qty)
                SELECT {src_rdc_sql()},              -- dispatch WH = MSA pool
                       ISNULL(ST_CD, ''),
                       ARTICLE_NUMBER,
                       ISNULL(MAJ_CAT, ''),
                       ISNULL(GEN_ART_NUMBER, ''),
                       ISNULL(CLR, ''),
                       -- Folded type: legacy (NULL/'') pend rows fold into the
                       -- FRESH MSA row; typed rows keep their own type.
                       CASE WHEN ISNULL(ALLOC_TYPE, '') = '' THEN 'FRESH'
                            ELSE ALLOC_TYPE END,
                       (ISNULL(ALLOC_QTY, 0) - ISNULL(DO_QTY, 0)) * :sign
                FROM {PEND_ALC_TABLE}
                WHERE SESSION_ID = :sid
                  AND (ISNULL(ALLOC_QTY, 0) - ISNULL(DO_QTY, 0)) <> 0
                  AND {clothing_sql()}
            """), {"sid": from_session_id, "sign": sign})
        else:
            # Build payload (skip zero-qty rows) — legacy Python-rows path.
            payload = []
            for r in rows:
                eff = (float(r.get("alloc_qty", 0) or 0)
                       - float(r.get("do_qty", 0) or 0)) * sign
                if eff == 0:
                    continue
                _at = r.get("alloc_type")
                payload.append({
                    "r": str(r["rdc"]),
                    "s": str(r.get("st_cd") or ""),
                    "a": str(r["article_number"]),
                    "m": str(r.get("maj_cat") or ""),
                    "g": str(r.get("gen_art_number") or ""),
                    "c": str(r.get("clr") or ""),
                    # Folded type: manual/legacy rows (ALLOC_TYPE None/'')
                    # fold into FRESH; typed rows keep their own type.
                    "t": "FRESH" if _at in (None, "") else str(_at),
                    "q": eff,
                })
            if not payload:
                # Nothing to do — drop temp table and return.
                conn.execute(text(
                    f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"
                ))
                return result
            conn.execute(
                text(f"INSERT INTO {tmp} (rdc, st_cd, art, maj_cat, gen_art, "
                     f"clr, alloc_type, qty) "
                     f"VALUES (:r, :s, :a, :m, :g, :c, :t, :q)"),
                payload,
            )

        # ── Probe deployment-specific column names. Article/gen_art column
        # names vary across deployments (VAR_ART vs ARTICLE_NUMBER vs ARTICLE,
        # and GEN_ART_NUMBER vs GEN_ART). The first existing candidate wins.
        msa_total_art   = _probe_col(conn, "ARS_MSA_TOTAL",       "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_var_art_col = _probe_col(conn, "ARS_MSA_VAR_ART",     "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_gen_genc    = _probe_col(conn, "ARS_MSA_GEN_ART",     "GEN_ART_NUMBER", "GEN_ART")
        grid_var_art    = _probe_col(conn, "ARS_GRID_MJ_VAR_ART", "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        grid_var_gen    = _probe_col(conn, "ARS_GRID_MJ_VAR_ART", "GEN_ART_NUMBER", "GEN_ART")
        grid_gen_gen    = _probe_col(conn, "ARS_GRID_MJ_GEN_ART", "GEN_ART_NUMBER", "GEN_ART")

        # ── Type-aware MSA fan-out ──────────────────────────────────────
        # MSA tables became row-per-type (one row per
        # (RDC, GEN_ART, CLR, SZ, ALLOC_TYPE)) in migration 017. Each delta
        # row already carries its *folded* type in {tmp}.alloc_type (legacy
        # NULL/'' pend rows folded to 'FRESH' at insert time above), so a
        # FRESH/legacy delta lands on the FRESH MSA row and a GRT delta on
        # the GRT MSA row. On pre-017 deployments the ALLOC_TYPE column is
        # absent, so every fragment is blank → type-agnostic sums, i.e.
        # unchanged behaviour (and no double-count: the delta is summed
        # across types into one row).
        msa_has_type = (conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = 'ARS_MSA_TOTAL' AND COLUMN_NAME = 'ALLOC_TYPE'"
        )).scalar() or 0) > 0
        # SQL fragments spliced into the three MSA statements below.
        t_sel    = ", alloc_type"                      if msa_has_type else ""
        t_grp    = ", alloc_type"                      if msa_has_type else ""
        t_jn_td  = "AND T.ALLOC_TYPE = d.alloc_type"   if msa_has_type else ""
        t_jn_tv  = "AND T.ALLOC_TYPE = V.ALLOC_TYPE"   if msa_has_type else ""
        t_jn_dt  = "AND d.alloc_type = T.ALLOC_TYPE"   if msa_has_type else ""
        g_sel    = ", T.ALLOC_TYPE AS alloc_type"      if msa_has_type else ""
        g_grp    = ", T.ALLOC_TYPE"                    if msa_has_type else ""
        g_asel   = ", alloc_type"                      if msa_has_type else ""
        g_jn_ta  = "AND T.ALLOC_TYPE = a.alloc_type"   if msa_has_type else ""
        g_jn_ga  = "AND G.ALLOC_TYPE = agg.alloc_type" if msa_has_type else ""

        # ── MSA: ARS_MSA_TOTAL — keyed on (RDC, <article>) ──────────────
        # PEND_QTY is incremented by d.qty.
        # FNL_Q is recomputed from the canonical formula
        #     FNL_Q = max(STK_QTY − new_PEND_QTY − HOLD_QTY, 0)
        # rather than incrementally subtracted, because the incremental
        # approach drifted whenever FNL_Q hit 0 — clipping at 0 LOST the
        # excess units, so subsequent reverts couldn't restore the true
        # value. Recomputing from STK/PEND/HOLD makes the operation
        # symmetric and self-healing.
        #
        # MSA tables UPDATE-only by design (user requirement): only
        # (RDC, article) keys that already exist in the MSA universe get
        # adjusted. Pend-only articles (no matching MSA row) are deliberately
        # not inserted here — MSA represents the allocation-eligible universe
        # and must not be polluted with stockless rows. Grids, by contrast,
        # do insert missing rows further below to keep stock displays current.
        try:
            r1 = conn.execute(text(f"""
                UPDATE T SET
                    T.PEND_QTY = ISNULL(T.PEND_QTY, 0) + d.qty,
                    T.FNL_Q    = CASE
                        WHEN ISNULL(T.STK_QTY, 0)
                             - (ISNULL(T.PEND_QTY, 0) + d.qty)
                             - ISNULL(T.HOLD_QTY, 0) < 0 THEN 0
                        ELSE ISNULL(T.STK_QTY, 0)
                             - (ISNULL(T.PEND_QTY, 0) + d.qty)
                             - ISNULL(T.HOLD_QTY, 0)
                    END
                FROM ARS_MSA_TOTAL T
                JOIN (
                    SELECT rdc, art{t_sel}, SUM(qty) AS qty
                    FROM {tmp} GROUP BY rdc, art{t_grp}
                ) d ON T.RDC = d.rdc AND T.[{msa_total_art}] = d.art {t_jn_td}
            """))
            result["msa_total"] = int(r1.rowcount or 0)
        except Exception as e:
            logger.warning(f"[delta] MSA_TOTAL skipped: {e}")
            skipped_tables.append("ARS_MSA_TOTAL")

        # ── MSA: ARS_MSA_VAR_ART — true rollup from MSA_TOTAL ───────────
        # VAR_ART is variant-grain like TOTAL (1:1 by RDC + ARTICLE), so we
        # just copy the now-correct PEND_QTY/FNL_Q from TOTAL for every
        # article touched by this delta. Eliminates drift; matches what
        # bootstrap_msa_pend_sync does.
        # MSA_VAR_ART: UPDATE-only (same MSA rule).
        try:
            r2 = conn.execute(text(f"""
                UPDATE V SET
                    V.PEND_QTY = T.PEND_QTY,
                    V.FNL_Q    = T.FNL_Q
                FROM ARS_MSA_VAR_ART V
                JOIN ARS_MSA_TOTAL T
                  ON T.RDC = V.RDC
                 AND T.[{msa_total_art}] = V.[{msa_var_art_col}]
                 {t_jn_tv}
                JOIN (
                    SELECT DISTINCT rdc, art{t_sel} FROM {tmp}
                ) d
                  ON d.rdc = T.RDC
                 AND d.art = T.[{msa_total_art}]
                 {t_jn_dt}
            """))
            result["msa_var_art"] = int(r2.rowcount or 0)
        except Exception as e:
            logger.warning(f"[delta] MSA_VAR_ART skipped: {e}")
            skipped_tables.append("ARS_MSA_VAR_ART")

        # ── MSA: ARS_MSA_GEN_ART — true rollup from MSA_TOTAL ────────────
        # Gen_art grain coarser than TOTAL — many variants per gen_art row.
        # We must SUM(FNL_Q) from MSA_TOTAL, not max(SUM(STK)−SUM(PEND)−SUM(HOLD), 0),
        # because max() doesn't distribute over sums when one variant
        # already clipped at 0. Scoped to (RDC, MAJ_CAT, GEN_ART, CLR)
        # keys touched by this delta to avoid scanning all of MSA_TOTAL.
        # MSA_GEN_ART: UPDATE-only (same MSA rule).
        try:
            r3 = conn.execute(text(f"""
                UPDATE G SET
                    G.PEND_QTY = agg.p,
                    G.FNL_Q    = agg.f
                FROM ARS_MSA_GEN_ART G
                JOIN (
                    SELECT T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}] AS gen, T.CLR{g_sel},
                           SUM(CAST(T.PEND_QTY AS FLOAT)) AS p,
                           SUM(CAST(T.FNL_Q    AS FLOAT)) AS f
                    FROM ARS_MSA_TOTAL T
                    JOIN (
                        SELECT DISTINCT rdc, maj_cat, gen_art, clr{g_asel} FROM {tmp}
                    ) a
                      ON T.RDC = a.rdc
                     AND ISNULL(T.MAJ_CAT, '')             = ISNULL(a.maj_cat, '')
                     AND ISNULL(T.[{msa_gen_genc}], '')    = ISNULL(a.gen_art, '')
                     AND ISNULL(T.CLR, '')                 = ISNULL(a.clr, '')
                     {g_jn_ta}
                    GROUP BY T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}], T.CLR{g_grp}
                ) agg
                  ON G.RDC = agg.RDC
                 AND ISNULL(G.MAJ_CAT, '')             = ISNULL(agg.MAJ_CAT, '')
                 AND ISNULL(G.[{msa_gen_genc}], '')    = ISNULL(agg.gen, '')
                 AND ISNULL(G.CLR, '')                 = ISNULL(agg.CLR, '')
                 {g_jn_ga}
            """))
            result["msa_gen_art"] = int(r3.rowcount or 0)
        except Exception as e:
            logger.warning(f"[delta] MSA_GEN_ART skipped: {e}")
            skipped_tables.append("ARS_MSA_GEN_ART")

        # NOTE: ARS_GRID_MJ_VAR_ART and ARS_GRID_MJ_GEN_ART are now handled
        # by the auto-discovered rollup loop below (no longer in
        # _EXCLUDED_FROM_ROLLUP). Their hier_cols include ARTICLE_NUMBER /
        # VAR_ART which is in delta_native (mapped to t.art) so the rollup
        # builder handles them like any other grid. SZ and other extra hier
        # cols are auto-resolved via vw_master_product.
        # Result keys grid_var / grid_gen are reported from the rollup pass.

        # ── Grid: attribute rollups — based on each grid's HIERARCHY ─────
        # Each rollup grid has its own hierarchy (MAJ_CAT only / MAJ_CAT+CLR /
        # MAJ_CAT+FAB / MAJ_CAT+RNG_SEG / etc.), discovered at runtime from
        # INFORMATION_SCHEMA. Attributes not held directly on ARS_PEND_ALC
        # (FAB, RNG_SEG, MACRO_MVGR, MICRO_MVGR, VND_CD, M_VND_CD) are
        # resolved via a per-article lookup on ARS_MSA_TOTAL.
        rollup_tables = _discover_grid_rollup_tables(conn)
        rollup_total = 0
        # 2026-12-11 speed fix: vw_master_product exposes ISNULL(ARTICLE_NUMBER, 0),
        # so every rollup join scanned MASTER_PRODUCT (3.9M rows) once per article
        # (a 10,000-line manual upload hung for hours). Read the view ONCE for this
        # delta's articles into a temp table; the rollup SQL is otherwise unchanged.
        mp_source = "dbo.vw_master_product"
        try:
            conn.execute(text(
                f"SELECT v.* INTO {mp_tmp} FROM dbo.vw_master_product v "
                f"WHERE v.ARTICLE_NUMBER IN (SELECT DISTINCT art FROM {tmp}) "
                f"OPTION (HASH JOIN)"
            ))
            conn.execute(text(f"CREATE CLUSTERED INDEX cx ON {mp_tmp} (ARTICLE_NUMBER)"))
            mp_source = mp_tmp
        except Exception as e:
            logger.warning(f"[delta] master lookup table not built, using the view: {e}")
        # The grid joins are ISNULL(X.col,'') = ISNULL(d.col,''): with the delta
        # grouped inline, a loop join read the whole store slice per delta row
        # (10,000 x 12,000 = 120M reads on ARS_GRID_MJ_CLR). Each grid's delta is
        # now grouped into a temp table first (see _build_rollup_delta_sql pre_agg).
        grids_skipped: List[str] = []
        for tbl in rollup_tables:
            try:
                hier_cols = _discover_grid_hierarchy(conn, tbl)
                if not hier_cols:
                    logger.debug(f"[delta] {tbl}: no hierarchy columns found, skipping")
                    continue
                # On +1 deltas, INSERT placeholder rows for any (WERKS,
                # hier_cols...) tuple missing from this rollup grid — the
                # grouping attributes (FAB, M_VND_CD, MICRO_MVGR, ...) are
                # resolved per-article from vw_master_product. Without this
                # a pend-only article (no current stock) silently drops out
                # of every rollup grid until the next full rebuild.
                if sign > 0:
                    conn.execute(text(
                        _build_rollup_insert_sql(tbl, hier_cols, tmp, conn=conn,
                                                 mp_source=mp_source)
                    ))
                # One temp name per grid: SQL Server binds a batch's columns at
                # compile time, so reusing a name would bind the previous grid's.
                dagg_tmp = f"#dagg_{uuid.uuid4().hex[:8]}"
                sql = _build_rollup_delta_sql(tbl, hier_cols, tmp, msa_total_art, conn=conn,
                                              mp_source=mp_source, pre_agg=dagg_tmp)
                try:
                    rr = conn.execute(text(sql))
                    cnt = int(rr.rowcount or 0)
                finally:
                    _drop_tmp(conn, dagg_tmp)
                rollup_total += cnt
                # Maintain back-compat result keys for the two article-grain grids
                # that used to have their own dedicated blocks.
                if tbl == "ARS_GRID_MJ_VAR_ART":
                    result["grid_var"] = cnt
                elif tbl == "ARS_GRID_MJ_GEN_ART":
                    result["grid_gen"] = cnt
                logger.debug(
                    f"[delta] {tbl}: hier={hier_cols} → {cnt} rows"
                )
            except Exception as e:
                logger.warning(f"[delta] rollup grid {tbl} skipped: {e}")
                grids_skipped.append(tbl)
                skipped_tables.append(tbl)
        result["grid_rollup"] = rollup_total
        if grids_skipped:
            # Callers read result["error"] for delta_applied; a skipped grid
            # used to still log delta_applied=True.
            result["error"] = f"rollup grids skipped: {', '.join(grids_skipped)}"
        # result["skipped"] also lists a skipped MSA table (2026-12-14); result["error"] stays as it was
        # (grids only) because 1SZ / BIN2BIN approve refuse on it — the Manual Entry screen reads "skipped".

    except Exception as e:
        logger.warning(f"[delta] apply_pend_alc_delta failed (non-fatal): {e}")
        result["error"] = str(e)
    finally:
        try:
            conn.execute(text(
                f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"
            ))
            conn.execute(text(
                f"IF OBJECT_ID('tempdb..{mp_tmp}') IS NOT NULL DROP TABLE {mp_tmp}"
            ))

        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            pass

    logger.info(
        f"[delta sign={sign}] msa_total={result['msa_total']} "
        f"var={result['msa_var_art']} gen={result['msa_gen_art']} | "
        f"grid_var={result['grid_var']} grid_gen={result['grid_gen']} "
        f"rollups={result['grid_rollup']}"
    )
    return result


def apply_pend_alc_delta_by_session(
    conn, session_id: str, sign: int = +1
) -> Dict:
    """Convenience wrapper: apply the delta for every PEND_ALC row tagged
    with `session_id`. Used by approve_parked (sign=+1) and _revert_approve
    (sign=-1). Set-based — no Python round-trip; the temp table is built
    via INSERT..SELECT inside apply_pend_alc_delta.
    """
    return apply_pend_alc_delta(conn, sign=sign, from_session_id=session_id)


def bootstrap_msa_pend_sync(conn) -> Dict:
    """Reseed PEND_QTY/FNL_Q in ARS_MSA_TOTAL/VAR_ART/GEN_ART from a fresh scan
    of ARS_PEND_ALC (open rows only). Safe to run repeatedly — idempotent.

    Call ONCE manually before deploying the delta function for the first time
    (existing GEN_ART totals may be stale). After that, every full MSA build
    should call this at the end of `store_results` so a freshly-rebuilt MSA
    matches the open pend_alc ledger.
    """
    result: Dict = {"msa_total": 0, "msa_var_art": 0, "msa_gen_art": 0, "error": None}
    try:
        msa_total_art   = _probe_col(conn, "ARS_MSA_TOTAL",   "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_var_art_col = _probe_col(conn, "ARS_MSA_VAR_ART", "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_gen_genc    = _probe_col(conn, "ARS_MSA_GEN_ART", "GEN_ART_NUMBER", "GEN_ART")

        # Type-aware reseed: after migration 017 the MSA family is
        # row-per-type. Sum PEND per (RDC, ARTICLE, folded-type) and reseed
        # the matching typed MSA row; legacy pend (ALLOC_TYPE NULL/'') folds
        # into FRESH. Pre-017 (column absent) → blank fragments = the old
        # type-agnostic reseed.
        msa_has_type = (conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = 'ARS_MSA_TOTAL' AND COLUMN_NAME = 'ALLOC_TYPE'"
        )).scalar() or 0) > 0
        _folded = "CASE WHEN ISNULL(ALLOC_TYPE, '') = '' THEN 'FRESH' ELSE ALLOC_TYPE END"
        p_sel = f", {_folded} AS alloc_type"        if msa_has_type else ""
        p_grp = f", {_folded}"                      if msa_has_type else ""
        p_jn  = "AND P.alloc_type = T.ALLOC_TYPE"   if msa_has_type else ""
        v_sel = ", ALLOC_TYPE AS at"                if msa_has_type else ""
        v_grp = ", ALLOC_TYPE"                      if msa_has_type else ""
        v_jn  = "AND V.ALLOC_TYPE = agg.at"         if msa_has_type else ""
        g_sel = ", ALLOC_TYPE AS at"                if msa_has_type else ""
        g_grp = ", ALLOC_TYPE"                      if msa_has_type else ""
        g_jn  = "AND G.ALLOC_TYPE = agg.at"         if msa_has_type else ""

        # 1a. Seed PEND_QTY into ARS_MSA_TOTAL from open pend_alc rows.
        # MSA tables are UPDATE-only by design (user requirement): only
        # (RDC, article) keys already in the MSA universe get adjusted.
        #
        # As of the universe-anchored MSA build (msa_service Step 6), every
        # (RDC, ARTICLE) referenced by an open ARS_PEND_ALC or HOLD_TRACKING
        # row IS in the MSA universe — the variant backfill from
        # vw_master_product inserts a zero-stock placeholder row at MSA
        # build time. So this UPDATE should now find a target for every
        # open pend row; any missing matches indicate either a master gap
        # (article not in vw_master_product) or a stale TOTAL table that
        # predates the universe-anchored build.
        r1 = conn.execute(text(f"""
            ;WITH P AS (
                SELECT {src_rdc_sql()} AS RDC, ARTICLE_NUMBER{p_sel},
                       SUM(PEND_QTY) AS qty
                FROM {PEND_ALC_TABLE}
                WHERE IS_CLOSED = 0
                  AND {clothing_sql()}       -- FA & CONS lines never feed the clothing MSA (2026-11-30)
                GROUP BY {src_rdc_sql()}, ARTICLE_NUMBER{p_grp}
            )
            UPDATE T
               SET T.PEND_QTY = ISNULL(P.qty, 0),
                   T.FNL_Q    = CASE
                       WHEN ISNULL(T.STK_QTY, 0) - ISNULL(P.qty, 0)
                            - ISNULL(T.HOLD_QTY, 0) < 0 THEN 0
                       ELSE ISNULL(T.STK_QTY, 0) - ISNULL(P.qty, 0)
                            - ISNULL(T.HOLD_QTY, 0)
                   END
            FROM ARS_MSA_TOTAL T
            LEFT JOIN P ON P.RDC = T.RDC AND P.ARTICLE_NUMBER = T.[{msa_total_art}] {p_jn}
        """))
        result["msa_total"] = int(r1.rowcount or 0)

        # 1b. Roll up TOTAL → VAR_ART (UPDATE-only — same MSA rule).
        r2 = conn.execute(text(f"""
            UPDATE V
               SET V.PEND_QTY = agg.p, V.FNL_Q = agg.f
            FROM ARS_MSA_VAR_ART V
            JOIN (
                SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR, [{msa_total_art}] AS art{v_sel},
                       SUM(CAST(PEND_QTY AS FLOAT)) AS p,
                       SUM(CAST(FNL_Q    AS FLOAT)) AS f
                FROM ARS_MSA_TOTAL
                GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR, [{msa_total_art}]{v_grp}
            ) agg
              ON V.RDC = agg.RDC
             AND ISNULL(V.MAJ_CAT, '')        = ISNULL(agg.MAJ_CAT, '')
             AND ISNULL(V.GEN_ART_NUMBER, '') = ISNULL(agg.GEN_ART_NUMBER, '')
             AND ISNULL(V.CLR, '')            = ISNULL(agg.CLR, '')
             AND V.[{msa_var_art_col}]        = agg.art
             {v_jn}
        """))
        result["msa_var_art"] = int(r2.rowcount or 0)

        # 1c. Roll up TOTAL → GEN_ART (UPDATE-only — same MSA rule).
        r3 = conn.execute(text(f"""
            UPDATE G
               SET G.PEND_QTY = agg.p, G.FNL_Q = agg.f
            FROM ARS_MSA_GEN_ART G
            JOIN (
                SELECT RDC, MAJ_CAT, GEN_ART_NUMBER, CLR{g_sel},
                       SUM(CAST(PEND_QTY AS FLOAT)) AS p,
                       SUM(CAST(FNL_Q    AS FLOAT)) AS f
                FROM ARS_MSA_TOTAL
                GROUP BY RDC, MAJ_CAT, GEN_ART_NUMBER, CLR{g_grp}
            ) agg
              ON G.RDC = agg.RDC
             AND ISNULL(G.MAJ_CAT, '')             = ISNULL(agg.MAJ_CAT, '')
             AND ISNULL(G.[{msa_gen_genc}], '')    = ISNULL(agg.GEN_ART_NUMBER, '')
             AND ISNULL(G.CLR, '')                 = ISNULL(agg.CLR, '')
             {g_jn}
        """))
        result["msa_gen_art"] = int(r3.rowcount or 0)

        conn.commit()
    except Exception as e:
        logger.warning(f"[bootstrap_msa] failed (non-fatal): {e}")
        result["error"] = str(e)
        try: conn.rollback()
        except Exception: pass

    logger.info(
        f"[bootstrap_msa] reseeded: total={result['msa_total']} "
        f"var={result['msa_var_art']} gen={result['msa_gen_art']}"
    )
    return result


def bootstrap_msa_hold_sync(conn, session_id: Optional[str] = None) -> Dict:
    """Reseed HOLD_QTY in ARS_MSA_TOTAL/VAR_ART/GEN_ART from currently-open
    ARS_NL_TBL_HOLD_TRACKING rows, then recompute FNL_Q from the canonical
    formula max(STK_QTY − PEND_QTY − HOLD_QTY, 0).

    Mirror of bootstrap_msa_pend_sync but for the HOLD axis. Idempotent.

    Args:
        session_id: Optional. If provided, scope the reseed to ONLY the
            (RDC, ARTICLE) keys touched by this session in ARS_ALLOC_HISTORY
            — turns a 100K-row full-table update into a few-hundred-row
            scoped update. Major win on approve where the affected article
            set is small.
            Pass None to reseed every row (used by msa_result_storage,
            full MSA builds, and the diagnostic script).

    Warehouse resolution: hold_src_rdc_sql — the hold's SRC_RDC (reserving
    warehouse), then its RDC (rows that predate SRC_RDC), then the store
    master for rows with neither.

    Call from:
      • approve_parked, after the PEND delta — keeps HOLD in step with the
        same lifecycle event that updates PEND. PASS session_id for speed.
      • msa_result_storage.store_results — defensive double-check after a
        full MSA build. Pass None.
    """
    result: Dict = {
        "msa_total": 0, "msa_var_art": 0, "msa_gen_art": 0,
        "scoped": session_id is not None, "error": None,
    }
    try:
        msa_total_art   = _probe_col(conn, "ARS_MSA_TOTAL",
                                     "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_var_art_col = _probe_col(conn, "ARS_MSA_VAR_ART",
                                     "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        msa_gen_genc    = _probe_col(conn, "ARS_MSA_GEN_ART",
                                     "GEN_ART_NUMBER", "GEN_ART")

        # Type-aware reseed: after migration 017 the MSA family is
        # row-per-type. Sum HOLD_REM per (RDC, VAR_ART, folded-type) and
        # reseed the matching typed MSA row; legacy holds (ALLOC_TYPE
        # NULL/'') fold into the FRESH row. Pre-017 (column absent) → blank
        # fragments = the old type-agnostic reseed.
        msa_has_type = (conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = 'ARS_MSA_TOTAL' AND COLUMN_NAME = 'ALLOC_TYPE'"
        )).scalar() or 0) > 0
        _folded_h = ("CASE WHEN ISNULL(H.ALLOC_TYPE, '') = '' "
                     "THEN 'FRESH' ELSE H.ALLOC_TYPE END")
        h_sel = f", {_folded_h} AS alloc_type"      if msa_has_type else ""
        h_grp = f", {_folded_h}"                    if msa_has_type else ""
        h_jn  = "AND H.alloc_type = T.ALLOC_TYPE"   if msa_has_type else ""
        tv_jn = "AND V.ALLOC_TYPE = T.ALLOC_TYPE"   if msa_has_type else ""
        g_sel = ", T.ALLOC_TYPE AS at"              if msa_has_type else ""
        g_grp = ", T.ALLOC_TYPE"                    if msa_has_type else ""
        g_jn  = "AND G.ALLOC_TYPE = agg.at"         if msa_has_type else ""

        # Build a scope-filter CTE that resolves the (RDC, ARTICLE) keys
        # touched by this session — used to limit MSA_TOTAL row updates
        # below. Empty / null when running unscoped.
        scope_cte = ""
        scope_join = ""
        sql_params: Dict = {}
        if session_id:
            # Scope by ARTICLE only, across every warehouse. The session's
            # holds sit at their reserving warehouse (SRC_RDC), which need not
            # be the store's own — scoping by the store master's RDC (as this
            # did until 2026-10-14) skipped exactly the cross-warehouse holds.
            # Re-syncing an article at a warehouse it has no hold in is a
            # harmless no-op, so the wider scope is safe.
            scope_cte = f"""
                , ScopedKeys AS (
                    SELECT DISTINCT
                           CAST(A.[VAR_ART] AS NVARCHAR(30)) AS art
                    FROM [ARS_ALLOC_HISTORY] A
                    WHERE A.[SESSION_ID] = :sid
                      AND A.[OPT_TYPE] IN ('RL','TBC','TBL','NL')
                )
            """
            scope_join = (
                "INNER JOIN ScopedKeys SK "
                "ON SK.art = T.[{}]".format(msa_total_art)
            )
            sql_params["sid"] = session_id

        # Detect whether ARS_NL_TBL_HOLD_TRACKING already has the RDC column
        has_rdc_col = (conn.execute(text("""
            SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
             WHERE TABLE_NAME = 'ARS_NL_TBL_HOLD_TRACKING' AND COLUMN_NAME = 'RDC'
        """)).scalar() or 0) > 0

        if has_rdc_col:
            h_rdc = (hold_src_rdc_sql("H", "SM.RDC")
                     if _has_col(conn, HOLD_TRACKING_TABLE, "SRC_RDC")
                     else "COALESCE(NULLIF(H.RDC, ''), SM.RDC)")
            hold_cte_inner = f"""
                SELECT {h_rdc} AS rdc,
                       CAST(H.VAR_ART AS NVARCHAR(30)) AS art{h_sel},
                       SUM(CAST(H.HOLD_REM AS FLOAT)) AS hold_qty
                FROM ARS_NL_TBL_HOLD_TRACKING H
                LEFT JOIN Master_ALC_INPUT_ST_MASTER SM ON SM.ST_CD = H.WERKS
                WHERE ISNULL(H.IS_CLOSED, 0) = 0
                  AND ISNULL(H.HOLD_REM, 0) > 0
                GROUP BY {h_rdc},
                         CAST(H.VAR_ART AS NVARCHAR(30)){h_grp}
            """
        else:
            hold_cte_inner = f"""
                SELECT SM.RDC AS rdc,
                       CAST(H.VAR_ART AS NVARCHAR(30)) AS art{h_sel},
                       SUM(CAST(H.HOLD_REM AS FLOAT)) AS hold_qty
                FROM ARS_NL_TBL_HOLD_TRACKING H
                INNER JOIN Master_ALC_INPUT_ST_MASTER SM ON SM.ST_CD = H.WERKS
                WHERE ISNULL(H.IS_CLOSED, 0) = 0
                  AND ISNULL(H.HOLD_REM, 0) > 0
                GROUP BY SM.RDC, CAST(H.VAR_ART AS NVARCHAR(30)){h_grp}
            """

        # 1. Reseed MSA_TOTAL.HOLD_QTY + recompute FNL_Q.  When session_id
        # is provided, ScopedKeys filters MSA_TOTAL rows so only those
        # touched by this session get re-written.
        try:
            r1 = conn.execute(text(f"""
                ;WITH H AS ({hold_cte_inner})
                {scope_cte}
                UPDATE T SET
                    T.HOLD_QTY = ISNULL(H.hold_qty, 0),
                    T.FNL_Q = CASE
                        WHEN ISNULL(T.STK_QTY, 0) - ISNULL(T.PEND_QTY, 0)
                             - ISNULL(H.hold_qty, 0) < 0 THEN 0
                        ELSE ISNULL(T.STK_QTY, 0) - ISNULL(T.PEND_QTY, 0)
                             - ISNULL(H.hold_qty, 0)
                    END
                FROM ARS_MSA_TOTAL T
                {scope_join}
                LEFT JOIN H ON H.rdc = T.RDC AND H.art = T.[{msa_total_art}] {h_jn}
            """), sql_params)
            result["msa_total"] = int(r1.rowcount or 0)
        except Exception as e:
            logger.warning(f"[bootstrap_hold] MSA_TOTAL skipped: {e}")

        # 2. Mirror to MSA_VAR_ART (variant grain — 1:1 with MSA_TOTAL).
        # Same scope filter to avoid scanning the entire VAR_ART.
        var_scope_join = ""
        if session_id:
            var_scope_join = (
                "INNER JOIN [ARS_ALLOC_HISTORY] AH "
                "ON AH.[SESSION_ID] = :sid "
                "AND CAST(AH.[VAR_ART] AS NVARCHAR(30)) = "
                f"CAST(V.[{msa_var_art_col}] AS NVARCHAR(30))"
            )
        try:
            r2 = conn.execute(text(f"""
                UPDATE V SET V.HOLD_QTY = T.HOLD_QTY, V.FNL_Q = T.FNL_Q
                FROM ARS_MSA_VAR_ART V
                JOIN ARS_MSA_TOTAL T
                  ON T.RDC = V.RDC
                 AND T.[{msa_total_art}] = V.[{msa_var_art_col}]
                 {tv_jn}
                {var_scope_join}
            """), sql_params)
            result["msa_var_art"] = int(r2.rowcount or 0)
        except Exception as e:
            logger.warning(f"[bootstrap_hold] MSA_VAR_ART skipped: {e}")

        # 3. Roll up to MSA_GEN_ART — sum HOLD_QTY and FNL_Q from MSA_TOTAL
        # by gen_art group (sum of FNL_Q is the correct rollup, NOT
        # max(STK − PEND − HOLD) — see comment in apply_pend_alc_delta).
        # When session_id is provided, only the gen_art groups whose
        # variants appear in the session's history are recomputed.
        try:
            if session_id:
                # Scoped: derive affected (RDC, MAJ_CAT, GEN_ART, CLR) keys
                # from the session's articles via MSA_TOTAL → AH join.
                r3 = conn.execute(text(f"""
                    ;WITH ScopedGenKeys AS (
                        SELECT DISTINCT T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}] AS gen, T.CLR
                        FROM ARS_MSA_TOTAL T
                        INNER JOIN [ARS_ALLOC_HISTORY] AH
                            ON AH.[SESSION_ID] = :sid
                           AND CAST(AH.[VAR_ART] AS NVARCHAR(30))
                                = CAST(T.[{msa_total_art}] AS NVARCHAR(30))
                    )
                    UPDATE G SET G.HOLD_QTY = agg.h, G.FNL_Q = agg.f
                    FROM ARS_MSA_GEN_ART G
                    INNER JOIN ScopedGenKeys SK
                       ON G.RDC = SK.RDC
                      AND ISNULL(G.MAJ_CAT, '')             = ISNULL(SK.MAJ_CAT, '')
                      AND ISNULL(G.[{msa_gen_genc}], '')    = ISNULL(SK.gen, '')
                      AND ISNULL(G.CLR, '')                 = ISNULL(SK.CLR, '')
                    JOIN (
                        SELECT T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}] AS gen, T.CLR{g_sel},
                               SUM(CAST(T.HOLD_QTY AS FLOAT)) AS h,
                               SUM(CAST(T.FNL_Q    AS FLOAT)) AS f
                        FROM ARS_MSA_TOTAL T
                        GROUP BY T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}], T.CLR{g_grp}
                    ) agg
                      ON G.RDC = agg.RDC
                     AND ISNULL(G.MAJ_CAT, '')             = ISNULL(agg.MAJ_CAT, '')
                     AND ISNULL(G.[{msa_gen_genc}], '')    = ISNULL(agg.gen, '')
                     AND ISNULL(G.CLR, '')                 = ISNULL(agg.CLR, '')
                     {g_jn}
                """), sql_params)
            else:
                r3 = conn.execute(text(f"""
                    UPDATE G SET G.HOLD_QTY = agg.h, G.FNL_Q = agg.f
                    FROM ARS_MSA_GEN_ART G
                    JOIN (
                        SELECT T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}] AS gen, T.CLR{g_sel},
                               SUM(CAST(T.HOLD_QTY AS FLOAT)) AS h,
                               SUM(CAST(T.FNL_Q    AS FLOAT)) AS f
                        FROM ARS_MSA_TOTAL T
                        GROUP BY T.RDC, T.MAJ_CAT, T.[{msa_gen_genc}], T.CLR{g_grp}
                    ) agg
                      ON G.RDC = agg.RDC
                     AND ISNULL(G.MAJ_CAT, '')             = ISNULL(agg.MAJ_CAT, '')
                     AND ISNULL(G.[{msa_gen_genc}], '')    = ISNULL(agg.gen, '')
                     AND ISNULL(G.CLR, '')                 = ISNULL(agg.CLR, '')
                     {g_jn}
                """))
            result["msa_gen_art"] = int(r3.rowcount or 0)
        except Exception as e:
            logger.warning(f"[bootstrap_hold] MSA_GEN_ART skipped: {e}")

        conn.commit()
    except Exception as e:
        logger.warning(f"[bootstrap_hold] failed (non-fatal): {e}")
        result["error"] = str(e)
        try: conn.rollback()
        except Exception: pass

    logger.info(
        f"[bootstrap_hold] reseeded: total={result['msa_total']} "
        f"var={result['msa_var_art']} gen={result['msa_gen_art']}"
    )
    return result


def bootstrap_grid_pend_sync(conn) -> Dict:
    """Reseed PEND_ALC on the grid family from a fresh scan of ARS_PEND_ALC.
    Skips silently if a grid table doesn't exist on this deployment. Safe to
    run repeatedly — idempotent.

    Call ONCE manually before deploying the delta function and each time the
    grid is fully rebuilt. Note: the 8 attribute-rollup grids are seeded at
    (WERKS, MAJ_CAT) precision (matches the incremental delta granularity).
    """
    result: Dict = {"grid_var": 0, "grid_gen": 0, "grid_rollup": 0, "error": None}
    try:
        # ARS_GRID_MJ_VAR_ART and _GEN_ART are now handled by the same
        # auto-discovered rollup loop below (their article column is in
        # delta_native, SZ and other extras auto-resolved via MP). Fully
        # dynamic — any future grid table flows through identically.
        msa_article_col = _probe_col(
            conn, "ARS_MSA_TOTAL", "ARTICLE_NUMBER", "VAR_ART", "ARTICLE",
        )
        rollup_tables = _discover_grid_rollup_tables(conn)
        rollup_total = 0
        for tbl in rollup_tables:
            try:
                hier_cols = _discover_grid_hierarchy(conn, tbl)
                if not hier_cols:
                    logger.debug(
                        f"[bootstrap_grid] {tbl}: no hierarchy columns found, skipping"
                    )
                    continue
                sql = _build_rollup_bootstrap_sql(tbl, hier_cols, msa_article_col, conn=conn)
                rr = conn.execute(text(sql))
                cnt = int(rr.rowcount or 0)
                rollup_total += cnt
                # Maintain back-compat result keys
                if tbl == "ARS_GRID_MJ_VAR_ART":
                    result["grid_var"] = cnt
                elif tbl == "ARS_GRID_MJ_GEN_ART":
                    result["grid_gen"] = cnt
                logger.debug(
                    f"[bootstrap_grid] {tbl}: hier={hier_cols} → {cnt} rows"
                )
            except Exception as e:
                logger.warning(f"[bootstrap_grid] {tbl} skipped: {e}")
        result["grid_rollup"] = rollup_total

        conn.commit()
    except Exception as e:
        logger.warning(f"[bootstrap_grid] failed (non-fatal): {e}")
        result["error"] = str(e)
        try: conn.rollback()
        except Exception: pass

    logger.info(
        f"[bootstrap_grid] reseeded: var={result['grid_var']} "
        f"gen={result['grid_gen']} rollups={result['grid_rollup']}"
    )
    return result
