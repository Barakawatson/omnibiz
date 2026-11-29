"""Read-side reports. Used by the REST API AND by the AI tools, so the Copilot can never see a number
the reports screen can't. Everything runs through the tenant-guarded session (no raw SQL).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as acc
from app.core.common import DomainError
from app.core.money import ZERO, D, q
from app.core.security import utcnow
from app.core.tenancy import require_context, require_tenant_id
from app.models.catalog import Category, Product, ProductVariant
from app.models.identity import User
from app.models.inventory import InventoryBatch, StockLevel
from app.models.platform import Tenant
from app.models.sales import Customer, CustomerAccount, CustomerLedgerEntry, Sale, SaleLine, Shift

PERIODS = ("today", "yesterday", "this_week", "last_week", "this_month", "last_month", "custom")


async def resolve_period(
    session: AsyncSession, period: str, date_from: date | None = None, date_to: date | None = None
) -> tuple[datetime, datetime]:
    """[start, end) as naive UTC datetimes, aligned to the tenant's local midnight."""
    tenant = await session.get(Tenant, require_tenant_id())
    tz = ZoneInfo(tenant.timezone if tenant else "UTC")
    today = datetime.now(tz).date()

    def span(a: date, b: date) -> tuple[datetime, datetime]:  # inclusive local dates
        s = datetime.combine(a, datetime.min.time(), tzinfo=tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        e = datetime.combine(b + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        return s, e

    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    if period == "today":
        return span(today, today)
    if period == "yesterday":
        return span(today - timedelta(days=1), today - timedelta(days=1))
    if period == "this_week":
        return span(monday, today)
    if period == "last_week":
        return span(monday - timedelta(days=7), monday - timedelta(days=1))
    if period == "this_month":
        return span(first, today)
    if period == "last_month":
        last_end = first - timedelta(days=1)
        return span(last_end.replace(day=1), last_end)
    if period == "custom":
        if not date_from or not date_to or date_to < date_from:
            raise DomainError("A custom period needs from <= to")
        return span(date_from, date_to)
    raise DomainError(f"Unknown period {period}")


def _scope(stmt, all_branches: bool):  # type: ignore[no-untyped-def]
    ctx = require_context()
    return stmt if all_branches or ctx.branch_id is None else stmt.where(Sale.branch_id == ctx.branch_id)


async def sales_summary(
    session: AsyncSession, period: str = "today", group_by: str | None = None, date_from: date | None = None,
    date_to: date | None = None, all_branches: bool = False, include_profit: bool = True,
) -> dict:
    start, end = await resolve_period(session, period, date_from, date_to)
    base = [Sale.status.in_(["COMPLETED", "PARTIALLY_REFUNDED"]), Sale.client_created_at >= start, Sale.client_created_at < end]
    cols = [func.count(Sale.id), func.coalesce(func.sum(Sale.total), 0), func.coalesce(func.sum(Sale.tax_total), 0),
            func.coalesce(func.sum(Sale.total_cost), 0), func.coalesce(func.sum(Sale.gross_profit), 0)]

    def fmt(count: int, rev, tax, cost, profit) -> dict:  # type: ignore[no-untyped-def]
        out = {"sales_count": count, "revenue": str(q(D(rev))), "tax": str(q(D(tax)))}
        if include_profit:
            out.update(cost=str(q(D(cost))), gross_profit=str(q(D(profit))),
                       margin_pct=str(q(D(profit) / (D(rev) - D(tax)) * 100)) if (D(rev) - D(tax)) else "0.0000")
        return out

    t = (await session.execute(_scope(select(*cols).where(*base), all_branches))).one()
    result: dict = {"period": period, "from": start.isoformat(), "to": end.isoformat(), "totals": fmt(*t), "groups": []}
    if group_by:
        if group_by == "day":
            key, join = cast(Sale.client_created_at, Date), None
        elif group_by == "department":
            key, join = Sale.department_key, None
        elif group_by == "payment_method":
            key, join = Sale.payment_method, None
        elif group_by == "device":
            key, join = Sale.device_id, None
        elif group_by == "cashier":
            key, join = User.username, (User, User.id == Sale.cashier_id)
        elif group_by == "category":
            raise DomainError("Use get_top_products for category breakdowns")
        else:
            raise DomainError(f"Unknown group_by {group_by}")
        stmt = select(key, *cols).where(*base).group_by(key).order_by(key)
        if join is not None:
            stmt = stmt.join_from(Sale, *join, isouter=True)
        for row in (await session.execute(_scope(stmt, all_branches))).all():
            result["groups"].append({"key": str(row[0]) if row[0] is not None else None, **fmt(*row[1:])})
    return result


async def top_products(
    session: AsyncSession, period: str = "this_week", metric: str = "revenue", limit: int = 5,
    department_key: str | None = None, all_branches: bool = False,
) -> list[dict]:
    limit = max(1, min(int(limit), 50))
    start, end = await resolve_period(session, period)
    net = SaleLine.line_total - SaleLine.tax_amount
    revenue = func.sum(net)
    profit = func.sum(net - SaleLine.unit_cost * SaleLine.quantity)
    qty = func.sum(SaleLine.base_quantity)
    order = {"revenue": revenue, "profit": profit, "quantity": qty}.get(metric)
    if order is None:
        raise DomainError("metric must be revenue, profit or quantity")
    stmt = (
        select(SaleLine.variant_id, func.max(SaleLine.name_snapshot), revenue, profit, qty)
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(Sale.status.in_(["COMPLETED", "PARTIALLY_REFUNDED"]), Sale.client_created_at >= start, Sale.client_created_at < end)
        .group_by(SaleLine.variant_id).order_by(order.desc()).limit(limit)
    )
    if department_key:
        stmt = stmt.where(SaleLine.department_key == department_key)
    return [
        {"variant_id": vid, "name": name, "revenue": str(q(D(r))), "profit": str(q(D(p))), "quantity": str(q(D(qn)))}
        for vid, name, r, p, qn in (await session.execute(_scope(stmt, all_branches))).all()
    ]


async def low_stock(session: AsyncSession, all_branches: bool = False, limit: int = 100) -> list[dict]:
    ctx = require_context()
    stmt = (
        select(ProductVariant.id, ProductVariant.name, ProductVariant.reorder_level,
               func.coalesce(func.sum(StockLevel.on_hand), 0))
        .join(StockLevel, StockLevel.variant_id == ProductVariant.id, isouter=True)
        .where(ProductVariant.deleted_at.is_(None), ProductVariant.reorder_level > 0)
        .group_by(ProductVariant.id, ProductVariant.name, ProductVariant.reorder_level)
        .having(func.coalesce(func.sum(StockLevel.on_hand), 0) <= ProductVariant.reorder_level)
        .limit(limit)
    )
    if not all_branches and ctx.branch_id is not None:
        stmt = stmt.where((StockLevel.branch_id == ctx.branch_id) | StockLevel.branch_id.is_(None))
    since = utcnow() - timedelta(days=30)
    out = []
    for vid, name, reorder, on_hand in (await session.execute(stmt)).all():
        sold = (await session.execute(
            select(func.coalesce(func.sum(SaleLine.base_quantity), 0)).join(Sale, Sale.id == SaleLine.sale_id)
            .where(SaleLine.variant_id == vid, Sale.client_created_at >= since, Sale.status == "COMPLETED"))).scalar_one()
        velocity = D(sold) / 30
        out.append({
            "variant_id": vid, "name": name, "on_hand": str(q(D(on_hand))), "reorder_level": str(q(D(reorder))),
            "daily_velocity": str(q(velocity)),
            "days_of_cover": str(q(D(on_hand) / velocity)) if velocity > 0 and D(on_hand) > 0 else None,
        })
    return out


async def slow_movers(session: AsyncSession, days_without_sale: int = 30, min_stock_value: Decimal = ZERO,
                      limit: int = 100) -> list[dict]:
    cutoff = utcnow() - timedelta(days=max(7, int(days_without_sale)))
    last = (
        select(SaleLine.variant_id.label("vid"), func.max(Sale.client_created_at).label("last_sold"))
        .join(Sale, Sale.id == SaleLine.sale_id).where(Sale.status == "COMPLETED").group_by(SaleLine.variant_id).subquery()
    )
    value = func.sum(StockLevel.on_hand) * ProductVariant.average_cost
    stmt = (
        select(ProductVariant.id, ProductVariant.name, func.sum(StockLevel.on_hand), value, last.c.last_sold)
        .join(StockLevel, StockLevel.variant_id == ProductVariant.id)
        .join(last, last.c.vid == ProductVariant.id, isouter=True)
        .where(ProductVariant.deleted_at.is_(None))
        .group_by(ProductVariant.id, ProductVariant.name, ProductVariant.average_cost, last.c.last_sold)
        .having(func.sum(StockLevel.on_hand) > 0, value >= q(min_stock_value))
        .order_by(value.desc()).limit(limit)
    )
    return [
        {"variant_id": v, "name": n, "on_hand": str(q(D(oh))), "stock_value": str(q(D(val))),
         "last_sold": ls.isoformat() if ls else None}
        for v, n, oh, val, ls in (await session.execute(stmt)).all() if ls is None or ls < cutoff
    ]


async def expiring_batches(session: AsyncSession, within_days: int = 30, include_expired: bool = True,
                           all_branches: bool = False) -> list[dict]:
    ctx = require_context()
    today = utcnow().date()
    horizon = today + timedelta(days=max(1, min(int(within_days), 365)))
    stmt = (
        select(InventoryBatch, StockLevel.on_hand, ProductVariant.name)
        .join(StockLevel, StockLevel.batch_id == InventoryBatch.id)
        .join(ProductVariant, ProductVariant.id == InventoryBatch.variant_id)
        .where(StockLevel.on_hand > 0, InventoryBatch.expiry_date.is_not(None), InventoryBatch.expiry_date <= horizon,
               InventoryBatch.status == "ACTIVE")
        .order_by(InventoryBatch.expiry_date)
    )
    if not include_expired:
        stmt = stmt.where(InventoryBatch.expiry_date >= today)
    if not all_branches and ctx.branch_id is not None:
        stmt = stmt.where(InventoryBatch.branch_id == ctx.branch_id)
    out = []
    for b, on_hand, name in (await session.execute(stmt)).all():
        days = (b.expiry_date - today).days
        out.append({
            "batch_id": b.id, "product": name, "batch_number": b.batch_number, "expiry_date": b.expiry_date.isoformat(),
            "days_left": days, "on_hand": str(q(D(on_hand))), "cost_value": str(q(D(on_hand) * b.unit_cost)),
            "suggested_action": "DISPOSE" if days < 0 else ("MARKDOWN_OR_RETURN" if days <= 30 else "WATCH"),
        })
    return out


async def shift_variances(session: AsyncSession, period: str = "this_week", cashier_id: int | None = None) -> list[dict]:
    start, end = await resolve_period(session, period)
    stmt = select(Shift).where(Shift.closed_at.is_not(None), Shift.closed_at >= start, Shift.closed_at < end,
                               Shift.variance != 0).order_by(Shift.closed_at.desc()).limit(100)
    if cashier_id:
        stmt = stmt.where(Shift.opened_by == cashier_id)
    return [{"shift_id": s.id, "opened_by": s.opened_by, "expected_cash": str(s.expected_cash),
             "counted_cash": str(s.counted_cash), "variance": str(s.variance), "closed_at": s.closed_at.isoformat()}
            for s in (await session.execute(stmt)).scalars()]


async def customer_balances(session: AsyncSession, limit: int = 50) -> list[dict]:
    bal = func.coalesce(func.sum(CustomerLedgerEntry.amount), 0)
    oldest = func.min(CustomerLedgerEntry.occurred_at)
    stmt = (
        select(Customer.id, Customer.name, CustomerAccount.credit_limit, bal, oldest)
        .join(CustomerAccount, CustomerAccount.customer_id == Customer.id)
        .join(CustomerLedgerEntry, CustomerLedgerEntry.account_id == CustomerAccount.id, isouter=True)
        .group_by(Customer.id, Customer.name, CustomerAccount.credit_limit).having(bal != 0)
        .order_by(bal.desc()).limit(max(1, min(int(limit), 200)))
    )
    now = utcnow()
    out = []
    for cid, name, limit_, b, old in (await session.execute(stmt)).all():
        age = (now - old).days if old else 0
        out.append({"customer_id": cid, "name": name, "balance": str(q(D(b))), "credit_limit": str(limit_),
                    "oldest_entry_days": age,
                    "aging_bucket": "0-30" if age <= 30 else "31-60" if age <= 60 else "61-90" if age <= 90 else "90+"})
    return out


async def trial_balance(session: AsyncSession) -> dict:
    return {k: str(v) for k, v in (await acc.trial_balance(session)).items()}


_ = Category, Product
