"""`?background=true` on any API request: answer at once, run it behind.

Why (2026-11-11): arsv3.v2retail.net sits behind Cloudflare, which ends a
request whose answer has not started within 100 s (error 524). The server
keeps working, the page shows an error, and pressing again starts a second
copy — for an approve, revert or delete the work could run twice.

A request carrying `background=true` in its query string is answered at once
with 202 and {success, message, data: {call: {...}}} (header X-Background-Call
holds the id). The same request — same method, path, query and body, minus the
flag — is then run through the rest of the app exactly as if the browser had
sent it: same login, same access checks, same endpoint code. The page polls
GET /api/v1/calls/{id} and, when it is done, reads GET /api/v1/calls/{id}/result,
which answers with the endpoint's own status, headers and body (JSON, a file
download, or an error like 400 / 403). The same user sending the same request
again while it runs joins it instead of starting a second copy.

Left alone (passed straight through): non-HTTP traffic, OPTIONS / HEAD, paths
outside /api/, the /api/v1/calls routes themselves, requests without a valid
access token (the endpoint answers 401 as usual), and routes that declare
their own `background` query parameter (the 1SZ Plan-a-run calls already run
their own background call).

Placement (main.py): inside gzip and CORS, outside request logging and the
auto free-space hook — so the log line and the clean-up hook see the real
work, not the 202.
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional
from urllib.parse import unquote_plus

import anyio
from loguru import logger
from starlette.responses import JSONResponse

from app.services import background_calls as calls

API_PREFIX = "/api/"
CALLS_PREFIX = "/api/v1/calls"
FLAG = "background"
TRUE = {"true", "1", "yes", "on"}


def split_flag(query_string: bytes) -> tuple[bool, bytes]:
    """(flag on?, the query string without any background=… part). The other
    parts keep their exact bytes, so the endpoint sees what the page sent."""
    if not query_string or FLAG.encode() not in query_string:
        return False, query_string
    on, keep = False, []
    for part in query_string.split(b"&"):
        k, _, v = part.partition(b"=")
        if unquote_plus(k.decode("latin-1")) == FLAG:
            on = unquote_plus(v.decode("latin-1")).strip().lower() in TRUE
            continue
        keep.append(part)
    return on, b"&".join(keep)


def _user(scope) -> Optional[str]:
    """The access token's user (the same `sub` get_current_user reads), or None."""
    for k, v in scope.get("headers") or []:
        if k == b"authorization":
            scheme, _, token = v.decode("latin-1").partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                return None
            from app.security.jwt_handler import verify_access_token
            payload = verify_access_token(token.strip())
            return (payload or {}).get("sub") or None
    return None


# Routes that read `background` themselves and start their own call (sz1.py):
# passed through untouched. tests/test_background_requests.py checks this list
# against every route of the app that declares a `background` query parameter.
OWN_FLAG = frozenset({
    ("POST", "/api/v1/sz1/stores/validate"),
    ("POST", "/api/v1/sz1/run/preview"),
    ("POST", "/api/v1/sz1/run/simulate"),
    ("POST", "/api/v1/sz1/run"),
})


def _own_flag(method: str, path: str) -> bool:
    return (method, path.rstrip("/") or "/") in OWN_FLAG


async def _read_body(receive) -> Optional[bytes]:
    chunks: List[bytes] = []
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            return None
        chunks.append(msg.get("body", b""))
        if not msg.get("more_body"):
            return b"".join(chunks)


def _replay(app, scope: Dict[str, Any], body: bytes):
    """run(reply) for background_calls.start_request: the request through the
    rest of the app, its answer into `reply`. Nobody is waiting on the socket,
    so the request never reports a disconnect."""
    async def run(reply: calls.Reply) -> None:
        given = False

        async def receive():
            nonlocal given
            if not given:
                given = True
                return {"type": "http.request", "body": body, "more_body": False}
            await anyio.sleep_forever()

        async def send(msg):
            if msg["type"] == "http.response.start":
                reply.start(msg["status"], msg.get("headers"))
            elif msg["type"] == "http.response.body":
                reply.write(msg.get("body", b""))

        await app(scope, receive, send)
    return run


class BackgroundCallsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("OPTIONS", "HEAD"):
            return await self.app(scope, receive, send)
        on, rest = split_flag(scope.get("query_string") or b"")
        path = scope.get("path") or ""
        if (not on or not path.startswith(API_PREFIX) or path.startswith(CALLS_PREFIX)
                or _own_flag(scope["method"], path)):
            return await self.app(scope, receive, send)
        user = _user(scope)
        if not user:
            return await self.app(scope, receive, send)

        body = await _read_body(receive)
        if body is None:                                     # the browser left before sending the body
            return
        inner = dict(scope)
        inner["query_string"] = rest
        method = scope["method"]
        what = f"{method} {path}"
        key = {"m": method, "p": path, "q": rest.decode("latin-1"),
               "b": hashlib.sha1(body).hexdigest(), "n": len(body)}
        call = calls.start_request(what, key, user, _replay(self.app, inner, body))
        if not call.get("joined"):
            logger.info(f"[background] {what} → call {call['id'][:8]} for {user}")
        msg = ("Already running — joined it" if call.get("joined")
               else "Started in the background")
        resp = JSONResponse(status_code=202, content={"success": True, "message": msg, "data": {"call": call}},
                            headers={"X-Background-Call": call["id"]})
        await resp(scope, receive, send)
