"""
SLOC categories — what each store-stock SLOC is, managed in Data Validation →
Store Sloc Validation.

Two tables (Rep_Data):
    ARS_SLOC_CATEGORY            the list of categories — add / rename / remove
                                 in Store Sloc Validation → Manage categories
    ARS_STORE_SLOC_SETTINGS      .category = the category saved for a SLOC;
                                 NULL = "Auto", taken from the SLOC's name

A category says where the stock is in the supply chain. UPC Excess Control
uses it to decide what can be stopped and what has already left the RDC and
can't be. There are four stop steps, in this order; each category belongs to
one of them or to none (= has left the RDC):

    step 1  Pending allocation (Adhoc Close)
    step 2  DO / STO
    step 3  PRD at RDC
    step 4  PTL (DC picking)

The list starts with these nine (seeded the first time the table is made):

    PEND_ALC  Pending allocation      step 1
    STO_DO    DO / STO                step 2
    RDC_PRD   PRD at RDC              step 3
    PTL       PTL (DC picking)        step 4
    HUB_PRD   Hub PRD                 left the RDC
    HUB_INT   Hub INT (intra)         left the RDC
    TRANSIT   In transit to store     left the RDC
    STORE     Store stock             left the RDC
    OTHER     Other                   left the RDC   (can't be removed)

A SLOC with no saved category gets one from its name (`default_category`);
when that category has been removed it gets OTHER. A category can be removed
only when no SLOC uses it, saved or Auto. The category does not change grid
builds — KPI and status still decide what goes into STK_TTL.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from sqlalchemy import text

TABLE = "ARS_STORE_SLOC_SETTINGS"
CAT_TABLE = "ARS_SLOC_CATEGORY"

STEPS = {1: "Pending allocation (Adhoc Close)", 2: "DO / STO", 3: "PRD at RDC", 4: "PTL (DC picking)"}
FALLBACK = "OTHER"          # where a SLOC lands when its category is gone — can't be removed

# code, label, stop step (None = has left the RDC, can't be stopped)
BUILTIN: List[tuple] = [
    ("PEND_ALC", "Pending allocation", 1),
    ("STO_DO", "DO / STO", 2),
    ("RDC_PRD", "PRD at RDC", 3),
    ("PTL", "PTL (DC picking)", 4),
    ("HUB_PRD", "Hub PRD", None),
    ("HUB_INT", "Hub INT (intra)", None),
    ("TRANSIT", "In transit to store", None),
    ("STORE", "Store stock", None),
    ("OTHER", "Other", None),
]

# a category's code, lower-cased, is a column on the UPC Excess Control rows — so it must
# not be one of their other columns
RESERVED = {"AUTO", "ST_CD", "SITE_NAME", "RDC", "HUB", "STATUS", "OPENING_DT", "MAJ_CAT", "SLOC",
            "MBQ", "STK", "TO_STOP", "CUT_PEND", "CUT_STO", "CUT_PRD", "CUT_PTL", "FINAL",
            "COVER_QTY", "COVER_UNITS", "HELD", "HELD_BY", "BEYOND", "LEFT", "PEND_NOT_OPEN",
            "MJ_EXCESS", "GEN_ART", "CLR", "ARTICLES", "OPTION_QTY"}

_RDC_PREFIX = re.compile(r"^D[A-Z]\d{2}_", re.I)          # DH24_, DW01_, DK04_ …
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,29}$")


def _builtin_rows() -> List[dict]:
    return [{"code": c, "label": l, "step": st, "sort_order": (i + 1) * 10, "locked": c == FALLBACK}
            for i, (c, l, st) in enumerate(BUILTIN)]


def _order(cats: List[dict]) -> List[dict]:
    """Stop steps first, in step order; then the rest."""
    return sorted(cats, key=lambda k: (k["step"] is None, k["step"] or 0, k["sort_order"], k["code"]))


def has_table(conn) -> bool:
    return bool(conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME=:t"), {"t": CAT_TABLE}).scalar())


def ensure_table(conn) -> None:
    """Create ARS_SLOC_CATEGORY and seed it with the nine built-ins when it is empty. Caller commits."""
    conn.execute(text(f"""
        IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{CAT_TABLE}')
        BEGIN
            CREATE TABLE {CAT_TABLE} (
                code       NVARCHAR(30)  NOT NULL PRIMARY KEY,
                label      NVARCHAR(100) NOT NULL,
                stop_step  INT           NULL,
                sort_order INT           NOT NULL DEFAULT 0,
                created_at DATETIME      NOT NULL DEFAULT GETDATE(),
                updated_at DATETIME      NOT NULL DEFAULT GETDATE(),
                updated_by NVARCHAR(100) NULL
            )
        END
    """))
    if not conn.execute(text(f"SELECT COUNT(*) FROM {CAT_TABLE}")).scalar():
        for k in _builtin_rows():
            conn.execute(text(
                f"INSERT INTO {CAT_TABLE}(code,label,stop_step,sort_order,updated_by) VALUES(:c,:l,:s,:o,'seed')"),
                {"c": k["code"], "l": k["label"], "s": k["step"], "o": k["sort_order"]})


def load(conn) -> List[dict]:
    """The category list: [{code, label, step, sort_order, locked}], stop steps first.
    The built-ins until ARS_SLOC_CATEGORY exists (or when it is empty)."""
    if not has_table(conn):
        return _order(_builtin_rows())
    rows = conn.execute(text(f"SELECT code, label, stop_step, sort_order FROM {CAT_TABLE}")).fetchall()
    if not rows:
        return _order(_builtin_rows())
    cats = [{"code": str(r[0]).strip().upper(), "label": r[1],
             "step": int(r[2]) if r[2] in STEPS else None, "sort_order": int(r[3] or 0),
             "locked": str(r[0]).strip().upper() == FALLBACK} for r in rows]
    if FALLBACK not in {k["code"] for k in cats}:
        cats.append({"code": FALLBACK, "label": "Other", "step": None, "sort_order": 9999, "locked": True})
    return _order(cats)


def codes_of(cats: List[dict]) -> List[str]:
    return [k["code"] for k in cats]


def name_rule(sloc: str) -> str:
    """Category from the SLOC's name (a built-in code)."""
    s = str(sloc or "").strip().upper()
    if s == "PEND_ALC":
        return "PEND_ALC"
    if "_STO_" in s or s.endswith("_STO"):
        return "STO_DO"
    if "_PTL_" in s:
        return "PTL"
    if s.startswith("HUB_PRD"):
        return "HUB_PRD"
    if s.startswith("HUB_INT"):
        return "HUB_INT"
    if _RDC_PREFIX.match(s) and "_PRD" in s:
        return "RDC_PRD"
    if s == "0099":
        return "TRANSIT"
    if re.fullmatch(r"\d{4}", s) or s.startswith("ST_STK_V") or s.startswith("ST_V"):
        return "STORE"
    return "OTHER"


def default_category(sloc: str, codes: Optional[List[str]] = None) -> str:
    """Category used until one is saved: from the name; OTHER when that one was removed."""
    c = name_rule(sloc)
    return c if codes is None or c in codes else FALLBACK


def clean(category: Optional[str], codes: Optional[List[str]] = None) -> Optional[str]:
    """A saved category: a known code, or None (= Auto, from the name). Raises on junk."""
    if category is None or str(category).strip() == "" or str(category).strip().upper() == "AUTO":
        return None
    c = str(category).strip().upper()
    codes = codes if codes is not None else [k[0] for k in BUILTIN]
    if c not in codes:
        raise ValueError(f"unknown SLOC category '{category}' — use one of {', '.join(codes)}")
    return c


def new_code(code: Optional[str], label: str) -> str:
    """A new category's code: the one given, else made from the label (HUB PRD → HUB_PRD)."""
    raw = str(code or "").strip() or str(label or "").strip()
    c = re.sub(r"_+", "_", re.sub(r"[^A-Z0-9_]", "_", raw.upper())).strip("_")[:30]
    if not _CODE.match(c):
        raise ValueError("code must start with a letter and use A–Z, 0–9 and _ (max 30)")
    if c in RESERVED:
        raise ValueError(f"'{c}' is a column name on UPC Excess Control — pick another code")
    return c


def has_column(conn) -> bool:
    return bool(conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME=:t AND COLUMN_NAME='category'"),
        {"t": TABLE}).scalar())


def saved_categories(conn) -> Dict[str, Optional[str]]:
    """sloc → saved category (None when not set). Works before the column exists."""
    if not has_column(conn):
        return {}
    return {str(r[0]).strip().upper(): (str(r[1]).strip().upper() if r[1] else None)
            for r in conn.execute(text(f"SELECT sloc, category FROM {TABLE}")).fetchall()}


def categories_for(conn, slocs, cats: Optional[List[dict]] = None) -> Dict[str, Dict[str, object]]:
    """sloc → {"category", "source": "saved" | "default"} for the given SLOC names."""
    codes = codes_of(cats if cats is not None else load(conn))
    saved = saved_categories(conn)
    out = {}
    for s in slocs:
        c = saved.get(str(s).strip().upper())
        out[s] = ({"category": c, "source": "saved"} if c in codes
                  else {"category": default_category(s, codes), "source": "default"})
    return out


def usage(conn, cats: Optional[List[dict]] = None) -> Dict[str, List[dict]]:
    """code → the SLOCs in ARS_STORE_SLOC_SETTINGS that are in it: [{sloc, source}]."""
    cats = cats if cats is not None else load(conn)
    rows = (conn.execute(text(f"SELECT sloc FROM {TABLE}")).fetchall()
            if conn.execute(text("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME=:t"),
                            {"t": TABLE}).scalar() else [])
    out: Dict[str, List[dict]] = {k["code"]: [] for k in cats}
    for s, v in categories_for(conn, [str(r[0]) for r in rows], cats).items():
        out.setdefault(v["category"], []).append({"sloc": s, "source": v["source"]})
    return out


def _step(step) -> Optional[int]:
    if step in (None, "", 0, "0"):
        return None
    try:
        st = int(step)
    except (TypeError, ValueError):
        st = None
    if st not in STEPS:
        raise ValueError("stop step must be 1, 2, 3, 4 or none")
    return st


def _label(label) -> str:
    lb = str(label or "").strip()
    if not lb or len(lb) > 100:
        raise ValueError("label is needed (max 100 characters)")
    return lb


def add(conn, label: str, step=None, code: Optional[str] = None, user: str = "system") -> dict:
    """Add a category. Caller commits."""
    ensure_table(conn)
    lb, st, c = _label(label), _step(step), new_code(code, label)
    if conn.execute(text(f"SELECT COUNT(*) FROM {CAT_TABLE} WHERE code=:c"), {"c": c}).scalar():
        raise ValueError(f"category '{c}' already exists")
    order = int(conn.execute(text(f"SELECT ISNULL(MAX(sort_order),0) FROM {CAT_TABLE}")).scalar() or 0) + 10
    conn.execute(text(f"INSERT INTO {CAT_TABLE}(code,label,stop_step,sort_order,updated_by) VALUES(:c,:l,:s,:o,:u)"),
                 {"c": c, "l": lb, "s": st, "o": order, "u": user})
    return {"code": c, "label": lb, "step": st, "sort_order": order}


def edit(conn, code: str, label: str, step=None, user: str = "system") -> dict:
    """Rename a category or move it to another stop step. The code stays. Caller commits."""
    ensure_table(conn)
    c, lb, st = str(code or "").strip().upper(), _label(label), _step(step)
    if not conn.execute(text(f"SELECT COUNT(*) FROM {CAT_TABLE} WHERE code=:c"), {"c": c}).scalar():
        raise LookupError(f"category '{c}' not found")
    conn.execute(text(f"UPDATE {CAT_TABLE} SET label=:l, stop_step=:s, updated_at=GETDATE(), updated_by=:u WHERE code=:c"),
                 {"c": c, "l": lb, "s": st, "u": user})
    return {"code": c, "label": lb, "step": st}


def remove(conn, code: str) -> None:
    """Remove a category no SLOC uses (saved or Auto). Caller commits."""
    ensure_table(conn)
    c = str(code or "").strip().upper()
    if c == FALLBACK:
        raise ValueError(f"'{FALLBACK}' can't be removed — a SLOC whose category is gone lands there")
    if not conn.execute(text(f"SELECT COUNT(*) FROM {CAT_TABLE} WHERE code=:c"), {"c": c}).scalar():
        raise LookupError(f"category '{c}' not found")
    used = usage(conn).get(c, [])
    if used:
        names = ", ".join(f"{u['sloc']}{' (auto)' if u['source'] == 'default' else ''}" for u in used)
        raise ValueError(f"'{c}' is used by {len(used)} SLOC(s): {names} — give them another category first")
    conn.execute(text(f"DELETE FROM {CAT_TABLE} WHERE code=:c"), {"c": c})


def rdc_of(sloc: str) -> str:
    """The RDC a SLOC belongs to (DH24_STO_QTY_Q → DH24); '' when it names none."""
    m = _RDC_PREFIX.match(str(sloc or ""))
    return m.group(0)[:-1].upper() if m else ""
