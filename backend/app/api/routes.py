"""HTTP API v1. Thin routers: validate, authorise, call ONE service, return strings for money (never floats)."""
from __future__ import annotations

import hmac
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as accounting
from app.ai_copilot import quota
from app.ai_copilot import tools as ai_tools
from app.ai_copilot.agent import Copilot, get_client
from app.auth import service as auth
from app.catalog import service as catalog
from app.core import db as appdb
from app.core.common import DomainError, Forbidden, NotFound, audit
from app.core.db import get_session
from app.core.deps import get_ctx, require, require_module, super_admin
from app.core.money import q
from app.core.tenancy import TenantContext, reset_context, set_context
from app.inventory import service as inventory
from app.models.catalog import (
    ModifierGroup,
    ModifierOption,
    Product,
    ProductUom,
    ProductVariant,
    TaxClass,
    UnitOfMeasure,
)
from app.models.identity import TenantSetting, User, UserBranchRole
from app.models.inventory import InventoryMovement, StockLevel
from app.models.platform import Plan, Tenant
from app.models.sales import Customer, Sale, SaleLine
from app.models.verticals import DiningTable
from app.payments import service as payments
from app.presets.data import ALL_MODULES
from app.purchasing import service as purchasing
from app.reports import service as reports
from app.sales import service as sales
from app.sales.schemas import RefundRequest, SyncRequest, SyncResponse, VoidRequest
from app.super_admin import service as platform
from app.tenants import service as tenants
from app.verticals.pharmacy import service as pharmacy
from app.verticals.restaurant import service as restaurant
from app.verticals.service import service as salon
from app.verticals.wholesale import service as wholesale

router = APIRouter(prefix="/api/v1")
# scope=function: commit/rollback runs BEFORE the response is sent (FastAPI >= 0.118 otherwise runs it after, so a client
# could be told 201 for data that is not committed yet, or for a commit that then fails).
Session = Depends(get_session, scope="function")



# ============================================================ response models (the frontend client is generated from these)
class PullVariant(BaseModel):
    id: int
    product_id: int
    name: str | None
    sku: str | None
    barcode: str | None
    price: str
    average_cost: str
    base_uom_id: int | None
    reorder_level: str
    promo_price: str | None
    promo_active: bool
    tax_class_id: int | None
    requires_prescription: bool
    is_controlled: bool
    track_expiry: bool
    service_duration_min: int | None
    department_key: str | None


class PullStock(BaseModel):
    variant_id: int
    batch_id: int
    on_hand: str


class PullTax(BaseModel):
    id: int
    rate: str
    inclusive: bool


class PullUom(BaseModel):
    id: int
    name: str
    abbr: str


class PullVariantUom(BaseModel):
    variant_id: int
    uom_id: int
    factor: str
    barcode: str | None


class PullCustomer(BaseModel):
    id: int
    name: str
    phone: str | None


class PullStaff(BaseModel):
    id: int
    username: str
    role: str
    pin_hash: str | None


class PullTable(BaseModel):
    id: int
    name: str
    seats: int
    status: str


class PullIdentity(BaseModel):
    tenant_id: int | None
    branch_id: int | None
    device_id: int | None
    business_type: str


class PullOut(BaseModel):
    cursor: str
    modules: list[str]
    identity: PullIdentity
    variants: list[PullVariant]
    variant_uoms: list[PullVariantUom]
    tables: list[PullTable]
    stock: list[PullStock]
    tax_classes: list[PullTax]
    uoms: list[PullUom]
    customers: list[PullCustomer]
    staff: list[PullStaff]


class TenantRow(BaseModel):
    id: int
    slug: str
    name: str
    business_type: str
    plan: str | None
    status: str
    country: str
    ai_enabled: bool
    last_sync: str | None


class PlanRow(BaseModel):
    code: str
    name: str
    price_per_branch: str
    max_branches: int | None
    ai_credits_monthly: int


class AnalyticsOut(BaseModel):
    tenants: int
    active_tenants: int
    sales_count: int
    gmv: str
    active_devices: int


class AiUsageRow(BaseModel):
    tenant_id: int
    name: str
    credits_limit: int
    credits_used: int
    by_model: dict[str, int]


class ImpersonationOut(BaseModel):
    access_token: str
    impersonation_id: int
    mode: str
    ends_at: str


class CreatedTenantOut(BaseModel):
    id: int
    slug: str
    owner_id: int | None
    branch_id: int


class AiReply(BaseModel):
    conversation_id: int
    text: str
    proposals: list[int]
    tools: list[str]
    credits_used: int
    refused: bool


class ProposalOut(BaseModel):
    id: int
    status: str
    result: dict[str, Any] | None = None


class AiQuotaOut(BaseModel):
    limit: int
    used: int
    reserved: int
    remaining: int


# ============================================================ auth
class LoginIn(BaseModel):
    username: str
    password: str
    tenant_slug: str | None = None
    device_code: str | None = None
    device_secret: str | None = None


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    must_reset_password: bool = False
    expires_in: int


def _tok(p: auth.TokenPair) -> TokenOut:
    return TokenOut(access_token=p.access_token, refresh_token=p.refresh_token, must_reset_password=p.must_reset_password,
                    expires_in=p.expires_in)


@router.post("/auth/login", response_model=TokenOut)
async def login(body: LoginIn, session: AsyncSession = Session) -> TokenOut:
    return _tok(await auth.login(session, username=body.username, password=body.password, tenant_slug=body.tenant_slug,
                                 device_code=body.device_code, device_secret=body.device_secret))


class RefreshIn(BaseModel):
    refresh_token: str


@router.post("/auth/refresh", response_model=TokenOut)
async def refresh(body: RefreshIn, session: AsyncSession = Session) -> TokenOut:
    return _tok(await auth.refresh(session, body.refresh_token))


@router.post("/auth/logout", status_code=204)
async def logout(body: RefreshIn, session: AsyncSession = Session) -> Response:
    await auth.logout(session, body.refresh_token)
    return Response(status_code=204)


class PinSwitchIn(BaseModel):
    username: str
    pin: str


@router.post("/auth/pin-switch", response_model=TokenOut)
async def pin_switch(body: PinSwitchIn, ctx: TenantContext = Depends(require("pos")), session: AsyncSession = Session) -> TokenOut:
    return _tok(await auth.pin_switch(session, ctx, body.username, body.pin))


class PinIn(BaseModel):
    pin: str


@router.post("/auth/pin", status_code=204)
async def set_pin(body: PinIn, ctx: TenantContext = Depends(require("pos")), session: AsyncSession = Session) -> Response:
    assert ctx.user_id is not None
    await auth.set_pin(session, ctx.user_id, body.pin)
    return Response(status_code=204)


class DeviceIn(BaseModel):
    branch_id: int
    code: str
    name: str
    kind: str = "REGISTER"


@router.post("/auth/devices", status_code=201)
async def register_device(body: DeviceIn, ctx: TenantContext = Depends(require("terminals")), session: AsyncSession = Session) -> dict[str, Any]:
    dev, secret = await auth.register_device(session, ctx, branch_id=body.branch_id, code=body.code, name=body.name, kind=body.kind)
    return {"id": dev.id, "code": dev.code, "device_secret": secret, "note": "Shown once; store it on the device."}


# ============================================================ super admin
class NewTenantIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,40}$")
    name: str
    business_type: str
    plan_code: str = "STARTER"
    owner_username: str
    owner_password: str = Field(min_length=8)
    owner_email: str | None = None
    country: str = "TZ"
    currency: str = "TZS"
    timezone: str = "Africa/Dar_es_Salaam"


@router.get("/admin/plans", response_model=list[PlanRow])
async def admin_plans(_: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return [{"code": p.code, "name": p.name, "price_per_branch": str(p.price_per_branch), "max_branches": p.max_branches,
             "ai_credits_monthly": p.ai_credits_monthly} for p in (await session.execute(select(Plan).order_by(Plan.id))).scalars()]


@router.get("/admin/tenants", response_model=list[TenantRow])
async def admin_tenants(_: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await platform.list_tenants(session)


@router.post("/admin/tenants", status_code=201, response_model=CreatedTenantOut)
async def admin_create_tenant(body: NewTenantIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    t, owner, branch = await tenants.create_tenant(session, **body.model_dump())
    await platform.platform_audit(session, ctx.user_id, "tenant.create", t.id, {"slug": t.slug, "type": t.business_type})
    return {"id": t.id, "slug": t.slug, "owner_id": owner.id if owner else None, "branch_id": branch.id}


class StatusIn(BaseModel):
    status: str


@router.post("/admin/tenants/{tenant_id}/status")
async def admin_status(tenant_id: int, body: StatusIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    t = await platform.set_status(session, ctx.user_id or 0, tenant_id, body.status)
    return {"id": t.id, "status": t.status}


class PlanIn(BaseModel):
    plan_code: str


@router.post("/admin/tenants/{tenant_id}/plan")
async def admin_plan(tenant_id: int, body: PlanIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    t = await platform.change_plan(session, ctx.user_id or 0, tenant_id, body.plan_code)
    return {"id": t.id, "plan_id": t.plan_id}


class FeatureIn(BaseModel):
    module_key: str
    enabled: bool
    expires_at: datetime | None = None


@router.post("/admin/tenants/{tenant_id}/features")
async def admin_feature(tenant_id: int, body: FeatureIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    ov = await platform.set_feature_override(session, ctx.user_id or 0, tenant_id, body.module_key, body.enabled, body.expires_at)
    return {"module_key": ov.module_key, "enabled": ov.enabled, "known_modules": list(ALL_MODULES)}


class QuotaIn(BaseModel):
    credits_limit: int | None = None
    ai_enabled: bool | None = None


@router.post("/admin/tenants/{tenant_id}/ai-quota")
async def admin_quota(tenant_id: int, body: QuotaIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    return await platform.set_ai_quota(session, ctx.user_id or 0, tenant_id, body.credits_limit, body.ai_enabled)


@router.get("/admin/ai-usage", response_model=list[AiUsageRow])
async def admin_ai_usage(_: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await platform.ai_usage(session)


@router.get("/admin/analytics", response_model=AnalyticsOut)
async def admin_analytics(_: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    return await platform.platform_analytics(session)


class ImpersonateIn(BaseModel):
    tenant_id: int
    reason: str
    ticket_ref: str
    minutes: int = 30
    write: bool = False


@router.post("/admin/impersonations", status_code=201, response_model=ImpersonationOut)
async def admin_impersonate(body: ImpersonateIn, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> dict[str, Any]:
    token, imp = await auth.start_impersonation(session, super_admin_id=ctx.user_id or 0, tenant_id=body.tenant_id, reason=body.reason,
                                                ticket_ref=body.ticket_ref, minutes=body.minutes, write=body.write)
    await platform.platform_audit(session, ctx.user_id, "impersonation.start", body.tenant_id,
                                  {"reason": body.reason, "ticket": body.ticket_ref, "mode": imp.mode, "id": imp.id})
    return {"access_token": token, "impersonation_id": imp.id, "mode": imp.mode, "ends_at": imp.ends_at.isoformat()}


@router.post("/admin/impersonations/{imp_id}/end", status_code=204)
async def admin_end_impersonation(imp_id: int, ctx: TenantContext = Depends(super_admin), session: AsyncSession = Session) -> Response:
    from app.core.security import utcnow
    from app.models.platform import ImpersonationSession

    imp = await session.get(ImpersonationSession, imp_id)
    if imp is None:
        raise NotFound("Session not found")
    imp.ended_at = utcnow()
    await platform.platform_audit(session, ctx.user_id, "impersonation.end", imp.tenant_id, {"id": imp.id})
    return Response(status_code=204)


# ============================================================ catalogue
class ProductIn(BaseModel):
    name: str
    price: Decimal = Field(ge=0)
    cost: Decimal = Field(default=Decimal("0"), ge=0)
    sku: str | None = None
    barcode: str | None = None
    department_key: str | None = None
    category_id: int | None = None
    base_uom_id: int | None = None
    tax_class_id: int | None = None
    track_expiry: bool = False
    requires_prescription: bool = False
    is_controlled: bool = False
    prep_seconds: int | None = None
    reorder_level: Decimal = Decimal("0")


def _variant(v: ProductVariant) -> dict[str, Any]:
    return {"id": v.id, "product_id": v.product_id, "name": v.name, "sku": v.sku, "barcode": v.barcode, "price": str(v.price),
            "average_cost": str(v.average_cost), "base_uom_id": v.base_uom_id, "reorder_level": str(v.reorder_level)}


@router.post("/catalog/products", status_code=201)
async def create_product(body: ProductIn, ctx: TenantContext = Depends(require("products")), session: AsyncSession = Session) -> dict[str, Any]:
    return _variant(await catalog.create_product(session, **body.model_dump()))


@router.get("/catalog/variants")
async def list_variants(query: str = "", limit: int = Query(50, le=200), ctx: TenantContext = Depends(require("pos")),
                        session: AsyncSession = Session) -> list[dict[str, Any]]:
    stmt = select(ProductVariant).where(ProductVariant.deleted_at.is_(None)).order_by(ProductVariant.name).limit(limit)
    if query:
        like = "%" + query.replace("%", r"\%").replace("_", r"\_") + "%"
        stmt = stmt.where((ProductVariant.name.like(like)) | (ProductVariant.sku.like(like)) | (ProductVariant.barcode.like(like)))
    return [_variant(v) for v in (await session.execute(stmt)).scalars()]


@router.get("/catalog/scan/{code}")
async def scan(code: str, ctx: TenantContext = Depends(require("pos")), session: AsyncSession = Session) -> dict[str, Any]:
    hit = await catalog.find_by_barcode(session, code)
    if hit is None:
        raise NotFound("No product matches that barcode")
    return {"variant": _variant(hit.variant), "uom_id": hit.uom_id, "factor": str(hit.factor),
            "quantity": str(hit.quantity) if hit.quantity is not None else None, "price": str(hit.price) if hit.price is not None else None}


class ModifierOptionIn(BaseModel):
    name: str
    price_delta: Decimal = Decimal("0")
    child_group_id: int | None = None


class ModifierGroupIn(BaseModel):
    name: str
    min_select: int = 0
    max_select: int | None = None
    max_repeat: int = 1
    is_required: bool = False
    options: list[ModifierOptionIn] = []


@router.post("/catalog/modifier-groups", status_code=201)
async def create_modifier_group(body: ModifierGroupIn, ctx: TenantContext = Depends(require_module("catalog.modifiers", "products")),
                                session: AsyncSession = Session) -> dict[str, Any]:
    g = ModifierGroup(name=body.name, min_select=body.min_select, max_select=body.max_select, max_repeat=body.max_repeat,
                      is_required=body.is_required)
    session.add(g)
    await session.flush()
    for o in body.options:
        session.add(ModifierOption(group_id=g.id, name=o.name, price_delta=q(o.price_delta), child_group_id=o.child_group_id))
    await session.flush()
    if await catalog.modifier_cycle(session, g.id):
        raise DomainError("These modifier groups nest inside each other in a loop")
    return {"id": g.id}


# ============================================================ inventory
@router.get("/inventory/levels/{variant_id}")
async def stock_levels(variant_id: int, ctx: TenantContext = Depends(require("inventory")), session: AsyncSession = Session) -> dict[str, Any]:
    await catalog.get_variant(session, variant_id)
    rows = (await session.execute(select(StockLevel).where(StockLevel.variant_id == variant_id))).scalars().all()
    return {"variant_id": variant_id, "total": str(sum((r.on_hand for r in rows), Decimal(0))),
            "levels": [{"branch_id": r.branch_id, "batch_id": r.batch_id, "on_hand": str(r.on_hand)} for r in rows]}


class AdjustIn(BaseModel):
    variant_id: int
    quantity: Decimal  # signed
    reason_code: str = Field(pattern="^(DAMAGE|LOSS|COUNT|INTERNAL_USE|RETURN_TO_SUPPLIER|DIRECT_RECEIPT)$")
    batch_id: int | None = None
    unit_cost: Decimal | None = None
    note: str | None = None


@router.post("/inventory/adjustments", status_code=201)
async def adjust_stock(body: AdjustIn, ctx: TenantContext = Depends(require("inventory")), session: AsyncSession = Session) -> dict[str, Any]:
    assert ctx.branch_id is not None
    mv = await inventory.record_movement(
        session, branch_id=ctx.branch_id, variant_id=body.variant_id, movement_type="ADJUSTMENT", quantity=body.quantity,
        batch_id=body.batch_id, unit_cost=body.unit_cost, reason_code=body.reason_code, reference_type="adjustment",
        user_id=ctx.user_id, note=body.note)
    await audit(session, "stock.adjust", "inventory_movement", mv.id, {"reason": body.reason_code, "qty": str(body.quantity)})
    return {"movement_id": mv.id, "balance_after": str(mv.balance_after)}


@router.get("/inventory/movements/{variant_id}")
async def movements(variant_id: int, limit: int = Query(100, le=500), ctx: TenantContext = Depends(require("inventory")),
                    session: AsyncSession = Session) -> list[dict[str, Any]]:
    rows = (await session.execute(select(InventoryMovement).where(InventoryMovement.variant_id == variant_id)
                                  .order_by(InventoryMovement.id.desc()).limit(limit))).scalars().all()
    return [{"id": m.id, "type": m.movement_type, "reason": m.reason_code, "base_quantity": str(m.base_quantity),
             "balance_after": str(m.balance_after), "batch_id": m.batch_id, "at": m.occurred_at.isoformat()} for m in rows]


# ============================================================ purchasing
class POLineBody(BaseModel):
    variant_id: int
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    uom_id: int | None = None


class POIn(BaseModel):
    supplier_id: int | None = None
    lines: list[POLineBody] = Field(min_length=1)
    notes: str | None = None


@router.post("/purchasing/orders", status_code=201)
async def create_po(body: POIn, ctx: TenantContext = Depends(require_module("purchasing.orders", "purchasing")),
                    session: AsyncSession = Session) -> dict[str, Any]:
    assert ctx.branch_id is not None
    po = await purchasing.create_po(session, branch_id=ctx.branch_id, supplier_id=body.supplier_id, user_id=ctx.user_id, notes=body.notes,
                                    lines=[purchasing.POLineIn(**ln.model_dump()) for ln in body.lines])
    return {"id": po.id, "po_number": po.po_number, "total": str(po.total_amount), "status": po.status}


@router.post("/purchasing/orders/{po_id}/approve")
async def approve_po(po_id: int, ctx: TenantContext = Depends(require("purchasing_approve")), session: AsyncSession = Session) -> dict[str, Any]:
    po = await purchasing.approve_po(session, po_id, ctx.user_id)
    return {"id": po.id, "status": po.status, "due_date": po.due_date.isoformat() if po.due_date else None}


class ReceiptLineBody(BaseModel):
    po_line_id: int
    quantity: Decimal = Field(gt=0)
    batch_number: str | None = None
    expiry_date: date | None = None


class ReceiveIn(BaseModel):
    lines: list[ReceiptLineBody] = Field(min_length=1)
    note: str | None = None


@router.post("/purchasing/orders/{po_id}/receive", status_code=201)
async def receive(po_id: int, body: ReceiveIn, ctx: TenantContext = Depends(require("purchasing")), session: AsyncSession = Session) -> dict[str, Any]:
    rc = await purchasing.receive_goods(session, po_id, [purchasing.ReceiptLineIn(**ln.model_dump()) for ln in body.lines], ctx.user_id, body.note)
    return {"receipt_no": rc.receipt_no, "total_value": str(rc.total_value)}


class PayIn(BaseModel):
    amount: Decimal = Field(gt=0)
    paid_from: str = "CASH"
    reference: str | None = None
    efd_receipt_key: str | None = None


@router.post("/purchasing/orders/{po_id}/payments", status_code=201)
async def pay_supplier(po_id: int, body: PayIn, ctx: TenantContext = Depends(require("purchasing_approve")), session: AsyncSession = Session) -> dict[str, Any]:
    p = await purchasing.record_payment(session, po_id, amount=body.amount, paid_from=body.paid_from, reference=body.reference,
                                        efd_receipt_key=body.efd_receipt_key, user_id=ctx.user_id)
    return {"payment_no": p.payment_no, "amount": str(p.amount)}


# ============================================================ sales
@router.post("/sales/sync", response_model=SyncResponse)
async def sales_sync(body: SyncRequest, ctx: TenantContext = Depends(require("pos"))) -> SyncResponse:
    """Idempotent offline upload. One transaction PER sale; a rejected sale never blocks the rest (spec 8.3)."""
    results = await sales.sync_batch(appdb.session_maker(), body.sales)
    return SyncResponse(batch_uuid=body.batch_uuid, results=results)


@router.get("/sales/{sale_id}")
async def get_sale(sale_id: int, ctx: TenantContext = Depends(require("pos_sales")), session: AsyncSession = Session) -> dict[str, Any]:
    s = (await session.execute(select(Sale).where(Sale.id == sale_id))).scalar_one_or_none()
    if s is None:
        raise NotFound("Sale not found")
    lines = (await session.execute(select(SaleLine).where(SaleLine.sale_id == s.id).order_by(SaleLine.line_no))).scalars().all()
    return {"id": s.id, "receipt_number": s.receipt_number, "status": s.status, "total": str(s.total), "tax_total": str(s.tax_total),
            "amount_paid": str(s.amount_paid), "change_due": str(s.change_due), "flags": s.sync_flags or [],
            "lines": [{"name": ln.name_snapshot, "quantity": str(ln.quantity), "unit_price": str(ln.unit_price), "total": str(ln.line_total)} for ln in lines]}


@router.post("/sales/{sale_id}/void")
async def void_sale(sale_id: int, body: VoidRequest, ctx: TenantContext = Depends(require("pos_void")), session: AsyncSession = Session) -> dict[str, Any]:
    s = await sales.void_sale(session, sale_id, body.reason, ctx.user_id)
    return {"id": s.id, "status": s.status}


@router.post("/sales/{sale_id}/refund", status_code=201)
async def refund_sale(sale_id: int, body: RefundRequest, ctx: TenantContext = Depends(require("pos_void")), session: AsyncSession = Session) -> dict[str, Any]:
    r = await sales.refund_sale(session, sale_id, body, ctx.user_id)
    return {"refund_id": r.id, "total": str(r.total)}


@router.get("/sync/pull", response_model=PullOut)
async def sync_pull(since: datetime | None = None, ctx: TenantContext = Depends(require("pos")), session: AsyncSession = Session) -> dict[str, Any]:
    """Snapshot/delta for the device's Dexie store. `since` filters by updated_at; stock is always sent whole (server-authoritative)."""
    from app.core.security import utcnow

    cursor = utcnow()
    vstmt = (select(ProductVariant, Product).join(Product, Product.id == ProductVariant.product_id)
             .where(ProductVariant.deleted_at.is_(None), ProductVariant.is_pos_visible.is_(True), ProductVariant.is_enabled.is_(True),
                    Product.usage != "INTERNAL"))
    if since:
        vstmt = vstmt.where(ProductVariant.updated_at > since)
    variants = (await session.execute(vstmt)).all()
    stock = (await session.execute(select(StockLevel).where(StockLevel.branch_id == ctx.branch_id))).scalars().all()
    # Offline PIN hashes are shipped ONLY for low-privilege roles on THIS branch. A PIN is 6-8 digits, so a hash on a
    # till is crackable off-device; OWNER/MANAGER/ACCOUNTANT/STOREKEEPER must never be reachable that way (they use
    # the online pin-switch/login). Residual risk: a cashier's PIN can be recovered from a stolen/compromised till.
    staff = (await session.execute(
        select(User).join(UserBranchRole, UserBranchRole.user_id == User.id).where(
            User.tenant_id == ctx.tenant_id, User.is_active.is_(True), User.pin_hash.is_not(None),
            User.role.in_(auth.OFFLINE_PIN_ROLES), UserBranchRole.branch_id == ctx.branch_id))).scalars().all()
    return {
        "cursor": cursor.isoformat(), "modules": sorted(ctx.modules),
        "identity": {"tenant_id": ctx.tenant_id, "branch_id": ctx.branch_id, "device_id": ctx.device_id, "business_type": ctx.business_type},
        "variants": [_variant(v) | {
            "promo_price": str(v.promo_price) if v.promo_price is not None else None, "promo_active": v.promo_active,
            "tax_class_id": p.tax_class_id, "requires_prescription": p.requires_prescription, "is_controlled": p.is_controlled,
            "track_expiry": p.track_expiry, "service_duration_min": p.service_duration_min, "department_key": p.department_key,
        } for v, p in variants],
        "variant_uoms": [{"variant_id": u.variant_id, "uom_id": u.uom_id, "factor": str(u.factor), "barcode": u.barcode}
                         for u in (await session.execute(select(ProductUom).where(ProductUom.is_sellable.is_(True)))).scalars()],
        "tables": [{"id": t.id, "name": t.name, "seats": t.seats, "status": t.status}
                   for t in (await session.execute(select(DiningTable).order_by(DiningTable.name))).scalars()]
        if ctx.has_module("restaurant.floor_plan") else [],
        "stock": [{"variant_id": s.variant_id, "batch_id": s.batch_id, "on_hand": str(s.on_hand)} for s in stock],
        "tax_classes": [{"id": t.id, "rate": str(t.rate), "inclusive": t.is_inclusive} for t in (await session.execute(select(TaxClass))).scalars()],
        "uoms": [{"id": u.id, "name": u.name, "abbr": u.abbreviation} for u in (await session.execute(select(UnitOfMeasure))).scalars()],
        "customers": [{"id": c.id, "name": c.name, "phone": c.phone_e164} for c in (await session.execute(select(Customer).limit(5000))).scalars()],
        "staff": [{"id": u.id, "username": u.username, "role": u.role, "pin_hash": u.pin_hash} for u in staff],  # Argon2id, for offline PIN switch
    }


# ---- mobile money callback (provider -> us). Authenticated by a per-tenant shared secret, constant-time compared.
class MpesaCallbackIn(BaseModel):
    reference: str
    amount: Decimal
    msisdn: str | None = None
    provider: str = "MPESA"


@router.post("/payments/mpesa/callback/{tenant_slug}")
async def mpesa_callback(tenant_slug: str, body: MpesaCallbackIn, x_webhook_secret: str = Header(default=""),
                         session: AsyncSession = Session) -> dict[str, Any]:
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))).scalar_one_or_none()
    if tenant is None:
        raise NotFound("Unknown business")
    token = set_context(TenantContext(tenant_id=tenant.id, role="WEBHOOK"))
    try:
        secret = (await session.execute(select(TenantSetting.value).where(TenantSetting.key == "mpesa_webhook_secret"))).scalar_one_or_none()
        if not secret or not hmac.compare_digest(secret, x_webhook_secret):
            raise Forbidden("Bad webhook secret")
        ev, matched = await payments.record_event(session, provider=body.provider, reference=body.reference, amount=body.amount, msisdn=body.msisdn)
        return {"event_id": ev.id, "matched": matched}
    finally:
        reset_context(token)


@router.get("/payments/reconciliation")
async def reconciliation(ctx: TenantContext = Depends(require("sales_reports")), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await payments.reconciliation_queue(session)


# ============================================================ customers / wholesale
class CustomerIn(BaseModel):
    name: str
    phone_e164: str | None = None
    email: str | None = None
    tin: str | None = None


@router.post("/customers", status_code=201)
async def create_customer(body: CustomerIn, ctx: TenantContext = Depends(require("customers")), session: AsyncSession = Session) -> dict[str, Any]:
    c = Customer(**body.model_dump())
    session.add(c)
    await session.flush()
    return {"id": c.id}


class StatementLine(BaseModel):
    date: str
    type: str
    amount: str
    balance: str
    reference: str | None
    sale_id: int | None


class StatementOut(BaseModel):
    credit_limit: str
    balance: str
    available_credit: str
    lines: list[StatementLine]


class AccountIn(BaseModel):
    credit_limit: Decimal = Field(ge=0)
    payment_terms_days: int = 30


@router.post("/customers/{customer_id}/account", status_code=201)
async def open_account(customer_id: int, body: AccountIn, ctx: TenantContext = Depends(require_module("sales.customer_credit", "credit_manage")),
                       session: AsyncSession = Session) -> dict[str, Any]:
    a = await wholesale.open_account(session, customer_id, body.credit_limit, body.payment_terms_days)
    return {"id": a.id, "credit_limit": str(a.credit_limit)}


@router.get("/customers/{customer_id}/statement", response_model=StatementOut)
async def statement(customer_id: int, ctx: TenantContext = Depends(require_module("sales.customer_credit", "customers")),
                    session: AsyncSession = Session) -> dict[str, Any]:
    return await wholesale.statement(session, customer_id)


class CustPayIn(BaseModel):
    amount: Decimal = Field(gt=0)
    method: str = "CASH"
    reference: str | None = None


@router.post("/customers/{customer_id}/payments", status_code=201)
async def customer_payment(customer_id: int, body: CustPayIn, ctx: TenantContext = Depends(require_module("sales.customer_credit", "credit_manage")),
                           session: AsyncSession = Session) -> dict[str, Any]:
    e = await wholesale.record_payment(session, customer_id, body.amount, body.method, body.reference, ctx.user_id)
    return {"id": e.id, "amount": str(-e.amount)}


# ============================================================ verticals
class RxIn(BaseModel):
    patient_name: str
    prescriber_name: str
    patient_phone: str | None = None
    patient_age: int | None = None
    rx_number: str | None = None
    issued_on: date | None = None


@router.post("/pharmacy/prescriptions", status_code=201)
async def create_rx(body: RxIn, ctx: TenantContext = Depends(require_module("pharmacy.prescriptions", "pharmacy_dispense")),
                    session: AsyncSession = Session) -> dict[str, Any]:
    return {"id": (await pharmacy.create_prescription(session, user_id=ctx.user_id, **body.model_dump())).id}


@router.get("/pharmacy/controlled-register/{variant_id}")
async def controlled_register(variant_id: int, ctx: TenantContext = Depends(require_module("pharmacy.controlled_register", "controlled_register")),
                              session: AsyncSession = Session) -> dict[str, Any]:
    assert ctx.branch_id is not None
    return {"entries": await pharmacy.register(session, variant_id), "reconciliation": await pharmacy.reconcile(session, ctx.branch_id, variant_id)}


class TableStatusIn(BaseModel):
    status: str


@router.post("/restaurant/tables/{table_id}/status")
async def table_status(table_id: int, body: TableStatusIn, ctx: TenantContext = Depends(require_module("restaurant.floor_plan", "pos")),
                       session: AsyncSession = Session) -> dict[str, Any]:
    t = await restaurant.set_table_status(session, table_id, body.status)
    return {"id": t.id, "status": t.status}


@router.post("/restaurant/tickets/{ticket_id}/bump")
async def bump(ticket_id: int, ctx: TenantContext = Depends(require_module("restaurant.kds", "kds")), session: AsyncSession = Session) -> dict[str, Any]:
    t = await restaurant.bump_ticket(session, ticket_id)
    return {"id": t.id, "status": t.status}


class ApptIn(BaseModel):
    staff_id: int
    service_id: int
    starts_at: datetime
    customer_id: int | None = None


@router.post("/service/appointments", status_code=201)
async def book(body: ApptIn, ctx: TenantContext = Depends(require_module("service.appointments", "appointments")),
               session: AsyncSession = Session) -> dict[str, Any]:
    assert ctx.branch_id is not None
    a = await salon.book(session, branch_id=ctx.branch_id, **body.model_dump())
    return {"id": a.id, "ends_at": a.ends_at.isoformat()}


# ============================================================ reports
# Money is a string everywhere (spec section 9): the client parses it into bigint, never a float.
class SalesTotals(BaseModel):
    sales_count: int
    revenue: str
    tax: str
    cost: str | None = None  # profit fields are present only when the caller may see them
    gross_profit: str | None = None
    margin_pct: str | None = None


class SalesGroup(SalesTotals):
    key: str | None


class SalesReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    period: str
    from_: str = Field(alias="from")
    to: str
    totals: SalesTotals
    groups: list[SalesGroup]


class TopProductRow(BaseModel):
    variant_id: int
    name: str | None
    revenue: str
    profit: str
    quantity: str


class LowStockRow(BaseModel):
    variant_id: int
    name: str
    on_hand: str
    reorder_level: str
    daily_velocity: str
    days_of_cover: str | None


class ExpiryRow(BaseModel):
    batch_id: int
    product: str
    batch_number: str | None
    expiry_date: str
    days_left: int
    on_hand: str
    cost_value: str
    suggested_action: str


class TrialBalanceOut(BaseModel):
    debit: str
    credit: str
    difference: str
    balances: dict[str, str]


class ValuationOut(BaseModel):
    stock_valuation: str
    inventory_asset_account: str
    reconciled: bool


class CustomerBalanceRow(BaseModel):
    customer_id: int
    name: str
    balance: str
    credit_limit: str
    oldest_entry_days: int
    aging_bucket: str


@router.get("/reports/sales", response_model=SalesReport)
async def rpt_sales(period: str = "today", group_by: str | None = None, ctx: TenantContext = Depends(require("sales_reports")),
                    session: AsyncSession = Session) -> dict[str, Any]:
    return await reports.sales_summary(session, period, group_by)


@router.get("/reports/top-products", response_model=list[TopProductRow])
async def rpt_top(period: str = "this_week", metric: str = "revenue", limit: int = 10, ctx: TenantContext = Depends(require("sales_reports")),
                  session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await reports.top_products(session, period, metric, limit)


@router.get("/reports/low-stock", response_model=list[LowStockRow])
async def rpt_low(ctx: TenantContext = Depends(require("inventory")), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await reports.low_stock(session)


@router.get("/reports/expiry", response_model=list[ExpiryRow])
async def rpt_expiry(within_days: int = 30, ctx: TenantContext = Depends(require("expiry_alerts")), session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await reports.expiring_batches(session, within_days)


@router.get("/reports/trial-balance", response_model=TrialBalanceOut)
async def rpt_tb(ctx: TenantContext = Depends(require("accounting")), session: AsyncSession = Session) -> dict[str, Any]:
    return {**await reports.trial_balance(session), "balances": {k: str(v) for k, v in (await accounting.balances_by_code(session)).items()}}


@router.get("/reports/stock-valuation", response_model=ValuationOut)
async def rpt_valuation(ctx: TenantContext = Depends(require("accounting")), session: AsyncSession = Session) -> dict[str, Any]:
    val = await inventory.inventory_valuation(session)
    ledger = (await accounting.balances_by_code(session)).get("1200", Decimal(0))
    return {"stock_valuation": str(val), "inventory_asset_account": str(ledger), "reconciled": val == ledger}


@router.get("/reports/customer-balances", response_model=list[CustomerBalanceRow])
async def rpt_customer_balances(ctx: TenantContext = Depends(require_module("sales.customer_credit", "customers")),
                                session: AsyncSession = Session) -> list[dict[str, Any]]:
    return await reports.customer_balances(session)


# ============================================================ AI Store Manager
class AiMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    surface: str = "BACKOFFICE"


@router.post("/ai/messages", response_model=AiReply)
async def ai_message(body: AiMessageIn, ctx: TenantContext = Depends(require("ai_copilot")), session: AsyncSession = Session) -> dict[str, Any]:
    out = await Copilot(get_client(), appdb.session_maker()).run_turn(session, ctx, body.text, body.conversation_id, body.surface)
    return {"conversation_id": out.conversation_id, "text": out.text, "proposals": out.proposals, "tools": out.tool_calls,
            "credits_used": out.credits_used, "refused": out.refused}


@router.post("/ai/proposals/{proposal_id}/approve", response_model=ProposalOut)
async def ai_approve(proposal_id: int, ctx: TenantContext = Depends(get_ctx, scope="function"), session: AsyncSession = Session) -> dict[str, Any]:
    p = await ai_tools.approve_proposal(session, ctx, proposal_id)
    return {"id": p.id, "status": p.status, "result": p.result_json}


@router.post("/ai/proposals/{proposal_id}/reject", response_model=ProposalOut)
async def ai_reject(proposal_id: int, ctx: TenantContext = Depends(get_ctx, scope="function"), session: AsyncSession = Session) -> dict[str, Any]:
    p = await ai_tools.reject_proposal(session, ctx, proposal_id)
    return {"id": p.id, "status": p.status}


@router.get("/ai/usage", response_model=AiQuotaOut)
async def ai_usage(ctx: TenantContext = Depends(require("ai_copilot")), session: AsyncSession = Session) -> dict[str, int]:
    assert ctx.tenant_id is not None
    return await quota.status(session, ctx.tenant_id)


_ = (uuid, Product)
