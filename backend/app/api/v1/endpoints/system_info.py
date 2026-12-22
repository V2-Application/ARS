"""
System Info API  (prefix /system)

Tells the UI which code the backend is running: branch, commit, version and
environment for every logged-in user; the code path and database names for
SUPER_ADMIN only. The sidebar compares this with the frontend's own build
info and flags a branch mismatch (e.g. dev frontend talking to main backend).
"""
import os
import subprocess
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user
from app.services import version_service

router = APIRouter(prefix="/system", tags=["System"])

BACKEND_DIR = Path(__file__).resolve().parents[4]   # .../backend
STARTED_AT = datetime.now().astimezone().isoformat(timespec="seconds")


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=BACKEND_DIR, capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


# Read once per process. A --reload restart re-imports this module, so the
# commit stays current in DEV. ARS_BRANCH covers deploys without .git (Azure zip).
GIT_INFO = {
    "branch": os.environ.get("ARS_BRANCH") or _git("rev-parse", "--abbrev-ref", "HEAD") or "unknown",
    "commit": _git("rev-parse", "--short", "HEAD"),
    "commit_date": _git("log", "-1", "--format=%cI"),
}


@router.get("/build-info", response_model=APIResponse)
def build_info(current_user: User = Depends(get_current_user)):
    settings = get_settings()
    data = {
        "app_version": settings.APP_VERSION,
        "environment": settings.APP_ENV,
        **GIT_INFO,
        "release": version_service.running(),            # the version PROD recorded last (What's New), None = none yet
        "records_versions": version_service.is_master(),  # this server is PROD
    }
    if "SUPER_ADMIN" in set(current_user.role_codes):
        db = settings._db()
        data.update({
            "code_path": str(BACKEND_DIR),
            "started_at": STARTED_AT,
            "database": {
                "server": db["server"] + (f",{db['port']}" if db["port"] else ""),
                "system_database": db["system_database"],
                "data_database": db["data_database"],
            },
        })
    return APIResponse(success=True, message="ok", data=data)
