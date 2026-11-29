"""Declarative base, shared column types and the TenantScoped mixin.

Design notes (spec section 4.1 / 6):
* every tenant table: tenant_id NOT NULL, UNIQUE(tenant_id, id), composite FKs (tenant_id, x_id)
* money DECIMAL(19,4), quantity DECIMAL(19,4), rate DECIMAL(7,4), UOM factor DECIMAL(19,6)
* NEVER FLOAT/DOUBLE (tests/test_schema_rules.py enforces it)
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, ClassVar

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Numeric,
    String,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.security import utcnow

ID = mysql.BIGINT(unsigned=True)


class BinaryUUID(TypeDecorator[uuid.UUID]):
    """uuid.UUID <-> BINARY(16) (spec: client_uuid BINARY(16))."""

    impl = mysql.BINARY(16)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> bytes | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = uuid.UUID(value)
        return value.bytes

    def process_result_value(self, value: Any, dialect: Any) -> uuid.UUID | None:
        return None if value is None else uuid.UUID(bytes=bytes(value))


# ---- reusable annotated column types ---------------------------------------
PK = Annotated[int, mapped_column(ID, primary_key=True, autoincrement=True)]
Ref = Annotated[int, mapped_column(ID)]  # an id-valued column (FK added via tenant_fks)
Rate = Annotated[Decimal, mapped_column(Numeric(7, 4))]
Factor = Annotated[Decimal, mapped_column(Numeric(19, 6), default=Decimal("1"), server_default="1")]
Money = Annotated[Decimal, mapped_column(Numeric(19, 4))]
Money0 = Annotated[Decimal, mapped_column(Numeric(19, 4), default=Decimal("0"), server_default="0")]
Rate0 = Annotated[Decimal, mapped_column(Numeric(7, 4), default=Decimal("0"), server_default="0")]
Str16 = Annotated[str, mapped_column(String(16))]
Str30 = Annotated[str, mapped_column(String(30))]
Str40 = Annotated[str, mapped_column(String(40))]
Str60 = Annotated[str, mapped_column(String(60))]
Str120 = Annotated[str, mapped_column(String(120))]
Str255 = Annotated[str, mapped_column(String(255))]
Flag = Annotated[bool, mapped_column(Boolean, default=False, server_default="0")]
FlagOn = Annotated[bool, mapped_column(Boolean, default=True, server_default="1")]
DtNow = Annotated[datetime, mapped_column(mysql.DATETIME(fsp=6), default=utcnow)]
UUID = Annotated[uuid.UUID, mapped_column(BinaryUUID)]


def _as_list(v: Any) -> list[Any]:
    if v is None:
        return []
    return list(v) if isinstance(v, (tuple, list)) else [v]


def _n(prefix: str, *parts: str) -> str:
    """MySQL identifiers max 64 chars: truncate with a stable hash suffix when needed."""
    raw = "_".join((prefix, *parts))
    if len(raw) <= 60:
        return raw
    return raw[:50] + "_" + hashlib.sha1(raw.encode()).hexdigest()[:8]  # noqa: S324 - not security


class Base(DeclarativeBase):
    type_annotation_map = {
        Decimal: Numeric(19, 4),
        datetime: mysql.DATETIME(fsp=6),
        date: Date,
        str: String(255),
        bool: Boolean,
        dict: JSON,
        list: JSON,
        uuid.UUID: BinaryUUID,
    }

    # Declare composite tenant FKs as {column: target_table} on the subclass.
    tenant_fks: ClassVar[dict[str, str]] = {}

    def __init_subclass__(cls, **kw: Any) -> None:
        tn = cls.__dict__.get("__tablename__")
        if tn:
            extra = _as_list(cls.__dict__.get("__table_args__"))
            cons = [a for a in extra if not isinstance(a, dict)]
            opts = [a for a in extra if isinstance(a, dict)]
            if not cls.__dict__.get("platform_table"):
                cons.append(UniqueConstraint("tenant_id", "id", name=_n("uq_tid", tn)))
            for col, target in (cls.__dict__.get("tenant_fks") or {}).items():
                cons.append(
                    ForeignKeyConstraint(
                        ["tenant_id", col], [f"{target}.tenant_id", f"{target}.id"], name=_n("fk", tn, col)
                    )
                )
            cls.__table_args__ = (*cons, *opts)
        super().__init_subclass__(**kw)


class TenantScoped:
    """Mixin: id + tenant_id + audit timestamps. The ORM guard keys off this class."""

    id: Mapped[PK]
    tenant_id: Mapped[int] = mapped_column(ID, ForeignKey("tenants.id"), nullable=False)
    created_at: Mapped[DtNow]
    updated_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=6), default=utcnow, onupdate=utcnow)
