"""Close open BDC — Pending Allocation › Open BDC Report (user 2026-11-27).

A BDC line stays STATUS = 'OPEN' in ARS_BDC_HISTORY until a DO covers it. While it is OPEN,
Generate BDC never sends its (SRC_RDC, ST_CD, ARTICLE) again (`NO_OPEN_BDC_PREDICATE`), so a
line SAP never makes a DO for blocks that store × article — and every new pending of it — for
good. Closing it lets the next Generate BDC send the pending again, together with the other lines.

What a close does (one transaction, under the Generate BDC lock so the two never interleave):
  * the picked OPEN lines → STATUS 'CANCELLED' (no DO came) or 'CLOSED_PARTIAL' (a DO came short),
    with CLOSED_AT (IST), CLOSED_BY, CLOSE_NOTE (the remarks) and CLOSE_OP_ID;
  * ARS_PEND_ALC is NOT touched — the pending stays as it is (MSA keeps counting it) and is simply
    free for the next BDC. To drop the pending itself use Adhoc Close;
  * one Operations Log row OP_TYPE 'BDC_CLOSE' (payload: the closed ids) — revertable.

Picking: BDC NOs (`allocation_numbers`, all their OPEN lines) and / or lines (`ids`), narrowed by the
filters (SRC RDC, store, article, MAJ_CAT, type, BDC date, days open) and the user's data scope.
Filters alone also pick (e.g. every open line of DH24 older than 2 days); nothing at all is refused.

The four columns are added to ARS_BDC_HISTORY on the first close (nullable, metadata-only ALTER).
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from app.services import bdc_generate_service as G
from app.services import pend_alc_service as P
from app.services.pend_alc_service import BDC_HISTORY_TABLE, PEND_ALC_TABLE, src_rdc_sql

logger = logging.getLogger(__name__)

OP_TYPE = "BDC_CLOSE"
CLOSE_COLS = (("CLOSED_AT", "DATETIME"), ("CLOSED_BY", "NVARCHAR(100)"),
              ("CLOSE_NOTE", "NVARCHAR(500)"), ("CLOSE_OP_ID", "BIGINT"))
MAX_VALUES = 1000          # per list filter (bind parameters); ids go through a temp table
MIN_REMARKS = 3
_H = "h"


class CloseError(Exception):
    """A message for the user (400)."""


def has_close_cols(conn) -> bool:
    return conn.execute(text(
        f"SELECT CASE WHEN COL_LENGTH('dbo.{BDC_HISTORY_TABLE}', 'CLOSE_OP_ID') IS NULL THEN 0 ELSE 1 END"
    )).scalar() == 1


def ensure_close_columns(conn) -> None:
    """Add CLOSED_AT / CLOSED_BY / CLOSE_NOTE / CLOSE_OP_ID (nullable) when missing. Commits."""
    P.ensure_bdc_history_table(conn)
    for col, typ in CLOSE_COLS:
        conn.execute(text(
            f"IF COL_LENGTH('dbo.{BDC_HISTORY_TABLE}', '{col}') IS NULL "
            f"ALTER TABLE dbo.{BDC_HISTORY_TABLE} ADD [{col}] {typ} NULL"))
    conn.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  the pick
# ─────────────────────────────────────────────────────────────────────────────
def _ids(v: Any) -> List[int]:
    out: List[int] = []
    for x in (v or []):
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in out:
            out.append(i)
    return out


def _date(v: Any, what: str) -> Optional[_dt.date]:
    if v in (None, ""):
        return None
    try:
        return _dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        raise CloseError(f"{what} is not a date (YYYY-MM-DD): {v}")


def spec_of(allocation_numbers: Any = None, ids: Any = None, src_rdc: Any = None, st_cd: Any = None,
            article: Any = None, maj_cat: Any = None, alloc_type: Any = None, date_from: Any = None,
            date_to: Any = None, min_days_open: Any = None) -> Dict[str, Any]:
    s = {
        "allocation_numbers": G.as_list(allocation_numbers),
        "ids": _ids(ids),
        "src_rdc": [x.upper() for x in G.as_list(src_rdc)],
        "st_cd": [x.upper() for x in G.as_list(st_cd)],
        "article": G.as_list(article),
        "maj_cat": G.as_list(maj_cat),
        "alloc_type": (G.norm_type(alloc_type) if alloc_type not in (None, "") else None),
        "date_from": _date(date_from, "From"),
        "date_to": _date(date_to, "To"),
        "min_days_open": (int(min_days_open) if min_days_open not in (None, "") else None),
    }
    for k in ("allocation_numbers", "src_rdc", "st_cd", "article", "maj_cat"):
        if len(s[k]) > MAX_VALUES:
            raise CloseError(f"Too many values in {k} ({len(s[k]):,}; at most {MAX_VALUES:,}) — "
                             f"tick the BDC NO instead, or close in parts.")
    if s["min_days_open"] is not None and s["min_days_open"] < 0:
        raise CloseError("Days open must be 0 or more.")
    if s["date_from"] and s["date_to"] and s["date_to"] < s["date_from"]:
        raise CloseError("To is before From.")
    return s


def spec_text(s: Dict[str, Any]) -> str:
    """One line: what was picked (Operations Log summary / payload)."""
    bits = []
    if s["allocation_numbers"]:
        a = s["allocation_numbers"]
        bits.append("BDC " + ", ".join(a[:4]) + (f" +{len(a) - 4}" if len(a) > 4 else ""))
    if s["ids"]:
        bits.append(f"{len(s['ids']):,} ticked line(s)")
    for k, lab in (("src_rdc", "SRC RDC"), ("st_cd", "store"), ("article", "article"), ("maj_cat", "MAJ_CAT")):
        if s[k]:
            v = s[k]
            bits.append(f"{lab} " + ", ".join(v[:4]) + (f" +{len(v) - 4}" if len(v) > 4 else ""))
    if s["alloc_type"]:
        bits.append(s["alloc_type"])
    if s["date_from"] or s["date_to"]:
        bits.append(f"BDC date {s['date_from'] or '…'} to {s['date_to'] or '…'}")
    if s["min_days_open"] is not None:
        bits.append(f"open ≥ {s['min_days_open']} day(s)")
    return " · ".join(bits)


def _in(col: str, vals: List[str], name: str, params: Dict[str, Any]) -> str:
    keys = []
    for i, v in enumerate(vals):
        params[f"{name}{i}"] = v
        keys.append(f":{name}{i}")
    return f"{col} IN ({', '.join(keys)})"


def _where(s: Dict[str, Any], params: Dict[str, Any], ids_tmp: Optional[str]) -> List[str]:
    picks = []
    if s["allocation_numbers"]:
        picks.append(_in(f"{_H}.ALLOCATION_NUMBER", s["allocation_numbers"], "bn", params))
    if ids_tmp:
        picks.append(f"{_H}.ID IN (SELECT id FROM {ids_tmp})")
    w = [f"{_H}.STATUS = 'OPEN'"]
    if picks:
        w.append("(" + " OR ".join(picks) + ")")
    narrow = 0
    if s["src_rdc"]:
        w.append(_in(src_rdc_sql(_H), s["src_rdc"], "sr", params)); narrow += 1
    if s["st_cd"]:
        w.append(_in(f"UPPER(ISNULL({_H}.ST_CD,''))", s["st_cd"], "st", params)); narrow += 1
    if s["article"]:
        w.append(_in(f"{_H}.ARTICLE_NUMBER", s["article"], "ar", params)); narrow += 1
    if s["maj_cat"]:
        w.append(_in(f"{_H}.MAJ_CAT", s["maj_cat"], "mc", params)); narrow += 1
    if s["alloc_type"]:
        w.append(f"(CASE WHEN ISNULL({_H}.ALLOC_TYPE,'') = '' THEN 'FRESH' ELSE UPPER({_H}.ALLOC_TYPE) END) = :at")
        params["at"] = s["alloc_type"]; narrow += 1
    if s["date_from"]:
        w.append(f"{_H}.BDC_DATE >= :df"); params["df"] = s["date_from"]; narrow += 1
    if s["date_to"]:
        w.append(f"{_H}.BDC_DATE < DATEADD(DAY, 1, CAST(:dt AS DATE))"); params["dt"] = s["date_to"]; narrow += 1
    if s["min_days_open"] is not None:
        w.append(f"DATEDIFF(DAY, {_H}.BDC_DATE, SYSDATETIME()) >= :md"); params["md"] = s["min_days_open"]; narrow += 1
    if not picks and not narrow:
        raise CloseError("Pick what to close: tick BDC NOs or lines, or give a filter "
                         "(SRC RDC, store, article, MAJ_CAT, BDC date, days open).")
    return w


def _load_ids(conn, ids: List[int]) -> Optional[str]:
    if not ids:
        return None
    tmp = "#bdc_close_ids"
    conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"))
    conn.execute(text(f"CREATE TABLE {tmp} (id BIGINT NOT NULL PRIMARY KEY)"))
    cur = conn.connection.cursor()
    try:
        try:
            cur.fast_executemany = True
        except Exception:
            pass
        cur.executemany(f"INSERT INTO {tmp} (id) VALUES (?)", [(i,) for i in ids])
    finally:
        cur.close()
    return tmp


_PICK = "#bdc_close_pick"


def _pick(conn, s: Dict[str, Any], scope_sql: str, lock: bool = False) -> int:
    """The OPEN lines the spec picks → #bdc_close_pick. Returns the count. `lock` (the close itself)
    U-locks the lines until commit, so a DO upload cannot confirm one between the read and the UPDATE."""
    has_type = G._has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE")
    ids_tmp = _load_ids(conn, s["ids"])
    params: Dict[str, Any] = {}
    s2 = dict(s) if has_type else {**s, "alloc_type": None}
    where = _where(s2, params, ids_tmp)
    typ = f"ISNULL({_H}.ALLOC_TYPE,'')" if has_type else "''"
    conn.execute(text(f"IF OBJECT_ID('tempdb..{_PICK}') IS NOT NULL DROP TABLE {_PICK}"))
    # made empty with no parameters first: a #temp made inside a parameterised call is gone when it returns
    conn.execute(text(f"""
        SELECT TOP 0 CAST({_H}.ID AS BIGINT) AS ID, {_H}.ALLOCATION_NUMBER, {src_rdc_sql(_H)} AS SRC, ISNULL({_H}.ST_CD,'') AS ST_CD,
               {_H}.ARTICLE_NUMBER, {_H}.MAJ_CAT, {typ} AS ALLOC_TYPE, {_H}.BDC_DATE, {_H}.BDC_QTY, {_H}.DO_RECEIVED
        INTO {_PICK} FROM {BDC_HISTORY_TABLE} {_H}"""))
    conn.execute(text(f"""
        INSERT INTO {_PICK}
        SELECT {_H}.ID, {_H}.ALLOCATION_NUMBER, {src_rdc_sql(_H)}, ISNULL({_H}.ST_CD,''),
               {_H}.ARTICLE_NUMBER, {_H}.MAJ_CAT, {typ}, {_H}.BDC_DATE, {_H}.BDC_QTY, {_H}.DO_RECEIVED
        FROM {BDC_HISTORY_TABLE} {_H}{' WITH (UPDLOCK, ROWLOCK)' if lock else ''}
        WHERE {' AND '.join(where)}{scope_sql}"""), params)
    if ids_tmp:
        conn.execute(text(f"DROP TABLE {ids_tmp}"))
    return int(conn.execute(text(f"SELECT COUNT(*) FROM {_PICK}")).scalar() or 0)


def _summary(conn) -> Dict[str, Any]:
    """What the picked lines are (from #bdc_close_pick) and the pending they free."""
    t = conn.execute(text(f"""
        SELECT COUNT(*), SUM(BDC_QTY - DO_RECEIVED), SUM(BDC_QTY),
               SUM(CASE WHEN DO_RECEIVED > 0 THEN 1 ELSE 0 END),
               COUNT(DISTINCT ST_CD), COUNT(DISTINCT ALLOCATION_NUMBER), COUNT(DISTINCT SRC),
               MIN(BDC_DATE), MAX(BDC_DATE), MAX(DATEDIFF(DAY, BDC_DATE, SYSDATETIME()))
        FROM {_PICK}""")).fetchone()
    by_bdc = [{
        "allocation_number": r[0], "src_rdc": r[1], "alloc_type": r[2] or "FRESH",
        "bdc_date": r[3].isoformat() if r[3] else None, "lines": int(r[4] or 0),
        "units": float(r[5] or 0), "stores": int(r[6] or 0), "part_do_lines": int(r[7] or 0),
        "days_open": int(r[8] or 0),
    } for r in conn.execute(text(f"""
        SELECT ALLOCATION_NUMBER, MAX(SRC), MAX(ALLOC_TYPE), MIN(BDC_DATE), COUNT(*),
               SUM(BDC_QTY - DO_RECEIVED), COUNT(DISTINCT ST_CD), SUM(CASE WHEN DO_RECEIVED > 0 THEN 1 ELSE 0 END),
               MAX(DATEDIFF(DAY, BDC_DATE, SYSDATETIME()))
        FROM {_PICK} GROUP BY ALLOCATION_NUMBER ORDER BY MIN(BDC_DATE), ALLOCATION_NUMBER""")).fetchall()]
    # the pending of these store × article keys that the next Generate BDC may send again
    # (the open-BDC lock is per store × article whatever the type, so FRESH, GRT, FA and CONS pending all go free)
    p = conn.execute(text(f"""
        SELECT COUNT(*), SUM(CASE WHEN x.pend > 0 THEN 1 ELSE 0 END), SUM(ISNULL(x.pend, 0)), SUM(ISNULL(x.n, 0)),
               SUM(ISNULL(x.grt, 0)), SUM(ISNULL(x.fa, 0)), SUM(ISNULL(x.cons, 0))
        FROM (SELECT DISTINCT SRC, ST_CD, ARTICLE_NUMBER FROM {_PICK}) k
        OUTER APPLY (SELECT SUM(P.PEND_QTY) AS pend, COUNT(*) AS n,
                            SUM(CASE WHEN UPPER(ISNULL(P.ALLOC_TYPE,'')) = 'GRT' THEN P.PEND_QTY ELSE 0 END) AS grt,
                            SUM(CASE WHEN UPPER(ISNULL(P.ALLOC_TYPE,'')) = 'FA' THEN P.PEND_QTY ELSE 0 END) AS fa,
                            SUM(CASE WHEN UPPER(ISNULL(P.ALLOC_TYPE,'')) = 'CONS' THEN P.PEND_QTY ELSE 0 END) AS cons
                     FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                     WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0 AND P.ARTICLE_NUMBER = k.ARTICLE_NUMBER
                       AND ISNULL(P.ST_CD,'') = k.ST_CD AND {src_rdc_sql('P')} = k.SRC) x""")).fetchone()
    keys = int(p[0] or 0)
    return {
        "lines": int(t[0] or 0), "units": float(t[1] or 0), "bdc_qty": float(t[2] or 0),
        "part_do_lines": int(t[3] or 0), "stores": int(t[4] or 0), "bdc_count": int(t[5] or 0),
        "src_count": int(t[6] or 0),
        "oldest_bdc_date": t[7].isoformat() if t[7] else None,
        "newest_bdc_date": t[8].isoformat() if t[8] else None,
        "max_days_open": int(t[9] or 0),
        "by_bdc": by_bdc,
        "keys": keys, "keys_with_pending": int(p[1] or 0), "keys_without_pending": keys - int(p[1] or 0),
        "pending_units": float(p[2] or 0), "pending_rows": int(p[3] or 0),
        "pending_grt_units": float(p[4] or 0), "pending_fa_units": float(p[5] or 0),
        "pending_cons_units": float(p[6] or 0),
        "pending_fresh_units": float(p[2] or 0) - float(p[4] or 0) - float(p[5] or 0) - float(p[6] or 0),
    }


def check(conn, s: Dict[str, Any], scope_sql: str = "") -> Dict[str, Any]:
    """Dry run: what a close of this pick would do. Writes nothing (temp tables only)."""
    P.ensure_bdc_history_table(conn)
    try:
        n = _pick(conn, s, scope_sql)
        out = _summary(conn) if n else {"lines": 0, "units": 0.0, "by_bdc": []}
    finally:
        conn.execute(text(f"IF OBJECT_ID('tempdb..{_PICK}') IS NOT NULL DROP TABLE {_PICK}"))
        try:
            conn.rollback()          # nothing was written; ends the read's transaction
        except Exception:
            pass
    return {"dry_run": True, "picked": spec_text(s), **out}


def close(eng, s: Dict[str, Any], remarks: Optional[str], username: Optional[str],
          scope_sql: str = "") -> Dict[str, Any]:
    """Close the picked OPEN lines. Raises CloseError / G.BdcBusy with a message for the user."""
    from app.services.sz1_approve_service import NoCommit, assert_txn_alive

    note = " ".join(str(remarks or "").split())
    if len(note) < MIN_REMARKS:
        raise CloseError("Remarks are needed — why these BDC lines are closed (saved on every line "
                         "and in the Operations Log).")
    note = note[:500]
    with eng.connect() as c:
        ensure_close_columns(c)
    with G._GenerateLock(eng):                      # never while a Generate BDC runs (and vice versa)
        with eng.connect() as conn:
            nc = NoCommit(conn)
            try:
                n = _pick(conn, s, scope_sql, lock=True)
                if not n:
                    raise CloseError("Nothing to close: no OPEN BDC line matches — closed already, "
                                     "covered by a DO, or outside your data scope.")
                summ = _summary(conn)
                conn.execute(text("IF OBJECT_ID('tempdb..#bdc_closed') IS NOT NULL DROP TABLE #bdc_closed"))
                conn.execute(text("CREATE TABLE #bdc_closed (id BIGINT NOT NULL PRIMARY KEY, "
                                  "st NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL)"))
                conn.execute(text(f"""
                    UPDATE H
                       SET H.STATUS = CASE WHEN H.DO_RECEIVED > 0 THEN 'CLOSED_PARTIAL' ELSE 'CANCELLED' END,
                           H.CLOSED_AT = SYSDATETIME(), H.CLOSED_BY = :by, H.CLOSE_NOTE = :note
                    OUTPUT INSERTED.ID, INSERTED.STATUS INTO #bdc_closed (id, st)
                    FROM {BDC_HISTORY_TABLE} H JOIN {_PICK} k ON k.ID = H.ID
                    WHERE H.STATUS = 'OPEN'"""), {"by": username, "note": note})
                closed = [(int(r[0]), str(r[1])) for r in conn.execute(text(
                    "SELECT id, st FROM #bdc_closed ORDER BY id")).fetchall()]
                assert_txn_alive(conn)
                bdcs = [b["allocation_number"] for b in summ["by_bdc"]]
                cancelled = sum(1 for _, st in closed if st == "CANCELLED")
                op_id = P.log_operation(
                    nc, op_type=OP_TYPE, op_key=(bdcs[0] if len(bdcs) == 1 else f"BDC-CLOSE {len(bdcs)} BDCs"),
                    payload={"closed": closed, "allocation_numbers": bdcs, "remarks": note,
                             "picked": spec_text(s),
                             "spec": {k: (str(v) if isinstance(v, _dt.date) else v) for k, v in s.items() if k != "ids"},
                             "ticked_lines": len(s["ids"]),
                             "units": summ["units"], "pending_units": summ["pending_units"]},
                    summary=(f"Closed {len(closed):,} open BDC line(s), {int(summ['units']):,} units — "
                             f"{', '.join(bdcs[:3])}{f' +{len(bdcs) - 3}' if len(bdcs) > 3 else ''}: {note}")[:500],
                    rows_affected=len(closed), qty_total=summ["units"], created_by=username)
                assert_txn_alive(conn)
                conn.execute(text(f"""
                    UPDATE H SET H.CLOSE_OP_ID = :op
                    FROM {BDC_HISTORY_TABLE} H JOIN #bdc_closed c ON c.id = H.ID"""), {"op": op_id})
                assert_txn_alive(conn)
                conn.execute(text(f"DROP TABLE {_PICK}"))
                conn.execute(text("DROP TABLE #bdc_closed"))
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
    logger.info(f"[bdc-close] op {op_id}: {len(closed)} line(s) closed by {username}: {spec_text(s)}")
    return {"dry_run": False, "op_id": op_id, "closed_lines": len(closed), "cancelled_lines": cancelled,
            "closed_partial_lines": len(closed) - cancelled, "picked": spec_text(s), "remarks": note, **summ}


# ─────────────────────────────────────────────────────────────────────────────
#  revert (Operations Log)
# ─────────────────────────────────────────────────────────────────────────────
def _closed_ids(payload: Dict) -> List[int]:
    return [int(x[0]) for x in (payload.get("closed") or []) if x and x[0] is not None]


def check_revert(conn, op: Dict) -> List[str]:
    """Why this close cannot be undone now (empty = it can)."""
    ids = _closed_ids(op.get("payload") or {})
    if not ids:
        return []
    if not has_close_cols(conn):
        return ["ARS_BDC_HISTORY has no close columns — nothing to undo."]
    tmp = P._bulk_load_ids(conn, ids)
    try:
        r = conn.execute(text(f"""
            SELECT (SELECT COUNT(*) FROM {tmp}) - COUNT(H.ID),
                   SUM(CASE WHEN ISNULL(H.CLOSE_OP_ID, 0) <> :op THEN 1 ELSE 0 END)
            FROM {BDC_HISTORY_TABLE} H JOIN {tmp} t ON t.id = H.ID"""), {"op": op["op_id"]}).fetchone()
        gone, changed = int(r[0] or 0), int(r[1] or 0)
        resent = conn.execute(text(f"""
            SELECT N.ALLOCATION_NUMBER, COUNT(*)
            FROM {BDC_HISTORY_TABLE} H JOIN {tmp} t ON t.id = H.ID
            JOIN {BDC_HISTORY_TABLE} N
              ON N.ARTICLE_NUMBER = H.ARTICLE_NUMBER AND ISNULL(N.ST_CD,'') = ISNULL(H.ST_CD,'')
             AND {src_rdc_sql('N')} = {src_rdc_sql('H')} AND N.ID <> H.ID AND N.ID > H.ID
            WHERE N.STATUS = 'OPEN'
            GROUP BY N.ALLOCATION_NUMBER ORDER BY N.ALLOCATION_NUMBER""")).fetchall()
    finally:
        P._drop_tmp(conn, tmp)
    errors = []
    if gone:
        errors.append(f"{gone:,} closed line(s) are no longer in BDC history (their BDC was reverted) — "
                      f"nothing to reopen for them.")
    if changed:
        errors.append(f"{changed:,} line(s) changed after this close (another close or a DO) — "
                      f"undo that first.")
    if resent:
        errors.append("These lines were sent again in a newer open BDC: "
                      + ", ".join(f"{b} ({n:,} line(s))" for b, n in resent)
                      + " — revert that BDC first (Operations Log), then this close.")
    return errors


def revert(conn, payload: Dict, op_id: int) -> Dict:
    """Reopen the lines this close closed (only those still carrying its CLOSE_OP_ID)."""
    ids = _closed_ids(payload)
    n = 0
    if ids:
        tmp = P._bulk_load_ids(conn, ids)
        try:
            n = int(conn.execute(text(f"""
                UPDATE H SET H.STATUS = 'OPEN', H.CLOSED_AT = NULL, H.CLOSED_BY = NULL,
                             H.CLOSE_NOTE = NULL, H.CLOSE_OP_ID = NULL
                FROM {BDC_HISTORY_TABLE} H JOIN {tmp} t ON t.id = H.ID
                WHERE H.CLOSE_OP_ID = :op"""), {"op": op_id}).rowcount or 0)
        finally:
            P._drop_tmp(conn, tmp)
    # pending untouched by a close or its undo → no MSA / grid re-sync needed
    return {"bdc_lines_reopened": n, "_skip_post_bootstrap": True}


def bdc_revert_blockers(conn, history_ids: List[int]) -> List[str]:
    """A BDC whose lines were closed on the Open BDC Report must not be reverted before that close:
    the revert would delete the closed lines and put back BDC_QTY stamps a newer BDC may have made."""
    if not history_ids or not has_close_cols(conn):
        return []
    tmp = P._bulk_load_ids(conn, history_ids)
    try:
        rows = conn.execute(text(f"""
            SELECT H.CLOSE_OP_ID, COUNT(*) FROM {BDC_HISTORY_TABLE} H JOIN {tmp} t ON t.id = H.ID
            WHERE H.CLOSE_OP_ID IS NOT NULL GROUP BY H.CLOSE_OP_ID ORDER BY H.CLOSE_OP_ID""")).fetchall()
    finally:
        P._drop_tmp(conn, tmp)
    return [f"{int(n):,} line(s) of this BDC were closed on the Open BDC Report (Operations Log #{int(o)}) — "
            f"revert that close first." for o, n in rows]
