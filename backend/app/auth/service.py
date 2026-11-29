"""Authentication: login (legacy bcrypt compatible), rotating refresh tokens, PIN switch, devices, impersonation."""
from __future__ import annotations

import hmac
import logging
import secrets
import time
import unicodedata
from dataclasses import dataclass
from datetime import timedelta

import redis.asyncio as aioredis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, Forbidden
from app.core.config import get_settings
from app.core.permissions import ROLE_PERMISSIONS
from app.core.security import (
    create_access_token,
    hash_password,
    hash_pin,
    hash_token,
    new_refresh_token,
    password_needs_rehash,
    utcnow,
    verify_password,
    verify_pin,
)
from app.core.tenancy import TenantContext, reset_context, set_context, tenant_scope
from app.models.identity import Branch, Device, RefreshToken, RolePermission, User, UserBranchRole
from app.models.platform import ImpersonationSession, Tenant
from app.tenants.service import resolve_modules


class AuthError(DomainError):
    status_code = 401
    code = "unauthorized"


@dataclass
class TokenPair:
    access_token: str
    refresh_token: str
    must_reset_password: bool = False
    expires_in: int = 0


async def _role_permissions(session: AsyncSession, tenant_id: int, role: str) -> tuple[frozenset[str], int]:
    tok = set_context(TenantContext(tenant_id=tenant_id, role="AUTH"))
    try:
        rows = (await session.execute(select(RolePermission.permission_key, RolePermission.version).where(RolePermission.role == role))).all()
    finally:
        reset_context(tok)
    if not rows:
        return frozenset(ROLE_PERMISSIONS.get(role, [])), 0
    return frozenset(r[0] for r in rows), max(r[1] for r in rows)


async def permissions_version(session: AsyncSession, tenant_id: int, role: str) -> int:
    return (await _role_permissions(session, tenant_id, role))[1]


async def build_context(session: AsyncSession, claims: dict) -> TenantContext:
    """Full request context from verified token claims (permissions + modules resolved from the DB)."""
    tid = claims.get("tid")
    role = claims["role"]
    uid = int(str(claims["sub"]).split(":")[-1])
    if tid is None:  # platform staff
        return TenantContext(tenant_id=None, user_id=uid, role=role)
    tenant = await session.get(Tenant, tid)
    if tenant is None or tenant.status != "ACTIVE":
        raise AuthError("This business is suspended")
    perms, ver = await _role_permissions(session, tid, role)
    if claims.get("perms_v", ver) != ver:
        raise AuthError("Permissions changed; please sign in again")
    act = claims.get("act") or {}
    return TenantContext(
        tenant_id=tid, user_id=uid, role=role, branch_id=claims.get("bid"), business_type=claims.get("btype", tenant.business_type),
        device_id=int(str(claims["dev"]).split(":")[-1]) if claims.get("dev") else None, permissions=perms,
        modules=await resolve_modules(session, tenant), impersonator_id=int(str(act["sub"]).split(":")[-1]) if act else None,
        impersonation_mode=act.get("mode") if act else None,
    )


async def _claims_for(session: AsyncSession, user: User, tenant: Tenant | None, device: Device | None,
                      branch_id: int | None = None) -> dict:
    if tenant is None:
        return {"sub": f"user:{user.id}", "tid": None, "role": user.role}
    bid = branch_id or (device.branch_id if device else user.default_branch_id)
    with tenant_scope(tenant.id):
        branch = (await session.execute(select(Branch).where(Branch.id == bid))).scalar_one_or_none()
    ver = await permissions_version(session, tenant.id, user.role)
    return {"sub": f"user:{user.id}", "tid": tenant.id, "bid": bid, "role": user.role,
            "btype": (branch.business_type_override if branch and branch.business_type_override else tenant.business_type),
            "perms_v": ver, "dev": f"device:{device.id}" if device else None}


async def _issue(session: AsyncSession, user: User, tenant: Tenant | None, device: Device | None,
                 branch_id: int | None = None) -> TokenPair:
    claims = await _claims_for(session, user, tenant, device, branch_id)
    raw, hashed = new_refresh_token()
    session.add(RefreshToken(
        tenant_id=user.tenant_id, user_id=user.id, device_id=device.id if device else None, branch_id=claims.get("bid"),
        token_hash=hashed, expires_at=utcnow() + timedelta(days=get_settings().refresh_token_days)))
    await session.flush()
    mins = get_settings().access_token_minutes
    return TokenPair(create_access_token(claims), raw, user.must_reset_password, mins * 60)


log = logging.getLogger(__name__)


def _norm(name: str) -> str:
    """Case- and accent-insensitive, like the utf8mb4_0900_ai_ci collation the DB matches usernames with."""
    return "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))


# Brute-force guard. Failure counters live in Redis so every worker shares them; a fixed 15-minute window starts at
# the first failure. If Redis is unreachable we fall back to per-process counters: weaker, but an outage must
# neither lock every cashier out nor silently switch the guard off.
_FAILS: dict[str, list[float]] = {}
_WINDOW, _LIMIT = 900, 10
_PREFIX = "omnibiz:throttle:"
_redis: aioredis.Redis | None = None


def _client() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(get_settings().redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
    return _redis


def _throttle_local(key: str, ok: bool) -> int:
    now = time.monotonic()
    hist = [t for t in _FAILS.get(key, []) if now - t < _WINDOW]
    if not ok:
        hist.append(now)
    _FAILS[key] = hist
    return len(hist)


async def _throttle(key: str, ok: bool) -> None:
    """ok=True only checks the lockout; ok=False records a failure first. Raises AuthError once locked."""
    try:
        r = _client()
        if ok:
            n = int(await r.get(_PREFIX + key) or 0)
        else:
            async with r.pipeline(transaction=True) as pipe:  # INCR + EXPIRE together: a crash cannot leave an immortal key
                pipe.incr(_PREFIX + key)
                pipe.expire(_PREFIX + key, _WINDOW, nx=True)
                n = (await pipe.execute())[0]
    except (aioredis.RedisError, OSError):
        log.warning("login throttle: Redis unavailable, using per-process counters")
        n = _throttle_local(key, ok)
    if n >= _LIMIT:
        raise AuthError("Too many failed attempts. Try again in 15 minutes.")


async def reset_throttle() -> None:
    """Forget every counter (tests, and an operator clearing a lockout)."""
    _FAILS.clear()
    try:
        r = _client()
        keys = [k async for k in r.scan_iter(_PREFIX + "*")]
        if keys:
            await r.delete(*keys)
    except (aioredis.RedisError, OSError):
        pass


async def login(session: AsyncSession, *, username: str, password: str, tenant_slug: str | None = None,
                device_code: str | None = None, device_secret: str | None = None) -> TokenPair:
    key = f"{tenant_slug or '-'}:{_norm(username)}"
    await _throttle(key, True)
    tenant = None
    if tenant_slug:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))).scalar_one_or_none()
    user = None
    if not tenant_slug or tenant is not None:  # an unknown tenant slug never falls through to platform staff
        scope = User.tenant_id == tenant.id if tenant is not None else User.tenant_id.is_(None)
        user = (await session.execute(select(User).where(User.username == username, User.is_active.is_(True), scope))).scalars().first()
    # The RESOLVED user id is the canonical throttle key: whatever spelling reached this row (case, accents), the
    # attempts count against the same account. Checked BEFORE the password is verified.
    ukey = f"uid:{user.id}" if user is not None else None
    if ukey:
        await _throttle(ukey, True)
    if user is None or not verify_password(password, user.password_hash):
        await _throttle(key, False)
        if ukey:
            await _throttle(ukey, False)
        raise AuthError("Invalid username or password")  # same message for unknown tenant/user/password
    if tenant is not None and tenant.status != "ACTIVE":
        raise AuthError("This business is suspended")
    if password_needs_rehash(user.password_hash):  # legacy $2y$ cost-10 hashes are upgraded in place
        user.password_hash = hash_password(password)
    device = None
    if device_code and tenant is not None:
        # The secret (issued once by register_device) is what identifies the device: a bare code is guessable and
        # codes are only unique per branch. Same error for a wrong code, wrong secret or inactive device.
        stored = hash_token(device_secret or "")
        with tenant_scope(tenant.id):
            device = (await session.execute(select(Device).where(
                Device.code == device_code, Device.credential_hash == stored, Device.is_active.is_(True)))).scalars().first()
            if device is None or not hmac.compare_digest(device.credential_hash or "", stored):
                await _throttle(key, False)
                await _throttle(ukey or key, False)
                raise AuthError("Unknown device")
            if not await _assigned_to_branch(session, user, device.branch_id):
                await _throttle(key, False)
                raise AuthError("You are not assigned to this branch")
    await _throttle(key, True)
    return await _issue(session, user, tenant, device)


async def _assigned_to_branch(session: AsyncSession, user: User, branch_id: int | None) -> bool:
    """OWNER works in every branch; everyone else needs a user_branch_roles row. Caller holds a tenant context."""
    if user.role == "OWNER" or branch_id is None:
        return True
    return (await session.execute(select(UserBranchRole.id).where(
        UserBranchRole.user_id == user.id, UserBranchRole.branch_id == branch_id))).first() is not None


async def refresh(session: AsyncSession, raw: str) -> TokenPair:
    """Rotate. Presenting an already-used token means it was stolen: revoke the user's whole family."""
    row = (await session.execute(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw)).with_for_update())).scalar_one_or_none()
    if row is None or row.expires_at < utcnow():
        raise AuthError("Session expired")
    if row.revoked_at is not None:
        await session.execute(update(RefreshToken).where(RefreshToken.user_id == row.user_id, RefreshToken.revoked_at.is_(None))
                              .values(revoked_at=utcnow()))
        await session.commit()
        raise AuthError("Session revoked")
    row.revoked_at = utcnow()
    user = (await session.execute(select(User).where(User.id == row.user_id, User.is_active.is_(True)))).scalar_one_or_none()
    if user is None:
        raise AuthError("Account disabled")
    tenant = await session.get(Tenant, row.tenant_id) if row.tenant_id else None
    device = None
    if row.device_id and tenant:
        tok = set_context(TenantContext(tenant_id=tenant.id, role="AUTH"))
        try:
            device = (await session.execute(select(Device).where(Device.id == row.device_id))).scalar_one_or_none()
        finally:
            reset_context(tok)
    return await _issue(session, user, tenant, device, row.branch_id)


async def logout(session: AsyncSession, raw: str) -> None:
    await session.execute(update(RefreshToken).where(RefreshToken.token_hash == hash_token(raw), RefreshToken.revoked_at.is_(None))
                          .values(revoked_at=utcnow()))


# Roles whose PIN hash may be cached on a till for offline hand-over (see api sync_pull).
OFFLINE_PIN_ROLES = frozenset({"CASHIER", "KITCHEN", "STYLIST"})


async def set_pin(session: AsyncSession, user_id: int, pin: str) -> None:
    if not (pin.isdigit() and 6 <= len(pin) <= 8):
        raise DomainError("PIN must be 6 to 8 digits")
    user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
    user.pin_hash = hash_pin(pin)


async def pin_switch(session: AsyncSession, ctx: TenantContext, username: str, pin: str) -> TokenPair:
    """Cashier hand-over on a shared till: same tenant, same branch/device, new identity."""
    if ctx.tenant_id is None:
        raise Forbidden("Not available for platform staff")
    user = (await session.execute(select(User).where(User.tenant_id == ctx.tenant_id, User.username == username,
                                                     User.is_active.is_(True)))).scalars().first()
    key = f"pin:{ctx.tenant_id}:{_norm(username)}"
    await _throttle(key, True)
    ukey = f"pin-uid:{user.id}" if user is not None else None
    if ukey:
        await _throttle(ukey, True)
    if user is None or not user.pin_hash or not verify_pin(pin, user.pin_hash):
        await _throttle(key, False)
        if ukey:
            await _throttle(ukey, False)
        raise AuthError("Invalid username or PIN")
    if not await _assigned_to_branch(session, user, ctx.branch_id):  # a till hands over only to staff of ITS branch
        raise AuthError("Invalid username or PIN")
    tenant = await session.get(Tenant, ctx.tenant_id)
    device = (await session.execute(select(Device).where(Device.id == ctx.device_id))).scalar_one_or_none() if ctx.device_id else None
    return await _issue(session, user, tenant, device, ctx.branch_id)


async def register_device(session: AsyncSession, ctx: TenantContext, *, branch_id: int, code: str, name: str, kind: str = "REGISTER") -> tuple[Device, str]:
    secret = secrets.token_urlsafe(24)
    dev = Device(branch_id=branch_id, code=code, name=name, kind=kind, credential_hash=hash_token(secret))
    session.add(dev)
    await session.flush()
    return dev, secret


async def start_impersonation(session: AsyncSession, *, super_admin_id: int, tenant_id: int, reason: str, ticket_ref: str,
                              minutes: int, write: bool = False) -> tuple[str, ImpersonationSession]:
    """Support access (spec 4.4): reason + ticket + time box (max 60 min); READ-ONLY unless WRITE is explicitly requested."""
    if len(reason.strip()) < 10 or not ticket_ref.strip():
        raise DomainError("A reason (10+ characters) and a ticket reference are required")
    minutes = max(1, min(minutes, get_settings().impersonation_max_minutes))
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise DomainError("Unknown tenant")
    tok = set_context(TenantContext(tenant_id=tenant_id, role="AUTH"))
    try:
        owner = (await session.execute(select(User).where(User.tenant_id == tenant_id, User.role == "OWNER", User.is_active.is_(True)))).scalars().first()
        branch = (await session.execute(select(Branch).order_by(Branch.id))).scalars().first()
    finally:
        reset_context(tok)
    if owner is None or branch is None:
        raise DomainError("Tenant has no owner/branch to act as")
    imp = ImpersonationSession(super_admin_id=super_admin_id, tenant_id=tenant_id, reason=reason, ticket_ref=ticket_ref,
                               mode="WRITE" if write else "READ", ends_at=utcnow() + timedelta(minutes=minutes))
    session.add(imp)
    await session.flush()
    claims = await _claims_for(session, owner, tenant, None, branch.id)
    claims["act"] = {"sub": f"user:{super_admin_id}", "imp": f"imp_{imp.id}", "mode": imp.mode}
    return create_access_token(claims, minutes=minutes), imp


async def impersonation_active(session: AsyncSession, imp_id: int) -> bool:
    imp = await session.get(ImpersonationSession, imp_id)
    return imp is not None and imp.ended_at is None and imp.ends_at > utcnow()
