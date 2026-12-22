"""
FastAPI Security Dependencies: Authentication, RBAC, RLS
"""
import time
from typing import List, Optional, Set
from functools import wraps

from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from loguru import logger

from app.database.session import PoolBusy, get_db, SystemSessionLocal, system_engine
from app.security.jwt_handler import verify_access_token
from app.models.rbac import User, UserRole
from app.models.rls import UserStoreAccess, UserRegionAccess, UserCategoryAccess, Store

bearer_scheme = HTTPBearer()


def _is_connection_error(e):
    err = str(e)
    return any(code in err for code in ('08S01', '10054', 'Communication link', 'TCP Provider'))


# ============================================================================
# Get Current User
# ============================================================================

def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db)
) -> User:
    """Extract and validate current user from JWT token.
    Retries once on SQL Server connection drop."""
    token = credentials.credentials
    payload = verify_access_token(token)

    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    username: str = payload.get("sub")
    if not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    # ── Session enforcement (2026-07-31) ────────────────────────────────
    # Tokens minted after the session registry landed carry a jti; they are
    # honoured only while their rbac_user_sessions row is active. A revoked
    # or single-login-displaced session dies here on its next request.
    # Legacy tokens without a jti stay valid until expiry (migration grace).
    # Infra errors fail OPEN (never lock the app out on a DB blip); an
    # explicitly deactivated session fails CLOSED.
    jti = payload.get("jti")
    if jti:
        try:
            # SEC_IDLE_LOGOUT on: answer cached 30 s + last_seen noted
            from app.services.session_policy import session_active
            _sess_active = session_active(db, jti)
            if _sess_active is False:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session terminated — signed in on another device or revoked by an admin",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        except (HTTPException, PoolBusy):       # busy: the user query below would only wait a second time
            raise
        except Exception:
            pass  # fail-open on infra errors

    # Query user with retry on connection drop
    user = None
    for attempt in range(2):
        try:
            if attempt > 0:
                # On retry, use a fresh session since the original db session is dead
                db.close()
                system_engine.dispose()
                time.sleep(1)
                db = SystemSessionLocal()
            user = db.query(User).filter(User.username == username, User.is_active == True).first()
            break
        except Exception as e:
            if attempt == 0 and _is_connection_error(e):
                logger.warning(f"Auth DB connection drop, retrying: {str(e)[:150]}")
                continue
            raise

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    if user.is_locked:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is locked",
        )

    return user


def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Ensure user is active."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user",
        )
    return current_user


# ============================================================================
# RBAC: Role Check Dependency
# ============================================================================

class RequireRoles:
    """Dependency that checks if user has at least one of the required roles."""

    def __init__(self, allowed_roles: List[str]):
        self.allowed_roles = allowed_roles

    def __call__(self, current_user: User = Depends(get_current_user)) -> User:
        user_roles = set(current_user.role_codes)

        # Super Admin bypasses all role checks
        if "SUPER_ADMIN" in user_roles:
            return current_user

        if not user_roles.intersection(set(self.allowed_roles)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient role. Required: {self.allowed_roles}",
            )
        return current_user


class RequirePermissions:
    """Dependency that checks if user has ALL required permissions."""

    def __init__(self, required_permissions: List[str]):
        self.required_permissions = required_permissions

    def __call__(self, current_user: User = Depends(get_current_user)) -> User:
        user_roles = set(current_user.role_codes)

        # Super Admin bypasses all permission checks
        if "SUPER_ADMIN" in user_roles:
            return current_user

        user_perms = current_user.permissions
        missing = set(self.required_permissions) - user_perms

        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permissions: {list(missing)}",
            )
        return current_user


class RequireAccess:
    """One action on a registry page (app/security/access_pages), e.g.
    Depends(RequireAccess("PAGE_GRID_HIERARCHY_REPORT", "EDIT")). The code comes
    from the registry, so an action the page doesn't declare fails at import time.
    any_of=[(page_id, action), ...] also lets in holders of those — for an API
    that two pages call. SUPER_ADMIN always passes."""

    def __init__(self, page_id: str, action: str = "VIEW", any_of=()):
        from app.security.access_registry import code_for
        self.page_id, self.action = page_id, action
        self.wants = [(page_id, action)] + list(any_of)
        self.codes = {code_for(p, a) for p, a in self.wants}

    def __call__(self, current_user: User = Depends(get_current_user)) -> User:
        if "SUPER_ADMIN" in current_user.role_codes or self.codes & current_user.permissions:
            return current_user
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_denied(*self.wants[0]))


def _denied(page_id: str, action: str, what: str = "") -> str:
    from app.security.access_registry import ACTION_LABELS, page_for
    p = page_for(page_id)
    # the page's own word for the action, as its tick reads in Settings → Roles
    label = (p.labels.get(action) if p else None) or ACTION_LABELS.get(action, action.replace("_", " ").title())
    return (f"{what or label} on {p.label if p else page_id} needs the '{label}' permission "
            f"for that page (Settings → Roles).")


def has_access(user: User, page_id: str, action: str = "VIEW") -> bool:
    """In-handler form of RequireAccess, for checks that depend on the request body."""
    from app.security.access_registry import code_for
    if "SUPER_ADMIN" in user.role_codes:
        return True
    return code_for(page_id, action) in user.permissions


def require_access(user: User, page_id: str, action: str = "VIEW", what: str = "") -> None:
    if not has_access(user, page_id, action):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_denied(page_id, action, what))


# ============================================================================
# RLS: Row-Level Security Filter
# ============================================================================

class RLSContext:
    """Contains the RLS filter context: stores + categories for the current user."""

    def __init__(self, user: User, accessible_stores: List[str],
                 accessible_categories: List[dict] = None,
                 is_unrestricted: bool = False,
                 has_category_restrictions: bool = False,
                 scope=None):
        self.user = user
        self.accessible_stores = accessible_stores
        self.is_unrestricted = is_unrestricted
        self.accessible_categories = accessible_categories or []
        self.has_category_restrictions = has_category_restrictions
        self.scope = scope            # app.services.rls_scope.Scope (sql / filter_df / filter_rows)

    def filter_store_query(self, query, store_code_column):
        """Apply store-level RLS filter to a SQLAlchemy query."""
        if self.is_unrestricted or (self.scope is not None and self.scope.stores is None):
            return query
        return query.filter(store_code_column.in_(self.accessible_stores))

    def get_category_values(self) -> List[str]:
        """Return flat list of major_category values for simple IN filters."""
        if self.is_unrestricted or not self.has_category_restrictions:
            return []  # empty = no filter needed
        return [c["major_category"] for c in self.accessible_categories if c.get("major_category")]

    def get_category_sql_filter(self, maj_cat_col: str = "MAJ_CAT",
                                 div_col: str = "DIVISION") -> str:
        """Build SQL WHERE clause fragment for category filtering."""
        if self.is_unrestricted or not self.has_category_restrictions:
            return ""
        if not self.accessible_categories:
            return "AND 1=0"
        conditions = []
        for cat in self.accessible_categories:
            parts = []
            if cat.get("major_category"):
                safe_val = cat["major_category"].replace("'", "''")
                parts.append(f"{maj_cat_col} = '{safe_val}'")
            if cat.get("division"):
                safe_val = cat["division"].replace("'", "''")
                parts.append(f"{div_col} = '{safe_val}'")
            if parts:
                conditions.append("(" + " AND ".join(parts) + ")")
        if conditions:
            return "AND (" + " OR ".join(conditions) + ")"
        return ""

    def filter_dataframe(self, df, maj_cat_col: str = "MAJ_CAT"):
        """Filter a pandas DataFrame by the user's accessible categories."""
        if self.is_unrestricted or not self.has_category_restrictions:
            return df
        categories = self.get_category_values()
        if not categories:
            import pandas as pd
            return pd.DataFrame(columns=df.columns)
        if maj_cat_col in df.columns:
            return df[df[maj_cat_col].isin(categories)]
        return df


def get_rls_context(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RLSContext:
    """The current user's data scope (app.services.rls_scope): the stores and MAJ_CATs
    their rules — own, via roles, older grants — allow. No rule on a dimension = no
    limit on it; SUPER_ADMIN / ADMIN are never limited."""
    from app.services.rls_scope import scope_for
    scope = scope_for(db, current_user)
    return RLSContext(
        user=current_user,
        accessible_stores=sorted(scope.stores or []),
        accessible_categories=[{"major_category": m} for m in sorted(scope.majcats or [])],
        is_unrestricted=scope.unlimited,
        has_category_restrictions=scope.majcats is not None,
        scope=scope,
    )


def get_data_scope(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The current user's data scope as an app.services.rls_scope.Scope — for read endpoints:
    `scope.sql(store_col="ST_CD", product_col="MAJ_CAT")` in a WHERE, or scope.filter_rows / filter_df
    on what was read (after any shared cache). Declare the page `scoped=` in its access_pages file."""
    from app.services.rls_scope import scope_for
    return scope_for(db, current_user)


# ============================================================================
# Column-Level Security Helper
# ============================================================================

def get_restricted_columns(db: Session, table_name: str, role_codes: List[str]) -> dict:
    """
    Return dict of {column_name: {visible, masked, mask_pattern, can_edit}} for a table + roles.
    Backward compatible - works even if can_edit column doesn't exist in database.
    """
    from sqlalchemy import text
    
    # Use raw SQL for backward compatibility (works even without can_edit column)
    try:
        # Check if can_edit column exists
        check_sql = text("""
            SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS 
            WHERE TABLE_NAME = 'rls_column_restrictions' AND COLUMN_NAME = 'can_edit'
        """)
        has_can_edit = db.execute(check_sql).scalar() > 0
        
        if has_can_edit:
            sql = text("""
                SELECT cr.column_name, cr.is_visible, cr.is_masked, cr.mask_pattern, cr.can_edit
                FROM rls_column_restrictions cr
                INNER JOIN rbac_roles r ON r.id = cr.role_id
                WHERE cr.table_name = :table_name AND r.role_code IN :role_codes
            """)
        else:
            sql = text("""
                SELECT cr.column_name, cr.is_visible, cr.is_masked, cr.mask_pattern, 1 as can_edit
                FROM rls_column_restrictions cr
                INNER JOIN rbac_roles r ON r.id = cr.role_id
                WHERE cr.table_name = :table_name AND r.role_code IN :role_codes
            """)
        
        # Handle single role code case for IN clause
        if len(role_codes) == 1:
            sql = text(sql.text.replace("IN :role_codes", "= :role_codes"))
            params = {"table_name": table_name, "role_codes": role_codes[0]}
        else:
            params = {"table_name": table_name, "role_codes": tuple(role_codes)}
        
        rows = db.execute(sql, params).fetchall()
    except Exception:
        # If any error, return empty (no restrictions = all editable)
        return {}

    result = {}
    for row in rows:
        col = row[0]
        is_visible = row[1]
        is_masked = row[2]
        mask_pattern = row[3]
        can_edit_val = bool(row[4]) if row[4] is not None else True
        
        # Most restrictive wins
        if col not in result:
            result[col] = {
                "visible": is_visible, 
                "masked": is_masked, 
                "mask_pattern": mask_pattern,
                "can_edit": can_edit_val
            }
        else:
            if not is_visible:
                result[col]["visible"] = False
            if is_masked:
                result[col]["masked"] = True
                result[col]["mask_pattern"] = mask_pattern
            if can_edit_val is False:
                result[col]["can_edit"] = False

    return result


def get_editable_columns(db: Session, table_name: str, role_codes: List[str], all_columns: List[str]) -> List[str]:
    """
    Return list of column names that the user can edit for a table.
    
    Logic:
    - If no column restrictions exist for the table, all non-PK columns are editable
    - If restrictions exist, only columns with can_edit=True are editable
    """
    restrictions = get_restricted_columns(db, table_name, role_codes)
    
    # If no restrictions, all columns are editable
    if not restrictions:
        return all_columns
    
    # Filter to only editable columns
    editable = []
    for col in all_columns:
        if col in restrictions:
            if restrictions[col].get("can_edit", True):
                editable.append(col)
        else:
            # Column not in restrictions means it's editable
            editable.append(col)
    
    return editable


def apply_column_security(data: dict, restrictions: dict) -> dict:
    """Apply column-level security to a data dict."""
    secured = {}
    for key, value in data.items():
        if key in restrictions:
            rule = restrictions[key]
            if not rule["visible"]:
                continue  # hide column entirely
            if rule["masked"]:
                secured[key] = rule.get("mask_pattern", "***")
                continue
        secured[key] = value
    return secured
