"""MSA vs Alloc Review — the options with MSA left after the run, and how many of
them would still pass the run's TBL size check.

User 2026-11-26: "add opt cnt of msa_rem opt beat condition of tbl vs all means
4/15. means 4 opt available >= Size check condition against complete count of opt
including all. add hoover on that how many store have opt_status based as well as
available option available for means how many stores can cover with that opt".

Per option (MAJ_CAT × GEN_ART_NUMBER × CLR) of the run's MSA snapshot, every RDC:
    MSA     Σ FNL_Q — the free stock the run read
    USED    Σ POOL_CONSUMED of the allocator rows (shipped + held)
    LEFT    MSA − USED (the MAJ_CAT's Σ over its options = its MSA_REM)
    size    left(size) = Σ over the size's articles (ARTICLE_NUMBER = VAR_ART) of
            FNL_Q − POOL_CONSUMED; a size is left when that is > 0
An option counts when LEFT ≥ 1 (OPTS). The TBL size check on what is left, the
run's own (its request's tbl_size_check, as listing._size_checks reads it):
    CONT    SHARE = Σ company CONT (Master_CONT_SZ, ST_CD 'CO') of the planned real
            sizes left ÷ Σ CONT of every planned real size (A / NA left out); passes
            when SHARE ≥ size_cont_threshold — the engine's R07_SIZE_CONT_LIVE with the
            company plan in place of each store's own (a store with its own plan can
            judge an option apart)
    COUNT   sizes left ÷ the option's sizes ≥ size_threshold and sizes left ≥
            min_size_count — R07_SIZE_RATIO_LIVE
    not judged, so passing (the engine does not stop them either): an A / NA size
            left (a full option), a MAJ_CAT with no company plan or SZ_APPLICABLE 'N',
            the check off (threshold 0); JUDGED = 0
OPTS_OK = the options that pass. Stores (the hover): the option's listing rows at
stores with a display (MJ_DISP_Q > 0) by OPT_STATUS after the run
(msa_option_status.opt_status_expr: NL RL WRL UNQ MIX L, else OTHER).
CAN_COVER = FLOOR(LEFT ÷ AVG_MBQ): how many stores the stock left could fill to one
option MBQ, AVG_MBQ = the option's average OPT_MBQ over those stores (OPT_MBQ > 0),
else the MAJ_CAT's.

SZ_ROWS (the hover of SIZE CONT % LEFT): [size, company plan CONT %, MSA at the run, used, left]
for every size of the option and every planned real size (a planned size the option has no
article in: MSA 0).
Stored once per batch (OPT_TABLE, rows with LEFT ≥ 1; OPTB_TABLE = for which build and row
layout ROWS_V, with the check used) — one read of the MSA snapshot, the allocator rows and the
listing (~15–40 s on HOPC866); a rebuild of the review (new FINISHED_AT) reads again.
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import msa_alloc_review as mar
from app.services import msa_option_status as mos

OPT_TABLE = "ARS_RPT_MSA_ALLOC_OPTREM"
OPTB_TABLE = "ARS_RPT_MSA_ALLOC_OPTREMB"
GH_TABLE = "ARS_GRID_HIERARCHY"                 # SZ_APPLICABLE per MAJ_CAT
OS_KEYS = mos.OPT_STATUSES + ("OTHER",)
ROWS_V = 2                                      # row layout (2: SZ_ROWS) — part of BUILT_FOR, so a new layout reads again
SZ_FULL = mos.SZ_FULL

_DDL = [
    f"""IF OBJECT_ID('dbo.{OPT_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{OPT_TABLE} (
    BATCH_ID        NVARCHAR(100) NOT NULL,
    MAJ_CAT         NVARCHAR(200) NOT NULL,
    GEN_ART_NUMBER  NVARCHAR(60)  NOT NULL,
    CLR             NVARCHAR(120) NOT NULL,
    MSA             FLOAT NULL,
    USED            FLOAT NULL,
    LEFT_Q          FLOAT NULL,
    SIZES           INT NULL,
    SIZES_LEFT      INT NULL,
    SHARE           FLOAT NULL,
    PASS            BIT NULL,
    JUDGED          BIT NULL,
    SZ_LEFT         NVARCHAR(400) NULL,
    SZ_GONE         NVARCHAR(400) NULL,
    STORES          INT NULL,
    OS_NL INT NULL, OS_RL INT NULL, OS_WRL INT NULL, OS_UNQ INT NULL, OS_MIX INT NULL, OS_L INT NULL, OS_OTHER INT NULL,
    AVG_MBQ         FLOAT NULL,
    CAN_COVER       INT NULL,
    INDEX IX_{OPT_TABLE}_B (BATCH_ID, MAJ_CAT)
)""",
    f"""IF COL_LENGTH('dbo.{OPT_TABLE}', 'SZ_ROWS') IS NULL
ALTER TABLE dbo.{OPT_TABLE} ADD SZ_ROWS NVARCHAR(MAX) NULL""",
    f"""IF OBJECT_ID('dbo.{OPTB_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{OPTB_TABLE} (
    BATCH_ID   NVARCHAR(100) NOT NULL,
    BUILT_FOR  NVARCHAR(40)  NULL,
    ROWS_N     INT NULL,
    SECONDS    FLOAT NULL,
    CHECK_JSON NVARCHAR(400) NULL,
    BUILT_AT   DATETIME2 NOT NULL DEFAULT SYSDATETIME()
)""",
]
_ready = False
_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def ensure(conn) -> None:
    global _ready
    if _ready:
        return
    mar.ensure_tables(conn)
    for ddl in _DDL:
        conn.execute(text(ddl))
    conn.commit()
    _ready = True


def _lock(batch_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(batch_id, threading.Lock())


def _f(v) -> float:
    try:
        x = float(v) if v is not None else 0.0
        return x if math.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _ga(v) -> str:
    """GEN_ART_NUMBER as text, the same from every table (12345.0 → 12345)."""
    try:
        return str(int(float(str(v).strip())))
    except (TypeError, ValueError):
        return str(v or "").strip()


def _art(v):
    """An article number (MSA ARTICLE_NUMBER = allocator VAR_ART) as one key: a number when it
    reads as one (12345 / '12345' / 12345.0), else its text."""
    if v is None:
        return None
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return str(v).strip().upper() or None


def _key(mc, ga, clr) -> Tuple[str, str, str]:
    return (str(mc or "").strip().upper(), _ga(ga), str(clr or "").strip().upper())


def size_check_of(req: Dict[str, Any]) -> Dict[str, Any]:
    """The run's TBL size check from its request — the same reading as
    api/v1/endpoints/listing._size_checks: CONT (default) = the size CONT % share
    (a value above 1 is a percent), COUNT = size_threshold + min_size_count."""
    mode = str(req.get("tbl_size_check") or "").strip().upper()
    mode = mode if mode in ("CONT", "COUNT") else "CONT"
    if mode == "CONT":
        x = _f(req.get("size_cont_threshold"))
        x = x / 100.0 if x > 1 else x
        return {"mode": "CONT", "cont": max(min(x, 1.0), 0.0), "ratio": 0.0, "min": 0}
    return {"mode": "COUNT", "cont": 0.0, "ratio": max(_f(req.get("size_threshold")), 0.0),
            "min": max(int(_f(req.get("min_size_count"))), 0)}


def run_size_check(conn, batch_id: str) -> Dict[str, Any]:
    try:
        rj = conn.execute(text(f"SELECT REQUEST_JSON FROM {mar.SESSIONS_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b"),
                          {"b": batch_id}).scalar()
        req = json.loads(rj) if rj else {}
    except Exception:
        req = {}
    return size_check_of(req if isinstance(req, dict) else {})


def judge(sizes: Dict[str, float], plan: Optional[Dict[str, float]], chk: Dict[str, Any],
          sz_app_n: bool = False) -> Dict[str, Any]:
    """One option's sizes left after the run against the run's TBL size check.
    sizes = {size: qty left (MSA − used, every RDC)}; plan = the MAJ_CAT's company
    plan {size: CONT}. → SIZES, SIZES_LEFT, SHARE (CONT mode, 0–1), PASS, JUDGED,
    SZ_LEFT / SZ_GONE (size lists)."""
    left = {z for z, q in sizes.items() if q > 0}
    full_left = left & set(SZ_FULL)
    if full_left:                                     # an A / NA article left is the whole option in one
        return {"SIZES": 1, "SIZES_LEFT": 1, "SZ_LEFT": ", ".join(sorted(left, key=mos.sz_key)), "SZ_GONE": None,
                "SHARE": 1.0, "JUDGED": False, "PASS": True}
    real = {z for z in sizes if z not in SZ_FULL}
    plan_real = {z: c for z, c in (plan or {}).items() if c > 0 and z not in SZ_FULL}
    base = sum(plan_real.values())
    if chk["mode"] == "CONT" and plan_real:
        all_sz = set(plan_real) | left                # planned sizes + any other size left
    else:
        all_sz = set(real) or set(sizes)
    out = {"SIZES": len(all_sz), "SIZES_LEFT": len(left & all_sz),
           "SZ_LEFT": ", ".join(sorted(left, key=mos.sz_key)) or None,
           "SZ_GONE": ", ".join(sorted(all_sz - left, key=mos.sz_key)) or None, "SHARE": None}
    if chk["mode"] == "CONT":
        if plan_real and base > 0:
            out["SHARE"] = min(sum(c for z, c in plan_real.items() if z in left) / base, 1.0)
        judged = bool(chk["cont"] > 0 and plan_real and base > 0 and not sz_app_n)
        ok = (out["SHARE"] or 0) >= chk["cont"] if judged else bool(left)
    else:
        n = len(real) or len(sizes)
        nl = len(left & real) if real else len(left)
        judged = bool((chk["ratio"] > 0 or chk["min"] > 0) and n and not sz_app_n)
        ok = (nl >= chk["min"] and nl / n >= chk["ratio"]) if judged else bool(left)
    out["JUDGED"], out["PASS"] = judged, bool(ok)
    return out


def company_plan(conn) -> Dict[str, Dict[str, float]]:
    """{MAJ_CAT: {size: CONT}} — Master_CONT_SZ rows of ST_CD 'CO' with CONT > 0 (as
    msa_option_status.size_plan; read here with the review's table check)."""
    if not mar._table_exists(conn, mos.PLAN_TABLE):
        return {}
    out: Dict[str, Dict[str, float]] = {}
    for mc, z, c in conn.execute(text(f"""
            SELECT MAJ_CAT, SZ, MAX(TRY_CAST(CONT AS FLOAT)) FROM [{mos.PLAN_TABLE}] WITH (NOLOCK)
            WHERE UPPER(LTRIM(RTRIM(ST_CD))) = 'CO' GROUP BY MAJ_CAT, SZ""")):
        if _f(c) > 0:
            d = out.setdefault(str(mc or "").strip().upper(), {})
            k = mos.sz_norm(z)
            d[k] = max(d.get(k, 0.0), _f(c))
    return out


def compute(conn, batch_id: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Every option of the run's MSA with LEFT ≥ 1 (see the module note)."""
    src = mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    chk = run_size_check(conn, batch_id)
    mcols = mar._cols(conn, src.msa)
    acols = mar._cols(conn, src.alloc) if src.alloc else set()
    lcols = mar._cols(conn, src.listing)
    by_size = "ARTICLE_NUMBER" in mcols and "VAR_ART" in acols
    p = src.bind()
    art = "M.ARTICLE_NUMBER" if by_size else "CAST(NULL AS NVARCHAR(10))"
    sz = "MAX(M.SZ)" if "SZ" in mcols else "CAST(NULL AS NVARCHAR(50))"
    msa = conn.execute(text(f"""
        SELECT M.MAJ_CAT, M.GEN_ART_NUMBER, M.CLR, {art} AS ART, {sz} AS SZ, SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT)) AS Q
        FROM {mar._q(src.msa)} M WITH (NOLOCK)
        WHERE {src.where('M', 'msa')}
        GROUP BY M.MAJ_CAT, M.GEN_ART_NUMBER, M.CLR{', M.ARTICLE_NUMBER' if by_size else ''}"""), p).fetchall()
    used_v: Dict[Any, float] = defaultdict(float)
    used_o: Dict[tuple, float] = defaultdict(float)
    if src.alloc and "POOL_CONSUMED" in acols:
        if by_size:
            for v, q in conn.execute(text(f"""
                    SELECT A.VAR_ART, SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT))
                    FROM {mar._q(src.alloc)} A WITH (NOLOCK) WHERE {src.where('A', 'alloc')}
                    GROUP BY A.VAR_ART"""), p):
                a = _art(v)
                if a is not None:
                    used_v[a] += _f(q)
        else:
            for mc, ga, clr, q in conn.execute(text(f"""
                    SELECT A.MAJ_CAT, A.GEN_ART_NUMBER, A.CLR, SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT))
                    FROM {mar._q(src.alloc)} A WITH (NOLOCK) WHERE {src.where('A', 'alloc')}
                    GROUP BY A.MAJ_CAT, A.GEN_ART_NUMBER, A.CLR"""), p):
                used_o[_key(mc, ga, clr)] += _f(q)

    opts: Dict[tuple, Dict[str, Any]] = {}
    for mc, ga, clr, a, z, q in msa:
        k = _key(mc, ga, clr)
        o = opts.setdefault(k, {"MAJ_CAT": str(mc or "").strip(), "GEN_ART_NUMBER": _ga(ga),
                                "CLR": str(clr or "").strip(), "MSA": 0.0, "USED": 0.0, "sz": defaultdict(float),
                                "szm": defaultdict(float), "szu": defaultdict(float)})
        u = used_v.get(_art(a), 0.0) if by_size else 0.0
        if by_size:                                   # an article is read once: its pool used goes with it
            used_v.pop(_art(a), None)
        o["MSA"] += _f(q)
        o["USED"] += u
        o["sz"][mos.sz_norm(z)] += _f(q) - u
        o["szm"][mos.sz_norm(z)] += _f(q)
        o["szu"][mos.sz_norm(z)] += u
    if not by_size:
        for k, o in opts.items():
            o["USED"] = used_o.get(k, 0.0)
    keep = {k: o for k, o in opts.items() if o["MSA"] - o["USED"] >= 1}

    # stores by OPT_STATUS after the run, at stores with a display; the option's average OPT_MBQ
    thr, acs = mos.run_os_settings(conn, batch_id)
    os_e = mos.opt_status_expr(lcols, thr, acs)
    disp = mos.display_expr(lcols)
    mbq = "CAST(ISNULL(L.OPT_MBQ, 0) AS FLOAT)" if "OPT_MBQ" in lcols else "CAST(0 AS FLOAT)"
    stores: Dict[tuple, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    mbq_o: Dict[tuple, List[float]] = defaultdict(lambda: [0.0, 0])
    mbq_mc: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0])
    for mc, ga, clr, os_v, n, s_mbq, n_mbq in conn.execute(text(f"""
            SELECT x.MAJ_CAT, x.GA, x.CLR, x.OS, COUNT(*), SUM(CASE WHEN x.MBQ > 0 THEN x.MBQ ELSE 0 END),
                   SUM(CASE WHEN x.MBQ > 0 THEN 1 ELSE 0 END)
            FROM (SELECT L.MAJ_CAT, L.GEN_ART_NUMBER AS GA, L.CLR, {os_e} AS OS, {mbq} AS MBQ
                  FROM {mar._q(src.listing)} L WITH (NOLOCK)
                  WHERE {src.where('L', 'listing')} AND {disp} = 1) x
            GROUP BY x.MAJ_CAT, x.GA, x.CLR, x.OS"""), p):
        k = _key(mc, ga, clr)
        key = mos.opt_status_key(os_v)
        mbq_mc[k[0]][0] += _f(s_mbq)
        mbq_mc[k[0]][1] += int(n_mbq or 0)
        if k not in keep:
            continue
        stores[k][key] += int(n or 0)
        mbq_o[k][0] += _f(s_mbq)
        mbq_o[k][1] += int(n_mbq or 0)

    plans = company_plan(conn)
    sz_n: set = set()
    if mar._table_exists(conn, GH_TABLE):
        try:
            sz_n = {str(r[0] or "").strip().upper() for r in conn.execute(text(
                f"SELECT MAJ_CAT FROM [{GH_TABLE}] WITH (NOLOCK) GROUP BY MAJ_CAT "
                f"HAVING MAX(UPPER(LTRIM(RTRIM(CAST(SZ_APPLICABLE AS NVARCHAR(5)))))) = N'N'")).fetchall()}
        except Exception as ex:                       # no SZ_APPLICABLE column: every MAJ_CAT is judged
            logger.warning(f"[msa-alloc] optrem SZ_APPLICABLE: {ex}")
    rows = []
    for k, o in keep.items():
        left = o["MSA"] - o["USED"]
        j = judge(dict(o["sz"]) if by_size else {"(OPTION)": left}, plans.get(k[0]) if by_size else None,
                  chk, k[0] in sz_n)
        if not by_size:
            j.update({"JUDGED": False, "PASS": True})
        st = stores.get(k, {})
        s_mbq, n_mbq = mbq_o.get(k, [0.0, 0])
        avg = s_mbq / n_mbq if n_mbq else (mbq_mc[k[0]][0] / mbq_mc[k[0]][1] if mbq_mc[k[0]][1] else None)
        plan = plans.get(k[0]) or {}
        sz_rows = [[z, round(plan[z] * 100, 2) if z in plan and z not in SZ_FULL else None,
                    round(o["szm"].get(z, 0.0), 3), round(o["szu"].get(z, 0.0), 3), round(o["sz"].get(z, 0.0), 3)]
                   for z in sorted(set(o["sz"]) | ({z for z in plan if z not in SZ_FULL} if by_size else set()),
                                   key=mos.sz_key)]
        rows.append({"MAJ_CAT": o["MAJ_CAT"], "GEN_ART_NUMBER": o["GEN_ART_NUMBER"], "CLR": o["CLR"], "SZ_ROWS": sz_rows,
                     "MSA": round(o["MSA"], 3), "USED": round(o["USED"], 3), "LEFT_Q": round(left, 3),
                     **j, "STORES": sum(st.values()), **{f"OS_{s}": int(st.get(s, 0)) for s in OS_KEYS},
                     "AVG_MBQ": round(avg, 3) if avg else None,
                     "CAN_COVER": int(math.floor(left / avg)) if avg and avg > 0 else None})
    return rows, {**chk, "by_size": by_size, "plan": "CO"}


_COLS = ("MAJ_CAT", "GEN_ART_NUMBER", "CLR", "MSA", "USED", "LEFT_Q", "SIZES", "SIZES_LEFT", "SHARE", "PASS", "JUDGED",
         "SZ_LEFT", "SZ_GONE", "STORES", *(f"OS_{s}" for s in OS_KEYS), "AVG_MBQ", "CAN_COVER", "SZ_ROWS")
_TYPES = {"MAJ_CAT": "NVARCHAR(200)", "GEN_ART_NUMBER": "NVARCHAR(60)", "CLR": "NVARCHAR(120)", "SZ_LEFT": "NVARCHAR(400)",
          "SZ_GONE": "NVARCHAR(400)", "PASS": "BIT", "JUDGED": "BIT", "SIZES": "INT", "SIZES_LEFT": "INT", "STORES": "INT",
          "CAN_COVER": "INT", "SZ_ROWS": "NVARCHAR(MAX)", **{f"OS_{s}": "INT" for s in OS_KEYS}}


def prepare(conn, batch_id: str) -> Dict[str, Any]:
    """The batch's option rows in OPT_TABLE, read on first use (per build)."""
    ensure(conn)
    build = mar.build_status(conn, batch_id)
    if not build or build.get("STATUS") != "DONE":
        raise RuntimeError("the review of this batch is not built")
    built_for = f"{build.get('FINISHED_AT') or ''}|v{ROWS_V}"

    def have():
        return conn.execute(text(f"SELECT TOP 1 CHECK_JSON FROM {OPTB_TABLE} WITH (NOLOCK) "
                                 f"WHERE BATCH_ID = :b AND BUILT_FOR = :f ORDER BY BUILT_AT DESC"),
                            {"b": batch_id, "f": built_for}).first()

    got = have()
    if not got:
        with _lock(batch_id):
            got = have()
            if not got:
                t0 = time.time()
                rows, chk = compute(conn, batch_id)
                conn.execute(text(f"DELETE FROM {OPT_TABLE} WHERE BATCH_ID = :b"), {"b": batch_id})
                conn.execute(text(f"DELETE FROM {OPTB_TABLE} WHERE BATCH_ID = :b"), {"b": batch_id})
                schema = ", ".join(f"[{c}] {_TYPES.get(c, 'FLOAT')} '$.{c}'" for c in _COLS)
                cols = ", ".join(f"[{c}]" for c in _COLS)
                for i in range(0, len(rows), 5000):           # one statement per 5,000 rows
                    chunk = [{c: (int(r[c]) if c in ("PASS", "JUDGED") and r[c] is not None
                                  else json.dumps(r[c]) if c == "SZ_ROWS" else r[c]) for c in _COLS}
                             for r in rows[i:i + 5000]]
                    conn.execute(text(f"""
                        INSERT INTO {OPT_TABLE} (BATCH_ID, {cols})
                        SELECT :b, {cols} FROM OPENJSON(:j) WITH ({schema})"""),
                                 {"b": batch_id, "j": json.dumps(chunk)})
                secs = round(time.time() - t0, 1)
                conn.execute(text(f"INSERT INTO {OPTB_TABLE} (BATCH_ID, BUILT_FOR, ROWS_N, SECONDS, CHECK_JSON) "
                                  f"VALUES (:b, :f, :n, :s, :c)"),
                             {"b": batch_id, "f": built_for, "n": len(rows), "s": secs, "c": json.dumps(chk)})
                conn.commit()
                logger.info(f"[msa-alloc] options left {batch_id}: {len(rows)} in {secs}s")
                got = have()
    return {"check": json.loads(got[0]) if got and got[0] else {}}


def by_majcat(conn, batch_id: str) -> Dict[str, Any]:
    """Per MAJ_CAT: OPTS (options with MSA left), OPTS_OK (they pass the run's TBL size
    check), the stock left in each, and their stores by OPT_STATUS."""
    p = prepare(conn, batch_id)
    os_all = ", ".join(f"SUM(OS_{s}) AS OS_{s}" for s in OS_KEYS)
    os_ok = ", ".join(f"SUM(CASE WHEN PASS = 1 THEN OS_{s} ELSE 0 END) AS OK_OS_{s}" for s in OS_KEYS)
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT, COUNT(*) AS OPTS, SUM(CASE WHEN PASS = 1 THEN 1 ELSE 0 END) AS OPTS_OK,
               SUM(CASE WHEN JUDGED = 0 THEN 1 ELSE 0 END) AS OPTS_NOT_JUDGED,
               SUM(LEFT_Q) AS LEFT_ALL, SUM(CASE WHEN PASS = 1 THEN LEFT_Q ELSE 0 END) AS LEFT_OK,
               SUM(STORES) AS STORES, SUM(CASE WHEN PASS = 1 THEN STORES ELSE 0 END) AS OK_STORES,
               SUM(CASE WHEN PASS = 1 THEN ISNULL(CAN_COVER, 0) ELSE 0 END) AS CAN_COVER_OK,
               {os_all}, {os_ok}
        FROM {OPT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b GROUP BY MAJ_CAT"""), {"b": batch_id}).mappings().all()
    items = [{k: (v if k == "MAJ_CAT" else _f(v)) for k, v in dict(r).items()} for r in rows]
    return {"items": items, "check": p["check"]}


def options(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """The options with MSA left of one MAJ_CAT, most left first."""
    p = prepare(conn, batch_id)
    rows = conn.execute(text(f"""
        SELECT * FROM {OPT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND MAJ_CAT = :mc
        ORDER BY PASS DESC, LEFT_Q DESC"""), {"b": batch_id, "mc": maj_cat}).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        d.pop("BATCH_ID", None)
        d["PASS"], d["JUDGED"] = bool(d["PASS"]), bool(d["JUDGED"])
        try:                                          # [size, CO plan CONT %, MSA at the run, used, left]
            d["SZ_ROWS"] = json.loads(d.get("SZ_ROWS") or "[]")
        except ValueError:
            d["SZ_ROWS"] = []
        out.append(d)
    return {"items": out, "check": p["check"]}
