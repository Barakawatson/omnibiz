"""End-to-end through the real FastAPI app (httpx ASGI): the flows a merchant and the platform owner actually use."""
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.security import hash_password
from app.main import create_app
from app.models.identity import User

D = Decimal


@pytest_asyncio.fixture
async def http(maker):  # type: ignore[no-untyped-def]
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def super_admin_headers(http, maker):  # type: ignore[no-untyped-def]
    async with maker() as s:
        name = "root" + uuid.uuid4().hex[:6]
        s.add(User(tenant_id=None, username=name, role="SUPER_ADMIN", password_hash=hash_password("super-secret-1")))
        await s.commit()
    r = await http.post("/api/v1/auth/login", json={"username": name, "password": "super-secret-1"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


async def login(http, slug, user="owner", pw="owner-pass-123"):  # type: ignore[no-untyped-def]
    r = await http.post("/api/v1/auth/login", json={"username": user, "password": pw, "tenant_slug": slug})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


async def onboard(http, admin, business_type="RETAIL", plan="GROWTH"):  # type: ignore[no-untyped-def]
    slug = "shop-" + uuid.uuid4().hex[:8]
    r = await http.post("/api/v1/admin/tenants", headers=admin, json={
        "slug": slug, "name": "Duka " + slug, "business_type": business_type, "plan_code": plan,
        "owner_username": "owner", "owner_password": "owner-pass-123"})
    assert r.status_code == 201, r.text
    return slug, r.json()


def sale_json(variant_id, qty="1", pay="1000", rid=None, price=None):  # type: ignore[no-untyped-def]
    line = {"variant_id": variant_id, "quantity": qty}
    if price:
        line["unit_price"] = price
    return {"client_receipt_id": rid or str(uuid.uuid4()), "receipt_number": "R-" + uuid.uuid4().hex[:8],
            "client_created_at": "2026-11-20T10:00:00", "lines": [line], "payments": [{"method": "CASH", "amount": pay}]}


@pytest.mark.asyncio
async def test_full_merchant_journey_over_http(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)

    # catalogue + stock via a purchase order (approve -> receive -> pay)
    uom = (await http.get("/api/v1/sync/pull", headers=h)).json()["uoms"]
    pcs = next(u["id"] for u in uom if u["name"] == "Pieces")
    r = await http.post("/api/v1/catalog/products", headers=h, json={"name": "Maize flour 2kg", "price": "3500", "cost": "2800",
                                                                      "sku": "FLOUR2", "barcode": "6001234500012", "base_uom_id": pcs})
    assert r.status_code == 201, r.text
    vid = r.json()["id"]
    r = await http.post("/api/v1/purchasing/orders", headers=h, json={"lines": [{"variant_id": vid, "quantity": "100", "unit_price": "2800"}]})
    assert r.status_code == 201, r.text
    po = r.json()["id"]
    assert (await http.post(f"/api/v1/purchasing/orders/{po}/approve", headers=h)).status_code == 200
    line_id = None
    async with maker() as s:
        from app.core.tenancy import TenantContext, reset_context, set_context
        from app.models.inventory import PurchaseOrderLine
        tok = set_context(TenantContext(tenant_id=info["id"], role="X"))
        line_id = (await s.execute(select(PurchaseOrderLine.id))).scalar_one()
        reset_context(tok)
    r = await http.post(f"/api/v1/purchasing/orders/{po}/receive", headers=h, json={"lines": [{"po_line_id": line_id, "quantity": "100"}]})
    assert r.status_code == 201 and r.json()["total_value"] == "280000.0000", r.text

    # scan finds it; sync a sale twice -> idempotent
    assert (await http.get("/api/v1/catalog/scan/6001234500012", headers=h)).json()["variant"]["id"] == vid
    body = {"batch_uuid": str(uuid.uuid4()), "sales": [sale_json(vid, "2", "7000", rid="11111111-1111-4111-8111-111111111111")]}
    r1 = await http.post("/api/v1/sales/sync", headers=h, json=body)
    r2 = await http.post("/api/v1/sales/sync", headers=h, json=body)
    assert r1.json()["results"][0]["status"] == "CREATED" and r2.json()["results"][0]["status"] == "DUPLICATE"
    assert r1.json()["results"][0]["server_total"] == "7000.0000"
    sale_id = r1.json()["results"][0]["sale_id"]
    assert (await http.get(f"/api/v1/inventory/levels/{vid}", headers=h)).json()["total"] == "98.0000"

    # books reconcile; trial balance balanced; valuation == ledger
    tb = (await http.get("/api/v1/reports/trial-balance", headers=h)).json()
    assert tb["difference"] == "0.0000" and tb["balances"]["4000"] == "5932.2034"
    val = (await http.get("/api/v1/reports/stock-valuation", headers=h)).json()
    assert val["reconciled"] is True and val["stock_valuation"] == "274400.0000"

    # void, then it is idempotent
    assert (await http.post(f"/api/v1/sales/{sale_id}/void", headers=h, json={"reason": "wrong item rung up"})).json()["status"] == "VOIDED"
    assert (await http.get(f"/api/v1/inventory/levels/{vid}", headers=h)).json()["total"] == "100.0000"
    # movements are readable but the ledger is append-only
    mv = (await http.get(f"/api/v1/inventory/movements/{vid}", headers=h)).json()
    assert [m["type"] for m in mv] == ["VOID", "SALE", "RESTOCK"]


@pytest.mark.asyncio
async def test_another_business_gets_404_never_403_or_data(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    sa, ia = await onboard(http, admin)
    sb, ib = await onboard(http, admin)
    ha, hb = await login(http, sa), await login(http, sb)
    vid = (await http.post("/api/v1/catalog/products", headers=ha, json={"name": "A-only", "price": "10"})).json()["id"]
    assert (await http.get(f"/api/v1/inventory/levels/{vid}", headers=hb)).status_code == 404  # not 403: no existence leak
    assert (await http.get(f"/api/v1/inventory/movements/{vid}", headers=hb)).json() == []      # B sees none of A's ledger
    assert (await http.get(f"/api/v1/inventory/levels/{vid}", headers=ha)).status_code == 200
    r = await http.post("/api/v1/sales/sync", headers=hb, json={"batch_uuid": str(uuid.uuid4()), "sales": [sale_json(vid)]})
    assert r.json()["results"][0]["status"] == "REJECTED"  # B cannot sell A's product
    assert (await http.get("/api/v1/catalog/variants?query=A-only", headers=hb)).json() == []
    _ = (ia, ib)


@pytest.mark.asyncio
async def test_platform_and_tenant_surfaces_are_separated(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    assert (await http.get("/api/v1/admin/tenants", headers=h)).status_code == 403  # a merchant is not a platform admin
    assert (await http.get("/api/v1/catalog/variants", headers=admin)).status_code == 403  # nor the reverse, without impersonation
    assert (await http.get("/api/v1/admin/tenants")).status_code == 401
    assert (await http.get("/api/v1/admin/tenants", headers={"Authorization": "Bearer junk"})).status_code == 401
    names = [t["slug"] for t in (await http.get("/api/v1/admin/tenants", headers=admin)).json()]
    assert slug in names
    assert (await http.get("/api/v1/admin/analytics", headers=admin)).json()["tenants"] >= 1


@pytest.mark.asyncio
async def test_plans_and_overrides_gate_modules(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin, "WHOLESALE", "STARTER")  # STARTER has no customer credit
    h = await login(http, slug)
    assert "sales.customer_credit" not in (await http.get("/api/v1/sync/pull", headers=h)).json()["modules"]
    cid = (await http.post("/api/v1/customers", headers=h, json={"name": "Buyer", "phone_e164": "+255700000009"})).json()["id"]
    r = await http.post(f"/api/v1/customers/{cid}/account", headers=h, json={"credit_limit": "50000"})
    assert r.status_code == 403 and "not enabled" in r.json()["error"]["message"]
    # super admin upgrades the plan: the same user, after re-login, can now use it
    assert (await http.post(f"/api/v1/admin/tenants/{info['id']}/plan", headers=admin, json={"plan_code": "GROWTH"})).status_code == 200
    h = await login(http, slug)
    assert "sales.customer_credit" in (await http.get("/api/v1/sync/pull", headers=h)).json()["modules"]
    assert (await http.post(f"/api/v1/customers/{cid}/account", headers=h, json={"credit_limit": "50000"})).status_code == 201
    # an override can also switch a single module off
    assert (await http.post(f"/api/v1/admin/tenants/{info['id']}/features", headers=admin,
                            json={"module_key": "sales.customer_credit", "enabled": False})).status_code == 200
    h = await login(http, slug)
    assert "sales.customer_credit" not in (await http.get("/api/v1/sync/pull", headers=h)).json()["modules"]


@pytest.mark.asyncio
async def test_suspending_a_tenant_locks_it_out_immediately(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    assert (await http.get("/api/v1/catalog/variants", headers=h)).status_code == 200
    assert (await http.post(f"/api/v1/admin/tenants/{info['id']}/status", headers=admin, json={"status": "SUSPENDED"})).status_code == 200
    assert (await http.get("/api/v1/catalog/variants", headers=h)).status_code == 401
    assert (await http.post("/api/v1/auth/login", json={"username": "owner", "password": "owner-pass-123", "tenant_slug": slug})).status_code == 401


@pytest.mark.asyncio
async def test_support_impersonation_read_only_then_writes_blocked(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    r = await http.post("/api/v1/admin/impersonations", headers=admin, json={
        "tenant_id": info["id"], "reason": "Receipt printer misconfigured", "ticket_ref": "SUP-77", "minutes": 15})
    assert r.status_code == 201 and r.json()["mode"] == "READ"
    sup = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert (await http.get("/api/v1/catalog/variants", headers=sup)).status_code == 200  # can look
    w = await http.post("/api/v1/catalog/products", headers=sup, json={"name": "x", "price": "1"})
    assert w.status_code == 403 and "read-only" in w.json()["error"]["message"]  # cannot touch
    assert (await http.post(f"/api/v1/admin/impersonations/{r.json()['impersonation_id']}/end", headers=admin)).status_code == 204
    assert (await http.get("/api/v1/catalog/variants", headers=sup)).status_code == 401  # session ended -> token dead


@pytest.mark.asyncio
async def test_mpesa_callback_matches_an_offline_pending_payment(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    vid = (await http.post("/api/v1/catalog/products", headers=h, json={"name": "Soap", "price": "2000"})).json()["id"]
    async with maker() as s:  # webhook secret for this business
        from app.core.common import set_setting
        from app.core.tenancy import TenantContext, reset_context, set_context
        tok = set_context(TenantContext(tenant_id=info["id"], role="X"))
        await set_setting(s, "mpesa_webhook_secret", "whsec_test")
        await s.commit()
        reset_context(tok)
    sale = sale_json(vid, "1", "2000")
    sale["payments"] = [{"method": "MOBILE_MONEY", "amount": "2000", "reference": "SJK4X9PQ", "status": "PENDING", "provider": "MPESA_TZ"}]
    res = (await http.post("/api/v1/sales/sync", headers=h, json={"batch_uuid": str(uuid.uuid4()), "sales": [sale]})).json()["results"][0]
    assert res["status"] == "CREATED" and "MOBILE_MONEY_UNVERIFIED" in res["flags"]
    assert len((await http.get("/api/v1/payments/reconciliation", headers=h)).json()) == 1
    cb = {"reference": "SJK4X9PQ", "amount": "2000", "msisdn": "+255700111222"}
    assert (await http.post(f"/api/v1/payments/mpesa/callback/{slug}", json=cb, headers={"X-Webhook-Secret": "wrong"})).status_code == 403
    ok = await http.post(f"/api/v1/payments/mpesa/callback/{slug}", json=cb, headers={"X-Webhook-Secret": "whsec_test"})
    assert ok.status_code == 200 and ok.json()["matched"] is True
    assert (await http.get("/api/v1/payments/reconciliation", headers=h)).json() == []


@pytest.mark.asyncio
async def test_ai_endpoint_end_to_end_with_a_scripted_model(http, maker, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from tests.test_ai import FakeClient, resp, text, tool_use

    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    fake = FakeClient(resp([tool_use("t1", "get_sales_summary", {"period": "today"})], "tool_use"), resp([text("No sales yet today.")]))
    monkeypatch.setattr("app.api.routes.get_client", lambda: fake)
    r = await http.post("/api/v1/ai/messages", headers=h, json={"text": "How are sales today?"})
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "No sales yet today." and r.json()["tools"] == ["get_sales_summary"] and r.json()["credits_used"] >= 1
    usage = (await http.get("/api/v1/ai/usage", headers=h)).json()
    assert usage["used"] == r.json()["credits_used"] and usage["reserved"] == 0
    # platform owner sees the metering and can cut a tenant off
    ai = {u["tenant_id"]: u for u in (await http.get("/api/v1/admin/ai-usage", headers=admin)).json()}
    assert ai[info["id"]]["credits_used"] == usage["used"]
    assert list(ai[info["id"]]["by_model"]) == ["claude-sonnet-5-5"]
    assert (await http.post(f"/api/v1/admin/tenants/{info['id']}/ai-quota", headers=admin, json={"ai_enabled": False})).status_code == 200
    fake2 = FakeClient()
    monkeypatch.setattr("app.api.routes.get_client", lambda: fake2)
    blocked = await http.post("/api/v1/ai/messages", headers=h, json={"text": "again"})
    assert blocked.status_code == 429 and fake2.calls == []
    _ = SimpleNamespace


@pytest.mark.asyncio
async def test_offline_pin_hashes_are_only_for_low_privilege_staff_on_this_branch(http, maker) -> None:  # type: ignore[no-untyped-def]
    """Security review finding: sync/pull must never hand an OWNER/MANAGER PIN hash to a till."""
    from app.core.security import hash_pin
    from app.models.identity import UserBranchRole

    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    async with maker() as s:
        from app.core.tenancy import TenantContext, reset_context, set_context
        from app.models.identity import Branch

        tok = set_context(TenantContext(tenant_id=info["id"], role="X"))
        branch_id = (await s.execute(select(Branch.id))).scalars().first()
        for name, role in (("cash1", "CASHIER"), ("mgr1", "MANAGER"), ("kitchen1", "KITCHEN"), ("nopin", "CASHIER")):
            u = User(tenant_id=info["id"], username=name, role=role, password_hash=hash_password("x"),
                     pin_hash=None if name == "nopin" else hash_pin("123456"), default_branch_id=branch_id)
            s.add(u)
            await s.flush()
            s.add(UserBranchRole(user_id=u.id, branch_id=branch_id, role=role))
        await s.commit()
        reset_context(tok)
    staff = (await http.get("/api/v1/sync/pull", headers=h)).json()["staff"]
    assert {u["username"] for u in staff} == {"cash1", "kitchen1"}  # not the owner, not the manager, not PIN-less users
    assert all(u["pin_hash"].startswith("$argon2id$") for u in staff)
    r = await http.post("/api/v1/auth/pin", headers=h, json={"pin": "1234"})  # short PINs are refused
    assert r.status_code == 400 and "6 to 8" in r.json()["error"]["message"]


@pytest.mark.asyncio
async def test_writes_that_leave_pending_rows_still_commit(http, maker) -> None:  # type: ignore[no-untyped-def]
    """Regression: with function-scoped dependencies the context was cleared before the commit, so a request whose last
    write was only queued (the audit row of a stock adjustment) failed with 401 AFTER doing the work."""
    admin = await super_admin_headers(http, maker)
    slug, info = await onboard(http, admin)
    h = await login(http, slug)
    vid = (await http.post("/api/v1/catalog/products", headers=h, json={"name": "Adj item", "price": "100"})).json()["id"]
    r = await http.post("/api/v1/inventory/adjustments", headers=h,
                        json={"variant_id": vid, "quantity": "12", "reason_code": "DIRECT_RECEIPT", "unit_cost": "60"})
    assert r.status_code == 201, r.text
    assert (await http.get(f"/api/v1/inventory/levels/{vid}", headers=h)).json()["total"] == "12.0000"
    async with maker() as s:
        from app.core.tenancy import tenant_scope
        from app.models.identity import AuditLog

        with tenant_scope(info["id"]):
            actions = (await s.execute(select(AuditLog.action))).scalars().all()
        assert "stock.adjust" in actions  # the audit row was written, not lost


def test_every_route_session_commits_before_the_response() -> None:
    """The in-process client hides after-response cleanup, so assert the wiring: no route may hold a request-scoped session."""
    from fastapi.routing import APIRoute

    from app.core.db import get_session

    def walk(dep):  # type: ignore[no-untyped-def]
        for d in dep.dependencies:
            if d.call is get_session:
                yield d
            yield from walk(d)

    from app.api.routes import router

    seen = 0
    for route in router.routes:
        if isinstance(route, APIRoute):
            for d in walk(route.dependant):
                seen += 1
                assert d.scope == "function", f"{route.path} commits AFTER the response is sent"
    assert seen > 40


@pytest.mark.asyncio
async def test_back_office_reports_are_typed_gated_and_tenant_scoped(http, maker) -> None:  # type: ignore[no-untyped-def]
    admin = await super_admin_headers(http, maker)
    slug, _ = await onboard(http, admin, "WHOLESALE", "GROWTH")
    other, _ = await onboard(http, admin, "WHOLESALE", "GROWTH")
    h, h2 = await login(http, slug), await login(http, other)
    sales = (await http.get("/api/v1/reports/sales?period=today&group_by=payment_method", headers=h)).json()
    assert {"period", "from", "to", "totals", "groups"} <= sales.keys() and isinstance(sales["totals"]["revenue"], str)
    cid = (await http.post("/api/v1/customers", headers=h, json={"name": "Buyer", "phone_e164": "+255700000010"})).json()["id"]
    assert (await http.post(f"/api/v1/customers/{cid}/account", headers=h, json={"credit_limit": "50000"})).status_code == 201
    pcs = next(u["id"] for u in (await http.get("/api/v1/sync/pull", headers=h)).json()["uoms"] if u["name"] == "Pieces")
    vid = (await http.post("/api/v1/catalog/products", headers=h, json={"name": "Cement 50kg", "price": "3500", "cost": "3000",
                                                                         "sku": "CEM50", "base_uom_id": pcs})).json()["id"]
    sale = sale_json(vid, "1", "3500")
    sale["payments"], sale["customer_id"] = [{"method": "ON_ACCOUNT", "amount": "3500"}], cid
    assert (await http.post("/api/v1/sales/sync", headers=h, json={"batch_uuid": str(uuid.uuid4()), "sales": [sale]})).status_code == 200
    pay = await http.post(f"/api/v1/customers/{cid}/payments", headers=h, json={"amount": "500", "method": "CASH"})
    assert pay.status_code == 201, pay.text
    rows = (await http.get("/api/v1/reports/customer-balances", headers=h)).json()
    assert [r["customer_id"] for r in rows] == [cid] and rows[0]["balance"] == "3000.0000"
    lines = (await http.get(f"/api/v1/customers/{cid}/statement", headers=h)).json()["lines"]
    assert [x["amount"] for x in lines] == ["3500.0000", "-500.0000"] and lines[-1]["balance"] == "3000.0000"
    assert (await http.get("/api/v1/reports/customer-balances", headers=h2)).json() == []  # another business sees nothing
    assert (await http.get(f"/api/v1/customers/{cid}/statement", headers=h2)).status_code == 404  # cross-tenant: 404, never 403
