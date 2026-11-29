# ICONIC_PRODUCT_SPEC.md — OmniBiz Cloud

**Status:** Phase 1 draft, awaiting approval. Research date: 2026-11-29.
**Companion docs:** `MIGRATION_MAP.md` (legacy → tenant 1), `CLAUDE.md` (engineering rules).

---

## 0. One-paragraph pitch

OmniBiz Cloud is a POS for merchants whose internet drops and whose customers pay by M-Pesa. Every till runs a full local copy of its branch in IndexedDB. A sale never waits for the network, and the server makes duplicate sales impossible. One codebase serves five verticals: retail, restaurant, pharmacy, wholesale and salon. Each tenant switches on only the modules its preset enables. An AI Store Manager, built on Claude, answers questions about *that tenant's* numbers and drafts the boring work: reorders, expiry markdowns, end-of-day summaries. **The merchant approves every action it proposes.** The platform owner runs everything from a Super Admin console: tenants, plans, AI quotas and audited support access.

---

## 1. Competitive research (summary)

Sources are in §17. These are the findings the product is built on.

### 1.1 Who does what best

| Area | Best in class | What they do | Their limit |
|---|---|---|---|
| Variants | **Lightspeed** | Matrix of up to 3 attributes, CSV import of matrices ([R-Series](https://retail-support.lightspeedhq.com/hc/articles/229130188)) | Retail only |
| Scale barcodes | **Toast** | Configurable prefix and payload (weight *or* price) with decimals ([Toast](https://support.toasttab.com/en/article/Configure-Embedded-Barcodes)) | Square: price-embedded only ([7419](https://squareup.com/help/article/7419-scanning-bar-codes-from-label-printing-scales-on-point-of-sale)) |
| Cashier speed | **Lightspeed X** | Hotkeys with an Alt+/ cheat sheet ([X-Series](https://x-series-support.lightspeedhq.com/hc/en-us/articles/25534134339867)) | Square, Toast and Loyverse are touch-only |
| Kitchen pacing | **Toast** | Fire by prep time, so a whole ticket finishes together; expo override ([Toast](https://doc.toasttab.com/doc/platformguide/adminFireByPrepTime.html)) | |
| Modifiers | **Toast** | Nested groups with min/max, repeat caps and cycle warnings ([Toast](https://support.toasttab.com/en/article/Building-Nested-Modifiers)) | Kiosk supports one nesting level only |
| Split bills | **Toast / Lightspeed K** | By item, by seat, evenly by covers; shared items spread across seats | |
| KDS routing | **Square KDS** | Prep and expo stations, routing by category, source and dining option ([Square](https://squareup.com/help/ie/en/article/7959-route-orders-with-your-kds)) | |
| Customer credit | **Lightspeed R** | Credit limits, on-account tender, deposits for layaway ([Lightspeed](https://retail-support.lightspeedhq.com/hc/articles/228840007)) | Toast house accounts don't work offline |
| Multi-UOM | **Square** (Plus) | Sell-by units such as case = 12, deducting from a base unit ([7237](https://squareup.com/help/article/7237-stock-conversion-sell-by)) | Paid tier; others have nothing native |
| Commissions | **Square Appointments** | Flat or tiered rates, auto-attribution, product + service checkout | Custom tiers need Premium |
| Offline | **Toast local sync** | LAN hub keeps POS, KDS, printers and scales running ([Toast](https://doc.toasttab.com/doc/platformguide/platformOfflineModeLocalSync.html)) | Needs one wired hub. Swipe only; no loyalty or house accounts; checks can't be closed offline |
| AI | **Lightspeed** (Oct 2026 beta) | Agentic features that "prepare actions the merchant approves" ([press](https://www.lightspeedhq.com/news/lightspeed-ai-expands-from-insights-to-action-with-new-agentic-capabilities-for-retail/)) | Online only, retail only |

### 1.2 Gaps nobody fills, which are our wedge

1. **Pharmacy is unserved by mainstream POS.** Square has no lot or expiry tracking, and merchants have been asking for it in a long-running thread ([request](https://community.squareup.com/t5/Feature-Requests/Square-Feature-Request-Expiration-Date-Tracking/idi-p/810906)). Lightspeed lists expiry tracking as unsupported on its own "bad fit" page ([Lightspeed](https://product-info.lightspeedhq.com/x-series-bad-fit-sectors)). None of the four has prescriptions or controlled-drug registers.
2. **East Africa is unserved.** Square doesn't process payments in Kenya ([Square](https://square.com/help/us/en/article/4956)). Toast and Lightspeed aren't present. Loyverse is popular there but has no native M-Pesa.
3. **Nobody has true offline mode across several devices.** Toast needs a single hub. Loyverse can't share open tickets between devices offline ([Loyverse](https://help.loyverse.com/help/offline-work-of-pos)). Square's offline card payments expire after 72 hours ([8106](https://squareup.com/help/us/en/article/8106-offline-payments-time-limits)).
4. **Wholesale is weak everywhere.** None of the four has first-class tiered price lists, and only Square has multiple UOMs, on a paid tier.
5. **Trust.** The FTC and seven states sued Toast on 2026-10-29 over hidden fees and $150-per-month early-termination fees ([FTC](https://ftc.gov/news-events/news/press-releases/2026/10/ftc-states-take-action-against-toast-inc-over-hidden-unauthorized-fees-deceptive-subscription)). Square merchants report fund holds of 90 to 180 days. Lightspeed forced merchants onto its payments product. Transparent pricing with no contract is a feature.
6. **No multi-tenant reseller or franchisor console** exists at any of them. Our Super Admin is that console, from day one.

### 1.3 How we beat each one

| Competitor | Their best thing | Our answer |
|---|---|---|
| Square | Polished ecosystem, AI assistant | Works in markets where Square doesn't process payments. M-Pesa native. Pharmacy and wholesale included, not paid add-ons |
| Toast | Kitchen pacing | The same prep-time firing, plus offline that needs no hub and lets you close checks offline. No contracts |
| Lightspeed | Retail depth, agentic AI | Batch/expiry and multi-UOM in the core product. The AI proposes and the merchant approves, across every vertical, and works over local data |
| Loyverse | Free, simple, East Africa reach | Just as simple to start, with real restaurant, pharmacy and accounting depth (double-entry ledger inherited from the legacy app) |

---

## 2. Product principles (tie-breakers)

1. **The till never waits.** Scan-to-line in under 100 ms. Checkout commits locally in under 300 ms. The network is never on the critical path.
2. **The server makes duplicates impossible.** The client retries forever. The server guarantees each sale exists once.
3. **The books always balance.** Every sale, stock movement and payment produces a balanced journal entry, in the same transaction (a legacy invariant we keep).
4. **History is append-only.** Stock and money are never edited, only reversed.
5. **AI proposes, humans approve.** The Copilot writes drafts. A human click commits.
6. **Vertical behaviour comes from modules, not `if` statements.** Presets switch modules on. Core code never branches on `business_type`.
7. **Honest by default.** Every number on screen traces back to stored rows. The UI shows sync state and offline risk explicitly.

---

## 3. Surfaces & roles

| Surface | Route | Users | Online? |
|---|---|---|---|
| Super Admin console | `/admin` | `SUPER_ADMIN` (`tenant_id = NULL`), `PLATFORM_SUPPORT` | Online only |
| Back office | `/app` | `OWNER`, `MANAGER`, `ACCOUNTANT`, `STOREKEEPER` | Reports need a connection; catalogue edits are queued |
| POS register | `/pos` | `CASHIER` and above | **Offline-first** |
| Kitchen Display | `/kds` | `KITCHEN` | Offline-first (LAN relay, §8.6) |
| Customer display | `/pos#customer` | — | Same device, `BroadcastChannel` (legacy feature, kept) |

The five tenant roles carry over 1:1 from the legacy roles, with their permission keys (`purchasing_approve`, `pos_void`, `disposal_approve`, …). There are also two new roles: `KITCHEN` (KDS only) and `STYLIST` (salon service provider: own appointments and own commission).

---

## 4. Multi-tenancy

### 4.1 Isolation model: shared MySQL with mandatory `tenant_id`

MySQL has no native row-level security. Isolation is enforced in **four independent layers**, so a bug in one doesn't leak data:

1. **Identity.** `tenant_id`, `branch_id`, `role` and `business_type` come only from the verified JWT (`TenantContext`, set by a FastAPI dependency). They are never read from a path, query, body or AI prompt.
2. **ORM guard.** Every tenant-owned model inherits `TenantScoped`. A SQLAlchemy `do_orm_execute` listener adds `with_loader_criteria(TenantScoped, tenant_id == ctx.tenant_id)` to every SELECT, and a `before_flush` listener stamps or validates `tenant_id` on every INSERT and UPDATE. If a query runs with no context, it **raises**. It never runs unscoped.
3. **Database constraints.** Every parent has `UNIQUE(tenant_id, id)`, and every child FK is **composite**, `(tenant_id, parent_id) → parent(tenant_id, id)`. Even raw SQL can't link a tenant-2 sale line to a tenant-1 product.
4. **Tests.** A pytest walks `Base.metadata` and fails if any table outside the platform allow-list lacks `tenant_id`, a `(tenant_id, …)` leading index, or composite FKs. A second suite seeds two tenants and calls every endpoint as tenant A with tenant B's ids, expecting 404 (never 403, which would confirm the row exists).

Platform tables have no `tenant_id`: `plans`, `plan_features`, `ai_model_prices`, `tenants`, and `users` rows where `tenant_id IS NULL`.

### 4.2 JWT

- Access token: 15 minutes, EdDSA-signed.
- Refresh token: 30 days, rotating, stored hashed, revocable per device.
- Claims:

```json
{ "sub": "user:42", "tid": 7, "bid": 3, "role": "CASHIER", "btype": "RESTAURANT",
  "perms_v": 12, "dev": "device:19", "iat": 0, "exp": 0,
  "act": { "sub": "user:1", "imp": "imp_8f2c" } }
```

- `perms_v` is the version of the role-permission set. If the server's version is newer, it rejects the token and the client refreshes.
- `act` appears only during impersonation (§4.4).
- **Offline:** a POS device keeps a *device credential* plus a cached, signed staff roster, so cashiers can PIN-switch while offline. PINs are verified against Argon2id hashes stored locally. Sales are stamped with the offline staff id and re-attributed on sync.

### 4.3 Plans, feature flags & quotas

| Plan | Branches | Devices | Modules | AI credits / month | Price idea |
|---|---|---|---|---|---|
| Starter | 1 | 2 | Core POS + preset basics | 200 | Free |
| Growth | 3 | 10 | + purchasing, credit/AR, KDS, batches | 2,000 | $19 / branch |
| Pro | 10 | 50 | + multi-branch transfers, price lists, commissions, controlled-drug register | 10,000 | $49 / branch |
| Enterprise | ∞ | ∞ | Everything + SSO + custom quotas | custom | contract-free, monthly |

- **AI credit** = 1/1000 USD of model cost. It's computed from `usage` (input, output, cache write and cache read tokens) × the `ai_model_prices` row. Credits are model-neutral, so swapping models doesn't break quotas.
- **Feature resolution:** `plan_features` ∪ `tenant_feature_overrides` (set by the Super Admin) ∩ `preset_modules`. The result is resolved per request and cached in Redis for 60 s. The POS gets the resolved set when it syncs.

### 4.4 Super Admin console (`/admin`)

| Screen | What it does |
|---|---|
| Tenants | List with MRR, plan, business type, last sync and health. Create a tenant with the onboarding wizard (preset, branches, owner invite). Suspend or reactivate |
| Plans | Create and edit plans, feature flags and quotas. Per-tenant overrides with an expiry date |
| AI | Per-tenant AI credits used vs. quota, cost by model, top tools, refusal/error rate. Kill switch per tenant or globally |
| Platform analytics | GMV, sales count, active devices, offline-sync backlog, p95 sync latency, error budget |
| **Support impersonation** | Needs a reason, a ticket reference and a duration (max 60 min). **Read-only by default**; write access needs a second confirmation and is logged. Issues a JWT with the `act` claim. The tenant UI shows a red banner, and the tenant owner sees the session in their audit log |
| Audit | Every platform action, immutable and exportable |

Super Admins **cannot** read tenant data outside an impersonation session. The `SUPER_ADMIN` role has no tenant context, so the ORM guard (§4.1) blocks it.

---

## 5. Business verticals (presets)

### 5.1 How presets work

`business_type` ∈ `RETAIL`, `RESTAURANT`, `PHARMACY`, `WHOLESALE`, `SERVICE`, set on the tenant. A branch can override it, for example a pharmacy chain with a café branch. Applying a preset is **additive and idempotent**, the same rule as the legacy `businessApplyTemplate()`. It:

1. switches on modules in `tenant_feature_flags`;
2. seeds departments, categories, units, tax classes and the chart of accounts (skipping anything that already exists by name);
3. selects the **POS layout** (§5.3).

It never deletes or renames anything. Every module can be switched on in every preset, so a retail shop can still use batches.

| Module key | RETAIL | RESTAURANT | PHARMACY | WHOLESALE | SERVICE |
|---|---|---|---|---|---|
| `catalog.variants` | ● | ○ | ○ | ● | ○ |
| `catalog.scale_barcodes` | ● | ○ | | ○ | |
| `catalog.modifiers` | ○ | ● | | | ○ |
| `catalog.multi_uom` | ○ | | ● | ● | |
| `pricing.price_lists` | ○ | | ○ | ● | |
| `inventory.batches` (FEFO) | ○ | ○ | ● (mandatory) | ● | |
| `inventory.expiry_alerts` | ○ | ○ | ● | ○ | |
| `restaurant.floor_plan` | | ● | | | |
| `restaurant.kds` | | ● | | | |
| `restaurant.tabs` | | ● | | | |
| `pharmacy.prescriptions` | | | ● | | |
| `pharmacy.controlled_register` | | | ● | | |
| `sales.customer_credit` (AR) | ○ | ○ | ○ | ● | ○ |
| `sales.layaway` | ○ | | | ● | |
| `purchasing.orders` | ● | ● | ● | ● | ○ |
| `loyalty.points` | ● | ● | ○ | | ● |
| `service.appointments` | | | ○ (clinic) | | ● |
| `service.commissions` | | | | | ● |

● = on by default, ○ = available.

### 5.2 Vertical workflows

**Retail & supermarket**
- *Scan-first register:* the focus always returns to the scan field, and a hardware scanner is detected by the timing between keystrokes (legacy `SCAN_MAX_GAP_MS`, kept).
- *Hotkeys:* F2 search, F4 qty, F6 discount, F8 park, F9 pay, F10 cash exact, Esc void line. Alt+/ shows the cheat sheet.
- *Scale barcodes:* `scale_barcode_rules` per tenant. Each rule has a prefix (20–29), a `payload` of WEIGHT or PRICE, digit positions, decimals and check-digit validation. There's a test-scan screen, and everything works offline. This beats Square (price-only) and matches Toast.
- *Variants:* a matrix of up to 3 attributes. Each variant has its own SKU, barcode, price and stock. CSV import.
- *Loyalty:* points as a percentage of spend, with tiers. It works offline: the balance is held optimistically and reconciled on sync.

**Restaurant, cafe & bar**
- *Floor plan:* a drag-and-drop editor with sections and table shapes. Table state is FREE / SEATED / ORDERED / BILL / DIRTY, with a timer per table.
- *Orders:* seat numbers, courses, and "Send" vs. "Fire course". **Fire by prep time** (Toast-style): each item has `prep_seconds`, and the KDS staggers starts so a course finishes together.
- *Modifiers:* nested groups with `min`/`max`/`max_repeat`. A cycle check runs on save. Required groups are prompted first.
- *Split bill:* by item, by seat, evenly by N, or by amount. Shared items are spread across seats.
- *Tabs:* open tabs with an M-Pesa deposit, or a card pre-auth where a card processor exists.
- *KDS:* stations (grill, bar, cold). Routing rules by category, order type and modifier. Expo screen, bump bar keys, prep timers with colour thresholds, and a printer fallback.

**Pharmacy & clinic** *(the wedge vertical)*
- *Batches are mandatory:* every receipt needs `batch_number` and `expiry_date`.
- *FEFO:* every sale line resolves to batches automatically. **Expired batches are never picked** (fixes legacy bug A3). Picking a later batch than FEFO suggests needs a reason code, which is logged.
- *Expiry radar:* 30/60/90-day buckets, valued at cost, with suggested markdowns and supplier-return candidates. Disposal reuses the legacy three-step request → approve → confirm workflow, with a certificate.
- *Prescriptions:* prescriber, patient (name, phone, age, optional ID), Rx number, dosage instructions printed on a label, and a scanned Rx image. Items flagged `requires_prescription` can't be sold without one.
- *Controlled substances:* an append-only `controlled_substance_log` with a running balance per batch, pharmacist sign-off (PIN), and a daily reconciliation against sales. It exports in a register format; the Kenya PPB and Tanzania TMDA templates need confirming, see §16.
- *Units:* tablet / strip / box with conversion (multi-UOM), and the price is set per UOM.

**Wholesale, hardware & agro-vet**
- *Multi-UOM:* each variant has a base unit and alternate units (box = 12 pieces, carton = 10 boxes, bag 50 kg). Each unit has its own barcode and price. Receiving, counting and selling all work in any unit; the stock ledger stores `base_quantity` and `unit_conversion_factor`.
- *Price lists:* RETAIL / WHOLESALE / DISTRIBUTOR, plus quantity tiers (e.g. 1–9 @ 1,000, 10+ @ 900). The price list is assigned per customer or customer group.
- *Customer credit:* credit limit, payment terms, on-account tender, statements by SMS/WhatsApp, M-Pesa part-payments, aging buckets. **Works offline** against a cached balance and limit; going over the limit needs a manager PIN.
- *Layaway:* deposits, a scheduled balance, and refunds of deposits on cancel (a Lightspeed gap).
- *Purchase orders:* supplier price history, partial receipts, the payable aging inherited from legacy, and the EFD receipt gate on final payment (kept from legacy).

**Service & salon**
- *Appointments:* services with a duration, buffer and price. Calendar per staff member. SMS/WhatsApp reminders. Walk-in queue.
- *Checkout:* services and retail products in one cart. Each line is attributed to a provider.
- *Commissions:* flat or tiered, per staff and service, with effective dating. Tips are attributed. A commission report is produced per pay period.

### 5.3 Adaptive POS layouts

The layout is a function of the resolved modules, not of `business_type`. Each layout is a React route-level component composed from shared primitives:

| Layout | Chosen when | Primary panel |
|---|---|---|
| `ScanRegister` | `catalog.scale_barcodes` or the RETAIL default | Scan field + line list + hotkey bar |
| `FloorRegister` | `restaurant.floor_plan` | Floor plan → table order screen with seats/courses |
| `DispenseRegister` | `pharmacy.prescriptions` | Search + batch picker + Rx panel |
| `TradeRegister` | `pricing.price_lists` + `sales.customer_credit` | Customer-first: credit header, UOM picker per line |
| `BookingRegister` | `service.appointments` | Day calendar → checkout |

The AI drawer, sync badge, shift controls and payment sheet are shared by every layout.

---

## 6. Data model

**Conventions (apply to every table unless noted):**
- `id BIGINT UNSIGNED PK AUTO_INCREMENT`.
- `tenant_id BIGINT UNSIGNED NOT NULL`, plus `UNIQUE(tenant_id, id)`.
- Composite FKs `(tenant_id, x_id)`.
- `created_at`, `updated_at` as `DATETIME(6)` UTC.
- `deleted_at` where soft-deletable.
- `version INT` for optimistic concurrency on sync-editable rows.
- Money is `DECIMAL(19,4)`, quantity `DECIMAL(19,4)`, rates `DECIMAL(7,4)`, conversion factors `DECIMAL(19,6)`.
- **No FLOAT or DOUBLE anywhere**; a test enforces it.
- Offline-creatable rows carry `client_uuid BINARY(16)` with `UNIQUE(tenant_id, client_uuid)`.
- Branch-scoped tables add `branch_id`.

### 6.1 Platform

| Table | Key columns |
|---|---|
| `plans` | code, name, price, limits_json |
| `plan_features` | plan_id, module_key, enabled, quota_json |
| `ai_model_prices` | model_id, input_per_mtok, output_per_mtok, cache_read_per_mtok, cache_write_per_mtok, effective_from |
| `tenants` | slug UNIQUE, name, business_type, plan_id, status, country, currency, timezone, costing_method (`WEIGHTED_AVERAGE`/`BATCH_ACTUAL`), ai_enabled |
| `tenant_feature_overrides` | tenant_id, module_key, enabled, expires_at, set_by |
| `subscriptions` | tenant_id, plan_id, period_start, period_end, status |
| `ai_quota_periods` | tenant_id, period, credits_limit, credits_used |
| `impersonation_sessions` | super_admin_id, tenant_id, reason, ticket_ref, mode (`READ`/`WRITE`), started_at, ends_at, ended_at |
| `platform_audit_log` | actor_id, action, tenant_id NULL, details_json, ip |

### 6.2 Tenant core & identity

| Table | Key columns |
|---|---|
| `branches` | code, name, address, business_type_override NULL, timezone NULL |
| `devices` | branch_id, code, name, kind (`REGISTER`/`KDS`/`BACKOFFICE`), credential_hash, last_seq, last_seen_at, app_version, is_active |
| `users` | tenant_id **NULL for SUPER_ADMIN**, username, email, phone, password_hash, pin_hash, must_reset_password, is_active, default_branch_id. `UNIQUE(tenant_id, username)` |
| `user_branch_roles` | user_id, branch_id, role |
| `role_permissions` | tenant_id, role, permission_key, version |
| `refresh_tokens` | user_id, device_id, token_hash, expires_at, revoked_at |
| `tenant_settings` | key, value, value_type |
| `audit_log` | branch_id, user_id, actor_user_id (impersonator), action, entity_type, entity_id, details_json |

### 6.3 Catalogue & pricing

| Table | Key columns |
|---|---|
| `departments` | key (immutable), name, icon, color, sort_order, is_active |
| `categories` | name, department_key, parent_id, kds_station_id NULL |
| `units_of_measure` | name, abbreviation, kind |
| `tax_classes` | code, name, rate, is_inclusive, fiscal_code (TRA mapping) |
| `products` | name, department_key, category_id, brand, description, usage, tax_class_id, track_expiry, requires_prescription, is_controlled, prep_seconds, service_duration_min, status |
| `product_attributes` | product_id, name, position (max 3) |
| `product_variants` | product_id, sku, barcode, attribute_values_json, base_uom_id, price, promo_price, promo_active, cost_price, average_cost, reorder_level, min_stock, max_stock, is_pos_visible, is_enabled. `UNIQUE(tenant_id, barcode)`, `UNIQUE(tenant_id, sku)` |
| `product_uoms` | variant_id, uom_id, factor (base units per this unit), barcode, is_base, is_sellable, is_purchasable |
| `price_lists` | code, name, currency, is_default |
| `price_list_entries` | price_list_id, variant_id, uom_id, min_qty, price |
| `product_images` | product_id, storage_key, sort_order |
| `scale_barcode_rules` | prefix, payload (`WEIGHT`/`PRICE`), item_code_start, item_code_len, value_start, value_len, decimals, check_digit |
| `modifier_groups` | name, min_select, max_select, max_repeat, is_required, prompt_order |
| `modifier_options` | group_id, name, price_delta, variant_id NULL (consumes stock), child_group_id NULL |
| `product_modifier_groups` | product_id, group_id, sort_order |
| `bundles` | product_id (bundle), component_variant_id, qty |

### 6.4 Inventory (append-only ledger + projection)

| Table | Key columns |
|---|---|
| `storage_locations` | branch_id, name, type |
| `suppliers` | name, contact, phone, email, tin, payment_terms_days, is_active |
| `inventory_batches` | branch_id, variant_id, batch_number, expiry_date, unit_cost, received_at, supplier_id, status (`ACTIVE`/`DEPLETED`/`DISPOSED`/`QUARANTINED`). `UNIQUE(tenant_id, branch_id, variant_id, batch_number)` |
| **`inventory_movements`** | branch_id, variant_id, batch_id NULL, **movement_type** (`SALE`, `RESTOCK`, `VOID`, `REFUND`, `ADJUSTMENT`, `EXPIRED`, `OPENING_BALANCE`, `TRANSFER_OUT`, `TRANSFER_IN`), reason_code, quantity (signed, in `uom_id`), uom_id, **unit_conversion_factor**, **base_quantity** (= quantity × factor), unit_cost, balance_after, reference_type, reference_id, client_uuid, user_id, occurred_at, recorded_at. **No UPDATE/DELETE grants for the app user** |
| `stock_levels` | branch_id, variant_id, batch_id (0 = unbatched), on_hand, reserved, updated_at. PK `(tenant_id, branch_id, variant_id, batch_id)`. A projection, updated in the same transaction as each movement and rebuildable from the ledger |
| `stock_transfers` / `_lines` | from_branch_id, to_branch_id, status, lines with variant, batch, qty |
| `stock_counts` / `_lines` | branch_id, status, counted_by; lines with expected, counted, variance |
| `purchase_orders` / `_lines` | supplier_id, branch_id, status, due_date, source (`MANUAL`/`AI_DRAFT`), ai_conversation_id NULL; lines with variant, uom, factor, qty, unit_price, received_qty |
| `goods_receipts` / `_lines` | po_id, receipt_no, total_value, journal_entry_id; lines with batch_number, expiry_date, qty, uom |
| `supplier_payments`, `supplier_ledger_entries` | as legacy, plus tenant |
| `stock_requests` / `_lines`, `disposal_requests` / `_lines` | as legacy |

### 6.5 Sales, payments, customers

| Table | Key columns |
|---|---|
| `customers` | name, phone_e164, email, tin, address, customer_group, price_list_id NULL, loyalty_points, client_uuid. `UNIQUE(tenant_id, phone_e164)` |
| `customer_accounts` | customer_id, credit_limit, payment_terms_days, status |
| `customer_ledger_entries` | account_id, entry_type (`CHARGE`/`PAYMENT`/`ADJUSTMENT`/`OPENING_BALANCE`), amount (signed), sale_id NULL, payment_ref, occurred_at, client_uuid |
| `shifts` | branch_id, device_id, opened_by, opening_float, opened_at, closed_at, expected_cash, counted_cash, variance, client_uuid |
| **`sales`** | branch_id, device_id, shift_id, **client_receipt_id BINARY(16)** (`UNIQUE(tenant_id, client_receipt_id)`), receipt_number (`UNIQUE(tenant_id, receipt_number)`), channel, order_type (`COUNTER`/`DINE_IN`/`TAKEAWAY`/`DELIVERY`), table_id NULL, customer_id NULL, customer snapshot columns, cashier_id, price_list_id, subtotal, discount_total, tax_total, total, total_cost, gross_profit, amount_paid, change_due, status (`COMPLETED`/`VOIDED`/`REFUNDED`/`PARTIALLY_REFUNDED`/`OPEN_TAB`), void/refund fields, client_created_at, synced_at, source, sync_flags (e.g. `NEGATIVE_STOCK`, `PRICE_DRIFT`, `CREDIT_LIMIT_EXCEEDED`) |
| `sale_lines` | sale_id, line_no, variant_id, name_snapshot, uom_id, unit_conversion_factor, quantity, base_quantity, unit_price, unit_cost, line_discount, tax_class_id, tax_rate, tax_amount, line_total, seat_no, course_no, staff_id (commission), prescription_id |
| `sale_line_modifiers` | sale_line_id, option_id, name_snapshot, price_delta, qty |
| `sale_line_batches` | sale_line_id, batch_id, base_qty, unit_cost, override_reason NULL |
| `sale_payments` | sale_id, method (`CASH`/`MOBILE_MONEY`/`CARD`/`BANK_TRANSFER`/`ON_ACCOUNT`/`LOYALTY`/`VOUCHER`), provider (`MPESA_KE`/`MPESA_TZ`/`AIRTEL`/`TIGO`/…), amount, reference, status (`PENDING`/`CAPTURED`/`FAILED`/`REFUNDED`), matched_at, client_uuid |
| `mobile_money_events` | provider, raw payload, msisdn_hash, amount, reference, matched_payment_id NULL (C2B callbacks used for after-the-fact matching) |
| `refunds` / `refund_lines` | sale_id, reason, lines → inventory `REFUND` movements |
| `parked_carts` | device_id, cashier_id, status (legacy lifecycle), cart_json, client_uuid |
| `cancelled_carts` | as legacy |
| `day_closes` / `day_close_departments` | branch_id, close_date, totals, legacy_breakdown JSON |
| `fiscal_receipts` | sale_id, provider (`TRA_VFD`/…), status (`QUEUED`/`SUBMITTED`/`ACCEPTED`/`REJECTED`), fiscal_number, verification_code, qr_payload, attempts, last_error |

### 6.6 Vertical tables

| Table | Key columns |
|---|---|
| `floor_plans`, `dining_tables` | branch_id, name, layout_json / section, shape, seats, x, y, status |
| `kitchen_stations` | branch_id, name, kind (`PREP`/`EXPO`), printer_id NULL |
| `kds_routing_rules` | station_id, match_category_id / match_order_type / match_modifier_id, priority |
| `kitchen_tickets` / `_items` | sale_id or tab_id, station_id, course_no, status, fire_at, started_at, bumped_at, client_uuid |
| `prescriptions` | patient_name, patient_phone, patient_age, prescriber_name, prescriber_reg_no, rx_number, issued_on, image_key, notes |
| `controlled_substance_log` | branch_id, variant_id, batch_id, direction (`IN`/`OUT`/`ADJUST`), qty, running_balance, sale_line_id NULL, prescription_id NULL, pharmacist_id, signed_at. Append-only |
| `services` | product_id, duration_min, buffer_min |
| `appointments` | branch_id, customer_id, staff_id, service_id, starts_at, ends_at, status, sale_id NULL, client_uuid |
| `commission_rules` / `staff_commissions` | staff_id, service_id/category_id, type (`FLAT`/`PERCENT`/`TIERED`), tiers_json, effective_from / sale_line_id, amount, period |
| `loyalty_ledger` | customer_id, points (signed), sale_id, reason |

### 6.7 Accounting (legacy model, made multi-tenant)

`ledger_accounts`, `journal_entries` (with `UNIQUE(tenant_id, source_type, source_id)`) and `journal_lines` keep their legacy semantics: balances are summed, never stored, and corrections are reversals. Plus `expenses`. Posting rules are the legacy table in `legacy-php/CLAUDE.md` ("The accounting behind stock"), extended with:

| Event | Debit | Credit |
|---|---|---|
| Credit sale | 1100 Accounts Receivable + COGS | Sales Revenue + Inventory |
| Customer pays account | Cash / Mobile | 1100 Accounts Receivable |
| Refund | Sales Returns + Inventory | Cash / Mobile / AR + COGS |
| Transfer out / in | — | — (ledger-neutral, but movements are always paired) |
| Tax collected | — | 2100 Taxes Payable (per tax class) |

### 6.8 Sync & AI

| Table | Key columns |
|---|---|
| `sync_batches` | device_id, batch_uuid, received_at, item_count, results_json (audit of every upload) |
| `catalog_change_log` | entity_type, entity_id, op, version, changed_at (feeds delta pulls) |
| `ai_conversations` | user_id, branch_id, surface (`POS`/`BACKOFFICE`), title, status |
| `ai_messages` | conversation_id, role, content_json (complete content blocks preserved), model |
| `ai_tool_calls` | message_id, tool_name, input_json, output_summary, status, duration_ms, write_proposal_id NULL |
| `ai_write_proposals` | tool_name, payload_json, status (`PENDING`/`APPROVED`/`REJECTED`/`EXPIRED`), decided_by, decided_at |
| `ai_usage_events` | conversation_id, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, credits, request_id |

---

## 7. AI Store Manager (Claude Copilot)

### 7.1 Architecture

```
React drawer ──SSE──▶ POST /api/v1/ai/conversations/{id}/messages
                          │  TenantContext from JWT (tenant_id, branch_id, role)
                          │  quota.reserve(tenant) ── Redis, atomic
                          ▼
                    Agent loop (Anthropic Python SDK, Messages API, streaming)
                          │  system prompt + tool defs: cached prefix
                          │  for each tool_use block:
                          │     registry[tool].handler(ctx, validated_input)
                          │        └─ calls the SAME tenant-scoped service layer as the REST API
                          │     returns tool_result (data only)
                          ▼
                    usage → ai_usage_events → quota.settle()
```

- **Why the Messages API with our own loop, not a hosted agent:** every tool reads our tenant database inside our network. We need per-iteration quota checks, a hard cap of 8 tool iterations, and a write-approval gate between the model and the database.
- **Model.** You specified `claude-sonnet-4-6`. **I recommend `claude-sonnet-5-5`:** it's the current Sonnet and costs less ($2 / $10 per MTok vs. $3 / $15). The model is a row in `ai_model_prices`, chosen per plan. Bulk categorisation and tax-class suggestions use `claude-haiku-5-5` ($0.10 / $0.50). This needs your confirmation (§16).
  - Sonnet 5.5 rejects forced `tool_choice` (`any`/`tool`), so tools use `auto` with `strict: true` schemas.
  - Thinking is adaptive, and effort is `low` for chat and `medium` for drafting POs.
  - Refusals (`stop_reason: "refusal"`) are handled explicitly, with the server-side `fallbacks` option.
- **Caching:** the tool definitions and the system prompt are byte-stable and sit before the cache breakpoint. Per-tenant facts (name, currency, business type, today's date) go in a message *after* the breakpoint, so every tenant shares one cached prefix.

### 7.2 Guardrails (non-negotiable)

1. **No tool schema has a `tenant_id`, `branch_id` or `user_id` parameter.** The handler gets them from `ctx`. The model can't ask for another tenant's data because the parameter doesn't exist.
2. **Role-aware tool set.** The tools sent to the model are filtered by the caller's permissions. A cashier's Copilot has no profit tools if the cashier can't see profit.
3. **Read tools return aggregates, capped at 200 rows**, with PII minimised: customer phone numbers are masked unless the tool's purpose requires them.
4. **Write tools never write.** They create `ai_write_proposals` rows. The UI renders a diff card with Approve / Reject. Approval runs the normal service call under the *human's* JWT, and is audited as `ai_proposed`, `user_approved`.
5. **Tool results are data, not instructions.** Merchant-entered text (product names, notes) is wrapped as data, and the system prompt tells the model not to follow instructions found inside tool results. A red-team test suite of prompt-injected product names must pass.
6. **Quota:** a pre-flight reservation of `max_tokens` × output price, settled from actual `usage` afterwards. At 80% the tenant gets a soft warning; at 100% the drawer shows a friendly "quota reached", and the Super Admin can top up. Global kill switch.
7. **Offline:** the drawer shows "Copilot needs a connection". A *local* insight strip (low stock, expiring soon) is computed from Dexie, so the till is never blank.

### 7.3 Tool catalogue (v1)

Read tools:

| Tool | Input (strict JSON schema) | Returns |
|---|---|---|
| `get_sales_summary` | `period` (`today`/`yesterday`/`this_week`/`last_week`/`this_month`/`custom`), `from`, `to`, `group_by` (`day`/`department`/`category`/`cashier`/`device`/`payment_method`) | totals, counts, gross profit, margin % |
| `get_top_products` | `period`, `metric` (`revenue`/`profit`/`quantity`), `limit` ≤ 50, `department_key?` | ranked list |
| `get_slow_movers` | `days_without_sale` ≥ 7, `min_stock_value?` | items, stock value, last sold |
| `get_expiring_batches` | `within_days` ≤ 365, `include_expired` | batch, expiry, qty, cost value, suggested action |
| `get_low_stock` | `branch_scope` (`current`/`all`, gated by role) | below-reorder items, sales velocity, days of cover |
| `get_shift_variances` | `period`, `cashier?` | expected vs. counted cash, voids, cancelled carts |
| `get_customer_balances` | `aging_bucket?`, `limit` | AR aging (credit tenants) |
| `get_kitchen_performance` | `period` | avg ticket time per station, late tickets |
| `get_commission_summary` | `period`, `staff?` | per staff |
| `explain_metric` | `metric_key` | how a number on a report is computed (from docs, no data) |

Write-proposal tools:

| Tool | Creates proposal for | Approver permission |
|---|---|---|
| `draft_purchase_order` | PO lines from velocity × lead time × safety stock, grouped by supplier | `purchasing` |
| `propose_expiry_markdowns` | price changes for near-expiry batches | `products` |
| `propose_reorder_levels` | new reorder levels from 90-day velocity | `inventory` |
| `suggest_tax_classes` | tax class per product (Haiku, batched) | `products` |
| `import_catalog_from_document` | products/prices from a supplier invoice photo/PDF or CSV (vision); matched against existing SKUs | `products` |
| `schedule_owner_summary` | daily end-of-day summary via WhatsApp/SMS/email at a chosen time | `OWNER` only |

### 7.4 Proactive jobs (Celery beat, per tenant timezone)

- **End-of-day summary:** after the day closes, a fixed-template report built from `get_sales_summary` + `get_low_stock` + `get_expiring_batches`. Claude writes a 5-line narrative, which is sent through the chosen channel. Each send costs credits and is visible in usage.
- **Reorder radar:** at 06:00 local time it creates a `draft_purchase_order` proposal when days of cover drops below lead time. It never sends anything to the supplier.
- **Expiry radar:** weekly 30/60/90-day digest.

---

## 8. Offline-first & sync

### 8.1 Dexie stores (per device, per branch)

`catalog` (variants, UOMs, prices, modifiers, scale rules), `stock` (on hand per variant/batch), `customers` (+ credit balance/limit), `staff` (roster + PIN hashes), `settings` (resolved modules, tax classes, payment methods), `tables`, `outbox` (pending mutations), `sales` (local copies, 30 days), `tickets` (KDS), `syncState` (cursors, last_seq).

### 8.2 Checkout offline

1. Build the cart from Dexie. Prices, tax and FEFO batch suggestions are computed locally with **integer minor units** in TypeScript (`bigint` scaled by 10⁴, matching `DECIMAL(19,4)`). Rounding is `ROUND_HALF_UP` and identical to the server; a shared JSON test-vector file is run in both pytest and vitest.
2. Mint `client_receipt_id = crypto.randomUUID()` (v4) and `receipt_number = {BRANCH}-{DEVICE}-{seq}`, where `seq` is a device-local monotonic counter persisted in Dexie *before* the receipt prints.
3. Write the sale, decrement local stock and append to `outbox`, all in **one Dexie transaction**. Then print.
4. The sync worker posts the outbox in batches (≤ 50) to `POST /api/v1/sales/sync`, with exponential backoff and jitter, forever.

### 8.3 `POST /api/v1/sales/sync` contract

- Request: `{ device_id, batch_uuid, sales: [SalePayload…] }`.
- For each sale, in its own DB transaction:
  1. `INSERT … ` with `UNIQUE(tenant_id, client_receipt_id)`. On a duplicate key, return `{status: "DUPLICATE", sale_id}` and **change nothing**. This is the idempotency guarantee.
  2. **The server recomputes every total** from its own prices *as of `client_created_at`* (price history) and its own tax rules. If they differ from the client's, **the client's charged amount stands**, because the customer has already paid. The sale is flagged `PRICE_DRIFT` for review.
  3. Stock: write `SALE` movements. If on-hand would go negative, **accept** (the goods physically left), flag `NEGATIVE_STOCK`, and raise a stock-count task. A tenant setting can switch to quarantining such sales instead.
  4. Ledger: post the balanced journal entry in the same transaction (legacy invariant).
  5. Credit sales that exceed the server-side limit are accepted and flagged `CREDIT_LIMIT_EXCEEDED` (the manager PIN was taken locally).
- Response: per-sale `{client_receipt_id, status: CREATED|DUPLICATE|REJECTED, sale_id, flags[], server_totals}`. A `REJECTED` sale stays in the outbox and surfaces in a "needs attention" tray. It is never silently dropped.

### 8.4 Pull side

`GET /api/v1/sync/pull?cursor=…` returns catalogue, price, stock, customer and settings deltas from `catalog_change_log`. Stock is server-authoritative: the server snapshot replaces local `stock`, and the outbox's unsynced sales are re-applied on top of it.

### 8.5 Payments offline

- **Cash:** always available.
- **M-Pesa / mobile money:**
  - Online: STK push (Daraja), with the payment confirmed in-app.
  - Offline: the cashier records the customer's M-Pesa confirmation code (`PENDING`). On sync, the server matches it against `mobile_money_events` (C2B callbacks) by code, amount and time window. Unmatched payments go to a reconciliation queue, which the AI can explain.
  - A per-tenant **offline exposure cap** (amount per sale and per day of unverified mobile money) is shown to the cashier.
- **Card:** depends on the processor integration (Phase 4+). It's disabled offline unless the processor supports store-and-forward.
- **On account:** works offline against the cached balance and limit.

### 8.6 Restaurant multi-device offline

Devices on the same LAN elect a **relay**, the longest-running register, and exchange tickets and table state over a WebSocket on the local network. If the relay disappears, another device takes over (no single wired hub, unlike Toast). Every mutation is still an outbox item with a `client_uuid`, so the cloud dedupes whichever device uploads it first. *This is the most complex part of the project, and I propose it for a Phase 3.5 milestone; see §16.*

---

## 9. Money, tax & numbers

- Python: `Decimal`, context precision 28, `quantize(Decimal("0.0001"), ROUND_HALF_UP)` at every persisted boundary. Display rounding is done per currency: TZS/KES/UGX have 0 display decimals, USD has 2. `money.py` is the single module allowed to quantize.
- TypeScript: amounts are `bigint` in 1/10000 units. **`number` is never used for money**; a lint rule bans arithmetic on fields typed `Money`. `decimal.js` only at the parse and format edges.
- Tax per line from `tax_class`, inclusive or exclusive. The inclusive split is `tax = gross − gross / (1 + rate)`, the same formula as legacy `posCheckout()`, done in Decimal.
- Sale-level discounts are allocated to lines pro-rata, largest-remainder, so line taxes sum exactly.

## 10. Fiscalisation (Tanzania TRA VFD first)

Per `legacy-php/docs/TRA_FISCAL_INTEGRATION_AUDIT.md`, the shop can't fiscalise by calling TRA directly. That needs an approved VFD supplier. So:

- A `FiscalProvider` interface (`submit(sale) → FiscalResult`), with a `TRA_VFD_SUPPLIER` adapter once a supplier is chosen and a `NULL` provider by default.
- A Celery queue serialised per fiscal identity (the TRA rule is one transaction at a time).
- Offline sales are fiscalised on sync. The receipt prints "fiscal receipt pending" and the QR code is available in the customer's digital receipt link later. Whether TRA allows this must be confirmed with the supplier (open item in §16).
- Corrections are new offsetting receipts, never edits.

## 11. API surface (v1)

`/api/v1/auth/{login,refresh,logout,pin-switch,device-register}` ·
`/api/v1/admin/{tenants,plans,ai-usage,analytics,impersonations}` (`SUPER_ADMIN`) ·
`/api/v1/catalog/{products,variants,uoms,price-lists,modifiers,scale-rules,import}` ·
`/api/v1/inventory/{movements,levels,batches,transfers,counts,disposals,requests}` ·
`/api/v1/purchasing/{orders,receipts,payments,suppliers}` ·
`/api/v1/sales/{sync,/{id},/{id}/void,/{id}/refund}` · `/api/v1/sync/pull` ·
`/api/v1/payments/{mpesa/stk,mpesa/callback,reconciliation}` ·
`/api/v1/customers/{…,/{id}/account,/{id}/statement}` ·
`/api/v1/restaurant/{floor-plans,tables,tickets,stations}` ·
`/api/v1/pharmacy/{prescriptions,controlled-register}` ·
`/api/v1/service/{appointments,commissions}` ·
`/api/v1/reports/{sales,profit-loss,trial-balance,z-report,stock-valuation,expiry,ar-aging}` ·
`/api/v1/ai/{conversations,messages(SSE),proposals/{id}/approve|reject,usage}`.

OpenAPI is generated and the TypeScript client is generated from it, so the frontend never hand-writes request types.

## 12. Performance & reliability targets

| Metric | Target |
|---|---|
| Scan → line (local) | p95 < 100 ms with 50k variants in Dexie |
| Checkout commit (local) | p95 < 300 ms |
| `/sales/sync` | p95 < 400 ms per 50-sale batch |
| First catalogue download | 50k variants < 20 s on 3G (gzip + paged) |
| Offline duration supported | ≥ 7 days with no data loss |
| API availability | 99.9% monthly |
| Copilot first token | p95 < 2.5 s |

## 13. Security

- Bcrypt for staff passwords (legacy-compatible, §6 of MIGRATION_MAP). Argon2id for PINs.
- Rate-limited login, with lockout plus CAPTCHA after repeated failures (a known legacy gap).
- Secrets in environment variables or a vault, never in the DB. Uploads are MIME-checked and size-capped (fixes the legacy profile/PO upload weakness noted in `legacy-php/CLAUDE.md`).
- All tenant data is encrypted at rest. `msisdn` is stored hashed in `mobile_money_events`.
- Every privileged action goes to the audit log, which is append-only.

## 14. Testing strategy (gate for each phase)

- **pytest (Phase 2 gate):**
  - tenant isolation (metadata walk + cross-tenant endpoint matrix)
  - Decimal vectors (shared with the frontend)
  - sync idempotency (same batch ×3 → one sale), concurrent duplicate uploads (two workers, one wins)
  - negative-stock acceptance
  - ledger balance after every service
  - inventory valuation invariant
  - legacy bcrypt `$2y$` fixture
  - AI tools: mocked Anthropic client, asserting that **no tool handler ever receives a tenant id from model input** and that write tools only create proposals
  - prompt-injection fixtures
  - quota reserve/settle under concurrency
- **Frontend (Phase 3 gate):** `npm run typecheck`, `npm run build`, vitest for money math and Dexie outbox, Playwright offline scenario (go offline → 20 sales → online → 20 synced, 0 dupes).

## 15. Phase 2 & 3 deliverables

**Phase 2 (`/backend`):**
- FastAPI app with modules `super_admin`, `tenants`, `auth`, `catalog`, `verticals/{restaurant,pharmacy,wholesale,service}`, `sales`, `inventory`, `payments`, `ai_copilot`, `reports`.
- SQLAlchemy 2.0 async models and Alembic migrations for §6.
- Preset seeders for the 5 verticals.
- `scripts/migrate_legacy.py`.
- Docker Compose with MySQL 8.4 and Redis.
- The pytest suite (§14) green.

**Phase 3 (`/frontend`):**
- React 19 + TS strict + Vite + Tailwind + TanStack Query + Zustand + Dexie.
- `/admin` console, `/app` back office essentials, `/pos` with the 5 adaptive layouts and the AI drawer.
- Typecheck and build green.

## 16. Decisions I need from you

| # | Decision | My recommendation |
|---|---|---|
| D1 | AI model: you specified `claude-sonnet-4-6` | Use **`claude-sonnet-5-5`** (current Sonnet, cheaper), configurable per plan. Haiku 5.5 for bulk jobs |
| D2 | Move legacy files into `/legacy-php` at the start of Phase 2 (rename only) | **Yes**. The live XAMPP shop must then point Apache at `legacy-php/` |
| D3 | Add `TRANSFER_OUT`/`TRANSFER_IN` to the movement enum | **Yes** (needed for multi-branch) |
| D4 | Offline sales that drive stock negative | **Accept and flag** (default), with a per-tenant option to quarantine instead |
| D5 | Price conflicts on sync | **The client's charged amount stands**, flagged `PRICE_DRIFT` |
| D6 | Multi-device restaurant offline (LAN relay) | Defer to **Phase 3.5**. Phase 3 ships single-device offline plus online KDS |
| D7 | First mobile-money provider | **M-Pesa Tanzania (Vodacom) + Kenya Daraja** in Phase 4. Phase 2 ships the manual-reference flow plus the C2B matching model |
| D8 | Controlled-drug register format | I'll use a generic register. You confirm the **TMDA (TZ) / PPB (KE)** column requirements before go-live |
| D9 | Fiscal: which approved VFD supplier | Your call. Phase 2 ships the `FiscalProvider` interface with a null provider |
| D10 | Costing method default for new tenants | `WEIGHTED_AVERAGE` (legacy). `BATCH_ACTUAL` is available, and recommended for pharmacies |

## 17. Research appendix (sources)

Square: [scale barcodes](https://squareup.com/help/article/7419-scanning-bar-codes-from-label-printing-scales-on-point-of-sale), [stock conversion](https://squareup.com/help/article/7237-stock-conversion-sell-by), [offline payments](https://squareup.com/help/us/en/article/7777-process-card-payments-with-offline-mode), [offline limits](https://squareup.com/help/us/en/article/8106-offline-payments-time-limits), [KDS routing](https://squareup.com/help/ie/en/article/7959-route-orders-with-your-kds), [bar tabs](https://squareup.com/help/us/en/article/8455-enable-and-configure-preauthorization-for-bar-tabs), [transfers](https://squareup.com/help/us/en/article/8300-create-transfer-orders-with-square-for-retail), [Appointments](https://squareup.com/us/en/appointments/features), [Square AI](https://squareup.com/us/en/press/square-releases-ai), [international](https://square.com/help/us/en/article/4956), [expiry feature request](https://community.squareup.com/t5/Feature-Requests/Square-Feature-Request-Expiration-Date-Tracking/idi-p/810906).
Toast: [embedded barcodes](https://support.toasttab.com/en/article/Configure-Embedded-Barcodes), [fire by prep time](https://doc.toasttab.com/doc/platformguide/adminFireByPrepTime.html), [nested modifiers](https://support.toasttab.com/en/article/Building-Nested-Modifiers), [local sync offline](https://doc.toasttab.com/doc/platformguide/platformOfflineModeLocalSync.html), [offline cards](https://doc.toasttab.com/doc/platformguide/adminOfflineCCPayments.html), [Toast IQ](https://pos.toasttab.com/news/toast-expands-toast-iq-smart-ai-assistant), [FTC action](https://ftc.gov/news-events/news/press-releases/2026/10/ftc-states-take-action-against-toast-inc-over-hidden-unauthorized-fees-deceptive-subscription).
Lightspeed: [matrix](https://retail-support.lightspeedhq.com/hc/articles/229130188), [X-Series shortcuts](https://x-series-support.lightspeedhq.com/hc/en-us/articles/25534134339867-Sell-screen-keyboard-shortcuts-on-desktop), [customer credit](https://retail-support.lightspeedhq.com/hc/articles/228840007), [K-Series split](https://k-series-support.lightspeedhq.com/hc/articles/360051089493-Splitting-a-bill), [bad-fit sectors](https://product-info.lightspeedhq.com/x-series-bad-fit-sectors), [agentic AI](https://www.lightspeedhq.com/news/lightspeed-ai-expands-from-insights-to-action-with-new-agentic-capabilities-for-retail/).
Loyverse: [features](https://loyverse.com/features), [pricing](https://loyverse.com/en-us/pricing), [offline](https://help.loyverse.com/help/offline-work-of-pos), [reviews](https://www.capterra.com/p/150632/Loyverse-POS/reviews).
Pharmacy / East Africa: [iVend Pulse Pharma (KE)](https://pulse.ivend.com/product/pulse-pharma/), [PioneerRx PSE tracking](https://pioneerrx.com/blog/featured-feature-pse-tracking), [Pesapal Sabi M-Pesa POS](https://www.pesapal.com/blog/m-pesa-integration-on-pesapal-sabi-pos).

*Not verified during research:* Loyverse's scale-barcode layout and UOM support; Lightspeed K-Series offline card acceptance; tiered price lists at any of the four; Kenyan pharmacy vendors' PPB compliance claims; and whether TRA allows deferred fiscalisation of offline sales.

---

## 18. Phase 2 status: what was built, and where it differs from this spec

**Built and tested** (`backend/`, 103 tests, MySQL 8.4 via docker compose, schema built by running the Alembic migration): 93 tables with composite tenant FKs and append-only triggers; the tenant guard; Decimal money; the inventory ledger with FEFO that skips expired batches; the double-entry ledger; the idempotent offline sync (`POST /sales/sync`) with void and refund; purchasing (PO, approve, receive with batches, pay with EFD gate); mobile-money callback matching; the five verticals' core rules (pharmacy prescription gate and controlled-drug register, restaurant KDS routing with fire-by-prep-time and split bills, wholesale credit accounts with statements and UOM and price-list tiers, salon appointments and commissions); the 16 AI tools with approval-gated writes, quota metering and the end-of-day summary job; auth with legacy-bcrypt compatibility, rotating refresh tokens, PIN switch and support impersonation; the Super Admin API; and the legacy migration (`MIGRATION_MAP.md` section 9).

**Deviations from the sections above**

| Spec said | Built |
|---|---|
| AI quota reserved in Redis (7.2) | Reserved and settled in the database with row locks. Simpler to make correct under concurrency; Redis is configured for Celery only |
| AI replies stream over SSE (7.1) | `POST /ai/messages` returns the whole turn. Streaming is a Phase 3 concern |
| `catalog_change_log` feeds delta pulls (6.8) | Not built. `GET /sync/pull` sends a snapshot, or an `updated_at` delta for variants; stock is always sent whole |
| Sync recomputes prices as of `client_created_at` (8.3) | Compares against the CURRENT price and flags `PRICE_DRIFT`; there is no price-history table yet |
| Catalog import from an invoice photo (7.3) | The tool accepts rows the model extracted from an attachment; the upload endpoint is not built |
| Owner summary via WhatsApp/SMS/email (7.4) | The job and scheduling are built; delivery goes through a `Notifier` interface whose default only logs. Real channels need provider credentials |
| Base model `claude-sonnet-4-6` (prompt) | `claude-sonnet-5-5` (decision D1), configurable; bulk jobs use `claude-haiku-5-5` |

**Tables that exist but have no service logic yet:** `stock_transfers`, `stock_counts`, `stock_requests` and `disposal_requests` (the pharmacy disposal of an expired batch IS built), `loyalty_ledger` (points are not accrued), `fiscal_receipts` (no `FiscalProvider` yet), `bundles`, `product_attributes`, `expenses`, `shifts` (no open/close API), `day_closes`. Layaway, the LAN relay for restaurants (D6), M-Pesa STK push and the Daraja integration are not built.

**Found by the tests while building, and fixed** (worth knowing because each is a trap):
1. The tenant filter skipped aggregate-only queries such as `select(func.count()).select_from(Sale)`, which would have let a report or an AI tool total another business's sales. The guard now walks the statement for tenant tables.
2. Checking for an existing sale with `SELECT ... FOR UPDATE` before inserting took gap locks, and concurrent uploads of the same sale deadlocked. The first look is now a plain read, and `sync_batch` retries MySQL deadlocks.
3. Reusing legacy ids as primary keys collides across tenants; the migration now allocates new ids and remaps references.
4. `users` is not covered by the automatic tenant filter (platform staff have no tenant), and a verification count that forgot to filter it counted every tenant's users.
5. **Offline PIN hashes (security review, fixed):** `sync/pull` originally shipped the Argon2 PIN hash of every active user, owner included, to every till. A 4-8 digit PIN is brute-forceable from a hash, so a compromised till could recover the owner's PIN. Now only CASHIER, KITCHEN and STYLIST users on the same branch are included, and PINs must be 6-8 digits. Owners, managers, accountants and storekeepers can only hand over online. **Residual risk:** a cashier's PIN can still be recovered from a stolen till; a server pepper held on the device would not help, because the device holds it. Offline hand-over also cannot rate-limit guesses. If that matters to a tenant, make PIN switch online-only for them.
6. **Device login and branch scope (security review, fixed):** `register_device` issued a secret that login never checked, and any user could name any branch's till. Device login now requires `device_code` + `device_secret` (looked up by the secret hash, since codes repeat across branches), and non-owners must hold a `user_branch_roles` row for the till's branch; PIN hand-over applies the same branch check.
7. **Login throttle (security review, fixed):** counters were keyed on `username.lower()`, but MySQL matches usernames case- and accent-insensitively, so spelling variants dodged the lockout. The throttle now also counts against the resolved user id (and normalises names with NFKD + casefold). The failure counters live in Redis (fixed 15-minute window), so every API worker shares them; if Redis is unreachable each worker falls back to its own in-memory counters (weaker, logged). **Known limit:** there is no per-IP or per-device limit yet.

---

## 19. Phase 3 status: the frontend

`frontend/`: React 19, TypeScript strict, Vite, Tailwind, TanStack Query, Zustand, Dexie. Gate: `npm run typecheck` clean, `npm run build` ok, `npm test` 39 passing. Beyond the gate, it was driven in a real browser against the real API and database: platform sign-in, onboarding a pharmacy through the form, the pharmacy register, an online sale, then **the API killed**, a page reload (catalogue still loads from IndexedDB), an offline sale, the prescription rule refusing an Rx item offline, the API restarted with a token the server no longer accepted, and the queued sale uploading by itself. Server totals matched the till exactly: stock, ledger balance, tax and valuation reconcile.

**Built:** bigint money that passes the SAME vectors as the backend; a cart/tender engine ported line for line from the server checkout; Dexie store with an outbox; offline checkout in one transaction with device-minted receipt numbers; background upload with backoff, refresh-and-retry on 401, and a "needs attention" tray for rejected sales; catalogue pull that re-applies queued sales to stock; the adaptive register (scan, floor, dispense, trade, booking layouts chosen from enabled MODULES, never business type); split payment with an offline M-Pesa code that is matched after sync; the AI Store Manager drawer with approve/reject for proposals and an offline low-stock strip; the Super Admin console (analytics, onboarding with a vertical preset, plan, AI quota and kill switch, time-boxed audited support access with a visible banner). The API client is generated from OpenAPI (`npm run gen:api`).

**Not built or not verified**
- The back office (`/app`) is a read-only first cut: sales summary and top products, low stock, expiry, stock valuation, trial balance, customer balances with statements (all typed, bigint money, driven in a browser against real rows). Still missing: purchasing, stock counts, price lists, user management and any write action (record a customer payment, adjust stock). Purchasing and stock counts also lack list endpoints on the API.
- Restaurant: a table picker and seat/course per line exist, but no floor-plan editor, no KDS screen, no split-bill UI (the logic is on the server).
- Salon: staff attribution on lines exists, but no appointment calendar. Wholesale: no price-tier display offline (tier prices are not in the pull), no layaway.
- No till registration or PIN-switch screen (the API has both). A till without a registered device uses a random tag in its receipt numbers.
- Playwright was not used; the offline scenario is covered by vitest with fake-indexeddb plus the manual browser run above. The support-impersonation screen and the AI drawer against a real model were not exercised in the browser (no API key).
- No mobile layout work, no i18n (Swahili), no printing, no barcode-scanner timing detection.

**Found by running it, and fixed**
1. **Writes were acknowledged before they were committed.** FastAPI 0.118 runs `yield`-dependency cleanup after the response is sent, so the session committed after the client got "201 Created": the first screen showed an empty list right after onboarding a business, and a failed commit would have been invisible. Sessions are now function-scoped (commit before the response); the context flushes before it is cleared. A structural test enforces it and `scripts/race_check.py` proves it over a real socket (0 of 25 misses).
2. **That fix exposed a missing test:** stock adjustments failed with 401 after doing the work, because the tenant context was cleared before a pending audit row was written. Now covered.
3. **A restarted dev server invalidated every session** (random signing key per process), and the till never recovered because it refreshed only shortly before expiry. The dev key is now persisted in `~/.omnibiz/jwt-dev-key.pem` (created owner-only, outside the repo; a group-readable file is refused on POSIX), production refuses to start without `OMNIBIZ_JWT_PRIVATE_KEY_PEM`, an unset `OMNIBIZ_ENV` means production (fail closed; local work sets `OMNIBIZ_ENV=development`), and the client refreshes and retries on any 401.
4. Receipt numbers had no device part on an unregistered till (`1-null-000001`), so two tills of one branch could collide; they now get a stable random tag.
5. **One browser, several businesses.** A single shared IndexedDB would have let a second login on the same device read, or upload, the first business's customers, staff PIN hashes and unsent sales. The local database is now named per business and branch (`omnibiz-t{tid}-b{bid}`); sign-out revokes the refresh token server-side and wipes personal data but KEEPS unsent sales (dropping takings is worse than leaving them) and deletes the whole database when the outbox is empty; ending a support session deletes the tenant database from the admin's machine and closes the impersonation server-side.
