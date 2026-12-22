"""
BIN2BIN ALC — Step 1C: the requirement (how many units each store in the list
still needs, per MAJ_CAT and per MAJ_CAT × SZ). Spec: blueprint §4.3.

Sources (REQ_SOURCE):
    ARS_DEMAND   computed now from the grid with 1SZ ALC Step 2's own SQL
                 (sz1_base_service.req_sql) — the same formula, run for THIS
                 cycle's stores and the MAJ_CAT × SZ pairs its bins hold:
                   MJ_MBQ    = round(MJ_DISP + MJ_SAL_PD × ALC_D)
                   REQ_MJ    = max(MJ_MBQ − MJ_STK, 0)
                   MJ_SZ_MBQ = round(MJ_DISP × share + MJ_SAL_PD × share × ALC_D)
                   REQ_SZ    = max(MJ_SZ_MBQ − MJ_SZ_STK, 0)
                 The grid's STK_TTL already includes open Pend ALC, so stock
                 approved from any module is never asked for twice.
    SZ1_BUILD    the latest 1SZ Step 2 build (ARS_SZ1_ST_MJ_SZ_REQ_BASE), joined to
                 this cycle's stores and pairs — fast, but only for the stores and
                 sizes 1SZ built.

Then REQ × REQ_MULTIPLIER_PCT, and rows below REQ_MIN_UNITS dropped.
The build reads the CURRENT store list (1A) and bin inventory (1B) and records
their ids; a pack refuses a requirement built for other ones (PK_CHAIN).
"""
from __future__ import annotations

import time
import traceback
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_jobs as J
from app.services import bba_schema as S
from app.services import bba_settings
from app.services import sz1_base_service as SZ1
from app.services.bba_engine import Control
from app.services.bba_keys import UNMAPPED
from app.services.bba_scope_service import chk

TEMPS = ("#bba_st", "#bba_key", "#g")


def current(kind: str, conn=None) -> Optional[Dict[str, Any]]:
    """The latest DONE build of a kind, or None."""
    def go(c):
        if not S.exists(c, S.BUILD):
            return None
        return J.one(c, f"SELECT TOP 1 * FROM {S.q(S.BUILD)} WHERE KIND = :k AND STATUS = 'DONE' ORDER BY BUILD_ID DESC",
                     {"k": kind})
    if conn is not None:
        return go(conn)
    with data_engine.connect() as c:
        return go(c)


def grid_changed_at(conn) -> Any:
    """When the grid last changed (table metadata — the usage DMV needs a server permission)."""
    return J.jsonable(conn.execute(text("SELECT modify_date FROM sys.tables WHERE name = :n"), {"n": S.GRID_MJ}).scalar())


def clean_params(params: Optional[Dict[str, Any]], settings: Dict[str, Any]) -> Dict[str, Any]:
    p = {"source": settings["REQ_SOURCE"], "min_units": settings["REQ_MIN_UNITS"],
         "multiplier_pct": settings["REQ_MULTIPLIER_PCT"]}
    for k, v in (params or {}).items():
        if k not in p:
            raise ValueError(f"Unknown requirement option {k}")
        if v not in (None, ""):
            p[k] = v
    p["source"] = str(p["source"]).upper()
    if p["source"] not in bba_settings.CHOICES["REQ_SOURCE"]:
        raise ValueError(f"Source must be one of {', '.join(bba_settings.CHOICES['REQ_SOURCE'])}")
    p["min_units"] = max(1, int(float(p["min_units"])))
    p["multiplier_pct"] = float(p["multiplier_pct"])
    if not 1 <= p["multiplier_pct"] <= 500:
        raise ValueError("Requirement × % must be between 1 and 500")
    return p


def _stage(conn, p: Dict[str, Any], scope_id: int, inv_id: int) -> None:
    """#bba_st (the included scope stores), #bba_key (the bins' pairs), #g (the grid rows).
    Ids are inlined as integers, never bound: a `SELECT … INTO #temp` run with
    bind parameters goes through sp_executesql and its temp table dies with it."""
    J.drop_temps(conn, *TEMPS)
    conn.execute(text(f"""
        SELECT CAST(ST_CD AS NVARCHAR(20)) COLLATE DATABASE_DEFAULT AS ST_CD, ST_NM, RDC
          INTO #bba_st FROM {S.q(S.SCOPE_STORE)} WHERE BUILD_ID = {int(scope_id)} AND INCLUDED = 1"""))
    conn.execute(text("CREATE UNIQUE CLUSTERED INDEX IX ON #bba_st (ST_CD)"))
    conn.execute(text(f"""
        SELECT DISTINCT CAST(s.MAJ_CAT AS NVARCHAR(200)) COLLATE DATABASE_DEFAULT AS MAJ_CAT,
                        CAST(s.SZ AS NVARCHAR(50)) COLLATE DATABASE_DEFAULT AS SZ
          INTO #bba_key
          FROM {S.q(S.BIN_STOCK)} s JOIN {S.q(S.BIN)} b ON b.BUILD_ID = s.BUILD_ID AND b.BIN = s.BIN
         WHERE s.BUILD_ID = {int(inv_id)} AND b.INCLUDED = 1 AND s.MAJ_CAT <> '{UNMAPPED}'"""))
    mult = p["multiplier_pct"] / 100.0
    if p["source"] == "ARS_DEMAND":
        sql = SZ1.req_sql(f"""
            SELECT RDC, ST_CD, MAJ_CAT, SZ, SEG, DIV, SUB_DIV, SSN, CONT_PCT_SZ, CONT_SRC, ACS_D, MJ_MBQ, MJ_STK, MJ_PEND,
                   MJ_SZ_MBQ, MJ_SZ_STK, MJ_SRT, MJ_SZ_SRT
              INTO #g FROM grid""",
            stores_body="SELECT ST_CD, ST_NM, RDC FROM #bba_st",
            combo_body="SELECT MAJ_CAT, SZ FROM #bba_key")
        conn.execute(text(sql))
    else:
        b = conn.execute(text(f"SELECT MAX(BUILD_ID) FROM {S.q(S.SZ1_REQ_BASE)}")).scalar()
        if b is None:
            raise ValueError("1SZ ALC has no Step 2 build to reuse — choose 'ARS demand (live grid)'.")
        p["sz1_build_id"] = int(b)
        conn.execute(text(f"""
            SELECT r.RDC, r.ST_CD, r.MAJ_CAT, r.SZ, r.SEG, r.DIV, r.SUB_DIV, r.SSN, r.CONT_PCT_SZ, r.CONT_SRC, r.ACS_D,
                   r.MJ_MBQ, r.MJ_STK, r.MJ_PEND, r.MJ_SZ_MBQ, r.MJ_SZ_STK, r.MJ_SRT, r.MJ_SZ_SRT
              INTO #g
              FROM {S.q(S.SZ1_REQ_BASE)} r
              JOIN #bba_st s ON s.ST_CD = r.ST_CD COLLATE DATABASE_DEFAULT
              JOIN #bba_key k ON k.MAJ_CAT = r.MAJ_CAT COLLATE DATABASE_DEFAULT AND k.SZ = r.SZ COLLATE DATABASE_DEFAULT
             WHERE r.BUILD_ID = {int(b)}"""))
    p["_mult"] = mult


def _req_expr(col: str, mult: float) -> str:
    return f"CAST(ROUND(ISNULL({col}, 0) * {mult!r}, 0) AS INT)"


def _summary(conn, p: Dict[str, Any]) -> Dict[str, Any]:
    mult, mn = p["_mult"], p["min_units"]
    rmj, rsz = _req_expr("MJ_SRT", mult), _req_expr("MJ_SZ_SRT", mult)
    t = J.one(conn, f"""
        SELECT (SELECT COUNT(*) FROM #bba_st) AS STORES,
               (SELECT COUNT(*) FROM #bba_key) AS KEYS_SZ,
               (SELECT COUNT(DISTINCT MAJ_CAT) FROM #bba_key) AS KEYS_MJ,
               (SELECT COUNT(*) FROM #g) AS GRID_ROWS,
               (SELECT SUM(R) FROM (SELECT MAX({rmj}) AS R FROM #g GROUP BY ST_CD, MAJ_CAT) x WHERE R >= {mn}) AS REQ_MJ,
               (SELECT SUM({rsz}) FROM #g WHERE {rsz} >= {mn}) AS REQ_SZ,
               (SELECT COUNT(*) FROM (SELECT ST_CD, MAJ_CAT FROM #g GROUP BY ST_CD, MAJ_CAT HAVING MAX({rmj}) >= {mn}) x) AS ROWS_MJ,
               (SELECT COUNT(*) FROM #g WHERE {rsz} >= {mn}) AS ROWS_SZ,
               (SELECT COUNT(DISTINCT ST_CD) FROM #g WHERE {rmj} >= {mn}) AS STORES_WITH_REQ,
               (SELECT COUNT(DISTINCT ST_CD) FROM #g WHERE CONT_SRC = 'NO_CURVE' AND {rmj} >= {mn}) AS STORES_NO_CURVE,
               (SELECT COUNT(*) FROM #bba_key k WHERE NOT EXISTS (SELECT 1 FROM {S.q(S.GRID_MJ)} m
                       WHERE m.MAJ_CAT = k.MAJ_CAT COLLATE DATABASE_DEFAULT)) AS KEYS_NOT_IN_GRID""") or {}
    by_cat = J.rows(conn, f"""SELECT TOP 40 MAJ_CAT, COUNT(DISTINCT ST_CD) AS STORES, SUM(R) AS REQ_MJ FROM (
                                 SELECT ST_CD, MAJ_CAT, MAX({rmj}) AS R FROM #g GROUP BY ST_CD, MAJ_CAT) x
                              WHERE R >= {mn} GROUP BY MAJ_CAT ORDER BY 3 DESC""")
    not_in_grid = [r["MAJ_CAT"] for r in J.rows(conn, f"""SELECT DISTINCT TOP 30 k.MAJ_CAT FROM #bba_key k WHERE NOT EXISTS (
                     SELECT 1 FROM {S.q(S.GRID_MJ)} m WHERE m.MAJ_CAT = k.MAJ_CAT COLLATE DATABASE_DEFAULT)""")]
    return {"totals": {k: J.jsonable(v) for k, v in t.items()}, "by_category": by_cat, "not_in_grid": not_in_grid}


def _checks(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    t, out = summary["totals"], []
    if not t.get("ROWS_MJ"):
        out.append(chk("RQ_EMPTY", "block", "No store needs anything the bins hold", 0, [],
                       "Check the store list and inventory, or the grid."))
    if t.get("KEYS_NOT_IN_GRID"):
        out.append(chk("RQ_NOT_IN_GRID", "warn", "Bin categories the grid does not know (spelled differently?) — "
                       "no store can ask for them", t["KEYS_NOT_IN_GRID"], summary.get("not_in_grid", []), None))
    if t.get("STORES_NO_CURVE"):
        out.append(chk("RQ_NO_CURVE", "warn", "Stores with category need but no size curve — only a MAJ_CAT match can "
                       "serve them", t["STORES_NO_CURVE"], [], None))
    zero = (t.get("STORES") or 0) - (t.get("STORES_WITH_REQ") or 0)
    if zero > 0:
        out.append(chk("RQ_ZERO_STORES", "note", "Stores in the list that need nothing the bins hold", zero, [], None))
    return out


def preview(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts on temp tables only — writes nothing. Needs a current store list and inventory."""
    settings = bba_settings.get_all_safe()
    p = clean_params(params, settings)
    t0 = time.perf_counter()
    with data_engine.connect() as conn:
        sc, inv = current("SCOPE", conn), current("INV", conn)
        if not sc or not inv:
            raise ValueError("Build the store list (A) and the bin inventory (B) first.")
        _stage(conn, p, sc["BUILD_ID"], inv["BUILD_ID"])
        summary = _summary(conn, p)
        mult, mn = p["_mult"], p["min_units"]
        sample = J.rows(conn, f"""SELECT TOP 300 ST_CD, MAJ_CAT, SZ, MJ_MBQ, MJ_STK, {_req_expr('MJ_SRT', mult)} AS REQ_MJ,
                                         MJ_SZ_MBQ, MJ_SZ_STK, {_req_expr('MJ_SZ_SRT', mult)} AS REQ_SZ, CONT_PCT_SZ, CONT_SRC
                                    FROM #g WHERE {_req_expr('MJ_SRT', mult)} >= {mn}
                                   ORDER BY {_req_expr('MJ_SZ_SRT', mult)} DESC, ST_CD, MAJ_CAT, SZ""")
    p.pop("_mult", None)
    return {"params": p, "scope_id": sc["BUILD_ID"], "inv_id": inv["BUILD_ID"], "summary": summary,
            "checks": _checks(summary), "rows": sample, "seconds": round(time.perf_counter() - t0, 1)}


def start_build(params: Optional[Dict[str, Any]], user: Optional[str]) -> int:
    S.ensure_tables()
    settings = bba_settings.get_all()
    p = clean_params(params, settings)
    sc, inv = current("SCOPE"), current("INV")
    if not sc or not inv:
        raise ValueError("Build the store list (A) and the bin inventory (B) first.")
    control = Control()
    with J.job_slot():
        with data_engine.begin() as conn:
            build_id = conn.execute(text(f"""
                INSERT INTO {S.q(S.BUILD)} (KIND, STATUS, SOURCE, SCOPE_ID, INV_ID, PARAMS_JSON, PROGRESS, PROGRESS_PCT, CREATED_BY)
                OUTPUT INSERTED.BUILD_ID VALUES ('REQ', 'RUNNING', :src, :s, :i, :p, 'Starting', 0, :by)"""),
                {"src": p["source"], "s": sc["BUILD_ID"], "i": inv["BUILD_ID"], "p": J.dumps(p), "by": user}).scalar()
        J.start_job("REQ", build_id, _run_build, (build_id, p, sc["BUILD_ID"], inv["BUILD_ID"], control), control)
    return build_id


def _run_build(build_id: int, p: Dict[str, Any], scope_id: int, inv_id: int, control: Control) -> None:
    t0 = time.perf_counter()
    try:
        with data_engine.connect() as conn:
            trans = conn.begin()
            try:
                J.update_build(build_id, PROGRESS="Computing the requirement from the grid", PROGRESS_PCT=10)
                grid_at = grid_changed_at(conn)
                _stage(conn, p, scope_id, inv_id)
                if control.cancel.is_set():
                    raise InterruptedError()
                J.update_build(build_id, PROGRESS="Writing", PROGRESS_PCT=60)
                mult, mn = p["_mult"], p["min_units"]
                rmj, rsz = _req_expr("MJ_SRT", mult), _req_expr("MJ_SZ_SRT", mult)
                conn.execute(text(f"""
                    INSERT INTO {S.q(S.REQ_MJ)} (BUILD_ID, ST_CD, MAJ_CAT, RDC, SEG, DIV, SUB_DIV, SSN, ACS_D, MJ_MBQ, MJ_STK,
                                                MJ_PEND, REQ_MJ)
                    SELECT :b, ST_CD, MAJ_CAT, MIN(RDC), MIN(SEG), MIN(DIV), MIN(SUB_DIV), MIN(SSN), MAX(ACS_D), MAX(MJ_MBQ),
                           MAX(MJ_STK), MAX(MJ_PEND), MAX({rmj})
                      FROM #g GROUP BY ST_CD, MAJ_CAT HAVING MAX({rmj}) >= {mn}"""), {"b": build_id})
                conn.execute(text(f"""
                    INSERT INTO {S.q(S.REQ_SZ)} (BUILD_ID, ST_CD, MAJ_CAT, SZ, RDC, CONT_PCT_SZ, CONT_SRC, MJ_SZ_MBQ, MJ_SZ_STK, REQ_SZ)
                    SELECT :b, ST_CD, MAJ_CAT, SZ, RDC, CONT_PCT_SZ, CONT_SRC, MJ_SZ_MBQ, MJ_SZ_STK, {rsz}
                      FROM #g WHERE {rsz} >= {mn}"""), {"b": build_id})
                J.update_build(build_id, PROGRESS="Checking", PROGRESS_PCT=85)
                summary = _summary(conn, p)
                checks = _checks(summary)
                # RQ_FORMULA (must pass): every stored row = max(MBQ − STK, 0) × multiplier, rounded
                bad = conn.execute(text(f"""
                    SELECT (SELECT COUNT(*) FROM {S.q(S.REQ_MJ)} WHERE BUILD_ID = :b AND
                               REQ_MJ <> CAST(ROUND(CASE WHEN ISNULL(MJ_MBQ, 0) - ISNULL(MJ_STK, 0) > 0
                                                         THEN ISNULL(MJ_MBQ, 0) - ISNULL(MJ_STK, 0) ELSE 0 END * {mult!r}, 0) AS INT))
                         + (SELECT COUNT(*) FROM {S.q(S.REQ_SZ)} WHERE BUILD_ID = :b AND
                               REQ_SZ <> CAST(ROUND(CASE WHEN ISNULL(MJ_SZ_MBQ, 0) - ISNULL(MJ_SZ_STK, 0) > 0
                                                         THEN ISNULL(MJ_SZ_MBQ, 0) - ISNULL(MJ_SZ_STK, 0) ELSE 0 END * {mult!r}, 0) AS INT))"""),
                    {"b": build_id}).scalar()
                if bad:
                    checks.append(chk("RQ_FORMULA", "block", "Stored requirement rows do not match max(MBQ − STK, 0)", bad, [],
                                      "Report this — nothing was saved."))
                blocked = [c for c in checks if c["level"] == "block"]
                if blocked:
                    trans.rollback()
                    J.update_build(build_id, STATUS="FAILED", CHECKS_JSON=J.dumps(checks), SUMMARY_JSON=J.dumps(summary),
                                   ERROR="; ".join(c["title"] for c in blocked), PROGRESS="Blocked by a check — nothing saved",
                                   PROGRESS_PCT=100, FINISHED_AT=J.NOW, SECONDS=round(time.perf_counter() - t0, 1))
                    return
                trans.commit()
            except BaseException:
                if trans.is_active:
                    trans.rollback()
                raise
            finally:
                if not conn.closed:
                    with conn.begin():
                        J.drop_temps(conn, *TEMPS)
        p.pop("_mult", None)
        J.update_build(build_id, STATUS="DONE", CHECKS_JSON=J.dumps(checks), SUMMARY_JSON=J.dumps(summary),
                       SRC_JSON=J.dumps({"grid_changed_at": grid_at, "sz1_build_id": p.get("sz1_build_id")}),
                       PARAMS_JSON=J.dumps(p), ROW_COUNT=summary["totals"].get("ROWS_MJ") or 0,
                       PROGRESS="Done", PROGRESS_PCT=100, FINISHED_AT=J.NOW, SECONDS=round(time.perf_counter() - t0, 1))
    except InterruptedError:
        J.update_build(build_id, STATUS="CANCELLED", PROGRESS="Cancelled — nothing saved", FINISHED_AT=J.NOW)
    except Exception as e:  # noqa: BLE001
        logger.error(f"[bba] requirement build {build_id} failed: {e}\n{traceback.format_exc()}")
        J.update_build(build_id, STATUS="FAILED", ERROR=str(e)[:4000], PROGRESS="Failed — nothing saved", FINISHED_AT=J.NOW,
                       SECONDS=round(time.perf_counter() - t0, 1))


def rows(build_id: int, level: str = "MJ", search: Optional[str] = None, top: int = 500,
         scope_sql: str = "") -> List[Dict[str, Any]]:
    """scope_sql = the reader's data scope (rls_scope.Scope.sql on ST_CD / MAJ_CAT)."""
    table = S.REQ_SZ if level.upper() == "SZ" else S.REQ_MJ
    order = "REQ_SZ DESC" if table == S.REQ_SZ else "REQ_MJ DESC"
    where, prm = ["BUILD_ID = :b" + scope_sql], {"b": build_id}
    if search:
        where.append("(ST_CD LIKE :s OR MAJ_CAT LIKE :s)")
        prm["s"] = f"%{search.strip()}%"
    with data_engine.connect() as conn:
        return J.rows(conn, f"SELECT TOP ({int(top)}) * FROM {S.q(table)} WHERE {' AND '.join(where)} ORDER BY {order}, ST_CD, MAJ_CAT", prm)
