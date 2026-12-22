"""
What's New API  (prefix /release-notes)

Versions (2026-12-16, services/version_service.py): PROD records one at the first start after a code pull, with the
feature notes of backend/release_notes/. Everybody signed in reads them; SUPER_ADMIN corrects a text, adds a missing
feature and sees the checks.

  GET    /versions                      every version with its counts, the running one, going back to older code
  GET    /versions/{id}                 its features (+ checks and "after the deploy" for SUPER_ADMIN)
  GET    /waiting                       notes in this code that PROD has not recorded yet (SUPER_ADMIN)
  POST   /versions/{id}/features        add one by hand
  PUT / DELETE /features/{id}           correct / take off the page

Older notes (until 2026-07-24): /entries and /days, a note per day, kept as they are.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from loguru import logger

from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user, RequireRoles
from app.models.rbac import User
from app.services import release_notes_service as svc
from app.services import version_service as versions

router = APIRouter(prefix="/release-notes", tags=["Release Notes"])

# Everybody signed in reads What's New; recording / editing / removing is for super admins.
SUPERADMIN = RequireRoles(["SUPER_ADMIN"])


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


class FeatureReq(BaseModel):
    type: str
    module: str
    title: str
    what: str
    example: Optional[str] = None
    where: Optional[str] = None
    status: Optional[str] = None
    after: Optional[str] = None


def _save(fn, message: str):
    """A refused text = 400, a feature that is gone = 404, both with the reason."""
    try:
        return APIResponse(success=True, message=message, data=fn())
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except LookupError as e:
        raise HTTPException(404, detail=str(e))


@router.get("/versions", response_model=APIResponse)
def list_versions(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data={**versions.versions(), "records_here": versions.is_master()})


@router.get("/versions/{version_id}", response_model=APIResponse)
def version_detail(version_id: int, current_user: User = Depends(get_current_user)):
    d = versions.detail(version_id, admin="SUPER_ADMIN" in set(current_user.role_codes))
    if d is None:
        raise HTTPException(404, detail="This version does not exist")
    return APIResponse(success=True, message="ok", data=d)


@router.get("/waiting", response_model=APIResponse)
def waiting(current_user: User = Depends(SUPERADMIN)):
    items = versions.waiting()
    return APIResponse(success=True, message=f"{len(items)} feature(s)", data=items)


@router.post("/versions/{version_id}/features", response_model=APIResponse)
def add_feature(version_id: int, body: FeatureReq, current_user: User = Depends(SUPERADMIN)):
    return _save(lambda: {"id": versions.add_feature(version_id, body.model_dump(), _uname(current_user))}, "Feature added")


@router.put("/features/{feature_id}", response_model=APIResponse)
def update_feature(feature_id: int, body: FeatureReq, current_user: User = Depends(SUPERADMIN)):
    return _save(lambda: versions.update_feature(feature_id, body.model_dump(), _uname(current_user)), "Feature saved")


@router.delete("/features/{feature_id}", response_model=APIResponse)
def hide_feature(feature_id: int, current_user: User = Depends(SUPERADMIN)):
    return _save(lambda: versions.hide_feature(feature_id, _uname(current_user)), "Feature taken off the page")


# ── older notes, one per day ─────────────────────────────────────────────────
class EntryReq(BaseModel):
    note_date: Optional[str] = None       # defaults to today
    area: str = "General"
    title: str
    detail: Optional[str] = None
    example: Optional[str] = None
    emoji: Optional[str] = None
    marker: Optional[str] = "✅"
    tag: Optional[str] = None
    sort_order: Optional[int] = None


@router.get("/entries", response_model=APIResponse)
def list_entries(date_from: Optional[str] = None, date_to: Optional[str] = None,
                 area: Optional[str] = None, limit: int = 2000,
                 current_user: User = Depends(get_current_user)):
    items = svc.list_entries(date_from=date_from, date_to=date_to, area=area, limit=limit)
    return APIResponse(success=True, message=f"{len(items)} entry(ies)",
                       data={"items": items, "days": svc.list_days()})


@router.get("/days", response_model=APIResponse)
def list_days(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data={"items": svc.list_days()})


@router.post("/entries", response_model=APIResponse)
def add_entry(body: EntryReq, current_user: User = Depends(SUPERADMIN)):
    try:
        res = svc.add_entry(note_date=body.note_date, area=body.area, title=body.title,
                            detail=body.detail, example=body.example, emoji=body.emoji,
                            marker=body.marker or "✅", tag=body.tag, sort_order=body.sort_order,
                            user=_uname(current_user))
        return APIResponse(success=True, message="Change recorded", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("release-notes add failed")
        raise HTTPException(500, detail=str(e))


@router.put("/entries/{entry_id}", response_model=APIResponse)
def update_entry(entry_id: int, body: EntryReq, current_user: User = Depends(SUPERADMIN)):
    svc.update_entry(entry_id, note_date=body.note_date, area=body.area, title=body.title,
                     detail=body.detail, example=body.example, emoji=body.emoji,
                     marker=body.marker, tag=body.tag, sort_order=body.sort_order)
    return APIResponse(success=True, message="Updated", data={"id": entry_id})


@router.delete("/entries/{entry_id}", response_model=APIResponse)
def delete_entry(entry_id: int, current_user: User = Depends(SUPERADMIN)):
    svc.delete_entry(entry_id)
    return APIResponse(success=True, message=f"Removed entry {entry_id}", data=None)
