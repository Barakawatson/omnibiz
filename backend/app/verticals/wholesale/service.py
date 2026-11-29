"""Wholesale: customer credit accounts, statements, payments against account (spec 5.2)."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import service as acc
from app.core.common import DomainError, NotFound, audit
from app.core.money import ZERO, D, q
from app.core.security import utcnow
from app.models.sales import Customer, CustomerAccount, CustomerLedgerEntry
from app.presets.data import PAYMENT_ACCOUNT


async def open_account(session: AsyncSession, customer_id: int, credit_limit: Decimal, terms_days: int = 30) -> CustomerAccount:
    if (await session.execute(select(Customer.id).where(Customer.id == customer_id))).first() is None:
        raise NotFound("Customer not found")
    existing = (await session.execute(select(CustomerAccount).where(CustomerAccount.customer_id == customer_id))).scalar_one_or_none()
    if existing is not None:
        existing.credit_limit, existing.payment_terms_days = q(credit_limit), terms_days
        await session.flush()
        return existing
    a = CustomerAccount(customer_id=customer_id, credit_limit=q(credit_limit), payment_terms_days=terms_days)
    session.add(a)
    await session.flush()
    return a


async def balance(session: AsyncSession, account_id: int) -> Decimal:
    return q(D((await session.execute(select(func.coalesce(func.sum(CustomerLedgerEntry.amount), 0)).where(
        CustomerLedgerEntry.account_id == account_id))).scalar_one()))


async def record_payment(session: AsyncSession, customer_id: int, amount: Decimal, method: str = "CASH",
                         reference: str | None = None, user_id: int | None = None) -> CustomerLedgerEntry:
    """Customer pays down their account: Dr cash|mobile|bank / Cr 1100 Accounts Receivable."""
    acct = (await session.execute(select(CustomerAccount).where(CustomerAccount.customer_id == customer_id).with_for_update())).scalar_one_or_none()
    if acct is None:
        raise NotFound("Customer has no credit account")
    amount = q(amount)
    owed = await balance(session, acct.id)
    if amount <= 0:
        raise DomainError("Payment must be positive")
    if amount > owed:
        raise DomainError(f"Payment {amount} is more than the balance owed ({owed})")
    if method not in PAYMENT_ACCOUNT or method == "ON_ACCOUNT":
        raise DomainError("Unsupported payment method")
    entry = CustomerLedgerEntry(account_id=acct.id, entry_type="PAYMENT", amount=-amount, payment_ref=reference,
                                occurred_at=utcnow())
    session.add(entry)
    await session.flush()
    await acc.post_entry(session, entry_date=utcnow().date(), memo=f"Customer payment {reference or entry.id}",
                         source_type="customer_payment", source_id=entry.id, created_by=user_id,
                         lines=[(PAYMENT_ACCOUNT[method], amount, ZERO, None), ("1100", ZERO, amount, None)])
    await audit(session, "customer.payment", "customer_account", acct.id, {"amount": str(amount)})
    return entry


async def statement(session: AsyncSession, customer_id: int) -> dict[str, Any]:
    acct = (await session.execute(select(CustomerAccount).where(CustomerAccount.customer_id == customer_id))).scalar_one_or_none()
    if acct is None:
        raise NotFound("Customer has no credit account")
    rows = (await session.execute(select(CustomerLedgerEntry).where(CustomerLedgerEntry.account_id == acct.id)
                                  .order_by(CustomerLedgerEntry.occurred_at, CustomerLedgerEntry.id))).scalars().all()
    running, lines = ZERO, []
    for r in rows:
        running += r.amount
        lines.append({"date": r.occurred_at.isoformat(), "type": r.entry_type, "amount": str(r.amount),
                      "balance": str(running), "reference": r.payment_ref, "sale_id": r.sale_id})
    return {"credit_limit": str(acct.credit_limit), "balance": str(q(running)),
            "available_credit": str(q(acct.credit_limit - running)), "lines": lines}
