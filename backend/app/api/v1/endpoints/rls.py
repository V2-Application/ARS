"""
Row-Level Security Management API
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import List, Optional

from app.database.session import get_db
from app.schemas.auth import StoreAccessCreate, RegionAccessCreate, ColumnRestrictionCreate
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user, RequireAccess
from app.models.rbac import Role, User, UserRole
from app.models.rls import (UserStoreAccess, UserRegionAccess, UserCategoryAccess, ColumnRestriction, Store,
                            TableRoleAccess, ScopeRule)
from app.services import rls_scope
from app.audit.service import AuditService

router = APIRouter(prefix="/rls", tags=["Row-Level Security"])

# Settings → Row-Level Security page actions (all were ADMIN_RLS_MANAGE, its VIEW code).
GRANT = RequireAccess("RLS", "CREATE")
EDIT = RequireAccess("RLS", "EDIT")
REVOKE = RequireAccess("RLS", "DELETE")


# ============================================================================
# Store Access
# ============================================================================

@router.post("/store-access", response_model=APIResponse)
def assign_store_access(
    body: StoreAccessCreate,
    current_user: User = Depends(GRANT),
    db: Session = Depends(get_db),
):
    """Assign store-level access to a user."""
    added = 0
    for code in body.store_codes:
        existing = db.query(UserStoreAccess).filter(
            UserStoreAccess.user_id == body.user_id,
            UserStoreAccess.store_code == code,
        ).first()
        if existing:
            existing.is_active = True
            existing.access_level = body.access_level
        else:
            db.add(UserStoreAccess(
                user_id=body.user_id, store_code=code,
                access_level=body.access_level, granted_by=current_user.username,
            ))
            added += 1
    db.commit()

    AuditService(db).log(
        table_name="rls_user_store_access", action_type="INSERT",
        changed_by=current_user.username,
        new_data={"user_id": body.user_id, "stores": body.store_codes},
        row_count=added,
    )
    db.commit()

    rls_scope.clear_cache()
    return APIResponse(message=f"Store access granted for {len(body.store_codes)} stores")


@router.get("/store-access/{user_id}", response_model=APIResponse)
def get_user_store_access(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Get store access for a user."""
    records = db.query(UserStoreAccess).filter(
        UserStoreAccess.user_id == user_id, UserStoreAccess.is_active == True
    ).all()
    return APIResponse(data=[
        {"store_code": r.store_code, "access_level": r.access_level}
        for r in records
    ])


@router.delete("/store-access/{user_id}/{store_code}", response_model=APIResponse)
def revoke_store_access(
    user_id: int,
    store_code: str,
    current_user: User = Depends(REVOKE),
    db: Session = Depends(get_db),
):
    """Revoke store access from a user."""
    record = db.query(UserStoreAccess).filter(
        UserStoreAccess.user_id == user_id,
        UserStoreAccess.store_code == store_code,
    ).first()
    if record:
        record.is_active = False
        db.commit()
    rls_scope.clear_cache()
    return APIResponse(message="Store access revoked")


# ============================================================================
# Region Access
# ============================================================================

@router.post("/region-access", response_model=APIResponse)
def assign_region_access(
    body: RegionAccessCreate,
    current_user: User = Depends(GRANT),
    db: Session = Depends(get_db),
):
    """Assign region-level access to a user."""
    record = UserRegionAccess(
        user_id=body.user_id,
        region=body.region,
        hub=body.hub,
        division=body.division,
        business_unit=body.business_unit,
        access_level=body.access_level,
        granted_by=current_user.username,
    )
    db.add(record)
    db.commit()
    rls_scope.clear_cache()
    return APIResponse(message="Region access granted")


@router.get("/region-access/{user_id}", response_model=APIResponse)
def get_user_region_access(
    user_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Get region access for a user."""
    records = db.query(UserRegionAccess).filter(
        UserRegionAccess.user_id == user_id, UserRegionAccess.is_active == True
    ).all()
    return APIResponse(data=[
        {
            "id": r.id, "region": r.region, "hub": r.hub,
            "division": r.division, "business_unit": r.business_unit,
            "access_level": r.access_level,
        }
        for r in records
    ])


# ============================================================================
# Column Restrictions
# ============================================================================

@router.post("/column-restrictions", response_model=APIResponse)
def create_column_restriction(
    body: ColumnRestrictionCreate,
    current_user: User = Depends(EDIT),
    db: Session = Depends(get_db),
):
    """Create or update a column-level restriction."""
    existing = db.query(ColumnRestriction).filter(
        ColumnRestriction.table_name == body.table_name,
        ColumnRestriction.column_name == body.column_name,
        ColumnRestriction.role_id == body.role_id,
    ).first()

    if existing:
        existing.is_visible = body.is_visible
        existing.is_masked = body.is_masked
        existing.mask_pattern = body.mask_pattern
        existing.can_edit = body.can_edit
    else:
        db.add(ColumnRestriction(
            table_name=body.table_name, column_name=body.column_name,
            role_id=body.role_id, is_visible=body.is_visible,
            is_masked=body.is_masked, mask_pattern=body.mask_pattern,
            can_edit=body.can_edit,
        ))

    db.commit()
    return APIResponse(message="Column restriction saved")


@router.get("/my-column-restrictions/{table_name}", response_model=APIResponse)
def get_my_column_restrictions(
    table_name: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get column restrictions for the current user's roles (most restrictive wins)."""
    role_ids = [ur.role_id for ur in current_user.user_roles if ur.is_active]
    if not role_ids:
        return APIResponse(data=[])
    records = db.query(ColumnRestriction).filter(
        ColumnRestriction.table_name == table_name,
        ColumnRestriction.role_id.in_(role_ids),
    ).all()
    col_map = {}
    for r in records:
        c = r.column_name
        if c not in col_map:
            col_map[c] = {"is_visible": True, "is_masked": False, "can_edit": True}
        if not r.is_visible:
            col_map[c]["is_visible"] = False
        if r.is_masked:
            col_map[c]["is_masked"] = True
        if not getattr(r, "can_edit", True):
            col_map[c]["can_edit"] = False
    return APIResponse(data=[{"column_name": col, **perms} for col, perms in col_map.items()])


@router.get("/column-restrictions/{table_name}", response_model=APIResponse)
def get_column_restrictions(
    table_name: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Get column restrictions for a table."""
    records = db.query(ColumnRestriction).filter(
        ColumnRestriction.table_name == table_name
    ).all()
    return APIResponse(data=[
        {
            "id": r.id, "column_name": r.column_name, "role_id": r.role_id,
            "is_visible": r.is_visible, "is_masked": r.is_masked,
            "mask_pattern": r.mask_pattern, "can_edit": getattr(r, 'can_edit', True),
        }
        for r in records
    ])


@router.post("/column-restrictions/bulk", response_model=APIResponse)
def bulk_save_column_restrictions(
    body: dict,
    current_user: User = Depends(EDIT),
    db: Session = Depends(get_db),
):
    """Bulk save column restrictions for a table+role. Replaces existing."""
    table_name = body.get("table_name")
    role_id = body.get("role_id")
    restrictions = body.get("restrictions", [])

    if not table_name or not role_id:
        raise HTTPException(400, detail="table_name and role_id required")

    # Delete existing for this table+role
    db.query(ColumnRestriction).filter(
        ColumnRestriction.table_name == table_name,
        ColumnRestriction.role_id == role_id,
    ).delete()

    # Insert new
    for r in restrictions:
        db.add(ColumnRestriction(
            table_name=table_name, column_name=r["column_name"],
            role_id=role_id,
            is_visible=r.get("is_visible", True),
            is_masked=r.get("is_masked", False),
            mask_pattern=r.get("mask_pattern"),
            can_edit=r.get("can_edit", True),
        ))

    db.commit()
    return APIResponse(message=f"Saved {len(restrictions)} column restrictions for {table_name}")


@router.delete("/column-restrictions/{restriction_id}", response_model=APIResponse)
def delete_column_restriction(
    restriction_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(REVOKE),
):
    """Delete a column restriction."""
    r = db.query(ColumnRestriction).filter(ColumnRestriction.id == restriction_id).first()
    if not r:
        raise HTTPException(404, detail="Restriction not found")
    db.delete(r)
    db.commit()
    return APIResponse(message="Column restriction deleted")


# ============================================================================
# Table-Role Access Control
# ============================================================================

@router.get("/table-access/{table_name}", response_model=APIResponse)
def get_table_access(table_name: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Get role access for a table."""
    records = db.query(TableRoleAccess).filter(TableRoleAccess.table_name == table_name).all()
    return APIResponse(data=[
        {"id": r.id, "table_name": r.table_name, "role_id": r.role_id,
         "can_read": r.can_read, "can_write": r.can_write,
         "can_upload": r.can_upload, "can_export": r.can_export}
        for r in records
    ])


@router.post("/table-access/bulk", response_model=APIResponse)
def bulk_save_table_access(body: dict, db: Session = Depends(get_db), current_user: User = Depends(EDIT)):
    """Bulk save table-role access. Replaces existing for the given table."""
    table_name = body.get("table_name")
    access_list = body.get("access", [])
    if not table_name:
        raise HTTPException(400, detail="table_name required")

    db.query(TableRoleAccess).filter(TableRoleAccess.table_name == table_name).delete()
    for a in access_list:
        db.add(TableRoleAccess(
            table_name=table_name, role_id=a["role_id"],
            can_read=a.get("can_read", True), can_write=a.get("can_write", False),
            can_upload=a.get("can_upload", False), can_export=a.get("can_export", False),
            granted_by=current_user.username,
        ))
    db.commit()
    return APIResponse(message=f"Table access saved for {table_name} ({len(access_list)} roles)")


@router.get("/table-access-by-role/{role_id}", response_model=APIResponse)
def get_tables_for_role(role_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Get all table access for a specific role."""
    records = db.query(TableRoleAccess).filter(TableRoleAccess.role_id == role_id).all()
    return APIResponse(data=[
        {"table_name": r.table_name, "can_read": r.can_read, "can_write": r.can_write,
         "can_upload": r.can_upload, "can_export": r.can_export}
        for r in records
    ])


# ============================================================================
# Stores (for RLS configuration)
# ============================================================================

@router.get("/stores", response_model=APIResponse)
def list_stores(
    region: str = None,
    division: str = None,
    _: User = Depends(get_current_user),
):
    """Stores from the store master (VW_MASTER_STORE; rls_stores was never filled), filterable by
    region. `division` is kept for old callers and ignored: stores carry no division."""
    rows = rls_scope.master_rows("STORE")
    if region:
        rows = [r for r in rows if rls_scope._norm(r.get("REG")) == rls_scope._norm(region)]
    return APIResponse(data=[
        {"store_code": r["ST_CD"], "store_name": r.get("ST_NM"), "zone": r.get("ZONE"), "region": r.get("REG"),
         "area": r.get("AREA"), "state": r.get("STATE"), "rdc": r.get("RDC"), "hub": r.get("HUB")}
        for r in sorted(rows, key=lambda r: r["ST_CD"])
    ])


# ============================================================================
# Data scope — store / product hierarchy rules (app.services.rls_scope)
# ============================================================================

VIEW = RequireAccess("RLS")


class ScopeRuleCreate(BaseModel):
    subject_type: str                 # USER | ROLE
    subject_id: int
    dimension: str                    # STORE | PRODUCT
    level: str                        # see rls_scope.LEVELS
    values: List[str]
    notes: Optional[str] = None


def _subject_name(db: Session, subject_type: str, subject_id: int) -> str:
    if subject_type == "USER":
        u = db.query(User).filter(User.id == subject_id).first()
        return u.username if u else ""
    r = db.query(Role).filter(Role.id == subject_id).first()
    return r.role_name if r else ""


def _dimension_word(dim: str) -> str:
    return "store" if dim == "STORE" else "product"


def _never_limited(db: Session) -> dict:
    """Users and roles that rules cannot limit (Admin / Super Admin):
    {"USER": {user_id: role name(s)}, "ROLE": {role_id: role name}}."""
    roles = {r.id: r.role_name for r in db.query(Role).filter(Role.role_code.in_(rls_scope.UNLIMITED_ROLES),
                                                             Role.is_active == True)}  # noqa: E712
    users: dict = {}
    if roles:
        for ur in db.query(UserRole).filter(UserRole.role_id.in_(roles), UserRole.is_active == True):  # noqa: E712
            users.setdefault(ur.user_id, []).append(roles[ur.role_id])
    return {"USER": {k: " / ".join(sorted(v)) for k, v in users.items()}, "ROLE": roles}


def _not_applied(db: Session, subject_type: str, subject_id: int) -> Optional[str]:
    """Why rules on this user / role are kept but limit nobody (None when they do apply)."""
    role = _never_limited(db)[subject_type].get(subject_id)
    if not role:
        return None
    if subject_type == "USER":
        return (f"{_subject_name(db, subject_type, subject_id)} has the {role} role, which is never limited: "
                f"the rules are kept but apply only once that role is taken away")
    return f"{role} is never limited: rules on this role are kept but do not apply"


@router.get("/hierarchy/{dimension}", response_model=APIResponse)
def scope_hierarchy(dimension: str, _: User = Depends(VIEW)):
    """Levels and values of the store or product hierarchy, with how many stores /
    MAJ_CATs each value covers — for the scope picker."""
    dim = dimension.upper()
    if dim not in rls_scope.LEVELS:
        raise HTTPException(status_code=404, detail="Dimension is STORE or PRODUCT")
    rows = rls_scope.master_rows(dim)
    key = rls_scope._KEY[dim]
    values = {}
    for level, _label in rls_scope.LEVELS[dim]:
        members: dict = {}
        for row in rows:
            if row.get(level):
                members.setdefault(row[level], set()).add(row[key])
        values[level] = [{"value": v, "count": len(m)} for v, m in sorted(members.items())]
    names = {r["ST_CD"]: r.get("ST_NM") for r in rows} if dim == "STORE" else {}
    return APIResponse(data={
        "dimension": dim,
        "levels": [{"key": k, "label": lbl} for k, lbl in rls_scope.LEVELS[dim]],
        "values": values,
        "names": names,
        "total": len({r[key] for r in rows}),
    })


@router.get("/scope-rules/summary", response_model=APIResponse)
def scope_rules_summary(db: Session = Depends(get_db), _: User = Depends(VIEW)):
    """How many active rules each user / role has (badges in the subject list), and who
    is never limited (Admin / Super Admin — their rules do not apply)."""
    out = {"USER": {}, "ROLE": {}}
    for r in db.query(ScopeRule).filter(ScopeRule.is_active == True):  # noqa: E712
        d = out.setdefault(r.subject_type, {})
        d[r.subject_id] = d.get(r.subject_id, 0) + 1
    for model in (UserStoreAccess, UserRegionAccess, UserCategoryAccess):
        for g in db.query(model).filter(model.is_active == True):  # noqa: E712
            out["USER"][g.user_id] = out["USER"].get(g.user_id, 0) + 1
    out["never_limited"] = _never_limited(db)
    return APIResponse(data=out)


@router.get("/scope-rules", response_model=APIResponse)
def list_scope_rules(subject_type: str, subject_id: int, db: Session = Depends(get_db),
                     _: User = Depends(VIEW)):
    """A user's or role's own rules (and a user's older store / region / category grants)."""
    st = subject_type.upper()
    rows = (db.query(ScopeRule)
            .filter(ScopeRule.subject_type == st, ScopeRule.subject_id == subject_id,
                    ScopeRule.is_active == True)  # noqa: E712
            .order_by(ScopeRule.dimension, ScopeRule.level, ScopeRule.value).all())
    out = [{"id": r.id, "dimension": r.dimension, "level": r.level, "value": r.value, "notes": r.notes,
            "granted_by": r.granted_by, "granted_at": r.granted_at, "legacy": None} for r in rows]
    if st == "USER":
        u = db.query(User).filter(User.id == subject_id).first()
        if u:
            out += [{"id": r["id"], "dimension": r["dimension"], "level": r["level"], "value": r["value"],
                     "notes": "Older grant", "legacy": r["legacy"]}
                    for r in rls_scope.rules_for(db, u) if r["legacy"]]
    return APIResponse(data=out)


@router.post("/scope-rules", response_model=APIResponse)
def add_scope_rules(body: ScopeRuleCreate, db: Session = Depends(get_db),
                          current_user: User = Depends(GRANT)):
    """Give a user or role these values at one level (rules add up within a dimension)."""
    st, dim, level = body.subject_type.upper(), body.dimension.upper(), body.level.upper()
    if st not in ("USER", "ROLE"):
        raise HTTPException(status_code=400, detail="subject_type is USER or ROLE")
    if dim not in rls_scope.LEVELS or level not in dict(rls_scope.LEVELS[dim]):
        raise HTTPException(status_code=400, detail=f"Unknown {_dimension_word(dim)} level '{body.level}'")
    if not _subject_name(db, st, body.subject_id):
        raise HTTPException(status_code=404, detail=f"{st.title()} {body.subject_id} not found")
    known = {rls_scope._norm(r.get(level)): r.get(level) for r in rls_scope.master_rows(dim) if r.get(level)}
    values = list(dict.fromkeys(v.strip() for v in body.values if v and v.strip()))
    unknown = [v for v in values if rls_scope._norm(v) not in known]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Not in the {_dimension_word(dim)} master at "
                                                    f"{dict(rls_scope.LEVELS[dim])[level]} level: "
                                                    f"{', '.join(unknown[:10])}")
    added = 0
    for v in values:
        v = known[rls_scope._norm(v)]
        row = db.query(ScopeRule).filter(ScopeRule.subject_type == st, ScopeRule.subject_id == body.subject_id,
                                         ScopeRule.dimension == dim, ScopeRule.level == level,
                                         ScopeRule.value == v).first()
        if row:
            if not row.is_active:
                row.is_active, row.granted_by, added = True, current_user.username, added + 1
        else:
            db.add(ScopeRule(subject_type=st, subject_id=body.subject_id, dimension=dim, level=level, value=v,
                             notes=body.notes, granted_by=current_user.username))
            added += 1
    db.commit()
    AuditService(db).log(table_name="rls_scope_rules", action_type="INSERT", changed_by=current_user.username,
                         record_primary_key=f"{st}:{body.subject_id}",
                         new_data={"dimension": dim, "level": level, "values": values}, row_count=added)
    db.commit()
    rls_scope.clear_cache()
    return APIResponse(message=f"{added} rule(s) added for {_subject_name(db, st, body.subject_id)}",
                       data={"added": added, "warning": _not_applied(db, st, body.subject_id)})


@router.delete("/scope-rules/{rule_id}", response_model=APIResponse)
def delete_scope_rule(rule_id: int, db: Session = Depends(get_db), current_user: User = Depends(REVOKE)):
    row = db.query(ScopeRule).filter(ScopeRule.id == rule_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Rule not found")
    snap = {"subject": f"{row.subject_type}:{row.subject_id}", "dimension": row.dimension,
            "level": row.level, "value": row.value}
    db.delete(row)
    db.commit()
    AuditService(db).log(table_name="rls_scope_rules", action_type="DELETE", changed_by=current_user.username,
                         record_primary_key=str(rule_id), old_data=snap)
    db.commit()
    rls_scope.clear_cache()
    return APIResponse(message="Rule removed")


_LEGACY = {"store": UserStoreAccess, "region": UserRegionAccess, "category": UserCategoryAccess}


@router.delete("/scope-legacy/{kind}/{grant_id}", response_model=APIResponse)
def delete_legacy_grant(kind: str, grant_id: int, db: Session = Depends(get_db),
                        current_user: User = Depends(REVOKE)):
    """Remove an older store / region / category grant (listed with the user's rules)."""
    model = _LEGACY.get(kind)
    row = db.query(model).filter(model.id == grant_id).first() if model else None
    if not row:
        raise HTTPException(status_code=404, detail="Grant not found")
    db.delete(row)
    db.commit()
    AuditService(db).log(table_name=model.__tablename__, action_type="DELETE", changed_by=current_user.username,
                         record_primary_key=str(grant_id), notes="Older RLS grant removed")
    db.commit()
    rls_scope.clear_cache()
    return APIResponse(message="Older grant removed")


def _scope_payload(db: Session, user: User, full: bool) -> dict:
    scope = rls_scope.scope_for(db, user)
    names = {rls_scope._norm(r["ST_CD"]): r.get("ST_NM") for r in rls_scope.master_rows("STORE")}
    if rls_scope.never_limited(user):
        why = "Admin / Super Admin role: never limited"
    elif scope.unlimited:
        why = "No rules: sees every store and product"
    else:
        why = rls_scope.describe(scope)
    out = {
        "user_id": user.id, "username": user.username,
        "unlimited": scope.unlimited, "why": why,
        "store_count": None if scope.stores is None else len(scope.stores),
        "store_total": len(names),
        "majcat_count": None if scope.majcats is None else len(scope.majcats),
        "majcat_total": len({r["MAJ_CAT"] for r in rls_scope.master_rows("PRODUCT")}),
        "rules": [{"dimension": d, "level": lv, "value": v, "source": src} for d, lv, v, src in scope.rules],
    }
    if full:
        out["stores"] = [{"ST_CD": s, "ST_NM": names.get(s)} for s in sorted(scope.stores or [])]
        out["majcats"] = sorted(scope.majcats or [])
    return out


@router.get("/scope/{user_id}", response_model=APIResponse)
def user_scope(user_id: int, db: Session = Depends(get_db), _: User = Depends(VIEW)):
    """What a user ends up seeing: own rules + roles' rules + older grants."""
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    return APIResponse(data=_scope_payload(db, u, full=True))


@router.get("/my-scope", response_model=APIResponse)
def my_scope(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """The signed-in user's own scope (for the note on pages that apply it)."""
    return APIResponse(data=_scope_payload(db, current_user, full=False))


@router.get("/scoped-pages", response_model=APIResponse)
def scoped_pages(_: User = Depends(VIEW)):
    """Pages that limit what they show / export to the user's data scope (access_pages `scoped=`)."""
    from app.security.access_registry import MODULE_TITLES, PAGES
    return APIResponse(data=[{"module": MODULE_TITLES[p.module], "page": p.label, "scoped": list(p.scoped)}
                             for p in PAGES if p.scoped])
