#!/usr/bin/env python
"""
Switch a part of ARS from UTC to IST stored times — once, after its code is live
on EVERY server that writes to the database (prod .249 and any other running copy).
Rule and list: docs/obsidian/Time Standard (IST).md. Logic: app/services/ist_switch.py.

Run from backend/ (its .env picks the database):

  python scripts/043_times_ist_switch.py status STEP1           # what it would move; blockers
  python scripts/043_times_ist_switch.py apply STEP1 --yes      # convert + record the switch
  python scripts/043_times_ist_switch.py undo STEP1 --yes       # back to UTC (emergency)

Parts: STEP1 = Get Data, SAP Data Pulls, Settings › connections (SAP, Snowflake, WhatsApp).

apply, in one transaction: the part's columns +330 min, their UTC defaults (and every
_PULLED_AT / _GD_LOADED_AT default) → SYSDATETIME(), ARS_TIME_IST_SWITCH row. Every
server writes IST within 30 s. Refused while a load of the part runs; also while a
schedule is due within 5 min (add --force to override that one).
After: open Get Data › Run History and Sync Jobs — the last run's times must not move;
SSMS now shows IST in GD_JOB.LAST_RUN_AT / GD_RUN.COMPLETED_AT.
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database.session import get_data_engine  # noqa: E402
from app.services import ist_switch  # noqa: E402


def _show(p):
    st = p.get("state") or {}
    if st.get("SWITCHED_AT") and not st.get("UNDONE_AT"):
        print(f"{p['part']}: switched to IST at {st['SWITCHED_AT']} by {st['SWITCHED_BY']}")
    elif st.get("UNDONE_AT"):
        print(f"{p['part']}: switched {st['SWITCHED_AT']}, undone {st['UNDONE_AT']} by {st['UNDONE_BY']} — on UTC")
    else:
        print(f"{p['part']}: not switched — writes UTC")
    print(f"columns ({len(p['columns'])}):")
    for x in p["columns"]:
        print(f"  {x['table']}.{x['column']}: {x['rows']:,} values  {x['min']} … {x['max']}")
    print(f"defaults on a UTC clock ({len(p['defaults'])}):")
    for d in p["defaults"]:
        print(f"  {d['table']}.{d['column']}{' (load stamp)' if d.get('load_stamp') else ''}: {d['was']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("status", "apply", "undo"))
    ap.add_argument("part", choices=sorted(ist_switch.ist_time.PART_COLUMNS))
    ap.add_argument("--yes", action="store_true", help="really do it (else: show the plan only)")
    ap.add_argument("--force", action="store_true", help="ignore 'schedule due soon' (never a running load)")
    a = ap.parse_args()
    user = f"script:{getpass.getuser()}"
    eng = get_data_engine()
    if a.action == "status" or not a.yes:
        with eng.connect() as c:
            _show(ist_switch.plan(c, a.part))
            why = ist_switch.blockers(c, a.part)
        print("blockers:", "; ".join(why) if why else "none")
        if a.action != "status":
            print(f"\nNothing changed. Add --yes to {a.action}.")
        return 0
    with eng.begin() as c:
        fn = ist_switch.apply if a.action == "apply" else ist_switch.undo
        p = fn(c, a.part, user, force=a.force)
    _show(p)
    print(f"\n{a.action} done. Servers follow within {ist_switch.ist_time.SWITCH_CACHE_SEC} s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
