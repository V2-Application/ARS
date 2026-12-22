"""
Approvals — routing a change: which mapping row, which set, which engine, who approves.

route() is called by a module when its maker submits (and by Settings › Approvals › Test):
  1. ADMIN / SUPER_ADMIN → written at once ("an admin").
  2. The module's first active row (by SORT) whose SCOPE and condition hold for the change's
     FACTS decides; none set up / none matching → refused with what to do.
  3. Engine No approval → written at once, the note names the row.
  4. The maker sits at the TOP level of the row's set → written at once if they can approve all
     of it ("the top-level approver (level N)" — the module tells the admins), else refused.
  5. FLOOR = the row's start level, raised above the maker's own level in the set; the engine
     builds the entries from the set's levels FLOOR … top (each tagged with set, engine, row).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.services.approvals import engines, store
from app.services.approvals.people import is_admin, mobile_key


def match(rows: List[Dict[str, Any]], facts: Dict[str, Any], connector) -> Optional[Dict[str, Any]]:
    """The first active row whose scope and condition hold. A change sits in one SCOPE (CONT% Plan: its
    grid) or several (SCOPES — Grid Hierarchy: the columns it changes); a row's scope holds when the
    change touches it."""
    scopes = {str(s).upper() for s in (facts.get("SCOPES") or [facts.get("SCOPE") or ""])}
    for r in sorted(rows, key=lambda x: (x["SORT"], x.get("FLOW_ID") or 0)):
        if not r.get("ACTIVE", True):
            continue
        if str(r.get("SCOPE") or "*") not in ("*", "") and str(r["SCOPE"]).upper() not in scopes:
            continue
        if connector.holds(r.get("WHEN_RULE"), r.get("THRESHOLD"), facts):
            return r
    return None


def row_text(connector, row: Dict[str, Any]) -> str:
    return f"{connector.NAME} row {row['SORT']} ({connector.when_text(row)})"


def route(conn, connector, facts: Dict[str, Any], items: Iterable[Any], maker: str = "", maker_mobile: str = "",
          roles: Iterable[str] = ()) -> Dict[str, Any]:
    """{DIRECT: who, NOTE?, ROW?, SET?} for a change written at once, else {ENTRIES, ROW, SET}."""
    if is_admin(roles):
        return {"DIRECT": "an admin"}
    store.ready(conn, connector)
    rows = store.load_flows(conn, connector.KEY, active_only=True)
    if not rows:
        raise ValueError(f"Approval is not set up for {connector.NAME} — an admin adds an approval set and an "
                         f"'Any change' row in Settings › Approvals.")
    row = match(rows, facts, connector)
    if not row:
        raise ValueError(f"No approval row of {connector.NAME} matches this change — an admin adds an 'Any change' row "
                         f"in Settings › Approvals.")
    where = row_text(connector, row)
    if row["ENGINE"] == engines.NO_APPROVAL:
        return {"DIRECT": "no approval rule", "NOTE": f"no approval needed — Settings › Approvals: {where}", "ROW": row}
    s = store.get_set(conn, row["SET_ID"])
    if not s or not s["ACTIVE"] or not s["LEVELS"]:
        raise ValueError(f"{where} names an approval set that is gone or inactive — fix the row in Settings › Approvals.")
    items = list(items)
    top = s["LEVELS"][-1]["LEVEL"]
    key = mobile_key(maker_mobile)
    mine = [lv["LEVEL"] for lv in s["LEVELS"] if key and key in (lv.get("MOBILES") or [])]
    if mine and max(mine) == top:
        why = connector.why_not(connector.person(maker, maker_mobile), items, whole=True)
        if why:
            raise ValueError(f"You approve level {top}, the top level of set {s['CODE']} ({s['NAME']}), so a change of yours "
                             f"is written without approval — but {why}. Ask an admin to make it, or fix the right / data scope.")
        return {"DIRECT": f"the top-level approver (level {top})", "ROW": row, "SET": s}
    floor, why = int(row.get("FROM_LEVEL") or 1), []
    if floor > 1:
        why.append(f"the rule asks for level {floor} or above")
    if mine and max(mine) + 1 > floor:
        floor = max(mine) + 1
        why.append(f"the maker approves level {max(mine)}")
    pool = [lv for lv in s["LEVELS"] if lv["LEVEL"] >= floor]
    if not pool:
        raise ValueError(f"Set {s['CODE']} ({s['NAME']}) has no level at or above level {floor} — add a higher level in "
                         f"Settings › Approvals.")
    eng = engines.ENGINES[row["ENGINE"]]
    entries = eng.build(pool, floor, top, why, engines.Ctx(connector, items, maker, maker_mobile), s)
    tag = {"ENGINE": eng.KEY, "ENGINE_NAME": eng.NAME, "SET_ID": s["SET_ID"], "SET_CODE": s["CODE"], "SET_NAME": s["NAME"],
           "FLOW_ID": row.get("FLOW_ID"), "ROW": row["SORT"], "RULE": connector.when_text(row)}
    for e in entries:
        e.update(tag)
    return {"ENTRIES": entries, "ROW": row, "SET": s}


def explain(conn, connector, facts: Dict[str, Any], maker_mobile: str = "") -> Dict[str, Any]:
    """Settings › Approvals › Test: what would happen to a made-up change by this maker (data scope
    not judged — no real items). {ROW, SET, ENGINE, DIRECT | WAITING, APPROVERS} or {ERROR}."""
    p = connector.person("", maker_mobile) if maker_mobile else None
    roles = (p or {}).get("ROLES") or []
    try:
        rt = route(conn, connector, facts, [], (p or {}).get("USERNAME", ""), maker_mobile, roles)
    except ValueError as e:
        return {"ERROR": str(e)}
    row = rt.get("ROW")
    out = {"ROW": row["SORT"] if row else None, "RULE": row_text(connector, row) if row else None,
           "SET": f"{rt['SET']['CODE']} · {rt['SET']['NAME']}" if rt.get("SET") else None,
           "ENGINE": engines.ENGINES[row["ENGINE"]].NAME if row else None, "MAKER": connector.label(p) if p else None}
    if rt.get("DIRECT"):
        out["DIRECT"] = rt.get("NOTE") or f"written at once — made by {rt['DIRECT']}"
        if str(rt["DIRECT"]).startswith("the top-level approver"):
            out["DIRECT"] += "; every admin gets a mail and a bell item"
        return out
    first = rt["ENTRIES"][0]
    out["WAITING"] = engines.waiting(first) if len(rt["ENTRIES"]) == 1 else \
        " → then ".join(engines.waiting(e) for e in rt["ENTRIES"])
    out["WHY"] = first.get("WHY") or []
    out["APPROVERS"] = [{"LABEL": a["LABEL"], "LEVEL": a["LEVEL"], "LEVEL_NAME": a.get("LEVEL_NAME")}
                        for e in rt["ENTRIES"] for a in e.get("APPROVERS") or []]
    return out
