"""Read-your-writes check against a RUNNING server: create a tenant, then list immediately. Misses must be 0.

    OMNIBIZ_BASE=http://127.0.0.1:8000 python -m scripts.race_check root <password>

The in-process test client cannot see this race (it waits for the whole app to finish, including after-response
cleanup), so it has to be checked over a real socket.
"""
import os
import sys
import uuid

import httpx

c = httpx.Client(base_url=os.environ.get("OMNIBIZ_BASE", "http://127.0.0.1:8000"), timeout=30)
tok = c.post("/api/v1/auth/login", json={"username": sys.argv[1], "password": sys.argv[2]}).json()["access_token"]
h = {"Authorization": f"Bearer {tok}"}
misses = 0
for _ in range(25):
    slug = "race-" + uuid.uuid4().hex[:8]
    r = c.post("/api/v1/admin/tenants", headers=h, json={
        "slug": slug, "name": slug, "business_type": "RETAIL", "plan_code": "STARTER", "owner_username": "owner",
        "owner_password": "owner-pass-123", "country": "TZ", "currency": "TZS", "timezone": "Africa/Dar_es_Salaam"})
    assert r.status_code == 201, r.text
    misses += not any(t["slug"] == slug for t in c.get("/api/v1/admin/tenants", headers=h).json())
print(f"created 25, read-your-write misses: {misses}")
sys.exit(1 if misses else 0)
