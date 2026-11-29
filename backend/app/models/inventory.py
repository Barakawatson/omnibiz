"""Inventory (spec 6.4): append-only ledger + stock_levels projection, batches, purchasing."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, Numeric, String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    ID,
    UUID,
    Base,
    Factor,
    Flag,
    FlagOn,
    Money,
    Money0,
    Ref,
    Str16,
    Str30,
    Str40,
    Str60,
    Str120,
    Str255,
    TenantScoped,
)

# Movement types (CLAUDE.md section 4). TRANSFER_* added per decision D3.
MOVEMENT_TYPES = (
    "SALE", "RESTOCK", "VOID", "REFUND", "ADJUSTMENT", "EXPIRED", "OPENING_BALANCE", "TRANSFER_OUT", "TRANSFER_IN",
)


class StorageLocation(TenantScoped, Base):
    __tablename__ = "storage_locations"
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[int] = mapped_column(ID)
    name: Mapped[Str120]
    type: Mapped[Str16] = mapped_column(default="STORAGE")
    is_active: Mapped[FlagOn]


class Supplier(TenantScoped, Base):
    __tablename__ = "suppliers"
    name: Mapped[Str120]
    contact_person: Mapped[str | None] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None]
    tin: Mapped[str | None] = mapped_column(String(30))
    address: Mapped[str | None]
    payment_terms_days: Mapped[int] = mapped_column(default=0)
    opening_balance: Mapped[Money0]
    notes: Mapped[str | None]
    is_active: Mapped[FlagOn]
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class InventoryBatch(TenantScoped, Base):
    __tablename__ = "inventory_batches"
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "variant_id", "batch_number", name="uq_batch_number"),)
    tenant_fks = {"branch_id": "branches", "variant_id": "product_variants", "supplier_id": "suppliers"}
    branch_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_number: Mapped[Str60]
    expiry_date: Mapped[date | None]
    unit_cost: Mapped[Money0]
    received_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    supplier_id: Mapped[int | None] = mapped_column(ID)
    status: Mapped[Str16] = mapped_column(default="ACTIVE")  # ACTIVE / DEPLETED / DISPOSED / QUARANTINED
    reference_type: Mapped[str | None] = mapped_column(String(40))
    reference_id: Mapped[int | None] = mapped_column(ID)


class InventoryMovement(TenantScoped, Base):
    """APPEND-ONLY. DB triggers (see Alembic revision) reject UPDATE/DELETE; the ORM also refuses."""

    __tablename__ = "inventory_movements"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_movement_client_uuid"),)
    tenant_fks = {
        "branch_id": "branches", "variant_id": "product_variants", "batch_id": "inventory_batches",
        "uom_id": "units_of_measure", "user_id": "users",
    }
    branch_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_id: Mapped[int | None] = mapped_column(ID)
    movement_type: Mapped[Str30]
    reason_code: Mapped[str | None] = mapped_column(String(40))
    quantity: Mapped[Money]  # signed, in uom_id
    uom_id: Mapped[int | None] = mapped_column(ID)
    unit_conversion_factor: Mapped[Factor]
    base_quantity: Mapped[Money]  # signed, in the variant's base unit
    unit_cost: Mapped[Money0]
    balance_after: Mapped[Money0]  # branch-level on-hand of this variant after the movement
    reference_type: Mapped[str | None] = mapped_column(String(40))
    reference_id: Mapped[int | None] = mapped_column(ID)
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)
    user_id: Mapped[int | None] = mapped_column(ID)
    occurred_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    recorded_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    note: Mapped[str | None]


class StockLevel(TenantScoped, Base):
    """Projection of the movement ledger. batch_id 0 = unbatched stock (so no FK on batch_id by design)."""

    __tablename__ = "stock_levels"
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "variant_id", "batch_id", name="uq_stock_level"),)
    tenant_fks = {"branch_id": "branches", "variant_id": "product_variants"}
    branch_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_id: Mapped[int] = mapped_column(ID, default=0)
    on_hand: Mapped[Money0]
    reserved: Mapped[Money0]


class StockTransfer(TenantScoped, Base):
    __tablename__ = "stock_transfers"
    tenant_fks = {"from_branch_id": "branches", "to_branch_id": "branches"}
    from_branch_id: Mapped[int] = mapped_column(ID)
    to_branch_id: Mapped[int] = mapped_column(ID)
    status: Mapped[Str16] = mapped_column(default="DRAFT")  # DRAFT / IN_TRANSIT / RECEIVED / CANCELLED
    created_by: Mapped[int | None] = mapped_column(ID)
    note: Mapped[str | None]


class StockTransferLine(TenantScoped, Base):
    __tablename__ = "stock_transfer_lines"
    tenant_fks = {"transfer_id": "stock_transfers", "variant_id": "product_variants"}
    transfer_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_number: Mapped[str | None] = mapped_column(String(60))
    qty: Mapped[Money]


class StockCount(TenantScoped, Base):
    __tablename__ = "stock_counts"
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[int] = mapped_column(ID)
    status: Mapped[Str16] = mapped_column(default="OPEN")
    counted_by: Mapped[int | None] = mapped_column(ID)
    reason: Mapped[str | None]


class StockCountLine(TenantScoped, Base):
    __tablename__ = "stock_count_lines"
    tenant_fks = {"count_id": "stock_counts", "variant_id": "product_variants"}
    count_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    expected: Mapped[Money0]
    counted: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))


class PurchaseOrder(TenantScoped, Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "po_number", name="uq_po_number"),)
    tenant_fks = {"supplier_id": "suppliers", "branch_id": "branches"}
    po_number: Mapped[Str40]
    supplier_id: Mapped[int | None] = mapped_column(ID)
    branch_id: Mapped[int] = mapped_column(ID)
    status: Mapped[Str30] = mapped_column(default="DRAFT")
    payment_status: Mapped[Str16] = mapped_column(default="UNPAID")  # derived from payments, never typed
    order_date: Mapped[date | None]
    expected_date: Mapped[date | None]
    due_date: Mapped[date | None]
    total_amount: Mapped[Money0]
    source: Mapped[Str16] = mapped_column(default="MANUAL")  # MANUAL / AI_DRAFT
    ai_conversation_id: Mapped[int | None] = mapped_column(ID)
    invoice_key: Mapped[str | None]
    notes: Mapped[str | None]
    created_by: Mapped[int | None] = mapped_column(ID)
    approved_by: Mapped[int | None] = mapped_column(ID)


class PurchaseOrderLine(TenantScoped, Base):
    __tablename__ = "purchase_order_lines"
    tenant_fks = {"po_id": "purchase_orders", "variant_id": "product_variants", "uom_id": "units_of_measure"}
    po_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    uom_id: Mapped[int | None] = mapped_column(ID)
    factor: Mapped[Factor]
    quantity: Mapped[Money]
    unit_price: Mapped[Money0]
    received_qty: Mapped[Money0]


class GoodsReceipt(TenantScoped, Base):
    """One row per receiving EVENT (a PO received in 3 deliveries = 3 rows, 3 ledger entries)."""

    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("tenant_id", "receipt_no", name="uq_receipt_no"),)
    tenant_fks = {"po_id": "purchase_orders"}
    po_id: Mapped[int | None] = mapped_column(ID)
    receipt_no: Mapped[Str40]
    total_value: Mapped[Money0]
    journal_entry_id: Mapped[int | None] = mapped_column(ID)
    received_by: Mapped[int | None] = mapped_column(ID)
    note: Mapped[str | None]


class GoodsReceiptLine(TenantScoped, Base):
    __tablename__ = "goods_receipt_lines"
    tenant_fks = {"receipt_id": "goods_receipts", "variant_id": "product_variants", "uom_id": "units_of_measure"}
    receipt_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    uom_id: Mapped[int | None] = mapped_column(ID)
    batch_number: Mapped[str | None] = mapped_column(String(60))
    expiry_date: Mapped[date | None]
    quantity: Mapped[Money]
    factor: Mapped[Factor]
    unit_cost: Mapped[Money0]


class SupplierPayment(TenantScoped, Base):
    __tablename__ = "supplier_payments"
    __table_args__ = (UniqueConstraint("tenant_id", "payment_no", name="uq_supplier_payment_no"),)
    tenant_fks = {"po_id": "purchase_orders"}
    po_id: Mapped[int] = mapped_column(ID)
    payment_no: Mapped[Str40]
    amount: Mapped[Money]
    paid_from_account_code: Mapped[Str16]
    payment_date: Mapped[date]
    reference: Mapped[str | None] = mapped_column(String(120))
    efd_receipt_key: Mapped[str | None]
    journal_entry_id: Mapped[int | None] = mapped_column(ID)
    paid_by: Mapped[int | None] = mapped_column(ID)


class SupplierLedgerEntry(TenantScoped, Base):
    __tablename__ = "supplier_ledger_entries"
    tenant_fks = {"supplier_id": "suppliers"}
    supplier_id: Mapped[int] = mapped_column(ID)
    entry_type: Mapped[Str30]  # OPENING_BALANCE / PURCHASE / PAYMENT / ADJUSTMENT
    amount: Mapped[Money]  # signed: + we owe more
    reference_type: Mapped[str | None] = mapped_column(String(40))
    reference_id: Mapped[int | None] = mapped_column(ID)
    occurred_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))


class StockRequest(TenantScoped, Base):
    __tablename__ = "stock_requests"
    __table_args__ = (UniqueConstraint("tenant_id", "request_no", name="uq_stock_request_no"),)
    request_no: Mapped[Str40]
    branch_id: Mapped[int | None] = mapped_column(ID)
    requested_by: Mapped[int | None] = mapped_column(ID)
    purpose: Mapped[str | None]
    status: Mapped[Str30] = mapped_column(default="PENDING")
    review_note: Mapped[str | None]
    reviewed_by: Mapped[int | None] = mapped_column(ID)
    reviewed_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class StockRequestLine(TenantScoped, Base):
    __tablename__ = "stock_request_lines"
    tenant_fks = {"request_id": "stock_requests", "variant_id": "product_variants"}
    request_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    qty_requested: Mapped[Money]
    qty_approved: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))


class DisposalRequest(TenantScoped, Base):
    """pending -> approved -> disposed (or rejected). Approval never moves stock; confirm does (legacy rule)."""

    __tablename__ = "disposal_requests"
    __table_args__ = (UniqueConstraint("tenant_id", "request_no", name="uq_disposal_no"),)
    request_no: Mapped[Str40]
    branch_id: Mapped[int | None] = mapped_column(ID)
    requested_by: Mapped[int | None] = mapped_column(ID)
    reason: Mapped[str | None]
    status: Mapped[Str30] = mapped_column(default="PENDING")
    review_note: Mapped[str | None]
    reviewed_by: Mapped[int | None] = mapped_column(ID)
    reviewed_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    disposed_by: Mapped[int | None] = mapped_column(ID)
    disposed_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class DisposalRequestLine(TenantScoped, Base):
    __tablename__ = "disposal_request_lines"
    tenant_fks = {"request_id": "disposal_requests", "variant_id": "product_variants", "batch_id": "inventory_batches"}
    request_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_id: Mapped[int | None] = mapped_column(ID)
    qty_requested: Mapped[Money]
    qty_approved: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))
    expiry_date: Mapped[date | None]


__all__ = [
    "MOVEMENT_TYPES", "StorageLocation", "Supplier", "InventoryBatch", "InventoryMovement", "StockLevel",
    "StockTransfer", "StockTransferLine", "StockCount", "StockCountLine", "PurchaseOrder", "PurchaseOrderLine",
    "GoodsReceipt", "GoodsReceiptLine", "SupplierPayment", "SupplierLedgerEntry", "StockRequest",
    "StockRequestLine", "DisposalRequest", "DisposalRequestLine",
]
_ = (Flag, Ref, Str30, Str255, JSON)
