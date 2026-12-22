"""
BIN2BIN ALC — Overview: where the cycle stands and what needs attention.

Read only. Before the module's tables exist (first visit, before anyone
builds) it answers from the sources alone and says the tables are not created
yet — nothing here ever writes DDL.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.database.session import data_engine
from app.services import bba_jobs as J
from app.services import bba_pack_service as P
from app.services import bba_schema as S
from app.services import bba_sessions_service as SS
from app.services import bba_settings
from app.services.bba_inventory_service import source_status

KINDS = ("SCOPE", "INV", "REQ", "PACK")


def builds(kind: str = None, limit: int = 20) -> List[Dict[str, Any]]:
    with data_engine.connect() as conn:
        if not S.exists(conn, S.BUILD):
            return []
        J.heal_interrupted()
        where = "WHERE KIND = :k" if kind else ""
        out = J.rows(conn, f"""SELECT TOP ({int(limit)}) BUILD_ID, KIND, STATUS, SOURCE, SCOPE_ID, INV_ID, REQ_ID, ROW_COUNT,
                                      PROGRESS, PROGRESS_PCT, ERROR, CREATED_BY, STARTED_AT, FINISHED_AT, SECONDS
                                 FROM {S.q(S.BUILD)} {where} ORDER BY BUILD_ID DESC""", {"k": (kind or "").upper()})
    return out


def build(build_id: int) -> Dict[str, Any]:
    J.heal_interrupted()
    with data_engine.connect() as conn:
        r = J.one(conn, f"SELECT * FROM {S.q(S.BUILD)} WHERE BUILD_ID = :b", {"b": build_id})
    if not r:
        raise ValueError(f"Build {build_id} not found")
    for k in ("PARAMS_JSON", "SRC_JSON", "CHECKS_JSON", "SUMMARY_JSON"):
        r[k.replace("_JSON", "")] = J.loads(r.pop(k), [] if k == "CHECKS_JSON" else {})
    r["live_here"] = J.is_live(r["KIND"], build_id)
    return r


def cancel_build(build_id: int) -> bool:
    for kind in ("INV", "REQ"):
        c = J.control_of(kind, build_id)
        if c is not None:
            c.cancel.set()
            return True
    return False


def overview() -> Dict[str, Any]:
    with data_engine.connect() as conn:
        ready = S.exists(conn, S.BUILD) and S.exists(conn, S.SESSION)
    out: Dict[str, Any] = {"tables_ready": ready, "running": J.running() if ready else None,
                           "settings": bba_settings.get_all_safe()}
    try:
        out["source"] = source_status(out["settings"])
    except Exception as e:  # noqa: BLE001 — the overview must still answer
        out["source"] = {"error": str(e)}
    if not ready:
        out.update(current={k: None for k in KINDS}, pack=None, sessions=[], attention=[], counts=None)
        return out
    J.heal_interrupted()
    with data_engine.connect() as conn:
        cur = {}
        for k in KINDS:
            b = J.one(conn, f"""SELECT TOP 1 BUILD_ID, KIND, STATUS, SOURCE, SCOPE_ID, INV_ID, REQ_ID, ROW_COUNT, CHECKS_JSON,
                                       SUMMARY_JSON, CREATED_BY, STARTED_AT, FINISHED_AT, SECONDS,
                                       DATEDIFF(MINUTE, STARTED_AT, SYSDATETIME()) / 60.0 AS AGE_HRS
                                  FROM {S.q(S.BUILD)} WHERE KIND = :k AND STATUS = 'DONE' ORDER BY BUILD_ID DESC""", {"k": k})
            if b:
                b["CHECKS"] = J.loads(b.pop("CHECKS_JSON"), [])
                sm = J.loads(b.pop("SUMMARY_JSON"), {}) or {}
                # inventory / requirement keep their numbers under "totals"; a store list at the top
                b["TOTALS"] = (sm.get("totals") or sm) if isinstance(sm, dict) else None
            cur[k] = b
    out["current"] = cur
    out["pack"] = P.current_pack()
    out["sessions"] = SS.list_sessions(8)
    attention: List[Dict[str, Any]] = []
    src = out["source"].get("lqua") if isinstance(out.get("source"), dict) else None
    if src and src.get("sample"):
        attention.append({"level": "warn", "where": "inventory", "text": f"{out['settings']['INV_LQUA_TABLE']} holds only "
                          f"{src.get('ROWS_N', 0):,} quants — a sample pull, not the warehouse. Set up the full LQUA pull."})
    for k, where in (("INV", "inventory"), ("REQ", "requirement"), ("PACK", "validate")):
        for c in (cur.get(k) or {}).get("CHECKS", []) or []:
            if c.get("level") in ("warn", "block"):
                attention.append({"level": c["level"], "where": where, "code": c.get("code"),
                                  "text": f"{c.get('title')}" + (f" ({c['count']:,})" if c.get("count") else "")})
    if out["pack"] and out["pack"].get("stale"):
        attention.append({"level": "warn", "where": "validate",
                          "text": f"Pack {out['pack']['BUILD_ID']} is out of date: " + "; ".join(out["pack"]["stale_reasons"])})
    parked = [s for s in out["sessions"] if s["STATUS"] == "PARKED"]
    if parked:
        attention.append({"level": "note", "where": "sessions", "text": f"{len(parked)} parked session(s) to review — "
                          f"latest #{parked[0]['SESSION_ID']}"})
    out["attention"] = attention
    out["counts"] = S.table_counts()
    return out
