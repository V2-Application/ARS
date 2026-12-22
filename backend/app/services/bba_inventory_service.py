"""
BIN2BIN ALC — Step 1B: the bin-wise inventory (which bins can move this cycle,
and what each one holds). Spec: blueprint §4.2.

Sources (INV_SOURCE):
    SAP_LQUA        SAP WM quants in Rep_Data (table INV_LQUA_TABLE, default SAP_LQUA_BBA,
                    landed by the P0 pull: Snowflake V2RETAIL.BRONZE.LQUA joined to
                    BRONZE.LAGP for the bin type LPTYP, one row per RDC × bin × article):
                      WERKS → BIN_RDC · LGPLA → bin · BIN = WERKS-LGPLA (GRT ALC's form)
                      MATNR → ART (leading zeros off) · VERME / GESME → QTY (INV_QTY_BASIS)
                    read only the (RDC, LGTYP) pairs of INV_RDC_LGTYP (DH24:E01, DW01:E03) and
                    the bin types of INV_BIN_TYPE_LIST (G1 = processed GRT; E01/E03 also hold
                    ~200k fresh F1 bins). A table without LPTYP is refused unless the list is *.
                    articles → VW_MASTER_PRODUCT for MAJ_CAT (the view's, after the swap
                    master — the grid's spelling), SZ, SEG, DIV, SUB_DIV, SSN, GEN_ART, CLR
    GRT_BIN_MASTER  GRT ALC's loaded Bin Master (ARS_B2B_BIN_MASTER), as it is

Every bin read is written; the ones a filter leaves out get INCLUDED = 0 and a
reason (LOCKED, IN_MOTION, GRT_PICKED, PASTE_EXCLUDE, NOT_IN_LIST, PATTERN_*,
CATEGORY_*, SEASON_FILTER, UNMAPPED, NON_EA, NEGATIVE, SMALL_BIN, BIG_BIN). A bin
moves whole, so a filter acts on whole bins, never on the articles inside one:
an unmapped article stays in its bin as '#UNMAPPED' and counts in the bin's
total, and a bin with any stock moving in or out (VERME ≤ 0, VERME ≠ GESME,
EINME or AUSME ≠ 0) is left out as IN_MOTION.

Freshness is SAP's: SRC_LQUA_ALTERED (Snowflake's LAST_ALTERED of LQUA) when the
pull carries it, else the pull's own stamp, else the table's modify date.

Before an SAP_LQUA build reads the locks, bba_approve_service.auto_release marks
DISPATCHED every locked bin this (newer-than-the-lock) LQUA shows empty.

All the work is set-based SQL on session temp tables; the build writes its rows
and runs its checks in ONE transaction, and rolls back on a blocking check.
The preview runs the same staging and writes nothing.
"""
from __future__ import annotations

import time
import traceback
from datetime import datetime, timezone

from app.core.ist_time import IST, load_stamp_to_ist, now_ist
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_jobs as J
from app.services import bba_schema as S
from app.services import bba_settings
from app.services.bba_engine import Control
from app.services.bba_keys import UNMAPPED, clean_code, parse_ts

DEFAULT_PARAMS: Dict[str, Any] = {
    "rdcs": [],                 # [] = every RDC of the storage-type map
    "rdc_lgtyp": None,          # 'DH24:E01,DW01:E03'; None = the INV_RDC_LGTYP setting
    "bin_types": None,          # 'G1' or '*'; None = the INV_BIN_TYPE_LIST setting
    "source": None,             # None = the INV_SOURCE setting
    "qty_basis": None,          # None = INV_QTY_BASIS
    "min_qty": None,            # None = MIN_BIN_QTY
    "max_qty": 0,               # 0 = no maximum
    "patterns_in": [],          # LGPLA / BIN LIKE patterns: keep only matching bins ('A2-%')
    "patterns_out": [],
    "bins_in": "",              # pasted bin codes: keep only these
    "bins_out": "",             # pasted bin codes: leave these out
    "cats_in": [],              # keep bins holding at least one of these MAJ_CATs
    "cats_out": [],             # leave out bins holding any of these
    "seasons": [],              # keep bins holding at least one article of these seasons
    "exclude_grt_picked": None, # None = INV_EXCLUDE_GRT_PICKED
    "keep_unmapped": None,      # None = INV_KEEP_UNMAPPED
}
REASON_WORDS = {
    "LOCKED": "held by an approved BIN2BIN session", "IN_MOTION": "stock moving in or out of the bin (putaway / pick open)",
    "GRT_PICKED": "picked by the latest GRT ALC session",
    "PASTE_EXCLUDE": "in the pasted exclude list", "NOT_IN_LIST": "not in the pasted include list",
    "PATTERN_EXCLUDE": "matches an exclude pattern", "PATTERN_FILTER": "matches no include pattern",
    "CATEGORY_EXCLUDE": "holds an excluded category", "CATEGORY_FILTER": "holds none of the chosen categories",
    "SEASON_FILTER": "holds none of the chosen seasons", "UNMAPPED": "holds an article missing from the product master",
    "SMALL_BIN": "below the smallest bin size", "BIG_BIN": "above the largest bin size",
    "NON_EA": "a quant not in EA", "NEGATIVE": "a negative quant",
}


def _list(v: Any) -> List[str]:
    if isinstance(v, str):
        v = v.replace(";", ",").replace("\n", ",").split(",")
    return [str(x).strip().upper() for x in (v or []) if str(x).strip()]


def clean_params(params: Optional[Dict[str, Any]], settings: Dict[str, Any]) -> Dict[str, Any]:
    p = dict(DEFAULT_PARAMS)
    for k, v in (params or {}).items():
        if k not in DEFAULT_PARAMS:
            raise ValueError(f"Unknown inventory option {k}")
        p[k] = v
    p["source"] = str(p["source"] or settings["INV_SOURCE"]).upper()
    if p["source"] not in bba_settings.CHOICES["INV_SOURCE"]:
        raise ValueError(f"Source must be one of {', '.join(bba_settings.CHOICES['INV_SOURCE'])}")
    p["qty_basis"] = str(p["qty_basis"] or settings["INV_QTY_BASIS"]).upper()
    if p["qty_basis"] not in ("VERME", "GESME"):
        raise ValueError("Qty basis must be VERME (available) or GESME (total)")
    for k in ("rdcs", "patterns_in", "patterns_out", "cats_in", "cats_out", "seasons"):
        p[k] = _list(p[k])
    as_text = lambda v: ",".join(v) if isinstance(v, (list, tuple)) else v   # noqa: E731
    mp = bba_settings.rdc_lgtyp(as_text(p["rdc_lgtyp"]) or settings["INV_RDC_LGTYP"])
    if p["rdcs"]:
        mp = {r: t for r, t in mp.items() if r in p["rdcs"]}
        if p["source"] == "SAP_LQUA" and not mp:
            raise ValueError(f"No storage type is set for {', '.join(p['rdcs'])} — add it to the RDC:LGTYP map")
    p["rdc_lgtyp"] = mp
    p["bin_types"] = bba_settings.bin_types(as_text(p["bin_types"]) or settings["INV_BIN_TYPE_LIST"])
    for k in ("patterns_in", "patterns_out"):
        p[k] = [x if "%" in x or "_" in x else f"%{x}%" for x in p[k]]
    p["min_qty"] = int(p["min_qty"] if p["min_qty"] not in (None, "") else settings["MIN_BIN_QTY"])
    p["max_qty"] = int(p["max_qty"] or 0)
    p["exclude_grt_picked"] = bool(settings["INV_EXCLUDE_GRT_PICKED"] if p["exclude_grt_picked"] is None else p["exclude_grt_picked"])
    p["keep_unmapped"] = bool(settings["INV_KEEP_UNMAPPED"] if p["keep_unmapped"] is None else p["keep_unmapped"])
    p["lqua_table"] = settings["INV_LQUA_TABLE"]
    return p


# ── where the stock comes from ──────────────────────────────────────────────
def _stamp(conn, t: str, cols: set) -> Tuple[Any, Optional[float], Any, str]:
    """(stamp, age in hours, run id, what the stamp is) for an LQUA table.
    SAP's own time first: the pull's SRC_LQUA_ALTERED (Snowflake LAST_ALTERED,
    with its zone); else the pull's _PULLED_AT / Get Data's _GD_LOADED_AT (UTC when
    written before the IST switch, IST after — ist_time.load_stamp_to_ist); else the
    table's modify date. The stamp itself goes back as stored (pulls are matched on it)."""
    run = "_RUN_ID" if "_RUN_ID" in cols else "_GD_RUN_ID" if "_GD_RUN_ID" in cols else None
    run_id = J.jsonable(conn.execute(text(f"SELECT MAX({run}) FROM {S.q(t)} WITH (NOLOCK)")).scalar()) if run else None
    if "SRC_LQUA_ALTERED" in cols:
        raw = conn.execute(text(f"SELECT MAX(CAST(SRC_LQUA_ALTERED AS NVARCHAR(60))) FROM {S.q(t)} WITH (NOLOCK)")).scalar()
        dt = parse_ts(raw)
        if dt:
            return str(raw), round((now_ist() - dt.astimezone(IST).replace(tzinfo=None)).total_seconds() / 3600, 1), run_id, "SAP data (LQUA LAST_ALTERED)"
    for col, what in (("_PULLED_AT", "pull time"), ("_GD_LOADED_AT", "Get Data load")):
        if col in cols:
            v = conn.execute(text(f"SELECT MAX({col}) FROM {S.q(t)} WITH (NOLOCK)")).scalar()
            if v is not None:
                age = (now_ist() - load_stamp_to_ist(v)).total_seconds() / 3600
                return J.jsonable(v), round(age, 1), run_id, what
    r = conn.execute(text("SELECT modify_date, DATEDIFF(MINUTE, modify_date, SYSDATETIME()) / 60.0 FROM sys.tables WHERE name = :n"),
                     {"n": t}).fetchone()
    return (J.jsonable(r[0]), round(float(r[1]), 1), run_id, "table changed") if r else (None, None, run_id, "unknown")


def source_status(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The LQUA table (rows, SAP stamp, RDC × storage type × bin type) and GRT ALC's Bin Master."""
    settings = settings or bba_settings.get_all_safe()
    t = settings["INV_LQUA_TABLE"]
    out: Dict[str, Any] = {"lqua_table": t, "lqua": None, "grt": None}
    with data_engine.connect() as conn:
        if S.exists(conn, t):
            cols = set(S.columns(conn, t))
            head = {"ROWS_N": conn.execute(text(f"SELECT COUNT_BIG(*) FROM {S.q(t)} WITH (NOLOCK)")).scalar()}
            head["PULLED_AT"], head["AGE_HRS"], head["RUN_ID"], head["STAMP_KIND"] = _stamp(conn, t, cols)
            has_lptyp = "LPTYP" in cols
            lptyp = "UPPER(LTRIM(RTRIM(LPTYP)))" if has_lptyp else "CAST(NULL AS NVARCHAR(10))"
            qn = "SUM(TRY_CAST(QUANTS AS BIGINT))" if "QUANTS" in cols else "COUNT_BIG(*)"
            head["by_rdc_type"] = J.rows(conn, f"""
                SELECT UPPER(LTRIM(RTRIM(WERKS))) AS RDC, UPPER(LTRIM(RTRIM(LGTYP))) AS LGTYP, {lptyp} AS LPTYP, {qn} AS QUANTS,
                       COUNT(DISTINCT LGPLA) AS BINS, SUM(TRY_CAST(VERME AS DECIMAL(18,3))) AS UNITS
                  FROM {S.q(t)} WITH (NOLOCK)
                 GROUP BY UPPER(LTRIM(RTRIM(WERKS))), UPPER(LTRIM(RTRIM(LGTYP))){', ' + lptyp if has_lptyp else ''}
                 ORDER BY 1, 2{', 3' if has_lptyp else ''}""")
            head["missing_columns"] = [c for c in ("WERKS", "LGTYP", "LGPLA", "MATNR", "VERME") if c not in cols]
            head["has_bin_type"] = "LPTYP" in cols
            head["sample"] = head["ROWS_N"] <= 10_000
            out["lqua"] = head
        if S.exists(conn, S.GRT_BIN_MASTER):
            out["grt"] = J.one(conn, f"""SELECT COUNT_BIG(*) AS ROWS_N, COUNT(DISTINCT BIN) AS BINS, SUM(CAST(QTY AS BIGINT)) AS UNITS,
                                                MAX(UPLOAD_ID) AS UPLOAD_ID FROM {S.q(S.GRT_BIN_MASTER)} WITH (NOLOCK)""")
            out["grt"]["by_rdc"] = J.rows(conn, f"SELECT BIN_RDC AS RDC, COUNT(DISTINCT BIN) AS BINS, SUM(CAST(QTY AS BIGINT)) AS UNITS "
                                                f"FROM {S.q(S.GRT_BIN_MASTER)} WITH (NOLOCK) GROUP BY BIN_RDC ORDER BY 1")
    return out


def lit(v: Any) -> str:
    """A quoted N'…' literal. Used ONLY in `SELECT … INTO #temp`: with bind
    parameters pyodbc runs the statement through sp_executesql, and a temp table
    made inside that call is dropped when the call returns."""
    return "N'" + str(v).replace("'", "''") + "'"


def _in(values: List[str]) -> str:
    """An IN list of quoted literals (see lit)."""
    return ", ".join(lit(v) for v in values)


def _temp_list(conn, name: str, values: List[str], width: int = 100) -> None:
    conn.execute(text(f"CREATE TABLE {name} (V NVARCHAR({width}) COLLATE DATABASE_DEFAULT NOT NULL)"))
    if values:
        conn.execute(text(f"INSERT INTO {name} (V) VALUES (:v)"), [{"v": v[:width]} for v in dict.fromkeys(values)])


TEMPS = ("#q", "#a", "#arts", "#map", "#src", "#b", "#grt", "#lex", "#lin", "#pex", "#pin", "#cex", "#cin", "#sin")


def _stage(conn, p: Dict[str, Any]) -> Dict[str, Any]:
    """Build #src (bin × article) and #b (bin, with REASON) on this connection."""
    J.drop_temps(conn, *TEMPS)
    info: Dict[str, Any] = {"source": p["source"]}
    if p["source"] == "SAP_LQUA":
        t = p["lqua_table"]
        if not S.exists(conn, t):
            raise ValueError(f"The LQUA table {t} is not in Rep_Data. Pull SAP LQUA first (SAP › Data Pulls or "
                             "Get Data), or point Settings › INV_LQUA_TABLE at the table it lands in.")
        cols = set(S.columns(conn, t))
        miss = [c for c in ("WERKS", "LGTYP", "LGPLA", "MATNR", "VERME") if c not in cols]
        if miss:
            raise ValueError(f"{t} lacks the LQUA column(s) {', '.join(miss)}")
        if p["bin_types"] and "LPTYP" not in cols:
            raise ValueError(f"{t} has no LPTYP (bin type) column, so GRT bins cannot be told from fresh ones — "
                             "E01/E03 also hold ~200k fresh (F1) bins. Pull LQUA joined to LAGP (the P0 query), "
                             "or set the bin types to * to read every bin.")
        num = lambda c: f"TRY_CAST(q.{c} AS DECIMAL(18,3))" if c in cols else "CAST(0 AS DECIMAL(18,3))"   # noqa: E731
        gesme = num("GESME") if "GESME" in cols else num("VERME")
        meins = "UPPER(LTRIM(RTRIM(q.MEINS)))" if "MEINS" in cols else "NULL"
        lptyp = "UPPER(LTRIM(RTRIM(q.LPTYP)))" if "LPTYP" in cols else "CAST(NULL AS NVARCHAR(10))"
        quants = "ISNULL(TRY_CAST(q.QUANTS AS INT), 1)" if "QUANTS" in cols else "1"
        # only the (RDC, storage type) pairs of the map — E01 is DH24's, E03 DW01's
        pairs = " OR ".join(f"(UPPER(LTRIM(RTRIM(q.WERKS))) = {lit(r)} AND UPPER(LTRIM(RTRIM(q.LGTYP))) IN ({_in(ts)}))"
                            for r, ts in p["rdc_lgtyp"].items())
        where = [f"({pairs})"] if pairs else ["1 = 0"]
        if p["bin_types"]:
            where.append(f"{lptyp} IN ({_in(p['bin_types'])})")
        conn.execute(text(f"""
            SELECT UPPER(LTRIM(RTRIM(q.WERKS))) AS RDC, UPPER(LTRIM(RTRIM(q.LGTYP))) AS LGTYP, {lptyp} AS LPTYP,
                   UPPER(LTRIM(RTRIM(q.LGPLA))) AS LGPLA,
                   CAST(CASE WHEN PATINDEX('%[^0]%', m.M) = 0 THEN m.M ELSE SUBSTRING(m.M, PATINDEX('%[^0]%', m.M), 40) END
                        AS NVARCHAR(40)) AS ART,
                   {num('VERME')} AS VERME, {gesme} AS GESME, {num('EINME')} AS EINME, {num('AUSME')} AS AUSME,
                   {meins} AS MEINS, {quants} AS QUANTS
              INTO #q
              FROM {S.q(t)} q WITH (NOLOCK)
             CROSS APPLY (SELECT LTRIM(RTRIM(q.MATNR)) AS M) m
             WHERE {' AND '.join(where)}"""))
        basis = "VERME" if p["qty_basis"] == "VERME" else "GESME"
        conn.execute(text(f"""
            SELECT RDC, MIN(LGTYP) AS LGTYP, COUNT(DISTINCT LGTYP) AS LGTYPS, MIN(LPTYP) AS LPTYP, LGPLA,
                   CAST(RDC + '-' + LGPLA AS NVARCHAR(60)) AS BIN, ART,
                   SUM(ISNULL({basis}, 0)) AS QTY, SUM(ISNULL(GESME, 0)) AS QTY_TOTAL, SUM(ISNULL(VERME, 0)) AS VERME,
                   SUM(QUANTS) AS QUANTS, MIN(ISNULL({basis}, 0)) AS MIN_Q,
                   MAX(CASE WHEN MEINS IS NOT NULL AND MEINS NOT IN ('EA', '') THEN 1 ELSE 0 END) AS BAD_UOM,
                   -- stock moving in or out: a whole-bin move must not take half of it
                   MAX(CASE WHEN ISNULL(VERME, 0) <= 0 OR ISNULL(VERME, 0) <> ISNULL(GESME, 0)
                              OR ISNULL(EINME, 0) <> 0 OR ISNULL(AUSME, 0) <> 0 THEN 1 ELSE 0 END) AS MOTION
              INTO #a FROM #q
             WHERE ISNULL(LGPLA, '') <> '' AND ISNULL(ART, '') <> ''
             GROUP BY RDC, LGPLA, ART"""))
        conn.execute(text("SELECT DISTINCT ART INTO #arts FROM #a"))
        conn.execute(text(f"""
            SELECT a.ART, MIN(p.MAJ_CAT) AS MAJ_CAT, MIN(p.SZ) AS SZ, MIN(p.SEG) AS SEG, MIN(p.DIV) AS DIV,
                   MIN(p.SUB_DIV) AS SUB_DIV, MIN(p.SSN) AS SSN, MIN(CAST(p.GEN_ART_NUMBER AS NVARCHAR(40))) AS GEN_ART_NUMBER,
                   MIN(p.CLR) AS CLR
              INTO #map
              FROM #arts a JOIN {S.q(S.PRODUCT)} p ON p.ARTICLE_NUMBER = TRY_CAST(a.ART AS BIGINT)
             GROUP BY a.ART"""))
        conn.execute(text(f"""
            SELECT a.RDC, a.LGTYP, a.LGTYPS, a.LPTYP, a.LGPLA, a.BIN, a.ART, a.QTY, a.QTY_TOTAL, a.VERME, a.QUANTS, a.MIN_Q,
                   a.BAD_UOM, a.MOTION,
                   CAST(ISNULL(UPPER(LTRIM(RTRIM(m.MAJ_CAT))), '{UNMAPPED}') AS NVARCHAR(200)) AS MAJ_CAT,
                   CAST(ISNULL(NULLIF(UPPER(LTRIM(RTRIM(m.SZ))), ''), 'A') AS NVARCHAR(50)) AS SZ,
                   m.SEG, m.DIV, m.SUB_DIV, UPPER(LTRIM(RTRIM(m.SSN))) AS SSN, m.GEN_ART_NUMBER, m.CLR,
                   CAST(CASE WHEN m.ART IS NULL THEN 0 ELSE 1 END AS BIT) AS MAPPED
              INTO #src FROM #a a LEFT JOIN #map m ON m.ART = a.ART"""))
        stamp, age, run_id, stamp_kind = _stamp(conn, t, cols)
        info.update(table=t, source_rows=conn.execute(text(f"SELECT COUNT_BIG(*) FROM {S.q(t)} WITH (NOLOCK)")).scalar(),
                    pulled_at=stamp, age_hrs=age, stamp_kind=stamp_kind, run_id=run_id,
                    has_bin_type="LPTYP" in cols, rdc_lgtyp=p["rdc_lgtyp"], bin_types=p["bin_types"] or ["*"],
                    quants_read=J.jsonable(conn.execute(text("SELECT SUM(QUANTS) FROM #q")).scalar()) or 0,
                    units_read=J.jsonable(conn.execute(text(f"SELECT SUM(ISNULL({basis}, 0)) FROM #q")).scalar()) or 0)
    else:
        if not S.exists(conn, S.GRT_BIN_MASTER):
            raise ValueError("GRT ALC has no Bin Master loaded (ARS_B2B_BIN_MASTER is missing)")
        where = f"WHERE BIN_RDC IN ({_in(p['rdcs'])})" if p["rdcs"] else ""
        conn.execute(text(f"""
            SELECT UPPER(BIN_RDC) AS RDC, CAST(NULL AS NVARCHAR(10)) AS LGTYP, 1 AS LGTYPS,
                   CAST(CASE WHEN BIN LIKE BIN_RDC + '-%' THEN SUBSTRING(BIN, LEN(BIN_RDC) + 2, 60) ELSE BIN END AS NVARCHAR(40)) AS LGPLA,
                   CAST(UPPER(BIN) AS NVARCHAR(60)) AS BIN, CAST(ART AS NVARCHAR(40)) AS ART,
                   CAST(SUM(QTY) AS DECIMAL(18,3)) AS QTY, CAST(SUM(QTY) AS DECIMAL(18,3)) AS QTY_TOTAL,
                   CAST(SUM(QTY) AS DECIMAL(18,3)) AS VERME, COUNT(*) AS QUANTS, MIN(QTY) AS MIN_Q, 0 AS BAD_UOM,
                   CAST(NULL AS NVARCHAR(10)) AS LPTYP, 0 AS MOTION,
                   CAST(UPPER(LTRIM(RTRIM(MIN(MAJ_CAT)))) AS NVARCHAR(200)) AS MAJ_CAT,
                   CAST(ISNULL(NULLIF(UPPER(LTRIM(RTRIM(MIN([SIZE])))), ''), 'A') AS NVARCHAR(50)) AS SZ,
                   MIN(SEG) AS SEG, MIN(DIV) AS DIV, MIN(SUB_DIV) AS SUB_DIV, UPPER(MIN(SEASON)) AS SSN,
                   CAST(NULL AS NVARCHAR(40)) AS GEN_ART_NUMBER, CAST(NULL AS NVARCHAR(60)) AS CLR, CAST(1 AS BIT) AS MAPPED
              INTO #src FROM {S.q(S.GRT_BIN_MASTER)} WITH (NOLOCK) {where}
             GROUP BY BIN_RDC, BIN, ART"""))
        g = J.one(conn, f"SELECT MAX(UPLOAD_ID) AS UPLOAD_ID, COUNT_BIG(*) AS ROWS_N FROM {S.q(S.GRT_BIN_MASTER)} WITH (NOLOCK)")
        info.update(table=S.GRT_BIN_MASTER, upload_id=g["UPLOAD_ID"], source_rows=g["ROWS_N"], pulled_at=None,
                    units_read=J.jsonable(conn.execute(text("SELECT SUM(QTY) FROM #src")).scalar()) or 0)

    # one row per bin
    conn.execute(text("""
        SELECT BIN, MIN(RDC) AS RDC, MIN(LGTYP) AS LGTYP, MAX(LGTYPS) AS LGTYPS, MIN(LPTYP) AS LPTYP, MIN(LGPLA) AS LGPLA,
               COUNT(*) AS ROWS_N, COUNT(DISTINCT MAJ_CAT) AS KEYS_MJ, COUNT(DISTINCT MAJ_CAT + '|' + SZ) AS KEYS_SZ,
               SUM(QTY) AS QTY, SUM(CASE WHEN MAPPED = 0 THEN QTY ELSE 0 END) AS QTY_UNMAPPED,
               MAX(BAD_UOM) AS BAD_UOM, MAX(MOTION) AS MOTION, MIN(MIN_Q) AS MIN_Q, SUM(QUANTS) AS QUANTS,
               CAST(NULL AS NVARCHAR(200)) AS TOP_MAJ_CAT, CAST(NULL AS NVARCHAR(30)) AS REASON
          INTO #b FROM #src GROUP BY BIN"""))
    conn.execute(text("""
        UPDATE b SET TOP_MAJ_CAT = t.MAJ_CAT FROM #b b JOIN (
            SELECT BIN, MAJ_CAT, ROW_NUMBER() OVER (PARTITION BY BIN ORDER BY SUM(QTY) DESC, MAJ_CAT) AS RN
              FROM #src GROUP BY BIN, MAJ_CAT) t ON t.BIN = b.BIN AND t.RN = 1"""))

    # the filters, in order — the first that matches gives the reason
    def mark(reason: str, cond: str, prm: Optional[dict] = None):
        conn.execute(text(f"UPDATE b SET REASON = '{reason}' FROM #b b WHERE b.REASON IS NULL AND ({cond})"), prm or {})

    if S.exists(conn, S.BIN_LOCK):
        mark("LOCKED", f"EXISTS (SELECT 1 FROM {S.q(S.BIN_LOCK)} l WHERE l.BIN = b.BIN AND l.STATUS = 'ACTIVE')")
    mark("IN_MOTION", "b.MOTION = 1")
    grt_session = None
    if S.exists(conn, S.GRT_BIN_PLAN) and S.exists(conn, S.GRT_SESSION):
        grt_session = conn.execute(text(f"""SELECT MAX(SESSION_ID) FROM {S.q(S.GRT_SESSION)}
                                            WHERE STATUS = 'DONE' AND ISNULL(DRY_RUN, 0) = 0""")).scalar()
    info["grt_session"] = grt_session
    conn.execute(text("CREATE TABLE #grt (BIN NVARCHAR(60) COLLATE DATABASE_DEFAULT PRIMARY KEY)"))
    if grt_session:
        conn.execute(text(f"""INSERT INTO #grt (BIN) SELECT DISTINCT UPPER(BIN) FROM {S.q(S.GRT_BIN_PLAN)}
                              WHERE SESSION_ID = :s AND ROW_TYPE = 'ALLOC'"""), {"s": grt_session})
        if p["exclude_grt_picked"]:
            mark("GRT_PICKED", "EXISTS (SELECT 1 FROM #grt g WHERE g.BIN = b.BIN)")
    pasted_out = [clean_code(x) for x in str(p["bins_out"] or "").replace(",", " ").split() if x.strip()]
    pasted_in = [clean_code(x) for x in str(p["bins_in"] or "").replace(",", " ").split() if x.strip()]
    _temp_list(conn, "#lex", pasted_out, 60)
    _temp_list(conn, "#lin", pasted_in, 60)
    _temp_list(conn, "#pex", p["patterns_out"])
    _temp_list(conn, "#pin", p["patterns_in"])
    _temp_list(conn, "#cex", p["cats_out"], 200)
    _temp_list(conn, "#cin", p["cats_in"], 200)
    _temp_list(conn, "#sin", p["seasons"], 20)
    if pasted_out:
        mark("PASTE_EXCLUDE", "EXISTS (SELECT 1 FROM #lex x WHERE x.V = b.BIN OR x.V = b.LGPLA)")
    if pasted_in:
        mark("NOT_IN_LIST", "NOT EXISTS (SELECT 1 FROM #lin x WHERE x.V = b.BIN OR x.V = b.LGPLA)")
    if p["patterns_out"]:
        mark("PATTERN_EXCLUDE", "EXISTS (SELECT 1 FROM #pex x WHERE b.LGPLA LIKE x.V OR b.BIN LIKE x.V)")
    if p["patterns_in"]:
        mark("PATTERN_FILTER", "NOT EXISTS (SELECT 1 FROM #pin x WHERE b.LGPLA LIKE x.V OR b.BIN LIKE x.V)")
    if p["cats_out"]:
        mark("CATEGORY_EXCLUDE", "EXISTS (SELECT 1 FROM #src s JOIN #cex x ON x.V = s.MAJ_CAT WHERE s.BIN = b.BIN)")
    if p["cats_in"]:
        mark("CATEGORY_FILTER", "NOT EXISTS (SELECT 1 FROM #src s JOIN #cin x ON x.V = s.MAJ_CAT WHERE s.BIN = b.BIN)")
    if p["seasons"]:
        mark("SEASON_FILTER", "NOT EXISTS (SELECT 1 FROM #src s JOIN #sin x ON x.V = s.SSN WHERE s.BIN = b.BIN)")
    if not p["keep_unmapped"]:
        mark("UNMAPPED", "b.QTY_UNMAPPED > 0")
    mark("NON_EA", "b.BAD_UOM = 1")
    mark("NEGATIVE", "b.MIN_Q < 0")
    mark("SMALL_BIN", "b.QTY < :mn", {"mn": p["min_qty"]})
    if p["max_qty"] > 0:
        mark("BIG_BIN", "b.QTY > :mx", {"mx": p["max_qty"]})
    return info


def _summary(conn, info: Dict[str, Any]) -> Dict[str, Any]:
    tot = J.one(conn, """
        SELECT COUNT(*) AS BINS, SUM(CASE WHEN REASON IS NULL THEN 1 ELSE 0 END) AS BINS_IN,
               SUM(QTY) AS UNITS, SUM(CASE WHEN REASON IS NULL THEN QTY ELSE 0 END) AS UNITS_IN,
               SUM(CASE WHEN REASON IS NULL THEN QTY_UNMAPPED ELSE 0 END) AS UNITS_UNMAPPED_IN,
               SUM(CASE WHEN REASON IS NULL AND QTY_UNMAPPED > 0 THEN 1 ELSE 0 END) AS BINS_WITH_UNMAPPED,
               AVG(CASE WHEN REASON IS NULL THEN CAST(QTY AS FLOAT) END) AS AVG_UNITS,
               AVG(CASE WHEN REASON IS NULL THEN CAST(KEYS_MJ AS FLOAT) END) AS AVG_CATS,
               MAX(CASE WHEN REASON IS NULL THEN QTY END) AS MAX_UNITS,
               SUM(CASE WHEN QUANTS > ROWS_N THEN 1 ELSE 0 END) AS BINS_MULTI_QUANT,
               SUM(CASE WHEN LGTYPS > 1 THEN 1 ELSE 0 END) AS BINS_TWO_TYPES
          FROM #b""") or {}
    tot["CATEGORIES_IN"] = conn.execute(text(
        "SELECT COUNT(DISTINCT s.MAJ_CAT) FROM #src s JOIN #b b ON b.BIN = s.BIN WHERE b.REASON IS NULL")).scalar()
    tot["ARTICLES_UNMAPPED"] = conn.execute(text(
        "SELECT COUNT(DISTINCT s.ART) FROM #src s JOIN #b b ON b.BIN = s.BIN WHERE b.REASON IS NULL AND s.MAPPED = 0")).scalar()
    tot["UNITS_HELD"] = J.jsonable(conn.execute(text(
        "SELECT SUM(CASE WHEN QTY_TOTAL > VERME THEN QTY_TOTAL - VERME ELSE 0 END) FROM #src")).scalar()) or 0
    by_reason = J.rows(conn, "SELECT REASON, COUNT(*) AS BINS, SUM(QTY) AS UNITS FROM #b WHERE REASON IS NOT NULL GROUP BY REASON ORDER BY 2 DESC")
    by_rdc = J.rows(conn, """SELECT RDC, SUM(CASE WHEN REASON IS NULL THEN 1 ELSE 0 END) AS BINS_IN, COUNT(*) AS BINS,
                                    SUM(CASE WHEN REASON IS NULL THEN QTY ELSE 0 END) AS UNITS_IN FROM #b GROUP BY RDC ORDER BY RDC""")
    by_cat = J.rows(conn, """SELECT TOP 40 s.MAJ_CAT, COUNT(DISTINCT s.BIN) AS BINS, SUM(s.QTY) AS UNITS
                               FROM #src s JOIN #b b ON b.BIN = s.BIN WHERE b.REASON IS NULL
                              GROUP BY s.MAJ_CAT ORDER BY 3 DESC""")
    grt_overlap = conn.execute(text("SELECT COUNT(*) FROM #b b JOIN #grt g ON g.BIN = b.BIN")).scalar()
    return {"totals": {k: J.jsonable(v) for k, v in tot.items()}, "by_reason": by_reason, "by_rdc": by_rdc,
            "by_category": by_cat, "grt_overlap_bins": grt_overlap, "source": info}


def _checks(summary: Dict[str, Any], p: Dict[str, Any], settings: Dict[str, Any], info: Dict[str, Any]) -> List[Dict[str, Any]]:
    from app.services.bba_scope_service import chk
    t, out = summary["totals"], []
    reasons = {r["REASON"]: r for r in summary["by_reason"]}
    if not t.get("BINS_IN"):
        out.append(chk("IV_EMPTY", "block", "No bin is left to allocate", 0, [],
                       "Check the RDC, storage-type and bin-type choices, or refresh the SAP pull."))
    if info["source"] == "SAP_LQUA":
        lim, age = float(settings["INV_MAX_AGE_HRS"]), info.get("age_hrs")
        if age is None or age > lim:
            out.append(chk("IV_STALE", "block", f"The LQUA data is older than {lim:g} h"
                           + (f" ({age:.1f} h, by {info.get('stamp_kind')})" if age is not None else " (no time stamp)"), 1,
                           [info.get("pulled_at")], "Run the LQUA pull again (SAP data reloads daily ~01:05 IST), then build."))
        if (info.get("source_rows") or 0) <= 10_000:
            out.append(chk("IV_SAMPLE", "warn", f"{info['table']} holds only {info.get('source_rows') or 0:,} quants — "
                           "it looks like a sample pull, not the warehouse", info.get("source_rows") or 0, [],
                           "Set up the full LQUA pull (prerequisite P0)."))
    if t.get("ARTICLES_UNMAPPED"):
        out.append(chk("IV_UNMAPPED", "warn", "Articles in bins that the product master does not know — they travel "
                       "with their bin but match no requirement", t["ARTICLES_UNMAPPED"],
                       [f"{t.get('UNITS_UNMAPPED_IN') or 0:,.0f} units in {t.get('BINS_WITH_UNMAPPED') or 0} bins"], None))
    for code, level, title in (("NON_EA", "warn", "Bins left out: a quant not in EA"),
                               ("NEGATIVE", "warn", "Bins left out: a negative quant")):
        if code in reasons:
            out.append(chk(f"IV_{code}", level, title, reasons[code]["BINS"], [], None))
    if "LOCKED" in reasons:
        out.append(chk("IV_LOCKED", "note", "Bins skipped: held by approved BIN2BIN sessions", reasons["LOCKED"]["BINS"], [], None))
    if "IN_MOTION" in reasons:
        out.append(chk("IV_IN_MOTION", "note", "Bins skipped: stock moving in or out (putaway or pick open) — a whole-bin "
                       "move must not take half of it", reasons["IN_MOTION"]["BINS"], [f"{reasons['IN_MOTION']['UNITS'] or 0:,.0f} units"], None))
    ov = summary.get("grt_overlap_bins") or 0
    if ov:
        if p["exclude_grt_picked"]:
            out.append(chk("IV_GRT_CONFLICT", "note", f"Bins skipped: picked by GRT ALC session {info.get('grt_session')}",
                           ov, [], None))
        else:
            out.append(chk("IV_GRT_CONFLICT", "warn", f"Bins also picked by GRT ALC session {info.get('grt_session')} — "
                           "the same stock could be sent twice", ov, [], "Switch on 'skip GRT-picked bins'."))
    if t.get("UNITS_HELD"):
        out.append(chk("IV_BLOCKED", "note", "Units held in quants (total − available) — not counted", t["UNITS_HELD"], [], None))
    if t.get("BINS_MULTI_QUANT"):
        out.append(chk("IV_MULTI_QUANT", "note", "Bins where one article sits in several quants — summed",
                       t["BINS_MULTI_QUANT"], [], None))
    if t.get("BINS_TWO_TYPES"):
        out.append(chk("IV_LGTYP_MIX", "note", "Bin codes found under two storage types — treated as one bin",
                       t["BINS_TWO_TYPES"], [], None))
    return out


def preview(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The same staging as a build, on temp tables only — writes nothing."""
    settings = bba_settings.get_all_safe()
    p = clean_params(params, settings)
    t0 = time.perf_counter()
    with data_engine.connect() as conn:
        info = _stage(conn, p)
        summary = _summary(conn, info)
        bins = J.rows(conn, """SELECT TOP 300 BIN, RDC AS BIN_RDC, LGTYP, LPTYP, ROWS_N, KEYS_MJ, QTY, QTY_UNMAPPED, TOP_MAJ_CAT,
                                      CASE WHEN REASON IS NULL THEN 1 ELSE 0 END AS INCLUDED, REASON AS EXCLUDE_REASON
                                 FROM #b ORDER BY CASE WHEN REASON IS NULL THEN 0 ELSE 1 END, BIN""")
    return {"params": p, "summary": summary, "checks": _checks(summary, p, settings, info), "bins": bins,
            "age_hrs": info.get("age_hrs"), "seconds": round(time.perf_counter() - t0, 1)}


def start_build(params: Optional[Dict[str, Any]], user: Optional[str]) -> int:
    """Start a build as a background job; returns its BUILD_ID at once."""
    S.ensure_tables()
    settings = bba_settings.get_all()
    p = clean_params(params, settings)
    control = Control()
    with J.job_slot():
        with data_engine.begin() as conn:
            build_id = conn.execute(text(f"""
                INSERT INTO {S.q(S.BUILD)} (KIND, STATUS, SOURCE, PARAMS_JSON, PROGRESS, PROGRESS_PCT, CREATED_BY)
                OUTPUT INSERTED.BUILD_ID VALUES ('INV', 'RUNNING', :src, :p, 'Starting', 0, :by)"""),
                {"src": p["source"], "p": J.dumps(p), "by": user}).scalar()
        J.start_job("INV", build_id, _run_build, (build_id, p, settings, control), control)
    return build_id


def _run_build(build_id: int, p: Dict[str, Any], settings: Dict[str, Any], control: Control) -> None:
    t0 = time.perf_counter()
    try:
        released = None
        if p["source"] == "SAP_LQUA":
            # a locked bin the latest LQUA shows empty has left: DISPATCHED, before LOCKED is read
            try:
                from app.services import bba_approve_service as A
                released = A.auto_release(f"system (inventory build {build_id})")
            except Exception as e:  # noqa: BLE001 — never fails the build
                logger.warning(f"[bba] inventory build {build_id}: bin-lock auto-release skipped: {e}")
        with data_engine.connect() as conn:
            trans = conn.begin()
            try:
                J.update_build(build_id, PROGRESS=f"Reading {p['source']}", PROGRESS_PCT=10)
                info = _stage(conn, p)
                info["locks_dispatched"] = (released or {}).get("dispatched")
                if control.cancel.is_set():
                    raise InterruptedError()
                J.update_build(build_id, PROGRESS="Writing bins", PROGRESS_PCT=60)
                conn.execute(text(f"""
                    INSERT INTO {S.q(S.BIN)} (BUILD_ID, BIN, BIN_RDC, LGTYP, LPTYP, LGPLA, ROWS_N, KEYS_MJ, KEYS_SZ, QTY,
                                             QTY_UNMAPPED, TOP_MAJ_CAT, INCLUDED, EXCLUDE_REASON)
                    SELECT :b, BIN, RDC, LGTYP, LPTYP, LGPLA, ROWS_N, KEYS_MJ, KEYS_SZ, CAST(ROUND(QTY, 0) AS INT),
                           CAST(ROUND(QTY_UNMAPPED, 0) AS INT), TOP_MAJ_CAT, CASE WHEN REASON IS NULL THEN 1 ELSE 0 END, REASON
                      FROM #b"""), {"b": build_id})
                conn.execute(text(f"""
                    INSERT INTO {S.q(S.BIN_STOCK)} (BUILD_ID, BIN, ART, GEN_ART_NUMBER, CLR, SEG, DIV, SUB_DIV, MAJ_CAT, SZ, SSN,
                                                   QTY, QTY_TOTAL, MAPPED)
                    SELECT :b, BIN, ART, GEN_ART_NUMBER, CLR, SEG, DIV, SUB_DIV, MAJ_CAT, SZ, SSN,
                           CAST(ROUND(QTY, 0) AS INT), CAST(ROUND(QTY_TOTAL, 0) AS INT), MAPPED FROM #src"""), {"b": build_id})
                if control.cancel.is_set():
                    raise InterruptedError()
                J.update_build(build_id, PROGRESS="Checking", PROGRESS_PCT=85)
                summary = _summary(conn, info)
                checks = _checks(summary, p, settings, info)
                # IV_RECON (must pass): what was written = what was staged, bin rows and stock rows
                w = J.one(conn, f"""SELECT (SELECT SUM(CAST(QTY AS BIGINT)) FROM {S.q(S.BIN)} WHERE BUILD_ID = :b) AS BIN_Q,
                                           (SELECT SUM(CAST(QTY AS BIGINT)) FROM {S.q(S.BIN_STOCK)} WHERE BUILD_ID = :b) AS STOCK_Q,
                                           (SELECT SUM(CAST(ROUND(QTY, 0) AS BIGINT)) FROM #src) AS SRC_Q""", {"b": build_id})
                from app.services.bba_scope_service import chk
                if not (w["BIN_Q"] == w["STOCK_Q"] == w["SRC_Q"]):
                    checks.append(chk("IV_RECON", "block", "Written units do not reconcile with the source", 1,
                                      [w], "Report this — nothing was saved."))
                blocked = [c for c in checks if c["level"] == "block"]
                if blocked:
                    trans.rollback()
                    J.update_build(build_id, STATUS="FAILED", CHECKS_JSON=J.dumps(checks), SUMMARY_JSON=J.dumps(summary),
                                   SRC_JSON=J.dumps(info), ERROR="; ".join(c["title"] for c in blocked),
                                   PROGRESS="Blocked by a check — nothing saved", PROGRESS_PCT=100, FINISHED_AT=J.NOW,
                                   SECONDS=round(time.perf_counter() - t0, 1))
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
        J.update_build(build_id, STATUS="DONE", CHECKS_JSON=J.dumps(checks), SUMMARY_JSON=J.dumps(summary),
                       SRC_JSON=J.dumps(info), ROW_COUNT=summary["totals"].get("BINS_IN") or 0,
                       PROGRESS="Done", PROGRESS_PCT=100, FINISHED_AT=J.NOW, SECONDS=round(time.perf_counter() - t0, 1))
    except InterruptedError:
        J.update_build(build_id, STATUS="CANCELLED", PROGRESS="Cancelled — nothing saved", FINISHED_AT=J.NOW,
                       SECONDS=round(time.perf_counter() - t0, 1))
    except Exception as e:  # noqa: BLE001
        logger.error(f"[bba] inventory build {build_id} failed: {e}\n{traceback.format_exc()}")
        J.update_build(build_id, STATUS="FAILED", ERROR=str(e)[:4000], PROGRESS="Failed — nothing saved",
                       FINISHED_AT=J.NOW, SECONDS=round(time.perf_counter() - t0, 1))


def bins(build_id: int, included: Optional[bool] = None, search: Optional[str] = None, top: int = 500) -> List[Dict[str, Any]]:
    where, prm = ["BUILD_ID = :b"], {"b": build_id}
    if included is not None:
        where.append(f"INCLUDED = {1 if included else 0}")
    if search:
        where.append("(BIN LIKE :s OR TOP_MAJ_CAT LIKE :s OR EXCLUDE_REASON LIKE :s)")
        prm["s"] = f"%{search.strip()}%"
    with data_engine.connect() as conn:
        return J.rows(conn, f"SELECT TOP ({int(top)}) * FROM {S.q(S.BIN)} WHERE {' AND '.join(where)} "
                            "ORDER BY INCLUDED DESC, BIN", prm)


def bin_contents(build_id: int, bin_code: str) -> Dict[str, Any]:
    with data_engine.connect() as conn:
        head = J.one(conn, f"SELECT * FROM {S.q(S.BIN)} WHERE BUILD_ID = :b AND BIN = :c", {"b": build_id, "c": bin_code})
        rows = J.rows(conn, f"SELECT ART, GEN_ART_NUMBER, CLR, SEG, DIV, SUB_DIV, MAJ_CAT, SZ, SSN, QTY, QTY_TOTAL, MAPPED "
                            f"FROM {S.q(S.BIN_STOCK)} WHERE BUILD_ID = :b AND BIN = :c ORDER BY ART", {"b": build_id, "c": bin_code})
    if not head:
        raise ValueError(f"Bin {bin_code} is not in inventory build {build_id}")
    return {"bin": head, "rows": rows}
