"""
Authentication Service: Login, Token Management, User CRUD
"""
import re
from datetime import datetime, timezone
from typing import Optional, List

from sqlalchemy.orm import Session, selectinload
from loguru import logger

from app.models.rbac import User, UserRole, Role, Permission, RolePermission
from app.security.password import hash_password, verify_password
from app.security.jwt_handler import (
    create_access_token, create_refresh_token, verify_refresh_token
)
from app.schemas.auth import (
    LoginRequest, TokenResponse, UserCreate, UserUpdate, UserResponse
)
from app.audit.service import AuditService
from app.services import user_fields
from app.core.config import get_settings

settings = get_settings()


def _email(v) -> Optional[str]:
    """Trimmed; blank = no email."""
    return (v or "").strip() or None


class AuthService:
    """Handles authentication and user management."""

    def __init__(self, db: Session):
        self.db = db
        self.audit = AuditService(db)

    # ========================================================================
    # Authentication
    # ========================================================================

    def find_login_user(self, ident: str) -> Optional[User]:
        """The account a login name points at: the username first, else the mobile number
        (typed as stored, or with +91 / spaces / dashes). Both are unique, and a username may
        not equal another user's mobile number (create / update check), so it is one user."""
        s = (ident or "").strip()
        if not s:
            return None
        user = self.db.query(User).filter(User.username == s).first()
        if user:
            return user
        digits = re.sub(r"\D", "", s)
        if not re.fullmatch(r"\+?[\d\s\-()]+", s) or len(digits) < 6:
            return None                                   # not a phone number
        for cand in dict.fromkeys([s, digits, digits[-10:]]):
            user = self.db.query(User).filter(User.mobile_no == cand).first()
            if user:
                return user
        return None

    def authenticate(self, login: LoginRequest, ip_address: str = None) -> TokenResponse:
        """Authenticate user and return tokens. login.username = username OR mobile number."""
        user = self.find_login_user(login.username)

        if not user:
            raise ValueError("Invalid credentials")

        if user.is_locked:
            raise PermissionError("Account is locked. Contact admin.")

        if not user.is_active:
            raise PermissionError("Account is inactive.")

        if not verify_password(login.password, user.password_hash):
            # Increment failed attempts
            user.failed_attempts = (user.failed_attempts or 0) + 1
            if user.failed_attempts >= settings.MAX_LOGIN_ATTEMPTS:
                user.is_locked = True
                logger.warning(f"Account locked: {user.username}")
            self.db.commit()
            raise ValueError("Invalid credentials")

        # Reset failed attempts on success
        user.failed_attempts = 0
        user.last_login = datetime.now(timezone.utc)
        self.db.commit()

        # ── Session registry (2026-07-31) ──────────────────────────────
        # Every login gets a server-side session row keyed by a fresh jti
        # that rides inside both tokens. get_current_user honours a token
        # only while its session row is active → sessions are revocable.
        # Business rule SEC_SINGLE_LOGIN (Settings module): ACTIVE = a new
        # login kills the user's other sessions (single-login); INACTIVE
        # (default) = unlimited concurrent logins (legacy behavior).
        import uuid
        from app.models.rbac import UserSession
        jti = uuid.uuid4().hex
        try:
            single_login = False
            try:
                from app.services.business_rules import rule_flag
                single_login = rule_flag('SEC_SINGLE_LOGIN', False)
            except Exception:
                pass  # rules table unreachable → legacy multi-login
            if single_login:
                killed = (self.db.query(UserSession)
                          .filter(UserSession.user_id == user.id,
                                  UserSession.is_active == True)  # noqa: E712
                          .update({"is_active": False,
                                   "revoked_by": "SINGLE_LOGIN",
                                   "revoked_at": datetime.now(timezone.utc)},
                                  synchronize_session=False))
                if killed:
                    logger.info(f"[auth] single-login: revoked {killed} prior "
                                f"session(s) of {user.username}")
            self.db.add(UserSession(user_id=user.id, username=user.username,
                                    jti=jti, ip_address=ip_address))
            self.db.commit()
        except Exception as _serr:
            # Session bookkeeping must never block a login.
            logger.warning(f"[auth] session row create failed: {_serr}")
            try: self.db.rollback()
            except Exception: pass

        # Build token payload
        token_data = {
            "sub": user.username,
            "user_id": user.id,
            "roles": user.role_codes,
            "permissions": list(user.permissions),
            "jti": jti,
        }

        # SEC_IDLE_LOGOUT on: 60 min / 12 h, else the .env lifetimes
        from app.services.session_policy import token_lifetimes
        access_ttl, refresh_ttl = token_lifetimes(settings)
        access_token = create_access_token(token_data, access_ttl)
        refresh_token = create_refresh_token({"sub": user.username, "user_id": user.id, "jti": jti},
                                             refresh_ttl)

        # Audit login
        self.audit.log(
            table_name="auth",
            action_type="LOGIN",
            changed_by=user.username,
            ip_address=ip_address,
            notes="Successful login",
        )
        self.db.commit()

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=int(access_ttl.total_seconds()),
            user=self._to_user_response(user),
        )

    def refresh_tokens(self, refresh_token_str: str) -> TokenResponse:
        """Refresh access token using refresh token."""
        payload = verify_refresh_token(refresh_token_str)
        if not payload:
            raise ValueError("Invalid refresh token")

        user = self.db.query(User).filter(
            User.username == payload["sub"], User.is_active == True
        ).first()

        if not user:
            raise ValueError("User not found")

        # Session check: a refresh token carrying a jti is only honoured
        # while its session row is still active (revoked / single-login
        # displaced sessions cannot be resurrected via refresh). Legacy
        # refresh tokens without a jti pass through and get a session.
        from app.models.rbac import UserSession
        jti = payload.get("jti")
        if jti:
            try:
                sess = (self.db.query(UserSession)
                        .filter(UserSession.jti == jti).first())
                if sess is not None and not sess.is_active:
                    raise ValueError("Session terminated — please log in again")
                if sess is not None:
                    sess.last_seen = datetime.now(timezone.utc)
                    self.db.commit()
            except ValueError:
                raise
            except Exception as _serr:
                logger.warning(f"[auth] refresh session check failed: {_serr}")
        else:
            import uuid
            jti = uuid.uuid4().hex
            try:
                self.db.add(UserSession(user_id=user.id, username=user.username, jti=jti))
                self.db.commit()
            except Exception:
                try: self.db.rollback()
                except Exception: pass

        token_data = {
            "sub": user.username,
            "user_id": user.id,
            "roles": user.role_codes,
            "permissions": list(user.permissions),
            "jti": jti,
        }

        from app.services.session_policy import token_lifetimes
        access_ttl, refresh_ttl = token_lifetimes(settings)
        return TokenResponse(
            access_token=create_access_token(token_data, access_ttl),
            refresh_token=create_refresh_token({"sub": user.username, "user_id": user.id, "jti": jti},
                                               refresh_ttl),
            expires_in=int(access_ttl.total_seconds()),
            user=self._to_user_response(user),
        )

    def change_password(self, user: User, current_password: str, new_password: str):
        """Change user password."""
        if not verify_password(current_password, user.password_hash):
            raise ValueError("Current password is incorrect")

        user.password_hash = hash_password(new_password)
        user.password_changed_at = datetime.now(timezone.utc)
        self.db.commit()

        self.audit.log(
            table_name="auth",
            action_type="PASSWORD_CHANGE",
            changed_by=user.username,
        )
        self.db.commit()

    # ========================================================================
    # User CRUD
    # ========================================================================

    def create_user(self, data: UserCreate, created_by: str) -> UserResponse:
        """Create a new user."""
        # no spaces around the login name / mobile ("ajay " would look like a second "ajay")
        data = data.model_copy(update={"username": data.username.strip(), "mobile_no": data.mobile_no.strip()})
        if len(data.username) < 3:
            raise ValueError("Username must be at least 3 characters")
        # Check uniqueness
        if self.db.query(User).filter(User.username == data.username).first():
            raise ValueError(f"Username '{data.username}' already exists")
        if self.db.query(User).filter(User.mobile_no == data.mobile_no).first():
            raise ValueError(f"Mobile number '{data.mobile_no}' already exists")
        # login works with the username or the mobile number → neither may be another user's other one
        other = self.db.query(User).filter(User.mobile_no == data.username).first()
        if other:
            raise ValueError(f"Username '{data.username}' is the mobile number of user '{other.username}' — "
                             f"pick another username (people log in with either)")
        other = self.db.query(User).filter(User.username == data.mobile_no).first()
        if other:
            raise ValueError(f"Mobile number '{data.mobile_no}' is the username of user '{other.username}'")

        user = User(
            username=data.username,
            email=_email(data.email),
            mobile_no=data.mobile_no,
            password_hash=hash_password(data.password),
            full_name=data.full_name,
            employee_code=data.employee_code,
            phone=data.phone,
            created_by=created_by,
        )
        self.db.add(user)
        self.db.flush()

        # extra fields (required ones must be filled) — a problem stops the whole create
        extra = user_fields.save_values(self.db, user, data.fields, created_by, creating=True)

        # Assign roles
        if data.role_ids:
            for role_id in data.role_ids:
                role = self.db.query(Role).filter(Role.id == role_id).first()
                if role:
                    ur = UserRole(user_id=user.id, role_id=role.id, assigned_by=created_by)
                    self.db.add(ur)

        self.db.flush()

        self.audit.log_insert(
            table_name="rbac_users",
            changed_by=created_by,
            record_pk=str(user.id),
            new_data={"username": user.username, "mobile_no": user.mobile_no, "full_name": user.full_name,
                      "email": user.email, **({"fields": {k: n for k, (_, n) in extra.items()}} if extra else {})},
        )
        self.db.commit()
        self.db.refresh(user)

        return self._to_user_response(user)

    def update_user(self, user_id: int, data: UserUpdate, updated_by: str) -> UserResponse:
        """Update user details."""
        user = self.db.query(User).filter(User.id == user_id).first()
        if not user:
            raise ValueError("User not found")

        old_data = {"email": user.email, "mobile_no": user.mobile_no, "full_name": user.full_name, "is_active": user.is_active}
        changed = []

        # email is not unique (several users may share a mail box) — only mobile_no is
        if data.email is not None and _email(data.email) != user.email:
            user.email = _email(data.email)
            changed.append("email")
        if data.mobile_no is not None and data.mobile_no != user.mobile_no:
            # Check uniqueness
            existing = self.db.query(User).filter(User.mobile_no == data.mobile_no, User.id != user_id).first()
            if existing:
                raise ValueError(f"Mobile number '{data.mobile_no}' already exists")
            # login works with the username or the mobile number
            existing = self.db.query(User).filter(User.username == data.mobile_no, User.id != user_id).first()
            if existing:
                raise ValueError(f"Mobile number '{data.mobile_no}' is the username of user '{existing.username}'")
            user.mobile_no = data.mobile_no
            changed.append("mobile_no")
        if data.full_name is not None and data.full_name != user.full_name:
            user.full_name = data.full_name
            changed.append("full_name")
        if data.employee_code is not None and ((data.employee_code or "").strip() or None) != user.employee_code:
            user.employee_code = (data.employee_code or "").strip() or None
            changed.append("employee_code")
        if data.phone is not None and ((data.phone or "").strip() or None) != user.phone:
            user.phone = (data.phone or "").strip() or None
            changed.append("phone")
        if data.is_active is not None and data.is_active != user.is_active:
            user.is_active = data.is_active
            changed.append("is_active")

        # Update roles if provided
        if data.role_ids is not None:
            # Deactivate existing roles. Assignments of a switched-off role stay
            # as they are: the user form only lists active roles, so it would
            # otherwise drop them and reactivating the role would not bring them back.
            for ur in user.user_roles:
                if ur.role is None or ur.role.is_active:
                    ur.is_active = False
            # Add new roles
            for role_id in data.role_ids:
                existing = self.db.query(UserRole).filter(
                    UserRole.user_id == user.id, UserRole.role_id == role_id
                ).first()
                if existing:
                    existing.is_active = True
                else:
                    self.db.add(UserRole(user_id=user.id, role_id=role_id, assigned_by=updated_by))
            changed.append("roles")

        # extra fields: {field_key: value}; checked all at once before anything is written
        extra = user_fields.save_values(self.db, user, data.fields, updated_by)
        if extra:
            changed.append("fields")
            old_data["fields"] = {k: o for k, (o, _) in extra.items()}

        # Reset password if provided (admin action)
        if data.password and data.password.strip():
            user.password_hash = hash_password(data.password.strip())
            changed.append("password")

        user.updated_at = datetime.now(timezone.utc)

        if changed:
            self.audit.log_update(
                table_name="rbac_users",
                changed_by=updated_by,
                record_pk=str(user.id),
                old_data=old_data,
                new_data={"email": user.email, "mobile_no": user.mobile_no, "full_name": user.full_name, "is_active": user.is_active,
                          **({"fields": {k: n for k, (_, n) in extra.items()}} if extra else {})},
                changed_columns=changed,
            )

        self.db.commit()
        self.db.refresh(user)
        return self._to_user_response(user)

    def get_user(self, user_id: int) -> Optional[UserResponse]:
        """Get user by ID."""
        user = self.db.query(User).filter(User.id == user_id).first()
        if not user:
            return None
        return self._to_user_response(user)

    def list_users(self, page: int = 1, page_size: int = 50, search: str = None) -> dict:
        """List users with pagination."""
        query = self.db.query(User).options(selectinload(User.field_values))
        if search:
            query = query.filter(
                (User.username.ilike(f"%{search}%")) |
                (User.full_name.ilike(f"%{search}%")) |
                (User.mobile_no.ilike(f"%{search}%")) |
                (User.email.ilike(f"%{search}%"))
            )

        total = query.count()
        users = query.order_by(User.id).offset((page - 1) * page_size).limit(page_size).all()

        return {
            "users": [self._to_user_response(u) for u in users],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def unlock_user(self, user_id: int, unlocked_by: str):
        """Unlock a locked user account."""
        user = self.db.query(User).filter(User.id == user_id).first()
        if not user:
            raise ValueError("User not found")
        user.is_locked = False
        user.failed_attempts = 0
        self.db.commit()

        self.audit.log(
            table_name="rbac_users",
            action_type="UPDATE",
            changed_by=unlocked_by,
            record_primary_key=str(user.id),
            notes="Account unlocked",
        )
        self.db.commit()

    # ========================================================================
    # Helpers
    # ========================================================================

    def _to_user_response(self, user: User) -> UserResponse:
        return UserResponse(
            id=user.id,
            username=user.username,
            email=user.email,
            mobile_no=user.mobile_no,
            full_name=user.full_name,
            employee_code=user.employee_code,
            phone=user.phone,
            is_active=user.is_active,
            is_locked=user.is_locked,
            last_login=user.last_login,
            created_at=user.created_at,
            roles=user.role_codes,
            permissions=list(user.permissions),
            fields=user_fields.values_of(user),
            updated_at=user.updated_at,
        )


# ========================================================================
# Bootstrap: Create Super Admin on first run
# ========================================================================

def create_super_admin_if_needed(db: Session):
    """Create the initial super admin user if it doesn't exist."""
    if not settings.SUPER_ADMIN_PASSWORD:
        logger.warning("SUPER_ADMIN_PASSWORD is not set in .env: super admin not created or changed.")
        return
    existing = db.query(User).filter(User.username == settings.SUPER_ADMIN_USERNAME).first()
    if existing:
        # Always ensure superadmin is unlocked and password is current
        changed = False
        if existing.is_locked or existing.failed_attempts > 0:
            existing.is_locked = False
            existing.failed_attempts = 0
            changed = True
            logger.info("Super admin unlocked (was locked).")
        # Reset password to env var value on every startup
        existing.password_hash = hash_password(settings.SUPER_ADMIN_PASSWORD)
        changed = True
        if changed:
            db.commit()
            logger.info("Super admin password synced from env.")
        return

    logger.info("Creating super admin user...")

    user = User(
        username=settings.SUPER_ADMIN_USERNAME,
        email=settings.SUPER_ADMIN_EMAIL,
        mobile_no="0000000000",
        password_hash=hash_password(settings.SUPER_ADMIN_PASSWORD),
        full_name="Super Administrator",
        created_by="SYSTEM",
    )
    db.add(user)
    db.flush()

    # Assign SUPER_ADMIN role
    super_role = db.query(Role).filter(Role.role_code == "SUPER_ADMIN").first()
    if super_role:
        db.add(UserRole(user_id=user.id, role_id=super_role.id, assigned_by="SYSTEM"))

    db.commit()
    logger.info(f"Super admin created: {settings.SUPER_ADMIN_USERNAME}")


def seed_permissions_if_needed(db: Session):
    """Sync rbac_permissions with app.security.access_registry on startup. Idempotent.

    * a code the registry defines but the DB lacks is created;
    * a registry code whose name changed (menu renamed) gets the new name;
    * nothing is deleted or switched off — the DB is shared with builds that
      may still check codes this one dropped (Settings → Roles lists them as
      "not used by this build").

    First grants of a code created in THIS run (never re-granted after an
    admin unticks it): SUPER_ADMIN gets every new code; a new MOD_* goes to all
    active roles; a new page VIEW to active roles holding its module; a new
    page action to active roles holding the code its page `follow`s (none =
    SUPER_ADMIN only until ticked in Settings → Roles).
    """
    from app.security.access_registry import catalogue

    rows = catalogue()
    existing = {p.permission_code: p for p in db.query(Permission).all()}
    created, renamed = [], 0
    for r in rows:
        p = existing.get(r["code"])
        if p is None:
            db.add(Permission(permission_name=r["name"], permission_code=r["code"],
                              module=r["module"], action=r["action"], resource=r["resource"]))
            created.append(r)
        elif p.permission_name != r["name"]:
            p.permission_name = r["name"]
            renamed += 1

    if not created and not renamed:
        logger.info("All permissions already seeded")
        return
    db.commit()
    if renamed:
        logger.info(f"Renamed {renamed} permissions to match the menu")
    if not created:
        return
    logger.info(f"Seeded {len(created)} new permissions: {', '.join(r['code'] for r in created)}")

    perm_id = {p.permission_code: p.id for p in db.query(Permission).all()}
    code_of = {v: k for k, v in perm_id.items()}
    roles = db.query(Role).filter(Role.is_active == True).all()  # noqa: E712
    held = {role.id: {code_of.get(rp.permission_id) for rp in
                      db.query(RolePermission).filter(RolePermission.role_id == role.id).all()}
            for role in roles}

    def grant(role, code, by):
        if code not in held[role.id]:
            db.add(RolePermission(role_id=role.id, permission_id=perm_id[code], granted_by=by))
            held[role.id].add(code)
            return 1
        return 0

    granted = 0
    for role in roles:
        if role.role_code == "SUPER_ADMIN":
            granted += sum(grant(role, r["code"], "SYSTEM") for r in created)
    # MOD_* first, then whatever follows a code (a page action may follow
    # another new action of the same page, so repeat until nothing changes)
    for role in roles:
        for r in created:
            if r["module"] == "module_access":
                granted += grant(role, r["code"], "SYSTEM_MODULE_SEED")
    by = {"page_access": "SYSTEM_PAGE_SEED", "page_action": "SYSTEM_ACTION_SEED"}
    while True:
        n = 0
        for role in roles:
            for r in created:
                if r["follow"] and r["follow"] in held[role.id]:
                    n += grant(role, r["code"], by.get(r["module"], "SYSTEM"))
        granted += n
        if not n:
            break
    db.commit()
    logger.info(f"Granted {granted} role-permission rows for the new codes "
                f"(SUPER_ADMIN + visibility-preserving follows)")
