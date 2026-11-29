"""Zero cross-tenant leakage (spec 4.1): ORM guard, write guard, and composite FKs even under raw SQL."""
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.catalog import service as catalog
from app.core.common import NotFound
from app.core.tenancy import TenantContextMissing, TenantMismatch, reset_context, set_context
from app.models.catalog import Product, ProductVariant


async def _product(maker, shop, name):  # type: ignore[no-untyped-def]
    shop.activate()
    async with maker() as s:
        v = await catalog.create_product(s, name=name, price="1000", sku=name)
        await s.commit()
        return v.id, v.product_id


@pytest.mark.asyncio
async def test_reads_are_scoped_to_the_context_tenant(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    a, b = await make_shop(), await make_shop()
    a_vid, _ = await _product(maker, a, "only-in-a")
    b.activate()
    async with maker() as s:
        assert (await s.execute(select(ProductVariant).where(ProductVariant.sku == "only-in-a"))).first() is None
        with pytest.raises(NotFound):  # cross-tenant id lookup is a 404, never a 403 (does not confirm existence)
            await catalog.get_variant(s, a_vid)
    a.activate()
    async with maker() as s:
        assert (await catalog.get_variant(s, a_vid)).sku == "only-in-a"


@pytest.mark.asyncio
async def test_query_without_context_raises_instead_of_running_unscoped(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    await make_shop()
    tok = set_context(None)
    try:
        async with maker() as s:
            with pytest.raises(TenantContextMissing):
                await s.execute(select(Product))
    finally:
        reset_context(tok)


@pytest.mark.asyncio
async def test_cannot_write_a_row_for_another_tenant(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    a, b = await make_shop(), await make_shop()
    a.activate()
    async with maker() as s:
        s.add(Product(name="sneaky", tenant_id=b.tenant_id))
        with pytest.raises(TenantMismatch):
            await s.flush()


@pytest.mark.asyncio
async def test_database_composite_fk_blocks_cross_tenant_links_even_in_raw_sql(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    a, b = await make_shop(), await make_shop()
    a_vid, _ = await _product(maker, a, "a-item")
    # tenant B tries to point a variant of its own at tenant A's product
    async with maker() as s:
        with pytest.raises(IntegrityError):
            await s.execute(text(
                "INSERT INTO product_variants (tenant_id, product_id, price, promo_active, cost_price, average_cost, "
                "reorder_level, min_stock, is_pos_visible, is_enabled, version, created_at, updated_at) "
                "VALUES (:b, (SELECT product_id FROM (SELECT product_id FROM product_variants WHERE id=:v) x), 1,0,0,0,0,0,1,1,1,NOW(6),NOW(6))"
            ), {"b": b.tenant_id, "v": a_vid})
