"""AI credit quota: reserve before every call, settle from real usage after (spec 4.3 / 7.2).

1 credit = 1/1000 USD of model cost, computed from token usage x ai_model_prices, so swapping models never breaks
quotas. Reservation and settlement run in their OWN short transactions (committed immediately) so concurrent
requests see each other's reservations and a failed call can't leak a reservation (settle always runs).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.common import QuotaExceeded
from app.core.money import D
from app.core.security import utcnow
from app.models.platform import AiModelPrice, AiQuotaPeriod, Plan, Tenant


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens


def usage_from_response(resp: object) -> Usage:
    u = getattr(resp, "usage", None)
    return Usage(
        input_tokens=int(getattr(u, "input_tokens", 0) or 0),
        output_tokens=int(getattr(u, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
    )


async def price_for(session: AsyncSession, model: str) -> AiModelPrice:
    p = (await session.execute(
        select(AiModelPrice).where(AiModelPrice.model_id == model).order_by(AiModelPrice.effective_from.desc()))).scalars().first()
    if p is None:
        raise QuotaExceeded(f"No price configured for model {model}; AI is disabled until the platform sets one")
    return p


def credits_for(usage: Usage, price: AiModelPrice) -> int:
    """USD cost x 1000, rounded UP (never under-bill). Pure function."""
    usd = (
        D(usage.input_tokens) * price.input_per_mtok + D(usage.output_tokens) * price.output_per_mtok
        + D(usage.cache_read_tokens) * price.cache_read_per_mtok + D(usage.cache_write_tokens) * price.cache_write_per_mtok
    ) / D(1_000_000)
    return max(0, math.ceil(usd * 1000))


async def _period(session: AsyncSession, tenant_id: int) -> AiQuotaPeriod:
    key = utcnow().strftime("%Y-%m")
    row = (await session.execute(select(AiQuotaPeriod).where(
        AiQuotaPeriod.tenant_id == tenant_id, AiQuotaPeriod.period == key).with_for_update())).scalar_one_or_none()
    if row is None:
        tenant = await session.get(Tenant, tenant_id)
        plan = await session.get(Plan, tenant.plan_id) if tenant and tenant.plan_id else None
        row = AiQuotaPeriod(tenant_id=tenant_id, period=key, credits_limit=plan.ai_credits_monthly if plan else 0)
        session.add(row)
        await session.flush()
    return row


async def reserve(maker: async_sessionmaker[AsyncSession], tenant_id: int, credits: int) -> None:
    async with maker() as s:
        tenant = await s.get(Tenant, tenant_id)
        if tenant is None or not tenant.ai_enabled or tenant.status != "ACTIVE":
            raise QuotaExceeded("The AI Store Manager is not enabled for this business")
        row = await _period(s, tenant_id)
        if row.credits_used + row.credits_reserved + credits > row.credits_limit:
            raise QuotaExceeded("This month's AI credits are used up. Ask your platform admin to top up.",
                                used=row.credits_used, limit=row.credits_limit)
        row.credits_reserved += credits
        await s.commit()


async def settle(maker: async_sessionmaker[AsyncSession], tenant_id: int, reserved: int, actual: int) -> None:
    async with maker() as s:
        row = await _period(s, tenant_id)
        row.credits_reserved = max(0, row.credits_reserved - reserved)
        row.credits_used += actual
        await s.commit()


async def status(session: AsyncSession, tenant_id: int) -> dict[str, int]:
    row = await _period(session, tenant_id)
    return {"limit": row.credits_limit, "used": row.credits_used, "reserved": row.credits_reserved,
            "remaining": max(0, row.credits_limit - row.credits_used - row.credits_reserved)}
