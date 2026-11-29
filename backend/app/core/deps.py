"""FastAPI dependencies. The tenant context is derived ONLY from the verified bearer token (CLAUDE.md section 2)."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service as auth
from app.core.common import Forbidden
from app.core.db import get_session
from app.core.security import decode_access_token
from app.core.tenancy import TenantContext, reset_context, set_context

bearer = HTTPBearer(auto_error=False)


async def get_ctx(
    request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session, scope="function"),
) -> AsyncIterator[TenantContext]:
    if creds is None:
        raise auth.AuthError("Missing bearer token")
    try:
        claims = decode_access_token(creds.credentials)
    except jwt.PyJWTError as exc:
        raise auth.AuthError("Invalid or expired token") from exc
    ctx = await auth.build_context(session, claims)
    if ctx.impersonator_id is not None:
        imp_id = int(str(claims["act"]["imp"]).split("_")[-1])
        if not await auth.impersonation_active(session, imp_id):
            raise auth.AuthError("The support session has ended")
        if ctx.impersonation_mode == "READ" and request.method not in {"GET", "HEAD", "OPTIONS"}:
            raise Forbidden("This support session is read-only")
    token = set_context(ctx)
    try:
        yield ctx
        # Pending writes (e.g. the audit row) need the tenant context to be stamped, and this dependency exits BEFORE
        # the session's own commit: flush here, while the context is still set, so the commit has nothing left to stamp.
        await session.flush()
    finally:
        reset_context(token)


def require(permission: str) -> Callable[..., TenantContext]:
    def dep(ctx: TenantContext = Depends(get_ctx, scope="function")) -> TenantContext:
        if ctx.tenant_id is None:
            raise Forbidden("Platform staff must use an impersonation session to act inside a business")
        if not ctx.can(permission):
            raise Forbidden("You do not have permission to do that")
        return ctx

    return dep


def require_module(module: str, permission: str) -> Callable[..., TenantContext]:
    def dep(ctx: TenantContext = Depends(require(permission))) -> TenantContext:
        if not ctx.has_module(module):
            raise Forbidden("This feature is not enabled for your plan or business type")
        return ctx

    return dep


def super_admin(ctx: TenantContext = Depends(get_ctx, scope="function")) -> TenantContext:
    if ctx.role not in {"SUPER_ADMIN", "PLATFORM_SUPPORT"} or ctx.tenant_id is not None:
        raise Forbidden("Platform administrators only")
    return ctx
