"""
Background calls — the shared status and answer routes (prefix /calls).

Any API request sent with `?background=true` is answered at once with a call
(app/middleware/background_calls.py); the 1SZ Plan-a-run calls start their own
(sz1.py). Both are read here:

  GET /calls/{id}         running (seconds so far) · done · failed — polled every 1–2 s
  GET /calls/{id}/result  the answer: a replayed request comes back exactly as
                          its endpoint gave it (status, headers, JSON or file);
                          a 1SZ call's value comes back as {success, data}

Only the user who started a call can read it. Why: arsv3 sits behind
Cloudflare, which ends any request after 100 s (error 524).
Spec: frontend/public/docs/manual/start.md › Long requests (background calls).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response

from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user
from app.services import background_calls as calls

router = APIRouter(prefix="/calls", tags=["Background calls"])

GONE = ("The server no longer has this request (it ended over 15 minutes ago, or the server "
        "restarted). Check whether it took effect before pressing the button again.")
# headers the replay sets itself
_SKIP = {b"content-length", b"transfer-encoding", b"connection", b"date", b"server"}


def _uname(user: User) -> str:
    """The same name the background middleware reads from the token (`sub`)."""
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


@router.get("/{call_id}", response_model=APIResponse)
def call_status(call_id: str, current_user: User = Depends(get_current_user)):
    """running (seconds so far), done (a 1SZ call's value, or a request's status /
    type / size) or failed (the message and its HTTP status)."""
    c = calls.get(call_id, _uname(current_user))
    if c is None:
        raise HTTPException(404, detail=GONE)
    return APIResponse(data=c)


# access: open — only the starter's own call; the endpoint it replays ran its own access check (EXPORT etc.)
@router.get("/{call_id}/result")
def call_result(call_id: str, current_user: User = Depends(get_current_user)):
    """The call's answer, as its endpoint gave it. 409 while it still runs."""
    a = calls.answer(call_id, _uname(current_user))
    if a is None:
        raise HTTPException(404, detail=GONE)
    if a["state"] == "running":
        raise HTTPException(409, detail=f"{a['what']} is still running")
    if a["state"] == "failed":
        return JSONResponse(status_code=a["status"] or 500, content={"detail": a["error"]})
    reply = a["reply"]
    if reply is None:                                        # a thread call (1SZ): its value
        return JSONResponse(content=jsonable_encoder({"success": True, "message": "", "data": a["result"]}))
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in reply.headers if k.lower() not in _SKIP}
    media = headers.pop("content-type", None) or headers.pop("Content-Type", None)
    if reply.path:
        return FileResponse(reply.path, status_code=reply.status, headers=headers, media_type=media)
    return Response(content=reply.body, status_code=reply.status, headers=headers, media_type=media)
