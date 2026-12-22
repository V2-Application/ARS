"""
BIN2BIN ALC — Step 1D: validate & freeze. Spec: blueprint §4.4.

A pack joins the CURRENT store list, bin inventory and requirement into one
immutable input. A run reads only a pack, so its inputs can never change under
it, and a session can always say exactly what it read. The pack is a row in
ARS_BBA_BUILD (KIND = PACK) carrying the three build ids; it adds no data rows.

Checks (block / warn / note / info):
    PK_CHAIN          the requirement was built for this store list and inventory
    PK_STALE          a build older than PACK_MAX_AGE_HRS, or a newer LQUA pull
    PK_GRID_MOVED     the grid changed after the requirement build (warn)
    PK_NO_DEMAND      bins whose categories no listed store asks for
    PK_RDC_NO_STORES  a bin RDC with no listed store
    PK_STORE_NO_BINS  listed stores whose RDC holds no bins
    PK_KEY_DRIFT      grid-style prefixed categories (B-M_TEES_HS) in the bins
    PK_CEILING        best case before any competition, own RDC only and any RDC
    PK_COVERAGE       per MAJ_CAT: bin units against the requirement
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_engine as E
from app.services import bba_jobs as J
from app.services import bba_schema as S
from app.services import bba_settings
from app.services.bba_inventory_service import source_status
from app.services.bba_req_service import current, grid_changed_at
from app.services.bba_scope_service import chk


def load_pack(conn, scope_id: int, inv_id: int, req_id: int) -> E.PackIn:
    """The engine's input: included stores, included bins with their articles, requirement."""
    stores = [E.StoreIn(r[0], r[2] or "", int(r[3] or 0), r[1] or "") for r in conn.execute(text(f"""
        SELECT ST_CD, ST_NM, RDC, STORE_SEQ FROM {S.q(S.SCOPE_STORE)} WHERE BUILD_ID = :s AND INCLUDED = 1
         ORDER BY STORE_SEQ"""), {"s": scope_id})]
    bins: List[E.BinIn] = []
    cur: Optional[E.BinIn] = None
    for b, rdc, art, mc, sz, q in conn.execute(text(f"""
            SELECT b.BIN, b.BIN_RDC, s.ART, s.MAJ_CAT, s.SZ, s.QTY
              FROM {S.q(S.BIN)} b JOIN {S.q(S.BIN_STOCK)} s ON s.BUILD_ID = b.BUILD_ID AND s.BIN = b.BIN
             WHERE b.BUILD_ID = :i AND b.INCLUDED = 1
             ORDER BY b.BIN, s.ART"""), {"i": inv_id}):
        if cur is None or cur.bin != b:
            cur = E.BinIn(b, rdc, [])
            bins.append(cur)
        cur.rows.append(E.RowIn(art, mc, sz, int(q or 0)))
    req_mj = {(r[0], r[1]): int(r[2]) for r in conn.execute(text(
        f"SELECT ST_CD, MAJ_CAT, REQ_MJ FROM {S.q(S.REQ_MJ)} WHERE BUILD_ID = :r"), {"r": req_id})}
    req_sz = {(r[0], r[1], r[2]): int(r[3]) for r in conn.execute(text(
        f"SELECT ST_CD, MAJ_CAT, SZ, REQ_SZ FROM {S.q(S.REQ_SZ)} WHERE BUILD_ID = :r"), {"r": req_id})}
    return E.PackIn(stores=stores, bins=bins, req_mj=req_mj, req_sz=req_sz)


def _age_hrs(conn, at: Any) -> Optional[float]:
    if not at:
        return None
    v = conn.execute(text("SELECT DATEDIFF(MINUTE, :p, SYSDATETIME()) / 60.0"), {"p": at}).scalar()
    return float(v) if v is not None else None


def _assess(conn, settings: Dict[str, Any], sc: Dict[str, Any], inv: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    """The checks and the numbers of a candidate pack (read only)."""
    checks: List[Dict[str, Any]] = []
    s_id, i_id, r_id = sc["BUILD_ID"], inv["BUILD_ID"], req["BUILD_ID"]
    if req.get("SCOPE_ID") != s_id or req.get("INV_ID") != i_id:
        checks.append(chk("PK_CHAIN", "block", f"The requirement #{r_id} was built for store list #{req.get('SCOPE_ID')} "
                          f"and inventory #{req.get('INV_ID')}, not the current #{s_id} / #{i_id}", 1, [],
                          "Build the requirement (C) again."))
    lim = float(settings["PACK_MAX_AGE_HRS"])
    for name, b in (("Store list", sc), ("Bin inventory", inv), ("Requirement", req)):
        age = _age_hrs(conn, b["STARTED_AT"])
        if age is not None and age > lim:
            checks.append(chk("PK_STALE", "block", f"{name} #{b['BUILD_ID']} is {age:.1f} h old (limit {lim:g} h)", 1, [],
                              "Build it again (Prepare all does every step)."))
    src = J.loads(inv.get("SRC_JSON"), {}) or {}
    if inv.get("SOURCE") == "SAP_LQUA" and src.get("pulled_at"):
        live = (source_status(settings).get("lqua") or {}).get("PULLED_AT")
        if live and str(live) > str(src["pulled_at"]):
            checks.append(chk("PK_STALE", "block", f"A newer LQUA pull ({live}) arrived after inventory #{i_id} "
                              f"({src['pulled_at']}) — bins may have moved", 1, [], "Build the bin inventory (B) again."))
    rsrc = J.loads(req.get("SRC_JSON"), {}) or {}
    g_now = grid_changed_at(conn)
    if rsrc.get("grid_changed_at") and g_now and str(g_now) > str(rsrc["grid_changed_at"]):
        checks.append(chk("PK_GRID_MOVED", "warn", f"The grid changed ({g_now}) after requirement #{r_id} was built", 1, [],
                          "Build the requirement again for the latest store stock."))
    nd = J.one(conn, f"""
        SELECT COUNT(*) AS BINS, SUM(CAST(b.QTY AS BIGINT)) AS UNITS FROM {S.q(S.BIN)} b
         WHERE b.BUILD_ID = :i AND b.INCLUDED = 1 AND NOT EXISTS (
               SELECT 1 FROM {S.q(S.BIN_STOCK)} s JOIN {S.q(S.REQ_MJ)} r ON r.BUILD_ID = :r AND r.MAJ_CAT = s.MAJ_CAT
                WHERE s.BUILD_ID = :i AND s.BIN = b.BIN AND r.REQ_MJ > 0)""", {"i": i_id, "r": r_id})
    if nd and nd["BINS"]:
        checks.append(chk("PK_NO_DEMAND", "warn", "Bins whose categories no listed store asks for — they cannot move",
                          nd["BINS"], [f"{nd['UNITS'] or 0:,.0f} units"], None))
    rdc_no = J.rows(conn, f"""
        SELECT b.BIN_RDC, COUNT(*) AS BINS FROM {S.q(S.BIN)} b WHERE b.BUILD_ID = :i AND b.INCLUDED = 1
           AND NOT EXISTS (SELECT 1 FROM {S.q(S.SCOPE_STORE)} t WHERE t.BUILD_ID = :s AND t.INCLUDED = 1 AND t.RDC = b.BIN_RDC)
         GROUP BY b.BIN_RDC""", {"i": i_id, "s": s_id})
    if rdc_no:
        checks.append(chk("PK_RDC_NO_STORES", "warn", "Bin warehouses with no listed store — under 'Own RDC only' their bins "
                          "cannot move", sum(r["BINS"] for r in rdc_no), [f"{r['BIN_RDC']}: {r['BINS']} bins" for r in rdc_no], None))
    st_no = J.one(conn, f"""
        SELECT COUNT(*) AS N FROM {S.q(S.SCOPE_STORE)} t WHERE t.BUILD_ID = :s AND t.INCLUDED = 1
           AND NOT EXISTS (SELECT 1 FROM {S.q(S.BIN)} b WHERE b.BUILD_ID = :i AND b.INCLUDED = 1 AND b.BIN_RDC = t.RDC)""",
        {"i": i_id, "s": s_id})
    if st_no and st_no["N"]:
        checks.append(chk("PK_STORE_NO_BINS", "note", "Listed stores whose own RDC holds no bins", st_no["N"], [], None))
    drift = [r["MAJ_CAT"] for r in J.rows(conn, f"""SELECT DISTINCT TOP 30 s.MAJ_CAT FROM {S.q(S.BIN_STOCK)} s
                                                    WHERE s.BUILD_ID = :i AND s.MAJ_CAT LIKE '[A-Z]-%'""", {"i": i_id})]
    if drift:
        checks.append(chk("PK_KEY_DRIFT", "warn", "Grid-style prefixed categories in the bins (B-M_TEES_HS) — matched as "
                          "spelled, never merged with the unprefixed form", len(drift), drift, None))
    coverage = J.rows(conn, f"""
        SELECT TOP 60 x.MAJ_CAT, x.BINS, x.UNITS, ISNULL(r.REQ_MJ, 0) AS REQ_MJ, ISNULL(r.STORES, 0) AS STORES FROM (
            SELECT s.MAJ_CAT, COUNT(DISTINCT s.BIN) AS BINS, SUM(CAST(s.QTY AS BIGINT)) AS UNITS
              FROM {S.q(S.BIN_STOCK)} s JOIN {S.q(S.BIN)} b ON b.BUILD_ID = s.BUILD_ID AND b.BIN = s.BIN
             WHERE s.BUILD_ID = :i AND b.INCLUDED = 1 GROUP BY s.MAJ_CAT) x
        LEFT JOIN (SELECT MAJ_CAT, SUM(CAST(REQ_MJ AS BIGINT)) AS REQ_MJ, COUNT(*) AS STORES FROM {S.q(S.REQ_MJ)}
                    WHERE BUILD_ID = :r GROUP BY MAJ_CAT) r ON r.MAJ_CAT = x.MAJ_CAT
         ORDER BY x.UNITS DESC""", {"i": i_id, "r": r_id})
    t0 = time.perf_counter()
    pack = load_pack(conn, s_id, i_id, r_id)
    prep = E.Prepared(pack)
    ceiling = {rule: E.ceiling(prep, settings, rule, levels=(95, 90, 85, 80, 75, 70, 65, 60, 50)) for rule in ("SAME", "ANY")}
    totals = {"stores": prep.S, "bins": prep.B, "units": int(prep.tot.sum()), "req_mj": int(prep.req_mj0.sum()),
              "req_sz": int(prep.req_sz0.sum()), "keys_mj": len(prep.kmj), "keys_sz": len(prep.ksz),
              "ceiling_seconds": round(time.perf_counter() - t0, 1)}
    if not prep.B or not prep.S:
        checks.append(chk("PK_EMPTY", "block", "The pack has no bins or no stores", 0, [], "Rebuild the inputs."))
    return {"checks": checks, "totals": totals, "ceiling": ceiling, "coverage": coverage}


def candidate() -> Dict[str, Any]:
    """What a freeze would take, and its checks — read only (the Validate tab)."""
    settings = bba_settings.get_all_safe()
    with data_engine.connect() as conn:
        sc, inv, req = current("SCOPE", conn), current("INV", conn), current("REQ", conn)
        missing = [n for n, b in (("store list (A)", sc), ("bin inventory (B)", inv), ("requirement (C)", req)) if not b]
        if missing:
            return {"ready": False, "missing": missing, "checks": [], "builds": {"scope": sc, "inv": inv, "req": req}}
        out = _assess(conn, settings, sc, inv, req)
    out.update(ready=not any(c["level"] == "block" for c in out["checks"]), missing=[],
               builds={"scope": _brief(sc), "inv": _brief(inv), "req": _brief(req)})
    return out


def _brief(b: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not b:
        return None
    return {k: b.get(k) for k in ("BUILD_ID", "KIND", "STATUS", "SOURCE", "SCOPE_ID", "INV_ID", "REQ_ID", "ROW_COUNT",
                                   "CREATED_BY", "STARTED_AT", "FINISHED_AT", "SECONDS")}


def freeze(user: Optional[str]) -> Dict[str, Any]:
    """Validate first, then create: a pack row DONE (or FAILED with the reasons)."""
    S.ensure_tables()
    settings = bba_settings.get_all()
    t0 = time.perf_counter()
    with J.job_slot():
        with data_engine.connect() as conn:
            sc, inv, req = current("SCOPE", conn), current("INV", conn), current("REQ", conn)
            if not (sc and inv and req):
                raise ValueError("Build the store list (A), bin inventory (B) and requirement (C) first.")
            out = _assess(conn, settings, sc, inv, req)
        blocked = [c for c in out["checks"] if c["level"] == "block"]
        with data_engine.begin() as conn:
            pack_id = conn.execute(text(f"""
                INSERT INTO {S.q(S.BUILD)} (KIND, STATUS, SOURCE, SCOPE_ID, INV_ID, REQ_ID, CHECKS_JSON, SUMMARY_JSON, ROW_COUNT,
                                            CREATED_BY, FINISHED_AT, SECONDS, ERROR, PROGRESS, PROGRESS_PCT)
                OUTPUT INSERTED.BUILD_ID
                VALUES ('PACK', :st, NULL, :s, :i, :r, :c, :sm, :n, :by, SYSDATETIME(), :sec, :err, :pg, 100)"""),
                {"st": "FAILED" if blocked else "DONE", "s": sc["BUILD_ID"], "i": inv["BUILD_ID"], "r": req["BUILD_ID"],
                 "c": J.dumps(out["checks"]), "sm": J.dumps({k: out[k] for k in ("totals", "ceiling", "coverage")}),
                 "n": out["totals"]["bins"], "by": user, "sec": round(time.perf_counter() - t0, 1),
                 "err": "; ".join(c["title"] for c in blocked) or None,
                 "pg": "Blocked by a check" if blocked else "Frozen"}).scalar()
    return {"pack_id": pack_id, "status": "FAILED" if blocked else "DONE", **out}


def get(pack_id: int) -> Dict[str, Any]:
    with data_engine.connect() as conn:
        p = J.one(conn, f"SELECT * FROM {S.q(S.BUILD)} WHERE BUILD_ID = :p AND KIND = 'PACK'", {"p": pack_id})
        if not p:
            raise ValueError(f"Pack {pack_id} not found")
        return _decorate(conn, p)


def current_pack() -> Optional[Dict[str, Any]]:
    """The latest frozen pack, and whether newer inputs made it stale."""
    with data_engine.connect() as conn:
        if not S.exists(conn, S.BUILD):
            return None
        p = current("PACK", conn)
        return _decorate(conn, p) if p else None


def _decorate(conn, p: Dict[str, Any]) -> Dict[str, Any]:
    newer = J.rows(conn, f"""
        SELECT KIND, MAX(BUILD_ID) AS BUILD_ID FROM {S.q(S.BUILD)} WHERE STATUS = 'DONE' AND KIND IN ('SCOPE', 'INV', 'REQ')
         GROUP BY KIND""")
    latest = {r["KIND"]: r["BUILD_ID"] for r in newer}
    reasons = []
    for kind, col, word in (("SCOPE", "SCOPE_ID", "store list"), ("INV", "INV_ID", "bin inventory"), ("REQ", "REQ_ID", "requirement")):
        if latest.get(kind) and p.get(col) and latest[kind] > p[col]:
            reasons.append(f"a newer {word} (#{latest[kind]}) was built")
    settings = bba_settings.get_all_safe()
    age = _age_hrs(conn, p.get("STARTED_AT"))
    if age is not None and age > float(settings["PACK_MAX_AGE_HRS"]):
        reasons.append(f"it is {age:.1f} h old")
    out = dict(p)
    out["CHECKS"] = J.loads(p.get("CHECKS_JSON"), [])
    out["SUMMARY"] = J.loads(p.get("SUMMARY_JSON"), {})
    out.pop("CHECKS_JSON", None)
    out.pop("SUMMARY_JSON", None)
    out["stale"] = bool(reasons) or p.get("STATUS") != "DONE"
    out["stale_reasons"] = reasons
    out["age_hrs"] = age
    return out
