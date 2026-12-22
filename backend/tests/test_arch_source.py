"""
Back-dated MSA / Grid Builder runs from the Get Data archive — SUPER_ADMIN only.

No database: the archive date is checked strictly, the MSA view is rebuilt over the
archive copy (the real VW_ET_MSA_STK_WITH_MASTER v2 text), only SUPER_ADMIN may ask
for a back date (every route answers 403 before any work for anyone else), a normal
run never changes (MSAService without arch_date reads the view; the grid reads live
ET_STORE_STOCK unless the run put _arch_date on the grid).
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.services import arch_source as a  # noqa: E402

# VW_ET_MSA_STK_WITH_MASTER as it is on HOPC866 since 2026-11-16 (v2)
VIEW_V2 = """/* VW_ET_MSA_STK_WITH_MASTER — v2 (2026-11-16): AVG_DENSITY removed, because VW_MASTER_PRODUCT v2 no
   longer has it. MSA reads this view; its output tables (ARS_MSA_TOTAL / GEN_ART / VAR_ART) keep their
   AVG_DENSITY column. Old: backup\\VW_ET_MSA_STK_WITH_MASTER_before_2026-11-16.sql */
CREATE   VIEW [dbo].[VW_ET_MSA_STK_WITH_MASTER]
AS
SELECT
    stk.DATE AS DATE,
    stk.WERKS AS ST_CD,
    stk.SLOC AS SLOC,
    stk.STK_Q AS STK_Q,
    mas.ARTICLE_NUMBER,
    mas.GEN_ART_NUMBER,
    mas.SEG,
    mas.MAJ_CAT,
    mas.RNG_SEG
FROM dbo.ET_MSA_STK AS stk
LEFT JOIN dbo.VW_MASTER_PRODUCT AS mas
    ON TRY_CAST(stk.MATNR AS BIGINT) = mas.ARTICLE_NUMBER;
"""
COPY = "(SELECT [DATE], [WERKS] FROM dbo.[ET_MSA_STK__ARCH] WITH (NOLOCK) WHERE [_GD_SNAP_DATE] = '2026-12-05')"


# ── the date ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("v", [None, "", "  ", "LIVE", "live"])
def test_empty_or_live_is_live(v):
    assert a.snap(v) is None


def test_a_good_date_is_kept():
    assert a.snap("2026-12-05") == "2026-12-05"
    assert a.snap(" 2026-12-05 ") == "2026-12-05"


@pytest.mark.parametrize("v", ["2026-13-01", "2026-12-5", "05-12-2026", "2026-12-05'; DROP TABLE x--",
                               "2026-12-05T00:00", "abc"])
def test_anything_else_is_refused(v):
    with pytest.raises(HTTPException) as e:
        a.snap(v)
    assert e.value.status_code == 400


def test_label_and_day_text():
    assert a.day_text("2026-12-05") == "05-Dec-2026"
    assert a.label({"ET_MSA_STK": "2026-12-05"}) == "ET_MSA_STK from archive copy 05-Dec-2026"


# ── who may ──────────────────────────────────────────────────────────────────
def test_only_super_admin():
    assert a.is_super_admin(SimpleNamespace(role_codes=["SUPER_ADMIN"]))
    assert not a.is_super_admin(SimpleNamespace(role_codes=["ADMIN"]))
    assert not a.is_super_admin(SimpleNamespace(role_codes=[]))
    assert not a.is_super_admin(SimpleNamespace())
    with pytest.raises(HTTPException) as e:
        a.require_super_admin(SimpleNamespace(role_codes=["ADMIN", "ALLOCATOR"]))
    assert e.value.status_code == 403 and "Super Admin only" in e.value.detail
    a.require_super_admin(SimpleNamespace(role_codes=["SUPER_ADMIN"]))      # no error


# ── the MSA view over the archive copy ───────────────────────────────────────
@pytest.mark.parametrize("sql", ["FROM dbo.ET_MSA_STK AS stk", "FROM [dbo].[ET_MSA_STK] stk",
                                 "FROM ET_MSA_STK stk", "FROM dbo . ET_MSA_STK AS stk"])
def test_swap_names_the_table_any_way(sql):
    out = a.swap_table(sql, "ET_MSA_STK", "(X)")
    assert out.startswith("FROM (X)") and out.endswith("stk")


@pytest.mark.parametrize("sql", ["FROM VW_ET_MSA_STK_WITH_MASTER v", "FROM dbo.ET_MSA_STK__ARCH a",
                                 "SELECT 1", "FROM dbo.ET_MSA_STK_OLD o"])
def test_other_names_are_not_the_table(sql):
    with pytest.raises(ValueError):
        a.swap_table(sql, "ET_MSA_STK", "(X)")


def test_a_view_reading_the_table_twice_is_refused():
    with pytest.raises(ValueError):
        a.swap_table("FROM ET_MSA_STK a JOIN dbo.ET_MSA_STK b ON 1=1", "ET_MSA_STK", "(X)")


def test_view_over_copy_keeps_the_view_and_swaps_only_the_stock():
    out = a.view_over_copy(VIEW_V2, "ET_MSA_STK", COPY, "MSA_SRC")
    assert out.startswith("(SELECT") and out.endswith(") AS MSA_SRC")
    assert f"FROM {COPY} AS stk" in out
    assert "LEFT JOIN dbo.VW_MASTER_PRODUCT AS mas" in out            # same join to the master
    assert "stk.WERKS AS ST_CD" in out and "mas.RNG_SEG" in out       # same columns
    assert "CREATE" not in out and ";" not in out and "/*" not in out
    assert "dbo.ET_MSA_STK AS" not in out


def test_view_text_that_is_not_a_view_is_refused():
    with pytest.raises(ValueError):
        a.view_over_copy("SELECT 1", "ET_MSA_STK", COPY, "S")


# ── a normal run never changes ───────────────────────────────────────────────
def test_msa_service_without_a_back_date_reads_the_view():
    from app.services.msa_service import MSAService
    s = MSAService(None)
    assert s.main_table == "VW_ET_MSA_STK_WITH_MASTER" and s.arch_date is None
    assert MSAService(None, arch_date="").main_table == "VW_ET_MSA_STK_WITH_MASTER"


def test_msa_service_with_a_back_date_reads_the_copy(monkeypatch):
    from app.services import msa_service
    seen = {}
    monkeypatch.setattr(a, "msa_source_sql", lambda db, d: seen.setdefault("d", d) and "(COPY) AS MSA_SRC")
    s = msa_service.MSAService(None, arch_date="2026-12-05")
    assert s.arch_date == "2026-12-05" and s.main_table == "(COPY) AS MSA_SRC" and seen["d"] == "2026-12-05"


def test_grid_reads_live_store_stock_unless_the_run_says_otherwise():
    """The two ET_STORE_STOCK reads of a grid build go through one stk_from: live by
    default, the archive copy only when the run put _arch_date on the grid."""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "app", "api", "v1", "endpoints", "grid_builder.py")
    src = open(p, encoding="utf-8").read()
    assert src.count('stk_from = "dbo.ET_STORE_STOCK STK WITH (NOLOCK)"') == 1
    assert src.count("FROM {stk_from}") == 2
    assert "FROM dbo.ET_STORE_STOCK STK" not in src.replace('"dbo.ET_STORE_STOCK STK WITH (NOLOCK)"', "")
    assert 'arch_date = grid.get("_arch_date")' in src


# ── the API: SUPER_ADMIN only, refused before any work ───────────────────────
def _client(roles):
    from app.api.v1.endpoints import grid_builder, msa_stock
    from app.database.session import get_data_db, get_db
    from app.security.access_registry import code_for
    from app.security.dependencies import get_current_user, get_rls_context

    user = SimpleNamespace(username="tester", role_codes=list(roles), email=None,
                           permissions={code_for("MSA", "RUN"), code_for("GRID_BUILDER", "RUN")})
    app = FastAPI()
    app.include_router(msa_stock.router, prefix="/api/v1")
    app.include_router(grid_builder.router, prefix="/api/v1")

    def no_db():
        raise AssertionError("a refused back-dated call must not open the database")
        yield  # pragma: no cover

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_rls_context] = lambda: SimpleNamespace(has_category_restrictions=False)
    app.dependency_overrides[get_data_db] = lambda: None
    app.dependency_overrides[get_db] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


CALLS = [
    ("get", "/api/v1/msa/arch-copies", None),
    ("get", "/api/v1/msa/columns?arch_date=2026-12-05", None),
    ("get", "/api/v1/msa/distinct?column=SLOC&arch_date=2026-12-05", None),
    ("post", "/api/v1/msa/filter", {"date": "2026-12-04", "filters": {}, "arch_date": "2026-12-05"}),
    ("post", "/api/v1/msa/calculate", {"slocs": ["V01"], "date": "2026-12-04", "arch_date": "2026-12-05"}),
    ("post", "/api/v1/msa/save", {"msa": [], "arch_date": "2026-12-05"}),
    ("get", "/api/v1/grid-builder/arch-copies", None),
    ("post", "/api/v1/grid-builder/grids/1/run?arch_date=2026-12-05", None),
    ("post", "/api/v1/grid-builder/run-all?arch_date=2026-12-05", None),
]


@pytest.mark.parametrize("roles", [["ADMIN"], ["ALLOCATOR"], []])
@pytest.mark.parametrize("method,url,body", CALLS)
def test_back_dated_is_refused_for_everyone_but_super_admin(roles, method, url, body, monkeypatch):
    from app.api.v1.endpoints import grid_builder
    monkeypatch.setattr(grid_builder, "get_data_engine",
                        lambda: (_ for _ in ()).throw(AssertionError("no DB before the access check")))
    c = _client(roles)
    r = getattr(c, method)(url, **({"json": body} if body is not None else {}))
    assert r.status_code == 403, (url, r.status_code, r.text)
    assert "Super Admin only" in r.json().get("detail", "")


def test_a_bad_back_date_is_400_not_a_run(monkeypatch):
    from app.api.v1.endpoints import grid_builder
    monkeypatch.setattr(grid_builder, "get_data_engine",
                        lambda: (_ for _ in ()).throw(AssertionError("no DB for a bad date")))
    c = _client(["SUPER_ADMIN"])
    assert c.post("/api/v1/grid-builder/run-all?arch_date=2026-12-5").status_code == 400
    assert c.post("/api/v1/grid-builder/grids/1/run?arch_date=x").status_code == 400
    assert c.post("/api/v1/msa/calculate", json={"slocs": ["V01"], "arch_date": "2026-99-01"}).status_code == 400
