"""
Table views on the server (app.services.ui_prefs): every signed-in user's own view of each table and of
Display for all tables, and the admin defaults every user sees until they set their own.

    GET    /ui-prefs                  defaults + my own views + whether I am an admin (loaded once at sign-in)
    PUT    /ui-prefs/mine             {table_id, prefs, label?, page?}   save my view (any signed-in user)
    DELETE /ui-prefs/mine?table_id=   back to default (my view goes)
    PUT    /ui-prefs/default          {table_id, prefs, label?, page?}   admin only: everyone's default
    DELETE /ui-prefs/default?table_id=                                     admin only: clear a default
    GET    /ui-prefs/defaults         admin only: Settings › Table defaults list
    PUT    /ui-prefs/view             {table_id, name, prefs, shared?, label?, page?}   keep a layout under a name
                                      (shared = published for everyone: admin only)
    DELETE /ui-prefs/view?table_id=&name=&shared=                         delete a named view
    POST   /ui-prefs/columns          {table_id, columns:[{key,label}], table_label?, page?}  a table's columns
                                      for the header directory (any signed-in user's browser, once per session)
    PUT    /ui-prefs/col-names        {items:[{table_id, col_key, name, default_label?, ...}]}  admin only:
                                      shown header names (empty name = back to the default)
    GET    /ui-prefs/columns          admin only: Settings › Header names — every column of every table
Admin = role ADMIN or SUPER_ADMIN (user, 2026-11-19: "only admin user can set default layout").
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user
from app.services import ui_prefs as up

router = APIRouter(prefix="/ui-prefs", tags=["Table views"])


class PrefsBody(BaseModel):
    table_id: str = Field(..., min_length=1, max_length=up.MAX_ID)
    prefs: Dict[str, Any]
    label: Optional[str] = None
    page: Optional[str] = None


class ViewBody(BaseModel):
    table_id: str = Field(..., min_length=1, max_length=up.MAX_ID)
    name: str = Field(..., min_length=1, max_length=200)
    prefs: Dict[str, Any]
    shared: bool = False
    label: Optional[str] = None
    page: Optional[str] = None


class ColumnsBody(BaseModel):
    table_id: str = Field(..., min_length=1, max_length=up.MAX_ID)
    columns: List[Dict[str, Any]]
    table_label: Optional[str] = None
    page: Optional[str] = None


class ColNamesBody(BaseModel):
    items: List[Dict[str, Any]]


def _admin(user: User) -> None:
    if not up.is_admin(user):
        raise HTTPException(status_code=403, detail="Only an admin (ADMIN / SUPER_ADMIN) can change the default layout.")


@router.get("", response_model=APIResponse)
def load(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, data=up.load(current_user), message="table views")


# access: open — any signed-in user saves their own view of a table (no one else's)
@router.put("/mine", response_model=APIResponse)
def save_mine(body: PrefsBody, current_user: User = Depends(get_current_user)):
    try:
        up.save_mine(current_user, body.table_id, body.prefs, body.label, body.page)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, message="Saved as your view")


# access: open — any signed-in user removes their own view (back to the default)
@router.delete("/mine", response_model=APIResponse)
def clear_mine(table_id: str, current_user: User = Depends(get_current_user)):
    n = up.clear_mine(current_user, table_id)
    return APIResponse(success=True, data={"removed": n}, message="Back to default")


@router.put("/default", response_model=APIResponse)
def save_default(body: PrefsBody, current_user: User = Depends(get_current_user)):
    _admin(current_user)
    try:
        up.save_default(current_user, body.table_id, body.prefs, body.label, body.page)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, message="Saved as everyone's default")


@router.delete("/default", response_model=APIResponse)
def clear_default(table_id: str, current_user: User = Depends(get_current_user)):
    _admin(current_user)
    n = up.clear_default(current_user, table_id)
    return APIResponse(success=True, data={"removed": n}, message="Default cleared")


# access: open — any signed-in user keeps their own named views; publishing for everyone is admin only
@router.put("/view", response_model=APIResponse)
def save_view(body: ViewBody, current_user: User = Depends(get_current_user)):
    if body.shared:
        _admin(current_user)
    try:
        views = up.save_view(current_user, body.table_id, body.name, body.prefs, body.shared, body.label, body.page)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data={"views": views},
                       message="View published for everyone" if body.shared else "View saved")


# access: open — any signed-in user deletes their own named views; a published one is admin only
@router.delete("/view", response_model=APIResponse)
def delete_view(table_id: str, name: str, shared: bool = False, current_user: User = Depends(get_current_user)):
    if shared:
        _admin(current_user)
    try:
        found = up.delete_view(current_user, table_id, name, shared)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data={"removed": int(found)}, message="View deleted" if found else "No such view")


# The header directory learns a table's columns from any signed-in user's browser; it never changes a shown name.
# access: open — any signed-in user's browser reports the columns of the tables it draws
@router.post("/columns", response_model=APIResponse)
def report_columns(body: ColumnsBody, current_user: User = Depends(get_current_user)):
    try:
        n = up.report_columns(body.table_id, body.columns, body.table_label, body.page)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data={"changed": n}, message="columns noted")


@router.put("/col-names", response_model=APIResponse)
def set_col_names(body: ColNamesBody, current_user: User = Depends(get_current_user)):
    _admin(current_user)
    try:
        n = up.set_col_names(current_user, body.items)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data={"changed": n, "col_names": up.col_names()}, message=f"{n} header names saved")


@router.get("/columns", response_model=APIResponse)
def list_columns(current_user: User = Depends(get_current_user)):
    _admin(current_user)
    rows = up.list_columns()
    return APIResponse(success=True, data=rows, message=f"{len(rows)} columns")


@router.get("/defaults", response_model=APIResponse)
def defaults(current_user: User = Depends(get_current_user)):
    _admin(current_user)
    rows = up.list_defaults()
    return APIResponse(success=True, data=rows, message=f"{len(rows)} defaults")
