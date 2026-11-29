"""Legacy -> tenant migration against a database shaped exactly like the legacy `retailer_shop` (columns taken from
legacy-php/includes/*_schema.php) and holding a small, internally consistent shop (invariant: ledger 1200 == stock valuation)."""
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text

from app.auth import service as auth
from app.core.security import utcnow, verify_password
from app.core.tenancy import tenant_scope
from app.migration.legacy import NS_LEGACY, Migrator
from app.models.accounting import JournalEntry
from app.models.identity import User
from app.models.inventory import InventoryMovement, StockLevel
from app.models.platform import Tenant
from app.models.sales import Sale
from app.reports import service as reports
from app.tenants.service import create_tenant

D = Decimal
LEGACY_DB = "legacy_fixture"
ROOT = "mysql+pymysql://root:omnibiz@127.0.0.1:3307/"
HASHES = (Path(__file__).parent / "fixtures" / "php_bcrypt_hash.txt").read_text().split()  # real PHP 8.2 output: [0]=legacy-pass-1, [1]=12345

DDL = """
CREATE TABLE admin (id INT AUTO_INCREMENT PRIMARY KEY, username VARCHAR(50), password VARCHAR(255), role VARCHAR(30), status VARCHAR(10), profile_photo VARCHAR(255), created_at DATETIME);
CREATE TABLE customer (id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(150), phone_number VARCHAR(30), registration_date DATETIME, address VARCHAR(255), tin VARCHAR(30), email VARCHAR(120));
CREATE TABLE retail_departments (id INT AUTO_INCREMENT PRIMARY KEY, dept_key VARCHAR(32), name VARCHAR(60), icon VARCHAR(40), colour VARCHAR(9), sort_order INT, is_active TINYINT);
CREATE TABLE inv_categories (id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(100), description VARCHAR(255), department VARCHAR(32), is_active TINYINT, deleted_at DATETIME);
CREATE TABLE inv_units (id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(50), abbreviation VARCHAR(15), is_active TINYINT, deleted_at DATETIME);
CREATE TABLE inv_items (id INT AUTO_INCREMENT PRIMARY KEY, sku VARCHAR(60), barcode VARCHAR(80), name VARCHAR(150), department VARCHAR(32), category_id INT, unit_id INT, supplier_id INT, location_id INT, purchase_price DECIMAL(14,2) DEFAULT 0, average_cost DECIMAL(14,4) DEFAULT 0, current_stock DECIMAL(14,3) DEFAULT 0, opening_stock DECIMAL(14,3) DEFAULT 0, min_stock DECIMAL(14,3) DEFAULT 0, reorder_level DECIMAL(14,3) DEFAULT 0, max_stock DECIMAL(14,3), is_perishable TINYINT DEFAULT 0, expiry_date DATE, status VARCHAR(10) DEFAULT 'active', deleted_at DATETIME);
CREATE TABLE retail_product_details (id INT AUTO_INCREMENT PRIMARY KEY, item_id INT, usage_type VARCHAR(10) DEFAULT 'sale', description TEXT, package_size VARCHAR(40), brand VARCHAR(80), selling_price DECIMAL(14,2) DEFAULT 0, promo_price DECIMAL(14,2), promo_active TINYINT DEFAULT 0, is_enabled TINYINT DEFAULT 1, is_pos_visible TINYINT DEFAULT 1);
CREATE TABLE inv_batches (id INT AUTO_INCREMENT PRIMARY KEY, item_id INT, batch_no VARCHAR(80), quantity DECIMAL(14,3), unit_cost DECIMAL(14,4), expiry_date DATE, received_at DATETIME, status VARCHAR(12) DEFAULT 'active', reference_type VARCHAR(40), reference_id INT);
CREATE TABLE inv_stock_movements (id INT AUTO_INCREMENT PRIMARY KEY, item_id INT, batch_id INT, movement_type VARCHAR(12), quantity DECIMAL(14,3), qty_before DECIMAL(14,3), qty_after DECIMAL(14,3), unit_cost DECIMAL(14,4), reference_type VARCHAR(40), reference_id INT, reason VARCHAR(255), user_id INT, created_at DATETIME);
CREATE TABLE sales_transactions (id INT AUTO_INCREMENT PRIMARY KEY, receipt_no VARCHAR(30), terminal_id INT, department VARCHAR(32), cashier_id INT, cashier_name VARCHAR(100), customer_type VARCHAR(12), customer_id INT, customer_name VARCHAR(150), customer_phone VARCHAR(30), customer_tin VARCHAR(30), customer_address VARCHAR(255), customer_email VARCHAR(120), subtotal DECIMAL(14,2), discount DECIMAL(14,2), tax_rate DECIMAL(6,3), tax_amount DECIMAL(14,2), total DECIMAL(14,2), total_cost DECIMAL(14,2), gross_profit DECIMAL(14,2), amount_paid DECIMAL(14,2), change_due DECIMAL(14,2), payment_method VARCHAR(30), status VARCHAR(10), void_reason VARCHAR(255), voided_by INT, voided_at DATETIME, note VARCHAR(255), created_at DATETIME);
CREATE TABLE sales_transaction_items (id INT AUTO_INCREMENT PRIMARY KEY, transaction_id INT, item_id INT, item_name VARCHAR(150), barcode VARCHAR(80), department VARCHAR(32), quantity DECIMAL(14,3), unit_price DECIMAL(14,2), unit_cost DECIMAL(14,4), line_discount DECIMAL(14,2), line_total DECIMAL(14,2));
CREATE TABLE sales_transaction_item_batches (id INT AUTO_INCREMENT PRIMARY KEY, sale_item_id INT, batch_id INT, qty DECIMAL(14,3), unit_cost DECIMAL(14,4));
CREATE TABLE sales_payments (id INT AUTO_INCREMENT PRIMARY KEY, transaction_id INT, method VARCHAR(30), amount DECIMAL(14,2), reference VARCHAR(120));
CREATE TABLE acc_accounts (id INT AUTO_INCREMENT PRIMARY KEY, code VARCHAR(20), name VARCHAR(120), type VARCHAR(10), parent_id INT, description VARCHAR(255), is_system TINYINT, is_active TINYINT, deleted_at DATETIME);
CREATE TABLE acc_journal (id INT AUTO_INCREMENT PRIMARY KEY, entry_no VARCHAR(30), entry_date DATE, memo VARCHAR(255), source_type VARCHAR(40), source_id INT, department VARCHAR(32), total_debit DECIMAL(14,2), total_credit DECIMAL(14,2), status VARCHAR(10), reversed_by INT, reversal_of INT, created_by INT, created_by_name VARCHAR(100));
CREATE TABLE acc_journal_lines (id INT AUTO_INCREMENT PRIMARY KEY, journal_id INT, account_id INT, debit DECIMAL(14,2), credit DECIMAL(14,2), memo VARCHAR(255));
CREATE TABLE inv_settings (id INT AUTO_INCREMENT PRIMARY KEY, setting_key VARCHAR(60), setting_value TEXT);
"""

DATA = f"""
INSERT INTO admin (username,password,role,status,created_at) VALUES ('boss','{HASHES[1]}','admin','active','2026-01-01'),('amina','{HASHES[0]}','cashier','active','2026-02-01'),('old','{HASHES[0]}','storekeeper','inactive','2026-02-01');
INSERT INTO customer (name,phone_number,registration_date) VALUES ('Mama Lucy','+255700000001','2026-03-01');
INSERT INTO retail_departments (dept_key,name,icon,colour,sort_order,is_active) VALUES ('general','General','fa-box','#888888',0,1),('medicines','Medicines','fa-pills','#00aa00',1,1);
INSERT INTO inv_categories (name,department,is_active) VALUES ('Analgesics','medicines',1),('Dry Foods','general',1);
INSERT INTO inv_units (name,abbreviation,is_active) VALUES ('Pieces','pcs',1),('Kilograms','kg',1);
INSERT INTO inv_items (id,sku,barcode,name,department,category_id,unit_id,purchase_price,average_cost,current_stock,is_perishable,reorder_level) VALUES
 (1,'PARA','6001','Paracetamol 500mg','medicines',1,1,300,300,80,1,20),(2,'RICE1','6002','Rice 1kg','general',2,2,2000,2000,50,0,10),(3,'ORPH','6003','Orphan stock','general',2,1,0,0,10,0,0);
INSERT INTO retail_product_details (item_id,selling_price,brand,package_size) VALUES (1,500,'Panadol','10s'),(2,3000,NULL,'1kg'),(3,100,NULL,NULL);
INSERT INTO inv_batches (id,item_id,batch_no,quantity,unit_cost,expiry_date,received_at,status) VALUES (1,1,'B1',30,300,'2027-06-30','2026-11-01 08:00:00','active'),(2,1,NULL,50,300,'2027-12-31','2026-11-02 08:00:00','active');
INSERT INTO inv_stock_movements (id,item_id,batch_id,movement_type,quantity,qty_before,qty_after,unit_cost,reference_type,reference_id,user_id,created_at) VALUES
 (1,1,1,'receive',50,0,50,300,'purchase_order',1,1,'2026-11-01 08:00:00'),(2,1,2,'receive',50,50,100,300,'purchase_order',1,1,'2026-11-02 08:00:00'),
 (3,1,1,'issue',-20,100,80,0,'pos_sale',1,2,'2026-11-10 09:00:00'),(4,2,NULL,'receive',60,0,60,2000,'purchase_order',2,1,'2026-11-03 08:00:00'),
 (5,2,NULL,'issue',-10,60,50,0,'pos_sale',2,2,'2026-11-11 15:30:00');
INSERT INTO sales_transactions (id,receipt_no,department,cashier_id,cashier_name,customer_id,customer_name,subtotal,discount,tax_rate,tax_amount,total,total_cost,gross_profit,amount_paid,change_due,payment_method,status,created_at) VALUES
 (1,'MRT-20261110-001ABC','medicines',2,'amina',NULL,NULL,10000,0,18,1525.42,10000,6000,2474.58,10000,0,'cash','completed','2026-11-10 09:00:00'),
 (2,'MRT-20261111-001XYZ','general',2,'amina',1,'Mama Lucy',30000,0,18,4576.27,30000,20000,5423.73,30000,0,'split','completed','2026-11-11 15:30:00');
INSERT INTO sales_transaction_items (id,transaction_id,item_id,item_name,barcode,department,quantity,unit_price,unit_cost,line_discount,line_total) VALUES (1,1,1,'Paracetamol 500mg','6001','medicines',20,500,300,0,10000),(2,2,2,'Rice 1kg','6002','general',10,3000,2000,0,30000);
INSERT INTO sales_transaction_item_batches (sale_item_id,batch_id,qty,unit_cost) VALUES (1,1,20,300);
INSERT INTO sales_payments (transaction_id,method,amount) VALUES (1,'cash',10000),(2,'cash',20000),(2,'lipa_namba',10000);
INSERT INTO acc_accounts (id,code,name,type,is_system,is_active) VALUES (1,'1000','Cash on Hand','asset',1,1),(2,'1010','Mobile Money','asset',1,1),(3,'1200','Inventory Asset','asset',1,1),(4,'2000','Accounts Payable','liability',1,1),(5,'2100','Taxes Payable','liability',0,1),(6,'4000','Sales Revenue','revenue',1,1),(7,'5000','Cost of Goods Sold','expense',1,1),(8,'7777','Custom Account','expense',0,1);
INSERT INTO acc_journal (id,entry_no,entry_date,memo,source_type,source_id,total_debit,total_credit,status,created_by) VALUES
 (1,'JE-1','2026-11-01','Goods receipt','purchase_order',1,30000,30000,'posted',1),(2,'JE-2','2026-11-03','Goods receipt','purchase_order',2,120000,120000,'posted',1),
 (3,'JE-3','2026-11-10','POS sale 1','pos_sale',1,16000,16000,'posted',2),(4,'JE-4','2026-11-11','POS sale 2','pos_sale',2,50000,50000,'posted',2);
INSERT INTO acc_journal_lines (journal_id,account_id,debit,credit) VALUES
 (1,3,30000,0),(1,4,0,30000),(2,3,120000,0),(2,4,0,120000),
 (3,1,10000,0),(3,7,6000,0),(3,6,0,8474.58),(3,5,0,1525.42),(3,3,0,6000),
 (4,1,20000,0),(4,2,10000,0),(4,7,20000,0),(4,6,0,25423.73),(4,5,0,4576.27),(4,3,0,20000);
INSERT INTO inv_settings (setting_key,setting_value) VALUES ('pos_tax_rate','18'),('pos_tax_inclusive','1');
"""


@pytest.fixture(scope="module")
def legacy_engine():  # type: ignore[no-untyped-def]
    root = create_engine(ROOT, isolation_level="AUTOCOMMIT")
    with root.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {LEGACY_DB}"))
        c.execute(text(f"CREATE DATABASE {LEGACY_DB}"))
    eng = create_engine(ROOT + LEGACY_DB)
    with eng.begin() as c:
        for stmt in (DDL + DATA).split(";\n"):
            if stmt.strip():
                c.execute(text(stmt))
    yield eng
    eng.dispose()


async def new_tenant(maker):  # type: ignore[no-untyped-def]
    async with maker() as s:
        t, _, b = await create_tenant(s, slug="mig" + uuid.uuid4().hex[:8], name="Iringa Duka", business_type="RETAIL",
                                      plan_code="GROWTH", owner_username=None, owner_password=None, seed_catalog=False)
        await s.commit()
        return t.id, b.id


@pytest.mark.asyncio
async def test_dry_run_verifies_everything_and_leaves_nothing_behind(maker, legacy_engine) -> None:  # type: ignore[no-untyped-def]
    tid, bid = await new_tenant(maker)
    async with maker() as s:
        tenant = await s.get(Tenant, tid)
        report = await Migrator(legacy_engine, s, tenant, bid).run()
        assert report.ok, report.checks | report.details
        assert report.counts == {"users": 3, "customers": 1, "products": 3, "batches": 2, "movements": 5, "sales": 2,
                                 "sale_lines": 2, "sale_payments": 3, "journal_entries": 4, "journal_lines": 15}
        await s.rollback()  # dry run
    async with maker() as s:
        with tenant_scope(tid):
            assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 0
            assert (await s.execute(select(func.count()).select_from(User).where(User.tenant_id == tid))).scalar_one() == 0


@pytest.mark.asyncio
async def test_apply_migrates_faithfully_and_the_new_system_can_use_the_data(maker, legacy_engine) -> None:  # type: ignore[no-untyped-def]
    tid, bid = await new_tenant(maker)
    async with maker() as s:
        report = await Migrator(legacy_engine, s, await s.get(Tenant, tid), bid).run()
        assert report.ok and report.details["reconciliation_movements"] == 1  # item 3 had stock but no movement log
        assert report.details["must_reset_password"] == 1                     # the seeded admin/12345 account
        await s.commit()

    with tenant_scope(tid):
        async with maker() as s:
            # money, tax and the idempotency key are carried over exactly
            sale = (await s.execute(select(Sale).where(Sale.receipt_number == "MRT-20261110-001ABC"))).scalar_one()
            assert (sale.total, sale.tax_total, sale.total_cost, sale.gross_profit) == (D("10000"), D("1525.42"), D("6000"), D("2474.58"))
            assert sale.client_receipt_id == uuid.uuid5(NS_LEGACY, "sale:MRT-20261110-001ABC") and sale.source == "LEGACY_MIGRATION"
            # legacy stored LOCAL time (Dar es Salaam, UTC+3); the new system stores UTC
            assert sale.client_created_at.hour == 6 and sale.client_created_at.day == 10
            # inventory spine: levels equal legacy stock; batch levels equal legacy batch quantities
            from app.models.catalog import ProductVariant
            from app.models.inventory import InventoryBatch
            vid = {sku: i for sku, i in (await s.execute(select(ProductVariant.sku, ProductVariant.id))).all()}
            bid = {num: i for num, i in (await s.execute(select(InventoryBatch.batch_number, InventoryBatch.id))).all()}
            assert set(bid) == {"B1", "LEGACY-2"}  # a legacy batch with no number gets a stable generated one
            lv = {(v, b): q for v, b, q in (await s.execute(select(StockLevel.variant_id, StockLevel.batch_id, StockLevel.on_hand))).all()}
            assert lv[(vid["PARA"], bid["B1"])] == D("30") and lv[(vid["PARA"], bid["LEGACY-2"])] == D("50")
            assert lv[(vid["RICE1"], 0)] == D("50") and lv[(vid["ORPH"], 0)] == D("10")  # ORPH via a reconciliation row
            # ids are NOT preserved (global primary keys); references were remapped consistently
            sale_ids = {r for (r,) in (await s.execute(select(Sale.id))).all()}
            assert (await s.execute(select(JournalEntry.source_id).where(JournalEntry.source_type == "sale"))).scalars().all() and \
                set((await s.execute(select(JournalEntry.source_id).where(JournalEntry.source_type == "sale"))).scalars().all()) == sale_ids
            assert (await s.execute(select(func.count()).select_from(InventoryMovement))).scalar_one() == 6
            # books: trial balance balanced; inventory asset == valuation (legacy health check)
            from app.accounting import service as acc
            from app.inventory import service as inv
            bal = await acc.balances_by_code(s)
            assert (await acc.trial_balance(s))["difference"] == D("0")
            assert bal["1200"] == D("124000") == await inv.inventory_valuation(s)
            assert bal["1000"] == D("30000") and bal["4000"] == D("33898.31") and "7777" in bal  # custom account kept
            assert (await s.execute(select(func.count()).select_from(JournalEntry))).scalar_one() == 4

    # reports from the NEW system reproduce the legacy figures
    from app.core.tenancy import TenantContext
    ctx = TenantContext(tenant_id=tid, role="OWNER", branch_id=bid)
    from app.core.tenancy import set_context
    set_context(ctx)
    async with maker() as s:
        from datetime import date
        r = await reports.sales_summary(s, "custom", date_from=date(2026, 11, 1), date_to=date(2026, 11, 30), all_branches=True)
        assert r["totals"]["sales_count"] == 2 and r["totals"]["revenue"] == "40000.0000" and r["totals"]["gross_profit"] == "7898.3100"
        by_method = await reports.sales_summary(s, "custom", "payment_method", date(2026, 11, 1), date(2026, 11, 30), True)
        assert {g["key"]: g["revenue"] for g in by_method["groups"]} == {"CASH": "10000.0000", "SPLIT": "30000.0000"}

    # a migrated cashier logs in with the ORIGINAL PHP password hash
    async with maker() as s:
        slug = (await s.get(Tenant, tid)).slug
        pair = await auth.login(s, username="amina", password="legacy-pass-1", tenant_slug=slug)
        await s.commit()
        assert pair.must_reset_password is False
        boss = await auth.login(s, username="boss", password="12345", tenant_slug=slug)
        assert boss.must_reset_password is True  # forced to change the installer's default password
        with pytest.raises(auth.AuthError):
            await auth.login(s, username="old", password="legacy-pass-1", tenant_slug=slug)  # inactive stays inactive
    _ = (utcnow, verify_password)


@pytest.mark.asyncio
async def test_second_run_is_a_noop_and_a_failed_check_blocks_apply(maker, legacy_engine) -> None:  # type: ignore[no-untyped-def]
    tid, bid = await new_tenant(maker)
    async with maker() as s:
        assert (await Migrator(legacy_engine, s, await s.get(Tenant, tid), bid).run()).ok
        await s.commit()
    async with maker() as s:
        again = await Migrator(legacy_engine, s, await s.get(Tenant, tid), bid).run()
        assert again.skipped and again.counts == {}  # idempotent: nothing inserted
        await s.rollback()
    with tenant_scope(tid):
        async with maker() as s:
            assert (await s.execute(select(func.count()).select_from(Sale))).scalar_one() == 2

    # corrupt the legacy ledger: the books no longer match the stock -> verification must FAIL (so --apply would roll back)
    with legacy_engine.begin() as c:
        c.execute(text("UPDATE acc_journal_lines SET debit = 999 WHERE id = 1"))
    try:
        tid2, bid2 = await new_tenant(maker)
        async with maker() as s:
            bad = await Migrator(legacy_engine, s, await s.get(Tenant, tid2), bid2).run()
            assert not bad.ok and bad.checks["trial_balance"] is False
            await s.rollback()
    finally:
        with legacy_engine.begin() as c:
            c.execute(text("UPDATE acc_journal_lines SET debit = 30000 WHERE id = 1"))


@pytest.mark.asyncio
async def test_unknown_legacy_movement_type_stops_the_run(maker, legacy_engine) -> None:  # type: ignore[no-untyped-def]
    from app.migration.legacy import MigrationError

    with legacy_engine.begin() as c:
        c.execute(text("UPDATE inv_stock_movements SET movement_type='mystery' WHERE id=5"))
    try:
        tid, bid = await new_tenant(maker)
        async with maker() as s:
            with pytest.raises(MigrationError, match="mystery"):
                await Migrator(legacy_engine, s, await s.get(Tenant, tid), bid).run()
            await s.rollback()
    finally:
        with legacy_engine.begin() as c:
            c.execute(text("UPDATE inv_stock_movements SET movement_type='issue' WHERE id=5"))
