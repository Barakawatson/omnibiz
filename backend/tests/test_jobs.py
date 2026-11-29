"""End-of-day owner summary: numbers from reports, narrative from Claude, graceful fallback, scheduling by tenant timezone."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai_copilot import jobs
from app.core.common import set_setting
from app.models.platform import AiQuotaPeriod, Tenant
from app.verticals import register_all
from tests.test_ai import FakeClient, resp, text
from tests.test_sales_sync import make_item, sale_payload, sync

register_all()


class Capture:
    def __init__(self) -> None:
        self.sent: list[tuple[str, int, str]] = []

    async def send(self, channel: str, tenant_id: int, body: str) -> None:
        self.sent.append((channel, tenant_id, body))


async def scheduled_shop(make_shop, maker, when="21:00"):  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    vid = await make_item(maker, shop, stock="10")
    await sync(maker, sale_payload(vid, qty="2", pay="2000", at=datetime.utcnow()))
    async with maker() as s:
        await set_setting(s, "owner_summary_channel", "whatsapp")
        await set_setting(s, "owner_summary_time", when)
        await s.commit()
    return shop


@pytest.mark.asyncio
async def test_summary_uses_claude_narrative_and_meters_it(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await scheduled_shop(make_shop, maker)
    client, out = FakeClient(resp([text("Great day: 1 sale worth 2,000.")], inp=800, out=100)), Capture()
    body = await jobs.run_eod_summary(maker, shop.tenant_id, client, out)
    assert body == "Great day: 1 sale worth 2,000." and out.sent == [("whatsapp", shop.tenant_id, body)]
    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5" and "2000.0000" in call["messages"][0]["content"]  # the data it was given
    async with maker() as s:
        row = (await s.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == shop.tenant_id))).scalar_one()
        assert row.credits_used >= 1 and row.credits_reserved == 0  # metered like any AI call


@pytest.mark.asyncio
async def test_summary_still_arrives_when_ai_is_off_or_over_quota_or_failing(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await scheduled_shop(make_shop, maker)
    out = Capture()
    async with maker() as s:
        (await s.get(Tenant, shop.tenant_id)).ai_enabled = False
        await s.commit()
    body = await jobs.run_eod_summary(maker, shop.tenant_id, FakeClient(), out)  # AI off: template, no model call
    assert "end of day: 1 sales" in body and "revenue 2000.0000" in body
    async with maker() as s:
        (await s.get(Tenant, shop.tenant_id)).ai_enabled = True
        q = (await s.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == shop.tenant_id))).scalar_one()
        q.credits_limit = 0
        await s.commit()
    boom = FakeClient()
    assert "end of day" in await jobs.run_eod_summary(maker, shop.tenant_id, boom, out) and boom.calls == []  # over quota
    async with maker() as s:
        q = (await s.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == shop.tenant_id))).scalar_one()
        q.credits_limit = 1000
        await s.commit()

    class Failing(FakeClient):
        def __init__(self) -> None:
            super().__init__()

            async def create(**kw: object) -> None:
                raise RuntimeError("provider down")

            self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))

    assert "end of day" in await jobs.run_eod_summary(maker, shop.tenant_id, Failing(), out)  # model error: template
    async with maker() as s:
        q = (await s.execute(select(AiQuotaPeriod).where(AiQuotaPeriod.tenant_id == shop.tenant_id))).scalar_one()
        assert q.credits_reserved == 0  # reservation released on every path
    assert len(out.sent) == 3


@pytest.mark.asyncio
async def test_nothing_is_sent_unless_the_owner_scheduled_it(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    out = Capture()
    assert await jobs.run_eod_summary(maker, shop.tenant_id, FakeClient(), out) is None and out.sent == []


@pytest.mark.asyncio
async def test_due_tenants_follow_each_tenants_own_timezone(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await scheduled_shop(make_shop, maker, "21:00")  # Africa/Dar_es_Salaam = UTC+3
    at_18_utc = datetime(2026, 11, 20, 18, 5)  # = 21:05 in Dar
    assert shop.tenant_id in await jobs.due_tenants(maker, at_18_utc)
    assert shop.tenant_id not in await jobs.due_tenants(maker, at_18_utc + timedelta(hours=1))
