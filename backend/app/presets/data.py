"""Static seed data: chart of accounts, modules per vertical, preset catalogues, plans, AI prices.

Applying a preset is ADDITIVE and IDEMPOTENT (same rule as legacy businessApplyTemplate()):
anything already present by name is skipped; nothing is renamed or deleted.
"""
from __future__ import annotations

from decimal import Decimal

# ---- chart of accounts: identical to the legacy 29-account retail chart ------------------------------
# (code, name, type, is_system)
RETAIL_CHART: list[tuple[str, str, str, bool]] = [
    ("1000", "Cash on Hand", "ASSET", True),
    ("1010", "Mobile Money", "ASSET", True),
    ("1020", "Bank Account", "ASSET", True),
    ("1100", "Accounts Receivable", "ASSET", True),
    ("1200", "Inventory Asset", "ASSET", True),
    ("1500", "Shop Fittings & Equipment", "ASSET", False),
    ("2000", "Accounts Payable", "LIABILITY", True),
    ("2100", "Taxes Payable", "LIABILITY", False),
    ("2200", "Salaries Payable", "LIABILITY", False),
    ("3000", "Owner's Capital", "EQUITY", True),
    ("3100", "Owner's Drawings", "EQUITY", False),
    ("3900", "Retained Earnings", "EQUITY", False),
    ("4000", "Sales Revenue", "REVENUE", True),
    ("4100", "Sales Returns & Allowances", "REVENUE", True),
    ("4900", "Other Income", "REVENUE", False),
    ("5000", "Cost of Goods Sold", "EXPENSE", True),
    ("5100", "Stock Loss & Shrinkage", "EXPENSE", True),
    ("5200", "Store Consumables Used", "EXPENSE", True),
    ("6000", "Rent", "EXPENSE", False),
    ("6100", "Salaries & Wages", "EXPENSE", False),
    ("6200", "Electricity & Water", "EXPENSE", False),
    ("6300", "Transport & Fuel", "EXPENSE", False),
    ("6400", "Packaging & Carrier Bags", "EXPENSE", False),
    ("6500", "Cleaning & Consumables", "EXPENSE", False),
    ("6600", "Repairs & Maintenance", "EXPENSE", False),
    ("6700", "Airtime & Internet", "EXPENSE", False),
    ("6800", "Licences & Government Fees", "EXPENSE", False),
    ("6900", "Bank & Mobile Money Charges", "EXPENSE", False),
    ("6950", "Miscellaneous Expenses", "EXPENSE", False),
]

# payment method -> ledger account (legacy posPaymentMethods())
PAYMENT_ACCOUNT = {
    "CASH": "1000",
    "MOBILE_MONEY": "1010",
    "BANK_TRANSFER": "1020",
    "CARD": "1020",
    "ON_ACCOUNT": "1100",
}

BUSINESS_TYPES = ("RETAIL", "RESTAURANT", "PHARMACY", "WHOLESALE", "SERVICE")

# ---- modules ------------------------------------------------------------------------------------------
CORE_MODULES = frozenset({"core.pos", "core.catalog", "core.inventory", "core.accounting", "core.reports"})

ALL_MODULES = (
    "catalog.variants", "catalog.scale_barcodes", "catalog.modifiers", "catalog.multi_uom",
    "pricing.price_lists", "inventory.batches", "inventory.expiry_alerts", "inventory.transfers",
    "restaurant.floor_plan", "restaurant.kds", "restaurant.tabs",
    "pharmacy.prescriptions", "pharmacy.controlled_register",
    "sales.customer_credit", "sales.layaway", "purchasing.orders", "loyalty.points",
    "service.appointments", "service.commissions", "ai.copilot",
)

# modules switched ON by default per preset (the filled circles in spec 5.1)
PRESET_MODULES: dict[str, frozenset[str]] = {
    "RETAIL": frozenset({
        "catalog.variants", "catalog.scale_barcodes", "purchasing.orders", "loyalty.points", "ai.copilot",
    }),
    "RESTAURANT": frozenset({
        "catalog.modifiers", "restaurant.floor_plan", "restaurant.kds", "restaurant.tabs", "purchasing.orders",
        "loyalty.points", "ai.copilot",
    }),
    "PHARMACY": frozenset({
        "catalog.multi_uom", "inventory.batches", "inventory.expiry_alerts", "pharmacy.prescriptions",
        "pharmacy.controlled_register", "purchasing.orders", "ai.copilot",
    }),
    "WHOLESALE": frozenset({
        "catalog.variants", "catalog.multi_uom", "pricing.price_lists", "inventory.batches",
        "sales.customer_credit", "sales.layaway", "purchasing.orders", "ai.copilot",
    }),
    "SERVICE": frozenset({
        "service.appointments", "service.commissions", "loyalty.points", "ai.copilot",
    }),
}

# ---- plans (spec 4.3). Modules allowed per plan; CORE_MODULES are always allowed. -----------------------
_STARTER = {
    "catalog.variants", "catalog.scale_barcodes", "catalog.modifiers", "restaurant.floor_plan",
    "pharmacy.prescriptions", "inventory.batches", "inventory.expiry_alerts", "loyalty.points",
    "service.appointments", "ai.copilot",
}
_GROWTH = _STARTER | {"purchasing.orders", "sales.customer_credit", "restaurant.kds", "restaurant.tabs", "catalog.multi_uom"}
_PRO = _GROWTH | {
    "inventory.transfers", "pricing.price_lists", "service.commissions", "pharmacy.controlled_register",
    "sales.layaway",
}
PLAN_DEFS: list[dict] = [
    {"code": "STARTER", "name": "Starter", "price": "0", "branches": 1, "devices": 2, "credits": 200, "modules": _STARTER},
    {"code": "GROWTH", "name": "Growth", "price": "19", "branches": 3, "devices": 10, "credits": 2000, "modules": _GROWTH},
    {"code": "PRO", "name": "Pro", "price": "49", "branches": 10, "devices": 50, "credits": 10000, "modules": _PRO},
    {"code": "ENTERPRISE", "name": "Enterprise", "price": "0", "branches": None, "devices": None, "credits": 100000,
     "modules": set(ALL_MODULES)},
]

# ---- AI model prices, USD per million tokens (from the Anthropic pricing table) ----------------------
AI_PRICES = [
    # model, input, output, cache_read, cache_write (5m = 1.25x input)
    ("claude-sonnet-5-5", "2.00", "10.00", "0.10", "2.50"),
    ("claude-haiku-5-5", "0.10", "0.50", "0.01", "0.125"),
    ("claude-opus-5-5", "4.00", "20.00", "0.20", "5.00"),
    ("claude-sonnet-4-6", "3.00", "15.00", "0.30", "3.75"),
]

# ---- per-vertical starter catalogue -------------------------------------------------------------------
# departments: (key, name); categories: (name, dept_key); units: (name, abbr, kind)
COMMON_UNITS = [("Pieces", "pcs", "COUNT"), ("Packs", "pack", "COUNT"), ("Boxes", "box", "COUNT"),
                ("Kilograms", "kg", "WEIGHT"), ("Liters", "l", "VOLUME")]

PRESET_SEEDS: dict[str, dict] = {
    "RETAIL": {
        "departments": [("grocery", "Grocery"), ("household", "Household"), ("stationery", "Stationery"),
                        ("general", "General")],
        "categories": [("Beverages", "grocery"), ("Dry Foods", "grocery"), ("Dairy & Chilled", "grocery"),
                       ("Cleaning", "household"), ("Paper & Writing", "stationery")],
        "units": COMMON_UNITS + [("Cartons", "ctn", "COUNT"), ("Dozens", "doz", "COUNT")],
    },
    "RESTAURANT": {
        "departments": [("kitchen", "Kitchen"), ("bar", "Bar"), ("bakery", "Bakery")],
        "categories": [("Starters", "kitchen"), ("Mains", "kitchen"), ("Desserts", "kitchen"),
                       ("Soft Drinks", "bar"), ("Hot Drinks", "bar"), ("Alcohol", "bar")],
        "units": COMMON_UNITS + [("Portions", "ptn", "COUNT"), ("Cups", "cup", "COUNT")],
    },
    "PHARMACY": {
        "departments": [("medicines", "Medicines"), ("otc", "Over the Counter"), ("supplies", "Medical Supplies"),
                        ("cosmetics", "Cosmetics")],
        "categories": [("Antibiotics", "medicines"), ("Analgesics", "medicines"), ("Controlled Drugs", "medicines"),
                       ("Vitamins", "otc"), ("First Aid", "supplies")],
        "units": [("Tablets", "tab", "COUNT"), ("Strips", "strip", "COUNT"), ("Bottles", "btl", "COUNT"),
                  ("Boxes", "box", "COUNT"), ("Pieces", "pcs", "COUNT"), ("Milliliters", "ml", "VOLUME")],
    },
    "WHOLESALE": {
        "departments": [("hardware", "Hardware"), ("agrovet", "Agro-vet"), ("building", "Building Materials"),
                        ("general", "General")],
        "categories": [("Fasteners", "hardware"), ("Tools", "hardware"), ("Seeds", "agrovet"),
                       ("Animal Feed", "agrovet"), ("Cement & Paint", "building")],
        "units": COMMON_UNITS + [("Cartons", "ctn", "COUNT"), ("Bags", "bag", "COUNT"), ("Meters", "m", "LENGTH"),
                                 ("Rolls", "roll", "COUNT")],
    },
    "SERVICE": {
        "departments": [("services", "Services"), ("products", "Retail Products")],
        "categories": [("Hair", "services"), ("Nails", "services"), ("Skin", "services"), ("Retail", "products")],
        "units": [("Service", "svc", "COUNT"), ("Pieces", "pcs", "COUNT"), ("Bottles", "btl", "COUNT")],
    },
}

DEFAULT_TAX_CLASSES = [
    # code, name, rate, inclusive, default
    ("STD", "Standard rated", Decimal("18"), True, True),
    ("ZERO", "Zero rated", Decimal("0"), False, False),
    ("EXEMPT", "Exempt", Decimal("0"), False, False),
]

# Scale-barcode defaults (EAN-13, prefix 2x, 5-digit item code, 5-digit weight in grams -> 3 decimals).
DEFAULT_SCALE_RULES = [
    {"prefix": "20", "payload": "WEIGHT", "item_code_start": 2, "item_code_len": 5, "value_start": 7,
     "value_len": 5, "decimals": 3, "check_digit": True},
    {"prefix": "21", "payload": "PRICE", "item_code_start": 2, "item_code_len": 5, "value_start": 7,
     "value_len": 5, "decimals": 0, "check_digit": True},
]
