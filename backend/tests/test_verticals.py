"""Vertical behaviour: pharmacy gate/register, restaurant KDS + split, wholesale credit + purchasing, salon."""
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.accounting import service as acc
from app.catalog import service as catalog
from app.core.common import Conflict, DomainError
from app.inventory import service as inv
from app.models.catalog import Category, ModifierGroup, ModifierOption, UnitOfMeasure
from app.models.inventory import InventoryBatch, Supplier
from app.models.sales import Customer, Sale
from app.models.verticals import (
    CommissionRule,
    ControlledSubstanceLog,
    KitchenTicket,
    KitchenTicketItem,
    Service,
    StaffCommission,
)
from app.purchasing import service as po
from app.sales import service as sales
from app.sales.schemas import LinePayload, PaymentPayload, SalePayload
from app.verticals import register_all
from app.verticals.pharmacy import service as pharmacy
from app.verticals.restaurant import service as resto
from app.verticals.service import service as salon
from app.verticals.wholesale import service as wholesale

D = Decimal
NOW = datetime(2026, 11, 20, 10, 0, 0)
register_all()


def payload(lines, pay, method="CASH", **kw):  # type: ignore[no-untyped-def]
    return SalePayload(client_receipt_id=uuid.uuid4(), receipt_number="R-" + uuid.uuid4().hex[:8], client_created_at=NOW,
                       lines=lines, payments=[PaymentPayload(method=method, amount=D(pay))], **kw)


async def pcs(s):  # type: ignore[no-untyped-def]
    return (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Pieces"))).scalar_one()


# ------------------------------------------------------------------ pharmacy
@pytest.mark.asyncio
async def test_controlled_drug_needs_a_prescription_and_every_sale_enters_the_register(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("PHARMACY")
    shop.activate()
    assert "pharmacy.controlled_register" in shop.modules
    async with maker() as s:
        v = await catalog.create_product(s, name="Morphine 10mg", price=D("5000"), cost=D("2000"), sku="MORPH",
                                         base_uom_id=(await pcs(s)).id, track_expiry=True, is_controlled=True)
        b = await inv.get_or_create_batch(s, branch_id=shop.branch_id, variant_id=v.id, batch_number="M1",
                                          expiry_date=NOW.date() + timedelta(days=300), unit_cost=D("2000"))
        await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK", quantity=D("20"),
                                  batch_id=b.id, unit_cost=D("2000"), reference_type="test")
        rx = await pharmacy.create_prescription(s, patient_name="A. Patient", prescriber_name="Dr. Mushi", rx_number="RX-1")
        await s.commit()
        vid, rx_id = v.id, rx.id
    (denied,) = await sales.sync_batch(maker, [payload([LinePayload(variant_id=vid, quantity=D("2"))], "10000")])
    assert denied.status == "REJECTED" and "prescription" in denied.error
    (ok,) = await sales.sync_batch(maker, [payload([LinePayload(variant_id=vid, quantity=D("3"), prescription_id=rx_id)], "15000")])
    assert ok.status == "CREATED"
    async with maker() as s:
        rows = (await s.execute(select(ControlledSubstanceLog))).scalars().all()
        assert [(r.direction, r.qty, r.running_balance, r.prescription_id) for r in rows] == [("OUT", D("3"), D("-3"), rx_id)]
        # the register started empty (stock was seeded outside a goods receipt), so reconcile shows the gap honestly
        rec = await pharmacy.reconcile(s, shop.branch_id, vid)
        assert rec["stock"] == "17.0000" and rec["balanced"] is False


@pytest.mark.asyncio
async def test_goods_receipt_with_batch_and_expiry_fefo_and_register_in(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("PHARMACY")
    ctx = shop.activate()
    async with maker() as s:
        v = await catalog.create_product(s, name="Diazepam 5mg", price=D("300"), cost=D("100"), sku="DIAZ",
                                         base_uom_id=(await pcs(s)).id, track_expiry=True, is_controlled=True)
        sup = Supplier(name="MSD", payment_terms_days=30)
        s.add(sup)
        await s.flush()
        order = await po.create_po(s, branch_id=shop.branch_id, supplier_id=sup.id, user_id=shop.owner_id,
                                   lines=[po.POLineIn(variant_id=v.id, quantity=D("100"), unit_price=D("100"))])
        await po.approve_po(s, order.id, shop.owner_id)
        line_id = (await s.execute(select(po.PurchaseOrderLine.id))).scalar_one()
        with pytest.raises(DomainError, match="batch number and expiry"):  # expiry-tracked: batch data is mandatory
            await po.receive_goods(s, order.id, [po.ReceiptLineIn(line_id, D("40"))], shop.owner_id)
        await po.receive_goods(s, order.id, [po.ReceiptLineIn(line_id, D("40"), "LOT-A", NOW.date() + timedelta(days=200))], shop.owner_id)
        await po.receive_goods(s, order.id, [po.ReceiptLineIn(line_id, D("60"), "LOT-B", NOW.date() + timedelta(days=400))], shop.owner_id)
        await s.commit()
        vid, oid = v.id, order.id
    async with maker() as s:
        assert (await s.execute(select(po.PurchaseOrder.status))).scalar_one() == "RECEIVED"
        assert [(r.direction, r.qty, r.running_balance) for r in (await s.execute(select(ControlledSubstanceLog).order_by(ControlledSubstanceLog.id))).scalars()] == [
            ("IN", D("40"), D("40")), ("IN", D("60"), D("60"))]
        assert (await pharmacy.reconcile(s, shop.branch_id, vid))["balanced"] is True
        assert (await acc.balances_by_code(s))["2000"] == D("10000")  # payable for goods received
        # paying in full requires the supplier's EFD receipt (legacy rule)
        with pytest.raises(DomainError, match="EFD"):
            await po.record_payment(s, oid, amount=D("10000"), user_id=shop.owner_id)
        await po.record_payment(s, oid, amount=D("4000"), user_id=shop.owner_id)
        await po.record_payment(s, oid, amount=D("6000"), efd_receipt_key="efd/1.pdf", user_id=shop.owner_id)
        assert (await s.execute(select(po.PurchaseOrder.payment_status))).scalar_one() == "PAID"
        bal = await acc.balances_by_code(s)
        assert bal["2000"] == D("0") and bal["1000"] == D("-10000") and bal["1200"] == D("10000") == await inv.inventory_valuation(s)
    _ = ctx


@pytest.mark.asyncio
async def test_expired_batch_disposal_writes_off_to_shrinkage(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("PHARMACY")
    shop.activate()
    async with maker() as s:
        v = await catalog.create_product(s, name="Syrup", price=D("900"), cost=D("500"), sku="SYR", base_uom_id=(await pcs(s)).id, track_expiry=True)
        b = await inv.get_or_create_batch(s, branch_id=shop.branch_id, variant_id=v.id, batch_number="OLD",
                                          expiry_date=datetime.now().date() - timedelta(days=5), unit_cost=D("500"))
        await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK", quantity=D("10"),
                                  batch_id=b.id, unit_cost=D("500"), reference_type="test")
        assert len(await pharmacy.expired_for_disposal(s, shop.branch_id)) == 1
        await pharmacy.dispose_expired(s, branch_id=shop.branch_id, batch_id=b.id, user_id=shop.owner_id)
        await s.commit()
    async with maker() as s:
        bal = await acc.balances_by_code(s)
        assert bal["5100"] == D("5000") and bal["1200"] == D("0") == await inv.inventory_valuation(s)
        assert (await s.execute(select(InventoryBatch.status))).scalar_one() == "DISPOSED"


# ------------------------------------------------------------------ restaurant
def test_fire_by_prep_time_finishes_the_course_together() -> None:
    start = datetime(2026, 1, 1, 12, 0, 0)
    times = resto.fire_schedule([("steak", 900), ("salad", 120), ("drink", None)], start)
    assert times == [start, start + timedelta(seconds=780), start + timedelta(seconds=900)]
    # every item's ready-time (fire + prep) is the same: 12:15
    assert [t + timedelta(seconds=p or 0) for t, p in zip(times, [900, 120, None], strict=True)] == [start + timedelta(seconds=900)] * 3


def test_split_bills_never_lose_a_cent() -> None:
    parts = resto.split_even("100.00", 3)
    assert parts == [D("33.3334"), D("33.3333"), D("33.3333")] and sum(parts) == D("100")
    seats = resto.split_by_seat([{"total": D("30"), "seats": [1]}, {"total": D("10"), "seats": [1, 2]}, {"total": D("20"), "seats": [2]}])
    assert seats == {1: D("35"), 2: D("25")}
    with pytest.raises(DomainError):
        resto.split_even("10", 0)


@pytest.mark.asyncio
async def test_order_routes_to_stations_with_staggered_fire_times_and_table_state(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("RESTAURANT")
    shop.activate()
    assert "restaurant.kds" in shop.modules
    async with maker() as s:
        cat_g = (await s.execute(select(Category).where(Category.name == "Mains"))).scalar_one()
        cat_b = (await s.execute(select(Category).where(Category.name == "Soft Drinks"))).scalar_one()
        grill = await resto.create_station(s, shop.branch_id, "Grill")
        bar = await resto.create_station(s, shop.branch_id, "Bar")
        await resto.add_routing_rule(s, grill.id, category_id=cat_g.id)
        await resto.add_routing_rule(s, bar.id, category_id=cat_b.id)
        steak = await catalog.create_product(s, name="Steak", price=D("25000"), cost=D("9000"), sku="STK", category_id=cat_g.id,
                                             base_uom_id=(await pcs(s)).id, prep_seconds=900)
        pasta = await catalog.create_product(s, name="Pasta", price=D("15000"), cost=D("4000"), sku="PST", category_id=cat_g.id,
                                             base_uom_id=(await pcs(s)).id, prep_seconds=600)
        cola = await catalog.create_product(s, name="Cola", price=D("2000"), cost=D("800"), sku="COLA", category_id=cat_b.id,
                                            base_uom_id=(await pcs(s)).id)
        await resto.create_floor_plan(s, shop.branch_id, "Ground", [{"name": "T1", "seats": 4}])
        table = (await s.execute(select(resto.DiningTable))).scalar_one()
        for v in (steak, pasta, cola):
            await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK", quantity=D("50"),
                                      unit_cost=D("1000"), reference_type="test")
        await s.commit()
        ids = (steak.id, pasta.id, cola.id, table.id)
    p = payload([LinePayload(variant_id=ids[0], quantity=D("1"), seat_no=1, course_no=1),
                 LinePayload(variant_id=ids[1], quantity=D("1"), seat_no=2, course_no=1),
                 LinePayload(variant_id=ids[2], quantity=D("2"), course_no=1)], "44000", order_type="DINE_IN", table_id=ids[3])
    (res,) = await sales.sync_batch(maker, [p])
    assert res.status == "CREATED"
    async with maker() as s:
        tickets = (await s.execute(select(KitchenTicket).order_by(KitchenTicket.id))).scalars().all()
        assert len(tickets) == 2  # grill + bar
        items = {i.name: i for i in (await s.execute(select(KitchenTicketItem))).scalars()}
        assert items["Pasta"].fire_at - items["Steak"].fire_at == timedelta(seconds=300)  # pasta waits 5 min
        assert (await s.execute(select(resto.DiningTable.status))).scalar_one() == "ORDERED"


@pytest.mark.asyncio
async def test_modifier_groups_that_nest_in_a_loop_are_detected(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("RESTAURANT")
    shop.activate()
    async with maker() as s:
        a, b, c = (ModifierGroup(name=n) for n in "ABC")
        s.add_all([a, b, c])
        await s.flush()
        s.add_all([ModifierOption(group_id=a.id, name="to B", child_group_id=b.id),
                   ModifierOption(group_id=b.id, name="to C", child_group_id=c.id)])
        await s.flush()
        assert await catalog.modifier_cycle(s, a.id) is False
        s.add(ModifierOption(group_id=c.id, name="back to A", child_group_id=a.id))
        await s.flush()
        assert await catalog.modifier_cycle(s, a.id) is True


# ------------------------------------------------------------------ wholesale
@pytest.mark.asyncio
async def test_credit_account_statement_payment_and_receivable_ledger(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("WHOLESALE")
    shop.activate()
    async with maker() as s:
        v = await catalog.create_product(s, name="Cement 50kg", price=D("18000"), cost=D("15000"), sku="CEM", base_uom_id=(await pcs(s)).id)
        await inv.record_movement(s, branch_id=shop.branch_id, variant_id=v.id, movement_type="RESTOCK", quantity=D("100"),
                                  unit_cost=D("15000"), reference_type="test")
        c = Customer(name="Juma Builders", phone_e164="+255711000111")
        s.add(c)
        await s.flush()
        await wholesale.open_account(s, c.id, credit_limit=D("100000"))
        await s.commit()
        vid, cid = v.id, c.id
    (res,) = await sales.sync_batch(maker, [payload([LinePayload(variant_id=vid, quantity=D("3"))], "54000", method="ON_ACCOUNT", customer_id=cid)])
    assert res.status == "CREATED"
    async with maker() as s:
        await wholesale.record_payment(s, cid, D("20000"), method="MOBILE_MONEY", reference="QX1", user_id=shop.owner_id)
        with pytest.raises(DomainError, match="more than the balance"):
            await wholesale.record_payment(s, cid, D("999999"), user_id=shop.owner_id)
        await s.commit()
    async with maker() as s:
        st = await wholesale.statement(s, cid)
        assert st["balance"] == "34000.0000" and st["available_credit"] == "66000.0000" and len(st["lines"]) == 2
        bal = await acc.balances_by_code(s)
        assert bal["1100"] == D("34000") and bal["1010"] == D("20000")
        assert (await acc.trial_balance(s))["difference"] == D("0")


@pytest.mark.asyncio
async def test_price_list_tiers_and_per_uom_barcode(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    from app.models.catalog import PriceList, PriceListEntry

    shop = await make_shop("WHOLESALE")
    shop.activate()
    async with maker() as s:
        pc = await pcs(s)
        carton = (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Cartons"))).scalar_one()
        v = await catalog.create_product(s, name="Screws", price=D("100"), cost=D("50"), sku="SCR", base_uom_id=pc.id,
                                         extra_uoms=[(carton.id, D("20"), "SCR-CTN")])
        wl = PriceList(code="WHOLESALE", name="Wholesale")
        s.add(wl)
        await s.flush()
        s.add_all([PriceListEntry(price_list_id=wl.id, variant_id=v.id, uom_id=pc.id, min_qty=D("0"), price=D("100")),
                   PriceListEntry(price_list_id=wl.id, variant_id=v.id, uom_id=pc.id, min_qty=D("10"), price=D("90")),
                   PriceListEntry(price_list_id=wl.id, variant_id=v.id, uom_id=pc.id, min_qty=D("100"), price=D("80"))])
        await s.flush()
        assert await catalog.resolve_price(s, v, pc.id, D("1"), wl.id) == D("100")
        assert await catalog.resolve_price(s, v, pc.id, D("10"), wl.id) == D("90")
        assert await catalog.resolve_price(s, v, pc.id, D("500"), wl.id) == D("80")
        assert await catalog.resolve_price(s, v, carton.id, D("1"), None) == D("2000")  # 20 x 100, no list
        scan = await catalog.find_by_barcode(s, "SCR-CTN")
        assert scan and scan.uom_id == carton.id and scan.factor == D("20")


# ------------------------------------------------------------------ service / salon
@pytest.mark.asyncio
async def test_appointments_cannot_overlap_and_commissions_follow_the_stylist(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop("SERVICE")
    shop.activate()
    assert "service.commissions" in shop.modules
    async with maker() as s:
        haircut = await catalog.create_product(s, name="Haircut", price=D("20000"), cost=D("0"), sku="HAIR", base_uom_id=(await pcs(s)).id)
        svc = Service(product_id=haircut.product_id, duration_min=45, buffer_min=15)
        s.add(svc)
        s.add(CommissionRule(type="PERCENT", rate=D("30")))  # default: 30% of net
        await s.flush()
        t0 = datetime(2026, 11, 21, 9, 0)
        a1 = await salon.book(s, branch_id=shop.branch_id, staff_id=shop.owner_id, service_id=svc.id, starts_at=t0)
        assert a1.ends_at == t0 + timedelta(minutes=60)
        with pytest.raises(Conflict):
            await salon.book(s, branch_id=shop.branch_id, staff_id=shop.owner_id, service_id=svc.id, starts_at=t0 + timedelta(minutes=30))
        await salon.book(s, branch_id=shop.branch_id, staff_id=shop.owner_id, service_id=svc.id, starts_at=t0 + timedelta(minutes=60))
        await s.commit()
        vid = haircut.id
    (res,) = await sales.sync_batch(maker, [payload([LinePayload(variant_id=vid, quantity=D("1"), staff_id=shop.owner_id)], "20000")])
    assert res.status == "CREATED"
    async with maker() as s:
        c = (await s.execute(select(StaffCommission))).scalar_one()
        assert c.staff_id == shop.owner_id and c.base_amount == D("16949.1525") and c.amount == D("5084.7458")  # 30% of net-of-tax
        summary = await salon.commission_summary(s, NOW.strftime("%Y-%m"))
        assert summary[0]["commission"] == "5084.7458"
    _ = (func, Sale)
