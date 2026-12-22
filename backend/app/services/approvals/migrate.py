"""
Approvals — once per module, its approval levels from before sets become sets + mapping rows
that approve exactly as before (engine Any one above, the approver mechanism).

CONT%-style level rules (LEVEL, NAME, GRID '*' or one grid, WHEN_RULE ALWAYS / a condition,
THRESHOLD, MOBILES, older ROLES / USERS): for each grid that has rules of its own, and then for
every other grid ('*'), the LADDER = every active rule of that grid (its own + '*'), merged by
level number and renumbered 1 … n → one set (grids with the same ladder share it). Rows, per
grid, most demanding first: each condition rule → "<grid> · <condition> → from its level"
(highest level first, so the first matching row is the highest condition that holds — as the
pool's floor was); then "<grid> · Any change → from the lowest 'Always' level". A rule naming a
role / user names, not employees, is turned into the mobiles of those users today.
"""
from __future__ import annotations

import json
import string
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.services.approvals import store
from app.services.approvals.engines import any_one_above
from app.services.approvals.people import mobile_key

AUTO = "system"


def from_rules(rules: List[Dict[str, Any]], module_name: str,
               resolve: Optional[Callable[[List[str], List[str]], List[str]]] = None
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """(sets [{KEY, NAME, LEVELS}], rows [{SCOPE, WHEN_RULE, THRESHOLD, SET (index), ENGINE, FROM_LEVEL}], notes)."""
    active = [r for r in rules if r.get("ACTIVE", True)]
    star = lambda r: str(r.get("GRID") or "*").strip() in ("*", "")  # noqa: E731
    keys = sorted({str(r["GRID"]).strip().upper() for r in active if not star(r)}) + ["*"]
    sets: List[Dict[str, Any]] = []
    sig_ix: Dict[str, int] = {}
    rows: List[Dict[str, Any]] = []
    notes: List[str] = []
    for key in keys:
        ladder = [r for r in active if star(r) or (key != "*" and str(r["GRID"]).strip().upper() == key)]
        if not ladder:
            continue
        by: Dict[int, Dict[str, Any]] = {}
        for r in sorted(ladder, key=lambda x: (int(x["LEVEL"]), x.get("ID") or 0)):
            b = by.setdefault(int(r["LEVEL"]), {"NAME": r["NAME"], "MOBILES": []})
            ms = [mobile_key(m) for m in r.get("MOBILES") or [] if mobile_key(m)]
            if (r.get("ROLES") or r.get("USERS")) and not ms and resolve:
                ms = [mobile_key(m) for m in resolve(r.get("USERS") or [], r.get("ROLES") or []) if mobile_key(m)]
                notes.append(f"level {r['LEVEL']} rule '{r['NAME']}' named "
                             + (f"role {', '.join(r['ROLES'])}" if r.get("ROLES") else f"user {', '.join(r['USERS'])}")
                             + f" — now its employees by mobile ({len(ms)})")
            b["MOBILES"] += [m for m in ms if m not in b["MOBILES"]]
        nums = sorted(by)
        new = {old: i for i, old in enumerate(nums, start=1)}
        levels = [{"LEVEL": new[o], "NAME": by[o]["NAME"], "MOBILES": list(by[o]["MOBILES"])} for o in nums]
        placed: Dict[str, int] = {}
        for lv in reversed(levels):                     # one level per person in a set: keep the highest
            lv["MOBILES"] = [m for m in lv["MOBILES"] if m not in placed]
            for m in lv["MOBILES"]:
                placed[m] = lv["LEVEL"]
        sig = json.dumps([(lv["NAME"], sorted(lv["MOBILES"])) for lv in levels])
        if sig not in sig_ix:
            sig_ix[sig] = len(sets)
            sets.append({"KEYS": [], "LEVELS": levels})
        ix = sig_ix[sig]
        sets[ix]["KEYS"].append(key)
        always = [new[int(r["LEVEL"])] for r in ladder if str(r.get("WHEN_RULE") or "ALWAYS").upper() == "ALWAYS"]
        conds = {(str(r["WHEN_RULE"]).upper(), float(r["THRESHOLD"]) if r.get("THRESHOLD") is not None else None,
                  new[int(r["LEVEL"])]) for r in ladder if str(r.get("WHEN_RULE") or "ALWAYS").upper() != "ALWAYS"}
        for w, th, lv in sorted(conds, key=lambda c: (-c[2], c[0], c[1] or 0)):
            rows.append({"SCOPE": key, "WHEN_RULE": w, "THRESHOLD": th, "SET": ix, "ENGINE": any_one_above.KEY, "FROM_LEVEL": lv})
        if always:
            rows.append({"SCOPE": key, "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "SET": ix, "ENGINE": any_one_above.KEY,
                         "FROM_LEVEL": min(always)})
    for s in sets:
        named = [k for k in s["KEYS"] if k != "*"]
        s["NAME"] = (f"{module_name} approvers" if len(sets) == 1 else
                     f"{module_name} · " + (", ".join(named) if named else "every grid")
                     + (" + other grids" if named and "*" in s["KEYS"] else ""))[:100]
    return sets, rows, list(dict.fromkeys(notes))      # a '*' rule sits in every grid's ladder: one note


def _codes(conn, n: int) -> List[str]:
    used = {c for (c,) in conn.execute(text(f"SELECT CODE FROM [{store.SET}]")).fetchall()}
    pool = list(string.ascii_uppercase) + [a + b for a in string.ascii_uppercase for b in string.ascii_uppercase]
    return [c for c in pool if c not in used][:n]


def once(conn, connector) -> int:
    """Turn the module's older set-up into sets + rows, once (no rows of it yet, never migrated).
    Returns the rows made."""
    if store.load_flows(conn, connector.KEY):
        return 0
    conn.execute(text("DECLARE @r INT; EXEC @r = sp_getapplock @Resource = 'ARS_APPROVAL_MIGRATE', @LockMode = 'Exclusive', "
                      "@LockOwner = 'Transaction', @LockTimeout = 30000"))
    done = conn.execute(text(f"SELECT 1 FROM [{store.CHANGE}] WHERE WHAT = 'MIGRATE' AND REF = :m"), {"m": connector.KEY}).first()
    if done or store.load_flows(conn, connector.KEY):
        return 0
    old = connector.legacy(conn)
    if not old or not old.get("rules"):
        return 0
    sets, rows, notes = from_rules(old["rules"], connector.NAME, old.get("resolve"))
    if not rows:
        return 0
    ids = []
    for code, s in zip(_codes(conn, len(sets)), sets):
        made = store.write_set(conn, {"CODE": code, "NAME": s["NAME"], "LEVELS": s["LEVELS"],
                                      "NOTE": f"made from the {connector.NAME} approval levels"}, AUTO, "ARS",
                               note=f"made from the {connector.NAME} approval levels", check=False)
        ids.append(made["SET_ID"])
    flow = [{"SORT": i, "SCOPE": r["SCOPE"], "WHEN_RULE": r["WHEN_RULE"], "THRESHOLD": r["THRESHOLD"],
             "SET_ID": ids[r["SET"]], "ENGINE": r["ENGINE"], "FROM_LEVEL": r["FROM_LEVEL"], "ACTIVE": True}
            for i, r in enumerate(rows, start=1)]
    store.write_flows(conn, connector, flow, AUTO, "ARS", note="made from the older approval levels", check=False)
    store.log_change(conn, "MIGRATE", connector.KEY, "SAVE", AUTO, "ARS",
                     f"{sum(1 for r in old['rules'] if r.get('ACTIVE', True))} active {connector.NAME} level rule(s) → "
                     f"{len(sets)} set(s), {len(flow)} row(s)"
                     + (" · " + "; ".join(notes) if notes else ""), old["rules"], None)
    return len(flow)
