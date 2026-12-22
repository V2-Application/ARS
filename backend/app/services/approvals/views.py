"""
Approvals — a module's rows as its own page shows them, read-only ("Who approves" on CONT% Plan and
Grid Hierarchy; they are edited in Settings › Approvals): in order, each with its condition in words,
the engine and its set's levels with the people as Name (mobile).
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.services.approvals import engines, store
from app.services.approvals.people import label


def module_rows(conn, connector) -> List[Dict[str, Any]]:
    rows = store.load_flows(conn, connector.KEY)
    sets = {s["SET_ID"]: s for s in store.load_sets(conn, [r["SET_ID"] for r in rows])}
    found = connector.people({m for s in sets.values() for lv in s["LEVELS"] for m in lv["MOBILES"]})
    out = []
    for r in rows:
        s = sets.get(r["SET_ID"])
        out.append({"SORT": r["SORT"], "ACTIVE": r["ACTIVE"], "WHEN_TEXT": connector.when_text(r), "FROM_LEVEL": r["FROM_LEVEL"],
                    "ENGINE": r["ENGINE"],
                    "ENGINE_NAME": engines.ENGINES[r["ENGINE"]].NAME if r["ENGINE"] in engines.ENGINES else r["ENGINE"],
                    "SET_CODE": s["CODE"] if s else None, "SET_NAME": s["NAME"] if s else None,
                    "LEVELS": [{"LEVEL": lv["LEVEL"], "NAME": lv["NAME"],
                                "PEOPLE": [label(found.get(m), m) if found.get(m) else f"unknown ({m})" for m in lv["MOBILES"]]}
                               for lv in (s["LEVELS"] if s else [])]})
    return out
