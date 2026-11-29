"""Service & salon: appointments with overlap protection, staff commissions (spec 5.2)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import Conflict, DomainError, NotFound
from app.core.money import ZERO, D, mul, q
from app.core.tenancy import TenantContext
from app.models.verticals import Appointment, CommissionRule, Service, StaffCommission


async def book(session: AsyncSession, *, branch_id: int, staff_id: int, service_id: int, starts_at: datetime,
               customer_id: int | None = None, client_uuid: Any = None) -> Appointment:
    """Refuses an overlap with the same staff member's other bookings (buffer included)."""
    svc = (await session.execute(select(Service).where(Service.id == service_id))).scalar_one_or_none()
    if svc is None:
        raise NotFound("Service not found")
    ends = starts_at + timedelta(minutes=svc.duration_min + svc.buffer_min)
    await session.execute(select(Appointment.id).where(Appointment.staff_id == staff_id).with_for_update())  # serialise per staff
    clash = (await session.execute(select(Appointment.id).where(
        Appointment.staff_id == staff_id, Appointment.status.in_(["BOOKED", "CHECKED_IN"]),
        Appointment.starts_at < ends, Appointment.ends_at > starts_at))).first()
    if clash:
        raise Conflict("That stylist is already booked at this time")
    ap = Appointment(branch_id=branch_id, customer_id=customer_id, staff_id=staff_id, service_id=service_id,
                     starts_at=starts_at, ends_at=ends, client_uuid=client_uuid)
    session.add(ap)
    await session.flush()
    return ap


async def _rule_for(session: AsyncSession, staff_id: int, category_id: int | None, on: date) -> CommissionRule | None:
    rules = (await session.execute(select(CommissionRule).where(
        (CommissionRule.effective_from.is_(None)) | (CommissionRule.effective_from <= on),
        (CommissionRule.effective_to.is_(None)) | (CommissionRule.effective_to >= on)))).scalars().all()
    # most specific wins: staff+category > staff > category > default
    def score(r: CommissionRule) -> int:
        if r.staff_id not in (None, staff_id) or r.category_id not in (None, category_id):
            return -1
        return (2 if r.staff_id == staff_id else 0) + (1 if r.category_id == category_id and r.category_id is not None else 0)
    best = max(rules, key=score, default=None)
    return best if best is not None and score(best) >= 0 else None


def compute_commission(rule: CommissionRule, net: Decimal, qty: Decimal, period_sales_before: Decimal) -> Decimal:
    if rule.type == "FLAT":
        return mul(rule.rate or ZERO, qty)
    if rule.type == "PERCENT":
        return mul(net, (rule.rate or ZERO) / 100)
    if rule.type == "TIERED":
        pct = ZERO
        for tier in sorted(rule.tiers_json or [], key=lambda t: D(t["from"])):
            if period_sales_before >= D(tier["from"]):
                pct = D(tier["rate"])
        return mul(net, pct / 100)
    raise DomainError(f"Unknown commission type {rule.type}")


async def accrue_commissions(session: AsyncSession, ctx: TenantContext, sale: Any, works: list[Any]) -> None:
    """POST_SALE_HOOK: attribute each staffed line to its provider."""
    if not ctx.has_module("service.commissions"):
        return
    period = sale.client_created_at.strftime("%Y-%m")
    for w in works:
        sid = w.payload.staff_id
        if sid is None:
            continue
        rule = await _rule_for(session, sid, w.product.category_id, sale.client_created_at.date())
        if rule is None:
            continue
        net = w.total - w.tax
        before = D((await session.execute(select(func.coalesce(func.sum(StaffCommission.base_amount), 0)).where(
            StaffCommission.staff_id == sid, StaffCommission.period == period))).scalar_one())
        session.add(StaffCommission(staff_id=sid, sale_line_id=w.sale_line.id, base_amount=net, period=period,
                                    amount=compute_commission(rule, net, w.payload.quantity, before)))
    await session.flush()


async def commission_summary(session: AsyncSession, period: str, staff_id: int | None = None) -> list[dict[str, Any]]:
    stmt = select(StaffCommission.staff_id, func.sum(StaffCommission.base_amount), func.sum(StaffCommission.amount),
                  func.sum(StaffCommission.tip_amount)).where(StaffCommission.period == period).group_by(StaffCommission.staff_id)
    if staff_id:
        stmt = stmt.where(StaffCommission.staff_id == staff_id)
    return [{"staff_id": s, "sales": str(q(D(b))), "commission": str(q(D(c))), "tips": str(q(D(t)))}
            for s, b, c, t in (await session.execute(stmt)).all()]
