"""The freeze detector, /health, and how long a page waits for a connection (2026-12-15). No database: SQLite files
and stand-ins."""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from loguru import logger

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import server_watch as sw  # noqa: E402


@pytest.fixture
def log():
    lines = []
    i = logger.add(lambda m: lines.append(str(m)), level="WARNING", format="{message}")
    yield lines
    logger.remove(i)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(sw, "TICK", 0.05)
    monkeypatch.setattr(sw, "LATE", 0.4)


def hold_the_loop(seconds):
    time.sleep(seconds)


# ── the server stands ───────────────────────────────────────────────────────
def test_a_blocked_loop_is_logged_once_with_its_cause(log, quick):
    async def run():
        w = sw.ServerWatch()
        w.start()
        await asyncio.sleep(0.2)
        hold_the_loop(1.2)
        await asyncio.sleep(0.2)
        w.stop()
        return w.last_freeze
    last = asyncio.run(run())
    lag = [x for x in log if x.startswith("[loop-lag]")]
    assert len(lag) == 2, lag                                           # what holds it, then: it answers again
    assert "has not answered" in lag[0] and "hold_the_loop" in lag[0] and "test_server_watch.py" in lag[0]
    assert "answers again" in lag[1]
    assert 0.7 < last["seconds"] < 1.6 and "hold_the_loop" in last["doing"]


def test_a_free_loop_logs_nothing_while_threads_wait(log, quick):
    async def run():
        w = sw.ServerWatch()
        w.start()
        await asyncio.gather(*[asyncio.to_thread(time.sleep, 0.8) for _ in range(5)])      # slow endpoints, on threads
        w.stop()
        return w.last_freeze
    assert asyncio.run(run()) is None
    assert not log


def test_when_the_loop_only_waits_the_other_threads_are_named():
    """A long pandas step on another thread holds Python: the loop itself shows nothing, so the others are listed."""
    stop = threading.Event()

    def waits():
        stop.wait(5)

    def counts():
        while not stop.is_set():
            sum(range(1000))
    a, b = threading.Thread(target=waits), threading.Thread(target=counts, name="big-step")
    a.start(), b.start()
    try:
        text = sw.what_runs(a.ident)
        assert "other work holds Python" in text and "big-step" in text and "counts" in text
    finally:
        stop.set(), a.join(), b.join()


def test_high_use_is_logged(log, quick, monkeypatch):
    monkeypatch.setattr(sw, "BUSY_EVERY", 0.1)

    async def run():
        w = sw.ServerWatch()
        w.use = lambda: {"data_db_pool": {"in_use": 31, "max": 40}, "system_db_pool": {"in_use": 3, "max": 40}}
        w.start()
        await asyncio.sleep(0.3)
        w.stop()
    asyncio.run(run())
    busy = [x for x in log if x.startswith("[busy]")]
    assert busy and "data_db_pool 31 of 40" in busy[0] and "system_db_pool" not in busy[0]


# ── /health ─────────────────────────────────────────────────────────────────
def _get(path):
    """Through the app, without its start-up (that would touch the database)."""
    import httpx

    import main

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
            t = time.monotonic()
            r = await c.get(path)
            return r, time.monotonic() - t
    return asyncio.run(go())


def _databases(monkeypatch, system, data):
    from app.database import session
    monkeypatch.setattr(session, "check_db_connection", system)
    monkeypatch.setattr(session, "check_data_db_connection", data)
    monkeypatch.setattr(sw, "_asked", {})


def test_health_asks_no_database(monkeypatch):
    def never():
        raise AssertionError("/health asked a database")
    _databases(monkeypatch, never, never)
    r, _ = _get("/health")
    assert r.status_code == 200 and r.json()["status"] == "healthy" and "system_db" not in r.json()


def test_health_deep_tells_databases_pools_and_last_stop(monkeypatch):
    from datetime import datetime
    _databases(monkeypatch, lambda: True, lambda: True)
    monkeypatch.setattr(sw.server_watch, "last_freeze", {"at": datetime(2026, 12, 15, 10, 5), "seconds": 4.2, "doing": "secret.py:1"})
    r, _ = _get("/health/deep")
    d = r.json()
    assert r.status_code == 200 and d["status"] == "healthy" and d["system_db"]["ok"] and d["data_db"]["ok"]
    assert d["data_db_pool"]["max"] == 40 and d["data_db_pool"]["in_use"] >= 0
    assert set(d["requests"]) == {"in_use", "max", "waiting"}
    assert d["last_stop"] == {"at": "2026-12-15 10:05:00", "seconds": 4.2}              # when and how long, not the code
    assert "secret" not in r.text


def test_health_deep_does_not_wait_for_a_database_that_hangs(monkeypatch):
    free = threading.Event()
    asked = []

    def hangs():
        asked.append(1)
        return free.wait(10)
    monkeypatch.setattr(sw, "PING_WAIT", 0.5)
    _databases(monkeypatch, lambda: True, hangs)
    try:
        r, took = _get("/health/deep")
        assert r.status_code == 503 and r.json()["status"] == "degraded" and took < 2
        assert r.json()["system_db"]["ok"] and r.json()["data_db"]["note"].startswith("no answer in")
        _get("/health/deep")
        assert len(asked) == 1                                          # the one still waiting is not asked twice
    finally:
        free.set()


# ── the wait for a connection ───────────────────────────────────────────────
@pytest.fixture
def small_pool(monkeypatch, tmp_path):
    from app.database import session
    monkeypatch.setattr(session.settings, "DB_POOL_TIMEOUT_JOBS", 2)
    s = SimpleNamespace(DB_POOL_SIZE=1, DB_MAX_OVERFLOW=0, DB_POOL_TIMEOUT=0.3, DB_POOL_RECYCLE=300,
                        DB_POOL_PRE_PING=False, DEBUG=False)
    real = session.create_engine
    monkeypatch.setattr(session, "create_engine", lambda url, fast_executemany, **kw: real(
        url, connect_args={"check_same_thread": False}, **kw))
    e = session._app_engine(f"sqlite:///{tmp_path / 'p.db'}", s)
    yield e
    e.dispose()


def test_a_page_hears_busy_soon_and_in_plain_words(small_pool):
    import httpx
    from fastapi import FastAPI, HTTPException

    import main
    from app.database.session import PoolBusy
    app = FastAPI()
    app.add_exception_handler(PoolBusy, main.app.exception_handlers[PoolBusy])

    @app.get("/page")
    def page():
        with small_pool.connect():
            return {"ok": True}

    @app.get("/wrapped")
    def wrapped():                                                      # what most ARS endpoints do with an error
        try:
            with small_pool.connect():
                return {"ok": True}
        except Exception as e:
            raise HTTPException(500, detail=f"Failed: {e}")

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            t = time.monotonic()
            r = await c.get("/page")
            return r, time.monotonic() - t, await c.get("/wrapped")
    with small_pool.connect():                                          # the only connection is in use
        r, took, w = asyncio.run(go())
    assert r.status_code == 503 and r.json()["detail"] == "ARS is busy, please try again in a minute."
    assert r.headers["retry-after"] == "60" and 0.2 < took < 1.5
    assert w.json()["detail"] == "Failed: ARS is busy, please try again in a minute."


def test_a_job_waits_longer_than_a_page(small_pool):
    held = small_pool.connect()
    threading.Timer(0.9, held.close).start()                            # longer than a page waits, shorter than a job
    got = []

    def job():
        with small_pool.connect():
            got.append(True)
    t = threading.Thread(target=job, name="Listing-1")
    t.start(), t.join()
    assert got == [True]


def test_the_pool_keeps_its_waits_after_a_reset(small_pool):
    small_pool.dispose()                                                # what the sign-in check does on a lost link
    assert type(small_pool.pool).__name__ == "AppPool" and small_pool.pool._page_wait == 0.3


def test_the_app_waits_15_seconds_for_pages_and_60_for_jobs():
    from app.core.config import Settings
    assert Settings.model_fields["DB_POOL_TIMEOUT"].default == 15
    assert Settings.model_fields["DB_POOL_TIMEOUT_JOBS"].default == 60


# ── what ran one after the other on the loop still does ─────────────────────
def test_two_bdc_saves_never_take_the_same_number():
    from app.api.v1.endpoints import bdc
    numbers = []

    @bdc._one_at_a_time
    def save():
        n = max(numbers, default=0) + 1
        time.sleep(0.05)
        numbers.append(n)
    ts = [threading.Thread(target=save) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert sorted(numbers) == [1, 2, 3, 4, 5, 6]
    assert all(hasattr(f, "__wrapped__") for f in (bdc.upload_and_process_bdc, bdc.save_bdc_to_db))


def test_two_settings_saves_both_stay(monkeypatch, tmp_path):
    from app.api.v1.endpoints import settings as st
    monkeypatch.setattr(st, "SETTINGS_FILE", str(tmp_path / "app_settings.json"))
    monkeypatch.setattr(st, "settings", st.settings.model_copy(update={"DB_SERVER": "s", "DB_USERNAME": "u", "DB_PASSWORD": "x"}))
    user = SimpleNamespace(username="u", email=None)
    ts = [threading.Thread(target=lambda i=i: st.update_settings(
        st.UpdateSettingsRequest(category="ui", settings={f"k{i}": i}), current_user=user)) for i in range(12)]
    [t.start() for t in ts], [t.join() for t in ts]
    saved = st.load_app_settings()["ui"]
    assert all(saved.get(f"k{i}") == i for i in range(12))
