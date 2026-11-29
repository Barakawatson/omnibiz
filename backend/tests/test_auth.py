"""Auth: legacy PHP bcrypt compatibility, rotating refresh tokens, suspension, PIN switch, impersonation."""
from pathlib import Path

import jwt
import pytest
from sqlalchemy import select

from app.auth import service as auth
from app.core import security
from app.core.config import get_settings
from app.core.security import hash_password, hash_pin, utcnow, verify_password
from app.core.tenancy import TenantContext, reset_context, set_context
from app.models.identity import Branch, User, UserBranchRole
from app.models.platform import Tenant

HASHES = (Path(__file__).parent / "fixtures" / "php_bcrypt_hash.txt").read_text().split()


def test_php_password_hash_output_verifies() -> None:
    """Real hash produced by PHP 8.2's password_hash(..., PASSWORD_BCRYPT): the migration depends on this."""
    legacy = HASHES[0]
    assert legacy.startswith("$2y$10$")
    assert verify_password("legacy-pass-1", legacy) is True
    assert verify_password("wrong", legacy) is False
    assert verify_password("x", "not-a-hash") is False


def test_new_hashes_are_normal_bcrypt_and_legacy_default_password_is_detectable() -> None:
    assert verify_password("secret-1", hash_password("secret-1")) is True
    assert verify_password("12345", HASHES[1])  # the installer's seeded admin password (A8): flagged at migration


def test_hash_needs_upgrade_below_target_cost(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(get_settings(), "bcrypt_target_cost", 12)
    assert security.password_needs_rehash(HASHES[0]) is True
    assert security.password_needs_rehash(hash_password("x", cost=12)) is False


async def _legacy_user(maker, shop, hash_):  # type: ignore[no-untyped-def]
    async with maker() as s:
        u = User(tenant_id=shop.tenant_id, username="old-cashier", role="CASHIER", password_hash=hash_, default_branch_id=shop.branch_id)
        s.add(u)
        await s.commit()
        return u.id


async def _slug(maker, shop):  # type: ignore[no-untyped-def]
    async with maker() as s:
        return (await s.get(Tenant, shop.tenant_id)).slug


@pytest.mark.asyncio
async def test_a_migrated_legacy_user_can_log_in_and_the_hash_is_upgraded(make_shop, maker, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(get_settings(), "bcrypt_target_cost", 12)
    shop = await make_shop()
    uid = await _legacy_user(maker, shop, HASHES[0])
    slug = await _slug(maker, shop)
    async with maker() as s:
        pair = await auth.login(s, username="old-cashier", password="legacy-pass-1", tenant_slug=slug)
        await s.commit()
    claims = security.decode_access_token(pair.access_token)
    assert claims["tid"] == shop.tenant_id and claims["role"] == "CASHIER" and claims["bid"] == shop.branch_id
    async with maker() as s:
        new_hash = (await s.execute(select(User.password_hash).where(User.id == uid))).scalar_one()
        assert new_hash.startswith("$2b$12$") and verify_password("legacy-pass-1", new_hash)


@pytest.mark.asyncio
async def test_bad_credentials_look_identical_for_unknown_tenant_user_and_password(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    slug = await _slug(maker, shop)
    msgs = set()
    for kw in ({"username": "owner", "password": "nope", "tenant_slug": slug},
               {"username": "ghost", "password": "pw-owner-1", "tenant_slug": slug},
               {"username": "owner", "password": "pw-owner-1", "tenant_slug": "no-such-shop"}):
        async with maker() as s:
            with pytest.raises(auth.AuthError) as e:
                await auth.login(s, **kw)
            msgs.add(e.value.message)
    assert msgs == {"Invalid username or password"}


@pytest.mark.asyncio
async def test_same_username_in_two_tenants_never_crosses(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    a, b = await make_shop(), await make_shop()
    async with maker() as s:
        pa = await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=await _slug(maker, a))
        pb = await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=await _slug(maker, b))
    assert security.decode_access_token(pa.access_token)["tid"] == a.tenant_id
    assert security.decode_access_token(pb.access_token)["tid"] == b.tenant_id


@pytest.mark.asyncio
async def test_refresh_rotates_and_a_reused_token_revokes_the_family(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    slug = await _slug(maker, shop)
    async with maker() as s:
        p1 = await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug)
        await s.commit()
    async with maker() as s:
        p2 = await auth.refresh(s, p1.refresh_token)
        await s.commit()
    assert p2.refresh_token != p1.refresh_token
    async with maker() as s:  # the OLD token is replayed (stolen): everything for that user is revoked
        with pytest.raises(auth.AuthError, match="revoked"):
            await auth.refresh(s, p1.refresh_token)
    async with maker() as s:
        with pytest.raises(auth.AuthError):
            await auth.refresh(s, p2.refresh_token)


@pytest.mark.asyncio
async def test_suspended_tenant_cannot_log_in_or_use_an_existing_token(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    slug = await _slug(maker, shop)
    async with maker() as s:
        pair = await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug)
        (await s.get(Tenant, shop.tenant_id)).status = "SUSPENDED"
        await s.commit()
    async with maker() as s:
        with pytest.raises(auth.AuthError, match="suspended"):
            await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug)
        with pytest.raises(auth.AuthError, match="suspended"):
            await auth.build_context(s, security.decode_access_token(pair.access_token))


@pytest.mark.asyncio
async def test_pin_switch_changes_identity_on_the_same_till(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    shop.activate()
    async with maker() as s:
        u = User(tenant_id=shop.tenant_id, username="amina", role="CASHIER", password_hash=hash_password("x"),
                 pin_hash=hash_pin("4321"), default_branch_id=shop.branch_id)
        s.add(u)
        await s.flush()
        s.add(UserBranchRole(user_id=u.id, branch_id=shop.branch_id, role="CASHIER"))
        await s.commit()
        amina = u.id
    ctx = shop.activate("OWNER")
    async with maker() as s:
        pair = await auth.pin_switch(s, ctx, "amina", "4321")
        with pytest.raises(auth.AuthError):
            await auth.pin_switch(s, ctx, "amina", "0000")
    c = security.decode_access_token(pair.access_token)
    assert c["sub"] == f"user:{amina}" and c["role"] == "CASHIER" and c["tid"] == shop.tenant_id and c["dev"] == f"device:{shop.device_id}"


@pytest.mark.asyncio
async def test_login_is_throttled_after_repeated_failures(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    slug = await _slug(maker, shop)
    for _ in range(12):
        async with maker() as s:
            with pytest.raises(auth.AuthError):
                await auth.login(s, username="owner", password="bad", tenant_slug=slug)
    async with maker() as s:
        with pytest.raises(auth.AuthError, match="Too many"):
            await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug)  # even the right password
    await auth.reset_throttle()


@pytest.mark.asyncio
async def test_impersonation_is_time_boxed_reasoned_and_read_only_by_default(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    async with maker() as s:
        sa = User(tenant_id=None, username="root", role="SUPER_ADMIN", password_hash=hash_password("x"))
        s.add(sa)
        await s.flush()
        with pytest.raises(Exception, match="reason"):
            await auth.start_impersonation(s, super_admin_id=sa.id, tenant_id=shop.tenant_id, reason="short", ticket_ref="", minutes=30)
        token, imp = await auth.start_impersonation(s, super_admin_id=sa.id, tenant_id=shop.tenant_id,
                                                    reason="Customer cannot print receipts", ticket_ref="SUP-1", minutes=500)
        await s.commit()
        assert (imp.ends_at - imp.started_at).total_seconds() <= 3600 + 5  # capped at 60 minutes
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["tid"] == shop.tenant_id and claims["act"]["mode"] == "READ" and claims["act"]["imp"].startswith("imp_")
    async with maker() as s:
        ctx = await auth.build_context(s, security.decode_access_token(token))
        assert ctx.impersonator_id == sa.id and ctx.impersonation_mode == "READ" and ctx.tenant_id == shop.tenant_id
        imp_id = int(claims["act"]["imp"].split("_")[1])
        assert await auth.impersonation_active(s, imp_id)
        (await s.get(type(imp), imp_id)).ended_at = utcnow()
        await s.commit()
    async with maker() as s:
        assert not await auth.impersonation_active(s, imp_id)
    _ = (TenantContext, set_context, reset_context)


async def _two_branch_setup(maker, shop):  # type: ignore[no-untyped-def]
    """A cashier assigned ONLY to branch 1; a second branch with its own till; both tills have secrets."""
    shop.activate()
    async with maker() as s:
        b2 = Branch(code="B2", name="Second branch")
        s.add(b2)
        await s.flush()
        cashier = User(tenant_id=shop.tenant_id, username="cash", role="CASHIER", password_hash=hash_password("cash-pass-1"),
                       pin_hash=hash_pin("654321"), default_branch_id=shop.branch_id)
        s.add(cashier)
        await s.flush()
        s.add(UserBranchRole(user_id=cashier.id, branch_id=shop.branch_id, role="CASHIER"))
        ctx = shop.ctx()
        d1, secret1 = await auth.register_device(s, ctx, branch_id=shop.branch_id, code="T1", name="Till 1")
        d2, secret2 = await auth.register_device(s, ctx, branch_id=b2.id, code="T1", name="Till of branch 2")  # same code, other branch
        await s.commit()
        return d1.id, secret1, d2.id, secret2, b2.id


@pytest.mark.asyncio
async def test_device_login_needs_the_device_secret_and_branch_assignment(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """Security review: the device secret was issued but never checked, and any user could claim any branch's till."""
    shop = await make_shop()
    slug = await _slug(maker, shop)
    d1, secret1, d2, secret2, b2 = await _two_branch_setup(maker, shop)
    base = {"username": "cash", "password": "cash-pass-1", "tenant_slug": slug, "device_code": "T1"}

    async with maker() as s:
        ok = await auth.login(s, **base, device_secret=secret1)
        c = security.decode_access_token(ok.access_token)
        assert c["dev"] == f"device:{d1}" and c["bid"] == shop.branch_id  # right till, right branch (codes repeat across branches)
        for bad in (None, "", "guessed", secret1 + "x"):  # a bare/wrong secret never works, even with a valid code
            with pytest.raises(auth.AuthError, match="Unknown device"):
                await auth.login(s, **base, device_secret=bad)
        # the OTHER branch's till, with its genuine secret: the user is not assigned there
        with pytest.raises(auth.AuthError, match="not assigned"):
            await auth.login(s, **base, device_secret=secret2)
        # an owner may sign in at any branch's till
        owner = await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug, device_code="T1", device_secret=secret2)
        assert security.decode_access_token(owner.access_token)["bid"] == b2
        # login without a device still works (back office)
        assert (await auth.login(s, username="cash", password="cash-pass-1", tenant_slug=slug)).access_token
    await auth.reset_throttle()


@pytest.mark.asyncio
async def test_pin_switch_only_hands_over_to_staff_of_the_tills_branch(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    shop = await make_shop()
    d1, secret1, d2, secret2, b2 = await _two_branch_setup(maker, shop)
    till2 = shop.ctx("OWNER", branch_id=b2)  # a till in branch 2
    async with maker() as s:
        with pytest.raises(auth.AuthError, match="Invalid username or PIN"):  # correct PIN, wrong branch: same message
            await auth.pin_switch(s, till2, "cash", "654321")
        assert (await auth.pin_switch(s, shop.ctx("OWNER"), "cash", "654321")).access_token  # their own branch works
    await auth.reset_throttle()


@pytest.mark.asyncio
async def test_throttle_counts_every_spelling_of_a_username_against_one_account(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """Security review: the key used str.lower() but MySQL matches case- AND accent-insensitively, so variants of one
    username each got a fresh counter and the lockout never tripped."""
    shop = await make_shop()
    slug = await _slug(maker, shop)
    await auth.reset_throttle()
    variants = ["owner", "OWNER", "Owner", "ówner", "ôwner", "òwner", "öwner", "ÓWNER", "ówNer", "ŏwner", "owňer", "owner "]
    for v in variants[:10]:
        async with maker() as s:
            with pytest.raises(auth.AuthError):
                await auth.login(s, username=v, password="wrong", tenant_slug=slug)
    async with maker() as s:  # 10 wrong guesses under 10 different spellings: the account is locked, even for the real password
        with pytest.raises(auth.AuthError, match="Too many"):
            await auth.login(s, username="owner", password="pw-owner-1", tenant_slug=slug)
    await auth.reset_throttle()


def test_production_refuses_to_start_without_a_signing_key(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """An ephemeral key in production would sign tokens other workers (or a restarted one) cannot verify."""
    monkeypatch.setattr(get_settings(), "env", "production")
    monkeypatch.setattr(get_settings(), "jwt_private_key_pem", "")
    monkeypatch.setattr(security, "_key", None)
    with pytest.raises(RuntimeError, match="JWT_PRIVATE_KEY_PEM"):
        security.create_access_token({"sub": "user:1"})
    monkeypatch.setattr(security, "_key", None)  # do not leak a half-initialised key into other tests


def test_unset_environment_fails_closed_to_production(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Security review: a deploy that forgets OMNIBIZ_ENV must NOT fall into a mode that writes a signing key to disk."""
    from app.core.config import Settings

    monkeypatch.delenv("OMNIBIZ_ENV", raising=False)
    assert Settings(_env_file=None).env == "production"


def test_dev_key_is_created_owner_only_outside_the_app_and_reused(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import os
    import stat

    path = tmp_path / "keys" / "dev.pem"
    monkeypatch.setenv("OMNIBIZ_DEV_KEY_PATH", str(path))
    first = security._dev_key_pem()
    assert path.read_text() == first and security._dev_key_pem() == first  # second call reuses, never regenerates
    assert not (security.Path.cwd() / ".jwt-dev-key.pem").exists()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)  # someone loosens it: refuse to use it
        with pytest.raises(RuntimeError, match="readable by other users"):
            security._dev_key_pem()


@pytest.mark.asyncio
async def test_throttle_is_shared_between_workers_through_redis(make_shop, maker) -> None:  # type: ignore[no-untyped-def]
    """Failures counted by one worker must lock the account for the others. A second worker is simulated by wiping
    this process's private counters between attempts: the lockout still trips because the state lives in Redis."""
    await auth.reset_throttle()
    for _ in range(9):
        await auth._throttle("shared-worker-key", False)
        auth._FAILS.clear()  # "another worker": it has no local memory of the earlier failures
    with pytest.raises(auth.AuthError):
        await auth._throttle("shared-worker-key", False)
    await auth.reset_throttle()


@pytest.mark.asyncio
async def test_throttle_degrades_to_per_process_counters_when_redis_is_down(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A Redis outage must not switch the guard off, and must not lock out a login that has not failed."""
    await auth.reset_throttle()

    def down() -> None:
        raise auth.aioredis.ConnectionError("redis is down")

    monkeypatch.setattr(auth, "_client", down)
    await auth._throttle("fallback-key", True)  # no failures yet: allowed
    for _ in range(9):
        await auth._throttle("fallback-key", False)
    with pytest.raises(auth.AuthError):
        await auth._throttle("fallback-key", False)
    auth._FAILS.clear()
