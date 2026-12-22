"""
manual_pend_check.py — checks for Pending Allocation › Manual Entry (user, 2026-11-19).

Before a manual row goes into ARS_PEND_ALC it must pass, in the order of the
entry list / file:

  1. The row is complete: SRC_RDC (dispatch warehouse), ST_CD (store), article,
     qty a whole number above 0.
  2. The store is in the store master, the article in the product master
     (vw_master_product). MAJ_CAT / GEN_ART_NUMBER / CLR come from the product
     master — the MAJ_CAT grid and MSA are keyed on them, and a typed MAJ_CAT
     that differs from the master would land the pending on the wrong grid row.
  1b. NO DUPLICATES (user, 2026-11-23): one row per SRC_RDC + store + article +
     type (blank = FRESH) in the list. Every copy of a key that appears twice or
     more is refused (DUPLICATE, a data error — keep one row with the full qty);
     open pending already in the ledger for the key is not a duplicate (it is in
     STK_TTL, so the need check counts it).
  3. STOCK (FRESH / blank rows only — GRT rows are not checked, user 2026-11-23
     "in case of GRT then not validate stock"): the dispatch warehouse has the
     qty free in MSA —
         free = Σ ARS_MSA_TOTAL.FNL_Q for (SRC_RDC = MSA RDC, article, type)
     (FNL_Q = STK − PEND − HOLD, so pending and holds are already out; the row's
     type FRESH / GRT picks the typed MSA row, blank = FRESH, as the MSA delta does).
     A GRT row's free GRT stock is still shown; its suggested qty is capped by the
     MAJ_CAT need alone.
  4. MAJ_CAT NEED: the store's MAJ_CAT still needs the qty —
         MBQ after growth = ROUND(MBQ × growth % / 100, 0)
         need             = MAX(0, ROUND(MBQ after growth − STK_TTL, 0))
     from ARS_GRID_MJ (WERKS = ST_CD, MAJ_CAT). STK_TTL already holds every open
     pending (PEND_ALC is part of it), so pending is not counted twice. growth %
     = the Listing page's saved "Grid MBQ Growth %" (AppSettings
     listing.mj_req_growth_pct, 100 when "Use default 100%" is ticked) — the same
     % the listing grows MJ_MBQ by and caps the MAJ_CAT grid at during
     allocation (rule_engine_pandas: the Primary MJ grid's cap = mj_req_growth_pct).

Rows are taken one after the other: a row that passes uses up stock and need
for the rows after it (same SRC_RDC × article × type, same store × MAJ_CAT);
a row that fails uses nothing. A row is refused whole — never cut to fit.

SUGGESTED QTY (user, 2026-11-19 "auto adjust / suggest revised qty"): after
the check, every row that failed ONLY on stock or MAJ_CAT need (NO_STOCK,
STOCK_SHORT, NO_NEED, NEED_SHORT) gets the qty that still fits:
    suggested = FLOOR(MIN(asked, stock left, need left))
where "left" is after EVERY OK row of the list (earlier and later — OK rows
keep their qty) and after the suggestions of the failed rows above it (list
order). Result: OK (fits as asked) / REVISE (only part fits: suggested is 1 to
asked − 1) / ERROR (nothing fits, or the row has a data error to fix first).
Because OK rows + suggestions never take more than the stock / need, the list
with the suggested qty put in passes the check as it is — the page's
"Use suggested qty" puts them in and checks again, and Submit saves as usual.

The same check runs on Check (dry run, every row back with its figures) and
again on every Submit chunk inside /manual-upload, under one app lock, so two
uploads can't both take the same stock / need. Earlier chunks are already in
the ledger by then (their MSA + grid delta applied), so the limits carry over
from chunk to chunk.

APPROVE WITHOUT CORRECTION (user, 2026-11-20 "validate after upload; in case of
admin or rights then can approve without correction"): the page checks a file
as soon as it is uploaded and the user corrects the rows. An admin (ADMIN /
SUPER_ADMIN) or a user given the page action APPROVE "Approve without
correction" may instead save the rows that fail ONLY the stock / MAJ_CAT need
check as they are (APPROVE_ERRORS: no / short stock, no / short need, no MBQ,
MSA or grid not ready). A row with a data error (row incomplete, bad qty or
type, store / article not in the masters, no MAJ_CAT in the product master)
can never be saved — it has to be corrected. Each line says `can_approve`.

FA / CONS ROWS (central pending step 3, 2026-11-30 — FA & CONS pending lives in
ARS_PEND_ALC): a row of type FA or CONS is an FA & CONS line, so MSA stock and the
MAJ_CAT grid (clothing) are not checked. Instead, the FA & CONS rules of the FA & CONS
page's manual add (SN 207):
  * the store is ACTIVE 1 on the FA & CONS Store Master (ARS_FACONS_STORE_LIST)   FC_STORE
  * the article is DIV FA for a FA row, DIV CO for a CONS row                     FC_DIV
  * its ref article (product master REF_ART; blank / 0 / NA → 'G~' + GEN_ART, the
    Stock & MSA rule) is planned in the FA & CONS MBQ for that store and type
    (ARS_FACONS_MBQ, active rows)                                                  FC_NO_MBQ
All three are data errors (never approved as they are — only MBQ-planned ref articles
can be added). The row is saved with GEN_ART_NUMBER = the ref article and MAJ_CAT from
the MBQ (as every FA & CONS line), under SESSION_ID FACONS-<upload session>.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

# Table names — module constants so the SQL Server tests can point them at ## tables.
GRID_MJ = "ARS_GRID_MJ"
MSA_TOTAL = "ARS_MSA_TOTAL"
ST_MASTER = "Master_ALC_INPUT_ST_MASTER"
PROD_VIEW = "vw_master_product"
FC_STORES = "ARS_FACONS_STORE_LIST"        # FA & CONS Store Master (is_active 1 / 0)
FC_MBQ = "ARS_FACONS_MBQ"                  # FA & CONS MBQ (stream, st_cd, ref_art, maj_cat, is_active)
SETTINGS_TABLE = "AppSettings"
GROWTH_KEY = "listing.mj_req_growth_pct"

LOCK_RESOURCE = "ARS_PEND_MANUAL_ENTRY"

# Error codes → plain words (the page and the error file show the words).
ERR_TEXT = {
    "NO_SRC_RDC":     "SRC_RDC missing",
    "NO_STORE":       "ST_CD missing (the MAJ_CAT need is checked per store)",
    "NO_ARTICLE":     "Article missing",
    "BAD_QTY":        "Qty must be a whole number above 0",
    "BAD_TYPE":       "Alloc_Type must be FRESH, GRT, FA, CONS or blank",
    "DUPLICATE":      "Duplicate row — same SRC_RDC + store + article + type as another row of this list",
    "STORE_UNKNOWN":  "Store not in the store master",
    "ART_UNKNOWN":    "Article not in the product master",
    "NO_MAJ_CAT":     "Article has no MAJ_CAT in the product master",
    "NO_STOCK":       "No free stock at the SRC_RDC (MSA)",
    "STOCK_SHORT":    "Qty above the free stock at the SRC_RDC (MSA)",
    "NO_MBQ":         "No MBQ for this store's MAJ_CAT (MAJ_CAT grid)",
    "NO_NEED":        "Store's MAJ_CAT needs nothing (stock already at MBQ after growth)",
    "NEED_SHORT":     "Qty above the store's MAJ_CAT need left",
    "GRID_NOT_READY": "MAJ_CAT grid (ARS_GRID_MJ) is empty or missing — try after Grid Builder finishes",
    "MSA_NOT_READY":  "MSA (ARS_MSA_TOTAL) is empty or missing — try after the MSA run",
    "FC_STORE":       "Store not ACTIVE 1 on the FA & CONS Store Master",
    "FC_DIV":         "Article's DIV does not match the type (FA needs DIV FA, CONS needs DIV CO)",
    "FC_NO_MBQ":      "Ref article not planned in the FA & CONS MBQ for this store and type",
}
ERR_ORDER = list(ERR_TEXT)

# Errors a smaller qty can cure; any other error has to be fixed in the row first.
FIT_ERRORS = frozenset({"NO_STOCK", "STOCK_SHORT", "NO_NEED", "NEED_SHORT"})

# Errors an approver (admin or the page's APPROVE right) may save as they are — the stock / MAJ_CAT
# need check only. Every other error is in the row's data and has to be corrected.
APPROVE_ERRORS = FIT_ERRORS | frozenset({"NO_MBQ", "MSA_NOT_READY", "GRID_NOT_READY"})


def can_approve(errors) -> bool:
    """True when a refused row failed only the stock / MAJ_CAT need check (an approver may save it as is)."""
    errs = set(errors or ())
    return bool(errs) and errs <= APPROVE_ERRORS


def approve_note(errors) -> str:
    """Short plain words for an approved row's REMARKS, e.g. 'NO STOCK, NEED SHORT'."""
    return ", ".join(e.replace("_", " ") for e in ERR_ORDER if e in set(errors or ()))

TYPES = ("FRESH", "GRT", "FA", "CONS")
FC_TYPES = ("FA", "CONS")
FC_DIV_OF = {"FA": "FA", "CONS": "CO"}
REF_MISSING = ("", "0", "NA", "N/A")       # facons_stock_service: no ref article → 'G~' + GEN_ART


def eff_ref(ref_art, gen_art) -> str:
    """The FA & CONS ref article of an article (facons_stock_service._eff_ref_sql, in Python)."""
    r = _s(ref_art)
    zero = False
    try:
        zero = float(r) == 0
    except ValueError:
        pass
    if r.upper() in REF_MISSING or zero:
        g = _art(gen_art)
        return f"G~{g}" if g else ""
    return _art(r)


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        if v.is_integer():
            return str(int(v))
    return str(v).strip()


def _art(v) -> str:
    """Article as text: '1110112278002.0' (Excel) → '1110112278002'."""
    s = _s(v)
    return re.sub(r"\.0+$", "", s) if re.fullmatch(r"\d+\.0+", s) else s


def round0(x: float) -> float:
    """SQL ROUND(x, 0) — half away from zero (Python's round() rounds half to even)."""
    return float(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)


def _qty(v) -> Optional[float]:
    s = _s(v).replace(",", "")
    if s == "":
        return None
    try:
        q = float(s)
    except ValueError:
        return None
    return q if math.isfinite(q) else None


def norm_type(v, default: Optional[str] = None) -> Tuple[Optional[str], bool]:
    """(type, ok): FRESH / GRT, blank → default (None when no default); anything else → (None, False)."""
    s = _s(v).upper()
    if s == "":
        d = _s(default).upper()
        return (d if d in TYPES else None), True
    return (s, True) if s in TYPES else (None, False)


# ── reference data ───────────────────────────────────────────────────────────
def growth_pct(conn) -> Tuple[float, str]:
    """The Listing page's saved Grid MBQ Growth % (100 when unset / bad) and where it came from."""
    try:
        v = conn.execute(text(
            f"SELECT setting_value FROM {SETTINGS_TABLE} WHERE setting_key = :k"
        ), {"k": GROWTH_KEY}).scalar()
    except Exception as e:  # no AppSettings → listing default
        logger.warning(f"[manual-check] growth % not read ({e}); using 100")
        return 100.0, "default (setting not readable)"
    try:
        g = float(v)
    except (TypeError, ValueError):
        return 100.0, "default (Listing page never saved)"
    if not math.isfinite(g) or g <= 0:
        return 100.0, "default (saved value not usable)"
    return g, "Listing page › Grid MBQ Growth %"


def _cols(conn, table: str) -> List[str]:
    """Column names of a table (works for #/## temp tables too); [] when it doesn't exist."""
    try:
        res = conn.execute(text(f"SELECT TOP 0 * FROM {table}"))
        cols = list(res.keys())
        res.close()
        return cols
    except Exception:
        return []


def _eq_key(conn, table: str, alias: str, col: str, key: str) -> str:
    """Join `alias.col = key` (key = a text column of a key temp table) without wrapping the
    big table's column in a CAST, so SQL can seek its index: a numeric column compares with
    TRY_CAST(key AS BIGINT), a text column directly (as the MSA / grid deltas match)."""
    kind = "text"
    try:
        res = conn.execute(text(f"SELECT TOP 0 [{col}] FROM {table}"))
        tc = res.cursor.description[0][1]
        res.close()
        if tc is int or getattr(tc, "__name__", "") in ("Decimal", "float"):
            kind = "num"
    except Exception:
        pass
    if kind == "num":
        return f"{alias}.[{col}] = TRY_CAST({key} AS BIGINT)"
    return f"{alias}.[{col}] = {key}"


def _pick(cols: List[str], *names: str) -> Optional[str]:
    up = {c.upper(): c for c in cols}
    for n in names:
        if n.upper() in up:
            return up[n.upper()]
    return None


def _load_keys(conn, name: str, cols: List[str], rows: List[tuple]) -> str:
    """Create a session temp table of key tuples (text, DATABASE_DEFAULT collation) and fill it."""
    defs = ", ".join(f"[{c}] NVARCHAR(60) COLLATE DATABASE_DEFAULT NOT NULL" for c in cols)
    conn.execute(text(f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}"))
    conn.execute(text(f"CREATE TABLE {name} ({defs})"))
    if rows:
        cur = conn.connection.cursor()
        try:
            try:
                cur.fast_executemany = True
            except Exception:
                pass
            ph = ", ".join("?" for _ in cols)
            cur.executemany(f"INSERT INTO {name} ({', '.join(f'[{c}]' for c in cols)}) VALUES ({ph})", rows)
        finally:
            cur.close()
    return name


def _drop(conn, *names: str) -> None:
    for n in names:
        try:
            conn.execute(text(f"IF OBJECT_ID('tempdb..{n}') IS NOT NULL DROP TABLE {n}"))
        except Exception:
            pass


def load_reference(conn, lines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Read what the check needs for these rows only: product master, store master,
    MSA free stock, MAJ_CAT grid and the growth %. All reads, NOLOCK."""
    ref: Dict[str, Any] = {"products": {}, "stores": set(), "stock": {}, "grid": {},
                           "grid_ready": True, "msa_ready": True, "msa_typed": False}
    ref["growth_pct"], ref["growth_source"] = growth_pct(conn)

    arts = sorted({ln["article_number"] for ln in lines if ln["article_number"]})
    stores = sorted({ln["st_cd"] for ln in lines if ln["st_cd"]})
    t_art, t_st, t_stk, t_grid = "#mpc_art", "#mpc_st", "#mpc_stk", "#mpc_grid"
    try:
        # product master — one row per article (MAX if the view repeats an article)
        if arts:
            _load_keys(conn, t_art, ["art"], [(a,) for a in arts])
            pcols = _cols(conn, PROD_VIEW)
            g_col = _pick(pcols, "GEN_ART_NUMBER", "GEN_ART")
            c_col = _pick(pcols, "CLR")
            d_col = _pick(pcols, "DIV")
            r_col = _pick(pcols, "REF_ART")
            sel_g = f"MAX(CAST(MP.[{g_col}] AS NVARCHAR(30)))" if g_col else "CAST(NULL AS NVARCHAR(30))"
            sel_c = f"MAX(CAST(MP.[{c_col}] AS NVARCHAR(50)))" if c_col else "CAST(NULL AS NVARCHAR(50))"
            sel_d = f"MAX(UPPER(LTRIM(RTRIM(CAST(MP.[{d_col}] AS NVARCHAR(20))))))" if d_col else "CAST(NULL AS NVARCHAR(20))"
            sel_r = f"MAX(LTRIM(RTRIM(CAST(MP.[{r_col}] AS NVARCHAR(60)))))" if r_col else "CAST(NULL AS NVARCHAR(60))"
            for r in conn.execute(text(f"""
                SELECT a.art,
                       MAX(LTRIM(RTRIM(CAST(MP.[MAJ_CAT] AS NVARCHAR(100))))) AS maj_cat,
                       {sel_g} AS gen_art, {sel_c} AS clr, {sel_d} AS div, {sel_r} AS ref_art
                FROM {t_art} a
                JOIN {PROD_VIEW} MP WITH (NOLOCK)
                  ON {_eq_key(conn, PROD_VIEW, 'MP', 'ARTICLE_NUMBER', 'a.art')}
                GROUP BY a.art
            """)).fetchall():
                ref["products"][r[0]] = {"maj_cat": _s(r[1]), "gen_art": _s(r[2]), "clr": _s(r[3]),
                                         "div": _s(r[4]).upper(), "ref_art": eff_ref(r[5], r[2])}

        # store master
        if stores:
            _load_keys(conn, t_st, ["st"], [(s,) for s in stores])
            ref["stores"] = {_s(r[0]) for r in conn.execute(text(f"""
                SELECT DISTINCT LTRIM(RTRIM(CAST(M.[ST_CD] AS NVARCHAR(20))))
                FROM {ST_MASTER} M WITH (NOLOCK)
                JOIN {t_st} s ON LTRIM(RTRIM(CAST(M.[ST_CD] AS NVARCHAR(20)))) = s.st
            """)).fetchall()}

        # FA & CONS (step 3): the FA & CONS Store Master + MBQ for the FA / CONS lines only
        fc_lines = [ln for ln in lines if ln["alloc_type"] in FC_TYPES]
        ref["fc_stores"], ref["fc_mbq"] = {}, {}
        if fc_lines:
            fc_st = sorted({ln["st_cd"].upper() for ln in fc_lines if ln["st_cd"]})
            if fc_st and _cols(conn, FC_STORES):
                p_: Dict[str, Any] = {f"s{i}": v for i, v in enumerate(fc_st)}
                ins = ", ".join(f":s{i}" for i in range(len(fc_st)))
                ref["fc_stores"] = {_s(r[0]).upper(): int(r[1] or 0) for r in conn.execute(text(
                    f"SELECT UPPER(LTRIM(RTRIM(st_cd))), CAST(is_active AS INT) FROM {FC_STORES} WITH (NOLOCK) "
                    f"WHERE UPPER(LTRIM(RTRIM(st_cd))) IN ({ins})"), p_).fetchall()}
            if fc_st and _cols(conn, FC_MBQ):
                act = " AND ISNULL(is_active, 1) = 1" if "is_active" in [c.lower() for c in _cols(conn, FC_MBQ)] else ""
                p_ = {f"s{i}": v for i, v in enumerate(fc_st)}
                ins = ", ".join(f":s{i}" for i in range(len(fc_st)))
                for r in conn.execute(text(
                        f"SELECT UPPER(stream), UPPER(LTRIM(RTRIM(st_cd))), LTRIM(RTRIM(ref_art)), MAX(maj_cat) "
                        f"FROM {FC_MBQ} WITH (NOLOCK) WHERE UPPER(LTRIM(RTRIM(st_cd))) IN ({ins}){act} "
                        f"GROUP BY UPPER(stream), UPPER(LTRIM(RTRIM(st_cd))), LTRIM(RTRIM(ref_art))"), p_).fetchall():
                    ref["fc_mbq"][(r[0], r[1], _s(r[2]))] = _s(r[3])

        # MSA free stock per (warehouse, article[, type])
        mcols = _cols(conn, MSA_TOTAL)
        a_col = _pick(mcols, "ARTICLE_NUMBER", "VAR_ART", "ARTICLE")
        if not mcols or not a_col or not _pick(mcols, "FNL_Q") or not _pick(mcols, "RDC"):
            ref["msa_ready"] = False
        else:
            typed = bool(_pick(mcols, "ALLOC_TYPE"))
            ref["msa_typed"] = typed
            keys = sorted({(ln["src_rdc"], ln["article_number"]) for ln in lines
                           if ln["src_rdc"] and ln["article_number"]})
            if keys:
                _load_keys(conn, t_stk, ["rdc", "art"], keys)
                col = lambda n: f"SUM(ISNULL(TRY_CAST(T.[{n}] AS FLOAT), 0))" if _pick(mcols, n) else "CAST(0 AS FLOAT)"
                t_sel = ("CASE WHEN ISNULL(T.[ALLOC_TYPE], '') = '' THEN 'FRESH' ELSE UPPER(T.[ALLOC_TYPE]) END"
                         if typed else "'FRESH'")
                for r in conn.execute(text(f"""
                    SELECT k.rdc, k.art, {t_sel} AS typ,
                           {col('FNL_Q')} AS fnl, {col('STK_QTY')} AS stk,
                           {col('PEND_QTY')} AS pend, {col('HOLD_QTY')} AS hold
                    FROM {t_stk} k
                    JOIN {MSA_TOTAL} T WITH (NOLOCK)
                      ON T.[RDC] = k.rdc AND {_eq_key(conn, MSA_TOTAL, 'T', a_col, 'k.art')}
                    GROUP BY k.rdc, k.art, {t_sel}
                """)).fetchall():
                    ref["stock"][(r[0], r[1], r[2])] = {
                        "free": float(r[3] or 0), "stk": float(r[4] or 0),
                        "pend": float(r[5] or 0), "hold": float(r[6] or 0)}
            if not ref["stock"]:
                ref["msa_ready"] = bool(conn.execute(text(
                    f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {MSA_TOTAL} WITH (NOLOCK)) THEN 1 ELSE 0 END"
                )).scalar())

        # MAJ_CAT grid per (store, MAJ_CAT)
        gcols = _cols(conn, GRID_MJ)
        if not gcols or not _pick(gcols, "MBQ") or not _pick(gcols, "STK_TTL"):
            ref["grid_ready"] = False
        else:
            pairs = set()
            for ln in lines:
                mc = (ref["products"].get(ln["article_number"]) or {}).get("maj_cat") or ""
                if ln["st_cd"] and mc:
                    pairs.add((ln["st_cd"], mc))
            if pairs:
                _load_keys(conn, t_grid, ["st", "mc"], sorted(pairs))
                pend = "SUM(ISNULL(TRY_CAST(G.[PEND_ALC] AS FLOAT), 0))" if _pick(gcols, "PEND_ALC") else "CAST(0 AS FLOAT)"
                for r in conn.execute(text(f"""
                    SELECT k.st, k.mc,
                           SUM(ISNULL(TRY_CAST(G.[MBQ] AS FLOAT), 0)),
                           SUM(ISNULL(TRY_CAST(G.[STK_TTL] AS FLOAT), 0)),
                           {pend}
                    FROM {t_grid} k
                    JOIN {GRID_MJ} G WITH (NOLOCK)
                      ON G.[WERKS] = k.st
                     AND G.[MAJ_CAT] = k.mc
                    GROUP BY k.st, k.mc
                """)).fetchall():
                    ref["grid"][(r[0], r[1])] = {"mbq": float(r[2] or 0), "stk_ttl": float(r[3] or 0),
                                                 "pend_alc": float(r[4] or 0)}
            if not ref["grid"]:
                ref["grid_ready"] = bool(conn.execute(text(
                    f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {GRID_MJ} WITH (NOLOCK) "
                    f"WHERE ISNULL(TRY_CAST([MBQ] AS FLOAT), 0) > 0) THEN 1 ELSE 0 END"
                )).scalar())
    finally:
        _drop(conn, t_art, t_st, t_stk, t_grid)
    return ref


# ── the check itself (pure — no DB) ──────────────────────────────────────────
def normalize(rows: List[Dict[str, Any]], default_alloc_type: Optional[str] = None) -> List[Dict[str, Any]]:
    """Input rows → lines with clean text keys and the entry's row number."""
    out = []
    for i, r in enumerate(rows or []):
        typ, type_ok = norm_type(r.get("alloc_type"), default_alloc_type)
        try:
            row_no = int(r.get("row") or 0) or (i + 1)
        except (TypeError, ValueError):
            row_no = i + 1
        out.append({
            "row":            row_no,
            "src_rdc":        _s(r.get("src_rdc") or r.get("rdc")),
            "st_cd":          _s(r.get("st_cd")),
            "article_number": _art(r.get("article_number")),
            "alloc_qty_in":   _s(r.get("alloc_qty")),
            "alloc_qty":      _qty(r.get("alloc_qty")),
            "alloc_type":     typ,
            "type_ok":        type_ok,
            "alloc_type_in":  _s(r.get("alloc_type")),
            "maj_cat_in":     _s(r.get("maj_cat")),
            "gen_art_in":     _art(r.get("gen_art_number")),
            "clr_in":         _s(r.get("clr")),
            "remarks":        _s(r.get("remarks")),
        })
    return out


def dup_key(ln: Dict[str, Any]) -> Optional[tuple]:
    """The row's key for the duplicate check: SRC_RDC + store + article + type (blank type = FRESH),
    upper-case; None while the row lacks one of them (it is refused for that anyway)."""
    if not (ln["src_rdc"] and ln["st_cd"] and ln["article_number"]):
        return None
    return (ln["src_rdc"].upper(), ln["st_cd"].upper(), ln["article_number"], ln["alloc_type"] or "FRESH")


def duplicates(lines: List[Dict[str, Any]]) -> Dict[int, List[int]]:
    """Line position → the OTHER rows of the list with the same key (only keys that appear twice or more)."""
    by_key: Dict[tuple, List[int]] = {}
    for i, ln in enumerate(lines):
        k = dup_key(ln)
        if k is not None:
            by_key.setdefault(k, []).append(i)
    out: Dict[int, List[int]] = {}
    for pos in by_key.values():
        if len(pos) > 1:
            for i in pos:
                out[i] = [lines[j]["row"] for j in pos if j != i]
    return out


def evaluate(lines: List[Dict[str, Any]], ref: Dict[str, Any]) -> Dict[str, Any]:
    """Run the checks row by row (entry order). Rows that pass use up stock and need.
    Every copy of a duplicated key is refused (DUPLICATE); GRT rows skip the stock check."""
    g = float(ref.get("growth_pct") or 100.0)
    stock_used: Dict[tuple, float] = {}
    need_used: Dict[tuple, float] = {}
    res_lines = []
    meta: List[tuple] = []          # per line: (stock key, free, grid key, need, stock checked) for the suggestions
    by_err: Dict[str, int] = {}
    dups = duplicates(lines)
    for i, ln in enumerate(lines):
        errs: List[str] = []
        notes: List[str] = []
        q = ln["alloc_qty"]
        prod = ref["products"].get(ln["article_number"]) if ln["article_number"] else None
        mc = (prod or {}).get("maj_cat") or ""
        gen = (prod or {}).get("gen_art") or ln["gen_art_in"]
        clr = (prod or {}).get("clr") or ln["clr_in"]
        typ = ln["alloc_type"] or "FRESH"   # blank type deducts the FRESH MSA row (the MSA delta's rule)
        fc = typ in FC_TYPES                # an FA & CONS line (step 3): FA & CONS checks, no stock / grid

        if not ln["src_rdc"]:
            errs.append("NO_SRC_RDC")
        if not ln["st_cd"]:
            errs.append("NO_STORE")
        if not ln["article_number"]:
            errs.append("NO_ARTICLE")
        if q is None or q <= 0 or not float(q).is_integer():
            errs.append("BAD_QTY")
        if not ln["type_ok"]:
            errs.append("BAD_TYPE")
        if i in dups:
            errs.append("DUPLICATE")
        if ln["st_cd"] and ln["st_cd"] not in ref["stores"]:
            errs.append("STORE_UNKNOWN")
        fc_ref = fc_mc = ""
        if fc:
            fc_ref = (prod or {}).get("ref_art") or ""
            fc_mc = ref.get("fc_mbq", {}).get((typ, ln["st_cd"].upper(), fc_ref), None) if fc_ref else None
            if fc_mc:                       # FA & CONS lines carry the MBQ's MAJ_CAT and the ref as GEN_ART
                mc = fc_mc
            if fc_ref:
                gen = fc_ref
        if ln["article_number"] and prod is None:
            errs.append("ART_UNKNOWN")
        elif prod is not None and not mc:
            errs.append("NO_MAJ_CAT")
        if fc:
            act = ref.get("fc_stores", {}).get(ln["st_cd"].upper()) if ln["st_cd"] else None
            if ln["st_cd"] and act != 1:
                errs.append("FC_STORE")
            if prod is not None and (prod.get("div") or "") != FC_DIV_OF[typ]:
                errs.append("FC_DIV")
            elif prod is not None and ln["st_cd"] and fc_mc is None:
                errs.append("FC_NO_MBQ")
            notes.append(f"{typ}: FA & CONS line — checked against the FA & CONS Store Master and MBQ "
                         f"(ref {fc_ref or '-'}); no MSA stock / MAJ_CAT grid check")

        if prod is not None and mc:
            if not ln["maj_cat_in"]:
                notes.append("MAJ_CAT filled from the product master")
            elif ln["maj_cat_in"].upper() != mc.upper():
                notes.append(f"MAJ_CAT {ln['maj_cat_in']} → {mc} (product master)")
            if fc:
                if fc_ref and ln["gen_art_in"] and ln["gen_art_in"] != fc_ref:
                    notes.append(f"GEN_ART {ln['gen_art_in']} → {fc_ref} (the ref article)")
            elif (prod.get("gen_art") and ln["gen_art_in"] and ln["gen_art_in"] != prod["gen_art"]):
                notes.append(f"GEN_ART {ln['gen_art_in']} → {prod['gen_art']} (product master)")
            if (prod.get("clr") and ln["clr_in"] and ln["clr_in"].upper() != prod["clr"].upper()):
                notes.append(f"CLR {ln['clr_in']} → {prod['clr']} (product master)")

        # stock at the dispatch warehouse — not checked for GRT rows (user, 2026-11-23: "in case of GRT
        # then not validate stock"); their free stock is still shown
        check_stock = typ not in ("GRT",) + FC_TYPES
        if typ == "GRT":
            notes.append("GRT: stock not checked (MAJ_CAT need only)")
        sk = (ln["src_rdc"], ln["article_number"], typ)
        st_row = ref["stock"].get(sk)
        free = (st_row or {}).get("free", 0.0)
        stock_before = max(0.0, free - stock_used.get(sk, 0.0))
        if check_stock and ln["src_rdc"] and ln["article_number"]:
            if not ref.get("msa_ready", True):
                errs.append("MSA_NOT_READY")
            elif q is not None and q > 0:
                if stock_before <= 0:
                    errs.append("NO_STOCK")
                elif q > stock_before + 1e-9:
                    errs.append("STOCK_SHORT")

        # store's MAJ_CAT need
        gk = (ln["st_cd"], mc)
        gr = ref["grid"].get(gk) if (ln["st_cd"] and mc) else None
        mbq = (gr or {}).get("mbq")
        stk_ttl = (gr or {}).get("stk_ttl")
        mbq_g = round0(mbq * g / 100.0) if mbq is not None else None
        need = max(0.0, round0(mbq_g - (stk_ttl or 0.0))) if mbq_g is not None else None
        need_before = max(0.0, need - need_used.get(gk, 0.0)) if need is not None else None
        if fc:                              # FA & CONS: the MBQ check above, not the clothing grid
            gr = mbq = stk_ttl = mbq_g = need = need_before = None
        elif ln["st_cd"] and mc and "STORE_UNKNOWN" not in errs:
            if not ref.get("grid_ready", True):
                errs.append("GRID_NOT_READY")
            elif gr is None or not mbq:
                errs.append("NO_MBQ")
            elif q is not None and q > 0:
                if need_before <= 0:
                    errs.append("NO_NEED" if need_used.get(gk, 0.0) == 0 else "NEED_SHORT")
                elif q > need_before + 1e-9:
                    errs.append("NEED_SHORT")

        ok = not errs
        if ok:
            if check_stock:
                stock_used[sk] = stock_used.get(sk, 0.0) + q
            if not fc:
                need_used[gk] = need_used.get(gk, 0.0) + q
        for e in errs:
            by_err[e] = by_err.get(e, 0) + 1
        meta.append((sk, free, gk, need, check_stock))
        res_lines.append({
            "row":            ln["row"],
            "status":         "OK" if ok else "ERROR",
            "errors":         errs,
            "error_text":     "; ".join(_explain(e, ln, q, stock_before, free,
                                                 typ if ref.get("msa_typed") else "",
                                                 mbq, g, mbq_g, stk_ttl, need, need_before,
                                                 dups.get(i)) for e in errs),
            "note":           "; ".join(notes),
            "src_rdc":        ln["src_rdc"],
            "st_cd":          ln["st_cd"],
            "article_number": ln["article_number"],
            "alloc_qty":      q if q is not None else ln["alloc_qty_in"],
            "alloc_type":     ln["alloc_type"] or "",
            "alloc_type_in":  ln["alloc_type_in"],
            "maj_cat":        mc or ln["maj_cat_in"],
            "maj_cat_in":     ln["maj_cat_in"],
            "gen_art_number": gen or "",
            "clr":            clr or "",
            "remarks":        ln["remarks"],
            "stock_type":     typ,
            "stock_free":     free if st_row is not None else (0.0 if ln["src_rdc"] and ln["article_number"] else None),
            "stock_before":   stock_before if ln["src_rdc"] and ln["article_number"] else None,
            "stock_after":    (stock_before - q) if ok and check_stock else None,
            "stock_checked":  check_stock,
            "dup_rows":       dups.get(i) or [],
            "mbq":            mbq,
            "growth_pct":     g,
            "mbq_grown":      mbq_g,
            "stk_ttl":        stk_ttl,
            "need":           need,
            "need_before":    need_before,
            "need_after":     (need_before - q) if ok and need_before is not None else None,
        })

    suggest(res_lines, meta, stock_used, need_used)
    for x in res_lines:
        x["can_approve"] = x["status"] != "OK" and can_approve(x["errors"])

    ok_lines = [x for x in res_lines if x["status"] == "OK"]
    err_lines = [x for x in res_lines if x["status"] != "OK"]
    rev_lines = [x for x in res_lines if x["result"] == "REVISE"]
    apr_lines = [x for x in err_lines if x["can_approve"]]
    qn = lambda xs: sum(float(x["alloc_qty"]) for x in xs if isinstance(x["alloc_qty"], (int, float)))
    rev_qty = sum(float(x["suggested_qty"]) for x in rev_lines)
    return {
        "lines":       res_lines,
        "rows":        len(res_lines),
        "ok_rows":     len(ok_lines),
        "error_rows":  len(err_lines),
        "ok_qty":      qn(ok_lines),
        "error_qty":   qn(err_lines),
        # suggestion pass: rows where only part fits, what fits, and what nothing can save
        "revise_rows":      len(rev_lines),
        "revise_qty_asked": qn(rev_lines),
        "revise_qty":       rev_qty,
        "fail_rows":        len(err_lines) - len(rev_lines),
        "fail_qty":         qn(err_lines) - qn(rev_lines),
        # approve without correction: refused rows an approver may save as they are / rows to correct
        "approve_rows":     len(apr_lines),
        "approve_qty":      qn(apr_lines),
        "fix_rows":         len(err_lines) - len(apr_lines),
        "fix_qty":          qn(err_lines) - qn(apr_lines),
        "by_error":   [{"code": c, "text": ERR_TEXT[c], "rows": by_err[c]} for c in ERR_ORDER if c in by_err],
        "growth_pct":  g,
        "growth_source": ref.get("growth_source", ""),
        "msa_typed":   bool(ref.get("msa_typed")),
        "grid_ready":  bool(ref.get("grid_ready", True)),
        "msa_ready":   bool(ref.get("msa_ready", True)),
    }


def suggest(res_lines: List[Dict[str, Any]], meta: List[tuple],
            ok_stock: Dict[tuple, float], ok_need: Dict[tuple, float]) -> None:
    """Suggested qty per line (in place): OK rows keep their qty; a row that failed only on
    stock / MAJ_CAT need gets FLOOR(MIN(asked, stock left, need left)), "left" being after
    every OK row of the list and the suggestions above it. A GRT row (stock not checked) is
    capped by the need alone. Sets result / suggested_qty / suggest_text / fit_stock_left /
    fit_need_left."""
    stock_taken = dict(ok_stock)     # every OK row's qty, earlier and later
    need_taken = dict(ok_need)
    for x, (sk, free, gk, need, check_stock) in zip(res_lines, meta):
        x["fit_stock_left"] = None
        x["fit_need_left"] = None
        if x["status"] == "OK":
            x.update(result="OK", suggested_qty=x["alloc_qty"], suggest_text="")
            continue
        errs = set(x["errors"])
        if not errs <= FIT_ERRORS:
            x.update(result="ERROR", suggested_qty=None,
                     suggest_text="No suggestion — fix the row first (see Why)")
            continue
        q = float(x["alloc_qty"])
        s_left = max(0.0, float(free or 0.0) - stock_taken.get(sk, 0.0)) if check_stock else math.inf
        n_left = max(0.0, float(need or 0.0) - need_taken.get(gk, 0.0))
        s = float(math.floor(min(q, s_left, n_left) + 1e-9))
        x["fit_stock_left"] = s_left if check_stock else None
        x["fit_need_left"] = n_left
        by = "MAJ_CAT need left" if n_left <= s_left else "free stock left"
        figs = (f"MAJ_CAT need left {_n(n_left)}"
                + (f", free stock left {_n(s_left)}" if check_stock else " (GRT: stock not checked)")
                + " after the OK rows and the suggestions above")
        if s > 0:
            if check_stock:
                stock_taken[sk] = stock_taken.get(sk, 0.0) + s
            need_taken[gk] = need_taken.get(gk, 0.0) + s
            x.update(result="REVISE", suggested_qty=s,
                     suggest_text=f"Save {_n(s)} of {_n(q)} — capped by the {by} ({figs})")
        else:
            x.update(result="ERROR", suggested_qty=0.0,
                     suggest_text=f"Nothing fits — {figs}")


def _n(x) -> str:
    if x is None:
        return "-"
    x = float(x)
    return f"{int(x):,}" if x.is_integer() else f"{x:,.1f}"


def _explain(code, ln, q, stock_before, free, typ, mbq, g, mbq_g, stk_ttl, need, need_before,
             dup_rows=None) -> str:
    """One error in plain words, with the figures behind it. `typ` = 'FRESH ' / 'GRT ' when MSA is typed."""
    t = f"{typ} " if typ else ""
    if code == "DUPLICATE":
        others = ", ".join(str(r) for r in (dup_rows or [])[:10]) + (" …" if len(dup_rows or []) > 10 else "")
        return (f"Duplicate row: same SRC_RDC + store + article + type as row {others} — "
                f"keep one row with the full qty")
    if code == "NO_STOCK":
        if free > 0:
            return f"No {t}stock left at {ln['src_rdc']}: earlier rows of this list took all {_n(free)} free"
        return f"No free {t}stock at {ln['src_rdc']} (MSA FNL_Q 0)"
    if code == "STOCK_SHORT":
        tail = f" after earlier rows of this list (FNL_Q {_n(free)})" if free > stock_before else ""
        return f"Only {_n(stock_before)} {t}free at {ln['src_rdc']}{tail}, asked {_n(q)}"
    if code == "NO_NEED":
        return (f"MAJ_CAT needs nothing: MBQ {_n(mbq)} × {_n(g)}% = {_n(mbq_g)}, "
                f"stock incl. pending {_n(stk_ttl)}")
    if code == "NEED_SHORT":
        tail = f" after earlier rows of this list (need {_n(need)})" if (need or 0) > (need_before or 0) else ""
        return (f"MAJ_CAT need left {_n(need_before)}{tail}, asked {_n(q)} "
                f"(MBQ {_n(mbq)} × {_n(g)}% = {_n(mbq_g)} − stock incl. pending {_n(stk_ttl)})")
    if code == "BAD_QTY":
        return f"Qty must be a whole number above 0 (got '{ln['alloc_qty_in']}')"
    if code == "BAD_TYPE":
        return f"Alloc_Type must be FRESH, GRT, FA, CONS or blank (got '{ln['alloc_type_in']}')"
    if code == "FC_STORE":
        return f"Store {ln['st_cd']} is not ACTIVE 1 on the FA & CONS Store Master"
    if code == "FC_DIV":
        return (f"Article {ln['article_number']} is not DIV {FC_DIV_OF.get(ln['alloc_type'] or '', '?')} — "
                f"a FA row needs a DIV FA article, a CONS row a DIV CO article")
    if code == "FC_NO_MBQ":
        return (f"Its ref article has no {ln['alloc_type']} MBQ for {ln['st_cd']} — only MBQ-planned ref articles "
                f"can be added (FA & CONS › MBQ Master)")
    if code == "STORE_UNKNOWN":
        return f"Store {ln['st_cd']} not in the store master"
    if code == "ART_UNKNOWN":
        return f"Article {ln['article_number']} not in the product master"
    return ERR_TEXT.get(code, code)


def for_reply(res: Dict[str, Any], ok_cap: int = 20000, err_cap: int = 50000) -> Dict[str, Any]:
    """Keep the Check answer small for 150k-row files: every OK row number (Submit needs them),
    full lines for the first `err_cap` error rows and the first `ok_cap` OK rows."""
    lines = res.get("lines") or []
    err = [ln for ln in lines if ln["status"] != "OK"]
    ok = [ln for ln in lines if ln["status"] == "OK"]
    shown = sorted(err[:err_cap] + ok[:ok_cap], key=lambda ln: ln["row"])
    # every REVISE row's [row, suggested qty] — "Use suggested qty" needs all of them, not just the shown lines
    sugg = [[ln["row"], ln["suggested_qty"]] for ln in lines if ln.get("result") == "REVISE"]
    # every row an approver may save as it is (Approve & submit sends all of them, shown or not)
    apr = [ln["row"] for ln in err if ln.get("can_approve")]
    return {**res, "lines": shown, "ok_row_numbers": [ln["row"] for ln in ok], "suggested": sugg,
            "approve_row_numbers": apr,
            "lines_ok_shown": min(len(ok), ok_cap), "lines_err_shown": min(len(err), err_cap)}


def check_manual_rows(conn, rows: List[Dict[str, Any]],
                      default_alloc_type: Optional[str] = None) -> Dict[str, Any]:
    """Check manual-entry rows against stock and MAJ_CAT need. Reads only."""
    lines = normalize(rows, default_alloc_type)
    if not lines:
        return evaluate([], {"products": {}, "stores": set(), "stock": {}, "grid": {},
                             "growth_pct": growth_pct(conn)[0]})
    ref = load_reference(conn, lines)
    return evaluate(lines, ref)


# ── one manual upload at a time (check + insert) ─────────────────────────────
def take_lock(conn, timeout_ms: int = 120000) -> bool:
    """Session app lock so two uploads can't both pass the check on the same stock / need."""
    # No result set on purpose: a SELECT after EXEC would need SET NOCOUNT ON, and that
    # setting stays on the pooled connection (the 2026-11-18 login StaleDataError).
    try:
        conn.execute(text(
            "DECLARE @rc INT; EXEC @rc = sp_getapplock @Resource = :r, @LockMode = 'Exclusive', "
            "@LockOwner = 'Session', @LockTimeout = :t; "
            "IF @rc < 0 RAISERROR('manual entry lock busy', 16, 1);"
        ), {"r": LOCK_RESOURCE, "t": int(timeout_ms)})
        return True
    except Exception as e:
        logger.warning(f"[manual-check] app lock not taken: {e}")
        return False


def release_lock(conn) -> None:
    try:
        conn.execute(text("EXEC sp_releaseapplock @Resource = :r, @LockOwner = 'Session'"),
                     {"r": LOCK_RESOURCE})
    except Exception:
        pass
