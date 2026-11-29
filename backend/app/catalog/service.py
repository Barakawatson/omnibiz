"""Catalogue: products/variants, UOMs, price lists, scale barcodes, modifier-cycle check."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, NotFound
from app.core.money import ZERO, D, mul, q
from app.models.catalog import (
    ModifierOption,
    PriceList,
    PriceListEntry,
    Product,
    ProductUom,
    ProductVariant,
    ScaleBarcodeRule,
    TaxClass,
    UnitOfMeasure,
)


def ean13_valid(code: str) -> bool:
    if len(code) != 13 or not code.isdigit():
        return False
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(code[:12]))
    return (10 - total % 10) % 10 == int(code[12])


@dataclass
class ScaleResult:
    rule: ScaleBarcodeRule
    item_code: str
    value: Decimal  # weight (base units) or price, per rule.payload


def parse_scale_barcode(code: str, rules: list[ScaleBarcodeRule]) -> ScaleResult | None:
    """Pure function (the same logic ships to the offline client). Longest matching prefix wins."""
    for rule in sorted(rules, key=lambda r: len(r.prefix), reverse=True):
        if not code.startswith(rule.prefix) or len(code) != 13 or not code.isdigit():
            continue
        if rule.check_digit and not ean13_valid(code):
            continue
        item = code[rule.item_code_start : rule.item_code_start + rule.item_code_len]
        raw = code[rule.value_start : rule.value_start + rule.value_len]
        if len(item) != rule.item_code_len or len(raw) != rule.value_len:
            continue
        return ScaleResult(rule, item, D(int(raw)) / (D(10) ** rule.decimals))
    return None


@dataclass
class Scanned:
    variant: ProductVariant
    uom_id: int | None
    factor: Decimal
    quantity: Decimal | None = None  # set for weight-embedded barcodes
    price: Decimal | None = None  # set for price-embedded barcodes


async def find_by_barcode(session: AsyncSession, code: str) -> Scanned | None:
    code = code.strip()
    if not code:
        return None
    pu = (
        await session.execute(select(ProductUom).where(ProductUom.barcode == code, ProductUom.is_sellable.is_(True)))
    ).scalar_one_or_none()
    if pu is not None:
        v = (await session.execute(select(ProductVariant).where(ProductVariant.id == pu.variant_id))).scalar_one()
        return Scanned(v, pu.uom_id, pu.factor)
    v = (
        await session.execute(
            select(ProductVariant).where(
                (ProductVariant.barcode == code) | (ProductVariant.sku == code), ProductVariant.deleted_at.is_(None)
            )
        )
    ).scalars().first()
    if v is not None:
        return Scanned(v, v.base_uom_id, Decimal("1"))
    rules = list((await session.execute(select(ScaleBarcodeRule))).scalars())
    res = parse_scale_barcode(code, rules)
    if res is None:
        return None
    v = (
        await session.execute(select(ProductVariant).where(ProductVariant.sku == res.item_code))
    ).scalar_one_or_none()
    if v is None:
        return None
    if res.rule.payload == "WEIGHT":
        return Scanned(v, v.base_uom_id, Decimal("1"), quantity=res.value)
    return Scanned(v, v.base_uom_id, Decimal("1"), price=res.value)


def list_price(variant: ProductVariant) -> Decimal:
    if variant.promo_active and variant.promo_price is not None and variant.promo_price > 0:
        return variant.promo_price
    return variant.price


async def resolve_price(
    session: AsyncSession, variant: ProductVariant, uom_id: int | None, qty: Decimal, price_list_id: int | None
) -> Decimal:
    """Unit price per `uom_id`: price-list tier (largest min_qty <= qty) > variant price scaled by UOM factor."""
    if price_list_id is not None:
        stmt = (
            select(PriceListEntry)
            .where(
                PriceListEntry.price_list_id == price_list_id, PriceListEntry.variant_id == variant.id,
                PriceListEntry.uom_id == (uom_id if uom_id is not None else variant.base_uom_id),
                PriceListEntry.min_qty <= qty,
            )
            .order_by(PriceListEntry.min_qty.desc())
        )
        entry = (await session.execute(stmt)).scalars().first()
        if entry is not None:
            return entry.price
    if uom_id is None or uom_id == variant.base_uom_id:
        return list_price(variant)
    pu = (
        await session.execute(select(ProductUom).where(ProductUom.variant_id == variant.id, ProductUom.uom_id == uom_id))
    ).scalar_one_or_none()
    if pu is None:
        raise DomainError("This product is not sold in that unit")
    return mul(list_price(variant), pu.factor)


async def uom_factor(session: AsyncSession, variant: ProductVariant, uom_id: int | None) -> Decimal:
    if uom_id is None or uom_id == variant.base_uom_id:
        return Decimal("1")
    pu = (
        await session.execute(select(ProductUom).where(ProductUom.variant_id == variant.id, ProductUom.uom_id == uom_id))
    ).scalar_one_or_none()
    if pu is None:
        raise DomainError("This product is not sold in that unit")
    return pu.factor


async def create_product(
    session: AsyncSession,
    *,
    name: str,
    price: Decimal,
    cost: Decimal = ZERO,
    sku: str | None = None,
    barcode: str | None = None,
    department_key: str | None = None,
    category_id: int | None = None,
    base_uom_id: int | None = None,
    tax_class_id: int | None = None,
    track_expiry: bool = False,
    requires_prescription: bool = False,
    is_controlled: bool = False,
    prep_seconds: int | None = None,
    reorder_level: Decimal = ZERO,
    extra_uoms: list[tuple[int, Decimal, str | None]] | None = None,
) -> ProductVariant:
    """One Product + one default variant (+ base UOM row, + optional alternate UOMs as (uom_id, factor, barcode))."""
    if tax_class_id is None:
        tax_class_id = (
            await session.execute(select(TaxClass.id).where(TaxClass.is_default.is_(True)))
        ).scalars().first()
    p = Product(
        name=name, department_key=department_key, category_id=category_id, tax_class_id=tax_class_id,
        track_expiry=track_expiry, requires_prescription=requires_prescription, is_controlled=is_controlled,
        prep_seconds=prep_seconds,
    )
    session.add(p)
    await session.flush()
    v = ProductVariant(
        product_id=p.id, sku=sku, barcode=barcode, name=name, base_uom_id=base_uom_id, price=q(price),
        cost_price=q(cost), average_cost=q(cost), reorder_level=q(reorder_level),
    )
    session.add(v)
    await session.flush()
    if base_uom_id:
        session.add(ProductUom(variant_id=v.id, uom_id=base_uom_id, factor=Decimal("1"), is_base=True))
    for uom_id, factor, bc in extra_uoms or []:
        session.add(ProductUom(variant_id=v.id, uom_id=uom_id, factor=D(factor), barcode=bc))
    await session.flush()
    return v


async def get_variant(session: AsyncSession, variant_id: int) -> ProductVariant:
    v = (await session.execute(select(ProductVariant).where(ProductVariant.id == variant_id))).scalar_one_or_none()
    if v is None:
        raise NotFound("Product not found")
    return v


async def get_product(session: AsyncSession, product_id: int) -> Product:
    p = (await session.execute(select(Product).where(Product.id == product_id))).scalar_one_or_none()
    if p is None:
        raise NotFound("Product not found")
    return p


async def get_uom(session: AsyncSession, name: str) -> UnitOfMeasure | None:
    return (await session.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == name))).scalar_one_or_none()


async def default_price_list(session: AsyncSession) -> PriceList | None:
    return (await session.execute(select(PriceList).where(PriceList.is_default.is_(True)))).scalars().first()


async def modifier_cycle(session: AsyncSession, group_id: int) -> bool:
    """True if following option.child_group_id from `group_id` ever returns to a group already on the path.

    Run when a modifier group is saved (Toast warns about infinite nesting; we refuse it).
    """
    edges: dict[int, set[int]] = {}
    for gid, child in (
        await session.execute(
            select(ModifierOption.group_id, ModifierOption.child_group_id).where(ModifierOption.child_group_id.is_not(None))
        )
    ).all():
        edges.setdefault(gid, set()).add(child)
    seen: set[int] = set()
    stack = [(group_id, frozenset({group_id}))]
    while stack:
        node, path = stack.pop()
        for nxt in edges.get(node, ()):
            if nxt in path:
                return True
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, path | {nxt}))
    return False
