"""
BIN2BIN ALC — settings (ARS_BBA_SETTING). Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §5.

Defaults for new runs and for the input builders. Every run can override the
run settings on the Run page; the effective values are stamped on the session
(SETTINGS_JSON), so a session always says which values made it.

The warehouse rule is NOT a setting: a run must choose it every time (GRT ALC
lesson G11 — a default of "any warehouse" once shipped 51% of units across RDCs).

SPEC and clean() are pure (no database), so the engine tests can use them; the
functions that read or write the table import the engine lazily.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

# key → (default, kind, group, label, min, max)
SPEC: Dict[str, tuple] = {
    # ── how bins find stores ─────────────────────────────────────────────
    "STRATEGY":             ("ONE_BIN_ALL_STORES", "choice", "Strategy", "Strategy", None, None),
    "ALLOC_LEVEL":          ("MAJ_CAT", "choice", "Strategy", "Match level", None, None),
    "STORE_PICK":           ("BEST_FIT", "choice", "Strategy", "Store pick", None, None),
    "THRESHOLD_PATTERN":    ("FIXED", "choice", "Threshold", "Threshold pattern", None, None),
    "THRESHOLD_START":      (75.0, "num", "Threshold", "Eligibility threshold (start) %", 1, 100),
    "THRESHOLD_MIN":        (70.0, "num", "Threshold", "Minimum threshold (cascading) %", 1, 100),
    "THRESHOLD_STEP":       (5.0, "num", "Threshold", "Threshold step (cascading)", 1, 50),
    "CASCADE_NESTING":      ("PHASE_THEN_THRESHOLD", "choice", "Threshold", "Cascade order", None, None),
    "BIN_ORDER":            ("BIN_CODE", "choice", "Order", "Bin order", None, None),
    "STORE_ORDER":          ("REQ_DESC", "choice", "Order", "Store order", None, None),
    "RANDOM_SEED":          (1, "int", "Order", "Random seed", 0, 2_000_000_000),
    "MAX_BINS_PER_STORE":   (0, "int", "Guards", "Max bins per store (0 = no cap)", 0, 100_000),
    "MAX_STORE_EXCESS_PCT": (0.0, "num", "Guards", "Max store excess % (0 = off)", 0, 100),
    "MIN_BIN_QTY":          (1, "int", "Guards", "Smallest bin (units)", 1, 1_000_000),
    "LOG_MODE":             ("TOP_N", "choice", "Log", "Eligibility log", None, None),
    "LOG_TOP_N":            (5, "int", "Log", "Candidates kept per bin per pass", 1, 50),
    "LOG_CAP":              (2_000_000, "int", "Log", "Log row cap", 1_000, 20_000_000),
    # ── inputs ───────────────────────────────────────────────────────────
    "INV_SOURCE":           ("SAP_LQUA", "choice", "Inputs", "Bin inventory source", None, None),
    # P0 findings (2026-10-16): the GRT bins are LGTYP E01 at DH24 and E03 at DW01 AND bin
    # type LAGP.LPTYP = G1 — E01/E03 also hold ~200k fresh (F1) bins with 14.6 M units.
    # LQUA reloads once a day (~01:03 IST), so a 12 h limit would block every afternoon.
    "INV_LQUA_TABLE":       ("SAP_LQUA_BBA", "ident", "Inputs", "LQUA table in Rep_Data (the P0 pull lands here)", None, None),
    "INV_RDC_LGTYP":        ("DH24:E01,DW01:E03", "rdcmap", "Inputs", "Storage type per RDC (RDC:LGTYP, …)", None, None),
    "INV_BIN_TYPE_LIST":    ("G1", "list", "Inputs", "Bin types (LAGP.LPTYP) to read; * = any", None, None),
    "INV_QTY_BASIS":        ("VERME", "choice", "Inputs", "Bin qty basis", None, None),
    "INV_MAX_AGE_HRS":      (26.0, "num", "Inputs", "Oldest LQUA data a build accepts (h, from SAP's stamp)", 1, 720),
    "INV_EXCLUDE_GRT_PICKED": (1, "bool", "Inputs", "Skip bins picked by the latest GRT ALC session", None, None),
    "INV_KEEP_UNMAPPED":    (1, "bool", "Inputs", "Keep unmapped articles in the bin total", None, None),
    "REQ_SOURCE":           ("ARS_DEMAND", "choice", "Inputs", "Requirement source", None, None),
    "REQ_MIN_UNITS":        (1, "int", "Inputs", "Smallest requirement row (units)", 1, 1_000_000),
    "REQ_MULTIPLIER_PCT":   (100.0, "num", "Inputs", "Requirement × %", 1, 500),
    "PACK_MAX_AGE_HRS":     (24.0, "num", "Inputs", "Oldest build a pack accepts (h)", 1, 720),
    # ── release (approve, phase 4) ───────────────────────────────────────
    "RELEASE_ALLOC_TYPE":   ("GRT", "choice", "Release", "ALLOC_TYPE on Pend ALC rows", None, None),
    "APPROVE_MAX_AGE_HRS":  (48.0, "num", "Release", "Sessions older than this warn on approve (h)", 1, 720),
}

CHOICES: Dict[str, tuple] = {
    "STRATEGY": ("ONE_BIN_ALL_STORES", "ONE_STORE_ALL_BINS"),
    "ALLOC_LEVEL": ("MAJ_CAT", "SIZE", "MAJ_CAT_SIZE"),
    "STORE_PICK": ("BEST_FIT", "FIRST_FIT"),
    "THRESHOLD_PATTERN": ("FIXED", "CASCADING"),
    "CASCADE_NESTING": ("PHASE_THEN_THRESHOLD", "THRESHOLD_THEN_PHASE"),
    "BIN_ORDER": ("BIN_CODE", "QTY_DESC", "QTY_ASC", "FEWEST_CANDIDATES"),
    "STORE_ORDER": ("REQ_DESC", "RANDOM"),      # highest demand first (2026-10-17); RANDOM = what-if / tests
    "LOG_MODE": ("TOP_N", "OFF", "WINNERS", "ALL"),
    "INV_SOURCE": ("SAP_LQUA", "GRT_BIN_MASTER"),
    "INV_QTY_BASIS": ("VERME", "GESME"),
    "REQ_SOURCE": ("ARS_DEMAND", "SZ1_BUILD"),
    "RELEASE_ALLOC_TYPE": ("GRT", "FRESH"),
}

WAREHOUSE_RULES = ("SAME", "HOME_FIRST", "ANY")

# The settings a run reads (the rest drive the input builders / release).
RUN_KEYS = ("STRATEGY", "ALLOC_LEVEL", "STORE_PICK", "THRESHOLD_PATTERN", "THRESHOLD_START", "THRESHOLD_MIN",
            "THRESHOLD_STEP", "CASCADE_NESTING", "BIN_ORDER", "STORE_ORDER", "RANDOM_SEED", "MAX_BINS_PER_STORE",
            "MAX_STORE_EXCESS_PCT", "MIN_BIN_QTY", "LOG_MODE", "LOG_TOP_N", "LOG_CAP")

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_LIST_ITEM = re.compile(r"^(\*|[A-Za-z0-9_\-]{1,20})$")
_RDC_LGTYP = re.compile(r"^[A-Z]{2}\d{2}:[A-Z0-9_]{1,10}$")


def defaults() -> Dict[str, Any]:
    return {k: v[0] for k, v in SPEC.items()}


def clean(values: Optional[Dict[str, Any]], base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`values` merged over `base` (default: defaults), every value checked.
    Raises ValueError naming the setting."""
    out = dict(base or defaults())
    for k, v in (values or {}).items():
        if k not in SPEC:
            raise ValueError(f"Unknown setting {k}")
        _, kind, _, label, lo, hi = SPEC[k]
        if kind == "bool":
            out[k] = 1 if str(v).strip().lower() in ("1", "true", "yes", "on") else 0
        elif kind == "choice":
            s = str(v).strip().upper()
            if k == "STORE_ORDER" and s == "SCOPE_SEQ":
                s = "REQ_DESC"      # the store list has no priority since 2026-10-17
            if s not in CHOICES[k]:
                raise ValueError(f"{label} must be one of {', '.join(CHOICES[k])}")
            out[k] = s
        elif kind == "ident":
            s = str(v).strip()
            if not _IDENT.match(s):
                raise ValueError(f"{label} must be a plain table name (letters, digits, _)")
            out[k] = s
        elif kind == "list":
            items = [x.strip().upper() for x in re.split(r"[,\s;]+", str(v or "")) if x.strip()]
            bad = [x for x in items if not _LIST_ITEM.match(x)]
            if not items or bad:
                raise ValueError(f"{label} must be a comma-separated list of codes")
            out[k] = ",".join(dict.fromkeys(items))
        elif kind == "rdcmap":
            items = [x.strip().upper().replace(" ", "") for x in re.split(r"[,;\n]+", str(v or "")) if x.strip()]
            bad = [x for x in items if not _RDC_LGTYP.match(x)]
            if not items or bad:
                raise ValueError(f"{label} must look like DH24:E01, DW01:E03" + (f" (not {', '.join(bad)})" if bad else ""))
            out[k] = ",".join(dict.fromkeys(items))
        else:
            try:
                num = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a number") from None
            if num != num or num < lo or num > hi:
                raise ValueError(f"{label} must be between {lo:g} and {hi:g}")
            out[k] = int(num) if kind == "int" else round(num, 4)
    if out["THRESHOLD_PATTERN"] == "CASCADING" and out["THRESHOLD_MIN"] > out["THRESHOLD_START"]:
        raise ValueError("Minimum threshold must not be above the start threshold")
    return out


def rule(v: Any) -> str:
    """The warehouse rule a run was given — required, no default."""
    s = str(v or "").strip().upper()
    if s not in WAREHOUSE_RULES:
        raise ValueError("Choose which warehouse may ship: SAME (own RDC only), HOME_FIRST (own RDC first) "
                         "or ANY (any RDC). There is no default.")
    return s


def rdc_lgtyp(value: Any) -> Dict[str, list]:
    """'DH24:E01,DW01:E03' → {'DH24': ['E01'], 'DW01': ['E03']}."""
    out: Dict[str, list] = {}
    for item in clean({"INV_RDC_LGTYP": value})["INV_RDC_LGTYP"].split(","):
        rdc, lgtyp = item.split(":", 1)
        out.setdefault(rdc, []).append(lgtyp)
    return out


def bin_types(value: Any) -> list:
    """Bin types to read; [] = any (the list was '*')."""
    items = clean({"INV_BIN_TYPE_LIST": value})["INV_BIN_TYPE_LIST"].split(",")
    return [] if "*" in items else items


# ── stored values ───────────────────────────────────────────────────────────
def get_all() -> Dict[str, Any]:
    """Effective settings: saved values over the defaults."""
    from sqlalchemy import text

    from app.database.session import data_engine
    from app.services import bba_schema as S
    S.ensure_tables()
    with data_engine.connect() as conn:
        saved = {r[0]: r[1] for r in conn.execute(text(f"SELECT SETTING_KEY, SETTING_VALUE FROM dbo.{S.SETTING}"))}
    try:
        return clean({k: v for k, v in saved.items() if k in SPEC})
    except ValueError:       # a stored value made invalid by a later rule: fall back key by key
        out = defaults()
        for k, v in saved.items():
            if k in SPEC:
                try:
                    out = clean({k: v}, out)
                except ValueError:
                    pass
        return out


def get_all_safe() -> Dict[str, Any]:
    """Saved values over the defaults — WITHOUT creating any table: read-only
    paths (previews, the overview) call this, so they never write DDL."""
    from sqlalchemy import text

    from app.database.session import data_engine
    from app.services import bba_schema as S
    with data_engine.connect() as conn:
        if not S.exists(conn, S.SETTING):
            return defaults()
    return get_all()


def describe() -> Dict[str, Any]:
    """Values, their source (DEFAULT / USER), who saved them — for the page."""
    from sqlalchemy import text

    from app.database.session import data_engine
    from app.services import bba_schema as S
    S.ensure_tables()
    with data_engine.connect() as conn:
        saved = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(text(
            f"SELECT SETTING_KEY, SETTING_VALUE, UPDATED_BY, UPDATED_AT FROM dbo.{S.SETTING}"))}
    values = get_all()
    items = []
    for k, (default, kind, group, label, lo, hi) in SPEC.items():
        s = saved.get(k)
        items.append({"key": k, "group": group, "label": label, "kind": kind, "value": values[k], "default": default,
                      "choices": list(CHOICES.get(k, ())), "min": lo, "max": hi,
                      "source": "USER" if s is not None and str(values[k]) != str(default) else "DEFAULT",
                      "updated_by": s[1] if s else None, "updated_at": s[2].isoformat() if s and s[2] else None})
    return {"items": items, "values": values, "warehouse_rules": list(WAREHOUSE_RULES)}


def save(values: Dict[str, Any], user: Optional[str]) -> Dict[str, Any]:
    """Validate every value first; write nothing if any is bad."""
    from sqlalchemy import text

    from app.database.session import data_engine
    from app.services import bba_schema as S
    new = clean(values, get_all())
    with data_engine.begin() as conn:
        for k, v in new.items():
            conn.execute(text(f"""
                MERGE dbo.{S.SETTING} AS t
                USING (SELECT :k AS SETTING_KEY) AS s ON t.SETTING_KEY = s.SETTING_KEY
                WHEN MATCHED AND ISNULL(t.SETTING_VALUE, '') <> :v
                    THEN UPDATE SET SETTING_VALUE = :v, UPDATED_BY = :by, UPDATED_AT = SYSDATETIME()
                WHEN NOT MATCHED THEN INSERT (SETTING_KEY, SETTING_VALUE, UPDATED_BY) VALUES (:k, :v, :by);"""),
                {"k": k, "v": str(v), "by": user})
    return new


def reset(user: Optional[str]) -> Dict[str, Any]:
    from sqlalchemy import text

    from app.database.session import data_engine
    from app.services import bba_schema as S
    S.ensure_tables()
    with data_engine.begin() as conn:
        conn.execute(text(f"DELETE FROM dbo.{S.SETTING}"))
    return defaults()
