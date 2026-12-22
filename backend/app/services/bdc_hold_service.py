"""
BDC Hold — the three dispatch-control tables Generate BDC obeys, kept on a page
(Pending Allocation › BDC Hold), with periods, history and the gap report of the
open pending they hold. Spec: frontend/public/docs/manual/pendalc.md › 5a. BDC Hold.

    KINDS                       STORE_MAJCAT  ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC (STORE, MAJ_CAT)
                                DIV_DELETE    ARS_DIVISION_DELETE_BDC            (STORE, DIV)
                                ARTICLE_HOLD  ARS_HOLD_ARTICLE_BDC               (GEN_ART_NUMBER, CLR)
                                SEPARATE_BDC  ARS_SEPARATE_BDC_MAJ_CAT           (STORE, MAJ_CAT) — 2026-11-26:
                                              not a hold — these MAJ_CATs go in a BDC of their own
                                              (liquid / damage-prone); Generate BDC sends them in a
                                              second BDC NO + file per SRC RDC
                                STORE = 'ALL' = every store (the store-keyed tables)
    period                      VALID_FROM / VALID_TO (DATE, blank = no limit → permanent): a rule
                                holds only while today (IST) is inside it — ACTIVE; before it
                                UPCOMING, after it EXPIRED (kept until deleted)
    rules(conn, kind)           each rule + what it covers in open pending (IS_CLOSED = 0, PEND > 0):
                                lines / units / stores, held now (rule ACTIVE, no open BDC) and
                                already in an open BDC, FRESH / GRT units
    gap_lines(conn, …)          the open pending rows the ACTIVE rules hold back (all, one table, one
                                rule) — or, with include_open_bdc, also those already in an open BDC
    adhoc_lines(conn, keys)     held-now rows of the gap report as Adhoc Close lines (2026-12-16): for the
                                direct close and the ready-filled Adhoc Close file
    summary(conn)               per table: rules ACTIVE / UPCOMING / EXPIRED, ALL-store rules; totals
    add / edit / delete_rules   one transaction each; every change in ARS_BDC_HOLD_AUDIT (history)
    check / apply_upload        rows from an Excel / CSV file (2026-11-24): each row ADD / UPDATE PERIOD /
                                ALREADY THERE / NO CHANGE / ERROR with why; saved in one transaction,
                                history SOURCE 'UPLOAD · <file>'
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import text

from app.services import bdc_generate_service as G
from app.services.pend_alc_service import BDC_HISTORY_TABLE, PEND_ALC_TABLE, src_rdc_sql

ALL = G.ALL_STORES
AUDIT_TABLE = "ARS_BDC_HOLD_AUDIT"
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"
MAX_ROWS = 20000                       # one add / edit / delete call
GAP_CAP = 200000

KINDS: Dict[str, Dict[str, Any]] = {
    "STORE_MAJCAT": {"table": "ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC", "cols": ("STORE", "MAJ_CAT"),
                     "label": "store × MAJ_CAT", "plain": G.MATCH_STORE_MAJCAT},
    "DIV_DELETE":   {"table": "ARS_DIVISION_DELETE_BDC", "cols": ("STORE", "DIV"),
                     "label": "division delete", "plain": G.MATCH_DIV_DELETE},
    "ARTICLE_HOLD": {"table": "ARS_HOLD_ARTICLE_BDC", "cols": ("GEN_ART_NUMBER", "CLR"),
                     "label": "article hold", "plain": G.MATCH_ARTICLE_HOLD},
    # not a hold: the MAJ_CATs Generate BDC sends in a separate BDC (2026-11-26)
    "SEPARATE_BDC": {"table": G.SEPARATE_TABLE, "cols": ("STORE", "MAJ_CAT"),
                     "label": "separate BDC", "plain": G.MATCH_SEPARATE, "separate": True},
}
MAJCAT_KINDS = ("STORE_MAJCAT", "SEPARATE_BDC")     # store × MAJ_CAT keyed
# columns BDC Hold adds to each table (nullable → metadata-only ALTER; other readers unaffected)
EXTRA_COLS = [("VALID_FROM", "DATE"), ("VALID_TO", "DATE"), ("ADDED_BY", "NVARCHAR(100)"),
              ("ADDED_AT", "DATETIME2"), ("NOTE", "NVARCHAR(500)")]

_T = PEND_ALC_TABLE
_T_SRC = src_rdc_sql()
_TODAY = G.TODAY_SQL


class HoldError(Exception):
    """A refusal the user can act on (shown as it is)."""


def kind_name(v: Any) -> str:
    k = str(v or "").strip().upper()
    if k not in KINDS:
        raise HoldError(f"Unknown hold table '{v}' (STORE_MAJCAT, DIV_DELETE, ARTICLE_HOLD or SEPARATE_BDC)")
    return k


def _ready(conn, name: str) -> None:
    """The Separate BDC table is made (with its first list) the first time it is needed."""
    if KINDS[name].get("separate"):
        G.ensure_separate_table(conn)


def _exists(conn, table: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": table}).scalar())


def _cols(conn, table: str) -> set:
    return {str(r[0]).upper() for r in conn.execute(text(
        "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(:t)"), {"t": table}).fetchall()}


def ensure_schema(conn) -> None:
    """Period + who/when/note columns on the hold tables, the Separate BDC table, and the history table."""
    G.ensure_separate_table(conn)
    for k in KINDS.values():
        if not _exists(conn, k["table"]):
            continue
        have = _cols(conn, k["table"])
        for c, typ in EXTRA_COLS:
            if c not in have:
                conn.execute(text(f"ALTER TABLE {k['table']} ADD [{c}] {typ} NULL"))
    conn.execute(text(f"""
        IF OBJECT_ID('{AUDIT_TABLE}', 'U') IS NULL
        CREATE TABLE {AUDIT_TABLE} (
            ID         BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
            KIND       NVARCHAR(20)  NOT NULL,
            ACTION     NVARCHAR(10)  NOT NULL,
            K1         NVARCHAR(255) NULL,
            K2         NVARCHAR(255) NULL,
            VALID_FROM DATE          NULL,
            VALID_TO   DATE          NULL,
            OLD_FROM   DATE          NULL,
            OLD_TO     DATE          NULL,
            CHANGED_BY NVARCHAR(100) NULL,
            CHANGED_AT DATETIME2     NOT NULL DEFAULT SYSDATETIME(),
            NOTE       NVARCHAR(500) NULL,
            SOURCE     NVARCHAR(200) NULL
        )"""))
    if "SOURCE" not in _cols(conn, AUDIT_TABLE):     # 2026-11-24: PAGE or UPLOAD · <file>
        conn.execute(text(f"ALTER TABLE {AUDIT_TABLE} ADD SOURCE NVARCHAR(200) NULL"))
    conn.commit()


def _date(v: Any, what: str) -> Optional[_dt.date]:
    if v in (None, ""):
        return None
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        raise HoldError(f"{what} '{v}' is not a date (YYYY-MM-DD)")


def _period(conn, valid_from: Any, valid_to: Any) -> Tuple[Optional[_dt.date], Optional[_dt.date]]:
    """Checked period: to ≥ from, and not already over (blank = no limit)."""
    f, t = _date(valid_from, "From"), _date(valid_to, "To")
    if f and t and t < f:
        raise HoldError(f"To ({t}) is before From ({f})")
    today = conn.execute(text(f"SELECT {_TODAY}")).scalar()
    if t and t < today:
        raise HoldError(f"To ({t}) is already over (today is {today}) — the hold would never apply")
    return f, t


def _status_sql(alias: str = "r") -> str:
    return (f"CASE WHEN {alias}.VALID_FROM IS NOT NULL AND {alias}.VALID_FROM > {_TODAY} THEN 'UPCOMING' "
            f"WHEN {alias}.VALID_TO IS NOT NULL AND {alias}.VALID_TO < {_TODAY} THEN 'EXPIRED' ELSE 'ACTIVE' END")


# ═══════════════════════════════════════════════════════════════════════════
#  what the rules hold
# ═══════════════════════════════════════════════════════════════════════════
_P_COLS = f"""ISNULL(ST_CD,'') AS ST_CD, {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, ISNULL(MAJ_CAT,'') AS MAJ_CAT,
       ISNULL(GEN_ART_NUMBER,'') AS GEN_ART_NUMBER, ISNULL(CLR,'') AS CLR, PEND_QTY,
       {G.type_sql('ALLOC_TYPE')} AS ATYPE,
       CASE WHEN {G.NO_OPEN_BDC_PREDICATE} THEN 0 ELSE 1 END AS IN_BDC"""

_KEY = "CONCAT(p.SRC_RDC,'|',p.ST_CD,'|',p.ARTICLE_NUMBER)"
_AGG = f"""COUNT(DISTINCT CASE WHEN p.ARTICLE_NUMBER IS NOT NULL THEN {_KEY} END) AS LINES,
       ISNULL(SUM(p.PEND_QTY), 0) AS UNITS,
       ISNULL(SUM(CASE WHEN p.IN_BDC = 0 AND R_ACTIVE = 1 THEN p.PEND_QTY END), 0) AS HELD_UNITS,
       COUNT(DISTINCT CASE WHEN p.IN_BDC = 0 AND R_ACTIVE = 1 THEN {_KEY} END) AS HELD_LINES,
       ISNULL(SUM(CASE WHEN p.IN_BDC = 1 THEN p.PEND_QTY END), 0) AS IN_BDC_UNITS,
       COUNT(DISTINCT p.ST_CD) AS STORES,
       ISNULL(SUM(CASE WHEN p.ATYPE = 'FRESH' THEN p.PEND_QTY END), 0) AS FRESH_UNITS,
       ISNULL(SUM(CASE WHEN p.ATYPE = 'GRT' THEN p.PEND_QTY END), 0) AS GRT_UNITS"""


def rules(conn, kind: str) -> List[Dict[str, Any]]:
    """Every rule of one table with its period / status and the open pending it covers
    (held now counts only while the rule is ACTIVE and the line is not in an open BDC)."""
    name = kind_name(kind)
    k = KINDS[name]
    _ready(conn, name)
    if not _exists(conn, k["table"]):
        return []
    tbl, (c1, c2) = k["table"], k["cols"]
    per = "VALID_TO" in _cols(conn, tbl)
    r_cols = (f"r.VALID_FROM, r.VALID_TO, r.ADDED_BY, r.ADDED_AT, r.NOTE, {_status_sql('r')} AS R_STATUS"
              # typed NULLs: MAX() refuses an untyped NULL (tables BDC Hold has not written yet)
              if per else "CAST(NULL AS DATE) AS VALID_FROM, CAST(NULL AS DATE) AS VALID_TO, "
                          "CAST(NULL AS NVARCHAR(100)) AS ADDED_BY, CAST(NULL AS DATETIME2) AS ADDED_AT, "
                          "CAST(NULL AS NVARCHAR(500)) AS NOTE, 'ACTIVE' AS R_STATUS")
    if c2 == "MAJ_CAT":
        join = "p.MAJ_CAT = rr.K2 AND (rr.K1 = :all OR p.ST_CD = rr.K1)"
        pre = f"p AS (SELECT {_P_COLS} FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {k['plain']})"
    elif c2 == "DIV":
        join = "p.DIV = rr.K2 AND (rr.K1 = :all OR p.ST_CD = rr.K1)"
        pre = (f"g AS (SELECT DISTINCT MAJ_CAT, DIV FROM ARS_MSA_GEN_ART WITH (NOLOCK)), "
               f"p0 AS (SELECT {_P_COLS} FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {k['plain']}), "
               f"p AS (SELECT p0.*, g.DIV FROM p0 JOIN g ON g.MAJ_CAT = p0.MAJ_CAT)")
    else:
        join = "p.GEN_ART_NUMBER = rr.K1 AND p.CLR = rr.K2"
        pre = f"p AS (SELECT {_P_COLS} FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {k['plain']})"
    rows = conn.execute(text(f"""
        WITH {pre},
        r AS (SELECT LTRIM(RTRIM(r.{c1})) AS K1, LTRIM(RTRIM(ISNULL(r.{c2},''))) AS K2, {r_cols}
                FROM {tbl} r WITH (NOLOCK)),
        rr AS (SELECT r.*, CASE WHEN r.R_STATUS = 'ACTIVE' THEN 1 ELSE 0 END AS R_ACTIVE FROM r)
        SELECT rr.K1, rr.K2, MAX(rr.VALID_FROM), MAX(rr.VALID_TO), MAX(rr.ADDED_BY), MAX(rr.ADDED_AT),
               MAX(rr.NOTE), MAX(rr.R_STATUS), {_AGG}
          FROM rr
          LEFT JOIN p ON {join}
         GROUP BY rr.K1, rr.K2
    """), {"all": ALL}).fetchall()
    nm: Dict[str, str] = {}
    if c1 == "STORE":
        for r in conn.execute(text(f"SELECT UPPER(LTRIM(RTRIM(ST_CD))), MAX(ST_NM) FROM {STORE_MASTER} WITH (NOLOCK) "
                                   f"GROUP BY UPPER(LTRIM(RTRIM(ST_CD)))")).fetchall():
            nm[str(r[0])] = r[1]
    out = []
    for r in rows:
        out.append({
            "k1": r[0], "k2": r[1],
            "st_nm": ("every store" if r[0] == ALL else nm.get(str(r[0]).upper(), "")) if c1 == "STORE" else "",
            "valid_from": r[2].isoformat() if r[2] else None, "valid_to": r[3].isoformat() if r[3] else None,
            "added_by": r[4] or "", "added_at": r[5].isoformat() if r[5] else None, "note": r[6] or "",
            "status": r[7] or "ACTIVE",
            "lines": int(r[8] or 0), "units": float(r[9] or 0),
            "held_units": float(r[10] or 0), "held_lines": int(r[11] or 0),
            "in_bdc_units": float(r[12] or 0), "stores": int(r[13] or 0),
            "fresh_units": float(r[14] or 0), "grt_units": float(r[15] or 0),
        })
    return out


def _any_rule(matches: Sequence[str]) -> str:
    """'the open pending row matches any of these rules' — as ID IN (one set per rule, UNION):
    SQL Server runs each EXISTS as its own semi join, ~6× faster than m1 OR m2 OR m3
    (2026-11-24: 0.6 s vs 3.9 s on 585k rows; 0.1 s per rule vs 1.2 s for the OR on HOPC866)."""
    if len(matches) == 1:
        return matches[0]
    return (f"{_T}.ID IN (" + " UNION ".join(
        f"SELECT ID FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {m}" for m in matches) + ")")


def values(conn, kind: str) -> List[Dict[str, Any]]:
    """Choices for the add form: every MAJ_CAT (STORE_MAJCAT) or division (DIV_DELETE) ARS
    knows (ARS_MSA_GEN_ART + open pending) with the open pending it has now — lines, units,
    stores (0 = nothing to hold today)."""
    name = kind_name(kind)
    if name == "ARTICLE_HOLD":
        return []
    pend = (f"SELECT ISNULL(MAJ_CAT,'') AS MAJ_CAT, ISNULL(ST_CD,'') AS ST_CD, {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, PEND_QTY "
            f"FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND PEND_QTY > 0")
    lines = f"COUNT(DISTINCT CASE WHEN p.ARTICLE_NUMBER IS NOT NULL THEN {_KEY} END)"   # store × article, as rules()
    if name in MAJCAT_KINDS:
        sql = f"""
            WITH v AS (SELECT DISTINCT LTRIM(RTRIM(MAJ_CAT)) AS V FROM ARS_MSA_GEN_ART WITH (NOLOCK) WHERE ISNULL(MAJ_CAT,'') <> ''
                       UNION SELECT DISTINCT LTRIM(RTRIM(MAJ_CAT)) FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0 AND ISNULL(MAJ_CAT,'') <> ''),
                 p AS ({pend})
            SELECT v.V, {lines}, ISNULL(SUM(p.PEND_QTY), 0), COUNT(DISTINCT p.ST_CD)
              FROM v LEFT JOIN p ON p.MAJ_CAT = v.V GROUP BY v.V ORDER BY v.V"""
    else:
        sql = f"""
            WITH g AS (SELECT DISTINCT LTRIM(RTRIM(MAJ_CAT)) AS MAJ_CAT, LTRIM(RTRIM(DIV)) AS DIV FROM ARS_MSA_GEN_ART WITH (NOLOCK)
                        WHERE ISNULL(DIV,'') <> ''),
                 p AS ({pend})
            SELECT g.DIV, {lines}, ISNULL(SUM(p.PEND_QTY), 0), COUNT(DISTINCT p.ST_CD)
              FROM g LEFT JOIN p ON p.MAJ_CAT = g.MAJ_CAT GROUP BY g.DIV ORDER BY g.DIV"""
    return [{"value": r[0], "lines": int(r[1] or 0), "units": float(r[2] or 0), "stores": int(r[3] or 0)}
            for r in conn.execute(text(sql)).fetchall()]


def gap_lines(conn, kind: Optional[str] = None, k1: Optional[str] = None,
              k2: Optional[str] = None, include_open_bdc: bool = True,
              any_pending: bool = False) -> List[Dict[str, Any]]:
    """Gap report: the open pending rows (IS_CLOSED = 0, PEND > 0) that ACTIVE hold rules
    match — every rule, one table (kind) or one rule (kind + k1 + k2) — each with every
    rule it matches and HELD NOW (no open BDC: Generate BDC leaves it out) or IN OPEN BDC
    (already sent before the hold — the BDC NO). include_open_bdc=False: held now only.
    any_pending=True (kind + k1 + k2, upload check 2026-11-24): the open pending such a rule
    WOULD cover, whether or not the rule exists yet — status PENDING / IN OPEN BDC."""
    controls = G.existing_dispatch_controls(conn)
    any_pending = bool(any_pending and kind and k1 is not None and k2 is not None)
    if not controls and not any_pending:
        return []
    params: Dict[str, Any] = {"all": ALL}
    if kind:
        name = kind_name(kind)
        m = next((m for tbl, _, m in controls if tbl == KINDS[name]["table"]), None)
        if m is None and not any_pending:
            return []
        where = [] if any_pending else [m]
        c1, c2 = KINDS[name]["cols"]
        if k1 is not None and k2 is not None:
            params.update(k1=str(k1).strip(), k2=str(k2).strip())
            if c2 == "MAJ_CAT":
                where.append(f"ISNULL({_T}.MAJ_CAT,'') = :k2 AND (:k1 = :all OR ISNULL({_T}.ST_CD,'') = :k1)")
            elif c2 == "DIV":
                where.append(f"(:k1 = :all OR ISNULL({_T}.ST_CD,'') = :k1) AND EXISTS (SELECT 1 FROM ARS_MSA_GEN_ART gm "
                             f"WITH (NOLOCK) WHERE gm.MAJ_CAT = {_T}.MAJ_CAT AND gm.DIV = :k2)")
            else:
                where.append(f"ISNULL({_T}.GEN_ART_NUMBER,'') = :k1 AND ISNULL({_T}.CLR,'') = :k2")
    else:
        where = [_any_rule([m for _, _, m in controls])]
    if not include_open_bdc:
        where.append(G.NO_OPEN_BDC_PREDICATE)
    flags = "".join(f", CASE WHEN {m} THEN 1 ELSE 0 END AS HIT_{rule}" for _, rule, m in controls)
    names = [rule for _, rule, _ in controls]
    rule_sql, key_sql = G._held_cases(controls) if controls else ("CAST(NULL AS NVARCHAR(40))", "CAST(NULL AS NVARCHAR(200))")
    rows = conn.execute(text(f"""
        SELECT TOP {GAP_CAP}
               ISNULL(ST_CD,'') AS ST_CD, {_T_SRC} AS SRC_RDC, ARTICLE_NUMBER, ISNULL(MAJ_CAT,'') AS MAJ_CAT,
               ISNULL(GEN_ART_NUMBER,'') AS GEN_ART_NUMBER, ISNULL(CLR,'') AS CLR, {G.type_sql('ALLOC_TYPE')} AS ATYPE,
               SESSION_ID, ISNULL(ALLOC_MODE,'') AS ALLOC_MODE, ALLOC_QTY, DO_QTY, PEND_QTY, APPROVED_AT,
               DATEDIFF(DAY, APPROVED_AT, {_TODAY}) AS AGE_DAYS,
               ob.ALLOCATION_NUMBER AS OPEN_BDC_NO, {rule_sql} AS RULE_HIT, {key_sql} AS HELD_KEY{flags}
          FROM {_T} WITH (NOLOCK)
          OUTER APPLY (SELECT TOP 1 h.ALLOCATION_NUMBER FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
                        WHERE {src_rdc_sql('h')} = {_T_SRC} AND ISNULL(h.ST_CD,'') = ISNULL({_T}.ST_CD,'')
                          AND h.ARTICLE_NUMBER = {_T}.ARTICLE_NUMBER AND h.STATUS = 'OPEN'
                        ORDER BY h.ID DESC) ob
         WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {" AND ".join(where)}
         ORDER BY ST_CD, MAJ_CAT, ARTICLE_NUMBER
    """), params).fetchall()
    out = []
    for r in rows:
        hits = [G.HELD_LABELS.get(n, n) for i, n in enumerate(names) if int(r[17 + i] or 0)]
        out.append({
            "st_cd": r[0], "src_rdc": r[1], "article_number": r[2], "material_no": G._material(r[2]),
            "maj_cat": r[3], "gen_art_number": r[4], "clr": r[5], "alloc_type": r[6], "session_id": r[7],
            "mode": r[8], "alloc_qty": float(r[9] or 0), "do_qty": float(r[10] or 0), "pend_qty": float(r[11] or 0),
            "approved_at": r[12].isoformat() if r[12] else None, "age_days": int(r[13]) if r[13] is not None else None,
            "open_bdc_no": r[14] or "",
            "status": "IN OPEN BDC" if r[14] else ("PENDING" if any_pending else "HELD NOW"),
            "rule": G.HELD_LABELS.get(r[15], r[15] or ""), "held_key": r[16] or "", "rules": ", ".join(hits),
        })
    return out


def _held_why(g: Dict[str, Any]) -> str:
    """A held line's own REASON, plain ASCII (it lands in ARS_PEND_ALC.REMARKS):
    'BDC HOLD: KIDS (division delete)'."""
    what = g["held_key"] or "RULE"
    return f"BDC HOLD: {what} ({g['rule']})".replace("×", "x")


def adhoc_lines(conn, keys: Optional[Sequence[Sequence[Any]]]) -> Dict[str, Any]:
    """The gap report's rows as Adhoc Close lines (user 2026-12-16: "in this add adhoc closing option,
    where can direct implement or can download ready template"). `keys` = [[src_rdc, st_cd,
    article_number, session_id], …], the rows the page ticked or shows. The gap report is read again
    here, so only a row that is HELD NOW gets a line:
      left_in_bdc    it is in an open BDC (SAP may be making its DO)
      left_gone      not held any more — closed, DO'd, or the rule ended or was deleted
      left_no_store  no store or no session on the row (a blank ST_CD would close every store)
    One line per key (two pending rows of one session on a key = one line, as Adhoc Close joins
    them); QTY stays blank = all the session's pending. `by_hold` adds the lines up per rule."""
    want: Dict[Tuple[str, str, str, str], bool] = {}
    for k in keys or []:
        if not isinstance(k, (list, tuple)) or len(k) != 4:
            raise HoldError("Each row needs SRC RDC, ST_CD, ARTICLE and SESSION")
        want[tuple(str(v or "").strip() for v in k)] = False
    if not want:
        raise HoldError("No rows given")
    lines: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    in_bdc, no_store = set(), set()
    for g in gap_lines(conn):
        k = tuple(str(g[c] or "").strip() for c in ("src_rdc", "st_cd", "article_number", "session_id"))
        if k not in want:
            continue
        want[k] = True
        if not all(k):
            no_store.add(k)
        elif g["status"] != "HELD NOW":
            in_bdc.add(k)
        elif k in lines:
            lines[k]["pend_qty"] += g["pend_qty"]
            lines[k]["pend_rows"] += 1
        else:
            lines[k] = {**g, "src_rdc": k[0], "st_cd": k[1], "article_number": k[2], "session_id": k[3],
                        "qty": None, "reason": _held_why(g), "pend_rows": 1}
    by: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for ln in lines.values():
        b = by.setdefault((ln["held_key"], ln["rule"]), {"held_key": ln["held_key"], "rule": ln["rule"],
                                                         "rows": 0, "units": 0.0, "st": set()})
        b["rows"] += ln["pend_rows"]
        b["units"] += ln["pend_qty"]
        b["st"].add(ln["st_cd"])
    by_hold = [{**{k: v for k, v in b.items() if k != "st"}, "stores": len(b["st"])} for b in by.values()]
    return {"lines": list(lines.values()), "asked": len(want),
            "rows": sum(ln["pend_rows"] for ln in lines.values()),
            "units": sum(ln["pend_qty"] for ln in lines.values()),
            "stores": len({ln["st_cd"] for ln in lines.values()}),
            "by_hold": sorted(by_hold, key=lambda b: -b["units"]),
            "left_in_bdc": len(in_bdc), "left_no_store": len(no_store),
            "left_gone": sum(1 for seen in want.values() if not seen)}


def summary(conn) -> Dict[str, Any]:
    out: Dict[str, Any] = {"tables": {}}
    for name, k in KINDS.items():
        try:
            _ready(conn, name)
        except Exception:
            pass
        if not _exists(conn, k["table"]):
            out["tables"][name] = {"exists": False, "label": k["label"], "rules": 0}
            continue
        c1, c2 = k["cols"]
        per = "VALID_TO" in _cols(conn, k["table"])
        st = _status_sql("r") if per else "'ACTIVE'"
        r = conn.execute(text(f"""
            SELECT COUNT(*), COUNT(DISTINCT LTRIM(RTRIM(ISNULL({c2},'')))),
                   SUM(CASE WHEN LTRIM(RTRIM({c1})) = :all THEN 1 ELSE 0 END),
                   SUM(CASE WHEN {st} = 'ACTIVE' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN {st} = 'UPCOMING' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN {st} = 'EXPIRED' THEN 1 ELSE 0 END)
              FROM {k['table']} r WITH (NOLOCK)"""), {"all": ALL}).fetchone()
        out["tables"][name] = {"exists": True, "label": k["label"], "rules": int(r[0] or 0),
                               "values": int(r[1] or 0), "all_store_rules": int(r[2] or 0) if c1 == "STORE" else 0,
                               "active": int(r[3] or 0), "upcoming": int(r[4] or 0), "expired": int(r[5] or 0)}
    controls = G.existing_dispatch_controls(conn)
    if controls:
        r = conn.execute(text(f"""
            WITH p AS (SELECT {_P_COLS} FROM {_T} WITH (NOLOCK)
                        WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {_any_rule([m for _, _, m in controls])})
            SELECT COUNT(*), ISNULL(SUM(CASE WHEN IN_BDC = 0 THEN PEND_QTY END), 0),
                   ISNULL(SUM(CASE WHEN IN_BDC = 0 THEN 1 END), 0),
                   ISNULL(SUM(CASE WHEN IN_BDC = 1 THEN PEND_QTY END), 0), ISNULL(SUM(CASE WHEN IN_BDC = 1 THEN 1 END), 0),
                   COUNT(DISTINCT ST_CD)
              FROM p""")).fetchone()
        out.update(gap_rows=int(r[0] or 0), held_units=float(r[1] or 0), held_rows=int(r[2] or 0),
                   in_bdc_units=float(r[3] or 0), in_bdc_rows=int(r[4] or 0), gap_stores=int(r[5] or 0))
    if _exists(conn, G.SEPARATE_TABLE):
        # open pending the separate BDC rules (in force today) put in a separate BDC — not yet in
        # an open BDC; held lines are left out by the next BDC, so they are not counted here
        held = " OR ".join(m for _, _, m in controls) or "1 = 0"
        r = conn.execute(text(f"""
            SELECT COUNT(*), ISNULL(SUM(PEND_QTY), 0), COUNT(DISTINCT ISNULL(ST_CD,'')),
                   ISNULL(SUM(CASE WHEN {G.type_sql('ALLOC_TYPE')} = 'GRT' THEN PEND_QTY END), 0)
              FROM {_T} WITH (NOLOCK)
             WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND {G._match_separate(True)}
               AND {G.NO_OPEN_BDC_PREDICATE} AND NOT ({held})""")).fetchone()
        out.update(separate_rows=int(r[0] or 0), separate_units=float(r[1] or 0),
                   separate_stores=int(r[2] or 0), separate_grt_units=float(r[3] or 0))
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  change the rules (history in ARS_BDC_HOLD_AUDIT)
# ═══════════════════════════════════════════════════════════════════════════
def _codes(v: Any, upper: bool = True) -> List[str]:
    """Values from a list or pasted text (comma / new line / tab / semicolon). Spaces stay
    inside a value (MAJ_CATs have them)."""
    parts = v if isinstance(v, (list, tuple)) else re.split(r"[\n,;\t]+", str(v or ""))
    out: List[str] = []
    for p in parts:
        s = str(p or "").strip()
        s = s.upper() if upper else s
        if s and s not in out:
            out.append(s)
    return out


def _check_stores(conn, stores: Sequence[str]) -> List[str]:
    """Stores must be in the store master (or ALL)."""
    real = [s for s in stores if s != ALL]
    have = set()
    for i in range(0, len(real), 1000):
        chunk = real[i:i + 1000]
        ph = ",".join(f":s{j}" for j in range(len(chunk)))
        have |= {str(r[0]) for r in conn.execute(text(
            f"SELECT DISTINCT UPPER(LTRIM(RTRIM(ST_CD))) FROM {STORE_MASTER} WITH (NOLOCK) "
            f"WHERE UPPER(LTRIM(RTRIM(ST_CD))) IN ({ph})"), {f"s{j}": v for j, v in enumerate(chunk)}).fetchall()}
    return [s for s in real if s not in have]


def _unknown_values(conn, kind: str, values: Iterable[str]) -> List[str]:
    """Values ARS does not know (a warning only — a hold may be set before the stock comes)."""
    vals = list(dict.fromkeys(values))
    if not vals:
        return []
    if kind in MAJCAT_KINDS:
        sql = f"SELECT MAJ_CAT FROM ARS_MSA_GEN_ART WITH (NOLOCK) UNION SELECT MAJ_CAT FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0"
    elif kind == "DIV_DELETE":
        sql = "SELECT DIV FROM ARS_MSA_GEN_ART WITH (NOLOCK)"
    else:
        sql = (f"SELECT GEN_ART_NUMBER FROM ARS_MSA_GEN_ART WITH (NOLOCK) UNION "
               f"SELECT GEN_ART_NUMBER FROM {_T} WITH (NOLOCK) WHERE IS_CLOSED = 0")
    try:
        known = {str(r[0] or "").strip().upper() for r in conn.execute(text(f"SELECT DISTINCT X FROM ({sql}) t(X)")).fetchall()}
    except Exception:
        return []
    return [v for v in vals if v.upper() not in known]


def _pairs(name: str, conn, stores: Any, values: Any, articles: Any) -> Tuple[List[Tuple[str, str]], List[str]]:
    c1, c2 = KINDS[name]["cols"]
    if c1 == "STORE":
        st, vals = _codes(stores), _codes(values)
        if not st or not vals:
            raise HoldError("Give the store(s) (or ALL) and the " + ("MAJ_CAT(s)" if c2 == "MAJ_CAT" else "division(s)"))
        bad = _check_stores(conn, st)
        if bad:
            raise HoldError(f"{len(bad)} store(s) are not in the store master: " + ", ".join(bad[:15])
                            + (" …" if len(bad) > 15 else ""))
        return [(s, v) for s in st for v in vals], _unknown_values(conn, name, vals)
    lines = articles if isinstance(articles, (list, tuple)) else str(articles or "").splitlines()
    pairs = []
    for ln in lines:
        if isinstance(ln, (list, tuple)):
            a, c = str(ln[0] or "").strip(), str(ln[1] if len(ln) > 1 else "").strip()
        else:
            bits = [b for b in re.split(r"[\s,;\t/]+", str(ln).strip()) if b]
            if not bits:
                continue
            a, c = bits[0], " ".join(bits[1:])
        if not a or not c:
            raise HoldError(f"'{ln}': give GEN_ART and CLR (e.g. 1130141797 RED)")
        pairs.append((a.upper(), c.upper()))
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        raise HoldError("Give the GEN_ART / CLR pair(s)")
    return pairs, _unknown_values(conn, name, [a for a, _ in pairs])


def _log(conn, rows: List[Dict[str, Any]], source: str = "PAGE") -> None:
    if rows:
        conn.execute(text(f"""INSERT INTO {AUDIT_TABLE}
            (KIND, ACTION, K1, K2, VALID_FROM, VALID_TO, OLD_FROM, OLD_TO, CHANGED_BY, NOTE, SOURCE)
            VALUES (:k, :act, :a, :b, :vf, :vt, :of, :ot, :u, :n, :src)"""),
                     [{**r, "src": (source or "PAGE")[:200]} for r in rows])


def add_rules(conn, kind: str, stores: Any = None, values: Any = None, articles: Any = None,
              valid_from: Any = None, valid_to: Any = None, user: Optional[str] = None,
              note: Optional[str] = None) -> Dict[str, Any]:
    """Add rules in one transaction. STORE_MAJCAT / DIV_DELETE: every store × every value
    (a store may be ALL = every store). ARTICLE_HOLD: GEN_ART / CLR pairs ('1130141797 RED'
    per line). Period: valid_from / valid_to (blank = permanent). A rule that already
    exists is not changed (change its period with edit_rules); unknown stores refuse the call."""
    name = kind_name(kind)
    k = KINDS[name]
    c1, c2 = k["cols"]
    _ready(conn, name)
    if not _exists(conn, k["table"]):
        raise HoldError(f"{k['table']} does not exist on this database")
    ensure_schema(conn)
    pairs, warn = _pairs(name, conn, stores, values, articles)
    if len(pairs) > MAX_ROWS:
        raise HoldError(f"{len(pairs):,} rules in one go is more than {MAX_ROWS:,}")
    vf, vt = _period(conn, valid_from, valid_to)
    n = (note or "").strip()[:500] or None
    try:
        have = {(str(r[0]).strip().upper(), str(r[1] or "").strip().upper()) for r in conn.execute(text(
            f"SELECT {c1}, {c2} FROM {k['table']} WITH (UPDLOCK, HOLDLOCK)")).fetchall()}
        new = [p for p in pairs if (p[0].upper(), p[1].upper()) not in have]
        if new:
            conn.execute(text(f"""INSERT INTO {k['table']} ({c1}, {c2}, VALID_FROM, VALID_TO, ADDED_BY, ADDED_AT, NOTE)
                                  VALUES (:a, :b, :vf, :vt, :u, SYSDATETIME(), :n)"""),
                         [{"a": a, "b": b, "vf": vf, "vt": vt, "u": user, "n": n} for a, b in new])
            _log(conn, [{"k": name, "act": "ADD", "a": a, "b": b, "vf": vf, "vt": vt, "of": None, "ot": None,
                         "u": user, "n": n} for a, b in new])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    old = [{"k1": a, "k2": b} for a, b in pairs if (a.upper(), b.upper()) in have]
    return {"added": len(new), "already": len(old), "already_rules": old[:500], "unknown_values": warn,
            "valid_from": vf.isoformat() if vf else None, "valid_to": vt.isoformat() if vt else None}


def _keys(keys: Any) -> List[Tuple[str, str]]:
    pairs = list(dict.fromkeys((str(a or "").strip(), str(b or "").strip()) for a, b in (keys or [])))
    if not pairs:
        raise HoldError("Tick the rule(s) first")
    if len(pairs) > MAX_ROWS:
        raise HoldError(f"{len(pairs):,} rules in one go is more than {MAX_ROWS:,}")
    return pairs


def _old_periods(conn, k, pairs) -> Dict[Tuple[str, str], Tuple[Any, Any]]:
    c1, c2 = k["cols"]
    has = "VALID_TO" in _cols(conn, k["table"])
    sel = "VALID_FROM, VALID_TO" if has else "NULL, NULL"
    out = {}
    for r in conn.execute(text(f"SELECT LTRIM(RTRIM({c1})), LTRIM(RTRIM(ISNULL({c2},''))), {sel} "
                               f"FROM {k['table']} WITH (UPDLOCK, HOLDLOCK)")).fetchall():
        out[(str(r[0]), str(r[1]))] = (r[2], r[3])
    return {p: out[p] for p in pairs if p in out}


def edit_rules(conn, kind: str, keys: Any, valid_from: Any = None, valid_to: Any = None,
               user: Optional[str] = None, note: Optional[str] = None) -> Dict[str, Any]:
    """Change the period (and note) of the ticked rules — blank From / To = no limit."""
    name = kind_name(kind)
    k = KINDS[name]
    c1, c2 = k["cols"]
    ensure_schema(conn)
    pairs = _keys(keys)
    vf, vt = _period(conn, valid_from, valid_to)
    n = (note or "").strip()[:500] or None
    try:
        old = _old_periods(conn, k, pairs)
        rows, log = [], []
        for (a, b), (of, ot) in old.items():
            rows.append({"a": a, "b": b, "vf": vf, "vt": vt, "n": n})
            log.append({"k": name, "act": "EDIT", "a": a, "b": b, "vf": vf, "vt": vt, "of": of, "ot": ot,
                        "u": user, "n": n})
        if rows:
            conn.execute(text(f"""UPDATE {k['table']} SET VALID_FROM = :vf, VALID_TO = :vt,
                                         NOTE = COALESCE(:n, NOTE)
                                   WHERE LTRIM(RTRIM({c1})) = :a AND LTRIM(RTRIM(ISNULL({c2},''))) = :b"""), rows)
            _log(conn, log)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"changed": len(rows), "not_found": len(pairs) - len(rows)}


def delete_rules(conn, kind: str, keys: Any, user: Optional[str] = None,
                 note: Optional[str] = None) -> Dict[str, Any]:
    """Delete the ticked rules — their lines go into the next BDC again. Logged with the
    period the rule had."""
    name = kind_name(kind)
    k = KINDS[name]
    c1, c2 = k["cols"]
    ensure_schema(conn)
    pairs = _keys(keys)
    n = (note or "").strip()[:500] or None
    try:
        old = _old_periods(conn, k, pairs)
        if old:
            conn.execute(text(f"DELETE FROM {k['table']} WHERE LTRIM(RTRIM({c1})) = :a "
                              f"AND LTRIM(RTRIM(ISNULL({c2},''))) = :b"), [{"a": a, "b": b} for a, b in old])
            _log(conn, [{"k": name, "act": "DELETE", "a": a, "b": b, "vf": None, "vt": None, "of": of, "ot": ot,
                         "u": user, "n": n} for (a, b), (of, ot) in old.items()])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"deleted": len(old), "not_found": len(pairs) - len(old)}


def history(conn, limit: int = 5000) -> List[Dict[str, Any]]:
    if not _exists(conn, AUDIT_TABLE):
        return []
    src = "SOURCE" if "SOURCE" in _cols(conn, AUDIT_TABLE) else "CAST(NULL AS NVARCHAR(200))"
    rows = conn.execute(text(f"""
        SELECT TOP {int(limit)} ID, KIND, ACTION, K1, K2, VALID_FROM, VALID_TO, OLD_FROM, OLD_TO,
               CHANGED_BY, CHANGED_AT, NOTE, {src}
          FROM {AUDIT_TABLE} WITH (NOLOCK) ORDER BY ID DESC""")).fetchall()
    d = lambda v: v.isoformat() if v else None  # noqa: E731
    return [{"id": int(r[0]), "kind": r[1], "label": KINDS.get(r[1], {}).get("label", r[1]), "action": r[2],
             "k1": r[3], "k2": r[4], "valid_from": d(r[5]), "valid_to": d(r[6]), "old_from": d(r[7]),
             "old_to": d(r[8]), "changed_by": r[9] or "", "changed_at": d(r[10]), "note": r[11] or "",
             "source": r[12] or "PAGE"} for r in rows]


# ═══════════════════════════════════════════════════════════════════════════
#  upload (2026-11-24): rows from an Excel / CSV file — checked row by row, then
#  added in one transaction. The page reads the file; the rows come here as
#  {row, k1, k2, valid_from, valid_to, note} and are checked again on save.
# ═══════════════════════════════════════════════════════════════════════════
OUT_ADD, OUT_UPDATE, OUT_ALREADY, OUT_SAME, OUT_ERROR = "ADD", "UPDATE PERIOD", "ALREADY THERE", "NO CHANGE", "ERROR"
_ALL_WORDS = {"ALL", "ALL STORES", "*"}


def _cell(v: Any) -> str:
    """A file cell as text: trimmed, upper case, inner spaces single; a number cell
    (1130141797.0) without its '.0'."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = " ".join(str(v).split()).upper()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    return s


def _store_names(conn, stores: Sequence[str]) -> Dict[str, str]:
    """{store code: name} for the codes in the store master (a missing code = not in it)."""
    real = list(dict.fromkeys(s for s in stores if s and s != ALL))
    out: Dict[str, str] = {}
    for i in range(0, len(real), 1000):
        chunk = real[i:i + 1000]
        ph = ",".join(f":s{j}" for j in range(len(chunk)))
        for r in conn.execute(text(
                f"SELECT UPPER(LTRIM(RTRIM(ST_CD))), MAX(ST_NM) FROM {STORE_MASTER} WITH (NOLOCK) "
                f"WHERE UPPER(LTRIM(RTRIM(ST_CD))) IN ({ph}) GROUP BY UPPER(LTRIM(RTRIM(ST_CD)))"),
                {f"s{j}": v for j, v in enumerate(chunk)}).fetchall():
            out[str(r[0])] = r[1] or ""
    return out


def _pending_by_key(conn, name: str, values: Sequence[str]) -> Dict[Tuple[str, str], Tuple[int, float]]:
    """Open pending now (IS_CLOSED = 0, PEND > 0) per (store, MAJ_CAT / DIV) or per (GEN_ART, CLR)
    for the file's values: {key: (lines, units)} — lines = store × article, as rules()."""
    vals = list(dict.fromkeys(v for v in values if v))
    out: Dict[Tuple[str, str], Tuple[int, float]] = {}
    src = src_rdc_sql("p")
    lines = f"COUNT(DISTINCT CONCAT({src},'|',ISNULL(p.ST_CD,''),'|',p.ARTICLE_NUMBER))"
    for i in range(0, len(vals), 1000):
        chunk = vals[i:i + 1000]
        ph = ",".join(f":v{j}" for j in range(len(chunk)))
        prm = {f"v{j}": v for j, v in enumerate(chunk)}
        if name in MAJCAT_KINDS:
            sql = (f"SELECT UPPER(ISNULL(p.ST_CD,'')), UPPER(LTRIM(RTRIM(p.MAJ_CAT))), {lines}, SUM(p.PEND_QTY) "
                   f"FROM {_T} p WITH (NOLOCK) WHERE p.IS_CLOSED = 0 AND p.PEND_QTY > 0 "
                   f"AND UPPER(LTRIM(RTRIM(p.MAJ_CAT))) IN ({ph}) "
                   f"GROUP BY UPPER(ISNULL(p.ST_CD,'')), UPPER(LTRIM(RTRIM(p.MAJ_CAT)))")
        elif name == "DIV_DELETE":
            sql = (f"WITH g AS (SELECT DISTINCT LTRIM(RTRIM(MAJ_CAT)) AS MAJ_CAT, UPPER(LTRIM(RTRIM(DIV))) AS DIV "
                   f"FROM ARS_MSA_GEN_ART WITH (NOLOCK) WHERE UPPER(LTRIM(RTRIM(DIV))) IN ({ph})) "
                   f"SELECT UPPER(ISNULL(p.ST_CD,'')), g.DIV, {lines}, SUM(p.PEND_QTY) "
                   f"FROM {_T} p WITH (NOLOCK) JOIN g ON g.MAJ_CAT = LTRIM(RTRIM(p.MAJ_CAT)) "
                   f"WHERE p.IS_CLOSED = 0 AND p.PEND_QTY > 0 GROUP BY UPPER(ISNULL(p.ST_CD,'')), g.DIV")
        else:
            sql = (f"SELECT UPPER(LTRIM(RTRIM(p.GEN_ART_NUMBER))), UPPER(LTRIM(RTRIM(ISNULL(p.CLR,'')))), {lines}, "
                   f"SUM(p.PEND_QTY) FROM {_T} p WITH (NOLOCK) WHERE p.IS_CLOSED = 0 AND p.PEND_QTY > 0 "
                   f"AND UPPER(LTRIM(RTRIM(p.GEN_ART_NUMBER))) IN ({ph}) "
                   f"GROUP BY UPPER(LTRIM(RTRIM(p.GEN_ART_NUMBER))), UPPER(LTRIM(RTRIM(ISNULL(p.CLR,''))))")
        for r in conn.execute(text(sql), prm).fetchall():
            out[(str(r[0]), str(r[1]))] = (int(r[2] or 0), float(r[3] or 0))
    return out


def _existing(conn, k: Dict[str, Any], lock: bool) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """{(K1, K2) upper: {key as stored, from, to, note}} of the rules in the table now."""
    c1, c2 = k["cols"]
    per = "VALID_TO" in _cols(conn, k["table"])
    sel = "VALID_FROM, VALID_TO, NOTE" if per else "NULL, NULL, NULL"
    hint = "UPDLOCK, HOLDLOCK" if lock else "NOLOCK"
    out = {}
    for r in conn.execute(text(f"SELECT LTRIM(RTRIM({c1})), LTRIM(RTRIM(ISNULL({c2},''))), {sel} "
                               f"FROM {k['table']} WITH ({hint})")).fetchall():
        out[(str(r[0]).upper(), str(r[1]).upper())] = {"k1": str(r[0]), "k2": str(r[1]), "from": r[2], "to": r[3],
                                                       "note": r[4]}
    return out


def _plan_upload(conn, name: str, rows: Sequence[Dict[str, Any]], valid_from: Any, valid_to: Any,
                 update_existing: bool, lock: bool = False) -> Dict[str, Any]:
    """What saving the file would do, row by row: ADD / UPDATE PERIOD / ALREADY THERE / NO CHANGE / ERROR.
    A row with no dates takes valid_from / valid_to (the window's period); a row with a date uses its own
    (blank side = no limit). A rule already there is left alone unless update_existing (then it takes the
    row's period; the same period = NO CHANGE, even an EXPIRED one). Errors: blank key, store not in the
    store master, unreadable date, To before From, To already over, the same rule twice in the file."""
    k = KINDS[name]
    c1, c2 = k["cols"]
    store_keyed = c1 == "STORE"
    rows = list(rows or [])
    if not rows:
        raise HoldError("The file has no rows")
    if len(rows) > MAX_ROWS:
        raise HoldError(f"{len(rows):,} rows in one file is more than {MAX_ROWS:,} — split the file")
    dfrom, dto = _period(conn, valid_from, valid_to)            # the window's period (checked)
    today = conn.execute(text(f"SELECT {_TODAY}")).scalar()
    _ready(conn, name)
    have = _existing(conn, k, lock) if _exists(conn, k["table"]) else {}
    keys = [(_cell(r.get("k1")), _cell(r.get("k2"))) for r in rows]
    if store_keyed:
        keys = [(ALL if a in _ALL_WORDS else a, b) for a, b in keys]
        names = _store_names(conn, [a for a, _ in keys])
        unknown = set(_unknown_values(conn, name, [b for _, b in keys if b]))
        pend = _pending_by_key(conn, name, [b for _, b in keys])
    else:
        names = {}
        unknown = set(_unknown_values(conn, name, [a for a, _ in keys if a]))
        pend = _pending_by_key(conn, name, [a for a, _ in keys])
    by_value: Dict[str, List[Tuple[int, float]]] = {}
    if store_keyed:                                               # ALL = every store's pending of the value
        for (st, v), x in pend.items():
            by_value.setdefault(v, []).append(x)
    seen: Dict[Tuple[str, str], int] = {}
    out = []
    for i, (r, (a, b)) in enumerate(zip(rows, keys)):
        row_no = int(r.get("row") or i + 2)
        note = " ".join(str(r.get("note") or "").split())[:500]
        x: Dict[str, Any] = {"row": row_no, "k1": a, "k2": b, "note": note, "st_nm": "", "warn": "",
                             "valid_from": None, "valid_to": None, "now_from": None, "now_to": None, "is_rule": False,
                             "lines": 0, "units": 0.0, "stores": 0}
        out.append(x)
        err = []
        if not a:
            err.append(f"{'STORE' if store_keyed else 'GEN_ART_NUMBER'} is blank")
        if not b:
            err.append(f"{c2} is blank")
        if store_keyed and a and a != ALL:
            if a in names:
                x["st_nm"] = names[a]
            else:
                err.append(f"store {a} is not in the store master")
        elif store_keyed and a == ALL:
            x["st_nm"] = "every store"
        # the row's period: its own dates, else the window's
        rf, rt = r.get("valid_from"), r.get("valid_to")
        own = bool(str(rf or "").strip() or str(rt or "").strip())
        f = t = None
        try:
            f = _date(rf, "VALID_FROM") if own else dfrom
        except HoldError as e:
            err.append(str(e))
        try:
            t = _date(rt, "VALID_TO") if own else dto
        except HoldError as e:
            err.append(str(e))
        x["valid_from"], x["valid_to"] = (f.isoformat() if f else None), (t.isoformat() if t else None)
        key = (a, b)
        old = have.get(key)
        if old:
            x["is_rule"] = True
            x["now_from"] = old["from"].isoformat() if old["from"] else None
            x["now_to"] = old["to"].isoformat() if old["to"] else None
        if a and b:
            if key in seen:
                err.append(f"the same rule as row {seen[key]}")
            else:
                seen[key] = row_no
        same = bool(old) and old["from"] == f and old["to"] == t
        if not err and not same:
            if f and t and t < f:
                err.append(f"VALID_TO {t} is before VALID_FROM {f}")
            elif t and t < today:
                err.append(f"VALID_TO {t} is already over (today is {today}) — the hold would never apply")
        # what it covers in open pending now
        if store_keyed and b:
            got = by_value.get(b, []) if a == ALL else ([pend[(a, b)]] if (a, b) in pend else [])
            x["lines"] = sum(g[0] for g in got)
            x["units"] = sum(g[1] for g in got)
            x["stores"] = len(got)
        elif not store_keyed and a and (a, b) in pend:
            x["lines"], x["units"] = pend[(a, b)]
            x["stores"] = 0
        if (b if store_keyed else a) in unknown:
            x["warn"] = (f"ARS has no stock or pending for this {c2}" if store_keyed
                         else "ARS has no stock or pending for this GEN_ART") + " — check the spelling"
        elif not x["lines"] and not err:
            x["warn"] = ("no open pending now — it goes in the separate BDC as soon as pending comes" if k.get("separate")
                         else "no open pending now — the rule holds as soon as pending comes")
        if err:
            x["outcome"], x["why"] = OUT_ERROR, "; ".join(err)
        elif not old:
            x["outcome"], x["why"] = OUT_ADD, ""
        elif not update_existing:
            x["outcome"], x["why"] = OUT_ALREADY, "already a rule — left as it is"
        elif same:
            x["outcome"], x["why"] = OUT_SAME, "already a rule with this period"
        else:
            x["outcome"], x["why"] = OUT_UPDATE, ""
            x["_old"] = old
    counts = {o: sum(1 for x in out if x["outcome"] == o) for o in (OUT_ADD, OUT_UPDATE, OUT_ALREADY, OUT_SAME, OUT_ERROR)}
    return {"rows": out, "counts": counts, "warnings": sum(1 for x in out if x["warn"] and x["outcome"] != OUT_ERROR),
            "valid_from": dfrom.isoformat() if dfrom else None, "valid_to": dto.isoformat() if dto else None}


def check_upload(conn, kind: str, rows: Sequence[Dict[str, Any]], valid_from: Any = None, valid_to: Any = None,
                 update_existing: bool = False) -> Dict[str, Any]:
    """Dry run of an upload: every row with what saving would do and why (writes nothing)."""
    name = kind_name(kind)
    plan = _plan_upload(conn, name, rows, valid_from, valid_to, update_existing)
    for x in plan["rows"]:
        x.pop("_old", None)
    return plan


def apply_upload(conn, kind: str, rows: Sequence[Dict[str, Any]], valid_from: Any = None, valid_to: Any = None,
                 update_existing: bool = False, user: Optional[str] = None, note: Optional[str] = None,
                 file_name: Optional[str] = None) -> Dict[str, Any]:
    """Save an upload in one transaction: the rows are checked again under a lock on the table;
    ADD rows are added, UPDATE PERIOD rows (update_existing) take the row's period; error rows,
    rules already there and NO CHANGE rows are skipped. A row's blank note takes `note`. Every
    change is in the history with SOURCE 'UPLOAD · <file>'."""
    name = kind_name(kind)
    k = KINDS[name]
    c1, c2 = k["cols"]
    _ready(conn, name)
    if not _exists(conn, k["table"]):
        raise HoldError(f"{k['table']} does not exist on this database")
    ensure_schema(conn)
    dn = (note or "").strip()[:500] or None
    src = f"UPLOAD · {(file_name or 'file').strip()}"[:200]
    d = lambda v: _dt.date.fromisoformat(v) if v else None  # noqa: E731
    try:
        plan = _plan_upload(conn, name, rows, valid_from, valid_to, update_existing, lock=True)
        adds = [x for x in plan["rows"] if x["outcome"] == OUT_ADD]
        ups = [x for x in plan["rows"] if x["outcome"] == OUT_UPDATE]
        if not adds and not ups:
            raise HoldError("Nothing to add or change in the file — every row is an error, already a rule "
                            "or has the same period")
        if adds:
            conn.execute(text(f"""INSERT INTO {k['table']} ({c1}, {c2}, VALID_FROM, VALID_TO, ADDED_BY, ADDED_AT, NOTE)
                                  VALUES (:a, :b, :vf, :vt, :u, SYSDATETIME(), :n)"""),
                         [{"a": x["k1"], "b": x["k2"], "vf": d(x["valid_from"]), "vt": d(x["valid_to"]), "u": user,
                           "n": x["note"] or dn} for x in adds])
            _log(conn, [{"k": name, "act": "ADD", "a": x["k1"], "b": x["k2"], "vf": d(x["valid_from"]),
                         "vt": d(x["valid_to"]), "of": None, "ot": None, "u": user, "n": x["note"] or dn}
                        for x in adds], source=src)
        if ups:
            conn.execute(text(f"""UPDATE {k['table']} SET VALID_FROM = :vf, VALID_TO = :vt, NOTE = COALESCE(:n, NOTE)
                                   WHERE LTRIM(RTRIM({c1})) = :a AND LTRIM(RTRIM(ISNULL({c2},''))) = :b"""),
                         [{"a": x["_old"]["k1"], "b": x["_old"]["k2"], "vf": d(x["valid_from"]), "vt": d(x["valid_to"]),
                           "n": x["note"] or dn} for x in ups])
            _log(conn, [{"k": name, "act": "EDIT", "a": x["_old"]["k1"], "b": x["_old"]["k2"],
                         "vf": d(x["valid_from"]), "vt": d(x["valid_to"]), "of": x["_old"]["from"],
                         "ot": x["_old"]["to"], "u": user, "n": x["note"] or dn} for x in ups], source=src)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    c = plan["counts"]
    return {"added": len(adds), "updated": len(ups), "already": c[OUT_ALREADY], "unchanged": c[OUT_SAME],
            "errors": c[OUT_ERROR], "rows": len(plan["rows"])}
