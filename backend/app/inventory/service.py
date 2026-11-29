"""Inventory: the ONLY writer of stock (CLAUDE.md section 4). Port of legacy recordStockMovement() +
inv_batches_functions.php, with the fixes from MIGRATION_MAP.md: FEFO skips expired batches (A3),
multi-branch levels (A5), UOM conversion, and an append-only ledger.

Conventions
* `quantity` is signed and expressed in `uom_id`; `base_quantity = quantity * factor` is what moves stock.
* `unit_cost` is cost per BASE unit.
* `stock_levels` is a projection written in the same transaction as its movement.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as acc
from app.core.common import DomainError, InsufficientStock, NotFound
from app.core.money import ZERO, D, mul, q
from app.core.security import utcnow
from app.models.catalog import ProductVariant
from app.models.inventory import MOVEMENT_TYPES, InventoryBatch, InventoryMovement, StockLevel

POSITIVE_ONLY = {"RESTOCK", "VOID", "REFUND", "OPENING_BALANCE", "TRANSFER_IN"}
NEGATIVE_ONLY = {"SALE", "EXPIRED", "TRANSFER_OUT"}
# Posted in aggregate by a higher layer (sales / goods receipts) - must not be double-posted here.
LEDGER_SKIP_REFERENCES = {"sale", "sale_void", "goods_receipt", "refund"}


@dataclass
class Allocation:
    batch_id: int
    qty: Decimal  # base units
    unit_cost: Decimal


async def lock_variant(session: AsyncSession, variant_id: int) -> ProductVariant:
    v = (
        await session.execute(select(ProductVariant).where(ProductVariant.id == variant_id).with_for_update())
    ).scalar_one_or_none()
    if v is None:
        raise NotFound(f"Product variant {variant_id} not found")
    return v


async def _level(session: AsyncSession, branch_id: int, variant_id: int, batch_id: int) -> StockLevel:
    stmt = select(StockLevel).where(
        StockLevel.branch_id == branch_id, StockLevel.variant_id == variant_id, StockLevel.batch_id == batch_id
    ).with_for_update()
    lvl = (await session.execute(stmt)).scalar_one_or_none()
    if lvl is None:
        lvl = StockLevel(branch_id=branch_id, variant_id=variant_id, batch_id=batch_id, on_hand=ZERO, reserved=ZERO,
                         updated_at=utcnow())
        session.add(lvl)
        await session.flush()
    return lvl


async def on_hand(session: AsyncSession, variant_id: int, branch_id: int | None = None) -> Decimal:
    stmt = select(func.coalesce(func.sum(StockLevel.on_hand), 0)).where(StockLevel.variant_id == variant_id)
    if branch_id is not None:
        stmt = stmt.where(StockLevel.branch_id == branch_id)
    return q(D((await session.execute(stmt)).scalar_one()))


async def allocate_fefo(
    session: AsyncSession, branch_id: int, variant_id: int, base_qty: Decimal, on_date: date
) -> tuple[list[Allocation], Decimal]:
    """Pick batches earliest-expiry-first, SKIPPING expired and non-ACTIVE batches (fixes legacy A3).

    Read-then-write: locks candidate level rows so a concurrent sale cannot take the same stock.
    Returns (allocations, shortfall_in_base_units). Batches with no expiry sort last.
    """
    if base_qty <= 0:
        return [], ZERO
    stmt = (
        select(StockLevel, InventoryBatch)
        .join(InventoryBatch, InventoryBatch.id == StockLevel.batch_id)
        .where(
            StockLevel.branch_id == branch_id,
            StockLevel.variant_id == variant_id,
            StockLevel.on_hand > 0,
            InventoryBatch.status == "ACTIVE",
            (InventoryBatch.expiry_date.is_(None)) | (InventoryBatch.expiry_date >= on_date),
        )
        .order_by(InventoryBatch.expiry_date.is_(None), InventoryBatch.expiry_date, InventoryBatch.id)
        .with_for_update()
    )
    out: list[Allocation] = []
    remaining = base_qty
    for lvl, batch in (await session.execute(stmt)).all():
        if remaining <= 0:
            break
        take = min(remaining, lvl.on_hand)
        out.append(Allocation(batch.id, take, batch.unit_cost))
        remaining -= take
    return out, max(remaining, ZERO)


async def sellable_quantity(session: AsyncSession, branch_id: int, variant_id: int, on_date: date) -> Decimal:
    """Unexpired batched stock + unbatched stock (what the till may actually sell)."""
    batched = (
        await session.execute(
            select(func.coalesce(func.sum(StockLevel.on_hand), 0))
            .join(InventoryBatch, InventoryBatch.id == StockLevel.batch_id)
            .where(
                StockLevel.branch_id == branch_id, StockLevel.variant_id == variant_id, StockLevel.on_hand > 0,
                InventoryBatch.status == "ACTIVE",
                (InventoryBatch.expiry_date.is_(None)) | (InventoryBatch.expiry_date >= on_date),
            )
        )
    ).scalar_one()
    unbatched = (
        await session.execute(
            select(func.coalesce(func.sum(StockLevel.on_hand), 0)).where(
                StockLevel.branch_id == branch_id, StockLevel.variant_id == variant_id, StockLevel.batch_id == 0
            )
        )
    ).scalar_one()
    return q(D(batched) + max(D(unbatched), ZERO))


async def get_or_create_batch(
    session: AsyncSession,
    *,
    branch_id: int,
    variant_id: int,
    batch_number: str,
    expiry_date: date | None,
    unit_cost: Decimal,
    supplier_id: int | None = None,
    reference_type: str | None = None,
    reference_id: int | None = None,
) -> InventoryBatch:
    b = (
        await session.execute(
            select(InventoryBatch).where(
                InventoryBatch.branch_id == branch_id, InventoryBatch.variant_id == variant_id,
                InventoryBatch.batch_number == batch_number,
            )
        )
    ).scalar_one_or_none()
    if b is None:
        b = InventoryBatch(
            branch_id=branch_id, variant_id=variant_id, batch_number=batch_number, expiry_date=expiry_date,
            unit_cost=q(unit_cost), received_at=utcnow(), supplier_id=supplier_id, status="ACTIVE",
            reference_type=reference_type, reference_id=reference_id,
        )
        session.add(b)
        await session.flush()
    return b


async def record_movement(
    session: AsyncSession,
    *,
    branch_id: int,
    variant_id: int,
    movement_type: str,
    quantity: Decimal,
    uom_id: int | None = None,
    factor: Decimal = Decimal("1"),
    batch_id: int | None = None,
    unit_cost: Decimal | None = None,
    reason_code: str | None = None,
    reference_type: str | None = None,
    reference_id: int | None = None,
    client_uuid: object | None = None,
    user_id: int | None = None,
    occurred_at: datetime | None = None,
    allow_negative: bool = False,
    post_ledger: bool = True,
    note: str | None = None,
    entry_date: date | None = None,
) -> InventoryMovement:
    if movement_type not in MOVEMENT_TYPES:
        raise DomainError(f"Invalid movement type {movement_type}")
    quantity, factor = D(quantity), D(factor)
    if quantity == 0:
        raise DomainError("Quantity cannot be zero")
    if movement_type in POSITIVE_ONLY and quantity < 0:
        raise DomainError(f"{movement_type} must be a positive quantity")
    if movement_type in NEGATIVE_ONLY and quantity > 0:
        raise DomainError(f"{movement_type} must be a negative quantity")
    base_qty = q(quantity * factor)
    if base_qty == 0:
        raise DomainError("Quantity rounds to zero in base units")

    variant = await lock_variant(session, variant_id)  # serialises avg-cost + per-variant stock changes
    lvl = await _level(session, branch_id, variant_id, batch_id or 0)
    new_level = q(lvl.on_hand + base_qty)
    if new_level < 0 and not allow_negative:
        raise InsufficientStock(
            f"Not enough stock for {variant.name or variant.sku or variant_id}. "
            f"Available {lvl.on_hand}, requested {abs(base_qty)}.",
            available=str(lvl.on_hand), requested=str(abs(base_qty)),
        )

    # weighted-average cost over total on-hand across branches, on positive receipts only (legacy rule)
    cost_in = q(unit_cost) if unit_cost is not None else None
    if base_qty > 0 and movement_type in {"RESTOCK", "OPENING_BALANCE"} and cost_in and cost_in > 0:
        total_before = max(await on_hand(session, variant_id), ZERO)
        variant.average_cost = q((total_before * variant.average_cost + base_qty * cost_in) / (total_before + base_qty))
        variant.cost_price = cost_in
    valuation = cost_in if cost_in and cost_in > 0 else variant.average_cost

    lvl.on_hand = new_level
    lvl.updated_at = utcnow()
    if batch_id:
        batch = (
            await session.execute(select(InventoryBatch).where(InventoryBatch.id == batch_id).with_for_update())
        ).scalar_one_or_none()
        if batch is None:
            raise NotFound(f"Batch {batch_id} not found")
        if new_level <= 0 and batch.status == "ACTIVE":
            batch.status = "DEPLETED"
        elif new_level > 0 and batch.status == "DEPLETED":
            batch.status = "ACTIVE"
    await session.flush()

    branch_total = await on_hand(session, variant_id, branch_id)
    now = utcnow()
    mv = InventoryMovement(
        branch_id=branch_id, variant_id=variant_id, batch_id=batch_id, movement_type=movement_type,
        reason_code=reason_code, quantity=q(quantity), uom_id=uom_id, unit_conversion_factor=factor,
        base_quantity=base_qty, unit_cost=valuation, balance_after=branch_total, reference_type=reference_type,
        reference_id=reference_id, client_uuid=client_uuid, user_id=user_id, occurred_at=occurred_at or now,
        recorded_at=now, note=note,
    )
    session.add(mv)
    await session.flush()

    if post_ledger and reference_type not in LEDGER_SKIP_REFERENCES:
        await _post_stock_ledger(session, mv, valuation, entry_date or (occurred_at or now).date(), user_id)
    return mv


async def _post_stock_ledger(
    session: AsyncSession, mv: InventoryMovement, unit_value: Decimal, entry_date: date, user_id: int | None
) -> None:
    """Every other stock movement moves the books too, so account 1200 never drifts from stock (legacy rule)."""
    value = mul(abs(mv.base_quantity), unit_value)
    if value == 0:
        return
    t, rc, neg = mv.movement_type, (mv.reason_code or ""), mv.base_quantity < 0
    inv, shrink, cons, ap, cap = "1200", "5100", "5200", "2000", "3000"
    debit = credit = None
    if t == "OPENING_BALANCE":
        if rc == "MIGRATION_RECONCILIATION":
            return  # legacy ledger already holds this value (MIGRATION_MAP 5.3)
        debit, credit = inv, cap
    elif t == "RESTOCK":
        debit, credit = inv, ap  # receipt without a PO
    elif t == "EXPIRED":
        debit, credit = shrink, inv
    elif t == "ADJUSTMENT":
        if rc == "INTERNAL_USE":
            debit, credit = cons, inv
        elif rc == "RETURN_TO_SUPPLIER":
            debit, credit = ap, inv
        elif rc == "DIRECT_RECEIPT":
            debit, credit = inv, ap
        elif neg:
            debit, credit = shrink, inv  # damage / loss / count shortfall
        else:
            debit, credit = inv, shrink  # count surplus: credited against shrinkage, not income
    else:
        return  # SALE/VOID/REFUND without a sale reference, TRANSFER_*: no value effect
    await acc.post_entry(
        session, entry_date=entry_date, memo=f"Stock {t.lower()} #{mv.id}", source_type="stock_movement",
        source_id=mv.id, lines=[(debit, value, ZERO, None), (credit, ZERO, value, None)], created_by=user_id,
    )


async def dispose_batch(
    session: AsyncSession, *, branch_id: int, batch_id: int, qty_base: Decimal, user_id: int | None
) -> InventoryMovement:
    """Throw away (part of) a batch: EXPIRED movement + Dr 5100 / Cr 1200. Marks the batch DISPOSED at zero."""
    batch = (await session.execute(select(InventoryBatch).where(InventoryBatch.id == batch_id))).scalar_one_or_none()
    if batch is None:
        raise NotFound("Batch not found")
    mv = await record_movement(
        session, branch_id=branch_id, variant_id=batch.variant_id, movement_type="EXPIRED", quantity=-D(qty_base),
        batch_id=batch_id, unit_cost=batch.unit_cost, reason_code="DISPOSAL", reference_type="disposal",
        user_id=user_id,
    )
    lvl = await _level(session, branch_id, batch.variant_id, batch_id)
    if lvl.on_hand <= 0:
        batch.status = "DISPOSED"
    return mv


async def rebuild_stock_levels(session: AsyncSession) -> int:
    """Recompute the projection from the ledger (CLAUDE.md section 4). Returns rows written."""
    rows = (
        await session.execute(
            select(
                InventoryMovement.branch_id, InventoryMovement.variant_id,
                func.coalesce(InventoryMovement.batch_id, 0), func.sum(InventoryMovement.base_quantity),
            ).group_by(InventoryMovement.branch_id, InventoryMovement.variant_id, func.coalesce(InventoryMovement.batch_id, 0))
        )
    ).all()
    for lvl in (await session.execute(select(StockLevel))).scalars():
        lvl.on_hand = ZERO
    await session.flush()
    for branch_id, variant_id, batch_id, total in rows:
        lvl = await _level(session, branch_id, variant_id, int(batch_id))
        lvl.on_hand = q(D(total))
    await session.flush()
    return len(rows)


async def inventory_valuation(session: AsyncSession) -> Decimal:
    """sum(on_hand * average_cost). Must equal ledger account 1200 (CLAUDE.md section 5)."""
    stmt = select(func.coalesce(func.sum(StockLevel.on_hand * ProductVariant.average_cost), 0)).join(
        ProductVariant, ProductVariant.id == StockLevel.variant_id
    )
    return q(D((await session.execute(stmt)).scalar_one()))
