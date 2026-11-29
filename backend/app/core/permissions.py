"""Role -> permission keys. Mirrors legacy roleModules() (legacy-php/includes/auth.php:54) 1:1,
plus KITCHEN and STYLIST. Seeded into role_permissions per tenant so an owner can adjust later.
"""

_ADMIN = [
    "dashboard", "manager_overview", "pos", "pos_sales", "pos_void", "products", "inventory", "purchasing",
    "purchasing_approve", "barcode", "stock_requests", "customers", "accounting", "accounting_manage",
    "sales_reports", "users", "settings", "departments", "shop_settings", "disposal_approve", "expiry_alerts",
    "supplier_liabilities", "fraud_audit", "terminals", "held_sales_review",
    # new platform keys
    "ai_copilot", "price_lists", "credit_manage", "pharmacy_dispense", "controlled_register",
    "restaurant_manage", "appointments", "commissions", "sales_override",
]

ROLE_PERMISSIONS: dict[str, list[str]] = {
    "OWNER": _ADMIN,
    "MANAGER": [
        "dashboard", "manager_overview", "pos", "pos_sales", "pos_void", "products", "inventory", "purchasing",
        "purchasing_approve", "barcode", "stock_requests", "customers", "accounting", "sales_reports", "users",
        "settings", "disposal_approve", "expiry_alerts", "supplier_liabilities", "fraud_audit", "terminals",
        "held_sales_review", "ai_copilot", "price_lists", "credit_manage", "pharmacy_dispense",
        "controlled_register", "restaurant_manage", "appointments", "commissions", "sales_override",
    ],
    "ACCOUNTANT": ["dashboard", "accounting", "accounting_manage", "sales_reports", "ai_copilot"],
    "STOREKEEPER": [
        "products", "inventory", "purchasing", "barcode", "stock_requests", "expiry_alerts",
        "supplier_liabilities", "ai_copilot",
    ],
    "CASHIER": ["pos", "pos_sales", "stock_requests", "expiry_alerts", "ai_copilot"],
    "KITCHEN": ["kds"],
    "STYLIST": ["appointments", "own_commissions"],
}

# Permissions that reveal cost/profit; AI tools requiring them are hidden from roles without them.
PROFIT_PERMISSIONS = {"sales_reports", "accounting", "manager_overview"}

TENANT_ROLES = tuple(ROLE_PERMISSIONS)
