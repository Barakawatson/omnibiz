"""Sales: the idempotent offline-sync checkout, void and refund. Port of legacy posCheckout()/posVoidSale()
with the MIGRATION_MAP fixes: idempotency (A2), Decimal math (A1), expired batches skipped (A3),
per-line tax classes (A7), multi-branch stock (A5).

Core never imports verticals: they register PRE_SALE_VALIDATORS / POST_SALE_HOOKS (CLAUDE.md section 7).
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounting import service as acc
from app.catalog import service as catalog
from app.core.common import DomainError, NotFound, audit
from app.core.money import ZERO, D, allocate, exclusive_tax, inclusive_tax, mul, q
from app.core.security import utcnow
from app.core.tenancy import TenantContext, require_context
from app.inventory import service as inv
from app.models.accounting import JournalEntry
from app.models.catalog import Product, ProductVariant, TaxClass
from app.models.inventory import StockLevel
from app.models.platform import Tenant
from app.models.sales import (
    Customer,
    CustomerAccount,
    CustomerLedgerEntry,
    Refund,
    RefundLine,
    Sale,
    SaleLine,
    SaleLineBatch,
    SaleLineModifier,
    SalePayment,
)
from app.presets.data import PAYMENT_ACCOUNT
from app.sales.schemas import LinePayload, RefundRequest, SalePayload, SaleResult


class SaleRejected(DomainError):
    code = "sale_rejected"


@dataclass
class LineWork:
    payload: LinePayload
    line_no: int
    variant: ProductVariant
    product: Product
    factor: Decimal
    base_qty: Decimal
    unit_price: Decimal = ZERO
    gross: Decimal = ZERO  # before discounts
    net: Decimal = ZERO  # after line + order discount, before exclusive tax
    tax: Decimal = ZERO
    total: Decimal = ZERO
    tax_rate: Decimal = ZERO
    tax_class_id: int | None = None
    cost: Decimal = ZERO  # total cost of goods for the line
    allocations: list[inv.Allocation] = field(default_factory=list)
    unbatched_qty: Decimal = ZERO
    sale_line: SaleLine | None = None


Validator = Callable[[AsyncSession, TenantContext, list[LineWork]], Awaitable[None]]
Hook = Callable[[AsyncSession, TenantContext, Sale, list[LineWork]], Awaitable[None]]
PRE_SALE_VALIDATORS: list[Validator] = []
POST_SALE_HOOKS: list[Hook] = []


def _dominant_department(works: list[LineWork]) -> str | None:
    totals: dict[str | None, Decimal] = {}
    for w in works:
        totals[w.product.department_key] = totals.get(w.product.department_key, ZERO) + w.total
    return max(totals, key=lambda k: totals[k]) if totals else None


async def _existing(session: AsyncSession, payload: SalePayload, lock: bool = False) -> Sale | None:
    """lock=False for the first look: a locking read of a key that does not exist yet takes GAP locks, and several
    concurrent uploads of the same sale then deadlock on their inserts. lock=True is used only AFTER a duplicate-key
    error, when the row exists: a locking read sees the latest committed row even under REPEATABLE READ."""
    stmt = select(Sale).where(Sale.client_receipt_id == payload.client_receipt_id)
    return (await session.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()


async def process_sale(session: AsyncSession, payload: SalePayload) -> SaleResult:
    """Process ONE offline sale inside the caller's transaction. Never raises DomainError: returns a result."""
    ctx = require_context()
    if ctx.branch_id is None:
        return SaleResult(client_receipt_id=payload.client_receipt_id, status="REJECTED", error="No branch in token")
    existing = await _existing(session, payload)
    if existing is not None:
        return SaleResult(client_receipt_id=payload.client_receipt_id, status="DUPLICATE", sale_id=existing.id,
                          flags=existing.sync_flags or [], server_total=existing.total)
    try:
        async with session.begin_nested():
            return await _create_sale(session, ctx, payload)
    except IntegrityError as exc:
        # Lost the race against another upload of the same sale, or a receipt-number clash.
        dup = await _existing(session, payload, lock=True)
        if dup is not None:
            return SaleResult(client_receipt_id=payload.client_receipt_id, status="DUPLICATE", sale_id=dup.id,
                              flags=dup.sync_flags or [], server_total=dup.total)
        return SaleResult(client_receipt_id=payload.client_receipt_id, status="REJECTED",
                          error=f"Receipt number conflict: {exc.orig}")
    except DomainError as exc:
        return SaleResult(client_receipt_id=payload.client_receipt_id, status="REJECTED", error=exc.message)


async def _create_sale(session: AsyncSession, ctx: TenantContext, p: SalePayload) -> SaleResult:
    flags: list[str] = []
    tenant = await session.get(Tenant, ctx.tenant_id)
    assert tenant is not None
    sale_day: date = p.client_created_at.date()

    # 1. claim the idempotency key first: a concurrent duplicate blocks here, then fails with IntegrityError
    sale = Sale(
        branch_id=ctx.branch_id, device_id=ctx.device_id, shift_id=p.shift_id, client_receipt_id=p.client_receipt_id,
        receipt_number=p.receipt_number, order_type=p.order_type, table_id=p.table_id, customer_id=p.customer_id,
        cashier_id=ctx.user_id, price_list_id=p.price_list_id, note=p.note, client_created_at=p.client_created_at,
        synced_at=utcnow(), status="COMPLETED",
    )
    session.add(sale)
    await session.flush()

    # 2. lock variants in id order (consistent lock order => no deadlocks between concurrent sales)
    works: list[LineWork] = []
    for i, lp in enumerate(p.lines, start=1):
        variant = await catalog.get_variant(session, lp.variant_id)
        product = await catalog.get_product(session, variant.product_id)
        if variant.deleted_at is not None or not variant.is_enabled or product.usage == "INTERNAL":
            raise SaleRejected(f'"{variant.name or variant.sku}" is not available for sale')
        factor = await catalog.uom_factor(session, variant, lp.uom_id)
        works.append(LineWork(lp, i, variant, product, factor, q(lp.quantity * factor)))
    for vid in sorted({w.variant.id for w in works}):
        await inv.lock_variant(session, vid)

    for validator in PRE_SALE_VALIDATORS:
        await validator(session, ctx, works)

    # 3. prices, tax
    tax_classes: dict[int, TaxClass] = {}
    customer: Customer | None = None
    if p.customer_id:
        customer = (await session.execute(select(Customer).where(Customer.id == p.customer_id))).scalar_one_or_none()
        if customer is None:
            raise SaleRejected("Customer not found")
        sale.customer_name, sale.customer_phone = customer.name, customer.phone_e164
        sale.customer_tin, sale.customer_address, sale.customer_email = customer.tin, customer.address, customer.email
    price_list_id = p.price_list_id or (customer.price_list_id if customer else None)
    sale.price_list_id = price_list_id

    for w in works:
        lp = w.payload
        server_price = await catalog.resolve_price(session, w.variant, lp.uom_id, lp.quantity, price_list_id)
        w.unit_price = q(lp.unit_price) if lp.unit_price is not None else server_price
        if lp.unit_price is not None and q(lp.unit_price) != q(server_price) and "PRICE_DRIFT" not in flags:
            flags.append("PRICE_DRIFT")  # client's charged amount stands (D5); a human reviews the drift
        mod_total = sum((q(m.price_delta) * m.qty for m in lp.modifiers), ZERO)
        w.gross = mul(w.unit_price + mod_total, lp.quantity)
        w.net = max(w.gross - q(lp.line_discount), ZERO)

    order_discount = min(q(p.order_discount), sum((w.net for w in works), ZERO))
    for w, share in zip(works, allocate(order_discount, [w.net for w in works]), strict=True):
        w.net = max(w.net - share, ZERO)
        tcid = w.product.tax_class_id
        w.tax_class_id = tcid
        if tcid is not None:
            tc = tax_classes.get(tcid) or (await session.execute(select(TaxClass).where(TaxClass.id == tcid))).scalar_one()
            tax_classes[tcid] = tc
            w.tax_rate = tc.rate
            if tc.is_inclusive:
                w.tax, w.total = inclusive_tax(w.net, tc.rate), w.net
            else:
                w.tax = exclusive_tax(w.net, tc.rate)
                w.total = w.net + w.tax
        else:
            w.total = w.net

    subtotal = sum((w.gross for w in works), ZERO)
    total = sum((w.total for w in works), ZERO)
    tax_total = sum((w.tax for w in works), ZERO)
    if p.claimed_total is not None and q(p.claimed_total) != total and "PRICE_DRIFT" not in flags:
        flags.append("TOTAL_MISMATCH")

    # 4. tenders (legacy rules: electronic may not exceed the total; change only ever comes out of the drawer)
    cash = sum((q(x.amount) for x in p.payments if x.method == "CASH"), ZERO)
    non_cash = sum((q(x.amount) for x in p.payments if x.method != "CASH"), ZERO)
    paid = cash + non_cash
    if non_cash > total:
        raise SaleRejected(f"Electronic payment ({non_cash}) is more than the total ({total})")
    if paid < total:
        raise SaleRejected(f"Short by {total - paid}: total {total}, tendered {paid}")
    change = paid - total
    if change > cash:
        raise SaleRejected("Change cannot exceed the cash tendered")
    on_account = sum((q(x.amount) for x in p.payments if x.method == "ON_ACCOUNT"), ZERO)
    acct: CustomerAccount | None = None
    if on_account > 0:
        if customer is None:
            raise SaleRejected("An on-account payment needs a customer")
        acct = (
            await session.execute(select(CustomerAccount).where(CustomerAccount.customer_id == customer.id).with_for_update())
        ).scalar_one_or_none()
        if acct is None or acct.status != "ACTIVE":
            raise SaleRejected("Customer has no active credit account")
        owed = (await session.execute(
            select(CustomerLedgerEntry.amount).where(CustomerLedgerEntry.account_id == acct.id)
        )).scalars().all()
        if sum((D(x) for x in owed), ZERO) + on_account > acct.credit_limit:
            flags.append("CREDIT_LIMIT_EXCEEDED")  # manager PIN was taken at the till; accepted, flagged
    if any(x.status == "PENDING" for x in p.payments):
        flags.append("MOBILE_MONEY_UNVERIFIED")

    # 5. stock: FEFO across unexpired batches, remainder from unbatched stock, then (flagged) negative
    method = (tenant.costing_method or "WEIGHTED_AVERAGE")
    for w in works:
        lp = w.payload
        remaining = w.base_qty
        if lp.batch_override is not None:
            ob = await _validate_override(session, ctx.branch_id, w.variant.id, lp.batch_override.batch_id, remaining, sale_day)
            w.allocations.append(inv.Allocation(ob.id, remaining, ob.unit_cost))
            remaining = ZERO
        else:
            allocs, remaining = await inv.allocate_fefo(session, ctx.branch_id, w.variant.id, remaining, sale_day)
            w.allocations.extend(allocs)
        w.unbatched_qty = remaining
        cost = ZERO
        for a in w.allocations:
            unit = a.unit_cost if method == "BATCH_ACTUAL" and a.unit_cost > 0 else w.variant.average_cost
            cost += mul(a.qty, unit)
        if w.unbatched_qty > 0:
            cost += mul(w.unbatched_qty, w.variant.average_cost)
        w.cost = cost

    # 6. persist lines + movements
    for w in works:
        lp = w.payload
        sl = SaleLine(
            sale_id=sale.id, line_no=w.line_no, variant_id=w.variant.id, name_snapshot=w.variant.name or w.product.name,
            barcode=w.variant.barcode, department_key=w.product.department_key, uom_id=lp.uom_id,
            unit_conversion_factor=w.factor, quantity=q(lp.quantity), base_quantity=w.base_qty, unit_price=w.unit_price,
            unit_cost=q(w.cost / lp.quantity), line_discount=q(lp.line_discount),
            tax_class_id=w.tax_class_id, tax_rate=w.tax_rate, tax_amount=w.tax, line_total=w.total, seat_no=lp.seat_no,
            course_no=lp.course_no, staff_id=lp.staff_id, prescription_id=lp.prescription_id,
        )
        session.add(sl)
        await session.flush()
        w.sale_line = sl
        for m in lp.modifiers:
            session.add(SaleLineModifier(sale_line_id=sl.id, option_id=m.option_id, name_snapshot=m.name,
                                         price_delta=q(m.price_delta), qty=m.qty))
        for a in w.allocations:
            unit = a.unit_cost if method == "BATCH_ACTUAL" and a.unit_cost > 0 else w.variant.average_cost
            await inv.record_movement(
                session, branch_id=ctx.branch_id, variant_id=w.variant.id, movement_type="SALE", quantity=-a.qty,
                batch_id=a.batch_id, unit_cost=unit, reference_type="sale", reference_id=sale.id,
                client_uuid=None, user_id=ctx.user_id, occurred_at=p.client_created_at, post_ledger=False,
            )
            session.add(SaleLineBatch(sale_line_id=sl.id, batch_id=a.batch_id, base_qty=a.qty, unit_cost=a.unit_cost,
                                      override_reason=lp.batch_override.reason if lp.batch_override else None))
        if w.unbatched_qty > 0:
            await inv.record_movement(
                session, branch_id=ctx.branch_id, variant_id=w.variant.id, movement_type="SALE",
                quantity=-w.unbatched_qty, batch_id=None, unit_cost=w.variant.average_cost, reference_type="sale",
                reference_id=sale.id, user_id=ctx.user_id, occurred_at=p.client_created_at, allow_negative=True,
                post_ledger=False,
            )
            lvl = (await session.execute(select(StockLevel).where(
                StockLevel.branch_id == ctx.branch_id, StockLevel.variant_id == w.variant.id, StockLevel.batch_id == 0
            ))).scalar_one()
            if lvl.on_hand < 0 and "NEGATIVE_STOCK" not in flags:
                if tenant.negative_stock_policy == "QUARANTINE":
                    raise SaleRejected(f'Not enough stock for "{w.variant.name}" (tenant policy: quarantine)')
                flags.append("NEGATIVE_STOCK")  # goods already left; accept and raise a count task (D4)
            if w.product.track_expiry and "EXPIRED_OR_MISSING_BATCH" not in flags:
                flags.append("EXPIRED_OR_MISSING_BATCH")

    total_cost = sum((w.cost for w in works), ZERO)

    # 7. header totals + payments
    sale.subtotal, sale.discount_total = subtotal, subtotal - sum((w.net for w in works), ZERO)
    sale.tax_total, sale.total, sale.total_cost = tax_total, total, total_cost
    sale.gross_profit = total - tax_total - total_cost
    sale.amount_paid, sale.change_due = paid, change
    sale.department_key = _dominant_department(works)
    methods = {x.method for x in p.payments}
    sale.payment_method = next(iter(methods)) if len(methods) == 1 else "SPLIT"
    sale.sync_flags = flags or None
    sale.source = "POS_SYNC"
    for x in p.payments:
        session.add(SalePayment(sale_id=sale.id, method=x.method, provider=x.provider, amount=q(x.amount),
                                reference=x.reference, status=x.status, client_uuid=x.client_uuid))
    if acct is not None and on_account > 0:
        session.add(CustomerLedgerEntry(account_id=acct.id, entry_type="CHARGE", amount=on_account, sale_id=sale.id,
                                        occurred_at=p.client_created_at))
    await session.flush()

    # 8. the books, in the same transaction: if this fails the sale does not happen (legacy invariant)
    lines: list[acc.Line] = []
    change_left = change
    for x in p.payments:
        amt = q(x.amount)
        if x.method == "CASH" and change_left > 0:
            d = min(amt, change_left)
            amt, change_left = amt - d, change_left - d
        if amt > 0:
            lines.append((PAYMENT_ACCOUNT[x.method], amt, ZERO, None))
    lines.append(("4000", ZERO, total - tax_total, None))
    if tax_total > 0:
        lines.append(("2100", ZERO, tax_total, None))
    if total_cost > 0:
        lines.append(("5000", total_cost, ZERO, None))
        lines.append(("1200", ZERO, total_cost, None))
    await acc.post_entry(
        session, entry_date=sale_day, memo=f"POS sale {sale.receipt_number}", source_type="sale", source_id=sale.id,
        lines=lines, department_key=sale.department_key, created_by=ctx.user_id,
    )
    for hook in POST_SALE_HOOKS:
        await hook(session, ctx, sale, works)
    await audit(session, "sale.create", "sale", sale.id, {"receipt": sale.receipt_number, "total": str(total), "flags": flags})
    return SaleResult(client_receipt_id=p.client_receipt_id, status="CREATED", sale_id=sale.id, flags=flags,
                      server_total=total)


async def _validate_override(session: AsyncSession, branch_id: int, variant_id: int, batch_id: int, qty: Decimal,
                             on_date: date):
    from app.models.inventory import InventoryBatch

    b = (await session.execute(select(InventoryBatch).where(InventoryBatch.id == batch_id).with_for_update())).scalar_one_or_none()
    if b is None or b.variant_id != variant_id or b.branch_id != branch_id:
        raise SaleRejected("FEFO override batch does not belong to this product/branch")
    if b.status != "ACTIVE" or (b.expiry_date is not None and b.expiry_date < on_date):
        raise SaleRejected("FEFO override batch is expired or inactive")
    lvl = (await session.execute(select(StockLevel).where(
        StockLevel.branch_id == branch_id, StockLevel.variant_id == variant_id, StockLevel.batch_id == batch_id
    ))).scalar_one_or_none()
    if lvl is None or lvl.on_hand < qty:
        raise SaleRejected("FEFO override batch does not have enough stock")
    return b


async def sync_batch(maker: async_sessionmaker[AsyncSession], payloads: list[SalePayload]) -> list[SaleResult]:
    """One DB transaction PER sale, committed immediately: a slow or failing sale never blocks the others,
    and a concurrent duplicate waits only for that one sale to commit. Deadlocks (MySQL 1213) and lock-wait
    timeouts (1205) are retried with a fresh transaction: the sale is idempotent, so retrying is always safe."""
    results: list[SaleResult] = []
    for p in payloads:
        for attempt in range(4):
            async with maker() as session:
                try:
                    res = await process_sale(session, p)
                    if res.status == "CREATED":
                        await session.commit()
                    else:
                        await session.rollback()
                    break
                except OperationalError as exc:
                    await session.rollback()
                    errno = exc.orig.args[0] if exc.orig is not None and exc.orig.args else 0
                    if errno in (1213, 1205) and attempt < 3:
                        await asyncio.sleep(0.05 * (attempt + 1))
                        continue
                    raise
                except BaseException:
                    await session.rollback()
                    raise
        results.append(res)
    return results


async def void_sale(session: AsyncSession, sale_id: int, reason: str, user_id: int | None) -> Sale:
    """Return stock to the exact batches the sale consumed, reverse the ledger entry, flag the sale. Idempotent."""
    sale = (await session.execute(select(Sale).where(Sale.id == sale_id).with_for_update())).scalar_one_or_none()
    if sale is None:
        raise NotFound("Sale not found")
    if sale.status == "VOIDED":
        return sale
    if sale.status != "COMPLETED":
        raise DomainError(f"A {sale.status.lower()} sale cannot be voided")
    lines = (await session.execute(select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.line_no))).scalars().all()
    for sl in lines:
        await inv.lock_variant(session, sl.variant_id)
        batches = (await session.execute(select(SaleLineBatch).where(SaleLineBatch.sale_line_id == sl.id))).scalars().all()
        restored = ZERO
        for b in batches:
            await inv.record_movement(
                session, branch_id=sale.branch_id, variant_id=sl.variant_id, movement_type="VOID", quantity=b.base_qty,
                batch_id=b.batch_id, unit_cost=b.unit_cost, reference_type="sale_void", reference_id=sale.id,
                user_id=user_id, post_ledger=False, reason_code="SALE_VOID",
            )
            restored += b.base_qty
        rest = sl.base_quantity - restored
        if rest > 0:
            await inv.record_movement(
                session, branch_id=sale.branch_id, variant_id=sl.variant_id, movement_type="VOID", quantity=rest,
                unit_cost=sl.unit_cost / sl.unit_conversion_factor if sl.unit_conversion_factor else None,
                reference_type="sale_void", reference_id=sale.id, user_id=user_id, post_ledger=False,
                reason_code="SALE_VOID", allow_negative=True,
            )
    entry = (await session.execute(select(JournalEntry).where(
        JournalEntry.source_type == "sale", JournalEntry.source_id == sale.id))).scalar_one_or_none()
    if entry is not None:
        await acc.reverse_entry(session, entry.id, reason=reason, created_by=user_id)
    pending = (await session.execute(select(CustomerLedgerEntry).where(
        CustomerLedgerEntry.sale_id == sale.id, CustomerLedgerEntry.entry_type == "CHARGE"))).scalars().all()
    for ch in pending:
        session.add(CustomerLedgerEntry(account_id=ch.account_id, entry_type="ADJUSTMENT", amount=-ch.amount,
                                        sale_id=sale.id, payment_ref=f"void:{sale.receipt_number}", occurred_at=utcnow()))
    sale.status, sale.void_reason, sale.voided_by, sale.voided_at = "VOIDED", reason, user_id, utcnow()
    await audit(session, "sale.void", "sale", sale.id, {"reason": reason})
    await session.flush()
    return sale


async def refund_sale(session: AsyncSession, sale_id: int, req: RefundRequest, user_id: int | None) -> Refund:
    """Partial/full refund of whole lines or quantities. Stock returns to the sale's batches (REFUND movements);
    ledger: Dr Sales Returns (net) + Dr Taxes Payable + Dr Inventory, Cr refund account + Cr COGS."""
    sale = (await session.execute(select(Sale).where(Sale.id == sale_id).with_for_update())).scalar_one_or_none()
    if sale is None:
        raise NotFound("Sale not found")
    if sale.status not in {"COMPLETED", "PARTIALLY_REFUNDED"}:
        raise DomainError(f"A {sale.status.lower()} sale cannot be refunded")
    rf = Refund(sale_id=sale.id, reason=req.reason, created_by=user_id, client_uuid=req.client_uuid)
    session.add(rf)
    await session.flush()
    gross_net = tax_back = cost_back = ZERO
    for rl in req.lines:
        sl = (await session.execute(select(SaleLine).where(SaleLine.id == rl.sale_line_id, SaleLine.sale_id == sale.id))).scalar_one_or_none()
        if sl is None:
            raise NotFound("Sale line not found on this sale")
        already = sum((D(x) for x in (await session.execute(
            select(RefundLine.base_qty).where(RefundLine.sale_line_id == sl.id))).scalars()), ZERO)
        base_qty = q(rl.quantity * sl.unit_conversion_factor)
        if already + base_qty > sl.base_quantity:
            raise DomainError("Refund quantity exceeds what was sold")
        ratio = base_qty / sl.base_quantity
        amount = q(sl.line_total * ratio)
        tax = q(sl.tax_amount * ratio)
        # exclusive-tax lines: line_total includes tax; inclusive: line_total is gross incl. tax. Either way net = amount - tax.
        gross_net += amount - tax
        tax_back += tax
        await inv.lock_variant(session, sl.variant_id)
        left = base_qty
        batches = (await session.execute(select(SaleLineBatch).where(SaleLineBatch.sale_line_id == sl.id).order_by(SaleLineBatch.id))).scalars().all()
        for b in batches:
            if left <= 0:
                break
            take = min(left, b.base_qty)
            await inv.record_movement(
                session, branch_id=sale.branch_id, variant_id=sl.variant_id, movement_type="REFUND", quantity=take,
                batch_id=b.batch_id, unit_cost=b.unit_cost, reference_type="refund", reference_id=rf.id,
                user_id=user_id, post_ledger=False, reason_code="CUSTOMER_REFUND",
            )
            cost_back += mul(take, b.unit_cost)
            left -= take
        if left > 0:
            v = await catalog.get_variant(session, sl.variant_id)
            await inv.record_movement(
                session, branch_id=sale.branch_id, variant_id=sl.variant_id, movement_type="REFUND", quantity=left,
                unit_cost=v.average_cost, reference_type="refund", reference_id=rf.id, user_id=user_id,
                post_ledger=False, reason_code="CUSTOMER_REFUND",
            )
            cost_back += mul(left, v.average_cost)
        session.add(RefundLine(refund_id=rf.id, sale_line_id=sl.id, base_qty=base_qty, amount=amount))
    total_back = gross_net + tax_back
    rf.total = total_back
    lines: list[acc.Line] = [("4100", gross_net, ZERO, None)]
    if tax_back > 0:
        lines.append(("2100", tax_back, ZERO, None))
    lines.append((PAYMENT_ACCOUNT[req.refund_method], ZERO, total_back, None))
    if cost_back > 0:
        lines.append(("1200", cost_back, ZERO, None))
        lines.append(("5000", ZERO, cost_back, None))
    await acc.post_entry(session, entry_date=utcnow().date(), memo=f"Refund of {sale.receipt_number}",
                         source_type="refund", source_id=rf.id, lines=lines, created_by=user_id)
    sold = (await session.execute(select(SaleLine.base_quantity).where(SaleLine.sale_id == sale.id))).scalars().all()
    refunded = (await session.execute(
        select(RefundLine.base_qty).join(Refund, Refund.id == RefundLine.refund_id).where(Refund.sale_id == sale.id))).scalars().all()
    sale.status = "REFUNDED" if sum(map(D, refunded), ZERO) >= sum(map(D, sold), ZERO) else "PARTIALLY_REFUNDED"
    await audit(session, "sale.refund", "sale", sale.id, {"total": str(total_back), "reason": req.reason})
    await session.flush()
    return rf
