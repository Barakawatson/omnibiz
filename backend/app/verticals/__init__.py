"""Vertical modules plug into core through hooks. Core never imports from here (CLAUDE.md section 7)."""
from app.payments import service as payments
from app.purchasing import service as purchasing
from app.sales import service as sales
from app.verticals.pharmacy import service as pharmacy
from app.verticals.restaurant import service as restaurant
from app.verticals.service import service as salon

_registered = False


def register_all() -> None:
    """Idempotent. Each hook checks its own module flag (ctx.has_module), so a retail tenant pays nothing."""
    global _registered
    if _registered:
        return
    _registered = True
    sales.PRE_SALE_VALIDATORS.append(pharmacy.require_prescription)
    sales.POST_SALE_HOOKS.extend([
        pharmacy.log_controlled_sale, restaurant.create_tickets, salon.accrue_commissions, payments.post_sale_match,
    ])
    purchasing.POST_RECEIPT_HOOKS.append(pharmacy.log_controlled_receipt)
