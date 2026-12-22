"""Scope filters of the allocation reports: query string -> joins + WHERE on ARS_PEND_ALC (used by the GAP Report)."""
from __future__ import annotations

from datetime import date as _date, timedelta
from typing import Dict, List, Optional, Tuple

from fastapi import Request
from sqlalchemy import text

from app.database.session import get_data_engine
from app.services.pend_types import clothing_sql
from app.services.rls_scope import UNLIMITED, Scope

PEND_ALC  = "ARS_PEND_ALC"
ST_MASTER = "Master_ALC_INPUT_ST_MASTER"     # adds HUB + ST_STATUS via ST_CD join
PROD_VIEW = "VW_MASTER_PRODUCT"              # adds DIV + SSN + SUB_DIV via ARTICLE_NUMBER join


def _engine():
    return get_data_engine()


def _table_exists(conn, name: str) -> bool:
    return conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME=:n"
    ), {"n": name}).scalar() > 0


def _rls_parts(rls: Optional[Scope], store_col: Optional[str] = None,
               product_col: Optional[str] = None) -> List[str]:
    """The user's data scope (Settings › Row-Level Security) as WHERE parts
    ("col IN (…)") — none when the scope is unlimited."""
    rls = rls or UNLIMITED
    out: List[str] = []
    for kw in ({"store_col": store_col}, {"product_col": product_col}):
        frag = rls.sql(**kw) if next(iter(kw.values())) else ""
        if frag:
            out.append(frag[len(" AND "):])
    return out


def _parse_scope(request: Request, rls: Optional[Scope] = None) -> Dict:
    """Pull the standard scope filters from query string.

    `rls` = the user's data scope (get_data_scope); _where_pend adds it on
    PA.ST_CD / PA.MAJ_CAT. Kept under "_rls": not for JSON responses.

    Scope keys:
        date, sid, mc, werks, rdc, from, to              (PEND_ALC native)
        hub, status                                      (joined from ST_MASTER)
        seg, div, sub_div, ssn                           (joined from VW_MASTER_PRODUCT)
        gen_art, clr, article                            (drill keys, single-value)
    """
    qp = request.query_params

    def _csv(key: str) -> List[str]:
        raw = qp.get(key) or ""
        return [s.strip() for s in raw.split(",") if s.strip()]

    return {
        "date":    qp.get("date") or None,
        "sid":     qp.get("sid")  or None,
        "mc":      _csv("mc"),
        "werks":   _csv("werks"),
        "rdc":     _csv("rdc"),
        "from":    qp.get("from") or None,
        "to":      qp.get("to")   or None,
        # NEW dimensions (rev 3)
        "hub":     _csv("hub"),
        "status":  _csv("status"),     # OLD / UPC
        "seg":     _csv("seg"),        # APP / GM
        "div":     _csv("div"),
        "sub_div": _csv("sub_div"),
        "ssn":     _csv("ssn"),
        # Drill keys (single-value, used by /drill/* endpoints only)
        "gen_art": qp.get("gen_art") or None,
        "clr":     qp.get("clr")     or None,
        "article": qp.get("article") or None,
        "_rls":    rls,
    }


def _needs_joins(scope: Dict) -> Tuple[bool, bool]:
    """Return (needs_st_master, needs_master_product) based on which scope keys are set."""
    needs_st   = bool(scope.get("hub")) or bool(scope.get("status"))
    needs_prod = (bool(scope.get("seg")) or bool(scope.get("div"))
                  or bool(scope.get("sub_div")) or bool(scope.get("ssn")))
    return needs_st, needs_prod


def _from_clause(needs_st: bool, needs_prod: bool) -> str:
    """Build the FROM + LEFT JOIN fragment used by every reporting query."""
    sql = f"FROM {PEND_ALC} PA WITH (NOLOCK)"
    if needs_st:
        sql += f" LEFT JOIN {ST_MASTER} SM WITH (NOLOCK) ON SM.ST_CD = PA.ST_CD"
    if needs_prod:
        # PEND_ALC.ARTICLE_NUMBER (variant) ↔ VW_MASTER_PRODUCT.ARTICLE_NUMBER.
        # (Legacy code joined on PA.MATNR, but that column is fully NULL in prod.)
        sql += f" LEFT JOIN {PROD_VIEW} MP WITH (NOLOCK) ON MP.ARTICLE_NUMBER = PA.ARTICLE_NUMBER"
    return sql


def _default_window() -> Tuple[str, str]:
    """If neither date nor from/to is supplied, default to last 7 days."""
    today = _date.today()
    return (today - timedelta(days=6)).isoformat(), today.isoformat()


def _where_pend(scope: Dict, params: Dict, alias: str = "PA") -> str:
    """Build a WHERE clause for ARS_PEND_ALC from the scope dict."""
    parts: List[str] = []

    # Date / range
    if scope.get("date"):
        parts.append(f"CAST({alias}.APPROVED_AT AS DATE) = :p_date")
        params["p_date"] = scope["date"]
    else:
        d_from = scope.get("from")
        d_to   = scope.get("to")
        if not d_from and not d_to:
            d_from, d_to = _default_window()
        if d_from:
            parts.append(f"CAST({alias}.APPROVED_AT AS DATE) >= :p_from")
            params["p_from"] = d_from
        if d_to:
            parts.append(f"CAST({alias}.APPROVED_AT AS DATE) <= :p_to")
            params["p_to"] = d_to

    if scope.get("sid"):
        parts.append(f"{alias}.SESSION_ID = :p_sid")
        params["p_sid"] = scope["sid"]

    for col, key, vals in (
        ("MAJ_CAT", "p_mc",   scope.get("mc")    or []),
        ("ST_CD",   "p_werks", scope.get("werks") or []),
        ("RDC",     "p_rdc",   scope.get("rdc")   or []),
    ):
        if vals:
            ph = []
            for i, v in enumerate(vals):
                k = f"{key}{i}"
                params[k] = v
                ph.append(f":{k}")
            parts.append(f"{alias}.{col} IN ({','.join(ph)})")

    # NEW (rev 3) — joined dimensions
    for col, alias_join, key, vals in (
        ("HUB",       "SM", "p_hub",    scope.get("hub")     or []),
        ("ST_STATUS", "SM", "p_status", scope.get("status")  or []),
        ("SEG",       "MP", "p_seg",    scope.get("seg")     or []),
        ("DIV",       "MP", "p_div",    scope.get("div")     or []),
        ("SUB_DIV",   "MP", "p_sub_div", scope.get("sub_div") or []),
        ("SSN",       "MP", "p_ssn",    scope.get("ssn")     or []),
    ):
        if vals:
            ph = []
            for i, v in enumerate(vals):
                k = f"{key}{i}"
                params[k] = v
                ph.append(f":{k}")
            parts.append(f"{alias_join}.{col} IN ({','.join(ph)})")

    # Single-value drill keys
    if scope.get("gen_art"):
        parts.append(f"{alias}.GEN_ART_NUMBER = :p_gen_art")
        params["p_gen_art"] = scope["gen_art"]
    if scope.get("clr"):
        parts.append(f"{alias}.CLR = :p_clr")
        params["p_clr"] = scope["clr"]
    if scope.get("article"):
        parts.append(f"{alias}.ARTICLE_NUMBER = :p_article")
        params["p_article"] = scope["article"]

    # The user's data scope (stores / MAJ_CATs) — nothing when unlimited
    parts += _rls_parts(scope.get("_rls"), f"{alias}.ST_CD", f"{alias}.MAJ_CAT")

    # The clothing (APP / GM) dashboard: FA & CONS lines (ALLOC_TYPE FA / CONS) are not counted (pend_types)
    parts.append(clothing_sql(f"{alias}.ALLOC_TYPE"))

    return " WHERE " + " AND ".join(parts) if parts else ""
