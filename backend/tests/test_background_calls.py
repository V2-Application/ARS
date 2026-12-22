"""Background calls (app/services/background_calls.py) and the 1SZ endpoints that
use them. Cloudflare ends a request to arsv3 after 100 s, so Check stores,
Preview, Simulate and Run start can answer at once with a call the page polls.
No database: the work functions are stand-ins."""
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import background_calls as calls


@pytest.fixture(autouse=True)
def _clean():
    calls._calls.clear()
    yield
    calls._calls.clear()


def _wait(cid, user="u1", timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        c = calls.get(cid, user)
        if c and c["state"] != "running":
            return c
        time.sleep(0.01)
    raise AssertionError("call did not finish")


def test_start_returns_at_once_and_the_poll_gets_the_result():
    gate = threading.Event()
    c = calls.start("k", "Thing", {"a": 1}, "u1", lambda: (gate.wait(5), {"rows": 3})[1])
    assert c["state"] == "running" and c["joined"] is False
    assert calls.get(c["id"], "u1")["state"] == "running"
    gate.set()
    done = _wait(c["id"])
    assert done["state"] == "done" and done["result"] == {"rows": 3}
    assert "error" not in done


def test_the_same_call_pressed_again_joins_instead_of_running_twice():
    gate, runs = threading.Event(), []

    def work():
        runs.append(1)
        gate.wait(5)
        return "x"
    a = calls.start("sz1_check", "Check stores", {"codes": ["HB05", "HB06"]}, "u1", work)
    b = calls.start("sz1_check", "Check stores", {"codes": ["HB05", "HB06"]}, "u1", work)
    assert b["id"] == a["id"] and b["joined"] is True
    other = calls.start("sz1_check", "Check stores", {"codes": ["HB05"]}, "u1", work)   # another body: its own call
    assert other["id"] != a["id"]
    gate.set()
    _wait(a["id"]); _wait(other["id"])
    assert len(runs) == 2


def test_another_user_gets_their_own_call_and_cannot_read_mine():
    a = calls.start("k", "Thing", {"a": 1}, "u1", lambda: 1)
    b = calls.start("k", "Thing", {"a": 1}, "u2", lambda: 2)
    assert a["id"] != b["id"]
    _wait(a["id"]); _wait(b["id"], "u2")
    assert calls.get(a["id"], "u2") is None
    assert calls.get("no-such-id", "u1") is None


def test_errors_keep_the_endpoint_status_split():
    def bad_input():
        raise ValueError("2,500 stores supplied; the limit is 2,000.")

    def broken():
        raise KeyError("boom")
    a = _wait(calls.start("k", "Check stores", 1, "u1", bad_input)["id"])
    assert a["state"] == "failed" and a["status"] == 400 and a["error"].startswith("2,500 stores")
    b = _wait(calls.start("k", "Check stores", 2, "u1", broken)["id"])
    assert b["state"] == "failed" and b["status"] == 500 and b["error"].startswith("Check stores failed:")


def test_finished_calls_are_dropped_after_the_keep_time(monkeypatch):
    c = calls.start("k", "Thing", 1, "u1", lambda: 1)
    _wait(c["id"])
    calls._calls[c["id"]]["ended"] -= calls.KEEP_SECONDS + 1
    calls.start("k", "Thing", 2, "u1", lambda: 2)          # any start purges
    assert calls.get(c["id"], "u1") is None


# ── the 1SZ endpoints ───────────────────────────────────────────────────────
def test_check_stores_endpoint_background_and_direct(monkeypatch):
    from app.api.v1.endpoints import sz1 as ep
    seen = []
    monkeypatch.setattr(ep.run_svc, "validate_stores",
                        lambda codes, basis: seen.append(codes) or [{"ST_CD": c, "STATUS": "ok"} for c in codes])
    user = SimpleNamespace(username="u1")
    body = ep.StoresReq(text="HB05, HB06\nHB05", stock_basis="live")

    direct = ep.stores_validate(body, background=False, current_user=user)
    assert direct.data["codes"] == ["HB05", "HB06"] and len(direct.data["stores"]) == 2

    started = ep.stores_validate(body, background=True, current_user=user).data["call"]
    assert started["kind"] == "sz1_check"
    done = _wait(started["id"])
    assert done["result"]["codes"] == ["HB05", "HB06"]
    assert ep.call_status(started["id"], current_user=user).data["state"] == "done"
    with pytest.raises(HTTPException) as e:
        ep.call_status(started["id"], current_user=SimpleNamespace(username="someone_else"))
    assert e.value.status_code == 404


def test_run_start_background_returns_the_session(monkeypatch):
    from app.api.v1.endpoints import sz1 as ep
    monkeypatch.setattr(ep.run_svc, "start_run", lambda body, user: "1111261200")
    user = SimpleNamespace(username="u1")
    started = ep.run_start(ep.RunReq(codes=["HB05"]), background=True, current_user=user).data["call"]
    done = _wait(started["id"])
    assert done["result"] == {"session_id": "1111261200", "message": "Session 1111261200 started"}
    direct = ep.run_start(ep.RunReq(codes=["HB05"]), background=False, current_user=user)
    assert direct.data == {"session_id": "1111261200"} and direct.message == "Session 1111261200 started"


def test_live_stock_has_no_step1_category_subquery():
    """The per-row re-read of ARS_SZ1_MSA_SZ_BASE made Check stores ~8 min on 423 stores."""
    from app.services import sz1_base_service as B
    for grain in ("size", "cat"):
        sql = B.live_stock_sql(grain)
        assert "ARS_SZ1_MSA_SZ_BASE" not in sql and "SELECT DISTINCT" not in sql
