"""Tenant context + ORM guard (spec section 4.1, layers 1 and 2).

Identity comes ONLY from the verified JWT (set via set_context in the auth dependency).
Reads on TenantScoped models get `tenant_id = :ctx` injected; with no context the query
RAISES rather than running unscoped. Writes are stamped/validated in before_flush.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

# Tables with no tenant_id at all.
PLATFORM_TABLES = frozenset({
    "tenants", "plans", "plan_features", "ai_model_prices", "platform_audit_log",
    "impersonation_sessions", "subscriptions", "tenant_feature_overrides", "ai_quota_periods",
})
# Tables whose tenant_id is nullable (SUPER_ADMIN rows). Services MUST filter explicitly.
MIXED_TABLES = frozenset({"users", "refresh_tokens"})


class TenantContextMissing(RuntimeError):
    pass


class TenantMismatch(RuntimeError):
    pass


@dataclass(frozen=True)
class TenantContext:
    tenant_id: int | None
    user_id: int | None = None
    role: str = ""
    branch_id: int | None = None
    business_type: str = ""
    device_id: int | None = None
    permissions: frozenset[str] = field(default_factory=frozenset)
    impersonator_id: int | None = None
    impersonation_mode: str | None = None  # READ / WRITE
    modules: frozenset[str] = field(default_factory=frozenset)

    @property
    def is_super_admin(self) -> bool:
        return self.role == "SUPER_ADMIN"

    def can(self, permission: str) -> bool:
        return self.role == "OWNER" or permission in self.permissions

    def has_module(self, module: str) -> bool:
        return module in self.modules


_ctx: ContextVar[TenantContext | None] = ContextVar("tenant_ctx", default=None)


def set_context(ctx: TenantContext | None) -> Any:
    return _ctx.set(ctx)


def reset_context(token: Any) -> None:
    _ctx.reset(token)


@contextmanager
def tenant_scope(tenant_id: int, role: str = "AUTH") -> Iterator[None]:
    """Run a block under a minimal context for `tenant_id` (auth bootstrap, webhooks, platform seeding)."""
    tok = _ctx.set(TenantContext(tenant_id=tenant_id, role=role))
    try:
        yield
    finally:
        _ctx.reset(tok)


def current_context() -> TenantContext | None:
    return _ctx.get()


def require_context() -> TenantContext:
    ctx = _ctx.get()
    if ctx is None:
        raise TenantContextMissing("no tenant context")
    return ctx


def require_tenant_id() -> int:
    ctx = require_context()
    if ctx.tenant_id is None:
        raise TenantContextMissing("platform context has no tenant; use an impersonation session")
    return ctx.tenant_id


_installed = False
_tenant_table_names: frozenset[str] | None = None


def _touches_tenant_table(statement: Any) -> bool:
    global _tenant_table_names
    from sqlalchemy import Table
    from sqlalchemy.sql import visitors

    from app.models.base import Base

    if _tenant_table_names is None:
        _tenant_table_names = frozenset(
            t.name for t in Base.metadata.tables.values() if t.name not in PLATFORM_TABLES | MIXED_TABLES
        )
    # visitors.iterate walks joins, aliases and sub-selects, so wrapped/nested tenant tables are found too
    return any(isinstance(el, Table) and el.name in _tenant_table_names for el in visitors.iterate(statement))


def install_tenant_guard() -> None:
    """Idempotently attach the session listeners. Called when app.models is imported."""
    global _installed
    if _installed:
        return
    _installed = True
    from app.models.base import TenantScoped

    @event.listens_for(Session, "do_orm_execute")
    def _scope_reads(state: Any) -> None:
        if not state.is_select or state.execution_options.get("skip_tenant_filter"):
            return
        # Detect tenant tables from the statement itself: aggregate-only selects such as
        # select(func.count()).select_from(Sale) have NO mappers in all_mappers and used to slip through.
        if not _touches_tenant_table(state.statement):
            return
        tid = require_tenant_id()  # raises -> a tenant query never runs unscoped
        state.statement = state.statement.options(
            with_loader_criteria(TenantScoped, lambda cls: cls.tenant_id == tid, include_aliases=True)
        )

    @event.listens_for(Session, "before_flush")
    def _scope_writes(session: Session, _flush_ctx: Any, _instances: Any) -> None:
        if session.info.get("skip_tenant_filter"):
            return
        touched = [o for o in (*session.new, *session.dirty, *session.deleted) if isinstance(o, TenantScoped)]
        if not touched:
            return
        tid = require_tenant_id()
        for o in session.new:
            if isinstance(o, TenantScoped):
                if o.tenant_id is None:
                    o.tenant_id = tid
                elif o.tenant_id != tid:
                    raise TenantMismatch(f"{type(o).__name__} tenant {o.tenant_id} != context {tid}")
        for o in (*session.dirty, *session.deleted):
            if isinstance(o, TenantScoped) and o.tenant_id != tid:
                raise TenantMismatch(f"{type(o).__name__} tenant {o.tenant_id} != context {tid}")
