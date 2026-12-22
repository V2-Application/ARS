"""Background calls: run a long request in the background and let the page poll it.

Why (2026-11-11): arsv3.v2retail.net sits behind Cloudflare, which ends any
HTTP request after 100 s (error 524). The browser shows an error while the
server keeps working, and a retry starts a second copy of the same SQL — for a
write (approve, revert, delete) the work could run twice. A page that starts
the work with `?background=true` gets a call id at once and then polls
GET /api/v1/calls/{id}; each answer comes back in milliseconds, so no request
gets near 100 s however long the work takes.

Two kinds of call share one registry:
- start(kind, what, body, user, fn): fn() runs in a daemon thread and its
  return value is the result (the 1SZ Plan-a-run calls, sz1.py).
- start_request(what, body, user, run): an awaitable on the event loop — any
  API request replayed by app/middleware/background_calls.py. Its result is the
  endpoint's whole HTTP answer (status, headers, body); GET /calls/{id}/result
  sends it back exactly as the endpoint would have (JSON, a file, or an error).

Rules for both:
- The same user starting the same kind + body while it still runs joins it:
  one piece of work, not two.
- get(call_id, user): running (seconds so far), done or failed. Only the user
  who started the call can read it.
- Kept in memory: prod runs one uvicorn process, like the 1SZ run job slot.
  A server restart loses running calls; the page then says so. A finished call
  is kept KEEP_SECONDS so a second tab or a retry still gets the answer; a
  request's answer that was already fetched is dropped FETCHED_KEEP_SECONDS
  later. Answers over SPILL_BYTES wait in a temp file, not in memory.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from loguru import logger

KEEP_SECONDS = 15 * 60
FETCHED_KEEP_SECONDS = 5 * 60
SPILL_BYTES = 8 * 1024 * 1024

_lock = threading.Lock()
_calls: Dict[str, Dict[str, Any]] = {}


def _key(kind: str, user: str, body: Any) -> str:
    raw = json.dumps(body, sort_keys=True, default=str)
    return f"{kind}|{user}|{hashlib.sha1(raw.encode('utf-8')).hexdigest()}"


def _drop(c: Dict[str, Any]) -> None:
    reply = c.get("reply")
    if reply is not None:
        reply.discard()


def _purge(now: float) -> None:
    old = []
    for cid, c in _calls.items():
        if c["state"] == "running":
            continue
        if c.get("fetched") and now - c["fetched"] > FETCHED_KEEP_SECONDS:
            old.append(cid)
        elif now - (c["ended"] or now) > KEEP_SECONDS:
            old.append(cid)
    for cid in old:
        _drop(_calls.pop(cid))


def _public(c: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    out = {"id": c["id"], "kind": c["kind"], "what": c["what"], "state": c["state"],
           "seconds": round((c["ended"] or time.time()) - c["started"], 1)}
    if c["state"] == "done":
        out["result"] = c["reply"].summary() if c.get("reply") is not None else c["result"]
    elif c["state"] == "failed":
        out["error"], out["status"] = c["error"], c["status"]
    out.update(extra)
    return out


def _new(kind: str, what: str, key: str, user: str) -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex, "kind": kind, "what": what, "key": key, "user": user,
            "state": "running", "started": time.time(), "ended": None, "result": None,
            "reply": None, "fetched": None, "error": None, "status": None, "task": None}


def _join_or_add(kind: str, what: str, body: Any, user: str) -> Tuple[Dict[str, Any], bool]:
    """The same user's same call still running (joined), or a new one."""
    key = _key(kind, user, body)
    with _lock:
        _purge(time.time())
        for c in _calls.values():
            if c["key"] == key and c["state"] == "running":
                return c, True
        c = _new(kind, what, key, user)
        _calls[c["id"]] = c
        return c, False


def _failed(c: Dict[str, Any], e: BaseException) -> None:
    user_error = isinstance(e, (ValueError, RuntimeError))
    if not user_error:
        logger.opt(exception=e).error(f"[background] {c['what']} failed")
    with _lock:
        c.update(state="failed", ended=time.time(), status=400 if user_error else 500,
                 error=str(e) if user_error else f"{c['what']} failed: {e}")


def _logged(c: Dict[str, Any]) -> None:
    logger.info(f"[background] {c['kind']} {c['id'][:8]} {c['what']} {c['state']} "
                f"in {c['ended'] - c['started']:.1f}s")


def _work(c: Dict[str, Any], fn: Callable[[], Any]) -> None:
    try:
        res = fn()
        with _lock:
            c.update(state="done", result=res, ended=time.time())
    except Exception as e:                                   # noqa: BLE001 — reported to the page
        _failed(c, e)
    _logged(c)


def start(kind: str, what: str, body: Any, user: str, fn: Callable[[], Any]) -> Dict[str, Any]:
    """Start fn() in a thread, or join the same user's same call still
    running. Returns the call as get() shows it, plus joined true / false."""
    c, joined = _join_or_add(kind, what, body, user)
    if joined:
        return _public(c, joined=True)
    out = _public(c, joined=False)
    threading.Thread(target=_work, args=(c, fn), name=f"bg-{kind}-{c['id'][:8]}", daemon=True).start()
    return out


# ── a whole API request, replayed on the event loop ─────────────────────────
class Reply:
    """An endpoint's HTTP answer: status, headers and body (bytes in memory,
    or a temp file past SPILL_BYTES)."""

    def __init__(self) -> None:
        self.status: Optional[int] = None
        self.headers: List[Tuple[bytes, bytes]] = []
        self._buf = bytearray()
        self.path: Optional[str] = None
        self._fh = None
        self.size = 0

    def start(self, status: int, headers) -> None:
        self.status, self.headers = int(status), list(headers or [])

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.size += len(chunk)
        if self._fh is None and len(self._buf) + len(chunk) > SPILL_BYTES:
            fd, self.path = tempfile.mkstemp(prefix="ars_bg_", suffix=".bin")
            self._fh = os.fdopen(fd, "wb")
            self._fh.write(bytes(self._buf))
            self._buf = bytearray()
        if self._fh is not None:
            self._fh.write(chunk)
        else:
            self._buf += chunk

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    @property
    def body(self) -> bytes:
        return bytes(self._buf)

    def header(self, name: str) -> Optional[str]:
        n = name.lower().encode("latin-1")
        for k, v in self.headers:
            if k.lower() == n:
                return v.decode("latin-1")
        return None

    def summary(self) -> Dict[str, Any]:
        """What the poll shows; the body itself comes from GET /calls/{id}/result."""
        return {"status": self.status, "content_type": self.header("content-type"),
                "size": self.size, "disposition": self.header("content-disposition")}

    def discard(self) -> None:
        self.close()
        if self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass
            self.path = None
        self._buf = bytearray()


async def _run_request(c: Dict[str, Any], run: Callable[[Reply], Awaitable[None]]) -> None:
    reply = Reply()
    try:
        await run(reply)
        reply.close()
        if reply.status is None:
            raise RuntimeError("the endpoint sent no answer")
        with _lock:
            c.update(state="done", reply=reply, ended=time.time())
    except asyncio.CancelledError:
        reply.discard()
        with _lock:
            c.update(state="failed", ended=time.time(), status=500,
                     error=f"{c['what']} was stopped (the server is shutting down)")
        _logged(c)
        raise
    except Exception as e:                                   # noqa: BLE001 — reported to the page
        reply.discard()
        _failed(c, e)
    _logged(c)


def start_request(what: str, body: Any, user: str,
                  run: Callable[[Reply], Awaitable[None]]) -> Dict[str, Any]:
    """Start run(reply) as a task on the running event loop, or join the same
    user's same request still running. run fills `reply` with the endpoint's
    answer (app/middleware/background_calls.py)."""
    c, joined = _join_or_add("request", what, body, user)
    if joined:
        return _public(c, joined=True)
    out = _public(c, joined=False)
    c["task"] = asyncio.get_running_loop().create_task(_run_request(c, run), name=f"bg-request-{c['id'][:8]}")
    return out


def get(call_id: str, user: str) -> Optional[Dict[str, Any]]:
    """The call, or None when it is unknown, expired or someone else's."""
    with _lock:
        c = _calls.get(str(call_id))
        if c is None or c["user"] != user:
            return None
        return _public(c)


def answer(call_id: str, user: str) -> Optional[Dict[str, Any]]:
    """For GET /calls/{id}/result: the call (state, error, status) plus
    `reply` (a request's HTTP answer) or `result` (a thread call's value).
    Marks a request's answer fetched, so it is dropped a little later."""
    with _lock:
        c = _calls.get(str(call_id))
        if c is None or c["user"] != user:
            return None
        if c["state"] == "done" and c.get("reply") is not None and not c["fetched"]:
            c["fetched"] = time.time()
        return {"state": c["state"], "what": c["what"], "error": c["error"], "status": c["status"],
                "reply": c.get("reply"), "result": c["result"]}
