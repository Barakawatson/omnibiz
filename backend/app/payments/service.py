"""Mobile money: after-the-fact matching of offline-recorded confirmation codes (spec 8.5).

A cashier offline records the customer's M-Pesa code on a PENDING payment. When the provider's C2B callback
arrives (or the sale syncs after it already arrived) we match on provider + reference + amount. Anything
unmatched stays PENDING in a reconciliation queue; nothing is ever auto-failed.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import q
from app.core.security import utcnow
from app.core.tenancy import TenantContext
from app.models.sales import MobileMoneyEvent, Sale, SalePayment


def _hash_msisdn(msisdn: str | None) -> str | None:
    return hashlib.sha256(msisdn.encode()).hexdigest() if msisdn else None


async def _match(session: AsyncSession, event: MobileMoneyEvent) -> bool:
    if event.matched_payment_id is not None:
        return True
    pay = (
        await session.execute(
            select(SalePayment).where(
                SalePayment.method == "MOBILE_MONEY", SalePayment.status == "PENDING",
                SalePayment.reference == event.reference, SalePayment.amount == event.amount,
            ).with_for_update()
        )
    ).scalars().first()
    if pay is None:
        return False
    pay.status, pay.matched_at, event.matched_payment_id = "CAPTURED", utcnow(), pay.id
    await session.flush()
    return True


async def record_event(
    session: AsyncSession, *, provider: str, reference: str, amount: Decimal, msisdn: str | None = None,
    occurred_at: datetime | None = None, raw: dict[str, Any] | None = None,
) -> tuple[MobileMoneyEvent, bool]:
    """Idempotent on (provider, reference). Returns (event, matched)."""
    existing = (
        await session.execute(select(MobileMoneyEvent).where(MobileMoneyEvent.provider == provider, MobileMoneyEvent.reference == reference))
    ).scalar_one_or_none()
    if existing is None:
        ev = MobileMoneyEvent(provider=provider, reference=reference, amount=q(amount), msisdn_hash=_hash_msisdn(msisdn),
                              raw_payload=raw, occurred_at=occurred_at or utcnow())
        try:
            async with session.begin_nested():
                session.add(ev)
                await session.flush()
        except IntegrityError:
            ev = (await session.execute(select(MobileMoneyEvent).where(
                MobileMoneyEvent.provider == provider, MobileMoneyEvent.reference == reference))).scalar_one()
    else:
        ev = existing
    return ev, await _match(session, ev)


async def post_sale_match(session: AsyncSession, ctx: TenantContext, sale: Sale, works: list[Any]) -> None:
    """POST_SALE_HOOK: the callback may already have arrived before this offline sale reached the server."""
    pend = (await session.execute(select(SalePayment).where(
        SalePayment.sale_id == sale.id, SalePayment.status == "PENDING", SalePayment.method == "MOBILE_MONEY"))).scalars().all()
    for p in pend:
        if not p.reference:
            continue
        ev = (await session.execute(select(MobileMoneyEvent).where(
            MobileMoneyEvent.reference == p.reference, MobileMoneyEvent.amount == p.amount,
            MobileMoneyEvent.matched_payment_id.is_(None)))).scalars().first()
        if ev is not None:
            p.status, p.matched_at, ev.matched_payment_id = "CAPTURED", utcnow(), p.id
    await session.flush()
    if sale.sync_flags and "MOBILE_MONEY_UNVERIFIED" in sale.sync_flags:
        still = (await session.execute(select(SalePayment.id).where(
            SalePayment.sale_id == sale.id, SalePayment.status == "PENDING"))).first()
        if still is None:
            sale.sync_flags = [f for f in sale.sync_flags if f != "MOBILE_MONEY_UNVERIFIED"] or None


async def reconciliation_queue(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(SalePayment, Sale.receipt_number).join(Sale, Sale.id == SalePayment.sale_id).where(SalePayment.status == "PENDING")
    )).all()
    return [{"payment_id": p.id, "receipt": rn, "reference": p.reference, "amount": str(p.amount)} for p, rn in rows]
