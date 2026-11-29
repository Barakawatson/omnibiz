"""Sales, payments, customers, shifts (spec 6.5)."""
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
    Rate0,
    Str16,
    Str30,
    Str40,
    Str60,
    Str120,
    Str255,
    TenantScoped,
)


class Customer(TenantScoped, Base):
    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("tenant_id", "phone_e164", name="uq_customer_phone"),)
    tenant_fks = {"price_list_id": "price_lists"}
    name: Mapped[Str120]
    phone_e164: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None]
    tin: Mapped[str | None] = mapped_column(String(30))
    address: Mapped[str | None]
    customer_group: Mapped[str | None] = mapped_column(String(40))
    price_list_id: Mapped[int | None] = mapped_column(ID)
    loyalty_points: Mapped[int] = mapped_column(default=0)
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class CustomerAccount(TenantScoped, Base):
    """Credit/AR account (wholesale). Works offline against a cached limit and balance."""

    __tablename__ = "customer_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "customer_id", name="uq_customer_account"),)
    tenant_fks = {"customer_id": "customers"}
    customer_id: Mapped[int] = mapped_column(ID)
    credit_limit: Mapped[Money0]
    payment_terms_days: Mapped[int] = mapped_column(default=30)
    status: Mapped[Str16] = mapped_column(default="ACTIVE")


class CustomerLedgerEntry(TenantScoped, Base):
    __tablename__ = "customer_ledger_entries"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_customer_ledger_uuid"),)
    tenant_fks = {"account_id": "customer_accounts", "sale_id": "sales"}
    account_id: Mapped[int] = mapped_column(ID)
    entry_type: Mapped[Str30]  # CHARGE / PAYMENT / ADJUSTMENT / OPENING_BALANCE
    amount: Mapped[Money]  # signed: + customer owes more
    sale_id: Mapped[int | None] = mapped_column(ID)
    payment_ref: Mapped[str | None] = mapped_column(String(120))
    occurred_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class Shift(TenantScoped, Base):
    __tablename__ = "shifts"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_shift_uuid"),)
    tenant_fks = {"branch_id": "branches", "device_id": "devices", "opened_by": "users"}
    branch_id: Mapped[int] = mapped_column(ID)
    device_id: Mapped[int] = mapped_column(ID)
    opened_by: Mapped[int | None] = mapped_column(ID)
    opening_float: Mapped[Money0]
    opened_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    closed_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    expected_cash: Mapped[Money0]
    counted_cash: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))
    variance: Mapped[Money0]
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class Sale(TenantScoped, Base):
    __tablename__ = "sales"
    __table_args__ = (
        UniqueConstraint("tenant_id", "client_receipt_id", name="uq_sale_client_receipt"),  # idempotency (A2)
        UniqueConstraint("tenant_id", "receipt_number", name="uq_sale_receipt_number"),
    )
    tenant_fks = {
        "branch_id": "branches", "device_id": "devices", "shift_id": "shifts", "customer_id": "customers",
        "cashier_id": "users", "price_list_id": "price_lists",
    }
    branch_id: Mapped[int] = mapped_column(ID)
    device_id: Mapped[int | None] = mapped_column(ID)
    shift_id: Mapped[int | None] = mapped_column(ID)
    client_receipt_id: Mapped[UUID]
    receipt_number: Mapped[Str60]
    channel: Mapped[Str16] = mapped_column(default="IN_STORE")
    order_type: Mapped[Str16] = mapped_column(default="COUNTER")  # COUNTER / DINE_IN / TAKEAWAY / DELIVERY
    table_id: Mapped[int | None] = mapped_column(ID)
    customer_id: Mapped[int | None] = mapped_column(ID)
    customer_name: Mapped[str | None] = mapped_column(String(150))
    customer_phone: Mapped[str | None] = mapped_column(String(30))
    customer_tin: Mapped[str | None] = mapped_column(String(30))
    customer_address: Mapped[str | None]
    customer_email: Mapped[str | None]
    cashier_id: Mapped[int | None] = mapped_column(ID)
    cashier_name: Mapped[str | None] = mapped_column(String(100))
    department_key: Mapped[str | None] = mapped_column(String(32))
    price_list_id: Mapped[int | None] = mapped_column(ID)
    subtotal: Mapped[Money0]
    discount_total: Mapped[Money0]
    tax_total: Mapped[Money0]
    total: Mapped[Money0]
    total_cost: Mapped[Money0]
    gross_profit: Mapped[Money0]
    amount_paid: Mapped[Money0]
    change_due: Mapped[Money0]
    payment_method: Mapped[Str30] = mapped_column(default="CASH")  # single method or 'SPLIT'
    status: Mapped[Str30] = mapped_column(default="COMPLETED")
    void_reason: Mapped[str | None]
    voided_by: Mapped[int | None] = mapped_column(ID)
    voided_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    note: Mapped[str | None]
    client_created_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    synced_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    source: Mapped[Str30] = mapped_column(default="POS_SYNC")  # POS_SYNC / ONLINE / LEGACY_MIGRATION
    sync_flags: Mapped[list | None] = mapped_column(JSON)  # NEGATIVE_STOCK / PRICE_DRIFT / CREDIT_LIMIT_EXCEEDED ...
    fiscal_status: Mapped[str | None] = mapped_column(String(16))


class SaleLine(TenantScoped, Base):
    __tablename__ = "sale_lines"
    tenant_fks = {
        "sale_id": "sales", "variant_id": "product_variants", "uom_id": "units_of_measure",
        "tax_class_id": "tax_classes", "staff_id": "users",
    }
    sale_id: Mapped[int] = mapped_column(ID)
    line_no: Mapped[int]
    variant_id: Mapped[int] = mapped_column(ID)
    name_snapshot: Mapped[Str255]
    barcode: Mapped[str | None] = mapped_column(String(80))
    department_key: Mapped[str | None] = mapped_column(String(32))
    uom_id: Mapped[int | None] = mapped_column(ID)
    unit_conversion_factor: Mapped[Factor]
    quantity: Mapped[Money]
    base_quantity: Mapped[Money]
    unit_price: Mapped[Money0]
    unit_cost: Mapped[Money0]
    line_discount: Mapped[Money0]
    tax_class_id: Mapped[int | None] = mapped_column(ID)
    tax_rate: Mapped[Rate0]
    tax_amount: Mapped[Money0]
    line_total: Mapped[Money0]
    seat_no: Mapped[int | None]
    course_no: Mapped[int | None]
    staff_id: Mapped[int | None] = mapped_column(ID)  # provider, for commissions
    prescription_id: Mapped[int | None] = mapped_column(ID)


class SaleLineModifier(TenantScoped, Base):
    __tablename__ = "sale_line_modifiers"
    tenant_fks = {"sale_line_id": "sale_lines", "option_id": "modifier_options"}
    sale_line_id: Mapped[int] = mapped_column(ID)
    option_id: Mapped[int | None] = mapped_column(ID)
    name_snapshot: Mapped[Str120]
    price_delta: Mapped[Money0]
    qty: Mapped[int] = mapped_column(default=1)


class SaleLineBatch(TenantScoped, Base):
    __tablename__ = "sale_line_batches"
    tenant_fks = {"sale_line_id": "sale_lines", "batch_id": "inventory_batches"}
    sale_line_id: Mapped[int] = mapped_column(ID)
    batch_id: Mapped[int] = mapped_column(ID)
    base_qty: Mapped[Money]
    unit_cost: Mapped[Money0]
    override_reason: Mapped[str | None] = mapped_column(String(120))


class SalePayment(TenantScoped, Base):
    __tablename__ = "sale_payments"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_sale_payment_uuid"),)
    tenant_fks = {"sale_id": "sales"}
    sale_id: Mapped[int] = mapped_column(ID)
    method: Mapped[Str30]  # CASH / MOBILE_MONEY / CARD / BANK_TRANSFER / ON_ACCOUNT / LOYALTY / VOUCHER
    provider: Mapped[str | None] = mapped_column(String(30))
    amount: Mapped[Money]
    reference: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[Str16] = mapped_column(default="CAPTURED")  # PENDING / CAPTURED / FAILED / REFUNDED
    matched_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class MobileMoneyEvent(TenantScoped, Base):
    """C2B callbacks, used to match offline-recorded confirmation codes after the fact."""

    __tablename__ = "mobile_money_events"
    __table_args__ = (UniqueConstraint("tenant_id", "provider", "reference", name="uq_mm_event_ref"),)
    provider: Mapped[Str30]
    reference: Mapped[Str60]
    msisdn_hash: Mapped[str | None] = mapped_column(String(64))
    amount: Mapped[Money]
    raw_payload: Mapped[dict | None] = mapped_column(JSON)
    matched_payment_id: Mapped[int | None] = mapped_column(ID)
    occurred_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))


class Refund(TenantScoped, Base):
    __tablename__ = "refunds"
    tenant_fks = {"sale_id": "sales"}
    sale_id: Mapped[int] = mapped_column(ID)
    reason: Mapped[str | None]
    total: Mapped[Money0]
    created_by: Mapped[int | None] = mapped_column(ID)
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class RefundLine(TenantScoped, Base):
    __tablename__ = "refund_lines"
    tenant_fks = {"refund_id": "refunds", "sale_line_id": "sale_lines"}
    refund_id: Mapped[int] = mapped_column(ID)
    sale_line_id: Mapped[int] = mapped_column(ID)
    base_qty: Mapped[Money]
    amount: Mapped[Money]


class ParkedCart(TenantScoped, Base):
    __tablename__ = "parked_carts"
    tenant_fks = {"device_id": "devices", "cashier_id": "users"}
    device_id: Mapped[int | None] = mapped_column(ID)
    cashier_id: Mapped[int | None] = mapped_column(ID)
    label: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[Str16] = mapped_column(default="HELD")
    cart_json: Mapped[dict | None] = mapped_column(JSON)
    legacy_cart_json: Mapped[dict | None] = mapped_column(JSON)
    expired_reason: Mapped[str | None] = mapped_column(String(40))
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class CancelledCart(TenantScoped, Base):
    __tablename__ = "cancelled_carts"
    tenant_fks = {"device_id": "devices", "cashier_id": "users"}
    device_id: Mapped[int | None] = mapped_column(ID)
    cashier_id: Mapped[int | None] = mapped_column(ID)
    source: Mapped[Str16] = mapped_column(default="LIVE_CART")
    held_since: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    reason_code: Mapped[Str40]
    reason_detail: Mapped[str | None]
    itemized_cart_json: Mapped[dict | None] = mapped_column(JSON)
    item_count: Mapped[int] = mapped_column(default=0)
    total_value: Mapped[Money0]


class DayClose(TenantScoped, Base):
    __tablename__ = "day_closes"
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "close_date", name="uq_day_close"),)
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[int] = mapped_column(ID)
    close_date: Mapped[date]
    opening_float: Mapped[Money0]
    sales_count: Mapped[int] = mapped_column(default=0)
    voided_count: Mapped[int] = mapped_column(default=0)
    gross_sales: Mapped[Money0]
    discounts: Mapped[Money0]
    tax_collected: Mapped[Money0]
    net_sales: Mapped[Money0]
    cost_of_sales: Mapped[Money0]
    gross_profit: Mapped[Money0]
    cash_sales: Mapped[Money0]
    mobile_sales: Mapped[Money0]
    bank_sales: Mapped[Money0]
    card_sales: Mapped[Money0]
    cash_expenses: Mapped[Money0]
    expected_cash: Mapped[Money0]
    counted_cash: Mapped[Money0]
    variance: Mapped[Money0]
    legacy_breakdown: Mapped[dict | None] = mapped_column(JSON)
    notes: Mapped[str | None]
    closed_by: Mapped[int | None] = mapped_column(ID)
    closed_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))


class DayCloseDepartment(TenantScoped, Base):
    __tablename__ = "day_close_departments"
    __table_args__ = (UniqueConstraint("tenant_id", "close_id", "dept_key", name="uq_close_dept"),)
    tenant_fks = {"close_id": "day_closes"}
    close_id: Mapped[int] = mapped_column(ID)
    dept_key: Mapped[str] = mapped_column(String(32))
    dept_name: Mapped[Str60]
    sales: Mapped[Money0]


class FiscalReceipt(TenantScoped, Base):
    __tablename__ = "fiscal_receipts"
    tenant_fks = {"sale_id": "sales"}
    sale_id: Mapped[int] = mapped_column(ID)
    provider: Mapped[Str30]
    status: Mapped[Str16] = mapped_column(default="QUEUED")
    fiscal_number: Mapped[str | None] = mapped_column(String(60))
    verification_code: Mapped[str | None] = mapped_column(String(60))
    qr_payload: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None]


__all__ = [
    "Customer", "CustomerAccount", "CustomerLedgerEntry", "Shift", "Sale", "SaleLine", "SaleLineModifier",
    "SaleLineBatch", "SalePayment", "MobileMoneyEvent", "Refund", "RefundLine", "ParkedCart", "CancelledCart",
    "DayClose", "DayCloseDepartment", "FiscalReceipt",
]
_ = (Flag, FlagOn)
