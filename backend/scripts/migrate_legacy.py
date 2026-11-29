"""Migrate a legacy OmniBiz database into a tenant. READ-ONLY on the legacy side.

    python -m scripts.migrate_legacy --legacy-url mysql+pymysql://reader:pw@127.0.0.1:3306/retailer_shop \\
        --slug iringa-duka --name "Iringa Duka" --business-type RETAIL --dry-run

Use a MySQL user with SELECT only on the legacy database. `--dry-run` runs everything, verifies, then ROLLS BACK.
`--apply` commits only when every verification check passes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy import create_engine, select

import app.models  # noqa: F401
from app.core import db as appdb
from app.core.security import utcnow
from app.core.tenancy import tenant_scope
from app.migration.legacy import Migrator
from app.models.identity import Branch
from app.models.platform import Tenant
from app.tenants.service import create_tenant, seed_platform


async def main(args: argparse.Namespace) -> int:
    legacy = create_engine(args.legacy_url)
    maker = appdb.session_maker()
    async with maker() as session:
        await seed_platform(session)
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == args.slug))).scalar_one_or_none()
        if tenant is None:
            tenant, _, branch = await create_tenant(
                session, slug=args.slug, name=args.name, business_type=args.business_type, plan_code=args.plan,
                owner_username=None, owner_password=None, timezone=args.timezone, seed_catalog=False)
        else:
            with tenant_scope(tenant.id):
                branch = (await session.execute(select(Branch).order_by(Branch.id))).scalars().first()
        report = await Migrator(legacy, session, tenant, branch.id).run()
        out = {"ok": report.ok, "skipped": report.skipped, "counts": report.counts, "checks": report.checks, "details": report.details,
               "mode": "dry-run" if args.dry_run else "apply", "at": utcnow().isoformat()}
        print(json.dumps(out, indent=2, default=str))
        if args.apply and report.ok and not report.skipped:
            await session.commit()
            print("COMMITTED", file=sys.stderr)
            return 0
        await session.rollback()
        print("ROLLED BACK (dry run, nothing to do, or a verification check failed)", file=sys.stderr)
        return 0 if (args.dry_run and report.ok) or report.skipped else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--legacy-url", required=True)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--business-type", default="RETAIL")
    ap.add_argument("--plan", default="GROWTH")
    ap.add_argument("--timezone", default="Africa/Dar_es_Salaam")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    async def _run() -> int:
        try:
            return await main(ap.parse_args())
        finally:
            await appdb.get_engine().dispose()  # close pooled connections before the loop ends

    sys.exit(asyncio.run(_run()))
