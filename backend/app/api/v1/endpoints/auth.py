"""
Auth API Endpoints: Login, Refresh Token, Password Change
"""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.auth import (
    LoginRequest, TokenResponse, RefreshTokenRequest, ChangePasswordRequest
)
from app.schemas.common import APIResponse
from app.services.auth_service import AuthService
from app.security.dependencies import get_current_user
from app.models.rbac import User
from app.audit.service import get_client_ip

router = APIRouter(prefix="/auth", tags=["Authentication"])


# access: open — signing in happens before any permission is known
@router.post("/login", response_model=TokenResponse)
def login(request: Request, body: LoginRequest, db: Session = Depends(get_db)):
    """Authenticate and get access + refresh tokens."""
    try:
        service = AuthService(db)
        ip = get_client_ip(request)
        return service.authenticate(body, ip_address=ip)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


# access: open — renews the caller's own token (refresh token is the credential)
@router.post("/refresh", response_model=TokenResponse)
def refresh_token(body: RefreshTokenRequest, db: Session = Depends(get_db)):
    """Refresh access token."""
    try:
        service = AuthService(db)
        return service.refresh_tokens(body.refresh_token)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))


# access: open — every logged-in user changes their own password
@router.post("/change-password", response_model=APIResponse)
def change_password(
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Change current user's password."""
    try:
        service = AuthService(db)
        service.change_password(current_user, body.current_password, body.new_password)
        return APIResponse(message="Password changed successfully")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/me", response_model=APIResponse)
def get_me(current_user: User = Depends(get_current_user)):
    """Get current logged-in user info."""
    from app.schemas.auth import UserResponse
    from app.security.access_registry import access_map
    perms = current_user.permissions
    return APIResponse(
        data=UserResponse(
            id=current_user.id,
            username=current_user.username,
            email=current_user.email,
            full_name=current_user.full_name,
            employee_code=current_user.employee_code,
            mobile_no=current_user.mobile_no,
            phone=current_user.phone,
            is_active=current_user.is_active,
            is_locked=current_user.is_locked,
            last_login=current_user.last_login,
            created_at=current_user.created_at,
            roles=current_user.role_codes,
            permissions=list(perms),
            access=access_map(perms, "SUPER_ADMIN" in current_user.role_codes),
        ).model_dump() | {"session_policy": _session_policy()}
    )


def _session_policy() -> dict:
    """Idle sign-out settings for the browser (SEC_IDLE_LOGOUT)."""
    try:
        from app.services.session_policy import policy
        return policy()
    except Exception:
        return {"idle_logout": False}


# access: open — the caller's own jobs only
@router.get("/running-jobs", response_model=APIResponse)
def my_running_jobs(current_user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Jobs the caller started that are still running (uploads, exports, MSA,
    Get Data, reports, listing runs, approve / DO update / revert / BDC).
    Idle sign-out asks before signing the user out and waits while any run."""
    from app.services.session_policy import running_jobs
    items = running_jobs(db, current_user.username)
    return APIResponse(data={"running": bool(items), "items": items})


from pydantic import BaseModel
from typing import Optional

class ProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    mobile_no: Optional[str] = None


# access: open — every logged-in user edits their own profile
@router.put("/profile", response_model=APIResponse)
def update_profile(
    body: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update current user's profile."""
    # email is not unique (several users may share a mail box) — only the mobile number is
    if body.email is not None and ((body.email or "").strip() or None) != current_user.email:
        current_user.email = (body.email or "").strip() or None
    if body.mobile_no is not None and body.mobile_no != current_user.mobile_no:
        dup = db.query(User).filter(User.mobile_no == body.mobile_no, User.id != current_user.id).first()
        if dup:
            raise HTTPException(400, detail=f"Mobile '{body.mobile_no}' is already used by another user")
        dup = db.query(User).filter(User.username == body.mobile_no, User.id != current_user.id).first()
        if dup:   # login works with the username or the mobile number
            raise HTTPException(400, detail=f"Mobile '{body.mobile_no}' is another user's username")
        current_user.mobile_no = body.mobile_no
    if body.full_name is not None:
        current_user.full_name = body.full_name
    db.commit()
    db.refresh(current_user)
    return APIResponse(message="Profile updated successfully")


# ── Session management (2026-07-31) ─────────────────────────────────────────
# Server-side session registry (rbac_user_sessions, jti-keyed). Pairs with
# the business rule SEC_SINGLE_LOGIN: ACTIVE = one live session per user
# (new login displaces older ones); INACTIVE = unlimited concurrent logins.

from fastapi import Header  # noqa: E402
from app.security.dependencies import RequireRoles  # noqa: E402
from app.security.jwt_handler import verify_access_token  # noqa: E402
from app.models.rbac import UserSession  # noqa: E402
from datetime import datetime, timezone  # noqa: E402


# access: open — ends the caller's own session
@router.post("/logout", response_model=APIResponse)
def logout(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    authorization: str = Header(None),
):
    """Deactivate the CALLING token's session. Legacy tokens without a jti
    simply expire on their own — logout is then a client-side token drop."""
    try:
        token = (authorization or "").replace("Bearer ", "")
        payload = verify_access_token(token) or {}
        jti = payload.get("jti")
        if jti:
            from app.services.session_policy import forget
            forget(jti)
            db.query(UserSession).filter(UserSession.jti == jti).update(
                {"is_active": False, "revoked_by": current_user.username,
                 "revoked_at": datetime.now(timezone.utc)},
                synchronize_session=False)
            db.commit()
    except Exception:
        pass
    return APIResponse(message="Logged out")


@router.get("/sessions", response_model=APIResponse)
def list_sessions(
    active_only: bool = True,
    current_user: User = Depends(RequireRoles(["SUPER_ADMIN"])),
    db: Session = Depends(get_db),
):
    """Superadmin: list login sessions across all users."""
    qy = db.query(UserSession)
    if active_only:
        qy = qy.filter(UserSession.is_active == True)  # noqa: E712
    rows = qy.order_by(UserSession.created_at.desc()).limit(500).all()
    return APIResponse(message=f"{len(rows)} session(s)", data={"items": [
        {"id": s.id, "user_id": s.user_id, "username": s.username,
         "ip_address": s.ip_address,
         "created_at": str(s.created_at), "last_seen": str(s.last_seen),
         "is_active": bool(s.is_active), "revoked_by": s.revoked_by}
        for s in rows]})


@router.delete("/sessions/{session_id}", response_model=APIResponse)
def revoke_session(
    session_id: int,
    current_user: User = Depends(RequireRoles(["SUPER_ADMIN"])),
    db: Session = Depends(get_db),
):
    """Superadmin: revoke one session — its tokens die on the next request."""
    n = db.query(UserSession).filter(UserSession.id == session_id).update(
        {"is_active": False, "revoked_by": current_user.username,
         "revoked_at": datetime.now(timezone.utc)},
        synchronize_session=False)
    db.commit()
    if not n:
        raise HTTPException(404, detail="session not found")
    return APIResponse(message="Session revoked")
