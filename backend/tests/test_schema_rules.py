"""CLAUDE.md sections 2/3: structural rules that make cross-tenant leakage and float money impossible."""
import pytest
from sqlalchemy import Double, Float, text
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app.core.tenancy import MIXED_TABLES, PLATFORM_TABLES
from app.models.base import Base


def test_every_table_is_classified() -> None:
    names = set(Base.metadata.tables)
    assert PLATFORM_TABLES <= names and MIXED_TABLES <= names


def test_no_float_or_double_columns_in_models() -> None:
    bad = [
        f"{t.name}.{c.name}" for t in Base.metadata.tables.values() for c in t.columns
        if isinstance(c.type, (Float, Double, mysql.FLOAT, mysql.DOUBLE))
    ]
    assert not bad, f"FLOAT/DOUBLE is forbidden (CLAUDE.md section 3): {bad}"


@pytest.mark.asyncio
async def test_no_float_or_double_columns_in_database(maker) -> None:  # type: ignore[no-untyped-def]
    async with maker() as s:
        rows = (await s.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND data_type IN ('float','double')"
        ))).all()
    assert rows == []


def test_every_tenant_table_has_tenant_id_unique_key_and_composite_fks() -> None:
    problems: list[str] = []
    for t in Base.metadata.tables.values():
        if t.name in PLATFORM_TABLES:
            continue
        if "tenant_id" not in t.columns:
            problems.append(f"{t.name}: no tenant_id")
            continue
        if t.name not in MIXED_TABLES and t.columns["tenant_id"].nullable:
            problems.append(f"{t.name}: tenant_id must be NOT NULL")
        uniques = [tuple(c.name for c in u.columns) for u in t.constraints if u.__class__.__name__ == "UniqueConstraint"]
        if t.name != "refresh_tokens" and ("tenant_id", "id") not in uniques:
            problems.append(f"{t.name}: missing UNIQUE(tenant_id, id)")
        for fk in t.foreign_key_constraints:
            target = fk.referred_table.name
            if target in PLATFORM_TABLES:
                continue
            cols = [c.name for c in fk.columns]
            if len(cols) != 2 or cols[0] != "tenant_id":
                problems.append(f"{t.name}: FK to {target} is not composite on tenant_id: {cols}")
    assert not problems, "\n".join(problems)


@pytest.mark.asyncio
async def test_append_only_tables_reject_update_and_delete(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    async with maker() as s:
        await s.execute(text(
            "INSERT INTO audit_log (tenant_id, action, created_at, updated_at) "
            "VALUES (:t, 'x', NOW(6), NOW(6))"), {"t": shop.tenant_id})
        await s.commit()
    for sql in ("UPDATE audit_log SET action='y' WHERE tenant_id=:t", "DELETE FROM audit_log WHERE tenant_id=:t"):
        async with maker() as s:
            with pytest.raises(DBAPIError, match="append-only"):
                await s.execute(text(sql), {"t": shop.tenant_id})
    _ = create_async_engine
