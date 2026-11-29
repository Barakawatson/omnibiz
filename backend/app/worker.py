"""Celery worker + beat schedule. Run:  celery -A app.worker worker -B -l info

The hourly beat finds tenants whose owner-summary hour has arrived (per tenant timezone) and sends each one.
Heavier proactive jobs (reorder radar, expiry digest) follow the same shape: build data with report services,
create PROPOSALS (never writes), notify.
"""
from __future__ import annotations

import asyncio

from celery import Celery

from app.core.config import get_settings
from app.core.security import utcnow

celery_app = Celery("omnibiz", broker=get_settings().redis_url, backend=get_settings().redis_url)
celery_app.conf.beat_schedule = {
    "owner-summaries-hourly": {"task": "omnibiz.owner_summaries", "schedule": 3600.0},
}


@celery_app.task(name="omnibiz.owner_summaries")
def owner_summaries() -> int:
    import app.models  # noqa: F401
    from app.ai_copilot import jobs
    from app.ai_copilot.agent import get_client
    from app.core import db as appdb

    async def _run() -> int:
        maker = appdb.session_maker()
        try:
            client = get_client()
        except Exception:  # noqa: BLE001 - no API key configured: templates only
            client = None
        sent = 0
        for tid in await jobs.due_tenants(maker, utcnow()):
            if await jobs.run_eod_summary(maker, tid, client, jobs.LogNotifier()):
                sent += 1
        return sent

    return asyncio.run(_run())
