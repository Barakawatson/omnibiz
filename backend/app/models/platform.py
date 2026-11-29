"""Platform tables (no tenant_id of their own) and platform-managed tenant-keyed tables."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    ID,
    PK,
    Base,
    DtNow,
    Flag,
    FlagOn,
    Money0,
    Ref,
    Str16,
    Str30,
    Str40,
    Str60,
    Str120,
    Str255,
)


class Tenant(Base):
    __tablename__ = "tenants"
    platform_table = True
    id: Mapped[PK]
    slug: Mapped[Str60] = mapped_column(unique=True)
    name: Mapped[Str120]
    business_type: Mapped[Str30] = mapped_column(default="RETAIL")
    plan_id: Mapped[int | None] = mapped_column(ID, ForeignKey("plans.id"))
    status: Mapped[Str30] = mapped_column(default="ACTIVE")  # ACTIVE / SUSPENDED
    country: Mapped[Str16] = mapped_column(default="TZ")
    currency: Mapped[Str16] = mapped_column(default="TZS")
    timezone: Mapped[Str60] = mapped_column(default="Africa/Dar_es_Salaam")
    costing_method: Mapped[Str30] = mapped_column(default="WEIGHTED_AVERAGE")  # or BATCH_ACTUAL
    negative_stock_policy: Mapped[Str30] = mapped_column(default="ACCEPT_AND_FLAG")  # or QUARANTINE (D4)
    offline_mobile_money_cap: Mapped[Money0]
    ai_enabled: Mapped[FlagOn]
    created_at: Mapped[DtNow]


class Plan(Base):
    __tablename__ = "plans"
    platform_table = True
    id: Mapped[PK]
    code: Mapped[Str30] = mapped_column(unique=True)
    name: Mapped[Str60]
    price_per_branch: Mapped[Money0]
    max_branches: Mapped[int | None]
    max_devices: Mapped[int | None]
    ai_credits_monthly: Mapped[int] = mapped_column(default=0)
    ai_model: Mapped[str | None] = mapped_column(String(60))
    limits_json: Mapped[dict | None] = mapped_column(JSON)


class PlanFeature(Base):
    __tablename__ = "plan_features"
    platform_table = True
    __table_args__ = (UniqueConstraint("plan_id", "module_key", name="uq_plan_feature"),)
    id: Mapped[PK]
    plan_id: Mapped[int] = mapped_column(ID, ForeignKey("plans.id"))
    module_key: Mapped[Str60]
    enabled: Mapped[FlagOn]


class AiModelPrice(Base):
    __tablename__ = "ai_model_prices"
    platform_table = True
    id: Mapped[PK]
    model_id: Mapped[Str60]
    input_per_mtok: Mapped[Decimal] = mapped_column(Numeric(19, 4))
    output_per_mtok: Mapped[Decimal] = mapped_column(Numeric(19, 4))
    cache_read_per_mtok: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"))
    cache_write_per_mtok: Mapped[Decimal] = mapped_column(Numeric(19, 4), default=Decimal("0"))
    effective_from: Mapped[DtNow]


class TenantFeatureOverride(Base):
    __tablename__ = "tenant_feature_overrides"
    platform_table = True
    __table_args__ = (UniqueConstraint("tenant_id", "module_key", name="uq_tenant_feature_override"),)
    id: Mapped[PK]
    tenant_id: Mapped[int] = mapped_column(ID, ForeignKey("tenants.id"))
    module_key: Mapped[Str60]
    enabled: Mapped[Flag]
    expires_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    set_by: Mapped[int | None] = mapped_column(ID)


class Subscription(Base):
    __tablename__ = "subscriptions"
    platform_table = True
    id: Mapped[PK]
    tenant_id: Mapped[int] = mapped_column(ID, ForeignKey("tenants.id"))
    plan_id: Mapped[int] = mapped_column(ID, ForeignKey("plans.id"))
    period_start: Mapped[DtNow]
    period_end: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    status: Mapped[Str30] = mapped_column(default="ACTIVE")


class AiQuotaPeriod(Base):
    """AI credit ledger per tenant per month. 1 credit = 1/1000 USD of model cost (spec 4.3)."""

    __tablename__ = "ai_quota_periods"
    platform_table = True
    __table_args__ = (UniqueConstraint("tenant_id", "period", name="uq_ai_quota_period"),)
    id: Mapped[PK]
    tenant_id: Mapped[int] = mapped_column(ID, ForeignKey("tenants.id"))
    period: Mapped[Str16]  # YYYY-MM
    credits_limit: Mapped[int] = mapped_column(default=0)
    credits_used: Mapped[int] = mapped_column(default=0)
    credits_reserved: Mapped[int] = mapped_column(default=0)


class ImpersonationSession(Base):
    __tablename__ = "impersonation_sessions"
    platform_table = True
    id: Mapped[PK]
    super_admin_id: Mapped[int] = mapped_column(ID)
    tenant_id: Mapped[int] = mapped_column(ID, ForeignKey("tenants.id"))
    reason: Mapped[Str255]
    ticket_ref: Mapped[Str60]
    mode: Mapped[Str16] = mapped_column(default="READ")
    started_at: Mapped[DtNow]
    ends_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    ended_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class PlatformAuditLog(Base):
    __tablename__ = "platform_audit_log"
    platform_table = True
    id: Mapped[PK]
    actor_id: Mapped[int | None] = mapped_column(ID)
    action: Mapped[Str60]
    tenant_id: Mapped[int | None] = mapped_column(ID)
    details_json: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[DtNow]


__all__ = [n for n in dir() if n[0].isupper() and n not in {"ID", "PK", "Base"}]
_unused = (Ref, Str40, Str120, Str255, Money0)
