# OmniBiz Cloud: backend

FastAPI + SQLAlchemy 2 (async) + MySQL 8.4. Design docs are in the repo root (`ICONIC_PRODUCT_SPEC.md`, `MIGRATION_MAP.md`, `CLAUDE.md`).

## Run it

```powershell
docker compose up -d                                  # MySQL 8.4 on :3307, Redis on :6380
python -m venv .venv ; .venv\Scripts\pip install -e ".[dev]"
$env:ALEMBIC_URL = "mysql+pymysql://root:omnibiz@127.0.0.1:3307/omnibiz"   # or set OMNIBIZ_SYNC_DATABASE_URL
.venv\Scripts\alembic upgrade head
$env:OMNIBIZ_ENV = "development"                     # unset = production, which requires OMNIBIZ_JWT_PRIVATE_KEY_PEM
$env:OMNIBIZ_SUPER_ADMIN_PASSWORD = "a-long-password"
.venv\Scripts\python -m scripts.create_super_admin --username root     # also seeds plans + AI prices
.venv\Scripts\uvicorn app.main:app --reload                            # http://127.0.0.1:8000/docs
```

Set `OMNIBIZ_ANTHROPIC_API_KEY` to enable the AI Store Manager (see `.env.example`). Without it every other
feature works and AI endpoints answer "not configured". CI never calls the real API: tests use a scripted fake client.

## Test

```powershell
.venv\Scripts\python -m pytest          # builds a fresh MySQL database through the Alembic migration
.venv\Scripts\ruff check app scripts tests
```

The tests need the `docker compose` MySQL (root/omnibiz on :3307). They create `omnibiz_test` and `legacy_fixture`.

## Migrate a legacy OmniBiz shop

```powershell
# use a MySQL user with SELECT only on the legacy database
python -m scripts.migrate_legacy --legacy-url mysql+pymysql://reader:pw@127.0.0.1:3306/retailer_shop `
    --slug iringa-duka --name "Iringa Duka" --business-type RETAIL --dry-run     # verifies, then rolls back
python -m scripts.migrate_legacy ... --apply                                      # commits only if every check passes
```

The module migrates the financial and stock spine (users, customers, catalogue, batches, movements, sales, ledger).
See the docstring in `app/migration/legacy.py` for what is not migrated yet.

## Layout

`app/core` config, money, tenancy guard, security, deps ·
`app/models` 93 tables (spec section 6) ·
`app/{accounting,inventory,catalog,sales,purchasing,payments,reports}` services ·
`app/verticals/*` restaurant, pharmacy, wholesale, service (hooked into core; core never imports them) ·
`app/ai_copilot` tools, agent loop, quota, jobs ·
`app/auth`, `app/super_admin`, `app/tenants`, `app/presets` ·
`app/api/routes.py` HTTP API · `alembic/` migrations · `scripts/` CLIs · `tests/`

## Run the UI

```powershell
cd ..\frontend ; npm install
npm run gen:api     # regenerate src/api-types.ts from the API (run with the backend venv active)
npm run dev         # http://localhost:5173 (proxies /api to :8000); typecheck: npm run typecheck; tests: npm test
```

`python -m scripts.race_check <user> <password>` checks, over a real socket, that a write is committed before the response.
