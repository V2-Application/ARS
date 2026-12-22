"""
Manual Entry upload, batch by batch (2026-12-14, DEV hand-off part A-extra).

The page sends a big file in batches of 10,000 lines, all under one SESSION_ID. On 2026-12-11 a batch was saved
while the page showed error 500, so a user could have sent the whole file again and doubled 10,000 lines. This
module keeps each upload exact:

  * batch record — the session's one ARS_PEND_ALC_OPERATIONS row (OP_TYPE MANUAL, OP_KEY = session) lists the
    batch numbers saved (PAYLOAD.batches) and is written in the same commit as the rows, before the MSA / Grid
    adjustment runs; a batch sent again is answered "already saved" and nothing is written twice;
  * upload state — what the server holds for a session (batches saved, rows, qty, batches not adjusted), so the
    page can tell Saved from Not sent after an error and send only the rest;
  * duplicate guard — lines equal to an open manual line saved today in ANOTHER session (same store, article, qty,
    type: the same file sent twice) are refused unless the user says "upload again anyway";
  * one upload at a time — a lease row (ARS_PEND_ALC_MANUAL_LEASE, one row) held by the upload's session from its
    first batch to its last; another session is refused until it ends or has been idle LEASE_SEC seconds;
  * re-apply — when a batch's MSA / Grid adjustment skipped a table, the screen offers Re-apply, which re-seeds
    MSA and every grid PEND_ALC from the open pending lines (the same re-sync a revert runs): exact however many
    times it is pressed and whatever ran in between.

All reads tolerate a missing table (an empty deployment / a test without the table).
Spec: frontend/public/docs/manual/pendalc.md › Manual Entry (FSD) + Recorded rules 2026-12-14.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Dict, List, Optional

from sqlalchemy import text

logger = logging.getLogger(__name__)

PEND_TABLE = "ARS_PEND_ALC"
OPS_TABLE = "ARS_PEND_ALC_OPERATIONS"
LEASE_TABLE = "ARS_PEND_ALC_MANUAL_LEASE"
LEASE_SEC = 180               # an upload idle this long (no batch) no longer holds the others back
DUP_LINES_SHOWN = 200
BIG_STORE_RULE = "MANUAL_BIG_STORE_LINES"    # Business Rule (number, seeded active at 2000 lines)


def _exists(conn, table: str) -> bool:
    obj = f"tempdb..{table}" if table.startswith("#") else f"dbo.{table}"     # a module constant, never user text
    return conn.execute(text(f"SELECT OBJECT_ID('{obj}')")).scalar() is not None


def _folded(v) -> str:
    s = str(v or "").strip().upper()
    return s or "FRESH"


# ── the session's operations row ─────────────────────────────────────────────────────────────────────────────
def session_op(conn, session_id: str) -> Optional[Dict]:
    """The open (not reverted) MANUAL operations row of this upload session, PAYLOAD parsed; None = none yet."""
    if not session_id or not _exists(conn, OPS_TABLE):
        return None
    r = conn.execute(text(f"""
        SELECT TOP 1 OP_ID, OP_DATE, CREATED_BY, ROWS_AFFECTED, QTY_TOTAL, PAYLOAD
          FROM {OPS_TABLE}
         WHERE OP_TYPE = 'MANUAL' AND OP_KEY = :k AND REVERTED_AT IS NULL
         ORDER BY OP_ID
    """), {"k": str(session_id)[:100]}).fetchone()
    if not r:
        return None
    try:
        doc = json.loads(r[5]) if r[5] else {}
    except Exception:
        doc = {}
    return {"op_id": int(r[0]), "op_date": r[1], "created_by": r[2], "rows": int(r[3] or 0),
            "qty": float(r[4] or 0), "payload": doc}


def saved_batches(op: Optional[Dict]) -> List[int]:
    return sorted({int(b) for b in ((op or {}).get("payload") or {}).get("batches") or [] if str(b).isdigit()})


def _payload_update(conn, op_id: int, fn) -> None:
    """Read-modify-write one operations row's PAYLOAD (caller holds the manual-entry app lock), then commit."""
    raw = conn.execute(text(f"SELECT PAYLOAD FROM {OPS_TABLE} WHERE OP_ID = :id"), {"id": op_id}).scalar()
    try:
        doc = json.loads(raw) if raw else {}
    except Exception:
        doc = {}
    fn(doc)
    conn.execute(text(f"UPDATE {OPS_TABLE} SET PAYLOAD = :p WHERE OP_ID = :id"),
                 {"p": json.dumps(doc, default=str), "id": op_id})
    conn.commit()


def adjust_entry(res: Optional[Dict]) -> Dict:
    """{ok, skipped, error} of one batch's MSA / Grid adjustment (apply_pend_alc_delta's result)."""
    res = res or {}
    skipped = list(res.get("skipped") or [])
    err = res.get("error")
    return {"ok": not err and not skipped, "skipped": skipped, "error": err}


def record_adjust(conn, session_id: str, batch_no: Optional[int], adjusted: Dict) -> None:
    """Note a batch whose adjustment skipped a table in the session's PAYLOAD.adjust_pending (Re-apply reads it)."""
    if adjusted.get("ok"):
        return
    op = session_op(conn, session_id)
    if not op:
        return
    from app.core.ist_time import now_ist

    def add(doc):
        doc.setdefault("adjust_pending", []).append({
            "batch": batch_no, "skipped": adjusted.get("skipped") or [],
            "error": (adjusted.get("error") or "")[:500], "at": now_ist().strftime("%Y-%m-%d %H:%M:%S")})
    try:
        _payload_update(conn, op["op_id"], add)
    except Exception as e:                                  # the rows are saved: never fail the batch for this
        logger.warning(f"[manual-batches] adjust note not written for {session_id}: {e}")


# ── upload state (the page's batch list after an error, resume) ──────────────────────────────────────────────
def session_state(conn, session_id: str) -> Dict:
    op = session_op(conn, session_id)
    out: Dict = {"session_id": session_id, "exists": bool(op), "saved_batches": saved_batches(op),
                 "rows": (op or {}).get("rows", 0), "qty": (op or {}).get("qty", 0.0),
                 "adjust_pending": ((op or {}).get("payload") or {}).get("adjust_pending") or [],
                 "op_id": (op or {}).get("op_id"), "live_rows": 0, "live_qty": 0.0}
    if _exists(conn, PEND_TABLE):
        from app.services.pend_types import fa_cons_session
        r = conn.execute(text(f"""
            SELECT COUNT(*), ISNULL(SUM(ALLOC_QTY), 0) FROM {PEND_TABLE}
             WHERE SESSION_ID IN (:sid, :fsid) AND SOURCE = 'MANUAL'
        """), {"sid": session_id, "fsid": fa_cons_session(session_id)}).fetchone()
        out["live_rows"], out["live_qty"] = int(r[0] or 0), float(r[1] or 0)
    return out


# ── duplicate guard ──────────────────────────────────────────────────────────────────────────────────────────
def find_duplicates(conn, rows: List[Dict], session_id: Optional[str]) -> Dict:
    """Lines of `rows` equal (store, article, qty, type) to an OPEN manual line saved TODAY in another session.

    rows: dicts with st_cd, article_number, alloc_qty, alloc_type (None = FRESH) and optional row (list / file row).
    Returns {rows, sessions, lines[:200]}; rows = how many of the given lines match (0 = none)."""
    out: Dict = {"rows": 0, "sessions": [], "lines": []}
    keyed = [(i, str(r.get("st_cd") or "").strip(), str(r.get("article_number") or "").strip(),
              float(r.get("alloc_qty") or 0), _folded(r.get("alloc_type")), r.get("row"))
             for i, r in enumerate(rows)]
    keyed = [k for k in keyed if k[1] and k[2] and k[3] > 0]
    if not keyed or not _exists(conn, PEND_TABLE):
        return out
    from app.services.pend_types import fa_cons_session
    tmp = f"#mdup_{uuid.uuid4().hex[:8]}"
    conn.execute(text(f"""CREATE TABLE {tmp} (i INT NOT NULL, st NVARCHAR(20) COLLATE DATABASE_DEFAULT,
        art NVARCHAR(30) COLLATE DATABASE_DEFAULT, qty FLOAT, at NVARCHAR(10) COLLATE DATABASE_DEFAULT)"""))
    try:
        cur = conn.connection.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            cur.executemany(f"INSERT INTO {tmp} (i, st, art, qty, at) VALUES (?, ?, ?, ?, ?)",
                            [(k[0], k[1][:20], k[2][:30], k[3], k[4][:10]) for k in keyed])
        finally:
            cur.close()
        hits = conn.execute(text(f"""
            SELECT d.i, MIN(P.SESSION_ID) AS sid, COUNT(*) AS n
              FROM {tmp} d
              JOIN {PEND_TABLE} P
                ON P.ST_CD = d.st AND P.ARTICLE_NUMBER = d.art AND P.ALLOC_QTY = d.qty
               AND (CASE WHEN ISNULL(P.ALLOC_TYPE, '') = '' THEN 'FRESH' ELSE P.ALLOC_TYPE END) = d.at
             WHERE P.SOURCE = 'MANUAL' AND P.IS_CLOSED = 0
               AND P.APPROVED_AT >= CAST(SYSDATETIME() AS DATE)
               AND P.SESSION_ID NOT IN (:sid, :fsid)
             GROUP BY d.i
             ORDER BY d.i
        """), {"sid": session_id or "", "fsid": fa_cons_session(session_id or "")}).fetchall()
    finally:
        conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"))
    if not hits:
        return out
    by_i = {k[0]: k for k in keyed}
    out["rows"] = len(hits)
    out["sessions"] = sorted({h[1] for h in hits})
    out["lines"] = [{"row": by_i[h[0]][5], "st_cd": by_i[h[0]][1], "article_number": by_i[h[0]][2],
                     "alloc_qty": by_i[h[0]][3], "alloc_type": by_i[h[0]][4], "session_id": h[1]}
                    for h in hits[:DUP_LINES_SHOWN]]
    return out


def big_store_lines() -> int:
    """Lines for ONE store in one upload above which the page asks "is this a store-opening fill?" (0 = never)."""
    try:
        from app.services.business_rules import rule_value
        v = rule_value(BIG_STORE_RULE, None)
        return int(float(v)) if v is not None else 0
    except Exception:
        return 0


# ── one upload at a time (lease) ─────────────────────────────────────────────────────────────────────────────
def _lease_ddl() -> str:
    t = LEASE_TABLE
    obj, name = (f"tempdb..{t}", t) if t.startswith("#") else (f"dbo.{t}", f"dbo.{t}")
    return f"""
IF OBJECT_ID('{obj}','U') IS NULL
CREATE TABLE {name} (
    LEASE_ID   TINYINT       NOT NULL PRIMARY KEY,
    SESSION_ID NVARCHAR(50)  NOT NULL,
    USERNAME   NVARCHAR(100) NULL,
    BATCHES    INT           NULL,
    TAKEN_AT   DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME(),
    RENEWED_AT DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME()
)
"""


def take_lease(conn, session_id: str, username: Optional[str], batches: Optional[int] = None) -> Optional[Dict]:
    """Hold (or renew) the one manual-upload lease for this session. Call under the manual-entry app lock.

    Returns None when this session holds it now; else the holder {session_id, username, batches, taken_at,
    idle_sec} — another upload is in progress and this batch must wait."""
    conn.execute(text(_lease_ddl()))
    row = conn.execute(text(f"""
        SELECT SESSION_ID, USERNAME, BATCHES, TAKEN_AT, DATEDIFF(SECOND, RENEWED_AT, SYSDATETIME())
          FROM {LEASE_TABLE} WHERE LEASE_ID = 1
    """)).fetchone()
    if row and row[0] != session_id and int(row[4] or 0) < LEASE_SEC:
        conn.commit()
        return {"session_id": row[0], "username": row[1], "batches": row[2],
                "taken_at": str(row[3])[:19] if row[3] else None, "idle_sec": int(row[4] or 0)}
    if row and row[0] == session_id:
        conn.execute(text(f"UPDATE {LEASE_TABLE} SET RENEWED_AT = SYSDATETIME(), "
                          f"BATCHES = ISNULL(:b, BATCHES) WHERE LEASE_ID = 1"), {"b": batches})
    else:
        conn.execute(text(f"DELETE FROM {LEASE_TABLE} WHERE LEASE_ID = 1"))
        conn.execute(text(f"INSERT INTO {LEASE_TABLE} (LEASE_ID, SESSION_ID, USERNAME, BATCHES) "
                          f"VALUES (1, :s, :u, :b)"), {"s": session_id, "u": username, "b": batches})
    conn.commit()
    return None


def release_lease(conn, session_id: str) -> bool:
    """Let the next upload in (only this session's lease). True = a lease of this session was released."""
    try:
        if not _exists(conn, LEASE_TABLE):
            return False
        n = conn.execute(text(f"DELETE FROM {LEASE_TABLE} WHERE LEASE_ID = 1 AND SESSION_ID = :s"),
                         {"s": session_id}).rowcount
        conn.commit()
        return bool(n)
    except Exception as e:
        logger.warning(f"[manual-batches] lease not released for {session_id}: {e}")
        return False


# ── re-apply the MSA / Grid adjustment ───────────────────────────────────────────────────────────────────────
def reapply(conn, session_id: str) -> Dict:
    """Re-seed MSA PEND_QTY / FNL_Q and every grid's PEND_ALC from the open pending lines (the re-sync a revert
    runs) — exact whatever ran in between, so pressing it twice changes nothing. Clears the session's
    adjust_pending when both parts ran without an error. Caller holds the manual-entry app lock."""
    from app.services.pend_alc_service import bootstrap_grid_pend_sync, bootstrap_msa_pend_sync
    msa = bootstrap_msa_pend_sync(conn)
    grid = bootstrap_grid_pend_sync(conn)
    ok = not (msa or {}).get("error") and not (grid or {}).get("error")
    op = session_op(conn, session_id)
    if ok and op:
        _payload_update(conn, op["op_id"], lambda doc: doc.update({"adjust_pending": []}))
    return {"ok": ok, "msa": msa, "grid": grid}
