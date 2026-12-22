"""
BIN2BIN ALC — Step 1A: the store list (which stores may receive bins this
cycle). Spec: blueprint §4.1.

    source   VW_MASTER_STORE (shared view, backend/sql/vw_master_store.sql)
               = Master_ALC_INPUT_ST_MASTER rows with LISTING = 1 only
                 (ST_CD, ST_NM, RDC, HUB, ST_STATUS, OP_DT, LISTING)
               + GD_SF_STORE_PLANT_MASTER (Snowflake, via Get Data): ZONE, REG,
                 STATE, ST_TYP, ST_STAT, OLD_NEW, ST_CL_DT (parsed), IS_ACTIVE, HAS_PLANT
    An unlisted store is never read, so it never appears in a build.

Every listed store is kept: the ones a filter leaves out get INCLUDED = 0 and a
reason, so the page can always say why a store is missing. Filters run in
Python over ~500 rows — simple to read, and every reason is one line below.

The list sets no priority (2026-10-17): the run gives each bin to the store
that needs it most (bba_engine). STORE_SEQ is only a stable row number
(RDC → HUB → ST_CD).

A store-list build is small (one master read, ~500 rows written) and runs
inside the request, under the module's job slot.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_jobs as J
from app.services import bba_schema as S
from app.services.bba_keys import clean_code

DEFAULT_PARAMS: Dict[str, Any] = {
    "rdcs": [],                 # [] = every RDC
    "hubs": [],                 # HUB codes; [] = all
    "statuses": [],             # ST_STATUS values; [] = all
    "listings": [],             # LISTING values ('1' = eligible for listing); [] = all
    "active_only": True,        # VW_MASTER_STORE.IS_ACTIVE = 1 (not IN-ACT / CLOSED / past a close date)
    "zones": [], "regions": [], "states": [], "store_types": [],
    "opened_before": None, "opened_after": None,     # 'YYYY-MM-DD'
    "include": "",              # pasted codes: keep only these
    "exclude": "",              # pasted codes: leave these out
}
LEGACY_PARAMS = ("tags", "order", "seed")          # dropped 2026-10-17; ignored in old builds' params
LISTS = ("rdcs", "hubs", "statuses", "listings", "zones", "regions", "states", "store_types")


def _codes(textv: Any) -> List[str]:
    return [c for c in (clean_code(x) for x in re.split(r"[\s,;]+", str(textv or ""))) if c]


def _listing(v: Any) -> int:
    """LISTING as a whole number; blank / NULL / not a number = 0 (not listed)."""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _date(v: Any) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%y", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def clean_params(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    p = dict(DEFAULT_PARAMS)
    for k, v in (params or {}).items():
        if k in LEGACY_PARAMS:
            continue
        if k not in DEFAULT_PARAMS:
            raise ValueError(f"Unknown store-list option {k}")
        p[k] = v
    for k in LISTS:
        p[k] = [str(x).strip().upper() for x in (p[k] or []) if str(x).strip()]
    p["listings"] = [str(_listing(x)) for x in p["listings"]]
    p["active_only"] = bool(p["active_only"])
    for k in ("opened_before", "opened_after"):
        if p[k] and not _date(p[k]):
            raise ValueError(f"{k.replace('_', ' ')} must be a date (YYYY-MM-DD)")
    return p


def load_master() -> Tuple[List[Dict[str, Any]], bool]:
    """The listed stores (LISTING = 1), enriched, from the shared view VW_MASTER_STORE."""
    S.ensure_store_view()
    with data_engine.connect() as conn:
        has_plant = S.exists(conn, S.PLANT_MASTER)
        out = J.rows(conn, f"""
            SELECT ST_CD, ST_NM, RDC, HUB, ST_STATUS, LISTING, OP_DT, ZONE, REG, STATE, ST_TYP,
                   ST_STAT, OLD_NEW, ST_CL_DT, IS_ACTIVE, HAS_PLANT
              FROM {S.q(S.STORE_VIEW)} ORDER BY ST_CD""")
    return out, has_plant


def options() -> Dict[str, Any]:
    """Distinct values for the filter controls."""
    master, has_plant = load_master()
    pick = lambda k: sorted({str(r[k]).strip().upper() for r in master if r.get(k) not in (None, "")})  # noqa: E731
    return {"rdcs": pick("RDC"), "hubs": pick("HUB"), "statuses": pick("ST_STATUS"),
            "listings": sorted({str(_listing(r.get("LISTING"))) for r in master}),
            "zones": pick("ZONE"), "regions": pick("REG"), "states": pick("STATE"), "store_types": pick("ST_TYP"),
            "stores": len(master), "has_plant_master": has_plant, "defaults": DEFAULT_PARAMS}


def apply(params: Dict[str, Any], master: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Filter. Returns {rows, checks, summary}. Pure over `master`."""
    p = clean_params(params)
    include, exclude = _codes(p["include"]), set(_codes(p["exclude"]))
    inc_set = set(include)
    before, after = _date(p["opened_before"]), _date(p["opened_after"])
    today = date.today()
    seen, dup = set(), []
    rows: List[Dict[str, Any]] = []
    for m in master:
        code = clean_code(m["ST_CD"])
        if not code:
            continue
        if code in seen:
            dup.append(code)
            continue
        seen.add(code)
        op = _date(m["OP_DT"])
        closed_dt = _date(m.get("ST_CL_DT"))
        old_new = str(m.get("OLD_NEW") or "").upper()
        hub = str(m.get("HUB") or "").strip().upper() or None
        listing = _listing(m.get("LISTING"))
        reason = None
        if code in exclude:
            reason = "EXCLUDE_LIST"
        elif inc_set and code not in inc_set:
            reason = "NOT_IN_INCLUDE_LIST"
        elif not m["RDC"] or m["RDC"] == "NA":
            reason = "NO_RDC"
        elif p["rdcs"] and m["RDC"] not in p["rdcs"]:
            reason = "RDC_FILTER"
        elif p["hubs"] and (hub or "") not in p["hubs"]:
            reason = "HUB_FILTER"
        elif p["statuses"] and (m["ST_STATUS"] or "") not in p["statuses"]:
            reason = "STATUS_FILTER"
        elif p["listings"] and str(listing) not in p["listings"]:
            reason = "LISTING_FILTER"
        elif p["active_only"] and m.get("IS_ACTIVE") in (0, "0", False):
            reason = "CLOSED" if old_new == "CLOSED" or (closed_dt and closed_dt <= today) else "INACTIVE"
        elif p["zones"] and str(m.get("ZONE") or "").upper() not in p["zones"]:
            reason = "ZONE_FILTER"
        elif p["regions"] and str(m.get("REG") or "").upper() not in p["regions"]:
            reason = "REGION_FILTER"
        elif p["states"] and str(m.get("STATE") or "").upper() not in p["states"]:
            reason = "STATE_FILTER"
        elif p["store_types"] and str(m.get("ST_TYP") or "").upper() not in p["store_types"]:
            reason = "TYPE_FILTER"
        elif before and (not op or op >= before):
            reason = "OPENED_FILTER"
        elif after and (not op or op <= after):
            reason = "OPENED_FILTER"
        rows.append({"ST_CD": code, "ST_NM": m["ST_NM"], "RDC": m["RDC"], "HUB": hub, "ST_STATUS": m["ST_STATUS"],
                     "LISTING": listing, "OP_DT": op.isoformat() if op else None, "ZONE": m.get("ZONE"),
                     "REG": m.get("REG"), "STATE": m.get("STATE"), "ST_TYP": m.get("ST_TYP"), "STORE_TAG": None,
                     "INCLUDED": reason is None, "EXCLUDE_REASON": reason, "STORE_SEQ": None,
                     "_plant": bool(m.get("HAS_PLANT"))})

    keep = [r for r in rows if r["INCLUDED"]]
    # no priority: a stable row number only (the run picks the highest-demanded store per bin)
    keep.sort(key=lambda r: (r["RDC"] or "", r["HUB"] or "", r["ST_CD"]))
    for i, r in enumerate(keep, 1):
        r["STORE_SEQ"] = i

    by_reason: Dict[str, int] = {}
    for r in rows:
        if not r["INCLUDED"]:
            by_reason[r["EXCLUDE_REASON"]] = by_reason.get(r["EXCLUDE_REASON"], 0) + 1
    unknown = sorted(set(include) - seen) + sorted(exclude - seen)
    checks = []
    if not keep:
        checks.append(chk("SC_EMPTY", "block", "No store is left after the filters", 0, [], "Widen the filters."))
    if dup:
        checks.append(chk("SC_DUP", "warn", "Store codes twice in the store master — the first row is used", len(dup), dup[:20],
                          "Fix Master_ALC_INPUT_ST_MASTER."))
    if unknown:
        checks.append(chk("SC_UNKNOWN_CODES", "warn", "Pasted codes that are not in the store master", len(unknown),
                          unknown[:50], "Check the codes."))
    if by_reason.get("NO_RDC"):
        checks.append(chk("SC_NO_RDC", "warn", "Stores with no RDC in the store master — left out", by_reason["NO_RDC"],
                          [r["ST_CD"] for r in rows if r["EXCLUDE_REASON"] == "NO_RDC"][:20], "Fill RDC in the store master."))
    no_plant = [r["ST_CD"] for r in keep if not r["_plant"]]
    if no_plant:
        checks.append(chk("SC_NO_ENRICH", "note", "Stores with no row in the Snowflake plant master (no zone / status)",
                          len(no_plant), no_plant[:20], None))
    for r in rows:
        r.pop("_plant", None)
    by_rdc: Dict[str, int] = {}
    for r in keep:
        by_rdc[r["RDC"]] = by_rdc.get(r["RDC"], 0) + 1
    return {"rows": rows, "checks": checks, "params": p,
            "summary": {"stores_in": len(keep), "stores_out": len(rows) - len(keep), "by_reason": by_reason,
                        "by_rdc": by_rdc, "unknown_codes": unknown}}


def chk(code: str, level: str, title: str, count: int, examples: List[Any], fix: Optional[str]) -> Dict[str, Any]:
    return {"code": code, "level": level, "title": title, "count": count, "examples": examples, "fix": fix}


def preview(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts and rows — writes nothing."""
    master, has_plant = load_master()
    out = apply(params or {}, master)
    out["has_plant_master"] = has_plant
    return out


def build(params: Optional[Dict[str, Any]], user: Optional[str]) -> Dict[str, Any]:
    """Write a store-list build: one transaction, rows + header. A blocking
    check fails the build (its header is kept with the reason, no rows)."""
    S.ensure_tables()
    t0 = time.perf_counter()
    master, has_plant = load_master()
    out = apply(params or {}, master)
    blocked = [c for c in out["checks"] if c["level"] == "block"]
    with J.job_slot():
        with data_engine.begin() as conn:
            build_id = conn.execute(text(f"""
                INSERT INTO {S.q(S.BUILD)} (KIND, STATUS, SOURCE, PARAMS_JSON, SRC_JSON, CHECKS_JSON, SUMMARY_JSON,
                                            ROW_COUNT, CREATED_BY, FINISHED_AT, SECONDS, ERROR)
                OUTPUT INSERTED.BUILD_ID
                VALUES ('SCOPE', :st, :src_name, :p, :src, :c, :s, :n, :by, SYSDATETIME(), :sec, :err)"""),
                {"st": "FAILED" if blocked else "DONE", "src_name": S.STORE_VIEW, "p": J.dumps(out["params"]),
                 "src": J.dumps({"view": S.STORE_VIEW, "has_plant_master": has_plant, "master_rows": len(master)}),
                 "c": J.dumps(out["checks"]), "s": J.dumps(out["summary"]),
                 "n": out["summary"]["stores_in"], "by": user, "sec": round(time.perf_counter() - t0, 1),
                 "err": "; ".join(c["title"] for c in blocked) or None}).scalar()
            if not blocked:
                conn.execute(text(f"""
                    INSERT INTO {S.q(S.SCOPE_STORE)} (BUILD_ID, ST_CD, ST_NM, RDC, HUB, ST_STATUS, LISTING, OP_DT, ZONE, REG,
                                                       STATE, ST_TYP, STORE_TAG, STORE_SEQ, INCLUDED, EXCLUDE_REASON)
                    VALUES (:b, :ST_CD, :ST_NM, :RDC, :HUB, :ST_STATUS, :LISTING, :OP_DT, :ZONE, :REG, :STATE, :ST_TYP,
                            :STORE_TAG, :STORE_SEQ, :INCLUDED, :EXCLUDE_REASON)"""),
                    [{**r, "b": build_id, "INCLUDED": int(r["INCLUDED"])} for r in out["rows"]])
    return {"build_id": build_id, "status": "FAILED" if blocked else "DONE", **out}


def stores(build_id: int, included: Optional[bool] = None) -> List[Dict[str, Any]]:
    where = "" if included is None else f" AND INCLUDED = {1 if included else 0}"
    with data_engine.connect() as conn:
        return J.rows(conn, f"SELECT * FROM {S.q(S.SCOPE_STORE)} WHERE BUILD_ID = :b{where} "
                            "ORDER BY CASE WHEN STORE_SEQ IS NULL THEN 1 ELSE 0 END, STORE_SEQ, ST_CD", {"b": build_id})
