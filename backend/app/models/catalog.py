"""Catalogue & pricing (spec 6.3). One legacy inv_item -> one Product + one default ProductVariant."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Numeric, String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    ID,
    Base,
    Factor,
    Flag,
    FlagOn,
    Money,
    Money0,
    Rate,
    Ref,
    Str16,
    Str30,
    Str60,
    Str120,
    Str255,
    TenantScoped,
)


class Department(TenantScoped, Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_department_key"),)
    key: Mapped[str] = mapped_column(String(32))  # immutable once created (legacy rule)
    name: Mapped[Str60]
    icon: Mapped[Str60] = mapped_column(default="fa-boxes-stacked")
    color: Mapped[Str16] = mapped_column(default="#8b9aa2")
    sort_order: Mapped[int] = mapped_column(default=0)
    is_active: Mapped[FlagOn]


class Category(TenantScoped, Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_category_name"),)
    tenant_fks = {"parent_id": "categories"}
    name: Mapped[Str120]
    description: Mapped[str | None]
    department_key: Mapped[str | None] = mapped_column(String(32))
    parent_id: Mapped[int | None] = mapped_column(ID)
    kds_station_id: Mapped[int | None] = mapped_column(ID)
    is_active: Mapped[FlagOn]
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class UnitOfMeasure(TenantScoped, Base):
    __tablename__ = "units_of_measure"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_uom_name"),)
    name: Mapped[Str60]
    abbreviation: Mapped[Str16]
    kind: Mapped[Str16] = mapped_column(default="COUNT")  # COUNT / WEIGHT / VOLUME / LENGTH
    is_active: Mapped[FlagOn]
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class TaxClass(TenantScoped, Base):
    __tablename__ = "tax_classes"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_tax_class_code"),)
    code: Mapped[Str30]
    name: Mapped[Str60]
    rate: Mapped[Rate]
    is_inclusive: Mapped[Flag]
    fiscal_code: Mapped[str | None] = mapped_column(String(20))  # TRA mapping, later
    is_default: Mapped[Flag]


class Product(TenantScoped, Base):
    __tablename__ = "products"
    tenant_fks = {"category_id": "categories", "tax_class_id": "tax_classes"}
    name: Mapped[Str255]
    department_key: Mapped[str | None] = mapped_column(String(32))
    category_id: Mapped[int | None] = mapped_column(ID)
    brand: Mapped[str | None] = mapped_column(String(80))
    description: Mapped[str | None]
    usage: Mapped[Str16] = mapped_column(default="SALE")  # SALE / INTERNAL / BOTH
    tax_class_id: Mapped[int | None] = mapped_column(ID)
    track_expiry: Mapped[Flag]
    requires_prescription: Mapped[Flag]
    is_controlled: Mapped[Flag]
    prep_seconds: Mapped[int | None]
    service_duration_min: Mapped[int | None]
    status: Mapped[Str16] = mapped_column(default="ACTIVE")
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class ProductAttribute(TenantScoped, Base):
    __tablename__ = "product_attributes"
    tenant_fks = {"product_id": "products"}
    product_id: Mapped[Ref]
    name: Mapped[Str60]
    position: Mapped[int] = mapped_column(default=1)  # 1..3 (Lightspeed-style matrix)


class ProductVariant(TenantScoped, Base):
    __tablename__ = "product_variants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "barcode", name="uq_variant_barcode"),
        UniqueConstraint("tenant_id", "sku", name="uq_variant_sku"),
    )
    tenant_fks = {"product_id": "products", "base_uom_id": "units_of_measure"}
    product_id: Mapped[Ref]
    sku: Mapped[str | None] = mapped_column(String(60))
    barcode: Mapped[str | None] = mapped_column(String(80))
    name: Mapped[str | None]  # variant label e.g. "Red / L"
    attribute_values_json: Mapped[dict | None] = mapped_column(JSON)
    base_uom_id: Mapped[int | None] = mapped_column(ID)
    price: Mapped[Money0]
    promo_price: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))
    promo_active: Mapped[Flag]
    cost_price: Mapped[Money0]
    average_cost: Mapped[Money0]
    reorder_level: Mapped[Money0]
    min_stock: Mapped[Money0]
    max_stock: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))
    size_label: Mapped[str | None] = mapped_column(String(40))
    preferred_supplier_id: Mapped[int | None] = mapped_column(ID)
    is_pos_visible: Mapped[FlagOn]
    is_enabled: Mapped[FlagOn]
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    version: Mapped[int] = mapped_column(default=1)


class ProductUom(TenantScoped, Base):
    """Alternate units for a variant: factor = base units per this unit (box = 12 -> factor 12)."""

    __tablename__ = "product_uoms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "variant_id", "uom_id", name="uq_product_uom"),
        UniqueConstraint("tenant_id", "barcode", name="uq_product_uom_barcode"),
    )
    tenant_fks = {"variant_id": "product_variants", "uom_id": "units_of_measure"}
    variant_id: Mapped[Ref]
    uom_id: Mapped[Ref]
    factor: Mapped[Factor]
    barcode: Mapped[str | None] = mapped_column(String(80))
    is_base: Mapped[Flag]
    is_sellable: Mapped[FlagOn]
    is_purchasable: Mapped[FlagOn]


class PriceList(TenantScoped, Base):
    __tablename__ = "price_lists"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_price_list_code"),)
    code: Mapped[Str30]
    name: Mapped[Str120]
    currency: Mapped[Str16] = mapped_column(default="TZS")
    is_default: Mapped[Flag]


class PriceListEntry(TenantScoped, Base):
    """A price for (variant, uom) at a minimum quantity: qty tiers = several rows with rising min_qty."""

    __tablename__ = "price_list_entries"
    __table_args__ = (UniqueConstraint("tenant_id", "price_list_id", "variant_id", "uom_id", "min_qty", name="uq_price_entry"),)
    tenant_fks = {"price_list_id": "price_lists", "variant_id": "product_variants", "uom_id": "units_of_measure"}
    price_list_id: Mapped[Ref]
    variant_id: Mapped[Ref]
    uom_id: Mapped[Ref]
    min_qty: Mapped[Money0]
    price: Mapped[Money]


class ProductImage(TenantScoped, Base):
    __tablename__ = "product_images"
    tenant_fks = {"product_id": "products"}
    product_id: Mapped[Ref]
    storage_key: Mapped[Str255]
    sort_order: Mapped[int] = mapped_column(default=0)


class ScaleBarcodeRule(TenantScoped, Base):
    """Weight/price-embedded barcode layout (prefix 20-29). Offline-capable parser: see catalog.service."""

    __tablename__ = "scale_barcode_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "prefix", name="uq_scale_prefix"),)
    prefix: Mapped[Str16]
    payload: Mapped[Str16]  # WEIGHT / PRICE
    item_code_start: Mapped[int]  # 0-based offset into the barcode
    item_code_len: Mapped[int]
    value_start: Mapped[int]
    value_len: Mapped[int]
    decimals: Mapped[int] = mapped_column(default=0)
    check_digit: Mapped[Flag]


class ModifierGroup(TenantScoped, Base):
    __tablename__ = "modifier_groups"
    name: Mapped[Str120]
    min_select: Mapped[int] = mapped_column(default=0)
    max_select: Mapped[int | None]
    max_repeat: Mapped[int] = mapped_column(default=1)
    is_required: Mapped[Flag]
    prompt_order: Mapped[int] = mapped_column(default=0)


class ModifierOption(TenantScoped, Base):
    __tablename__ = "modifier_options"
    tenant_fks = {"group_id": "modifier_groups", "variant_id": "product_variants", "child_group_id": "modifier_groups"}
    group_id: Mapped[Ref]
    name: Mapped[Str120]
    price_delta: Mapped[Money0]
    variant_id: Mapped[int | None] = mapped_column(ID)
    child_group_id: Mapped[int | None] = mapped_column(ID)


class ProductModifierGroup(TenantScoped, Base):
    __tablename__ = "product_modifier_groups"
    __table_args__ = (UniqueConstraint("tenant_id", "product_id", "group_id", name="uq_product_modifier_group"),)
    tenant_fks = {"product_id": "products", "group_id": "modifier_groups"}
    product_id: Mapped[Ref]
    group_id: Mapped[Ref]
    sort_order: Mapped[int] = mapped_column(default=0)


class Bundle(TenantScoped, Base):
    __tablename__ = "bundles"
    tenant_fks = {"product_id": "products", "component_variant_id": "product_variants"}
    product_id: Mapped[Ref]
    component_variant_id: Mapped[Ref]
    qty: Mapped[Money]


__all__ = [
    "Department", "Category", "UnitOfMeasure", "TaxClass", "Product", "ProductAttribute", "ProductVariant",
    "ProductUom", "PriceList", "PriceListEntry", "ProductImage", "ScaleBarcodeRule", "ModifierGroup",
    "ModifierOption", "ProductModifierGroup", "Bundle",
]
_ = (Str255,)
