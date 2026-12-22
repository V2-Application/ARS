"""`?background=true` on any API request (app/middleware/background_calls.py) and
the shared GET /api/v1/calls/{id} + /result routes (app/api/v1/endpoints/calls.py).

Cloudflare ends a request to arsv3 after 100 s; a long request now answers 202
with a call id at once, runs behind, and the page polls. A small app with
stand-in endpoints and the same middleware — no database."""
from __future__ import annotations

import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("httpx")
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.responses import Response, StreamingResponse  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from app.api.v1.endpoints.calls import router as calls_router  # noqa: E402
from app.middleware import background_calls as mw  # noqa: E402
from app.middleware.compression import add_compression  # noqa: E402
from app.middleware.exception_handler import auto_free_space_middleware, request_logging_middleware  # noqa: E402
from app.security.dependencies import get_current_user  # noqa: E402
from app.security.jwt_handler import create_access_token, verify_access_token  # noqa: E402
from app.services import background_calls as calls  # noqa: E402

FILE = bytes(range(256)) * 200            # 51,200 bytes


def _hdr(user: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token({'sub': user})}"}


A, B = _hdr("alice"), _hdr("bob")


class Stand:
    def __init__(self):
        self.gate = threading.Event()
        self.approves = 0


def _app(st: Stand) -> FastAPI:
    app = FastAPI()
    bearer = HTTPBearer()

    def who(cred: HTTPAuthorizationCredentials = Depends(bearer)):
        p = verify_access_token(cred.credentials)
        if not p:
            raise HTTPException(401, "Invalid or expired token")
        return SimpleNamespace(username=p["sub"])
    app.dependency_overrides[get_current_user] = who

    @app.post("/api/v1/x/approve/{sid}")
    def approve(sid: str, note: str = "", u=Depends(who)):    # a slow write, like 1SZ approve
        st.gate.wait(10)
        st.approves += 1
        return {"success": True, "data": {"sid": sid, "note": note, "n": st.approves, "by": u.username}}

    @app.get("/api/v1/x/echo")
    def echo(request: Request):
        return {"q": list(request.query_params.multi_items())}

    @app.get("/api/v1/x/file")
    def file():
        return Response(FILE, media_type="application/vnd.ms-excel",
                        headers={"Content-Disposition": 'attachment; filename="gap.xlsx"'})

    @app.get("/api/v1/x/stream")
    def stream():
        return StreamingResponse((f"row{i}\n".encode() for i in range(1000)), media_type="text/csv")

    @app.post("/api/v1/x/bad")
    def bad():
        raise HTTPException(400, detail="Session 7 is already approved")

    @app.post("/api/v1/x/boom")
    def boom():
        raise KeyError("boom")

    @app.post("/api/v1/x/upload")
    async def upload(f: UploadFile = File(...)):
        data = await f.read()
        return {"name": f.filename, "size": len(data)}

    @app.post("/api/v1/sz1/run/preview")               # a route in OWN_FLAG: reads background itself
    def own(background: bool = False):
        return {"own_flag_seen": background}

    app.include_router(calls_router, prefix="/api/v1")
    # the same stack and order as main.py: gzip → CORS → background calls → free-space hook → log
    app.middleware("http")(request_logging_middleware)
    app.middleware("http")(auto_free_space_middleware)
    app.add_middleware(mw.BackgroundCallsMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000"], allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    add_compression(app)
    return app


@pytest.fixture()
def env():
    calls._calls.clear()
    st = Stand()
    with TestClient(_app(st)) as client:          # one event loop for the whole test: tasks keep running
        yield client, st
    st.gate.set()
    for c in list(calls._calls.values()):
        calls._drop(c)
    calls._calls.clear()


def _wait(client, cid, hdr=A, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/v1/calls/{cid}", headers=hdr)
        assert r.status_code == 200, r.text
        c = r.json()["data"]
        if c["state"] != "running":
            return c
        time.sleep(0.02)
    raise AssertionError("call did not finish")


def test_split_flag_keeps_the_other_parameters_byte_for_byte():
    assert mw.split_flag(b"") == (False, b"")
    assert mw.split_flag(b"a=1") == (False, b"a=1")
    assert mw.split_flag(b"a=1%2B2&background=true&b=x+y") == (True, b"a=1%2B2&b=x+y")
    assert mw.split_flag(b"background=1") == (True, b"")
    assert mw.split_flag(b"background=false&a=1") == (False, b"a=1")
    assert mw.split_flag(b"backgrounds=true") == (False, b"backgrounds=true")


def test_a_write_answers_202_at_once_runs_once_and_the_result_is_the_endpoints_answer(env):
    client, st = env
    t0 = time.time()
    r = client.post("/api/v1/x/approve/S1?note=ok&background=true", headers=A)
    assert r.status_code == 202 and time.time() - t0 < 5
    call = r.json()["data"]["call"]
    assert r.headers["x-background-call"] == call["id"]
    assert call["state"] == "running" and call["joined"] is False and call["what"] == "POST /api/v1/x/approve/S1"

    again = client.post("/api/v1/x/approve/S1?note=ok&background=true", headers=A).json()["data"]["call"]
    assert again["id"] == call["id"] and again["joined"] is True        # pressed twice: one approve
    assert client.get(f"/api/v1/calls/{call['id']}/result", headers=A).status_code == 409   # still running

    st.gate.set()
    done = _wait(client, call["id"])
    assert done["state"] == "done" and done["result"]["status"] == 200
    res = client.get(f"/api/v1/calls/{call['id']}/result", headers=A)
    assert res.status_code == 200
    assert res.json() == {"success": True, "data": {"sid": "S1", "note": "ok", "n": 1, "by": "alice"}}
    assert st.approves == 1


def test_another_user_cannot_read_the_call_and_does_not_join_it(env):
    client, st = env
    st.gate.set()
    a = client.post("/api/v1/x/approve/S2?background=true", headers=A).json()["data"]["call"]
    b = client.post("/api/v1/x/approve/S2?background=true", headers=B).json()["data"]["call"]
    assert a["id"] != b["id"]
    _wait(client, a["id"]); _wait(client, b["id"], B)
    assert client.get(f"/api/v1/calls/{a['id']}", headers=B).status_code == 404
    assert client.get(f"/api/v1/calls/{a['id']}/result", headers=B).status_code == 404
    assert client.get("/api/v1/calls/nope", headers=A).status_code == 404


def test_the_flag_is_removed_before_the_endpoint_sees_the_query(env):
    client, _ = env
    c = client.get("/api/v1/x/echo?a=1%2B2&background=true&b=x+y", headers=A).json()["data"]["call"]
    _wait(client, c["id"])
    assert client.get(f"/api/v1/calls/{c['id']}/result", headers=A).json() == {"q": [["a", "1+2"], ["b", "x y"]]}


def test_files_and_streams_come_back_with_their_headers(env, monkeypatch):
    client, _ = env
    monkeypatch.setattr(calls, "SPILL_BYTES", 1000)       # the 51 KB file waits on disk
    f = client.get("/api/v1/x/file?background=true", headers=A).json()["data"]["call"]
    s = client.get("/api/v1/x/stream?background=true", headers=A).json()["data"]["call"]
    done = _wait(client, f["id"])
    assert done["result"]["size"] == len(FILE) and "gap.xlsx" in done["result"]["disposition"]
    path = calls._calls[f["id"]]["reply"].path
    assert path and os.path.exists(path)
    r = client.get(f"/api/v1/calls/{f['id']}/result", headers=A)
    assert r.content == FILE and r.headers["content-type"].startswith("application/vnd.ms-excel")
    assert r.headers["content-disposition"] == 'attachment; filename="gap.xlsx"'
    _wait(client, s["id"])
    body = client.get(f"/api/v1/calls/{s['id']}/result", headers=A).content
    assert body == b"".join(f"row{i}\n".encode() for i in range(1000))
    # fetched answers are dropped a little later, temp file included
    calls._calls[f["id"]]["fetched"] -= calls.FETCHED_KEEP_SECONDS + 1
    client.get("/api/v1/x/echo?background=true", headers=A)        # any start purges
    assert f["id"] not in calls._calls and not os.path.exists(path)


def test_errors_come_back_with_the_endpoints_status(env):
    client, _ = env
    bad = client.post("/api/v1/x/bad?background=true", headers=A).json()["data"]["call"]
    done = _wait(client, bad["id"])
    assert done["state"] == "done" and done["result"]["status"] == 400
    r = client.get(f"/api/v1/calls/{bad['id']}/result", headers=A)
    assert r.status_code == 400 and r.json()["detail"] == "Session 7 is already approved"

    boom = client.post("/api/v1/x/boom?background=true", headers=A).json()["data"]["call"]
    failed = _wait(client, boom["id"])
    assert failed["state"] == "failed" and failed["status"] == 500
    r = client.get(f"/api/v1/calls/{boom['id']}/result", headers=A)
    assert r.status_code == 500 and r.json()["detail"].startswith("POST /api/v1/x/boom failed")


def test_uploads_reach_the_endpoint_whole(env):
    client, _ = env
    c = client.post("/api/v1/x/upload?background=true", headers=A,
                    files={"f": ("stores.xlsx", FILE, "application/octet-stream")}).json()["data"]["call"]
    _wait(client, c["id"])
    assert client.get(f"/api/v1/calls/{c['id']}/result", headers=A).json() == {"name": "stores.xlsx", "size": len(FILE)}


def test_passed_straight_through(env):
    client, st = env
    st.gate.set()
    # no flag / flag off: the old direct answer
    assert client.post("/api/v1/x/approve/S3", headers=A).status_code == 200
    assert client.post("/api/v1/x/approve/S3?background=false", headers=A).status_code == 200
    # no token: the endpoint answers as it always did (401 here)
    assert client.post("/api/v1/x/approve/S3?background=true").status_code in (401, 403)
    # a route that runs its own background call sees the flag itself
    r = client.post("/api/v1/sz1/run/preview?background=true", headers=A)
    assert r.status_code == 200 and r.json() == {"own_flag_seen": True}
    # the poll routes are never backgrounded
    assert client.get("/api/v1/calls/nope?background=true", headers=A).status_code == 404


def test_a_1sz_thread_call_reads_through_the_shared_routes(env):
    client, _ = env
    c = calls.start("sz1_check", "Check stores", {"codes": ["HB05"]}, "alice", lambda: {"ok": 1})
    done = _wait(client, c["id"])
    assert done["result"] == {"ok": 1}
    assert client.get(f"/api/v1/calls/{c['id']}/result", headers=A).json()["data"] == {"ok": 1}


def test_own_flag_list_matches_the_app():
    """Every route of the real app with a `background` query parameter starts
    its own call; the middleware must leave exactly those alone."""
    try:
        import main
    except Exception as e:                                   # noqa: BLE001
        pytest.skip(f"main app does not import here: {e}")
    declared = set()
    for path, ops in main.app.openapi()["paths"].items():
        for method, op in ops.items():
            if any(p.get("in") == "query" and p.get("name") == "background" for p in op.get("parameters", [])):
                declared.add((method.upper(), path))
    assert declared == set(mw.OWN_FLAG)
    names = [m.cls.__name__ for m in main.app.user_middleware]
    assert names.index("CORSMiddleware") < names.index("BackgroundCallsMiddleware") < names.index("BaseHTTPMiddleware")
    assert any(getattr(r, "path", "") == "/api/v1/calls/{call_id}/result" for r in _all_routes(main.app))


def _all_routes(app):
    paths = app.openapi()["paths"]
    return [SimpleNamespace(path=p) for p in paths]
