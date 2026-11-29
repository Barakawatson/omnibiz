"""Wire format for POST /api/v1/sales/sync (spec 8.3). Money travels as strings; floats are never produced."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

PaymentMethod = Literal["CASH", "MOBILE_MONEY", "CARD", "BANK_TRANSFER", "ON_ACCOUNT"]


class ModifierPayload(BaseModel):
    option_id: int | None = None
    name: str
    price_delta: Decimal = Decimal("0")
    qty: int = 1


class BatchOverride(BaseModel):
    batch_id: int
    reason: str = Field(min_length=3)


class LinePayload(BaseModel):
    variant_id: int
    uom_id: int | None = None
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal | None = None  # price the customer was actually charged, per uom (client's figure stands, D5)
    line_discount: Decimal = Field(default=Decimal("0"), ge=0)
    seat_no: int | None = None
    course_no: int | None = None
    staff_id: int | None = None
    prescription_id: int | None = None
    batch_override: BatchOverride | None = None
    modifiers: list[ModifierPayload] = []


class PaymentPayload(BaseModel):
    method: PaymentMethod
    amount: Decimal = Field(gt=0)
    provider: str | None = None
    reference: str | None = None
    status: Literal["CAPTURED", "PENDING"] = "CAPTURED"  # PENDING = offline M-Pesa code awaiting C2B match
    client_uuid: uuid.UUID | None = None


class SalePayload(BaseModel):
    client_receipt_id: uuid.UUID
    receipt_number: str = Field(min_length=1, max_length=60)
    client_created_at: datetime
    lines: list[LinePayload] = Field(min_length=1)
    payments: list[PaymentPayload] = Field(min_length=1)
    order_discount: Decimal = Field(default=Decimal("0"), ge=0)
    customer_id: int | None = None
    price_list_id: int | None = None
    order_type: Literal["COUNTER", "DINE_IN", "TAKEAWAY", "DELIVERY"] = "COUNTER"
    table_id: int | None = None
    shift_id: int | None = None
    note: str | None = None
    claimed_total: Decimal | None = None  # the total the till displayed; mismatch is flagged, never trusted


class SyncRequest(BaseModel):
    batch_uuid: uuid.UUID
    sales: list[SalePayload] = Field(min_length=1, max_length=50)


class SaleResult(BaseModel):
    client_receipt_id: uuid.UUID
    status: Literal["CREATED", "DUPLICATE", "REJECTED"]
    sale_id: int | None = None
    flags: list[str] = []
    server_total: Decimal | None = None
    error: str | None = None


class SyncResponse(BaseModel):
    batch_uuid: uuid.UUID
    results: list[SaleResult]


class VoidRequest(BaseModel):
    reason: str = Field(min_length=3)


class RefundLinePayload(BaseModel):
    sale_line_id: int
    quantity: Decimal = Field(gt=0)  # in the line's own uom


class RefundRequest(BaseModel):
    lines: list[RefundLinePayload] = Field(min_length=1)
    reason: str = Field(min_length=3)
    refund_method: PaymentMethod = "CASH"
    client_uuid: uuid.UUID | None = None
