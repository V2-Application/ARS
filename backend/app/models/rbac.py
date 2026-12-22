"""
RBAC Models: Roles, Permissions, Users, User-Roles
"""
from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, ForeignKey, UniqueConstraint
)
from sqlalchemy.orm import relationship
from app.database.session import Base


class Role(Base):
    __tablename__ = "rbac_roles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    role_name = Column(String(100), nullable=False, unique=True)
    role_code = Column(String(50), nullable=False, unique=True)
    description = Column(String(500))
    is_system_role = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(String(100))

    # Relationships
    role_permissions = relationship("RolePermission", back_populates="role", lazy="selectin")
    user_roles = relationship("UserRole", back_populates="role", lazy="selectin")
    column_restrictions = relationship("ColumnRestriction", back_populates="role", lazy="selectin")


class Permission(Base):
    __tablename__ = "rbac_permissions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    permission_name = Column(String(200), nullable=False)
    permission_code = Column(String(100), nullable=False, unique=True)
    module = Column(String(100), nullable=False)
    action = Column(String(50), nullable=False)
    resource = Column(String(200))
    description = Column(String(500))
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    role_permissions = relationship("RolePermission", back_populates="permission", lazy="selectin")


class RolePermission(Base):
    __tablename__ = "rbac_role_permissions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    role_id = Column(Integer, ForeignKey("rbac_roles.id"), nullable=False)
    permission_id = Column(Integer, ForeignKey("rbac_permissions.id"), nullable=False)
    granted_at = Column(DateTime, default=datetime.utcnow)
    granted_by = Column(String(100))

    __table_args__ = (
        UniqueConstraint("role_id", "permission_id", name="uq_role_permission"),
    )

    # Relationships - use selectin for eager loading
    role = relationship("Role", back_populates="role_permissions")
    permission = relationship("Permission", back_populates="role_permissions", lazy="selectin")


class User(Base):
    __tablename__ = "rbac_users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(100), nullable=False, unique=True, index=True)
    # Email is NOT unique (user rule 2026-11-10: only the mobile number is) — several users
    # may share one mail box. Startup drops the old UNIQUE on live DBs (user_fields.ensure_schema).
    email = Column(String(200), index=True)
    mobile_no = Column(String(15), nullable=False, unique=True, index=True)
    password_hash = Column(String(500), nullable=False)
    full_name = Column(String(200), nullable=False)
    employee_code = Column(String(50))
    phone = Column(String(20))
    is_active = Column(Boolean, default=True)
    is_locked = Column(Boolean, default=False)
    failed_attempts = Column(Integer, default=0)
    last_login = Column(DateTime)
    password_changed_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(String(100))

    # Relationships
    user_roles = relationship("UserRole", back_populates="user", lazy="selectin")
    store_access = relationship("UserStoreAccess", back_populates="user", lazy="selectin")
    region_access = relationship("UserRegionAccess", back_populates="user", lazy="selectin")
    category_access = relationship("UserCategoryAccess", back_populates="user", lazy="selectin")
    # extra details (Department, Designation … — Settings › Users › Fields)
    # lazy "select": not read on every request's login check; list_users loads them in one go
    field_values = relationship("UserFieldValue", back_populates="user", lazy="select",
                                cascade="all, delete-orphan")

    # A role switched off in Settings → Roles (is_active = 0) grants nothing,
    # but its assignments are kept, so switching it back on restores them.
    @property
    def roles(self):
        return [ur.role for ur in self.user_roles if ur.is_active and ur.role and ur.role.is_active]

    @property
    def role_codes(self):
        return [r.role_code for r in self.roles]

    @property
    def permissions(self):
        perms = set()
        for ur in self.user_roles:
            if ur.is_active and ur.role and ur.role.is_active:
                for rp in ur.role.role_permissions:
                    if rp.permission and rp.permission.is_active:
                        perms.add(rp.permission.permission_code)
        return perms


class UserRole(Base):
    __tablename__ = "rbac_user_roles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("rbac_users.id"), nullable=False)
    role_id = Column(Integer, ForeignKey("rbac_roles.id"), nullable=False)
    assigned_at = Column(DateTime, default=datetime.utcnow)
    assigned_by = Column(String(100))
    is_active = Column(Boolean, default=True)

    __table_args__ = (
        UniqueConstraint("user_id", "role_id", name="uq_user_role"),
    )

    # Relationships - use selectin for eager loading
    user = relationship("User", back_populates="user_roles")
    role = relationship("Role", back_populates="user_roles", lazy="selectin")


class UserField(Base):
    """An extra detail kept for every user, added on Settings › Users › Fields
    (Department, Designation, Location … or anything the business needs).
    field_type: text (typing suggests the values already saved, for uniform spelling),
    choice (only the values in `options`, one per line), number, date."""
    __tablename__ = "rbac_user_fields"

    id = Column(Integer, primary_key=True, autoincrement=True)
    field_key = Column(String(60), nullable=False, unique=True)   # from the first label; never changes
    label = Column(String(100), nullable=False)
    field_type = Column(String(20), nullable=False, default="text")
    options = Column(String(4000))
    is_required = Column(Boolean, default=False)
    show_in_table = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)     # False = hidden: kept with its values, not asked
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String(100))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(100))


class UserFieldValue(Base):
    """One user's value for one extra field."""
    __tablename__ = "rbac_user_field_values"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("rbac_users.id"), nullable=False, index=True)
    field_id = Column(Integer, ForeignKey("rbac_user_fields.id"), nullable=False, index=True)
    value = Column(String(500))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(100))

    __table_args__ = (
        UniqueConstraint("user_id", "field_id", name="uq_user_field_value"),
    )

    user = relationship("User", back_populates="field_values")
    field = relationship("UserField", lazy="selectin")


class UserSession(Base):
    """One row per login (jti-keyed). Enables single-login enforcement,
    remote revocation and an active-sessions view. Tokens carrying a jti
    are only honoured while their session row is active; legacy tokens
    without a jti stay valid until they expire (migration grace)."""
    __tablename__ = "rbac_user_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("rbac_users.id"), nullable=False, index=True)
    username = Column(String(100), nullable=False)
    jti = Column(String(64), nullable=False, unique=True, index=True)
    ip_address = Column(String(64))
    created_at = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    is_active = Column(Boolean, default=True, index=True)
    revoked_by = Column(String(100))
    revoked_at = Column(DateTime)
