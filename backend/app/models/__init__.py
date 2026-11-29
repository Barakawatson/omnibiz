"""Importing this package registers every model and installs the tenant guard."""
from app.core.tenancy import install_tenant_guard
from app.models import accounting, ai, catalog, identity, inventory, platform, sales, verticals  # noqa: F401
from app.models.base import Base, TenantScoped

install_tenant_guard()

__all__ = ["Base", "TenantScoped"]
