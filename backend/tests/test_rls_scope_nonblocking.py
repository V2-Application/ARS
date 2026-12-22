"""The store / product master read behind every data scope must never hold the server.

12 Nov 2026: a load truncating MASTER_ART_BROADER_MENU (under vw_master_product) waited ~35 min
for a schema lock; the scope's master reload queued behind it inside an async dependency and
the whole backend stopped answering (login included). Now the dependencies are sync (thread
pool), the reload waits at most _LOCK_WAIT_MS, one request reloads while the rest keep the old
list, and a failed reload keeps the old list for _RETRY_AFTER."""
import inspect
import os
import threading
import time

import pytest

from app.services import rls_scope as rs

OLD = [{"SEG": "APP", "DIV": "MENS", "SUB_DIV": "M-TOP", "MAJ_CAT": "M_TEES"}]
NEW = OLD + [{"SEG": "GM", "DIV": "HF", "SUB_DIV": "BTH", "MAJ_CAT": "HF_TOWEL"}]


def _expire(dim="PRODUCT", rows=OLD):
    rs.set_master_rows(dim, rows)
    with rs._lock:
        rs._cache[dim] = (time.time() - rs._TTL - 1, rows)


@pytest.fixture(autouse=True)
def clean():
    for d in rs._MASTER_SQL:
        rs._cache.pop(d, None)
        rs._failed_at.pop(d, None)
    yield
    for d in rs._MASTER_SQL:
        rs._cache.pop(d, None)
        rs._failed_at.pop(d, None)


def test_scope_dependencies_run_in_the_thread_pool():
    from app.security import dependencies as deps
    assert not inspect.iscoroutinefunction(deps.get_data_scope)
    assert not inspect.iscoroutinefunction(deps.get_rls_context)


def test_old_list_while_another_request_reloads(monkeypatch):
    _expire()
    monkeypatch.setattr(rs, "_read_master", lambda *a, **k: pytest.fail("must not read"))
    assert rs._loading["PRODUCT"].acquire(blocking=False)
    try:
        t = time.time()
        assert rs.master_rows("PRODUCT") == OLD
        assert time.time() - t < 0.5
    finally:
        rs._loading["PRODUCT"].release()


def test_stale_list_is_reloaded(monkeypatch):
    _expire()
    monkeypatch.setattr(rs, "_read_master", lambda *a, **k: NEW)
    assert rs.master_rows("PRODUCT") == NEW
    assert rs.master_rows("PRODUCT") == NEW                  # cached now


def test_failed_reload_keeps_old_list_and_waits_before_retrying(monkeypatch):
    _expire()
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("Lock request time out period exceeded. (1222)")
    monkeypatch.setattr(rs, "_read_master", boom)
    assert rs.master_rows("PRODUCT") == OLD
    assert rs.master_rows("PRODUCT") == OLD
    assert len(calls) == 1                                   # no retry within _RETRY_AFTER
    rs._failed_at["PRODUCT"] = time.time() - rs._RETRY_AFTER - 1
    monkeypatch.setattr(rs, "_read_master", lambda *a, **k: NEW)
    assert rs.master_rows("PRODUCT") == NEW                  # retried after the pause
    assert "PRODUCT" not in rs._failed_at


def test_no_list_and_failed_read_is_unavailable_not_a_guess(monkeypatch):
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("locked")
    monkeypatch.setattr(rs, "_read_master", boom)
    with pytest.raises(rs.MasterUnavailable):
        rs.master_rows("PRODUCT")
    with pytest.raises(rs.MasterUnavailable):
        rs.master_rows("PRODUCT")
    assert len(calls) == 1


def test_first_load_is_shared_by_waiting_requests(monkeypatch):
    calls = []

    def slow(*a, **k):
        calls.append(1)
        time.sleep(0.3)
        return NEW
    monkeypatch.setattr(rs, "_read_master", slow)
    got = []
    threads = [threading.Thread(target=lambda: got.append(rs.master_rows("PRODUCT"))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == [NEW] * 5
    assert len(calls) == 1


# Opt-in like the other *_sqlserver tests: ARS_TEST_MSSQL = an ODBC connection string of a scratch
# server, e.g. DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\SQLEXPRESS;DATABASE=tempdb;
# Trusted_Connection=yes;TrustServerCertificate=yes
DSN = os.getenv("ARS_TEST_MSSQL")


@pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
def test_sqlserver_reload_gives_up_on_a_held_schema_lock(monkeypatch):
    """A real TRUNCATE in an open transaction (what the SSIS load did) holds Sch-M: the read
    gives up after _LOCK_WAIT_MS, the old list is used, and the pooled connection is handed
    back without the timeout."""
    import pyodbc
    from sqlalchemy import create_engine, text
    holder = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), pool_size=1, max_overflow=0)
    engine = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), pool_size=1, max_overflow=0)
    with holder.connect() as h:
        h.execute(text("IF OBJECT_ID('tempdb..##ars_scope_lock') IS NOT NULL DROP TABLE ##ars_scope_lock; "
                       "CREATE TABLE ##ars_scope_lock (SEG varchar(10), DIV varchar(10), SUB_DIV varchar(10), "
                       "MAJ_CAT varchar(20)); INSERT ##ars_scope_lock VALUES ('APP','MENS','M-TOP','M_TEES')"))
        h.commit()
        monkeypatch.setitem(rs._MASTER_SQL, "PRODUCT",
                            "SELECT DISTINCT SEG, DIV, SUB_DIV, MAJ_CAT FROM ##ars_scope_lock WHERE MAJ_CAT IS NOT NULL")
        assert rs._read_master("PRODUCT", engine) == OLD    # unlocked: reads normally

        _expire()
        h.execute(text("TRUNCATE TABLE ##ars_scope_lock"))  # transaction left open = Sch-M held
        t = time.time()
        assert rs.master_rows("PRODUCT", engine) == OLD     # old list, not a hang
        took = time.time() - t
        assert rs._LOCK_WAIT_MS / 1000 - 0.5 < took < rs._LOCK_WAIT_MS / 1000 + 3
        assert "PRODUCT" in rs._failed_at
        h.rollback()
        h.execute(text("DROP TABLE ##ars_scope_lock"))
        h.commit()
    with engine.connect() as c:                             # same pooled connection
        assert c.execute(text("SELECT @@LOCK_TIMEOUT")).scalar() == -1
    holder.dispose()
    engine.dispose()


def test_a_held_scope_read_does_not_stop_other_requests(monkeypatch):
    """The incident at HTTP level: while one request's scope read is stuck, another request
    (login, the header bell…) is still answered at once."""
    import asyncio

    import httpx
    from fastapi import Depends, FastAPI

    from app.security import dependencies as deps

    def stuck(db, user, engine=None):
        time.sleep(2)
        return rs.UNLIMITED
    monkeypatch.setattr(rs, "scope_for", stuck)
    app = FastAPI()
    app.dependency_overrides[deps.get_current_user] = lambda: object()
    app.dependency_overrides[deps.get_db] = lambda: None

    @app.get("/scoped")
    def scoped(scope=Depends(deps.get_data_scope)):
        return {"ok": True}

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            t = time.time()
            slow = asyncio.create_task(c.get("/scoped"))
            await asyncio.sleep(0.2)                     # the scoped request is now stuck in its read
            assert (await c.get("/ping")).status_code == 200
            ping_done = time.time() - t
            assert (await slow).status_code == 200
            return ping_done
    assert asyncio.run(run()) < 1.0                      # an async dependency held it ~2 s
