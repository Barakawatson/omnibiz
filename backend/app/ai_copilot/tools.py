"""AI tool registry (spec 7.3).

GUARDRAILS enforced here (CLAUDE.md section 8):
* NO tool schema has tenant_id / branch_id / user_id. Handlers receive identity only via `ctx`, from the verified JWT.
* Tools are filtered by the caller's permissions and enabled modules before they are sent to the model.
* Read tools call the same tenant-scoped report services as the REST API (no raw SQL, no new data paths).
* Write tools NEVER write: they create AiWriteProposal rows. A human approves; appliers run under the human's JWT.
* Arguments are validated against the schema (additionalProperties:false) even though the API also enforces strict.
"""
from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import service as catalog
from app.core.common import DomainError, NotFound, audit, set_setting
from app.core.money import ZERO, D, mul, q
from app.core.permissions import PROFIT_PERMISSIONS
from app.core.security import utcnow
from app.core.tenancy import TenantContext
from app.models.ai import AiWriteProposal
from app.models.catalog import Product, ProductVariant, TaxClass
from app.models.sales import Sale
from app.models.verticals import KitchenTicket
from app.purchasing import service as purchasing
from app.reports import service as reports
from app.verticals.service import service as salon

Handler = Callable[[AsyncSession, TenantContext, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Handler
    kind: str = "READ"  # READ / WRITE_PROPOSAL
    requires_any: frozenset[str] = frozenset({"ai_copilot"})  # caller needs at least one of these permissions
    module: str | None = None  # tenant must have this module enabled
    approver_permission: str | None = None  # for proposals: who may approve
    summarize: Callable[[dict[str, Any]], str] | None = field(default=None, repr=False)

    def definition(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name, "description": self.description, "input_schema": self.schema, "strict": True}
        return d


REGISTRY: dict[str, Tool] = {}
# Set by the agent for the duration of a turn so proposals can link back to their conversation.
CURRENT_CONVERSATION: ContextVar[int | None] = ContextVar("ai_conversation", default=None)


def obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


PERIOD = {"type": "string", "enum": ["today", "yesterday", "this_week", "last_week", "this_month", "last_month"]}
FORBIDDEN_PROPS = {"tenant_id", "branch_id", "user_id", "tid", "bid"}


def tool(**kw: Any) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        t = Tool(handler=fn, **kw)
        bad = FORBIDDEN_PROPS & set(t.schema.get("properties", {}))
        assert not bad, f"tool {t.name} must not take {bad}: identity comes from the JWT only"
        REGISTRY[t.name] = t
        return fn
    return deco


def visible_tools(ctx: TenantContext) -> list[Tool]:
    """Role- and module-aware, deterministic order (so the prompt-cache prefix is stable)."""
    out = []
    for t in sorted(REGISTRY.values(), key=lambda x: x.name):
        if t.module and not ctx.has_module(t.module):
            continue
        if not (ctx.role == "OWNER" or any(ctx.can(p) for p in t.requires_any)):
            continue
        out.append(t)
    return out


def has_profit_access(ctx: TenantContext) -> bool:
    return ctx.role == "OWNER" or any(ctx.can(p) for p in PROFIT_PERMISSIONS)


# ---- minimal JSON-schema validation (types, enum, bounds, required, additionalProperties) --------------

def validate(schema: dict[str, Any], value: Any, path: str = "input") -> None:
    t = schema.get("type")
    if t == "object":
        if not isinstance(value, dict):
            raise DomainError(f"{path} must be an object")
        props = schema.get("properties", {})
        extra = set(value) - set(props)
        if extra and schema.get("additionalProperties") is False:
            raise DomainError(f"{path}: unexpected field(s) {sorted(extra)}")
        for r in schema.get("required", []):
            if r not in value:
                raise DomainError(f"{path}: missing required field '{r}'")
        for k, v in value.items():
            validate(props[k], v, f"{path}.{k}")
    elif t == "array":
        if not isinstance(value, list):
            raise DomainError(f"{path} must be an array")
        if len(value) > schema.get("maxItems", 1000):
            raise DomainError(f"{path} has too many items")
        for i, it in enumerate(value):
            validate(schema.get("items", {}), it, f"{path}[{i}]")
    elif t == "string":
        if not isinstance(value, str):
            raise DomainError(f"{path} must be a string")
        if len(value) > schema.get("maxLength", 2000):
            raise DomainError(f"{path} is too long")
    elif t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise DomainError(f"{path} must be an integer")
        if value < schema.get("minimum", -(10**12)) or value > schema.get("maximum", 10**12):
            raise DomainError(f"{path} out of range")
    elif t == "boolean" and not isinstance(value, bool):
        raise DomainError(f"{path} must be a boolean")
    if "enum" in schema and value not in schema["enum"]:
        raise DomainError(f"{path} must be one of {schema['enum']}")


# ---------------------------------------------------------------- READ tools ------------------------------

@tool(name="get_sales_summary", description=(
    "Sales totals for a period for the current branch (revenue, tax, sales count and, when permitted, cost, gross "
    "profit and margin). Optionally grouped by day, department, cashier, device or payment_method."),
    schema=obj({"period": PERIOD, "group_by": {"type": "string", "enum": ["day", "department", "cashier", "device", "payment_method"]}},
               ["period"]))
async def get_sales_summary(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return await reports.sales_summary(session, a["period"], a.get("group_by"), include_profit=has_profit_access(ctx))


@tool(name="get_top_products", description="Top products by revenue, profit or quantity sold over a period.",
      schema=obj({"period": PERIOD, "metric": {"type": "string", "enum": ["revenue", "profit", "quantity"]},
                  "limit": {"type": "integer", "minimum": 1, "maximum": 50}, "department_key": {"type": "string", "maxLength": 32}},
                 ["period", "metric"]))
async def get_top_products(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    if a["metric"] == "profit" and not has_profit_access(ctx):
        raise DomainError("Your role cannot see profit. Ask for revenue or quantity instead.")
    rows = await reports.top_products(session, a["period"], a["metric"], a.get("limit", 5), a.get("department_key"))
    if not has_profit_access(ctx):
        rows = [{k: v for k, v in r.items() if k != "profit"} for r in rows]
    return {"products": rows}


@tool(name="get_slow_movers", description="Products with stock on hand that have not sold for N days (capital tied up).",
      schema=obj({"days_without_sale": {"type": "integer", "minimum": 7, "maximum": 365}}, ["days_without_sale"]),
      requires_any=frozenset({"inventory", "sales_reports", "accounting"}))
async def get_slow_movers(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return {"items": await reports.slow_movers(session, a["days_without_sale"])}


@tool(name="get_expiring_batches", description="Stock batches that expire within N days (or already expired), with value at cost.",
      schema=obj({"within_days": {"type": "integer", "minimum": 1, "maximum": 365}, "include_expired": {"type": "boolean"}},
                 ["within_days"]), module="inventory.expiry_alerts")
async def get_expiring_batches(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    rows = await reports.expiring_batches(session, a["within_days"], a.get("include_expired", True))
    if not has_profit_access(ctx):
        rows = [{k: v for k, v in r.items() if k != "cost_value"} for r in rows]
    return {"batches": rows}


@tool(name="get_low_stock", description="Products at or below their reorder level, with sales velocity and days of cover.",
      schema=obj({}), requires_any=frozenset({"inventory", "purchasing", "stock_requests", "pos"}))
async def get_low_stock(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return {"items": await reports.low_stock(session)}


@tool(name="get_shift_variances", description="Cash drawer variances (expected vs counted) for closed shifts in a period.",
      schema=obj({"period": PERIOD}, ["period"]), requires_any=frozenset({"manager_overview", "accounting", "sales_reports"}))
async def get_shift_variances(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return {"shifts": await reports.shift_variances(session, a["period"])}


@tool(name="get_customer_balances", description="Customers who owe money on credit accounts, with aging buckets.",
      schema=obj({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}), module="sales.customer_credit",
      requires_any=frozenset({"customers", "accounting", "credit_manage"}))
async def get_customer_balances(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return {"customers": await reports.customer_balances(session, a.get("limit", 50))}


@tool(name="get_kitchen_performance", description="Average kitchen ticket time per station and late tickets for a period.",
      schema=obj({"period": PERIOD}, ["period"]), module="restaurant.kds",
      requires_any=frozenset({"manager_overview", "restaurant_manage"}))
async def get_kitchen_performance(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    start, end = await reports.resolve_period(session, a["period"])
    rows = (await session.execute(select(KitchenTicket.station_id, KitchenTicket.fire_at, KitchenTicket.bumped_at).where(
        KitchenTicket.bumped_at.is_not(None), KitchenTicket.fire_at >= start, KitchenTicket.fire_at < end))).all()
    per: dict[int, list[float]] = {}
    for sid, fired, bumped in rows:
        per.setdefault(sid, []).append((bumped - fired).total_seconds())
    return {"stations": [{"station_id": s, "tickets": len(v), "avg_seconds": round(sum(v) / len(v), 1),
                          "late_over_20min": sum(1 for x in v if x > 1200)} for s, v in sorted(per.items())]}


@tool(name="get_commission_summary", description="Staff commission totals for a month (YYYY-MM).",
      schema=obj({"month": {"type": "string", "maxLength": 7}}, ["month"]), module="service.commissions",
      requires_any=frozenset({"commissions", "accounting"}))
async def get_commission_summary(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    return {"staff": await salon.commission_summary(session, a["month"])}


@tool(name="search_products", description="Find products by name or SKU (max 25). Use to look up variant ids before proposing changes.",
      schema=obj({"query": {"type": "string", "maxLength": 80}}, ["query"]),
      requires_any=frozenset({"products", "inventory", "purchasing", "pos"}))
async def search_products(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    like = "%" + a["query"].replace("%", r"\%").replace("_", r"\_") + "%"
    rows = (await session.execute(select(ProductVariant.id, ProductVariant.name, ProductVariant.sku, ProductVariant.price).where(
        ProductVariant.deleted_at.is_(None), (ProductVariant.name.like(like)) | (ProductVariant.sku.like(like))).limit(25))).all()
    return {"products": [{"variant_id": i, "name": n, "sku": s, "price": str(p)} for i, n, s, p in rows]}


@tool(name="explain_metric", description="Explain how a metric on the reports is calculated (no data is read).",
      schema=obj({"metric_key": {"type": "string", "enum": ["gross_profit", "margin_pct", "days_of_cover", "stock_value", "aging_bucket"]}}, ["metric_key"]))
async def explain_metric(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    text = {
        "gross_profit": "Sale total minus tax minus cost of goods (weighted-average or batch cost, per the business's costing method).",
        "margin_pct": "Gross profit divided by sales net of tax, as a percentage.",
        "days_of_cover": "Units on hand divided by average daily units sold over the last 30 days.",
        "stock_value": "Units on hand multiplied by average cost; equals the Inventory Asset account in the ledger.",
        "aging_bucket": "How long the oldest unpaid charge on a customer account has been outstanding.",
    }
    return {"explanation": text[a["metric_key"]]}


# ---------------------------------------------------------------- WRITE-PROPOSAL tools --------------------

async def _propose(session: AsyncSession, ctx: TenantContext, t: str, summary: str, payload: dict[str, Any],
                   permission: str, conversation_id: int | None) -> dict[str, Any]:
    p = AiWriteProposal(conversation_id=conversation_id, tool_name=t, summary=summary, payload_json=payload,
                        required_permission=permission, status="PENDING")
    session.add(p)
    await session.flush()
    await audit(session, "ai.proposed", "ai_write_proposal", p.id, {"tool": t, "summary": summary})
    return {"proposal_id": p.id, "status": "PENDING_APPROVAL",
            "note": "Nothing has been changed. A person with permission must approve this proposal in the app."}


@tool(name="draft_purchase_order", kind="WRITE_PROPOSAL", approver_permission="purchasing", module="purchasing.orders",
      requires_any=frozenset({"purchasing", "inventory"}),
      description=("Draft purchase orders for low-stock products using 30-day sales velocity: order enough for lead_time_days + "
                   "cover_days. Creates a PROPOSAL grouped by supplier; it never contacts the supplier."),
      schema=obj({"lead_time_days": {"type": "integer", "minimum": 0, "maximum": 60},
                  "cover_days": {"type": "integer", "minimum": 1, "maximum": 90}}, ["lead_time_days", "cover_days"]))
async def draft_purchase_order(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    low = await reports.low_stock(session)
    by_supplier: dict[int | None, list[dict[str, Any]]] = {}
    horizon = a["lead_time_days"] + a["cover_days"]
    for row in low:
        v = await catalog.get_variant(session, row["variant_id"])
        velocity, on_hand = D(row["daily_velocity"]), D(row["on_hand"])
        need = velocity * horizon - on_hand
        if need <= 0:
            continue
        qty = D(math.ceil(need))
        by_supplier.setdefault(v.preferred_supplier_id, []).append(
            {"variant_id": v.id, "name": row["name"], "quantity": str(qty), "unit_price": str(v.cost_price)})
    if not by_supplier:
        return {"status": "NOTHING_TO_ORDER"}
    orders = [{"supplier_id": sid, "lines": ls} for sid, ls in by_supplier.items()]
    return await _propose(session, ctx, "draft_purchase_order", f"{len(orders)} draft purchase order(s), "
                          f"{sum(len(o['lines']) for o in orders)} lines", {"orders": orders}, "purchasing",
                          CURRENT_CONVERSATION.get())


@tool(name="propose_expiry_markdowns", kind="WRITE_PROPOSAL", approver_permission="products", module="inventory.expiry_alerts",
      requires_any=frozenset({"products", "inventory"}),
      description="Propose a promotional price for products with stock expiring within N days. Creates a PROPOSAL only.",
      schema=obj({"within_days": {"type": "integer", "minimum": 1, "maximum": 90},
                  "discount_pct": {"type": "integer", "minimum": 1, "maximum": 70}}, ["within_days", "discount_pct"]))
async def propose_expiry_markdowns(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    seen: dict[int, dict[str, Any]] = {}
    for b in await reports.expiring_batches(session, a["within_days"], include_expired=False):
        bv = (await session.execute(select(ProductVariant).where(ProductVariant.name == b["product"]))).scalars().first()
        if bv and bv.id not in seen:
            seen[bv.id] = {"variant_id": bv.id, "name": bv.name, "old_price": str(bv.price),
                           "promo_price": str(mul(bv.price, D(100 - a["discount_pct"]) / 100)), "expires": b["expiry_date"]}
    if not seen:
        return {"status": "NOTHING_EXPIRING"}
    return await _propose(session, ctx, "propose_expiry_markdowns", f"Mark down {len(seen)} product(s) by {a['discount_pct']}%",
                          {"items": list(seen.values())}, "products", CURRENT_CONVERSATION.get())


@tool(name="propose_reorder_levels", kind="WRITE_PROPOSAL", approver_permission="inventory", requires_any=frozenset({"inventory", "purchasing"}),
      description="Propose new reorder levels = 14 days of average sales for products that have sold. Creates a PROPOSAL only.",
      schema=obj({"days_of_cover": {"type": "integer", "minimum": 3, "maximum": 60}}, ["days_of_cover"]))
async def propose_reorder_levels(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    tops = await reports.top_products(session, "this_month", "quantity", 50)
    items = []
    days = max(1, utcnow().day)
    for t in tops:
        v = await catalog.get_variant(session, t["variant_id"])
        level = D(math.ceil(D(t["quantity"]) / days * a["days_of_cover"]))
        if level != v.reorder_level:
            items.append({"variant_id": v.id, "name": v.name, "old": str(v.reorder_level), "new": str(level)})
    if not items:
        return {"status": "NO_CHANGES"}
    return await _propose(session, ctx, "propose_reorder_levels", f"Update reorder level for {len(items)} product(s)",
                          {"items": items}, "inventory", CURRENT_CONVERSATION.get())


@tool(name="suggest_tax_classes", kind="WRITE_PROPOSAL", approver_permission="products", requires_any=frozenset({"products"}),
      description="Propose tax classes for products. `assignments` pairs a variant_id (from search_products) with a tax class code (STD/ZERO/EXEMPT).",
      schema=obj({"assignments": {"type": "array", "maxItems": 100, "items": obj(
          {"variant_id": {"type": "integer", "minimum": 1}, "tax_class_code": {"type": "string", "maxLength": 30}},
          ["variant_id", "tax_class_code"])}}, ["assignments"]))
async def suggest_tax_classes(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    codes = {c for (c,) in (await session.execute(select(TaxClass.code))).all()}
    bad = [x for x in a["assignments"] if x["tax_class_code"] not in codes]
    if bad:
        raise DomainError(f"Unknown tax class code(s): {sorted({b['tax_class_code'] for b in bad})}. Valid: {sorted(codes)}")
    for x in a["assignments"]:
        await catalog.get_variant(session, x["variant_id"])  # tenant-scoped: another tenant's id -> NotFound
    return await _propose(session, ctx, "suggest_tax_classes", f"Set tax class on {len(a['assignments'])} product(s)",
                          {"assignments": a["assignments"]}, "products", CURRENT_CONVERSATION.get())


@tool(name="import_catalog_from_document", kind="WRITE_PROPOSAL", approver_permission="products", requires_any=frozenset({"products"}),
      description=("Propose creating or updating products from a supplier invoice photo/PDF or CSV that the user attached. Extract "
                   "the rows yourself and pass them here; existing SKUs are updated, new ones created. Creates a PROPOSAL only."),
      schema=obj({"items": {"type": "array", "maxItems": 200, "items": obj({
          "name": {"type": "string", "maxLength": 200}, "sku": {"type": "string", "maxLength": 60},
          "barcode": {"type": "string", "maxLength": 80}, "price": {"type": "string", "maxLength": 20},
          "cost": {"type": "string", "maxLength": 20}, "quantity": {"type": "string", "maxLength": 20}}, ["name", "price"])}},
                 ["items"]))
async def import_catalog_from_document(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    for it in a["items"]:
        for f in ("price", "cost", "quantity"):
            if f in it:
                try:
                    if D(it[f]) < 0:
                        raise ValueError
                except Exception as exc:  # noqa: BLE001
                    raise DomainError(f"'{f}' must be a non-negative number for '{it['name']}'") from exc
    return await _propose(session, ctx, "import_catalog_from_document", f"Import {len(a['items'])} product(s) from a document",
                          {"items": a["items"]}, "products", CURRENT_CONVERSATION.get())


@tool(name="schedule_owner_summary", kind="WRITE_PROPOSAL", approver_permission="settings", requires_any=frozenset({"settings"}),
      description="Propose a daily end-of-day summary message to the owner via whatsapp, sms or email at a local time (HH:MM).",
      schema=obj({"channel": {"type": "string", "enum": ["whatsapp", "sms", "email"]}, "time_local": {"type": "string", "maxLength": 5}},
                 ["channel", "time_local"]))
async def schedule_owner_summary(session: AsyncSession, ctx: TenantContext, a: dict[str, Any]) -> dict[str, Any]:
    if ctx.role != "OWNER":
        raise DomainError("Only the owner can schedule the owner summary")
    hh, _, mm = a["time_local"].partition(":")
    if not (hh.isdigit() and mm.isdigit() and 0 <= int(hh) < 24 and 0 <= int(mm) < 60):
        raise DomainError("time_local must be HH:MM")
    return await _propose(session, ctx, "schedule_owner_summary", f"Daily summary via {a['channel']} at {a['time_local']}",
                          dict(a), "settings", CURRENT_CONVERSATION.get())


# ---------------------------------------------------------------- approval: runs under the HUMAN's context ---

async def _apply_po(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    ids = []
    for o in p.payload_json["orders"]:
        po = await purchasing.create_po(
            session, branch_id=ctx.branch_id, supplier_id=o["supplier_id"], user_id=ctx.user_id, source="AI_DRAFT",
            ai_conversation_id=p.conversation_id,
            lines=[purchasing.POLineIn(variant_id=ln["variant_id"], quantity=D(ln["quantity"]), unit_price=D(ln["unit_price"]))
                   for ln in o["lines"]])
        ids.append(po.id)
    return {"purchase_order_ids": ids}


async def _apply_markdowns(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    for it in p.payload_json["items"]:
        v = await catalog.get_variant(session, it["variant_id"])
        v.promo_price, v.promo_active = D(it["promo_price"]), True
    return {"updated": len(p.payload_json["items"])}


async def _apply_reorder(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    for it in p.payload_json["items"]:
        (await catalog.get_variant(session, it["variant_id"])).reorder_level = D(it["new"])
    return {"updated": len(p.payload_json["items"])}


async def _apply_tax(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    classes = {c.code: c.id for c in (await session.execute(select(TaxClass))).scalars()}
    for x in p.payload_json["assignments"]:
        v = await catalog.get_variant(session, x["variant_id"])
        (await catalog.get_product(session, v.product_id)).tax_class_id = classes[x["tax_class_code"]]
    return {"updated": len(p.payload_json["assignments"])}


async def _apply_import(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    created = updated = 0
    for it in p.payload_json["items"]:
        existing = None
        if it.get("sku"):
            existing = (await session.execute(select(ProductVariant).where(ProductVariant.sku == it["sku"]))).scalar_one_or_none()
        if existing is not None:
            existing.price = q(D(it["price"]))
            if it.get("cost"):
                existing.cost_price = q(D(it["cost"]))
            updated += 1
        else:
            await catalog.create_product(session, name=it["name"], price=D(it["price"]), cost=D(it.get("cost", "0")),
                                         sku=it.get("sku"), barcode=it.get("barcode"))
            created += 1
    return {"created": created, "updated": updated}


async def _apply_summary(session: AsyncSession, ctx: TenantContext, p: AiWriteProposal) -> dict[str, Any]:
    await set_setting(session, "owner_summary_channel", p.payload_json["channel"])
    await set_setting(session, "owner_summary_time", p.payload_json["time_local"])
    return {"scheduled": True}


APPLIERS: dict[str, Callable[[AsyncSession, TenantContext, AiWriteProposal], Awaitable[dict[str, Any]]]] = {
    "draft_purchase_order": _apply_po, "propose_expiry_markdowns": _apply_markdowns,
    "propose_reorder_levels": _apply_reorder, "suggest_tax_classes": _apply_tax,
    "import_catalog_from_document": _apply_import, "schedule_owner_summary": _apply_summary,
}


async def approve_proposal(session: AsyncSession, ctx: TenantContext, proposal_id: int) -> AiWriteProposal:
    p = (await session.execute(select(AiWriteProposal).where(AiWriteProposal.id == proposal_id).with_for_update())).scalar_one_or_none()
    if p is None:
        raise NotFound("Proposal not found")
    if p.status != "PENDING":
        raise DomainError(f"Proposal is already {p.status.lower()}")
    if not ctx.can(p.required_permission):
        from app.core.common import Forbidden
        raise Forbidden("You do not have permission to approve this change")
    p.result_json = await APPLIERS[p.tool_name](session, ctx, p)
    p.status, p.decided_by, p.decided_at = "APPROVED", ctx.user_id, utcnow()
    await audit(session, "ai.proposal_approved", "ai_write_proposal", p.id, {"tool": p.tool_name, "result": p.result_json})
    await session.flush()
    return p


async def reject_proposal(session: AsyncSession, ctx: TenantContext, proposal_id: int) -> AiWriteProposal:
    p = (await session.execute(select(AiWriteProposal).where(AiWriteProposal.id == proposal_id).with_for_update())).scalar_one_or_none()
    if p is None:
        raise NotFound("Proposal not found")
    if p.status != "PENDING":
        raise DomainError(f"Proposal is already {p.status.lower()}")
    p.status, p.decided_by, p.decided_at = "REJECTED", ctx.user_id, utcnow()
    await audit(session, "ai.proposal_rejected", "ai_write_proposal", p.id)
    await session.flush()
    return p


_ = (date, Decimal, ZERO, func, Product, Sale)
