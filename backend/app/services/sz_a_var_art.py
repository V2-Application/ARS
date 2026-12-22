"""
Master › Size A Articles — the list of VAR_ARTs allocation treats as size 'A'.

Size 'A' / 'NA' is a single-size option: allocation Stage B
(rule_engine_new._stage_b_full_option_sizes) gives an option's 'A' / 'NA' rows
CONT 100 % together, so they target the whole OPT_MBQ (SZ_MBQ = OPT_MBQ). A VAR_ART
on this list counts as size 'A' whatever its real size: it joins its option's
'A' / 'NA' rows in that one 100 % (shared by warehouse stock, FNL_Q), in every
MAJ_CAT ('N' included). The option's sizes that are not listed keep their plan
(Master_CONT_SZ), and the shared-size split leaves the listed VAR_ART out, so a
size it shared goes whole to the other variant.

Period (user, 2026-11-04): every entry has a From date and ends on a To date, at
stock end ("till stock end"), whichever comes first, or never. Allocation uses the
entries in effect on the run day (rule_engine_new._sz_a_period_sql).
Stock end: after every MSA run (and at the start of each allocation run) a
"till stock end" entry that has seen warehouse stock (MSA STK_QTY > 0) since it
became active and now has none ends (STATUS 'ENDED', history ACTION 'END'). A
restock never reactivates it: the page shows it as "Restocked" from the history
(when it ended, stock now) and an employee reactivates it (Set period).

The list (Master_ALC_INPUT_SZ_A_VAR_ART, one row per VAR_ART) is read live by every
allocation run; MSA, Grid, Listing and the size plan keep the article's own size.
A missing or empty table = no change to allocation.

build_report()   one row per listed VAR_ART: product master (VW_MASTER_PRODUCT), MSA stock
                 (ARS_MSA_VAR_ART), the size plan's CONT % for its size (Master_CONT_SZ),
                 the option's variants, period, status (in effect / scheduled / restocked …)
check()          looks VAR_ARTs up before they are added
plan_save()      checks a save exactly as it would be written, without writing (a request's submit)
save_changes()   adds / changes the period of (reactivates) / removes VAR_ARTs in one
                 transaction, logged to ARS_SZ_A_VAR_ART_HISTORY (tables made on the first save);
                 since 2026-11-11 a save is an approval request (approvals/connectors/size_a.py) and
                 this writes an approved part, with REQ_ID and APPROVED_BY in the history
sweep_stock_end() ends 'till stock end' entries whose stock ran out (never reactivates)
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services.rule_engine_new import SZ_A_VAR_ART_TABLE

TABLE = SZ_A_VAR_ART_TABLE                 # Master_ALC_INPUT_SZ_A_VAR_ART
HISTORY = "ARS_SZ_A_VAR_ART_HISTORY"
PRODUCT_VIEW = "VW_MASTER_PRODUCT"         # effective MAJ_CAT / SZ (after the MAJ_CAT and size swaps)
MSA_TABLE = "ARS_MSA_VAR_ART"              # what allocation Stage B explodes from
MAX_CHANGES = 5000
MAX_CHECK = 5000

# what the list does to the VAR_ART in allocation (while in effect)
STATES = {
    "BESIDE_SIZES": "Ships as its own 100 % of the option MBQ; the option's other sizes keep their plan",
    "WHOLE_OPTION": "Every variant of the option is size A or listed — the option ships as one 100 %",
    "ALREADY_A": "Size is already A / NA — the size-A rule gives it 100 % without the list",
    "NO_STOCK": "No MSA stock (FNL_Q) on the latest MSA run — takes effect once it has stock",
    "NOT_IN_MASTER": "Not in the product master — allocation never sees it",
}
# where the entry's period stands today
STATUSES = {
    "ACTIVE": "In effect — allocation ships it as size A",
    "SCHEDULED": "Starts on its From date",
    "RESTOCKED": "Ended at stock end and stock came in again — not reactivated automatically; check and reactivate",
    "STOCK_ENDED": "Ended — its warehouse stock ran out (till stock end)",
    "EXPIRED": "Ended — its To date has passed",
}
ACTIONS = ("ADD", "CHANGE", "REACTIVATE", "REMOVE", "END")
_FULL = {"A", "NA"}

# columns added after the first build — _ensure_tables adds any a table lacks
_LIST_COLS = [
    ("MAJ_CAT", "NVARCHAR(255) NULL"),                 # product master at save time (stock-end coverage)
    ("FROM_DATE", "DATE NULL"),                        # NULL = from the start
    ("TO_DATE", "DATE NULL"),                          # NULL = no date end
    ("TILL_STOCK_END", "BIT NOT NULL DEFAULT 0"),      # also ends when its stock runs out
    ("STATUS", "NVARCHAR(10) NOT NULL DEFAULT 'ACTIVE'"),   # ACTIVE | ENDED (stock end)
    ("STOCK_SEEN", "BIT NOT NULL DEFAULT 0"),          # stock > 0 seen since it became active
    ("ENDED_AT", "DATETIME2(0) NULL"),
    ("END_REASON", "NVARCHAR(20) NULL"),               # STOCK_END
    ("REMARKS", "NVARCHAR(1000) NULL"),                # a hand-made VAR_ART-only table lacks these too
    ("ADDED_BY", "NVARCHAR(100) NULL"),
    ("UPLOAD_DATETIME", "NVARCHAR(30) NULL"),
]
_HIST_COLS = [
    ("FROM_DATE", "DATE NULL"), ("TO_DATE", "DATE NULL"), ("TILL_STOCK_END", "BIT NULL"),
    ("MSA_STK", "FLOAT NULL"),
    ("REQ_ID", "INT NULL"),                            # the approval request it came from (Settings › Approvals)
    ("APPROVED_BY", "NVARCHAR(400) NULL"),             # who approved it — Name (mobile), or why no approval was needed
]


class SaveErrors(ValueError):
    """Row-level problems (nothing was written)."""

    def __init__(self, errors: List[Dict[str, Any]]):
        super().__init__(f"{len(errors)} problem(s) — nothing was saved")
        self.errors = errors


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT CASE WHEN OBJECT_ID(:t, 'U') IS NULL THEN 0 ELSE 1 END"),
                             {"t": f"dbo.{name}"}).scalar())


def _view_exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT CASE WHEN OBJECT_ID(:t) IS NULL THEN 0 ELSE 1 END"),
                             {"t": f"dbo.{name}"}).scalar())


def _has_col(conn, name: str, col: str) -> bool:
    return conn.execute(text("SELECT COL_LENGTH(:t, :c)"), {"t": f"dbo.{name}", "c": col}).scalar() is not None


def _fmt_at(v) -> Optional[str]:
    if v is None:
        return None
    return v.strftime("%Y-%m-%d %H:%M:%S") if hasattr(v, "strftime") else str(v)


def _fmt_d(v) -> Optional[str]:
    if v is None:
        return None
    return v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else str(v)[:10]


def _clean(v) -> Optional[str]:
    s = None if v is None else str(v).strip()
    return s or None


def _today() -> date:
    return now_ist().date()


def parse_var_art(v) -> Optional[int]:
    """'1135100701001', 1135100701001.0, '000001135100701001' (SAP MATNR) → 1135100701001."""
    if v is None:
        return None
    s = str(v).strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    if not re.fullmatch(r"\d{1,19}", s):
        return None
    n = int(s)
    return n if 0 < n < 2 ** 63 else None


def parse_date(v) -> Optional[date]:
    """'2026-11-04' / date / datetime → date; blank → None; anything else → ValueError."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"'{v}' is not a date (YYYY-MM-DD)")


def _flag(v) -> Optional[bool]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        return v
    return str(v).strip().upper() in ("1", "Y", "YES", "TRUE")


def _json(vals: Iterable[int]) -> str:
    """A VAR_ART list as one JSON parameter (read back with OPENJSON)."""
    return json.dumps(sorted({int(v) for v in vals}))


def end_text(r: Dict[str, Any]) -> str:
    """How the entry ends: 'To 2026-11-30', 'Till stock end', 'Till stock end or 2026-11-30', 'No end'."""
    to, till = r.get("TO_DATE"), bool(r.get("TILL_STOCK_END"))
    if till and to:
        return f"Till stock end or {to}"
    if till:
        return "Till stock end"
    return f"To {to}" if to else "No end"


def status_of(r: Dict[str, Any], stk: float, today: date) -> str:
    if (r.get("STATUS") or "ACTIVE").upper() == "ENDED":
        return "RESTOCKED" if stk > 0 else "STOCK_ENDED"
    f, t = parse_date(r.get("FROM_DATE")), parse_date(r.get("TO_DATE"))
    if f and f > today:
        return "SCHEDULED"
    if t and t < today:
        return "EXPIRED"
    return "ACTIVE"


# ── reading ───────────────────────────────────────────────────────────────

def _listed(conn) -> Dict[int, Dict[str, Any]]:
    """Every list row (columns a hand-made table lacks read as their defaults)."""
    if not _exists(conn, TABLE):
        return {}
    out = {}
    for r in conn.execute(text(f"SELECT * FROM [{TABLE}] WITH (NOLOCK) WHERE VAR_ART IS NOT NULL")).mappings():
        out[int(r["VAR_ART"])] = {
            "REMARKS": _clean(r.get("REMARKS")), "ADDED_BY": _clean(r.get("ADDED_BY")),
            "ADDED_AT": _clean(r.get("UPLOAD_DATETIME")), "FROM_DATE": _fmt_d(r.get("FROM_DATE")),
            "TO_DATE": _fmt_d(r.get("TO_DATE")), "TILL_STOCK_END": bool(r.get("TILL_STOCK_END") or 0),
            "STATUS": (_clean(r.get("STATUS")) or "ACTIVE").upper(), "STOCK_SEEN": bool(r.get("STOCK_SEEN") or 0),
            "ENDED_AT": _fmt_at(r.get("ENDED_AT")), "END_REASON": _clean(r.get("END_REASON")),
        }
    return out


def _master(conn, var_arts: List[int]) -> Dict[int, Dict[str, Any]]:
    """Product master rows of these VAR_ARTs (VW_MASTER_PRODUCT: MAJ_CAT and SZ after the swaps)."""
    if not var_arts:
        return {}
    src = PRODUCT_VIEW if _view_exists(conn, PRODUCT_VIEW) else "MASTER_PRODUCT"
    sza = "SZ_APPLICABLE" if src == PRODUCT_VIEW else "CAST(NULL AS VARCHAR(5))"
    out: Dict[int, Dict[str, Any]] = {}
    # one JSON parameter = one scan of the product master (ARTICLE_NUMBER has no index)
    for r in conn.execute(text(f"""
            SELECT ARTICLE_NUMBER, ARTICLE_DESC, GEN_ART_NUMBER, CLR, SZ, MAJ_CAT, SEG, DIV, SUB_DIV,
                   MRP, {sza} AS SZ_APPLICABLE
            FROM [{src}] WITH (NOLOCK)
            WHERE ARTICLE_NUMBER IN (SELECT TRY_CAST([value] AS BIGINT) FROM OPENJSON(:j))"""),
            {"j": _json(var_arts)}).mappings():
        out[int(r["ARTICLE_NUMBER"])] = {
            "ARTICLE_DESC": _clean(r["ARTICLE_DESC"]), "GEN_ART_NUMBER": r["GEN_ART_NUMBER"],
            "CLR": _clean(r["CLR"]), "SZ": _clean(r["SZ"]), "MAJ_CAT": _clean(r["MAJ_CAT"]),
            "SEG": _clean(r["SEG"]), "DIV": _clean(r["DIV"]), "SUB_DIV": _clean(r["SUB_DIV"]),
            "MRP": float(r["MRP"]) if r["MRP"] is not None else None,
            "SZ_APPLICABLE": (_clean(r["SZ_APPLICABLE"]) or "").upper() or None,
        }
    return out


def _msa_run(conn, msa_table: str = MSA_TABLE) -> Dict[str, Any]:
    if not _exists(conn, msa_table):
        return {"sequence_id": None, "date": None, "rows": 0}
    r = conn.execute(text(f"SELECT MAX(sequence_id), COUNT(*) FROM [{msa_table}] WITH (NOLOCK)")).fetchone()
    d = None
    if _exists(conn, "ARS_MSA_TOTAL"):
        d = conn.execute(text("SELECT MAX([DATE]) FROM [ARS_MSA_TOTAL] WITH (NOLOCK)")).scalar()
    return {"sequence_id": r[0], "rows": int(r[1] or 0),
            "date": d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else (str(d)[:10] if d else None)}


def _msa_options(conn, var_arts: List[int]) -> Tuple[Dict[int, Dict[str, Any]], Dict[Tuple[str, str], List[Dict[str, Any]]]]:
    """MSA per VAR_ART — FNL_Q (FRESH) by RDC, warehouse stock STK_QTY (every pool), MSA
    size, option — and every MSA variant (FRESH) of those options (GEN_ART × CLR)."""
    if not var_arts or not _exists(conn, MSA_TABLE):
        return {}, {}
    cols = {r[0].upper() for r in conn.execute(text(
        "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(:t)"), {"t": f"dbo.{MSA_TABLE}"}).fetchall()}
    is_fresh = "ISNULL(V.ALLOC_TYPE, 'FRESH') = 'FRESH'" if "ALLOC_TYPE" in cols else "1 = 1"
    stk = "ISNULL(V.STK_QTY, 0)" if "STK_QTY" in cols else "ISNULL(V.FNL_Q, 0)"
    fresh_l = f"AND {is_fresh.replace('V.', 'L.')}"
    per_var: Dict[int, Dict[str, Any]] = {}
    sibs: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    keys = "(SELECT CAST([value] AS NVARCHAR(40)) COLLATE DATABASE_DEFAULT FROM OPENJSON(:j))"
    params = {"j": _json(var_arts)}
    for va, rdc, q, k, sz, ga, clr, mc in conn.execute(text(f"""
            SELECT V.ARTICLE_NUMBER, V.RDC,
                   SUM(CASE WHEN {is_fresh} THEN ISNULL(V.FNL_Q, 0) ELSE 0 END), SUM({stk}),
                   MAX(LTRIM(RTRIM(V.SZ))), MAX(LTRIM(RTRIM(V.GEN_ART_NUMBER))), MAX(LTRIM(RTRIM(V.CLR))),
                   MAX(LTRIM(RTRIM(V.MAJ_CAT)))
            FROM [{MSA_TABLE}] V WITH (NOLOCK)
            WHERE V.ARTICLE_NUMBER IN {keys}
            GROUP BY V.ARTICLE_NUMBER, V.RDC"""), params).fetchall():
        n = parse_var_art(va)
        if n is None:
            continue
        p = per_var.setdefault(n, {"FNL_Q": 0.0, "STK": 0.0, "RDC_LIST": [], "MSA_SZ": sz, "GA": ga, "CLR": clr,
                                   "MAJ_CAT": mc})
        p["FNL_Q"] += float(q or 0)
        p["STK"] += float(k or 0)
        if q or k:
            p["RDC_LIST"].append({"RDC": rdc or "?", "FNL_Q": round(q or 0), "STK": round(k or 0)})
    for va, sz, ga, clr, q in conn.execute(text(f"""
            SELECT V.ARTICLE_NUMBER, MAX(LTRIM(RTRIM(V.SZ))), LTRIM(RTRIM(V.GEN_ART_NUMBER)),
                   LTRIM(RTRIM(V.CLR)), SUM(ISNULL(V.FNL_Q, 0))
            FROM [{MSA_TABLE}] V WITH (NOLOCK)
            WHERE EXISTS (SELECT 1 FROM [{MSA_TABLE}] L WITH (NOLOCK)
                          WHERE L.ARTICLE_NUMBER IN {keys} {fresh_l}
                            AND L.GEN_ART_NUMBER = V.GEN_ART_NUMBER AND L.CLR = V.CLR) AND {is_fresh}
            GROUP BY V.ARTICLE_NUMBER, LTRIM(RTRIM(V.GEN_ART_NUMBER)), LTRIM(RTRIM(V.CLR))"""),
            params).fetchall():
        n = parse_var_art(va)
        if n is not None:
            sibs.setdefault((ga, clr), {})[str(n)] = {"VAR_ART": n, "SZ": sz, "FNL_Q": round(q or 0)}
    for p in per_var.values():
        p["RDC_LIST"].sort(key=lambda x: (-x["FNL_Q"], -x["STK"]))
        p["FNL_Q"] = round(p["FNL_Q"])
        p["STK"] = round(p["STK"])
    return per_var, {k: sorted(v.values(), key=lambda x: x["VAR_ART"]) for k, v in sibs.items()}


def _plans(conn) -> Dict[str, Dict[str, Any]]:
    """Size plan per MAJ_CAT (Master_CONT_SZ, CONT > 0): shared with Reports › Size Swap (5-min cache)."""
    try:
        from app.services.swap_sz_report import _plans as plans
        return plans(conn)
    except Exception as e:
        logger.warning(f"[size-a-var-art] size plan unreadable: {e}")
        return {}


def _plan_of(plans: Dict[str, Dict[str, Any]], mc: Optional[str], sz: Optional[str]) -> Optional[Dict[str, Any]]:
    """The plan's CONT for this MAJ_CAT × size: {CO_CONT, AVG_CONT, STORES}; None = not planned."""
    p = plans.get((mc or "").strip().upper())
    if not p or not sz:
        return None
    return next((s for s in p["sizes"] if s["SZ"].upper() == sz.strip().upper()), None)


def _is_full(sz: Optional[str], sza: Optional[str]) -> bool:
    return (sz or "").strip().upper() in _FULL and (sza or "Y") != "N"


def _rows(conn, var_arts: List[int], listed: Dict[int, Dict[str, Any]],
          extra_listed: Set[int] = frozenset()) -> List[Dict[str, Any]]:
    """One row per VAR_ART with master, MSA, plan, option, state and period. `extra_listed`
    = VAR_ARTs about to be added (check) — they count as listed for the option state."""
    master = _master(conn, var_arts)
    msa, sibs = _msa_options(conn, var_arts)
    plans = _plans(conn)
    on_list = set(listed) | set(extra_listed)
    today = _today()
    out = []
    for va in var_arts:
        m = master.get(va) or {}
        s = msa.get(va) or {}
        opt = sibs.get((s.get("GA"), s.get("CLR")), []) if s else []
        sza = m.get("SZ_APPLICABLE")
        mc = m.get("MAJ_CAT") or s.get("MAJ_CAT")
        variants = []
        for x in opt:
            pl = _plan_of(plans, mc, x["SZ"])
            variants.append({**x, "LISTED": x["VAR_ART"] in on_list, "FULL": _is_full(x["SZ"], sza),
                             "PLAN_CO": pl["CO_CONT"] if pl else None, "PLAN_AVG": pl["AVG_CONT"] if pl else None})
        others = [x for x in variants if x["VAR_ART"] != va and not x["LISTED"] and not x["FULL"]]
        sz = s.get("MSA_SZ") or m.get("SZ")
        if not m:
            state = "NOT_IN_MASTER"
        elif _is_full(sz, sza):
            state = "ALREADY_A"
        elif not s or not s.get("FNL_Q"):
            state = "NO_STOCK"
        elif others:
            state = "BESIDE_SIZES"
        else:
            state = "WHOLE_OPTION"
        pl = _plan_of(plans, mc, sz)
        info = listed.get(va) or {}
        stk = s.get("STK") or 0
        status = status_of(info, stk, today) if va in listed else None
        out.append({
            "VAR_ART": str(va), "MAJ_CAT": mc,
            "GEN_ART_NUMBER": str(m["GEN_ART_NUMBER"]) if m.get("GEN_ART_NUMBER") is not None else s.get("GA"),
            "CLR": s.get("CLR") or m.get("CLR"), "SZ": m.get("SZ"), "MSA_SZ": s.get("MSA_SZ"),
            "ARTICLE_DESC": m.get("ARTICLE_DESC"), "SEG": m.get("SEG"), "DIV": m.get("DIV"),
            "SUB_DIV": m.get("SUB_DIV"), "MRP": m.get("MRP"), "SZ_APPLICABLE": sza,
            "FNL_Q": s.get("FNL_Q") or 0, "STK": stk, "RDC_LIST": s.get("RDC_LIST") or [],
            # the size plan's CONT for this size (what allocation would give it without the list)
            "PLAN_CO": pl["CO_CONT"] if pl else None, "PLAN_AVG": pl["AVG_CONT"] if pl else None,
            "PLAN_STORES": pl["STORES"] if pl else 0,
            "PLAN_SIZES": [x["SZ"] for x in (plans.get((mc or "").upper()) or {}).get("sizes", [])],
            "OPT_VARIANTS": variants, "OPT_SIZES": len(variants),
            "OPT_OTHER_SIZES": ", ".join(x["SZ"] or "?" for x in others),
            "STATE": state, "STATE_TEXT": STATES[state],
            "LISTED": va in listed, "REMARKS": info.get("REMARKS"), "ADDED_BY": info.get("ADDED_BY"),
            "ADDED_AT": info.get("ADDED_AT"), "FROM_DATE": info.get("FROM_DATE"), "TO_DATE": info.get("TO_DATE"),
            "TILL_STOCK_END": info.get("TILL_STOCK_END", False), "STOCK_SEEN": info.get("STOCK_SEEN", False),
            "END": end_text(info) if va in listed else None,
            "ENDED_AT": info.get("ENDED_AT"), "STATUS": status,
            "STATUS_TEXT": STATUSES.get(status) if status else None,
        })
    return out


def _history_marks(conn) -> Dict[str, Dict[str, Any]]:
    """Per VAR_ART: times changed, last change, the last stock-end (END) event."""
    if not _exists(conn, HISTORY):
        return {}
    has_stk = _has_col(conn, HISTORY, "MSA_STK")
    out: Dict[str, Dict[str, Any]] = {}
    for va, act, by, byn, at, seq, stk in conn.execute(text(f"""
            SELECT VAR_ART, ACTION, CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT, MSA_SEQ,
                   {"MSA_STK" if has_stk else "CAST(NULL AS FLOAT)"}
            FROM [{HISTORY}] WITH (NOLOCK) ORDER BY ID""")).fetchall():
        h = out.setdefault(str(va), {"n": 0, "ends": 0})
        h.update(n=h["n"] + 1, action=act, by=byn or by, at=_fmt_at(at))
        if act == "END":
            h.update(ends=h["ends"] + 1, end_at=_fmt_at(at), end_seq=seq, end_stk=stk)
    return out


def tally(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    def one(key, val):
        rs = [r for r in rows if r.get(key) == val]
        return {"rows": len(rs), "fnl_q": sum(r["FNL_Q"] for r in rs), "stk": sum(r.get("STK") or 0 for r in rs)}
    active = [r for r in rows if r.get("STATUS") in (None, "ACTIVE")]
    return {
        "rows": len(rows), "majcats": len({r["MAJ_CAT"] for r in rows if r["MAJ_CAT"]}),
        "options": len({(r["GEN_ART_NUMBER"], r["CLR"]) for r in rows if r["GEN_ART_NUMBER"]}),
        "fnl_q": sum(r["FNL_Q"] for r in rows),
        "with_stock": sum(1 for r in rows if r["FNL_Q"] > 0),
        "active": len(active), "active_fnl_q": sum(r["FNL_Q"] for r in active),
        "states": {s: one("STATE", s) for s in STATES},
        "statuses": {s: one("STATUS", s) for s in STATUSES},
    }


def build_report(conn) -> Dict[str, Any]:
    listed = _listed(conn)
    rows = _rows(conn, sorted(listed), listed)
    marks = _history_marks(conn)
    for r in rows:
        h = marks.get(r["VAR_ART"]) or {}
        r["CHANGES"] = h.get("n", 0)
        r["TIMES_ENDED"] = h.get("ends", 0)
        r["SUGGEST"] = None
        if r["STATUS"] == "RESTOCKED":
            # suggestion from the history: when it ended at stock end, and the stock that came in since
            r["ENDED_SEQ"] = h.get("end_seq")
            r["SUGGEST"] = (f"Stock ended {(h.get('end_at') or r['ENDED_AT'] or '')[:10]}"
                            f"{' (MSA run #' + str(h['end_seq']) + ')' if h.get('end_seq') else ''}; "
                            f"MSA now shows {r['STK']:,} pcs in the warehouse ({r['FNL_Q']:,} free) — "
                            f"reactivate if it should ship as size A again")
    return {"msa": _msa_run(conn), "kpis": tally(rows), "states": STATES, "statuses": STATUSES, "rows": rows,
            "table": TABLE, "table_exists": _exists(conn, TABLE), "today": _today().isoformat(),
            "read_at": _fmt_at(now_ist())}


def check(conn, values: List[Any]) -> Dict[str, Any]:
    """Look VAR_ARTs up before adding them: what each is and what the list would do."""
    if len(values) > MAX_CHECK:
        raise ValueError(f"At most {MAX_CHECK:,} VAR_ARTs per check")
    bad, seen, order = [], set(), []
    for v in values:
        n = parse_var_art(v)
        if n is None:
            if _clean(v):
                bad.append(str(v).strip()[:40])
            continue
        if n not in seen:
            seen.add(n)
            order.append(n)
    listed = _listed(conn)
    rows = _rows(conn, order, listed, extra_listed=set(order))
    return {"rows": rows, "invalid": bad, "duplicates": len([v for v in values if parse_var_art(v)]) - len(order),
            "kpis": tally(rows), "states": STATES, "statuses": STATUSES}


def history(conn, var_art: Optional[str] = None, limit: int = 5000) -> Dict[str, Any]:
    if not _exists(conn, HISTORY):
        return {"items": [], "total": 0, "saves": 0, "users": []}
    where, params = "", {}
    n = parse_var_art(var_art) if var_art else None
    if n:
        where, params = "WHERE VAR_ART = :v", {"v": n}
    rows = []
    for r in conn.execute(text(f"SELECT * FROM [{HISTORY}] WITH (NOLOCK) {where} ORDER BY ID DESC"), params).mappings():
        d = dict(r)
        d.update(VAR_ART=str(r["VAR_ART"]), CHANGED_AT=_fmt_at(r["CHANGED_AT"]),
                 FROM_DATE=_fmt_d(r.get("FROM_DATE")), TO_DATE=_fmt_d(r.get("TO_DATE")),
                 TILL_STOCK_END=None if r.get("TILL_STOCK_END") is None else bool(r.get("TILL_STOCK_END")),
                 MSA_STK=r.get("MSA_STK"))
        rows.append(d)
    return {"items": rows[:limit], "total": len(rows), "saves": len({r["CHANGE_ID"] for r in rows}),
            "users": sorted({r["CHANGED_BY_NAME"] or r["CHANGED_BY"] for r in rows})}


# ── stock end ─────────────────────────────────────────────────────────────

def sweep_stock_end(conn, msa_table: str = MSA_TABLE, source: str = "MSA",
                    today: Optional[date] = None) -> Dict[str, Any]:
    """'Till stock end' entries in effect today: mark STOCK_SEEN once the MSA shows warehouse
    stock (STK_QTY, every RDC and pool), and END those that saw stock and now have none.
    An entry is only ended when the MSA covers its VAR_ART or its MAJ_CAT (a MAJ_CAT-filtered
    MSA run cannot end other categories). Never reactivates. The caller commits."""
    out: Dict[str, Any] = {"seen": 0, "ended": []}
    if not _exists(conn, TABLE) or not _exists(conn, msa_table) or not _has_col(conn, TABLE, "TILL_STOCK_END"):
        return out
    if not conn.execute(text(f"SELECT TOP 1 1 FROM [{msa_table}] WITH (NOLOCK)")).fetchone():
        return out                                        # an empty MSA says nothing about stock
    d = (today or _today()).isoformat()
    stk_col = "ISNULL(V.STK_QTY, 0)" if _has_col(conn, msa_table, "STK_QTY") else "ISNULL(V.FNL_Q, 0)"
    rows = conn.execute(text(f"""
        SELECT L.VAR_ART, ISNULL(L.STOCK_SEEN, 0), S.STK, S.N, CASE WHEN MC.MAJ_CAT IS NULL THEN 0 ELSE 1 END,
               L.MAJ_CAT, S.GA, S.CLR, S.SZ, L.FROM_DATE, L.TO_DATE
        FROM [{TABLE}] L
        LEFT JOIN (SELECT TRY_CAST(V.ARTICLE_NUMBER AS BIGINT) AS VA, SUM({stk_col}) AS STK, COUNT(*) AS N,
                          MAX(LTRIM(RTRIM(V.GEN_ART_NUMBER))) AS GA, MAX(LTRIM(RTRIM(V.CLR))) AS CLR,
                          MAX(LTRIM(RTRIM(V.SZ))) AS SZ
                   FROM [{msa_table}] V WITH (NOLOCK)
                   WHERE V.ARTICLE_NUMBER IN (SELECT CAST(T.VAR_ART AS NVARCHAR(40)) FROM [{TABLE}] T
                                              WHERE ISNULL(T.TILL_STOCK_END, 0) = 1)
                   GROUP BY TRY_CAST(V.ARTICLE_NUMBER AS BIGINT)) S ON S.VA = L.VAR_ART
        LEFT JOIN (SELECT DISTINCT LTRIM(RTRIM(MAJ_CAT)) AS MAJ_CAT FROM [{msa_table}] WITH (NOLOCK)) MC
               ON MC.MAJ_CAT = LTRIM(RTRIM(L.MAJ_CAT))
        WHERE ISNULL(L.TILL_STOCK_END, 0) = 1 AND ISNULL(L.STATUS, 'ACTIVE') <> 'ENDED'
          AND (L.FROM_DATE IS NULL OR L.FROM_DATE <= :d) AND (L.TO_DATE IS NULL OR L.TO_DATE >= :d)"""),
        {"d": d}).fetchall()
    seen_now = [int(r[0]) for r in rows if (r[2] or 0) > 0 and not r[1]]
    ended = [r for r in rows if r[1] and (r[2] or 0) <= 0 and (r[3] or r[4])]
    if seen_now:
        conn.execute(text(f"""UPDATE [{TABLE}] SET STOCK_SEEN = 1
            WHERE VAR_ART IN (SELECT TRY_CAST([value] AS BIGINT) FROM OPENJSON(:j))"""), {"j": _json(seen_now)})
    out["seen"] = len(seen_now)
    if not ended:
        return out
    at = now_ist()
    seq = conn.execute(text(f"SELECT MAX(sequence_id) FROM [{msa_table}] WITH (NOLOCK)")).scalar() \
        if _has_col(conn, msa_table, "sequence_id") else None
    conn.execute(text(f"""
        UPDATE [{TABLE}] SET STATUS = 'ENDED', ENDED_AT = :at, END_REASON = 'STOCK_END', UPLOAD_DATETIME = :stamp
        WHERE VAR_ART IN (SELECT TRY_CAST([value] AS BIGINT) FROM OPENJSON(:j)) AND ISNULL(STATUS, 'ACTIVE') <> 'ENDED'"""),
        {"at": at, "stamp": at.strftime("%Y-%m-%d %H:%M:%S"), "j": _json(int(r[0]) for r in ended)})
    _ensure_tables(conn)
    who = "System (MSA run)" if source == "MSA" else "System (allocation run)"
    cid = f"{at:%Y%m%d_%H%M%S}_END_{uuid.uuid4().hex[:4]}"
    conn.execute(text(f"""
        INSERT INTO [{HISTORY}] (CHANGE_ID, VAR_ART, ACTION, SOURCE, MAJ_CAT, GEN_ART_NUMBER, CLR, SZ, MSA_FNL_Q, MSA_STK,
                                 MSA_SEQ, FROM_DATE, TO_DATE, TILL_STOCK_END, REMARKS, CHANGED_BY, CHANGED_BY_NAME,
                                 CHANGED_AT)
        VALUES (:cid, :v, 'END', :src, :mc, :ga, :clr, :sz, 0, 0, :seq, :f, :t, 1, :rmk, 'SYSTEM', :who, :at)"""),
        [{"cid": cid, "v": int(r[0]), "src": source, "mc": r[5], "ga": r[6], "clr": r[7], "sz": r[8], "seq": seq,
          "f": r[9], "t": r[10], "who": who, "at": at,
          "rmk": (f"Stock ended — MSA run #{seq} shows no warehouse stock (till stock end). "
                  f"A restock does not reactivate it.")} for r in ended])
    out["ended"] = [str(int(r[0])) for r in ended]
    logger.info(f"[size-a-var-art] stock end ({source}, MSA #{seq}): ended {len(ended)} — {', '.join(out['ended'][:20])}")
    return out


def sweep_after_msa() -> Dict[str, Any]:
    """Run after an MSA run stored ARS_MSA_VAR_ART (msa_result_storage, parallel_pipeline)."""
    from app.database.session import get_data_engine
    with get_data_engine().begin() as conn:
        return sweep_stock_end(conn, source="MSA")


# ── saving ────────────────────────────────────────────────────────────────

def _ensure_tables(conn) -> None:
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{TABLE}', 'U') IS NULL
            CREATE TABLE dbo.{TABLE} (
                VAR_ART         BIGINT         NOT NULL CONSTRAINT PK_{TABLE} PRIMARY KEY,
                MAJ_CAT         NVARCHAR(255)  NULL,     -- product master at save time
                FROM_DATE       DATE           NULL,     -- in effect from (NULL = from the start)
                TO_DATE         DATE           NULL,     -- in effect to (NULL = no date end)
                TILL_STOCK_END  BIT            NOT NULL DEFAULT 0,  -- also ends when its stock runs out
                STATUS          NVARCHAR(10)   NOT NULL DEFAULT 'ACTIVE',   -- ACTIVE | ENDED
                STOCK_SEEN      BIT            NOT NULL DEFAULT 0,  -- stock > 0 seen since it became active
                ENDED_AT        DATETIME2(0)   NULL,     -- IST
                END_REASON      NVARCHAR(20)   NULL,     -- STOCK_END
                REMARKS         NVARCHAR(1000) NULL,     -- why it is on the list
                ADDED_BY        NVARCHAR(100)  NULL,
                UPLOAD_DATETIME NVARCHAR(30)   NULL      -- IST, last change
            )"""))
    for col, ddl in _LIST_COLS:
        conn.execute(text(f"IF COL_LENGTH(:t, '{col}') IS NULL ALTER TABLE dbo.{TABLE} ADD {col} {ddl}"),
                     {"t": f"dbo.{TABLE}"})
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{HISTORY}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{HISTORY} (
                ID              BIGINT IDENTITY(1,1) CONSTRAINT PK_{HISTORY} PRIMARY KEY,
                CHANGE_ID       NVARCHAR(40)   NOT NULL,   -- one per save / stock-end check
                VAR_ART         BIGINT         NOT NULL,
                ACTION          NVARCHAR(12)   NOT NULL,   -- ADD | CHANGE | REACTIVATE | REMOVE | END
                SOURCE          NVARCHAR(20)   NOT NULL,   -- PAGE | UPLOAD | MSA | ALLOC
                MAJ_CAT         NVARCHAR(255)  NULL,       -- product master at that time
                GEN_ART_NUMBER  NVARCHAR(40)   NULL,
                CLR             NVARCHAR(100)  NULL,
                SZ              NVARCHAR(50)   NULL,
                MSA_FNL_Q       FLOAT          NULL,       -- MSA free stock (FRESH) at that time
                MSA_STK         FLOAT          NULL,       -- MSA warehouse stock (STK_QTY) at that time
                MSA_SEQ         INT            NULL,
                FROM_DATE       DATE           NULL,       -- period after the change
                TO_DATE         DATE           NULL,
                TILL_STOCK_END  BIT            NULL,
                REMARKS         NVARCHAR(1000) NOT NULL,
                CHANGED_BY      NVARCHAR(100)  NOT NULL,
                CHANGED_BY_NAME NVARCHAR(200)  NULL,
                CHANGED_AT      DATETIME2(0)   NOT NULL    -- IST
            );
            CREATE INDEX IX_{HISTORY}_VAR_ART ON dbo.{HISTORY} (VAR_ART, CHANGED_AT DESC);
        END"""))
    for col, ddl in _HIST_COLS:
        conn.execute(text(f"IF COL_LENGTH(:t, '{col}') IS NULL ALTER TABLE dbo.{HISTORY} ADD {col} {ddl}"),
                     {"t": f"dbo.{HISTORY}"})


def _period(p: Optional[Dict[str, Any]], base: Optional[Tuple] = None,
            today: Optional[date] = None) -> Tuple[date, Optional[date], bool]:
    """(from, to, till stock end) from a period dict over `base` (the save's period);
    ValueError when it cannot be in effect."""
    p = p or {}
    today = today or _today()
    bf, bt, btill = base or (today, None, False)        # a blank field takes the save's value
    f = parse_date(p.get("from_date")) or bf
    t = parse_date(p.get("to_date")) or bt
    till = _flag(p.get("till_stock_end"))
    till = btill if till is None else till
    if t and t < today:
        raise ValueError(f"To date {t} has already passed")
    if t and f and t < f:
        raise ValueError(f"To date {t} is before From date {f}")
    return f, t, till


def plan_save(conn, add: List[Dict[str, Any]], remove: List[Any], remarks: str, scope=None,
              period: Optional[Dict[str, Any]] = None, update: Optional[List[Any]] = None,
              update_existing: bool = False, source: str = "PAGE", lock: bool = False) -> Dict[str, Any]:
    """Check a save without writing — every rule of save_changes: VAR_ART numbers, periods, the
    product master, the data scope (MAJ_CAT), listed VAR_ARTs for a period change.
    add: [{var_art, remarks?, from_date?, to_date?, till_stock_end?}] — own values per VAR_ART, else the
    save's `period` / remarks; update: [var_art or {var_art, from_date?, to_date?, till_stock_end?,
    remarks?}] — set a period on listed VAR_ARTs (reactivates ended ones); remove: [var_art].
    `update_existing`: an added VAR_ART already on the list takes its new period.
    Returns {todo: [(var_art, ADD | CHANGE | REACTIVATE, remarks, (from, to, till))], to_remove, unchanged,
    master, msa, seq, cur, src}. SaveErrors (row problems) / ValueError. lock = read the list WITH
    UPDLOCK (the write's own check)."""
    update = list(update or [])
    remarks = (remarks or "").strip()
    if len(remarks) < 3:
        raise ValueError("Remarks are required (why the list changes)")
    if not add and not remove and not update:
        raise ValueError("Nothing to save")
    if len(add) + len(remove) + len(update) > MAX_CHANGES:
        raise ValueError(f"At most {MAX_CHANGES:,} changes per save")
    src = "UPLOAD" if str(source).upper() == "UPLOAD" else "PAGE"
    today = _today()
    try:
        base = _period(period, today=today)
    except ValueError as e:
        raise SaveErrors([{"where": "Period", "error": str(e)}])

    errors, adds, ups, removes, seen = [], {}, {}, [], set()
    for i, a in enumerate(add):
        a = a if isinstance(a, dict) else {"var_art": a}
        n = parse_var_art(a.get("var_art"))
        if n is None:
            errors.append({"index": i, "where": str(a.get("var_art")), "error": "not a VAR_ART number"})
            continue
        if n in seen:
            errors.append({"index": i, "where": str(n), "error": "twice in one save"})
            continue
        seen.add(n)
        try:
            per = _period(a, base, today)
        except ValueError as e:
            errors.append({"index": i, "where": str(n), "error": str(e)})
            continue
        adds[n] = {"rmk": (_clean(a.get("remarks")) or remarks)[:1000], "per": per}
    for raw in update:
        u = raw if isinstance(raw, dict) else {"var_art": raw}
        n = parse_var_art(u.get("var_art"))
        if n is None:
            errors.append({"where": str(u.get("var_art")), "error": "not a VAR_ART number"})
        elif n in seen:
            errors.append({"where": str(n), "error": "twice in one save"})
        else:
            seen.add(n)
            try:
                ups[n] = {"rmk": (_clean(u.get("remarks")) or remarks)[:1000], "per": _period(u, base, today)}
            except ValueError as e:
                errors.append({"where": str(n), "error": str(e)})
    for raw in remove:
        n = parse_var_art(raw)
        if n is None:
            errors.append({"where": str(raw), "error": "not a VAR_ART number"})
        elif n in seen:
            errors.append({"where": str(n), "error": "added / changed and removed in one save"})
        else:
            seen.add(n)
            removes.append(n)
    if errors:
        raise SaveErrors(errors)

    master = _master(conn, sorted(seen))
    for n in adds:
        m = master.get(n)
        if not m:
            errors.append({"where": str(n), "error": "not in the product master (VW_MASTER_PRODUCT)"})
        elif scope is not None and not scope.allows(majcat=m.get("MAJ_CAT")):
            errors.append({"where": str(n), "error": f"MAJ_CAT {m.get('MAJ_CAT')} is outside your data scope"})
    for n in list(ups) + removes:
        m = master.get(n)
        if scope is not None and scope.majcats is not None and not (m and scope.allows(majcat=m.get("MAJ_CAT"))):
            errors.append({"where": str(n), "error": "outside your data scope"})
    if errors:
        raise SaveErrors(errors)
    msa, _ = _msa_options(conn, sorted(seen))
    seq = _msa_run(conn)["sequence_id"]
    if lock:
        _ensure_tables(conn)
    cur = {int(r[0]): {"FROM_DATE": r[1], "TO_DATE": r[2], "TILL": bool(r[3]), "STATUS": (r[4] or "ACTIVE").upper(),
                       "SEEN": bool(r[5]), "MAJ_CAT": r[6]}
           for r in conn.execute(text(f"""
               SELECT VAR_ART, FROM_DATE, TO_DATE, TILL_STOCK_END, STATUS, STOCK_SEEN, MAJ_CAT
               FROM [{TABLE}] {'WITH (UPDLOCK, HOLDLOCK)' if lock else ''}
               WHERE VAR_ART IN (SELECT TRY_CAST([value] AS BIGINT) FROM OPENJSON(:j))"""),
               {"j": _json(seen)}).fetchall()} if (lock or _exists(conn, TABLE)) else {}
    missing = [n for n in ups if n not in cur]
    if missing:
        raise SaveErrors([{"where": str(n), "error": "not on the list any more — refresh"} for n in missing])

    todo = []                                           # (n, action, rmk, (from, to, till))
    for n, a in adds.items():
        if n not in cur:
            todo.append((n, "ADD", a["rmk"], a["per"]))
        elif update_existing:
            ups[n] = a
    unchanged = len([n for n in adds if n in cur and n not in ups])
    for n, u in ups.items():
        c = cur[n]
        f, t, till = u["per"]
        if c["STATUS"] == "ENDED":
            todo.append((n, "REACTIVATE", u["rmk"], u["per"]))
        elif (c["FROM_DATE"], c["TO_DATE"], c["TILL"]) == (f, t, till):
            unchanged += 1
        else:
            todo.append((n, "CHANGE", u["rmk"], u["per"]))
    to_remove = [n for n in removes if n in cur]
    unchanged += len(removes) - len(to_remove)
    return {"todo": todo, "to_remove": to_remove, "unchanged": unchanged, "master": master, "msa": msa, "seq": seq,
            "cur": cur, "src": src, "remarks": remarks}


def _write_plan(conn, plan: Dict[str, Any], user_name: str, full_name: Optional[str],
                approved_by: Optional[str] = None, req_id: Optional[int] = None) -> Dict[str, Any]:
    """Write a plan (plan_save with lock=True) in the caller's transaction, logged to the history."""
    todo, to_remove, master, msa, cur = plan["todo"], plan["to_remove"], plan["master"], plan["msa"], plan["cur"]
    at = now_ist()
    change_id = f"{at:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    stamp = at.strftime("%Y-%m-%d %H:%M:%S")
    for n, act, rmk, (f, t, till) in todo:
        stk = (msa.get(n) or {}).get("STK") or 0
        mc = (master.get(n) or {}).get("MAJ_CAT")
        if act == "ADD":
            conn.execute(text(f"""
                INSERT INTO [{TABLE}] (VAR_ART, MAJ_CAT, FROM_DATE, TO_DATE, TILL_STOCK_END, STATUS, STOCK_SEEN,
                                       REMARKS, ADDED_BY, UPLOAD_DATETIME)
                VALUES (:v, :mc, :f, :t, :till, 'ACTIVE', :seen, :r, :by, :at)"""),
                {"v": n, "mc": mc, "f": f, "t": t, "till": 1 if till else 0, "seen": 1 if stk > 0 else 0,
                 "r": rmk, "by": user_name, "at": stamp})
        else:
            seen_flag = stk > 0 or (act == "CHANGE" and cur[n]["SEEN"])
            conn.execute(text(f"""
                UPDATE [{TABLE}] SET MAJ_CAT = COALESCE(:mc, MAJ_CAT), FROM_DATE = :f, TO_DATE = :t,
                       TILL_STOCK_END = :till, STATUS = 'ACTIVE', STOCK_SEEN = :seen, ENDED_AT = NULL,
                       END_REASON = NULL, REMARKS = :r, UPLOAD_DATETIME = :at
                WHERE VAR_ART = :v"""),
                {"v": n, "mc": mc, "f": f, "t": t, "till": 1 if till else 0, "seen": 1 if seen_flag else 0,
                 "r": rmk, "at": stamp})
    if to_remove:
        conn.execute(text(f"""
            DELETE FROM [{TABLE}]
            WHERE VAR_ART IN (SELECT TRY_CAST([value] AS BIGINT) FROM OPENJSON(:j))"""),
            {"j": _json(to_remove)})
    log = []
    for n, act, rmk, per in todo + [(n, "REMOVE", plan["remarks"][:1000], None) for n in to_remove]:
        m, s_ = master.get(n) or {}, msa.get(n) or {}
        f, t, till = per if per else (cur[n]["FROM_DATE"], cur[n]["TO_DATE"], cur[n]["TILL"])
        log.append({"cid": change_id, "v": n, "act": act, "src": plan["src"], "mc": m.get("MAJ_CAT") or (cur.get(n) or {}).get("MAJ_CAT"),
                    "ga": str(m["GEN_ART_NUMBER"]) if m.get("GEN_ART_NUMBER") is not None else None,
                    "clr": m.get("CLR"), "sz": m.get("SZ"), "q": s_.get("FNL_Q"), "k": s_.get("STK"), "seq": plan["seq"],
                    "f": f, "t": t, "till": 1 if till else 0, "rmk": rmk, "by": user_name, "byn": full_name, "at": at,
                    "req": req_id, "appr": (approved_by or None) and str(approved_by)[:400]})
    if log:
        conn.execute(text(f"""
            INSERT INTO [{HISTORY}] (CHANGE_ID, VAR_ART, ACTION, SOURCE, MAJ_CAT, GEN_ART_NUMBER, CLR, SZ,
                                     MSA_FNL_Q, MSA_STK, MSA_SEQ, FROM_DATE, TO_DATE, TILL_STOCK_END, REMARKS,
                                     CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT, REQ_ID, APPROVED_BY)
            VALUES (:cid, :v, :act, :src, :mc, :ga, :clr, :sz, :q, :k, :seq, :f, :t, :till, :rmk, :by, :byn, :at, :req, :appr)"""),
            log)
    counts = {a: sum(1 for x in todo if x[1] == a) for a in ("ADD", "CHANGE", "REACTIVATE")}
    stock = sum((msa.get(n) or {}).get("FNL_Q") or 0 for n, act, _, _ in todo if act in ("ADD", "REACTIVATE"))
    out = {"change_id": change_id, "added": counts["ADD"], "changed": counts["CHANGE"],
           "reactivated": counts["REACTIVATE"], "removed": len(to_remove), "unchanged": plan["unchanged"],
           "msa_fnl_q": round(stock)}
    logger.info(f"[size-a-var-art] {change_id} by {user_name} ({plan['src']}{f', REQ-{req_id}' if req_id else ''}): "
                f"+{out['added']} ~{out['changed']} ↻{out['reactivated']} −{out['removed']} ({out['unchanged']} unchanged); "
                f"MSA free stock {stock:,.0f} pcs")
    return out


def save_changes(engine, add: List[Dict[str, Any]], remove: List[Any], remarks: str, user_name: str,
                 full_name: Optional[str], source: str = "PAGE", scope=None, period: Optional[Dict[str, Any]] = None,
                 update: Optional[List[Any]] = None, update_existing: bool = False, conn=None,
                 approved_by: Optional[str] = None, req_id: Optional[int] = None) -> Dict[str, Any]:
    """Check (plan_save, under lock) and write in one transaction — the caller's `conn` when given (an
    approval writing its part), else a new one on `engine`. approved_by / req_id go to the history."""
    if conn is None:
        with engine.begin() as c:
            return save_changes(engine, add, remove, remarks, user_name, full_name, source, scope, period, update,
                                update_existing, c, approved_by, req_id)
    plan = plan_save(conn, add, remove, remarks, scope, period, update, update_existing, source, lock=True)
    return _write_plan(conn, plan, user_name, full_name, approved_by, req_id)
