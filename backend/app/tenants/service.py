"""Tenant lifecycle: create, apply a business preset (additive + idempotent), resolve enabled modules."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as acc
from app.core.common import Conflict, DomainError, set_setting
from app.core.permissions import ROLE_PERMISSIONS
from app.core.security import hash_password, utcnow
from app.core.tenancy import TenantContext, current_context, reset_context, set_context
from app.models.catalog import Category, Department, PriceList, ScaleBarcodeRule, TaxClass, UnitOfMeasure
from app.models.identity import Branch, RolePermission, TenantFeatureFlag, User, UserBranchRole
from app.models.platform import (
    AiQuotaPeriod,
    Plan,
    PlanFeature,
    Subscription,
    Tenant,
    TenantFeatureOverride,
)
from app.presets.data import (
    ALL_MODULES,
    BUSINESS_TYPES,
    CORE_MODULES,
    DEFAULT_SCALE_RULES,
    DEFAULT_TAX_CLASSES,
    PRESET_MODULES,
    PRESET_SEEDS,
)


async def apply_preset(session: AsyncSession, business_type: str, seed_catalog: bool = True) -> dict[str, int]:
    """Switch on the preset's modules and seed departments/categories/units/tax. Never deletes or renames."""
    if business_type not in BUSINESS_TYPES:
        raise DomainError(f"Unknown business type {business_type}")
    added = {"modules": 0, "departments": 0, "categories": 0, "units": 0, "tax_classes": 0}

    have = {m for (m,) in (await session.execute(select(TenantFeatureFlag.module_key))).all()}
    for m in sorted(PRESET_MODULES[business_type]):
        if m not in have:
            session.add(TenantFeatureFlag(module_key=m, enabled=True, source="PRESET"))
            added["modules"] += 1

    if not seed_catalog:  # legacy migration: the shop's own departments/categories/units win over the preset
        seed = {"departments": [], "categories": [], "units": []}
    else:
        seed = PRESET_SEEDS[business_type]
    have_d = {k for (k,) in (await session.execute(select(Department.key))).all()}
    for i, (key, name) in enumerate(seed["departments"]):
        if key not in have_d:
            session.add(Department(key=key, name=name, sort_order=i))
            added["departments"] += 1
    have_c = {n for (n,) in (await session.execute(select(Category.name))).all()}
    for name, dept in seed["categories"]:
        if name not in have_c:
            session.add(Category(name=name, department_key=dept))
            added["categories"] += 1
    have_u = {n for (n,) in (await session.execute(select(UnitOfMeasure.name))).all()}
    for name, abbr, kind in seed["units"]:
        if name not in have_u:
            session.add(UnitOfMeasure(name=name, abbreviation=abbr, kind=kind))
            added["units"] += 1
    have_t = {c for (c,) in (await session.execute(select(TaxClass.code))).all()}
    for code, name, rate, inclusive, default in DEFAULT_TAX_CLASSES:
        if code not in have_t:
            session.add(TaxClass(code=code, name=name, rate=rate, is_inclusive=inclusive, is_default=default))
            added["tax_classes"] += 1
    if not (await session.execute(select(PriceList.id))).first():
        session.add(PriceList(code="RETAIL", name="Retail", is_default=True))
    if "catalog.scale_barcodes" in PRESET_MODULES[business_type]:
        have_p = {p for (p,) in (await session.execute(select(ScaleBarcodeRule.prefix))).all()}
        for r in DEFAULT_SCALE_RULES:
            if r["prefix"] not in have_p:
                session.add(ScaleBarcodeRule(**r))
    await session.flush()
    return added


async def create_tenant(
    session: AsyncSession,
    *,
    slug: str,
    name: str,
    business_type: str,
    plan_code: str = "STARTER",
    owner_username: str | None,
    owner_password: str | None,
    owner_email: str | None = None,
    seed_catalog: bool = True,
    country: str = "TZ",
    currency: str = "TZS",
    timezone: str = "Africa/Dar_es_Salaam",
    branch_name: str = "Main branch",
) -> tuple[Tenant, User | None, Branch]:
    """Platform operation (Super Admin). Creates the tenant, HQ branch, owner, chart of accounts and preset."""
    if business_type not in BUSINESS_TYPES:
        raise DomainError(f"Unknown business type {business_type}")
    if (await session.execute(select(Tenant.id).where(Tenant.slug == slug))).first():
        raise Conflict(f"Tenant slug '{slug}' is taken")
    plan = (await session.execute(select(Plan).where(Plan.code == plan_code))).scalar_one_or_none()
    if plan is None:
        raise DomainError(f"Unknown plan {plan_code}")

    tenant = Tenant(slug=slug, name=name, business_type=business_type, plan_id=plan.id, country=country,
                    currency=currency, timezone=timezone)
    session.add(tenant)
    await session.flush()
    session.add(Subscription(tenant_id=tenant.id, plan_id=plan.id))
    session.add(AiQuotaPeriod(tenant_id=tenant.id, period=utcnow().strftime("%Y-%m"), credits_limit=plan.ai_credits_monthly))
    await session.flush()

    prev = current_context()
    token = set_context(TenantContext(tenant_id=tenant.id, role="PLATFORM_SEED"))
    try:
        branch = Branch(code="MAIN", name=branch_name)
        session.add(branch)
        await session.flush()
        owner = None
        if owner_username and owner_password:  # a migration passes None and imports the shop's own users
            owner = User(tenant_id=tenant.id, username=owner_username, email=owner_email, role="OWNER",
                         password_hash=hash_password(owner_password), default_branch_id=branch.id)
            session.add(owner)
            await session.flush()
            session.add(UserBranchRole(user_id=owner.id, branch_id=branch.id, role="OWNER"))
        for role, perms in ROLE_PERMISSIONS.items():
            for perm in perms:
                session.add(RolePermission(role=role, permission_key=perm))
        await acc.seed_chart(session)
        await apply_preset(session, business_type, seed_catalog)
        await set_setting(session, "receipt_footer", "Thank you for shopping with us")
        await session.flush()
    finally:
        reset_context(token)
        if prev is not None:
            set_context(prev)
    return tenant, owner, branch


async def resolve_modules(session: AsyncSession, tenant: Tenant) -> frozenset[str]:
    """effective = core + ((plan features U enabled overrides) - disabled overrides) ∩ tenant flags (spec 4.3)."""
    plan_mods = {
        m for (m,) in (
            await session.execute(select(PlanFeature.module_key).where(PlanFeature.plan_id == tenant.plan_id, PlanFeature.enabled.is_(True)))
        ).all()
    }
    now = utcnow()
    allowed = set(plan_mods)
    for ov in (await session.execute(select(TenantFeatureOverride).where(TenantFeatureOverride.tenant_id == tenant.id))).scalars():
        if ov.expires_at is not None and ov.expires_at < now:
            continue
        (allowed.add if ov.enabled else allowed.discard)(ov.module_key)
    flags = {
        m for (m,) in (
            await session.execute(
                select(TenantFeatureFlag.module_key).where(
                    TenantFeatureFlag.tenant_id == tenant.id, TenantFeatureFlag.enabled.is_(True)
                ).execution_options(skip_tenant_filter=True)
            )
        ).all()
    }
    return frozenset(CORE_MODULES | (allowed & flags & set(ALL_MODULES)))


async def seed_platform(session: AsyncSession) -> None:
    """Plans, plan features and AI prices. Idempotent; run once per environment."""
    from decimal import Decimal

    from app.models.platform import AiModelPrice
    from app.presets.data import AI_PRICES, PLAN_DEFS

    for pd in PLAN_DEFS:
        plan = (await session.execute(select(Plan).where(Plan.code == pd["code"]))).scalar_one_or_none()
        if plan is None:
            plan = Plan(code=pd["code"], name=pd["name"], price_per_branch=Decimal(pd["price"]),
                        max_branches=pd["branches"], max_devices=pd["devices"], ai_credits_monthly=pd["credits"])
            session.add(plan)
            await session.flush()
        have = {m for (m,) in (await session.execute(select(PlanFeature.module_key).where(PlanFeature.plan_id == plan.id))).all()}
        for m in sorted(pd["modules"]):
            if m not in have:
                session.add(PlanFeature(plan_id=plan.id, module_key=m, enabled=True))
    have_models = {m for (m,) in (await session.execute(select(AiModelPrice.model_id))).all()}
    for model, i, o, cr, cw in AI_PRICES:
        if model not in have_models:
            session.add(AiModelPrice(model_id=model, input_per_mtok=Decimal(i), output_per_mtok=Decimal(o),
                                     cache_read_per_mtok=Decimal(cr), cache_write_per_mtok=Decimal(cw)))
    await session.flush()


_ = datetime
