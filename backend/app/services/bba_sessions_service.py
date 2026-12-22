"""
BIN2BIN ALC — Step 4: review a session. Spec: blueprint §8.

    list / one      every run, its choices, totals, checks
    aligned         one row per bin sent (store, units, CONT %, excess, pass); a bin's article rows
    unaligned       bins that stayed, and why
    stores / categories / passes / RDC pairs   from the session summary (dry runs have them too)
    log             the eligibility log, by bin or store
    why             one bin: contents, what happened at each pass, the store that took its demand
    export          CSV of aligned rows, unaligned bins, the log, stores, categories
    delete          an unapproved session, all its rows, in one transaction (type DELETE)
"""
from __future__ import annotations

import csv
import io
from typing import Any, Dict, Iterator, List, Optional

from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_jobs as J
from app.services import bba_schema as S


def _ready(conn) -> bool:
    return S.exists(conn, S.SESSION)


def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    with data_engine.connect() as conn:
        if not _ready(conn):
            return []
        J.heal_interrupted()
        out = J.rows(conn, f"""
            SELECT TOP ({int(limit)}) SESSION_ID, PACK_ID, STATUS, IS_DRY_RUN, IS_PARTIAL, WAREHOUSE_RULE, SETTINGS_JSON,
                   BINS_TOTAL, BINS_ALIGNED, QTY_TOTAL, QTY_ALIGNED, QTY_EXCESS, EXCESS_PCT, STORES_TOTAL, STORES_SERVED,
                   CROSS_RDC_BINS, CHECKS_PASSED, NOTE, CREATED_BY, CREATED_AT, FINISHED_AT, PROGRESS_PCT
              FROM {S.q(S.SESSION)} ORDER BY SESSION_ID DESC""")
    for r in out:
        st = J.loads(r.pop("SETTINGS_JSON"), {}) or {}
        r.update(STRATEGY=st.get("STRATEGY"), ALLOC_LEVEL=st.get("ALLOC_LEVEL"), THRESHOLD_PATTERN=st.get("THRESHOLD_PATTERN"),
                 THRESHOLD_START=st.get("THRESHOLD_START"), THRESHOLD_MIN=st.get("THRESHOLD_MIN"))
        r["ALIGNED_PCT"] = round(r["BINS_ALIGNED"] * 100.0 / r["BINS_TOTAL"], 2) if r.get("BINS_TOTAL") else None
    return out


def get(sid: int) -> Dict[str, Any]:
    with data_engine.connect() as conn:
        r = J.one(conn, f"SELECT * FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s", {"s": sid})
        if not r:
            raise ValueError(f"Session {sid} not found")
        pack = J.one(conn, f"""SELECT BUILD_ID, SCOPE_ID, INV_ID, REQ_ID, STARTED_AT, CREATED_BY FROM {S.q(S.BUILD)}
                               WHERE BUILD_ID = :p""", {"p": r["PACK_ID"]})
    for k in ("SETTINGS_JSON", "CHECKS_JSON", "SUMMARY_JSON", "TIMINGS_JSON", "PROGRESS"):
        r[k.replace("_JSON", "")] = J.loads(r.pop(k), {} if k != "CHECKS_JSON" else [])
    summary = r.get("SUMMARY") or {}
    r["SUMMARY_HEAD"] = {k: summary.get(k) for k in ("passes", "by_reason", "rdc_pairs", "totals", "thresholds", "phases",
                                                      "log_capped")}
    r.pop("SUMMARY", None)
    r["pack"] = pack
    r["exportable"] = not r["IS_DRY_RUN"] and bool(r.get("CHECKS_PASSED")) and r["STATUS"] in ("PARKED", "STOPPED", "APPROVED")
    return r


def _summary(sid: int) -> Dict[str, Any]:
    with data_engine.connect() as conn:
        s = conn.execute(text(f"SELECT SUMMARY_JSON FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid}).scalar()
    return J.loads(s, {}) or {}


def stores(sid: int) -> List[Dict[str, Any]]:
    return _summary(sid).get("stores", [])


def categories(sid: int) -> List[Dict[str, Any]]:
    return _summary(sid).get("categories", [])


def aligned_bins(sid: int, search: Optional[str] = None, store: Optional[str] = None, phase: Optional[str] = None,
                 cross_only: bool = False, top: int = 1000, scope_sql: str = "") -> Dict[str, Any]:
    """scope_sql = the reader's data scope on ST_CD / MAJ_CAT: a bin shows the articles in it."""
    where, prm = ["SESSION_ID = :s" + scope_sql], {"s": sid}
    if search:
        where.append("(BIN LIKE :q OR ST_CD LIKE :q OR ST_NM LIKE :q OR MAJ_CAT LIKE :q)")
        prm["q"] = f"%{search.strip()}%"
    if store:
        where.append("ST_CD = :st")
        prm["st"] = store.strip().upper()
    if phase:
        where.append("PHASE = :ph")
        prm["ph"] = phase.strip().upper()
    if cross_only:
        where.append("CROSS_RDC = 1")
    sql_where = " AND ".join(where)
    with data_engine.connect() as conn:
        total = conn.execute(text(f"SELECT COUNT(DISTINCT BIN) FROM {S.q(S.ALIGNED)} WHERE {sql_where}"), prm).scalar()
        out = J.rows(conn, f"""
            SELECT TOP ({int(top)}) BIN, MIN(BIN_RDC) AS BIN_RDC, MIN(ST_CD) AS ST_CD, MIN(ST_NM) AS ST_NM, MIN(ST_RDC) AS ST_RDC,
                   SUM(QTY) AS UNITS, SUM(REQ_CONSUMED) AS REQ_CONSUMED, SUM(EXCESS) AS EXCESS, MIN(CONT_PERCENT) AS CONT_PERCENT,
                   MIN(THRESHOLD_USED) AS THRESHOLD_USED, MIN(PHASE) AS PHASE, MIN(PASS_NO) AS PASS_NO,
                   MIN(ALIGN_SEQ) AS ALIGN_SEQ, COUNT(*) AS ARTICLES, COUNT(DISTINCT MAJ_CAT) AS CATEGORIES,
                   MAX(CAST(CROSS_RDC AS INT)) AS CROSS_RDC
              FROM {S.q(S.ALIGNED)} WHERE {sql_where} GROUP BY BIN ORDER BY MIN(ALIGN_SEQ)""", prm)
    return {"total": total, "rows": out}


def bin_rows(sid: int, bin_code: str, scope_sql: str = "") -> List[Dict[str, Any]]:
    with data_engine.connect() as conn:
        return J.rows(conn, f"""SELECT ART, MAJ_CAT, SZ, SSN, ALLOC_KEY, QTY, REQ_ORIGINAL, REV_REQ, MIN_BIN_QTY_OR_REV_QTY,
                                       REQ_CONSUMED, EXCESS, REQ_AFTER, CONT_PERCENT, THRESHOLD_USED, PHASE
                                  FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = :s AND BIN = :b{scope_sql} ORDER BY ART""",
                      {"s": sid, "b": bin_code})


def unaligned(sid: int, reason: Optional[str] = None, search: Optional[str] = None, top: int = 1000) -> Dict[str, Any]:
    where, prm = ["SESSION_ID = :s"], {"s": sid}
    if reason:
        where.append("REASON = :r")
        prm["r"] = reason.strip().upper()
    if search:
        where.append("(BIN LIKE :q OR BEST_ST_CD LIKE :q)")
        prm["q"] = f"%{search.strip()}%"
    with data_engine.connect() as conn:
        total = conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.UNALIGNED)} WHERE {' AND '.join(where)}"), prm).scalar()
        out = J.rows(conn, f"SELECT TOP ({int(top)}) * FROM {S.q(S.UNALIGNED)} WHERE {' AND '.join(where)} ORDER BY QTY DESC, BIN", prm)
    for r in out:
        r.pop("SESSION_ID", None)
    return {"total": total, "rows": out}


def log(sid: int, bin_code: Optional[str] = None, store: Optional[str] = None, top: int = 1000,
        scope_sql: str = "") -> Dict[str, Any]:
    """scope_sql = the reader's store scope on ST_CD (a log row has no category)."""
    where, prm = ["SESSION_ID = :s" + scope_sql], {"s": sid}
    if bin_code:
        where.append("BIN = :b")
        prm["b"] = bin_code.strip().upper()
    if store:
        where.append("ST_CD = :st")
        prm["st"] = store.strip().upper()
    with data_engine.connect() as conn:
        total = conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.ELIG_LOG)} WHERE {' AND '.join(where)}"), prm).scalar()
        out = J.rows(conn, f"SELECT TOP ({int(top)}) * FROM {S.q(S.ELIG_LOG)} WHERE {' AND '.join(where)} ORDER BY LOG_SEQ", prm)
    for r in out:
        r.pop("SESSION_ID", None)
    return {"total": total, "rows": out}


def why_bin(sid: int, bin_code: str) -> Dict[str, Any]:
    """One bin's story: what it holds, where it went (or why it stayed), each pass's best candidates."""
    bin_code = bin_code.strip().upper()
    with data_engine.connect() as conn:
        s = J.one(conn, f"""SELECT s.SESSION_ID, s.STATUS, b.INV_ID FROM {S.q(S.SESSION)} s
                              JOIN {S.q(S.BUILD)} b ON b.BUILD_ID = s.PACK_ID WHERE s.SESSION_ID = :s""", {"s": sid})
        if not s:
            raise ValueError(f"Session {sid} not found")
        contents = J.rows(conn, f"""SELECT ART, MAJ_CAT, SZ, SSN, QTY, MAPPED FROM {S.q(S.BIN_STOCK)}
                                     WHERE BUILD_ID = :i AND BIN = :b ORDER BY MAJ_CAT, SZ, ART""", {"i": s["INV_ID"], "b": bin_code})
        sent = J.rows(conn, f"""SELECT TOP 1 ST_CD, ST_NM, ST_RDC, CONT_PERCENT, THRESHOLD_USED, PHASE, PASS_NO, ALIGN_SEQ,
                                       TOTAL_QTY_BIN_WISE, TOTAL_MIN_BIN_REV_QTY_BIN_WISE
                                  FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = :s AND BIN = :b""", {"s": sid, "b": bin_code})
        stayed = J.one(conn, f"SELECT * FROM {S.q(S.UNALIGNED)} WHERE SESSION_ID = :s AND BIN = :b", {"s": sid, "b": bin_code})
        logs = J.rows(conn, f"""SELECT PHASE, PASS_NO, THRESHOLD, ST_CD, RANK_NO, POTENTIAL_QTY, TOTAL_BIN_QTY, CONT_PCT,
                                       IS_ELIGIBLE, IS_CHOSEN FROM {S.q(S.ELIG_LOG)}
                                 WHERE SESSION_ID = :s AND BIN = :b ORDER BY PASS_NO, RANK_NO""", {"s": sid, "b": bin_code})
        takers = []
        if stayed and stayed.get("CEILING_ST_CD"):
            # who took the ceiling store's demand for this bin's categories, before this bin's turn
            takers = J.rows(conn, f"""
                SELECT TOP 10 a.BIN, a.ALIGN_SEQ, a.MAJ_CAT, SUM(a.REQ_CONSUMED) AS REQ_CONSUMED
                  FROM {S.q(S.ALIGNED)} a
                 WHERE a.SESSION_ID = :s AND a.ST_CD = :st
                   AND a.MAJ_CAT IN (SELECT MAJ_CAT FROM {S.q(S.BIN_STOCK)} WHERE BUILD_ID = :i AND BIN = :b)
                 GROUP BY a.BIN, a.ALIGN_SEQ, a.MAJ_CAT HAVING SUM(a.REQ_CONSUMED) > 0
                 ORDER BY a.ALIGN_SEQ""", {"s": sid, "st": stayed["CEILING_ST_CD"], "i": s["INV_ID"], "b": bin_code})
    passes: Dict[int, Dict[str, Any]] = {}
    for r in logs:
        p = passes.setdefault(r["PASS_NO"], {"PASS_NO": r["PASS_NO"], "PHASE": r["PHASE"], "THRESHOLD": r["THRESHOLD"], "candidates": []})
        p["candidates"].append(r)
    return {"bin": bin_code, "total": sum(int(c["QTY"] or 0) for c in contents), "contents": contents,
            "sent": sent[0] if sent else None, "stayed": stayed, "passes": list(passes.values()), "takers": takers}


# ── export ──────────────────────────────────────────────────────────────────
EXPORTS = {
    "aligned": (S.ALIGNED, "ALIGN_SEQ, BIN, ART"),
    "unaligned": (S.UNALIGNED, "QTY DESC, BIN"),
    "log": (S.ELIG_LOG, "LOG_SEQ"),
}


def export_csv(sid: int, what: str, scope=None) -> tuple:
    """(file name, a generator of CSV text). Stored tables stream from the DB;
    stores / categories come from the session summary."""
    if what in ("stores", "categories"):
        rows = stores(sid) if what == "stores" else categories(sid)
        if scope is not None:                    # the reader's data scope (rls_scope.Scope)
            rows = scope.filter_rows(rows, "ST_CD" if what == "stores" else None, "MAJ_CAT")

        def gen_mem() -> Iterator[str]:
            buf = io.StringIO()
            if rows:
                w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            yield "﻿" + buf.getvalue()
        return f"BIN2BIN_session{sid}_{what}.csv", gen_mem()
    if what not in EXPORTS:
        raise ValueError(f"Export must be one of aligned, unaligned, log, stores, categories")
    table, order = EXPORTS[what]
    # aligned rows carry a store and a category, log rows a store; an unaligned bin has
    # neither (warehouse stock) and is not limited
    sc = "" if scope is None or what == "unaligned" else \
        scope.sql(store_col="ST_CD", product_col="MAJ_CAT" if what == "aligned" else None)

    def gen() -> Iterator[str]:
        with data_engine.connect() as conn:
            res = conn.execution_options(stream_results=True).execute(
                text(f"SELECT * FROM {S.q(table)} WHERE SESSION_ID = :s{sc} ORDER BY {order}"), {"s": sid})
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(list(res.keys()))
            yield "﻿" + buf.getvalue()
            while True:
                chunk = res.fetchmany(5000)
                if not chunk:
                    break
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerows([[J.jsonable(v) for v in r] for r in chunk])
                yield buf.getvalue()
    return f"BIN2BIN_session{sid}_{what}.csv", gen()


def delete(sid: int, user: Optional[str]) -> Dict[str, Any]:
    with data_engine.begin() as conn:
        st = conn.execute(text(f"SELECT STATUS FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid}).scalar()
        if st is None:
            raise ValueError(f"Session {sid} not found")
        if st in ("APPROVED", "RUNNING", "PAUSED"):
            raise ValueError(f"Session {sid} is {st} and cannot be deleted")
        if S.exists(conn, S.BIN_LOCK) and conn.execute(text(
                f"SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s AND STATUS = 'ACTIVE'"), {"s": sid}).scalar():
            raise ValueError(f"Session {sid} still holds active bin locks — revert it or release them first")
        n = {}
        for t in (S.ALIGNED, S.UNALIGNED, S.ELIG_LOG):
            n[t] = conn.execute(text(f"DELETE FROM {S.q(t)} WHERE SESSION_ID = :s"), {"s": sid}).rowcount
        conn.execute(text(f"DELETE FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid})
    return {"session_id": sid, "deleted_rows": n, "by": user}
