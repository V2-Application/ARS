"""
Snowflake Configuration API  (prefix /settings/snowflake)

The single app-wide Snowflake connection (Settings → Snowflake). Used by both
the SAP module's Snowflake door and the Report Generation engine/scheduler.

Two values on that page belong to the server that serves it and are saved in
its backend/.env, not in the shared row: the private key file path
(SNOWFLAKE_PRIVATE_KEY_PATH) and "Run scheduled jobs on this server"
(SCHEDULERS_ENABLED, applied live by app.services.background_duties).
"""
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel

from app.core import server_env
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user, RequireAccess
from app.models.rbac import User
from app.services import snowflake_config_service as svc
from app.services.snowflake_config_service import SnowflakeError

router = APIRouter(prefix="/settings/snowflake", tags=["Snowflake"])


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


def _roles(user: User) -> set:
    return set(getattr(user, "role_codes", []) or [])


def _require_admin(user: User) -> None:
    if not ({"SUPER_ADMIN", "ADMIN"} & _roles(user)):
        raise HTTPException(403, detail="Snowflake administration is restricted to admins")


class SnowflakeConfigReq(BaseModel):
    account: Optional[str] = None
    user: Optional[str] = None
    auth: Optional[str] = "keypair"          # keypair | password
    private_key_path: Optional[str] = None
    private_key_pwd: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None
    warehouse: Optional[str] = None
    database: Optional[str] = None
    schema: Optional[str] = None
    enabled: Optional[bool] = False
    schedulers_enabled: Optional[bool] = None   # this server's .env; None = leave as is


@router.get("/config", response_model=APIResponse)
def get_config(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data=svc.get_config())


# App Settings › Snowflake connection — SUPER_ADMIN only until ticked in Settings → Roles
# (follow OFF), as before. Test / list tables stay with the ADMIN role (read-only probes).
@router.put("/config", response_model=APIResponse)
def save_config(body: SnowflakeConfigReq,
                current_user: User = Depends(RequireAccess("APP_SETTINGS", "SNOWFLAKE"))):
    payload = body.model_dump()
    want = payload.pop("schedulers_enabled", None)
    key = server_env.SCHEDULERS_KEY
    host = server_env.host_name()
    change = want is not None and bool(want) != server_env.read_bool(key, True)
    if change and server_env.source(key) == "process":
        raise HTTPException(400, detail=(
            f"SCHEDULERS_ENABLED is set as an environment variable of the backend process on "
            f"{host}, so .env can't change it. Change it where the backend is started."))
    try:
        cfg = svc.save_config(payload, user=_uname(current_user))
    except SnowflakeError as e:
        raise HTTPException(400, detail=str(e))
    msg = "Snowflake settings saved"
    if change:
        try:
            server_env.write_values({key: "true" if want else "false"})
        except (OSError, ValueError) as e:
            raise HTTPException(500, detail=f"Snowflake settings saved, but {server_env.ENV_FILE} "
                                            f"couldn't be written: {e}")
        who = _uname(current_user)
        logger.warning(f"[settings] SCHEDULERS_ENABLED={'true' if want else 'false'} on {host} by {who}")
        from app.services import background_duties
        background_duties.apply(bool(want), f"Settings → Snowflake by {who}")
        msg += f"; scheduled jobs turned {'on' if want else 'off'} on {host}"
        cfg = svc.get_config()
    return APIResponse(success=True, message=msg, data=cfg)


@router.post("/test", response_model=APIResponse)
def test(current_user: User = Depends(get_current_user)):
    _require_admin(current_user)
    res = svc.test_connection()
    return APIResponse(success=res.get("success", False),
                       message=res.get("message", ""), data=res)


@router.get("/tables", response_model=APIResponse)
def tables(database: Optional[str] = None, schema: Optional[str] = None,
           like: Optional[str] = None, current_user: User = Depends(get_current_user)):
    _require_admin(current_user)
    try:
        res = svc.list_tables(database=database, schema=schema, like=like)
        return APIResponse(success=True, message=f"{len(res['rows'])} table(s)",
                           data={"columns": res["columns"], "rows": res["rows"]})
    except SnowflakeError as e:
        raise HTTPException(400, detail=str(e))
