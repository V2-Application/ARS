"""
History & Archive API  (prefix /history-archive) — Settings › History & Archive.

Per-table X (approved runs kept in the history table) and Y (days the archive
keeps a run), the session register, the run log and the change log; Preview
(what the move would do, changes nothing) and Run now (the nightly move on
this server, in the background). SUPER_ADMIN only, like Business Rules.

The one-time switch of a table stays a by-hand step (scripts/042_history_archive.py).
"""
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireRoles
from app.services import history_archive as ha
from app.services import history_policy as hp
from app.services.business_rules import rule_flag, rule_value

router = APIRouter(prefix="/history-archive", tags=["History & Archive"])
SA = RequireRoles(["SUPER_ADMIN"])


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


class PolicyUpdate(BaseModel):
    HOT_KEEP_SESSIONS: Optional[Any] = None
    ARCHIVE_KEEP_DAYS: Optional[Any] = None
    IS_ON: Optional[bool] = None
    REMARKS: Optional[str] = None
    TABLE_GROUP: Optional[str] = None
    SORT_ORDER: Optional[Any] = None
    # fields the client sends on purpose (ARCHIVE_KEEP_DAYS may be set to blank = keep for ever)
    fields: List[str] = []


class PolicyAdd(BaseModel):
    TABLE_NAME: str
    MODE: str = "SPLIT"
    KEY_COL: Optional[str] = None
    DATE_COL: Optional[str] = None
    TABLE_GROUP: Optional[str] = None
    HOT_KEEP_SESSIONS: Optional[Any] = None
    ARCHIVE_KEEP_DAYS: Optional[Any] = None
    REMARKS: Optional[str] = None


class TablesBody(BaseModel):
    tables: Optional[List[str]] = None


@router.get("", response_model=APIResponse)
def overview(current_user: User = Depends(SA)):
    eng = get_data_engine()
    with eng.connect() as conn:
        rows = ha.status(conn)
        window = ha.revert_window(conn)
    return APIResponse(success=True, message=f"{len(rows)} table(s)", data={
        "policies": rows,
        "revert_window": window,
        "rules": {
            "HIST_ARCHIVE_ON": rule_flag("HIST_ARCHIVE_ON", default=False),
            "HIST_ARCHIVE_HOUR": int(rule_value("HIST_ARCHIVE_HOUR", 5) or 5),
            "HIST_ARCHIVE_BUDGET_MIN": int(float(rule_value("HIST_ARCHIVE_BUDGET_MIN", 120) or 120)),
        },
        "run_state": ha.run_state(),
        "busy": ha.busy(eng),
    })


@router.put("/policies/{table}", response_model=APIResponse)
def update_policy(table: str, body: PolicyUpdate, current_user: User = Depends(SA)):
    data = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    sent = set(data.pop("fields") or [])
    changes = {k: v for k, v in data.items() if k in sent or (v is not None and k in hp.EDITABLE)}
    if not changes:
        raise HTTPException(400, detail="nothing to update")
    try:
        with get_data_engine().connect() as conn:
            res = hp.update_policy(conn, table, changes, _uname(current_user))
    except LookupError as e:
        raise HTTPException(404, detail=str(e))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    n = len(res["changed"])
    return APIResponse(success=True, message=f"{n} change(s) saved" if n else "Nothing changed", data=res)


@router.post("/policies", response_model=APIResponse)
def add_policy(body: PolicyAdd, current_user: User = Depends(SA)):
    data = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    try:
        with get_data_engine().connect() as conn:
            row = hp.add_policy(conn, data, _uname(current_user))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    return APIResponse(success=True, message=f"{row['TABLE_NAME']} added (off)", data={"policy": row})


@router.get("/sessions", response_model=APIResponse)
def sessions(table: Optional[str] = None, location: Optional[str] = None, limit: int = 5000,
             current_user: User = Depends(SA)):
    if location and location not in hp.LOCATIONS:
        raise HTTPException(400, detail=f"location must be one of {', '.join(hp.LOCATIONS)}")
    with get_data_engine().connect() as conn:
        items = hp.register_rows(conn, table, location, limit=min(max(limit, 1), 20000))
    return APIResponse(success=True, message=f"{len(items)} row(s)", data={"items": items})


@router.get("/runs", response_model=APIResponse)
def runs(table: Optional[str] = None, limit: int = 500, current_user: User = Depends(SA)):
    with get_data_engine().connect() as conn:
        items = hp.run_log(conn, table, limit=min(max(limit, 1), 5000))
    return APIResponse(success=True, message=f"{len(items)} row(s)", data={"items": items})


@router.get("/changes", response_model=APIResponse)
def changes(table: Optional[str] = None, limit: int = 1000, current_user: User = Depends(SA)):
    with get_data_engine().connect() as conn:
        items = hp.policy_log(conn, table, limit=min(max(limit, 1), 5000))
    return APIResponse(success=True, message=f"{len(items)} row(s)", data={"items": items})


@router.post("/preview", response_model=APIResponse)
def preview(body: TablesBody, current_user: User = Depends(SA)):
    """What a move would do to every (or the chosen) table, on or off. Changes
    nothing except one PREVIEW line per table in the run log."""
    res = ha.move_to_archive(get_data_engine(), dry_run=True, tables=body.tables,
                             user=_uname(current_user), only_on=False)
    return APIResponse(success=True, message="preview", data=res)


@router.post("/run", response_model=APIResponse)
def run_now(body: TablesBody, current_user: User = Depends(SA)):
    res = ha.start_run(body.tables, _uname(current_user))
    if not res.get("started"):
        raise HTTPException(409, detail=res.get("error") or "not started")
    return APIResponse(success=True, message="Run started", data=res)


@router.get("/run-state", response_model=APIResponse)
def run_state(current_user: User = Depends(SA)):
    return APIResponse(success=True, message="ok", data=ha.run_state())
