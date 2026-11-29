"""Tenant core & identity (spec 6.2)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.core.security import utcnow
from app.models.base import (
    ID,
    PK,
    Base,
    DtNow,
    Flag,
    FlagOn,
    Ref,
    Str16,
    Str30,
    Str40,
    Str60,
    Str120,
    Str255,
    TenantScoped,
)


class Branch(TenantScoped, Base):
    __tablename__ = "branches"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_branch_code"),)
    code: Mapped[Str30]
    name: Mapped[Str120]
    address: Mapped[str | None]
    business_type_override: Mapped[str | None] = mapped_column(String(30))
    timezone: Mapped[str | None] = mapped_column(String(60))
    is_active: Mapped[FlagOn]


class Device(TenantScoped, Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "code", name="uq_device_code"),)
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[Ref]
    code: Mapped[Str30]
    name: Mapped[Str120]
    kind: Mapped[Str16] = mapped_column(default="REGISTER")  # REGISTER / KDS / BACKOFFICE
    credential_hash: Mapped[str | None] = mapped_column(String(128))
    default_department_key: Mapped[str | None] = mapped_column(String(32))
    last_seq: Mapped[int] = mapped_column(default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    app_version: Mapped[str | None] = mapped_column(String(30))
    is_active: Mapped[FlagOn]


class User(Base):
    """tenant_id is NULL only for platform staff (SUPER_ADMIN / PLATFORM_SUPPORT).

    Not TenantScoped because of that NULL: every service query on users filters tenant explicitly.
    """

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "username", name="uq_user_username"),)
    tenant_fks = {"default_branch_id": "branches"}
    id: Mapped[PK]
    tenant_id: Mapped[int | None] = mapped_column(ID, ForeignKey("tenants.id"))
    username: Mapped[Str60]
    email: Mapped[str | None]
    phone: Mapped[str | None] = mapped_column(String(30))
    role: Mapped[Str30]  # primary role (also see user_branch_roles)
    password_hash: Mapped[str]
    pin_hash: Mapped[str | None]
    must_reset_password: Mapped[Flag]
    is_active: Mapped[FlagOn]
    default_branch_id: Mapped[int | None] = mapped_column(ID)
    avatar_key: Mapped[str | None]
    created_at: Mapped[DtNow]
    updated_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6), default=utcnow, onupdate=utcnow)


class UserBranchRole(TenantScoped, Base):
    __tablename__ = "user_branch_roles"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "branch_id", "role", name="uq_user_branch_role"),)
    tenant_fks = {"user_id": "users", "branch_id": "branches"}
    user_id: Mapped[Ref]
    branch_id: Mapped[Ref]
    role: Mapped[Str30]


class RolePermission(TenantScoped, Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("tenant_id", "role", "permission_key", name="uq_role_permission"),)
    role: Mapped[Str30]
    permission_key: Mapped[Str60]
    version: Mapped[int] = mapped_column(default=1)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[PK]
    tenant_id: Mapped[int | None] = mapped_column(ID, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(ID)
    device_id: Mapped[int | None] = mapped_column(ID)
    branch_id: Mapped[int | None] = mapped_column(ID)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    impersonation_id: Mapped[int | None] = mapped_column(ID)
    expires_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    revoked_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    created_at: Mapped[DtNow]


class TenantSetting(TenantScoped, Base):
    __tablename__ = "tenant_settings"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_tenant_setting"),)
    key: Mapped[Str60]
    value: Mapped[str | None] = mapped_column(String(1000))
    value_type: Mapped[Str16] = mapped_column(default="string")


class TenantFeatureFlag(TenantScoped, Base):
    """Modules switched on for this tenant by its preset (spec 5.1)."""

    __tablename__ = "tenant_feature_flags"
    __table_args__ = (UniqueConstraint("tenant_id", "module_key", name="uq_tenant_feature_flag"),)
    module_key: Mapped[Str60]
    enabled: Mapped[FlagOn]
    source: Mapped[Str30] = mapped_column(default="PRESET")


class AuditLog(TenantScoped, Base):
    __tablename__ = "audit_log"
    tenant_fks = {"user_id": "users"}
    branch_id: Mapped[int | None] = mapped_column(ID)
    user_id: Mapped[int | None] = mapped_column(ID)
    actor_user_id: Mapped[int | None] = mapped_column(ID)  # impersonator, if any
    action: Mapped[Str60]
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(ID)
    details_json: Mapped[dict | None] = mapped_column(JSON)


class Counter(TenantScoped, Base):
    """Per-tenant gapless-ish sequences (receipt numbers, PO numbers, entry numbers)."""

    __tablename__ = "counters"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_counter_key"),)
    key: Mapped[Str60]
    value: Mapped[int] = mapped_column(default=0)


__all__ = ["Branch", "Device", "User", "UserBranchRole", "RolePermission", "RefreshToken", "TenantSetting",
           "TenantFeatureFlag", "AuditLog", "Counter"]
_ = (Str40, Str255)
