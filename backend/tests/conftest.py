"""Test harness: a REAL MySQL 8.4 (docker compose) database built by running the Alembic migration."""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from decimal import Decimal

os.environ["OMNIBIZ_ENV"] = "test"  # ephemeral JWT key, never touches the dev key file
os.environ.setdefault("OMNIBIZ_BCRYPT_TARGET_COST", "4")  # fast hashes in tests; must be set before settings load
TEST_DB = "omnibiz_test"
ROOT_URL = "mysql+pymysql://root:omnibiz@127.0.0.1:3307/"
os.environ["OMNIBIZ_SYNC_DATABASE_URL"] = ROOT_URL + TEST_DB
os.environ["OMNIBIZ_DATABASE_URL"] = f"mysql+aiomysql://root:omnibiz@127.0.0.1:3307/{TEST_DB}"
os.environ["ALEMBIC_URL"] = ROOT_URL + TEST_DB

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

import app.models  # noqa: E402,F401
from alembic import command  # noqa: E402
from app.core import db as appdb  # noqa: E402
from app.core.tenancy import TenantContext, reset_context, set_context  # noqa: E402
from app.models.identity import Device  # noqa: E402


def _build_database() -> None:
    eng = create_engine(ROOT_URL, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB}"))
        c.execute(text(f"CREATE DATABASE {TEST_DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
        c.execute(text("SET GLOBAL log_bin_trust_function_creators = 1"))
    eng.dispose()
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session", autouse=True)
def _database() -> None:
    _build_database()
    appdb.configure(os.environ["OMNIBIZ_DATABASE_URL"])


@pytest_asyncio.fixture(scope="session")
async def maker(_database):  # type: ignore[no-untyped-def]
    from app.tenants.service import seed_platform

    m = appdb.session_maker()
    async with m() as s:
        await seed_platform(s)
        await s.commit()
    return m


@dataclass
class Shop:
    tenant_id: int
    branch_id: int
    owner_id: int
    device_id: int
    business_type: str
    modules: frozenset[str]

    def activate(self, role: str = "OWNER", **kw: object) -> TenantContext:
        """Set the tenant context for the CURRENT task (async fixtures run in other tasks, so tests call this)."""
        c = self.ctx(role, **kw)  # type: ignore[arg-type]
        set_context(c)
        return c

    def ctx(self, role: str = "OWNER", user_id: int | None = None, branch_id: int | None = None) -> TenantContext:
        from app.core.permissions import ROLE_PERMISSIONS

        return TenantContext(
            tenant_id=self.tenant_id, user_id=user_id or self.owner_id, role=role,
            branch_id=branch_id or self.branch_id, business_type=self.business_type, device_id=self.device_id,
            permissions=frozenset(ROLE_PERMISSIONS.get(role, [])), modules=self.modules,
        )


@pytest_asyncio.fixture
async def make_shop(maker):  # type: ignore[no-untyped-def]
    """Factory: create a fully seeded tenant. Every test makes its own tenants, so tests never share rows."""
    from app.tenants.service import create_tenant, resolve_modules

    async def _make(business_type: str = "RETAIL", plan: str = "ENTERPRISE") -> Shop:
        async with maker() as s:
            slug = f"t{uuid.uuid4().hex[:10]}"
            tenant, owner, branch = await create_tenant(
                s, slug=slug, name=f"Shop {slug}", business_type=business_type, plan_code=plan,
                owner_username="owner", owner_password="pw-owner-1",
            )
            mods = await resolve_modules(s, tenant)
            tok = set_context(TenantContext(tenant_id=tenant.id, role="OWNER"))
            dev = Device(branch_id=branch.id, code="POS1", name="Till 1")
            s.add(dev)
            await s.flush()
            device_id = dev.id
            reset_context(tok)
            await s.commit()
            shop = Shop(tenant.id, branch.id, owner.id, device_id, business_type, mods)
        return shop

    return _make


def D(x: str) -> Decimal:
    return Decimal(x)
