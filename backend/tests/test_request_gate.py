"""At most so many API requests at once, the rest in order (2026-12-15, app/middleware/request_gate.py). No database."""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections import Counter

import httpx
import pytest
from fastapi import Depends, FastAPI

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.middleware.request_gate import RequestGate, turns_for  # noqa: E402

BUSY = "ARS is busy, please try again in a minute."


def _app(turns, wait, **routes):
    app = FastAPI()
    for path, fn in routes.items():
        app.get("/" + path.replace("__", "/"))(fn)
    app.add_middleware(RequestGate, turns=turns, wait=wait)
    return app


async def _all(app, paths):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t") as c:
        return await asyncio.gather(*[c.get(p) for p in paths])


def test_never_more_than_the_turns_and_everyone_is_served():
    now, most, lock = [0], [0], threading.Lock()

    def work():
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        return {}
    rs = asyncio.run(_all(_app(3, 10, api__x=work), ["/api/x"] * 40))
    assert Counter(r.status_code for r in rs) == {200: 40} and most[0] == 3
    assert RequestGate.state == {"in_use": 0, "max": 3, "waiting": 0}


def test_a_burst_does_not_lock_threads_and_connections_into_each_other():
    """Each request keeps a connection from its first step to its answer and needs a thread for every step. 60 threads'
    worth of requests on a pool of 5: without the gate some wait until the pool gives up."""
    def run(gate):
        pool = threading.Semaphore(5)
        failed = []

        def connection():
            if not pool.acquire(timeout=1.0):
                failed.append(1)
                yield False
                return
            try:
                yield True
            finally:
                pool.release()

        def step(has=Depends(connection)):
            time.sleep(0.01)
            return has

        def page(has=Depends(step)):
            time.sleep(0.01)
            return {"ok": has}
        app = _app(4 if gate else 1000, 30, api__page=page)

        async def go():
            import anyio.to_thread
            anyio.to_thread.current_default_thread_limiter().total_tokens = 5
            return await _all(app, ["/api/page"] * 60)
        asyncio.run(go())
        return len(failed)
    assert run(gate=True) == 0
    assert run(gate=False) > 0                                          # what happened before


def test_no_turn_in_time_is_a_plain_busy():
    rs = asyncio.run(_all(_app(1, 0.2, api__slow=lambda: time.sleep(0.8)), ["/api/slow", "/api/slow"]))
    assert sorted(r.status_code for r in rs) == [200, 503]
    busy = next(r for r in rs if r.status_code == 503)
    assert busy.json()["detail"] == BUSY and busy.headers["retry-after"] == "60"
    assert RequestGate.state["waiting"] == RequestGate.state["in_use"] == 0


def test_health_and_files_do_not_wait():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(
                1, 5, api__slow=lambda: time.sleep(0.6), health=lambda: {"ok": True})), base_url="http://t") as c:
            slow = asyncio.create_task(c.get("/api/slow"))
            await asyncio.sleep(0.1)
            t = time.monotonic()
            r = await c.get("/health")
            took = time.monotonic() - t
            await slow
            return r.status_code, took
    code, took = asyncio.run(go())
    assert code == 200 and took < 0.3


def test_a_failed_request_gives_its_turn_back():
    def bad():
        raise RuntimeError("x")
    rs = asyncio.run(_all(_app(1, 2, api__bad=bad), ["/api/bad"] * 5))
    assert [r.status_code for r in rs] == [500] * 5 and RequestGate.state["in_use"] == 0


@pytest.mark.parametrize("pool, turns", [(40, 32), (15, 12), (5, 3), (1, 1)])
def test_a_fifth_of_the_connections_stays_free(pool, turns):
    assert turns_for(pool) == turns


def test_the_app_has_the_gate_inside_the_background_calls():
    """A request run behind (?background=true) uses connections too, so it takes a turn as well."""
    import main
    names = [m.cls.__name__ for m in main.app.user_middleware]          # outermost first
    assert names.index("BackgroundCallsMiddleware") < names.index("RequestGate") < len(names) - 2
    gate = next(m for m in main.app.user_middleware if m.cls is RequestGate)
    assert gate.kwargs["turns"] < main.settings.DB_POOL_SIZE + main.settings.DB_MAX_OVERFLOW
