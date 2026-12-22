"""
MSA vs Alloc review — the real build on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_msa_alloc_review_sqlserver.py -v

Every table the service touches (snapshots, queue, sessions, Grid Builder,
vw_master_product and the four report tables) is a session temp table: one
pinned connection, and a before_cursor_execute hook rewrites dbo.X / [X] / X
to #X. Nothing persists after the connection closes.

A synthetic run (stores × MAJ_CATs × options, MIX lines, NULL attributes, an
MSA article nobody listed, a MAJ_CAT outside the queue) is parked twice —
once approved (HISTORY), once still PARKED — and built. Every national and
store figure is checked against an independent pandas calculation.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import msa_alloc_review as mar  # noqa: E402
from app.services import msa_alloc_why as why  # noqa: E402
from app.services import msa_alloc_sloc as sloc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = [
    "ARS_LISTING_WORKING_HISTORY", "ARS_LISTING_WORKING_PARKED",
    "ARS_ALLOC_HISTORY", "ARS_ALLOC_PARKED",
    "ARS_MSA_TOTAL_HISTORY", "ARS_MSA_TOTAL_PARKED", "ARS_MSA_TOTAL",
    "ARS_ALLOC_MAJCAT_QUEUE", "ARS_LISTING_SESSIONS", "ARS_GRID_BUILDER", "vw_master_product",
    mar.NAT_TABLE, mar.STORE_TABLE, mar.DRILL_TABLE, mar.BUILD_TABLE,
    mar.WHY_TABLE, mar.WHY_DONE_TABLE, mar.SLOC_TABLE, mar.SLOC_DONE_TABLE, "ARS_STORE_SLOC_SETTINGS", mar.GH_TABLE,
    mar.FIT_TABLE, mar.STOPT_TABLE, "Master_CONT_SZ", "ARS_GRID_MJ_SZ", "ARS_GRID_HIERARCHY",
    mar.GRT_STK_VIEW, mar.PEND_TABLE, "ARS_RPT_MSA_ALLOC_EXCESS", "ARS_RPT_MSA_ALLOC_EXCB",
    "ARS_RPT_MSA_ALLOC_OPTREM", "ARS_RPT_MSA_ALLOC_OPTREMB", "ZZ_SNAP_ID_SRC",
]
SNAP_RE = r"ARS_RPT_MSA_ALLOC_SNAP\w*"       # the run copies (any batch) and their marker table
# Business Rule RPT_REVIEW_SNAP as the page saves it: on, keep 6 runs
SNAP_ON = {"rule_key": "RPT_REVIEW_SNAP", "is_active": True, "rule_value": "6", "value_type": "number",
           "value_min": 1, "value_max": 20}
GRIDS = {"MJ": None, "FAB": "FAB", "CLR": "CLR"}
STORES = ["S1", "S2", "S3", "S4"]
ALC_D_OF = {"S1": 7.0, "S2": 10.0, "S3": 0.0, "S4": 14.0}   # S3: no allocation days -> no sale a day
ST_STATUS_OF = {"S1": "OLD", "S2": "upc ", "S3": "NEW", "S4": None}   # store master status on the listing rows
MAJCATS = ["M_TEES", "M_JEANS", "L_TOP"]           # L_TOP is never queued


def _rewrite(sql: str) -> str:
    sql = re.sub(rf"OBJECT_ID\('dbo\.({SNAP_RE})'", r"OBJECT_ID('tempdb..#\1'", sql)
    sql = re.sub(rf"dbo\.({SNAP_RE})", r"#\1", sql)
    sql = re.sub(rf"\[({SNAP_RE})\]", r"[#\1]", sql)
    sql = re.sub(rf"(?<![#.\w\[])({SNAP_RE})", r"#\1", sql)
    for t in sorted(TABLES, key=len, reverse=True):
        sql = re.sub(rf"OBJECT_ID\('dbo\.{t}'", f"OBJECT_ID('tempdb..#{t}'", sql)
        sql = re.sub(rf"COL_LENGTH\('dbo\.{t}'", f"COL_LENGTH('tempdb..#{t}'", sql)
        sql = re.sub(rf"dbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w]){t}\b", f"#{t}", sql)
    return sql


@pytest.fixture(scope="module")
def engine():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    from urllib.parse import quote_plus

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(conn, cursor, statement, parameters, context, executemany):
        statement = _rewrite(statement)
        if isinstance(parameters, (list, tuple)):
            parameters = type(parameters)(
                (f"tempdb..#{p[4:]}" if isinstance(p, str) and p.startswith("dbo.") else p)
                for p in parameters)
        return statement, parameters

    yield eng
    eng.dispose()


# ---------------------------------------------------------------------------
# Synthetic run
# ---------------------------------------------------------------------------
SKIPS = ["NO_POOL_MSA", " SKIP_PRI_BROKEN(pri=50.0);", "B[TBL.r1.rk4] ship=0 hold=0 msa=5->5; SKIP_MJ_EXHAUSTED",
         "SEC_CAP_MBQ_ZERO[MJ_FAB],SEC_CAP_MBQ_ZERO[MJ_CLR]", " R07_SIZE_RATIO_LIVE;", None]
LISTED_REASONS = ["R06_PRI_100;R09_HEADROOM_TRIVIAL;", "R06_PRI_100;", "R05_REQ_POS;", None]


def _why_columns(listing, alloc, seed=11):
    """Reason columns (listing gates, eligibility, skip reasons, RDC, variant)."""
    rnd = random.Random(seed)
    for r in listing:
        r["0001"] = float(round(r["STK_TTL"] * 0.6))
        r["PEND_ALC"] = r["STK_TTL"] - r["0001"]
        r["0099"] = 7.0
        r["GH_FAB"] = 0 if r["MAJ_CAT"] == "M_JEANS" else 1        # FAB not applied to M_JEANS
        r["GH_MJ"] = 1
        mix = r["CLR"] == "MIX"
        r["MSA_FNL_Q"] = 0.0 if mix else float(rnd.choice([0, 12, 30, 55]))
        r["OPT_REQ"] = float(rnd.choice([0, 2, 5]))
        r["OPT_REQ_ROD"] = None if rnd.random() < 0.3 else r["OPT_REQ"] + rnd.choice([0, 3])
        if r["LISTED_FLAG"] == 1:
            r["ELIG_FLAG"], r["ELIG_REASON"], r["LISTED_REASON"] = 1, "OK", None
        else:
            r["ELIG_FLAG"] = rnd.choice([0, 1, 1])
            r["ELIG_REASON"] = rnd.choice(["no_display", "TBL_SIZE_LT_60 "]) if r["ELIG_FLAG"] == 0 else "OK"
            r["LISTED_REASON"] = rnd.choice(LISTED_REASONS)
    for r in alloc:
        r["RDC"] = "DW01"
        r["VAR_ART"] = f"{r['GEN_ART_NUMBER']}{r['CLR']}{r['SZ']}"
        r["FNL_Q"] = float(20 + len(r["VAR_ART"]) % 3 * 15)     # one pool figure per variant, as in the engine
        if r["SHIP_QTY"] == 0:
            r["SKIP_REASON"] = rnd.choice(SKIPS)
        elif r["SHIP_QTY"] < r["SZ_REQ"] and rnd.random() < 0.5:
            r["ALLOC_STATUS"], r["SKIP_REASON"] = "PARTIAL", rnd.choice(SKIPS)
    # round / pool left / remark: a NO_POOL_MSA row that never entered a round with
    # stock left and no POOL_EMPTY remark is the review's NO_POOL_MSA_UNSENT
    r2 = random.Random(seed + 1)
    for r in alloc:
        r["ALLOC_ROUND"] = 1 if r["SHIP_QTY"] else r2.choice([0, 0, 1])
        r["FNL_Q_REM"] = float(r2.choice([0, 6, 18]))
        r["ALLOC_REMARKS"] = r2.choice([None, " POOL_EMPTY(FNL_Q=20,live_pool=0,consumed_prior=20);"])


def _data(seed=7):
    rnd = random.Random(seed)
    art_fab = {}
    arts = {}
    for mc in MAJCATS:
        arts[mc] = []
        for k in range(5):
            a = int(f"{1 + MAJCATS.index(mc)}000{k}")
            arts[mc].append(a)
            art_fab[a] = rnd.choice(["COT", "cot", "DEN", " LIN ", None])   # case, padding, NULL on purpose
    listing, alloc = [], []
    for w in STORES:
        for mc in MAJCATS:
            mj = {"MJ_DISP_Q": rnd.randint(50, 200), "MJ_MBQ_ORIG": rnd.randint(100, 400)}
            mj["MJ_MBQ"] = round(mj["MJ_MBQ_ORIG"] * 1.1)
            opts = rnd.sample(arts[mc], 4)
            rows = []
            for a in opts:
                for clr in rnd.sample(["RED", "BLU", "BLK"], 2):
                    rows.append({"WERKS": w, "MAJ_CAT": mc, "GEN_ART_NUMBER": a, "CLR": clr,
                                 "FAB": art_fab[a], "RDC": "DW01", "STK_TTL": float(rnd.randint(0, 40)),
                                 "LISTED_FLAG": rnd.choice([0, 1, 1])})
            rows.append({"WERKS": w, "MAJ_CAT": mc, "GEN_ART_NUMBER": 0, "CLR": "MIX", "FAB": None,
                         "RDC": "DW01", "STK_TTL": float(rnd.randint(0, 9)), "LISTED_FLAG": 0})
            stk = sum(r["STK_TTL"] for r in rows)
            mj["MJ_STK_TTL_ORIG"] = stk
            mj["MJ_REQ_ORIG"] = max(mj["MJ_MBQ_ORIG"] - stk, 0)
            mj["MJ_REQ"] = max(mj["MJ_MBQ"] - stk, 0)
            for p, col in (("FAB", "FAB"), ("CLR", "CLR")):
                vals = {}
                for r in rows:
                    v = r[col]
                    if v not in vals:
                        o = rnd.randint(10, 120)
                        vals[v] = {f"{p}_DISP_Q": o - 5, f"{p}_MBQ_ORIG": o, f"{p}_MBQ": round(o * 1.1),
                                   f"{p}_REQ_ORIG": max(o - 15, 0), f"{p}_REQ": max(round(o * 1.1) - 15, 0)}
                for r in rows:
                    r.update(vals[r[col]])
            for r in rows:
                r.update(mj)
                r["MJ_REQ_REM"] = mj["MJ_REQ"]
                r["ALC_D"] = ALC_D_OF[w]                   # fixed per store: no draw from rnd
                r["ST_STATUS"] = ST_STATUS_OF[w]
            listing += rows
            if mc == "L_TOP":
                continue                                   # nothing allocated
            for r in rows:
                if r["LISTED_FLAG"] != 1:
                    continue
                opt_type = rnd.choice(["RL", "TBC", "TBL"])    # one type per option
                for sz in ("M", "L"):
                    ship = float(rnd.choice([0, 0, 2, 3, 5]))
                    alloc.append({"WERKS": w, "MAJ_CAT": mc, "GEN_ART_NUMBER": r["GEN_ART_NUMBER"],
                                  "CLR": r["CLR"], "FAB": r["FAB"], "SZ": sz,
                                  "OPT_TYPE": opt_type, "SHIP_QTY": ship,
                                  "HOLD_QTY": 0.0, "POOL_CONSUMED": ship, "SZ_REQ": 4.0, "FNL_Q": 50.0,
                                  "OPT_MBQ": 12.0, "OPT_REQ": 6.0, "GEN_ART_DESC": "TEST",
                                  "ALLOC_STATUS": "ALLOCATED" if ship else "SKIPPED",
                                  "SKIP_REASON": None if ship else "NO_POOL_MSA"})
    msa = []
    for mc in MAJCATS:
        for a in arts[mc] + ([99999] if mc == "M_TEES" else []):     # 99999: never listed
            for clr in ("RED", "BLU"):
                for sz in ("M", "L"):                                # variant rows, as the snapshot
                    msa.append({"MAJ_CAT": mc, "GEN_ART_NUMBER": str(a), "CLR": clr, "SZ": sz,
                                "ARTICLE_NUMBER": f"{a}{clr}{sz}",
                                "FNL_Q": float(rnd.randint(0, 30)), "sequence_id": 1})
    for i, r in enumerate(msa):
        r["RDC"] = "DH24" if i % 5 == 0 else "DW01"        # DH24: MSA at an RDC no store draws from
    _why_columns(listing, alloc)
    r3 = random.Random(23)                              # its own stream: the other columns stay as they were
    for r in listing:
        r["ACS_D"] = r3.choice([None, 4.0, 6.0])        # one option's display (a value without one: no option count)
    r4 = random.Random(29)                              # size plan / stock / pack / round of the allocator rows
    for r in alloc:
        r["SZ_MBQ"] = float(r4.choice([2, 3, 4, 6]))
        r["SZ_STK"] = float(r4.choice([0, 1, 3, 5, 8]))
        r["PAK_SZ"] = float(r4.choice([1, 1, 1, 4]))
        if r["SHIP_QTY"]:
            r["ALLOC_ROUND"] = r4.choice([1, 1, 2])
    return pd.DataFrame(listing), pd.DataFrame(alloc), pd.DataFrame(msa)


# Size curve: S1 has its own M_TEES curve, S2 only M (L from CO), S3 / S4 none (CO);
# A = 1.0 beside the real sizes, as in the live master; M_JEANS is SZ_APPLICABLE N.
SZ_CURVE = [("CO", "M_TEES", "M", 0.4), ("CO", "M_TEES", "L", 0.6), ("CO", "M_TEES", "A", 1.0),
            ("S1", "M_TEES", "M", 0.7), ("S1", "M_TEES", "L", 0.3), ("S1", "M_TEES", "A", 1.0),
            ("S2", "M_TEES", "M", 0.25),
            ("CO", "M_JEANS", "M", 0.9), ("CO", "M_JEANS", "L", 0.1)]
SZ_STOCK = [("S1", "M_TEES", "M", 40.0), ("S1", "M_TEES", "L", 5.0), ("S2", "M_TEES", "L", 300.0),
            ("S3", "M_TEES", "XL", 7.0), ("S1", "M_JEANS", "M", 12.0), ("S4", "M_JEANS", "L", 1.0)]

LISTING_COLS = ["SESSION_ID NVARCHAR(50)", "PARK_STATUS NVARCHAR(20)", "WERKS NVARCHAR(50)",
                "MAJ_CAT NVARCHAR(100)", "GEN_ART_NUMBER BIGINT", "CLR NVARCHAR(100)",
                "FAB NVARCHAR(200)", "RDC NVARCHAR(50)", "STK_TTL FLOAT", "LISTED_FLAG INT",
                "MSA_FNL_Q FLOAT", "OPT_REQ FLOAT", "OPT_REQ_ROD FLOAT", "ELIG_FLAG INT",
                "ELIG_REASON NVARCHAR(100)", "LISTED_REASON NVARCHAR(400)", "ACS_D FLOAT", "ALC_D FLOAT", "ST_STATUS NVARCHAR(20)",
                "[0001] FLOAT", "[0099] FLOAT", "PEND_ALC FLOAT", "GH_FAB INT", "GH_MJ INT"] + \
               [f"{c} FLOAT" for c in ("MJ_DISP_Q", "MJ_MBQ_ORIG", "MJ_MBQ", "MJ_STK_TTL_ORIG",
                                       "MJ_REQ_ORIG", "MJ_REQ", "MJ_REQ_REM")] + \
               [f"{p}_{c} FLOAT" for p in ("FAB", "CLR")
                for c in ("DISP_Q", "MBQ_ORIG", "MBQ", "REQ_ORIG", "REQ")]
ALLOC_COLS = ["SESSION_ID NVARCHAR(50)", "PARK_STATUS NVARCHAR(20)", "WERKS NVARCHAR(50)",
              "MAJ_CAT NVARCHAR(100)", "GEN_ART_NUMBER BIGINT", "CLR NVARCHAR(100)",
              "FAB NVARCHAR(200)", "SZ NVARCHAR(20)", "OPT_TYPE NVARCHAR(10)", "SHIP_QTY FLOAT",
              "HOLD_QTY FLOAT", "POOL_CONSUMED FLOAT", "SZ_REQ FLOAT", "FNL_Q FLOAT", "OPT_MBQ FLOAT",
              "OPT_REQ FLOAT", "GEN_ART_DESC NVARCHAR(200)", "ALLOC_STATUS NVARCHAR(30)",
              "SKIP_REASON NVARCHAR(400)", "RDC NVARCHAR(50)", "VAR_ART NVARCHAR(100)",
              "ALLOC_ROUND INT", "FNL_Q_REM FLOAT", "ALLOC_REMARKS NVARCHAR(400)",
              "SZ_MBQ FLOAT", "SZ_STK FLOAT", "PAK_SZ FLOAT"]
MSA_COLS = ["SESSION_ID NVARCHAR(50)", "PARK_STATUS NVARCHAR(20)", "MAJ_CAT NVARCHAR(200)",
            "GEN_ART_NUMBER NVARCHAR(200)", "CLR NVARCHAR(200)", "FNL_Q FLOAT", "sequence_id INT",
            "RDC NVARCHAR(50)", "SZ NVARCHAR(20)", "ARTICLE_NUMBER NVARCHAR(200)"]


def _create(conn, table, cols):
    from sqlalchemy import text
    conn.execute(text(f"CREATE TABLE {table} ({', '.join(cols)})"))


def _insert(conn, table, df, extra):
    from sqlalchemy import text
    df = df.assign(**extra)
    cols = list(df.columns)
    sql = (f"INSERT INTO {table} ({', '.join(f'[{c}]' for c in cols)}) "
           f"VALUES ({', '.join(f':c{i}' for i in range(len(cols)))})")
    recs = [{f"c{i}": (None if (isinstance(v, float) and pd.isna(v)) else v) for i, v in enumerate(r.values())}
            for r in df.to_dict("records")]
    conn.execute(text(sql), recs)


@pytest.fixture(autouse=True)
def _snap_rule_on(_business_rules_pinned):
    """Every test here reads the run copies the build made (RPT_REVIEW_SNAP on);
    a test switches it off with _business_rules_pinned.pop("RPT_REVIEW_SNAP")."""
    _business_rules_pinned["RPT_REVIEW_SNAP"] = dict(SNAP_ON)
    yield _business_rules_pinned


@pytest.fixture(scope="module")
def built(engine):
    from sqlalchemy import text
    from app.services import business_rules as br
    # module scope runs before the per-test rule pin: pin the rules here too (no real database)
    mp = pytest.MonkeyPatch()
    rules = {"RPT_REVIEW_SNAP": dict(SNAP_ON)}
    mp.setattr(br, "_load_all", lambda force=False: rules)
    mp.setattr(mar, "SNAP_MIN_FREE_GB", 0)          # this PC's drive may be fuller than prod's
    listing, alloc, msa = _data()
    with engine.connect() as conn:
        for t, cols in ((mar.LISTING_HIST, LISTING_COLS), (mar.LISTING_PARK, LISTING_COLS),
                        (mar.ALLOC_HIST, ALLOC_COLS), (mar.ALLOC_PARK, ALLOC_COLS),
                        (mar.MSA_HIST, MSA_COLS), (mar.MSA_PARK, MSA_COLS), (mar.MSA_LIVE, MSA_COLS)):
            _create(conn, t, cols)
        # prod: the history heaps have a nonclustered index on SESSION_ID only (the copy hints it)
        conn.execute(text(f"CREATE NONCLUSTERED INDEX IX_SID ON {mar.LISTING_HIST} (SESSION_ID)"))
        _create(conn, mar.QUEUE_TABLE, ["BATCH_ID NVARCHAR(50)", "MAJ_CAT NVARCHAR(50)",
                                        "STATUS NVARCHAR(20)", "SHIP_QTY FLOAT", "OPT_COUNT INT",
                                        "CREATED_AT DATETIME DEFAULT GETDATE()"])
        _create(conn, mar.SESSIONS_TABLE, ["SESSION_ID NVARCHAR(50)", "REQUEST_JSON NVARCHAR(MAX)"])
        _create(conn, "ARS_GRID_BUILDER", ["id INT", "grid_name NVARCHAR(100)",
                                           "hierarchy_columns NVARCHAR(400)", "status NVARCHAR(20)",
                                           "pivot_only BIT", "seq INT", "grid_group NVARCHAR(20)",
                                           "sec_cap_applicable BIT", "sec_cap_pct FLOAT"])
        _create(conn, "ARS_STORE_SLOC_SETTINGS", ["id INT", "sloc NVARCHAR(100)", "kpi NVARCHAR(20)",
                                                  "status NVARCHAR(20)"])
        for i, (sl, kpi, st) in enumerate([("0001", "STK", "Active"), ("0099", "STK", "Inactive"),
                                           ("PEND_ALC", "STK", "Active"), ("L-7 DAYS SALE-Q", "SALE", "Active"),
                                           ("0004", "STK", "Active")]):          # 0004: not on the snapshot
            conn.execute(text("INSERT INTO ARS_STORE_SLOC_SETTINGS VALUES (:i, :s, :k, :t)"),
                         {"i": i + 1, "s": sl, "k": kpi, "t": st})
        _create(conn, "Master_CONT_SZ", ["ST_CD NVARCHAR(20)", "MAJ_CAT NVARCHAR(100)", "SZ NVARCHAR(20)", "CONT FLOAT"])
        for row in SZ_CURVE:
            conn.execute(text("INSERT INTO Master_CONT_SZ VALUES (:s, :m, :z, :c)"),
                         dict(zip(("s", "m", "z", "c"), row)))
        _create(conn, "ARS_GRID_MJ_SZ", ["WERKS NVARCHAR(20)", "MAJ_CAT NVARCHAR(100)", "SZ NVARCHAR(20)", "STK_TTL FLOAT"])
        for row in SZ_STOCK:
            conn.execute(text("INSERT INTO ARS_GRID_MJ_SZ VALUES (:w, :m, :z, :q)"),
                         dict(zip(("w", "m", "z", "q"), row)))
        _create(conn, "ARS_GRID_HIERARCHY", ["MAJ_CAT NVARCHAR(100)", "SZ_APPLICABLE NVARCHAR(5)"])
        for mc, ap in (("M_TEES", "Y"), ("M_JEANS", "N")):
            conn.execute(text("INSERT INTO ARS_GRID_HIERARCHY VALUES (:m, :a)"), {"m": mc, "a": ap})
        _create(conn, "vw_master_product", ["MAJ_CAT NVARCHAR(100)", "SEG NVARCHAR(50)", "DIV NVARCHAR(100)",
                                            "SUB_DIV NVARCHAR(100)"])
        for bid, hist in (("B_APPROVED", True), ("B_PARKED", False)):
            lt, at, mt = ((mar.LISTING_HIST, mar.ALLOC_HIST, mar.MSA_HIST) if hist
                          else (mar.LISTING_PARK, mar.ALLOC_PARK, mar.MSA_PARK))
            ex = {"SESSION_ID": bid, "PARK_STATUS": "PARKED"}
            _insert(conn, lt, listing, ex)
            _insert(conn, at, alloc, ex)
            _insert(conn, mt, msa, ex)
            for mc in ("M_TEES", "M_JEANS"):
                conn.execute(text(f"INSERT INTO {mar.QUEUE_TABLE} (BATCH_ID, MAJ_CAT, STATUS, SHIP_QTY, "
                                  f"OPT_COUNT) VALUES (:b, :m, 'DONE', 0, 1)"), {"b": bid, "m": mc})
            conn.execute(text(f"INSERT INTO {mar.SESSIONS_TABLE} VALUES (:b, :j)"),
                         {"b": bid, "j": json.dumps({"mj_req_growth_pct": 110,
                                                     # B_PARKED ran with the MJ need check on the option's need
                                                     **({"mj_need_basis": "opt_need"} if bid == "B_PARKED" else {})})})
        grid_rows = [(1, "MJ", ["WERKS", "MAJ_CAT"]), (2, "MJ_FAB", ["WERKS", "MAJ_CAT", "FAB"]),
                     (3, "MJ_CLR", ["WERKS", "MAJ_CAT", "CLR"]),
                     (4, "MJ_GEN_ART", ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"])]
        flags = {"MJ": ("Primary", 0, None), "MJ_FAB": ("Secondary", 1, 130.0), "MJ_CLR": ("Secondary", 0, None),
                 "MJ_GEN_ART": (None, 0, None)}
        for i, n, h in grid_rows:
            conn.execute(text("INSERT INTO ARS_GRID_BUILDER VALUES (:i, :n, :h, 'Active', :p, :i, :g, :c, :cp)"),
                         {"i": i, "n": n, "h": json.dumps(h), "p": 1 if n == "MJ_GEN_ART" else 0,
                          "g": flags[n][0], "c": flags[n][1], "cp": flags[n][2]})
        for mc, d in (("M_TEES", "MENS"), ("M_JEANS", "MENS"), ("L_TOP", "LADIES")):
            conn.execute(text("INSERT INTO vw_master_product VALUES (:m, :g, :d, :s)"),
                         {"m": mc, "g": "APP", "d": d, "s": d[:2]})
        conn.commit()

    mar._tables_ready = False
    orig = mar.get_data_engine
    mar.get_data_engine = lambda: engine
    try:
        res = {bid: mar.run_build(bid, "pytest") for bid in ("B_APPROVED", "B_PARKED")}
        yield {"engine": engine, "res": res, "listing": listing, "alloc": alloc, "msa": msa}
    finally:
        mar.get_data_engine = orig
        mp.undo()


# ---------------------------------------------------------------------------
# Independent expectation (pandas)
# ---------------------------------------------------------------------------
def _val(s):
    return s.map(lambda v: mar.BLANK if v is None or (isinstance(v, float) and pd.isna(v))
                 or str(v).strip() == "" else str(v).strip().upper())


def _expected(listing, alloc, msa, grid, attr):
    L = listing.copy()
    A = alloc.copy()
    L["GV"] = _val(L[attr]) if attr else ""
    A["GV"] = _val(A[attr]) if attr else ""
    p = grid
    agg = {"DISP_Q": (f"{p}_DISP_Q", "max"), "MBQ_ORIG": (f"{p}_MBQ_ORIG", "max"),
           "MBQ": (f"{p}_MBQ", "max"), "REQ_ORIG": (f"{p}_REQ_ORIG", "max"), "REQ_OP": (f"{p}_REQ", "max"),
           "OPTS_LISTED": ("LISTED_FLAG", lambda s: int((s == 1).sum()))}
    agg["OP_STK"] = ("MJ_STK_TTL_ORIG", "max") if grid == "MJ" else ("STK_TTL", "sum")
    st = L.groupby(["WERKS", "MAJ_CAT", "GV"]).agg(**agg).reset_index()
    sh = A.groupby(["WERKS", "MAJ_CAT", "GV"]).agg(SHIP_QTY=("SHIP_QTY", "sum"),
                                                  POOL_USED=("POOL_CONSUMED", "sum")).reset_index()
    j = st.merge(sh, on=["WERKS", "MAJ_CAT", "GV"], how="left").fillna({"SHIP_QTY": 0, "POOL_USED": 0})
    j["REQ_REM"] = (j.REQ_OP - j.SHIP_QTY).clip(lower=0)
    n = j.groupby(["MAJ_CAT", "GV"]).agg(STORES=("WERKS", "size"), DISP_Q=("DISP_Q", "sum"),
                                         MBQ_ORIG=("MBQ_ORIG", "sum"), MBQ=("MBQ", "sum"),
                                         OP_STK=("OP_STK", "sum"), REQ_OP=("REQ_OP", "sum"),
                                         SHIP_QTY=("SHIP_QTY", "sum"), POOL_USED=("POOL_USED", "sum"),
                                         REQ_REM=("REQ_REM", "sum"),
                                         STORES_SHORT=("REQ_REM", lambda s: int((s > 0).sum()))).reset_index()
    amap = L[L.GEN_ART_NUMBER != 0].groupby("GEN_ART_NUMBER")["GV"].max()
    M = msa.copy()
    if attr == "CLR":
        M["GV"] = _val(M["CLR"])
    elif attr:
        M["GV"] = M.GEN_ART_NUMBER.astype(int).map(amap).fillna(mar.NOT_LISTED)
    else:
        M["GV"] = ""
    m = M.groupby(["MAJ_CAT", "GV"])["FNL_Q"].sum().rename("MSA_QTY").reset_index()
    x = n.merge(m, on=["MAJ_CAT", "GV"], how="outer").fillna(0)
    x["MSA_REM"] = x.MSA_QTY - x.POOL_USED
    # MJ split: each short store's MJ requirement left over the grid's values
    if grid == "MJ":
        x["MJ_REQ_REM"], x["MJ_STORES_SHORT"] = x.REQ_REM, x.STORES_SHORT
    else:
        mjj = _expected(listing, alloc, msa, "MJ", None)[1][["WERKS", "MAJ_CAT", "REQ_REM"]]
        mjj = mjj[mjj.REQ_REM > 0].rename(columns={"REQ_REM": "MJ_REM"})
        w = j.merge(mjj, on=["WERKS", "MAJ_CAT"])
        g = w.groupby(["WERKS", "MAJ_CAT"])
        w["T_REM"], w["T_OP"], w["T_N"] = g.REQ_REM.transform("sum"), g.REQ_OP.transform("sum"), g.REQ_REM.transform("size")
        w["W"] = [(r / tr) if tr > 0 else (o / to) if to > 0 else 1.0 / tn
                  for r, tr, o, to, tn in zip(w.REQ_REM, w.T_REM, w.REQ_OP, w.T_OP, w.T_N)]
        w["SPLIT"] = w.MJ_REM * w.W
        nm = w.groupby(["MAJ_CAT", "GV"]).agg(MJ_REQ_REM=("SPLIT", "sum"),
                                              MJ_STORES_SHORT=("W", lambda s: int((s > 0).sum()))).reset_index()
        x = x.merge(nm, on=["MAJ_CAT", "GV"], how="left").fillna({"MJ_REQ_REM": 0, "MJ_STORES_SHORT": 0})
    x["PARAMETER"] = [mar.parameter_of(a, b) for a, b in zip(x.MSA_REM, x.MJ_REQ_REM)]
    return x.rename(columns={"GV": "GRID_VAL"}), j


def _read(engine, sql, **p):
    from sqlalchemy import text
    with engine.connect() as conn:
        return pd.DataFrame(conn.execute(text(sql), p).mappings().all())


def test_need_basis_is_the_runs_mj_need_check(built):
    """REQUEST_JSON.mj_need_basis, read the engine's way; a run from before the
    setting (no key) or an unknown batch = DISPLAY."""
    with built["engine"].connect() as conn:
        assert mar.need_basis(conn, "B_PARKED") == "OPT_NEED"      # saved as 'opt_need'
        assert mar.need_basis(conn, "B_APPROVED") == "DISPLAY"     # no key
        assert mar.need_basis(conn, "B_NOT_A_RUN") == "DISPLAY"


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
def test_build_status_and_sources(built, bid):
    assert built["res"][bid]["status"] == "DONE", built["res"][bid]
    st = _read(built["engine"], f"SELECT * FROM {mar.BUILD_TABLE} WHERE BATCH_ID = :b", b=bid).iloc[0]
    assert st.STATUS == "DONE"
    assert st.REM_SRC == ("HISTORY" if bid == "B_APPROVED" else "PARKED")
    assert st.MSA_SRC == st.REM_SRC
    assert st.GROWTH_PCT == 110
    assert st.GRIDS == "MJ,FAB,CLR"           # pivot-only MJ_GEN_ART left out


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
@pytest.mark.parametrize("grid", ["MJ", "FAB", "CLR"])
def test_national_rows_match_independent_calc(built, bid, grid):
    exp, _ = _expected(built["listing"], built["alloc"], built["msa"], grid, GRIDS[grid])
    got = _read(built["engine"], f"SELECT * FROM {mar.NAT_TABLE} WHERE BATCH_ID = :b AND GRID = :g",
                b=bid, g=grid)
    key = ["MAJ_CAT", "GRID_VAL"]
    m = exp.merge(got, on=key, how="outer", suffixes=("_e", "_g"), indicator=True)
    assert (m["_merge"] == "both").all(), m[m["_merge"] != "both"][key + ["_merge"]]
    for c in ["STORES", "DISP_Q", "MBQ_ORIG", "MBQ", "OP_STK", "REQ_OP", "SHIP_QTY", "POOL_USED",
              "REQ_REM", "STORES_SHORT", "MSA_QTY", "MSA_REM", "MJ_REQ_REM", "MJ_STORES_SHORT"]:
        assert (m[f"{c}_e"].astype(float) - m[f"{c}_g"].astype(float)).abs().max() < 1e-6, c
    assert (m.PARAMETER_e == m.PARAMETER_g).all()
    status = got.set_index("MAJ_CAT")["STATUS"].to_dict()
    assert status["L_TOP"] == "NOT QUEUED" and status["M_TEES"] == "DONE"
    assert set(got.DIV) == {"MENS", "LADIES"}
    assert set(got.SEG) == {"APP"}


def test_grids_add_up_to_mj(built):
    got = _read(built["engine"], f"SELECT GRID, MAJ_CAT, SUM(SHIP_QTY) s, SUM(MSA_QTY) m, "
                                 f"SUM(OP_STK) k FROM {mar.NAT_TABLE} WHERE BATCH_ID = 'B_APPROVED' "
                                 f"GROUP BY GRID, MAJ_CAT")
    piv = got.pivot(index="MAJ_CAT", columns="GRID")
    for g in ("FAB", "CLR"):
        for c in ("s", "m", "k"):
            assert (piv[(c, g)] - piv[(c, "MJ")]).abs().max() < 1e-6, (g, c)


def test_unlisted_msa_article_lands_in_not_listed(built):
    got = _read(built["engine"], f"SELECT * FROM {mar.NAT_TABLE} WHERE BATCH_ID = 'B_APPROVED' "
                                 f"AND GRID = 'FAB' AND GRID_VAL = :v", v=mar.NOT_LISTED)
    exp = built["msa"][built["msa"].GEN_ART_NUMBER == "99999"].FNL_Q.sum()
    assert len(got) == 1 and got.iloc[0].MSA_QTY == exp and got.iloc[0].STORES == 0


def test_mj_store_rows_prebuilt(built):
    _, j = _expected(built["listing"], built["alloc"], built["msa"], "MJ", None)
    got = _read(built["engine"], f"SELECT * FROM {mar.STORE_TABLE} WHERE BATCH_ID = 'B_APPROVED' "
                                 f"AND GRID = 'MJ'")
    assert len(got) == len(j) == len(STORES) * len(MAJCATS)
    m = j.merge(got, on=["WERKS", "MAJ_CAT"], suffixes=("_e", "_g"))
    for c in ("OP_STK", "REQ_OP", "SHIP_QTY", "REQ_REM", "OPTS_LISTED"):
        assert (m[f"{c}_e"] - m[f"{c}_g"]).abs().max() < 1e-6, c


def test_fab_store_drill_is_built_once_then_read(built):
    eng = built["engine"]
    with eng.connect() as conn:
        rows = mar.store_rows_for_majcat(conn, "B_APPROVED", "FAB", "M_TEES")
        again = mar.store_rows_for_majcat(conn, "B_APPROVED", "FAB", "M_TEES")
    _, j = _expected(built["listing"], built["alloc"], built["msa"], "FAB", "FAB")
    j = j[j.MAJ_CAT == "M_TEES"]
    assert len(rows) == len(again) == len(j)
    got = pd.DataFrame(rows)
    m = j.rename(columns={"GV": "GRID_VAL"}).merge(got, on=["WERKS", "GRID_VAL"], suffixes=("_e", "_g"))
    assert len(m) == len(j)
    for c in ("OP_STK", "REQ_OP", "SHIP_QTY", "REQ_REM"):
        assert (m[f"{c}_e"] - m[f"{c}_g"]).abs().max() < 1e-6, c
    marks = _read(eng, f"SELECT * FROM {mar.DRILL_TABLE} WHERE BATCH_ID = 'B_APPROVED'")
    assert len(marks) == 1 and marks.iloc[0].GRID == "FAB"


@pytest.mark.parametrize("grid", ["MJ", "CLR"])
def test_store_view_matches_store_rows(built, grid):
    with built["engine"].connect() as conn:
        rows = mar.store_rows_for_werks(conn, "B_PARKED", grid, "S2")
    _, j = _expected(built["listing"], built["alloc"], built["msa"], grid, GRIDS[grid])
    j = j[j.WERKS == "S2"]
    assert len(rows) == len(j)
    assert abs(sum(r["REQ_REM"] for r in rows) - j.REQ_REM.sum()) < 1e-6


def test_options_drill(built):
    with built["engine"].connect() as conn:
        rows = mar.option_rows(conn, "B_APPROVED", "MJ", "S1", "M_TEES", None)
    a = built["alloc"]
    a = a[(a.WERKS == "S1") & (a.MAJ_CAT == "M_TEES")]
    assert abs(sum(r["SHIP_QTY"] for r in rows) - a.SHIP_QTY.sum()) < 1e-6
    assert all(r["SIZES"] == 2 for r in rows)
    assert all(r["SZ_CNT"] == 2 for r in rows)          # one variant per size: M, L


def test_rebuild_replaces_rows(built):
    eng = built["engine"]
    before = _read(eng, f"SELECT COUNT(*) n FROM {mar.NAT_TABLE} WHERE BATCH_ID = 'B_APPROVED'").n[0]
    mar.get_data_engine = lambda: eng
    assert mar.run_build("B_APPROVED", "pytest")["status"] == "DONE"
    after = _read(eng, f"SELECT COUNT(*) n FROM {mar.NAT_TABLE} WHERE BATCH_ID = 'B_APPROVED'").n[0]
    drills = _read(eng, f"SELECT COUNT(*) n FROM {mar.DRILL_TABLE} WHERE BATCH_ID = 'B_APPROVED'").n[0]
    assert before == after and drills == 0


def test_art_map_keeps_listing_collation(engine):
    """HOPC866: tempdb is Latin1_General_CI_AS, Rep_Data (and every listing
    column) SQL_Latin1_General_CP1_CI_AS. A CREATE TABLE #map (… NVARCHAR)
    takes tempdb's collation and the MSA ↔ listing join fails with error 468
    (build of 20261022_165415_507, 2026-10-23). Reproduced here with a listing
    whose attribute column is collated differently from this server."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    with engine.connect() as conn:
        server = conn.execute(text("SELECT CAST(SERVERPROPERTY('Collation') AS NVARCHAR(100))")).scalar()
        other = "Latin1_General_CI_AS" if server != "Latin1_General_CI_AS" else "SQL_Latin1_General_CP1_CI_AS"
        conn.execute(text(f"CREATE TABLE #coll_listing (SESSION_ID NVARCHAR(50), GEN_ART_NUMBER BIGINT, "
                          f"FAB NVARCHAR(200) COLLATE {other})"))
        conn.execute(text("INSERT INTO #coll_listing VALUES ('BC', 11, 'COT'), ('BC', 12, 'DEN')"))
        src = mar.Sources(batch_id="BC", listing="#coll_listing")

        # the old shape: tempdb collation → the join cannot be resolved
        conn.execute(text("CREATE TABLE #coll_old (GEN_ART_NUMBER BIGINT, FAB NVARCHAR(200))"))
        conn.execute(text("INSERT INTO #coll_old VALUES (11, 'COT')"))
        with pytest.raises(DBAPIError, match="468|collation conflict"):
            conn.execute(text("SELECT COUNT(*) FROM #coll_listing L JOIN #coll_old O ON O.FAB = L.FAB")).scalar()

        mar.create_art_map(conn, src, ["FAB"])
        coll = conn.execute(text("SELECT collation_name FROM tempdb.sys.columns WHERE name = 'FAB' "
                                 f"AND object_id = OBJECT_ID('tempdb..{mar.ART_MAP}')")).scalar()
        assert coll == other
        n = conn.execute(text(f"SELECT COUNT(*) FROM #coll_listing L JOIN {mar.ART_MAP} A "
                              f"ON A.FAB = L.FAB AND A.GEN_ART_NUMBER = L.GEN_ART_NUMBER")).scalar()
        assert n == 2


def test_missing_snapshot_fails_cleanly(built):
    eng = built["engine"]
    mar.get_data_engine = lambda: eng
    res = mar.run_build("B_PURGED", "pytest")
    assert res["status"] == "FAILED" and "no listing snapshot" in res["error"]


def test_majcat_rows_cover_every_grid(built):
    with built["engine"].connect() as conn:
        rows = mar.majcat_rows(conn, "B_APPROVED", "M_TEES")
    grids = {r["GRID"] for r in rows}
    assert grids == {"MJ", "FAB", "CLR"}
    mj = [r for r in rows if r["GRID"] == "MJ"][0]
    for g in ("FAB", "CLR"):
        assert abs(sum(r["SHIP_QTY"] for r in rows if r["GRID"] == g) - mj["SHIP_QTY"]) < 1e-6
    assert all(r["SEG"] == "APP" for r in rows)


# ---------------------------------------------------------------------------
# Why MSA was left (msa_alloc_why)
# ---------------------------------------------------------------------------
def _ref_code(r):
    """Python twin of SKIP_REASON_APPLY."""
    t = (r or "").strip()
    if t.endswith(";"):
        t = t[:-1]
    if t.startswith("B[") and ";" in t:
        t = t.rsplit(";", 1)[1]
    t = t.lstrip()
    cut = min([i for i in (t.find(c) for c in "(,; [") if i >= 0] or [len(t)])
    code = t[:cut] or "NO_REASON"
    if t[cut:cut + 1] == "[":
        code += " " + t[cut + 1:t.find("]", cut) if "]" in t[cut:] else len(t)].replace("MJ_", "")
    return code


def _ref_row_code(r):
    """Python twin of skip_apply: the code plus the NO_POOL_MSA_UNSENT split."""
    code = _ref_code(r.SKIP_REASON)
    if (code == "NO_POOL_MSA" and not (r.ALLOC_ROUND or 0) and (r.FNL_Q_REM or 0) > 0
            and "POOL_EMPTY" not in (r.ALLOC_REMARKS or "")):
        return why.UNSENT
    return code


def _ref_listing_reason(r):
    if r.ELIG_FLAG == 0 and (r.ELIG_REASON or "").strip() not in ("", "OK"):
        return r.ELIG_REASON.strip().upper()
    t = (r.LISTED_REASON or "").strip()
    if t.endswith(";"):
        t = t[:-1]
    return t.replace(";", " + ") or "UNLISTED_NO_GATE"


def _why_expected(listing, alloc, attr=None):
    L = listing.copy()
    L["GV"] = _val(L[attr]) if attr else ""
    L["REQ"] = L.OPT_REQ_ROD.where(L.OPT_REQ_ROD.notna(), L.OPT_REQ)
    L = L[~((L.LISTED_FLAG == 1) & (L.ELIG_FLAG == 1)) & (L.MSA_FNL_Q > 0) & (L.REQ > 0)].copy()
    L["REASON"] = [_ref_listing_reason(r) for r in L.itertuples()]
    L["OPT"] = L.GEN_ART_NUMBER.astype(str) + "|" + L.CLR
    msa_l = (L.groupby(["MAJ_CAT", "GV", "REASON", "OPT"]).MSA_FNL_Q.max()
             .groupby(["MAJ_CAT", "GV", "REASON"]).sum())
    lst = L.groupby(["MAJ_CAT", "GV", "REASON"]).agg(
        STORE_OPTS=("OPT", "size"), STORES=("WERKS", "nunique"), OPTS=("OPT", "nunique"),
        REQ_QTY=("REQ", "sum")).assign(MSA_QTY=msa_l).reset_index().assign(STAGE="LISTING")
    A = alloc.copy()
    A["GV"] = _val(A[attr]) if attr else ""
    A = A[(A.ALLOC_STATUS != "ALLOCATED") & (A.SZ_REQ > A.SHIP_QTY)].copy()
    A["REASON"] = [_ref_row_code(r) for r in A.itertuples()]
    A["REQ"] = A.SZ_REQ - A.SHIP_QTY
    A["OPT"] = A.GEN_ART_NUMBER.astype(str) + "|" + A.CLR
    A["SOPT"] = A.WERKS + "|" + A.OPT
    msa_a = (A.groupby(["MAJ_CAT", "GV", "REASON", "VAR_ART"]).FNL_Q.max()
             .groupby(["MAJ_CAT", "GV", "REASON"]).sum())
    alc = A.groupby(["MAJ_CAT", "GV", "REASON"]).agg(
        STORE_OPTS=("SOPT", "nunique"), STORES=("WERKS", "nunique"), OPTS=("OPT", "nunique"),
        REQ_QTY=("REQ", "sum")).assign(MSA_QTY=msa_a).reset_index().assign(STAGE="ALLOC")
    return pd.concat([lst, alc]).rename(columns={"GV": "GRID_VAL"})


def test_skip_reason_codes_match_python_twin(built):
    from sqlalchemy import text
    samples = SKIPS + ["", "MBQ_CAP_TBC", "B[RL.r2.rk1] ship=1 hold=0 msa=5->4; SKIP_MJ_EXHAUSTED(mj_rem=0.0);",
                       "SEC_CAP_PRE_MJ_RNG_SEG(cap=150%,cont=0.2)", "SEC_CAP_GRID_NULL[MJ_M_YARN_02],X"]
    with built["engine"].connect() as conn:
        conn.execute(text("IF OBJECT_ID('tempdb..#reason_t') IS NOT NULL DROP TABLE #reason_t"))
        conn.execute(text("CREATE TABLE #reason_t (SKIP_REASON NVARCHAR(400))"))
        conn.execute(text("INSERT INTO #reason_t VALUES (:r)"), [{"r": x} for x in samples])
        got = [r[0] for r in conn.execute(text(f"SELECT rc.code FROM #reason_t A{why.SKIP_REASON_APPLY}"))]
    assert got == [_ref_code(x) for x in samples]
    assert _ref_code(SKIPS[2]) == "SKIP_MJ_EXHAUSTED"
    assert _ref_code(SKIPS[3]) == "SEC_CAP_MBQ_ZERO FAB"


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
def test_why_mj_matches_independent_calc(built, bid):
    eng = built["engine"]
    exp = _why_expected(built["listing"], built["alloc"])
    with eng.connect() as conn:
        got = pd.DataFrame(why.why_rows(conn, bid))
    done = _read(eng, f"SELECT * FROM {mar.WHY_DONE_TABLE} WHERE BATCH_ID = :b AND GRID = 'MJ'", b=bid)
    assert list(done.MAJ_CAT) == [why.ALL_MAJCATS]           # written by the build itself
    g = got[got.STAGE.isin(["LISTING", "ALLOC"])]
    keys = ["MAJ_CAT", "GRID_VAL", "STAGE", "REASON"]
    m = exp.merge(g, on=keys, how="outer", suffixes=("_e", "_g"), indicator=True)
    assert (m._merge == "both").all(), m[m._merge != "both"][keys + ["_merge"]]
    for c in ("STORE_OPTS", "STORES", "OPTS", "REQ_QTY", "MSA_QTY"):
        assert (abs(m[f"{c}_e"] - m[f"{c}_g"]) < 1e-6).all(), (c, m[[*keys, f"{c}_e", f"{c}_g"]])
    assert {"NO_DISPLAY", "TBL_SIZE_LT_60", "R06_PRI_100 + R09_HEADROOM_TRIVIAL"} <= set(g.REASON)
    assert {"SKIP_MJ_EXHAUSTED", "SKIP_PRI_BROKEN", "SEC_CAP_MBQ_ZERO FAB"} <= set(g.REASON)


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
def test_why_rdc_rows(built, bid):
    eng = built["engine"]
    with eng.connect() as conn:
        got = pd.DataFrame(why.why_rows(conn, bid))
    r = got[got.STAGE == "RDC"].set_index(["MAJ_CAT", "REASON"])
    M = built["msa"]
    msa = M.groupby(["MAJ_CAT", "RDC"]).FNL_Q.sum()
    used = built["alloc"].groupby(["MAJ_CAT", "RDC"]).POOL_CONSUMED.sum()
    st = _read(eng, f"SELECT MAJ_CAT, RDC, SUM(REQ_REM) AS REQ_REM, "
                    f"SUM(CASE WHEN REQ_REM > 0 THEN 1 ELSE 0 END) AS SHORT FROM {mar.STORE_TABLE} "
                    f"WHERE BATCH_ID = :b AND GRID = 'MJ' GROUP BY MAJ_CAT, RDC", b=bid).set_index(["MAJ_CAT", "RDC"])
    for (mc, rdc), x in r.iterrows():
        assert abs(x.MSA_ALL - msa.get((mc, rdc), 0)) < 1e-6
        assert abs(x.MSA_QTY - (msa.get((mc, rdc), 0) - used.get((mc, rdc), 0))) < 1e-6
        assert abs(x.REQ_QTY - (st.REQ_REM.get((mc, rdc), 0))) < 1e-6
    assert ("M_TEES", "DH24") in r.index                     # MSA at an RDC with no stores
    assert pd.isna(r.loc[("M_TEES", "DH24")].STORES) and r.loc[("M_TEES", "DH24")].REQ_QTY == 0


def test_why_grid_values_add_up_to_mj(built):
    with built["engine"].connect() as conn:
        mj = pd.DataFrame(why.why_rows(conn, "B_APPROVED"))
        fab = pd.DataFrame(why.why_rows(conn, "B_APPROVED", "FAB", "M_TEES"))
        again = pd.DataFrame(why.why_rows(conn, "B_APPROVED", "FAB", "M_TEES"))     # read from the table
    assert len(fab) == len(again)
    exp = _why_expected(built["listing"], built["alloc"], "FAB")
    exp = exp[exp.MAJ_CAT == "M_TEES"]
    keys = ["GRID_VAL", "STAGE", "REASON"]
    m = exp.merge(fab, on=keys, how="outer", indicator=True)
    assert (m._merge == "both").all()
    assert (abs(m.REQ_QTY_x - m.REQ_QTY_y) < 1e-6).all()
    a = fab.groupby(["STAGE", "REASON"]).REQ_QTY.sum()
    b = mj[(mj.MAJ_CAT == "M_TEES") & mj.STAGE.isin(["LISTING", "ALLOC"])].set_index(["STAGE", "REASON"]).REQ_QTY
    assert (abs(a.sort_index() - b.sort_index()) < 1e-6).all()


def test_why_detail_options_and_stores(built):
    with built["engine"].connect() as conn:
        d = why.why_detail(conn, "B_APPROVED", "M_TEES")
        rows = pd.DataFrame(why.why_rows(conn, "B_APPROVED"))
    total = rows[(rows.MAJ_CAT == "M_TEES") & rows.STAGE.isin(["LISTING", "ALLOC"])].REQ_QTY.sum()
    assert abs(sum(o["REQ_BLOCKED"] for o in d["options"]) - total) < 1e-6
    assert abs(sum(s["REQ_BLOCKED"] for s in d["stores"]) - total) < 1e-6
    A = built["alloc"][built["alloc"].MAJ_CAT == "M_TEES"]
    v = A.groupby(["GEN_ART_NUMBER", "CLR", "VAR_ART"]).agg(MSA=("FNL_Q", "max"), USED=("POOL_CONSUMED", "sum"))
    per_opt = v.groupby(["GEN_ART_NUMBER", "CLR"]).sum()
    for o in d["options"]:
        if o["IN_ALLOC"]:
            e = per_opt.loc[(int(o["GEN_ART_NUMBER"]), o["CLR"])]
            assert abs(o["MSA"] - e.MSA) < 1e-6 and abs(o["USED"] - e.USED) < 1e-6
        assert o["REQ_BLOCKED"] == pytest.approx(sum(r["REQ"] for r in o["REASONS"]))
    assert all(s["REQ_REM"] is not None for s in d["stores"])


# ---------------------------------------------------------------------------
# Opening store stock by SLOC (msa_alloc_sloc) and Grid Builder flags
# ---------------------------------------------------------------------------
def test_grid_flags(built):
    with built["engine"].connect() as conn:
        g = {x["grid"]: x for x in mar.list_grids(conn)}
    assert g["MJ"]["group"] == "Primary"
    assert (g["FAB"]["group"], g["FAB"]["sec_cap"], g["FAB"]["sec_cap_pct"]) == ("Secondary", True, 130.0)
    assert (g["CLR"]["group"], g["CLR"]["sec_cap"]) == ("Secondary", False)


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
def test_sloc_national_adds_up_to_op_stk(built, bid):
    eng = built["engine"]
    with eng.connect() as conn:
        rows = pd.DataFrame(sloc.sloc_rows(conn, bid))          # made by the build
    assert set(rows.SLOC) == {"0001", "PEND_ALC"}               # inactive 0099 and absent 0004 left out
    assert (rows.WERKS == "*").all()
    nat = _read(eng, f"SELECT MAJ_CAT, OP_STK FROM {mar.NAT_TABLE} WHERE BATCH_ID = :b AND GRID = 'MJ'", b=bid)
    got = rows.groupby("MAJ_CAT").QTY.sum()
    for r in nat.itertuples():
        assert abs(got.get(r.MAJ_CAT, 0) - r.OP_STK) < 1e-6, r.MAJ_CAT


def test_sloc_per_store_and_value(built):
    eng = built["engine"]
    with eng.connect() as conn:
        fab = pd.DataFrame(sloc.sloc_rows(conn, "B_APPROVED", "FAB", "M_TEES"))
        s1 = pd.DataFrame(sloc.sloc_rows(conn, "B_APPROVED", "MJ", werks="S1"))
    _, j = _expected(built["listing"], built["alloc"], built["msa"], "FAB", "FAB")
    j = j[j.MAJ_CAT == "M_TEES"].set_index(["GV", "WERKS"]).OP_STK
    got = fab.groupby(["GRID_VAL", "WERKS"]).QTY.sum()
    for k, v in j.items():
        assert abs(got.get(k, 0) - v) < 1e-6, k
    st = _read(eng, f"SELECT MAJ_CAT, OP_STK FROM {mar.STORE_TABLE} "
                    f"WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ' AND WERKS = 'S1'").set_index("MAJ_CAT").OP_STK
    g1 = s1.groupby("MAJ_CAT").QTY.sum()
    for mc, v in st.items():
        assert abs(g1.get(mc, 0) - v) < 1e-6, mc



def test_gh_flags(built):
    with built["engine"].connect() as conn:
        tees = mar.gh_flags(conn, "B_APPROVED", "M_TEES")
        jeans = mar.gh_flags(conn, "B_APPROVED", "M_JEANS")
    assert tees == {"MJ": True, "FAB": True}                  # CLR has no GH_CLR column: left out
    assert jeans == {"MJ": True, "FAB": False}



# ---------------------------------------------------------------------------
# MJ basis: requirement split per grid value, reasons attributed to MJ
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("grid", ["FAB", "CLR"])
def test_mj_split_adds_up_to_mj(built, grid):
    eng = built["engine"]
    mj = _read(eng, f"SELECT MAJ_CAT, REQ_REM FROM {mar.NAT_TABLE} WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ'")
    g = _read(eng, f"SELECT MAJ_CAT, SUM(MJ_REQ_REM) AS S FROM {mar.NAT_TABLE} "
                   f"WHERE BATCH_ID = 'B_APPROVED' AND GRID = :g GROUP BY MAJ_CAT", g=grid).set_index("MAJ_CAT").S
    for r in mj.itertuples():
        assert abs(g.get(r.MAJ_CAT, 0) - r.REQ_REM) < 1e-6, r.MAJ_CAT


def test_mj_split_backfill_matches_build(built):
    """The one-off split of an older build gives what the build writes."""
    from sqlalchemy import text
    eng = built["engine"]
    before = _read(eng, f"SELECT GRID, MAJ_CAT, GRID_VAL, MJ_REQ_REM, MJ_STORES_SHORT FROM {mar.NAT_TABLE} "
                        f"WHERE BATCH_ID = 'B_APPROVED' ORDER BY GRID, MAJ_CAT, GRID_VAL")
    with eng.connect() as conn:
        conn.execute(text(f"UPDATE {mar.NAT_TABLE} SET MJ_REQ_REM = NULL, MJ_STORES_SHORT = NULL WHERE BATCH_ID = 'B_APPROVED'"))
        conn.execute(text(f"DELETE FROM {mar.WHY_DONE_TABLE} WHERE BATCH_ID = 'B_APPROVED' AND GRID = :g"), {"g": mar.MJ_SPLIT})
        conn.commit()
        assert not mar.mj_split_ready(conn, "B_APPROVED")
        mar.compute_mj_split(conn, "B_APPROVED")
        assert mar.mj_split_ready(conn, "B_APPROVED")
    after = _read(eng, f"SELECT GRID, MAJ_CAT, GRID_VAL, MJ_REQ_REM, MJ_STORES_SHORT FROM {mar.NAT_TABLE} "
                       f"WHERE BATCH_ID = 'B_APPROVED' ORDER BY GRID, MAJ_CAT, GRID_VAL")
    assert (abs(before.MJ_REQ_REM - after.MJ_REQ_REM) < 1e-6).all()
    assert (before.MJ_STORES_SHORT == after.MJ_STORES_SHORT).all()


@pytest.mark.parametrize("bid", ["B_APPROVED", "B_PARKED"])
def test_mj_attribution_adds_up_to_mj_req_rem(built, bid):
    eng = built["engine"]
    with eng.connect() as conn:
        rows = pd.DataFrame(why.why_rows(conn, bid))
    a = rows[rows.STAGE.str.startswith("MJ_")]
    assert set(a.STAGE) <= {"MJ_LISTING", "MJ_ALLOC", "MJ_NONE"}
    got = a.groupby("MAJ_CAT").REQ_QTY.sum()
    mj = _read(eng, f"SELECT MAJ_CAT, REQ_REM, STORES_SHORT FROM {mar.NAT_TABLE} WHERE BATCH_ID = :b AND GRID = 'MJ'", b=bid)
    for r in mj.itertuples():
        assert abs(got.get(r.MAJ_CAT, 0) - r.REQ_REM) < 1e-6, r.MAJ_CAT
    # a short store is counted once per reason it touches; never more stores than are short
    per = a.groupby(["MAJ_CAT", "STAGE", "REASON"]).STORES.sum().groupby("MAJ_CAT").max()
    short = mj.set_index("MAJ_CAT").STORES_SHORT
    assert all(per.get(mc, 0) <= short[mc] for mc in short.index)


def test_parameter_uses_msa_left_over_mj_req_left(built):
    with built["engine"].connect() as conn:
        rows = mar.national_rows(conn, "B_APPROVED", "MJ", include_zero=True)
    for r in rows:
        assert r["PARAMETER"] == mar.parameter_of(r["MSA_REM"], r["REQ_REM"])



def test_store_rows_mj_split_matches_national(built):
    """Store rows of a grid value get the same MJ split as the national rows."""
    eng = built["engine"]
    with eng.connect() as conn:
        rows = mar.store_rows_for_majcat(conn, "B_APPROVED", "FAB", "M_TEES")
        mj = {(r["WERKS"],): r["REQ_REM"] for r in mar.store_rows_for_majcat(conn, "B_APPROVED", "MJ", "M_TEES")}
    rows = mar.add_mj_split([dict(r) for r in rows], mj, lambda r: (r["WERKS"],))
    by_val = {}
    for r in rows:
        by_val[r["GRID_VAL"]] = by_val.get(r["GRID_VAL"], 0) + r["MJ_REQ_REM"]
    nat = _read(eng, f"SELECT GRID_VAL, MJ_REQ_REM FROM {mar.NAT_TABLE} "
                     f"WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'FAB' AND MAJ_CAT = 'M_TEES'").set_index("GRID_VAL").MJ_REQ_REM
    for v, x in nat.items():
        assert abs(by_val.get(v, 0) - x) < 1e-6, v



@pytest.mark.parametrize("grid,gv", [("MJ", None), ("FAB", None)])
def test_why_detail_mj_shares_add_up(built, grid, gv):
    """Store reasons' MJ shares add up to the store's MJ requirement left, and
    options' MJ_HELD to the stores' (minus stores with no held-back option)."""
    eng = built["engine"]
    with eng.connect() as conn:
        if grid != "MJ":
            gv = mar.store_rows_for_majcat(conn, "B_APPROVED", grid, "M_TEES")[0]["GRID_VAL"]
        why._detail_cache.clear()
        d = why.why_detail(conn, "B_APPROVED", "M_TEES", grid, gv)
    for s in d["stores"]:
        assert abs(sum(x["MJ"] for x in s["REASONS"]) - s["MJ_REQ_REM"]) < 1e-6, s["WERKS"]
    none = sum(s["MJ_REQ_REM"] for s in d["stores"] if s["REASONS"] and s["REASONS"][0]["STAGE"] == "MJ_NONE")
    total = sum(s["MJ_REQ_REM"] for s in d["stores"])
    assert abs(sum(o["MJ_HELD"] for o in d["options"]) - (total - none)) < 1e-6



# ---------------------------------------------------------------------------
# Could still go — size level (msa_alloc_fit)
# ---------------------------------------------------------------------------
def _fit_expected(built, mc, attr):
    """Independent twin of msa_alloc_fit.compute on the fixture frames (no
    cross-RDC draws in the fixture, so per RDC)."""
    L = built["listing"][built["listing"].MAJ_CAT == mc]
    A = built["alloc"][built["alloc"].MAJ_CAT == mc]
    M = built["msa"][built["msa"].MAJ_CAT == mc]
    left = M.groupby(["ARTICLE_NUMBER", "RDC"]).FNL_Q.sum().sub(
        A.groupby(["VAR_ART", "RDC"]).POOL_CONSUMED.sum().rename_axis(["ARTICLE_NUMBER", "RDC"]), fill_value=0)
    opt = M.groupby("ARTICLE_NUMBER").agg(GA=("GEN_ART_NUMBER", "first"), CLR=("CLR", "first"))
    U = A[(A.ALLOC_STATUS != "ALLOCATED") & (A.SZ_REQ > A.SHIP_QTY)].copy()
    U["REASON"] = [_ref_row_code(r) for r in U.itertuples()]
    U["Q"] = U.SZ_REQ - U.SHIP_QTY
    un = U.groupby(["VAR_ART", "RDC"]).Q.sum()
    B = L.copy()
    B["REQ"] = B.OPT_REQ_ROD.where(B.OPT_REQ_ROD.notna(), B.OPT_REQ)
    B = B[~((B.LISTED_FLAG == 1) & (B.ELIG_FLAG == 1)) & (B.MSA_FNL_Q > 0) & (B.REQ > 0)]
    nl = B.groupby(["GEN_ART_NUMBER", "CLR", "RDC"]).REQ.sum()
    szq = A.groupby("VAR_ART").SZ_REQ.sum()
    o = opt.assign(SZQ=szq.reindex(opt.index).fillna(0))
    tot_o = o.groupby(["GA", "CLR"]).SZQ.transform("sum")
    n_o = o.groupby(["GA", "CLR"]).SZQ.transform("size")
    w = (o.SZQ / tot_o).where(tot_o > 0, 1.0 / n_o)
    vals = {}
    if attr:
        for ga, s in L.groupby("GEN_ART_NUMBER")[attr]:
            vals[int(ga)] = max(_val(s))
    out = {}
    rest = {}
    for (v, rdc), q in left.items():
        if q <= 0 or v not in opt.index:
            continue
        ga, clr = int(opt.GA[v]), opt.CLR[v]
        f = min(q, un.get((v, rdc), 0.0))
        gv = vals.get(ga, mar.NOT_LISTED) if attr else ""
        e = out.setdefault(gv, {"LEFT": 0.0, "FIT_SIZE": 0.0, "FIT_LISTING": 0.0, "NO_NEED": 0.0})
        e["LEFT"] += q
        e["FIT_SIZE"] += f
        rest[(v, ga, clr, rdc, gv)] = q - f
    for (v, ga, clr, rdc, gv), q in rest.items():
        f = min(q, nl.get((ga, clr, rdc), 0.0) * w[v])
        out[gv]["FIT_LISTING"] += f
        out[gv]["NO_NEED"] += q - f
    return out


@pytest.mark.parametrize("grid,attr", [("MJ", None), ("FAB", "FAB")])
def test_size_fit_matches_independent_calc(built, grid, attr):
    from app.services import msa_alloc_fit as fit
    with built["engine"].connect() as conn:
        res = fit.compute(conn, "B_APPROVED", "M_TEES")
    assert res["by_size"] and not res["pooled"]
    got = {r["GRID_VAL"]: r for r in res["grids"][grid]}
    exp = _fit_expected(built, "M_TEES", attr)
    assert set(got) == set(exp)
    for gv, e in exp.items():
        for k in ("LEFT", "FIT_SIZE", "FIT_LISTING", "NO_NEED"):
            assert abs(got[gv][k] - e[k]) < 1e-6, (gv, k)


def test_size_fit_parts_add_up(built):
    from app.services import msa_alloc_fit as fit
    with built["engine"].connect() as conn:
        res = fit.compute(conn, "B_PARKED", "M_JEANS")
    mj = res["grids"]["MJ"][0]
    for g, rows in res["grids"].items():
        assert abs(sum(r["LEFT"] for r in rows) - mj["LEFT"]) < 1e-6, g      # every grid splits the same stock
        for r in rows:
            assert abs(r["FIT_SIZE"] + r["FIT_LISTING"] + r["NO_NEED"] - r["LEFT"]) < 1e-6
            assert abs(sum(x["QTY"] for x in r["REASONS"]) - r["FIT"]) < 1e-6
            assert all(x["STAGE"] in ("ALLOC", "LISTING") for x in r["REASONS"])



@pytest.mark.parametrize("grid", ["MJ", "FAB", "CLR"])
def test_size_fit_variants_tie_to_national_rows(built, grid):
    """The MSA article rows behind a value add up to the value's MSA, pool used
    and stock left of the build, and to the value's size-fit split."""
    from app.services import msa_alloc_fit as fit
    eng = built["engine"]
    with eng.connect() as conn:
        res = fit.compute(conn, "B_APPROVED", "M_TEES")
    nat = _read(eng, f"SELECT GRID_VAL, MSA_QTY, POOL_USED, MSA_REM FROM {mar.NAT_TABLE} "
                     f"WHERE BATCH_ID = 'B_APPROVED' AND GRID = :g AND MAJ_CAT = 'M_TEES'", g=grid).set_index("GRID_VAL")
    v = pd.DataFrame(res["variants"])
    v["GV"] = v.VALS.map(lambda d: d[grid])
    s = v.groupby("GV")[["MSA", "USED", "LEFT"]].sum()
    for gv, r in nat.iterrows():
        if gv not in s.index:
            assert r.MSA_QTY == 0 and r.POOL_USED == 0, gv
            continue
        assert abs(s.MSA[gv] - r.MSA_QTY) < 1e-6, gv
        assert abs(s.USED[gv] - r.POOL_USED) < 1e-6, gv
        assert abs(s.LEFT[gv] - r.MSA_REM) < 1e-6, gv
    pos = v[v.LEFT > 0].groupby("GV")[["LEFT", "FIT", "NO_NEED"]].sum()
    for r in res["grids"][grid]:
        for k in ("LEFT", "FIT", "NO_NEED"):
            assert abs(pos.loc[r["GRID_VAL"], k] - r[k]) < 1e-6, (r["GRID_VAL"], k)



def test_unsent_split_of_no_pool_msa(built):
    """NO_POOL_MSA with no round, stock left and no POOL_EMPTY remark → UNSENT;
    any of the three missing keeps NO_POOL_MSA; other codes untouched."""
    from sqlalchemy import text
    cases = [("NO_POOL_MSA", 0, 5.0, None, why.UNSENT),
             ("NO_POOL_MSA", None, 5.0, "", why.UNSENT),
             ("NO_POOL_MSA", 1, 5.0, None, "NO_POOL_MSA"),
             ("NO_POOL_MSA", 0, 0.0, None, "NO_POOL_MSA"),
             ("NO_POOL_MSA", 0, 5.0, " POOL_EMPTY(FNL_Q=5,live_pool=0);", "NO_POOL_MSA"),
             ("R07_SIZE_RATIO_LIVE", 0, 5.0, None, "R07_SIZE_RATIO_LIVE")]
    with built["engine"].connect() as conn:
        conn.execute(text("IF OBJECT_ID('tempdb..#unsent_t') IS NOT NULL DROP TABLE #unsent_t"))
        conn.execute(text("CREATE TABLE #unsent_t (SKIP_REASON NVARCHAR(400), ALLOC_ROUND INT, "
                          "FNL_Q_REM FLOAT, ALLOC_REMARKS NVARCHAR(400))"))
        conn.execute(text("INSERT INTO #unsent_t VALUES (:s, :r, :q, :m)"),
                     [{"s": s, "r": r, "q": q, "m": m} for s, r, q, m, _ in cases])
        got = [x[0] for x in conn.execute(text(
            f"SELECT rs.code FROM #unsent_t A{why.skip_apply({'ALLOC_ROUND', 'FNL_Q_REM', 'ALLOC_REMARKS'})}"))]
        old = [x[0] for x in conn.execute(text(f"SELECT rs.code FROM #unsent_t A{why.skip_apply(set())}"))]
    assert got == [c[-1] for c in cases]
    assert old == [_ref_code(c[0]) for c in cases]          # snapshots without the columns: unchanged


def test_unsent_reaches_the_why_rows(built):
    with built["engine"].connect() as conn:
        rows = why.why_rows(conn, "B_APPROVED")
    assert any(r["REASON"] == why.UNSENT for r in rows if r["STAGE"] in ("ALLOC", "MJ_ALLOC"))


def _grids_of(conn, batch, mc):
    from app.services import msa_alloc_fit as fit
    return list(fit.size_fit(conn, batch, mc)["grids"])


def _fresh():
    from app.services import msa_alloc_fit as fit
    fit._rows_cache.clear()
    fit._fit_cache.clear()
    return fit


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_one_read_matches_the_size_level_base_and_the_store_rows(built, batch, mc):
    """fit_all's single read gives `compute`'s sizes (stock left, size and listing
    need, share, grid values) and the review's store rows (plan, need at start,
    shipped, need left) of every grid."""
    fit = _fresh()
    with built["engine"].connect() as conn:
        base = {(v["VAR_ART"], v["RDC"]): v for v in fit.size_fit(conn, batch, mc)["variants"]}
        res = fit.fit_all(conn, batch, mc)
        got = {(v["VAR_ART"], v["RDC"]): v for v in res["variants"]}
        assert set(got) == set(base)
        for k, b in base.items():
            for c in ("MSA", "USED", "LEFT", "SIZE_NEED", "LIST_NEED", "SHARE"):
                assert abs(got[k][c] - b[c]) < 1e-6, (k, c)
            assert got[k]["VALS"] == b["VALS"], k
        for grid in res["grids"]:
            want = {(fit._w(r["WERKS"]), "" if grid == "MJ" else r["GRID_VAL"]): r
                    for r in mar.store_rows_for_majcat(conn, batch, grid, mc)}
            have = {(s["WERKS"], x): s for x, ss in res["fits"][grid]["stores"].items() for s in ss
                    if s["RDC"] is not None}
            assert set(have) == set(want), grid
            for k, w in want.items():
                for c in ("MBQ", "REQ_OP", "SHIP_QTY", "REQ_REM"):
                    assert abs(have[k][c] - float(w[c] or 0)) < 1e-6, (grid, k, c)
                assert abs(have[k]["STK"] - float(w["OP_STK"] or 0)) < 1e-6, (grid, k)   # no <grid>_STK_TTL here


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_could_still_go_whole_pieces_within_need_and_stock(built, batch, mc):
    """Per grid: whole pieces; a store never above its need left, a size never
    above its stock left; stock left = could still go + plan met + not asked;
    rules, stores and sizes all add up to each value."""
    from collections import defaultdict
    fit = _fresh()
    with built["engine"].connect() as conn:
        res = fit.fit_all(conn, batch, mc)
        capped = False
        for grid in res["grids"]:
            gf = res["fits"][grid]
            per_store, per_size = defaultdict(int), defaultdict(int)
            for s, x, vv, rd, sg, rs, q, a, inf in gf["cells"]:
                assert isinstance(q, int) and q > 0 and sg in ("ALLOC", "LISTING")
                per_store[(s, x)] += q
                per_size[f"{vv}|{rd}"] += q
            for x, ss in gf["stores"].items():
                for st in ss:
                    assert st["GO"] == per_store.get((st["WERKS"], x), 0)
                    assert st["GO"] <= st["REQ_REM"] + 1e-9, (grid, x, st["WERKS"])
            for v in res["variants"]:
                k = f"{v['VAR_ART']}|{'*' if res['pooled'] else v['RDC']}"
                f = gf["vfit"].get(k)
                if v["LEFT"] <= 0 or v["SHARE"] == 0 and f is None:
                    continue
                fitq, fsz, flist, asked, over, notask, rules = f
                assert fitq == per_size.get(k, 0) == fsz + flist
                assert fitq <= v["LEFT"] + 1e-9
                assert fitq + over + notask == int(round(v["LEFT"]))
                assert sum(r["QTY"] for r in rules) == fitq
                capped |= over > 0
            for row in gf["values"]:
                assert row["FIT"] + row["NO_NEED"] == row["LEFT"]
                assert row["NO_NEED"] == row["OVER_PLAN"] + row["NOT_ASKED"]
                assert row["FIT"] <= row["NEED"] + 1e-9
                assert sum(r["QTY"] for r in row["REASONS"]) == row["FIT"]
                assert sum(st["GO"] for st in gf["stores"].get(row["GRID_VAL"], [])) == row["FIT"]
        assert capped, "the fixture should have stores asking beyond their need left"


def test_one_read_is_kept_for_every_reviewer(built):
    from sqlalchemy import text
    """The second reader (another process: memory cleared) gets the saved read,
    not a new scan of the run."""
    fit = _fresh()
    with built["engine"].connect() as conn:
        first = fit.fit_all(conn, "B_APPROVED", "M_TEES")
        fit._fit_cache.clear()
        calls = []
        orig = fit._compute_all
        fit._compute_all = lambda *a, **k: calls.append(a) or orig(*a, **k)
        try:
            again = fit.fit_all(conn, "B_APPROVED", "M_TEES")
        finally:
            fit._compute_all = orig
        assert calls == [] and again == first
        n = conn.execute(text(f"SELECT COUNT(*) FROM {mar.FIT_TABLE} WHERE BATCH_ID = 'B_APPROVED'")).scalar()
        assert n == 1


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_store_options_and_the_article_drill_add_up(built, batch, mc):
    """A value's stores → a store's options → their sizes add up to the store's
    could still go; the article drill (option → stores) adds up to its sizes,
    rule by rule; the value's sizes hold its no store needs."""
    from collections import defaultdict
    fit = _fresh()
    with built["engine"].connect() as conn:
        res = fit.fit_all(conn, batch, mc)
        checked = 0
        for grid in res["grids"]:
            for row in res["fits"][grid]["values"]:
                vs = fit.value_stores(conn, batch, mc, grid, row["GRID_VAL"])
                assert vs["FIT"] == row["FIT"] == sum(s["GO"] for s in vs["stores"])
                assert sum(z["NO_NEED"] for z in vs["sizes"]) == row["NO_NEED"]
                for st in vs["stores"]:
                    if st["GO"] <= 0:
                        continue
                    so = fit.store_options(conn, batch, mc, grid, row["GRID_VAL"], st["WERKS"])
                    assert so["need_basis"] == ("OPT_NEED" if batch == "B_PARKED" else "DISPLAY")
                    assert sum(o["GO"] for o in so["options"]) == st["GO"]
                    for o in so["options"]:
                        assert sum(z["GO"] for z in o["sizes"]) == o["GO"] == sum(r["QTY"] for r in o["RULES"])
                        # the store's row of every grid, the value's own matching the store list
                        assert [c["GRID"] for c in o["CTX"]] == res["grids"]
                        own = next(c for c in o["CTX"] if c["GRID"] == grid)
                        assert own["REQ_REM"] == st["REQ_REM"] and own["MBQ"] == st["MBQ"]
                        assert 0 <= o["SIZES_STOCK"] <= o["SIZES_TOTAL"]
                        # never more than the option asked at the store
                        lst = [z for z in o["sizes"] if z["STAGE"] == "LISTING"]
                        if lst:
                            assert sum(z["GO"] for z in lst) <= lst[0]["OPT_REQ"] + 1e-9
                        # the option's own figures, allocator or listing: stock = MBQ − need
                        assert o["OPT_MBQ"] is not None and o["OPT_REQ"] is not None
                        if any(z["STAGE"] == "ALLOC" for z in o["sizes"]):
                            assert o["OPT_REQ"] <= 0 or abs(o["OPT_STK"] + o["OPT_REQ"] - o["OPT_MBQ"]) < 1e-9
                            # size by size (a size shipped above its need does not lower another's)
                            assert o["GO"] <= o["OPT_SZ_REQ"] + 1e-9
                    checked += 1
            opts = {(v["GEN_ART_NUMBER"], v["CLR"], v["RDC"]) for v in res["variants"]}
            for ga, clr, rdc in sorted(opts, key=str):
                d = fit.detail(conn, batch, mc, str(ga), clr, None, rdc, grid)
                assert sum(r["COULD_GO"] for r in d["rows"]) == sum(z["FIT"] for z in d["sizes"]), (grid, ga, clr)
                by = defaultdict(int)
                for r in d["rows"]:
                    assert r["STAGE"] in ("ALLOC", "LISTING", "PLAN_MET", "SHIPPED", "NO_NEED")
                    if r["STAGE"] == "PLAN_MET":
                        assert r["COULD_GO"] == 0
                    if r["COULD_GO"]:
                        by[(r["STAGE"], r["REASON"])] += r["COULD_GO"]
                exp = defaultdict(int)
                for z in d["sizes"]:
                    for x in z["REASONS"]:
                        exp[(x["STAGE"], x["REASON"])] += x["QTY"]
                assert dict(by) == {k: v for k, v in exp.items() if v}, (grid, ga, clr)
                for z in d["sizes"]:
                    one = fit.detail(conn, batch, mc, str(ga), clr, z["VAR_ART"], rdc, grid)
                    alloc = [r for r in one["rows"] if not r["EST"] and r["STAGE"] in ("ALLOC", "PLAN_MET")]
                    assert abs(sum(r["NEED"] for r in alloc) - z["SIZE_NEED"]) < 1e-6
                    assert abs(sum(r["NEED"] for r in one["rows"] if r["EST"]) - z["LIST_NEED"]) < 1e-6
                    assert sum(r["COULD_GO"] for r in one["rows"]) == z["FIT"]
        assert checked > 0
        assert fit.detail(conn, batch, mc)["ready"]


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS"), ("B_APPROVED", "L_TOP")])
def test_msa_options_national_and_at_a_store(built, batch, mc):
    """Options / Sizes tabs: every MSA option (and allocator option) over every
    RDC — MSA by RDC, shipped, stores — adding up to the MAJ_CAT's MSA and MSA
    left; could still go to the MJ value's. A store's MSA options (all RDCs, not
    only its own) add up to the MJ / grid value's MSA left, its could still go to
    the store's, and each option's status at the store is the allocator's, else
    the listing's, else not on its listing."""
    from sqlalchemy import text
    fit = _fresh()
    li, al, ms = (built[k] for k in ("listing", "alloc", "msa"))
    li, al, ms = li[li.MAJ_CAT == mc], al[al.MAJ_CAT == mc], ms[ms.MAJ_CAT == mc]
    ok = lambda ga, clr: (int(ga), str(clr).strip().upper())                    # noqa: E731
    of = lambda df, k: df[pd.Series([ok(g, c) == k for g, c in zip(df.GEN_ART_NUMBER, df.CLR)],  # noqa: E731
                                    index=df.index, dtype=bool)]
    every = {ok(r.GEN_ART_NUMBER, r.CLR) for r in ms.itertuples()} | {ok(r.GEN_ART_NUMBER, r.CLR) for r in al.itertuples()}
    msa_of = {k: of(ms, k).FNL_Q.sum() for k in every}
    left_of = {k: msa_of[k] - of(al, k).POOL_CONSUMED.sum() for k in every}
    want = {k for k in every if msa_of[k] > 0 or abs(left_of[k]) >= 0.5}     # only options with MSA
    assert want != every or mc == "L_TOP"                                    # the fixture has some without
    with built["engine"].connect() as conn:
        nat = {(r["GRID"], r["GRID_VAL"]): r for r in conn.execute(text(
            f"SELECT GRID, GRID_VAL, MSA_QTY, MSA_REM FROM {mar.NAT_TABLE} WHERE BATCH_ID = :b AND MAJ_CAT = :mc"),
            {"b": batch, "mc": mc}).mappings()}
        n = fit.national_options(conn, batch, mc)
        res = fit.fit_all(conn, batch, mc)
        mj = nat[("MJ", "")]
        assert {(o["GEN_ART_NUMBER"], o["CLR"]) for o in n["options"]} == want
        for part in ("options", "sizes"):
            assert abs(sum(o["MSA"] for o in n[part]) - mj["MSA_QTY"]) < 1e-6, part
            assert abs(sum(o["LEFT"] for o in n[part]) - mj["MSA_REM"]) < 1e-6, part
            for o in n[part]:
                assert abs(sum(o["MSA_RDC"].values()) - o["MSA"]) < 1e-6
        fit_mj = sum(v["FIT"] for v in res["fits"]["MJ"]["values"])
        assert sum(o["FIT"] for o in n["options"]) == sum(z["FIT"] for z in n["sizes"]) == fit_mj
        assert set(n["rdcs"]) == set(ms.RDC)
        for o in n["options"]:
            k = (o["GEN_ART_NUMBER"], o["CLR"])
            a, m, l_ = of(al, k), of(ms, k), of(li, k)
            assert o["MSA_RDC"] == pytest.approx(m.groupby("RDC").FNL_Q.sum().to_dict())
            assert abs(o["SHIP"] - a.SHIP_QTY.sum()) < 1e-6
            assert o["STORES_ALLOC"] == a.WERKS.nunique()
            assert o["STORES_SHIP"] == a[a.SHIP_QTY > 0].WERKS.nunique()
            assert o["STORES_LISTING"] == l_.WERKS.nunique()
            assert o["STORES_LISTED"] == l_[(l_.LISTED_FLAG == 1) & (l_.ELIG_FLAG.fillna(1) == 1)].WERKS.nunique()
        stopt = conn.execute(text(f"SELECT COUNT(*) FROM {mar.STOPT_TABLE} WHERE BATCH_ID = :b AND MAJ_CAT = :mc"),
                             {"b": batch, "mc": mc}).scalar()
        on_list = {w for w, g, c in zip(li.WERKS, li.GEN_ART_NUMBER, li.CLR) if ok(g, c) in every}
        assert stopt == len(on_list | set(al.WERKS))
        for w in STORES:
            so = fit.store_msa_options(conn, batch, mc, "MJ", None, w)
            assert so["rdc"] == "DW01" and set(so["rdcs"]) == set(ms.RDC)
            assert {(i["GEN_ART_NUMBER"], i["CLR"]) for i in so["items"]} == want
            assert abs(sum(i["LEFT"] for i in so["items"]) - mj["MSA_REM"]) < 1e-6, w
            st = next((x for x in res["fits"]["MJ"]["stores"].get("", []) if x["WERKS"] == w), None)
            assert sum(i["GO"] for i in so["items"]) == (st["GO"] if st else 0), w
            for i in so["items"]:
                k = (i["GEN_ART_NUMBER"], i["CLR"])
                a, l_ = of(al[al.WERKS == w], k), of(li[li.WERKS == w], k)
                assert i["MSA_AT"] == pytest.approx(i["MSA_RDC"].get("DW01", 0.0))
                # variants at run time / at closing (MSA left), every RDC
                vm = of(ms, k).groupby("ARTICLE_NUMBER").FNL_Q.sum()
                vu = of(al, k).groupby("VAR_ART").POOL_CONSUMED.sum()
                vl = vm.sub(vu, fill_value=0)
                assert i["VARS_MSA"] == int((vm > 0).sum()) and i["VARS_LEFT"] == int((vl >= 0.5).sum())
                if len(a):
                    assert i["AT"] == "ALLOC"
                    assert abs(i["SHIP_QTY"] - a.SHIP_QTY.sum()) < 1e-6 and abs(i["SZ_REQ"] - a.SZ_REQ.sum()) < 1e-6
                    assert i["SIZES"] == len(a) and i["SIZES_SHIPPED"] == int((a.SHIP_QTY > 0).sum())
                    st_ = set(a.ALLOC_STATUS)
                    assert i["STATUS"] == ("ALLOCATED" if st_ == {"ALLOCATED"} else "PARTIAL" if a.SHIP_QTY.sum() > 0
                                           else max(st_))
                    assert (i["REASON"] == "") == (i["STATUS"] == "ALLOCATED")
                elif len(l_):
                    r = l_.iloc[0]
                    ok_ = r.LISTED_FLAG == 1 and (pd.isna(r.ELIG_FLAG) or r.ELIG_FLAG == 1)
                    assert i["AT"] == "LISTING"
                    assert i["STATUS"] == ("LISTED" if ok_ else "NOT ELIGIBLE" if r.LISTED_FLAG == 1 else "NOT LISTED")
                    assert i["OPT_STK"] == r.STK_TTL
                    if not ok_:
                        assert i["REASON"]
                else:
                    assert i["AT"] == "NONE" and i["STATUS"] == "NOT ON LISTING"
            for grid in res["grids"]:
                if grid == "MJ":
                    continue
                for row in res["fits"][grid]["values"]:
                    gv = row["GRID_VAL"]
                    so = fit.store_msa_options(conn, batch, mc, grid, gv, w)
                    assert abs(sum(i["LEFT"] for i in so["items"]) - nat[(grid, gv)]["MSA_REM"]) < 1e-6, (grid, gv, w)
                    st = next((x for x in res["fits"][grid]["stores"].get(gv, []) if x["WERKS"] == w), None)
                    assert sum(i["GO"] for i in so["items"]) == (st["GO"] if st else 0), (grid, gv, w)


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS"), ("B_APPROVED", "L_TOP")])
def test_store_option_sizes_add_up_to_the_store_option(built, batch, mc):
    """Store › option › sizes (user 2026-11-27: "store opt to var/size in that opt"): the option's sizes
    carry its MSA at the run / left over every RDC, and the store's size rows add up to the store's
    option row — shipped, size need, could still go; an option a listing gate kept from the allocator
    with a need shows that gate on every size (estimated need); else no size row at the store (NO_ROW)."""
    from sqlalchemy import text
    fit = _fresh()
    planned = 0
    with built["engine"].connect() as conn:
        # each size's plan CONT % at the store (user 2026-12-09: "add sz plan cont% also"): the store's
        # Master_CONT_SZ row, else CO, read straight from the table here
        cont = {(fit._w(st), fit._sz(sz)): float(c) for st, sz, c in conn.execute(
            text("SELECT ST_CD, SZ, CONT FROM Master_CONT_SZ WHERE MAJ_CAT = :m"), {"m": mc})}
        even = fit._sz(fit._size_curve(conn, mc)[1]) == "N"
        for w in STORES:
            so = fit.store_msa_options(conn, batch, mc, "MJ", None, w)
            for i in so["items"]:
                z = fit.store_option_sizes(conn, batch, mc, i["GEN_ART_NUMBER"], i["CLR"], w)
                rows = z["rows"]
                for r in rows:
                    sz = fit._sz(r["SZ"]) if r["SZ"] else None
                    if not sz or sz in fit.SZ_FULL or even:
                        continue
                    src = "STORE" if (fit._w(w), sz) in cont else "CO" if ("CO", sz) in cont else "NONE"
                    want = cont.get((fit._w(w), sz), cont.get(("CO", sz), 0.0))
                    assert r["SZ_PLAN_SRC"] == src and r["SZ_PLAN_PCT"] == pytest.approx(round(want * 100, 2)), (w, r["VAR_ART"])
                    planned += src != "NONE"
                assert abs(sum(r["MSA"] for r in rows) - i["MSA"]) < 1e-6, (w, i["GEN_ART_NUMBER"], i["CLR"])
                assert abs(sum(r["LEFT"] for r in rows) - i["LEFT"]) < 1e-6
                for r in rows:
                    assert abs(sum(r["MSA_RDC"].values()) - r["MSA"]) < 1e-6
                assert sum(r["COULD_GO"] for r in rows) == i["GO"], (w, i["GEN_ART_NUMBER"], i["CLR"])
                if i["AT"] == "ALLOC":
                    assert abs(sum(r["SHIP_QTY"] for r in rows) - i["SHIP_QTY"]) < 1e-6
                    assert abs(sum(r["SZ_REQ"] or 0 for r in rows) - i["SZ_REQ"]) < 1e-6
                    assert sum(1 for r in rows if r["SZ_REQ"] is not None) <= i["SIZES"]
                    assert z["gate"] is None and not any(r["EST"] for r in rows)
                    assert all(r["STAGE"] in ("ALLOC", "PLAN_MET", "SHIPPED", "NO_NEED") for r in rows)
                elif z["gate"] is not None:
                    assert i["AT"] == "LISTING" and all(r["EST"] and r["STAGE"] in ("LISTING", "PLAN_MET") for r in rows)
                    assert abs(sum(r["NEED"] for r in rows) - z["gate"]["OPT_REQ"]) < 1e-6 or not any(r["SHARE"] for r in rows)
                else:
                    assert all(r["STAGE"] == "NO_ROW" and not r["EST"] for r in rows)
    assert planned > 0 or not cont or even          # a MAJ_CAT with a store / CO plan shows it


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_size_plan_is_the_grid_chain_by_size(built, batch, mc):
    """Sizes tab: per store x size the grid's chain with SZ as the dimension —
    CONT = the store's Master_CONT_SZ row, else CO; A beside real sizes = 0;
    SZ_APPLICABLE N = even — DISP_Q / MBQ@100% = ROUND(MJ × CONT), MBQ@growth =
    ROUND(that × growth), stock from ARS_GRID_MJ_SZ, need, shipped, need left,
    the MJ requirement left split over the sizes (adds up to the MAJ_CAT's)."""
    import math
    fit = _fresh()
    r0 = lambda x: int(math.floor(x + 0.5))                                   # noqa: E731
    li, al = built["listing"], built["alloc"]
    li, al = li[li.MAJ_CAT == mc], al[al.MAJ_CAT == mc]
    curve = {}
    for st, m, z, c in SZ_CURVE:
        if m == mc:
            curve.setdefault(st, {})[z] = c
    stock = {(w, z): q for w, m, z, q in SZ_STOCK if m == mc}
    with built["engine"].connect() as conn:
        fit.fit_all(conn, batch, mc)
        n = fit.national_options(conn, batch, mc)
    sizes = sorted({"M", "L"})                                    # MSA / allocator sizes + the CO curve's real sizes
    mjst = li.groupby("WERKS").agg(MO=("MJ_MBQ_ORIG", "max"), DQ=("MJ_DISP_Q", "max"), RQ=("MJ_REQ", "max"))
    ship = al.groupby(["WERKS", "SZ"]).SHIP_QTY.sum().to_dict()
    hold = al.groupby(["WERKS", "SZ"]).HOLD_QTY.sum().to_dict()
    mj_ship = al.groupby("WERKS").SHIP_QTY.sum().to_dict()
    exp = {}
    for w, r in mjst.iterrows():
        mine = []
        for z in sizes:
            if mc == "M_JEANS":
                sh, src = 1.0 / len(sizes), "EVEN_N"
            elif z in curve.get(w, {}):
                sh, src = curve[w][z], "STORE"
            elif z in curve.get("CO", {}):
                sh, src = curve["CO"][z], "CO"
            else:
                sh, src = 0.0, "NONE"
            mo = r0(r.MO * sh) if sh > 0 else 0
            m = r0(mo * 1.1)
            stk, sp, hd = stock.get((w, z), 0.0), ship.get((w, z), 0.0), hold.get((w, z), 0.0)
            if mo <= 0 and stk <= 0 and sp <= 0 and hd <= 0:
                continue
            req = max(m - stk, 0.0)
            mine.append({"WERKS": w, "SZ": z, "SHARE": sh, "SRC": src, "DISP_Q": r0(r.DQ * sh) if sh > 0 else 0,
                         "MBQ_ORIG": mo, "MBQ": m, "STK": stk, "REQ_ORIG": max(mo - stk, 0.0), "REQ_OP": req,
                         "SHIP_QTY": sp, "HOLD_QTY": hd, "REQ_REM": max(req - sp, 0.0), "MJ_REQ_REM": 0.0})
        rem = max(r.RQ - mj_ship.get(w, 0.0), 0.0)
        tr, to = sum(x["REQ_REM"] for x in mine), sum(x["REQ_OP"] for x in mine)
        for x in mine:
            if rem > 0:
                x["MJ_REQ_REM"] = rem * (x["REQ_REM"] / tr if tr > 0 else x["REQ_OP"] / to if to > 0 else 1 / len(mine))
            exp[(w, x["SZ"])] = x
    got = {(x[0], x[1]): dict(zip(n["sz_fields"], x)) for x in n["sz_stores"]}
    assert set(got) == set(exp)
    for k, e in exp.items():
        for c, v in e.items():
            assert got[k][c] == pytest.approx(v), (k, c)
    assert n["growth"] == 110 and n["sz_applicable"] == ("N" if mc == "M_JEANS" else "Y")
    want_rem = sum(max(r.RQ - mj_ship.get(w, 0.0), 0.0) for w, r in mjst.iterrows()
                   if any(k[0] == w for k in exp))
    by_sz = {z["SZ"]: z for z in n["sizes"]}
    assert sum(z["MJ_REQ_REM"] for z in n["sizes"]) == pytest.approx(want_rem)
    for z in sizes:
        rows = [e for k, e in exp.items() if k[1] == z]
        for c in ("MBQ_ORIG", "MBQ", "STK", "REQ_OP", "SHIP_QTY", "MJ_REQ_REM"):
            assert by_sz[z][c] == pytest.approx(sum(e[c] for e in rows)), (z, c)
        assert by_sz[z]["STORES"] == len(rows)
        assert by_sz[z]["PARAMETER"] == mar.parameter_of(by_sz[z]["LEFT"], by_sz[z]["MJ_REQ_REM"])
    if mc == "M_TEES":
        assert got[("S2", "M")]["SRC"] == "STORE" and got[("S2", "L")]["SRC"] == "CO"   # the grid's CO fallback
        assert "A" not in by_sz                                                        # A beside real sizes plans nothing


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_store_grids_explain_the_store_need_left(built, batch, mc):
    """Stores tab › MJ_REQ_REM hover: a store's need left grid by grid adds up
    to the review's store rows of every grid (MJ = its MJ_REQ_REM), values short
    and options = Σ CEIL(need left ÷ the store's option MBQ — ACS_D only where it
    has none) over the short values (user 2026-11-26); the MSA of its values at
    the run / left (the store's RDC: the fixture never draws across RDCs) and the
    options left (msa_alloc_optrem)."""
    import math
    from app.services import msa_alloc_optrem as orm
    fit = _fresh()
    orm._ready = False
    with built["engine"].connect() as conn:
        res = fit.fit_all(conn, batch, mc)
        n_left = len(orm.options(conn, batch, mc)["items"])
        rows = {g: mar.store_rows_for_majcat(conn, batch, g, mc) for g in res["grids"]}
        checked = 0
        for w in STORES:
            sg = fit.store_grids(conn, batch, mc, w)
            assert [g["GRID"] for g in sg["grids"]] == res["grids"] and sg["grids"][0]["GRID"] == "MJ"
            for g in sg["grids"]:
                mine = [r for r in rows[g["GRID"]] if fit._w(r["WERKS"]) == w]
                want = sum(max(float(r["REQ_REM"] or 0), 0) for r in mine)
                assert g["REQ_REM"] == pytest.approx(want), (w, g["GRID"])
                assert g["VALUES"] == len(mine) and g["SHORT"] == sum(1 for r in mine if float(r["REQ_REM"] or 0) > 0)
                assert g["MBQ"] == pytest.approx(sum(float(r["MBQ"] or 0) for r in mine))
                fr = [x for x, ss in res["fits"][g["GRID"]]["stores"].items() for x in ss
                      if x["WERKS"] == w and x["REQ_REM"] > 0]
                by_val = {v["VAL"]: v for v in g["ROWS"]}
                want_o, no = 0, 0
                for x in fr:
                    v = by_val[next(k for k, ss in res["fits"][g["GRID"]]["stores"].items() if x in ss)]
                    per = v["OPT_MBQ"] if v["OPT_MBQ"] else x.get("ACS_D")
                    assert v["OPTS_BASIS"] == ("OPT_MBQ" if v["OPT_MBQ"] else "ACS_D")
                    if per:
                        want_o += math.ceil(x["REQ_REM"] / per - 1e-9)
                    else:
                        no += 1
                assert g["OPTS"] == want_o and g["NO_ACS"] == no
                if sg["opt_mbq"]:
                    assert sg["opt_mbq"] == pytest.approx(12.0)          # every allocator row's OPT_MBQ in the fixture
                short_v = [v for v in g["ROWS"] if v["REQ_REM"] > 0]        # a grid's MSA: its short values
                for k in ("MSA", "MSA_LEFT", "OPTS_LEFT", "OPTS_OK"):
                    assert g[k] == pytest.approx(sum(v[k] or 0 for v in short_v)), (w, g["GRID"], k)
                    assert g[f"{k}_ALL"] == pytest.approx(sum(v[k] or 0 for v in g["ROWS"])), (w, g["GRID"], k)
                if g["GRID"] == "MJ":
                    rdc = sg["rdc"]
                    want_m = [v for v in res["variants"] if res["pooled"] or fit._w(v["RDC"]) == rdc]
                    assert g["MSA_ALL"] == pytest.approx(sum(v["MSA"] for v in want_m))
                    assert g["MSA_LEFT_ALL"] == pytest.approx(sum(v["LEFT"] for v in want_m))
                    assert g["OPTS_LEFT_ALL"] == n_left
                assert len(g["REM_KEYS"]) == g["OPTS_LEFT"] and len(g["REM_KEYS_ALL"]) == g["OPTS_LEFT_ALL"]
                assert all(len(v["REM_KEYS"]) == v["OPTS_LEFT"] for v in g["ROWS"])
                assert len(g["ROWS"]) == g["VALUES"]
                assert [v["REQ_REM"] for v in g["ROWS"]][:g["SHORT"]] == sorted((x["REQ_REM"] for x in fr), reverse=True)
                assert sum(v["MBQ"] for v in g["ROWS"]) == pytest.approx(g["MBQ"])
                checked += g["SHORT"]
        assert checked > 0


def test_plan_split_counts_planned_stores_by_status(built):
    """MAJ_CAT table PLAN STORES and its hover: every MJ store row once, planned =
    DISP_Q > 0, status = the Stores tab's STORE_STATUS; the national MJ rows and
    totals carry PLAN_STORES. One store row is set to DISP_Q 0 for the test."""
    from sqlalchemy import text
    from app.api.v1.endpoints import msa_alloc_review as ep
    eng = built["engine"]
    where = f"FROM {mar.STORE_TABLE} WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ'"
    with eng.connect() as conn:
        w, mc, old = conn.execute(text(f"SELECT TOP 1 WERKS, MAJ_CAT, DISP_Q {where} ORDER BY WERKS, MAJ_CAT")).first()
        conn.execute(text(f"UPDATE {mar.STORE_TABLE} SET DISP_Q = 0 WHERE BATCH_ID = 'B_APPROVED' "
                          f"AND GRID = 'MJ' AND WERKS = :w AND MAJ_CAT = :mc"), {"w": w, "mc": mc})
        conn.commit()
        try:
            ep._plan_cache.clear()
            rows = pd.DataFrame(conn.execute(text(f"SELECT * {where}")).mappings().all())
            plan = ep._plan_split(conn, "B_APPROVED", ep._batch_or_404(conn, "B_APPROVED"))
            assert set(plan) == set(rows.MAJ_CAT)
            for m, g in rows.groupby("MAJ_CAT"):
                want = {}
                for r in g.to_dict("records"):
                    k = (r["DISP_Q"] > 0, ep._store_status(r))
                    t = want.setdefault(k, {"STORES": 0, "SHIP_STORES": 0, "SHIP_QTY": 0.0, "REQ_REM": 0.0})
                    t["STORES"] += 1
                    t["SHIP_STORES"] += int(r["SHIP_QTY"] > 0)
                    t["SHIP_QTY"] += r["SHIP_QTY"]
                    t["REQ_REM"] += r["REQ_REM"]
                got = {(bool(p["PLANNED"]), p["STORE_STATUS"]): p for p in plan[m]}
                assert set(got) == set(want), m
                for k, t in want.items():
                    assert got[k]["STORES"] == t["STORES"] and got[k]["SHIP_STORES"] == t["SHIP_STORES"], (m, k)
                    assert got[k]["SHIP_QTY"] == pytest.approx(t["SHIP_QTY"]) and got[k]["REQ_REM"] == pytest.approx(t["REQ_REM"])
            assert any(not p["PLANNED"] for p in plan[mc])
            nat = ep._national(conn, "B_APPROVED", "MJ", None, None, None, None, True, False, False)
            for i in nat["items"]:
                assert i["PLAN_STORES"] == int(((rows.MAJ_CAT == i["MAJ_CAT"]) & (rows.DISP_Q > 0)).sum()), i["MAJ_CAT"]
            assert nat["totals"]["PLAN_STORES"] == int((rows.DISP_Q > 0).sum()) == len(rows) - 1
        finally:
            conn.execute(text(f"UPDATE {mar.STORE_TABLE} SET DISP_Q = :d WHERE BATCH_ID = 'B_APPROVED' "
                              f"AND GRID = 'MJ' AND WERKS = :w AND MAJ_CAT = :mc"), {"d": old, "w": w, "mc": mc})
            conn.commit()
            ep._plan_cache.clear()


def _over_expected(A):
    """Shipped size rows (store × variant): ship above MAX(SZ_MBQ − SZ_STK, 0) and why."""
    g = (A[A.SHIP_QTY > 0].groupby(["WERKS", "GEN_ART_NUMBER", "CLR", "VAR_ART"])
         .agg(SHIP=("SHIP_QTY", "sum"), MBQ=("SZ_MBQ", "max"), STK=("SZ_STK", "max"), PAK=("PAK_SZ", "max"),
              RND=("ALLOC_ROUND", "max"), FAB=("FAB", "max")).reset_index())
    g["OVER"] = (g.SHIP - (g.MBQ - g.STK).clip(lower=0)).clip(lower=0)
    g["CAUSE"] = [mar.over_cause(o, p, r) if o > 0 else None for o, p, r in zip(g.OVER, g.PAK, g.RND)]
    g["FABV"] = [mar.BLANK if v is None or pd.isna(v) else (str(v).strip().upper() or mar.BLANK) for v in g.FAB]
    return g


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_over_100_bottom_up(built, batch, mc):
    """OVER 100%, bottom-up: each shipped size's ship above its room to 100 % of
    its size plan, added up per store and MAJ_CAT (GET /over-sizes, the Stores
    tab) and per grid value (over_plan) — every grid adds up to the MAJ_CAT, a
    store's grids to its figure; the why (pack / rounds / other) adds up too."""
    from app.api.v1.endpoints import msa_alloc_review as ep
    fit = _fresh()
    fit._over_rows_cache.clear()
    ep._over_cache.clear()
    g = _over_expected(built["alloc"][built["alloc"].MAJ_CAT == mc])
    assert g.OVER.sum() > 0 and {"PACK", "ROUNDS"} <= set(g.CAUSE.dropna())
    with built["engine"].connect() as conn:
        over = ep._over_by_store(conn, batch, ep._batch_or_404(conn, batch))[mc]
        for w, s in g.groupby("WERKS"):
            got = over.get(w, {})
            assert got.get("OVER_100", 0) == pytest.approx(s.OVER.sum()), w
            assert got.get("SHIP", 0) == pytest.approx(s.SHIP.sum()) and got.get("SIZES_OVER", 0) == int((s.OVER > 0).sum())
            for c in mar.OVER_CAUSES:
                assert got.get(f"OVER_{c}", 0) == pytest.approx(s[s.CAUSE == c].OVER.sum()), (w, c)
        tot = ep._over_of_majcat(over)
        assert tot["OVER_100"] == pytest.approx(g.OVER.sum()) and tot["OVER_STORES"] == g[g.OVER > 0].WERKS.nunique()
        op = fit.over_plan(conn, batch, mc)
        assert [x["GRID"] for x in op["grids"]] == list(GRIDS)
        for x in op["grids"]:                                 # every grid splits the same over
            assert x["OVER"] == pytest.approx(g.OVER.sum()) and x["SHIP_QTY"] == pytest.approx(g.SHIP.sum()), x["GRID"]
            assert sum(x[f"OVER_{c}"] for c in mar.OVER_CAUSES) == pytest.approx(x["OVER"])
        fab = {v["VAL"]: v for v in next(x for x in op["grids"] if x["GRID"] == "FAB")["ROWS"]}
        for v, s in g.groupby("FABV"):
            assert fab[v]["OVER"] == pytest.approx(s.OVER.sum()) and fab[v]["STORES_OVER"] == s[s.OVER > 0].WERKS.nunique(), v
        for w in STORES:
            one = fit.over_plan(conn, batch, mc, w)
            assert all(x["OVER"] == pytest.approx(over.get(w, {}).get("OVER_100", 0)) for x in one["grids"]), w


def test_grt_stock_and_open_pending_on_majcat_rows(built):
    """MAJ_CAT table PROC_GRT / UNPROC_GRT (latest ET_MSA_STK load, SLOC V02_GRT /
    0032) and GRT_PEND / PEND_ALL (open pending list; a run not in the list yet
    adds its SHIP). The live tables are made here for this test only."""
    from sqlalchemy import text
    from app.api.v1.endpoints import msa_alloc_review as ep
    with built["engine"].connect() as conn:
        _create(conn, mar.GRT_STK_VIEW, ["[DATE] DATE", "SLOC NVARCHAR(20)", "STK_Q FLOAT", "MAJ_CAT NVARCHAR(50)"])
        _create(conn, mar.PEND_TABLE, ["MAJ_CAT NVARCHAR(50)", "SESSION_ID NVARCHAR(50)", "ALLOC_TYPE NVARCHAR(10)",
                                       "ALLOC_QTY FLOAT", "DO_QTY FLOAT", "IS_CLOSED BIT"])
        stk = [("2026-11-24", "V02_GRT", 10, "M_TEES"), ("2026-11-24", "V02_GRT", 5, "M_TEES"),
               ("2026-11-24", "0032", 7, "M_TEES"), ("2026-11-24", "0001", 99, "M_TEES"),   # not a review SLOC
               ("2026-11-24", "V01", 4, "M_TEES"), ("2026-11-24", "V01", 2, "M_TEES"),       # V01 column
               ("2026-11-23", "V02_GRT", 1000, "M_TEES"),                                 # an older load
               ("2026-11-24", "0032", 3, "M_JEANS")]
        for d, sl, q, m in stk:
            conn.execute(text(f"INSERT INTO {mar.GRT_STK_VIEW} VALUES (:d, :s, :q, :m)"), {"d": d, "s": sl, "q": q, "m": m})
        pend = [("M_TEES", "OLD_RUN", "GRT", 20, 5, 0), ("M_TEES", "OLD_RUN", None, 30, 0, 0),
                ("M_TEES", "B_APPROVED", "FRESH", 8, 2, 0), ("M_TEES", "OLD_RUN", "GRT", 9, 0, 1),   # closed
                ("M_TEES", "OLD_RUN", "", 4, 4, 0),                                                 # fully dispatched
                ("M_JEANS", "OLD_RUN", "grt", 6, 0, 0)]
        for m, b, t, a, d, c in pend:
            conn.execute(text(f"INSERT INTO {mar.PEND_TABLE} VALUES (:m, :b, :t, :a, :d, :c)"),
                         {"m": m, "b": b, "t": t, "a": a, "d": d, "c": c})
        conn.commit()
        try:
            stock = mar.grt_stock(conn)
            assert stock["M_TEES"]["PROC_GRT"] == 15 and stock["M_TEES"]["UNPROC_GRT"] == 7 and stock["M_TEES"]["V01"] == 6
            assert stock["M_JEANS"]["PROC_GRT"] == 0 and stock["M_JEANS"]["UNPROC_GRT"] == 3
            for bid, in_list in (("B_APPROVED", True), ("B_PARKED", False)):
                ep._live_cache.clear()
                d = ep._national(conn, bid, "MJ", None, None, None, None, True, False, False, with_live=True)
                assert d["live"] == {"grt_date": "2026-11-24", "run_in_pending": in_list}
                by = {i["MAJ_CAT"]: i for i in d["items"]}
                t = by["M_TEES"]
                assert (t["PROC_GRT"], t["UNPROC_GRT"], t["V01"], t["GRT_PEND"]) == (15, 7, 6, 15)
                assert d["totals"]["V01"] == 6
                run = 6 if in_list else t["SHIP_QTY"]                     # its open rows, else its SHIP
                assert t["PEND_RUN"] == pytest.approx(run)
                assert t["PEND_ALL"] == pytest.approx(15 + 30 + 6 + (0 if in_list else run))
                assert by["M_JEANS"]["GRT_PEND"] == 6 and by["L_TOP"]["PROC_GRT"] == 0
                assert d["totals"]["GRT_PEND"] == 21
            # without the live tables the review stands, the columns are empty
            conn.execute(text(f"DROP TABLE {mar.PEND_TABLE}"))
            conn.commit()
            ep._live_cache.clear()
            d = ep._national(conn, "B_APPROVED", "MJ", None, None, None, None, True, False, False, with_live=True)
            assert all(i["PEND_ALL"] is None and i["GRT_PEND"] is None for i in d["items"])
            assert d["items"][0]["PROC_GRT"] is not None and d["live"] == {"grt_date": "2026-11-24"}
        finally:
            for t in (mar.GRT_STK_VIEW, mar.PEND_TABLE):
                conn.execute(text(f"IF OBJECT_ID('dbo.{t}') IS NOT NULL DROP TABLE {t}"))
            conn.commit()
            ep._live_cache.clear()



def test_fill_after_the_run_bottom_up_and_stores_below_80(built):
    """FILL % bottom-up (user 2026-11-26): per store MIN(MAX(OP_STK + SHIP, 0), MBQ)
    (stock above the MBQ is not counted) ÷ MBQ; a MAJ_CAT = Σ ÷ Σ MBQ over its stores;
    FILL <80% on MAJ_CAT rows = its stores below mar.FILL_MIN, by band; store rows
    carry their own fill; exports carry both. One store row gets stock 2 × MBQ."""
    from sqlalchemy import text
    from app.api.v1.endpoints import msa_alloc_review as ep
    f = mar.store_fill
    assert f(100, 150, 0)["FILL_QTY"] == 100 and f(100, 150, 0)["FILL_BAND"] == "FULL"
    assert f(100, 30, 40) == {"FILL_QTY": 70, "FILL_PCT": 70, "FILL_LOW": 1, "FILL_BAND": "LT80"}
    assert f(100, 20, 10)["FILL_BAND"] == "LT50" and f(100, 85, 0)["FILL_BAND"] == "LT100"
    assert f(100, -20, 10)["FILL_QTY"] == 0 and f(0, 5, 5)["FILL_PCT"] is None and f(0, 5, 5)["FILL_LOW"] == 0
    eng = built["engine"]
    where = f"FROM {mar.STORE_TABLE} WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ'"
    with eng.connect() as conn:
        w, mc, old = conn.execute(text(f"SELECT TOP 1 WERKS, MAJ_CAT, OP_STK {where} AND MBQ > 0 ORDER BY WERKS, MAJ_CAT")).first()
        conn.execute(text(f"UPDATE {mar.STORE_TABLE} SET OP_STK = 2 * MBQ WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ' "
                          f"AND WERKS = :w AND MAJ_CAT = :mc"), {"w": w, "mc": mc})
        conn.commit()
        try:
            for bid in ("B_APPROVED", "B_PARKED"):
                ep._fill_cache.clear()
                rows = pd.DataFrame(conn.execute(text(
                    f"SELECT * FROM {mar.STORE_TABLE} WHERE BATCH_ID = :b AND GRID = 'MJ'"), {"b": bid}).mappings().all())
                rows["Q"] = [min(max(s + sh, 0.0), m) if m > 0 else 0.0 for m, s, sh in zip(rows.MBQ, rows.OP_STK, rows.SHIP_QTY)]
                rows["LOW"] = [(m > 0 and q < mar.FILL_MIN / 100 * m) for m, q in zip(rows.MBQ, rows.Q)]
                if bid == "B_APPROVED":           # the edited store counts only up to its MBQ
                    x = rows[(rows.WERKS == w) & (rows.MAJ_CAT == mc)].iloc[0]
                    assert x.Q == x.MBQ and x.OP_STK + x.SHIP_QTY > x.MBQ
                nat = ep._national(conn, bid, "MJ", None, None, None, None, True, False, False)
                assert nat["items"]
                for i in nat["items"]:
                    g = rows[rows.MAJ_CAT == i["MAJ_CAT"]]
                    mbq = g.MBQ[g.MBQ > 0].sum()
                    assert i["FILL_QTY"] == pytest.approx(g.Q.sum()), i["MAJ_CAT"]
                    assert i["FILL_PCT"] == (pytest.approx(g.Q.sum() / mbq * 100, abs=0.01) if mbq > 0 else None)
                    assert i["FILL_LOW"] == int(g.LOW.sum())
                    assert i["FILL_LT50"] + i["FILL_LT80"] + i["FILL_LT100"] + i["FILL_FULL"] == int((g.MBQ > 0).sum())
                t = nat["totals"]
                assert t["FILL_LOW"] == int(rows.LOW.sum())
                assert t["FILL_PCT"] == pytest.approx(rows.Q.sum() / rows.MBQ[rows.MBQ > 0].sum() * 100, abs=0.01)
                df = ep._national_frame(nat["items"], "MJ", 100, bid)
                assert list(df["STORES_FILL_<80%"]) == [i["FILL_LOW"] for i in nat["items"]]
                assert "FILL_%" not in ep._national_frame(nat["items"], "FAB", 100, bid).columns
            st = ep._decorate_store([dict(r) for r in mar.store_rows_for_majcat(conn, "B_APPROVED", "MJ", mc)])
            x = next(r for r in st if r["WERKS"] == w)
            assert x["FILL_PCT"] == 100 and x["FILL_BAND"] == "FULL"
            assert sum(r["FILL_LOW"] for r in st) == next(i for i in ep._national(
                conn, "B_APPROVED", "MJ", None, None, None, None, True, False, False)["items"] if i["MAJ_CAT"] == mc)["FILL_LOW"]
            assert "FILL_%" in ep._store_frame(st, "MJ", 100, "B_APPROVED", "WERKS").columns
        finally:
            conn.execute(text(f"UPDATE {mar.STORE_TABLE} SET OP_STK = :o WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ' "
                              f"AND WERKS = :w AND MAJ_CAT = :mc"), {"o": old, "w": w, "mc": mc})
            conn.commit()
            ep._fill_cache.clear()



def _excess_expected(rows, x_days, cap, basis="x"):
    """Independent excess per store row: rows have OP_STK, SHIP_QTY, DISP_Q, MBQ_ORIG, ALC_D, REQ_REM."""
    out = []
    for r in rows:
        cl = r["OP_STK"] + r["SHIP_QTY"]
        sal = (r["MBQ_ORIG"] - r["DISP_Q"]) / r["ALC_D"] if r["ALC_D"] > 0 and r["MBQ_ORIG"] > r["DISP_Q"] else 0.0
        e = math.floor(max(cl - r["MBQ_ORIG"] * cap, 0))
        ex = math.floor(max(cl - (r["DISP_Q"] + sal * x_days), 0))
        b = ex if basis == "x" else e
        ret = 0 if r["OP_STK"] <= 0 else min(b, math.floor(r["OP_STK"]))
        lim = r["MBQ_ORIG"] * cap
        be = (None if e <= 0 else "NOPLAN" if r["MBQ_ORIG"] <= 0 else "P130" if cl <= lim * 1.3
              else "P150" if cl <= lim * 1.5 else "P200" if cl <= lim * 2 else "PMORE")
        bx = (None if ex <= 0 else "NOPLAN" if r["MBQ_ORIG"] <= 0 else "NOSALE" if sal <= 0
              else "X2" if cl - r["DISP_Q"] <= sal * 2 * x_days else "X4" if cl - r["DISP_Q"] <= sal * 4 * x_days else "XMORE")
        out.append({**r, "EXC": e, "EXC_X": ex, "RET": ret, "BAND_EXC": be, "BAND_X": bx})
    return out


def _excess_sum(rows):
    t = {"STORES_EXC": sum(r["EXC"] > 0 for r in rows), "EXC": sum(r["EXC"] for r in rows),
         "STORES_EXC_X": sum(r["EXC_X"] > 0 for r in rows), "EXC_X": sum(r["EXC_X"] for r in rows),
         "STORES_RET": sum(r["RET"] > 0 for r in rows), "RET": sum(r["RET"] for r in rows),
         "STORES_NOPLAN": sum(r["RET"] > 0 and r["MBQ_ORIG"] <= 0 for r in rows),
         "NOPLAN_RET": sum(r["RET"] for r in rows if r["MBQ_ORIG"] <= 0),
         "STORES_SHORT": sum(r["REQ_REM"] > 0 for r in rows), "SHORT": sum(r["REQ_REM"] for r in rows if r["REQ_REM"] > 0)}
    by_rdc = {}
    for r in rows:
        a = by_rdc.setdefault(r["RDC"], [0.0, 0.0])
        a[0] += r["RET"]
        a[1] += r["REQ_REM"] if r["REQ_REM"] > 0 else 0
    t["CAN_GO"] = sum(min(a, b) for a, b in by_rdc.values())
    from app.services import msa_alloc_excess as exc
    for b in exc.EXC_BANDS:
        t[f"EB_{b}_N"] = sum(r["BAND_EXC"] == b for r in rows)
        t[f"EB_{b}_Q"] = sum(r["EXC"] for r in rows if r["BAND_EXC"] == b)
    for b in exc.X_BANDS:
        t[f"XB_{b}_N"] = sum(r["BAND_X"] == b for r in rows)
        t[f"XB_{b}_Q"] = sum(r["EXC_X"] for r in rows if r["BAND_X"] == b)
    return t


@pytest.mark.parametrize("x_days,basis", [(45, "x"), (0, "x"), (10, "cap")])
def test_excess_by_majcat_matches_independent_calc(built, x_days, basis):
    """Excess / GRT by MAJ_CAT (user 2026-11-26): per store stock after the run (OP_STK + SHIP)
    over 100 % of plan and over display + X days (sale/day = (MBQ@100% − DISP_Q) ÷ ALC_D),
    the GRT qty on the basis (whole pieces, at most the stock now), the short stores and
    what the returns could cover in the same RDC — against the MJ store rows."""
    from sqlalchemy import text
    from app.services import msa_alloc_excess as exc
    from app.api.v1.endpoints import msa_alloc_review as ep
    exc._ready = False
    eng = built["engine"]
    with eng.connect() as conn:
        for bid in ("B_APPROVED", "B_PARKED"):
            st = [dict(r) for r in conn.execute(text(
                f"SELECT WERKS, MAJ_CAT, RDC, DISP_Q, MBQ_ORIG, OP_STK, SHIP_QTY, REQ_REM FROM {mar.STORE_TABLE} "
                f"WHERE BATCH_ID = :b AND GRID = 'MJ'"), {"b": bid}).mappings()]
            for r in st:
                r["ALC_D"] = ALC_D_OF[r["WERKS"]]
            want = _excess_expected(st, x_days, 1.0, basis)
            s = exc.summary(conn, bid, "mj", x_days, basis)
            got = {i["MAJ_CAT"]: i for i in s["items"]}
            exp = {}
            for mc in {r["MAJ_CAT"] for r in want}:
                t = _excess_sum([r for r in want if r["MAJ_CAT"] == mc])
                if t["EXC"] > 0 or t["EXC_X"] > 0 or t["SHORT"] > 0:
                    exp[mc] = t
            assert set(got) == set(exp), bid
            for mc, t in exp.items():
                for k, v in t.items():
                    assert got[mc][k] == pytest.approx(v), (bid, mc, k)
            assert s["totals"]["RET"] == pytest.approx(sum(t["RET"] for t in exp.values()))
            assert any(t["RET"] > 0 for t in exp.values()) and any(t["SHORT"] > 0 for t in exp.values())
            # the stores of one MAJ_CAT: the rows behind the counts
            mc = max(exp, key=lambda m: exp[m]["RET"])
            ret = exc.store_rows(conn, bid, "mj", x_days, basis, maj_cat=mc, only="ret")
            assert len(ret) == exp[mc]["STORES_RET"]
            assert sum(r["RET"] for r in ret) == pytest.approx(exp[mc]["RET"])
            assert all(r["ST_NAME"] is None or isinstance(r["ST_NAME"], str) for r in ret)
            # the GRT workbook carries every store line with something to send back
            rows = exc.store_rows(conn, bid, "mj", x_days, basis)
            f = ep._grt_frames(rows, "mj", x_days, basis, bid, s["grids"])
            assert f["GRT LIST"]["GRT QTY (PACK + SEND TO RDC)"].sum() == pytest.approx(s["totals"]["RET"])
            assert f["STORE TOTALS"]["GRT QTY"].sum() == pytest.approx(s["totals"]["RET"]) if len(f["STORE TOTALS"]) else True
            assert f["SHORT STORES"]["NEED LEFT"].sum() == pytest.approx(s["totals"]["SHORT"])
            assert set(f) == {"GRT LIST", "STORE TOTALS", "WHERE IT GOES", "SHORT STORES", "RULE"}


def test_excess_by_grid_capped_active_and_blank(built):
    """By grid: the Primary grids and the grids with a cap on (fixture: FAB at 130 %, CLR has no
    cap → out), limit = MBQ@100% × cap; FAB is not active for M_JEANS (GH_FAB 0) → out unless
    active_only is off; the (BLANK) value is left out."""
    from sqlalchemy import text
    from app.services import msa_alloc_excess as exc
    exc._ready = False
    eng = built["engine"]
    with eng.connect() as conn:
        s = exc.summary(conn, "B_APPROVED", "grid", 45, "x", True)
        assert [(g["grid"], g["kind"], g["cap_pct"]) for g in s["grids"]] == [("FAB", "CAP", 130.0)]
        assert {i["GRID"] for i in s["items"]} <= {"FAB"}
        assert "M_JEANS" not in {i["MAJ_CAT"] for i in s["items"]}
        assert mar.BLANK not in {i["GRID_VAL"] for i in s["items"]}
        s_all = exc.summary(conn, "B_APPROVED", "grid", 45, "x", False)
        assert "M_JEANS" in {i["MAJ_CAT"] for i in s_all["items"]}
        assert all(i["ACTIVE"] is False for i in s_all["items"] if i["MAJ_CAT"] == "M_JEANS")
        # independent: the FAB store rows of each MAJ_CAT (built on first drill)
        for mc in ("M_TEES", "M_JEANS"):
            rows = [dict(r) for r in mar.store_rows_for_majcat(conn, "B_APPROVED", "FAB", mc)]
            rows = [{"WERKS": r["WERKS"], "MAJ_CAT": mc, "RDC": r["RDC"], "GRID_VAL": r["GRID_VAL"],
                     **{k: float(r[k] or 0) for k in ("DISP_Q", "MBQ_ORIG", "OP_STK", "SHIP_QTY", "REQ_REM")},
                     "ALC_D": ALC_D_OF[r["WERKS"]]} for r in rows if r["GRID_VAL"] != mar.BLANK]
            want = _excess_expected(rows, 45, 1.3)
            got = {i["GRID_VAL"]: i for i in s_all["items"] if i["MAJ_CAT"] == mc}
            for v in {r["GRID_VAL"] for r in want}:
                t = _excess_sum([r for r in want if r["GRID_VAL"] == v])
                if t["EXC"] > 0 or t["EXC_X"] > 0 or t["SHORT"] > 0:
                    for k in ("STORES_EXC", "EXC", "EXC_X", "RET", "SHORT", "CAN_GO"):
                        assert got[v][k] == pytest.approx(t[k]), (mc, v, k)
                else:
                    assert v not in got
        n = conn.execute(text(f"SELECT COUNT(*) FROM {exc.EXCB_TABLE} WHERE BATCH_ID = 'B_APPROVED'")).scalar()
        assert n == 2                                            # MJ + FAB read once each


def test_excess_split_grid_by_grid_and_at_a_store(built):
    """The excess hover (user 2026-11-26: "hover on excess number based on grid ... click on
    that grid than show inside of grid values ... same thing on store wise"): one MAJ_CAT grid
    by grid — MJ, then every Primary / capped grid checked or not (FAB is not checked for
    M_JEANS) — with distinct stores per grid, each value as the By grid report has it, and
    at one store every value row with its limits."""
    from app.services import msa_alloc_excess as exc
    exc._ready = False
    eng = built["engine"]
    with eng.connect() as conn:
        mj = {i["MAJ_CAT"]: i for i in exc.summary(conn, "B_APPROVED", "mj", 45, "x")["items"]}
        by_grid = exc.summary(conn, "B_APPROVED", "grid", 45, "x", False)["items"]
        for mc in ("M_TEES", "M_JEANS"):
            sp = exc.grid_split(conn, "B_APPROVED", mc, 45, "x")
            assert [g["GRID"] for g in sp["grids"]] == ["MJ", "FAB"]
            g_mj, g_fab = sp["grids"]
            assert g_mj["KIND"] == "MJ" and g_mj["ACTIVE"] is True and g_fab["CAP_PCT"] == 130.0
            if mc in mj:                                          # MJ: the MAJ_CAT row of the By MAJ_CAT report
                for k in ("STORES_EXC", "EXC", "STORES_EXC_X", "EXC_X", "STORES_RET", "RET"):
                    assert g_mj[k] == pytest.approx(mj[mc][k]), (mc, k)
                assert len(g_mj["rows"]) == 1 and g_mj["rows"][0]["EB_P130_N"] == mj[mc]["EB_P130_N"]
            assert g_fab["ACTIVE"] is (mc != "M_JEANS")
            want = {i["GRID_VAL"]: i for i in by_grid if i["MAJ_CAT"] == mc and i["GRID"] == "FAB"}
            assert {v["GRID_VAL"] for v in g_fab["rows"]} == set(want)
            for v in g_fab["rows"]:
                for k in exc.SUM_KEYS:
                    assert v[k] == pytest.approx(want[v["GRID_VAL"]][k]), (mc, v["GRID_VAL"], k)
            # distinct stores per grid, independent
            rows = [dict(r) for r in mar.store_rows_for_majcat(conn, "B_APPROVED", "FAB", mc)]
            rows = [{"WERKS": r["WERKS"], "RDC": r["RDC"], "GRID_VAL": r["GRID_VAL"],
                     **{k: float(r[k] or 0) for k in ("DISP_Q", "MBQ_ORIG", "OP_STK", "SHIP_QTY", "REQ_REM")},
                     "ALC_D": ALC_D_OF[r["WERKS"]]} for r in rows if r["GRID_VAL"] != mar.BLANK]
            e = _excess_expected(rows, 45, 1.3)
            assert g_fab["STORES_EXC"] == len({r["WERKS"] for r in e if r["EXC"] > 0})
            assert g_fab["STORES_EXC_X"] == len({r["WERKS"] for r in e if r["EXC_X"] > 0})
            assert g_fab["EXC"] == pytest.approx(sum(r["EXC"] for r in e))
            assert g_fab["VALUES_EXC"] == len({r["GRID_VAL"] for r in e if r["EXC"] > 0})
            # at one store: every value row of every grid, with its limit and band
            w = max(e, key=lambda r: r["EXC"])["WERKS"]
            st = exc.grid_split(conn, "B_APPROVED", mc, 45, "x", werks=w)
            fab = st["grids"][1]
            mine = {r["GRID_VAL"]: r for r in e if r["WERKS"] == w}
            for v in fab["rows"]:
                m = mine[v["GRID_VAL"]]
                assert v["LIM"] == pytest.approx(m["MBQ_ORIG"] * 1.3)
                assert (v["EXC"], v["EXC_X"], v["RET"], v["BAND_EXC"], v["BAND_X"]) == (m["EXC"], m["EXC_X"], m["RET"], m["BAND_EXC"], m["BAND_X"])
            assert fab["EXC"] == pytest.approx(sum(v["EXC"] for v in fab["rows"]))
            assert fab["STORES_EXC"] in (0, 1)


def test_optrem_judge_rules():
    """The TBL size check on the sizes left (msa_alloc_optrem.judge): CONT share of the company
    plan's real sizes, A / NA left = a full option, no plan / SZ_APPLICABLE N not judged, COUNT."""
    from app.services import msa_alloc_optrem as orm
    cont = orm.size_check_of({"tbl_size_check": "CONT", "size_cont_threshold": 0.5})
    plan = {"M": 0.4, "L": 0.6, "A": 1.0}
    j = orm.judge({"M": 5, "L": 0}, plan, cont)
    assert (j["SHARE"], j["PASS"], j["JUDGED"], j["SIZES_LEFT"], j["SIZES"], j["SZ_GONE"]) == (0.4, False, True, 1, 2, "L")
    assert orm.judge({"M": 0, "L": 3}, plan, cont)["PASS"] is True
    j = orm.judge({"A": 2, "M": 0}, plan, cont)                       # an A article left: the whole option
    assert (j["PASS"], j["JUDGED"], j["SIZES"], j["SIZES_LEFT"]) == (True, False, 1, 1)
    assert orm.judge({"M": 1}, None, cont)["JUDGED"] is False          # no company plan
    assert orm.judge({"M": 1}, plan, cont, sz_app_n=True)["PASS"] is True
    assert orm.size_check_of({"size_cont_threshold": 40})["cont"] == 0.4   # a percent read as a share
    cnt = orm.size_check_of({"tbl_size_check": "COUNT", "size_threshold": 0.6, "min_size_count": 2})
    assert orm.judge({"S": 1, "M": 1, "L": 0}, plan, cnt)["PASS"] is True      # 2 / 3, 2 sizes
    assert orm.judge({"S": 1, "M": 0, "L": 0}, plan, cnt)["PASS"] is False


def test_optrem_options_left_and_tbl_size_check(built, monkeypatch):
    """MSA REM OPTS (user 2026-11-26, "4/15"): every option of the run's MSA with stock left
    (FNL_Q − POOL_CONSUMED, article by article, ≥ 1), its sizes left judged by the run's TBL
    size check (CONT 50 % here: M_TEES passes only with L left, 0.6 of the CO plan; M_JEANS is
    SZ_APPLICABLE N and L_TOP has no plan — not judged), its stores with a display."""
    from sqlalchemy import text
    from app.services import msa_alloc_optrem as orm
    orm._ready = False
    monkeypatch.setattr(orm, "run_size_check",
                        lambda conn, b: orm.size_check_of({"tbl_size_check": "CONT", "size_cont_threshold": 50}))
    with built["engine"].connect() as conn:                 # read again with this test's check
        conn.execute(text(f"DELETE FROM {orm.OPTB_TABLE}"))
        conn.commit()
    msa, alloc, listing = built["msa"], built["alloc"], built["listing"]
    used = alloc.groupby("VAR_ART")["POOL_CONSUMED"].sum().to_dict()
    disp = listing[listing["MJ_DISP_Q"].fillna(0) > 0]
    exp = {}
    for (mc, ga, clr), g in msa.groupby(["MAJ_CAT", "GEN_ART_NUMBER", "CLR"]):
        left_sz = {}
        for _, r in g.iterrows():
            left_sz[r["SZ"]] = left_sz.get(r["SZ"], 0.0) + r["FNL_Q"] - used.get(r["ARTICLE_NUMBER"], 0.0)
        left = g["FNL_Q"].sum() - sum(used.get(a, 0.0) for a in g["ARTICLE_NUMBER"].unique())
        if left < 1:
            continue
        have = {z for z, q in left_sz.items() if q > 0}
        judged = mc == "M_TEES"
        ok = ("L" in have) if judged else bool(have)
        st = disp[(disp["MAJ_CAT"] == mc) & (disp["GEN_ART_NUMBER"].astype(str) == str(ga)) & (disp["CLR"] == clr)]
        exp[(mc, str(ga), clr)] = {"LEFT_Q": left, "PASS": ok, "JUDGED": judged, "SIZES_LEFT": len(have), "STORES": len(st)}
    assert exp and any(v["PASS"] for v in exp.values()) and any(not v["PASS"] for v in exp.values())
    with built["engine"].connect() as conn:
        got = {}
        for mc in ("M_TEES", "M_JEANS", "L_TOP"):
            for o in orm.options(conn, "B_APPROVED", mc)["items"]:
                got[(o["MAJ_CAT"], o["GEN_ART_NUMBER"], o["CLR"])] = o
        assert set(got) == set(exp)
        for k, e in exp.items():
            o = got[k]
            assert o["LEFT_Q"] == pytest.approx(e["LEFT_Q"]), k
            assert (o["PASS"], o["JUDGED"], o["SIZES_LEFT"], o["STORES"]) == (e["PASS"], e["JUDGED"], e["SIZES_LEFT"], e["STORES"]), k
            assert o["OS_OTHER"] == o["STORES"]          # the fixture's listing has no OPT_TYPE / OPT_STATUS
            szr = {z[0]: z for z in o["SZ_ROWS"]}         # size by size: [size, CO plan %, MSA, used, left]
            g = msa[(msa["MAJ_CAT"] == k[0]) & (msa["GEN_ART_NUMBER"] == k[1]) & (msa["CLR"] == k[2])]
            for z, gz in g.groupby("SZ"):
                assert szr[z][2] == pytest.approx(gz["FNL_Q"].sum())
                assert szr[z][4] == pytest.approx(gz["FNL_Q"].sum() - sum(used.get(a, 0.0) for a in gz["ARTICLE_NUMBER"]))
            if k[0] == "M_TEES":
                assert szr["M"][1] == pytest.approx(40.0) and szr["L"][1] == pytest.approx(60.0)
        s = {i["MAJ_CAT"]: i for i in orm.by_majcat(conn, "B_APPROVED")["items"]}
        for mc in {k[0] for k in exp}:
            mine = [v for k, v in exp.items() if k[0] == mc]
            assert s[mc]["OPTS"] == len(mine) and s[mc]["OPTS_OK"] == sum(v["PASS"] for v in mine)
            assert s[mc]["LEFT_OK"] == pytest.approx(sum(v["LEFT_Q"] for v in mine if v["PASS"]))
        n = conn.execute(text(f"SELECT COUNT(*) FROM {orm.OPTB_TABLE} WHERE BATCH_ID = 'B_APPROVED'")).scalar()
        assert n == 1                                    # read once


@pytest.mark.parametrize("batch,mc", [("B_APPROVED", "M_TEES"), ("B_APPROVED", "M_JEANS")])
def test_store_fits_msa_left_per_store(built, batch, mc):
    """Stores tab MSA REM / MSA REM OPTS (user 2026-11-26): per store, the options whose
    value in every checked grid is a value the store is short in (fixture: FAB has a cap —
    checked for M_TEES, switched off for M_JEANS by GH_FAB 0; CLR has no cap), at a store
    still short in the MAJ_CAT; their MSA left and how many are left / pass."""
    from app.services import msa_alloc_optrem as orm
    fit = _fresh()
    orm._ready = False
    with built["engine"].connect() as conn:
        res = fit.fit_all(conn, batch, mc)
        got = fit.store_fits(conn, batch, mc)
        left_keys = {(o["GEN_ART_NUMBER"], o["CLR"].strip().upper()) for o in orm.options(conn, batch, mc)["items"]}
    assert got["checked"] == (["MJ", "FAB"] if mc == "M_TEES" else ["MJ"])
    short_fab = {}
    for x, rows in res["fits"]["FAB"]["stores"].items():
        for st in rows:
            if st["REQ_REM"] > 0:
                short_fab.setdefault(st["WERKS"], set()).add(str(x))
    left = {}
    for v in res["variants"]:
        k = f"{v['GEN_ART_NUMBER']}|{v['CLR']}"
        rk = "*" if res["pooled"] else fit._w(v["RDC"])
        left.setdefault(rk, {}).setdefault(k, 0.0)
        left[rk][k] += v["LEFT"]
    by_w = {i["WERKS"]: i for i in got["items"]}
    assert set(by_w) == {st["WERKS"] for st in res["fits"]["MJ"]["stores"][""]}
    for st in res["fits"]["MJ"]["stores"][""]:
        w = st["WERKS"]
        lf = left.get("*" if res["pooled"] else fit._w(st["RDC"]), {})
        fits = [] if st["REQ_REM"] <= 0 else [
            f"{o['GEN_ART_NUMBER']}|{o['CLR']}" for o in res["options"]
            if mc != "M_TEES" or str(o["VALS"].get("FAB", "")) in short_fab.get(w, set())]
        assert by_w[w]["MSA_REM"] == pytest.approx(sum(max(lf.get(k, 0.0), 0.0) for k in fits)), w
        keys = [k for k in fits if (k.split("|")[0], k.split("|")[1].upper()) in left_keys]
        assert by_w[w]["OPTS_LEFT"] == len(keys) and len(by_w[w]["REM_KEYS"]) == len(keys)


def test_store_status_at_the_run(built):
    """Store report STORE STATUS (user 2026-11-26: "add upc in store report means status"):
    the store's ST_STATUS on the run's listing rows, OLD / NEW / UPC (trimmed, any case), else
    OTHER; on the store rows of the Stores tab and the excess store lists."""
    from app.services import msa_alloc_excess as exc
    mar._st_status_cache.clear()
    with built["engine"].connect() as conn:
        assert mar.store_statuses(conn, "B_APPROVED") == {"S1": "OLD", "S2": "UPC", "S3": "NEW", "S4": "OTHER"}
        rows = mar.enrich_stores(conn, [{"WERKS": w} for w in STORES], "B_APPROVED")
        assert [r["ST_STATUS"] for r in rows] == ["OLD", "UPC", "NEW", "OTHER"]
        assert "ST_STATUS" not in mar.enrich_stores(conn, [{"WERKS": "S1"}])[0]     # no batch: unchanged
        exc._ready = False
        xs = exc.store_rows(conn, "B_APPROVED", "mj", 45, "x", maj_cat="M_TEES")
        assert xs and all(r["ST_STATUS"] == {"S1": "OLD", "S2": "UPC", "S3": "NEW", "S4": "OTHER"}[r["WERKS"]] for r in xs)


def test_rdc_split_of_msa_grt_and_pending(built, monkeypatch):
    """MAJ_CAT table RDC hovers (user 2026-11-26: "add hover on msa_qty, msa_rem, proc_grt,
    unproc_grt, pend_qty … rdc wise"): the run's MSA at each RDC, what the run drew from it
    and what is left (adding up to the MAJ_CAT row), the live GRT stock by its ST_CD and the
    open pending list at the reserving RDC (SRC_RDC, else RDC); a run not in the list yet
    adds its shipments at the RDC they came from."""
    from sqlalchemy import text
    from app.api.v1.endpoints import msa_alloc_review as ep
    from app.services.rls_scope import UNLIMITED
    msa, alloc = built["msa"], built["alloc"]
    with built["engine"].connect() as conn:
        run = mar.rdc_run_split(conn, "B_APPROVED")
        want_m = msa.groupby(["MAJ_CAT", "RDC"])["FNL_Q"].sum().to_dict()
        want_u = alloc.groupby(["MAJ_CAT", "RDC"])["POOL_CONSUMED"].sum().to_dict()
        for (mc, rdc), q in want_m.items():
            assert run[mc][rdc]["MSA_QTY"] == pytest.approx(q), (mc, rdc)
            assert run[mc][rdc]["MSA_REM"] == pytest.approx(q - want_u.get((mc, rdc), 0.0)), (mc, rdc)
        nat = {r["MAJ_CAT"]: r for r in mar.national_rows(conn, "B_APPROVED", mar.MJ, True)}
        for mc, r in nat.items():
            assert sum(c["MSA_QTY"] for c in run.get(mc, {}).values()) == pytest.approx(float(r["MSA_QTY"] or 0)), mc
            assert sum(c["MSA_REM"] for c in run.get(mc, {}).values()) == pytest.approx(float(r["MSA_REM"] or 0)), mc
        _create(conn, mar.GRT_STK_VIEW, ["[DATE] DATE", "ST_CD NVARCHAR(20)", "SLOC NVARCHAR(20)", "STK_Q FLOAT", "MAJ_CAT NVARCHAR(50)"])
        _create(conn, mar.PEND_TABLE, ["MAJ_CAT NVARCHAR(50)", "SESSION_ID NVARCHAR(50)", "ALLOC_TYPE NVARCHAR(10)", "RDC NVARCHAR(20)",
                                       "SRC_RDC NVARCHAR(20)", "ALLOC_QTY FLOAT", "DO_QTY FLOAT", "IS_CLOSED BIT"])
        for row in [("2026-11-24", "DW01", "V02_GRT", 10, "M_TEES"), ("2026-11-24", "DH24", "V02_GRT", 5, "M_TEES"),
                    ("2026-11-24", "DH24", "0032", 7, "M_TEES"), ("2026-11-23", "DW01", "V02_GRT", 1000, "M_TEES"),
                    ("2026-11-24", "DH24", "V01", 3, "M_TEES")]:
            conn.execute(text(f"INSERT INTO {mar.GRT_STK_VIEW} VALUES (:d, :r, :s, :q, :m)"), dict(zip("drsqm", row)))
        for row in [("M_TEES", "OLD_RUN", "GRT", "DW01", None, 20, 5, 0), ("M_TEES", "OLD_RUN", "FRESH", "DW01", "DH24", 30, 0, 0),
                    ("M_TEES", "OLD_RUN", "GRT", "DH24", " ", 9, 0, 0), ("M_TEES", "OLD_RUN", "GRT", "DH24", None, 9, 0, 1)]:
            conn.execute(text(f"INSERT INTO {mar.PEND_TABLE} VALUES (:m, :b, :t, :r, :s, :a, :d, :c)"), dict(zip("mbtrsadc", row)))
        conn.commit()
        try:
            live = mar.rdc_live_split(conn, "B_APPROVED")
            t = live["by_mc"]["M_TEES"]
            assert (t["DW01"]["PROC_GRT"], t["DH24"]["PROC_GRT"], t["DH24"]["UNPROC_GRT"]) == (10, 5, 7)
            assert t["DH24"]["V01"] == 3 and t["DW01"].get("V01", 0) == 0
            assert (t["DW01"]["GRT_PEND"], t["DW01"]["PEND_ALL"]) == (15, 15)        # SRC_RDC DH24 reserves the FRESH row
            assert (t["DH24"]["GRT_PEND"], t["DH24"]["PEND_ALL"]) == (9, 39)
            assert live["grt_date"] == "2026-11-24" and live["in_list"] is False
            monkeypatch.setattr(ep, "get_data_engine", lambda: built["engine"])
            ep._live_cache.clear()
            ep._rdc_cache.clear()
            d = ep.rdc_split(batch_id="B_PARKED", current_user=None, scope=UNLIMITED).data
            got = {(i["MAJ_CAT"], i["RDC"]): i for i in d["items"]}
            ship = alloc[alloc["MAJ_CAT"] == "M_TEES"].groupby("RDC")["SHIP_QTY"].sum().to_dict()
            assert got[("M_TEES", "DW01")]["PEND_ALL"] == pytest.approx(15 + ship.get("DW01", 0))   # parked: + its SHIP
            assert got[("M_TEES", "DH24")]["PEND_ALL"] == pytest.approx(39 + ship.get("DH24", 0))
            assert got[("M_TEES", "DH24")]["V01"] == 3 and got[("M_TEES", "DW01")]["V01"] == 0
            assert d["live"] is True and d["grt_date"] == "2026-11-24"
        finally:
            for tb in (mar.GRT_STK_VIEW, mar.PEND_TABLE):
                conn.execute(text(f"IF OBJECT_ID('dbo.{tb}') IS NOT NULL DROP TABLE {tb}"))
            conn.commit()
            ep._live_cache.clear()
            ep._rdc_cache.clear()


def test_option_age_takes_the_latest_last_grc_of_its_sizes(built):
    """AGE of an option = today − its LAST GRC; when its articles (sizes) carry different last dates,
    the latest one (user 2026-12-09: "in case of multiple last date within one opt than consider
    max/last grc"). The master's GRC columns are added here for this test only."""
    import datetime
    from sqlalchemy import text
    d = datetime.date
    with built["engine"].connect() as conn:
        conn.execute(text("ALTER TABLE vw_master_product ADD GEN_ART_NUMBER NVARCHAR(30) NULL, CLR NVARCHAR(50) NULL, "
                          "F_GRC_DATE NVARCHAR(10) NULL, L_GRC_DATE NVARCHAR(10) NULL"))
        for ga, clr, f, last in [("900001", "blk ", "2026-10-05", "2026-11-20"), ("900001", "BLK", "2026-10-01", "2026-12-01"),
                                 ("900001", "BLK", "0", "0"), ("900002", "RED", "2026-09-01", "0")]:
            conn.execute(text("INSERT INTO vw_master_product (MAJ_CAT, GEN_ART_NUMBER, CLR, F_GRC_DATE, L_GRC_DATE) "
                              "VALUES ('ZZ_AGE', :g, :c, :f, :l)"), {"g": ga, "c": clr, "f": f, "l": last})
        conn.commit()
        try:
            mar._age_cache.clear()
            by = mar.option_ages(conn, "ZZ_AGE")["by"]
            assert by[(900001, "BLK")] == (d(2026, 10, 1), d(2026, 12, 1))       # earliest first, latest last
            assert by[(900002, "RED")] == (d(2026, 9, 1), None)
            rows = [{"GEN_ART_NUMBER": "900001", "CLR": "BLK"}, {"GEN_ART_NUMBER": "900002", "CLR": "RED"}]
            mar.add_option_ages(rows, {"date": d(2026, 12, 9), "by": by})
            assert rows[0]["AGE"] == 8 and rows[0]["LAST_GRC"] == "2026-12-01"   # from the latest last GRC
            assert rows[1]["AGE"] == 99                                            # no last: from the first
        finally:
            conn.execute(text("DELETE FROM vw_master_product WHERE MAJ_CAT = 'ZZ_AGE'"))
            conn.execute(text("ALTER TABLE vw_master_product DROP COLUMN GEN_ART_NUMBER, CLR, F_GRC_DATE, L_GRC_DATE"))
            conn.commit()
            mar._age_cache.clear()


def test_store_list_is_the_store_wise_one_liner(built):
    """Store level, no store open: one line per store = its MJ store rows added up (every store
    metric, MAJ_CATs with a need or a shipment, MAJ_CATs short, fill after the run ≤ MBQ, MAJ_CATs
    filled below FILL_MIN); the stores add up to the MAJ_CAT table."""
    from sqlalchemy import text
    with built["engine"].connect() as conn:
        st = {r["WERKS"]: r for r in mar.store_list(conn, "B_APPROVED")}
        rows = pd.DataFrame(conn.execute(text(f"SELECT * FROM {mar.STORE_TABLE} WHERE BATCH_ID = 'B_APPROVED' AND GRID = 'MJ'")).mappings().all())
        nat = mar.national_rows(conn, "B_APPROVED", "MJ", True)
    assert set(st) == set(rows.WERKS) == set(STORES)
    for w, g in rows.groupby("WERKS"):
        s = st[w]
        for c in mar._STORE_METRICS:
            assert float(s[c]) == pytest.approx(float(g[c].fillna(0).sum())), (w, c)
        assert s["MAJCATS"] == int(((g.REQ_OP > 0) | (g.SHIP_QTY > 0)).sum())
        assert s["MAJCATS_SHORT"] == int((g.REQ_REM > 0).sum())
        fills = [mar.store_fill(m, o, sh) for m, o, sh in zip(g.MBQ, g.OP_STK, g.SHIP_QTY)]
        assert float(s["FILL_QTY"]) == pytest.approx(sum(f["FILL_QTY"] for f in fills))
        assert s["FILL_LOW"] == sum(f["FILL_LOW"] for f in fills)
    for c in ("DISP_Q", "MBQ", "OP_STK", "REQ_OP", "SHIP_QTY", "REQ_REM"):
        assert sum(float(s[c]) for s in st.values()) == pytest.approx(sum(float(r[c] or 0) for r in nat)), c


# ---------------------------------------------------------------------------
# One copy of the run (Business Rule RPT_REVIEW_SNAP, 2026-12-14): the build
# copies the run's listing / allocation / MSA rows once, clustered by MAJ_CAT,
# and every reader above has been reading that copy.
# ---------------------------------------------------------------------------
def _snap_marker(conn, bid):
    from sqlalchemy import text
    return conn.execute(text(f"SELECT * FROM {mar.SNAP_TABLE} WHERE BATCH_ID = :b"), {"b": bid}).mappings().first()


def _cx_keys(conn, table):
    from sqlalchemy import text
    return conn.execute(text("""
        SELECT c.name FROM sys.indexes i
        JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
        JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE i.object_id = OBJECT_ID(:t) AND i.type = 1 ORDER BY ic.key_ordinal"""),
        {"t": f"dbo.{table}"}).scalars().all()


def _norm(v):
    """Same content whatever the row order (a heap and a clustered copy return rows in another order);
    the readers' own timings (seconds, read_s) left out."""
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items() if k not in ("seconds", "read_s")}
    if isinstance(v, (list, tuple, set)):
        return sorted((_norm(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    if isinstance(v, float):
        return round(v, 6)
    return v


def _diffs(a, b, path=""):
    """Where two _norm'ed results differ (paths, first ones first)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += _diffs(a.get(k, "<missing>"), b.get(k, "<missing>"), f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += _diffs(x, y, f"{path}[{i}]")
        return out
    return [] if a == b else [(path, str(a)[:200], str(b)[:200])]


@pytest.mark.parametrize("bid,label", [("B_APPROVED", "HISTORY"), ("B_PARKED", "PARKED")])
def test_build_copies_the_run_once(built, bid, label):
    from sqlalchemy import text
    with built["engine"].connect() as conn:
        m = _snap_marker(conn, bid)
        assert m and m["STATUS"] == "READY"
        assert (m["LISTING_SRC"], m["ALLOC_SRC"], m["MSA_SRC"]) == (label, label, label)
        orig = mar.resolve_sources(conn, bid, snap=False)
        for kind, table, st, n in (("LISTING", orig.listing, orig.listing_status, m["LISTING_ROWS"]),
                                   ("ALLOC", orig.alloc, orig.alloc_status, m["ALLOC_ROWS"]),
                                   ("MSA", orig.msa, orig.msa_status, m["MSA_ROWS"])):
            want = conn.execute(text(f"SELECT COUNT(*) FROM {mar._q(table)} WHERE SESSION_ID = :b"
                                     + (" AND PARK_STATUS = :s" if st else "")),
                                {"b": bid, **({"s": st} if st else {})}).scalar()
            copy = mar.snap_name(kind, bid)
            got = conn.execute(text(f"SELECT COUNT(*) FROM {mar._q(copy)}")).scalar()
            assert n == got == want > 0, kind
            assert mar._cols(conn, copy) == mar._cols(conn, table), kind      # every column copied
        assert _cx_keys(conn, mar.snap_name("LISTING", bid)) == ["MAJ_CAT", "GEN_ART_NUMBER", "CLR", "WERKS"]
        assert _cx_keys(conn, mar.snap_name("MSA", bid)) == ["MAJ_CAT", "GEN_ART_NUMBER", "CLR", "RDC"]
        comp = conn.execute(text("SELECT data_compression_desc FROM sys.partitions WHERE object_id = OBJECT_ID(:t) "
                                 "AND index_id = 1"), {"t": f"dbo.{mar.snap_name('ALLOC', bid)}"}).scalar()
        assert comp == "PAGE"
        src = mar.resolve_sources(conn, bid)
    assert (src.listing, src.alloc, src.msa) == tuple(mar.snap_name(k, bid) for k in ("LISTING", "ALLOC", "MSA"))
    assert (src.listing_status, src.alloc_status, src.msa_status) == (None, None, None)
    assert (src.rem_src, src.alloc_src, src.msa_src) == (label, label, label)   # labels of the snapshot kept
    assert src.where("L", "listing") == "L.SESSION_ID = :bid" and src.bind() == {"bid": bid}


@pytest.mark.parametrize("bid,mc", [("B_APPROVED", "M_TEES"), ("B_PARKED", "M_JEANS")])
def test_readers_give_the_same_on_the_copy_and_on_the_snapshot(built, _snap_rule_on, bid, mc):
    from app.services import msa_alloc_fit as fit

    def read():
        for c in (fit._cache, fit._rows_cache, fit._fit_cache):
            c.clear()
        with built["engine"].connect() as conn:
            src = mar.resolve_sources(conn, bid)
            return src.listing, _norm({
                "compute": fit.compute(conn, bid, mc), "extract": fit._extract(conn, bid, mc),
                "options": fit._option_rows(conn, bid, mc, True), "over": mar.over_sizes(conn, bid),
                "store_fab": mar.store_rows_for_werks(conn, bid, "FAB", "S1")})

    t_on, on = read()
    _snap_rule_on.pop("RPT_REVIEW_SNAP")
    t_off, off = read()
    assert t_on == mar.snap_name("LISTING", bid)
    assert t_off == (mar.LISTING_HIST if bid == "B_APPROVED" else mar.LISTING_PARK)
    d = _diffs(on, off)
    assert not d, d[:8]
    for c in (fit._cache, fit._rows_cache, fit._fit_cache):
        c.clear()


def test_a_copy_of_another_snapshot_or_half_made_is_not_read(built):
    """Copied while PARKED, the run is approved before the next build copies it
    again: the labels differ, so readers go to the snapshot. A COPYING row is
    never read."""
    from sqlalchemy import text
    with built["engine"].connect() as conn:
        for col, bad in (("LISTING_SRC", "'PARKED'"), ("ALLOC_SRC", "'PARKED'"), ("MSA_SRC", "NULL"),
                         ("STATUS", "'COPYING'")):
            good = _snap_marker(conn, "B_APPROVED")[col]
            conn.execute(text(f"UPDATE {mar.SNAP_TABLE} SET {col} = {bad} WHERE BATCH_ID = 'B_APPROVED'"))
            conn.commit()
            try:
                src = mar.resolve_sources(conn, "B_APPROVED")
                assert (src.listing, src.alloc, src.msa) == (mar.LISTING_HIST, mar.ALLOC_HIST, mar.MSA_HIST), col
            finally:
                conn.execute(text(f"UPDATE {mar.SNAP_TABLE} SET {col} = :v WHERE BATCH_ID = 'B_APPROVED'"),
                             {"v": good})
                conn.commit()
        assert mar.resolve_sources(conn, "B_APPROVED").listing == mar.snap_name("LISTING", "B_APPROVED")


def test_a_failed_copy_leaves_the_review_on_the_snapshots(built, monkeypatch):
    eng = built["engine"]
    mar.get_data_engine = lambda: eng
    real = mar._copy_one

    def boom(conn, kind, *a):
        if kind == "ALLOC":
            raise RuntimeError("disk full")
        return real(conn, kind, *a)

    monkeypatch.setattr(mar, "_copy_one", boom)
    res = mar.run_build("B_PARKED", "pytest")
    assert res["status"] == "DONE", res
    with eng.connect() as conn:
        assert _snap_marker(conn, "B_PARKED") is None
        assert not any(mar._table_exists(conn, mar.snap_name(k, "B_PARKED")) for k in mar.SNAP_KEYS)
        src = mar.resolve_sources(conn, "B_PARKED")
        assert (src.listing, src.listing_status, src.rem_src) == (mar.LISTING_PARK, "PARKED", "PARKED")
        assert _snap_marker(conn, "B_APPROVED")["STATUS"] == "READY"        # the other run's copy untouched
    monkeypatch.undo()
    assert mar.run_build("B_PARKED", "pytest")["status"] == "DONE"
    with eng.connect() as conn:
        assert _snap_marker(conn, "B_PARKED")["STATUS"] == "READY"


def test_newest_n_copies_kept_and_rule_off_drops_them(built, _snap_rule_on):
    eng = built["engine"]
    mar.get_data_engine = lambda: eng
    try:
        _snap_rule_on["RPT_REVIEW_SNAP"]["rule_value"] = "1"          # keep 1 run
        assert mar.run_build("B_APPROVED", "pytest")["status"] == "DONE"
        with eng.connect() as conn:
            assert _snap_marker(conn, "B_APPROVED")["STATUS"] == "READY"
            assert _snap_marker(conn, "B_PARKED") is None
            assert not mar._table_exists(conn, mar.snap_name("LISTING", "B_PARKED"))
            assert mar.resolve_sources(conn, "B_PARKED").listing == mar.LISTING_PARK
        _snap_rule_on.pop("RPT_REVIEW_SNAP")                           # rule off: no copy, old ones go
        assert mar.run_build("B_PARKED", "pytest")["status"] == "DONE"
        with eng.connect() as conn:
            assert _snap_marker(conn, "B_APPROVED") is None and _snap_marker(conn, "B_PARKED") is None
            assert not mar._table_exists(conn, mar.snap_name("LISTING", "B_APPROVED"))
            st = _read(eng, f"SELECT * FROM {mar.BUILD_TABLE} WHERE BATCH_ID = 'B_PARKED'").iloc[0]
            assert (st.STATUS, st.REM_SRC) == ("DONE", "PARKED")
    finally:
        _snap_rule_on["RPT_REVIEW_SNAP"] = dict(SNAP_ON)                # back to both copies
        for bid in ("B_APPROVED", "B_PARKED"):
            assert mar.run_build(bid, "pytest")["status"] == "DONE"
    with eng.connect() as conn:
        assert all(_snap_marker(conn, b)["STATUS"] == "READY" for b in ("B_APPROVED", "B_PARKED"))


def test_copy_keeps_identity_values_and_skips_max_keys(engine):
    """A snapshot with an IDENTITY column is copied with its values; a key
    column that cannot be in an index (NVARCHAR(MAX)) is left out of the key."""
    from sqlalchemy import text
    new = mar.snap_name("LISTING", "B_ID")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE ZZ_SNAP_ID_SRC (ID INT IDENTITY(1, 1), SESSION_ID NVARCHAR(50), "
                          "MAJ_CAT NVARCHAR(MAX), CLR NVARCHAR(50), V FLOAT)"))
        try:
            for sid, mc, clr, v in (("X", "A", "R", 1.0), ("B_ID", "A", "R", 2.0), ("B_ID", "B", "G", 3.0)):
                conn.execute(text("INSERT INTO ZZ_SNAP_ID_SRC (SESSION_ID, MAJ_CAT, CLR, V) VALUES (:s, :m, :c, :v)"),
                             {"s": sid, "m": mc, "c": clr, "v": v})
            conn.commit()
            assert mar._copy_one(conn, "LISTING", "ZZ_SNAP_ID_SRC", None, "B_ID") == 2
            rows = conn.execute(text(f"SELECT ID, V FROM {mar._q(new)} ORDER BY ID")).fetchall()
            assert [tuple(r) for r in rows] == [(2, 2.0), (3, 3.0)]
            assert _cx_keys(conn, new) == ["CLR"]
        finally:
            conn.rollback()
            conn.execute(text(f"IF OBJECT_ID('dbo.{new}') IS NOT NULL DROP TABLE {mar._q(new)}"))
            conn.execute(text("DROP TABLE ZZ_SNAP_ID_SRC"))
            conn.commit()
