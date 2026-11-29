"""Pharmacy: prescriptions gate + append-only controlled-substance register (spec 5.2).

Registered through the core hooks; core code never imports this module.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, NotFound
from app.core.money import ZERO, D, q
from app.core.security import utcnow
from app.core.tenancy import TenantContext
from app.inventory import service as inv
from app.models.inventory import StockLevel
from app.models.verticals import ControlledSubstanceLog, Prescription


async def create_prescription(
    session: AsyncSession, *, patient_name: str, prescriber_name: str, patient_phone: str | None = None,
    patient_age: int | None = None, prescriber_reg_no: str | None = None, rx_number: str | None = None,
    issued_on: date | None = None, image_key: str | None = None, notes: str | None = None, user_id: int | None = None,
) -> Prescription:
    rx = Prescription(patient_name=patient_name, patient_phone=patient_phone, patient_age=patient_age,
                      prescriber_name=prescriber_name, prescriber_reg_no=prescriber_reg_no, rx_number=rx_number,
                      issued_on=issued_on, image_key=image_key, notes=notes, created_by=user_id)
    session.add(rx)
    await session.flush()
    return rx


async def require_prescription(session: AsyncSession, ctx: TenantContext, works: list[Any]) -> None:
    """PRE_SALE_VALIDATOR: prescription-only and controlled lines cannot be sold without a recorded prescription."""
    from app.sales.service import SaleRejected

    for w in works:
        needs = (w.product.requires_prescription and ctx.has_module("pharmacy.prescriptions")) or (
            w.product.is_controlled and ctx.has_module("pharmacy.controlled_register"))
        if not needs:
            continue
        rx_id = w.payload.prescription_id
        if rx_id is None:
            raise SaleRejected(f'"{w.variant.name}" requires a prescription')
        if (await session.execute(select(Prescription.id).where(Prescription.id == rx_id))).first() is None:
            raise SaleRejected("Prescription not found")


async def _last_balance(session: AsyncSession, branch_id: int, variant_id: int, batch_id: int | None) -> Decimal:
    stmt = select(ControlledSubstanceLog.running_balance).where(
        ControlledSubstanceLog.branch_id == branch_id, ControlledSubstanceLog.variant_id == variant_id,
        ControlledSubstanceLog.batch_id.is_(None) if batch_id is None else ControlledSubstanceLog.batch_id == batch_id,
    ).order_by(ControlledSubstanceLog.id.desc()).limit(1)
    return D((await session.execute(stmt)).scalar_one_or_none() or 0)


async def _append(session: AsyncSession, *, branch_id: int, variant_id: int, batch_id: int | None, direction: str,
                  qty: Decimal, sale_line_id: int | None, prescription_id: int | None, pharmacist_id: int | None) -> None:
    prev = await _last_balance(session, branch_id, variant_id, batch_id)
    delta = qty if direction == "IN" else -qty
    session.add(ControlledSubstanceLog(
        branch_id=branch_id, variant_id=variant_id, batch_id=batch_id, direction=direction, qty=q(qty),
        running_balance=q(prev + delta), sale_line_id=sale_line_id, prescription_id=prescription_id,
        pharmacist_id=pharmacist_id, signed_at=utcnow()))
    await session.flush()


async def log_controlled_sale(session: AsyncSession, ctx: TenantContext, sale: Any, works: list[Any]) -> None:
    """POST_SALE_HOOK: one OUT row per batch consumed."""
    if not ctx.has_module("pharmacy.controlled_register"):
        return
    for w in works:
        if not w.product.is_controlled:
            continue
        for a in w.allocations:
            await _append(session, branch_id=sale.branch_id, variant_id=w.variant.id, batch_id=a.batch_id, direction="OUT",
                          qty=a.qty, sale_line_id=w.sale_line.id, prescription_id=w.payload.prescription_id,
                          pharmacist_id=ctx.user_id)
        if w.unbatched_qty > 0:
            await _append(session, branch_id=sale.branch_id, variant_id=w.variant.id, batch_id=None, direction="OUT",
                          qty=w.unbatched_qty, sale_line_id=w.sale_line.id, prescription_id=w.payload.prescription_id,
                          pharmacist_id=ctx.user_id)


async def log_controlled_receipt(session: AsyncSession, po: Any, receipt: Any, received: list[Any]) -> None:
    """POST_RECEIPT_HOOK: stock arriving is an IN row."""
    from app.core.tenancy import require_context

    ctx = require_context()
    if not ctx.has_module("pharmacy.controlled_register"):
        return
    for variant_id, batch_id, base_qty, product in received:
        if product.is_controlled:
            await _append(session, branch_id=po.branch_id, variant_id=variant_id, batch_id=batch_id, direction="IN",
                          qty=base_qty, sale_line_id=None, prescription_id=None, pharmacist_id=ctx.user_id)


async def register(session: AsyncSession, variant_id: int, limit: int = 200) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(ControlledSubstanceLog).where(ControlledSubstanceLog.variant_id == variant_id)
        .order_by(ControlledSubstanceLog.id.desc()).limit(limit))).scalars().all()
    return [{"id": r.id, "direction": r.direction, "qty": str(r.qty), "running_balance": str(r.running_balance),
             "batch_id": r.batch_id, "prescription_id": r.prescription_id, "pharmacist_id": r.pharmacist_id,
             "signed_at": r.signed_at.isoformat()} for r in rows]


async def reconcile(session: AsyncSession, branch_id: int, variant_id: int) -> dict[str, Any]:
    """Daily check: sum of register balances per batch must equal what stock_levels says is on the shelf."""
    batches = (await session.execute(
        select(ControlledSubstanceLog.batch_id).where(
            ControlledSubstanceLog.branch_id == branch_id, ControlledSubstanceLog.variant_id == variant_id).distinct())).scalars().all()
    register_total = ZERO
    for b in batches:
        register_total += await _last_balance(session, branch_id, variant_id, b)
    on_hand = D((await session.execute(select(func.coalesce(func.sum(StockLevel.on_hand), 0)).where(
        StockLevel.branch_id == branch_id, StockLevel.variant_id == variant_id))).scalar_one())
    return {"register": str(q(register_total)), "stock": str(q(on_hand)), "balanced": q(register_total) == q(on_hand)}


async def expired_for_disposal(session: AsyncSession, branch_id: int) -> list[Any]:
    """Convenience for the disposal screen: expired, still-on-hand batches."""
    today = utcnow().date()
    from app.models.inventory import InventoryBatch

    return list((await session.execute(
        select(InventoryBatch, StockLevel.on_hand).join(StockLevel, StockLevel.batch_id == InventoryBatch.id)
        .where(InventoryBatch.branch_id == branch_id, InventoryBatch.expiry_date < today, StockLevel.on_hand > 0,
               InventoryBatch.status == "ACTIVE"))).all())


async def dispose_expired(session: AsyncSession, *, branch_id: int, batch_id: int, user_id: int | None) -> Any:
    """Three-step disposal's final step: write the whole batch off (Dr 5100 / Cr 1200)."""
    lvl = (await session.execute(select(StockLevel).where(StockLevel.batch_id == batch_id, StockLevel.branch_id == branch_id))).scalar_one_or_none()
    if lvl is None or lvl.on_hand <= 0:
        raise NotFound("Nothing to dispose")
    mv = await inv.dispose_batch(session, branch_id=branch_id, batch_id=batch_id, qty_base=lvl.on_hand, user_id=user_id)
    if not mv:
        raise DomainError("Disposal failed")
    return mv
