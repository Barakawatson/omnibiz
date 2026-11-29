"""The heart of the platform: offline sales arriving idempotently, stock + books moving together."""
import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.accounting import service as acc
from app.catalog import service as catalog
from app.core.money import ZERO
from app.inventory import service as inv
from app.models.accounting import JournalEntry
from app.models.catalog import ProductUom, UnitOfMeasure
from app.models.inventory import InventoryMovement
from app.models.sales import CustomerAccount, Sale, SaleLine
from app.sales import service as sales
from app.sales.schemas import LinePayload, PaymentPayload, RefundLinePayload, RefundRequest, SalePayload

D = Decimal
NOW = datetime(2026, 11, 20, 10, 0, 0)


async def make_item(maker, shop, *, name="Sugar 1kg", price="1000", cost="600", stock="100", batches=None, **kw):  # type: ignore[no-untyped-def]
    """Create a product and receive stock. `batches` = [(batch_no, expiry|None, qty, cost)]."""
    async with maker() as s:
        pcs = (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Pieces"))).scalar_one()
        v = await catalog.create_product(s, name=name, price=D(price), cost=D(cost), sku=name[:8] + uuid.uuid4().hex[:4],
                                         base_uom_id=pcs.id, **kw)
        if batches:
            for bno, exp, qty, bcost in batches:
                b = await inv.get_or_create_batch(s, branch_id=shop.branch_id, variant_id=v.id, batch_number=bno,
                                                  expiry_date=exp, unit_cost=D(bcost))
                await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK",
                                          quantity=D(qty), batch_id=b.id, unit_cost=D(bcost), reference_type="test")
        elif D(stock) > 0:
            await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK",
                                      quantity=D(stock), unit_cost=D(cost), reference_type="test")
        await s.commit()
        return v.id


def sale_payload(variant_id, qty="1", price=None, pay="1000", method="CASH", **kw):  # type: ignore[no-untyped-def]
    return SalePayload(
        client_receipt_id=kw.pop("rid", uuid.uuid4()), receipt_number=kw.pop("rno", "R-" + uuid.uuid4().hex[:8]),
        client_created_at=kw.pop("at", NOW),
        lines=[LinePayload(variant_id=variant_id, quantity=D(qty), unit_price=D(price) if price else None,
                           **kw.pop("line", {}))],
        payments=[PaymentPayload(method=method, amount=D(pay))], **kw,
    )


async def sync(maker, *payloads):  # type: ignore[no-untyped-def]
    return await sales.sync_batch(maker, list(payloads))


async def state(maker):  # type: ignore[no-untyped-def]
    async with maker() as s:
        tb = await acc.trial_balance(s)
        bal = await acc.balances_by_code(s)
        val = await inv.inventory_valuation(s)
    return tb, bal, val


@pytest.mark.asyncio
async def test_checkout_moves_stock_and_books_together(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    (res,) = await sync(maker, sale_payload(vid, qty="2", pay="2500"))
    assert res.status == "CREATED" and res.server_total == D("2000.0000") and not res.flags

    async with maker() as s:
        sale = (await s.execute(select(Sale).where(Sale.id == res.sale_id))).scalar_one()
        assert (sale.total, sale.amount_paid, sale.change_due) == (D("2000"), D("2500"), D("500"))
        assert sale.tax_total == D("305.0847")  # 18% inclusive: 2000 - 2000/1.18
        assert sale.total_cost == D("1200") and sale.gross_profit == D("2000") - D("305.0847") - D("1200")
        assert await inv.on_hand(s, vid, shop.branch_id) == D("98")
    tb, bal, val = await state(maker)
    assert tb["difference"] == ZERO
    assert bal["1000"] == D("2000")  # cash in drawer is net of the 500 change given
    assert bal["4000"] == D("2000") - D("305.0847") and bal["2100"] == D("305.0847")
    assert bal["5000"] == D("1200")


@pytest.mark.asyncio
async def test_inventory_asset_account_equals_stock_valuation(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """The legacy health check (CLAUDE.md section 5): account 1200 == sum(on_hand * average_cost)."""
    shop = await make_shop()
    shop.activate()
    a = await make_item(maker, shop, name="A", cost="600", stock="50")
    b = await make_item(maker, shop, name="B", cost="250.5", stock="10")
    await sync(maker, sale_payload(a, qty="7", pay="7000"), sale_payload(b, qty="3", price="400", pay="1200"))
    _, bal, val = await state(maker)
    assert bal["1200"] == val == D("43") * D("600") + D("7") * D("250.5")


@pytest.mark.asyncio
async def test_same_sale_uploaded_three_times_creates_one_sale(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    p = sale_payload(vid, qty="3", pay="3000")
    r1, r2, r3 = [(await sync(maker, p))[0] for _ in range(3)]
    assert (r1.status, r2.status, r3.status) == ("CREATED", "DUPLICATE", "DUPLICATE")
    assert r1.sale_id == r2.sale_id == r3.sale_id
    async with maker() as s:
        assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 1
        assert await inv.on_hand(s, vid, shop.branch_id) == D("97")  # decremented ONCE
        assert (await s.execute(select(func.count()).select_from(JournalEntry).where(JournalEntry.source_type == "sale"))).scalar_one() == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_uploads_exactly_one_wins(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """Two devices/retries upload the same sale at the same instant: the unique key picks one winner.
    5 different sales x 8 simultaneous uploads each, all interleaved (regression: gap-lock deadlocks)."""
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop, stock="1000")
    payloads = [sale_payload(vid, qty="1", pay="1000") for _ in range(5)]
    results = await asyncio.gather(*[sync(maker, p) for p in payloads for _ in range(8)])
    for i in range(5):
        statuses = sorted(r[0].status for r in results[i * 8:(i + 1) * 8])
        assert statuses == ["CREATED"] + ["DUPLICATE"] * 7, statuses
    async with maker() as s:
        assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 5
        assert await inv.on_hand(s, vid, shop.branch_id) == D("995")
        assert (await s.execute(select(func.count()).select_from(JournalEntry).where(JournalEntry.source_type == "sale"))).scalar_one() == 5
    tb, _, val = await state(maker)
    assert tb["difference"] == ZERO


@pytest.mark.asyncio
async def test_oversell_is_accepted_and_flagged_not_dropped(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop, stock="2")
    (res,) = await sync(maker, sale_payload(vid, qty="5", pay="5000"))
    assert res.status == "CREATED" and "NEGATIVE_STOCK" in res.flags
    async with maker() as s:
        assert await inv.on_hand(s, vid, shop.branch_id) == D("-3")


@pytest.mark.asyncio
async def test_quarantine_policy_rejects_oversell_with_a_reason(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    from app.models.platform import Tenant

    shop = await make_shop()
    shop.activate()
    async with maker() as s:
        t = await s.get(Tenant, shop.tenant_id)
        t.negative_stock_policy = "QUARANTINE"
        await s.commit()
    vid = await make_item(maker, shop, stock="1")
    (res,) = await sync(maker, sale_payload(vid, qty="3", pay="3000"))
    assert res.status == "REJECTED" and "quarantine" in res.error
    async with maker() as s:
        assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 0
        assert await inv.on_hand(s, vid, shop.branch_id) == D("1")  # nothing half-applied


@pytest.mark.asyncio
async def test_price_drift_flags_but_the_charged_price_stands(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop, price="1000")
    (res,) = await sync(maker, sale_payload(vid, qty="1", price="800", pay="800"))  # till had an old price
    assert res.status == "CREATED" and "PRICE_DRIFT" in res.flags and res.server_total == D("800.0000")


@pytest.mark.asyncio
async def test_underpaid_and_overtendered_electronic_sales_are_rejected_cleanly(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    (short,) = await sync(maker, sale_payload(vid, qty="2", pay="1999"))
    (over,) = await sync(maker, sale_payload(vid, qty="1", pay="1500", method="MOBILE_MONEY"))
    assert short.status == "REJECTED" and "Short by" in short.error
    assert over.status == "REJECTED" and "Electronic" in over.error
    async with maker() as s:
        assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 0
        assert await inv.on_hand(s, vid, shop.branch_id) == D("100")
    tb, bal, _ = await state(maker)
    assert tb["difference"] == ZERO and bal["4000"] == ZERO and bal["1000"] == ZERO  # only the stock receipt is booked


@pytest.mark.asyncio
async def test_split_tender_posts_each_account(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    p = sale_payload(vid, qty="3", pay="1000")
    p.payments.append(PaymentPayload(method="MOBILE_MONEY", amount=D("2000"), provider="MPESA_TZ", reference="QJK12ABC"))
    (res,) = await sync(maker, p)
    assert res.status == "CREATED"
    _, bal, _ = await state(maker)
    assert bal["1000"] == D("1000") and bal["1010"] == D("2000")
    async with maker() as s:
        assert (await s.execute(select(Sale.payment_method))).scalar_one() == "SPLIT"


@pytest.mark.asyncio
async def test_fefo_sells_earliest_unexpired_batch_and_skips_expired(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """Legacy bug A3: an expired batch must never be picked, and must not block the good batches."""
    shop = await make_shop("PHARMACY")
    shop.activate()
    today = NOW.date()
    vid = await make_item(maker, shop, name="Amoxicillin", track_expiry=True, batches=[
        ("OLD-EXPIRED", today - timedelta(days=10), "50", "100"),
        ("SOON", today + timedelta(days=20), "10", "110"),
        ("LATER", today + timedelta(days=200), "40", "120"),
    ])
    (res,) = await sync(maker, sale_payload(vid, qty="15", pay="15000"))
    assert res.status == "CREATED" and not res.flags
    async with maker() as s:
        levels = {b.batch_number: lvl for b, lvl in [(b, None) for b in []]}
        rows = (await s.execute(select(InventoryMovement.batch_id, InventoryMovement.base_quantity)
                                .where(InventoryMovement.movement_type == "SALE").order_by(InventoryMovement.id))).all()
        from app.models.inventory import InventoryBatch
        names = {b.id: b.batch_number for b in (await s.execute(select(InventoryBatch))).scalars()}
        assert [(names[b], q) for b, q in rows] == [("SOON", D("-10")), ("LATER", D("-5"))]
        assert await inv.sellable_quantity(s, shop.branch_id, vid, today) == D("35")  # expired 50 not sellable
        _ = levels


@pytest.mark.asyncio
async def test_costing_weighted_average_vs_batch_actual(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    from app.models.platform import Tenant

    shop = await make_shop("PHARMACY")
    shop.activate()
    today = NOW.date()
    vid = await make_item(maker, shop, name="Paracetamol", track_expiry=True, batches=[
        ("B1", today + timedelta(days=30), "10", "100"), ("B2", today + timedelta(days=90), "10", "200")])
    (r1,) = await sync(maker, sale_payload(vid, qty="5", pay="5000"))  # FEFO takes B1 (cost 100) -> avg cost is 150
    async with maker() as s:
        assert (await s.execute(select(Sale.total_cost).where(Sale.id == r1.sale_id))).scalar_one() == D("750")  # 5 x avg 150
        t = await s.get(Tenant, shop.tenant_id)
        t.costing_method = "BATCH_ACTUAL"
        await s.commit()
    (r2,) = await sync(maker, sale_payload(vid, qty="5", pay="5000"))  # rest of B1, actual cost 100
    async with maker() as s:
        assert (await s.execute(select(Sale.total_cost).where(Sale.id == r2.sale_id))).scalar_one() == D("500")


@pytest.mark.asyncio
async def test_uom_conversion_sells_cartons_from_base_stock(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("WHOLESALE")
    shop.activate()
    async with maker() as s:
        pcs = (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Pieces"))).scalar_one()
        ctn = (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Cartons"))).scalar_one()
        v = await catalog.create_product(s, name="Nails", price=D("100"), cost=D("60"), sku="NAILS", base_uom_id=pcs.id,
                                         extra_uoms=[(ctn.id, D("12"), "CARTON-BC")])
        await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK", quantity=D("100"),
                                  unit_cost=D("60"), reference_type="test")
        await s.commit()
        vid, ctn_id = v.id, ctn.id
    p = sale_payload(vid, qty="2", pay="2400", line={"uom_id": ctn_id})  # 2 cartons @ 12 x 100 = 1200 each
    (res,) = await sync(maker, p)
    assert res.status == "CREATED" and res.server_total == D("2400.0000")
    async with maker() as s:
        line = (await s.execute(select(SaleLine))).scalar_one()
        assert (line.quantity, line.unit_conversion_factor, line.base_quantity) == (D("2"), D("12"), D("24"))
        assert await inv.on_hand(s, vid, shop.branch_id) == D("76")
        mv = (await s.execute(select(InventoryMovement).where(InventoryMovement.movement_type == "SALE"))).scalar_one()
        assert mv.base_quantity == D("-24")


@pytest.mark.asyncio
async def test_on_account_sale_charges_the_customer_and_flags_limit(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    from app.models.sales import Customer, CustomerLedgerEntry

    shop = await make_shop("WHOLESALE")
    shop.activate()
    vid = await make_item(maker, shop)
    async with maker() as s:
        c = Customer(name="Mama Lucy Hardware", phone_e164="+255700000001")
        s.add(c)
        await s.flush()
        s.add(CustomerAccount(customer_id=c.id, credit_limit=D("1500")))
        await s.commit()
        cid = c.id
    ok = sale_payload(vid, qty="1", pay="1000", method="ON_ACCOUNT", customer_id=cid)
    over = sale_payload(vid, qty="1", pay="1000", method="ON_ACCOUNT", customer_id=cid)
    (r1,) = await sync(maker, ok)
    (r2,) = await sync(maker, over)
    assert r1.status == "CREATED" and not r1.flags
    assert r2.status == "CREATED" and "CREDIT_LIMIT_EXCEEDED" in r2.flags
    async with maker() as s:
        owed = (await s.execute(select(func.sum(CustomerLedgerEntry.amount)))).scalar_one()
        assert owed == D("2000")
    _, bal, _ = await state(maker)
    assert bal["1100"] == D("2000")  # accounts receivable
    (r3,) = await sync(maker, sale_payload(vid, qty="1", pay="1000", method="ON_ACCOUNT"))  # no customer
    assert r3.status == "REJECTED"


@pytest.mark.asyncio
async def test_void_returns_stock_to_the_same_batches_and_reverses_the_books(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("PHARMACY")
    shop.activate()
    today = NOW.date()
    vid = await make_item(maker, shop, track_expiry=True, batches=[
        ("B1", today + timedelta(days=30), "5", "100"), ("B2", today + timedelta(days=90), "20", "100")])
    (res,) = await sync(maker, sale_payload(vid, qty="8", pay="8000"))
    async with maker() as s:
        await sales.void_sale(s, res.sale_id, "customer changed mind", shop.owner_id)
        await sales.void_sale(s, res.sale_id, "again", shop.owner_id)  # idempotent
        await s.commit()
    async with maker() as s:
        from app.models.inventory import InventoryBatch, StockLevel
        lv = {n: q for n, q in (await s.execute(
            select(InventoryBatch.batch_number, StockLevel.on_hand).join(StockLevel, StockLevel.batch_id == InventoryBatch.id)
        )).all()}
        assert lv == {"B1": D("5"), "B2": D("20")}  # back where they were
        sale = (await s.execute(select(Sale))).scalar_one()
        assert sale.status == "VOIDED"
        assert (await s.execute(select(func.count()).select_from(JournalEntry).where(JournalEntry.source_type == "reversal"))).scalar_one() == 1
    tb, bal, val = await state(maker)
    assert tb["difference"] == ZERO and bal["4000"] == ZERO and bal["1000"] == ZERO and bal["1200"] == val


@pytest.mark.asyncio
async def test_partial_refund_restocks_and_posts_returns(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    (res,) = await sync(maker, sale_payload(vid, qty="4", pay="4000"))
    async with maker() as s:
        line = (await s.execute(select(SaleLine))).scalar_one()
        await sales.refund_sale(s, res.sale_id, RefundRequest(
            lines=[RefundLineAndQty(line.id)], reason="one was damaged"), shop.owner_id)
        await s.commit()
    async with maker() as s:
        assert await inv.on_hand(s, vid, shop.branch_id) == D("97")  # 100 - 4 + 1
        assert (await s.execute(select(Sale.status))).scalar_one() == "PARTIALLY_REFUNDED"
    tb, bal, val = await state(maker)
    assert tb["difference"] == ZERO and bal["1200"] == val
    assert bal["1000"] == D("3000")  # 4000 taken, 1000 refunded in cash


def RefundLineAndQty(line_id: int) -> RefundLinePayload:  # noqa: N802
    return RefundLinePayload(sale_line_id=line_id, quantity=D("1"))


@pytest.mark.asyncio
async def test_a_failing_sale_does_not_poison_the_rest_of_the_batch(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop)
    bad = sale_payload(vid, qty="1", pay="1")  # underpaid
    good = sale_payload(vid, qty="1", pay="1000")
    r_bad, r_good = await sync(maker, bad, good)
    assert (r_bad.status, r_good.status) == ("REJECTED", "CREATED")
    _ = (date, UTC, ProductUom)
