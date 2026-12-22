"""
Generate BDC — the SAP BDC files from open pending (ARS_PEND_ALC), one type per run: FRESH, GRT, FA, CONS.
Spec: frontend/public/docs/manual/pendalc.md › 5. Create BDC.

    parse_stores(v)            a typed / pasted store list → clean codes (upper, no repeats)
    check_stores(conn, codes, type)  each store against VW_MASTER_STORE: LISTING = 1 → used;
                               anything else → skipped, with the reason (LISTING 0, not in master).
                               FA / CONS: against the FA & CONS Store Master (ACTIVE 1 → used)
    preview(conn, …)           per store × SRC RDC: lines / units the next BDC takes, units
                               held by a dispatch control, units already in an open BDC
    generate(eng, …)           one run, one BDC type:
                                 lock (one Generate BDC at a time, any server)
                                 → stores checked → lines read → GRT: bins from BIN2BIN
                                 → BDC NO per SRC RDC (+ one more for its separate BDC)
                                 → ONE transaction: stamp + history (+ bins) + operations log
                                   for every BDC (all saved or none)
                                 → ZIP with one CSV per BDC, kept in uploads/bdc_files
    file_table(…)              the file layout (FRESH / FA / CONS 9 columns, GRT PTL 8 columns),
                               shared with the Open BDC Report re-download

FRESH = ALLOC_TYPE 'FRESH' or blank (rows written before Fresh / GRT existed are fresh).
GRT   = ALLOC_TYPE 'GRT'. Its file carries the warehouse BIN: lines approved from a BIN2BIN
        session ('BBA-<id>') take the session's bins (ARS_BBA_ALIGNED, bin order, capped at
        the open pending); any qty without a bin gets a line with BIN blank.
FA / CONS = ALLOC_TYPE 'FA' / 'CONS' — the FA & CONS module's lines (central pending, 2026-11-30). Same
        file as FRESH; the stores are those ACTIVE 1 on the FA & CONS Store Master (ARS_FACONS_STORE_LIST)
        — FA & CONS stores are not all LISTING = 1 in the clothing store master.

Separate BDC (2026-11-26): pending of a MAJ_CAT on BDC Hold › Separate BDC
(ARS_SEPARATE_BDC_MAJ_CAT — liquid / damage-prone stock) goes in a BDC of its own: per SRC
RDC a second BDC NO and file (…_<SRC>_SEPARATE_…csv), FRESH and GRT alike. It is sent, not held.
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import pend_alc_service as P
from app.services.pend_alc_service import (
    BDC_HISTORY_TABLE,
    PEND_ALC_TABLE,
    src_rdc_sql,
)

ALLOC_TYPES = ("FRESH", "GRT", "FA", "CONS")
FA_CONS_TYPES = ("FA", "CONS")
FACONS_STORES = "ARS_FACONS_STORE_LIST"    # FA & CONS Store Master: a FA / CONS BDC goes to its ACTIVE 1 stores
BIN_TABLE = "ARS_BDC_HISTORY_BIN"          # GRT BDC lines per bin (the file's BIN rows)
STORE_VIEW = "VW_MASTER_STORE"             # listed stores only (LISTING = 1)
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"
BBA_ALIGNED = "ARS_BBA_ALIGNED"
BBA_PREFIX = "BBA-"
LOCK_RESOURCE = "ars_pend_bdc_generate"
MAX_STORES = 1500                          # bind-parameter room (SQL Server allows 2,100)
FILE_ROOT = Path(__file__).resolve().parents[2] / "uploads" / "bdc_files"

FRESH_HEADERS = ["Serial No", "BDC DATE", "BDC NO", "VENDOR", "MATERIAL NO",
                 "BDC-QTY", "RECEIVING STORE", "Picking Date", "Remark"]
GRT_HEADERS = ["Serial No", "BDC DATE", "BDC NO", "VENDOR", "MATERIAL NO",
               "QUANTITY", "RECEIVING STORE", "BIN"]

_T = PEND_ALC_TABLE
_T_SRC = src_rdc_sql()

# ── which open pending a BDC may take ─────────────────────────────────────────
# Excludes (SRC_RDC, ST_CD, ARTICLE) combos that already have an open BDC
# awaiting DO. A partial DO turns the prior history row CLOSED_PARTIAL (see
# apply_do_deductions), so it no longer matches — the rest flows into the next BDC.
NO_OPEN_BDC_PREDICATE = (
    f"NOT EXISTS ("
    f"  SELECT 1 FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)"
    f"  WHERE {src_rdc_sql('h')} = {src_rdc_sql(_T)}"
    f"    AND ISNULL(h.ST_CD,'') = ISNULL({_T}.ST_CD,'')"
    f"    AND h.ARTICLE_NUMBER = {_T}.ARTICLE_NUMBER"
    f"    AND h.STATUS = 'OPEN'"
    f")"
)

ALL_STORES = "ALL"   # STORE = 'ALL' in a store-keyed hold table = every store (2026-11-23)

# Dispatch-control exclusions (2026-07-18): three tables keep controlled stock
# from being dispatched. Each is a correlated EXISTS against the pending row;
# Generate BDC ANDs the NOT forms, the Dispatch-control gap report the EXISTS
# forms. DIV is resolved from MAJ_CAT via ARS_MSA_GEN_ART.
# A rule with VALID_FROM / VALID_TO (BDC Hold, 2026-11-23) holds only while today (IST,
# the server clock) is inside its period; blank = no limit (permanent). Tables without
# the columns (before BDC Hold first wrote them) hold always, as before.
PERIOD_COLS = ("VALID_FROM", "VALID_TO")
TODAY_SQL = "CAST(SYSDATETIME() AS DATE)"


def period_sql(alias: str) -> str:
    """' AND <alias>'s rule is in force today'."""
    return (f" AND ({alias}.VALID_FROM IS NULL OR {alias}.VALID_FROM <= {TODAY_SQL})"
            f" AND ({alias}.VALID_TO IS NULL OR {alias}.VALID_TO >= {TODAY_SQL})")


def _match_article_hold(period: bool = False) -> str:
    return (f"EXISTS (SELECT 1 FROM ARS_HOLD_ARTICLE_BDC h WITH (NOLOCK) "
            f"WHERE h.GEN_ART_NUMBER = {_T}.GEN_ART_NUMBER "
            f"AND ISNULL(h.CLR,'') = ISNULL({_T}.CLR,''){period_sql('h') if period else ''})")


def _match_div_delete(period: bool = False) -> str:
    return (f"EXISTS (SELECT 1 FROM ARS_DIVISION_DELETE_BDC dd WITH (NOLOCK) "
            f"JOIN (SELECT DISTINCT MAJ_CAT, DIV FROM ARS_MSA_GEN_ART) m "
            f"ON m.MAJ_CAT = {_T}.MAJ_CAT "
            f"WHERE dd.STORE IN (ISNULL({_T}.ST_CD,''), '{ALL_STORES}') AND dd.DIV = m.DIV"
            f"{period_sql('dd') if period else ''})")


def _match_store_majcat(period: bool = False) -> str:
    return (f"EXISTS (SELECT 1 FROM ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC d WITH (NOLOCK) "
            f"WHERE d.STORE IN (ISNULL({_T}.ST_CD,''), '{ALL_STORES}') "
            f"AND d.MAJ_CAT = {_T}.MAJ_CAT{period_sql('d') if period else ''})")


# The plain forms (any rule, whatever its period) — what a rule COVERS.
MATCH_ARTICLE_HOLD = _match_article_hold()
MATCH_DIV_DELETE = _match_div_delete()
MATCH_STORE_MAJCAT = _match_store_majcat()
# (table, rule_label, plain match, period-aware builder). Order = precedence for display only.
DISPATCH_CONTROL = [
    ("ARS_HOLD_ARTICLE_BDC",               "ARTICLE_HOLD", MATCH_ARTICLE_HOLD, _match_article_hold),
    ("ARS_DIVISION_DELETE_BDC",            "DIV_DELETE",   MATCH_DIV_DELETE,   _match_div_delete),
    ("ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC", "STORE_MAJCAT", MATCH_STORE_MAJCAT, _match_store_majcat),
]


# ── separate BDC (2026-11-26) ───────────────────────────────────────────────────
# Liquid / damage-prone MAJ_CATs go in a BDC of their own: per SRC RDC Generate BDC makes a
# second BDC NO and file for the pending of these MAJ_CATs (FRESH and GRT alike). Kept on
# BDC Hold › Separate BDC (STORE = 'ALL' = every store), with a period like a hold rule.
# Not a hold: the lines are sent, only in their own BDC.
SEPARATE_TABLE = "ARS_SEPARATE_BDC_MAJ_CAT"
SEPARATE_TAG = "SEPARATE"               # in the file name and the Operations Log
# the first list (user, 2026-11-26): put in once, when the table is made; kept on the page after
SEPARATE_SEED = ("CLN_TOILET CLEANER", "CLN_GLASS CLEANER", "CLN_FLOOR CLEANER", "LS_BODY LOTION",
                 "LS_BODY_MOISTURIZER", "LS_FACE WASH", "CLN_DISH_WASH", "HAND WASH")
SEPARATE_SEED_NOTE = "First list 26-Nov-2026: liquid / damage-prone - own BDC"


def _match_separate(period: bool = False) -> str:
    return (f"EXISTS (SELECT 1 FROM {SEPARATE_TABLE} sb WITH (NOLOCK) "
            f"WHERE sb.STORE IN (ISNULL({_T}.ST_CD,''), '{ALL_STORES}') "
            f"AND sb.MAJ_CAT = {_T}.MAJ_CAT{period_sql('sb') if period else ''})")


MATCH_SEPARATE = _match_separate()      # any period — what a rule covers (BDC Hold counts)


def ensure_separate_table(conn) -> bool:
    """ARS_SEPARATE_BDC_MAJ_CAT, made the first time anything needs it, with the first list
    (every store). True when made now. Two servers racing: the one that loses finds it there."""
    t = f"dbo.{SEPARATE_TABLE}"
    if conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": t}).scalar():
        return False
    try:
        conn.execute(text(f"""
            CREATE TABLE {t} (
                ID         BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
                STORE      NVARCHAR(20)  NOT NULL DEFAULT '{ALL_STORES}',
                MAJ_CAT    NVARCHAR(100) NOT NULL,
                VALID_FROM DATE          NULL,
                VALID_TO   DATE          NULL,
                ADDED_BY   NVARCHAR(100) NULL,
                ADDED_AT   DATETIME2     NULL,
                NOTE       NVARCHAR(500) NULL
            )"""))
        conn.execute(text(f"INSERT INTO {t} (STORE, MAJ_CAT, ADDED_BY, ADDED_AT, NOTE) "
                          f"VALUES (:s, :m, 'SYSTEM', SYSDATETIME(), :n)"),
                     [{"s": ALL_STORES, "m": m, "n": SEPARATE_SEED_NOTE} for m in SEPARATE_SEED])
        conn.commit()
    except Exception:
        conn.rollback()
        if conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": t}).scalar():
            return False
        raise
    logger.info(f"[bdc-generate] {SEPARATE_TABLE} made with {len(SEPARATE_SEED)} MAJ_CATs for every store")
    return True


def separate_match(conn) -> Optional[str]:
    """'the pending row goes in the separate BDC' (a rule in force today), or None when the
    table is missing and cannot be made (then there is no separate BDC)."""
    try:
        ensure_separate_table(conn)
    except Exception as e:
        logger.warning(f"[bdc-generate] {SEPARATE_TABLE} missing and not made: {e}")
        return None
    return _match_separate(True)


def next_bdc_no(no: str) -> str:
    """The BDC NO after `no` in its series (FY-RDC-NNN → NNN + 1). The separate BDC of a SRC RDC
    takes the number after its main BDC: _get_next_allocation_no reads the saved numbers only."""
    head, _, tail = str(no).rpartition("-")
    if not head or not tail.isdigit():
        raise BdcError(f"Cannot count on from BDC NO '{no}'")
    return f"{head}-{int(tail) + 1:0{len(tail)}d}"


def has_period(conn, table: str) -> bool:
    return conn.execute(text("SELECT COL_LENGTH(:t, 'VALID_TO')"), {"t": table}).scalar() is not None


def existing_dispatch_controls(conn):
    """[(table, rule, match_sql)] for the control tables that exist, each match holding
    only rules in force today (when the table has VALID_FROM / VALID_TO). A missing
    control table never fails a BDC run — it means no exclusion for that rule."""
    out = []
    for tbl, rule, _plain, build in DISPATCH_CONTROL:
        try:
            if conn.execute(text("SELECT OBJECT_ID(:t,'U')"), {"t": tbl}).scalar():
                out.append((tbl, rule, build(has_period(conn, tbl))))
        except Exception:
            pass
    return out


def active_rules_where(conn, table: str, alias: str = "") -> str:
    """' WHERE <rule in force today>' for a control table that has the period columns,
    else '' (for readers that load the table themselves, e.g. SAP › BDC Creation)."""
    if not has_period(conn, table):
        return ""
    a = alias or table
    return " WHERE 1 = 1" + period_sql(a)


class BdcError(Exception):
    """A Generate BDC refusal the user can act on (shown as it is)."""


class BdcBusy(BdcError):
    """Another Generate BDC holds the lock."""


# ═══════════════════════════════════════════════════════════════════════════
#  small helpers
# ═══════════════════════════════════════════════════════════════════════════
def type_sql(col: str = "ALLOC_TYPE") -> str:
    """A pending / history row's BDC type: blank or NULL = FRESH."""
    return f"(CASE WHEN ISNULL({col},'') = '' THEN 'FRESH' ELSE UPPER({col}) END)"


def norm_type(v: Any) -> str:
    t = str(v or "FRESH").strip().upper()
    if t not in ALLOC_TYPES:
        raise BdcError(f"BDC type must be FRESH, GRT, FA or CONS, not '{v}'")
    return t


_STORE_RE = re.compile(r"^[A-Z0-9_]{1,20}$")


def parse_stores(v: Any) -> List[str]:
    """Store codes from a list or pasted text (comma / space / new line / tab /
    semicolon). Trimmed, upper case, repeats dropped, first order kept."""
    if v is None:
        return []
    parts = v if isinstance(v, (list, tuple, set)) else [v]
    out: List[str] = []
    seen = set()
    bad: List[str] = []
    for p in parts:
        for s in re.split(r"[\s,;]+", str(p or "")):
            s = s.strip().upper()
            if not s:
                continue
            if not _STORE_RE.match(s):
                bad.append(s)
                continue
            if s not in seen:
                seen.add(s)
                out.append(s)
    if bad:
        raise BdcError(f"{len(bad)} store code(s) are not valid: " + ", ".join(bad[:10])
                       + (" …" if len(bad) > 10 else ""))
    if len(out) > MAX_STORES:
        raise BdcError(f"{len(out):,} stores is more than one BDC run takes ({MAX_STORES:,})")
    return out


MAX_PICKS = 500                            # SRC RDC / MAJ_CAT values one run may pick


def as_list(v: Any) -> List[str]:
    """A SRC RDC / MAJ_CAT pick: one value, a comma list or a list → clean values
    (trimmed, repeats dropped). Empty = no filter. Spaces stay (MAJ_CATs have them)."""
    if v in (None, "", [], ()):
        return []
    parts = v if isinstance(v, (list, tuple, set)) else str(v).split(",")
    out: List[str] = []
    for p in parts:
        s = str(p or "").strip()
        if s and s not in out:
            out.append(s)
    if len(out) > MAX_PICKS:
        raise BdcError(f"{len(out):,} values picked — one BDC run takes at most {MAX_PICKS}")
    return out


def file_date_of(v: Any) -> _dt.date:
    """The BDC DATE: any day, Sunday too. Blank = today."""
    if v in (None, ""):
        return _dt.date.today()
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        raise BdcError(f"BDC date '{v}' is not a date (YYYY-MM-DD)")


def _in(prefix: str, values: Sequence[str], params: Dict[str, Any]) -> str:
    names = []
    for i, v in enumerate(values):
        k = f"{prefix}{i}"
        params[k] = v
        names.append(f":{k}")
    return ",".join(names)


def _material(art: Any) -> str:
    return str(art or "").strip().lstrip("0")


def _qty(v: Any) -> int:
    return int(round(float(v or 0)))


# ═══════════════════════════════════════════════════════════════════════════
#  schema (idempotent, outside any transaction)
# ═══════════════════════════════════════════════════════════════════════════
def ensure_schema(conn) -> None:
    """ARS_BDC_HISTORY.ALLOC_TYPE + FILE_DATE (nullable → metadata-only ALTER) and
    the GRT bin table. Rows written before 2026-11-23 have both NULL (= FRESH,
    file date = BDC_DATE)."""
    P.ensure_bdc_history_table(conn)
    conn.execute(text(f"""
        IF COL_LENGTH('dbo.{BDC_HISTORY_TABLE}', 'ALLOC_TYPE') IS NULL
            ALTER TABLE dbo.{BDC_HISTORY_TABLE} ADD [ALLOC_TYPE] NVARCHAR(10) NULL;
        IF COL_LENGTH('dbo.{BDC_HISTORY_TABLE}', 'FILE_DATE') IS NULL
            ALTER TABLE dbo.{BDC_HISTORY_TABLE} ADD [FILE_DATE] DATE NULL;
        IF OBJECT_ID('dbo.{BIN_TABLE}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{BIN_TABLE} (
                ID                BIGINT IDENTITY(1,1) NOT NULL,
                HISTORY_ID        BIGINT        NOT NULL,
                ALLOCATION_NUMBER NVARCHAR(50)  NOT NULL,
                SRC_RDC           NVARCHAR(20)  NOT NULL,
                ST_CD             NVARCHAR(20)  NULL,
                ARTICLE_NUMBER    NVARCHAR(30)  NOT NULL,
                BIN               NVARCHAR(60)  NOT NULL DEFAULT '',
                QTY               FLOAT         NOT NULL DEFAULT 0,
                CREATED_AT        DATETIME      NOT NULL DEFAULT GETDATE(),
                CONSTRAINT PK_{BIN_TABLE} PRIMARY KEY (ID)
            );
            CREATE INDEX IX_{BIN_TABLE}_hist  ON dbo.{BIN_TABLE} (HISTORY_ID);
            CREATE INDEX IX_{BIN_TABLE}_alloc ON dbo.{BIN_TABLE} (ALLOCATION_NUMBER);
        END
    """))
    conn.commit()
    ensure_separate_table(conn)


def _has_col(conn, table: str, col: str) -> bool:
    return conn.execute(text("SELECT COL_LENGTH(:t, :c)"),
                        {"t": f"dbo.{table}", "c": col}).scalar() is not None


# ═══════════════════════════════════════════════════════════════════════════
#  store check
# ═══════════════════════════════════════════════════════════════════════════
def check_stores(conn, stores: Sequence[str], alloc_type: str = "FRESH") -> Dict[str, Any]:
    """Each store against the listed-store master VW_MASTER_STORE.

    ok      = in the view with LISTING = 1 → the BDC is made for it
    skipped = everything else, with the reason: the store master's LISTING value
              when it is not 1, or 'not in the store master'. No BDC for these.
    A store master view that cannot be read stops the run (BdcError): without it
    no store can be checked.
    FA / CONS (central pending step 3): against the FA & CONS Store Master instead —
    ACTIVE 1 → ok; set 0 or not on it → skipped (check_facons_stores).
    """
    stores = list(stores or [])
    if not stores:
        return {"ok": [], "skipped": [], "stores": []}
    if str(alloc_type or "").strip().upper() in FA_CONS_TYPES:
        return check_facons_stores(conn, stores)
    found: Dict[str, Dict[str, Any]] = {}
    try:
        for i in range(0, len(stores), 1000):
            chunk = stores[i:i + 1000]
            params: Dict[str, Any] = {}
            rows = conn.execute(text(f"""
                SELECT UPPER(LTRIM(RTRIM(ST_CD))) AS ST_CD, ST_NM, RDC, HUB, LISTING
                  FROM dbo.{STORE_VIEW} WITH (NOLOCK)
                 WHERE UPPER(LTRIM(RTRIM(ST_CD))) IN ({_in('s', chunk, params)})
            """), params).fetchall()
            for r in rows:
                found.setdefault(r[0], {"st_cd": r[0], "st_nm": r[1], "rdc": r[2], "hub": r[3],
                                        "listing": r[4]})
    except Exception as e:
        raise BdcError(f"The store master view {STORE_VIEW} cannot be read, so the stores "
                       f"cannot be checked and no BDC is made: {str(e)[:300]}")

    master: Dict[str, Any] = {}
    missing = [s for s in stores if s not in found or str(found[s].get("listing")) != "1"]
    if missing:
        for i in range(0, len(missing), 1000):
            chunk = missing[i:i + 1000]
            params = {}
            for r in conn.execute(text(f"""
                SELECT UPPER(LTRIM(RTRIM(ST_CD))) AS ST_CD, MAX(CAST(LISTING AS NVARCHAR(20))) AS LISTING,
                       MAX(ST_NM) AS ST_NM, MAX(RDC) AS RDC
                  FROM dbo.{STORE_MASTER} WITH (NOLOCK)
                 WHERE UPPER(LTRIM(RTRIM(ST_CD))) IN ({_in('s', chunk, params)})
                 GROUP BY UPPER(LTRIM(RTRIM(ST_CD)))
            """), params).fetchall():
                master[r[0]] = {"listing": r[1], "st_nm": r[2], "rdc": r[3]}

    ok, skipped, every = [], [], []
    for s in stores:
        v = found.get(s)
        if v is not None and str(v.get("listing")) == "1":
            row = {**v, "listing": 1, "status": "OK", "reason": ""}
            ok.append(row)
        else:
            m = master.get(s)
            if m is None:
                reason = "Not in the store master"
                row = {"st_cd": s, "st_nm": None, "rdc": None, "hub": None, "listing": None}
            else:
                lv = m.get("listing")
                reason = (f"LISTING = {lv} in the store master (only LISTING = 1 gets a BDC)"
                          if lv not in (None, "") else "LISTING is blank in the store master")
                row = {"st_cd": s, "st_nm": m.get("st_nm"), "rdc": m.get("rdc"), "hub": None,
                       "listing": lv}
            row.update(status="SKIP", reason=reason)
            skipped.append(row)
        every.append(row)
    return {"ok": ok, "skipped": skipped, "stores": every}


def check_facons_stores(conn, stores: Sequence[str]) -> Dict[str, Any]:
    """FA / CONS BDC: each store against the FA & CONS Store Master (one ACTIVE 1 / 0 for FA and CONS).
    ok = ACTIVE 1; skipped = set 0, or not on it. Name / RDC from the clothing store master.
    `listing` carries the ACTIVE value so the page's column shows it. A Store Master that cannot be
    read stops the run (BdcError)."""
    found: Dict[str, Dict[str, Any]] = {}
    try:
        for i in range(0, len(stores), 1000):
            chunk = stores[i:i + 1000]
            params: Dict[str, Any] = {}
            for r in conn.execute(text(f"""
                SELECT UPPER(LTRIM(RTRIM(l.st_cd))) AS ST_CD, CAST(l.is_active AS INT) AS ACT, m.ST_NM, m.RDC
                  FROM dbo.{FACONS_STORES} l WITH (NOLOCK)
                  LEFT JOIN (SELECT UPPER(LTRIM(RTRIM(ST_CD))) AS ST_CD, MAX(ST_NM) AS ST_NM, MAX(RDC) AS RDC
                               FROM dbo.{STORE_MASTER} WITH (NOLOCK) GROUP BY UPPER(LTRIM(RTRIM(ST_CD)))) m
                    ON m.ST_CD = UPPER(LTRIM(RTRIM(l.st_cd)))
                 WHERE UPPER(LTRIM(RTRIM(l.st_cd))) IN ({_in('s', chunk, params)})
            """), params).fetchall():
                found[r[0]] = {"st_cd": r[0], "active": int(r[1] or 0), "st_nm": r[2], "rdc": r[3]}
    except Exception as e:
        raise BdcError(f"The FA & CONS Store Master ({FACONS_STORES}) cannot be read, so the stores "
                       f"cannot be checked and no FA / CONS BDC is made: {str(e)[:300]}")
    ok, skipped, every = [], [], []
    for s in stores:
        v = found.get(s)
        row = {"st_cd": s, "st_nm": (v or {}).get("st_nm"), "rdc": (v or {}).get("rdc"), "hub": None,
               "listing": (v or {}).get("active"), "master": "FA & CONS Store Master"}
        if v and v["active"] == 1:
            row.update(status="OK", reason="")
            ok.append(row)
        else:
            row.update(status="SKIP", reason=("ACTIVE = 0 on the FA & CONS Store Master (only ACTIVE 1 gets a "
                                              "FA / CONS BDC)" if v else "Not on the FA & CONS Store Master"))
            skipped.append(row)
        every.append(row)
    return {"ok": ok, "skipped": skipped, "stores": every}


# ═══════════════════════════════════════════════════════════════════════════
#  which lines
# ═══════════════════════════════════════════════════════════════════════════
def mc_spec(v: Any) -> Dict[str, List[str]]:
    """A MAJ_CAT pick: a value / list (= only these) or {"in": [...], "out": [...]}
    (out = leave these out of the BDC, for every store)."""
    if isinstance(v, dict):
        return {"in": as_list(v.get("in")), "out": as_list(v.get("out"))}
    return {"in": as_list(v), "out": []}


def _filters(alloc_type: str, stores: Optional[Sequence[str]], src_rdc: Any,
             maj_cat: Any, params: Dict[str, Any]) -> List[str]:
    """Every filter except the open-BDC lock and the dispatch controls.
    src_rdc: one value or several (as_list); maj_cat: see mc_spec; empty = all."""
    f = ["IS_CLOSED = 0", "PEND_QTY > 0", f"{type_sql('ALLOC_TYPE')} = :atype"]
    params["atype"] = alloc_type
    srcs, mc = as_list(src_rdc), mc_spec(maj_cat)
    if srcs:
        f.append(f"{_T_SRC} IN ({_in('rdc', srcs, params)})")
    if mc["in"]:
        f.append(f"MAJ_CAT IN ({_in('mc', mc['in'], params)})")
    if mc["out"]:
        f.append(f"ISNULL(MAJ_CAT,'') NOT IN ({_in('mco', mc['out'], params)})")
    if stores is not None:
        f.append(f"ISNULL(ST_CD,'') IN ({_in('st', stores, params)})")
    return f


PREVIEW_SUMS = ("lines", "units", "held_units", "open_bdc_units",
                "sep_lines", "sep_units", "sep_held_units", "sep_open_bdc_units")


def preview(conn, alloc_type: str, stores: Optional[Sequence[str]],
            src_rdc: Any = None, maj_cat: Any = None) -> Dict[str, Any]:
    """Per store × SRC RDC: what the next BDC of this type takes (lines / units),
    what a dispatch control holds back, what an open BDC already covers — and the part of
    each that is a Separate BDC MAJ_CAT (sep_*: in the separate BDC)."""
    alloc_type = norm_type(alloc_type)
    if stores is not None and not stores:
        return {"rows": [], "totals": {k: 0 for k in PREVIEW_SUMS}}
    params: Dict[str, Any] = {}
    where = " AND ".join(_filters(alloc_type, stores, src_rdc, maj_cat, params))
    controls = existing_dispatch_controls(conn)
    held = " OR ".join(m for _, _, m in controls) or "1 = 0"
    sep = separate_match(conn) or "1 = 0"
    rows = conn.execute(text(f"""
        WITH f AS (
            SELECT ISNULL(ST_CD,'') AS ST_CD, {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, PEND_QTY,
                   CASE WHEN {NO_OPEN_BDC_PREDICATE} THEN 0 ELSE 1 END AS IN_BDC,
                   CASE WHEN {held} THEN 1 ELSE 0 END AS HELD,
                   CASE WHEN {sep} THEN 1 ELSE 0 END AS SEP
              FROM {_T} WITH (NOLOCK)
             WHERE {where}
        )
        SELECT ST_CD, SRC_RDC,
               COUNT(DISTINCT CASE WHEN IN_BDC = 0 AND HELD = 0 THEN ARTICLE_NUMBER END) AS LINES,
               SUM(CASE WHEN IN_BDC = 0 AND HELD = 0 THEN PEND_QTY ELSE 0 END)          AS UNITS,
               SUM(CASE WHEN IN_BDC = 0 AND HELD = 1 THEN PEND_QTY ELSE 0 END)          AS HELD_UNITS,
               SUM(CASE WHEN IN_BDC = 1 THEN PEND_QTY ELSE 0 END)                       AS OPEN_BDC_UNITS,
               COUNT(DISTINCT CASE WHEN IN_BDC = 0 AND HELD = 0 AND SEP = 1 THEN ARTICLE_NUMBER END) AS SEP_LINES,
               SUM(CASE WHEN IN_BDC = 0 AND HELD = 0 AND SEP = 1 THEN PEND_QTY ELSE 0 END)          AS SEP_UNITS,
               SUM(CASE WHEN IN_BDC = 0 AND HELD = 1 AND SEP = 1 THEN PEND_QTY ELSE 0 END)          AS SEP_HELD_UNITS,
               SUM(CASE WHEN IN_BDC = 1 AND SEP = 1 THEN PEND_QTY ELSE 0 END)                       AS SEP_OPEN_BDC_UNITS
          FROM f
         GROUP BY ST_CD, SRC_RDC
         ORDER BY ST_CD, SRC_RDC
    """), params).fetchall()
    out = [{"st_cd": r[0], "src_rdc": r[1], "lines": int(r[2] or 0), "units": float(r[3] or 0),
            "held_units": float(r[4] or 0), "open_bdc_units": float(r[5] or 0),
            "sep_lines": int(r[6] or 0), "sep_units": float(r[7] or 0),
            "sep_held_units": float(r[8] or 0), "sep_open_bdc_units": float(r[9] or 0)} for r in rows]
    tot = {k: sum(x[k] for x in out) for k in PREVIEW_SUMS}
    return {"rows": out, "totals": tot}


def filter_values(conn, alloc_type: str, stores: Optional[Sequence[str]],
                  src_rdc: Any = None, maj_cat: Any = None) -> Dict[str, List[Dict[str, Any]]]:
    """The SRC RDC and MAJ_CAT choices for the page's two pickers: distinct values
    with something to send (open pending of the type, not in an open BDC, not held),
    with lines / units / stores. Each list comes from the rows the OTHER picker leaves
    (filters cascade, Table Standard 5.7): SRC RDC honours MAJ_CAT, MAJ_CAT honours
    SRC RDC; both honour the type and the store list (None = every store)."""
    alloc_type = norm_type(alloc_type)
    if stores is not None and not stores:
        return {"src_rdc": [], "maj_cat": []}
    controls = [f"NOT {m}" for _, _, m in existing_dispatch_controls(conn)]
    out: Dict[str, List[Dict[str, Any]]] = {}
    for name, key, o_src, o_mc in (("src_rdc", _T_SRC, None, maj_cat),
                                   ("maj_cat", "ISNULL(MAJ_CAT,'')", src_rdc, None)):
        params: Dict[str, Any] = {}
        f = _filters(alloc_type, stores, o_src, o_mc, params) + [NO_OPEN_BDC_PREDICATE] + controls
        rows = conn.execute(text(f"""
            SELECT {key} AS V,
                   COUNT(DISTINCT CONCAT({_T_SRC}, '|', ISNULL(ST_CD,''), '|', ARTICLE_NUMBER)) AS LINES,
                   SUM(PEND_QTY) AS UNITS, COUNT(DISTINCT ISNULL(ST_CD,'')) AS STORES
              FROM {_T} WITH (NOLOCK)
             WHERE {" AND ".join(f)}
             GROUP BY {key}
            HAVING SUM(PEND_QTY) > 0
             ORDER BY 1
        """), params).fetchall()
        out[name] = [{"value": str(r[0] or ""), "lines": int(r[1] or 0), "units": float(r[2] or 0),
                      "stores": int(r[3] or 0)} for r in rows if str(r[0] or "")]
    return out


HELD_LABELS = {"ARTICLE_HOLD": "article hold", "DIV_DELETE": "division delete",
               "STORE_MAJCAT": "store × MAJ_CAT"}


def _held_cases(controls) -> Tuple[str, str]:
    """(rule, key) SQL for a pending row a dispatch control holds back — the first
    matching rule in DISPATCH_CONTROL order, and what it matched: GEN_ART / CLR for
    an article hold, the DIV for a division delete, the MAJ_CAT for store × MAJ_CAT.
    NULL when no control matches. Correlated on the full table name, like the matches."""
    rule, key = [], []
    for _, r, m in controls:
        rule.append(f"WHEN {m} THEN '{r}'")
        if r == "ARTICLE_HOLD":
            key.append(f"WHEN {m} THEN CONCAT(ISNULL({_T}.GEN_ART_NUMBER,''), ' / ', ISNULL({_T}.CLR,''))")
        elif r == "DIV_DELETE":
            per = period_sql('dd') if 'VALID_TO' in m else ''
            key.append(f"""WHEN {m} THEN (SELECT TOP 1 dd.DIV FROM ARS_DIVISION_DELETE_BDC dd WITH (NOLOCK)
                              JOIN (SELECT DISTINCT MAJ_CAT, DIV FROM ARS_MSA_GEN_ART) gm ON gm.MAJ_CAT = {_T}.MAJ_CAT
                             WHERE dd.STORE IN (ISNULL({_T}.ST_CD,''), '{ALL_STORES}') AND dd.DIV = gm.DIV{per})""")
        else:
            key.append(f"WHEN {m} THEN {_T}.MAJ_CAT")
    if not rule:
        return "CAST(NULL AS NVARCHAR(20))", "CAST(NULL AS NVARCHAR(200))"
    return f"CASE {' '.join(rule)} END", f"CASE {' '.join(key)} END"


def held_by_store(conn, alloc_type: str, stores: Optional[Sequence[str]],
                  src_rdc: Any = None, maj_cat: Any = None) -> Dict[str, List[Dict[str, Any]]]:
    """Why units are held back, per store: {st_cd: [{rule, label, keys, lines, units}]}
    — only pending the BDC would otherwise take (open, type, filters, not in an open BDC).
    keys = what matched (DIVs / MAJ_CATs / GEN_ART / CLR), largest first."""
    alloc_type = norm_type(alloc_type)
    controls = existing_dispatch_controls(conn)
    if not controls or (stores is not None and not stores):
        return {}
    rule_sql, key_sql = _held_cases(controls)
    params: Dict[str, Any] = {}
    f = _filters(alloc_type, stores, src_rdc, maj_cat, params) + [NO_OPEN_BDC_PREDICATE]
    f.append("(" + " OR ".join(m for _, _, m in controls) + ")")
    rows = conn.execute(text(f"""
        WITH h AS (
            SELECT ISNULL(ST_CD,'') AS ST_CD, {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, PEND_QTY,
                   {rule_sql} AS RULE_HIT, {key_sql} AS HELD_KEY
              FROM {_T} WITH (NOLOCK)
             WHERE {" AND ".join(f)}
        )
        SELECT ST_CD, RULE_HIT, ISNULL(HELD_KEY,''),
               COUNT(DISTINCT CONCAT(SRC_RDC, '|', ARTICLE_NUMBER)) AS LINES, SUM(PEND_QTY) AS UNITS
          FROM h
         GROUP BY ST_CD, RULE_HIT, ISNULL(HELD_KEY,'')
    """), params).fetchall()
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for st, rule, key, lines, units in rows:
        g = out.setdefault(st, {}).setdefault(rule, {"rule": rule, "label": HELD_LABELS.get(rule, rule),
                                                     "keys": [], "lines": 0, "units": 0.0})
        g["lines"] += int(lines or 0)
        g["units"] += float(units or 0)
        if key:
            g["keys"].append((key, float(units or 0)))
    order = [c[1] for c in DISPATCH_CONTROL]
    res: Dict[str, List[Dict[str, Any]]] = {}
    for st, rules in out.items():
        lst = []
        for r in sorted(rules, key=lambda x: order.index(x) if x in order else 99):
            g = rules[r]
            g["keys"] = [k for k, _ in sorted(g["keys"], key=lambda kv: -kv[1])]
            lst.append(g)
        res[st] = lst
    return res


def store_lines(conn, alloc_type: str, st_cd: str, src_rdc: Any = None,
                maj_cat: Any = None) -> List[Dict[str, Any]]:
    """Every open pending line of one store for the BDC type (and the SRC RDC / MAJ_CAT
    picks), as the BDC groups it (SRC RDC × article × MAJ_CAT), with what Generate BDC
    does with it: SEND, HELD (rule + what matched) or IN OPEN BDC (its BDC NO), and which BDC
    the line belongs in: MAIN, or SEPARATE (a Separate BDC MAJ_CAT in force today)."""
    alloc_type = norm_type(alloc_type)
    st = parse_stores(st_cd)
    if len(st) != 1:
        raise BdcError("Give one store")
    controls = existing_dispatch_controls(conn)
    rule_sql, key_sql = _held_cases(controls)
    sep = separate_match(conn) or "1 = 0"
    params: Dict[str, Any] = {}
    f = _filters(alloc_type, st, src_rdc, maj_cat, params)
    rows = conn.execute(text(f"""
        WITH l AS (
            SELECT {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, ISNULL(MAJ_CAT,'') AS MAJ_CAT,
                   ISNULL(GEN_ART_NUMBER,'') AS GEN_ART_NUMBER, ISNULL(CLR,'') AS CLR,
                   SESSION_ID, ISNULL(ALLOC_MODE,'') AS ALLOC_MODE, ALLOC_QTY, DO_QTY, PEND_QTY, APPROVED_AT,
                   CASE WHEN {NO_OPEN_BDC_PREDICATE} THEN 0 ELSE 1 END AS IN_BDC,
                   {rule_sql} AS RULE_HIT, {key_sql} AS HELD_KEY,
                   CASE WHEN {sep} THEN 1 ELSE 0 END AS SEP
              FROM {_T} WITH (NOLOCK)
             WHERE {" AND ".join(f)}
        )
        SELECT SRC_RDC, ARTICLE_NUMBER, MAJ_CAT, MAX(GEN_ART_NUMBER), MAX(CLR),
               COUNT(DISTINCT SESSION_ID), MIN(APPROVED_AT), MAX(APPROVED_AT),
               SUM(ALLOC_QTY), SUM(DO_QTY), SUM(PEND_QTY), MAX(IN_BDC), MAX(RULE_HIT), MAX(HELD_KEY),
               STRING_AGG(CAST(ALLOC_MODE AS NVARCHAR(MAX)), ',') AS MODES, MAX(SEP) AS SEP
          FROM l
         GROUP BY SRC_RDC, ARTICLE_NUMBER, MAJ_CAT
         ORDER BY SRC_RDC, MAJ_CAT, ARTICLE_NUMBER
    """), params).fetchall()
    open_no: Dict[Tuple[str, str], str] = {}
    for r in conn.execute(text(f"""
        SELECT {src_rdc_sql('h')}, h.ARTICLE_NUMBER, MAX(h.ALLOCATION_NUMBER)
          FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
         WHERE ISNULL(h.ST_CD,'') = :st AND h.STATUS = 'OPEN'
         GROUP BY {src_rdc_sql('h')}, h.ARTICLE_NUMBER"""), {"st": st[0]}).fetchall():
        open_no[(str(r[0]), str(r[1]))] = str(r[2] or "")
    out = []
    for r in rows:
        in_bdc, rule = int(r[11] or 0), r[12]
        status = "IN OPEN BDC" if in_bdc else ("HELD" if rule else "SEND")
        modes = sorted({m for m in str(r[14] or "").split(",") if m})
        out.append({
            "src_rdc": r[0], "article_number": r[1], "material_no": _material(r[1]), "maj_cat": r[2],
            "gen_art_number": r[3], "clr": r[4], "sessions": int(r[5] or 0),
            "first_approved_at": r[6].isoformat() if r[6] else None,
            "last_approved_at": r[7].isoformat() if r[7] else None,
            "alloc_qty": float(r[8] or 0), "do_qty": float(r[9] or 0), "pend_qty": float(r[10] or 0),
            "status": status,
            "held_by": HELD_LABELS.get(rule, rule) if (rule and not in_bdc) else "",
            "held_key": (r[13] or "") if (rule and not in_bdc) else "",
            "open_bdc_no": open_no.get((str(r[0]), str(r[1])), "") if in_bdc else "",
            "modes": ", ".join(modes),
            "bdc_file": SEPARATE_TAG if int(r[15] or 0) else "MAIN",
        })
    return out


def read_lines(conn, alloc_type: str, stores: Optional[Sequence[str]],
               src_rdc: Any, maj_cat: Any) -> List[Tuple]:
    """The BDC lines: (SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, PEND_QTY, SEP), summed over
    sessions. SEP = 1: the line goes in the separate BDC (a Separate BDC MAJ_CAT in force today)."""
    params: Dict[str, Any] = {}
    f = _filters(alloc_type, stores, src_rdc, maj_cat, params) + [NO_OPEN_BDC_PREDICATE]
    f += [f"NOT {m}" for _, _, m in existing_dispatch_controls(conn)]
    sep = separate_match(conn) or "1 = 0"
    # the flag is worked out per row first: SQL Server allows no sub-query inside MAX()
    return conn.execute(text(f"""
        SELECT SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, SUM(PEND_QTY) AS PEND_QTY, MAX(SEP) AS SEP
          FROM (SELECT {_T_SRC} AS SRC_RDC, ISNULL(ST_CD,'') AS ST_CD, ARTICLE_NUMBER, MAJ_CAT, PEND_QTY,
                       CASE WHEN {sep} THEN 1 ELSE 0 END AS SEP
                  FROM {_T} WITH (NOLOCK)
                 WHERE {" AND ".join(f)}) x
         GROUP BY SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT
        HAVING SUM(PEND_QTY) > 0
         ORDER BY 1, ST_CD, MAJ_CAT, ARTICLE_NUMBER
    """), params).fetchall()


def read_bins(conn, alloc_type: str, stores: Optional[Sequence[str]],
              src_rdc: Any, maj_cat: Any) -> Dict[Tuple[str, str, str], List[Tuple[str, float]]]:
    """GRT: {(SRC_RDC, ST_CD, ARTICLE): [(BIN, QTY), …]} from the BIN2BIN sessions the
    pending rows came from. A row's bins are taken in bin order and capped at its open
    pending (a part-DO'd row sends only what is left). BIN = the bin code without the
    warehouse prefix (ARS_BBA_ALIGNED.BIN is '<RDC>-<LGPLA>')."""
    if not conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": f"dbo.{BBA_ALIGNED}"}).scalar():
        return {}
    params: Dict[str, Any] = {}
    f = _filters(alloc_type, stores, src_rdc, maj_cat, params) + [NO_OPEN_BDC_PREDICATE]
    f += [f"NOT {m}" for _, _, m in existing_dispatch_controls(conn)]
    f.append(f"SESSION_ID LIKE '{BBA_PREFIX}%'")
    rows = conn.execute(text(f"""
        WITH p AS (
            SELECT ID, TRY_CAST(SUBSTRING(SESSION_ID, {len(BBA_PREFIX) + 1}, 20) AS INT) AS BBA_SID,
                   {_T_SRC} AS SRC_RDC, ISNULL(ST_CD,'') AS ST_CD, ARTICLE_NUMBER, PEND_QTY
              FROM {_T} WITH (NOLOCK)
             WHERE {" AND ".join(f)}
        ), a AS (
            SELECT p.ID, p.SRC_RDC, p.ST_CD, p.ARTICLE_NUMBER, p.PEND_QTY,
                   CASE WHEN LEFT(al.BIN, LEN(al.BIN_RDC) + 1) = al.BIN_RDC + '-'
                        THEN SUBSTRING(al.BIN, LEN(al.BIN_RDC) + 2, 60) ELSE al.BIN END AS BIN,
                   CAST(al.QTY AS FLOAT) AS QTY,
                   SUM(CAST(al.QTY AS FLOAT)) OVER (PARTITION BY p.ID ORDER BY al.BIN
                                                    ROWS UNBOUNDED PRECEDING) AS RUN_Q
              FROM p
              JOIN dbo.{BBA_ALIGNED} al WITH (NOLOCK)
                ON al.SESSION_ID = p.BBA_SID AND al.BIN_RDC = p.SRC_RDC
               AND al.ST_CD = p.ST_CD AND al.ART = p.ARTICLE_NUMBER AND al.QTY > 0
        )
        SELECT SRC_RDC, ST_CD, ARTICLE_NUMBER, BIN,
               SUM(CASE WHEN RUN_Q <= PEND_QTY THEN QTY
                        WHEN RUN_Q - QTY < PEND_QTY THEN PEND_QTY - (RUN_Q - QTY)
                        ELSE 0 END) AS QTY
          FROM a
         GROUP BY SRC_RDC, ST_CD, ARTICLE_NUMBER, BIN
    """), params).fetchall()
    out: Dict[Tuple[str, str, str], List[Tuple[str, float]]] = {}
    for r in rows:
        q = float(r[4] or 0)
        if q > 0:
            out.setdefault((str(r[0]), str(r[1]), str(r[2])), []).append((str(r[3] or ""), q))
    for v in out.values():
        v.sort(key=lambda x: x[0])
    return out


def bin_split(lines: Iterable[Tuple], bins: Dict) -> List[Tuple[str, str, str, str, float]]:
    """(SRC_RDC, ST_CD, ARTICLE, BIN, QTY) per GRT file line: the line's bins, then
    whatever qty no bin covers with BIN blank."""
    out = []
    for r in lines:
        key = (str(r[0]), str(r[1]), str(r[2]))
        qty = float(r[4] or 0)
        left = qty
        for b, q in bins.get(key, []):
            take = min(q, left)
            if take > 0:
                out.append((key[0], key[1], key[2], b, take))
                left -= take
        if left > 1e-9:
            out.append((key[0], key[1], key[2], "", left))
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  the file
# ═══════════════════════════════════════════════════════════════════════════
def file_table(alloc_type: str, file_date: str, bdc_no: str,
               lines: Iterable[Tuple]) -> Tuple[List[str], List[List[Any]]]:
    """Header + rows of one SRC RDC's BDC file.

    FRESH lines: (SRC_RDC, ST_CD, ARTICLE, QTY)       → Serial No, BDC DATE, BDC NO, VENDOR,
                 MATERIAL NO, BDC-QTY, RECEIVING STORE, Picking Date, Remark
    GRT lines:   (SRC_RDC, ST_CD, ARTICLE, BIN, QTY)  → Serial No, BDC DATE, BDC NO, VENDOR,
                 MATERIAL NO, QUANTITY, RECEIVING STORE, BIN — in bin order (the walk),
                 lines with no bin last
    """
    rows: List[List[Any]] = []
    if alloc_type == "GRT":
        ls = sorted(lines, key=lambda x: (x[3] == "", x[3], x[1], _material(x[2])))
        for i, (src, st, art, b, q) in enumerate(ls, start=1):
            rows.append([i, file_date, bdc_no, str(src).strip(), _material(art), _qty(q),
                         str(st).strip(), b])
        return GRT_HEADERS, rows
    for i, (src, st, art, q) in enumerate(lines, start=1):
        rows.append([i, file_date, bdc_no, str(src).strip(), _material(art), _qty(q),
                     str(st).strip(), file_date, ""])
    return FRESH_HEADERS, rows


def csv_bytes(headers: List[str], rows: List[List[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _safe(s: str) -> str:
    return "".join(c if c.isalnum() or c in "_-" else "_" for c in str(s))


def zip_name(alloc_type: str, file_date: str, bdc_nos: Dict[str, str]) -> str:
    nos = sorted(bdc_nos.values())
    tail = nos[0] + (f"_plus{len(nos) - 1}" if len(nos) > 1 else "") if nos else "BDC"
    return f"ARS_BDC_{alloc_type}_{file_date.replace('-', '')}_{_safe(tail)}.zip"


# ═══════════════════════════════════════════════════════════════════════════
#  one Generate BDC at a time
# ═══════════════════════════════════════════════════════════════════════════
def running_job(conn) -> Optional[Dict[str, Any]]:
    """The Generate BDC job that looks to be running (for the 'busy' message)."""
    try:
        r = conn.execute(text("""
            SELECT TOP 1 job_id, started_by, created_at, progress FROM ARS_ASYNC_JOBS
             WHERE kind = 'bdc' AND status IN ('pending', 'running')
               AND updated_at >= DATEADD(HOUR, -2, GETDATE())
             ORDER BY created_at DESC""")).fetchone()
        if r:
            return {"job_id": r[0], "started_by": r[1], "created_at": r[2], "progress": r[3]}
    except Exception:
        pass
    return None


def _busy_message(conn) -> str:
    j = running_job(conn)
    if j:
        when = j["created_at"].strftime("%d-%b %H:%M IST") if j.get("created_at") else ""
        return (f"Another Generate BDC is running (started by {j.get('started_by') or 'someone'}"
                f"{' at ' + when if when else ''}). Wait for it to finish, then generate again — "
                f"its lines will then be in an open BDC and not sent twice.")
    return ("Another Generate BDC is running right now. Wait for it to finish, then generate "
            "again — its lines will then be in an open BDC and not sent twice.")


class _GenerateLock:
    """Session-owned SQL Server app lock on its own connection: one Generate BDC at a
    time across every server on this database. Released in __exit__; if the release
    fails the connection is thrown away, which drops the lock with it."""

    def __init__(self, eng):
        self.eng = eng
        self.conn = None

    def __enter__(self):
        self.conn = self.eng.connect()
        r = self.conn.execute(text("""
            DECLARE @r INT;
            EXEC @r = sp_getapplock @Resource = :res, @LockMode = 'Exclusive',
                                    @LockOwner = 'Session', @LockTimeout = 0;
            SELECT @r;"""), {"res": LOCK_RESOURCE}).scalar()
        self.conn.commit()
        if r is None or int(r) < 0:
            msg = _busy_message(self.conn)
            self._close()
            raise BdcBusy(msg)
        return self

    def _close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def __exit__(self, *exc):
        try:
            self.conn.execute(text("EXEC sp_releaseapplock @Resource = :res, @LockOwner = 'Session'"),
                              {"res": LOCK_RESOURCE})
            self.conn.commit()
        except Exception as e:
            logger.warning(f"[bdc-generate] lock release failed, dropping the connection: {e}")
            try:
                self.conn.invalidate()
            except Exception:
                pass
        self._close()
        return False


def is_busy(eng) -> Optional[str]:
    """The busy message when a Generate BDC holds the lock, else None."""
    with eng.connect() as c:
        r = c.execute(text("SELECT APPLOCK_TEST('public', :res, 'Exclusive', 'Session')"),
                      {"res": LOCK_RESOURCE}).scalar()
        if r is not None and int(r) == 0:
            return _busy_message(c)
    return None


# ═══════════════════════════════════════════════════════════════════════════
#  generate
# ═══════════════════════════════════════════════════════════════════════════
def _diagnose_empty(conn, alloc_type, stores, src_rdc, maj_cat) -> str:
    pv = preview(conn, alloc_type, stores, src_rdc, maj_cat)["totals"]
    msg = f"No open {alloc_type} pending to send for these stores"
    bits = []
    if pv["open_bdc_units"]:
        bits.append(f"{_qty(pv['open_bdc_units']):,} units are already in an open BDC (waiting for DO; "
                    f"revert or close them from Operations Log / Open BDC Report to send again)")
    if pv["held_units"]:
        bits.append(f"{_qty(pv['held_units']):,} units are held by a dispatch control "
                    f"(article hold / division delete / store × MAJ_CAT)")
    return msg + (" — " + "; ".join(bits) if bits else "") + "."


def generate(eng, *, alloc_type: str, file_date: Any, stores: Optional[Sequence[str]],
             src_rdc: Any = None, maj_cat: Any = None,
             username: Optional[str] = None, job_id: Optional[str] = None,
             progress: Callable[[str], None] = lambda s: None) -> Dict[str, Any]:
    """One Generate BDC run. `stores` None = every store with open pending of this
    type (each still checked against the store master). Returns the result dict
    (with zip_path). Raises BdcError / BdcBusy with a message for the user."""
    import time as _time
    from app.api.v1.endpoints.bdc import _get_next_allocation_no
    from app.services.sz1_approve_service import NoCommit, assert_txn_alive

    t0 = _time.perf_counter()
    alloc_type = norm_type(alloc_type)
    fdate = file_date_of(file_date)
    src_rdc, maj_cat = as_list(src_rdc), mc_spec(maj_cat)
    fds = fdate.strftime("%Y-%m-%d")

    with eng.connect() as c:
        ensure_schema(c)

    with _GenerateLock(eng):
        progress("checking stores")
        with eng.connect() as c:
            if stores is None:
                params: Dict[str, Any] = {}
                f = _filters(alloc_type, None, src_rdc, maj_cat, params)
                stores = [r[0] for r in c.execute(text(
                    f"SELECT DISTINCT UPPER(ISNULL(ST_CD,'')) FROM {_T} WITH (NOLOCK) "
                    f"WHERE {' AND '.join(f)} AND ISNULL(ST_CD,'') <> ''"), params).fetchall()]
            chk = check_stores(c, stores, alloc_type)
            ok = [s["st_cd"] for s in chk["ok"]]
            skipped = [{"st_cd": s["st_cd"], "reason": s["reason"], "listing": s.get("listing")}
                       for s in chk["skipped"]]
            if not ok:
                need = ("ACTIVE 1 on the FA & CONS Store Master" if alloc_type in FA_CONS_TYPES
                        else "listed (LISTING = 1 in the store master)")
                raise BdcError(f"No BDC made: none of the stores is {need}. "
                               + "; ".join(f"{s['st_cd']}: {s['reason']}" for s in skipped[:20])
                               + (" …" if len(skipped) > 20 else ""))

            progress(f"reading {alloc_type} pending for {len(ok)} store(s)")
            lines = read_lines(c, alloc_type, ok, src_rdc, maj_cat)
            if not lines:
                raise BdcError(_diagnose_empty(c, alloc_type, ok, src_rdc, maj_cat)
                               + (f" {len(skipped)} store(s) skipped ("
                                  f"{'not active on the FA & CONS Store Master' if alloc_type in FA_CONS_TYPES else 'not listed'})."
                                  if skipped else ""))
            bins = read_bins(c, alloc_type, ok, src_rdc, maj_cat) if alloc_type == "GRT" else {}
        t_read = _time.perf_counter()

        # one BDC per SRC RDC + one more for its Separate BDC MAJ_CATs (2026-11-26). A store ×
        # article with a separate row goes wholly in the separate BDC (one BDC per line key).
        src_of = lambda v: str(v or "").strip() or "UNKNOWN"   # noqa: E731
        sep_keys = {(src_of(r[0]), str(r[1]), str(r[2])) for r in lines if int(r[5] or 0)}
        per_bdc: Dict[Tuple[str, str], List[Tuple]] = {}
        for r in lines:
            key = (src_of(r[0]), SEPARATE_TAG if (src_of(r[0]), str(r[1]), str(r[2])) in sep_keys else "")
            per_bdc.setdefault(key, []).append(r)
        keys = sorted(per_bdc)                     # (SRC, '') before (SRC, 'SEPARATE')
        bdc_nos: Dict[Tuple[str, str], str] = {}
        for src in sorted({s for s, _ in keys}):
            no = _get_next_allocation_no(eng, rdc=src)
            for part in ("", SEPARATE_TAG):
                if (src, part) in per_bdc:
                    bdc_nos[(src, part)] = no
                    no = next_bdc_no(no)
        label = lambda k: k[0] + (f"-{k[1]}" if k[1] else "")   # noqa: E731
        sep_mcs = {k: sorted({str(r[3] or "") for r in per_bdc[k]}) for k in keys if k[1]}
        grt_lines = {k: bin_split(per_bdc[k], bins) for k in keys} if alloc_type == "GRT" else {}

        progress(f"saving {len(lines):,} lines in {len(keys)} BDC(s)")
        op_ids: Dict[str, int] = {}
        with eng.connect() as conn:
            nc = NoCommit(conn)
            try:
                has_type = _has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE")
                for key in keys:
                    src, part = key
                    rows = per_bdc[key]
                    bdc_no = bdc_nos[key]
                    qty = sum(float(r[4] or 0) for r in rows)
                    stamped = P.stamp_bdc_qty(
                        nc, [{"rdc": r[0], "st_cd": r[1], "article_number": r[2]} for r in rows],
                        store_scoped=True, alloc_type=alloc_type)
                    assert_txn_alive(conn)
                    hist_ids = P.insert_bdc_history(
                        nc, allocation_number=bdc_no,
                        rows=[{"rdc": r[0], "st_cd": r[1], "article_number": r[2], "maj_cat": r[3],
                               "bdc_qty": float(r[4] or 0)} for r in rows],
                        created_by=username,
                        alloc_type=alloc_type if has_type else None,
                        file_date=fdate if has_type else None)
                    assert_txn_alive(conn)
                    bin_rows = 0
                    if alloc_type == "GRT" and hist_ids:
                        bin_rows = _insert_bins(conn, bdc_no, hist_ids, grt_lines[key])
                        assert_txn_alive(conn)
                    op_ids[label(key)] = P.log_operation(
                        nc, op_type="BDC", op_key=bdc_no,
                        payload={"allocation_number": bdc_no, "rdc": src, "alloc_type": alloc_type,
                                 "file_date": fds, "job_id": job_id, "src_rdc_filter": as_list(src_rdc),
                                 "maj_cat_filter": maj_cat["in"], "maj_cat_left_out": maj_cat["out"], "history_ids": hist_ids,
                                 "stamped_rows": stamped, "bin_rows": bin_rows,
                                 "bdc_part": part or "MAIN", "separate_maj_cats": sep_mcs.get(key, [])},
                        summary=f"{alloc_type} BDC {bdc_no}{' (SEPARATE BDC)' if part else ''}: "
                                f"{len(rows)} lines, {int(qty)} units, date={fds}",
                        rows_affected=len(rows), qty_total=qty, created_by=username)
                    assert_txn_alive(conn)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
        t_write = _time.perf_counter()

    progress("building the files")
    FILE_ROOT.mkdir(parents=True, exist_ok=True)
    by_label = {label(k): bdc_nos[k] for k in keys}
    name = zip_name(alloc_type, fds, by_label)
    zip_path = FILE_ROOT / f"{_safe(job_id) if job_id else _dt.datetime.now().strftime('%Y%m%d%H%M%S%f')}.zip"
    files = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for key in keys:
            src, part = key
            src_lines = (grt_lines[key] if alloc_type == "GRT"
                         else [(r[0], r[1], r[2], r[4]) for r in per_bdc[key]])
            headers, rows = file_table(alloc_type, fds, bdc_nos[key], src_lines)
            fname = (f"ARS_BDC_{alloc_type}_{_safe(src)}{'_' + part if part else ''}_"
                     f"{fds.replace('-', '')}_{_safe(bdc_nos[key])}.csv")
            zf.writestr(fname, csv_bytes(headers, rows))
            files.append({"file": fname, "src_rdc": src, "part": part or "MAIN", "bdc_no": bdc_nos[key],
                          "rows": len(rows), "lines": len(per_bdc[key]),
                          "units": _qty(sum(float(r[4] or 0) for r in per_bdc[key])),
                          "maj_cats": sep_mcs.get(key, [])})
    t_zip = _time.perf_counter()

    no_bin = sum(1 for k in grt_lines for x in grt_lines[k] if x[3] == "")
    logger.info(f"[bdc-generate] {alloc_type} date={fds} bdc={','.join(bdc_nos[k] for k in keys)} "
                f"separate={sum(1 for k in keys if k[1])} "
                f"lines={len(lines):,} stores={len(ok)} skipped={len(skipped)} "
                f"read={t_read - t0:.2f}s write={t_write - t_read:.2f}s zip={t_zip - t_write:.2f}s")
    return {
        "alloc_type":      alloc_type,
        "file_date":       fds,
        "allocation_no":   ",".join(bdc_nos[k] for k in keys),   # legacy field
        "allocation_nos":  by_label,
        "bdc_nos":         by_label,           # SRC RDC → BDC NO; '<SRC>-SEPARATE' for a separate BDC
        "op_ids":          op_ids,
        "rdc_count":       len({s for s, _ in keys}),
        "file_count":      len(keys),
        "separate_count":  sum(1 for k in keys if k[1]),
        "separate_lines":  sum(len(per_bdc[k]) for k in keys if k[1]),
        "rdc_list":        sorted({s for s, _ in keys}),
        "row_count":       len(lines),
        "total_qty":       _qty(sum(float(r[4] or 0) for r in lines)),
        "stores_used":     len({str(r[1]) for r in lines}),
        "stores_checked":  len(chk["stores"]),
        "stores_ok":       len(ok),
        "skipped_stores":  skipped,
        "grt_no_bin_lines": no_bin,
        "files":           files,
        "zip_name":        name,
        "zip_path":        str(zip_path),
        "duration":        round(t_zip - t0, 2),
    }


def _insert_bins(conn, bdc_no: str, hist_ids: List[int], lines: List[Tuple]) -> int:
    """One ARS_BDC_HISTORY_BIN row per GRT file line, tied to its history row."""
    if not lines:
        return 0
    lo = min(hist_ids)
    key_to_id = {}
    for r in conn.execute(text(f"""
        SELECT ID, {src_rdc_sql()} AS SRC_RDC, ISNULL(ST_CD,'') AS ST_CD, ARTICLE_NUMBER
          FROM {BDC_HISTORY_TABLE} WHERE ALLOCATION_NUMBER = :a AND ID >= :lo
    """), {"a": bdc_no, "lo": int(lo)}).fetchall():
        key_to_id[(str(r[1]), str(r[2]), str(r[3]))] = int(r[0])
    payload = []
    for src, st, art, b, q in lines:
        hid = key_to_id.get((str(src), str(st), str(art)))
        if hid is None:
            raise RuntimeError(f"BDC {bdc_no}: no history row for {src}/{st}/{art}; nothing was saved")
        payload.append({"h": hid, "a": bdc_no, "s": src, "st": st or None, "art": art,
                        "b": (b or "")[:60], "q": float(q)})
    conn.execute(text(f"""
        INSERT INTO {BIN_TABLE} (HISTORY_ID, ALLOCATION_NUMBER, SRC_RDC, ST_CD, ARTICLE_NUMBER, BIN, QTY)
        VALUES (:h, :a, :s, :st, :art, :b, :q)"""), payload)
    return len(payload)


def history_file(conn, allocation_number: str) -> Tuple[str, str, List[str], List[List[Any]]]:
    """(alloc_type, file_date, headers, rows) of a past BDC, rebuilt from ARS_BDC_HISTORY
    (and, for GRT, ARS_BDC_HISTORY_BIN) — the Open BDC Report re-download."""
    has_type = _has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE")
    has_fd = _has_col(conn, BDC_HISTORY_TABLE, "FILE_DATE")
    t_col = type_sql("ALLOC_TYPE") if has_type else "'FRESH'"
    d_col = "COALESCE(CAST(FILE_DATE AS DATETIME), BDC_DATE)" if has_fd else "BDC_DATE"
    rows = conn.execute(text(f"""
        SELECT ID, {d_col} AS FDATE, {t_col} AS ATYPE, {src_rdc_sql()} AS SRC_RDC,
               ISNULL(ST_CD,'') AS ST_CD, ARTICLE_NUMBER, BDC_QTY
          FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
         WHERE ALLOCATION_NUMBER = :a
         ORDER BY SRC_RDC, ST_CD, ARTICLE_NUMBER, ID
    """), {"a": allocation_number}).fetchall()
    if not rows:
        return "", "", [], []
    atype = str(rows[0][2] or "FRESH")
    fd = rows[0][1]
    fds = fd.strftime("%Y-%m-%d") if fd else _dt.date.today().strftime("%Y-%m-%d")
    if atype != "GRT":
        headers, out = file_table("FRESH", fds, allocation_number,
                                  [(r[3], r[4], r[5], r[6]) for r in rows])
        return atype, fds, headers, out
    bins: Dict[int, List[Tuple[str, float]]] = {}
    if conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": f"dbo.{BIN_TABLE}"}).scalar():
        for b in conn.execute(text(f"""
            SELECT HISTORY_ID, BIN, QTY FROM {BIN_TABLE} WITH (NOLOCK)
             WHERE ALLOCATION_NUMBER = :a"""), {"a": allocation_number}).fetchall():
            bins.setdefault(int(b[0]), []).append((str(b[1] or ""), float(b[2] or 0)))
    lines = []
    for r in rows:
        got = bins.get(int(r[0]))
        if got:
            lines += [(r[3], r[4], r[5], b, q) for b, q in got]
        else:
            lines.append((r[3], r[4], r[5], "", float(r[6] or 0)))
    headers, out = file_table("GRT", fds, allocation_number, lines)
    return atype, fds, headers, out
