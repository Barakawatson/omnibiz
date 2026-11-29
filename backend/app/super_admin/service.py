"""Super Admin (platform owner) operations. Platform code: it manages tenants and may aggregate ACROSS tenants,
which is the only legitimate use of `skip_tenant_filter` (CLAUDE.md section 2). It can read tenant business data
ONLY through an impersonation session (auth.service.start_impersonation), which is time-boxed and audited.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, NotFound
from app.core.security import utcnow
from app.models.ai import AiUsageEvent
from app.models.identity import Device
from app.models.platform import (
    AiQuotaPeriod,
    Plan,
    PlatformAuditLog,
    Subscription,
    Tenant,
    TenantFeatureOverride,
)
from app.models.sales import Sale
from app.presets.data import ALL_MODULES

CROSS_TENANT = {"skip_tenant_filter": True}  # platform aggregation only; never in tenant-facing code


async def platform_audit(session: AsyncSession, actor_id: int | None, action: str, tenant_id: int | None = None,
                         details: dict[str, Any] | None = None, ip: str | None = None) -> None:
    session.add(PlatformAuditLog(actor_id=actor_id, action=action, tenant_id=tenant_id, details_json=details, ip=ip))
    await session.flush()


async def list_tenants(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(Tenant, Plan.code).join(Plan, Plan.id == Tenant.plan_id, isouter=True).order_by(Tenant.id))).all()
    sales = dict((await session.execute(
        select(Sale.tenant_id, func.max(Sale.synced_at)).group_by(Sale.tenant_id).execution_options(**CROSS_TENANT))).all())
    return [{"id": t.id, "slug": t.slug, "name": t.name, "business_type": t.business_type, "plan": plan, "status": t.status,
             "country": t.country, "ai_enabled": t.ai_enabled, "last_sync": sales[t.id].isoformat() if sales.get(t.id) else None}
            for t, plan in rows]


async def get_tenant(session: AsyncSession, tenant_id: int) -> Tenant:
    t = await session.get(Tenant, tenant_id)
    if t is None:
        raise NotFound("Tenant not found")
    return t


async def set_status(session: AsyncSession, actor_id: int, tenant_id: int, status: str, ip: str | None = None) -> Tenant:
    if status not in {"ACTIVE", "SUSPENDED"}:
        raise DomainError("status must be ACTIVE or SUSPENDED")
    t = await get_tenant(session, tenant_id)
    t.status = status
    await platform_audit(session, actor_id, f"tenant.{status.lower()}", tenant_id, ip=ip)
    return t


async def change_plan(session: AsyncSession, actor_id: int, tenant_id: int, plan_code: str) -> Tenant:
    t = await get_tenant(session, tenant_id)
    plan = (await session.execute(select(Plan).where(Plan.code == plan_code))).scalar_one_or_none()
    if plan is None:
        raise DomainError("Unknown plan")
    t.plan_id = plan.id
    session.add(Subscription(tenant_id=t.id, plan_id=plan.id))
    period = utcnow().strftime("%Y-%m")
    q = (await session.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == t.id, AiQuotaPeriod.period == period))).scalar_one_or_none()
    if q is not None:
        q.credits_limit = max(q.credits_limit, plan.ai_credits_monthly)
    await platform_audit(session, actor_id, "tenant.change_plan", t.id, {"plan": plan_code})
    return t


async def set_feature_override(session: AsyncSession, actor_id: int, tenant_id: int, module_key: str, enabled: bool,
                               expires_at: Any = None) -> TenantFeatureOverride:
    if module_key not in ALL_MODULES:
        raise DomainError(f"Unknown module {module_key}")
    await get_tenant(session, tenant_id)
    ov = (await session.execute(select(TenantFeatureOverride).where(
        TenantFeatureOverride.tenant_id == tenant_id, TenantFeatureOverride.module_key == module_key))).scalar_one_or_none()
    if ov is None:
        ov = TenantFeatureOverride(tenant_id=tenant_id, module_key=module_key)
        session.add(ov)
    ov.enabled, ov.expires_at, ov.set_by = enabled, expires_at, actor_id
    await platform_audit(session, actor_id, "tenant.feature_override", tenant_id, {"module": module_key, "enabled": enabled})
    await session.flush()
    return ov


async def set_ai_quota(session: AsyncSession, actor_id: int, tenant_id: int, credits_limit: int | None = None,
                       ai_enabled: bool | None = None) -> dict[str, Any]:
    t = await get_tenant(session, tenant_id)
    if ai_enabled is not None:
        t.ai_enabled = ai_enabled
    period = utcnow().strftime("%Y-%m")
    q = (await session.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == tenant_id, AiQuotaPeriod.period == period))).scalar_one_or_none()
    if q is None:
        q = AiQuotaPeriod(tenant_id=tenant_id, period=period)
        session.add(q)
    if credits_limit is not None:
        q.credits_limit = max(0, credits_limit)
    await platform_audit(session, actor_id, "tenant.ai_quota", tenant_id, {"limit": credits_limit, "enabled": ai_enabled})
    await session.flush()
    return {"limit": q.credits_limit, "used": q.credits_used, "ai_enabled": t.ai_enabled}


async def ai_usage(session: AsyncSession) -> list[dict[str, Any]]:
    period = utcnow().strftime("%Y-%m")
    rows = (await session.execute(
        select(Tenant.id, Tenant.name, AiQuotaPeriod.credits_limit, AiQuotaPeriod.credits_used)
        .join(AiQuotaPeriod, (AiQuotaPeriod.tenant_id == Tenant.id) & (AiQuotaPeriod.period == period), isouter=True))).all()
    by_model = (await session.execute(
        select(AiUsageEvent.tenant_id, AiUsageEvent.model, func.sum(AiUsageEvent.credits))
        .group_by(AiUsageEvent.tenant_id, AiUsageEvent.model).execution_options(**CROSS_TENANT))).all()
    models: dict[int, dict[str, int]] = {}
    for tid, model, cr in by_model:
        models.setdefault(tid, {})[model] = int(cr or 0)
    return [{"tenant_id": i, "name": n, "credits_limit": lim or 0, "credits_used": used or 0, "by_model": models.get(i, {})}
            for i, n, lim, used in rows]


async def platform_analytics(session: AsyncSession) -> dict[str, Any]:
    tenants = (await session.execute(select(func.count()).select_from(Tenant))).scalar_one()
    active = (await session.execute(select(func.count()).select_from(Tenant).where(Tenant.status == "ACTIVE"))).scalar_one()
    sales_n, gmv = (await session.execute(
        select(func.count(), func.coalesce(func.sum(Sale.total), 0)).where(Sale.status == "COMPLETED").execution_options(**CROSS_TENANT))).one()
    devices = (await session.execute(select(func.count()).select_from(Device).where(Device.is_active.is_(True)).execution_options(**CROSS_TENANT))).scalar_one()
    return {"tenants": tenants, "active_tenants": active, "sales_count": sales_n, "gmv": str(gmv), "active_devices": devices}
