"""Purchasing: PO -> approve -> receive (batches + stock + ledger) -> pay. Port of legacy purchasing_functions.php.

Rules kept from legacy: receipts and payments are EVENTS with their own ids (a PO is received/paid in stages),
payment_status is derived from payments never typed, and the payment that settles the PO needs the supplier's
EFD receipt attached (legacy v7).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as acc
from app.catalog import service as catalog
from app.core.common import Conflict, DomainError, NotFound, audit, next_number
from app.core.money import ZERO, D, mul, q
from app.core.security import utcnow
from app.inventory import service as inv
from app.models.catalog import Product
from app.models.inventory import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    SupplierLedgerEntry,
    SupplierPayment,
)
from app.presets.data import PAYMENT_ACCOUNT

# Verticals register here (e.g. the controlled-substance register logs IN entries). Core never imports verticals.
POST_RECEIPT_HOOKS: list = []


@dataclass
class POLineIn:
    variant_id: int
    quantity: Decimal
    unit_price: Decimal  # per `uom_id` unit
    uom_id: int | None = None


@dataclass
class ReceiptLineIn:
    po_line_id: int
    quantity: Decimal  # in the PO line's uom
    batch_number: str | None = None
    expiry_date: date | None = None


async def create_po(
    session: AsyncSession, *, branch_id: int, supplier_id: int | None, lines: list[POLineIn],
    user_id: int | None, source: str = "MANUAL", ai_conversation_id: int | None = None, notes: str | None = None,
) -> PurchaseOrder:
    if not lines:
        raise DomainError("A purchase order needs at least one line")
    po = PurchaseOrder(
        po_number=await next_number(session, "po", "PO-"), supplier_id=supplier_id, branch_id=branch_id,
        status="DRAFT", order_date=utcnow().date(), source=source, ai_conversation_id=ai_conversation_id,
        created_by=user_id, notes=notes,
    )
    session.add(po)
    await session.flush()
    total = ZERO
    for ln in lines:
        v = await catalog.get_variant(session, ln.variant_id)
        factor = await catalog.uom_factor(session, v, ln.uom_id)
        if D(ln.quantity) <= 0:
            raise DomainError("Quantities must be positive")
        session.add(PurchaseOrderLine(po_id=po.id, variant_id=v.id, uom_id=ln.uom_id, factor=factor,
                                      quantity=q(ln.quantity), unit_price=q(ln.unit_price)))
        total += mul(ln.quantity, ln.unit_price)
    po.total_amount = total
    await audit(session, "po.create", "purchase_order", po.id, {"source": source, "total": str(total)})
    await session.flush()
    return po


async def _get_po(session: AsyncSession, po_id: int, lock: bool = False) -> PurchaseOrder:
    stmt = select(PurchaseOrder).where(PurchaseOrder.id == po_id)
    po = (await session.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if po is None:
        raise NotFound("Purchase order not found")
    return po


async def approve_po(session: AsyncSession, po_id: int, user_id: int | None) -> PurchaseOrder:
    po = await _get_po(session, po_id, lock=True)
    if po.status != "DRAFT":
        raise Conflict(f"Only a draft order can be approved (this one is {po.status})")
    terms = 0
    if po.supplier_id:
        sup = (await session.execute(select(Supplier).where(Supplier.id == po.supplier_id))).scalar_one_or_none()
        terms = sup.payment_terms_days if sup else 0
    po.status, po.approved_by = "APPROVED", user_id
    po.due_date = (po.order_date or utcnow().date()) + timedelta(days=terms)
    await audit(session, "po.approve", "purchase_order", po.id)
    await session.flush()
    return po


async def receive_goods(
    session: AsyncSession, po_id: int, lines: list[ReceiptLineIn], user_id: int | None, note: str | None = None,
) -> GoodsReceipt:
    """Book goods in: batches, RESTOCK movements and ONE ledger entry (Dr Inventory / Cr Accounts Payable)."""
    po = await _get_po(session, po_id, lock=True)
    if po.status not in {"APPROVED", "PARTIALLY_RECEIVED"}:
        raise Conflict(f"Cannot receive against a {po.status.lower()} order")
    rc = GoodsReceipt(po_id=po.id, receipt_no=await next_number(session, "receipt", "GR-"), received_by=user_id, note=note)
    session.add(rc)
    await session.flush()
    total = ZERO
    received: list[tuple[int, int | None, Decimal, Product]] = []  # (variant_id, batch_id, base_qty, product)
    for rl in lines:
        pol = (await session.execute(
            select(PurchaseOrderLine).where(PurchaseOrderLine.id == rl.po_line_id, PurchaseOrderLine.po_id == po.id).with_for_update()
        )).scalar_one_or_none()
        if pol is None:
            raise NotFound("Order line not found")
        qty = q(rl.quantity)
        if qty <= 0 or pol.received_qty + qty > pol.quantity:
            raise DomainError(f"Receiving {qty} exceeds the outstanding {pol.quantity - pol.received_qty}")
        variant = await catalog.get_variant(session, pol.variant_id)
        product = (await session.execute(select(Product).where(Product.id == variant.product_id))).scalar_one()
        if product.track_expiry and (not rl.batch_number or rl.expiry_date is None):
            raise DomainError(f'"{variant.name}" is expiry-tracked: a batch number and expiry date are required')
        unit_cost_base = q(pol.unit_price / pol.factor)
        batch_id = None
        if rl.batch_number:
            b = await inv.get_or_create_batch(
                session, branch_id=po.branch_id, variant_id=variant.id, batch_number=rl.batch_number,
                expiry_date=rl.expiry_date, unit_cost=unit_cost_base, supplier_id=po.supplier_id,
                reference_type="goods_receipt", reference_id=rc.id)
            batch_id = b.id
        await inv.record_movement(
            session, branch_id=po.branch_id, variant_id=variant.id, movement_type="RESTOCK", quantity=qty,
            uom_id=pol.uom_id, factor=pol.factor, batch_id=batch_id, unit_cost=unit_cost_base, reason_code="PO_RECEIPT",
            reference_type="goods_receipt", reference_id=rc.id, user_id=user_id, post_ledger=False)
        pol.received_qty += qty
        received.append((variant.id, batch_id, q(qty * pol.factor), product))
        value = mul(qty, pol.unit_price)
        total += value
        session.add(GoodsReceiptLine(receipt_id=rc.id, variant_id=variant.id, uom_id=pol.uom_id, batch_number=rl.batch_number,
                                     expiry_date=rl.expiry_date, quantity=qty, factor=pol.factor, unit_cost=pol.unit_price))
    rc.total_value = total
    entry, _ = await acc.post_entry(
        session, entry_date=utcnow().date(), memo=f"Goods receipt {rc.receipt_no} (PO {po.po_number})",
        source_type="goods_receipt", source_id=rc.id, created_by=user_id,
        lines=[("1200", total, ZERO, None), ("2000", ZERO, total, None)])
    rc.journal_entry_id = entry.id
    for hook in POST_RECEIPT_HOOKS:
        await hook(session, po, rc, received)
    if po.supplier_id:
        session.add(SupplierLedgerEntry(supplier_id=po.supplier_id, entry_type="PURCHASE", amount=total,
                                        reference_type="goods_receipt", reference_id=rc.id, occurred_at=utcnow()))
    open_lines = (await session.execute(
        select(func.count()).select_from(PurchaseOrderLine).where(
            PurchaseOrderLine.po_id == po.id, PurchaseOrderLine.received_qty < PurchaseOrderLine.quantity))).scalar_one()
    po.status = "PARTIALLY_RECEIVED" if open_lines else "RECEIVED"
    await audit(session, "po.receive", "purchase_order", po.id, {"receipt": rc.receipt_no, "value": str(total)})
    await session.flush()
    return rc


async def outstanding(session: AsyncSession, po_id: int) -> Decimal:
    received = (await session.execute(select(func.coalesce(func.sum(GoodsReceipt.total_value), 0)).where(GoodsReceipt.po_id == po_id))).scalar_one()
    paid = (await session.execute(select(func.coalesce(func.sum(SupplierPayment.amount), 0)).where(SupplierPayment.po_id == po_id))).scalar_one()
    return q(D(received) - D(paid))


async def record_payment(
    session: AsyncSession, po_id: int, *, amount: Decimal, paid_from: str = "CASH", payment_date: date | None = None,
    reference: str | None = None, efd_receipt_key: str | None = None, user_id: int | None = None,
) -> SupplierPayment:
    """Dr Accounts Payable / Cr cash|mobile|bank. The payment that clears the balance requires the EFD receipt."""
    po = await _get_po(session, po_id, lock=True)
    amount = q(amount)
    owed = await outstanding(session, po_id)
    if amount <= 0 or amount > owed:
        raise DomainError(f"Payment must be between 0 and the outstanding balance ({owed})")
    if amount == owed and not efd_receipt_key:
        raise DomainError("The supplier's EFD receipt must be attached to the payment that settles this order")
    pay = SupplierPayment(po_id=po.id, payment_no=await next_number(session, "supplier_payment", "SP-"), amount=amount,
                          paid_from_account_code=PAYMENT_ACCOUNT[paid_from], payment_date=payment_date or utcnow().date(),
                          reference=reference, efd_receipt_key=efd_receipt_key, paid_by=user_id)
    session.add(pay)
    await session.flush()
    entry, _ = await acc.post_entry(
        session, entry_date=pay.payment_date, memo=f"Supplier payment {pay.payment_no}", source_type="supplier_payment",
        source_id=pay.id, created_by=user_id,
        lines=[("2000", amount, ZERO, None), (pay.paid_from_account_code, ZERO, amount, None)])
    pay.journal_entry_id = entry.id
    if po.supplier_id:
        session.add(SupplierLedgerEntry(supplier_id=po.supplier_id, entry_type="PAYMENT", amount=-amount,
                                        reference_type="supplier_payment", reference_id=pay.id, occurred_at=utcnow()))
    remaining = owed - amount
    all_received = po.status == "RECEIVED"
    po.payment_status = "PAID" if remaining == 0 and all_received else ("PARTIAL" if remaining < po.total_amount else "UNPAID")
    await audit(session, "po.pay", "purchase_order", po.id, {"amount": str(amount)})
    await session.flush()
    return pay
