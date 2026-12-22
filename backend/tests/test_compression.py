"""API-wide gzip (app/middleware/compression.py) on a small app with the same setup."""
from __future__ import annotations

import gzip
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("httpx")
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import Response, StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.middleware.compression import MINIMUM_SIZE, add_compression  # noqa: E402

BIG = {"rows": [{"MAJ_CAT": "MA", "N": i, "TEXT": "x" * 20} for i in range(500)]}


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/big")
    def big():
        return BIG

    @app.get("/small")
    def small():
        return {"ok": True}

    @app.get("/packed")
    def packed():                       # an endpoint that packs its own answer (MSA Option Status)
        body = gzip.compress(json.dumps(BIG).encode())
        return Response(body, media_type="application/json", headers={"Content-Encoding": "gzip"})

    @app.get("/xlsx")
    def xlsx():
        return Response(b"PK" + b"\0" * 10_000,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.get("/stream")
    def stream():
        return StreamingResponse((json.dumps({"step": i, "pad": "y" * 3000}) + "\n" for i in range(5)),
                                 media_type="application/x-ndjson")

    add_compression(app)
    return app


client = TestClient(_app())
GZ = {"Accept-Encoding": "gzip"}


def test_big_json_is_compressed():
    r = client.get("/big", headers=GZ)
    assert r.headers.get("content-encoding") == "gzip" and r.json() == BIG
    assert len(json.dumps(BIG)) > MINIMUM_SIZE


def test_small_answer_and_no_gzip_browser_are_left_alone():
    assert "content-encoding" not in client.get("/small", headers=GZ).headers
    r = client.get("/big", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers and r.json() == BIG


def test_answer_packed_by_the_endpoint_is_not_packed_twice():
    r = client.get("/packed", headers=GZ)
    assert r.headers.get("content-encoding") == "gzip" and r.json() == BIG


def test_excel_download_is_not_compressed():
    r = client.get("/xlsx", headers=GZ)
    assert "content-encoding" not in r.headers and r.content.startswith(b"PK")


def test_streamed_answer_arrives_whole():
    r = client.get("/stream", headers=GZ)
    assert r.headers.get("content-encoding") == "gzip"
    assert [json.loads(x)["step"] for x in r.text.splitlines()] == [0, 1, 2, 3, 4]
