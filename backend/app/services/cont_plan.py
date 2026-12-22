"""
CONT% Plan — manage the CONT% plans (Master_CONT_<grid>) through requests that are
parked, approved level by level and only then written to the plan table.

A PLAN is one store × MAJ_CAT (ST_CD = 'CO' = the national plan for stores with no
plan of their own) of one grid: CONT per value (RNG_SEG E / V / P / SP, FIT …).
Grid Builder joins it when it builds the grid (store row, else CO); allocation reads
the size curve (Master_CONT_SZ) live in every run.

The 100% rule (check_plan): every value 0–100%, and a plan adds up to exactly 100%
(± TOL). A size curve holds several size sets — free size (A / NA), letter (S…6XL),
numeric (28…44, 95), age (6-9M, 8-9Y) — each set with any CONT adds up to 100% on
its own (HK04 · L_CIG_PANT: A = 100% beside S…5XL = 100%).

Requests (REQ):  DRAFT ─submit→ PARKED ─L1…Ln approve→ APPLIED
                   ▲                 │ return            (written to the plan table)
                   └── RETURNED ◄────┤ reject → REJECTED
                         maker withdraws → WITHDRAWN
  · a request holds whole plans of one grid (every value, 0 where not planned, so
    Grid Builder never tops a store's plan up from CO); one DRAFT per maker × grid
  · each plan keeps the signature of the live plan it was made from (BASE_SIG); at
    the last approval every plan is compared with the live table — one that changed
    since makes the request out of date (409, nothing written): return it, the maker
    re-adds the plan from the live one
  · who approves comes from Settings › Approvals (services/approvals, _route): the first
    CONT% Plan mapping row whose grid ('*' = every grid) and condition hold — Any change,
    CO (a national plan in the request), STORES_GT (more stores than THRESHOLD), MOVE_GT
    (a value moved more than THRESHOLD points) — names an approval SET (levels 1 … top,
    employees by mobile) and an ENGINE: Any one above (one approval from anyone at a level
    above the maker's own, from the row's start level up — the approver mechanism, docs/
    obsidian/Approver Mechanism.md), Step by step (each level in turn), All approve (every
    level, any order), No approval. The request keeps the entries it was sent with (LEVELS
    JSON, each tagged with set / engine / row); each approver approves their PART — the
    plans in their data scope — and a pool / level is done when the approvals hold every
    plan. Return / reject by any one of them sends back the whole request. The maker never
    approves. ADMIN / SUPER_ADMIN approve any request, every plan (one approval of theirs
    writes it); a request they make is written at submit, and so is one made by the top
    person of the row's set who can approve all of it (the admins are told). An admin may
    re-route a waiting request to today's settings (reroute). The older level rules
    (ARS_CONT_APPROVAL_LEVEL) were turned into sets + rows once (approvals/migrate.py);
    requests parked before sets finish the way they were parked. Nothing set up = submit
    refused.
  · the last approval applies the request in one transaction: plan rows read under
    UPDLOCK, out-of-date check, UPDATE / INSERT per value, one ARS_CONT_HISTORY row per
    changed value; then Master_CONT_MERGE_<grid> is rebuilt from its parent
    (derived_masters), as an upload does.

Dated changes (KIND DATED, VALID_FROM today or later, VALID_TO or none): the last
approval makes one ARS_CONT_PERIOD per plan (PENDING; SCHEDULED request). On VALID_FROM
the request's plan is written (a value the live plan gained since → 0) and the plan it
replaces kept (ACTIVE; DONE when there is no end). The day after VALID_TO the old plan
comes back if the plan still holds the period's values (PUT_BACK), else it is left as it
is (SKIPPED). run_due_periods does both — the 5-minute Grid Hierarchy job, Listing and
Grid Builder Run All call it. Dated changes on one plan never overlap; a change for good
is refused on a plan whose dated change runs. A maker or an approver cancels one not
started; an approver ends a running one early.

Upload (as Data Management uploads a table: change only what is in the file, never delete):
template() = the plans of some MAJ_CATs (or all) exactly as the table holds them, as a file —
wide (a column per value, %), long (VALUE, CONT_PCT %) or the table's own columns (CONT 0.3);
every wide / long row carries its GRID; over a million rows it comes as Plans 1, Plans 2 …
read_upload() reads a filled one (every Plans sheet): a blank cell keeps today's value, '-' or
'|' sets it to 0%, a number sets it, a value given twice — the last counts. file_grid() /
pick_grid() take the grid from the file (GRID column, the table layout's value column, a
template's name) — a file checked against another grid is refused. check_upload() is the dry
run: each plan = today's plan + the file's changes, then SKIPPED (store code not 4 letters) /
ERROR (MAJ_CAT not planned, store not in the store master unless allowed, outside the user's
scope, another grid's values, a new value unless allowed, not 100% unless fixed) / SAME (no
change, left out) / READY / FIXED. commit_upload() puts the plans that change (up to MAX_PLANS)
in a new draft (SOURCE UPLOAD) that the maker submits; ST_NM / SUB_DIV / UPLOAD_DATETIME are
filled by ARS when written (a table-layout file's own ST_NM / SUB_DIV are used where given).

Every transaction e-mails the people concerned (cont_plan_notify: after the commit, in a
thread — a big request in a process of its own — logged in ARS_CONT_NOTIFY).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist

PLAN_PREFIX = "Master_CONT_"
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"
REQ = "ARS_CONT_REQUEST"
LINE = "ARS_CONT_REQUEST_LINE"
LOG = "ARS_CONT_APPROVAL"
HIST = "ARS_CONT_HISTORY"
LEVELS = "ARS_CONT_APPROVAL_LEVEL"
PERIOD = "ARS_CONT_PERIOD"
NOTIFY = "ARS_CONT_NOTIFY"
CO = "CO"
PERMANENT, DATED = "PERMANENT", "DATED"
OPEN_PERIOD = ("PENDING", "ACTIVE")
SIZE_GRID = "SZ"
TOL = 0.0005                     # a plan adds up to 100% ± 0.05 points
KEYS = {"ST_CD", "ST_NM", "SUB_DIV", "MAJ_CAT", "CONT", "UPLOAD_DATETIME", "DERIVED_AT"}
OPEN = ("DRAFT", "PARKED", "RETURNED")
WHEN = ("ALWAYS", "CO", "STORES_GT", "MOVE_GT")
MAX_PLANS = 5000                 # plans in one request
FULL_PLANS = 300                 # a request with more opens as one row per MAJ_CAT, its plans per MAJ_CAT (2026-12-14)
_TTL = 300
_cache: Dict[str, Tuple[float, Any]] = {}
_lock = threading.Lock()


class OutOfDate(ValueError):
    """Live plans changed after the request was made — nothing was written."""

    def __init__(self, plans: List[Dict[str, Any]]):
        super().__init__(f"{len(plans)} plan(s) changed in the table since this request was made — "
                         f"return it so the maker re-adds them from the live plan")
        self.plans = plans


# ── tables ───────────────────────────────────────────────────────────────────
def _exists(conn, name: str) -> Optional[str]:
    row = conn.execute(text("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :t"), {"t": name}).first()
    return row[0] if row else None


def _cols(conn, table: str) -> Dict[str, Tuple[str, str]]:
    """{UPPER: (name, data type)}"""
    return {r[0].upper(): (r[0], r[1].lower()) for r in conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t ORDER BY ORDINAL_POSITION"),
        {"t": table}).fetchall()}


def ensure_tables(conn) -> None:
    """The request tables, created on the first write."""
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{REQ}', 'U') IS NULL
            CREATE TABLE dbo.{REQ} (
                REQ_ID        INT IDENTITY(1,1) CONSTRAINT PK_{REQ} PRIMARY KEY,
                GRID          NVARCHAR(64)   NOT NULL,
                PLAN_TABLE    NVARCHAR(128)  NOT NULL,
                KIND          NVARCHAR(16)   NOT NULL CONSTRAINT DF_{REQ}_KIND DEFAULT 'PERMANENT',
                STATUS        NVARCHAR(16)   NOT NULL,
                REMARKS       NVARCHAR(1000) NULL,
                SOURCE        NVARCHAR(16)   NOT NULL CONSTRAINT DF_{REQ}_SOURCE DEFAULT 'SCREEN',
                LEVELS        NVARCHAR(MAX)  NULL,      -- JSON: the levels this request needs
                LEVEL_DONE    INT            NOT NULL CONSTRAINT DF_{REQ}_LEVEL DEFAULT 0,
                PLANS         INT            NOT NULL CONSTRAINT DF_{REQ}_PLANS DEFAULT 0,
                STORES        INT            NOT NULL CONSTRAINT DF_{REQ}_STORES DEFAULT 0,
                MAJ_CATS      INT            NOT NULL CONSTRAINT DF_{REQ}_MCS DEFAULT 0,
                HAS_CO        BIT            NOT NULL CONSTRAINT DF_{REQ}_CO DEFAULT 0,
                MAX_MOVE      FLOAT          NOT NULL CONSTRAINT DF_{REQ}_MOVE DEFAULT 0,
                CREATED_BY    NVARCHAR(100)  NOT NULL,
                CREATED_NAME  NVARCHAR(200)  NULL,
                CREATED_AT    DATETIME2      NOT NULL,
                UPDATED_AT    DATETIME2      NOT NULL,
                SUBMITTED_AT  DATETIME2      NULL,
                DECIDED_AT    DATETIME2      NULL,
                APPLIED_AT    DATETIME2      NULL,
                VALID_FROM    DATE           NULL,      -- DATED: first day of the new plan
                VALID_TO      DATE           NULL,      -- DATED: last day (NULL = stays)
                FILE_NAME     NVARCHAR(260)  NULL)      -- UPLOAD: the file
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{REQ}') AND name = 'VALID_FROM')
            ALTER TABLE dbo.{REQ} ADD VALID_FROM DATE NULL, VALID_TO DATE NULL, FILE_NAME NVARCHAR(260) NULL
        IF OBJECT_ID('dbo.{PERIOD}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{PERIOD} (
                ID          INT IDENTITY(1,1) CONSTRAINT PK_{PERIOD} PRIMARY KEY,
                REQ_ID      INT            NOT NULL,
                GRID        NVARCHAR(64)   NOT NULL,
                ST_CD       NVARCHAR(20)   NOT NULL,
                MAJ_CAT     NVARCHAR(100)  NOT NULL,
                VALID_FROM  DATE           NOT NULL,
                VALID_TO    DATE           NULL,
                STATUS      NVARCHAR(16)   NOT NULL,   -- PENDING ACTIVE PUT_BACK SKIPPED DONE CANCELLED
                OLD_PLAN    NVARCHAR(MAX)  NULL,       -- JSON: the plan it replaced (put back after VALID_TO)
                PERIOD_SIG  NVARCHAR(40)   NULL,       -- the plan it wrote (checked before putting back)
                STARTED_AT  DATETIME2      NULL,
                ENDED_AT    DATETIME2      NULL,
                NOTE        NVARCHAR(400)  NULL,
                CREATED_AT  DATETIME2      NOT NULL)
            CREATE INDEX IX_{PERIOD}_PLAN ON dbo.{PERIOD} (GRID, MAJ_CAT, ST_CD, STATUS)
        END
        IF OBJECT_ID('dbo.{NOTIFY}', 'U') IS NULL
            CREATE TABLE dbo.{NOTIFY} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{NOTIFY} PRIMARY KEY,
                REQ_ID    INT            NULL,
                EVENT     NVARCHAR(24)   NOT NULL,
                SUBJECT   NVARCHAR(400)  NULL,
                TO_LIST   NVARCHAR(MAX)  NULL,
                CC_LIST   NVARCHAR(MAX)  NULL,
                STATUS    NVARCHAR(16)   NOT NULL,   -- SENT FAILED NOT_SENT
                ERROR     NVARCHAR(400)  NULL,
                AT        DATETIME2      NOT NULL)
        IF OBJECT_ID('dbo.{LINE}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{LINE} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{LINE} PRIMARY KEY,
                REQ_ID    INT            NOT NULL,
                ST_CD     NVARCHAR(20)   NOT NULL,
                MAJ_CAT   NVARCHAR(100)  NOT NULL,
                VALUE     NVARCHAR(200)  NOT NULL,
                OLD_CONT  FLOAT          NULL,      -- live when the plan was added (NULL = no row)
                NEW_CONT  FLOAT          NOT NULL,
                BASE_SIG  NVARCHAR(40)   NOT NULL)  -- the live plan it was made from
            CREATE INDEX IX_{LINE}_REQ ON dbo.{LINE} (REQ_ID, MAJ_CAT, ST_CD)
            CREATE INDEX IX_{LINE}_PLAN ON dbo.{LINE} (MAJ_CAT, ST_CD)
        END
        IF OBJECT_ID('dbo.{LOG}', 'U') IS NULL
            CREATE TABLE dbo.{LOG} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{LOG} PRIMARY KEY,
                REQ_ID    INT            NOT NULL,
                LEVEL     INT            NULL,
                ACTION    NVARCHAR(16)   NOT NULL,  -- SUBMIT APPROVE RETURN REJECT WITHDRAW APPLY
                BY_USER   NVARCHAR(100)  NOT NULL,
                BY_NAME   NVARCHAR(200)  NULL,
                AT        DATETIME2      NOT NULL,
                COMMENT   NVARCHAR(1000) NULL)
        IF OBJECT_ID('dbo.{HIST}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{HIST} (
                ID          BIGINT IDENTITY(1,1) CONSTRAINT PK_{HIST} PRIMARY KEY,
                REQ_ID      INT            NULL,
                GRID        NVARCHAR(64)   NOT NULL,
                PLAN_TABLE  NVARCHAR(128)  NOT NULL,
                ST_CD       NVARCHAR(20)   NOT NULL,
                MAJ_CAT     NVARCHAR(100)  NOT NULL,
                VALUE       NVARCHAR(200)  NOT NULL,
                FROM_CONT   FLOAT          NULL,
                TO_CONT     FLOAT          NULL,
                EVENT       NVARCHAR(16)   NOT NULL,
                MADE_BY     NVARCHAR(100)  NULL,
                APPROVED_BY NVARCHAR(400)  NULL,
                AT          DATETIME2      NOT NULL,
                REMARKS     NVARCHAR(1000) NULL)
            CREATE INDEX IX_{HIST}_PLAN ON dbo.{HIST} (GRID, MAJ_CAT, ST_CD)
        END
        IF OBJECT_ID('dbo.{LEVELS}', 'U') IS NULL
            CREATE TABLE dbo.{LEVELS} (
                ID              INT IDENTITY(1,1) CONSTRAINT PK_{LEVELS} PRIMARY KEY,
                LEVEL           INT            NOT NULL,
                NAME            NVARCHAR(100)  NOT NULL,
                GRID            NVARCHAR(64)   NOT NULL CONSTRAINT DF_{LEVELS}_GRID DEFAULT '*',
                WHEN_RULE       NVARCHAR(16)   NOT NULL CONSTRAINT DF_{LEVELS}_WHEN DEFAULT 'ALWAYS',
                THRESHOLD       FLOAT          NULL,
                APPROVER_ROLES  NVARCHAR(400)  NULL,   -- role codes, comma separated
                APPROVER_USERS  NVARCHAR(400)  NULL,   -- user names, comma separated
                ACTIVE          BIT            NOT NULL CONSTRAINT DF_{LEVELS}_ACTIVE DEFAULT 1,
                UPDATED_BY      NVARCHAR(100)  NULL,
                UPDATED_AT      DATETIME2      NULL)
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{LEVELS}') AND name = 'APPROVER_MOBILES')
            ALTER TABLE dbo.{LEVELS} ADD APPROVER_MOBILES NVARCHAR(1000) NULL   -- the approvers: mobiles, comma separated
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{LOG}') AND name = 'BY_MOBILE')
            ALTER TABLE dbo.{LOG} ADD BY_MOBILE NVARCHAR(20) NULL
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{LINE}') AND name = 'ST_NM')
            ALTER TABLE dbo.{LINE} ADD ST_NM NVARCHAR(200) NULL, SUB_DIV NVARCHAR(100) NULL   -- a table-layout file's own
    """))


# ── grids and plans ──────────────────────────────────────────────────────────
def _plan_tables(conn) -> List[str]:
    return [t for (t,) in conn.execute(text("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                                            "WHERE TABLE_NAME LIKE 'Master[_]CONT[_]%' ORDER BY TABLE_NAME")).fetchall()]


def grids(conn) -> List[Dict[str, Any]]:
    """Every Master_CONT_<grid> plan table people keep (MERGE_* ones are built from
    their parent and have DERIVED_AT — left out)."""
    out = []
    for t in _plan_tables(conn):
        cols = _cols(conn, t)
        if "DERIVED_AT" in cols or not {"ST_CD", "MAJ_CAT", "CONT"} <= set(cols):
            continue
        vals = [c for u, c in cols.items() if u not in KEYS]
        if len(vals) != 1:
            continue
        grid = t[len(PLAN_PREFIX):].upper()
        out.append({"GRID": grid, "TABLE": t, "VALUE_COL": vals[0][0], "CONT_TYPE": cols["CONT"][1],
                    "SIZE": grid == SIZE_GRID})
    order = ["RNG_SEG", "FIT", "M_YARN_02", "WEAVE_2", "FAB", "CLR", "M_VND_CD", "SZ"]
    return sorted(out, key=lambda g: (order.index(g["GRID"]) if g["GRID"] in order else len(order), g["GRID"]))


def grid(conn, name: str) -> Dict[str, Any]:
    want = str(name or "").strip().upper()
    g = next((x for x in grids(conn) if x["GRID"] == want), None)
    if not g:
        raise ValueError(f"{PLAN_PREFIX}{want} is not a CONT% plan table.")
    return g


def _vkey(v) -> str:
    s = "" if v is None else str(v).strip()
    return s.upper() if s else "(BLANK)"


def _skey(v) -> str:
    return str(v or "").strip().upper()


_LETTER = re.compile(r"^(\d*X*S|M|\d*X*L|XXS|XXL|XXXL)$")
_NUMERIC = re.compile(r"^\d+(\.\d+)?$")
_AGE = re.compile(r"^\d+(\s*-\s*\d+)?\s*[YM]$")
FREE_SIZES = {"A", "NA", "FS", "FREE", "FREE SIZE", "(BLANK)"}


def size_set(sz) -> str:
    """The size set a size counts in: FREE (A, NA …), LETTER (XS…6XL), NUMERIC (28…44,
    95), AGE (6-9M, 8-9Y) or OTHER — each set adds up to 100% on its own."""
    s = _vkey(sz)
    if s in FREE_SIZES:
        return "FREE"
    if _LETTER.match(s):
        return "LETTER"
    if _NUMERIC.match(s):
        return "NUMERIC"
    if _AGE.match(s):
        return "AGE"
    return "OTHER"


def totals(values: Dict[str, float], size: bool) -> Dict[str, float]:
    """{set: Σ CONT} — one set ('ALL') for a value grid."""
    out: Dict[str, float] = {}
    for v, c in values.items():
        k = size_set(v) if size else "ALL"
        out[k] = out.get(k, 0.0) + float(c or 0)
    return out


def check_plan(values: Dict[str, float], size: bool) -> List[str]:
    """What breaks the 100% rule ([] = fine)."""
    errs = []
    for v, c in values.items():
        if c is None or c < -1e-9 or c > 1 + 1e-9:
            errs.append(f"{v}: {c if c is None else round(c * 100, 2)}% is not between 0 and 100%")
    t = totals(values, size)
    used = {k: s for k, s in t.items() if abs(s) > 1e-9}
    if not used:
        errs.append("every value is 0% — a plan must add up to 100%")
    for k, s in used.items():
        if abs(s - 1) > TOL:
            errs.append(f"{'size set ' + k + ' adds' if size else 'adds'} up to {round(s * 100, 2)}%, not 100%")
    return errs


def plan_sig(values: Dict[str, float]) -> str:
    """Signature of a plan as it stands (values with CONT 0 count as absent)."""
    parts = sorted(f"{_vkey(v)}={round(float(c or 0), 4):.4f}" for v, c in values.items() if abs(float(c or 0)) > 1e-9)
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


def live_plans(conn, g: Dict[str, Any], mc: str, stores: Optional[Iterable[str]] = None,
               lock: bool = False) -> Dict[str, Dict[str, float]]:
    """{ST_CD: {VALUE: CONT}} of one MAJ_CAT (only the stores asked, if any)."""
    vc = g["VALUE_COL"]
    p: Dict[str, Any] = {"mc": _skey(mc)}
    where = ""
    if stores is not None:
        st = sorted({_skey(s) for s in stores})
        if not st:
            return {}
        where = " AND UPPER(LTRIM(RTRIM(ST_CD))) IN (" + ", ".join(f":s{i}" for i in range(len(st))) + ")"
        p.update({f"s{i}": s for i, s in enumerate(st)})
    hint = "UPDLOCK, HOLDLOCK" if lock else "NOLOCK"
    out: Dict[str, Dict[str, float]] = {}
    for s, v, c in conn.execute(text(f"""
        SELECT UPPER(LTRIM(RTRIM(ST_CD))), [{vc}], TRY_CAST(CONT AS FLOAT)
        FROM [{g['TABLE']}] WITH ({hint}) WHERE UPPER(LTRIM(RTRIM(MAJ_CAT))) = :mc{where}"""), p).fetchall():
        d = out.setdefault(s, {})
        k = _vkey(v)
        d[k] = d.get(k, 0.0) + float(c or 0)
    return out


BULK_MCS = 25                    # a check / draft over more MAJ_CATs reads the plan table once (live_many)


def live_many(conn, g: Dict[str, Any], mcs: Iterable[str], lock: bool = False) -> Dict[str, Dict[str, Dict[str, float]]]:
    """{MAJ_CAT: {ST_CD: {VALUE: CONT}}} of many MAJ_CATs in one read of the plan table — a whole-grid
    upload (Snowflake's monthly plan: 453 MAJ_CATs) scanned it once per MAJ_CAT (2026-12-04). lock = read
    under UPDLOCK, HOLDLOCK (the apply: one locked scan, not 453)."""
    want = {_skey(m) for m in mcs}
    out: Dict[str, Dict[str, Dict[str, float]]] = {m: {} for m in want}
    keys: Dict[Any, str] = {}                           # value → _vkey, once per value (2026-12-10: speed)
    for m, s, v, c in fetch_rows(conn, f"""
        SELECT UPPER(LTRIM(RTRIM(MAJ_CAT))), UPPER(LTRIM(RTRIM(ST_CD))), [{g['VALUE_COL']}], TRY_CAST(CONT AS FLOAT)
        FROM [{g['TABLE']}] WITH ({'UPDLOCK, HOLDLOCK' if lock else 'NOLOCK'})"""):
        if m in want:
            d = out[m].setdefault(s, {})
            k = keys.get(v)
            if k is None:
                k = keys[v] = _vkey(v)
            d[k] = d.get(k, 0.0) + float(c or 0)
    return out


FETCH_BATCH = 50_000


def fetch_rows(conn, sql: str, params: Optional[Dict[str, Any]] = None):
    """The rows of a big read, fetched from the driver in batches (plain tuples): a whole grid's month or plan table
    (2.4 M rows) row by row through SQLAlchemy took 15 s of the 41 s read (2026-12-10). The statement still goes
    through conn.execute, so its events (the tests' table names, the review server's guard) apply."""
    res = conn.execute(text(sql), params or {})
    cur = res.cursor
    try:
        while True:
            batch = cur.fetchmany(FETCH_BATCH)
            if not batch:
                return
            yield from batch
    finally:
        res.close()


def _cached(key: str, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.time(), val)
    return val


def _forget(grid_name: str) -> None:
    with _lock:
        for k in [k for k in _cache if k.startswith(f"mc:{grid_name}")]:
            _cache.pop(k, None)


def majcats(conn, g: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Per MAJ_CAT: plans, plans not 100%, a CO plan or not (5-minute cache, cleared on apply)."""
    def load():
        vc, size = g["VALUE_COL"], g["SIZE"]
        per: Dict[str, Dict[str, Dict[str, float]]] = {}
        if size:
            for mc, s, v, c in conn.execute(text(f"""
                SELECT UPPER(LTRIM(RTRIM(MAJ_CAT))), UPPER(LTRIM(RTRIM(ST_CD))), [{vc}], SUM(TRY_CAST(CONT AS FLOAT))
                FROM [{g['TABLE']}] WITH (NOLOCK) GROUP BY UPPER(LTRIM(RTRIM(MAJ_CAT))), UPPER(LTRIM(RTRIM(ST_CD))), [{vc}]""")).fetchall():
                per.setdefault(mc, {}).setdefault(s, {})[_vkey(v)] = float(c or 0)
            out = []
            for mc, plans in per.items():
                bad = sum(1 for vals in plans.values() if check_plan(vals, True))
                out.append({"MAJ_CAT": mc, "PLANS": len(plans), "NOT_100": bad, "HAS_CO": CO in plans})
        else:
            out = [{"MAJ_CAT": mc, "PLANS": int(n), "NOT_100": int(bad or 0), "HAS_CO": bool(co)}
                   for mc, n, bad, co in conn.execute(text(f"""
                SELECT mc, COUNT(*), SUM(CASE WHEN ABS(s - 1) > {TOL} THEN 1 ELSE 0 END), MAX(co)
                FROM (SELECT UPPER(LTRIM(RTRIM(MAJ_CAT))) mc, SUM(TRY_CAST(CONT AS FLOAT)) s,
                             MAX(CASE WHEN UPPER(LTRIM(RTRIM(ST_CD))) = '{CO}' THEN 1 ELSE 0 END) co
                      FROM [{g['TABLE']}] WITH (NOLOCK) GROUP BY UPPER(LTRIM(RTRIM(MAJ_CAT))), UPPER(LTRIM(RTRIM(ST_CD)))) x
                GROUP BY mc""")).fetchall()]
        return sorted(out, key=lambda r: r["MAJ_CAT"])
    return _cached(f"mc:{g['GRID']}", load)


def _stores(conn) -> Dict[str, Dict[str, Any]]:
    if not _exists(conn, STORE_MASTER):
        return {}
    cols = _cols(conn, STORE_MASTER)
    nm = "MAX(ST_NM)" if "ST_NM" in cols else "NULL"
    rdc = "MAX(RDC)" if "RDC" in cols else "NULL"
    return {_skey(s): {"ST_NM": n, "RDC": r} for s, n, r in conn.execute(text(
        f"SELECT ST_CD, {nm}, {rdc} FROM [{STORE_MASTER}] WITH (NOLOCK) GROUP BY ST_CD")).fetchall() if s}


def open_requests(conn, grid_name: str, mc: str, user: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """{ST_CD: [{REQ_ID, STATUS, CREATED_BY}]} of requests not closed on a MAJ_CAT (a maker's
    own draft only to that maker)."""
    if not _exists(conn, REQ):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for s, rid, stt, by in conn.execute(text(f"""
        SELECT DISTINCT UPPER(l.ST_CD), r.REQ_ID, r.STATUS, r.CREATED_BY
        FROM [{LINE}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
        WHERE r.GRID = :g AND l.MAJ_CAT = :mc AND r.STATUS IN ('DRAFT', 'PARKED', 'RETURNED')
        ORDER BY 1, 2"""),
            {"g": grid_name, "mc": _skey(mc)}).fetchall():
        if stt == "DRAFT" and by != user:
            continue
        out.setdefault(s, []).append({"REQ_ID": rid, "STATUS": stt, "CREATED_BY": by})
    return out


def open_requests_many(conn, grid_name: str, mcs: Iterable[str],
                       user: Optional[str] = None) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """open_requests of many MAJ_CATs: {MAJ_CAT: {ST_CD: [...]}}, one read per 500 MAJ_CATs — a whole-grid check
    asked once per MAJ_CAT (440 reads, 11 s of a 54 s check; 2026-12-10)."""
    want = sorted({_skey(m) for m in mcs if _skey(m)})
    out: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    if not want or not _exists(conn, REQ):
        return out
    for part in _chunks(want, 500):
        for m, s, rid, stt, by in conn.execute(text(f"""
            SELECT DISTINCT UPPER(LTRIM(RTRIM(l.MAJ_CAT))), UPPER(l.ST_CD), r.REQ_ID, r.STATUS, r.CREATED_BY
            FROM [{LINE}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
            WHERE r.GRID = :g AND r.STATUS IN ('DRAFT', 'PARKED', 'RETURNED')
              AND l.MAJ_CAT IN ({', '.join(f':m{i}' for i in range(len(part)))})
            ORDER BY 1, 2, 3"""), {"g": grid_name, **{f"m{i}": x for i, x in enumerate(part)}}).fetchall():
            if stt == "DRAFT" and by != user:
                continue
            out.setdefault(m, {}).setdefault(s, []).append({"REQ_ID": rid, "STATUS": stt, "CREATED_BY": by})
    return out


def plans(conn, g: Dict[str, Any], mc: str, user: Optional[str] = None) -> Dict[str, Any]:
    """One MAJ_CAT of a grid: the values, the CO plan, every store's own plan and the
    stores of the store master with none (they use CO), each with its total, the 100%
    check, the signature and the open requests on it."""
    mc = _skey(mc)
    live = live_plans(conn, g, mc)
    if not live:
        raise ValueError(f"{g['TABLE']} has no plan for MAJ_CAT {mc}.")
    size = g["SIZE"]
    co = live.get(CO)
    share: Dict[str, float] = {}
    for vals in live.values():
        for v, c in vals.items():
            share[v] = share.get(v, 0.0) + c
    values = sorted(share, key=lambda v: ((size_set(v), _size_order(v)) if size else (-((co or {}).get(v, 0.0)), -share[v], v)))
    stores = _stores(conn)
    reqs = open_requests(conn, g["GRID"], mc, user)
    periods = _open_periods(conn, g["GRID"], [(s, mc) for s in set(live) | set(stores)])
    rows = []

    def row(st, kind, vals):
        t = totals(vals, size)
        errs = check_plan(vals, size) if vals else []
        sm = stores.get(st, {})
        return {"ST_CD": st, "ST_NM": "National (CO)" if st == CO else sm.get("ST_NM"), "RDC": sm.get("RDC"),
                "KIND": kind, "VALUES": {v: round(c, 6) for v, c in vals.items()},
                "TOTAL": round(sum(t.values()) if not size else max(t.values() or [0]), 6), "SETS": {k: round(s, 6) for k, s in t.items()},
                "OK": not errs, "ISSUES": errs, "SIG": plan_sig(vals), "REQUESTS": reqs.get(st, []),
                "PERIODS": [{"ID": p["ID"], "REQ_ID": p["REQ_ID"], "STATUS": p["STATUS"],
                             "VALID_FROM": p["VALID_FROM"].isoformat(), "VALID_TO": p["VALID_TO"].isoformat() if p["VALID_TO"] else None}
                            for p in periods.get((st, mc), [])]}
    if co is not None:
        rows.append(row(CO, "CO", co))
    for st in sorted(s for s in live if s != CO):
        rows.append(row(st, "OWN", live[st]))
    for st in sorted(s for s in stores if s not in live):
        r = row(st, "USES_CO", co or {})
        r.update(OK=True, ISSUES=[], SIG=plan_sig({}))
        rows.append(r)
    own = [r for r in rows if r["KIND"] != "USES_CO"]
    return {"grid": g["GRID"], "table": g["TABLE"], "size": size, "maj_cat": mc, "values": values,
            "sets": sorted({size_set(v) for v in values}) if size else None, "rows": rows,
            "summary": {"PLANS": len(own), "NOT_100": sum(1 for r in own if not r["OK"]),
                        "USES_CO": sum(1 for r in rows if r["KIND"] == "USES_CO"),
                        "PARKED": len({q["REQ_ID"] for r in rows for q in r["REQUESTS"] if q["STATUS"] == "PARKED"})}}


_SZ_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL", "6XL"]


def _size_order(v: str):
    t = _vkey(v)
    try:
        return (0, float(re.split(r"[-\s]", t)[0].rstrip("YM")), t)
    except ValueError:
        return (1, _SZ_ORDER.index(t), t) if t in _SZ_ORDER else (2, 0, t)


# ── approval levels ──────────────────────────────────────────────────────────
def _split(s) -> List[str]:
    return [x.strip() for x in str(s or "").split(",") if x.strip()]


def level_rules(conn, active_only: bool = False) -> List[Dict[str, Any]]:
    if not _exists(conn, LEVELS):
        return []
    mob = "APPROVER_MOBILES" if "APPROVER_MOBILES" in _cols(conn, LEVELS) else "NULL AS APPROVER_MOBILES"
    rows = conn.execute(text(f"""
        SELECT ID, LEVEL, NAME, GRID, WHEN_RULE, THRESHOLD, APPROVER_ROLES, APPROVER_USERS, {mob}, ACTIVE, UPDATED_BY, UPDATED_AT
        FROM [{LEVELS}] {'WHERE ACTIVE = 1' if active_only else ''} ORDER BY LEVEL, ID""")).mappings().all()
    from app.services.cont_plan_people import mobile_key
    return [{**dict(r), "ACTIVE": bool(r["ACTIVE"]), "UPDATED_AT": _at(r["UPDATED_AT"]),
             "MOBILES": [mobile_key(m) for m in _split(r["APPROVER_MOBILES"]) if mobile_key(m)],
             "ROLES": _split(r["APPROVER_ROLES"]), "USERS": _split(r["APPROVER_USERS"])} for r in rows]


def _rule_matches(r: Dict[str, Any], grid_name: str, stats: Dict[str, Any]) -> bool:
    if r["GRID"] not in ("*", "", None) and str(r["GRID"]).upper() != grid_name:
        return False
    w, th = str(r["WHEN_RULE"] or "ALWAYS").upper(), float(r["THRESHOLD"] or 0)
    return (w == "ALWAYS" or (w == "CO" and stats["HAS_CO"]) or (w == "STORES_GT" and stats["STORES"] > th)
            or (w == "MOVE_GT" and stats["MAX_MOVE"] * 100 > th + 1e-9))


EVERY = {"PLANS": 10 ** 9, "STORES": 10 ** 9, "MAJ_CATS": 10 ** 9, "HAS_CO": True, "MAX_MOVE": 10 ** 9}   # every rule matches


def levels_for(rules: List[Dict[str, Any]], grid_name: str, stats: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The levels a request needs, in order: [{LEVEL, NAME, MOBILES, ROLES, USERS, WHY}] (the
    approvers of a level = its rules' employees; ROLES / USERS only on rules from before
    employees were named). [] when no rule matches; one level 'Approval' when no rule is set up
    at all (submit refuses it: someone has to be named)."""
    by: Dict[int, Dict[str, Any]] = {}
    for r in rules:
        if not r["ACTIVE"] or not _rule_matches(r, grid_name, stats):
            continue
        b = by.setdefault(int(r["LEVEL"]), {"LEVEL": int(r["LEVEL"]), "NAME": r["NAME"], "MOBILES": [], "ROLES": [], "USERS": [], "WHY": []})
        for k in ("MOBILES", "ROLES", "USERS"):
            b[k] += [x for x in r.get(k, []) if x not in b[k]]
        b["WHY"].append(r["WHEN_RULE"] + (f" > {r['THRESHOLD']:g}" if r["WHEN_RULE"] in ("STORES_GT", "MOVE_GT") else ""))
    if not by and not any(r["ACTIVE"] for r in rules):
        return [{"LEVEL": 1, "NAME": "Approval", "MOBILES": [], "ROLES": [], "USERS": [], "WHY": ["no levels set up"]}]
    return [by[k] for k in sorted(by)]


def can_approve_level(level: Dict[str, Any], user: str, roles: Iterable[str], mobile: str = "") -> bool:
    """Is the user named at this level: by mobile (APPROVERS / MOBILES), or — on a request parked
    before employees were named — by user name or role; nobody named = anyone with Approve.
    ADMIN and SUPER_ADMIN approve any level."""
    from app.services.cont_plan_people import is_admin, mobile_key
    roles = set(roles or ())
    if is_admin(roles):
        return True
    mobiles = set(level.get("MOBILES") or []) | {a["MOBILE"] for a in level.get("APPROVERS") or []}
    users = {u.lower() for u in level.get("USERS") or []} | {a["USERNAME"].lower() for a in level.get("APPROVERS") or []}
    if not mobiles and not users and not level.get("ROLES"):
        return True
    return (bool(mobile) and mobile_key(mobile) in mobiles) or str(user or "").strip().lower() in users \
        or bool(roles & set(level.get("ROLES") or []))


# ── requests ─────────────────────────────────────────────────────────────────
def _at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M") if v is not None else None


def _req(conn, req_id: int, lock: bool = False) -> Dict[str, Any]:
    r = conn.execute(text(f"SELECT * FROM [{REQ}] WITH ({'UPDLOCK' if lock else 'NOLOCK'}) WHERE REQ_ID = :id"),
                     {"id": int(req_id)}).mappings().first() if _exists(conn, REQ) else None
    if not r:
        raise ValueError(f"Request {req_id} not found.")
    return dict(r)


def _log(conn, req_id, action, user, name, level=None, comment=None, mobile=None):
    """One line of a request's log; BY_MOBILE names the person (names repeat, mobiles do not)."""
    from app.services.cont_plan_people import mobile_key
    conn.execute(text(f"INSERT INTO [{LOG}] (REQ_ID, LEVEL, ACTION, BY_USER, BY_NAME, BY_MOBILE, AT, COMMENT) "
                      f"VALUES (:r, :l, :a, :u, :n, :m, :at, :c)"),
                 {"r": req_id, "l": level, "a": action, "u": user, "n": name, "m": mobile_key(mobile) or None,
                  "at": now_ist(), "c": comment})


def _stats(conn, req_id: int) -> Dict[str, Any]:
    r = conn.execute(text(f"""
        SELECT COUNT(DISTINCT CONCAT(ST_CD, '|', MAJ_CAT)), COUNT(DISTINCT ST_CD), COUNT(DISTINCT MAJ_CAT),
               MAX(CASE WHEN ST_CD = '{CO}' THEN 1 ELSE 0 END), MAX(ABS(NEW_CONT - ISNULL(OLD_CONT, 0)))
        FROM [{LINE}] WHERE REQ_ID = :r"""), {"r": req_id}).first()
    return {"PLANS": int(r[0] or 0), "STORES": int(r[1] or 0) - int(r[3] or 0), "MAJ_CATS": int(r[2] or 0),
            "HAS_CO": bool(r[3]), "MAX_MOVE": float(r[4] or 0)}


def _touch(conn, req_id: int) -> Dict[str, Any]:
    s = _stats(conn, req_id)
    conn.execute(text(f"""UPDATE [{REQ}] SET PLANS = :p, STORES = :s, MAJ_CATS = :m, HAS_CO = :co, MAX_MOVE = :mv,
        UPDATED_AT = :at WHERE REQ_ID = :r"""),
                 {"p": s["PLANS"], "s": s["STORES"], "m": s["MAJ_CATS"], "co": 1 if s["HAS_CO"] else 0,
                  "mv": s["MAX_MOVE"], "at": now_ist(), "r": req_id})
    return s


# ── putting plans into a request ─────────────────────────────────────────────
def _chunks(xs: List[Any], n: int):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _open_draft(conn, user: str, name: Optional[str], g: Dict[str, Any], source: str = "SCREEN",
                file_name: Optional[str] = None) -> int:
    """The maker's screen draft of the grid (one), or a new request (an upload is its own)."""
    if source == "SCREEN":
        row = conn.execute(text(f"SELECT REQ_ID FROM [{REQ}] WITH (UPDLOCK) WHERE CREATED_BY = :u AND GRID = :g "
                                f"AND STATUS = 'DRAFT' AND SOURCE = 'SCREEN'"), {"u": user, "g": g["GRID"]}).first()
        if row:
            return row[0]
    now = now_ist()
    return conn.execute(text(f"""INSERT INTO [{REQ}] (GRID, PLAN_TABLE, STATUS, SOURCE, FILE_NAME, CREATED_BY,
        CREATED_NAME, CREATED_AT, UPDATED_AT) OUTPUT INSERTED.REQ_ID VALUES (:g, :t, 'DRAFT', :src, :f, :u, :n, :at, :at)"""),
        {"g": g["GRID"], "t": g["TABLE"], "src": source, "f": file_name, "u": user, "n": name, "at": now}).scalar()


def _put_plans(conn, req_id: int, g: Dict[str, Any], plans: Dict[Tuple[str, str], Dict[str, float]],
               details: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None, cap: Optional[int] = None) -> None:
    """Whole plans (CONT as fractions) into a request: a value the live plan has and the new
    one leaves out is written as 0; each plan keeps the signature of the live plan. details =
    ST_NM / SUB_DIV a table-layout file gives for a plan (written with it). cap = the plans a
    request may hold (MAX_PLANS; a monthly plan from a Get Data job more — cont_plan_sf)."""
    details = details or {}
    by_mc: Dict[str, List[str]] = {}
    for s, m in plans:
        by_mc.setdefault(m, []).append(s)
    many = live_many(conn, g, by_mc) if len(by_mc) > BULK_MCS else None
    lines = []
    for mc, sts in by_mc.items():
        live = many[mc] if many is not None else live_plans(conn, g, mc, sts)
        for s in sts:
            have = live.get(s, {})
            new = plans[(s, mc)]
            full = {v: new.get(v, 0.0) for v in set(have) | set(new)}
            errs = check_plan(full, g["SIZE"])
            if errs:
                raise ValueError(f"{s} · {mc}: " + "; ".join(errs))
            sig = plan_sig(have)
            dt = details.get((s, mc)) or {}
            lines += [{"r": req_id, "s": s, "m": mc, "v": v, "o": have.get(v), "n": c, "sig": sig,
                       "nm": dt.get("ST_NM"), "sd": dt.get("SUB_DIV")} for v, c in sorted(full.items())]
    for mc, sts in by_mc.items():
        for part in _chunks(sts, 500):
            conn.execute(text(f"DELETE FROM [{LINE}] WHERE REQ_ID = :r AND MAJ_CAT = :m AND ST_CD IN "
                              f"({', '.join(f':x{i}' for i in range(len(part)))})"),
                         {"r": req_id, "m": mc, **{f"x{i}": s for i, s in enumerate(part)}})
    n = conn.execute(text(f"SELECT COUNT(DISTINCT CONCAT(ST_CD, '|', MAJ_CAT)) FROM [{LINE}] WHERE REQ_ID = :r"),
                     {"r": req_id}).scalar()
    cap = cap or MAX_PLANS
    if int(n or 0) + len(plans) > cap:
        raise ValueError(f"A request holds at most {cap:,} plans.")
    for part in _chunks(lines, 2000):
        conn.execute(text(f"INSERT INTO [{LINE}] (REQ_ID, ST_CD, MAJ_CAT, VALUE, OLD_CONT, NEW_CONT, BASE_SIG, ST_NM, SUB_DIV) "
                          f"VALUES (:r, :s, :m, :v, :o, :n, :sig, :nm, :sd)"), part)


def _plan_details(conn, req_id: int) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """{(ST_CD, MAJ_CAT): {ST_NM, SUB_DIV}} a table-layout file gave for the plans of a request."""
    if "ST_NM" not in _cols(conn, LINE):
        return {}
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for s, m, nm, sd in conn.execute(text(f"SELECT ST_CD, MAJ_CAT, MAX(ST_NM), MAX(SUB_DIV) FROM [{LINE}] WHERE REQ_ID = :r "
                                          f"AND (ST_NM IS NOT NULL OR SUB_DIV IS NOT NULL) GROUP BY ST_CD, MAJ_CAT"),
                                     {"r": req_id}).fetchall():
        out[(s, m)] = {"ST_NM": nm, "SUB_DIV": sd}
    return out


def add_plans(engine, user: str, name: Optional[str], grid_name: str, mc: str, stores: List[str],
              values: Dict[str, Any], req_id: Optional[int] = None) -> Dict[str, Any]:
    """Put one new plan (values in %, 0–100) for a MAJ_CAT into the maker's screen draft (or
    the returned request req_id), for each store given (CO = the national plan). Replaces
    what the request had for those plans."""
    new = {}
    for v, c in (values or {}).items():
        try:
            new[_vkey(v)] = round(float(c) / 100.0, 6)
        except (TypeError, ValueError):
            raise ValueError(f"{v}: '{c}' is not a number")
    st_list = sorted({_skey(s) for s in stores or [] if _skey(s)})
    if not st_list:
        raise ValueError("Pick at least one store (or CO).")
    mc = _skey(mc)
    with engine.begin() as conn:
        ensure_tables(conn)
        g = grid(conn, grid_name)
        unknown = [s for s in st_list if s not in set(_stores(conn)) | {CO}]
        if unknown:
            raise ValueError(f"Not in the store master: {', '.join(unknown[:10])}")
        if req_id:
            r = _req(conn, req_id, lock=True)
            if r["CREATED_BY"] != user or r["STATUS"] not in ("DRAFT", "RETURNED") or r["GRID"] != g["GRID"]:
                raise ValueError(f"Request {req_id} is not your open {g['GRID']} draft or returned request.")
        else:
            req_id = _open_draft(conn, user, name, g)
        _put_plans(conn, req_id, g, {(s, mc): new for s in st_list})
        _touch(conn, req_id)
        return request_detail(conn, req_id)


def remove_plan(engine, user: str, req_id: int, st: str, mc: str) -> Dict[str, Any]:
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if r["CREATED_BY"] != user or r["STATUS"] not in ("DRAFT", "RETURNED"):
            raise ValueError("Only the maker changes a draft or returned request.")
        conn.execute(text(f"DELETE FROM [{LINE}] WHERE REQ_ID = :r AND ST_CD = :s AND MAJ_CAT = :m"),
                     {"r": req_id, "s": _skey(st), "m": _skey(mc)})
        _touch(conn, req_id)
        return request_detail(conn, req_id)


def rebase(engine, user: str, req_id: int) -> Dict[str, Any]:
    """Make a draft / returned request start from today's live plans again: WAS and the
    signature follow the live table, the maker's new values stay (a value the live plan
    gained since is added at 0)."""
    with engine.begin() as conn:
        ensure_tables(conn)
        r = _req(conn, req_id, lock=True)
        if r["CREATED_BY"] != user or r["STATUS"] not in ("DRAFT", "RETURNED"):
            raise ValueError("Only the maker updates a draft or returned request.")
        g = grid(conn, r["GRID"])
        per = _lines_by_plan(conn, req_id)
        details = _plan_details(conn, req_id)
        conn.execute(text(f"DELETE FROM [{LINE}] WHERE REQ_ID = :r"), {"r": req_id})
        if per:
            _put_plans(conn, req_id, g, {k: {v: x["NEW"] for v, x in vals.items()} for k, vals in per.items()}, details)
        _touch(conn, req_id)
        return request_detail(conn, req_id)


# ── dated changes ────────────────────────────────────────────────────────────
def _date(v):
    """A date from 'YYYY-MM-DD' / date / datetime (None stays None)."""
    from datetime import date, datetime
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"'{v}' is not a date (YYYY-MM-DD).")


def _open_periods(conn, grid_name: str, keys: Iterable[Tuple[str, str]], exclude_req: Optional[int] = None):
    """Open (PENDING / ACTIVE) dated changes on these plans: {(ST_CD, MAJ_CAT): [period]}."""
    keys = set(keys)
    if not keys or not _exists(conn, PERIOD):
        return {}
    out: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    mcs = sorted({m for _, m in keys})
    for part in _chunks(mcs, 500):
        for p in conn.execute(text(f"""SELECT ID, REQ_ID, ST_CD, MAJ_CAT, VALID_FROM, VALID_TO, STATUS FROM [{PERIOD}]
            WHERE GRID = :g AND STATUS IN ('PENDING', 'ACTIVE') AND MAJ_CAT IN ({', '.join(f':m{i}' for i in range(len(part)))})"""),
                {"g": grid_name, **{f"m{i}": m for i, m in enumerate(part)}}).mappings():
            k = (p["ST_CD"], p["MAJ_CAT"])
            if k in keys and p["REQ_ID"] != exclude_req:
                out.setdefault(k, []).append(dict(p))
    return out


def _check_periods(conn, grid_name: str, keys, kind: str, vf, vt, exclude_req: Optional[int] = None) -> None:
    """A change for good is refused on a plan whose dated change is running; dated changes
    on one plan never overlap."""
    bad = []
    for (s, m), ps in _open_periods(conn, grid_name, keys, exclude_req).items():
        for p in ps:
            until = p["VALID_TO"].isoformat() if p["VALID_TO"] else "no end"
            if kind == PERMANENT and p["STATUS"] == "ACTIVE":
                bad.append(f"{s} · {m}: dated change REQ-{p['REQ_ID']} runs until {until} — end it first")
            elif kind == DATED:
                p_to, n_to = p["VALID_TO"], vt
                if (n_to is None or p["VALID_FROM"] <= n_to) and (p_to is None or vf <= p_to):
                    bad.append(f"{s} · {m}: overlaps dated change REQ-{p['REQ_ID']} "
                               f"({p['VALID_FROM'].isoformat()} → {until})")
    if bad:
        raise ValueError(f"{len(bad)} plan(s) clash with dated changes: " + " | ".join(bad[:5]))


def _route(conn, g: Dict[str, Any], stats: Dict[str, Any], plans: Iterable[Tuple[str, str]], user: str,
           mobile: str = "", roles: Iterable[str] = ()) -> Dict[str, Any]:
    """How this change is approved now (Settings › Approvals, services/approvals/flow.py): the first
    CONT% Plan row whose grid and condition hold picks an approval set and an engine. {DIRECT: who,
    NOTE?} for a change written at once (an admin, the set's top-level approver, a No approval row),
    else {ENTRIES} = the LEVELS the request waits on. Refused (ValueError) with what to do."""
    from app.services.approvals import flow
    from app.services.approvals.registry import get
    facts = {"SCOPE": g["GRID"], "HAS_CO": bool(stats["HAS_CO"]), "STORES": int(stats["STORES"]),
             "MAX_MOVE": float(stats["MAX_MOVE"]), "PLANS": int(stats["PLANS"]), "MAJ_CATS": int(stats["MAJ_CATS"])}
    return flow.route(conn, get("CONT_PLAN"), facts, list(plans), user, mobile, roles)


def _req_plans(conn, req_id: int) -> List[Tuple[str, str]]:
    return [(s, m) for s, m in conn.execute(text(f"SELECT DISTINCT ST_CD, MAJ_CAT FROM [{LINE}] WHERE REQ_ID = :r"),
                                            {"r": req_id}).fetchall()]


def _person_of(user: str, mobile: str = "") -> Optional[Dict[str, Any]]:
    from app.services import cont_plan_people as cpp
    found = cpp.people([mobile] if mobile else [], [] if mobile else [user])
    key = cpp.mobile_key(mobile)
    return found.get(key) if key else next((p for p in found.values() if p["USERNAME"].lower() == str(user).strip().lower()), None)


def _level_progress(conn, r: Dict[str, Any], lvl: Dict[str, Any], plans: List[Tuple[str, str]],
                    level: Optional[int] = None) -> Tuple[Dict[str, Dict[str, Any]], set]:
    """({key: person} who approved the waiting entry of this submission — for a pool or an every-level
    entry every approval of it (level given: only those logged at that level) — and the plans their
    parts hold)."""
    from app.services import cont_plan_people as cpp
    if (lvl.get("POOL") or lvl.get("ALL")) and level is None:
        rows = conn.execute(text(f"SELECT BY_USER, BY_MOBILE FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'APPROVE' "
                                 f"AND AT >= :since"), {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).fetchall()
    else:
        rows = conn.execute(text(f"SELECT BY_USER, BY_MOBILE FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'APPROVE' "
                                 f"AND LEVEL = :l AND AT >= :since"),
                            {"r": r["REQ_ID"], "l": int(level if level is not None else lvl["LEVEL"]),
                             "since": r["SUBMITTED_AT"]}).fetchall()
    if not rows:
        return {}, set()
    found = cpp.people([m for _, m in rows if m], [u for u, m in rows if not m])
    held: set = set()
    for p in found.values():
        held |= set(cpp.part(p, plans))
    return found, held


def _approvals(conn, r: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Optional[int]]]:
    """[(person, level logged)] of every approval of this submission (the engines judge what is left)."""
    from app.services import cont_plan_people as cpp
    rows = conn.execute(text(f"SELECT BY_USER, BY_MOBILE, LEVEL FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'APPROVE' "
                             f"AND AT >= :since ORDER BY AT, ID"), {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).fetchall()
    if not rows:
        return []
    found = cpp.people([m for _, m, _ in rows if m], [u for u, m, _ in rows if not m])
    out = []
    for u, m, lv in rows:
        p = found.get(cpp.mobile_key(m)) if m else next((x for x in found.values()
                                                          if x["USERNAME"].lower() == str(u).strip().lower()), None)
        if p:
            out.append((p, lv))
    return out


def _left(conn, r: Dict[str, Any], lvl: Dict[str, Any], plans: List[Tuple[str, str]]) -> Dict[str, list]:
    """What the waiting entry still waits for after the approvals so far: {ITEMS: plans, LEVELS: levels}."""
    from app.services.approvals import engines
    from app.services.approvals.registry import get
    return engines.left(lvl, _approvals(conn, r), engines.Ctx(get("CONT_PLAN"), plans))


def _my_level(lvl: Dict[str, Any], user: str, mobile: str = "") -> Optional[int]:
    from app.services.cont_plan_people import mobile_key
    me = next((a for a in lvl.get("APPROVERS") or [] if (mobile and a["MOBILE"] == mobile_key(mobile))
               or a["USERNAME"].lower() == str(user).strip().lower()), None)
    return int(me["LEVEL"]) if me and me.get("LEVEL") is not None else None


def submit(engine, user: str, name: Optional[str], req_id: int, remarks: str, kind: str = PERMANENT,
           valid_from=None, valid_to=None, mobile: str = "", roles: Iterable[str] = (),
           direct: Optional[Tuple[str, str]] = None) -> Dict[str, Any]:
    """Park a draft (or a returned request) for approval: every plan re-checked for 100%,
    who approves worked out now (_route: Settings › Approvals — the row, its set and engine, the
    maker's own level skipped, each entry with the employees who can approve it). kind DATED: the new plans hold from
    valid_from (today or later) to valid_to (none = they stay), then the old plans come back.
    direct = (who, note): written at once without asking the approvals — only the Snowflake auto run of a
    link an admin set to 'Apply without approval' (cont_plan_sf) passes it; the log and history say so."""
    from app.services import cont_plan_people as cpp
    if not mobile:                                      # the maker's mobile names them in the levels
        mobile = next(iter(cpp.people(usernames=[user]).values()), {}).get("MOBILE", "")
    remarks = str(remarks or "").strip()
    if not remarks:
        raise ValueError("Remarks are required: say why the plan changes.")
    kind = str(kind or PERMANENT).upper()
    if kind not in (PERMANENT, DATED):
        raise ValueError("Kind must be PERMANENT or DATED.")
    vf, vt = (_date(valid_from), _date(valid_to)) if kind == DATED else (None, None)
    if kind == DATED:
        if not vf:
            raise ValueError("A dated change needs a From date.")
        if vf < now_ist().date():
            raise ValueError("The From date cannot be in the past.")
        if vt and vt < vf:
            raise ValueError("The To date is before the From date.")
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if r["CREATED_BY"] != user or r["STATUS"] not in ("DRAFT", "RETURNED"):
            raise ValueError("Only the maker submits a draft or returned request.")
        g = grid(conn, r["GRID"])
        per = _lines_by_plan(conn, req_id)
        if not per:
            raise ValueError("The request has no plans.")
        bad = [f"{s} · {m}: " + "; ".join(e) for (s, m), vals in per.items()
               if (e := check_plan({v: x["NEW"] for v, x in vals.items()}, g["SIZE"]))]
        if bad:
            raise ValueError("Not 100%: " + " | ".join(bad[:5]))
        _check_periods(conn, g["GRID"], per.keys(), kind, vf, vt, req_id)
        stats = _touch(conn, req_id)
        rt = ({"DIRECT": direct[0], "NOTE": direct[1]} if direct else
              _route(conn, g, stats, per.keys(), user, mobile, roles))
        if rt.get("DIRECT"):                            # an admin / the set's top-level approver / a No approval row
            out, applied, events = _apply_direct(conn, r, user, name, remarks, kind, vf, vt, mobile, rt["DIRECT"],
                                                 rt.get("NOTE"))
        else:
            out = _park(conn, r, rt["ENTRIES"], user, name, remarks, kind, vf, vt, mobile)
            applied, events = None, [{"EVENT": "SUBMIT", "REQ_ID": req_id, "BY": name or user}]
    if applied and applied.get("values"):
        _forget(applied["grid"])
        _refresh_merge(engine, applied["table"])
    _notify(engine, events)
    return out


def _park(conn, r: Dict[str, Any], entries: List[Dict[str, Any]], user: str, name: Optional[str], remarks: str,
          kind: str, vf, vt, mobile: str) -> Dict[str, Any]:
    """Park a request for the approvers its route found (submit's usual way)."""
    req_id = r["REQ_ID"]
    at = now_ist()
    conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'PARKED', REMARKS = :rm, LEVELS = :lv, LEVEL_DONE = 0,
        KIND = :k, VALID_FROM = :vf, VALID_TO = :vt, SUBMITTED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"""),
                 {"rm": remarks[:1000], "lv": json.dumps(entries), "k": kind, "vf": vf, "vt": vt, "at": at, "r": req_id})
    _log(conn, req_id, "SUBMIT", user, name, comment=remarks[:1000], mobile=mobile)
    return request_detail(conn, req_id)


def _apply_direct(conn, r: Dict[str, Any], user: str, name: Optional[str], remarks: str, kind: str, vf, vt,
                  mobile: str, who: str, note: Optional[str] = None) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """(request, applied, events) of a request that needs no approval — made by `who` (an admin, or
    the top-level approver; note = a No approval row's own words): submitted and applied (a dated one
    scheduled) in the caller's transaction; the log and history say so; submit rebuilds the MERGE
    table and mails the maker after the commit."""
    at = now_ist()
    conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'PARKED', REMARKS = :rm, LEVELS = '[]', LEVEL_DONE = 0, KIND = :k,
        VALID_FROM = :vf, VALID_TO = :vt, SUBMITTED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"""),
                 {"rm": remarks[:1000], "k": kind, "vf": vf, "vt": vt, "at": at, "r": r["REQ_ID"]})
    _log(conn, r["REQ_ID"], "SUBMIT", user, name, comment=remarks[:1000], mobile=mobile)
    _log(conn, r["REQ_ID"], "NO_APPROVAL", user, name, comment=(note or f"made by {who} — no approval needed")[:1000],
         mobile=mobile)
    rr = _req(conn, r["REQ_ID"])
    applied = _schedule(conn, rr, user, name) if kind == DATED else _apply_permanent(conn, rr, user, name)
    base = {"REQ_ID": r["REQ_ID"], "BY": name or user, "COMMENT": note or f"no approval needed (made by {who})", "DIRECT": who,
            "NOTE": note}
    events = [{**base, "EVENT": "SCHEDULED" if kind == DATED else "APPLY", "INFO": applied}]
    if applied.get("started"):
        events.append({**base, "EVENT": "PERIOD_START", "INFO": applied})
    return {**request_detail(conn, r["REQ_ID"]), "applied": applied, "DIRECT": who, "DIRECT_NOTE": note}, applied, events


def withdraw(engine, user: str, name: Optional[str], req_id: int) -> Dict[str, Any]:
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if r["CREATED_BY"] != user or r["STATUS"] not in OPEN:
            raise ValueError("Only the maker withdraws an open request.")
        conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'WITHDRAWN', DECIDED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"),
                     {"at": now_ist(), "r": req_id})
        _log(conn, req_id, "WITHDRAW", user, name)
        out = request_detail(conn, req_id)
    if r["STATUS"] == "PARKED":                      # approvers were waiting on it
        _notify(engine, [{"EVENT": "WITHDRAW", "REQ_ID": req_id, "BY": name or user, "LEVEL": next_level(r)}])
    return out


def next_level(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    lv = json.loads(r["LEVELS"] or "[]")
    return lv[r["LEVEL_DONE"]] if r["STATUS"] == "PARKED" and r["LEVEL_DONE"] < len(lv) else None


def may_decide(conn, r: Dict[str, Any], user: str, roles: Iterable[str], mobile: str = "") -> Tuple[bool, str]:
    """(can, why not) for the next level of a parked request: one of the level's named
    employees (by mobile, or user name), not the maker, not someone who approved a level of it
    already, whose data scope holds plans of it that no approval of this level holds yet (their
    part). ADMIN / SUPER_ADMIN are approvers of every level by default: any level, every plan, and
    each level of the same request (the one-level-each rule is not theirs). The page's Approve
    right is checked by the caller."""
    from app.services import cont_plan_people as cpp
    lvl = next_level(r)
    if not lvl:
        return False, "The request is not waiting for approval."
    if r["CREATED_BY"] == user:
        return False, "You made this request — someone else approves it."
    if cpp.is_admin(roles):
        return True, ""
    done = conn.execute(text(f"SELECT BY_USER, BY_MOBILE, LEVEL FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'APPROVE' "
                             f"AND AT >= :since"), {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).fetchall()
    mine_done = [lv for u, m, lv in done if u == user or (mobile and m and m == cpp.mobile_key(mobile))]
    if mine_done and (lvl.get("POOL") or lvl.get("ALL")):
        rest = ", ".join(f"{a['LABEL']} ({a.get('PART') or 'every plan'})" for a in lvl.get("APPROVERS") or []
                         if a["USERNAME"] != user and a["MOBILE"] != cpp.mobile_key(mobile))
        return False, f"You approved your part — the rest waits for {rest or 'the other approvers'}."
    if mine_done:
        if int(mine_done[-1] or 0) == int(lvl["LEVEL"]):
            rest = ", ".join(f"{a['LABEL']} ({a.get('PART') or 'every plan'})" for a in lvl.get("APPROVERS") or []
                             if a["USERNAME"] != user and a["MOBILE"] != cpp.mobile_key(mobile))
            return False, f"You approved your part of level {lvl['LEVEL']} — the rest waits for {rest or 'the other approvers'}."
        return False, "You already approved a level of this request — the next level is someone else."
    if not can_approve_level(lvl, user, roles, mobile):
        who = ", ".join(a["LABEL"] for a in lvl.get("APPROVERS") or []) or ", ".join(lvl.get("USERS", []) + lvl.get("ROLES", [])) \
            or "anyone with Approve"
        if lvl.get("POOL"):
            return False, f"This request is approved by one of: {who} (or an admin)."
        if lvl.get("ALL"):
            return False, f"This request is approved by every level: {who} (or an admin)."
        return False, f"Level {lvl['LEVEL']} ({lvl['NAME']}) is approved by {who}."
    plans = _req_plans(conn, r["REQ_ID"])
    mine = set(cpp.part(_person_of(user, mobile), plans))
    if not mine:
        return False, f"Your data scope holds no plan of this request — it is approved by others."
    who, held = _level_progress(conn, r, lvl, plans, _my_level(lvl, user, mobile) if lvl.get("ALL") else None)
    if mine <= held:
        by = ", ".join(cpp.label(p) for p in who.values()) or "another approver"
        return False, f"Your part is approved already by {by} — nothing to do."
    return True, ""


def decide(engine, user: str, name: Optional[str], roles: Iterable[str], req_id: int, action: str,
           comment: str = "", mobile: str = "") -> Dict[str, Any]:
    """APPROVE the waiting entry (the last one writes a change for good, or schedules a dated
    one), RETURN it to the maker or REJECT it. Return / reject need a comment. An approver
    approves their part (the plans in their data scope); the entry's engine says what is still
    left (plans of a pool or a level, levels of an every-level entry) — until nothing is, the
    request waits at it (event APPROVE_PART). An admin's approval writes a request routed by
    Settings › Approvals at once (older requests: it clears the waiting level)."""
    from app.services import cont_plan_people as cpp
    action = str(action or "").upper()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValueError("Action must be APPROVE, RETURN or REJECT.")
    comment = str(comment or "").strip()
    if action != "APPROVE" and not comment:
        raise ValueError("Say why in the comment.")
    events = []
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        ok, why = may_decide(conn, r, user, roles, mobile)
        if not ok:
            raise PermissionError(why)
        lvl = next_level(r)
        now = now_ist()
        plans = _req_plans(conn, req_id)
        mine = plans if cpp.is_admin(roles) else cpp.part(_person_of(user, mobile), plans)
        if action == "APPROVE" and len(mine) < len(plans):     # a part: the log says which
            comment = f"part: {cpp.part_text(mine)}" + (f" — {comment}" if comment else "")
        if action == "RETURN":
            conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'RETURNED', LEVEL_DONE = 0, UPDATED_AT = :at WHERE REQ_ID = :r"),
                         {"at": now, "r": req_id})
        elif action == "REJECT":
            conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'REJECTED', DECIDED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"),
                         {"at": now, "r": req_id})
        me = next((a for a in lvl.get("APPROVERS") or [] if a["MOBILE"] == cpp.mobile_key(mobile)
                   or a["USERNAME"].lower() == str(user).strip().lower()), None)
        at_level = (me or {}).get("LEVEL") if (lvl.get("POOL") or lvl.get("ALL")) else lvl["LEVEL"]
        _log(conn, req_id, action, user, name, at_level, comment or None, mobile)
        applied = None
        by_label = f"{name or user} ({cpp.mobile_key(mobile)})" if mobile else (name or user)
        base = {"REQ_ID": req_id, "BY": name or user, "BY_LABEL": by_label, "LEVEL": lvl, "COMMENT": comment or None,
                "AT_LEVEL": (f"Level {at_level} — {me['LEVEL_NAME']}" if me and me.get("LEVEL_NAME")
                             else "Admin" if cpp.is_admin(roles) else (f"Level {at_level}" if at_level else None))}
        admin = cpp.is_admin(roles)
        left = _left(conn, r, lvl, plans) if action == "APPROVE" and not admin else {"ITEMS": [], "LEVELS": []}
        if left["ITEMS"] or left["LEVELS"]:                 # other parts / levels of this entry still to approve
            conn.execute(text(f"UPDATE [{REQ}] SET UPDATED_AT = :at WHERE REQ_ID = :r"), {"at": now, "r": req_id})
            events.append({**base, "EVENT": "APPROVE_PART", "INFO": {
                "left": len(left["ITEMS"]), "part": cpp.part_text(mine),
                "levels": [f"level {x['LEVEL']} ({x['NAME']})" for x in left["LEVELS"]]}})
        elif action == "APPROVE":
            done = len(json.loads(r["LEVELS"] or "[]")) if admin and lvl.get("ENGINE") else r["LEVEL_DONE"] + 1
            conn.execute(text(f"UPDATE [{REQ}] SET LEVEL_DONE = :d, UPDATED_AT = :at WHERE REQ_ID = :r"),
                         {"d": done, "at": now, "r": req_id})
            if done >= len(json.loads(r["LEVELS"] or "[]")):
                rr = {**r, "LEVEL_DONE": done}
                applied = _schedule(conn, rr, user, name) if r["KIND"] == DATED else _apply_permanent(conn, rr, user, name)
                events.append({**base, "EVENT": "SCHEDULED" if r["KIND"] == DATED else "APPLY", "INFO": applied})
                if applied.get("started"):
                    events.append({**base, "EVENT": "PERIOD_START", "INFO": applied})
            else:
                events.append({**base, "EVENT": "APPROVE"})
        else:
            events.append({**base, "EVENT": action})
        out = request_detail(conn, req_id)
    if applied and applied.get("values"):
        _forget(applied["grid"])
        _refresh_merge(engine, applied["table"])
    if applied:
        out["applied"] = applied
    _notify(engine, events)
    return out


DECIDED_TEXT = {"APPROVE": "Approved", "APPLY": "Approved", "SCHEDULE": "Approved", "RETURN": "Returned",
                "REJECT": "Rejected", "WITHDRAW": "Withdrawn", "NO_APPROVAL": "Written without approval"}


def decided(conn, r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Who decided a request that no longer waits (or the last approval of one that does): {ACTION,
    TEXT 'Approved by Suresh (98…) — Level 2 Planning head', BY, AT, COMMENT}; None for a draft."""
    if not _exists(conn, LOG) or not r.get("SUBMITTED_AT"):
        return None
    bym = "BY_MOBILE" if "BY_MOBILE" in _cols(conn, LOG) else "NULL AS BY_MOBILE"
    rows = conn.execute(text(f"""SELECT ACTION, LEVEL, BY_USER, BY_NAME, {bym}, AT, COMMENT FROM [{LOG}]
        WHERE REQ_ID = :r AND AT >= :since AND ACTION IN ('APPROVE', 'RETURN', 'REJECT', 'WITHDRAW', 'NO_APPROVAL')
        ORDER BY AT, ID"""), {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).mappings().all()
    if not rows:
        return None
    last = rows[-1]
    if last["ACTION"] == "APPROVE":                  # every approval of this submission (parts by scope)
        approvals = [x for x in rows if x["ACTION"] == "APPROVE"]
        by = ", ".join(f"{x['BY_NAME'] or x['BY_USER']}" + (f" ({x['BY_MOBILE']})" if x["BY_MOBILE"] else "")
                       + (f" — level {x['LEVEL']}" if x["LEVEL"] else "") for x in approvals)
    else:
        by = f"{last['BY_NAME'] or last['BY_USER']}" + (f" ({last['BY_MOBILE']})" if last["BY_MOBILE"] else "")
    word = DECIDED_TEXT[last["ACTION"]]
    text_ = (f"{word} — {str(last['COMMENT']).split(' — ')[0]}" if last["ACTION"] == "NO_APPROVAL"
             else f"{word} by {by}")
    return {"ACTION": last["ACTION"], "TEXT": text_, "BY": by, "AT": _at(last["AT"]), "COMMENT": last["COMMENT"]}


def _lines_by_plan(conn, req_id: int, mc: Optional[str] = None,
                   show: bool = False) -> Dict[Tuple[str, str], Dict[str, Dict[str, Any]]]:
    """{(ST_CD, MAJ_CAT): {VALUE: {OLD, NEW, SIG}}} of a request (mc: only that MAJ_CAT's plans). show = a read for the
    window, WITH (NOLOCK): a monthly-plan run writing its new request (1.8 M lines) held page locks, and the window's
    read of another request queued behind it (2026-12-14, live); the apply reads keep their locks."""
    per: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    where, p = "REQ_ID = :r", {"r": req_id}
    if mc is not None:
        where, p["m"] = where + " AND MAJ_CAT = :m", _skey(mc)
    for s, m, v, o, n, sig in conn.execute(text(f"SELECT ST_CD, MAJ_CAT, VALUE, OLD_CONT, NEW_CONT, BASE_SIG FROM [{LINE}]"
                                                f"{' WITH (NOLOCK)' if show else ''} WHERE {where} ORDER BY MAJ_CAT, ST_CD, VALUE"),
                                           p).fetchall():
        per.setdefault((s, m), {})[v] = {"OLD": o, "NEW": float(n), "SIG": sig}
    return per


# a line that changes its value: new in the plan, or moved by at least 0.00005 points (what a mail's table lists)
_CHANGES = "OLD_CONT IS NULL OR ABS(CAST(NEW_CONT AS FLOAT) - CAST(OLD_CONT AS FLOAT)) * 100 >= 0.00005"


def _plan_keys(conn, req_id: int) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """{(ST_CD, MAJ_CAT): {VALUES, CHANGED (values that change), MOVE (points), SIG}} of a request's plans in one
    grouped read — what a big request's window, mails, data scope and out-of-date check need, without its value
    lines (REQ-29: 4.7 L, 2026-12-14). Read WITH (NOLOCK), as the window's reads (_lines_by_plan show)."""
    return {(s, m): {"VALUES": int(n), "CHANGED": int(ch or 0), "MOVE": round(float(mv or 0) * 100, 2), "SIG": sig}
            for s, m, n, ch, mv, sig in conn.execute(text(
                f"SELECT ST_CD, MAJ_CAT, COUNT(*), SUM(CASE WHEN {_CHANGES} THEN 1 ELSE 0 END), "
                f"MAX(ABS(CAST(NEW_CONT AS FLOAT) - ISNULL(CAST(OLD_CONT AS FLOAT), 0))), "
                f"MAX(BASE_SIG) FROM [{LINE}] WITH (NOLOCK) WHERE REQ_ID = :r GROUP BY ST_CD, MAJ_CAT ORDER BY MAJ_CAT, ST_CD"),
                {"r": req_id}).fetchall()}


def line_count(conn, req_id: int) -> int:
    """The value lines of a request — whether its mails are big work (cont_plan_notify.CHILD_MIN_LINES)."""
    return int(conn.execute(text(f"SELECT COUNT(*) FROM [{LINE}] WITH (NOLOCK) WHERE REQ_ID = :r"), {"r": req_id}).scalar() or 0)


def _of_plans(keys: Optional[Iterable[Tuple[str, str]]]) -> Tuple[str, Dict[str, Any]]:
    """(SQL, parameters) that narrow a read of the lines to the stores and the MAJ_CATs of these plans (None = every
    plan). The pairs themselves are checked by the caller: a store × MAJ_CAT here need not be one of the plans."""
    sql, p = "", {}
    for col, vals in (("ST_CD", {s for s, _ in keys or ()}), ("MAJ_CAT", {m for _, m in keys or ()})):
        if vals and len(vals) <= 900:                   # SQL Server takes 2,100 parameters a statement
            names = {f"{col[0].lower()}{i}": v for i, v in enumerate(sorted(vals))}
            sql += f" AND {col} IN ({', '.join(':' + n for n in names)})"
            p.update(names)
    return sql, p


def top_changes(conn, req_id: int, n: int, keys: Optional[Iterable[Tuple[str, str]]] = None) -> List[Dict[str, Any]]:
    """The n biggest moves of a request (keys: of these plans only), biggest first, without reading its other lines
    into memory: {ST_CD, MAJ_CAT, VALUE, WAS, NEW, CHANGE} in % / points, as cont_plan_notify.compare_rows."""
    want = None if keys is None else set(keys)
    if want is not None and not want:
        return []
    more, p = _of_plans(want)
    out: List[Dict[str, Any]] = []
    res = conn.execute(text(
        f"SELECT {'TOP (:n) ' if want is None else ''}ST_CD, MAJ_CAT, VALUE, OLD_CONT, NEW_CONT FROM [{LINE}] WITH (NOLOCK) "
        f"WHERE REQ_ID = :r AND ({_CHANGES}){more} "
        f"ORDER BY ABS(CAST(NEW_CONT AS FLOAT) - ISNULL(CAST(OLD_CONT AS FLOAT), 0)) DESC, MAJ_CAT, ST_CD, VALUE"),
        {"r": req_id, **p, **({"n": int(n)} if want is None else {})})
    try:
        while len(out) < n and (rows := res.fetchmany(2000)):
            out += [{"ST_CD": s, "MAJ_CAT": m, "VALUE": v, "WAS": None if o is None else round(float(o) * 100, 4),
                     "NEW": round(float(w or 0) * 100, 4), "CHANGE": round((float(w or 0) - float(o or 0)) * 100, 4)}
                    for s, m, v, o, w in rows if want is None or (s, m) in want]
    finally:
        res.close()
    return out[:n]


def plans_of(conn, req_id: int, keys: Iterable[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """These plans of a request as request_detail draws them — the part of a big request an Excel is made of."""
    r = _req(conn, req_id)
    g = grid(conn, r["GRID"])
    want = set(keys)
    more, p = _of_plans(want)
    per: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    for s, m, v, o, n, sig in fetch_rows(conn, f"SELECT ST_CD, MAJ_CAT, VALUE, OLD_CONT, NEW_CONT, BASE_SIG FROM [{LINE}] "
                                               f"WITH (NOLOCK) WHERE REQ_ID = :r{more} ORDER BY MAJ_CAT, ST_CD, VALUE",
                                         {"r": req_id, **p}):
        if (s, m) in want:
            per.setdefault((s, m), {})[v] = {"OLD": o, "NEW": float(n), "SIG": sig}
    return _plans_out(r, g, per, _live_of(conn, g, per))


def _live_of(conn, g: Dict[str, Any], keys: Iterable[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, float]]:
    """{(ST_CD, MAJ_CAT): live plan} of these plans — one read of the plan table over more than BULK_MCS MAJ_CATs
    (live_many), else one per MAJ_CAT (REQ-29 read the table once per MAJ_CAT, 257 times, to open; 2026-12-14)."""
    by_mc: Dict[str, List[str]] = {}
    for s, m in keys:
        by_mc.setdefault(m, []).append(s)
    many = live_many(conn, g, by_mc) if len(by_mc) > BULK_MCS else None
    out: Dict[Tuple[str, str], Dict[str, float]] = {}
    for mc, sts in by_mc.items():
        lp = many.get(_skey(mc), {}) if many is not None else live_plans(conn, g, mc, sts)
        for s in sts:
            out[(s, mc)] = lp.get(s, {})
    return out


def _cont_out(c: float, kind: str):
    """CONT as the plan table keeps it (RNG_SEG keeps text: '0.6', '1', '0')."""
    if kind in ("nvarchar", "varchar", "nchar", "char"):
        s = f"{round(c, 6):.6f}".rstrip("0").rstrip(".")
        return s or "0"
    return round(c, 6)


def _lock_live(conn, g: Dict[str, Any], keys: Iterable[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, float]]:
    out: Dict[Tuple[str, str], Dict[str, float]] = {}
    by_mc: Dict[str, List[str]] = {}
    for s, m in keys:
        by_mc.setdefault(m, []).append(s)
    many = live_many(conn, g, by_mc, lock=True) if len(by_mc) > BULK_MCS else None
    for mc, sts in sorted(by_mc.items()):
        lp = many[mc] if many is not None else live_plans(conn, g, mc, sts, lock=True)
        for s in sts:
            out[(s, mc)] = lp.get(s, {})
    return out


def _write(conn, g: Dict[str, Any], writes: Dict[Tuple[str, str], Dict[str, float]],
           live: Dict[Tuple[str, str], Dict[str, float]], hist: Dict[str, Any], event: str,
           details: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None) -> int:
    """Write plans to the plan table in one go: the changed values into a #temp table, then one
    UPDATE for the values the table has and one INSERT for those it lacks, and one history row
    per changed value. ST_NM / SUB_DIV: a table-layout file's own (details) where it gave them;
    else ARS fills a new row (and a blank one on a changed row) — ST_NM from the store master,
    else the store's own rows; SUB_DIV from the MAJ_CAT's rows; UPLOAD_DATETIME = now."""
    cols = _cols(conn, g["TABLE"])
    vc, table = g["VALUE_COL"], g["TABLE"]
    details = details or {}
    now = now_ist()
    rows: List[Tuple[str, str, str, float, Optional[float]]] = []
    for (s, mc), vals in writes.items():
        have = live.get((s, mc), {})
        for v, new in vals.items():
            old = have.get(v)
            if old is not None and abs(old - new) < 1e-9:
                continue
            rows.append((s, mc, v, new, old))
    if not rows:
        return 0
    stores = _stores(conn)
    nm = {s: (CO if s == CO else stores.get(s, {}).get("ST_NM")) for s in {r[0] for r in rows}}
    missing = sorted(s for s, n in nm.items() if not n)
    if missing and "ST_NM" in cols:                     # a store not in the master: the name its own rows carry
        for part in _chunks(missing, 500):
            nm.update({s: n for s, n in conn.execute(text(
                f"SELECT UPPER(LTRIM(RTRIM(ST_CD))), MAX(ST_NM) FROM [{table}] WITH (NOLOCK) WHERE UPPER(LTRIM(RTRIM(ST_CD))) IN "
                f"({', '.join(f':s{i}' for i in range(len(part)))}) GROUP BY UPPER(LTRIM(RTRIM(ST_CD)))"),
                {f"s{i}": s for i, s in enumerate(part)}).fetchall() if n})
    sub: Dict[str, Any] = {}
    if "SUB_DIV" in cols:
        for part in _chunks(sorted({r[1] for r in rows}), 500):
            sub.update({_skey(m): d for m, d in conn.execute(text(
                f"SELECT UPPER(LTRIM(RTRIM(MAJ_CAT))), MAX(SUB_DIV) FROM [{table}] WITH (NOLOCK) WHERE UPPER(LTRIM(RTRIM(MAJ_CAT))) IN "
                f"({', '.join(f':m{i}' for i in range(len(part)))}) GROUP BY UPPER(LTRIM(RTRIM(MAJ_CAT)))"),
                {f"m{i}": m for i, m in enumerate(part)}).fetchall()})
    conn.execute(text("IF OBJECT_ID('tempdb..#cpw') IS NOT NULL DROP TABLE #cpw"))
    conn.execute(text("""CREATE TABLE #cpw (ST_CD NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,
        MAJ_CAT NVARCHAR(100) COLLATE DATABASE_DEFAULT NOT NULL, VK NVARCHAR(200) COLLATE DATABASE_DEFAULT NOT NULL,
        VV NVARCHAR(200) COLLATE DATABASE_DEFAULT NULL, CF FLOAT NOT NULL, CS NVARCHAR(40) COLLATE DATABASE_DEFAULT NOT NULL,
        OLD FLOAT NULL, NM NVARCHAR(200) COLLATE DATABASE_DEFAULT NULL, SD NVARCHAR(100) COLLATE DATABASE_DEFAULT NULL,
        FNM NVARCHAR(200) COLLATE DATABASE_DEFAULT NULL, FSD NVARCHAR(100) COLLATE DATABASE_DEFAULT NULL)"""))
    params = [{"s": s, "m": mc, "vk": v, "vv": None if v == "(BLANK)" else v, "cf": round(new, 6),
               "cs": _cont_out(new, "nvarchar"), "o": old, "nm": nm.get(s), "sd": sub.get(mc),
               "fnm": (details.get((s, mc)) or {}).get("ST_NM"), "fsd": (details.get((s, mc)) or {}).get("SUB_DIV")}
              for s, mc, v, new, old in rows]
    for part in _chunks(params, 5000):
        conn.execute(text("INSERT INTO #cpw (ST_CD, MAJ_CAT, VK, VV, CF, CS, OLD, NM, SD, FNM, FSD) "
                          "VALUES (:s, :m, :vk, :vv, :cf, :cs, :o, :nm, :sd, :fnm, :fsd)"), part)
    cont = "w.CS" if g["CONT_TYPE"] in ("nvarchar", "varchar", "nchar", "char") else "w.CF"
    on = (f"UPPER(LTRIM(RTRIM(t.ST_CD))) = w.ST_CD AND UPPER(LTRIM(RTRIM(t.MAJ_CAT))) = w.MAJ_CAT "
          f"AND UPPER(ISNULL(NULLIF(LTRIM(RTRIM(CAST(t.[{vc}] AS NVARCHAR(200)))), ''), '(BLANK)')) = w.VK")
    sets = [f"CONT = {cont}"]
    if "UPLOAD_DATETIME" in cols:
        sets.append(f"[{cols['UPLOAD_DATETIME'][0]}] = :at")
    if "ST_NM" in cols:                                 # the file's name, else fill a blank one
        sets.append(f"[{cols['ST_NM'][0]}] = COALESCE(w.FNM, NULLIF(LTRIM(RTRIM(t.[{cols['ST_NM'][0]}])), ''), w.NM)")
    if "SUB_DIV" in cols:
        sets.append(f"[{cols['SUB_DIV'][0]}] = COALESCE(w.FSD, NULLIF(LTRIM(RTRIM(t.[{cols['SUB_DIV'][0]}])), ''), w.SD)")
    conn.execute(text(f"UPDATE t SET {', '.join(sets)} FROM [{table}] t JOIN #cpw w ON {on} WHERE w.OLD IS NOT NULL"),
                 {"at": now})
    ins = [c for c in ("ST_NM", "SUB_DIV", "UPLOAD_DATETIME") if c in cols]
    src = {"ST_NM": "COALESCE(w.FNM, w.NM)", "SUB_DIV": "COALESCE(w.FSD, w.SD)", "UPLOAD_DATETIME": ":at"}
    conn.execute(text(f"INSERT INTO [{table}] ({', '.join(['ST_CD', 'MAJ_CAT', f'[{vc}]', 'CONT'] + [f'[{cols[c][0]}]' for c in ins])}) "
                      f"SELECT {', '.join(['w.ST_CD', 'w.MAJ_CAT', 'w.VV', cont] + [src[c] for c in ins])} "
                      f"FROM #cpw w WHERE w.OLD IS NULL"), {"at": now})
    conn.execute(text(f"""INSERT INTO [{HIST}] (REQ_ID, GRID, PLAN_TABLE, ST_CD, MAJ_CAT, VALUE, FROM_CONT, TO_CONT,
        EVENT, MADE_BY, APPROVED_BY, AT, REMARKS)
        SELECT :r, :g, :t, w.ST_CD, w.MAJ_CAT, w.VK, w.OLD, w.CF, :e, :mb, :ab, :at, :rm FROM #cpw w"""),
                 {**hist, "g": g["GRID"], "t": table, "e": event, "at": now})
    conn.execute(text("DROP TABLE #cpw"))
    return len(rows)


def _hist_base(conn, r: Dict[str, Any]) -> Dict[str, Any]:
    """History rows name the approvers as Name (mobile) — names repeat, mobiles do not."""
    approvers = ", ".join(f"{n or u} ({m})" if m else (n or u) for u, n, m in conn.execute(text(
        f"SELECT BY_USER, BY_NAME, BY_MOBILE FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'APPROVE' AND AT >= :since ORDER BY AT"),
        {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).fetchall())[:400]
    if not approvers and r.get("LEVELS") in ("[]", None) and r.get("SUBMITTED_AT"):
        why = conn.execute(text(f"SELECT TOP 1 COMMENT FROM [{LOG}] WHERE REQ_ID = :r AND ACTION = 'NO_APPROVAL' ORDER BY ID DESC"),
                           {"r": r["REQ_ID"]}).scalar()
        approvers = (str(why) if str(why or "").startswith("no approval needed") else
                     "no approval needed — " + (str(why).split(" — ")[0] if why else "made by an admin"))
    return {"r": r["REQ_ID"], "mb": r["CREATED_BY"], "ab": approvers, "rm": r["REMARKS"]}


def _stale(per, live) -> List[Dict[str, str]]:
    return [{"ST_CD": s, "MAJ_CAT": m} for (s, m), vals in per.items()
            if plan_sig(live[(s, m)]) != next(iter(vals.values()))["SIG"]]


def _full(new: Dict[str, float], live: Dict[str, float]) -> Dict[str, float]:
    """The plan to write: the new values, and 0 for a value the live plan has beyond them."""
    return {**{v: 0.0 for v in live}, **new}


def _apply_permanent(conn, r: Dict[str, Any], user: str, name: Optional[str]) -> Dict[str, Any]:
    """Write an approved change for good — the caller's transaction."""
    g = grid(conn, r["GRID"])
    per = _lines_by_plan(conn, r["REQ_ID"])
    live = _lock_live(conn, g, per.keys())
    stale = _stale(per, live)
    if stale:
        raise OutOfDate(stale)
    _check_periods(conn, g["GRID"], per.keys(), PERMANENT, None, None, r["REQ_ID"])
    writes = {k: _full({v: x["NEW"] for v, x in vals.items()}, live[k]) for k, vals in per.items()}
    changed = _write(conn, g, writes, live, _hist_base(conn, r), "APPLY", _plan_details(conn, r["REQ_ID"]))
    now = now_ist()
    conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'APPLIED', APPLIED_AT = :at, DECIDED_AT = :at, UPDATED_AT = :at "
                      f"WHERE REQ_ID = :r"), {"at": now, "r": r["REQ_ID"]})
    _log(conn, r["REQ_ID"], "APPLY", user, name, comment=f"{changed} value(s) written to {g['TABLE']}")
    logger.info(f"[cont-plan] request {r['REQ_ID']} applied: {len(per)} plan(s), {changed} value(s) in {g['TABLE']}")
    return {"grid": g["GRID"], "table": g["TABLE"], "plans": len(per), "values": changed}


def _schedule(conn, r: Dict[str, Any], user: str, name: Optional[str]) -> Dict[str, Any]:
    """An approved dated change: one PENDING period per plan; the ones due today start now."""
    g = grid(conn, r["GRID"])
    per = _lines_by_plan(conn, r["REQ_ID"])
    live = _lock_live(conn, g, per.keys())
    stale = _stale(per, live)
    if stale:
        raise OutOfDate(stale)
    vf, vt = _date(r["VALID_FROM"]), _date(r["VALID_TO"])
    _check_periods(conn, g["GRID"], per.keys(), DATED, vf, vt, r["REQ_ID"])
    now = now_ist()
    ids = [conn.execute(text(f"""INSERT INTO [{PERIOD}] (REQ_ID, GRID, ST_CD, MAJ_CAT, VALID_FROM, VALID_TO, STATUS, CREATED_AT)
        OUTPUT INSERTED.ID VALUES (:r, :g, :s, :m, :vf, :vt, 'PENDING', :at)"""),
        {"r": r["REQ_ID"], "g": g["GRID"], "s": s, "m": m, "vf": vf, "vt": vt, "at": now}).scalar() for s, m in per]
    conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'SCHEDULED', DECIDED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"),
                 {"at": now, "r": r["REQ_ID"]})
    _log(conn, r["REQ_ID"], "SCHEDULE", user, name,
         comment=f"{len(ids)} plan(s) from {vf.isoformat()} to {vt.isoformat() if vt else 'no end'}")
    started, changed = 0, 0
    if vf <= now.date():
        for pid in ids:
            changed += _start_period(conn, pid, user)
            started += 1
    return {"grid": g["GRID"], "table": g["TABLE"], "plans": len(per), "scheduled": len(ids), "started": started,
            "values": changed, "from": vf.isoformat(), "to": vt.isoformat() if vt else None}


def _start_period(conn, pid: int, user: str = "scheduler") -> int:
    """First day of a dated change: the plan the request holds is written (a value the live
    plan gained since → 0), the plan it replaces kept for later."""
    p = dict(conn.execute(text(f"SELECT * FROM [{PERIOD}] WITH (UPDLOCK) WHERE ID = :id"), {"id": pid}).mappings().first())
    r = _req(conn, p["REQ_ID"])
    g = grid(conn, p["GRID"])
    k = (p["ST_CD"], p["MAJ_CAT"])
    live = _lock_live(conn, g, [k])
    new = {v: x["NEW"] for v, x in _lines_by_plan(conn, p["REQ_ID"]).get(k, {}).items()}
    full = _full(new, live[k])
    changed = _write(conn, g, {k: full}, live, _hist_base(conn, r), "PERIOD_START", _plan_details(conn, p["REQ_ID"]))
    conn.execute(text(f"""UPDATE [{PERIOD}] SET STATUS = :st, OLD_PLAN = :old, PERIOD_SIG = :sig, STARTED_AT = :at
        WHERE ID = :id"""), {"st": "ACTIVE" if p["VALID_TO"] else "DONE", "old": json.dumps(live[k]),
                             "sig": plan_sig(full), "at": now_ist(), "id": pid})
    return changed


def _end_period(conn, pid: int, early: bool = False) -> Tuple[str, int]:
    """After the last day (or ended early): the old plan comes back if the plan still holds
    the period's values; else it is left as it is (SKIPPED)."""
    p = dict(conn.execute(text(f"SELECT * FROM [{PERIOD}] WITH (UPDLOCK) WHERE ID = :id"), {"id": pid}).mappings().first())
    r = _req(conn, p["REQ_ID"])
    g = grid(conn, p["GRID"])
    k = (p["ST_CD"], p["MAJ_CAT"])
    live = _lock_live(conn, g, [k])
    now = now_ist()
    if plan_sig(live[k]) != p["PERIOD_SIG"]:
        conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'SKIPPED', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                     {"at": now, "id": pid, "n": "the plan was changed during the period — left as it is"})
        return "SKIPPED", 0
    old = {v: float(c) for v, c in json.loads(p["OLD_PLAN"] or "{}").items()}
    changed = _write(conn, g, {k: _full(old, live[k])}, live, _hist_base(conn, r), "PERIOD_END")
    conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'PUT_BACK', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                 {"at": now, "id": pid, "n": "ended early" if early else None})
    return "PUT_BACK", changed


def run_due_periods(engine) -> Dict[str, int]:
    """Start the dated changes whose From date has come and put the old plans back after
    the To date. Each period in its own transaction (rows taken WITH UPDLOCK, READPAST, so
    two servers never do one twice). The 5-minute Grid Hierarchy job, Listing and Grid
    Builder Run All call it."""
    out = {"started": 0, "ended": 0, "skipped": 0, "failed": 0}
    with engine.connect() as conn:
        if not _exists(conn, PERIOD):
            return out
        today = now_ist().date()
        # ends first: a plan whose dated change ends the day the next one starts gets its old
        # plan back before the next one keeps it (else the next one would keep the promo plan)
        due = conn.execute(text(f"""SELECT ID, W FROM (
                SELECT ID, 'END' AS W, 0 AS O FROM [{PERIOD}] WHERE STATUS = 'ACTIVE' AND VALID_TO < :d
                UNION ALL SELECT ID, 'START', 1 FROM [{PERIOD}] WHERE STATUS = 'PENDING' AND VALID_FROM <= :d) x
            ORDER BY O, ID"""), {"d": today}).fetchall()
    events, tables = [], set()
    for pid, what in due:
        try:
            with engine.begin() as conn:
                want = "PENDING" if what == "START" else "ACTIVE"
                p = conn.execute(text(f"SELECT REQ_ID, GRID, VALID_TO FROM [{PERIOD}] WITH (UPDLOCK, READPAST) "
                                      f"WHERE ID = :id AND STATUS = :s"), {"id": pid, "s": want}).first()
                if not p:
                    continue
                if what == "START" and p[2] and _date(p[2]) < today:      # its days all went by unrun
                    conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'SKIPPED', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                                 {"at": now_ist(), "id": pid, "n": "its dates passed before it could start — plan left as it is"})
                    out["skipped"] += 1
                    n, ev = 0, "PERIOD_SKIPPED"
                elif what == "START":
                    n = _start_period(conn, pid)
                    out["started"] += 1
                    ev = "PERIOD_START"
                else:
                    st, n = _end_period(conn, pid)
                    out["ended" if st == "PUT_BACK" else "skipped"] += 1
                    ev = "PERIOD_END" if st == "PUT_BACK" else "PERIOD_SKIPPED"
                if n:
                    tables.add((p[1], grid(conn, p[1])["TABLE"]))
                events.append({"EVENT": ev, "REQ_ID": p[0], "PERIOD_ID": pid, "BY": "ARS scheduler"})
        except Exception as e:
            out["failed"] += 1
            logger.warning(f"[cont-plan] period {pid} {what.lower()} failed: {e}")
    for gname, table in tables:
        _forget(gname)
        _refresh_merge(engine, table)
    _notify(engine, _group_period_events(events))
    if any(out.values()):
        logger.info(f"[cont-plan] dated changes: {out}")
    return out


def _group_period_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One e-mail per request and event, not one per plan."""
    by: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for e in events:
        b = by.setdefault((e["REQ_ID"], e["EVENT"]), {**e, "PLANS": 0})
        b["PLANS"] += 1
    return list(by.values())


def cancel_period(engine, user: str, name: Optional[str], pid: int, approver: bool) -> Dict[str, Any]:
    """Cancel a dated change that has not started (its maker or an approver), or end one that
    runs now (an approver): the old plan comes back if the plan still holds the period's."""
    with engine.begin() as conn:
        p = conn.execute(text(f"SELECT * FROM [{PERIOD}] WITH (UPDLOCK) WHERE ID = :id"), {"id": int(pid)}).mappings().first() \
            if _exists(conn, PERIOD) else None
        if not p:
            raise ValueError(f"Dated change {pid} not found.")
        r = _req(conn, p["REQ_ID"])
        if p["STATUS"] == "PENDING":
            if not approver and r["CREATED_BY"] != user:
                raise PermissionError("Only the maker of the request or an approver cancels a dated change.")
            conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'CANCELLED', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                         {"at": now_ist(), "n": f"cancelled by {user}", "id": p["ID"]})
            ev, n = "PERIOD_CANCELLED", 0
        elif p["STATUS"] == "ACTIVE":
            if not approver:
                raise PermissionError("Only an approver ends a running dated change early.")
            st, n = _end_period(conn, p["ID"], early=True)
            ev = "PERIOD_END" if st == "PUT_BACK" else "PERIOD_SKIPPED"
        else:
            raise ValueError(f"Dated change {pid} is {p['STATUS']} — nothing to cancel.")
        _log(conn, r["REQ_ID"], "CANCEL_PERIOD" if ev == "PERIOD_CANCELLED" else "END_PERIOD", user, name,
             comment=f"{p['ST_CD']} · {p['MAJ_CAT']}")
        g = grid(conn, p["GRID"])
    if n:
        _forget(g["GRID"])
        _refresh_merge(engine, g["TABLE"])
    _notify(engine, [{"EVENT": ev, "REQ_ID": r["REQ_ID"], "PERIOD_ID": p["ID"], "BY": name or user, "PLANS": 1}])
    with engine.connect() as conn:
        return {"period": period_list(conn, req_id=r["REQ_ID"]), "event": ev}


def period_list(conn, grid_name: Optional[str] = None, mc: Optional[str] = None, req_id: Optional[int] = None,
                status: Optional[str] = None, limit: int = 3000) -> List[Dict[str, Any]]:
    if not _exists(conn, PERIOD):
        return []
    where, p = [], {"n": int(limit)}
    for col, val, key in (("p.GRID", grid_name, "g"), ("p.MAJ_CAT", mc, "m"), ("p.REQ_ID", req_id, "r"), ("p.STATUS", status, "s")):
        if val not in (None, ""):
            where.append(f"{col} = :{key}")
            p[key] = val if key == "r" else _skey(val)
    rows = conn.execute(text(f"""SELECT TOP (:n) p.*, r.CREATED_BY, r.CREATED_NAME, r.REMARKS FROM [{PERIOD}] p
        JOIN [{REQ}] r ON r.REQ_ID = p.REQ_ID {'WHERE ' + ' AND '.join(where) if where else ''}
        ORDER BY CASE p.STATUS WHEN 'ACTIVE' THEN 0 WHEN 'PENDING' THEN 1 ELSE 2 END, p.VALID_FROM DESC, p.ID DESC"""), p).mappings().all()
    return [{k: v for k, v in dict(x).items() if k not in ("OLD_PLAN", "PERIOD_SIG")}
            | {"VALID_FROM": x["VALID_FROM"].isoformat() if x["VALID_FROM"] else None,
               "VALID_TO": x["VALID_TO"].isoformat() if x["VALID_TO"] else None,
               "STARTED_AT": _at(x["STARTED_AT"]), "ENDED_AT": _at(x["ENDED_AT"]), "CREATED_AT": _at(x["CREATED_AT"])}
            for x in rows]


def _refresh_merge(engine, table: str) -> None:
    """Rebuild Master_CONT_MERGE_<grid> from its parent, as an upload does (best effort)."""
    try:
        from app.services import derived_masters as dm
        with engine.begin() as conn:
            info = dm.refresh_for_parent_table(conn, table)
        if info:
            logger.info(f"[cont-plan] {table}: derived master rebuilt {info}")
    except Exception as e:      # the plan is written; the MERGE table catches up at the next grid build
        logger.warning(f"[cont-plan] {table}: derived master not rebuilt: {e}")


def _notify(engine, events: List[Dict[str, Any]]) -> None:
    """E-mail the people concerned after the transaction (cont_plan_notify; never fails a change)."""
    if not events:
        return
    try:
        from app.services import cont_plan_notify
        cont_plan_notify.emit(engine, events)
    except Exception as e:
        logger.warning(f"[cont-plan] e-mail not queued: {e}")


# ── upload ───────────────────────────────────────────────────────────────────
GD_META = {"_GD_RUN_ID", "_GD_LOADED_AT"}     # Get Data's own columns on every table a job loads
NOT_VALUE = {"GRID", "ST_CD", "MAJ_CAT", "ST_NM", "STORE", "RDC", "SUB_DIV", "PLAN", "KIND", "TOTAL", "STATUS", "NOTE",
             "SETS", "UPLOAD_DATETIME", "DERIVED_AT", "_SHEET", "_ROW",
             "SRC", "PLAN_MONTH", "NEW_VALUES", "UPDATED_AT"} | GD_META   # + a monthly plan table's own (2026-12-08)
PCT_COLS = ("CONT_PCT", "CONT %", "CONT%", "CONT_%")
FIXES = ("none", "proportional", "largest")
BLANKS = ("keep", "zero")        # a value of today's plan the file gives no number for: keep it / set it to 0%
LAYOUTS = ("wide", "long", "table")
ZERO_MARKS = {"-", "|"}          # a cell that sets the value to 0% (Data Management: '-' / '|' = empty)
CODE_LEN = 4                     # store codes are 4 letters (CO aside); an upload skips the others
MAX_COLS = 16000                 # an Excel sheet holds 16,384 columns


def _upper_cols(df) -> Dict[str, Any]:
    return {str(c).strip().upper(): c for c in df.columns}


def _mc_where(part: Optional[List[str]]) -> Tuple[str, Dict[str, Any]]:
    if part is None:
        return "", {}
    return (f"WHERE UPPER(LTRIM(RTRIM(MAJ_CAT))) IN ({', '.join(f':m{i}' for i in range(len(part)))})",
            {f"m{i}": m for i, m in enumerate(part)})


def template(conn, g: Dict[str, Any], mcs: Optional[List[str]], layout: str = "wide"):
    """The plans of the MAJ_CATs asked (None = every MAJ_CAT of the grid) as a frame to change and
    upload back — exactly what the plan table holds (CO and every store, nothing classified):
      wide  = GRID, ST_CD, MAJ_CAT and one column per value, CONT in % (a value a plan lacks is blank)
      long  = GRID, ST_CD, MAJ_CAT, VALUE, CONT_PCT (%)
      table = the plan table's own columns, CONT as the table keeps it (0.3); its value column
              (FIT, RNG_SEG …) names the grid."""
    import pandas as pd
    layout = layout if layout in LAYOUTS else "wide"
    parts: List[Optional[List[str]]] = [None] if mcs is None else \
        list(_chunks(sorted({_skey(m) for m in mcs if _skey(m)}), 500))
    if layout == "table":
        cols = [c for u, (c, _) in _cols(conn, g["TABLE"]).items() if u != "DERIVED_AT"]
        frames = []
        for part in parts:
            where, p = _mc_where(part)
            rows = conn.execute(text(f"SELECT {', '.join(f'[{c}]' for c in cols)} FROM [{g['TABLE']}] WITH (NOLOCK) {where}"),
                                p).fetchall()
            frames.append(pd.DataFrame([tuple(r) for r in rows], columns=cols))
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)
        up = _upper_cols(df)
        st, mc = df[up["ST_CD"]].map(_skey), df[up["MAJ_CAT"]].map(_skey)
        order = pd.DataFrame({"m": mc, "co": st != CO, "s": st, "v": df[up[_skey(g["VALUE_COL"])]].map(_vkey)})
        return df.loc[order.sort_values(["m", "co", "s", "v"]).index].reset_index(drop=True)
    plans: Dict[Tuple[str, str], Dict[str, float]] = {}
    for part in parts:
        where, p = _mc_where(part)
        for s, m, v, c in conn.execute(text(f"""
                SELECT UPPER(LTRIM(RTRIM(ST_CD))), UPPER(LTRIM(RTRIM(MAJ_CAT))), [{g['VALUE_COL']}], TRY_CAST(CONT AS FLOAT)
                FROM [{g['TABLE']}] WITH (NOLOCK) {where}"""), p).fetchall():
            d = plans.setdefault((s, m), {})
            k = _vkey(v)
            d[k] = d.get(k, 0.0) + float(c or 0)
    keys = sorted(plans, key=lambda k: (k[1], k[0] != CO, k[0]))
    share: Dict[str, float] = {}
    for vals in plans.values():
        for v, c in vals.items():
            share[v] = share.get(v, 0.0) + c
    values = sorted(share, key=lambda v: (size_set(v), _size_order(v)) if g["SIZE"] else (-share[v], v))
    if layout == "long":
        return pd.DataFrame([{"GRID": g["GRID"], "ST_CD": s, "MAJ_CAT": m, "VALUE": v, "CONT_PCT": round(plans[(s, m)][v] * 100, 4)}
                             for s, m in keys for v in values if v in plans[(s, m)]],
                            columns=["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT"])
    if len(values) + 3 > MAX_COLS:
        raise ValueError(f"{len(values):,} values do not fit in the columns of an Excel sheet — download the long layout.")
    return pd.DataFrame([{"GRID": g["GRID"], "ST_CD": s, "MAJ_CAT": m, **{v: round(c * 100, 4) for v, c in plans[(s, m)].items()}}
                         for s, m in keys], columns=["GRID", "ST_CD", "MAJ_CAT"] + values)


def sheets_frame(book: Dict[str, Any]):
    """A workbook read as {sheet: DataFrame} → one frame of every sheet that holds plans (ST_CD and
    MAJ_CAT columns; a big download comes as Plans 1, Plans 2 …), each row with _SHEET / _ROW."""
    import pandas as pd
    parts = []
    for name, df in book.items():
        if {"ST_CD", "MAJ_CAT"} <= set(_upper_cols(df)):
            df = df.copy()
            df["_SHEET"], df["_ROW"] = name, range(2, len(df) + 2)
            parts.append(df)
    if not parts:
        return next(iter(book.values()))               # read_upload says what is missing
    if len(parts) == 1:
        return parts[0].drop(columns=["_SHEET", "_ROW"])
    return pd.concat(parts, ignore_index=True)


def file_grid(df, file_name: str, vcols: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """(grid, how it is known) a filled file says it is for: its GRID column (templates carry it; one
    grid per file), else the table layout's value column (FIT, RNG_SEG … beside CONT), else a
    template's name cont_plan_<GRID>_…; None when it says nothing. vcols = {grid: value column}."""
    names = {_skey(n) for n in vcols}
    up = _upper_cols(df)
    if "GRID" in up:
        found = {_skey(x) for x in df[up["GRID"]].tolist()} - {"", "NAN", "NONE"}
        if len(found) > 1:
            raise ValueError(f"The file holds plans of several grids ({', '.join(sorted(found))}) — one grid per file.")
        if found:
            g = found.pop()
            if g not in names:
                raise ValueError(f"The file's GRID column says {g}, which is not a CONT% plan grid.")
            return g, "the file's GRID column"
    if "CONT" in up and "VALUE" not in up:              # the table layout: its value column names the grid
        hits = sorted(gn for gn, vc in vcols.items() if _skey(vc) in up and _skey(vc) not in ("ST_CD", "MAJ_CAT"))
        if len(hits) == 1:
            return _skey(hits[0]), f"the file's {vcols[hits[0]]} column"
    base = os.path.basename(str(file_name or "")).upper()
    hits = [n for n in names if base.startswith(f"CONT_PLAN_{n}_") or base.startswith(f"CONT_PLAN_{n}.")]
    return (max(hits, key=len), "the file name") if hits else None


def pick_grid(chosen: Optional[str], found: Optional[Tuple[str, str]]) -> Tuple[str, str]:
    """(grid, how it was known) to check a file against: the grid chosen must be the one the file says."""
    chosen = _skey(chosen)
    if found and chosen and found[0] != chosen:
        raise ValueError(f"This file is for {found[0]} ({found[1]} says so), but {chosen} was chosen. "
                         f"Choose {found[0]}, or upload a {chosen} file.")
    if chosen:
        return chosen, f"chosen, matches {found[1]}" if found else "chosen"
    if found:
        return found[0], f"from {found[1]}"
    raise ValueError("The file does not say which grid it is for (no GRID column, not a template's file name) — choose the grid.")


def read_upload(df, value_cols: Iterable[str] = ()) -> Dict[str, Any]:
    """A filled file → {plans: {(ST_CD, MAJ_CAT): {VALUE: %}}, details: {(ST_CD, MAJ_CAT): {ST_NM,
    SUB_DIV}}, errors, layout, unit, rows}. Read as Data Management reads an upload: a blank cell
    keeps today's value (it is not in plans), '-' or '|' sets it to 0%, a number sets it; a value
    given twice — the last one counts. Layouts:
      long  — VALUE and CONT_PCT (%) or CONT (a fraction)
      table — a grid's value column (value_cols: FIT, RNG_SEG …) and CONT (a fraction); its ST_NM /
              SUB_DIV, where given, are written with the plan (details)
      wide  — a column per value, CONT in % (a file whose every row is a whole plan in fractions —
              two or more values adding up to 1 — is read as fractions)."""
    df = df.rename(columns={c: str(c).strip() for c in df.columns})
    up = _upper_cols(df)
    if not {"ST_CD", "MAJ_CAT"} <= set(up):
        raise ValueError("The file needs ST_CD and MAJ_CAT columns (download the template).")
    pct_col = next((up[c] for c in PCT_COLS if c in up), None)
    cont_col = pct_col if pct_col is not None else up.get("CONT")
    vcol = next((up[_skey(c)] for c in value_cols if _skey(c) in up and _skey(c) not in ("ST_CD", "MAJ_CAT")), None)
    if "VALUE" in up and cont_col is not None:
        layout, vcol = "long", up["VALUE"]
    elif vcol is not None and cont_col is not None:
        layout = "table"
    else:
        layout = "wide"
    errors: List[Dict[str, Any]] = []
    plans: Dict[Tuple[str, str], Dict[str, float]] = {}
    details: Dict[Tuple[str, str], Dict[str, Any]] = {}
    sheet = df["_SHEET"].tolist() if "_SHEET" in df.columns else None
    rown = df["_ROW"].tolist() if "_ROW" in df.columns else None

    def where(i):
        return f"{sheet[i]} row {rown[i]}" if sheet else f"row {i + 2}"

    def blank(x) -> bool:
        return x is None or (isinstance(x, float) and x != x) or str(x).strip().upper() in ("", "NAN", "NONE", "NAT")

    def cell(x, at) -> Optional[float]:
        """None = blank (today's value stays); 0 for '-' / '|'; else the number."""
        if blank(x):
            return None
        s = str(x).strip()
        if s in ZERO_MARKS:
            return 0.0
        try:
            return float(s.rstrip("%").strip())
        except ValueError:
            errors.append({"where": at, "error": f"'{s}' is not a number (blank keeps today's value, '-' sets 0%)"})
            return None
    sts, mcs = df[up["ST_CD"]].tolist(), df[up["MAJ_CAT"]].tolist()
    if layout in ("long", "table"):
        vals, conts = df[vcol].tolist(), df[cont_col].tolist()
        frac = pct_col is None                          # CONT = 0.3, CONT_PCT = 30
        nms = df[up["ST_NM"]].tolist() if layout == "table" and "ST_NM" in up else None
        sds = df[up["SUB_DIV"]].tolist() if layout == "table" and "SUB_DIV" in up else None
        for i in range(len(df)):
            st, mc = _skey(sts[i]), _skey(mcs[i])
            if blank(sts[i]) or blank(mcs[i]):
                if not (blank(sts[i]) and blank(mcs[i]) and blank(conts[i])):
                    errors.append({"where": where(i), "error": "ST_CD or MAJ_CAT is blank"})
                continue
            if nms or sds:
                d = details.setdefault((st, mc), {})
                if nms and not blank(nms[i]):
                    d["ST_NM"] = str(nms[i]).strip()[:200]
                if sds and not blank(sds[i]):
                    d["SUB_DIV"] = str(sds[i]).strip()[:100]
            x = cell(conts[i], where(i))
            plan = plans.setdefault((st, mc), {})
            if x is not None:
                plan[_vkey(vals[i])] = x * 100 if frac else x
    else:
        vcs = [c for c in df.columns if str(c).strip().upper() not in NOT_VALUE and not str(c).strip().upper().startswith("UNNAMED")]
        data = {c: df[c].tolist() for c in vcs}
        for i in range(len(df)):
            st, mc = _skey(sts[i]), _skey(mcs[i])
            if blank(sts[i]) or blank(mcs[i]):
                if not (blank(sts[i]) and blank(mcs[i]) and all(blank(data[c][i]) for c in vcs)):
                    errors.append({"where": where(i), "error": "ST_CD or MAJ_CAT is blank"})
                continue
            plan = plans.setdefault((st, mc), {})
            for c in vcs:
                x = cell(data[c][i], f"{where(i)} · {c}")
                if x is not None:
                    plan[_vkey(c)] = x
    unit = "fraction" if layout in ("long", "table") and pct_col is None else "%"
    full = [p for p in plans.values() if p]
    if layout == "wide" and full and all(len(p) >= 2 and all(0 <= x <= 1 for x in p.values())
                                         and 0.98 <= sum(p.values()) <= 1.02 for p in full):
        unit = "fraction"
        plans = {k: {v: x * 100 for v, x in p.items()} for k, p in plans.items()}
    details = {k: d for k, d in details.items() if d}
    return {"plans": plans, "details": details, "errors": errors, "layout": layout, "unit": unit, "rows": len(df)}


def _fix(vals: Dict[str, float], size: bool, how: str) -> Tuple[Optional[Dict[str, float]], Optional[str]]:
    """Make each set 100% (values in %, 0.01% steps): proportional, or the difference on the
    biggest value. (None, why) when it cannot."""
    out = dict(vals)
    groups: Dict[str, List[str]] = {}
    for v in vals:
        groups.setdefault(size_set(v) if size else "ALL", []).append(v)
    for k, vs in groups.items():
        t = sum(vals[v] for v in vs)
        if abs(t) < 1e-9 or abs(t - 100) <= TOL * 100:
            continue
        if how == "largest":
            big = max(vs, key=lambda v: (vals[v], v))
            out[big] = round(vals[big] + 100 - t, 4)
            if out[big] < 0:
                return None, f"{'set ' + k if size else 'plan'}: {round(t, 2)}% cannot be fixed on its biggest value"
        else:                                           # proportional, largest remainder at 0.01%
            raw = [vals[v] * 100 / t * 100 for v in vs]
            fl = [int(x) for x in raw]
            left = 10000 - sum(fl)
            for _, j in sorted(((x - int(x), j) for j, x in enumerate(raw)), reverse=True)[:max(left, 0)]:
                fl[j] += 1
            for v, x in zip(vs, fl):
                out[v] = x / 100
    return out, None


def _same(live: float, pct: float) -> bool:
    """A file's % is today's value when they agree at the download's precision (4 decimals of %):
    a plan sent back unchanged is no change, however many decimals the table keeps (0.6183123)."""
    return abs(round(live * 100, 4) - round(pct, 4)) < 1e-9


def _moved(have: Dict[str, float], pct: Dict[str, float]) -> List[str]:
    """The values a plan (in %) changes against today's (fractions)."""
    return [v for v in pct if v not in have or not _same(have[v], pct[v])]


def _p(x: Optional[float]) -> str:
    """A share in % for a change line: 40, 12.5 (none when the plan has no such row)."""
    return "none" if x is None else f"{round(x, 2):g}"


def _d(x: float) -> str:
    """A move in % points for a difference line: +16.67, -5 (0 never shows: only moved values are listed)."""
    r = round(x, 2)
    return f"+{r:g}" if r > 0 else f"{r:g}"


def check_upload(conn, g: Dict[str, Any], parsed: Dict[str, Any], fix: str = "none", allow_new: bool = False,
                 allows=None, user: Optional[str] = None, allow_unlisted: bool = False,
                 blank: str = "keep", text_cols: bool = True) -> Dict[str, Any]:
    """The dry run of an upload, nothing written. Each plan of the file is today's plan with the
    file's changes on top (blank = keep, '-' = 0%, a number = the new value; values the file leaves
    out stay) and is:
      blank = 'zero' (user, 2026-12-04: "x not filled and want 0"): the file's row is the whole plan —
                a value of today's plan the file gives no number for (a blank cell, or no row / column
                for it) is set to 0%. A plan the file gives no number at all stays as it is (never a
                whole plan zeroed by an empty row).
      SAME    — the file changes nothing in it: left out and left alone, whatever it is (a full
                download sent back with a few edits lists only the edited plans); its NOTE says why
                (every cell blank / the file's values are today's / made 100% back to today's)
      SKIPPED — its store code is not 4 letters (CO aside)
      ERROR   — its MAJ_CAT has no plan in the table; the store is not in the store master (unless
                allow_unlisted); outside the user's data scope; only values of another grid; a
                value the MAJ_CAT does not have (unless allow_new); a value below 0 / above 100%;
                not 100% after the change (unless fix makes it so)
      READY / FIXED (made 100% as asked) — goes into the draft
    ok = {(ST_CD, MAJ_CAT): whole plan as fractions} of the READY / FIXED ones.
    text_cols = False: CHANGES and DIFF left empty — for callers that only count (Monthly plans' Compare overview, its
    update run: 2026-12-10, a quarter of a whole grid's check was this text); STATUS, NOTE, the figures, ok the same."""
    fix = (fix or "none").lower()
    if fix not in FIXES:
        raise ValueError(f"Fix must be one of {', '.join(FIXES)}.")
    blank = (blank or "keep").lower()
    if blank not in BLANKS:
        raise ValueError(f"Blank must be one of {', '.join(BLANKS)}.")
    master = set(_stores(conn))
    size = g["SIZE"]
    by_mc: Dict[str, List[str]] = {}
    for s, m in parsed["plans"]:
        by_mc.setdefault(m, []).append(s)
    rows, ok, det = [], {}, {}
    many = live_many(conn, g, by_mc) if len(by_mc) > BULK_MCS else None     # a whole grid: one read
    if many is not None:              # … and one read of its open requests and dated changes (2026-12-10: was 2 per MAJ_CAT)
        with_plans = [mc for mc in by_mc if many[mc]]
        reqs_all = open_requests_many(conn, g["GRID"], with_plans, user)
        pers_all = _open_periods(conn, g["GRID"], [(s, mc) for mc in with_plans for s in by_mc[mc]])
    for mc, sts in sorted(by_mc.items()):
        live_all = many[mc] if many is not None else live_plans(conn, g, mc)
        known = {v for p in live_all.values() for v in p}
        if many is not None:
            reqs = reqs_all.get(mc, {}) if live_all else {}
            pers = pers_all if live_all else {}
        else:
            reqs = open_requests(conn, g["GRID"], mc, user) if live_all else {}
            pers = _open_periods(conn, g["GRID"], [(s, mc) for s in sts]) if live_all else {}
        for s in sorted(sts):
            edits = parsed["plans"][(s, mc)]
            have = live_all.get(s, {})
            given = bool(edits)
            if blank == "zero" and edits:                            # the file's row is the whole plan:
                edits = {**{v: 0.0 for v in have}, **edits}          # a value it gives no number for → 0%
            pct = {v: c * 100 for v, c in have.items()}             # today's plan …
            hr = {v: round(c * 100, 4) for v, c in have.items()}    # (_same's today side, worked out once a plan)
            for v, x in edits.items():                               # … with the file's changes on top
                if v in hr and abs(hr[v] - round(x, 4)) < 1e-9:      # as the download wrote it (4 decimals of %)
                    continue                                         # → today's exact value stays
                if v in pct or v in known or abs(x) > 1e-9:          # (0 for a value the MAJ_CAT never had: nothing)
                    pct[v] = x
            moved = [v for v in pct if v not in hr or not abs(hr[v] - round(pct[v], 4)) < 1e-9]    # _moved(have, pct)
            status, notes = None, []
            if not moved:                                            # untouched: left alone, whatever it is
                status, notes = "SAME", ["no change — every cell blank, today's values kept" if not given
                                         else "no change — the file's values are today's"]
            elif s != CO and len(s) != CODE_LEN:
                status, notes = "SKIPPED", [f"store code is not {CODE_LEN} letters"]
            elif not live_all:
                status, notes = "ERROR", [f"MAJ_CAT {mc} has no plan in {g['TABLE']}"]
            elif s != CO and s not in master and not allow_unlisted:
                status, notes = "ERROR", ["store not in the store master (tick 'Allow stores not in the store master' if meant)"]
            elif allows is not None and not allows(s, mc):
                status, notes = "ERROR", ["outside your data scope"]
            new_vals = sorted(v for v, x in edits.items() if v not in known and x > 1e-9)
            if status is None and new_vals and not any(v in known for v in edits):
                # a file of another grid (a FIT file checked as M_YARN_02) would write foreign values — even with allow_new
                status, notes = "ERROR", [f"none of these values is a {g['GRID']} value of {mc} (it has "
                                          f"{', '.join(sorted(known)[:6])}) — is the file for another grid?"]
            elif status is None and new_vals and not allow_new:
                status, notes = "ERROR", [f"not a value of {mc} in the plan table: {', '.join(new_vals[:6])} "
                                          f"(tick 'Allow new values' if meant)"]
            bad = sorted(v for v, x in edits.items() if x < 0 or x > 100)
            if status is None and bad:
                status, notes = "ERROR", [f"below 0% or above 100%: {', '.join(bad[:6])}"]
            dated = sorted(pers.get((s, mc), []), key=lambda p: (p["STATUS"] != "ACTIVE", _date(p["VALID_FROM"])))
            if status is None and moved and dated and dated[0]["STATUS"] == "ACTIVE":
                # 2026-12-04: a change for good is refused at submit while a dated change runs on the plan
                # (_check_periods) — said here, per plan, so the rest of the file still makes a draft
                p = dated[0]
                to = _date(p["VALID_TO"])
                status, notes = "ERROR", [f"dated change REQ-{p['REQ_ID']} runs on this plan until "
                                          f"{to.isoformat() if to else 'no end'} — a change for good waits for it: "
                                          f"upload it after it ends, or end the dated change early (Dated changes tab)"]
            if status is None:
                errs = check_plan({v: x / 100 for v, x in pct.items()}, size)
                if not errs:
                    status = "READY"
                elif fix == "none":
                    status, notes = "ERROR", errs
                else:
                    fixed, why = _fix(pct, size, fix)
                    if fixed is None or check_plan({v: x / 100 for v, x in fixed.items()}, size):
                        status, notes = "ERROR", [why or "could not be made 100%"]
                    else:
                        pct, status, notes = fixed, "FIXED", [f"made 100% ({fix})"]
            moved = [v for v in pct if v not in hr or not abs(hr[v] - round(pct[v], 4)) < 1e-9]    # _moved(have, pct)
            if status in ("READY", "FIXED") and not moved:          # made 100% back to what it is
                status, notes = "SAME", ["no change — made 100% it is today's plan again"]
            if status in ("READY", "FIXED"):
                ok[(s, mc)] = {v: (have[v] if v not in moved else round(x / 100, 6)) for v, x in pct.items()}
                if parsed.get("details", {}).get((s, mc)):
                    det[(s, mc)] = parsed["details"][(s, mc)]
                if s != CO and s not in master:
                    notes.append("store not in the store master — allowed")
                others = [q for q in reqs.get(s, []) if q["CREATED_BY"] != user]
                if others:
                    notes.append("also in " + ", ".join(f"REQ-{q['REQ_ID']} ({q['STATUS'].lower()})" for q in others))
                for p in dated:                                      # not started yet: it will hold over this plan
                    vf, vt = _date(p["VALID_FROM"]), _date(p["VALID_TO"])
                    notes.append(f"dated change REQ-{p['REQ_ID']} holds {vf.isoformat()} → {vt.isoformat()}, then this "
                                 f"plan comes back" if vt else
                                 f"dated change REQ-{p['REQ_ID']} replaces this plan for good from {vf.isoformat()}")
            diff = {v: pct[v] - (have[v] * 100 if v in have else 0.0) for v in moved}
            if text_cols and moved:
                order = sorted(moved, key=lambda v: ((size_set(v), _size_order(v)) if size else (-pct[v], v)))
                more = f" … +{len(order) - 12}" if len(order) > 12 else ""
                changes = ", ".join(f"{v} {_p(have[v] * 100 if v in have else None)}→{_p(pct[v])}" for v in order[:12]) + more
                # a new 0% row moves nothing: in CHANGES (none→0), not in DIFF
                diffs = ", ".join(f"{v} {_d(diff[v])}" for v in order[:12] if abs(diff[v]) >= 0.005) + more
            else:
                changes = diffs = ""
            rows.append({"ST_CD": s, "MAJ_CAT": mc, "STATUS": status, "NOTE": "; ".join(notes),
                         "DATED": (dated[0]["STATUS"] if dated and status != "SAME" else None),
                         "TOTAL_TODAY": None if size or not have else round(sum(have.values()) * 100, 4),
                         "TOTAL": None if size else round(sum(pct.values()), 4),
                         "MOVED": len(moved),
                         "MAX_MOVE": round(max((abs(x) for x in diff.values()), default=0.0), 4),
                         "CHANGES": changes, "DIFF": diffs})
    cnt = {k: sum(1 for r in rows if r["STATUS"] == k) for k in ("READY", "FIXED", "SAME", "SKIPPED", "ERROR")}
    return {"layout": parsed["layout"], "unit": parsed["unit"], "rows": rows, "file_errors": parsed["errors"],
            "summary": {"PLANS": len(rows), **cnt, "CHANGED": cnt["READY"] + cnt["FIXED"], "MAX_PLANS": MAX_PLANS,
                        "DATED": sum(1 for r in rows if r["DATED"]),
                        "FILE_ERRORS": len(parsed["errors"]), "FILE_ROWS": parsed.get("rows")},
            "ok": ok, "details": det}


def commit_upload(engine, user: str, name: Optional[str], grid_name: str, file_name: str,
                  ok: Dict[Tuple[str, str], Dict[str, float]],
                  details: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
                  source: str = "UPLOAD", cap: Optional[int] = None) -> Dict[str, Any]:
    """The plans that change as a new draft request (SOURCE UPLOAD, GET_DATA for a Get Data job's
    table, SNOWFLAKE for a monthly plan view — cap: its whole grid) — the maker submits it."""
    if not ok:
        raise ValueError("No plan in the file changes anything — nothing to add.")
    cap = cap or MAX_PLANS
    if len(ok) > cap:
        raise ValueError(f"{len(ok):,} plans change — a request holds at most {cap:,}. "
                         f"Split the file by MAJ_CAT and upload each part.")
    with engine.begin() as conn:
        ensure_tables(conn)
        g = grid(conn, grid_name)
        req_id = _open_draft(conn, user, name, g, source if source in SOURCES else "UPLOAD", (file_name or "upload")[:260])
        _put_plans(conn, req_id, g, ok, details, cap)
        _touch(conn, req_id)
        out = request_detail(conn, req_id)
    _notify(engine, [{"EVENT": "UPLOAD", "REQ_ID": req_id, "BY": name or user}])
    return out


# ── a Get Data job's table as the source (Snowflake → Rep_Data → the same check) ──
# User, 2026-12-04: "add one more option, in case of get data from snowflake based on get data job".
# A Get Data job (Get Data › Sync Jobs) loads a Snowflake table / view into a Rep_Data table; that
# table is read here exactly like an uploaded file (same layouts, same blank / '-' rules, same check),
# and its changed plans become a draft with SOURCE GET_DATA. Run the job first for fresh data.
SOURCES = ("UPLOAD", "GET_DATA", "SNOWFLAKE")      # SNOWFLAKE: a monthly plan view (cont_plan_sf)
GD_JOB = "GD_JOB"
MAX_GD_ROWS = 2_000_000          # rows of a job's table read in one check (pick MAJ_CATs above it)


def gd_shape(cols: Iterable[str], vcols: Dict[str, str]) -> Dict[str, Any]:
    """How a table with these columns reads as a plan file (read_upload's rules), for the job list:
    PLANS (has ST_CD and MAJ_CAT), SURE (long / table layout, or wide with a GRID column — a wide
    table without GRID may be any ST_CD × MAJ_CAT table, e.g. stock: its check says so), LAYOUT wide /
    long / table, GRID when the columns say it (the table layout's value column; a GRID column is
    read at the check), VALUES = a wide table's value columns, WHY when it holds no plans."""
    up = [str(c).strip().upper() for c in cols if str(c).strip().upper() not in GD_META]
    have = set(up)
    miss = [c for c in ("ST_CD", "MAJ_CAT") if c not in have]
    if miss:
        return {"PLANS": False, "SURE": False, "LAYOUT": None, "GRID": None, "GRID_COL": False, "VALUES": [],
                "WHY": f"no {' / '.join(miss)} column"}
    cont = "CONT" in have or any(c in have for c in PCT_COLS)
    grid_col = "GRID" in have
    if "VALUE" in have and cont:
        return {"PLANS": True, "SURE": True, "LAYOUT": "long", "GRID": None, "GRID_COL": grid_col, "VALUES": [],
                "WHY": None}
    hits = sorted(_skey(gn) for gn, vc in vcols.items() if _skey(vc) in have and _skey(vc) not in ("ST_CD", "MAJ_CAT"))
    if hits and cont:
        return {"PLANS": True, "SURE": True, "LAYOUT": "table", "GRID": hits[0] if len(hits) == 1 else None,
                "GRID_COL": grid_col, "VALUES": [], "WHY": None}
    vals = [c for c in up if c not in NOT_VALUE and not c.startswith("UNNAMED")]
    if not vals:
        return {"PLANS": False, "SURE": False, "LAYOUT": None, "GRID": None, "GRID_COL": grid_col, "VALUES": [],
                "WHY": "no value columns (wide), no VALUE + CONT (long), no grid value column + CONT (table)"}
    return {"PLANS": True, "SURE": grid_col, "LAYOUT": "wide", "GRID": None, "GRID_COL": grid_col, "VALUES": vals,
            "WHY": None}


def gd_table_columns(conn, tables: Iterable[str]) -> Dict[str, List[str]]:
    """{TABLE (upper): [columns]} of the tables that exist — one read for every job's table. Only the
    schema an unqualified name reads (SCHEMA_NAME(): a table name kept in two schemas listed every
    column twice, 2026-12-04 MASTER_GEN_ART_AGE)."""
    names = sorted({str(t) for t in tables if t})
    out: Dict[str, List[str]] = {}
    for part in _chunks(names, 500):
        p = {f"t{i}": t for i, t in enumerate(part)}
        for t, c in conn.execute(text(
                "SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                f"WHERE TABLE_SCHEMA = SCHEMA_NAME() AND TABLE_NAME IN ({', '.join(':' + k for k in p)}) "
                "ORDER BY TABLE_NAME, ORDINAL_POSITION"), p).fetchall():
            cols = out.setdefault(str(t).upper(), [])
            if c not in cols:
                cols.append(c)
    return out


def gd_frame(conn, table: str, mcs: Optional[List[str]] = None):
    """A Get Data job's table as a frame to check like an uploaded file: every column but Get Data's
    own (_GD_RUN_ID, _GD_LOADED_AT), only the MAJ_CATs asked (None / [] = every MAJ_CAT). Refused when
    the table is missing, holds no ST_CD / MAJ_CAT, or the rows asked are over MAX_GD_ROWS."""
    import pandas as pd
    if not table or not _exists(conn, table):
        raise ValueError(f"The job's table {table or ''} is not in Rep_Data yet — run the job first.")
    # the columns of the table the bare name reads (TOP 0): INFORMATION_SCHEMA by name alone mixed in a
    # same-named table of another schema (2026-12-04 MASTER_GEN_ART_AGE: "Invalid column name 'REPORT_DATE'")
    cols = [c for c in conn.execute(text(f"SELECT TOP 0 * FROM [{table}]")).keys() if str(c).upper() not in GD_META]
    up = {c.upper(): c for c in cols}
    miss = [c for c in ("ST_CD", "MAJ_CAT") if c not in up]
    if miss:
        raise ValueError(f"{table} has no {' / '.join(miss)} column — it does not hold plans.")
    parts: List[Optional[List[str]]] = [None]
    if mcs:
        parts = list(_chunks(sorted({_skey(m) for m in mcs if _skey(m)}), 500)) or [None]
    sel = ", ".join(f"[{c}]" for c in cols)
    total = 0
    for part in parts:
        where, p = _mc_where(part)
        total += int(conn.execute(text(f"SELECT COUNT_BIG(*) FROM [{table}] WITH (NOLOCK) {where}"), p).scalar() or 0)
    if total > MAX_GD_ROWS:
        raise ValueError(f"{table} holds {total:,} rows for this check — at most {MAX_GD_ROWS:,} are read at once. "
                         f"Pick some MAJ_CATs and check them part by part.")
    frames = []
    for part in parts:
        where, p = _mc_where(part)
        rows = conn.execute(text(f"SELECT {sel} FROM [{table}] WITH (NOLOCK) {where}"), p).fetchall()
        frames.append(pd.DataFrame([tuple(r) for r in rows], columns=cols, dtype=object))
    df = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    if not len(df):
        raise ValueError(f"{table} has no rows{' for these MAJ_CATs' if mcs else ''} — nothing to check.")
    return df


# ── reading requests and history ─────────────────────────────────────────────
def _row_out(r: Dict[str, Any]) -> Dict[str, Any]:
    lv = json.loads(r.get("LEVELS") or "[]")
    nl = lv[r["LEVEL_DONE"]] if r["STATUS"] == "PARKED" and r["LEVEL_DONE"] < len(lv) else None
    out = {k: r.get(k) for k in ("REQ_ID", "GRID", "PLAN_TABLE", "KIND", "STATUS", "REMARKS", "SOURCE", "FILE_NAME",
                                 "LEVEL_DONE", "PLANS", "STORES", "MAJ_CATS", "CREATED_BY", "CREATED_NAME")}
    out.update(HAS_CO=bool(r.get("HAS_CO")), MAX_MOVE=round(float(r.get("MAX_MOVE") or 0) * 100, 2), LEVELS=lv,
               NEXT_LEVEL=nl, VALID_FROM=r["VALID_FROM"].isoformat() if r.get("VALID_FROM") else None,
               APPROVAL=({k: lv[0].get(k) for k in ("SET_CODE", "SET_NAME", "ENGINE", "ENGINE_NAME", "ROW", "RULE")}
                         if lv and lv[0].get("ENGINE") else None),
               VALID_TO=r["VALID_TO"].isoformat() if r.get("VALID_TO") else None,
               **{k: _at(r.get(k)) for k in ("CREATED_AT", "UPDATED_AT", "SUBMITTED_AT", "DECIDED_AT", "APPLIED_AT")})
    return out


def list_requests(conn, user: str, roles: Iterable[str], box: str = "mine", limit: int = 300, mobile: str = "",
                  has_right: bool = True) -> List[Dict[str, Any]]:
    """mine = the user's; approve = parked ones whose next level the user may approve (only for
    someone with the page's Approve right — else nothing to act on); all = every one."""
    if not _exists(conn, REQ):
        return []
    box = (box or "mine").lower()
    if box == "approve" and not has_right:
        return []
    where, p = "", {"u": user, "n": int(limit)}
    if box == "mine":
        where = "WHERE CREATED_BY = :u"
    elif box == "approve":
        where = "WHERE STATUS = 'PARKED'"
    rows = [dict(r) for r in conn.execute(text(f"SELECT TOP (:n) * FROM [{REQ}] WITH (NOLOCK) {where} "
                                               f"ORDER BY UPDATED_AT DESC, REQ_ID DESC"), p).mappings().all()]
    out = []
    for r in rows:
        if box == "approve" and not may_decide(conn, r, user, roles, mobile)[0]:
            continue
        out.append(_row_out(r))
    return out


UPDATE_TEXT = {"APPROVE": "approved at level {lvl}", "RETURN": "returned to you", "REJECT": "rejected",
               "APPLY": "approved and applied", "SCHEDULE": "approved — dated change scheduled",
               "END_PERIOD": "dated change ended early", "CANCEL_PERIOD": "dated change cancelled"}


def inbox(conn, user: str, waiting: List[Dict[str, Any]], days: int = 7, limit: int = 30, mobile: str = "",
          admin: bool = False) -> List[Dict[str, Any]]:
    """The header bell's items: the requests waiting for the user's approval (waiting = list_requests
    box approve, already checked for the right and the data scope), then what others did to the
    user's own requests in the last days, who decided a request the user was an approver of (no
    action needed any more), and — for an admin — changes a top-level approver wrote without
    approval. {ID (stable, to remember read / cleared), KIND approve | update, TITLE, MESSAGE, AT, LINK}."""
    items = []
    for r in waiting:
        lv = r.get("NEXT_LEVEL") or {}
        items.append({"ID": f"cp-wait-{r['REQ_ID']}-{lv.get('LEVEL')}", "KIND": "approve", "REQ_ID": r["REQ_ID"],
                      "TITLE": f"REQ-{r['REQ_ID']} {r['GRID']} is waiting for your approval",
                      "MESSAGE": f"Level {lv.get('LEVEL')} ({lv.get('NAME')}) · {r['PLANS']} plan(s) · "
                                 f"by {r.get('CREATED_NAME') or r['CREATED_BY']}" + (f" — {r['REMARKS']}" if r.get("REMARKS") else ""),
                      "AT": r.get("SUBMITTED_AT") or r.get("UPDATED_AT"),
                      "LINK": f"/reports/cont-plan?tab=approve&req={r['REQ_ID']}"})
    if _exists(conn, LOG):
        since = now_ist() - timedelta(days=days)
        for x in conn.execute(text(f"""
                SELECT TOP (:n) l.ID, l.REQ_ID, l.ACTION, l.LEVEL, l.BY_USER, l.BY_NAME, l.AT, l.COMMENT, r.GRID
                FROM [{LOG}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
                WHERE r.CREATED_BY = :u AND l.BY_USER <> :u AND l.AT >= :since AND l.ACTION IN
                      ('APPROVE', 'RETURN', 'REJECT', 'APPLY', 'SCHEDULE', 'END_PERIOD', 'CANCEL_PERIOD')
                ORDER BY l.AT DESC, l.ID DESC"""), {"u": user, "since": since, "n": int(limit)}).mappings():
            items.append({"ID": f"cp-log-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                          "TITLE": f"REQ-{x['REQ_ID']} {x['GRID']} " + ("part " if str(x["COMMENT"] or "").startswith("part:") else "")
                                   + UPDATE_TEXT[x["ACTION"]].format(lvl=x["LEVEL"]),
                          "MESSAGE": f"by {x['BY_NAME'] or x['BY_USER']}" + (f" — {x['COMMENT']}" if x["COMMENT"] else ""),
                          "AT": _at(x["AT"]), "LINK": f"/reports/cont-plan?tab=mine&req={x['REQ_ID']}"})
        from app.services.cont_plan_people import mobile_key
        key = mobile_key(mobile)
        if key:                                         # a request the user was an approver of: decided by someone else
            for x in conn.execute(text(f"""
                    SELECT TOP (:n) l.ID, l.REQ_ID, l.ACTION, l.LEVEL, l.BY_USER, l.BY_NAME, l.BY_MOBILE, l.AT, l.COMMENT, r.GRID,
                           r.STATUS
                    FROM [{LOG}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
                    WHERE r.CREATED_BY <> :u AND l.BY_USER <> :u AND l.AT >= :since AND r.LEVELS LIKE :m
                      AND l.ACTION IN ('APPROVE', 'RETURN', 'REJECT') AND l.AT >= r.SUBMITTED_AT
                    ORDER BY l.AT DESC, l.ID DESC"""), {"u": user, "since": since, "n": int(limit), "m": f'%"{key}"%'}).mappings():
                word = {"APPROVE": "approved", "RETURN": "returned to the maker", "REJECT": "rejected"}[x["ACTION"]]
                items.append({"ID": f"cp-dec-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                              "TITLE": f"REQ-{x['REQ_ID']} {x['GRID']} " + ("part " if str(x["COMMENT"] or "").startswith("part:") else "")
                                       + f"{word} by {x['BY_NAME'] or x['BY_USER']}",
                              "MESSAGE": ("no action needed" if x["STATUS"] != "PARKED" else "the rest may still wait for you")
                                         + (f" — {x['COMMENT']}" if x["COMMENT"] else ""),
                              "AT": _at(x["AT"]), "LINK": f"/reports/cont-plan?tab=approve&req={x['REQ_ID']}"})
        if admin:                                       # a top-level approver's own change, written without approval
            for x in conn.execute(text(f"""
                    SELECT TOP (:n) l.ID, l.REQ_ID, l.BY_USER, l.BY_NAME, l.BY_MOBILE, l.AT, l.COMMENT, r.GRID
                    FROM [{LOG}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
                    WHERE l.ACTION = 'NO_APPROVAL' AND l.BY_USER <> :u AND l.AT >= :since
                      AND l.COMMENT LIKE 'made by the top-level approver%'
                    ORDER BY l.AT DESC, l.ID DESC"""), {"u": user, "since": since, "n": int(limit)}).mappings():
                items.append({"ID": f"cp-top-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                              "TITLE": f"REQ-{x['REQ_ID']} {x['GRID']} written by top approver {x['BY_NAME'] or x['BY_USER']}",
                              "MESSAGE": "no approval needed — " + str(x["COMMENT"] or "").split(" — ")[0],
                              "AT": _at(x["AT"]), "LINK": f"/reports/cont-plan?tab=mine&req={x['REQ_ID']}"})
    return items


def _plans_out(r: Dict[str, Any], g: Dict[str, Any], per: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]],
               live: Dict[Tuple[str, str], Dict[str, float]]) -> List[Dict[str, Any]]:
    """The plans of a request as the window draws them: per value was / live now / new, out of date or not."""
    plans_out = []
    for (s, m), vals in per.items():
        now = live[(s, m)]
        base = next(iter(vals.values()))["SIG"]
        new = {v: x["NEW"] for v, x in vals.items()}
        plans_out.append({
            "ST_CD": s, "MAJ_CAT": m, "OUT_OF_DATE": plan_sig(now) != base and r["STATUS"] in OPEN,
            "TOTAL": round(sum(totals(new, g["SIZE"]).values()) if not g["SIZE"] else max(totals(new, True).values()), 6),
            # sizes in wearing order, values as the plan reads (biggest share first)
            "VALUES": [{"VALUE": v, "WAS": x["OLD"], "NOW": now.get(v), "NEW": x["NEW"]} for v, x in sorted(
                vals.items(), key=lambda kv: ((size_set(kv[0]), _size_order(kv[0])) if g["SIZE"]
                                              else (-(kv[1]["OLD"] or 0), -kv[1]["NEW"], kv[0])))],
            "MAX_MOVE": round(max(abs(x["NEW"] - (x["OLD"] or 0)) for x in vals.values()) * 100, 2)})
    return plans_out


def _mc_rows(keys: Dict[Tuple[str, str], Dict[str, Any]], shown: set) -> List[Dict[str, Any]]:
    """One row per MAJ_CAT of a big request (of the plans the user may see): plans, stores, CO, values, biggest move."""
    by: Dict[str, Dict[str, Any]] = {}
    for (s, m), x in keys.items():
        if (s, m) not in shown:
            continue
        d = by.setdefault(m, {"MAJ_CAT": m, "PLANS": 0, "STORES": 0, "HAS_CO": False, "VALUES": 0, "MAX_MOVE": 0.0})
        d["PLANS"] += 1
        d["VALUES"] += x["VALUES"]
        d["MAX_MOVE"] = max(d["MAX_MOVE"], x["MOVE"])
        if s == CO:
            d["HAS_CO"] = True
        else:
            d["STORES"] += 1
    return sorted(by.values(), key=lambda d: d["MAJ_CAT"])


def request_detail(conn, req_id: int, user: Optional[str] = None, roles: Iterable[str] = (), mobile: str = "",
                   has_right: bool = True, allow=None, full: Optional[bool] = None,
                   keys: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None) -> Dict[str, Any]:
    """A request with its plans (was / live now / new per value, out of date or not), its
    levels, dated changes, e-mails and the log; for a user, whether they can decide it now.
    full: None = by size — a request of more than FULL_PLANS plans comes as one row per MAJ_CAT (PAGED, MAJ_CAT_ROWS;
    plans empty, out_of_date None): its window asks the plans of a MAJ_CAT (request_plans) and the out-of-date check
    (stale_counts) on their own (2026-12-14: REQ-29, 1.26 L plans, sent 40 MB and drew 4.7 L rows — the window hung);
    True = every plan (a small request's mails and Excel); False = the rows per MAJ_CAT. keys = its _plan_keys when the
    caller has read them. allow(ST_CD, MAJ_CAT) = the user's data scope: someone else's request shows only the plans
    in it (plans_hidden = how many not)."""
    r = _req(conn, req_id)
    g = grid(conn, r["GRID"])
    keys = _plan_keys(conn, req_id) if keys is None else keys
    every = list(keys)
    scoped = allow is not None and not (user is not None and r["CREATED_BY"] == user)
    shown = {k for k in every if allow(*k)} if scoped else set(every)
    paged = len(keys) > FULL_PLANS if full is None else not full
    if paged:
        plans_out, stale, mc_rows = [], None, _mc_rows(keys, shown)
    else:
        per = _lines_by_plan(conn, req_id, show=True)
        plans_all = _plans_out(r, g, per, _live_of(conn, g, per))
        stale = sum(1 for p in plans_all if p["OUT_OF_DATE"])
        plans_out = [p for p in plans_all if (p["ST_CD"], p["MAJ_CAT"]) in shown] if scoped else plans_all
        mc_rows = None
    bym = "BY_MOBILE" if "BY_MOBILE" in _cols(conn, LOG) else "NULL AS BY_MOBILE"
    log = [{**dict(x), "AT": _at(x["AT"])} for x in conn.execute(text(
        f"SELECT LEVEL, ACTION, BY_USER, BY_NAME, {bym}, AT, COMMENT FROM [{LOG}] WITH (NOLOCK) WHERE REQ_ID = :r "
        f"ORDER BY AT, ID"), {"r": req_id}).mappings().all()]
    mails = [{**dict(x), "AT": _at(x["AT"])} for x in conn.execute(text(
        f"SELECT EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT FROM [{NOTIFY}] WITH (NOLOCK) WHERE REQ_ID = :r "
        f"ORDER BY AT DESC, ID DESC"),
        {"r": req_id}).mappings().all()] if _exists(conn, NOTIFY) else []
    out = {**_row_out(r), "size": g["SIZE"], "plans": plans_out, "log": log, "emails": mails,
           "periods": period_list(conn, req_id=req_id) if r["KIND"] == DATED else [],
           "out_of_date": stale, "PAGED": paged, "PLAN_COUNT": len(shown), "MAJ_CAT_ROWS": mc_rows}
    if scoped:
        out["plans_hidden"] = len(every) - len(shown)
    out["DECIDED"] = decided(conn, r) if r["STATUS"] not in ("DRAFT",) else None
    lvl = next_level(r)
    if lvl and any(not a.get("WHOLE", True) for a in lvl.get("APPROVERS") or []):
        # the waiting level is split by data scope: each approver's part, approved or not
        who, held = _level_progress(conn, r, lvl, every)
        done = {p["MOBILE"] for p in who.values()} | {p["USERNAME"].lower() for p in who.values()}
        out["PARTS"] = [{"LABEL": a["LABEL"], "PART": a.get("PART"), "PLANS": a.get("PLANS"),
                         "DONE": a["MOBILE"] in done or a["USERNAME"].lower() in done} for a in lvl["APPROVERS"]]
        out["PLANS_LEFT"] = sum(1 for k in every if k not in held)
    if lvl and lvl.get("ALL"):
        left = _left(conn, r, lvl, every)
        open_ = {int(x["LEVEL"]) for x in left["LEVELS"]}
        out["WAITING_LEVELS"] = [{"LEVEL": x["LEVEL"], "NAME": x["NAME"], "DONE": int(x["LEVEL"]) not in open_}
                                 for x in lvl.get("LEVELS") or []]
        if out.get("PARTS"):
            out["PLANS_LEFT"] = len(left["ITEMS"])
    if user is not None:
        ok, why = may_decide(conn, r, user, roles, mobile) if r["STATUS"] == "PARKED" else (False, "")
        if ok and not has_right:                        # named at the level, but the role cannot approve
            ok, why = False, ("You are an approver of this level, but your role has no 'Approve / return / reject' right "
                              "on CONT% Plan — ask an admin to tick it (Settings → Roles).")
        out.update(CAN_DECIDE=ok, WHY_NOT=why, MINE=r["CREATED_BY"] == user)
        if ok and out.get("PARTS"):                     # what this approver's approval covers
            from app.services import cont_plan_people as cpp
            mine = cpp.part(_person_of(user, mobile), every) if not cpp.is_admin(roles) else every
            out["MY_PART"] = cpp.part_text(mine)
    return out


def light_detail(conn, req_id: int) -> Dict[str, Any]:
    """A big request for its mails and its mail review page: request_detail without its plans, with KEYS (_plan_keys)
    and STALE (the plans out of date, while it is open). REQ-39 (17 L value lines) with every plan in memory, once per
    mail run, held the app's only Python process for minutes (2026-12-14)."""
    keys = _plan_keys(conn, req_id)
    d = request_detail(conn, req_id, full=False, keys=keys)
    stale = _stale_of(conn, grid(conn, d["GRID"]), keys) if d["STATUS"] in OPEN else set()
    return {**d, "KEYS": keys, "STALE": stale, "out_of_date": len(stale)}


def _stale_of(conn, g: Dict[str, Any], keys: Dict[Tuple[str, str], Dict[str, Any]]) -> set:
    """The plans (_plan_keys) whose live plan changed since the request was made (BASE_SIG)."""
    live = _live_of(conn, g, keys)
    return {k for k, x in keys.items() if plan_sig(live[k]) != x["SIG"]}


def request_plans(conn, req_id: int, mc: str, user: Optional[str] = None, allow=None) -> Dict[str, Any]:
    """The plans of one MAJ_CAT of a request, drawn as request_detail draws them — a big request's window asks them
    when a MAJ_CAT is opened (2026-12-14). allow = the user's data scope (someone else's request: only its plans)."""
    r = _req(conn, req_id)
    g = grid(conn, r["GRID"])
    mine = user is not None and r["CREATED_BY"] == user
    per = _lines_by_plan(conn, req_id, mc, show=True)
    hidden = 0
    if allow is not None and not mine:
        n = len(per)
        per = {k: v for k, v in per.items() if allow(*k)}
        hidden = n - len(per)
    plans = _plans_out(r, g, per, _live_of(conn, g, per))
    return {"REQ_ID": req_id, "GRID": r["GRID"], "MAJ_CAT": _skey(mc), "STATUS": r["STATUS"], "size": g["SIZE"],
            "MINE": mine, "plans": plans, "out_of_date": sum(1 for p in plans if p["OUT_OF_DATE"]), "plans_hidden": hidden}


def stale_counts(conn, req_id: int, user: Optional[str] = None, allow=None) -> Dict[str, Any]:
    """Out of date: the plans of an open request whose live plan changed since it was made (BASE_SIG) — TOTAL over
    every plan (the approval refuses the request while any is), BY_MAJ_CAT over the plans the user may see. One read
    of the plan table for a whole-grid request; a big request's window asks it once it is open, the monthly-plan run
    before it skips a load with the same numbers (2026-12-14)."""
    t0 = time.time()
    r = _req(conn, req_id)
    mine = user is not None and r["CREATED_BY"] == user
    out: Dict[str, Any] = {"REQ_ID": req_id, "OPEN": r["STATUS"] in OPEN, "MINE": mine, "TOTAL": 0, "BY_MAJ_CAT": {},
                           "PLANS": 0, "SECONDS": 0.0}
    if not out["OPEN"]:
        return out
    keys = _plan_keys(conn, req_id)
    stale = _stale_of(conn, grid(conn, r["GRID"]), keys)
    scoped = allow is not None and not mine
    out["TOTAL"] = len(stale)
    for k in keys:
        if k in stale and (not scoped or allow(*k)):
            out["BY_MAJ_CAT"][k[1]] = out["BY_MAJ_CAT"].get(k[1], 0) + 1
    out.update(PLANS=len(keys), SECONDS=round(time.time() - t0, 1))
    return out


def history(conn, grid_name: Optional[str] = None, mc: Optional[str] = None, st: Optional[str] = None,
            limit: int = 2000) -> List[Dict[str, Any]]:
    if not _exists(conn, HIST):
        return []
    where, p = [], {"n": int(limit)}
    for col, val, key in (("GRID", grid_name, "g"), ("MAJ_CAT", mc, "m"), ("ST_CD", st, "s")):
        if val:
            where.append(f"{col} = :{key}")
            p[key] = _skey(val)
    rows = conn.execute(text(f"SELECT TOP (:n) * FROM [{HIST}] WITH (NOLOCK) {'WHERE ' + ' AND '.join(where) if where else ''} "
                             f"ORDER BY AT DESC, ID DESC"), p).mappings().all()
    return [{**dict(x), "AT": _at(x["AT"])} for x in rows]


# ── Settings › Approvals (services/approvals/connectors/cont_plan.py) ─────────
def in_scope(conn, rows: List[Dict[str, Any]], scope) -> List[Dict[str, Any]]:
    """Someone else's requests that hold plans of the user's data scope (the approval list, the bell)."""
    from app.services.cont_plan_people import allows
    if scope is None or getattr(scope, "unlimited", False):
        return rows
    keep = []
    for r in rows:
        plans = conn.execute(text(f"SELECT DISTINCT ST_CD, MAJ_CAT FROM [{LINE}] WHERE REQ_ID = :r"), {"r": r["REQ_ID"]}).fetchall()
        if not plans or any(allows(scope, s, m) for s, m in plans):
            keep.append(r)
    return keep


def approval_requests(conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    """Every submitted request in the shape Settings › Approvals › Requests lists all modules in."""
    from app.services.approvals import engines
    if not _exists(conn, REQ):
        return []
    where, p = "WHERE STATUS <> 'DRAFT'", {"n": int(limit)}
    if status:
        where += " AND STATUS = :s"
        p["s"] = str(status).upper()
    out = []
    for r in conn.execute(text(f"SELECT TOP (:n) * FROM [{REQ}] WITH (NOLOCK) {where} ORDER BY UPDATED_AT DESC, REQ_ID DESC"),
                          p).mappings().all():
        r = dict(r)
        lv = json.loads(r.get("LEVELS") or "[]")
        first, nl = (lv[0] if lv else {}), next_level(r)
        if first.get("ENGINE"):
            eng, st = first.get("ENGINE_NAME"), f"{first.get('SET_CODE')} · {first.get('SET_NAME')}"
        elif lv:
            eng, st = ("Any one above (before sets)" if first.get("POOL") else "Level by level (before sets)"), None
        else:
            eng, st = ("No approval needed" if r.get("SUBMITTED_AT") and r["STATUS"] != "WITHDRAWN" else None), None
        out.append({"MODULE": "CONT_PLAN", "MODULE_NAME": "CONT% Plan", "REF": r["REQ_ID"], "REF_TEXT": f"REQ-{r['REQ_ID']}",
                    "TITLE": f"{r['GRID']} · {r['PLANS']} plan(s)" + (f", {r['STORES']} store(s)" if r["STORES"] else "")
                             + (" + CO (national)" if r.get("HAS_CO") else ""),
                    "MAKER": r.get("CREATED_NAME") or r["CREATED_BY"], "STATUS": r["STATUS"], "SET": st, "ENGINE": eng,
                    "ROW": first.get("ROW"), "WAITING_FOR": engines.waiting(nl) if nl else None,
                    "SUBMITTED_AT": _at(r.get("SUBMITTED_AT")), "UPDATED_AT": _at(r.get("UPDATED_AT")),
                    "LINK": f"/reports/cont-plan?tab={'approve' if r['STATUS'] == 'PARKED' else 'mine'}&req={r['REQ_ID']}",
                    "CAN_REROUTE": r["STATUS"] == "PARKED"})
    return out


def reroute(engine, user: str, name: Optional[str], req_id: int, mobile: str = "") -> Dict[str, Any]:
    """An admin sends a waiting request to TODAY's approval settings (an approver left, a set
    changed): its route is worked out again for its maker, the approvals so far start again
    (SUBMITTED_AT now — earlier mail links stop working) and the new approvers are mailed. A
    change that today needs no approval is not written here: the maker withdraws and submits it."""
    from app.services import cont_plan_people as cpp
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if r["STATUS"] != "PARKED":
            raise ValueError(f"REQ-{req_id} is not waiting for approval.")
        g = grid(conn, r["GRID"])
        per = _lines_by_plan(conn, req_id)
        maker = next(iter(cpp.people(usernames=[r["CREATED_BY"]]).values()), None) or {}
        rt = _route(conn, g, _stats(conn, req_id), per.keys(), r["CREATED_BY"], maker.get("MOBILE", ""), maker.get("ROLES") or [])
        if rt.get("DIRECT"):
            raise ValueError(f"Under today's settings REQ-{req_id} needs no approval ("
                             + (rt.get("NOTE") or f"made by {rt['DIRECT']}") + ") — ask the maker to withdraw it and submit it again.")
        at = now_ist()
        conn.execute(text(f"UPDATE [{REQ}] SET LEVELS = :lv, LEVEL_DONE = 0, SUBMITTED_AT = :at, UPDATED_AT = :at WHERE REQ_ID = :r"),
                     {"lv": json.dumps(rt["ENTRIES"]), "at": at, "r": req_id})
        first = rt["ENTRIES"][0]
        _log(conn, req_id, "REROUTE", user, name, comment=(f"sent to today's approval settings: set {first['SET_CODE']} · "
                                                         f"{first['ENGINE_NAME']} (row {first['ROW']}) — approvals start again")[:1000],
             mobile=mobile)
        out = request_detail(conn, req_id)
    _notify(engine, [{"EVENT": "SUBMIT", "REQ_ID": req_id, "BY": name or user,
                      "COMMENT": "re-routed by an admin to today's approval settings"}])
    return out
