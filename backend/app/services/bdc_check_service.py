"""BDC Check — a generated BDC checked against SAP's ZSTODO5 upload rules (2026-11-30).

User 2026-11-30: "data validation part after generate bdc so that can check all issues related to that
bdc and make report for all error for correction/update" — reference: the ZSTODO5 portal on HOPC494
(\\\\hopc494\\c$\\Users\\anupam.singh\\Desktop\\ZSTODO5 PORTAL: data.validate, listing.py, masters.py) and the
SAP program ZMM_STO_DO_SPLIT5 (DUPLICATE_CHECK / VALIDATE_FILE_DATA).

ZSTODO5 creates the STOs only when the file has no error at all: ONE error line stops the whole file
(that SRC RDC's BDC NO). Stock problems give no message — a line with no pick-bin stock is dropped and a
short line is cut. So every line of the BDC is checked here, read only, and every problem is listed with
who fixes it.

Levels
  ERROR    ZSTODO5 (or the STO) rejects it — the whole BDC file stops until it is fixed or the line is out
  WARNING  goes through, but SAP drops / cuts the line or the DO / TO can fail

Sources (read only)
  ARS_BDC_HISTORY                    the BDC lines (file order: ST_CD, ARTICLE_NUMBER, ID — as the SAP file)
  Snowflake V2RETAIL.BRONZE          T001W (store, business place), MARA (exists, MSTAE 03, RAUBE),
                                     MBEW (moving price at the RDC), ZWMHUB01 (store → hub),
                                     LQUA_SNAPSHOT + LAGP (closing pick-bin stock, latest snapshot per RDC)
  SAP MARC (live, sap_client)        article extended at the RDC (LGFSB 0001/0050, MTVFP KP), the hub and the
                                     store (LGFSB 0002; 0001 for D… plants); LVORM deletion flag; MMSTA status

Not checked on purpose: ZWMHUB01 "RDC Not Maintain" (the RDC + store pair) — ARS sends half its lines from
the other RDC and SAP makes DOs for them (30-Nov check: 35 % DO vs 33 %), so that rule is not live.
"""
from __future__ import annotations

import io
import json
import threading
import traceback
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.services.pend_alc_service import BDC_HISTORY_TABLE, src_rdc_sql

RUN_TABLE = "ARS_BDC_CHECK_RUN"
ISSUE_TABLE = "ARS_BDC_CHECK_ISSUE"

BLOCKED_DC = {"DH26"}               # ZSTODO5: "This Tcode is not valid for DH26"
PICK_LGTYP = ("E01", "E02", "E03")   # pick storage types (portal: data.load_master)
SAP_CHUNK = 600                      # articles per MARC read (659 in 1.3 s on 30-Nov)
SAP_WORKERS = 4
INSERT_CHUNK = 2000

# code → (level, short title, what SAP / the check says, who fixes it)
CHECKS: "OrderedDict[str, Tuple[str, str, str, str]]" = OrderedDict([
    ("FIELD_BLANK",     ("ERROR",   "Blank / bad field",           "A file field is blank or the qty is not above 0", "ARS (BDC file)")),
    ("BLOCKED_DC",      ("ERROR",   "RDC not allowed",             "This Tcode is not valid for this RDC", "ARS (BDC file)")),
    ("STORE_NOT_FOUND", ("ERROR",   "Store not in SAP",            "Store not found in plant master (T001W)", "Store master")),
    ("BUSINESS_PLACE",  ("ERROR",   "No business place",           "Please maintain Business Place (T001W)", "Store master")),
    ("ARTICLE_NOT_EXIST", ("ERROR", "Article not in SAP",          "Article Not Exist", "Article master")),
    ("ARTICLE_BLOCKED", ("ERROR",   "Article blocked",             "Article Blocked (MARA status 03)", "Article master")),
    ("MAP_ZERO",        ("ERROR",   "MAP is 0 at RDC",             "Article Moving Price Not Maintained", "Finance (MAP)")),
    ("NOT_EXT_RDC",     ("ERROR",   "Not extended at RDC",         "Article Not extend <RDC> OR 0001/0050 LOC", "Article master (extend)")),
    ("AVAIL_CHECK",     ("ERROR",   "Availability check not KP",   "Avail check for article should be KP", "Article master (extend)")),
    ("NOT_EXT_HUB",     ("ERROR",   "Not extended at hub",         "Article Not extend at HUB", "Article master (extend)")),
    ("NOT_EXT_STORE",   ("ERROR",   "Not extended at store",       "Article Not extend", "Article master (extend)")),
    ("DELETION_FLAG",   ("ERROR",   "Deletion flag at plant",      "Article marked for deletion at the plant (MARC) — STO item rejected", "Article master (extend)")),
    ("MAP_MISSING",     ("WARNING", "No MAP at RDC",               "MAP not available at the RDC (no moving price in MBEW)", "Finance (MAP)")),
    ("STORAGE_COND",    ("WARNING", "No storage condition",        "Storage condition (MARA-RAUBE) missing — the DO is not warehouse relevant, no TO", "Article master")),
    ("PLANT_STATUS",    ("WARNING", "Plant status set",            "Plant-specific status set (MARC-MMSTA) — may block purchasing / warehouse", "Article master (extend)")),
    ("NO_STOCK",        ("WARNING", "No pick-bin stock",           "No stock in the RDC's pick bins — SAP drops this line", "Warehouse")),
    ("STOCK_SHORT",     ("WARNING", "Pick-bin stock short",        "Less stock in the RDC's pick bins than the BDC qty — SAP cuts the qty", "Warehouse")),
])
ERROR_CODES = [k for k, v in CHECKS.items() if v[0] == "ERROR"]


class BdcCheckError(Exception):
    """A problem the page shows as it is (400 / 409)."""



def norm_art(v: Any) -> str:
    """Article number without leading zeros (Snowflake ltrim(matnr,'0'), SAP MATNR stripped)."""
    s = str(v or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s.lstrip("0") if s.isdigit() else s.upper()


def matnr18(art: str) -> str:
    return art.zfill(18) if art.isdigit() else art


# ── tables ──────────────────────────────────────────────────────────────────
def ensure_tables(conn) -> None:
    """The run and issue tables (made on first use; IST times — SYSDATETIME() on HOPC866)."""
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{RUN_TABLE}', 'U') IS NULL
        CREATE TABLE dbo.{RUN_TABLE} (
            RUN_ID       INT IDENTITY(1,1) PRIMARY KEY,
            BDC_NOS      NVARCHAR(600) NOT NULL,
            STATE        NVARCHAR(20)  NOT NULL DEFAULT 'RUNNING',
            STARTED_AT   DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME(),
            FINISHED_AT  DATETIME2(0)  NULL,
            CREATED_BY   NVARCHAR(100) NULL,
            WITH_SAP     BIT           NOT NULL DEFAULT 1,
            SAP_CHECKED  BIT           NULL,
            SAP_ENV      NVARCHAR(20)  NULL,
            STEP         NVARCHAR(300) NULL,
            DONE_STEPS   INT           NULL,
            TOTAL_STEPS  INT           NULL,
            LINES        INT           NULL,
            QTY          FLOAT         NULL,
            ERR_LINES    INT           NULL,
            ERR_QTY      FLOAT         NULL,
            WARN_LINES   INT           NULL,
            CUT_QTY      FLOAT         NULL,
            STOCK_ASOF   NVARCHAR(200) NULL,
            SUMMARY      NVARCHAR(MAX) NULL,
            ERROR_TEXT   NVARCHAR(1000) NULL
        )"""))
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{ISSUE_TABLE}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{ISSUE_TABLE} (
                ID             BIGINT IDENTITY(1,1) PRIMARY KEY,
                RUN_ID         INT           NOT NULL,
                BDC_NO         NVARCHAR(50)  NOT NULL,
                HIST_ID        BIGINT        NULL,
                SRC_RDC        NVARCHAR(20)  NULL,
                ST_CD          NVARCHAR(20)  NULL,
                ARTICLE_NUMBER NVARCHAR(40)  NULL,
                MAJ_CAT        NVARCHAR(80)  NULL,
                QTY            FLOAT         NULL,
                LEVEL          NVARCHAR(10)  NOT NULL,
                CHECK_CODE     NVARCHAR(30)  NOT NULL,
                PLANT          NVARCHAR(20)  NULL,
                PLANT_ROLE     NVARCHAR(10)  NULL,
                MESSAGE        NVARCHAR(400) NULL,
                FIX_BY         NVARCHAR(60)  NULL,
                STOCK_QTY      FLOAT         NULL,
                SAP_QTY        FLOAT         NULL
            );
            CREATE INDEX IX_{ISSUE_TABLE}_RUN ON dbo.{ISSUE_TABLE} (RUN_ID, CHECK_CODE);
        END"""))


def _has_col(conn, table: str, col: str) -> bool:
    return bool(conn.execute(text("SELECT COL_LENGTH(:t, :c)"), {"t": f"dbo.{table}", "c": col}).scalar())


# ── the BDCs to pick from ────────────────────────────────────────────────────
def _counts_sql(conn) -> str:
    """Per BDC NO: lines, OPEN lines, DO'd lines, CANCELLED lines, lines closed on the Open BDC Report.
    DO'd = CONFIRMED / CLOSED_PARTIAL or any DO_RECEIVED; closed by hand = CLOSED_BY set (bdc_close_service)."""
    hand = ("SUM(CASE WHEN CLOSED_BY IS NOT NULL THEN 1 ELSE 0 END)"
            if _has_col(conn, BDC_HISTORY_TABLE, "CLOSED_BY") else "0")
    return f"""COUNT(*),
               SUM(CASE WHEN STATUS = 'OPEN' THEN 1 ELSE 0 END),
               SUM(CASE WHEN STATUS IN ('CONFIRMED','CLOSED_PARTIAL') OR ISNULL(DO_RECEIVED, 0) > 0
                        THEN 1 ELSE 0 END),
               SUM(CASE WHEN STATUS = 'CANCELLED' THEN 1 ELSE 0 END),
               {hand}"""


def not_open(counts: Dict[str, Sequence[int]]) -> List[str]:
    """BDCs that cannot be checked, as messages. counts = {bdc_no: (lines, open, do_made, cancelled[, hand_closed])}.
    User 2026-12-01: "only open BDC, not closed or partial close" = a BDC SAP has not taken yet: no line DO'd
    (CONFIRMED / CLOSED_PARTIAL) and not closed on the Open BDC Report, with at least one line still OPEN.
    Lines cancelled in ARS after the BDC was made (Adhoc Close; 2026-12-03: 13 of 2627-DH24-023's 43,441 lines,
    4 minutes after Generate) do not close it — the BDC's SAP file still has them, so they are checked too.
    Until 2026-12-03 any CANCELLED line kept the BDC out, and 2627-DH24-023 was missing from the list."""
    out = []
    for no in sorted(counts):
        v = [int(x or 0) for x in counts[no]] + [0]
        n, o, d, c, h = v[:5]
        if n and o and not d and not h:
            continue
        if d:
            why = f"{d:,} of {n:,} lines DO'd — SAP has already taken it"
        elif h:
            why = f"closed on the Open BDC Report ({h:,} of {n:,} lines)"
        else:
            why = f"no line open ({c:,} cancelled of {n:,} lines)"
        out.append(f"{no}: {why}")
    return out


def bdc_list(conn, days: int = 14, store_conn=None) -> List[Dict[str, Any]]:
    """Open BDC NOs of the last `days` days (newest first) with their size and the last check of each.
    Open = SAP has not taken it: no line DO'd, not closed on the Open BDC Report, some line still OPEN
    (see `not_open`); lines cancelled in ARS since Generate do not keep a BDC out (`cancelled_lines` says how many).
    store_conn = where the check's own tables are (default: the same database)."""
    sc = store_conn if store_conn is not None else conn
    t_col = "ISNULL(NULLIF(ALLOC_TYPE,''),'FRESH')" if _has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE") else "'FRESH'"
    rows = conn.execute(text(f"""
        SELECT ALLOCATION_NUMBER, MIN(BDC_DATE), MAX({src_rdc_sql()}), MAX({t_col}),
               COUNT(DISTINCT ST_CD), COUNT(DISTINCT ARTICLE_NUMBER), SUM(CAST(BDC_QTY AS FLOAT)),
               {_counts_sql(conn)}
          FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
         WHERE BDC_DATE >= DATEADD(DAY, -:d, CAST(SYSDATETIME() AS DATE))
         GROUP BY ALLOCATION_NUMBER
         ORDER BY MIN(BDC_DATE) DESC, ALLOCATION_NUMBER DESC"""), {"d": int(days)}).fetchall()
    rows = [r for r in rows if not not_open({r[0]: tuple(r[7:12])})]
    last: Dict[str, Dict[str, Any]] = {}
    if sc.execute(text(f"SELECT OBJECT_ID('dbo.{RUN_TABLE}','U')")).scalar():
        for r in sc.execute(text(f"""
            SELECT TOP 300 RUN_ID, BDC_NOS, STATE, FINISHED_AT, SUMMARY, STARTED_AT
              FROM dbo.{RUN_TABLE} WITH (NOLOCK) ORDER BY RUN_ID DESC""")).fetchall():
            try:
                per = (json.loads(r[4]) or {}).get("per_bdc", {}) if r[4] else {}
            except ValueError:
                per = {}
            for no in str(r[1] or "").split(","):
                no = no.strip()
                if no and no not in last:
                    p = per.get(no, {})
                    last[no] = {"run_id": r[0], "state": r[2], "at": r[3] or r[5],
                                "verdict": p.get("verdict"), "err_lines": p.get("err_lines"),
                                "warn_lines": p.get("warn_lines")}
    out = []
    for r in rows:
        lc = last.get(r[0]) or {}
        out.append({"bdc_no": r[0], "bdc_date": r[1], "src_rdc": r[2], "alloc_type": r[3], "lines": int(r[7] or 0),
                    "stores": int(r[4] or 0), "articles": int(r[5] or 0), "qty": float(r[6] or 0),
                    "open_lines": int(r[8] or 0), "do_lines": int(r[9] or 0), "cancelled_lines": int(r[10] or 0),
                    "last_run_id": lc.get("run_id"), "last_state": lc.get("state"), "last_at": lc.get("at"),
                    "last_verdict": lc.get("verdict"), "last_err_lines": lc.get("err_lines"),
                    "last_warn_lines": lc.get("warn_lines")})
    return out


def read_lines(conn, bdc_nos: Sequence[str]) -> List[Dict[str, Any]]:
    """Every line of the BDCs = their SAP files (Generate's ZIP and the Open BDC Report re-download carry every
    line, whatever its STATUS), in the file's order (BDC NO, then ST_CD, ARTICLE_NUMBER, ID). `start` only lets in
    BDCs SAP has not taken, so a line here is OPEN, or CANCELLED in ARS after Generate (Adhoc Close) — still in
    the file, so SAP still reads it (`status` says which)."""
    if not bdc_nos:
        return []
    params = {f"b{i}": b for i, b in enumerate(bdc_nos)}
    t_col = "ISNULL(NULLIF(ALLOC_TYPE,''),'FRESH')" if _has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE") else "'FRESH'"
    rows = conn.execute(text(f"""
        SELECT ID, ALLOCATION_NUMBER, {src_rdc_sql()}, ISNULL(ST_CD,''), ARTICLE_NUMBER, ISNULL(MAJ_CAT,''),
               CAST(BDC_QTY AS FLOAT), {t_col}, ISNULL(STATUS,''), CAST(BDC_DATE AS DATE)
          FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
         WHERE ALLOCATION_NUMBER IN ({", ".join(":" + k for k in params)})
         ORDER BY ALLOCATION_NUMBER, ISNULL(ST_CD,''), ARTICLE_NUMBER, ID"""), params).fetchall()
    return [{"id": int(r[0]), "bdc_no": r[1], "src": str(r[2] or "").strip().upper(),
             "store": str(r[3] or "").strip().upper(), "art": norm_art(r[4]), "art_raw": str(r[4] or ""),
             "maj_cat": r[5], "qty": float(r[6] or 0), "atype": r[7], "status": r[8], "bdc_date": r[9]} for r in rows]


CANCELLED_NOTE = " · line cancelled in ARS after the BDC was made — still in its SAP file"


def mark_cancelled(lines: Sequence[Dict[str, Any]], issues: List[Dict[str, Any]]) -> int:
    """Say on each issue of a line cancelled in ARS (Adhoc Close after Generate) that the line is still in the
    BDC's SAP file. Returns how many issues were marked."""
    gone = {x["id"] for x in lines if str(x.get("status") or "").upper() == "CANCELLED"}
    n = 0
    for i in issues:
        if i.get("hist_id") in gone and CANCELLED_NOTE not in (i.get("message") or ""):
            i["message"] = (i.get("message") or "")[:400 - len(CANCELLED_NOTE)] + CANCELLED_NOTE
            n += 1
    return n


# ── masters ─────────────────────────────────────────────────────────────────
def load_masters(lines: Sequence[Dict[str, Any]], sf_connect: Callable[[], Any]) -> Dict[str, Any]:
    """Store, article, MAP, hub and closing pick-bin stock for the lines' stores / articles / RDCs (Snowflake)."""
    arts = sorted({x["art"] for x in lines if x["art"]})
    stores = sorted({x["store"] for x in lines if x["store"]})
    rdcs = sorted({x["src"] for x in lines if x["src"]})
    con = sf_connect()
    try:
        cur = con.cursor()
        p = {"a": json.dumps(arts), "s": json.dumps(stores), "d": json.dumps(rdcs)}
        fa = "select value::string from table(flatten(input => parse_json(%(a)s)))"
        fs = "select value::string from table(flatten(input => parse_json(%(s)s)))"
        fd = "select value::string from table(flatten(input => parse_json(%(d)s)))"
        cur.execute(f"select werks, coalesce(j_1bbranch,'') from V2RETAIL.BRONZE.T001W where werks in ({fs})", p)
        t001w = {str(w).strip().upper(): str(b or "").strip() for w, b in cur.fetchall()}
        cur.execute(f"""select ltrim(matnr,'0'), coalesce(mstae,''), coalesce(raube,'')
                          from V2RETAIL.BRONZE.MARA where ltrim(matnr,'0') in ({fa})""", p)
        mara = {str(m): {"mstae": str(s or "").strip(), "raube": str(r or "").strip()} for m, s, r in cur.fetchall()}
        cur.execute(f"""select ltrim(matnr,'0'), bwkey, coalesce(vprsv,''), verpr::float, nullif(peinh::float, 0),
                               coalesce(bwtar,'')
                          from V2RETAIL.BRONZE.MBEW where bwkey in ({fd}) and ltrim(matnr,'0') in ({fa})""", p)
        mbew_v: Dict[Tuple[str, str], float] = {}     # price control V: (art, rdc) → VERPR (ZSTODO5's MAP check)
        map_pc: Dict[Tuple[str, str], float] = {}     # moving price per piece, no valuation type (portal MAP status)
        for m, b, vp, verpr, peinh, bwtar in cur.fetchall():
            k = (str(m), str(b).strip().upper())
            if vp == "V":
                mbew_v[k] = max(mbew_v.get(k, 0.0), float(verpr or 0))
            if not bwtar:
                map_pc[k] = float(verpr or 0) / float(peinh or 1)
        cur.execute("""select plant, coalesce(hub,''), coalesce(rdc,'') from V2RETAIL.BRONZE.ZWMHUB01
                       qualify row_number() over (partition by plant order by extract_date desc nulls last) = 1""")
        hub = {str(pl).strip().upper(): {"hub": str(h or "").strip().upper(), "rdc": str(r or "").strip().upper()}
               for pl, h, r in cur.fetchall()}
        lgtyp = ",".join(f"'{t}'" for t in PICK_LGTYP)
        cur.execute(f"""
            with snap as (
                select werks, max(snap_date) d from V2RETAIL.BRONZE.LQUA_SNAPSHOT
                 where lgnum = 'V2R' and lgtyp in ({lgtyp}) and werks in ({fd}) group by werks)
            select q.werks, ltrim(q.matnr,'0'), sum(q.verme::float)
              from V2RETAIL.BRONZE.LQUA_SNAPSHOT q
              join snap on snap.werks = q.werks and snap.d = q.snap_date
              join V2RETAIL.BRONZE.LAGP l on l.lgnum = q.lgnum and l.lgtyp = q.lgtyp and l.lgpla = q.lgpla
             where q.lgnum = 'V2R' and q.lgtyp in ({lgtyp}) and ltrim(q.matnr,'0') in ({fa})
               and coalesce(l.skzua,'') = '' and coalesce(l.lptyp,'') in ('F1','') and q.verme > 0
             group by 1, 2""", p)
        stock = {(str(w).strip().upper(), str(m)): float(v or 0) for w, m, v in cur.fetchall()}
        cur.execute(f"""select werks, max(snap_date) from V2RETAIL.BRONZE.LQUA_SNAPSHOT
                         where lgnum = 'V2R' and lgtyp in ({lgtyp}) and werks in ({fd})
                           and snap_date >= current_date - 30 group by 1 order by 1""", p)
        snaps = [(str(w).strip().upper(), d) for w, d in cur.fetchall() if d]
        snap = {w: (d.date() if hasattr(d, "date") else d) for w, d in snaps}
        asof = ", ".join(f"{w} {d:%d-%m-%Y}" for w, d in snaps) or "no snapshot"
    finally:
        try:
            con.close()
        except Exception:
            pass
    return {"t001w": t001w, "mara": mara, "mbew_v": mbew_v, "map_pc": map_pc, "hub": hub,
            "stock": stock, "stock_asof": asof, "snap": snap}


def hub_of(store: str, hub: Dict[str, Dict[str, str]]) -> str:
    """The store's hub when its STO goes through one (ZWMHUB01 HUB set and not the store itself)."""
    h = (hub.get(store) or {}).get("hub", "")
    return h if h and h != store else ""


def marc_pairs(lines: Sequence[Dict[str, Any]], hub: Dict[str, Dict[str, str]]) -> Dict[str, set]:
    """plant → articles to read from MARC: the RDC, the hub (if any) and the store of every line."""
    want: Dict[str, set] = defaultdict(set)
    for x in lines:
        if not x["art"]:
            continue
        if x["src"]:
            want[x["src"]].add(x["art"])
        if x["store"]:
            want[x["store"]].add(x["art"])
            h = hub_of(x["store"], hub)
            if h:
                want[h].add(x["art"])
    return want


def read_marc(want: Dict[str, set], read_table: Callable[..., Dict[str, List]],
              progress: Optional[Callable[[int, int], None]] = None) -> Dict[Tuple[str, str], Dict[str, str]]:
    """(plant, article) → MARC fields, read live from SAP in chunks, a few calls at a time."""
    calls = [(w, part) for w, arts in sorted(want.items())
             for part in (sorted(arts)[i:i + SAP_CHUNK] for i in range(0, len(arts), SAP_CHUNK))]
    out: Dict[Tuple[str, str], Dict[str, str]] = {}
    done = 0

    def one(w: str, part: List[str]):
        where = f"WERKS = '{w}' AND MATNR IN (" + ",".join(f"'{matnr18(a)}'" for a in part) + ")"
        return read_table("MARC", fields=["MATNR", "WERKS", "LVORM", "MMSTA", "LGFSB", "MTVFP"],
                          where=where, limit=len(part) + 50)["rows"]

    with ThreadPoolExecutor(max_workers=SAP_WORKERS) as ex:
        futs = {ex.submit(one, w, part): w for w, part in calls}
        for f in as_completed(futs):
            for r in f.result():
                out[(str(r.get("WERKS", "")).strip().upper(), norm_art(r.get("MATNR")))] = {
                    "lvorm": str(r.get("LVORM") or "").strip(), "mmsta": str(r.get("MMSTA") or "").strip(),
                    "lgfsb": str(r.get("LGFSB") or "").strip(), "mtvfp": str(r.get("MTVFP") or "").strip()}
            done += 1
            if progress:
                progress(done, len(calls))
    return out


# ── the rules ───────────────────────────────────────────────────────────────
def evaluate(lines: Sequence[Dict[str, Any]], m: Dict[str, Any],
             marc: Optional[Dict[Tuple[str, str], Dict[str, str]]]) -> List[Dict[str, Any]]:
    """Every problem of every line (pure: masters in, issues out). marc None = SAP not read (no listing checks).

    Stock: per (RDC, article) the closing pick-bin stock is used up in file order (BDC NO, ST_CD, ARTICLE, ID),
    as ZSTODO5 does within a file; FRESH lines only (a GRT line is picked from its own bin), and only when the RDC's
    snapshot is from a day BEFORE the BDC date — a snapshot on / after the BDC day already has its picks taken out
    (30-Nov replay of 28-Nov BDC 2627-DH24-010 against the 29-Nov closing: 11,324 "no stock" lines had DOs)."""
    issues: List[Dict[str, Any]] = []
    left: Dict[Tuple[str, str], float] = dict(m.get("stock") or {})

    def add(x, code, plant="", role="", msg=None, stock=None, sap_qty=None):
        lvl, _t, base, fix = CHECKS[code]
        issues.append({"hist_id": x["id"], "bdc_no": x["bdc_no"], "src_rdc": x["src"], "st_cd": x["store"],
                       "article_number": x["art_raw"] or x["art"], "maj_cat": x["maj_cat"], "qty": x["qty"],
                       "level": lvl, "check_code": code, "plant": plant, "plant_role": role,
                       "message": msg or base, "fix_by": fix, "stock_qty": stock, "sap_qty": sap_qty})

    for x in lines:
        src, store, art, qty = x["src"], x["store"], x["art"], x["qty"]
        blank = [n for n, v in (("article", art), ("store", store), ("RDC (vendor)", src)) if not v]
        if blank or qty <= 0:
            what = ", ".join(blank + (["qty not above 0"] if qty <= 0 else []))
            add(x, "FIELD_BLANK", msg=f"Blank / bad field: {what}")
            continue
        if src in BLOCKED_DC:
            add(x, "BLOCKED_DC", src, "RDC", f"This Tcode is not valid for {src}")
        if store not in m["t001w"]:
            add(x, "STORE_NOT_FOUND", store, "STORE")
        elif not m["t001w"][store]:
            add(x, "BUSINESS_PLACE", store, "STORE")
        a = m["mara"].get(art)
        if a is None:
            add(x, "ARTICLE_NOT_EXIST")
        else:
            if a["mstae"] == "03":
                add(x, "ARTICLE_BLOCKED")
            elif not a["raube"]:
                add(x, "STORAGE_COND")
        k = (art, src)
        if k in m["mbew_v"] and m["mbew_v"][k] == 0:
            add(x, "MAP_ZERO", src, "RDC", f"Article Moving Price Not Maintained at {src}")
        elif (m["map_pc"].get(k) or 0) <= 0:
            add(x, "MAP_MISSING", src, "RDC", f"MAP not available at {src} (no moving price in MBEW)")
        if marc is not None:
            r = marc.get((src, art))
            if r is None or r["lgfsb"] not in ("0001", "0050"):
                add(x, "NOT_EXT_RDC", src, "RDC", f"Article Not extend {src} OR 0001/0050 LOC"
                    + ("" if r is None else f" (storage location {r['lgfsb'] or 'blank'})"))
            elif r["mtvfp"] != "KP":
                add(x, "AVAIL_CHECK", src, "RDC", f"Avail check for article should be KP at {src} (is {r['mtvfp'] or 'blank'})")
            h = hub_of(store, m["hub"])
            plants = [(src, "RDC", r)]
            if h:
                rh = marc.get((h, art))
                if rh is None:
                    add(x, "NOT_EXT_HUB", h, "HUB", f"Article Not extend at HUB {h}")
                plants.append((h, "HUB", rh))
            rs = marc.get((store, art))
            want_loc = "0001" if store.startswith("D") else "0002"
            if rs is None or rs["lgfsb"] != want_loc:
                add(x, "NOT_EXT_STORE", store, "STORE", f"Article Not extend at {store}"
                    + ("" if rs is None else f" (storage location {rs['lgfsb'] or 'blank'}, needs {want_loc})"))
            plants.append((store, "STORE", rs))
            for pl, role, rec in plants:
                if rec is None:
                    continue
                if rec["lvorm"]:
                    add(x, "DELETION_FLAG", pl, role, f"Article marked for deletion at {pl} ({role.lower()})")
                elif rec["mmsta"]:
                    add(x, "PLANT_STATUS", pl, role, f"Plant status {rec['mmsta']} at {pl} ({role.lower()}) — may block")
        snap_d = (m.get("snap") or {}).get(src)
        bdc_d = x.get("bdc_date")
        stock_ok = snap_d is not None and (bdc_d is None or snap_d < bdc_d)
        if str(x.get("atype") or "FRESH").upper() != "GRT" and stock_ok:
            sk = (src, art)                      # stock is keyed (RDC, article); MAP above is (article, RDC)
            have = left.get(sk, 0.0)
            if have <= 0:
                add(x, "NO_STOCK", src, "RDC", f"No stock in {src} pick bins — SAP drops this line", stock=0.0, sap_qty=0.0)
            elif have < qty:
                add(x, "STOCK_SHORT", src, "RDC", f"Only {have:,.0f} of {qty:,.0f} in {src} pick bins — SAP cuts the qty",
                    stock=have, sap_qty=have)
                left[sk] = 0.0
            else:
                left[sk] = have - qty
    return issues


def summarize(lines: Sequence[Dict[str, Any]], issues: Sequence[Dict[str, Any]], sap_checked: bool) -> Dict[str, Any]:
    """Per BDC verdict, per check counts and the fix lists (what each team corrects)."""
    by_bdc: Dict[str, Dict[str, Any]] = OrderedDict()
    for x in lines:
        b = by_bdc.setdefault(x["bdc_no"], {"bdc_no": x["bdc_no"], "src_rdc": x["src"], "alloc_type": x["atype"],
                                            "lines": 0, "qty": 0.0, "stores": set(), "articles": set()})
        b["lines"] += 1
        b["qty"] += x["qty"]
        b["stores"].add(x["store"])
        b["articles"].add(x["art"])
    err_ids: Dict[str, set] = defaultdict(set)
    warn_ids: Dict[str, set] = defaultdict(set)
    err_qty: Dict[str, Dict[int, float]] = defaultdict(dict)
    cut: Dict[str, float] = defaultdict(float)
    checks: Dict[str, Dict[str, Any]] = OrderedDict(
        (k, {"code": k, "level": v[0], "title": v[1], "fix_by": v[3], "lines": set(), "qty": {}, "stores": set(),
             "articles": set(), "bdcs": set()}) for k, v in CHECKS.items())
    for i in issues:
        c = checks[i["check_code"]]
        c["lines"].add(i["hist_id"])
        c["qty"][i["hist_id"]] = i["qty"]
        c["stores"].add(i["st_cd"])
        c["articles"].add(i["article_number"])
        c["bdcs"].add(i["bdc_no"])
        if i["level"] == "ERROR":
            err_ids[i["bdc_no"]].add(i["hist_id"])
            err_qty[i["bdc_no"]][i["hist_id"]] = i["qty"]
        else:
            warn_ids[i["bdc_no"]].add(i["hist_id"])
        if i["check_code"] in ("NO_STOCK", "STOCK_SHORT"):
            cut[i["bdc_no"]] += i["qty"] - float(i["sap_qty"] or 0)
    per_bdc = OrderedDict()
    for no, b in by_bdc.items():
        e, w = len(err_ids[no]), len(warn_ids[no] - err_ids[no])
        verdict = "REJECTED" if e else ("WARNINGS" if w else "CLEAN")
        per_bdc[no] = {"bdc_no": no, "src_rdc": b["src_rdc"], "alloc_type": b["alloc_type"], "lines": b["lines"],
                       "qty": b["qty"], "stores": len(b["stores"]), "articles": len(b["articles"]),
                       "err_lines": e, "err_qty": sum(err_qty[no].values()), "warn_lines": w,
                       "cut_qty": cut[no], "verdict": verdict}
    chk = []
    for c in checks.values():
        if c["code"] in ("NOT_EXT_RDC", "AVAIL_CHECK", "NOT_EXT_HUB", "NOT_EXT_STORE", "DELETION_FLAG",
                         "PLANT_STATUS") and not sap_checked:
            chk.append({**{k: c[k] for k in ("code", "level", "title", "fix_by")}, "lines": None, "qty": None,
                        "stores": None, "articles": None, "bdcs": None, "checked": False})
            continue
        chk.append({**{k: c[k] for k in ("code", "level", "title", "fix_by")}, "lines": len(c["lines"]),
                    "qty": sum(c["qty"].values()), "stores": len(c["stores"]), "articles": len(c["articles"]),
                    "bdcs": len(c["bdcs"]), "checked": True})
    all_err = set().union(*err_ids.values()) if err_ids else set()
    all_warn = (set().union(*warn_ids.values()) if warn_ids else set()) - all_err
    return {"per_bdc": per_bdc, "checks": chk, "lines": len(lines), "qty": sum(x["qty"] for x in lines),
            "err_lines": len(all_err), "err_qty": sum(v for d in err_qty.values() for v in d.values()),
            "warn_lines": len(all_warn), "cut_qty": sum(cut.values()), "sap_checked": sap_checked}


def fix_lists(issues: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """What each team corrects, one row per thing to fix (not per BDC line)."""
    ext: Dict[Tuple[str, str], Dict[str, Any]] = OrderedDict()
    mp: Dict[Tuple[str, str], Dict[str, Any]] = OrderedDict()
    art: Dict[Tuple[str, str], Dict[str, Any]] = OrderedDict()
    st: Dict[Tuple[str, str], Dict[str, Any]] = OrderedDict()
    stk: Dict[Tuple[str, str], Dict[str, Any]] = OrderedDict()

    def acc(d, key, base, i):
        r = d.setdefault(key, {**base, "stores": set(), "bdcs": set(), "lines": 0, "qty": 0.0})
        r["stores"].add(i["st_cd"])
        r["bdcs"].add(i["bdc_no"])
        r["lines"] += 1
        r["qty"] += i["qty"]
        return r

    for i in issues:
        c = i["check_code"]
        a = i["article_number"]
        if c in ("NOT_EXT_RDC", "AVAIL_CHECK", "NOT_EXT_HUB", "NOT_EXT_STORE", "DELETION_FLAG", "PLANT_STATUS"):
            acc(ext, (a, i["plant"], c), {"article_number": a, "plant": i["plant"], "plant_role": i["plant_role"],
                                          "issue": CHECKS[c][1], "level": i["level"], "check_code": c,
                                          "maj_cat": i["maj_cat"]}, i)
        elif c in ("MAP_ZERO", "MAP_MISSING"):
            acc(mp, (a, i["plant"]), {"article_number": a, "plant": i["plant"], "issue": CHECKS[c][1],
                                      "level": i["level"], "check_code": c, "maj_cat": i["maj_cat"]}, i)
        elif c in ("ARTICLE_NOT_EXIST", "ARTICLE_BLOCKED", "STORAGE_COND"):
            acc(art, (a, c), {"article_number": a, "issue": CHECKS[c][1], "level": i["level"], "check_code": c,
                              "maj_cat": i["maj_cat"]}, i)
        elif c in ("STORE_NOT_FOUND", "BUSINESS_PLACE"):
            acc(st, (i["st_cd"], c), {"st_cd": i["st_cd"], "issue": CHECKS[c][1], "level": i["level"],
                                      "check_code": c}, i)
        elif c in ("NO_STOCK", "STOCK_SHORT"):
            r = acc(stk, (a, i["src_rdc"]), {"article_number": a, "src_rdc": i["src_rdc"], "maj_cat": i["maj_cat"],
                                              "short_qty": 0.0}, i)
            r["short_qty"] += i["qty"] - float(i["sap_qty"] or 0)

    def done(d):
        out = []
        for r in d.values():
            r = dict(r)
            stores = sorted(s for s in r["stores"] if s)
            r["store_count"] = len(stores)
            r["stores"] = ", ".join(stores[:40]) + (" …" if len(stores) > 40 else "")
            r["bdcs"] = ", ".join(sorted(r["bdcs"]))
            out.append(r)
        return sorted(out, key=lambda r: (r.get("level") != "ERROR", -r["qty"]))
    return {"extend": done(ext), "map": done(mp), "article": done(art), "store": done(st), "stock": done(stk)}


# ── the run (background) ────────────────────────────────────────────────────
_RUNNING: Dict[int, threading.Thread] = {}
_LOCK = threading.Lock()


def running(conn) -> Optional[Dict[str, Any]]:
    """A check started in the last hour and not finished (one at a time — SAP is read for every one)."""
    if not conn.execute(text(f"SELECT OBJECT_ID('dbo.{RUN_TABLE}','U')")).scalar():
        return None
    r = conn.execute(text(f"""
        SELECT TOP 1 RUN_ID, BDC_NOS, CREATED_BY, STARTED_AT FROM dbo.{RUN_TABLE} WITH (NOLOCK)
         WHERE STATE = 'RUNNING' AND STARTED_AT >= DATEADD(HOUR, -1, SYSDATETIME())
         ORDER BY RUN_ID DESC""")).fetchone()
    return {"run_id": r[0], "bdc_nos": r[1], "created_by": r[2], "started_at": r[3]} if r else None


def start(eng, bdc_nos: Sequence[str], created_by: str, with_sap: bool = True,
          sf_connect: Optional[Callable[[], Any]] = None, read_table: Optional[Callable[..., Dict]] = None,
          sap_env: Optional[Callable[[], str]] = None, background: bool = True, store_eng=None) -> int:
    """Make the run row and check in a thread; returns RUN_ID (the page polls `get_run`).
    eng = where the BDC lines are (ARS_BDC_HISTORY, read only); store_eng = where the check's own two tables
    are (default: eng)."""
    st = store_eng if store_eng is not None else eng
    nos = sorted({str(b).strip() for b in bdc_nos if str(b or "").strip()})
    if not nos:
        raise BdcCheckError("Pick at least one BDC NO to check.")
    if len(",".join(nos)) > 590:
        raise BdcCheckError("Too many BDC NOs in one check — pick fewer (about 40 at most).")
    with _LOCK:
        with st.begin() as sconn:
            ensure_tables(sconn)
            busy = running(sconn)
            if busy:
                raise BdcCheckError(f"A BDC check is already running (run {busy['run_id']}, {busy['bdc_nos']}, "
                                    f"by {busy['created_by'] or '?'}) — wait for it to finish.")
        with eng.connect() as conn:
            counts = {r[0]: tuple(r[1:]) for r in conn.execute(text(f"""
                SELECT ALLOCATION_NUMBER, {_counts_sql(conn)}
                  FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                 WHERE ALLOCATION_NUMBER IN ({", ".join(f":b{i}" for i in range(len(nos)))})
                 GROUP BY ALLOCATION_NUMBER"""),
                {f"b{i}": b for i, b in enumerate(nos)}).fetchall()}
        missing = [b for b in nos if b not in counts]
        if missing:
            raise BdcCheckError(f"No BDC lines for: {', '.join(missing)}")
        closed = not_open(counts)
        if closed:
            raise BdcCheckError("Only open BDCs are checked (no line DO'd, not closed on the Open BDC Report): "
                                + "; ".join(closed) + ".")
        with st.begin() as sconn:
            run_id = int(sconn.execute(text(f"""
                INSERT INTO dbo.{RUN_TABLE} (BDC_NOS, STATE, CREATED_BY, WITH_SAP, STEP)
                OUTPUT INSERTED.RUN_ID VALUES (:n, 'RUNNING', :u, :s, 'Starting')"""),
                {"n": ",".join(nos), "u": created_by, "s": 1 if with_sap else 0}).scalar())
    args = (eng, st, run_id, nos, with_sap, sf_connect, read_table, sap_env)
    if not background:
        _run(*args)
        return run_id
    t = threading.Thread(target=_run, args=args, daemon=True, name=f"bdc-check-{run_id}")
    _RUNNING[run_id] = t
    t.start()
    return run_id


def _step(eng, run_id: int, step: str, done: Optional[int] = None, total: Optional[int] = None) -> None:
    try:
        with eng.begin() as conn:
            conn.execute(text(f"UPDATE dbo.{RUN_TABLE} SET STEP = :s, DONE_STEPS = :d, TOTAL_STEPS = :t "
                              f"WHERE RUN_ID = :r"), {"s": step[:300], "d": done, "t": total, "r": run_id})
    except Exception as e:                       # progress only — never stop the check for it
        logger.warning(f"bdc check {run_id}: progress not saved: {e}")


def _run(eng, st, run_id, nos, with_sap, sf_connect, read_table, sap_env) -> None:
    try:
        if sf_connect is None:
            from app.services import get_data_snowflake as gsf
            sf_connect = gsf.connect
        _step(st, run_id, "Reading the BDC lines")
        with eng.connect() as conn:
            lines = read_lines(conn, nos)
        _step(st, run_id, f"Reading store / article / MAP / hub / stock from Snowflake ({len(lines):,} lines)")
        m = load_masters(lines, sf_connect)
        marc = None
        sap_note = ""
        env = ""
        if with_sap:
            if read_table is None:
                from app.services import sap_client
                read_table = sap_client.read_table
                sap_env = sap_env or (lambda: sap_client._resolve_conn()["default_env"])
            try:
                env = sap_env() if sap_env else ""
                want = marc_pairs(lines, m["hub"])
                n_calls = sum((len(v) + SAP_CHUNK - 1) // SAP_CHUNK for v in want.values())
                _step(st, run_id, f"Reading article listing (MARC) from SAP {env}", 0, n_calls)
                marc = read_marc(want, read_table,
                                 lambda d, t: (d % 10 == 0 or d == t) and _step(
                                     st, run_id, f"Reading article listing (MARC) from SAP {env}", d, t))
            except Exception as e:               # SAP down: the rest of the check still stands
                logger.warning(f"bdc check {run_id}: SAP MARC not read: {e}")
                sap_note = f"SAP not read ({str(e)[:200]}) — listing not checked"
                marc = None
        _step(st, run_id, "Checking every line")
        issues = evaluate(lines, m, marc)
        mark_cancelled(lines, issues)
        summ = summarize(lines, issues, marc is not None)
        summ["stock_asof"] = m["stock_asof"]
        summ["sap_env"] = env
        summ["sap_note"] = sap_note
        _step(st, run_id, f"Saving {len(issues):,} issues")
        for no, b in summ["per_bdc"].items():     # stock checked only where the snapshot is older than the BDC
            b["stock_checked"] = any(x["bdc_no"] == no and str(x.get("atype") or "").upper() != "GRT"
                                     and (m.get("snap") or {}).get(x["src"]) is not None
                                     and (x.get("bdc_date") is None or m["snap"][x["src"]] < x["bdc_date"])
                                     for x in lines)
        with st.begin() as conn:
            conn.execute(text(f"DELETE FROM dbo.{ISSUE_TABLE} WHERE RUN_ID = :r"), {"r": run_id})
            cols = ["hist_id", "bdc_no", "src_rdc", "st_cd", "article_number", "maj_cat", "qty", "level",
                    "check_code", "plant", "plant_role", "message", "fix_by", "stock_qty", "sap_qty"]
            ins = text(f"""INSERT INTO dbo.{ISSUE_TABLE} (RUN_ID, HIST_ID, BDC_NO, SRC_RDC, ST_CD, ARTICLE_NUMBER,
                           MAJ_CAT, QTY, LEVEL, CHECK_CODE, PLANT, PLANT_ROLE, MESSAGE, FIX_BY, STOCK_QTY, SAP_QTY)
                           VALUES (:run_id, {", ".join(":" + c for c in cols)})""")
            for i in range(0, len(issues), INSERT_CHUNK):
                conn.execute(ins, [{"run_id": run_id, **{c: r[c] for c in cols}} for r in issues[i:i + INSERT_CHUNK]])
            conn.execute(text(f"""
                UPDATE dbo.{RUN_TABLE} SET STATE = 'DONE', FINISHED_AT = SYSDATETIME(), STEP = :st,
                       SAP_CHECKED = :sc, SAP_ENV = :env, LINES = :l, QTY = :q, ERR_LINES = :el, ERR_QTY = :eq,
                       WARN_LINES = :wl, CUT_QTY = :cq, STOCK_ASOF = :sa, SUMMARY = :sm, DONE_STEPS = NULL,
                       TOTAL_STEPS = NULL
                 WHERE RUN_ID = :r"""),
                {"st": "Done" + (f" — {sap_note}" if sap_note else ""), "sc": 1 if marc is not None else 0,
                 "env": env, "l": summ["lines"], "q": summ["qty"], "el": summ["err_lines"], "eq": summ["err_qty"],
                 "wl": summ["warn_lines"], "cq": summ["cut_qty"], "sa": m["stock_asof"][:200],
                 "sm": json.dumps(summ, default=str), "r": run_id})
    except Exception as e:
        logger.error(f"bdc check {run_id} failed: {e}\n{traceback.format_exc()}")
        try:
            with st.begin() as conn:
                conn.execute(text(f"""UPDATE dbo.{RUN_TABLE} SET STATE = 'FAILED', FINISHED_AT = SYSDATETIME(),
                                      ERROR_TEXT = :e, STEP = 'Failed' WHERE RUN_ID = :r"""),
                             {"e": f"{type(e).__name__}: {e}"[:1000], "r": run_id})
        except Exception:
            pass
    finally:
        _RUNNING.pop(run_id, None)


# ── reading results ─────────────────────────────────────────────────────────
def _run_row(r) -> Dict[str, Any]:
    try:
        summ = json.loads(r[16]) if r[16] else None
    except ValueError:
        summ = None
    return {"run_id": r[0], "bdc_nos": [b for b in str(r[1] or "").split(",") if b], "state": r[2],
            "started_at": r[3], "finished_at": r[4], "created_by": r[5], "with_sap": bool(r[6]),
            "sap_checked": None if r[7] is None else bool(r[7]), "sap_env": r[8], "step": r[9],
            "done_steps": r[10], "total_steps": r[11], "lines": r[12], "err_lines": r[13], "warn_lines": r[14],
            "stock_asof": r[15], "summary": summ, "error": r[17]}


_RUN_COLS = ("RUN_ID, BDC_NOS, STATE, STARTED_AT, FINISHED_AT, CREATED_BY, WITH_SAP, SAP_CHECKED, SAP_ENV, STEP, "
             "DONE_STEPS, TOTAL_STEPS, LINES, ERR_LINES, WARN_LINES, STOCK_ASOF, SUMMARY, ERROR_TEXT")


def get_run(conn, run_id: int) -> Optional[Dict[str, Any]]:
    if not conn.execute(text(f"SELECT OBJECT_ID('dbo.{RUN_TABLE}','U')")).scalar():
        return None
    r = conn.execute(text(f"SELECT {_RUN_COLS} FROM dbo.{RUN_TABLE} WITH (NOLOCK) WHERE RUN_ID = :r"),
                     {"r": int(run_id)}).fetchone()
    return _run_row(r) if r else None


def list_runs(conn, limit: int = 40) -> List[Dict[str, Any]]:
    if not conn.execute(text(f"SELECT OBJECT_ID('dbo.{RUN_TABLE}','U')")).scalar():
        return []
    rows = conn.execute(text(f"SELECT TOP {int(limit)} {_RUN_COLS} FROM dbo.{RUN_TABLE} WITH (NOLOCK) "
                             f"ORDER BY RUN_ID DESC")).fetchall()
    out = []
    for r in rows:
        d = _run_row(r)
        d.pop("summary", None)
        out.append(d)
    return out


def get_issues(conn, run_id: int) -> List[Dict[str, Any]]:
    if not conn.execute(text(f"SELECT OBJECT_ID('dbo.{ISSUE_TABLE}','U')")).scalar():
        return []
    rows = conn.execute(text(f"""
        SELECT HIST_ID, BDC_NO, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, QTY, LEVEL, CHECK_CODE, PLANT,
               PLANT_ROLE, MESSAGE, FIX_BY, STOCK_QTY, SAP_QTY, ID
          FROM dbo.{ISSUE_TABLE} WITH (NOLOCK) WHERE RUN_ID = :r ORDER BY ID"""), {"r": int(run_id)}).fetchall()
    keys = ["hist_id", "bdc_no", "src_rdc", "st_cd", "article_number", "maj_cat", "qty", "level", "check_code",
            "plant", "plant_role", "message", "fix_by", "stock_qty", "sap_qty", "id"]
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        d["title"] = CHECKS.get(d["check_code"], ("", d["check_code"]))[1]
        out.append(d)
    return out


# ── the Excel report ────────────────────────────────────────────────────────
def excel(run: Dict[str, Any], issues: Sequence[Dict[str, Any]]) -> bytes:
    """SUMMARY, ISSUES (every line) and one sheet per team's fix list (openpyxl, write-only — big BDCs stay fast)."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook(write_only=True)
    hfont, hfill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
    red, amber, green = Font(bold=True, color="B42318"), Font(bold=True, color="8A5A00"), Font(bold=True, color="0F7B6C")
    big, it = Font(bold=True, size=13), Font(italic=True, color="5A6676")

    def cell(ws, v, font=None, fmt=None, head=False):
        c = WriteOnlyCell(ws, value=v)
        if head:
            c.font, c.fill, c.alignment = hfont, hfill, Alignment(wrap_text=True, vertical="top")
        elif font is not None:
            c.font = font
        if fmt:
            c.number_format = fmt
        return c

    def lvl_font(v):
        return red if v in ("ERROR", "REJECTED") else amber if v in ("WARNING", "WARNINGS") else green

    s = run.get("summary") or {}
    sm = wb.create_sheet("SUMMARY")
    for col, w in zip("ABCDEFGHIJKL", (26, 10, 52, 30, 13, 13, 13, 13, 13, 13, 13, 16)):
        sm.column_dimensions[col].width = w
    sm.append([cell(sm, "BDC Check — the BDC against SAP ZSTODO5 upload rules (read only, nothing changed in SAP)", big)])
    sm.append([cell(sm, f"Run {run['run_id']} · {', '.join(run['bdc_nos'])} · by {run.get('created_by') or '?'} · "
                        f"finished {run.get('finished_at') or '-'} (IST)", it)])
    sm.append([cell(sm, f"Pick-bin stock: closing snapshot {s.get('stock_asof') or '-'} (today's picks / putaways not in it) · "
                        "listing (MARC): " + (f"read live from SAP {s.get('sap_env') or ''}" if s.get("sap_checked")
                                               else (s.get("sap_note") or "not checked")), it)])
    sm.append([cell(sm, "ERROR = ZSTODO5 stops the WHOLE BDC file until it is fixed or the line taken out · "
                        "WARNING = goes through but SAP drops / cuts the line or the DO / TO can fail", it)])
    sm.append([])
    sm.append([cell(sm, x, head=True) for x in ("BDC NO", "SRC RDC", "TYPE", "RESULT", "LINES", "QTY", "STORES", "ARTICLES",
                                                 "ERROR LINES", "ERROR QTY", "WARNING LINES", "QTY SAP WILL CUT (STOCK)")])
    words = {"REJECTED": "WILL BE REJECTED — fix errors first", "WARNINGS": "GOES THROUGH — with warnings", "CLEAN": "CLEAN"}
    for b in (s.get("per_bdc") or {}).values():
        sm.append([b["bdc_no"], b["src_rdc"] or "", b["alloc_type"] or "", cell(sm, words[b["verdict"]], lvl_font(b["verdict"]))]
                  + [cell(sm, float(b.get(k) or 0), fmt="#,##0") for k in
                     ("lines", "qty", "stores", "articles", "err_lines", "err_qty", "warn_lines", "cut_qty")])
    sm.append([])
    sm.append([cell(sm, x, head=True) for x in ("CHECK", "LEVEL", "WHAT SAP SAYS", "WHO FIXES", "LINES", "QTY", "STORES",
                                                 "ARTICLES")])
    for c in s.get("checks") or []:
        row = [c["title"], cell(sm, c["level"], lvl_font(c["level"])), CHECKS.get(c["code"], ("", "", ""))[2], c["fix_by"]]
        if not c.get("checked", True):
            row.append(cell(sm, "not checked (SAP not read)", it))
        else:
            row += [cell(sm, float(c.get(k) or 0), fmt="#,##0") for k in ("lines", "qty", "stores", "articles")]
        sm.append(row)

    def sheet(name, cols, rows):
        ws = wb.create_sheet(name)
        letters = [chr(65 + j) if j < 26 else "A" + chr(65 + j - 26) for j in range(len(cols))]
        for L, (k, _l, kind) in zip(letters, cols):
            ws.column_dimensions[L].width = 12 if kind == "n" else (50 if k in ("message", "stores") else 16)
        ws.freeze_panes = "A2"
        ws.append([cell(ws, c[1], head=True) for c in cols])
        for r in rows:
            out = []
            for k, _l, kind in cols:
                v = r.get(k)
                if kind == "n":
                    out.append(cell(ws, float(v or 0), fmt="#,##0"))
                elif k == "level":
                    out.append(cell(ws, str(v or ""), lvl_font(v)))
                else:
                    out.append("" if v is None else str(v))
            ws.append(out)
        ws.auto_filter.ref = f"A1:{letters[-1]}{max(len(rows), 1) + 1}"

    sheet("ISSUES", [("bdc_no", "BDC NO", "s"), ("src_rdc", "SRC RDC", "s"), ("st_cd", "STORE", "s"),
                     ("article_number", "ARTICLE", "s"), ("maj_cat", "MAJ_CAT", "s"), ("qty", "BDC QTY", "n"),
                     ("level", "LEVEL", "s"), ("title", "CHECK", "s"), ("message", "MESSAGE", "s"),
                     ("plant", "PLANT", "s"), ("plant_role", "PLANT TYPE", "s"), ("fix_by", "WHO FIXES", "s"),
                     ("stock_qty", "PICK-BIN STOCK LEFT", "n"), ("sap_qty", "QTY SAP WILL TAKE", "n")],
          [{**i, "title": CHECKS.get(i["check_code"], ("", i["check_code"]))[1]} for i in issues])
    fl = fix_lists(issues)
    sheet("EXTEND ARTICLE", [("article_number", "ARTICLE", "s"), ("plant", "PLANT", "s"), ("plant_role", "PLANT TYPE", "s"),
                             ("issue", "ISSUE", "s"), ("level", "LEVEL", "s"), ("maj_cat", "MAJ_CAT", "s"),
                             ("store_count", "STORES", "n"), ("lines", "BDC LINES", "n"), ("qty", "BDC QTY", "n"),
                             ("bdcs", "BDC NO", "s"), ("stores", "STORE LIST", "s")], fl["extend"])
    sheet("MAP", [("article_number", "ARTICLE", "s"), ("plant", "RDC", "s"), ("issue", "ISSUE", "s"),
                  ("level", "LEVEL", "s"), ("maj_cat", "MAJ_CAT", "s"), ("store_count", "STORES", "n"),
                  ("lines", "BDC LINES", "n"), ("qty", "BDC QTY", "n"), ("bdcs", "BDC NO", "s")], fl["map"])
    sheet("ARTICLE MASTER", [("article_number", "ARTICLE", "s"), ("issue", "ISSUE", "s"), ("level", "LEVEL", "s"),
                             ("maj_cat", "MAJ_CAT", "s"), ("store_count", "STORES", "n"), ("lines", "BDC LINES", "n"),
                             ("qty", "BDC QTY", "n"), ("bdcs", "BDC NO", "s")], fl["article"])
    sheet("STORE MASTER", [("st_cd", "STORE", "s"), ("issue", "ISSUE", "s"), ("level", "LEVEL", "s"),
                           ("lines", "BDC LINES", "n"), ("qty", "BDC QTY", "n"), ("bdcs", "BDC NO", "s")], fl["store"])
    sheet("STOCK", [("article_number", "ARTICLE", "s"), ("src_rdc", "RDC", "s"), ("maj_cat", "MAJ_CAT", "s"),
                    ("store_count", "STORES", "n"), ("lines", "BDC LINES", "n"), ("qty", "BDC QTY", "n"),
                    ("short_qty", "QTY SAP WILL CUT", "n"), ("bdcs", "BDC NO", "s")], fl["stock"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
