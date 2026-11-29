"""The stock ledger: single writer, sign rules, weighted-average cost, ledger posting per movement type, append-only."""
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.accounting import service as acc
from app.catalog import service as catalog
from app.core.common import DomainError, InsufficientStock
from app.inventory import service as inv
from app.models.catalog import UnitOfMeasure
from app.models.identity import Branch
from app.models.inventory import InventoryMovement, StockLevel

D = Decimal


async def item(maker, shop, name="Widget", cost="100"):  # type: ignore[no-untyped-def]
    async with maker() as s:
        pcs = (await s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == "Pieces"))).scalar_one()
        v = await catalog.create_product(s, name=name, price=D("200"), cost=D(cost), sku=name, base_uom_id=pcs.id)
        await s.commit()
        return v.id


async def move(s, shop, vid, typ, qty, **kw):  # type: ignore[no-untyped-def]
    return await inv.record_movement(s, branch_id=shop.branch_id, variant_id=vid, movement_type=typ, quantity=D(qty), **kw)


@pytest.mark.asyncio
async def test_sign_and_zero_rules(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        for typ, qty in (("SALE", "1"), ("RESTOCK", "-1"), ("EXPIRED", "2"), ("OPENING_BALANCE", "-5"), ("ADJUSTMENT", "0")):
            with pytest.raises(DomainError):
                await move(s, shop, vid, typ, qty)
        with pytest.raises(DomainError):
            await move(s, shop, vid, "MADE_UP", "1")


@pytest.mark.asyncio
async def test_cannot_go_negative_unless_explicitly_allowed(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        await move(s, shop, vid, "RESTOCK", "5", unit_cost=D("100"), reference_type="t")
        with pytest.raises(InsufficientStock) as e:
            await move(s, shop, vid, "SALE", "-6", reference_type="sale", post_ledger=False)
        assert e.value.extra == {"available": "5.0000", "requested": "6.0000"}
        await move(s, shop, vid, "SALE", "-6", reference_type="sale", post_ledger=False, allow_negative=True)
        assert await inv.on_hand(s, vid, shop.branch_id) == D("-1")


@pytest.mark.asyncio
async def test_weighted_average_cost_and_balance_after(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop, cost="0")
    async with maker() as s:
        m1 = await move(s, shop, vid, "RESTOCK", "10", unit_cost=D("100"), reference_type="t")
        m2 = await move(s, shop, vid, "RESTOCK", "30", unit_cost=D("200"), reference_type="t")  # (10x100 + 30x200)/40 = 175
        assert (m1.balance_after, m2.balance_after) == (D("10"), D("40"))
        v = await catalog.get_variant(s, vid)
        assert v.average_cost == D("175.0000") and v.cost_price == D("200")
        await move(s, shop, vid, "ADJUSTMENT", "-10", reason_code="DAMAGE", reference_type="t")  # selling/adjusting never moves the average
        assert (await catalog.get_variant(s, vid)).average_cost == D("175.0000")


@pytest.mark.asyncio
async def test_uom_conversion_is_stored_on_every_movement(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        mv = await move(s, shop, vid, "RESTOCK", "2", factor=D("12"), unit_cost=D("10"), reference_type="t")
        assert (mv.quantity, mv.unit_conversion_factor, mv.base_quantity) == (D("2"), D("12"), D("24"))
        assert await inv.on_hand(s, vid, shop.branch_id) == D("24")


@pytest.mark.asyncio
async def test_each_movement_type_posts_the_right_entry_and_the_asset_account_never_drifts(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        async def check(expect: dict[str, str]) -> None:
            bal = await acc.balances_by_code(s)
            assert {k: str(bal[k]) for k in expect} == expect
            assert bal["1200"] == await inv.inventory_valuation(s)
            assert (await acc.trial_balance(s))["difference"] == D("0")

        await move(s, shop, vid, "OPENING_BALANCE", "100", unit_cost=D("10"))                     # Dr 1200 / Cr 3000 capital
        await check({"1200": "1000.0000", "3000": "1000.0000"})
        await move(s, shop, vid, "ADJUSTMENT", "-4", reason_code="DAMAGE")                         # Dr 5100 / Cr 1200
        await check({"1200": "960.0000", "5100": "40.0000"})
        await move(s, shop, vid, "ADJUSTMENT", "-2", reason_code="INTERNAL_USE")                   # Dr 5200 / Cr 1200
        await check({"1200": "940.0000", "5200": "20.0000"})
        await move(s, shop, vid, "ADJUSTMENT", "3", reason_code="COUNT")                           # surplus: Dr 1200 / Cr 5100 (not income)
        await check({"1200": "970.0000", "5100": "10.0000"})
        await move(s, shop, vid, "ADJUSTMENT", "-5", reason_code="RETURN_TO_SUPPLIER")             # Dr 2000 / Cr 1200
        await check({"1200": "920.0000", "2000": "-50.0000"})
        await move(s, shop, vid, "EXPIRED", "-10", reference_type="disposal")                      # Dr 5100 / Cr 1200
        await check({"1200": "820.0000", "5100": "110.0000"})
        before = (await acc.balances_by_code(s))["1200"]
        await move(s, shop, vid, "OPENING_BALANCE", "5", unit_cost=D("10"), reason_code="MIGRATION_RECONCILIATION")  # no posting
        assert (await acc.balances_by_code(s))["1200"] == before


@pytest.mark.asyncio
async def test_transfers_move_stock_between_branches_with_no_ledger_effect(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        b2 = Branch(code="B2", name="Second branch")
        s.add(b2)
        await s.flush()
        await move(s, shop, vid, "RESTOCK", "10", unit_cost=D("50"), reference_type="t")
        before = await acc.balances_by_code(s)
        await move(s, shop, vid, "TRANSFER_OUT", "-4", reference_type="transfer")
        await inv.record_movement(s, branch_id=b2.id, variant_id=vid, movement_type="TRANSFER_IN", quantity=D("4"), reference_type="transfer")
        assert await acc.balances_by_code(s) == before
        assert await inv.on_hand(s, vid, shop.branch_id) == D("6") and await inv.on_hand(s, vid, b2.id) == D("4")
        assert await inv.on_hand(s, vid) == D("10")


@pytest.mark.asyncio
async def test_movements_are_append_only_even_for_the_application(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        mv = await move(s, shop, vid, "RESTOCK", "3", unit_cost=D("1"), reference_type="t")
        await s.commit()
        mid = mv.id
    async with maker() as s:
        row = (await s.execute(select(InventoryMovement).where(InventoryMovement.id == mid))).scalar_one()
        row.base_quantity = D("999")  # someone tries to rewrite history
        with pytest.raises(OperationalError, match="append-only"):
            await s.flush()
        await s.rollback()
    async with maker() as s:
        row = (await s.execute(select(InventoryMovement).where(InventoryMovement.id == mid))).scalar_one()
        await s.delete(row)
        with pytest.raises(OperationalError, match="append-only"):
            await s.flush()


@pytest.mark.asyncio
async def test_stock_levels_are_a_projection_rebuildable_from_the_ledger(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await item(maker, shop)
    async with maker() as s:
        await move(s, shop, vid, "RESTOCK", "20", unit_cost=D("5"), reference_type="t")
        await move(s, shop, vid, "ADJUSTMENT", "-3", reason_code="LOSS")
        lvl = (await s.execute(select(StockLevel).where(StockLevel.variant_id == vid))).scalar_one()
        lvl.on_hand = D("12345")  # projection corrupted
        await s.flush()
        await inv.rebuild_stock_levels(s)
        assert await inv.on_hand(s, vid, shop.branch_id) == D("17")
