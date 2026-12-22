"""
BIN2BIN ALC — Step 5: approve a parked session into Pending Allocation and lock
its bins, so the rest of ARS sees the stock as gone and no bin is sent twice.
Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §9 → frontend/public/docs/manual/bin2bin_alc.md §J.

    recheck(sid, exclude)        READ ONLY. The AP_* checks against live data. Blocks refuse
                                 the approve; warnings and notes do not.
    approve(sid, exclude, user)  ONE transaction: re-check (after locking the session) →
                                 ARS_PEND_ALC rows (SESSION_ID 'BBA-<sid>', SOURCE / ALLOC_MODE
                                 'BIN2BIN', ALLOC_TYPE = RELEASE_ALLOC_TYPE, SRC_RDC = the bin's
                                 RDC, RDC = the store's own) → +1 MSA / grid delta (Pend ALC's
                                 own apply_pend_alc_delta, as 1SZ ALC) → operation APPROVE_BBA
                                 in the Pend ALC log → one ACTIVE ARS_BBA_BIN_LOCK per bin →
                                 session APPROVED. Any error: nothing is saved.
    revert(sid, user)            through Pend ALC's revert dispatcher (op APPROVE_BBA), so it
                                 works from here and from Pend ALC › Operations Log alike.
                                 Refused once BDC / DO touched a row or a bin was dispatched.
    discard(sid, user)           PARKED → DISCARDED (rows kept for audit).
    locks / release_lock / auto_release   the lock life: ACTIVE → RELEASED (by hand, or on
                                 revert) · ACTIVE → DISPATCHED (a newer LQUA shows the bin empty).
    transfer_list(sid)           the warehouse's list: one line per bin, in walking order,
                                 plus the article lines for the STO.

Excluded bins ("approve without these bins"): neither posted nor locked; recorded on
the session (EXCLUDED_BINS_JSON) and stay free for a later cycle.

Why NoCommit (from sz1_approve_service): Pend ALC's apply_pend_alc_delta and
log_operation commit on the connection they are handed; approve must stay ONE
transaction, so they get a wrapper whose commit() does nothing.
"""
from __future__ import annotations

import csv
import io
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence

from loguru import logger
from sqlalchemy import exc as sa_exc
from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_inventory_service as INV
from app.services import bba_jobs as J
from app.services import bba_release as R
from app.services import bba_schema as S
from app.services import bba_settings
from app.services import sz1_base_service as SZ1
from app.services.bba_keys import UNMAPPED
from app.services.bba_scope_service import chk
from app.services.sz1_approve_service import NoCommit, assert_txn_alive  # noqa: F401 — pend_alc_service uses A.NoCommit

PEND_PREFIX = "BBA-"                 # ARS_PEND_ALC.SESSION_ID = 'BBA-' + BIN2BIN session id
PEND_SOURCE = "BIN2BIN"              # ARS_PEND_ALC.SOURCE      (NVARCHAR(20))
PEND_MODE = "BIN2BIN"                # ARS_PEND_ALC.ALLOC_MODE  (NVARCHAR(10))
OP_TYPE = "APPROVE_BBA"              # ARS_PEND_ALC_OPERATIONS.OP_TYPE (NVARCHAR(20))
PEND_TABLE = "ARS_PEND_ALC"
OPS_TABLE = "ARS_PEND_ALC_OPERATIONS"
MSA_TOTAL = "ARS_MSA_TOTAL"
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"
EXAMPLES = 50
SAMPLE_ROWS = 10_000                 # an LQUA table this small is a sample pull, not the warehouse (IV_SAMPLE)
# ARS_PEND_ALC column widths a BIN2BIN line must fit (PROD 2026-10-16, same as 1SZ)
PEND_WIDTHS = {"ARTICLE_NUMBER": 30, "MAJ_CAT": 50, "GEN_ART_NUMBER": 30, "CLR": 20, "ST_CD": 20, "SRC_RDC": 20}
# an aligned row that can become a Pend ALC line: a real, mapped article
POSTABLE = (f"(a.ART <> '' AND a.MAJ_CAT <> '{UNMAPPED}' AND TRY_CAST(a.ART AS BIGINT) IS NOT NULL AND a.QTY > 0)")
TEMPS = ("#ap_ex", "#ap_bin", "#ap_now", "#ap_now_a", "#ap_st", "#ap_key", "#ap_g", "#ar_lq")


# ═══════════════════════════════════════════════════════════════════════════
#  plumbing
# ═══════════════════════════════════════════════════════════════════════════
def pend_session_id(sid: int) -> str:
    return f"{PEND_PREFIX}{int(sid)}"


def _sid(v: Any) -> int:
    s = str(v or "").strip()
    if not s.isdigit() or not 0 < int(s) < 2_000_000_000:
        raise ValueError(f"'{v}' is not a BIN2BIN session id")
    return int(s)


def lock_session(conn, sid: int) -> Optional[Dict[str, Any]]:
    """Serialise approve / revert / discard of one session: U-lock its header row
    (also starts the transaction), then a transaction-owned applock — released by
    commit or rollback, so a failed call never leaves a lock on a pooled connection."""
    r = conn.execute(text(f"SELECT * FROM {S.q(S.SESSION)} WITH (UPDLOCK, HOLDLOCK) WHERE SESSION_ID = :s"),
                     {"s": int(sid)}).fetchone()
    res = conn.execute(text("""
        DECLARE @r INT;
        EXEC @r = sp_getapplock @Resource = :res, @LockMode = 'Exclusive',
                                @LockOwner = 'Transaction', @LockTimeout = 60000;
        SELECT @r;"""), {"res": f"bba_session:{int(sid)}"}).scalar()
    if res is None or int(res) < 0:
        raise RuntimeError(f"Session {sid} is being changed by someone else right now (lock {res}). Try again.")
    return dict(r._mapping) if r is not None else None


def _has_col(conn, table: str, col: str) -> bool:
    return conn.execute(text("SELECT COL_LENGTH(:t, :c)"), {"t": f"dbo.{table}", "c": col}).scalar() is not None


def _msa_has_type(conn) -> bool:
    return _has_col(conn, MSA_TOTAL, "ALLOC_TYPE")


def _update_session(conn, sid: int, where_status: str, **cols) -> int:
    sets, params = J.set_clause(cols)
    return int(conn.execute(text(f"UPDATE {S.q(S.SESSION)} SET {sets} WHERE SESSION_ID = :sid AND STATUS = :ws"),
                            {**params, "sid": int(sid), "ws": where_status}).rowcount or 0)


def _db_now(conn) -> str:
    return conn.execute(text("SELECT CONVERT(NVARCHAR(19), SYSDATETIME(), 120)")).scalar()


def _head(conn, sid: int) -> Dict[str, Any]:
    h = J.one(conn, f"""SELECT s.*, DATEDIFF(MINUTE, s.CREATED_AT, SYSDATETIME()) / 60.0 AS AGE_HRS,
                               p.SCOPE_ID, p.INV_ID, p.REQ_ID, p.STARTED_AT AS PACK_AT,
                               DATEDIFF(MINUTE, p.STARTED_AT, SYSDATETIME()) / 60.0 AS PACK_AGE_HRS
                          FROM {S.q(S.SESSION)} s LEFT JOIN {S.q(S.BUILD)} p ON p.BUILD_ID = s.PACK_ID
                         WHERE s.SESSION_ID = :s""", {"s": int(sid)})
    if not h:
        raise ValueError(f"Session {sid} not found")
    return h


def _build(conn, build_id: Optional[int]) -> Dict[str, Any]:
    if not build_id:
        return {}
    return J.one(conn, f"SELECT * FROM {S.q(S.BUILD)} WHERE BUILD_ID = :b", {"b": int(build_id)}) or {}


def _stage(conn, sid: int, inv_id: Optional[int], exclude: Sequence[str]) -> None:
    """#ap_ex (the bins left out) and #ap_bin (the session's other bins: RDC, LGPLA,
    store, units). Ids are inlined as integers: a `SELECT … INTO #temp` run with bind
    parameters goes through sp_executesql and its temp table dies with the call."""
    J.drop_temps(conn, *TEMPS)
    conn.execute(text("CREATE TABLE #ap_ex (BIN NVARCHAR(60) COLLATE DATABASE_DEFAULT NOT NULL PRIMARY KEY)"))
    if exclude:
        conn.execute(text("INSERT INTO #ap_ex (BIN) VALUES (:b)"), [{"b": b[:60]} for b in exclude])
    inv = int(inv_id or 0)
    conn.execute(text(f"""
        SELECT a.BIN, MIN(a.BIN_RDC) AS BIN_RDC,
               MIN(COALESCE(NULLIF(b.LGPLA, ''), SUBSTRING(a.BIN, LEN(a.BIN_RDC) + 2, 60))) AS LGPLA,
               MIN(a.ST_CD) AS ST_CD, SUM(a.QTY) AS QTY, COUNT(*) AS ROWS_N
          INTO #ap_bin
          FROM {S.q(S.ALIGNED)} a
          LEFT JOIN {S.q(S.BIN)} b ON b.BUILD_ID = {inv} AND b.BIN = a.BIN
         WHERE a.SESSION_ID = {int(sid)} AND NOT EXISTS (SELECT 1 FROM #ap_ex x WHERE x.BIN = a.BIN)
         GROUP BY a.BIN"""))
    conn.execute(text("CREATE UNIQUE CLUSTERED INDEX IX ON #ap_bin (BIN)"))


def _excludes(conn, sid: int, exclude: Any) -> List[str]:
    """The bins to leave out, each one checked to be a bin of the session."""
    bins = R.parse_bins(exclude)
    if not bins:
        return []
    have = {r[0] for r in conn.execute(text(f"SELECT DISTINCT BIN FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = :s"),
                                       {"s": int(sid)})}
    bad = R.unknown_bins(bins, have)
    if bad:
        raise ValueError(f"{len(bad)} bin(s) to leave out are not bins of session {sid}: "
                         + ", ".join(bad[:10]) + (" …" if len(bad) > 10 else ""))
    return bins


# ═══════════════════════════════════════════════════════════════════════════
#  the Pend ALC lines a session becomes (also the release preview)
# ═══════════════════════════════════════════════════════════════════════════
def _src_cte(sid: int) -> str:
    """CTE `src`: one row per SRC_RDC × ST_CD × ARTICLE_NUMBER of the session's
    remaining bins (#ap_bin), real mapped articles only (POSTABLE)."""
    return f"""
WITH src AS (
    SELECT a.BIN_RDC AS SRC_RDC, a.ST_CD, a.ART AS ARTICLE_NUMBER,
           MAX(a.MAJ_CAT) AS MAJ_CAT, MAX(a.GEN_ART_NUMBER) AS GEN_ART_NUMBER, MAX(a.CLR) AS CLR,
           MAX(a.ST_RDC) AS ST_RDC, CAST(SUM(a.QTY) AS FLOAT) AS ALLOC_QTY, COUNT(DISTINCT a.BIN) AS BINS
      FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN
     WHERE a.SESSION_ID = {int(sid)} AND {POSTABLE}
     GROUP BY a.BIN_RDC, a.ST_CD, a.ART
)"""


def _insert_sql(sid: int) -> str:
    """The approve INSERT. Bind :psid, :atype, :remark. RDC = the store's own warehouse
    (store master, else the session's ST_RDC, else the bin's); SRC_RDC = the bin's RDC,
    which MSA, BDC and DO key on (as 1SZ, 2026-10-14). Idempotent on the pending grain."""
    return _src_cte(sid) + f"""
INSERT INTO {PEND_TABLE}
    (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, GEN_ART_NUMBER, CLR,
     ALLOC_QTY, DO_QTY, ALLOC_MODE, SOURCE, ALLOC_TYPE, REMARKS)
SELECT :psid,
       COALESCE((SELECT TOP 1 SM.[RDC] FROM [{STORE_MASTER}] SM WHERE SM.[ST_CD] = src.ST_CD),
                NULLIF(src.ST_RDC, ''), src.SRC_RDC),
       src.SRC_RDC, src.ST_CD, src.ARTICLE_NUMBER, src.MAJ_CAT, src.GEN_ART_NUMBER, src.CLR,
       src.ALLOC_QTY, 0, '{PEND_MODE}', '{PEND_SOURCE}', :atype, :remark
  FROM src
 WHERE NOT EXISTS (
       SELECT 1 FROM {PEND_TABLE} P
        WHERE P.SESSION_ID = :psid
          AND COALESCE(NULLIF(P.SRC_RDC, ''), P.RDC) = src.SRC_RDC
          AND ISNULL(P.ST_CD, '') = ISNULL(src.ST_CD, '')
          AND P.ARTICLE_NUMBER = src.ARTICLE_NUMBER
          AND P.ALLOC_MODE = '{PEND_MODE}')"""


# ═══════════════════════════════════════════════════════════════════════════
#  AP_BIN_CHANGED — the session's bins against the latest LQUA
# ═══════════════════════════════════════════════════════════════════════════
def _bin_changes(conn, sid: int, inv: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    """Every remaining bin (#ap_bin) whose content in the latest LQUA pull differs from
    what the session sends. Only bins of RDCs the LQUA table holds are compared."""
    params = J.loads(inv.get("PARAMS_JSON"), {}) or {}
    src = J.loads(inv.get("SRC_JSON"), {}) or {}
    t = (params.get("lqua_table") if inv.get("SOURCE") == "SAP_LQUA" else None) or settings["INV_LQUA_TABLE"]
    out: Dict[str, Any] = {"checked": False, "table": t, "source": inv.get("SOURCE"), "pack_stamp": src.get("pulled_at"),
                           "now_stamp": None, "now_age_hrs": None, "changed": [], "by_reason": {}, "unchecked_bins": 0,
                           "why_not": None}
    if not S.exists(conn, t):
        out["why_not"] = f"the LQUA table {t} is not in Rep_Data"
        return out
    cols = set(S.columns(conn, t))
    miss = [c for c in ("WERKS", "LGTYP", "LGPLA", "MATNR", "VERME") if c not in cols]
    if miss:
        out["why_not"] = f"{t} lacks {', '.join(miss)}"
        return out
    rows_n = int(conn.execute(text(f"SELECT COUNT_BIG(*) FROM {S.q(t)} WITH (NOLOCK)")).scalar() or 0)
    stamp, age, run_id, kind = INV._stamp(conn, t, cols)
    out.update(now_stamp=stamp, now_age_hrs=age, now_run_id=run_id, stamp_kind=kind, rows=rows_n,
               same_pull=bool(stamp and stamp == src.get("pulled_at")))
    if rows_n <= SAMPLE_ROWS:
        out["why_not"] = f"{t} holds only {rows_n:,} quants — a sample pull, not the warehouse"
        return out
    mp = params.get("rdc_lgtyp") or bba_settings.rdc_lgtyp(settings["INV_RDC_LGTYP"])
    if isinstance(mp, str):
        mp = bba_settings.rdc_lgtyp(mp)
    pairs = " OR ".join(f"(UPPER(LTRIM(RTRIM(q.WERKS))) = {INV.lit(r)} AND UPPER(LTRIM(RTRIM(q.LGTYP))) IN ({INV._in(ts)}))"
                        for r, ts in mp.items())
    if not pairs:
        out["why_not"] = "no RDC:storage-type map"
        return out
    covered = [r[0] for r in conn.execute(text(
        f"SELECT DISTINCT UPPER(LTRIM(RTRIM(q.WERKS))) FROM {S.q(t)} q WITH (NOLOCK) WHERE {pairs}"))]
    out["covered_rdcs"] = covered
    out["unchecked_bins"] = int(conn.execute(text(
        "SELECT COUNT(*) FROM #ap_bin" + (f" WHERE BIN_RDC NOT IN ({INV._in(covered)})" if covered else ""))).scalar() or 0)
    if not covered:
        out["why_not"] = f"{t} holds no stock for {', '.join(mp)}"
        return out
    basis = str(params.get("qty_basis") or settings["INV_QTY_BASIS"]).upper()
    num = lambda c: f"TRY_CAST(q.{c} AS DECIMAL(18,3))" if c in cols else "CAST(0 AS DECIMAL(18,3))"   # noqa: E731
    gesme = num("GESME") if "GESME" in cols else num("VERME")
    qty = num("VERME") if basis == "VERME" else gesme
    conn.execute(text(f"""
        SELECT b.BIN,
               CAST(CASE WHEN PATINDEX('%[^0]%', m.M) = 0 THEN m.M ELSE SUBSTRING(m.M, PATINDEX('%[^0]%', m.M), 40) END
                    AS NVARCHAR(40)) AS ART,
               {qty} AS QTY, {num('VERME')} AS VERME, {gesme} AS GESME, {num('EINME')} AS EINME, {num('AUSME')} AS AUSME
          INTO #ap_now
          FROM {S.q(t)} q WITH (NOLOCK)
          JOIN #ap_bin b ON b.BIN_RDC = UPPER(LTRIM(RTRIM(q.WERKS))) AND b.LGPLA = UPPER(LTRIM(RTRIM(q.LGPLA)))
         CROSS APPLY (SELECT LTRIM(RTRIM(q.MATNR)) AS M) m
         WHERE ({pairs})"""))
    conn.execute(text("""
        SELECT BIN, ART, SUM(ISNULL(QTY, 0)) AS QTY,
               MAX(CASE WHEN ISNULL(VERME, 0) <= 0 OR ISNULL(VERME, 0) <> ISNULL(GESME, 0)
                          OR ISNULL(EINME, 0) <> 0 OR ISNULL(AUSME, 0) <> 0 THEN 1 ELSE 0 END) AS MOTION
          INTO #ap_now_a FROM #ap_now WHERE ISNULL(ART, '') <> '' GROUP BY BIN, ART"""))
    diff = J.rows(conn, f"""
        SELECT COALESCE(p.BIN, n.BIN) AS BIN, SUM(ISNULL(p.QTY, 0)) AS PACK_QTY, SUM(ISNULL(n.QTY, 0)) AS NOW_QTY,
               SUM(CASE WHEN ROUND(ISNULL(p.QTY, 0), 0) <> ROUND(ISNULL(n.QTY, 0), 0) THEN 1 ELSE 0 END) AS DIFF_ROWS,
               MAX(ISNULL(n.MOTION, 0)) AS MOTION
          FROM (SELECT a.BIN, a.ART, SUM(a.QTY) AS QTY
                  FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN
                 WHERE a.SESSION_ID = {int(sid)} AND b.BIN_RDC IN ({INV._in(covered)})
                 GROUP BY a.BIN, a.ART) p
          FULL OUTER JOIN #ap_now_a n ON n.BIN = p.BIN AND n.ART = p.ART
         GROUP BY COALESCE(p.BIN, n.BIN)
        HAVING SUM(CASE WHEN ROUND(ISNULL(p.QTY, 0), 0) <> ROUND(ISNULL(n.QTY, 0), 0) THEN 1 ELSE 0 END) > 0
            OR MAX(ISNULL(n.MOTION, 0)) = 1 OR SUM(ISNULL(n.QTY, 0)) <= 0""")
    changed = []
    for r in diff:
        why = R.classify_change(r["PACK_QTY"], r["NOW_QTY"], int(r["DIFF_ROWS"] or 0), bool(r["MOTION"]))
        if why:
            changed.append({"BIN": r["BIN"], "REASON": why, "PACK_QTY": int(round(r["PACK_QTY"] or 0)),
                            "NOW_QTY": int(round(r["NOW_QTY"] or 0)), "DIFF_ROWS": int(r["DIFF_ROWS"] or 0)})
    changed.sort(key=lambda x: (list(R.CHANGE_WORDS).index(x["REASON"]), x["BIN"]))
    by_reason: Dict[str, Dict[str, int]] = {}
    for c in changed:
        g = by_reason.setdefault(c["REASON"], {"bins": 0, "units": 0})
        g["bins"] += 1
        g["units"] += c["PACK_QTY"]
    out.update(checked=True, changed=changed, by_reason=by_reason)
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  AP_MSA_FREE · AP_STORE_ROOM
# ═══════════════════════════════════════════════════════════════════════════
def _msa_free(conn, sid: int, atype: str) -> Dict[str, Any]:
    """Per bin RDC × article: the units this session posts against the live free
    stock of that type (ARS_MSA_TOTAL.FNL_Q). Only where MSA holds stock of the type
    for the RDC at all — on 2026-10-16 every GRT row had STK_QTY = 0 (GRT bin stock is
    not in MSA; its rows are placeholders for pending), so for GRT the check cannot apply."""
    has_type = _msa_has_type(conn)
    tcond = f"AND m.ALLOC_TYPE = {INV.lit(atype)}" if has_type else ""
    tracked = {r[0]: float(r[1] or 0) for r in conn.execute(text(f"""
        SELECT m.RDC, SUM(CASE WHEN m.STK_QTY > 0 THEN m.STK_QTY ELSE 0 END)
          FROM {MSA_TOTAL} m WITH (NOLOCK)
         WHERE m.RDC IN (SELECT DISTINCT BIN_RDC FROM #ap_bin) {tcond}
         GROUP BY m.RDC"""))}
    rdcs = [r[0] for r in conn.execute(text("SELECT DISTINCT BIN_RDC FROM #ap_bin"))]
    live = [r for r in rdcs if tracked.get(r, 0) > 0]
    out: Dict[str, Any] = {"type": atype if has_type else "ANY", "tracked_rdcs": live,
                           "untracked_rdcs": [r for r in rdcs if r not in live], "short": [], "short_count": 0}
    if not live:
        return out
    short = J.rows(conn, f"""
        SELECT n.RDC, n.ART AS ARTICLE_NUMBER, n.NEED, ISNULL(f.FREE_Q, 0) AS FREE
          FROM (SELECT a.BIN_RDC AS RDC, a.ART, SUM(a.QTY) AS NEED
                  FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN
                 WHERE a.SESSION_ID = :s AND {POSTABLE} AND a.BIN_RDC IN ({INV._in(live)})
                 GROUP BY a.BIN_RDC, a.ART) n
          LEFT JOIN (SELECT m.RDC, m.ARTICLE_NUMBER, SUM(CASE WHEN m.FNL_Q > 0 THEN m.FNL_Q ELSE 0 END) AS FREE_Q
                       FROM {MSA_TOTAL} m WITH (NOLOCK) WHERE m.RDC IN ({INV._in(live)}) {tcond}
                      GROUP BY m.RDC, m.ARTICLE_NUMBER) f
                 ON f.RDC = n.RDC AND f.ARTICLE_NUMBER = n.ART
         WHERE n.NEED > ISNULL(f.FREE_Q, 0) + 0.005
         ORDER BY n.NEED - ISNULL(f.FREE_Q, 0) DESC, n.RDC, n.ART""", {"s": int(sid)})
    out.update(short=short[:EXAMPLES], short_count=len(short),
               short_units=sum(float(r["NEED"]) - float(r["FREE"]) for r in short))
    return out


def _store_room(conn, sid: int, req: Dict[str, Any]) -> Dict[str, Any]:
    """Per store × MAJ_CAT: what this session consumes of the requirement against the
    requirement NOW (1SZ Step 2's SQL on the live grid, the requirement build's
    multiplier). The grid's STK_TTL includes every approval since, from any module."""
    mult = float((J.loads(req.get("PARAMS_JSON"), {}) or {}).get("multiplier_pct") or 100.0) / 100.0
    conn.execute(text(f"""
        SELECT a.ST_CD, MAX(a.ST_NM) AS ST_NM, MAX(a.ST_RDC) AS RDC INTO #ap_st
          FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN WHERE a.SESSION_ID = {int(sid)} GROUP BY a.ST_CD"""))
    conn.execute(text(f"""
        SELECT DISTINCT a.MAJ_CAT, a.SZ INTO #ap_key
          FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN
         WHERE a.SESSION_ID = {int(sid)} AND a.MAJ_CAT <> '{UNMAPPED}'"""))
    conn.execute(text(SZ1.req_sql("SELECT ST_CD, MAJ_CAT, SZ, MJ_SRT, MJ_SZ_SRT INTO #ap_g FROM grid",
                                  stores_body="SELECT ST_CD, ST_NM, RDC FROM #ap_st",
                                  combo_body="SELECT MAJ_CAT, SZ FROM #ap_key")))
    over = J.rows(conn, f"""
        SELECT c.ST_CD, c.MAJ_CAT, c.CONSUMED, ISNULL(g.LIVE_REQ, 0) AS LIVE_REQ
          FROM (SELECT a.ST_CD, a.MAJ_CAT, SUM(a.REQ_CONSUMED) AS CONSUMED
                  FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN
                 WHERE a.SESSION_ID = :s AND a.MAJ_CAT <> '{UNMAPPED}'
                 GROUP BY a.ST_CD, a.MAJ_CAT) c
          LEFT JOIN (SELECT ST_CD, MAJ_CAT, CAST(ROUND(MAX(ISNULL(MJ_SRT, 0)) * {mult!r}, 0) AS INT) AS LIVE_REQ
                       FROM #ap_g GROUP BY ST_CD, MAJ_CAT) g
                 ON g.ST_CD = c.ST_CD COLLATE DATABASE_DEFAULT AND g.MAJ_CAT = c.MAJ_CAT COLLATE DATABASE_DEFAULT
         WHERE c.CONSUMED > ISNULL(g.LIVE_REQ, 0)
         ORDER BY c.CONSUMED - ISNULL(g.LIVE_REQ, 0) DESC, c.ST_CD, c.MAJ_CAT""", {"s": int(sid)})
    return {"over": over[:EXAMPLES], "count": len(over), "stores": len({r["ST_CD"] for r in over}),
            "units": sum(int(r["CONSUMED"]) - int(r["LIVE_REQ"]) for r in over), "multiplier_pct": round(mult * 100, 2)}


# ═══════════════════════════════════════════════════════════════════════════
#  recheck — READ ONLY
# ═══════════════════════════════════════════════════════════════════════════
def recheck(session_id: Any, exclude: Any = None, conn=None, light: bool = False) -> Dict[str, Any]:
    """Is the session still valid NOW? `exclude` = bins to leave out. `light` skips the
    warning-only AP_STORE_ROOM (approve runs it on the page's re-check, not inside its
    write transaction)."""
    sid = _sid(session_id)
    if conn is None:
        with data_engine.connect() as c:
            if not S.exists(c, S.SESSION):
                raise ValueError("BIN2BIN ALC has no sessions yet — its tables are not created.")
            try:
                return recheck(sid, exclude, c, light)
            finally:
                J.drop_temps(c, *TEMPS)
                c.rollback()
    t0 = time.perf_counter()
    settings = bba_settings.get_all_safe()
    atype = settings["RELEASE_ALLOC_TYPE"]
    psid = pend_session_id(sid)
    h = _head(conn, sid)
    excluded = _excludes(conn, sid, exclude)
    _stage(conn, sid, h.get("INV_ID"), excluded)
    checks: List[Dict[str, Any]] = []

    # ── AP_STATE: the session itself
    state = []
    if h["STATUS"] != "PARKED":
        state.append(f"the session is {h['STATUS']}; only a PARKED session can be approved")
    if h.get("IS_DRY_RUN"):
        state.append("it is a dry run (no rows were stored)")
    if h.get("IS_PARTIAL"):
        state.append("it is a partial (stopped) run")
    if not h.get("CHECKS_PASSED"):
        state.append("a balance check (BB_*) failed")
    if not _has_col(conn, S.SESSION, "EXCLUDED_BINS_JSON"):
        state.append("ARS_BBA_SESSION lacks EXCLUDED_BINS_JSON — run Overview › Repair tables first")
    have = conn.execute(text(f"SELECT COUNT(*) FROM {PEND_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :p"), {"p": psid}).scalar() or 0
    if have:
        state.append(f"Pend ALC already holds {int(have):,} row(s) for {psid}")
    op = active_op(conn, sid)
    if op:
        state.append(f"it is already approved (Pend ALC operation #{op})")
    tot = J.one(conn, f"""
        SELECT COUNT(DISTINCT a.BIN) AS BINS, ISNULL(SUM(a.QTY), 0) AS UNITS, COUNT(DISTINCT a.ST_CD) AS STORES,
               COUNT(DISTINCT a.ART) AS ARTICLES,
               ISNULL(SUM(CASE WHEN {POSTABLE} THEN a.QTY ELSE 0 END), 0) AS PEND_UNITS,
               ISNULL(SUM(CASE WHEN {POSTABLE} THEN 0 ELSE a.QTY END), 0) AS NO_ART_UNITS,
               SUM(CASE WHEN {POSTABLE} THEN 0 ELSE 1 END) AS NO_ART_ROWS,
               COUNT(DISTINCT CASE WHEN {POSTABLE} THEN NULL ELSE a.BIN END) AS NO_ART_BINS,
               SUM(CASE WHEN {POSTABLE} AND (LEN(a.ART) > {PEND_WIDTHS['ARTICLE_NUMBER']}
                          OR LEN(a.MAJ_CAT) > {PEND_WIDTHS['MAJ_CAT']}
                          OR LEN(ISNULL(a.GEN_ART_NUMBER, '')) > {PEND_WIDTHS['GEN_ART_NUMBER']}
                          OR LEN(ISNULL(a.CLR, '')) > {PEND_WIDTHS['CLR']}
                          OR LEN(a.ST_CD) > {PEND_WIDTHS['ST_CD']}
                          OR LEN(a.BIN_RDC) > {PEND_WIDTHS['SRC_RDC']}) THEN 1 ELSE 0 END) AS TOO_WIDE
          FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN WHERE a.SESSION_ID = :s""", {"s": sid}) or {}
    pend = J.one(conn, _src_cte(sid) + " SELECT COUNT(*) AS ROWS_N, ISNULL(SUM(ALLOC_QTY), 0) AS UNITS FROM src") or {}
    ex = J.one(conn, f"""SELECT COUNT(DISTINCT a.BIN) AS BINS, ISNULL(SUM(a.QTY), 0) AS UNITS
                           FROM {S.q(S.ALIGNED)} a JOIN #ap_ex x ON x.BIN = a.BIN WHERE a.SESSION_ID = :s""", {"s": sid}) or {}
    if not tot.get("BINS"):
        state.append("no bin is left to approve" + (" after the bins left out" if excluded else ""))
    if state:
        checks.append(chk("AP_STATE", "block", f"Session {sid} cannot be approved", len(state), state,
                          "Approve a PARKED, stored session whose balance checks passed."))
    if tot.get("TOO_WIDE"):
        checks.append(chk("AP_PEND_FIT", "block", "Lines carry a value too long for ARS_PEND_ALC", int(tot["TOO_WIDE"]),
                          [f"widths {PEND_WIDTHS}"], "Report this — the product master holds an unusual code."))

    # ── AP_LOCKED: a bin already held by an approved session
    locked = J.rows(conn, f"""
        SELECT TOP 200 b.BIN, l.SESSION_ID, l.ST_CD, l.LOCKED_AT, b.QTY
          FROM #ap_bin b JOIN {S.q(S.BIN_LOCK)} l ON l.BIN = b.BIN AND l.STATUS = 'ACTIVE'
         ORDER BY b.BIN""") if S.exists(conn, S.BIN_LOCK) else []
    if locked:
        checks.append(chk("AP_LOCKED", "block", "Bins already locked by another approved session", len(locked),
                          [f"{r['BIN']} (session {r['SESSION_ID']} → {r['ST_CD']})" for r in locked[:12]],
                          "Approve without these bins, or release their lock if the other session is not going ahead."))

    # ── AP_BIN_CHANGED: the latest LQUA vs the pack
    inv = _build(conn, h.get("INV_ID"))
    bc = _bin_changes(conn, sid, inv, settings)
    if bc["changed"]:
        units = sum(c["PACK_QTY"] for c in bc["changed"])
        checks.append(chk("AP_BIN_CHANGED", "block", f"Bins changed in LQUA since the pack ({units:,} units)", len(bc["changed"]),
                          [f"{k}: {v['bins']:,} bins" for k, v in bc["by_reason"].items()] + [c["BIN"] for c in bc["changed"][:8]],
                          "Tick 'approve without these bins' (they stay free for the next cycle), or prepare a new pack."))
    elif not bc["checked"]:
        checks.append(chk("AP_BIN_CHANGED", "warn", "Bin contents could not be checked against LQUA", int(tot.get("BINS") or 0),
                          [bc["why_not"]], "Run the full LQUA pull (P0), then re-check."))
    elif bc["unchecked_bins"]:
        checks.append(chk("AP_BIN_CHANGED", "warn", "Bins of an RDC the LQUA table does not hold were not checked",
                          bc["unchecked_bins"], [f"LQUA holds {', '.join(bc.get('covered_rdcs') or [])}"], None))

    # ── AP_MSA_FREE: live free stock of the posted type
    mf = _msa_free(conn, sid, atype)
    if mf["short_count"]:
        checks.append(chk("AP_MSA_FREE", "block", f"Warehouse × articles no longer have the free {mf['type']} stock this "
                          f"session posts ({mf['short_units']:,.0f} units short)", mf["short_count"],
                          [f"{r['RDC']} {r['ARTICLE_NUMBER']}: needs {r['NEED']:,.0f}, free {r['FREE']:,.0f}" for r in mf["short"][:10]],
                          "Another allocation took it. Approve without the bins holding them, or run again on a new pack."))
    if mf["untracked_rdcs"]:
        checks.append(chk("AP_MSA_FREE", "note", f"MSA holds no {mf['type']} stock for {', '.join(mf['untracked_rdcs'])} — "
                          "the free-stock check cannot apply there", len(mf["untracked_rdcs"]),
                          ["the bins were checked against LQUA instead (AP_BIN_CHANGED); approval adds the units to "
                           "Pend ALC and MSA PEND_QTY the way a manual GRT upload does"], None))

    # ── AP_STORE_ROOM (warn): a store's requirement now is below what this session consumes
    room = None
    if not light and tot.get("BINS"):
        room = _store_room(conn, sid, _build(conn, h.get("REQ_ID")))
        if room["count"]:
            checks.append(chk("AP_STORE_ROOM", "warn", f"Stores now need less than this session fills ({room['units']:,} units over)",
                              room["count"], [f"{r['ST_CD']} {r['MAJ_CAT']}: fills {r['CONSUMED']:,}, needs {r['LIVE_REQ']:,} now"
                                              for r in room["over"][:10]],
                              "Another approval since served them. Approve anyway (the excess grows) or leave those bins out."))

    # ── AP_AGE (warn)
    age = []
    if h.get("AGE_HRS") is not None and float(h["AGE_HRS"]) > float(settings["APPROVE_MAX_AGE_HRS"]):
        age.append(f"session {float(h['AGE_HRS']):.0f} h old (limit {settings['APPROVE_MAX_AGE_HRS']:g} h)")
    if h.get("PACK_AGE_HRS") is not None and float(h["PACK_AGE_HRS"]) > float(settings["PACK_MAX_AGE_HRS"]):
        age.append(f"pack #{h['PACK_ID']} {float(h['PACK_AGE_HRS']):.0f} h old (limit {settings['PACK_MAX_AGE_HRS']:g} h)")
    if age:
        checks.append(chk("AP_AGE", "warn", "The session or its pack is old — stock and need may have moved", len(age), age, None))

    # ── AP_NO_ARTICLE (warn): rows that travel with their bin but cannot be posted
    if tot.get("NO_ART_ROWS"):
        checks.append(chk("AP_NO_ARTICLE", "warn", f"Rows without a known article ({int(tot['NO_ART_UNITS']):,} units in "
                          f"{int(tot['NO_ART_BINS']):,} bins) are not posted to Pend ALC", int(tot["NO_ART_ROWS"]),
                          ["they move with their bin and are on the transfer list"],
                          "Post them by hand (Pend ALC › Manual Entry) once the product master knows them."))

    v = R.verdict(checks)
    suggest = sorted({c["BIN"] for c in bc["changed"]} | {r["BIN"] for r in locked})
    by_store = J.rows(conn, f"""
        SELECT TOP 500 a.ST_CD, MAX(a.ST_NM) AS ST_NM, MAX(a.ST_RDC) AS ST_RDC, COUNT(DISTINCT a.BIN) AS BINS,
               SUM(a.QTY) AS UNITS, SUM(CASE WHEN {POSTABLE} THEN a.QTY ELSE 0 END) AS PEND_UNITS,
               COUNT(DISTINCT CASE WHEN {POSTABLE} THEN a.ART END) AS ARTICLES
          FROM {S.q(S.ALIGNED)} a JOIN #ap_bin b ON b.BIN = a.BIN WHERE a.SESSION_ID = :s
         GROUP BY a.ST_CD ORDER BY SUM(a.QTY) DESC""", {"s": sid})
    return {"session_id": sid, "pend_session_id": psid, "status": h["STATUS"], "alloc_type": atype, **v, "checks": checks,
            "excluded": excluded, "exclude_suggest": suggest,
            "changed_bins": bc["changed"][:5000], "locked_bins": locked, "lqua": {k: v for k, v in bc.items() if k != "changed"},
            "msa": {k: v for k, v in mf.items()}, "store_room": room,
            "totals": {"bins": int(tot.get("BINS") or 0), "units": int(tot.get("UNITS") or 0), "stores": int(tot.get("STORES") or 0),
                       "articles": int(tot.get("ARTICLES") or 0), "pend_rows": int(pend.get("ROWS_N") or 0),
                       "pend_units": float(pend.get("UNITS") or 0), "no_article_units": int(tot.get("NO_ART_UNITS") or 0),
                       "excluded_bins": int(ex.get("BINS") or 0), "excluded_units": int(ex.get("UNITS") or 0)},
            "by_store": by_store, "seconds": round(time.perf_counter() - t0, 2)}


# ═══════════════════════════════════════════════════════════════════════════
#  approve — ONE transaction
# ═══════════════════════════════════════════════════════════════════════════
def approve(session_id: Any, exclude: Any, user: Optional[str], note: Optional[str] = None) -> Dict[str, Any]:
    sid = _sid(session_id)
    psid = pend_session_id(sid)
    S.ensure_tables()
    settings = bba_settings.get_all()
    atype = settings["RELEASE_ALLOC_TYPE"]
    t0 = time.perf_counter()
    from app.services import pend_alc_service as P
    with J.job_slot():
        try:
            with data_engine.begin() as conn:
                head = lock_session(conn, sid)
                if head is None:
                    raise ValueError(f"Session {sid} not found")
                chk_ = recheck(sid, exclude, conn, light=True)        # the same transaction, after the lock
                if not chk_["ok"]:
                    raise ValueError("Cannot approve: " + " · ".join(chk_["block"]))
                exp = chk_["totals"]

                n = int(conn.execute(text(_insert_sql(sid)),
                                     {"psid": psid, "atype": atype, "remark": f"BIN2BIN ALC session {sid}"}).rowcount or 0)
                got = conn.execute(text(f"SELECT COUNT(*), ISNULL(SUM(ALLOC_QTY), 0) FROM {PEND_TABLE} WHERE SESSION_ID = :p"),
                                   {"p": psid}).fetchone()
                units = float(got[1] or 0)
                if n != exp["pend_rows"] or int(got[0]) != n or abs(units - exp["pend_units"]) > 0.01:
                    raise RuntimeError(f"Pending rows do not reconcile: wrote {n} / {got[0]} rows, {units} units; "
                                       f"expected {exp['pend_rows']} rows, {exp['pend_units']} units.")

                delta: Dict[str, Any] = {}
                if n:
                    delta = P.apply_pend_alc_delta_by_session(NoCommit(conn), psid, sign=+1)
                    if delta.get("error"):
                        raise RuntimeError(f"MSA / grid delta failed: {delta['error']}")
                    assert_txn_alive(conn)
                    if not delta.get("grid_rollup"):
                        raise RuntimeError("The grid delta matched no row, so the next requirement build would ask for "
                                           "these units again; nothing was saved.")

                locks = int(conn.execute(text(f"""
                    INSERT INTO {S.q(S.BIN_LOCK)} (BIN, BIN_RDC, SESSION_ID, ST_CD, QTY_AT_LOCK, STATUS, LOCKED_BY)
                    SELECT BIN, BIN_RDC, :sid, ST_CD, QTY, 'ACTIVE', :by FROM #ap_bin"""), {"sid": sid, "by": user}).rowcount or 0)
                if locks != exp["bins"]:
                    raise RuntimeError(f"Locked {locks} bins, expected {exp['bins']}; nothing was saved.")

                op_id = P.log_operation(
                    NoCommit(conn), op_type=OP_TYPE, op_key=psid,
                    payload={"session_id": psid, "bba_session_id": sid, "rows": n, "units": units, "bins": locks,
                             "excluded_bins": chk_["excluded"], "alloc_type": atype, "warn": chk_["warn"],
                             "msa_delta": {k: v for k, v in delta.items() if k != "error"}},
                    summary=f"Approve BIN2BIN session {sid}: {locks} bins, {n} pend rows, {int(units)} units, by {user}",
                    rows_affected=n, qty_total=units, created_by=user)

                summary = J.loads(head.get("SUMMARY_JSON"), {}) or {}
                summary["approval"] = {"by": user, "at": _db_now(conn), "op_id": op_id, "pend_session_id": psid, "rows": n,
                                       "units": units, "bins": locks, "excluded_bins": len(chk_["excluded"]),
                                       "excluded_units": exp["excluded_units"], "alloc_type": atype, "warn": chk_["warn"],
                                       "note": (note or "")[:400] or None}
                if _update_session(conn, sid, "PARKED", STATUS="APPROVED", APPROVED_BY=user, APPROVED_AT=J.NOW,
                                   PEND_SESSION_ID=psid, EXCLUDED_BINS_JSON=J.dumps(chk_["excluded"]),
                                   SUMMARY_JSON=J.dumps(summary)) != 1:
                    raise RuntimeError(f"Session {sid} changed while approving; nothing was saved.")
                J.drop_temps(conn, *TEMPS)
                assert_txn_alive(conn)
        except sa_exc.IntegrityError as e:
            if "UX_ARS_BBA_BIN_LOCK_ACTIVE" in str(e):
                raise RuntimeError("A bin of this session was locked by another approval a moment ago; nothing was saved. "
                                   "Re-check and approve without it.") from e
            raise
    logger.info(f"[bba] session {sid} approved by {user}: {locks} bins locked, {n} pend rows, {units:,.0f} units, "
                f"op {op_id}, {len(chk_['excluded'])} bins left out, {time.perf_counter() - t0:.1f}s")
    return {"session_id": sid, "pend_session_id": psid, "rows": n, "units": units, "bins_locked": locks, "op_id": op_id,
            "excluded_bins": chk_["excluded"], "alloc_type": atype, "warn": chk_["warn"],
            "msa_delta": {k: v for k, v in delta.items() if k != "error"}, "seconds": round(time.perf_counter() - t0, 1)}


# ═══════════════════════════════════════════════════════════════════════════
#  revert — through Pend ALC (op APPROVE_BBA), so either screen can do it
# ═══════════════════════════════════════════════════════════════════════════
def active_op(conn, sid: int) -> Optional[int]:
    if not S.exists(conn, OPS_TABLE):
        return None
    r = conn.execute(text(f"""
        SELECT TOP 1 OP_ID FROM {OPS_TABLE}
         WHERE OP_TYPE = '{OP_TYPE}' AND OP_KEY = :p AND REVERTED_AT IS NULL ORDER BY OP_ID DESC"""),
        {"p": pend_session_id(sid)}).fetchone()
    return int(r[0]) if r else None


def revert(session_id: Any, user: Optional[str]) -> Dict[str, Any]:
    """Preview first (the BDC / DO / dispatched gate); then Pend ALC's revert_operation,
    which calls _revert_approve_bba → reopen_after_revert below, and commits once."""
    sid = _sid(session_id)
    from app.services import pend_alc_service as P
    with J.job_slot():
        with data_engine.connect() as conn:
            op_id = active_op(conn, sid)
            if op_id is None:
                raise ValueError(f"Session {sid} has no active BIN2BIN approval in the Pend ALC operations log.")
            pv = P.preview_revert(conn, op_id)
            if pv.get("error") or not pv.get("can_revert"):
                conn.rollback()
                raise ValueError("Cannot revert: " + (pv.get("error") or " ".join(pv.get("blockers") or [])))
            res = P.revert_operation(conn, op_id, reverted_by=user, note=f"BIN2BIN ALC: revert of session {sid}")
            if not res.get("success"):
                conn.rollback()
                raise ValueError("Cannot revert: " + str(res.get("error")))
    logger.info(f"[bba] session {sid} approval reverted by {user} (op {op_id})")
    return {"session_id": sid, "op_id": op_id, **{k: v for k, v in res.items() if k != "success"}}


def revert_blockers(conn, sid: Any) -> List[str]:
    """What stops a revert on the BIN2BIN side (Pend ALC adds its BDC / DO gate)."""
    sid = _sid(sid)
    out = []
    st = conn.execute(text(f"SELECT STATUS FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid}).scalar()
    if st is not None and st != "APPROVED":
        out.append(f"BIN2BIN session {sid} is {st}, not APPROVED.")
    if S.exists(conn, S.BIN_LOCK):
        d = conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s AND STATUS = 'DISPATCHED'"),
                         {"s": sid}).scalar() or 0
        if d:
            out.append(f"{int(d):,} of its bins were dispatched (LQUA shows them empty) — the stock has moved.")
    return out


def reopen_after_revert(conn, bba_sid: Any, pend_sid: str, reverted_by: Optional[str], op_id: Optional[int]) -> Dict[str, Any]:
    """Called by pend_alc_service._revert_approve_bba INSIDE its transaction, after the −1
    delta and the DELETE: the ACTIVE locks go RELEASED, the session back to PARKED (its
    approval kept in SUMMARY_JSON under `approvals`). Raises on any inconsistency so the
    whole revert rolls back."""
    if not bba_sid:
        bba_sid = pend_sid[len(PEND_PREFIX):] if pend_sid.startswith(PEND_PREFIX) else None
    if not bba_sid:
        return {"reopened": 0}
    sid = _sid(bba_sid)
    bad = revert_blockers(conn, sid)
    head = conn.execute(text(f"SELECT STATUS, APPROVED_BY, APPROVED_AT, SUMMARY_JSON, EXCLUDED_BINS_JSON "
                             f"FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid}).fetchone()
    why = f"approval reverted (Pend ALC op #{op_id})" if op_id else "approval reverted"
    released = int(conn.execute(text(f"""
        UPDATE {S.q(S.BIN_LOCK)} SET STATUS = 'RELEASED', RELEASED_BY = :by, RELEASED_AT = SYSDATETIME(), RELEASE_REASON = :why
         WHERE SESSION_ID = :s AND STATUS = 'ACTIVE'"""), {"by": reverted_by, "why": why, "s": sid}).rowcount or 0)
    if head is None:                      # header gone: the pending side and the locks are still undone
        return {"reopened": 0, "locks_released": released, "note": f"BIN2BIN session {sid} not found"}
    if bad:
        raise RuntimeError("Revert refused: " + " ".join(bad))
    summary = J.loads(head[3], {}) or {}
    appr = summary.pop("approval", None) or {}
    summary.setdefault("approvals", []).append({**appr, "approved_by": head[1], "approved_at": J.jsonable(head[2]),
                                                "excluded_bins": J.loads(head[4], []), "reverted_by": reverted_by,
                                                "reverted_at": _db_now(conn), "revert_op_id": op_id,
                                                "locks_released": released})
    n = _update_session(conn, sid, "APPROVED", STATUS="PARKED", APPROVED_BY=None, APPROVED_AT=None, PEND_SESSION_ID=None,
                        EXCLUDED_BINS_JSON=None, SUMMARY_JSON=J.dumps(summary))
    if n != 1:
        raise RuntimeError(f"BIN2BIN session {sid} changed while reverting; revert refused.")
    return {"reopened": n, "bba_session_id": sid, "locks_released": released}


# ═══════════════════════════════════════════════════════════════════════════
#  discard
# ═══════════════════════════════════════════════════════════════════════════
def discard(session_id: Any, user: Optional[str], note: Optional[str] = None) -> Dict[str, Any]:
    """PARKED → DISCARDED. Its rows stay for audit; nothing was posted or locked."""
    sid = _sid(session_id)
    S.ensure_tables()
    with data_engine.begin() as conn:
        head = lock_session(conn, sid)
        if head is None:
            raise ValueError(f"Session {sid} not found")
        if head["STATUS"] != "PARKED":
            raise ValueError(f"Session {sid} is {head['STATUS']}; only a parked session can be discarded.")
        summary = J.loads(head.get("SUMMARY_JSON"), {}) or {}
        summary["closed"] = {"action": "discard", "by": user, "at": _db_now(conn), "note": (note or "")[:400] or None}
        if _update_session(conn, sid, "PARKED", STATUS="DISCARDED", SUMMARY_JSON=J.dumps(summary)) != 1:
            raise RuntimeError(f"Session {sid} changed meanwhile; nothing was saved.")
    logger.info(f"[bba] session {sid} discarded by {user}")
    return {"session_id": sid, "status": "DISCARDED"}


# ═══════════════════════════════════════════════════════════════════════════
#  the queue: parked sessions, approved ones and how far they have shipped
# ═══════════════════════════════════════════════════════════════════════════
def pend_progress(conn, pend_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    ids = [p for p in dict.fromkeys(pend_ids) if p and str(p).startswith(PEND_PREFIX)]
    if not ids:
        return {}
    prm = {f"p{i}": p for i, p in enumerate(ids)}
    res = conn.execute(text(f"""
        SELECT SESSION_ID, COUNT(*), ISNULL(SUM(ALLOC_QTY), 0), ISNULL(SUM(BDC_QTY), 0), ISNULL(SUM(DO_QTY), 0),
               ISNULL(SUM(PEND_QTY), 0), SUM(CASE WHEN IS_CLOSED = 1 THEN 0 ELSE 1 END),
               SUM(CASE WHEN BDC_QTY > 0 OR DO_QTY > 0 THEN 1 ELSE 0 END)
          FROM {PEND_TABLE} WITH (NOLOCK) WHERE SESSION_ID IN ({', '.join(':' + k for k in prm)}) GROUP BY SESSION_ID"""),
        prm).fetchall()
    return {r[0]: {"rows": int(r[1] or 0), "alloc_qty": float(r[2]), "bdc_qty": float(r[3]), "do_qty": float(r[4]),
                   "pend_qty": float(r[5]), "open_rows": int(r[6] or 0), "actioned_rows": int(r[7] or 0)} for r in res}


def queue(limit: int = 50) -> Dict[str, Any]:
    with data_engine.connect() as conn:
        if not S.exists(conn, S.SESSION):
            return {"tables_ready": False, "parked": [], "approved": [], "locks": {}}
        J.heal_interrupted()
        cols = """SESSION_ID, PACK_ID, STATUS, CHECKS_PASSED, WAREHOUSE_RULE, BINS_TOTAL, BINS_ALIGNED, QTY_ALIGNED,
                  QTY_EXCESS, EXCESS_PCT, STORES_SERVED, CROSS_RDC_BINS, NOTE, CREATED_BY, CREATED_AT,
                  DATEDIFF(MINUTE, CREATED_AT, SYSDATETIME()) / 60.0 AS AGE_HRS"""
        parked = J.rows(conn, f"""SELECT TOP 100 {cols} FROM {S.q(S.SESSION)}
                                   WHERE STATUS = 'PARKED' AND IS_DRY_RUN = 0 AND IS_PARTIAL = 0 ORDER BY SESSION_ID DESC""")
        ex = ", EXCLUDED_BINS_JSON" if _has_col(conn, S.SESSION, "EXCLUDED_BINS_JSON") else ""
        approved = J.rows(conn, f"""SELECT TOP ({int(limit)}) {cols}, APPROVED_BY, APPROVED_AT, PEND_SESSION_ID{ex}
                                      FROM {S.q(S.SESSION)} WHERE STATUS = 'APPROVED' ORDER BY APPROVED_AT DESC""")
        prog = pend_progress(conn, [r["PEND_SESSION_ID"] for r in approved]) if S.exists(conn, PEND_TABLE) else {}
        lk_by: Dict[int, Dict[str, int]] = {}
        totals: Dict[str, Any] = {}
        if S.exists(conn, S.BIN_LOCK):
            if approved:
                for r in conn.execute(text(f"""SELECT SESSION_ID, STATUS, COUNT(*) FROM {S.q(S.BIN_LOCK)}
                                                WHERE SESSION_ID IN ({', '.join(str(int(a['SESSION_ID'])) for a in approved)})
                                                GROUP BY SESSION_ID, STATUS""")):
                    lk_by.setdefault(int(r[0]), {})[r[1]] = int(r[2])
            totals = {r["STATUS"]: r for r in J.rows(conn, f"""
                SELECT STATUS, COUNT(*) AS BINS, SUM(CAST(QTY_AT_LOCK AS BIGINT)) AS UNITS,
                       SUM(CASE WHEN CAST(ISNULL(RELEASED_AT, LOCKED_AT) AS DATE) = CAST(SYSDATETIME() AS DATE) THEN 1 ELSE 0 END) AS TODAY
                  FROM {S.q(S.BIN_LOCK)} GROUP BY STATUS""")}
    for a in approved:
        a["EXCLUDED_BINS"] = len(J.loads(a.pop("EXCLUDED_BINS_JSON", None), []) or [])
        p = prog.get(a.get("PEND_SESSION_ID")) or {}
        lk = lk_by.get(int(a["SESSION_ID"]), {})
        a["pend"] = p
        a["locks"] = lk
        a["can_revert"] = not p.get("actioned_rows") and not lk.get("DISPATCHED")
    return {"tables_ready": True, "parked": parked, "approved": approved, "locks": totals}


# ═══════════════════════════════════════════════════════════════════════════
#  locks
# ═══════════════════════════════════════════════════════════════════════════
def locks(status: Optional[str] = None, search: Optional[str] = None, session_id: Optional[int] = None,
          top: int = 1000, scope_sql: str = "") -> Dict[str, Any]:
    """scope_sql = the reader's store scope on l.ST_CD (rls_scope.Scope.sql)."""
    with data_engine.connect() as conn:
        if not S.exists(conn, S.BIN_LOCK):
            return {"total": 0, "rows": [], "counts": {}}
        where, prm = ["1 = 1" + scope_sql], {}
        if status:
            where.append("l.STATUS = :st")
            prm["st"] = status.strip().upper()
        if session_id:
            where.append("l.SESSION_ID = :sid")
            prm["sid"] = int(session_id)
        if search:
            where.append("(l.BIN LIKE :q OR l.ST_CD LIKE :q OR l.RELEASE_REASON LIKE :q)")
            prm["q"] = f"%{search.strip()}%"
        w = " AND ".join(where)
        total = conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} l WHERE {w}"), prm).scalar()
        rows = J.rows(conn, f"""
            SELECT TOP ({int(top)}) l.LOCK_ID, l.BIN, l.BIN_RDC, l.SESSION_ID, l.ST_CD, l.QTY_AT_LOCK, l.STATUS,
                   l.LOCKED_BY, l.LOCKED_AT, DATEDIFF(MINUTE, l.LOCKED_AT, SYSDATETIME()) / 60.0 AS AGE_HRS,
                   l.RELEASED_BY, l.RELEASED_AT, l.RELEASE_REASON, s.STATUS AS SESSION_STATUS
              FROM {S.q(S.BIN_LOCK)} l LEFT JOIN {S.q(S.SESSION)} s ON s.SESSION_ID = l.SESSION_ID
             WHERE {w}
             ORDER BY CASE l.STATUS WHEN 'ACTIVE' THEN 0 ELSE 1 END, ISNULL(l.RELEASED_AT, l.LOCKED_AT) DESC, l.LOCK_ID DESC""", prm)
        counts = {r["STATUS"]: r for r in J.rows(conn, f"""
            SELECT STATUS, COUNT(*) AS BINS, SUM(CAST(QTY_AT_LOCK AS BIGINT)) AS UNITS FROM {S.q(S.BIN_LOCK)} l
             WHERE 1 = 1{scope_sql} GROUP BY STATUS""")}
    return {"total": total, "rows": rows, "counts": counts}


def release_lock(lock_id: int, reason: Any, user: Optional[str]) -> Dict[str, Any]:
    """ACTIVE → RELEASED by hand. The bin can then enter a new inventory. The session's
    Pend ALC rows are NOT touched: if the bin is not going, close them in Pend ALC."""
    why = R.clean_reason(reason)
    S.ensure_tables()
    with data_engine.begin() as conn:
        lk = J.one(conn, f"SELECT * FROM {S.q(S.BIN_LOCK)} WITH (UPDLOCK) WHERE LOCK_ID = :i", {"i": int(lock_id)})
        if not lk:
            raise ValueError(f"Lock {lock_id} not found")
        if lk["STATUS"] != "ACTIVE":
            raise ValueError(f"Lock {lock_id} ({lk['BIN']}) is already {lk['STATUS']}.")
        conn.execute(text(f"""UPDATE {S.q(S.BIN_LOCK)} SET STATUS = 'RELEASED', RELEASED_BY = :by, RELEASED_AT = SYSDATETIME(),
                                     RELEASE_REASON = :why WHERE LOCK_ID = :i AND STATUS = 'ACTIVE'"""),
                     {"by": user, "why": why, "i": int(lock_id)})
        pend = pend_progress(conn, [pend_session_id(lk["SESSION_ID"])]).get(pend_session_id(lk["SESSION_ID"])) or {}
    logger.info(f"[bba] lock {lock_id} ({lk['BIN']}, session {lk['SESSION_ID']}) released by {user}: {why}")
    warn = None
    if pend.get("open_rows"):
        warn = (f"Session {lk['SESSION_ID']} still has {pend['open_rows']:,} open Pend ALC row(s) "
                f"({pend['pend_qty']:,.0f} units pending, all stores). If bin {lk['BIN']} is not going to {lk['ST_CD']}, "
                f"take the lock's Adhoc Close file (session {pend_session_id(lk['SESSION_ID'])} filled) and upload it in "
                "Pend ALC › Adhoc Close, or the units stay pending.")
    return {"lock_id": int(lock_id), "bin": lk["BIN"], "session_id": lk["SESSION_ID"], "status": "RELEASED", "reason": why,
            "warn": warn}


def lock_adhoc_rows(lock_id: int, scope_sql: str = "") -> Dict[str, Any]:
    """READ ONLY (2026-11-26). A bin lock's articles as Pend ALC › Adhoc Close rows, so a
    bin that is not going is closed in its own session without typing it: one row per
    article of the bin for its store — SRC_RDC = the bin's RDC, SESSION_ID = 'BBA-<sid>',
    QTY = the bin's units of that article (the pending row also holds the session's other
    bins of the same article; they stay). `pending` = that row's open pending now.
    scope_sql = the reader's store scope on l.ST_CD."""
    with data_engine.connect() as conn:
        if not S.exists(conn, S.BIN_LOCK):
            raise ValueError("No bin lock yet.")
        lk = J.one(conn, f"""SELECT l.LOCK_ID, l.BIN, l.BIN_RDC, l.SESSION_ID, l.ST_CD, l.STATUS
                               FROM {S.q(S.BIN_LOCK)} l WHERE l.LOCK_ID = :i{scope_sql}""", {"i": int(lock_id)})
        if not lk:
            raise ValueError(f"Lock {lock_id} not found")
        psid = pend_session_id(lk["SESSION_ID"])
        arts = J.rows(conn, f"""SELECT a.ART, CAST(SUM(a.QTY) AS FLOAT) AS QTY
                                  FROM {S.q(S.ALIGNED)} a
                                 WHERE a.SESSION_ID = :s AND a.BIN = :b AND a.ST_CD = :st AND {POSTABLE}
                                 GROUP BY a.ART ORDER BY a.ART""",
                      {"s": int(lk["SESSION_ID"]), "b": lk["BIN"], "st": lk["ST_CD"]})
        pend = {r["ARTICLE_NUMBER"]: float(r["PEND"] or 0) for r in J.rows(conn, f"""
            SELECT ARTICLE_NUMBER, SUM(PEND_QTY) AS PEND FROM {PEND_TABLE} WITH (NOLOCK)
             WHERE SESSION_ID = :p AND ST_CD = :st AND COALESCE(NULLIF(SRC_RDC, ''), RDC) = :r
               AND IS_CLOSED = 0
             GROUP BY ARTICLE_NUMBER""", {"p": psid, "st": lk["ST_CD"], "r": lk["BIN_RDC"]})}
    reason = f"Bin {lk['BIN']} not going to {lk['ST_CD']}"[:400]
    rows = [{"src_rdc": lk["BIN_RDC"], "st_cd": lk["ST_CD"], "article_number": str(a["ART"]),
             "session_id": psid, "qty": int(round(float(a["QTY"] or 0))), "reason": reason,
             "bin": lk["BIN"], "pending": pend.get(str(a["ART"]), 0.0)}
            for a in arts if float(a["QTY"] or 0) >= 1]
    return {"lock": lk, "pend_session_id": psid, "rows": rows}


def auto_release(user: Optional[str] = None, take_slot: bool = False) -> Dict[str, Any]:
    """ACTIVE → DISPATCHED for every locked bin the latest LQUA shows empty, when that
    LQUA data is newer than the lock (the stock physically left after the approval).
    Only RDCs the table holds are judged, and never from a sample table."""
    if take_slot:
        with J.job_slot():
            return auto_release(user, take_slot=False)
    settings = bba_settings.get_all_safe()
    t = settings["INV_LQUA_TABLE"]
    out: Dict[str, Any] = {"table": t, "checked": 0, "dispatched": 0, "note": None}
    with data_engine.begin() as conn:
        if not S.exists(conn, S.BIN_LOCK):
            out["note"] = "no bin lock yet"
            return out
        active = int(conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} WHERE STATUS = 'ACTIVE'")).scalar() or 0)
        out["active"] = active
        if not active:
            out["note"] = "no active lock"
            return out
        if not S.exists(conn, t):
            out["note"] = f"{t} is not in Rep_Data"
            return out
        cols = set(S.columns(conn, t))
        if [c for c in ("WERKS", "LGTYP", "LGPLA", "VERME") if c not in cols]:
            out["note"] = f"{t} lacks LQUA columns"
            return out
        rows_n = int(conn.execute(text(f"SELECT COUNT_BIG(*) FROM {S.q(t)} WITH (NOLOCK)")).scalar() or 0)
        if rows_n <= SAMPLE_ROWS:
            out["note"] = f"{t} holds only {rows_n:,} quants — a sample, so no bin is judged empty"
            return out
        stamp, age, run_id, kind = INV._stamp(conn, t, cols)
        out.update(stamp=stamp, age_hrs=age, stamp_kind=kind)
        if age is None:
            out["note"] = "the LQUA data has no trusted time stamp"
            return out
        mp = bba_settings.rdc_lgtyp(settings["INV_RDC_LGTYP"])
        pairs = " OR ".join(f"(UPPER(LTRIM(RTRIM(q.WERKS))) = {INV.lit(r)} AND UPPER(LTRIM(RTRIM(q.LGTYP))) IN ({INV._in(ts)}))"
                            for r, ts in mp.items())
        covered = [r[0] for r in conn.execute(text(
            f"SELECT DISTINCT UPPER(LTRIM(RTRIM(q.WERKS))) FROM {S.q(t)} q WITH (NOLOCK) WHERE {pairs}"))] if pairs else []
        out["covered_rdcs"] = covered
        if not covered:
            out["note"] = f"{t} holds no stock for {', '.join(mp)}"
            return out
        J.drop_temps(conn, "#ar_lq")
        conn.execute(text(f"""
            SELECT DISTINCT UPPER(LTRIM(RTRIM(q.WERKS))) AS RDC, UPPER(LTRIM(RTRIM(q.LGPLA))) AS LGPLA
              INTO #ar_lq FROM {S.q(t)} q WITH (NOLOCK)
             WHERE ({pairs}) AND TRY_CAST(q.VERME AS DECIMAL(18,3)) > 0"""))
        out["checked"] = int(conn.execute(text(f"""
            SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} WHERE STATUS = 'ACTIVE' AND BIN_RDC IN ({INV._in(covered)})
               AND DATEDIFF(MINUTE, LOCKED_AT, SYSDATETIME()) / 60.0 > :age"""), {"age": float(age)}).scalar() or 0)
        out["dispatched"] = int(conn.execute(text(f"""
            UPDATE l SET STATUS = 'DISPATCHED', RELEASED_BY = :by, RELEASED_AT = SYSDATETIME(), RELEASE_REASON = :why
              FROM {S.q(S.BIN_LOCK)} l
             WHERE l.STATUS = 'ACTIVE' AND l.BIN_RDC IN ({INV._in(covered)})
               AND DATEDIFF(MINUTE, l.LOCKED_AT, SYSDATETIME()) / 60.0 > :age
               AND NOT EXISTS (SELECT 1 FROM #ar_lq x
                                WHERE x.RDC = l.BIN_RDC AND x.LGPLA = SUBSTRING(l.BIN, LEN(l.BIN_RDC) + 2, 60))"""),
            {"by": user or "system", "why": f"LQUA {stamp}: bin empty", "age": float(age)}).rowcount or 0)
        J.drop_temps(conn, "#ar_lq")
    if out["dispatched"]:
        logger.info(f"[bba] {out['dispatched']} bin lock(s) DISPATCHED from LQUA {stamp} by {user or 'system'}")
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  the transfer list — bin level, warehouse walking order
# ═══════════════════════════════════════════════════════════════════════════
BIN_COLS = ["WALK_SEQ", "BIN_RDC", "BIN", "LGPLA", "ST_CD", "ST_NM", "ST_RDC", "CROSS_RDC", "UNITS", "ARTICLES", "CATEGORIES",
            "TOP_CATEGORIES", "CONT_PERCENT", "EXCESS", "REQ_CONSUMED", "THRESHOLD_USED", "LOCK_STATUS"]
ART_COLS = ["WALK_SEQ", "BIN_RDC", "LGPLA", "BIN", "ST_CD", "ART", "MAJ_CAT", "SZ", "GEN_ART_NUMBER", "CLR", "QTY"]


def transfer_list(session_id: Any, scope=None) -> Dict[str, Any]:
    """The warehouse's list for a PARKED (preview) or APPROVED session: one line per bin
    in walking order, then the article lines. An approved session leaves out its
    excluded bins and shows each bin's lock. scope = the reader's data scope
    (rls_scope.Scope): only its stores' / categories' lines."""
    sid = _sid(session_id)
    with data_engine.connect() as conn:
        h = _head(conn, sid)
        if h.get("IS_DRY_RUN") or h["STATUS"] not in ("PARKED", "APPROVED"):
            raise ValueError(f"Session {sid} is {'a dry run' if h.get('IS_DRY_RUN') else h['STATUS']}: "
                             "a transfer list is made for a parked or approved session.")
        if not h.get("CHECKS_PASSED"):
            raise ValueError(f"Session {sid} failed a balance check; its transfer list is locked.")
        rows = J.rows(conn, f"""
            SELECT a.BIN, a.BIN_RDC, COALESCE(NULLIF(b.LGPLA, ''), SUBSTRING(a.BIN, LEN(a.BIN_RDC) + 2, 60)) AS LGPLA,
                   a.ST_CD, a.ST_NM, a.ST_RDC, a.CROSS_RDC, a.ART, a.MAJ_CAT, a.SZ, a.GEN_ART_NUMBER, a.CLR, a.QTY,
                   a.EXCESS, a.REQ_CONSUMED, a.CONT_PERCENT, a.THRESHOLD_USED
              FROM {S.q(S.ALIGNED)} a LEFT JOIN {S.q(S.BIN)} b ON b.BUILD_ID = :inv AND b.BIN = a.BIN
             WHERE a.SESSION_ID = :s""", {"s": sid, "inv": int(h.get("INV_ID") or 0)})
        if scope is not None:
            rows = scope.filter_rows(rows, "ST_CD", "MAJ_CAT")
        excluded = (J.loads(h.get("EXCLUDED_BINS_JSON"), []) or []) if h["STATUS"] == "APPROVED" else []
        lock_status = {}
        if h["STATUS"] == "APPROVED" and S.exists(conn, S.BIN_LOCK):
            lock_status = {r[0]: r[1] for r in conn.execute(text(
                f"SELECT BIN, STATUS FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s"), {"s": sid})}
    bins, arts = R.transfer_lines(rows, excluded, lock_status)
    return {"session_id": sid, "status": h["STATUS"], "pend_session_id": h.get("PEND_SESSION_ID"),
            "approved_by": h.get("APPROVED_BY"), "approved_at": h.get("APPROVED_AT"), "excluded": excluded,
            "bins": bins, "articles": arts,
            "totals": {"bins": len(bins), "units": sum(b["UNITS"] for b in bins), "articles": len(arts),
                       "stores": len({b["ST_CD"] for b in bins})}}


def transfer_csv(session_id: Any, scope=None) -> tuple:
    tl = transfer_list(session_id, scope)
    tag = "" if tl["status"] == "APPROVED" else "_PREVIEW"

    def gen() -> Iterator[str]:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=BIN_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(tl["bins"])
        yield "﻿" + buf.getvalue()
    return f"BIN2BIN_session{tl['session_id']}_transfer_list{tag}.csv", gen()


def transfer_xlsx(session_id: Any, scope=None) -> tuple:
    """(file name, bytes): Summary · Transfer list (one line per bin) · Article lines (for the STO)."""
    from openpyxl import Workbook
    tl = transfer_list(session_id, scope)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Summary")
    for k, v in (("Session", tl["session_id"]), ("Status", tl["status"] if tl["status"] == "APPROVED" else "PARKED — PREVIEW, NOT APPROVED"),
                 ("Pend ALC session", tl.get("pend_session_id") or ""), ("Approved by", tl.get("approved_by") or ""),
                 ("Approved at", str(tl.get("approved_at") or "")), ("Bins", tl["totals"]["bins"]), ("Units", tl["totals"]["units"]),
                 ("Stores", tl["totals"]["stores"]), ("Article lines", tl["totals"]["articles"]),
                 ("Bins left out", len(tl["excluded"])), ("Order", "per RDC: aisle → bay → level → position (numbers as numbers)")):
        ws.append([k, v])
    for name, cols, rows in (("Transfer list", BIN_COLS, tl["bins"]), ("Article lines", ART_COLS, tl["articles"])):
        ws = wb.create_sheet(name)
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c) for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    tag = "" if tl["status"] == "APPROVED" else "_PREVIEW"
    return f"BIN2BIN_session{tl['session_id']}_transfer_list{tag}.xlsx", buf.getvalue()
