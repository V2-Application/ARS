"""
User Management API Endpoints
"""
import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typing import List, Optional, Union

from fastapi import Request
from loguru import logger

from app.database.session import get_db
from app.schemas.auth import UserCreate, UserUpdate, UserResponse, UserListResponse
from app.schemas.common import APIResponse
from app.services.auth_service import AuthService
from app.security.dependencies import get_current_user, RequirePermissions, require_access
from app.models.rbac import User, UserRole
from app.services import user_fields

router = APIRouter(prefix="/users", tags=["User Management"])


def _integrity_text(e: IntegrityError) -> str:
    """'Violation of UNIQUE KEY … duplicate key value is (x)' → a sentence for the toast."""
    msg = str(getattr(e, "orig", e))
    m = re.search(r"duplicate key value is \((.*?)\)", msg)
    if m:
        return f"'{m.group(1)}' is already used by another user"
    return "Not saved — the database refused the change: " + msg.split("(SQLExecDirectW)")[0][-300:]


class UserFieldIn(BaseModel):
    model_config = {"extra": "ignore"}
    label: Optional[str] = None
    field_type: Optional[str] = None                  # text | choice | number | date
    options: Optional[Union[List[str], str]] = None   # choice: one per line (or a list)
    is_required: Optional[bool] = None
    show_in_table: Optional[bool] = None
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None


class FieldOrderIn(BaseModel):
    ids: List[int]


class RenameValueIn(BaseModel):
    old_value: str
    new_value: str


@router.post(
    "",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_CREATE"]))],
)
def create_user(
    body: UserCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a new user (requires ADMIN_USERS_CREATE permission)."""
    try:
        service = AuthService(db)
        user = service.create_user(body, created_by=current_user.username)
        return APIResponse(data=user.model_dump(), message="User created successfully")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_integrity_text(e))



@router.get(
    "",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))],
)
def list_users(
    page: Optional[int] = Query(None, ge=1, description="Page number (optional)"),
    page_size: Optional[int] = Query(None, ge=1, le=1000),
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """List all users with pagination and search. Accepts page and page_size as optional query params."""
    # Default values if missing or empty
    if page is None:
        page = 1
    if page_size is None:
        page_size = 50
    service = AuthService(db)
    result = service.list_users(page=page, page_size=page_size, search=search)
    return APIResponse(data=result)


# ── extra fields (Department, Designation …) — declared before /{user_id} ──────

def _fields_admin(user: User):
    require_access(user, "ADMIN_USERS", "FIELDS", "Adding / changing user fields")


@router.get(
    "/fields",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))],
)
def list_user_fields(db: Session = Depends(get_db)):
    """Every extra field (hidden ones too) + each field's saved values with how many users have them
    (what the user form suggests while typing)."""
    return APIResponse(data=user_fields.list_fields(db))


@router.post("/fields", response_model=APIResponse,
             dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))])
def create_user_field(body: UserFieldIn, current_user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _fields_admin(current_user)
    try:
        f = user_fields.create_field(db, body.model_dump(exclude_unset=True), current_user.username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(data=f, message=f"Field '{f['label']}' added")


@router.post("/fields/order", response_model=APIResponse,
             dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))])
def order_user_fields(body: FieldOrderIn, current_user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _fields_admin(current_user)
    user_fields.reorder_fields(db, body.ids, current_user.username)
    return APIResponse(message="Order saved")


@router.put("/fields/{field_id}", response_model=APIResponse,
            dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))])
def update_user_field(field_id: int, body: UserFieldIn, current_user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _fields_admin(current_user)
    try:
        f = user_fields.update_field(db, field_id, body.model_dump(exclude_unset=True), current_user.username)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(data=f, message=f"Field '{f['label']}' saved")


@router.delete("/fields/{field_id}", response_model=APIResponse,
               dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))])
def delete_user_field(field_id: int, current_user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _fields_admin(current_user)
    try:
        n = user_fields.delete_field(db, field_id, current_user.username)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data={"values_removed": n}, message=f"Field deleted ({n} user value(s) removed)")


@router.post("/fields/{field_id}/rename-value", response_model=APIResponse,
             dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))])
def rename_user_field_value(field_id: int, body: RenameValueIn,
                            current_user: User = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """One saved value → another for every user who has it (to make spellings uniform)."""
    _fields_admin(current_user)
    try:
        n = user_fields.rename_value(db, field_id, body.old_value, body.new_value, current_user.username)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(data={"users": n}, message=f"Renamed for {n} user(s)")


@router.get(
    "/{user_id}",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_READ"]))],
)
def get_user(user_id: int, db: Session = Depends(get_db)):
    """Get user by ID."""
    service = AuthService(db)
    user = service.get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return APIResponse(data=user.model_dump())


@router.put(
    "/{user_id}",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_UPDATE"]))],
)
def update_user(
    user_id: int,
    body: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update user details. Switching a user active / inactive also needs Users › Active / Inactive."""
    if body.is_active is not None:
        target = db.query(User).filter(User.id == user_id).first()
        if target is not None and bool(target.is_active) != body.is_active:
            require_access(current_user, "ADMIN_USERS", "STATUS",
                           "Activating / deactivating a user")
    try:
        service = AuthService(db)
        user = service.update_user(user_id, body, updated_by=current_user.username)
        return APIResponse(data=user.model_dump(), message="User updated successfully")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_integrity_text(e))


@router.post(
    "/{user_id}/unlock",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_UPDATE"]))],
)
def unlock_user(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Unlock a locked user account."""
    try:
        service = AuthService(db)
        service.unlock_user(user_id, unlocked_by=current_user.username)
        return APIResponse(message="User unlocked successfully")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.delete(
    "/{user_id}",
    response_model=APIResponse,
    dependencies=[Depends(RequirePermissions(["ADMIN_USERS_DELETE"]))],
)
def delete_user(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Hard delete a user and all related records."""
    from sqlalchemy import text

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.username == "superadmin":
        raise HTTPException(status_code=400, detail="Cannot delete superadmin")
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")

    username = user.username
    # Delete all related records first (foreign keys)
    db.execute(text("DELETE FROM rls_user_store_access WHERE user_id = :uid"), {"uid": user_id})
    db.execute(text("DELETE FROM rls_user_region_access WHERE user_id = :uid"), {"uid": user_id})
    db.execute(text("DELETE FROM rbac_user_roles WHERE user_id = :uid"), {"uid": user_id})
    db.execute(text("DELETE FROM rbac_user_field_values WHERE user_id = :uid"), {"uid": user_id})
    db.execute(text("UPDATE audit_log SET changed_by = :name WHERE changed_by = (SELECT username FROM rbac_users WHERE id = :uid)"), {"name": f"[deleted]{username}", "uid": user_id})
    db.execute(text("DELETE FROM rbac_users WHERE id = :uid"), {"uid": user_id})
    db.commit()
    return APIResponse(message=f"User '{username}' deleted permanently")
