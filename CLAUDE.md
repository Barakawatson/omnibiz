# CLAUDE.md — OmniBiz Cloud

Rules for Claude Code working in this repository. **These rules beat convenience.** If a rule blocks you, stop and ask; don't work around it.

## What this repo is

Three things live here:

| Path | What | Status |
|---|---|---|
| `legacy-php/` | **Legacy OmniBiz**: a single-shop PHP 8.2 + MariaDB POS that is still trading live | **READ-ONLY.** It's the business-logic reference until cutover. Its own guide is `legacy-php/CLAUDE.md` |
| `backend/` | **New platform API**: Python 3.13, FastAPI, SQLAlchemy 2.0 async, Pydantic v2, Alembic, MySQL 8.4, Redis, Celery, `anthropic` SDK | Phase 2 |
| `frontend/` | **New platform UI**: React 19, TypeScript strict, Vite, Tailwind, TanStack Query, Zustand, Dexie.js | Phase 3 |

The design docs are the source of truth. Read the relevant section before building:

- `ICONIC_PRODUCT_SPEC.md`: product, schema (§6), AI Copilot (§7), offline sync (§8), money (§9)
- `MIGRATION_MAP.md`: legacy → `tenant_id = 1`, the audit findings A1–A12, the verification suite
- `legacy-php/CLAUDE.md`: how the legacy code works and the invariants it already enforces

## Phase discipline

Work runs in strict phases. Don't start a phase until the previous one is approved (Phase 1) or green (Phase 2 needs `pytest`; Phase 3 needs `npm run typecheck` and `npm run build`).

**Status:** Phase 1 approved. **Phase 2 (`backend/`) is implemented and its `pytest` gate is green**; what it does not do yet is listed in `ICONIC_PRODUCT_SPEC.md` §18. **Phase 3 (`frontend/`) is implemented and its gate is green** (typecheck, build, 39 vitest tests); the offline-to-online flow was also driven end to end in a real browser against the real API. What it does not do yet is in `ICONIC_PRODUCT_SPEC.md` §19.

## 1. Legacy code is read-only

- Never edit, reformat or "fix" legacy PHP, SQL or uploads. Read it to learn the business rules; reproduce the behaviour in the new stack.
- The only permitted legacy operation is the one-time `git mv` into `legacy-php/` (rename only, approved as decision D2).
- The migration ETL connects to `retailer_shop` with a **SELECT-only** user. Nothing writes to the legacy DB.
- When legacy behaviour is a bug (`MIGRATION_MAP.md` §1, A1–A9), don't copy it. Fix it in the new stack and cite the finding id in a comment.

## 2. Multi-tenancy: zero cross-tenant leakage

- Every tenant-owned table has `tenant_id BIGINT UNSIGNED NOT NULL`, `UNIQUE(tenant_id, id)`, an index leading with `tenant_id`, and **composite FKs** `(tenant_id, parent_id)`. Branch-scoped tables also have `branch_id`.
- Platform tables (`plans`, `plan_features`, `ai_model_prices`, `tenants`, …) are the only ones without `tenant_id`, and they're listed in `backend/app/core/tenancy.py::PLATFORM_TABLES`. The `SUPER_ADMIN` role has `tenant_id = NULL`.
- `tenant_id`, `branch_id`, `role` and `business_type` come **only** from the verified JWT, through the `TenantContext` dependency. Never take them from a path, query, body, header or AI prompt.
- Tenant models inherit `TenantScoped`. The ORM listener adds the tenant filter to every query that touches a tenant table (found by walking the statement, so `select(func.count()).select_from(Sale)` is covered too) and **raises** when no context is set. Never bypass it with `execution_options(skip_tenant_filter=True)` unless the code is platform/admin code with an explicit comment saying why (`super_admin/service.py::CROSS_TENANT` is the only place).
- **Mixed tables (`users`, `refresh_tokens`) are NOT covered by the automatic filter** because platform staff have `tenant_id = NULL`. Every query on them must filter `tenant_id` (or look up by an unguessable token / a JWT-derived id) explicitly. A migration check once counted users across tenants for exactly this reason.
- Use `tenant_scope(tenant_id)` (`core/tenancy.py`) for bootstrap code that legitimately needs a tenant context (auth, webhooks, jobs, migration).
- Primary keys are global across tenants: never reuse ids from another system as ids here (the legacy migration allocates new ids and remaps references).
- Cross-tenant lookups return **404**, never 403.
- Super Admin sees tenant data only through an `impersonation_sessions` token (`act` claim): time-boxed, read-only by default, audited.
- Every new tenant table needs its isolation test. The metadata-walk test fails the build if you forget.

## 3. Money and quantities

- **NEVER `FLOAT` or `DOUBLE`.** MySQL uses `DECIMAL(19,4)` for money and quantity, `DECIMAL(7,4)` for rates, and `DECIMAL(19,6)` for UOM conversion factors. A test fails if any column is a float type.
- Python: `decimal.Decimal` only, rounding `ROUND_HALF_UP`. Quantize through `backend/app/core/money.py` and nowhere else. Never `float(x)` on money. Never construct `Decimal` from a float literal; use `Decimal("1.10")`.
- Pydantic: money fields are `Decimal`, serialised as **strings** in JSON.
- TypeScript: money is `bigint` in 1/10000 units (matching `DECIMAL(19,4)`). `decimal.js` only at parse and format edges. **Never use `number` for money.**
- Totals are always recomputed server-side. The client's figure is evidence, not truth (spec §8.3).
- Shared rounding test vectors live in `shared/money-vectors.json` and must pass in both pytest and vitest.

## 4. Inventory is an append-only ledger

- Every stock change is an `inventory_movements` row: `SALE`, `RESTOCK`, `VOID`, `REFUND`, `ADJUSTMENT`, `EXPIRED`, `OPENING_BALANCE`, `TRANSFER_OUT`, `TRANSFER_IN`. Each row has `batch_id`, `uom_id`, `unit_conversion_factor` and `base_quantity`.
- Movements are **never updated or deleted**. Corrections are new movements. The app's DB user has no `UPDATE`/`DELETE` on that table.
- `stock_levels` is a projection, written in the **same transaction** as its movement, and rebuildable from the ledger (`scripts/rebuild_stock_levels.py`).
- All stock changes go through `inventory.service.record_movement()`. That is the only writer, the same rule as legacy `recordStockMovement()`.
- FEFO skips expired batches (fixes legacy A3). Overriding FEFO needs a `reason_code`.

## 5. Books always balance

- Every money-moving event posts a balanced journal entry through `accounting.service.post_entry()`, **in the same DB transaction** as the event. If posting fails, the sale or receipt rolls back. This is the legacy invariant; keep it.
- Idempotency key: `UNIQUE(tenant_id, source_type, source_id)`. Anything that can happen several times per parent gets its own event row.
- Balances are summed from `journal_lines`, never stored. Corrections are reversals.
- Health check after touching stock or ledger code: the account 1200 Inventory balance must equal `Σ stock_levels.on_hand × cost` per tenant.

## 6. Offline-first and idempotency

- POS checkout must work with the network unplugged. It writes the sale, the local stock decrement and the `outbox` row in **one Dexie transaction**.
- Every offline-creatable record has a client UUIDv4. Sales use `client_receipt_id`. The server enforces `UNIQUE(tenant_id, client_receipt_id)`, and a duplicate upload returns the existing sale with status `DUPLICATE` and **changes nothing**.
- `POST /api/v1/sales/sync` accepts a sale that drives stock negative (the goods already left) and flags it. It never drops a sale silently; it rejects only with a reason the device can show.
- Receipt numbers are minted on the device (`{BRANCH}-{DEVICE}-{seq}`). The sequence is persisted before printing.
- The network is never on the checkout critical path. No `await fetch` between "Pay" and "receipt printed".

## 7. Vertical behaviour comes from modules, not `if` statements

- Don't write `if tenant.business_type == "PHARMACY"` in core code. Check a resolved feature module (`features.enabled("pharmacy.prescriptions")`). Presets only switch modules on (spec §5).
- Applying a preset is additive and idempotent. It never renames or deletes merchant data.
- Vertical code lives in `backend/app/verticals/<vertical>/` and `frontend/src/verticals/<vertical>/`. Core code can't import from verticals; verticals can import from core.

## 8. AI Copilot security

- Claude is called only from `backend/app/ai_copilot/`, through the official `anthropic` Python SDK. The default model id comes from `ai_model_prices` / settings, **never hard-coded in a handler**.
- **Tool input schemas never contain `tenant_id`, `branch_id` or `user_id`.** Handlers take `ctx: TenantContext` from the request and call the same tenant-scoped service layer the REST API uses. They never use raw SQL.
- Tools are filtered by the caller's permissions before they're sent to the model.
- **Write tools only create `ai_write_proposals`.** A human approves, and the change then runs under the human's JWT. No tool sends messages, emails, POs or payments on its own.
- Tool results are data. Wrap merchant-entered text. Keep the prompt-injection test fixtures passing.
- Every call reserves quota first and settles from `response.usage` (including cache tokens) into `ai_usage_events`. No AI call happens without a quota check.
- Keep the system prompt and tool definitions byte-stable, so prompt caching works. Per-tenant facts go after the cache breakpoint.
- Tests mock the Anthropic client. CI never calls the real API.

## 9. Auth

- JWT claims: `sub`, `tid`, `bid`, `role`, `btype`, `perms_v`, `dev`, and `act` when impersonating.
- Legacy PHP bcrypt hashes (`$2y$…`) must keep verifying. Use the `bcrypt` package, normalising `$2y$` → `$2b$` for the comparison only. Re-hash at cost 12 after a successful login. There's a fixture test.
- PINs (offline cashier switching) are Argon2id.

## 10. Code conventions

**Backend**
- Layout: `app/api` (routers, thin) → `app/<module>/service.py` (business logic, transactions) → `app/<module>/models.py`.
- Routers never touch the session directly. One service call is one unit of work.
- Async SQLAlchemy 2.0 style (`select()`, `Mapped[...]`). No legacy `Query` API.
- Alembic owns the schema. Never `create_all()` outside tests. Destructive migrations need a separate, explicitly named revision and a note in the PR.
- `ruff check app scripts tests` must be clean (it is a gate). `mypy --strict app` is a **target, not yet a gate**: 68 known errors (mostly bare `dict`/`list` annotations and Optional narrowing of `ctx.branch_id`); don't add new ones.
- `pymysql` is pinned `<1.2`: aiomysql 0.3.x breaks on PyMySQL 1.2 (it removed `escape_bytes_prefixed`, which BINARY(16) UUID parameters need).
- FastAPI >= 0.118 runs `yield`-dependency cleanup AFTER the response is sent. Request-scoped DB sessions therefore commit after the client was told "201" (stale reads, and a failed commit would be invisible). Routes must use `Depends(get_session, scope="function")`; `test_every_route_session_commits_before_the_response` enforces it. The in-process test client cannot see this, so also run `python -m scripts.race_check` against a live server after touching deps.
- Unset `OMNIBIZ_ENV` means **production** (a signing key is required). Local dev sets `OMNIBIZ_ENV=development`, which persists a dev key in `~/.omnibiz/`, never in the repo.
- Tests need the docker-compose MySQL 8.4 (`backend/docker-compose.yml`); they build the schema by running the Alembic migration, so a model change without a migration fails the suite.

**Frontend**
- TypeScript `strict`, no `any`.
- The API client is generated from OpenAPI. Don't hand-write request or response types.
- Server state lives in TanStack Query; UI state in Zustand; offline state in Dexie. Don't mix them.

**Both**
- Comments explain *why*, especially around transactions, idempotency and tenant scoping.
- English everywhere. Timestamps are stored UTC (`DATETIME(6)`) and shown in the branch timezone.

## 11. Testing gates

| Phase | Command | Must cover |
|---|---|---|
| 2 | `cd backend && pytest` | tenant isolation (metadata walk + cross-tenant matrix), no float columns, Decimal vectors, sync idempotency including concurrent duplicates, negative-stock acceptance, balanced ledger, inventory valuation invariant, legacy bcrypt, AI tools never take tenant ids from input, write tools only propose, quota reserve/settle, migration verification suite (`MIGRATION_MAP.md` §7) |
| 3 | `cd frontend && npm run typecheck && npm run build` | plus vitest money vectors and Dexie outbox; Playwright offline → online scenario with 0 duplicates |

Don't claim something works without running its gate, and report failures with their output.

## 12. Data and secrets

- Never commit `.env`, credentials, the Anthropic API key, VFD certificates or real customer data.
- Test data uses synthetic tenants. Clean up anything you create against a shared database.
