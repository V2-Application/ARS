"""
Proof that 1SZ ALC is unchanged by BIN2BIN ALC's reuse of its requirement SQL.

sz1_base_service.req_sql gained two optional parameters (stores_body,
combo_body) so BIN2BIN can run the same Step 2 SQL for its own store list and
the MAJ_CAT + SZ pairs its bins hold. With the defaults, the generated SQL must
be byte-identical to the version before the change, for every share rule.

Reads the old module text from git (HEAD, or the ref given), builds req_sql
from both, compares. Needs no database connection beyond importing the app.

    cd backend
    python scripts/bba_req_sql_parity.py [git-ref]
"""
from __future__ import annotations

import os
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from app.services import sz1_base_service as new  # noqa: E402

ref = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
src = subprocess.check_output(["git", "-C", HERE, "show", f"{ref}:backend/app/services/sz1_base_service.py"], text=True,
                              encoding="utf-8")
old = types.ModuleType("sz1_base_service_old")
old.__file__ = new.__file__
exec(compile(src, "sz1_base_service_old.py", "exec"), old.__dict__)

finals = ["SELECT * FROM grid", "SELECT COUNT(*) FROM grid WHERE MJ_SZ_SRT > 0"]
bad = 0
for rule in new.SHARE_RULES:
    for final in finals:
        a, b = old.req_sql(final, rule), new.req_sql(final, rule)
        same = a == b
        bad += not same
        print(f"{rule:7s} {final[:40]:42s} {'IDENTICAL' if same else 'DIFFERENT'} ({len(a)} vs {len(b)} chars)")
print("PASS — 1SZ req_sql unchanged" if not bad else f"FAIL — {bad} difference(s)")
sys.exit(1 if bad else 0)
