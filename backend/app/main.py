"""FastAPI application factory."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import models as _models  # noqa: F401  (registers models + installs the tenant guard)
from app.api.routes import router
from app.core.common import DomainError
from app.core.tenancy import TenantContextMissing, TenantMismatch
from app.verticals import register_all


def create_app() -> FastAPI:
    register_all()
    api = FastAPI(title="OmniBiz Cloud API", version="0.1.0")
    api.include_router(router)

    @api.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message, **exc.extra}})

    @api.exception_handler(TenantContextMissing)
    async def _no_ctx(_: Request, exc: TenantContextMissing) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": {"code": "unauthorized", "message": "Sign in required"}})

    @api.exception_handler(TenantMismatch)
    async def _mismatch(_: Request, exc: TenantMismatch) -> JSONResponse:
        # Never reveal that the row exists in another tenant.
        return JSONResponse(status_code=404, content={"error": {"code": "not_found", "message": "Not found"}})

    @api.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return api


app = create_app()
