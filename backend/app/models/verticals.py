"""Vertical tables (spec 6.6): restaurant, pharmacy, service, loyalty."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, Numeric, String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ID, UUID, Base, Flag, FlagOn, Money, Money0, Str16, Str30, Str60, Str120, TenantScoped


# ---------------- restaurant ----------------
class FloorPlan(TenantScoped, Base):
    __tablename__ = "floor_plans"
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[int] = mapped_column(ID)
    name: Mapped[Str60]
    layout_json: Mapped[dict | None] = mapped_column(JSON)


class DiningTable(TenantScoped, Base):
    __tablename__ = "dining_tables"
    __table_args__ = (UniqueConstraint("tenant_id", "floor_plan_id", "name", name="uq_dining_table_name"),)
    tenant_fks = {"floor_plan_id": "floor_plans"}
    floor_plan_id: Mapped[int] = mapped_column(ID)
    name: Mapped[Str30]
    section: Mapped[str | None] = mapped_column(String(40))
    shape: Mapped[Str16] = mapped_column(default="SQUARE")
    seats: Mapped[int] = mapped_column(default=2)
    x: Mapped[int] = mapped_column(default=0)
    y: Mapped[int] = mapped_column(default=0)
    status: Mapped[Str16] = mapped_column(default="FREE")  # FREE / SEATED / ORDERED / BILL / DIRTY
    status_since: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class KitchenStation(TenantScoped, Base):
    __tablename__ = "kitchen_stations"
    tenant_fks = {"branch_id": "branches"}
    branch_id: Mapped[int] = mapped_column(ID)
    name: Mapped[Str60]
    kind: Mapped[Str16] = mapped_column(default="PREP")  # PREP / EXPO
    printer_id: Mapped[int | None] = mapped_column(ID)
    is_active: Mapped[FlagOn]


class KdsRoutingRule(TenantScoped, Base):
    __tablename__ = "kds_routing_rules"
    tenant_fks = {"station_id": "kitchen_stations", "match_category_id": "categories"}
    station_id: Mapped[int] = mapped_column(ID)
    match_category_id: Mapped[int | None] = mapped_column(ID)
    match_order_type: Mapped[str | None] = mapped_column(String(16))
    priority: Mapped[int] = mapped_column(default=0)


class KitchenTicket(TenantScoped, Base):
    __tablename__ = "kitchen_tickets"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_kitchen_ticket_uuid"),)
    tenant_fks = {"sale_id": "sales", "station_id": "kitchen_stations"}
    sale_id: Mapped[int | None] = mapped_column(ID)
    station_id: Mapped[int] = mapped_column(ID)
    course_no: Mapped[int] = mapped_column(default=1)
    status: Mapped[Str16] = mapped_column(default="NEW")  # NEW / FIRED / STARTED / READY / BUMPED
    fire_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    started_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    bumped_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class KitchenTicketItem(TenantScoped, Base):
    __tablename__ = "kitchen_ticket_items"
    tenant_fks = {"ticket_id": "kitchen_tickets", "sale_line_id": "sale_lines"}
    ticket_id: Mapped[int] = mapped_column(ID)
    sale_line_id: Mapped[int | None] = mapped_column(ID)
    name: Mapped[Str120]
    qty: Mapped[Money]
    prep_seconds: Mapped[int | None]
    fire_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    status: Mapped[Str16] = mapped_column(default="NEW")


# ---------------- pharmacy ----------------
class Prescription(TenantScoped, Base):
    __tablename__ = "prescriptions"
    patient_name: Mapped[Str120]
    patient_phone: Mapped[str | None] = mapped_column(String(30))
    patient_age: Mapped[int | None]
    prescriber_name: Mapped[Str120]
    prescriber_reg_no: Mapped[str | None] = mapped_column(String(60))
    rx_number: Mapped[str | None] = mapped_column(String(60))
    issued_on: Mapped[date | None]
    image_key: Mapped[str | None]
    notes: Mapped[str | None]
    created_by: Mapped[int | None] = mapped_column(ID)


class ControlledSubstanceLog(TenantScoped, Base):
    """APPEND-ONLY register. Running balance is per (branch, variant, batch)."""

    __tablename__ = "controlled_substance_log"
    tenant_fks = {
        "branch_id": "branches", "variant_id": "product_variants", "batch_id": "inventory_batches",
        "sale_line_id": "sale_lines", "prescription_id": "prescriptions", "pharmacist_id": "users",
    }
    branch_id: Mapped[int] = mapped_column(ID)
    variant_id: Mapped[int] = mapped_column(ID)
    batch_id: Mapped[int | None] = mapped_column(ID)
    direction: Mapped[Str16]  # IN / OUT / ADJUST
    qty: Mapped[Money]
    running_balance: Mapped[Money]
    sale_line_id: Mapped[int | None] = mapped_column(ID)
    prescription_id: Mapped[int | None] = mapped_column(ID)
    pharmacist_id: Mapped[int | None] = mapped_column(ID)
    signed_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))


# ---------------- service / salon ----------------
class Service(TenantScoped, Base):
    __tablename__ = "services"
    tenant_fks = {"product_id": "products"}
    product_id: Mapped[int] = mapped_column(ID)
    duration_min: Mapped[int] = mapped_column(default=30)
    buffer_min: Mapped[int] = mapped_column(default=0)


class Appointment(TenantScoped, Base):
    __tablename__ = "appointments"
    __table_args__ = (UniqueConstraint("tenant_id", "client_uuid", name="uq_appointment_uuid"),)
    tenant_fks = {
        "branch_id": "branches", "customer_id": "customers", "staff_id": "users", "service_id": "services",
        "sale_id": "sales",
    }
    branch_id: Mapped[int] = mapped_column(ID)
    customer_id: Mapped[int | None] = mapped_column(ID)
    staff_id: Mapped[int] = mapped_column(ID)
    service_id: Mapped[int] = mapped_column(ID)
    starts_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    ends_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6))
    status: Mapped[Str16] = mapped_column(default="BOOKED")  # BOOKED / CHECKED_IN / DONE / NO_SHOW / CANCELLED
    sale_id: Mapped[int | None] = mapped_column(ID)
    client_uuid: Mapped[UUID | None] = mapped_column(nullable=True)


class CommissionRule(TenantScoped, Base):
    __tablename__ = "commission_rules"
    tenant_fks = {"staff_id": "users", "service_id": "services"}
    staff_id: Mapped[int | None] = mapped_column(ID)
    service_id: Mapped[int | None] = mapped_column(ID)
    category_id: Mapped[int | None] = mapped_column(ID)
    type: Mapped[Str16]  # FLAT / PERCENT / TIERED
    rate: Mapped[Decimal | None] = mapped_column(Numeric(19, 4))
    tiers_json: Mapped[list | None] = mapped_column(JSON)  # [{"from": "0", "rate": "10"}, ...] percent by sales value
    effective_from: Mapped[date | None]
    effective_to: Mapped[date | None]


class StaffCommission(TenantScoped, Base):
    __tablename__ = "staff_commissions"
    __table_args__ = (UniqueConstraint("tenant_id", "sale_line_id", "staff_id", name="uq_staff_commission_line"),)
    tenant_fks = {"staff_id": "users", "sale_line_id": "sale_lines"}
    staff_id: Mapped[int] = mapped_column(ID)
    sale_line_id: Mapped[int] = mapped_column(ID)
    base_amount: Mapped[Money0]
    amount: Mapped[Money0]
    tip_amount: Mapped[Money0]
    period: Mapped[Str16]  # YYYY-MM


# ---------------- loyalty ----------------
class LoyaltyLedger(TenantScoped, Base):
    __tablename__ = "loyalty_ledger"
    tenant_fks = {"customer_id": "customers", "sale_id": "sales"}
    customer_id: Mapped[int] = mapped_column(ID)
    points: Mapped[int]
    sale_id: Mapped[int | None] = mapped_column(ID)
    reason: Mapped[str | None] = mapped_column(String(60))


__all__ = [
    "FloorPlan", "DiningTable", "KitchenStation", "KdsRoutingRule", "KitchenTicket", "KitchenTicketItem",
    "Prescription", "ControlledSubstanceLog", "Service", "Appointment", "CommissionRule", "StaffCommission",
    "LoyaltyLedger",
]
_ = (Flag, Money0)
