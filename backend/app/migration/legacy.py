"""Legacy OmniBiz (PHP/MariaDB `retailer_shop`) -> a tenant of the new platform. See MIGRATION_MAP.md.

READ-ONLY on the legacy side: the legacy engine is only ever used with SELECT. All writes go to the new schema
inside ONE transaction; a dry run rolls it back after verification, and apply commits only if every check passes.

Migrated here (the financial and stock spine): users, customers, departments, categories, units, products+variants,
batches, stock movements (+ stock_levels rebuilt from them, + reconciliation rows), sales (+lines, batches, payments)
and the ledger (accounts, journal, lines). Listed in MIGRATION_MAP.md but NOT yet migrated by this module:
purchase orders/receipts/supplier payments, stock/disposal requests, expenses, day closes, held/cancelled carts,
payment-method settings, uploads. Their legacy tables are untouched and remain queryable until cutover.

IDs: primary keys are global across tenants in the shared database, so legacy ids are NEVER reused as new ids; every
entity gets a fresh id and an in-memory map (legacy id -> new id) rewrites every reference, including the journal's
source_id links to sales.

Timestamps: legacy stores LOCAL shop time (Africa/Dar_es_Salaam); the new system stores UTC, so every DATETIME is converted.
The legacy engine is synchronous (one-off CLI); that blocks the event loop, which is acceptable here.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import get_setting, set_setting
from app.core.money import ZERO, D, q
from app.core.security import utcnow, verify_password
from app.core.tenancy import tenant_scope
from app.models.accounting import JournalEntry, JournalLine, LedgerAccount
from app.models.catalog import Category, Department, Product, ProductUom, ProductVariant, TaxClass, UnitOfMeasure
from app.models.identity import User, UserBranchRole
from app.models.inventory import InventoryBatch, InventoryMovement, StockLevel
from app.models.platform import Tenant
from app.models.sales import Customer, Sale, SaleLine, SaleLineBatch, SalePayment

NS_LEGACY = uuid.UUID("6f1c2d3e-0b1a-4c5d-8e9f-a1b2c3d4e5f6")  # fixed namespace -> deterministic client_receipt_id
ROLE = {"admin": "OWNER", "manager": "MANAGER", "accountant": "ACCOUNTANT", "storekeeper": "STOREKEEPER", "cashier": "CASHIER"}
PAY = {"cash": "CASH", "lipa_namba": "MOBILE_MONEY", "bank": "BANK_TRANSFER", "card": "CARD", "split": "SPLIT"}
KIND = {"liter": "VOLUME", "litre": "VOLUME", "milliliter": "VOLUME", "ml": "VOLUME", "kilogram": "WEIGHT", "kg": "WEIGHT",
        "gram": "WEIGHT", "meter": "LENGTH", "metre": "LENGTH"}
MARKER = "legacy_migrated_at"


class MigrationError(Exception):
    pass


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=dict)
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    skipped: bool = False

    @property
    def ok(self) -> bool:
        return all(self.checks.values())


def _kind(name: str) -> str:
    n = name.lower()
    return next((v for k, v in KIND.items() if n.startswith(k)), "COUNT")


class Migrator:
    def __init__(self, legacy: Engine, session: AsyncSession, tenant: Tenant, branch_id: int) -> None:
        self.legacy, self.s, self.tenant, self.branch_id = legacy, session, tenant, branch_id
        self.tz = ZoneInfo(tenant.timezone)
        self.report = Report()
        self.user_map: dict[int, int] = {}
        self.cust_map: dict[int, int] = {}
        self.cat_map: dict[int, int] = {}
        self.unit_map: dict[int, int] = {}
        self.acct_map: dict[int, int] = {}
        self.product_map: dict[int, int] = {}  # legacy inv_items.id -> products.id
        self.variant_map: dict[int, int] = {}  # legacy inv_items.id -> product_variants.id
        self.batch_map: dict[int, int] = {}
        self.sale_map: dict[int, int] = {}
        self.line_map: dict[int, int] = {}
        self.entry_map: dict[int, int] = {}
        self.tax_class_id: int | None = None

    # -- helpers
    def rows(self, sql: str) -> list[dict[str, Any]]:
        with self.legacy.connect() as c:  # SELECT only; the legacy engine is never written to
            return [dict(r._mapping) for r in c.execute(text(sql))]

    def utc(self, dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        return dt.replace(tzinfo=self.tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)

    def count(self, name: str, n: int) -> None:
        self.report.counts[name] = n

    async def run(self) -> Report:
        with tenant_scope(self.tenant.id, "MIGRATION"):
            if await get_setting(self.s, MARKER):
                self.report.skipped = True  # idempotent: a second run writes nothing
                return self.report
            self.tax_class_id = (await self.s.execute(select(TaxClass.id).where(TaxClass.is_default.is_(True)))).scalar_one()
            await self.users()
            await self.customers()
            await self.catalog()
            await self.batches()
            await self.sales()
            await self.movements()
            await self.ledger()
            await set_setting(self.s, MARKER, utcnow().isoformat(timespec="seconds"))
            await self.verify()
        return self.report

    # -- steps
    async def users(self) -> None:
        legacy = self.rows("SELECT * FROM admin ORDER BY id")
        for r in legacy:
            role = ROLE.get(r["role"], "CASHIER")
            u = User(tenant_id=self.tenant.id, username=r["username"], role=role, password_hash=r["password"],
                     is_active=r["status"] == "active", default_branch_id=self.branch_id, avatar_key=r.get("profile_photo"),
                     must_reset_password=verify_password("12345", r["password"]))  # the installer default account (audit A8)
            self.s.add(u)
            await self.s.flush()
            self.user_map[r["id"]] = u.id
            self.s.add(UserBranchRole(user_id=u.id, branch_id=self.branch_id, role=role))
        await self.s.flush()
        self.count("users", len(legacy))
        self.report.details["must_reset_password"] = sum(1 for r in legacy if verify_password("12345", r["password"]))

    async def customers(self) -> None:
        rows = self.rows("SELECT * FROM customer ORDER BY id")
        objs = [(r["id"], Customer(name=r["name"], phone_e164=r["phone_number"], address=r.get("address"), tin=r.get("tin"),
                                   email=r.get("email"))) for r in rows]
        self.s.add_all(o for _, o in objs)
        await self.s.flush()
        self.cust_map = {lid: o.id for lid, o in objs}
        self.count("customers", len(rows))

    async def catalog(self) -> None:
        have_d = {k for (k,) in (await self.s.execute(select(Department.key))).all()}
        for r in self.rows("SELECT * FROM retail_departments ORDER BY sort_order, id"):
            if r["dept_key"] not in have_d:
                self.s.add(Department(key=r["dept_key"], name=r["name"], icon=r["icon"], color=r["colour"],
                                      sort_order=r["sort_order"], is_active=bool(r["is_active"])))
        for r in self.rows("SELECT * FROM inv_categories ORDER BY id"):
            c = (await self.s.execute(select(Category).where(Category.name == r["name"]))).scalar_one_or_none()
            if c is None:
                c = Category(name=r["name"], description=r["description"], department_key=r["department"],
                             is_active=bool(r["is_active"]), deleted_at=self.utc(r["deleted_at"]))
                self.s.add(c)
                await self.s.flush()
            self.cat_map[r["id"]] = c.id
        for r in self.rows("SELECT * FROM inv_units ORDER BY id"):
            u = (await self.s.execute(select(UnitOfMeasure).where(UnitOfMeasure.name == r["name"]))).scalar_one_or_none()
            if u is None:
                u = UnitOfMeasure(name=r["name"], abbreviation=r["abbreviation"], kind=_kind(r["name"]),
                                  is_active=bool(r["is_active"]), deleted_at=self.utc(r["deleted_at"]))
                self.s.add(u)
                await self.s.flush()
            self.unit_map[r["id"]] = u.id
        # the legacy shop-wide tax setting becomes the default tax class (audit A7); per-item classes are a merchant task
        rate = self.rows("SELECT setting_value FROM inv_settings WHERE setting_key='pos_tax_rate'")
        incl = self.rows("SELECT setting_value FROM inv_settings WHERE setting_key='pos_tax_inclusive'")
        if rate and D(rate[0]["setting_value"] or 0) > 0:
            tc = (await self.s.execute(select(TaxClass).where(TaxClass.id == self.tax_class_id))).scalar_one()
            tc.rate, tc.is_inclusive = D(rate[0]["setting_value"]), bool(incl and incl[0]["setting_value"] == "1")
        items = self.rows("""SELECT i.*, d.usage_type, d.description, d.package_size, d.brand, d.selling_price, d.promo_price,
                                    d.promo_active, d.is_enabled, d.is_pos_visible
                             FROM inv_items i LEFT JOIN retail_product_details d ON d.item_id = i.id ORDER BY i.id""")
        prods = []
        for r in items:
            usage = {"internal": "INTERNAL", "both": "BOTH"}.get(r["usage_type"] or "sale", "SALE")
            prods.append((r, Product(
                name=r["name"], department_key=r["department"], category_id=self.cat_map.get(r["category_id"]), brand=r["brand"],
                description=r["description"], usage=usage, tax_class_id=self.tax_class_id, track_expiry=bool(r["is_perishable"]),
                status="ACTIVE" if r["status"] == "active" else "INACTIVE", deleted_at=self.utc(r["deleted_at"]))))
        self.s.add_all(p for _, p in prods)
        await self.s.flush()
        self.product_map = {r["id"]: p.id for r, p in prods}
        variants = []
        for r, p in prods:
            variants.append((r, ProductVariant(
                product_id=p.id, sku=r["sku"], barcode=r["barcode"], name=r["name"], base_uom_id=self.unit_map.get(r["unit_id"]),
                price=q(r["selling_price"] or 0), promo_price=q(r["promo_price"]) if r["promo_price"] is not None else None,
                promo_active=bool(r["promo_active"]), cost_price=q(r["purchase_price"] or 0), average_cost=q(r["average_cost"] or 0),
                reorder_level=q(r["reorder_level"] or 0), min_stock=q(r["min_stock"] or 0),
                max_stock=q(r["max_stock"]) if r["max_stock"] is not None else None, size_label=r["package_size"],
                is_pos_visible=bool(r["is_pos_visible"] if r["is_pos_visible"] is not None else 0),
                is_enabled=bool(r["is_enabled"] if r["is_enabled"] is not None else 1), deleted_at=self.utc(r["deleted_at"]))))
        self.s.add_all(v for _, v in variants)
        await self.s.flush()
        self.variant_map = {r["id"]: v.id for r, v in variants}
        for _, v in variants:
            if v.base_uom_id:
                self.s.add(ProductUom(variant_id=v.id, uom_id=v.base_uom_id, factor=Decimal(1), is_base=True))
        await self.s.flush()
        self.count("products", len(items))

    async def batches(self) -> None:
        batches = self.rows("SELECT * FROM inv_batches ORDER BY id")
        status = {"active": "ACTIVE", "depleted": "DEPLETED", "expired": "ACTIVE", "disposed": "DISPOSED"}
        bobjs = [(r["id"], InventoryBatch(
            branch_id=self.branch_id, variant_id=self.variant_map[r["item_id"]], batch_number=r["batch_no"] or f"LEGACY-{r['id']}",
            expiry_date=r["expiry_date"], unit_cost=q(r["unit_cost"] or 0), received_at=self.utc(r["received_at"]),
            status=status.get(r.get("status") or "active", "ACTIVE"), reference_type=r.get("reference_type"),
            reference_id=r.get("reference_id"))) for r in batches]
        self.s.add_all(o for _, o in bobjs)
        await self.s.flush()
        self.batch_map = {lid: o.id for lid, o in bobjs}
        self.count("batches", len(batches))

    async def movements(self) -> None:
        moves = self.rows("SELECT * FROM inv_stock_movements ORDER BY id")
        known = {"receive", "issue", "transfer", "damage", "expire", "loss", "adjust", "return", "opening"}
        for start in range(0, len(moves), 2000):
            for r in moves[start:start + 2000]:
                if r["movement_type"] not in known:
                    raise MigrationError(f"Unmapped movement type {r['movement_type']!r} (movement {r['id']})")
                typ, reason = self.map_movement(r)
                qty = q(r["quantity"])
                ref_type, ref_id = r["reference_type"], r["reference_id"]
                if ref_type == "pos_sale" and ref_id in self.sale_map:
                    ref_type, ref_id = "sale", self.sale_map[ref_id]
                self.s.add(InventoryMovement(
                    branch_id=self.branch_id, variant_id=self.variant_map[r["item_id"]], batch_id=self.batch_map.get(r["batch_id"]),
                    movement_type=typ, reason_code=reason, quantity=qty, unit_conversion_factor=Decimal(1), base_quantity=qty,
                    unit_cost=q(r["unit_cost"] or 0), balance_after=q(r["qty_after"]), reference_type=ref_type,
                    reference_id=ref_id, user_id=self.user_map.get(r["user_id"]), occurred_at=self.utc(r["created_at"]),
                    recorded_at=self.utc(r["created_at"]), note=r["reason"]))
            await self.s.flush()
        self.count("movements", len(moves))

        # stock_levels = sum of movements per (variant, batch); then reconcile each item to legacy current_stock (MIGRATION_MAP 5.3)
        sums = (await self.s.execute(select(
            InventoryMovement.variant_id, func.coalesce(InventoryMovement.batch_id, 0), func.sum(InventoryMovement.base_quantity)
        ).group_by(InventoryMovement.variant_id, func.coalesce(InventoryMovement.batch_id, 0)))).all()
        per_item: dict[int, Decimal] = {}
        now = utcnow()
        for vid, bid, total in sums:
            per_item[vid] = per_item.get(vid, ZERO) + D(total)
            self.s.add(StockLevel(branch_id=self.branch_id, variant_id=vid, batch_id=int(bid), on_hand=q(D(total)), updated_at=now))
        recon = 0
        for r in self.rows("SELECT id, current_stock, average_cost FROM inv_items"):
            vid = self.variant_map[r["id"]]
            diff = q(r["current_stock"]) - per_item.get(vid, ZERO)
            if diff != 0:
                recon += 1
                self.s.add(InventoryMovement(
                    branch_id=self.branch_id, variant_id=vid, batch_id=None, movement_type="OPENING_BALANCE",
                    reason_code="MIGRATION_RECONCILIATION", quantity=diff, unit_conversion_factor=Decimal(1), base_quantity=diff,
                    unit_cost=q(r["average_cost"] or 0), balance_after=q(r["current_stock"]), reference_type="migration",
                    occurred_at=datetime(2000, 1, 1), recorded_at=now, note="Legacy stock not explained by its movement log"))
                lvl = (await self.s.execute(select(StockLevel).where(StockLevel.variant_id == vid, StockLevel.batch_id == 0))).scalar_one_or_none()
                if lvl is None:
                    self.s.add(StockLevel(branch_id=self.branch_id, variant_id=vid, batch_id=0, on_hand=diff, updated_at=now))
                else:
                    lvl.on_hand = q(lvl.on_hand + diff)
        await self.s.flush()
        self.report.details["reconciliation_movements"] = recon

    @staticmethod
    def map_movement(r: dict[str, Any]) -> tuple[str, str | None]:
        t, ref = r["movement_type"], r["reference_type"]
        if t == "receive":
            return "RESTOCK", "PO_RECEIPT" if ref == "purchase_order" else "DIRECT_RECEIPT"
        if t == "opening":
            return "OPENING_BALANCE", None
        if t == "issue":
            return ("SALE", None) if ref == "pos_sale" else ("ADJUSTMENT", "INTERNAL_USE")
        if t == "return":
            return ("VOID", None) if ref in ("pos_sale", "pos_void") else ("ADJUSTMENT", "RETURN_TO_SUPPLIER")
        if t == "expire":
            return "EXPIRED", "DISPOSAL"
        if t == "transfer":
            return ("TRANSFER_IN", None) if D(r["quantity"]) > 0 else ("TRANSFER_OUT", None)
        return "ADJUSTMENT", {"damage": "DAMAGE", "loss": "LOSS", "adjust": "COUNT"}[t]

    async def sales(self) -> None:
        sales = self.rows("SELECT * FROM sales_transactions ORDER BY id")
        sobjs = []
        for r in sales:
            created = self.utc(r["created_at"])
            sobjs.append((r["id"], Sale(
                branch_id=self.branch_id, client_receipt_id=uuid.uuid5(NS_LEGACY, "sale:" + r["receipt_no"]),
                receipt_number=r["receipt_no"], department_key=r["department"], cashier_id=self.user_map.get(r["cashier_id"]),
                cashier_name=r["cashier_name"], customer_id=self.cust_map.get(r["customer_id"]), customer_name=r["customer_name"],
                customer_phone=r["customer_phone"], customer_tin=r.get("customer_tin"), customer_address=r.get("customer_address"),
                customer_email=r.get("customer_email"), subtotal=q(r["subtotal"]), discount_total=q(r["discount"]),
                tax_total=q(r["tax_amount"]), total=q(r["total"]), total_cost=q(r["total_cost"]), gross_profit=q(r["gross_profit"]),
                amount_paid=q(r["amount_paid"]), change_due=q(r["change_due"]), payment_method=PAY.get(r["payment_method"], "CASH"),
                status="VOIDED" if r["status"] == "voided" else "COMPLETED", void_reason=r["void_reason"],
                voided_by=self.user_map.get(r["voided_by"]), voided_at=self.utc(r["voided_at"]), note=r["note"],
                client_created_at=created, synced_at=created, source="LEGACY_MIGRATION")))
        self.s.add_all(o for _, o in sobjs)
        await self.s.flush()
        self.sale_map = {lid: o.id for lid, o in sobjs}

        lines = self.rows("SELECT * FROM sales_transaction_items ORDER BY id")
        line_no: dict[int, int] = {}
        lobjs = []
        for r in lines:
            line_no[r["transaction_id"]] = line_no.get(r["transaction_id"], 0) + 1
            lobjs.append((r["id"], SaleLine(
                sale_id=self.sale_map[r["transaction_id"]], line_no=line_no[r["transaction_id"]],
                variant_id=self.variant_map[r["item_id"]], name_snapshot=r["item_name"], barcode=r["barcode"],
                department_key=r["department"], unit_conversion_factor=Decimal(1), quantity=q(r["quantity"]),
                base_quantity=q(r["quantity"]), unit_price=q(r["unit_price"]), unit_cost=q(r["unit_cost"]),
                line_discount=q(r["line_discount"]), tax_class_id=self.tax_class_id, line_total=q(r["line_total"]))))
        self.s.add_all(o for _, o in lobjs)
        await self.s.flush()
        self.line_map = {lid: o.id for lid, o in lobjs}
        for r in self.rows("SELECT * FROM sales_transaction_item_batches ORDER BY id"):
            self.s.add(SaleLineBatch(sale_line_id=self.line_map[r["sale_item_id"]], batch_id=self.batch_map[r["batch_id"]],
                                     base_qty=q(r["qty"]), unit_cost=q(r["unit_cost"])))
        pays = self.rows("SELECT * FROM sales_payments ORDER BY id")
        for r in pays:
            self.s.add(SalePayment(sale_id=self.sale_map[r["transaction_id"]], method=PAY.get(r["method"], "CASH"),
                                   amount=q(r["amount"]), reference=r["reference"], status="CAPTURED"))
        await self.s.flush()
        self.count("sales", len(sales))
        self.count("sale_lines", len(lines))
        self.count("sale_payments", len(pays))

    async def ledger(self) -> None:
        have = {a.code: a for a in (await self.s.execute(select(LedgerAccount))).scalars()}
        for r in self.rows("SELECT * FROM acc_accounts ORDER BY id"):
            acct = have.get(r["code"])
            if acct is None:
                acct = LedgerAccount(code=r["code"], name=r["name"], type=r["type"].upper(), description=r["description"],
                                     is_system=bool(r["is_system"]), is_active=bool(r["is_active"]), deleted_at=self.utc(r["deleted_at"]))
                self.s.add(acct)
                await self.s.flush()
            self.acct_map[r["id"]] = acct.id
        entries = self.rows("SELECT * FROM acc_journal ORDER BY id")
        eobjs = []
        for r in entries:
            stype, sid = r["source_type"], r["source_id"]
            if stype == "pos_sale" and sid in self.sale_map:  # same source-key shape as the new system: ("sale", sale id)
                stype, sid = "sale", self.sale_map[sid]
            eobjs.append((r, JournalEntry(
                entry_no=r["entry_no"], entry_date=r["entry_date"], memo=r["memo"], source_type=stype, source_id=sid,
                department_key=r["department"], total_debit=q(r["total_debit"]), total_credit=q(r["total_credit"]),
                status="REVERSED" if r["status"] == "reversed" else "POSTED", created_by=self.user_map.get(r["created_by"]))))
        self.s.add_all(o for _, o in eobjs)
        await self.s.flush()
        self.entry_map = {r["id"]: o.id for r, o in eobjs}
        for r, o in eobjs:  # reversal links point at other entries, so they are set once all rows exist
            o.reversed_by = self.entry_map.get(r["reversed_by"]) if r["reversed_by"] else None
            o.reversal_of = self.entry_map.get(r["reversal_of"]) if r["reversal_of"] else None
        lines = self.rows("SELECT * FROM acc_journal_lines ORDER BY id")
        for r in lines:
            self.s.add(JournalLine(journal_entry_id=self.entry_map[r["journal_id"]], account_id=self.acct_map[r["account_id"]],
                                   debit=q(r["debit"]), credit=q(r["credit"]), memo=r["memo"]))
        await self.s.flush()
        self.count("journal_entries", len(entries))
        self.count("journal_lines", len(lines))

    # -- verification (MIGRATION_MAP section 7). Any False blocks apply.
    async def verify(self) -> None:
        chk = self.report.checks

        async def n(model: Any) -> int:
            stmt = select(func.count()).select_from(model)
            if model is User:  # mixed table (nullable tenant_id): NOT covered by the automatic tenant filter
                stmt = stmt.where(User.tenant_id == self.tenant.id)
            return int((await self.s.execute(stmt)).scalar_one())

        def legacy_n(table: str) -> int:
            return int(self.rows(f"SELECT COUNT(*) c FROM {table}")[0]["c"])

        pairs = {"users": (User, "admin"), "customers": (Customer, "customer"), "batches": (InventoryBatch, "inv_batches"),
                 "sales": (Sale, "sales_transactions"), "sale_lines": (SaleLine, "sales_transaction_items"),
                 "sale_payments": (SalePayment, "sales_payments"), "journal_entries": (JournalEntry, "acc_journal"),
                 "journal_lines": (JournalLine, "acc_journal_lines"), "products": (Product, "inv_items")}
        for key, (model, table) in pairs.items():
            chk[f"count:{key}"] = await n(model) == legacy_n(table)
        # movements legitimately gain reconciliation rows (MIGRATION_MAP 5.3)
        chk["count:movements"] = await n(InventoryMovement) == legacy_n("inv_stock_movements") + self.report.details["reconciliation_movements"]

        lvl = dict((await self.s.execute(select(StockLevel.variant_id, func.sum(StockLevel.on_hand)).group_by(StockLevel.variant_id))).all())
        bad = [r["id"] for r in self.rows("SELECT id, current_stock FROM inv_items")
               if q(r["current_stock"]) != q(D(lvl.get(self.variant_map[r["id"]], 0)))]
        chk["stock_per_item"] = not bad
        if bad:
            self.report.details["stock_mismatch_items"] = bad[:20]

        legacy_val = q(self.rows("SELECT COALESCE(SUM(current_stock*average_cost),0) v FROM inv_items WHERE deleted_at IS NULL")[0]["v"])
        new_val = q(D((await self.s.execute(
            select(func.coalesce(func.sum(StockLevel.on_hand * ProductVariant.average_cost), 0))
            .join(ProductVariant, ProductVariant.id == StockLevel.variant_id).where(ProductVariant.deleted_at.is_(None)))).scalar_one()))
        chk["stock_valuation"] = legacy_val == new_val
        self.report.details["valuation"] = {"legacy": str(legacy_val), "new": str(new_val)}

        d, c = (await self.s.execute(select(func.coalesce(func.sum(JournalLine.debit), 0), func.coalesce(func.sum(JournalLine.credit), 0)))).one()
        chk["trial_balance"] = q(D(d)) == q(D(c))
        legacy_bal = {r["code"]: q(r["bal"]) for r in self.rows(
            "SELECT a.code, COALESCE(SUM(l.debit - l.credit),0) bal FROM acc_accounts a "
            "LEFT JOIN acc_journal_lines l ON l.account_id=a.id GROUP BY a.code")}
        new_bal = {code: q(D(b)) for code, b in (await self.s.execute(
            select(LedgerAccount.code, func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
            .join(JournalLine, JournalLine.account_id == LedgerAccount.id, isouter=True).group_by(LedgerAccount.code))).all()}
        wrong = {k: (str(v), str(new_bal.get(k))) for k, v in legacy_bal.items() if new_bal.get(k, ZERO) != v}
        chk["account_balances"] = not wrong
        if wrong:
            self.report.details["balance_mismatch"] = wrong

        # grand totals (a UTC day differs from the legacy local day, so per-day comparison would need the same conversion)
        lg = self.rows("SELECT COALESCE(SUM(total),0) t, COALESCE(SUM(gross_profit),0) g FROM sales_transactions WHERE status='completed'")[0]
        ng = (await self.s.execute(select(func.coalesce(func.sum(Sale.total), 0), func.coalesce(func.sum(Sale.gross_profit), 0))
                                   .where(Sale.status == "COMPLETED"))).one()
        chk["sales_totals"] = (q(lg["t"]), q(lg["g"])) == (q(D(ng[0])), q(D(ng[1])))
        tenders = {PAY.get(r["m"], "CASH"): q(r["a"]) for r in self.rows("SELECT method m, SUM(amount) a FROM sales_payments GROUP BY method")}
        ntend = {m: q(D(a)) for m, a in (await self.s.execute(select(SalePayment.method, func.sum(SalePayment.amount)).group_by(SalePayment.method))).all()}
        chk["tenders"] = tenders == ntend
