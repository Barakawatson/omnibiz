"""Accounting (spec 6.7): legacy double-entry model, made multi-tenant."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ID, Base, Flag, FlagOn, Money0, Str16, Str30, Str40, Str120, Str255, TenantScoped


class LedgerAccount(TenantScoped, Base):
    __tablename__ = "ledger_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_ledger_code"),)
    tenant_fks = {"parent_id": "ledger_accounts"}
    code: Mapped[Str16]
    name: Mapped[Str120]
    type: Mapped[Str16]  # ASSET / LIABILITY / EQUITY / REVENUE / EXPENSE
    parent_id: Mapped[int | None] = mapped_column(ID)
    description: Mapped[str | None]
    is_system: Mapped[Flag]
    is_active: Mapped[FlagOn]
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


class JournalEntry(TenantScoped, Base):
    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "entry_no", name="uq_journal_entry_no"),
        # Idempotency key (legacy A10): one entry per source event.
        UniqueConstraint("tenant_id", "source_type", "source_id", name="uq_journal_source"),
    )
    tenant_fks = {"reversed_by": "journal_entries", "reversal_of": "journal_entries"}
    entry_no: Mapped[Str40]
    entry_date: Mapped[date]
    memo: Mapped[str | None]
    source_type: Mapped[Str40] = mapped_column(default="manual")
    source_id: Mapped[int | None] = mapped_column(ID)
    department_key: Mapped[str | None] = mapped_column(String(32))
    total_debit: Mapped[Money0]
    total_credit: Mapped[Money0]
    status: Mapped[Str16] = mapped_column(default="POSTED")  # POSTED / REVERSED
    reversed_by: Mapped[int | None] = mapped_column(ID)
    reversal_of: Mapped[int | None] = mapped_column(ID)
    created_by: Mapped[int | None] = mapped_column(ID)


class JournalLine(TenantScoped, Base):
    """Immutable (DB trigger). Balances are summed from these rows, never stored."""

    __tablename__ = "journal_lines"
    tenant_fks = {"journal_entry_id": "journal_entries", "account_id": "ledger_accounts"}
    journal_entry_id: Mapped[int] = mapped_column(ID)
    account_id: Mapped[int] = mapped_column(ID)
    debit: Mapped[Money0]
    credit: Mapped[Money0]
    memo: Mapped[str | None]


class Expense(TenantScoped, Base):
    __tablename__ = "expenses"
    __table_args__ = (UniqueConstraint("tenant_id", "reference_no", name="uq_expense_ref"),)
    tenant_fks = {"account_id": "ledger_accounts", "paid_from_account_id": "ledger_accounts"}
    reference_no: Mapped[Str40]
    expense_date: Mapped[date]
    account_id: Mapped[int] = mapped_column(ID)
    paid_from_account_id: Mapped[int] = mapped_column(ID)
    department_key: Mapped[str | None] = mapped_column(String(32))
    payee: Mapped[str | None] = mapped_column(String(150))
    description: Mapped[str | None]
    amount: Mapped[Money0]
    receipt_key: Mapped[str | None]
    journal_entry_id: Mapped[int | None] = mapped_column(ID)
    recorded_by: Mapped[int | None] = mapped_column(ID)
    deleted_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))


__all__ = ["LedgerAccount", "JournalEntry", "JournalLine", "Expense"]
_ = (Str30, Str255)
