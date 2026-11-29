# MIGRATION_MAP.md — OmniBiz legacy PHP → multi-tenant platform

**Status:** Phase 1 draft, awaiting approval. No code written, no data moved.
**Source:** MariaDB 10.4 database `retailer_shop`, 37 tables, built by `includes/*_schema.php` (POS schema v9, inventory v8).
**Target:** MySQL 8.4, schema defined in `ICONIC_PRODUCT_SPEC.md` §6. Every legacy row lands in **`tenant_id = 1`, `branch_id = 1`**.
**Rule:** the legacy code and database are **read-only**. The ETL connects with a `SELECT`-only MySQL user. Nothing in this plan writes to `retailer_shop`.

---

## 1. Audit findings that shape the migration

All of these come from reading the code. Each has a design response in the new platform.

| # | Finding | Where | Consequence | New design |
|---|---|---|---|---|
| A1 | **All money math is PHP `float`** with `round(…, 2)`. Columns are `DECIMAL(14,2)`, but every value passes through a float on its way in and out. | `posCheckout()` `includes/pos_functions.php:366-519`, `recordStockMovement()` | Tolerances like `+ 0.005` and `+ 0.0005` exist to hide float drift. | Python `Decimal` with `ROUND_HALF_UP` everywhere. No tolerances. `DECIMAL(19,4)` columns. |
| A2 | **Checkout has no idempotency key.** If a browser retries `POST admin/api/pos-checkout.php` (timeout, double tap), it creates a second sale. | `admin/api/pos-checkout.php` | Duplicate sales on flaky networks. | `UNIQUE(tenant_id, client_receipt_id)` on `sales`; sync returns the existing sale for a duplicate. |
| A3 | **Batches are never marked `expired`.** An expired batch that still has stock stays `active`. FEFO (`allocateFefoBatches()`) picks it first, `refreshItemExpiryFromBatches()` sets `inv_items.expiry_date` to its date, and `retailExpiryBlockReason()` then **blocks sale of the whole item**, including good batches. | `includes/inv_batches_functions.php:70-97, 206-240`, `includes/catalog_functions.php:155` | One forgotten expired box stops a pharmacy selling that drug. | Expiry is checked per batch. FEFO skips expired batches. The item is blocked only if *no* sellable batch is left. |
| A4 | **COGS uses the item's weighted-average cost** even when FEFO consumed specific batches with known costs (`$unitCost = average_cost`, line 418). The batch cost is recorded in `sales_transaction_item_batches` but not used. | `posCheckout()` | Margin by batch is wrong. That matters most for pharmacies, where costs vary by lot. | Costing method is a tenant setting: `WEIGHTED_AVERAGE` (legacy default) or `BATCH_ACTUAL`. Migration keeps `WEIGHTED_AVERAGE` so history doesn't move. |
| A5 | **Stock is one global number** (`inv_items.current_stock`). `inv_locations` exists, but nothing uses it. | `includes/inventory_schema.php` | No multi-branch stock. | `stock_levels(tenant, branch, variant, batch)` projection, rebuilt from `inventory_movements`. |
| A6 | **Receipt numbers are made on the server** (`MRT-YYYYMMDD-NNNxxx`, from a `SELECT … ORDER BY id DESC`). | `posGenerateReceiptNo()` | Can't work offline. Racy under concurrency (it retries once on a 1062 duplicate-key error). | Each device mints its own number, `{branch}-{device}-{seq}`, plus a UUIDv4 `client_receipt_id`. |
| A7 | **One tax rate for the whole shop** (`pos_tax_rate`, `pos_tax_inclusive` in `inv_settings`), and no tax class per product. `legacy-php/docs/TRA_FISCAL_INTEGRATION_AUDIT.md` §9 calls this the biggest blocker for TRA fiscal receipts. | `includes/pos_functions.php:46-52` | Can't produce a compliant VFD receipt. | `tax_classes` table plus `products.tax_class_id`. Migration assigns every item the tenant's default class (§5.4). |
| A8 | **Usernames are globally unique**, with a single `admin` table. The installer seeds `admin`/`12345` when the table is empty. | `includes/core_schema.php:113` | Breaks once there are several tenants. The default credential is a risk. | `UNIQUE(tenant_id, username)`. Login takes a tenant slug or email. Migrated accounts that still verify against `12345` are flagged `must_reset_password`. |
| A9 | Daily close is **one per calendar day for the whole shop**, with hard-coded `supermarket_sales`/`stationery_sales`/`general_sales` columns. | `acc_daily_close` | Doesn't fit several tills or shifts. | `shifts` per device/cashier plus a `day_closes` roll-up. Legacy columns are kept in `legacy_breakdown JSON`. |
| A10 | Ledger idempotency is `UNIQUE(source_type, source_id)`. **This is good**: one journal entry per event. | `acc_journal` | — | Kept as `UNIQUE(tenant_id, source_type, source_id)`. |
| A11 | Customer identity is the phone number, and there's no credit/AR. Account `1100 Accounts Receivable` exists in the chart but nothing posts to it. | `customer`, `includes/accounting_schema.php:262` | No wholesale credit sales. | `customer_accounts` plus `customer_ledger_entries`, posting to 1100. |
| A12 | The legacy code already has **solid invariants**: one transaction per checkout, double-entry that refuses to post unbalanced entries, corrections by reversal, soft deletes, and "deactivate, don't delete" for records in use. | `legacy-php/CLAUDE.md` | These are worth keeping. | All carried into the new `CLAUDE.md` as hard rules. |

The legacy guide says to "never branch on business type". The new platform keeps that rule's *intent*: vertical behaviour comes from **feature modules switched on by the preset**, never from `if business_type == 'pharmacy'` in core code (see the spec, §5).

---

## 2. Migration strategy

1. **Phase 2, step 0 (done):** `git mv` all legacy files into `/legacy-php/` in a single rename-only commit, with no content changes. `legacy-php/CLAUDE.md` becomes `legacy-php/CLAUDE.md`, so Claude Code loads it automatically whenever it works in that folder.
2. **ETL tool:** `backend/scripts/migrate_legacy.py`, run with `--dry-run | --apply`.
   - Reads from `retailer_shop` using a `SELECT`-only user.
   - Writes to the new DB through the **same service functions the API uses** (so the ledger and stock invariants are enforced), except for bulk history (old sales, movements, journal), which is copied row by row with verification afterwards. Re-posting years of sales through checkout would create new journal numbers and timestamps.
   - **Idempotent.** A completed run writes a `legacy_migrated_at` setting; a second run finds it and writes nothing.
     - Sales get `client_receipt_id = uuid5(NS_OMNIBIZ_LEGACY, "sale:" + receipt_no)`.
     - **Legacy ids are NOT preserved** (changed during implementation). Primary keys are global across tenants in the shared database, so reusing "customer 1 / sale 1" collides as soon as a second business is migrated. Every entity gets a new id and the ETL keeps a legacy-id → new-id map to rewrite every reference, including the journal's `source_id` links to sales. Sales keep their legacy `receipt_no`, which is what staff and customers actually see.
     - Insert order: users, customers, catalogue, batches, **sales, then movements** (the movement ledger is append-only by trigger, so a movement's sale reference must be right at insert time).
3. **Dry run** against a copy of production, then the verification suite (§7). Then a **parallel run**: the legacy till keeps trading while the new system replays nightly deltas. Then **cutover**.
4. **Rollback:** the legacy DB is never modified, so rollback is "point the till back at XAMPP".

---

## 3. Platform rows created before any legacy data

| Table | Row | Notes |
|---|---|---|
| `tenants` | `id=1`, `slug` = from shop name, `business_type` from §5.6, `plan_id` = Growth, `status='ACTIVE'`, `currency='TZS'`, `timezone='Africa/Dar_es_Salaam'`, `country='TZ'` | Legacy is one shop. |
| `branches` | `id=1`, `tenant_id=1`, `code='MAIN'`, name = `shopName()`, address = `shopAddressLine()` | Every legacy row gets `branch_id=1`. |
| `tenant_feature_flags` | Preset defaults for the business type, plus `inventory.batches=ON` (legacy already has FEFO) | |
| `users` | The super admin, created separately with `tenant_id=NULL`, `role='SUPER_ADMIN'` | Not a legacy row. |

---

## 4. Table-by-table map

`→` means "becomes". New table names are in **bold**. Unless stated otherwise, every target row gets `tenant_id=1`, plus `branch_id=1` where the target is branch-scoped.

### 4.1 Identity & access

| Legacy table | Target | Column map / transform |
|---|---|---|
| `admin` | **`users`** | `id`→`id`, `username`→`username` (unique per tenant), `password`→`password_hash` **unchanged** (PHP `$2y$` bcrypt; see §6), `role` mapped as below, `status`→`is_active`, `profile_photo`→`avatar_key` (file copied, §4.9), `created_at` kept. New: `email NULL`, `must_reset_password` (true if the hash verifies `12345`), `default_branch_id=1`. |
| | **`user_branch_roles`** | One row per user: `(user_id, branch_id=1, role)`. |
| `admin_remember_tokens` | *not migrated* | Everyone signs in again after cutover. The new system uses refresh tokens. |

Role map: `admin`→`OWNER`, `manager`→`MANAGER`, `accountant`→`ACCOUNTANT`, `storekeeper`→`STOREKEEPER`, `cashier`→`CASHIER`. The legacy module keys from `roleModules()` (`includes/auth.php:54`) become seeded `role_permissions` rows, so every grant/deny survives exactly. The `purchasing_approve`, `disposal_approve`, `pos_void`, `fraud_audit` and `held_sales_review` keys map 1:1.

### 4.2 Catalogue

| Legacy table | Target | Column map / transform |
|---|---|---|
| `retail_departments` | **`departments`** | `dept_key`→`key` (immutable, as before), `name`, `icon`, `colour`→`color`, `sort_order`, `is_active`. |
| `inv_categories` | **`categories`** | `id`, `name` (unique per tenant), `description`, `department`→`department_key`, `is_active`, `deleted_at`. |
| `inv_units` | **`units_of_measure`** | `id`, `name`, `abbreviation`, `is_active`, `deleted_at`. New: `kind` ∈ `COUNT, WEIGHT, VOLUME, LENGTH`, inferred from the name (`Liters`→VOLUME, `Kilograms`→WEIGHT, and so on). Anything unrecognised gets `COUNT`. |
| `inv_items` + `retail_product_details` (1:1 on `item_id`) | **`products`** (template) + **`product_variants`** (sellable SKU) | Each legacy item becomes **one product with one default variant**. `products.id = product_variants.id = inv_items.id`. **Product:** `name`, `department_key`, `category_id`, `brand`, `description`, `usage_type`→`usage` (`SALE`/`INTERNAL`/`BOTH`), `is_perishable`→`track_expiry`, `tax_class_id` = tenant default, `status`/`deleted_at`. **Variant:** `sku`, `barcode` (unique per tenant), `base_uom_id`=`unit_id`, `price`=`selling_price`, `promo_price`/`promo_active` kept, `cost_price`=`purchase_price`, `average_cost` (kept to 4dp), `reorder_level`, `min_stock`, `max_stock`, `is_pos_visible`, `is_enabled`, `package_size`→`size_label`. `supplier_id`→`preferred_supplier_id`. |
| `retail_product_images` | **`product_images`** | `item_id`→`product_id`. Files are copied to object storage (§4.9). |
| — | **`product_uoms`** | One row per variant: `(variant_id, uom_id=base, factor=1, is_base=1)`. Packs and cartons can be added later; legacy has no conversions to migrate. |
| — | **`price_lists`** | One `RETAIL` default list per tenant. Variant prices are its entries. |

### 4.3 Inventory

| Legacy table | Target | Column map / transform |
|---|---|---|
| `inv_locations` | **`storage_locations`** under `branch_id=1` | Kept so references resolve. They aren't branches. |
| `inv_suppliers` | **`suppliers`** | All columns. `opening_balance` becomes an `OPENING_BALANCE` row in `supplier_ledger_entries` (only if it's non-zero). |
| `inv_batches` | **`inventory_batches`** | `id`, `item_id`→`variant_id`, `batch_no`→`batch_number` (`LEGACY-<id>` kept as-is), `unit_cost`, `expiry_date`, `received_at`, `status` re-derived (§5.2), `reference_type/id` kept. The batch's on-hand quantity is **not** copied as a stored balance. It's rebuilt from movements and checked against legacy `quantity` (§7). |
| `inv_stock_movements` | **`inventory_movements`** (append-only) | Map in §5.1. `quantity` is signed (as legacy). `qty_after` kept as `balance_after` for audit. `unit_cost`, `batch_id`, `reference_type/id`, `reason`, `user_id`, `created_at` kept. New: `uom_id`=base, `unit_conversion_factor=1`, `base_quantity=quantity`. |
| — | **`stock_levels`** (projection) | Built by summing movements per `(branch, variant, batch)`. **Must equal** `inv_items.current_stock` per item, or §5.3 applies. |
| `inv_purchase_orders` / `_lines` | **`purchase_orders`** / **`purchase_order_lines`** | Status map: `draft`→`DRAFT`, `approved`→`APPROVED`, `partially_received`→`PARTIALLY_RECEIVED`, `received`→`RECEIVED`, `cancelled`→`CANCELLED`. `payment_status` is **re-derived** from payments, never copied (same rule as legacy). Lines: `uom_id`=base, `factor=1`. |
| `inv_po_receipts` | **`goods_receipts`** | `receipt_no`, `total_value`, `journal_id` (re-linked), `received_by`. |
| `inv_po_payments` | **`supplier_payments`** | `payment_no`, `amount`, `paid_from_account_id` (remapped by code), `payment_date`, `reference`, `efd_receipt_file` (file copied). |
| `inv_stock_requests` / `_lines` | **`stock_requests`** / **`stock_request_lines`** | Status map 1:1 (upper-cased). |
| `inv_disposal_requests` / `_lines` | **`disposal_requests`** / **`disposal_request_lines`** | Status map 1:1. `batch_id` kept. |
| `inv_settings` | **`tenant_settings`** (key/value with `value_type`) | All business keys migrate (`terminal_lock_timeout_minutes`, `held_sale_*`, `expiry_discount_*`, `default_payment_terms_days`, `pos_tax_*`, `pos_receipt_footer`, `acc_opening_float`, and the shop identity keys). The `*schema_version` keys are **dropped**: Alembic owns versioning now. |
| `inv_audit_log` | **`audit_log`** | `user_id`, `action`, `entity_type`, `entity_id`, `details`→`details_json` (wrapped as `{"text": …}` when it isn't JSON), `created_at`. |

### 4.4 POS & sales

| Legacy table | Target | Column map / transform |
|---|---|---|
| `pos_terminals` | **`devices`** (POS registers) | `id`, `name`, `code` (unique per branch), `department`→`default_department_key`, `is_active`. Lock columns (`locked_by_*`, `last_activity_at`) are **not** migrated; they're live session state. New: `last_seq=0`, `kind='REGISTER'`. |
| `sales_transactions` | **`sales`** | `id`, `receipt_no`→`receipt_number` (legacy format kept for old rows), **`client_receipt_id = uuid5(…receipt_no)`**, `terminal_id`→`device_id`, `department`→`department_key`, `cashier_id/name`, `customer_*` snapshot columns (all kept; legacy already snapshots them), `subtotal`, `discount`→`discount_total`, `tax_rate`, `tax_amount`→`tax_total`, `total`, `total_cost`, `gross_profit`, `amount_paid`, `change_due`, `payment_method` (kept for reporting compatibility), `status`: `completed`→`COMPLETED`, `voided`→`VOIDED`, `void_reason/voided_by/voided_at`, `note`, `created_at`→`created_at` **and** `client_created_at`. New: `source='LEGACY_MIGRATION'`, `synced_at=created_at`, `channel='IN_STORE'`. |
| `sales_transaction_items` | **`sale_lines`** | `transaction_id`→`sale_id`, `item_id`→`variant_id`, `item_name`→`name_snapshot`, `barcode`, `department`→`department_key`, `quantity`, `unit_price`, `unit_cost`, `line_discount`, `line_total`. New: `uom_id`=base, `unit_conversion_factor=1`, `tax_class_id`=default, `tax_amount=0` (legacy only stored tax per sale; a per-line split isn't reconstructed). |
| `sales_transaction_item_batches` | **`sale_line_batches`** | `sale_item_id`→`sale_line_id`, `batch_id`, `qty`, `unit_cost`. |
| `sales_payments` | **`sale_payments`** | `method` mapped: `cash`→`CASH`, `lipa_namba`→`MOBILE_MONEY`, `bank`→`BANK_TRANSFER`, `card`→`CARD`. `amount`, `reference`. New: `status='CAPTURED'`, `provider=NULL`. |
| `pos_held_sales` | **`parked_carts`** | Every row is migrated for audit. Rows still in `held`/`stale`/`resumed`/`orphaned` become **`EXPIRED`** with `expired_reason='CUTOVER'`: a cart parked in PHP can't be resumed in the new till. `cart_json` kept verbatim in `legacy_cart_json`. |
| `cancelled_carts` | **`cancelled_carts`** | All columns. `terminal_id`→`device_id`. |
| `customer` | **`customers`** | `id`, `name`, `phone_number`→`phone_e164` (already normalised to `+255…`), `address`, `tin`, `email`, `registration_date`→`created_at`. Unique per tenant on `phone_e164`. |
| `shop_payment_methods` | **`payment_method_configs`** | `provider`, `payment_type`, `payment_number`, `account_name`, `instructions`, `reference_note`, `is_enabled`, `sort_order`. Each links to the ledger account the legacy code hard-codes in `posPaymentMethods()` (`includes/pos_schema.php`). |

### 4.5 Accounting

| Legacy table | Target | Column map / transform |
|---|---|---|
| `acc_accounts` | **`ledger_accounts`** | `id`, `code` (unique **per tenant**), `name`, `type` (upper-cased), `parent_id`, `description`, `is_system`, `is_active`, `deleted_at`. The same 29-account chart is the seed for new retail tenants. |
| `acc_journal` | **`journal_entries`** | `id`, `entry_no`, `entry_date`, `memo`, `source_type`, `source_id`, `department`→`department_key`, `total_debit`, `total_credit`, `status`, `reversed_by`, `reversal_of`, `created_by/name`, `created_at`. `UNIQUE(tenant_id, source_type, source_id)`. |
| `acc_journal_lines` | **`journal_lines`** | `journal_id`→`journal_entry_id`, `account_id`, `debit`, `credit`, `memo`. |
| `acc_expenses` | **`expenses`** | All columns. `receipt_file` copied. |
| `acc_daily_close` + `acc_daily_close_departments` | **`day_closes`** + **`day_close_departments`** | Money columns kept. The three legacy department columns go into `legacy_breakdown JSON`. Child rows map 1:1. Closed days are immutable, same as legacy. |

### 4.6 Tables with no legacy source

These are new vertical and platform tables, created empty: `floor_plans`, `dining_tables`, `modifier_groups`, `modifier_options`, `kitchen_stations`, `kitchen_tickets`, `prescriptions`, `controlled_substance_log`, `customer_accounts`, `customer_ledger_entries`, `appointments`, `services`, `staff_commissions`, `ai_conversations`, `ai_usage_events`, `plans`, `subscriptions`, `impersonation_sessions`, `sync_batches`, `scale_barcode_rules`.

### 4.7 Files

`assets/uploads/{shop_products,profile_admin,po_invoices,efd_receipts,shop_logo}/*` are copied to object storage under `tenants/1/{products,avatars,po-invoices,efd-receipts,branding}/`. DB paths are rewritten to storage keys. A SHA-256 manifest is written and checked after the copy.

---

## 5. Value transforms

### 5.1 Stock movement type map

| Legacy `movement_type` | `reference_type` | New `movement_type` | `reason_code` |
|---|---|---|---|
| `receive` | `purchase_order` | `RESTOCK` | `PO_RECEIPT` |
| `receive` | other / null | `RESTOCK` | `DIRECT_RECEIPT` |
| `opening` | any | `OPENING_BALANCE` | — |
| `issue` | `pos_sale` | `SALE` | — |
| `issue` | `stock_request` | `ADJUSTMENT` | `INTERNAL_USE` |
| `return` | void path (`pos_sale` re-credit) | `VOID` | — |
| `return` | other (to supplier) | `ADJUSTMENT` | `RETURN_TO_SUPPLIER` |
| `expire` | any | `EXPIRED` | `DISPOSAL` |
| `damage` | any | `ADJUSTMENT` | `DAMAGE` |
| `loss` | any | `ADJUSTMENT` | `LOSS` |
| `adjust` | any | `ADJUSTMENT` | `COUNT` |
| `transfer` | any | `TRANSFER_OUT` / `TRANSFER_IN` | — (legacy never creates these; mapped for completeness) |

> **Decision for you:** your spec lists `SALE, RESTOCK, VOID, REFUND, ADJUSTMENT, EXPIRED, OPENING_BALANCE`. I've added **`TRANSFER_OUT` / `TRANSFER_IN`**, because multi-branch stock can't move between branches without them. `reason_code` carries the finer detail, so the enum stays short.

The ETL reads the exact `reference_type` strings with `SELECT DISTINCT movement_type, reference_type FROM inv_stock_movements` during the dry run. Any pair that isn't in this table stops the run.

### 5.2 Batch status

`status` is re-derived at migration time. `disposed`/`depleted` are kept. `active` with `expiry_date < cutover_date` stays `ACTIVE` but is now expired by date. Under the new FEFO rule (audit A3), that batch is no longer offered for sale but still counts as stock until it's disposed through the disposal workflow. Nothing is silently written off; the dry-run report lists these batches so the shop can dispose of them properly.

### 5.3 Reconciliation movements

For each item, `Σ inv_stock_movements.quantity` should equal `inv_items.current_stock`. Where it doesn't (for example, stock that existed before the movement log did), the ETL writes **one** `OPENING_BALANCE` movement dated at the start of history, with `reason_code='MIGRATION_RECONCILIATION'` and the difference as its quantity. It's valued at `average_cost` with **no ledger posting**, because the legacy ledger already holds whatever value it holds. The dry-run report lists every such item.

### 5.4 Tax

Legacy has `pos_tax_rate` and `pos_tax_inclusive`. The ETL creates one `tax_class` "Standard" with that rate and inclusive flag, and assigns it to every product. `legacy-php/docs/TRA_FISCAL_INTEGRATION_AUDIT.md` §9 notes that TRA needs per-item classes (standard, zero-rated, exempt). Re-classifying the catalogue is a **merchant task after migration**, made easier by the AI Copilot `suggest_tax_classes` tool (spec §7). It isn't something the ETL guesses.

### 5.5 Money and quantity widening

| Legacy | New | Loss? |
|---|---|---|
| `DECIMAL(14,2)` money | `DECIMAL(19,4)` | No: wider on both sides |
| `DECIMAL(14,4)` unit cost | `DECIMAL(19,4)` | No |
| `DECIMAL(14,3)` quantity | `DECIMAL(19,4)` | No |
| `DECIMAL(6,3)` tax rate | `DECIMAL(7,4)` | No |

The ETL reads DECIMAL columns as Python `Decimal` (the MySQL drivers return `Decimal` for DECIMAL), so no float is involved at any point.

### 5.6 Business type

Read the legacy `business_type` setting written by `admin/setup.php` (`includes/business_types.php` holds the catalogue). Map: `supermarket`, `general_retail`, `general_merchandise`, `stationery`, `cosmetics` and `electronics` → `RETAIL`; `pharmacy` → `PHARMACY`; `hardware` → `WHOLESALE`. If it's missing, use `RETAIL`. Departments, categories and units are **migrated, not re-seeded from the preset**, so the shop's own configuration wins.

---

## 6. Password compatibility

- Legacy hashes come from PHP `password_hash(…, PASSWORD_BCRYPT)` (`admin/manage-users.php`) and `PASSWORD_DEFAULT` (`admin/profile.php`; also bcrypt on PHP 8.2), so they look like `$2y$10$…`.
- `$2y$` and `$2b$` are the same algorithm. The backend verifies with the `bcrypt` package. If the installed version rejects the `$2y$` prefix, it rewrites `$2y$` → `$2b$` *for the comparison only*. A pytest covers this with a real hash generated by PHP 8.2, stored as a fixture.
- After a successful login, the hash is **upgraded in place** if its cost is below 12. It stays bcrypt. No forced resets, except `must_reset_password` accounts (audit A8).

---

## 7. Verification suite (run after every dry run and at cutover)

The ETL refuses to report success unless every check passes. Each check is a pytest in `backend/tests/migration/`.

| Check | Legacy query | New query | Rule |
|---|---|---|---|
| Row counts | `COUNT(*)` per table | `COUNT(*) … WHERE tenant_id=1` | Equal |
| Stock per item | `inv_items.current_stock` | `SUM(stock_levels.quantity)` per variant | Equal to 4dp |
| Stock per batch | `inv_batches.quantity` | `SUM(movements)` per batch | Equal, or listed as a reconciliation |
| **Inventory valuation invariant** (from the legacy guide) | `SUM(current_stock*average_cost)` | same on new | Equal, **and** the account 1200 balance matches its legacy value |
| Trial balance | `Σdebit − Σcredit` over all lines | same | 0.0000 |
| Balance per account | per account code | same | Equal for all codes |
| Daily sales | `SUM(total)` per `DATE(created_at)`, `status='completed'` | same | Equal for every day |
| Gross profit | `SUM(gross_profit)` per month | same | Equal |
| Tenders | `SUM(amount)` per method per day | same | Equal |
| Idempotency | — | Run `--apply` twice | Second run: 0 inserts, 0 updates |
| Tenant isolation | — | `SELECT COUNT(*) … WHERE tenant_id <> 1` on every tenant table | 0 |
| Files | manifest | object storage | All SHA-256 match |

---

## 8. Cutover runbook (single shop, about 30 minutes of downtime)

1. Close the till day in legacy (Z-report).
2. Put legacy in maintenance mode (Apache `RewriteRule` to the maintenance page).
3. `mysqldump --single-transaction retailer_shop > cutover.sql`, then archive it.
4. `migrate_legacy.py --apply`, then the verification suite. **Any failure → abort; legacy goes back online unchanged.**
5. Register the shop's devices in the new POS. Each device downloads the catalogue to Dexie.
6. Make one test sale and void it. Check that the ledger moves and reverses.
7. Open for trading. Keep the legacy stack running, read-only, for 90 days as a reference.

---

## 9. Implementation status (Phase 2)

`backend/app/migration/legacy.py` + `backend/scripts/migrate_legacy.py`, tested in `backend/tests/test_migration.py` against a database shaped exactly like the legacy schema (columns taken from `legacy-php/includes/*_schema.php`), using real `$2y$` hashes produced by PHP 8.2.12.

**Migrated and verified:** users (bcrypt hash copied unchanged; the installer's `12345` account is flagged `must_reset_password`), customers, departments, categories, units, products and variants, batches, stock movements (with the type map in §5.1), stock levels rebuilt from the movements, reconciliation rows (§5.3), sales with lines, batch attribution and tenders, the chart of accounts (mapped by account code), journal entries and lines. Local shop time is converted to UTC.

**Verification checks (any failure blocks `--apply`):** row counts per table; stock per item equals legacy `current_stock`; stock valuation equals legacy valuation; trial balance is zero; balance of every account code equals the legacy balance; completed-sales revenue and gross profit equal; tender totals per method equal.

**Not migrated yet:** purchase orders, goods receipts and supplier payments (their journal entries ARE migrated, the documents are not); stock and disposal requests; expenses; day closes; held and cancelled carts; payment-method settings; supplier opening balances; uploaded files. The legacy tables stay intact and queryable until cutover.

**Known simplifications:** the legacy shop-wide tax rate becomes the default tax class for every product (§5.4); `pos_terminals` are not yet turned into `devices` (migrated sales have no device); the migrator reads the legacy database with a synchronous engine, which is fine for a one-off run.

### Real-data dry-run (29 Nov 2026)

Run against the actual `retailer_shop` files from the dev folder (`Y:\xampp\htdocs\POS` is byte-identical to `legacy-php/` apart from `includes/db.php`). The live MariaDB was not running here and its data directory was not a clean shutdown image (redo log tail damaged), so a **private copy** of only `retailer_shop` + system tables was started with `innodb-force-recovery=6` on a spare port; the originals were never opened by a server (timestamps unchanged) and the copy was deleted afterwards. Result, all 16 checks passing: 5 users, 1 customer, 477 products, 480 batches, 520 movements, 7 sales, 489 journal entries / 995 lines; stock valuation 37,112,180 on both sides; trial balance zero; every account balance equal; 0 reconciliation movements; 0 accounts still on the default password.

**Caveat:** because the redo log was skipped, any transaction that existed only in that log is missing from what was tested. Before cutover, repeat the dry run against a proper `mysqldump` taken from the machine that actually serves the shop.
