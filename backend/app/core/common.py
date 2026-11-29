"""Shared domain errors, numbering, audit and settings helpers."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import current_context, require_tenant_id
from app.models.identity import AuditLog, Counter, TenantSetting


class DomainError(Exception):
    """Base for errors the API turns into 4xx with a message the client can show."""

    status_code = 400
    code = "domain_error"

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra


class NotFound(DomainError):
    status_code = 404
    code = "not_found"


class Forbidden(DomainError):
    status_code = 403
    code = "forbidden"


class Conflict(DomainError):
    status_code = 409
    code = "conflict"


class InsufficientStock(DomainError):
    status_code = 409
    code = "insufficient_stock"


class QuotaExceeded(DomainError):
    status_code = 429
    code = "quota_exceeded"


async def next_number(session: AsyncSession, key: str, prefix: str, width: int = 6) -> str:
    """Per-tenant sequence, e.g. PO-000001. Row-locked so concurrent callers never collide."""
    for _ in range(3):
        row = (
            await session.execute(select(Counter).where(Counter.key == key).with_for_update())
        ).scalar_one_or_none()
        if row is not None:
            row.value += 1
            await session.flush()
            return f"{prefix}{row.value:0{width}d}"
        try:
            async with session.begin_nested():
                session.add(Counter(key=key, value=0))
                await session.flush()
        except IntegrityError:
            pass  # someone else created it first; loop and lock theirs
    raise RuntimeError(f"could not allocate counter {key}")


async def audit(
    session: AsyncSession,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    details: dict[str, Any] | None = None,
    user_id: int | None = None,
    branch_id: int | None = None,
) -> None:
    ctx = current_context()
    session.add(
        AuditLog(
            tenant_id=require_tenant_id(),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details_json=details,
            user_id=user_id if user_id is not None else (ctx.user_id if ctx else None),
            actor_user_id=ctx.impersonator_id if ctx else None,
            branch_id=branch_id if branch_id is not None else (ctx.branch_id if ctx else None),
        )
    )


async def get_setting(session: AsyncSession, key: str, default: str | None = None) -> str | None:
    row = (await session.execute(select(TenantSetting).where(TenantSetting.key == key))).scalar_one_or_none()
    return row.value if row is not None else default


async def set_setting(session: AsyncSession, key: str, value: str, value_type: str = "string") -> None:
    row = (await session.execute(select(TenantSetting).where(TenantSetting.key == key))).scalar_one_or_none()
    if row is None:
        session.add(TenantSetting(key=key, value=value, value_type=value_type))
    else:
        row.value = value
    await session.flush()
