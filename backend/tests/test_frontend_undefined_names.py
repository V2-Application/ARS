"""Every name the frontend uses is declared somewhere in scope (an import, a const, a prop …).

A missing declaration still builds and only throws "x is not defined" when that code runs —
2026-11-06 UPC Store Tracking's popup tables used `canExport` without declaring it and the
whole page fell to "Page Error". The check itself is frontend/scripts/check-undef.cjs
(Babel scope analysis); this test runs it when node and the frontend's node_modules exist."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "frontend"
SCRIPT = FE / "scripts" / "check-undef.cjs"


def test_frontend_has_no_undeclared_names():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    if not (FE / "node_modules" / "@babel" / "traverse").exists():
        pytest.skip("frontend node_modules (@babel/traverse) not installed")
    r = subprocess.run([node, str(SCRIPT)], cwd=FE, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, "undeclared names in the frontend:\n" + (r.stderr or r.stdout)
