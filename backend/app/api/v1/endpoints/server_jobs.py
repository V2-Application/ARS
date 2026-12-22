"""
Server API  (prefix /server) — Settings › Server: the second process (core/process_role.py, services/job_queue.py).

GET  /server/status          one process or two, is the jobs process running, what waits (ADMIN / SUPER_ADMIN)
GET  /server/jobs            the jobs handed over in the last days
PUT  /server/second-process  the switch, for the next restart (SUPER_ADMIN)
PUT  /server/version-master  this server is PROD: it records the versions shown on What's New (SUPER_ADMIN)
POST /server/jobs/{id}/send-again   a failed mail once more (ADMIN / SUPER_ADMIN)
"""
import os
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel

from app.core import process_role, server_env
from app.core.ist_time import ist_iso
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireRoles
from app.services import job_queue as jq
from app.services import version_service

router = APIRouter(prefix="/server", tags=["Server"])
ADMINS = RequireRoles(["ADMIN", "SUPER_ADMIN"])
SA = RequireRoles(["SUPER_ADMIN"])


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


def _status(fresh: bool = False) -> Dict[str, Any]:
    on, want = process_role.role() == "pages", process_role.wanted()
    out: Dict[str, Any] = {
        "host": server_env.host_name(), "two": on, "wanted": want, "restart_needed": on != want,
        "fixed": server_env.source(process_role.SWITCH_KEY) == "process",
        "pages": {"pid": os.getpid(), "started_at": ist_iso(process_role.since()) if process_role.since() else None},
        "jobs": None,
        "version_master": version_service.is_master(),
        "version_master_fixed": server_env.source(version_service.SWITCH_KEY) == "process"}
    if on:                                      # off: no query at all, every admin's page asks this
        s = jq.server_state(0 if fresh else 5.0)
        out["jobs"] = {**{k: s[k] for k in ("alive", "pid", "waiting", "running", "oldest_wait_seconds", "failed_mails")},
                       "started_at": ist_iso(s["started_at"]) if s["started_at"] else None,
                       "seen_at": ist_iso(s["seen_at"]) if s["seen_at"] else None}
    return out


@router.get("/status", response_model=APIResponse)
def status(fresh: bool = False, current_user: User = Depends(ADMINS)):
    """fresh = read now (Settings › Server, next to its list); the note on every page may be 5 s old."""
    return APIResponse(success=True, message="ok", data=_status(fresh))


@router.get("/jobs", response_model=APIResponse)
def jobs(days: int = 7, current_user: User = Depends(ADMINS)):
    rows = jq.list_jobs(max(1, min(days, jq.KEEP_DAYS))) if jq.has_tables() else []
    for r in rows:
        r["KIND_LABEL"] = jq.KIND_LABEL.get(r["KIND"], r["KIND"])
        for k in ("CREATED_AT", "STARTED_AT", "ENDED_AT"):
            r[k] = ist_iso(r[k]) if r[k] else None
    return APIResponse(success=True, message=f"{len(rows)} job(s)", data=rows)


class SwitchReq(BaseModel):
    on: bool


@router.put("/second-process", response_model=APIResponse)
def switch(body: SwitchReq, current_user: User = Depends(SA)):
    """Writes JOBS_PROCESS into this server's .env. Nothing changes before the next restart."""
    host, key = server_env.host_name(), process_role.SWITCH_KEY
    if server_env.source(key) == "process":
        raise HTTPException(400, detail=f"{key} is set where the backend of {host} is started, so it can't be changed here.")
    if body.on:
        try:
            jq.ensure_tables()
        except Exception as e:
            raise HTTPException(500, detail=f"Not switched on: the queue tables could not be made ({e}).")
    try:
        server_env.write_values({key: "true" if body.on else "false"})
    except (OSError, ValueError) as e:
        raise HTTPException(500, detail=f"{server_env.ENV_FILE} couldn't be written: {e}")
    logger.warning(f"[settings] {key}={'true' if body.on else 'false'} on {host} by {_uname(current_user)}")
    s = _status()
    msg = (f"Saved. It is {'on' if body.on else 'off'} after the next restart of ARS on {host} (START_SERVERS.cmd restart)."
           if s["restart_needed"] else "Saved. Nothing changes: ARS already runs this way.")
    return APIResponse(success=True, message=msg, data=s)


@router.put("/version-master", response_model=APIResponse)
def version_master(body: SwitchReq, current_user: User = Depends(SA)):
    """Writes VERSION_MASTER into this server's .env. Switched on, the version of the code running now is recorded at
    once, so nobody has to restart for the first one."""
    host, key = server_env.host_name(), version_service.SWITCH_KEY
    if server_env.source(key) == "process":
        raise HTTPException(400, detail=f"{key} is set where the backend of {host} is started, so it can't be changed here.")
    try:
        server_env.write_values({key: "true" if body.on else "false"})
    except (OSError, ValueError) as e:
        raise HTTPException(500, detail=f"{server_env.ENV_FILE} couldn't be written: {e}")
    logger.warning(f"[settings] {key}={'true' if body.on else 'false'} on {host} by {_uname(current_user)}")
    if not body.on:
        return APIResponse(success=True, message=f"Saved. {host} records no versions any more.", data=_status())
    try:
        got = version_service.record()
    except Exception as e:
        logger.exception("version could not be recorded")
        raise HTTPException(500, detail=f"Switched on, but the version could not be recorded now ({e}). It is tried again at the next start.")
    msg = (f"Saved. Version {got['version']} is recorded with {got['features']} feature(s)." if got["kind"] == "NEW"
           else f"Saved. {host} runs version {got['version'] or 'from before the first one'}.")
    return APIResponse(success=True, message=msg, data=_status())


@router.post("/jobs/{job_id}/send-again", response_model=APIResponse)
def send_again(job_id: int, current_user: User = Depends(ADMINS)):
    if process_role.role() != "pages":
        raise HTTPException(409, detail="The second process is off, so nobody would send it.")
    if not jq.send_again(job_id):
        raise HTTPException(409, detail="Only a failed mail can be sent again. Refresh the list: it may be sent already.")
    logger.info(f"[jobs] #{job_id}: mail sent again by {_uname(current_user)}")
    return APIResponse(success=True, message="The mail is sent again.", data={"job_id": job_id})
