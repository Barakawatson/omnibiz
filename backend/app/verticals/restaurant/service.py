"""Restaurant: floor plan tables, KDS tickets with fire-by-prep-time, split bills (spec 5.2).

Fire-by-prep-time (the Toast idea): within a course, the item with the longest prep fires first and shorter
ones are delayed by the difference, so the whole course is ready at the same moment.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, NotFound
from app.core.money import ZERO, D, allocate, q
from app.core.security import utcnow
from app.core.tenancy import TenantContext
from app.models.catalog import Product
from app.models.verticals import (
    DiningTable,
    FloorPlan,
    KdsRoutingRule,
    KitchenStation,
    KitchenTicket,
    KitchenTicketItem,
)

TABLE_STATES = ("FREE", "SEATED", "ORDERED", "BILL", "DIRTY")


async def create_floor_plan(session: AsyncSession, branch_id: int, name: str, tables: list[dict[str, Any]]) -> FloorPlan:
    fp = FloorPlan(branch_id=branch_id, name=name)
    session.add(fp)
    await session.flush()
    for t in tables:
        session.add(DiningTable(floor_plan_id=fp.id, name=t["name"], seats=t.get("seats", 2), section=t.get("section"),
                                shape=t.get("shape", "SQUARE"), x=t.get("x", 0), y=t.get("y", 0)))
    await session.flush()
    return fp


async def set_table_status(session: AsyncSession, table_id: int, status: str) -> DiningTable:
    if status not in TABLE_STATES:
        raise DomainError(f"Table status must be one of {TABLE_STATES}")
    t = (await session.execute(select(DiningTable).where(DiningTable.id == table_id).with_for_update())).scalar_one_or_none()
    if t is None:
        raise NotFound("Table not found")
    t.status, t.status_since = status, utcnow()
    await session.flush()
    return t


async def create_station(session: AsyncSession, branch_id: int, name: str, kind: str = "PREP") -> KitchenStation:
    st = KitchenStation(branch_id=branch_id, name=name, kind=kind)
    session.add(st)
    await session.flush()
    return st


async def add_routing_rule(session: AsyncSession, station_id: int, category_id: int | None = None,
                           order_type: str | None = None, priority: int = 0) -> KdsRoutingRule:
    r = KdsRoutingRule(station_id=station_id, match_category_id=category_id, match_order_type=order_type, priority=priority)
    session.add(r)
    await session.flush()
    return r


def fire_schedule(items: list[tuple[str, int | None]], start: datetime) -> list[datetime]:
    """Pure: given (name, prep_seconds) for one course, when should each item fire? A blank prep time fires at
    once; the longest prep fires at `start`; others are delayed so everything finishes together."""
    preps = [p or 0 for _, p in items]
    longest = max(preps, default=0)
    return [start + timedelta(seconds=longest - p) for p in preps]


async def _station_for(session: AsyncSession, product: Product, order_type: str, branch_id: int) -> int | None:
    rules = (await session.execute(
        select(KdsRoutingRule, KitchenStation).join(KitchenStation, KitchenStation.id == KdsRoutingRule.station_id)
        .where(KitchenStation.branch_id == branch_id, KitchenStation.is_active.is_(True), KitchenStation.kind == "PREP")
        .order_by(KdsRoutingRule.priority.desc()))).all()
    for r, st in rules:
        if r.match_category_id is not None and r.match_category_id != product.category_id:
            continue
        if r.match_order_type is not None and r.match_order_type != order_type:
            continue
        return st.id
    first = (await session.execute(select(KitchenStation.id).where(
        KitchenStation.branch_id == branch_id, KitchenStation.kind == "PREP", KitchenStation.is_active.is_(True)).order_by(KitchenStation.id))).scalars().first()
    return first


async def create_tickets(session: AsyncSession, ctx: TenantContext, sale: Any, works: list[Any]) -> None:
    """POST_SALE_HOOK: split the order into one ticket per (station, course) with staggered fire times."""
    if not ctx.has_module("restaurant.kds"):
        return
    groups: dict[tuple[int, int], list[Any]] = {}
    for w in works:
        sid = await _station_for(session, w.product, sale.order_type, sale.branch_id)
        if sid is None:
            continue  # no stations configured: the order still sells, it just isn't routed
        groups.setdefault((sid, w.payload.course_no or 1), []).append(w)
    for (sid, course), ws in sorted(groups.items()):
        start = sale.client_created_at
        times = fire_schedule([(w.variant.name or "", w.product.prep_seconds) for w in ws], start)
        t = KitchenTicket(sale_id=sale.id, station_id=sid, course_no=course, status="NEW", fire_at=min(times))
        session.add(t)
        await session.flush()
        for w, ft in zip(ws, times, strict=True):
            session.add(KitchenTicketItem(ticket_id=t.id, sale_line_id=w.sale_line.id, name=w.variant.name or w.product.name,
                                          qty=q(w.payload.quantity), prep_seconds=w.product.prep_seconds, fire_at=ft))
    if sale.table_id:
        await set_table_status(session, sale.table_id, "ORDERED")


async def bump_ticket(session: AsyncSession, ticket_id: int) -> KitchenTicket:
    t = (await session.execute(select(KitchenTicket).where(KitchenTicket.id == ticket_id).with_for_update())).scalar_one_or_none()
    if t is None:
        raise NotFound("Ticket not found")
    t.status, t.bumped_at = "BUMPED", utcnow()
    await session.flush()
    return t


# ---- split bills (pure functions) ---------------------------------------------------------------------

def split_even(total: Decimal | str, ways: int) -> list[Decimal]:
    if ways < 1:
        raise DomainError("Split into at least 1 part")
    return allocate(D(total), [D(1)] * ways)


def split_by_seat(lines: list[dict[str, Any]]) -> dict[int, Decimal]:
    """lines: {"total": Decimal, "seats": [1,2]} - a shared item is divided equally between its seats."""
    out: dict[int, Decimal] = {}
    for ln in lines:
        seats = ln.get("seats") or [0]
        for seat, part in zip(seats, allocate(D(ln["total"]), [D(1)] * len(seats)), strict=True):
            out[seat] = out.get(seat, ZERO) + part
    return out
