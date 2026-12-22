"""
Reports › Grid Stock Validation — the SQL reads on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_grid_stock_validation_sqlserver.py -v

Every table the service reads (the RNG_SEG grid, the MJ grid, the CONT plan, the
store master, the MSA and vw_master_product) is a session temp table: one pinned
connection, and a before_cursor_execute hook rewrites [X] / X to #X. Nothing
persists after the connection closes.

The data has own plan rows, CO rows, a store with no own rows, an own plan
missing a value (CO added on top → above 100%), a MAJ_CAT with no plan at all, a
CO plan with no display (MBQ 0), a lower-case plan value, padded / NULL master
values, LW growth 0.1 / 0 / NULL on the sale and a store with no RDC. Every
figure is checked against an independent pandas calculation.
"""
from __future__ import annotations

import os
import re
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.services import grid_hierarchy_report as ghr  # noqa: E402
from app.services import grid_stock_validation as gsv  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

GRID_T, MJ_T, PLAN_T, SM_T, MSA_T, VIEW_T = ("ARS_GRID_MJ_RNG_SEG", "ARS_GRID_MJ", "Master_CONT_RNG_SEG",
                                            "Master_ALC_INPUT_ST_MASTER", "ARS_MSA_TOTAL", "vw_master_product")
GH_T = "ARS_GRID_HIERARCHY"
SZ_T, SZ_PLAN_T = "ARS_GRID_MJ_SZ", "Master_CONT_SZ"
SES_T, AW_T, LW_T = "ARS_LISTING_SESSIONS", "ARS_ALLOC_WORKING", "ARS_LISTING_WORKING"
BLD_T = "ARS_GRID_BUILDER"
TABLES = [GRID_T, MJ_T, PLAN_T, SM_T, MSA_T, VIEW_T, GH_T, SZ_T, SZ_PLAN_T, SES_T, AW_T, LW_T, BLD_T]
BUILT = {"MJ": ("ARS_GRID_MJ", "2026-10-29 10:30"), "MJ_RNG_SEG": ("ARS_GRID_MJ_RNG_SEG", "2026-10-29 10:32"),
         "MJ_SZ": ("ARS_GRID_MJ_SZ", "2026-10-29 10:36")}
SPEC = {"GRID": "MJ_RNG_SEG", "COLUMN": "RNG_SEG", "TABLE": GRID_T, "GROUP": "Secondary", "ROLE": "Cap",
        "CAP_PCT": 130.0, "BUILT_AT": "2026-10-29 10:32"}
SZ_SPEC = {"GRID": "MJ_SZ", "COLUMN": "SZ", "TABLE": SZ_T, "GROUP": "None", "ROLE": "Size", "CAP_PCT": None,
           "BUILT_AT": "2026-10-29 10:36", "MJ_DISP": True, "MSA_COL": "SZ"}

STORES = {"S1": ("ONE", "R1"), "S2": ("TWO", "R1"), "S3": ("THREE", "R2"), "S4": ("FOUR", "R2"), "S5": ("FIVE", None)}
PLAN = [  # ST_CD, MAJ_CAT, RNG_SEG, CONT (text, as uploaded)
    ("S1", "MA", "E", "0.6"), ("S1", "MA", "V", "0.4"),
    ("S3", "MA", "V", "1"),                                   # no own E / P → CO added on top
    ("S4", "MA", "E", "0.5"), ("S4", "MA", "V", "0.5"),
    ("S4", "MB", "v", "1"),                                   # lower case: Grid Builder's join is CI
    ("CO", "MA", "E", "0.2"), ("CO", "MA", "V", "0.5"), ("CO", "MA", "P", "0.3"), ("CO", "MA", "SP", "0"),
    ("CO", "MC", "E", "1"),
    ("CO", "MD", "E", "0.5"), ("S1", "MD", "V", "1"),        # planned, no grid row and no stock anywhere
]
GRID_KEYS = [("MA", v) for v in ("E", "V", "P", "SP")] + [("MB", "V"), ("MB", "E"), ("MC", "E")]
LW = {"S1": 0.1, "S2": None, "S3": 0.0, "S4": 1.0, "S5": 1.0}
MSA = [  # RDC, MAJ_CAT, ARTICLE, GEN_ART, CLR, FNL_Q
    ("R1", "MA", 101, 11, "RED", 40), ("R2", "MA", 101, 11, "RED", 25), ("R1", "MA", 102, 11, "RED", 5),
    ("R1", "MA", 103, 12, "BLU", 15),                         # P
    ("R2", "MA", 104, 13, "GRN", 3),                          # V
    ("R1", "MA", 105, 14, "BLK", 0),                          # FNL_Q 0 → ignored
    ("R1", "MB", 201, 21, "RED", 9),                          # MB E: no plan anywhere
    ("R2", "MC", 301, 31, "RED", 7),                          # MC E: CO plan, no display
    ("R2", "MC", 302, 32, "RED", 4),                          # master value NULL → (BLANK)
]
VIEW = {101: " e ", 102: "E", 103: "P", 104: "v", 105: "E", 201: "E", 301: "E", 302: None}
# sizes: MA carries S / M at the RDC (L only with FNL_Q 0), MB M, MC A and (BLANK)
VIEW_SZ = {101: "S", 102: " m ", 103: "S", 104: "M", 105: "L", 201: "M", 301: "A", 302: None}
SZ_PLAN = [  # ST_CD, MAJ_CAT, SZ, CONT
    ("S1", "MA", "S", "0.5"), ("S1", "MA", "M", "0.5"), ("S1", "MA", "A", "1"),   # two size sets: A not at the RDC
    ("S3", "MA", "S", "0"),                                                         # own curve all 0 → CO
    ("S4", "MA", "M", "1"),                                                         # own curve without S → S unplanned
    ("CO", "MA", "S", "0.4"), ("CO", "MA", "M", "0.4"), ("CO", "MA", "L", "0.2"),
    ("CO", "MB", "M", "1"),
]
SZ_GRID = [  # WERKS, MAJ_CAT, SZ, STK_TTL, raw L-7 sale
    ("S1", "MA", "S", 3, 2), ("S2", "MA", "M", 4, 1), ("S4", "MA", "S", 2, 5), ("S5", "MA", "XL", 1, 0),
    ("S1", "MB", "M", 0, 0), ("S3", "MC", "A", 6, 1),
]
SZ_FLAG = {"MA": "Y", "MB": "N"}                               # MC: no row = Y
# the last Listing & Alloc run (working tables) for MA
ALLOC_RUN = [  # WERKS, GEN_ART, CLR, VAR_ART, SZ, RNG_SEG, SZ_REQ, SHIP, HOLD, STATUS, SKIP_REASON, ROUND, FNL_Q_REM, REMARKS
    ("S1", 11, "RED", 1011, "S", " e ", 5, 5, 0, "ALLOCATED", None, 1, 0, None),
    ("S1", 11, "RED", 1012, "M", "E", 4, 0, 0, "SKIPPED", "SEC_CAP_PRE_MJ_FIT(cap=130%,cont=20%)", 1, 0, None),
    ("S2", 12, "BLU", 1021, "S", "E", 6, 0, 0, "SKIPPED", "B[TBL.r1.rk4] trace; R07_SIZE_RATIO_LIVE", 1, 0, None),
    ("S2", 12, "BLU", 1022, "M", "E", 2, 0, 0, "SKIPPED", "NO_POOL_MSA", 0, 3, ""),    # never drawn, stock left
    ("S3", 11, "RED", 1011, "S", "E", 0, 100, 10, "ALLOCATED", None, 1, 0, None),
    ("S4", 13, "GRN", 1031, "M", "V", 9, 0, 0, "SKIPPED", "NO_POOL_MSA", 1, 0, "POOL_EMPTY"),  # V: not in E
]
LIST_RUN = [  # WERKS, GEN_ART, CLR, RNG_SEG, LISTED_FLAG, LISTED_REASON, ELIG_FLAG, ELIG_REASON, MSA_FNL_Q, OPT_REQ_ROD
    ("S1", 11, "RED", "E", 1, None, 1, "OK", 70, 9),
    ("S4", 11, "RED", "E", 0, "R06_PRI_100;R09_HEADROOM_TRIVIAL;", 1, "OK", 70, 7),
    ("S4", 12, "BLU", "E", 0, None, 0, "tbl_size_lt_60", 15, 3),
    ("S4", 13, "GRN", "E", 0, "R04_MSA_POS", 1, "OK", 0, 5),           # no MSA: not a reason, still an option
    ("S2", 12, "BLU", "E", 1, None, 1, "OK", 15, 8),
]


def _rewrite(sql: str) -> str:
    for t in sorted(TABLES, key=len, reverse=True):
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w']){t}\b", f"#{t}", sql)
    return sql


def _grid_rows():
    rows = []
    for st in STORES:
        for i, (mc, v) in enumerate(GRID_KEYS):
            own = next((float(c) for s, m, x, c in PLAN if s == st and m == mc and x.upper() == v), None)
            co = next((float(c) for s, m, x, c in PLAN if s == "CO" and m == mc and x.upper() == v), None)
            cont = own if own is not None else co
            disp = 0.0 if mc == "MC" else 10.0
            base = 20 + 7 * (int(st[1]) + i)
            mbq = round(base * cont) if cont and disp else 0.0
            stk = float((int(st[1]) * 5 + i * 3) % 23)
            sale_raw = float((int(st[1]) + i) % 4)
            lw = LW[st]
            rows.append({"WERKS": st, "MAJ_CAT": mc, "RNG_SEG": v, "STK_TTL": stk, "DISP_Q": disp,
                         "L-7 DAYS SALE-Q": round(sale_raw * (lw if lw else 1), 2), "LW_ACT_SL_GR_DGR": lw,
                         "CONT": None if cont is None else repr(cont), "MBQ": float(mbq), "_SALE": sale_raw})
    return rows


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    from urllib.parse import quote_plus

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(c, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    with eng.connect() as c:
        c.execute(text(f"""CREATE TABLE [{GRID_T}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), RNG_SEG NVARCHAR(10),
            STK_TTL FLOAT, DISP_Q FLOAT, [L-7 DAYS SALE-Q] FLOAT, LW_ACT_SL_GR_DGR FLOAT, CONT NVARCHAR(MAX), MBQ FLOAT)"""))
        c.execute(text(f"INSERT INTO [{GRID_T}] VALUES (:WERKS, :MAJ_CAT, :RNG_SEG, :STK_TTL, :DISP_Q, :sale, :lw, :CONT, :MBQ)"),
                  [{**{k: r[k] for k in ("WERKS", "MAJ_CAT", "RNG_SEG", "STK_TTL", "DISP_Q", "CONT", "MBQ")},
                    "sale": r["L-7 DAYS SALE-Q"], "lw": r["LW_ACT_SL_GR_DGR"]} for r in _grid_rows()])
        c.execute(text(f"CREATE TABLE [{PLAN_T}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), SUB_DIV NVARCHAR(20), "
                       f"MAJ_CAT NVARCHAR(50), RNG_SEG NVARCHAR(10), CONT NVARCHAR(MAX), UPLOAD_DATETIME DATETIME)"))
        c.execute(text(f"INSERT INTO [{PLAN_T}] (ST_CD, MAJ_CAT, RNG_SEG, CONT) VALUES (:s, :m, :v, :c)"),
                  [{"s": s, "m": m, "v": v, "c": cc} for s, m, v, cc in PLAN])
        c.execute(text(f"CREATE TABLE [{SM_T}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), RDC NVARCHAR(10))"))
        c.execute(text(f"INSERT INTO [{SM_T}] VALUES (:s, :n, :r)"),
                  [{"s": s, "n": n, "r": r} for s, (n, r) in STORES.items() if s != "S5"])
        c.execute(text(f"""CREATE TABLE [{MSA_T}] (RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50), ARTICLE_NUMBER BIGINT,
            GEN_ART_NUMBER BIGINT, CLR NVARCHAR(20), FNL_Q FLOAT, STK_QTY NVARCHAR(20), PEND_QTY FLOAT,
            GEN_ART_DESC NVARCHAR(50), MRP FLOAT, SSN NVARCHAR(10), M_VND_NM NVARCHAR(50), SEG NVARCHAR(10),
            DIV NVARCHAR(10), SUB_DIV NVARCHAR(10))"""))
        c.execute(text(f"INSERT INTO [{MSA_T}] VALUES (:r, :m, :a, :g, :c, :q, :sq, :pq, 'D', 499, 'S', 'VEN', 'APP', 'D1', 'SD')"),
                  [{"r": r, "m": m, "a": a, "g": g, "c": cl, "q": q, "sq": str(q + 2), "pq": 2.0} for r, m, a, g, cl, q in MSA])
        c.execute(text(f"CREATE TABLE [{VIEW_T}] (ARTICLE_NUMBER BIGINT, RNG_SEG NVARCHAR(10), SZ NVARCHAR(10))"))
        c.execute(text(f"INSERT INTO [{VIEW_T}] VALUES (:a, :v, :z)"), [{"a": a, "v": v, "z": VIEW_SZ[a]} for a, v in VIEW.items()])
        c.execute(text(f"CREATE TABLE [{GH_T}] (MAJ_CAT NVARCHAR(50), RNG_SEG NVARCHAR(5), FAB NVARCHAR(5), SZ_APPLICABLE NVARCHAR(5))"))
        c.execute(text(f"INSERT INTO [{GH_T}] VALUES ('MA', '1', '0', 'Y'), ('MB', '0', '1', 'N')"))  # MC: no row = on
        c.execute(text(f"CREATE TABLE [{SZ_PLAN_T}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), SUB_DIV NVARCHAR(20), "
                       f"MAJ_CAT NVARCHAR(50), SZ NVARCHAR(10), CONT FLOAT, UPLOAD_DATETIME NVARCHAR(30))"))
        c.execute(text(f"INSERT INTO [{SZ_PLAN_T}] (ST_CD, MAJ_CAT, SZ, CONT) VALUES (:s, :m, :z, :c)"),
                  [{"s": s, "m": m, "z": z, "c": float(cc)} for s, m, z, cc in SZ_PLAN])
        c.execute(text(f"""CREATE TABLE [{SZ_T}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), SZ NVARCHAR(10), STK_TTL FLOAT,
            [L-7 DAYS SALE-Q] FLOAT, LW_ACT_SL_GR_DGR FLOAT)"""))
        c.execute(text(f"INSERT INTO [{SZ_T}] VALUES (:w, :m, :z, :s, :q, :lw)"),
                  [{"w": w, "m": m, "z": z, "s": float(s), "q": q * (LW[w] or 1), "lw": LW[w]} for w, m, z, s, q in SZ_GRID])
        c.execute(text(f"""CREATE TABLE [{AW_T}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(20), VAR_ART BIGINT, SZ NVARCHAR(10), RNG_SEG NVARCHAR(10), SZ_REQ FLOAT, SHIP_QTY FLOAT,
            HOLD_QTY FLOAT, ALLOC_STATUS NVARCHAR(20), SKIP_REASON NVARCHAR(400), ALLOC_ROUND INT, FNL_Q_REM FLOAT,
            ALLOC_REMARKS NVARCHAR(400))"""))
        c.execute(text(f"INSERT INTO [{AW_T}] VALUES (:w, 'MA', :g, :c, :va, :z, :v, :q, :s, :h, :st, :r, :ro, :fr, :rm)"),
                  [dict(zip(("w", "g", "c", "va", "z", "v", "q", "s", "h", "st", "r", "ro", "fr", "rm"), x)) for x in ALLOC_RUN])
        c.execute(text(f"""CREATE TABLE [{LW_T}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(20), RNG_SEG NVARCHAR(10), LISTED_FLAG INT, LISTED_REASON NVARCHAR(400), ELIG_FLAG INT,
            ELIG_REASON NVARCHAR(100), MSA_FNL_Q FLOAT, OPT_REQ FLOAT, OPT_REQ_ROD FLOAT)"""))
        c.execute(text(f"INSERT INTO [{LW_T}] VALUES (:w, 'MA', :g, :c, :v, :lf, :lr, :ef, :er, :m, :q, :q)"),
                  [dict(zip(("w", "g", "c", "v", "lf", "lr", "ef", "er", "m", "q"), x)) for x in LIST_RUN])
        c.execute(text(f"""CREATE TABLE [{SES_T}] (SESSION_ID NVARCHAR(40), STARTED_AT DATETIME, COMPLETED_AT DATETIME,
            STATUS NVARCHAR(20), RDC_MODE NVARCHAR(10), SHIP_QTY_TOTAL FLOAT)"""))
        ship = sum(x[7] for x in ALLOC_RUN)
        c.execute(text(f"""INSERT INTO [{SES_T}] VALUES
            ('OLD', '2026-10-28 10:00', '2026-10-28 12:00', 'SUCCESS', 'all', 1),
            ('RUN1', '2026-10-29 10:46', '2026-10-29 12:34', 'SUCCESS', 'all', {ship}),
            ('BROKEN', '2026-10-29 15:00', NULL, 'FAILED', 'all', 0)"""))
        mj = pd.DataFrame(_grid_rows()).groupby(["WERKS", "MAJ_CAT"], as_index=False).agg(MBQ=("MBQ", "sum"), STK_TTL=("STK_TTL", "sum"))
        c.execute(text(f"CREATE TABLE [{MJ_T}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), MBQ FLOAT, STK_TTL FLOAT, DISP_Q FLOAT)"))
        c.execute(text(f"INSERT INTO [{MJ_T}] VALUES (:w, :m, :b, :s, :d)"),
                  [{"w": r.WERKS, "m": r.MAJ_CAT, "b": r.MBQ + 5, "s": r.STK_TTL, "d": 0.0 if r.MAJ_CAT == "MC" else 10.0}
                   for r in mj.itertuples()])
        c.execute(text(f"""CREATE TABLE [{BLD_T}] (grid_name NVARCHAR(100), output_table NVARCHAR(200),
            last_run_status NVARCHAR(30), updated_at DATETIME, last_run_at DATETIME)"""))
        c.execute(text(f"INSERT INTO [{BLD_T}] VALUES (:g, :t, 'Success', :b, :b)"),
                  [{"g": g, "t": t, "b": b} for g, (t, b) in BUILT.items()])
        yield c
    eng.dispose()


def _grids(specs):
    """gsv.grids over fixed specs, BUILDING from Grid Builder's (temp) table as the real one."""
    def grids(c, state=None):
        state = gsv.build_state(c) if state is None else state
        return [{**s, "BUILDING": bool((state.get(s["GRID"].upper()) or {}).get("BUILDING"))} for s in specs]
    return grids


@pytest.fixture(autouse=True)
def _temp_tables(monkeypatch):
    """The service finds tables / columns through INFORMATION_SCHEMA; temp tables live in tempdb."""
    def table(c, name):
        return name if c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..#{name}"}).scalar() else None

    def cols(c, name):
        return {r[0].upper(): r[0] for r in c.execute(text(
            "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"),
            {"t": f"tempdb..#{name}"}).fetchall()}

    monkeypatch.setattr(gsv, "_table", table)
    monkeypatch.setattr(gsv, "_cols", cols)
    monkeypatch.setattr(gsv, "grids", _grids([SPEC, SZ_SPEC]))
    monkeypatch.setattr(ghr, "_exists", lambda c, name: bool(table(c, name)))
    monkeypatch.setattr(ghr, "_master_majcats", lambda c: {})
    gsv._cache.clear()
    gsv._why_cache.clear()
    gsv._run_cache.update(at=0.0, run=None)


# ── the independent calculation ─────────────────────────────────────────────
def _norm(v):
    s = "" if v is None else str(v).strip()
    return s.upper() if s else "(BLANK)"


def _expected(rdc=None):
    g = pd.DataFrame(_grid_rows())
    own_keys = {(s, m, x.upper()) for s, m, x, _ in PLAN if s != "CO"}
    co_keys = {(m, x.upper()) for s, m, x, _ in PLAN if s == "CO"}
    g["src"] = [("S" if (w, m, v) in own_keys else "C" if (m, v) in co_keys else "N")
                for w, m, v in zip(g.WERKS, g.MAJ_CAT, g.RNG_SEG)]
    g["cont"] = g.CONT.map(lambda x: None if x is None else float(x))
    g["rdc"] = g.WERKS.map(lambda s: STORES[s][1] or gsv.NO_RDC)
    g["need"] = (g.MBQ - g.STK_TTL).clip(lower=0)
    g["planned"] = g.cont.fillna(0) > 0
    if rdc:
        g = g[g.rdc == rdc]
    m = pd.DataFrame(MSA, columns=["RDC", "MAJ_CAT", "ART", "GA", "CLR", "Q"])
    m = m[m.Q > 0]
    m["v"] = m.ART.map(lambda a: _norm(VIEW[a]))
    if rdc:
        m = m[m.RDC == rdc]
    out = {}
    for key in set(zip(g.MAJ_CAT, g.RNG_SEG)) | set(zip(m.MAJ_CAT, m.v)):
        x = g[(g.MAJ_CAT == key[0]) & (g.RNG_SEG == key[1])]
        msa = float(m[(m.MAJ_CAT == key[0]) & (m.v == key[1])].Q.sum())
        need = float(x.need.sum())
        planned, mbq_st = int(x.planned.sum()), int((x.MBQ > 0).sum())
        if msa <= 0:
            st = "NO_STOCK" if need > 0 else ("PLAN_NO_STOCK" if planned > 0 else None)
        elif planned == 0:
            st = "NO_PLAN"
        elif mbq_st == 0:
            st = "MBQ_ZERO"
        elif need <= 0:
            st = "AT_MBQ"
        else:
            st = "MORE_THAN_NEED" if msa > need else "OK"
        if st is None:
            continue
        unpl = x[(~x.planned) & (x._SALE > 0)]
        out[key] = {"STATUS": st, "RDC_STOCK": round(msa), "NEED": round(need), "CAN_GO": round(min(msa, need)),
                    "NOT_NEEDED": round(max(msa - need, 0)), "STORES": len(x), "PLAN_OWN": int((x.src == "S").sum()),
                    "PLAN_CO": int((x.src == "C").sum()), "PLAN_NONE": int((x.src == "N").sum()), "PLANNED": planned,
                    "MBQ_STORES": mbq_st, "MBQ": round(x.MBQ.sum()), "STORE_STK": round(x.STK_TTL.sum()),
                    "SALE_7D": round(x._SALE.sum()), "UNPLANNED_SALE_STORES": len(unpl),
                    "UNPLANNED_SALE_7D": round(unpl._SALE.sum())}
    # planned in the plan table with no grid row: own-planned stores (of the MJ grid) per RDC, CO for all
    grid_keys = set(zip(pd.DataFrame(_grid_rows()).MAJ_CAT, pd.DataFrame(_grid_rows()).RNG_SEG))
    for s, mc, x, cc in PLAN:
        key = (mc, x.upper())
        if key in grid_keys or float(cc) <= 0:
            continue
        own = sum(1 for s2, m2, x2, c2 in PLAN if s2 != "CO" and (m2, x2.upper()) == key and float(c2) > 0
                  and (not rdc or STORES[s2][1] == rdc))
        co = any(s2 == "CO" and (m2, x2.upper()) == key and float(c2) > 0 for s2, m2, x2, c2 in PLAN)
        if own or co:
            out[key] = {**{k: 0 for k in FIELDS}, "STATUS": "PLAN_NO_STOCK", "PLAN_OWN": own, "PLANNED": own}
    return out


FIELDS = ["STATUS", "RDC_STOCK", "NEED", "CAN_GO", "NOT_NEEDED", "STORES", "PLAN_OWN", "PLAN_CO", "PLAN_NONE",
          "PLANNED", "MBQ_STORES", "MBQ", "STORE_STK", "SALE_7D", "UNPLANNED_SALE_STORES", "UNPLANNED_SALE_7D"]


@pytest.mark.parametrize("rdc", [None, "R1", "R2"])
def test_rows_match_independent_calc(conn, rdc):
    d = gsv.report(conn, "MJ_RNG_SEG", rdc)
    got = {(r["MAJ_CAT"], r["VALUE"]): {k: r[k] for k in FIELDS} for r in d["rows"]}
    assert got == _expected(rdc)
    assert d["rdcs"] == ["R1", "R2"]
    assert d["grid"]["PLAN_TABLE"] == PLAN_T and d["grid"]["PLAN_COLUMN"] == "RNG_SEG"


def test_statuses_and_extras(conn):
    rows = {(r["MAJ_CAT"], r["VALUE"]): r for r in gsv.report(conn, "MJ_RNG_SEG")["rows"]}
    assert rows[("MB", "E")]["STATUS"] == "NO_PLAN"           # no plan rows at all for MB E
    assert rows[("MC", "E")]["STATUS"] == "MBQ_ZERO"          # CO 100%, display 0
    assert rows[("MC", "(BLANK)")]["STATUS"] == "NO_PLAN"     # master value NULL
    assert rows[("MA", "E")]["MSA_BY"] == {"R1": 45, "R2": 25}  # ' e ' and 'E' are one value
    assert rows[("MA", "E")]["CO_CONT"] == 20.0 and rows[("MA", "P")]["CO_CONT"] == 30.0
    assert rows[("MB", "V")]["PLAN_OWN"] == 1                 # S4's 'v' row joined
    mj = pd.DataFrame(_grid_rows()).groupby(["WERKS", "MAJ_CAT"], as_index=False).agg(MBQ=("MBQ", "sum"), STK=("STK_TTL", "sum"))
    mj["need"] = (mj.MBQ + 5 - mj.STK).clip(lower=0)            # the MJ table carries MBQ + 5
    for mc in ("MA", "MB"):
        assert rows[(mc, "V")]["MJ_NEED"] == round(mj[mj.MAJ_CAT == mc].need.sum())


def test_store_drill(conn):
    d = gsv.stores(conn, "MJ_RNG_SEG", "ma", "e")
    by = {r["ST_CD"]: r for r in d["rows"]}
    assert set(by) == set(STORES)
    g = pd.DataFrame(_grid_rows())
    for st, r in by.items():
        x = g[(g.WERKS == st) & (g.MAJ_CAT == "MA")]
        e = x[x.RNG_SEG == "E"].iloc[0]
        assert r["SALE_7D"] == round(e._SALE, 1)              # LW taken back out (0.1, 0 and NULL = 1)
        assert r["MC_SALE_7D"] == round(x._SALE.sum(), 1)
        assert r["NEED"] == round(max(e.MBQ - e.STK_TTL, 0))
        conts = x.CONT.map(lambda c: float(c) if c else 0.0)
        assert r["PLAN_TOTAL"] == round(conts.sum() * 100, 1)
        assert r["RDC"] == (STORES[st][1] or gsv.NO_RDC)
    assert by["S1"]["PLAN"] == "STORE" and by["S1"]["CONT"] == 60.0
    assert by["S2"]["PLAN"] == "CO" and by["S2"]["CONT"] == 20.0 and by["S2"]["NOTE"] == ""
    assert by["S3"]["PLAN"] == "CO" and "on top of own 100.0%" in by["S3"]["NOTE"]
    assert gsv.stores(conn, "MJ_RNG_SEG", "MA", "E", "R2")["rows"][0]["RDC"] == "R2"
    assert {r["ST_CD"] for r in gsv.stores(conn, "MJ_RNG_SEG", "MA", "E", "R2")["rows"]} == {"S3", "S4"}
    mc = {r["ST_CD"]: r for r in gsv.stores(conn, "MJ_RNG_SEG", "MC", "E")["rows"]}
    assert mc["S1"]["STATUS"] == "MBQ_ZERO" and "No display" in mc["S1"]["NOTE"]


def test_articles(conn):
    d = gsv.articles(conn, "MJ_RNG_SEG", "MA", "E")
    got = {(r["RDC"], r["GEN_ART_NUMBER"]): (r["FNL_Q"], r["ARTICLES"]) for r in d["rows"]}
    assert got == {("R1", 11): (45, 2), ("R2", 11): (25, 1)}
    assert d["total"] == 70
    assert [r["RDC"] for r in gsv.articles(conn, "MJ_RNG_SEG", "MA", "E", "R2")["rows"]] == ["R2"]
    assert gsv.articles(conn, "MJ_RNG_SEG", "MC", "(BLANK)")["total"] == 4


def test_plan_check(conn):
    d = gsv.checks(conn, "MJ_RNG_SEG")
    g = pd.DataFrame(_grid_rows())
    g["c"] = g.CONT.map(lambda c: float(c) if c else 0.0)
    tot = g.groupby(["WERKS", "MAJ_CAT"]).c.sum()
    want = {(w, m): round(t * 100, 1) for (w, m), t in tot.items() if t > 1.0001}
    assert {(r["ST_CD"], r["MAJ_CAT"]): r["PLAN_TOTAL"] for r in d["rows"]} == want
    s3 = next(r for r in d["rows"] if r["ST_CD"] == "S3")
    assert (s3["OWN_TOTAL"], s3["CO_ADDED"]) == (100.0, 50.0) and set(s3["CO_VALUES"].split(", ")) == {"E", "P"}


def test_grid_hierarchy_flag(conn):
    assert ghr.TABLE == GH_T
    d = gsv.report(conn, "MJ_RNG_SEG")
    flag = {r["MAJ_CAT"]: (r["GRID_ON"], r["GRID_FLAG"]) for r in d["rows"]}
    assert flag == {"MA": (True, "1"), "MB": (False, "0"), "MC": (True, "no row"), "MD": (True, "no row")}
    off = gsv.report(conn, "MJ_RNG_SEG", on="off")
    assert {r["MAJ_CAT"] for r in off["rows"]} == {"MB"}
    assert off["summary"]["RDC_STOCK"] == 9 and off["on_counts"]["off"]["RDC_STOCK"] == 9
    assert off["on_counts"]["on"]["RDC_STOCK"] == d["summary"]["RDC_STOCK"] - 9
    mb = next(r for r in off["rows"] if r["VALUE"] == "E")
    assert mb["ACTION"].startswith("RNG_SEG is off for MB in Grid Hierarchy (flag 0)")


# ── size grid (MJ_SZ: pivot-only, the curve as allocation reads it) ─────────
def _round(x):                                          # SQL ROUND(x, 0): half away from zero
    return float(int(x + 0.5)) if x >= 0 else -float(int(-x + 0.5))


def _size_expected(rdc=None):
    mj = pd.DataFrame(_grid_rows()).groupby(["WERKS", "MAJ_CAT"], as_index=False).agg(MBQ=("MBQ", "sum"))
    mj_mbq = {(r.WERKS, r.MAJ_CAT): r.MBQ + 5 for r in mj.itertuples()}       # the MJ table carries MBQ + 5
    own, co = {}, {}
    for s, m, z, cc in SZ_PLAN:
        (co.setdefault(m, {}) if s == "CO" else own.setdefault((s, m), {}))[_norm(z)] = float(cc)
    curve = {k for k, d in own.items() if max(d.values()) > 0}                 # stores with an own curve
    msa = pd.DataFrame(MSA, columns=["RDC", "MAJ_CAT", "ART", "GA", "CLR", "Q"])
    msa = msa[msa.Q > 0]
    msa["v"] = msa.ART.map(lambda a: _norm(VIEW_SZ[a]))
    carried = set(zip(msa.MAJ_CAT, msa.v))
    keys = {(s, m, z) for (s, m), d in own.items() for z, c in d.items() if c > 0 and (s, m) in mj_mbq}
    keys |= {(s, m, z) for (s, m) in mj_mbq if (s, m) not in curve for z, c in co.get(m, {}).items() if c > 0}
    grid = {(w, m, _norm(z)): (float(stk), float(q)) for w, m, z, stk, q in SZ_GRID}
    keys |= set(grid)
    rows = []
    for s, m, z in keys:
        has = (s, m) in curve
        cont = own.get((s, m), {}).get(z) if has else co.get(m, {}).get(z)
        cur = own.get((s, m), {}) if has else co.get(m, {})
        f = max(1.0, sum(c for zz, c in cur.items() if c > 0 and (m, zz) in carried))
        base = mj_mbq.get((s, m), 0)
        mbq = max(1.0, _round(base * cont / f)) if cont and cont > 0 and base > 0 and (m, z) in carried else 0.0
        stk, sale = grid.get((s, m, z), (0.0, 0.0))
        src = ("S" if z in own.get((s, m), {}) else "N") if has else ("C" if z in co.get(m, {}) else "N")
        rows.append({"WERKS": s, "MAJ_CAT": m, "v": z, "rdc": STORES[s][1] or gsv.NO_RDC, "cont": cont, "mbq": mbq,
                     "stk": stk, "sale": sale, "src": src})
    g = pd.DataFrame(rows)
    g["need"] = (g.mbq - g.stk).clip(lower=0)
    g["planned"] = g.cont.fillna(0) > 0
    if rdc:
        g = g[g.rdc == rdc]
        msa = msa[msa.RDC == rdc]
    out = {}
    for key in set(zip(g.MAJ_CAT, g.v)) | set(zip(msa.MAJ_CAT, msa.v)):
        x = g[(g.MAJ_CAT == key[0]) & (g.v == key[1])]
        q = float(msa[(msa.MAJ_CAT == key[0]) & (msa.v == key[1])].Q.sum())
        st = gsv.status(q, int(x.planned.sum()), int((x.mbq > 0).sum()), float(x.need.sum()))
        if st:
            out[key] = {"STATUS": st, "RDC_STOCK": round(q), "NEED": round(x.need.sum()), "MBQ": round(x.mbq.sum()),
                        "STORES": len(x), "PLAN_OWN": int((x.src == "S").sum()), "PLAN_CO": int((x.src == "C").sum()),
                        "PLANNED": int(x.planned.sum()), "STORE_STK": round(x.stk.sum()), "SALE_7D": round(x.sale.sum())}
    return out, g


SZ_FIELDS = ["STATUS", "RDC_STOCK", "NEED", "MBQ", "STORES", "PLAN_OWN", "PLAN_CO", "PLANNED", "STORE_STK", "SALE_7D"]


@pytest.mark.parametrize("rdc", [None, "R1", "R2"])
def test_size_rows_match_independent_calc(conn, rdc):
    d = gsv.report(conn, "MJ_SZ", rdc)
    got = {(r["MAJ_CAT"], r["VALUE"]): {k: r[k] for k in SZ_FIELDS} for r in d["rows"]}
    assert got == _size_expected(rdc)[0]
    assert d["grid"]["ROLE"] == "Size" and d["grid"]["PLAN_TABLE"] == SZ_PLAN_T


def test_size_rules(conn):
    rows = {(r["MAJ_CAT"], r["VALUE"]): r for r in gsv.report(conn, "MJ_SZ")["rows"]}
    assert rows[("MA", "L")]["STATUS"] == "PLAN_NO_STOCK"      # CO plans L, the RDC holds none (FNL_Q 0)
    assert rows[("MA", "A")]["STATUS"] == "PLAN_NO_STOCK"      # S1's second size set, not at the RDC
    assert ("MA", "XL") not in rows                            # store stock only: no plan, no RDC stock, no need
    assert rows[("MB", "M")]["GRID_ON"] is False and rows[("MB", "M")]["GRID_FLAG"] == "N"
    assert rows[("MA", "S")]["GRID_ON"] is True and rows[("MC", "A")]["GRID_FLAG"] == "no row"
    assert rows[("MB", "M")]["ACTION"].startswith("Sizes are not applied for MB (SZ_APPLICABLE N)")
    _, g = _size_expected()
    s = {r["ST_CD"]: r for r in gsv.stores(conn, "MJ_SZ", "MA", "S")["rows"]}
    assert s["S1"]["PLAN"] == "STORE" and s["S1"]["OWN_PLAN_TOTAL"] == 200.0     # S + M + A
    assert s["S2"]["PLAN"] == "CO" and s["S3"]["PLAN"] == "CO"                   # S3's own curve is all 0
    assert s["S4"]["PLAN"] == "NONE" and "Own size curve has no row for S" in s["S4"]["NOTE"]
    assert s["S4"]["STATUS"] == "NO_PLAN_SELLING" and s["S4"]["SALE_7D"] == 5
    for st, r in s.items():
        e = g[(g.WERKS == st) & (g.MAJ_CAT == "MA") & (g.v == "S")].iloc[0]
        assert (r["MBQ"], r["STK"]) == (round(e.mbq), round(e.stk))
    assert gsv.checks(conn, "MJ_SZ")["rows"] == []


# ── why a store's need was not sent (the last run, working tables) ───────────
def test_last_run_reads_working_tables(conn):
    run = gsv.last_run(conn)
    assert (run["SESSION_ID"], run["SOURCE"], run["alloc"], run["listing"]) == ("RUN1", "WORKING", AW_T, LW_T)
    assert run["STARTED_AT"].startswith("2026-10-29 10:46")


def test_run_reasons_by_value_and_size(conn):
    run = gsv.last_run(conn)
    per = gsv.run_reasons(conn, run, SPEC, "MA", "E")
    assert set(per) == {"S1", "S2", "S3", "S4"}
    assert (per["S1"]["SHIP"], per["S1"]["ALLOC_OPTS"]) == (5, 1)
    assert per["S1"]["reasons"] == {"SEC_CAP_PRE_MJ_FIT": {"STAGE": "ALLOC", "QTY": 4, "OPTS": 1}}   # detail stripped
    s2 = per["S2"]["reasons"]
    assert s2["R07_SIZE_RATIO_LIVE"]["QTY"] == 6                      # round trace "B[...] …;" stripped
    assert s2["NO_POOL_MSA_UNSENT"]["QTY"] == 2                       # never drawn, pool not empty
    assert (per["S3"]["SHIP"], per["S3"]["HOLD"], per["S3"]["reasons"]) == (100, 10, {})
    s4 = per["S4"]
    assert s4["reasons"] == {"R06_PRI_100 + R09_HEADROOM_TRIVIAL": {"STAGE": "LISTING", "QTY": 7, "OPTS": 1},
                             "TBL_SIZE_LT_60": {"STAGE": "LISTING", "QTY": 3, "OPTS": 1}}
    assert (s4["LIST_OPTS"], s4["LISTED"], s4["ALLOC_OPTS"], s4["SHIP"]) == (3, 0, 0, 0)   # its V alloc row is not E
    # size M: alloc rows of size M; listing options with an article in M (11 RED via 102, 13 GRN via 104)
    sz = gsv.run_reasons(conn, run, SZ_SPEC, "MA", "M")
    assert sz["S1"]["reasons"] == {"SEC_CAP_PRE_MJ_FIT": {"STAGE": "ALLOC", "QTY": 4, "OPTS": 1}} and sz["S1"]["SHIP"] == 0
    assert set(sz["S4"]["reasons"]) == {"R06_PRI_100 + R09_HEADROOM_TRIVIAL", "NO_POOL_MSA"}   # 12 BLU has no M
    assert sz["S4"]["LIST_OPTS"] == 2 and sz["S2"]["reasons"] == {"NO_POOL_MSA_UNSENT": {"STAGE": "ALLOC", "QTY": 2, "OPTS": 1}}


def _want_why(st, sent_counts=True):
    out = {}
    for s, r in st.items():
        if r["NEED"] <= 0:
            continue
        if s == "S1":
            out[s] = "SENT_LAST_RUN" if sent_counts and r["NEED"] <= 5 else "SEC_CAP_PRE_MJ_FIT"
        elif s == "S2":
            out[s] = "R07_SIZE_RATIO_LIVE"
        elif s == "S3":
            out[s] = ("SENT_LAST_RUN" if sent_counts and r["NEED"] <= 110
                      else "MJ_NO_NEED" if r["MJ_NEED"] == 0 else "NO_OPTION_WITH_STOCK")
        elif s == "S4":
            out[s] = "R06_PRI_100 + R09_HEADROOM_TRIVIAL"
        else:
            out[s] = "MJ_NO_NEED" if r["MJ_NEED"] == 0 else "NOT_IN_RUN"
    return out


def test_why_per_store(conn):
    st = {r["ST_CD"]: r for r in gsv.stores(conn, "MJ_RNG_SEG", "MA", "E")["rows"]}
    d = gsv.why(conn, "MJ_RNG_SEG", "MA", "E")
    assert d["run"]["SESSION_ID"] == "RUN1" and d["run"]["AFTER_GRID"] is True and d["value_stock"] == 70
    got = {r["ST_CD"]: r["WHY"] for r in d["rows"]}
    assert got == _want_why(st) and got                                # only stores with need
    assert sum(b["STORES"] for b in d["summary"]) == len(got)
    assert sum(b["NEED"] for b in d["summary"]) == sum(st[s]["NEED"] for s in got)
    s4 = next(r for r in d["rows"] if r["ST_CD"] == "S4")
    assert [x["CODE"] for x in s4["REASONS"]] == ["R06_PRI_100 + R09_HEADROOM_TRIVIAL", "TBL_SIZE_LT_60"]
    r2 = {r["ST_CD"]: r for r in gsv.why(conn, "MJ_RNG_SEG", "MA", "E", "R2")["rows"]}
    assert set(r2) <= {"S3", "S4"}                                    # one RDC: its stores only


def test_why_run_before_grid(conn, monkeypatch):
    # grid built after the run started: what the run sent is already in the store stock
    monkeypatch.setattr(gsv, "grids", _grids([{**SPEC, "BUILT_AT": "2026-10-29 13:00"}, SZ_SPEC]))
    st = {r["ST_CD"]: r for r in gsv.stores(conn, "MJ_RNG_SEG", "MA", "E")["rows"]}
    d = gsv.why(conn, "MJ_RNG_SEG", "MA", "E")
    assert d["run"]["AFTER_GRID"] is False
    assert {r["ST_CD"]: r["WHY"] for r in d["rows"]} == _want_why(st, sent_counts=False)


def test_why_without_run(conn, monkeypatch):
    monkeypatch.setattr(gsv, "ALLOC_WORK", "NO_SUCH_TABLE")             # working tables gone, no history here
    d = gsv.why(conn, "MJ_RNG_SEG", "MA", "E")
    assert d["run"] is None
    assert {r["WHY"] for r in d["rows"]} <= {"MJ_NO_NEED", "NOT_IN_RUN", "NO_RDC_STOCK"}


# ── Grid Builder rebuilding a grid ───────────────────────────────────────────
@pytest.fixture
def build(conn):
    """set(grid, status, minutes since the build started, new last_run_at); every grid back to Success after."""
    def set_(grid, status, minutes=1, built=None):
        conn.execute(text(f"UPDATE [{BLD_T}] SET last_run_status = :s, updated_at = DATEADD(MINUTE, -:m, GETDATE()), "
                          f"last_run_at = COALESCE(CAST(:b AS DATETIME), last_run_at) WHERE grid_name = :g"),
                     {"s": status, "m": minutes, "b": built, "g": grid})
    yield set_
    for g, (_, b) in BUILT.items():
        conn.execute(text(f"UPDATE [{BLD_T}] SET last_run_status = 'Success', updated_at = :b, last_run_at = :b "
                          f"WHERE grid_name = :g"), {"b": b, "g": g})


def test_report_waits_for_grid_builder(conn, build):
    build("MJ_RNG_SEG", "Running")
    d = gsv.report(conn)                                               # the default grid, as the page asks
    assert d["grid"] is None and d["rows"] == [] and d["summary"]["RDC_STOCK"] == 0
    b = d["building"]
    assert (b["GRID"], b["BUILDING_GRID"], b["STATUS"]) == ("MJ_RNG_SEG", "MJ_RNG_SEG", "Running")
    assert [(g["GRID"], g["BUILDING"]) for g in d["grids"]] == [("MJ_RNG_SEG", True), ("MJ_SZ", False)]
    with pytest.raises(gsv.GridBuilding):                              # drills say so too (400 with the text)
        gsv.stores(conn, "MJ_RNG_SEG", "MA", "E")
    assert gsv.report(conn, "MJ_SZ")["building"] is None               # the other grid still reads


def test_interrupted_counts_only_while_recent(conn, build):
    # a backend starting on the same DB writes Interrupted over Running while the build carries on
    build("MJ_RNG_SEG", "Interrupted", minutes=5)
    assert gsv.report(conn)["building"]["STATUS"] == "Interrupted"
    build("MJ_RNG_SEG", "Interrupted", minutes=gsv.BUILD_WINDOW_MIN + 5)
    d = gsv.report(conn)
    assert d["building"] is None and d["rows"]


def test_mj_grid_building_stops_every_grid(conn, build):
    build("MJ", "Running")
    for g in ("MJ_RNG_SEG", "MJ_SZ"):
        b = gsv.report(conn, g)["building"]
        assert (b["GRID"], b["BUILDING_GRID"]) == (g, "MJ")


def test_cache_follows_builds(conn, build, monkeypatch):
    calls, real = [], gsv._load
    monkeypatch.setattr(gsv, "_load", lambda c, s: calls.append(s["GRID"]) or real(c, s))
    gsv.report(conn)
    gsv.report(conn)
    assert calls == ["MJ_RNG_SEG"]                                     # kept
    build("MJ_RNG_SEG", "Success", built="2026-10-30 10:49")
    gsv.report(conn)
    assert len(calls) == 2                                             # the grid was built again
    build("MJ", "Success", built="2026-10-30 10:47")
    gsv.report(conn)
    assert len(calls) == 3                                             # the MJ grid was


def test_build_during_the_read(conn, build, monkeypatch):
    real = gsv._load

    def starts(c, s):                                                  # a build starts while the report reads
        out = real(c, s)
        build("MJ_RNG_SEG", "Running")
        return out
    monkeypatch.setattr(gsv, "_load", starts)
    assert gsv.report(conn)["building"]["STATUS"] == "Running"
    assert "MJ_RNG_SEG" not in gsv._cache                              # mixed figures are not kept

    build("MJ_RNG_SEG", "Success")
    n = []

    def ends(c, s):                                                    # one ends while it reads: read again once
        n.append(1)
        out = real(c, s)
        if len(n) == 1:
            build("MJ_RNG_SEG", "Success", built="2026-10-30 11:00")
        return out
    monkeypatch.setattr(gsv, "_load", ends)
    d = gsv.report(conn)
    assert len(n) == 2 and d["rows"] and gsv._cache["MJ_RNG_SEG"][1][0] == "2026-10-30 11:00"


# ── why not sent, option by option and size by size ─────────────────────────
def test_run_reasons_keep_options(conn):
    per = gsv.run_reasons(conn, gsv.last_run(conn), SPEC, "MA", "E")
    o = per["S1"]["options"][("11", "RED")]
    assert (o["IN_LIST"], o["LISTED"], o["L_REQ"], o["MSA"], o["L_CODE"]) == (True, True, 9, 70, None)
    assert (o["IN_ALLOC"], o["A_REQ"], o["SHIP"], o["A_CODES"]) == (True, 9, 5, {"SEC_CAP_PRE_MJ_FIT": 4})
    assert gsv.opt_why(o) == {"REQ": 9, "SENT": 5, "HELD": 4, "CODE": "SEC_CAP_PRE_MJ_FIT", "STAGE": "ALLOC"}
    s4 = {k: gsv.opt_why(x) for k, x in per["S4"]["options"].items()}
    assert s4[("11", "RED")] == {"REQ": 7, "SENT": 0, "HELD": 7, "CODE": "R06_PRI_100 + R09_HEADROOM_TRIVIAL", "STAGE": "LISTING"}
    assert s4[("12", "BLU")]["CODE"] == "TBL_SIZE_LT_60" and s4[("12", "BLU")]["HELD"] == 3
    assert s4[("13", "GRN")]["CODE"] == "OPT_NO_MSA"                  # no MSA at the run: nothing to send
    assert gsv.opt_why(per["S3"]["options"][("11", "RED")])["CODE"] == "OPT_SENT"   # allocator only, sent 110


def test_why_options(conn):
    one = gsv.why_options(conn, "MJ_RNG_SEG", "MA", "E", st_cd="s4")
    assert one["store"]["ST_CD"] == "S4" and one["stores"] == 1
    assert [(o["GEN_ART_NUMBER"], o["CLR"], o["HELD"], o["CODE"]) for o in one["options"]] == [
        ("11", "RED", 7, "R06_PRI_100 + R09_HEADROOM_TRIVIAL"), ("12", "BLU", 3, "TBL_SIZE_LT_60"), ("13", "GRN", 0, "OPT_NO_MSA")]
    d = gsv.why(conn, "MJ_RNG_SEG", "MA", "E")
    every = gsv.why_options(conn, "MJ_RNG_SEG", "MA", "E")
    assert every["store"] is None and every["stores"] == len(d["rows"])
    per = gsv._why_cache[("RUN1", "MJ_RNG_SEG", "MA", "E")]
    opts = {r["ST_CD"]: (per.get(r["ST_CD"]) or {}).get("options", {}) for r in d["rows"]}   # S5: not in the run
    want = sum(gsv.opt_why(o)["HELD"] for x in opts.values() for o in x.values())
    assert sum(o["HELD"] for o in every["options"]) == round(want)
    red = next(o for o in every["options"] if o["GEN_ART_NUMBER"] == "11")
    assert red["STORES"] == sum(1 for x in opts.values() if ("11", "RED") in x)
    assert {c["CODE"] for c in red["REASONS"]} <= {"SEC_CAP_PRE_MJ_FIT", "R06_PRI_100 + R09_HEADROOM_TRIVIAL", "OPT_SENT"}
    only4 = gsv.why_options(conn, "MJ_RNG_SEG", "MA", "E", allow=lambda s: s == "S4")   # the user's store scope
    assert {o["GEN_ART_NUMBER"] for o in only4["options"]} <= {"11", "12", "13"} and only4["stores"] <= 1


def test_why_sizes(conn):
    # one row per variant: the run's rows, then the MSA's (no SZ in this MSA yet)
    s1 = {s["VAR_ART"]: s for s in gsv.why_sizes(conn, "MJ_RNG_SEG", "MA", "E", "11", "red", st_cd="S1")["sizes"]}
    assert list(s1) == ["1011", "1012", "101", "102"]                   # wearing order, sizes unknown last
    assert (s1["1011"]["REQ"], s1["1011"]["SENT"], s1["1011"]["CODE"], s1["1011"]["NOTE"]) == (5, 5, "SENT", "SENT")
    m = s1["1012"]
    assert (m["REQ"], m["HELD"], m["CODE"], m["TURN"], m["END"]) == (4, 4, "SEC_CAP_PRE_MJ_FIT", 0, 0)
    assert m["NOTE"] == "RAN_OUT" and m["POOL"] is None                 # FNL_Q not in this snapshot
    assert (m["PLAN_CONT"], m["CO_CONT"]) == (0.5, 0.4)                 # S1's own curve; CO beside it
    assert (s1["101"]["NOW"], s1["101"]["IN_RUN"], s1["101"]["NOTE"]) == (65, False, "NOT_IN_RUN")
    s2 = {s["SZ"]: s for s in gsv.why_sizes(conn, "MJ_RNG_SEG", "MA", "E", "12", "BLU", st_cd="S2")["sizes"] if s["SZ"]}
    assert s2["M"]["CODE"] == "NO_POOL_MSA_UNSENT" and s2["S"]["CODE"] == "R07_SIZE_RATIO_LIVE"
    assert s2["M"]["NOTE"] == "RULE_WITH_STOCK"                          # 3 left at its turn: a rule, not stock
    # RDC stock now from the MSA, by size
    conn.execute(text(f"ALTER TABLE [{MSA_T}] ADD SZ NVARCHAR(10)"))
    try:
        for a, z in VIEW_SZ.items():
            conn.execute(text(f"UPDATE [{MSA_T}] SET SZ = :z WHERE ARTICLE_NUMBER = :a"), {"z": z, "a": a})
        now = {s["VAR_ART"]: s for s in gsv.why_sizes(conn, "MJ_RNG_SEG", "MA", "E", "11", "RED", st_cd="S1")["sizes"]}
        assert (now["101"]["SZ"], now["101"]["NOW"], now["102"]["SZ"], now["102"]["NOW"]) == ("S", 65, "m", 5)
        assert now["102"]["PLAN_CONT"] == 0.5                             # " m " = M in the curve
        assert [s["VAR_ART"] for s in now.values()][:2] == ["101", "1011"]  # both S first, then M
        r2 = {s["VAR_ART"]: s["NOW"] for s in gsv.why_sizes(conn, "MJ_RNG_SEG", "MA", "E", "11", "RED", rdc="R2")["sizes"]}
        assert r2["101"] == 25                                            # one RDC: its stock only
    finally:
        conn.execute(text(f"ALTER TABLE [{MSA_T}] DROP COLUMN SZ"))
        gsv._cache.clear()


def test_run_settings(conn):
    assert gsv.last_run(conn, True)["SETTINGS"] == {}                   # no REQUEST_JSON column: none
    conn.execute(text(f"ALTER TABLE [{SES_T}] ADD REQUEST_JSON NVARCHAR(MAX)"))
    try:
        conn.execute(text(f"UPDATE [{SES_T}] SET REQUEST_JSON = :j WHERE SESSION_ID = 'RUN1'"),
                     {"j": '{"stock_threshold_pct": 0.6, "min_size_count": 0, "size_threshold": 0.5, '
                           '"use_irod_eligibility": false, "hold_days": 3}'})
        got = gsv.last_run(conn, True)["SETTINGS"]
        assert got == {"stock_threshold_pct": 0.6, "min_size_count": 0, "size_threshold": 0.5, "use_irod_eligibility": False}
        assert gsv.why(conn, "MJ_RNG_SEG", "MA", "E")["run"]["SETTINGS"] == got
    finally:
        conn.execute(text(f"ALTER TABLE [{SES_T}] DROP COLUMN REQUEST_JSON"))
        gsv.last_run(conn, True)
