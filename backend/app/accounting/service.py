"""Double-entry ledger. Port of legacy accPostEntry()/accReverseEntry() (legacy-php/includes/accounting_functions.php).

Invariants (CLAUDE.md section 5):
* an entry that does not balance exactly is refused; there is no tolerance (A1)
* one entry per (tenant, source_type, source_id): re-posting is a no-op
* entries are corrected by reversal, never edited; balances are summed from journal_lines, never stored
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.common import DomainError, NotFound
from app.core.money import ZERO, D, q
from app.core.security import utcnow
from app.core.tenancy import require_tenant_id
from app.models.accounting import JournalEntry, JournalLine, LedgerAccount
from app.presets.data import RETAIL_CHART

# (account code, debit, credit, memo)
Line = tuple[str, Decimal, Decimal, str | None]


class UnbalancedEntry(DomainError):
    code = "unbalanced_entry"


async def seed_chart(session: AsyncSession) -> int:
    """Idempotently create the standard chart of accounts for the current tenant."""
    existing = {c for (c,) in (await session.execute(select(LedgerAccount.code))).all()}
    n = 0
    for code, name, typ, system in RETAIL_CHART:
        if code not in existing:
            session.add(LedgerAccount(code=code, name=name, type=typ, is_system=system))
            n += 1
    await session.flush()
    return n


async def account_by_code(session: AsyncSession, code: str) -> LedgerAccount:
    cache: dict[str, LedgerAccount] = session.info.setdefault("_acct_cache", {})
    key = f"{require_tenant_id()}:{code}"
    acct = cache.get(key)
    if acct is not None:
        return acct
    acct = (
        await session.execute(select(LedgerAccount).where(LedgerAccount.code == code, LedgerAccount.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if acct is None:
        raise NotFound(f"Ledger account {code} does not exist")
    cache[key] = acct
    return acct


async def post_entry(
    session: AsyncSession,
    *,
    entry_date: date,
    memo: str | None,
    source_type: str,
    source_id: int | None,
    lines: Sequence[Line],
    department_key: str | None = None,
    created_by: int | None = None,
) -> tuple[JournalEntry, bool]:
    """Post a balanced entry. Returns (entry, created). `created` is False when the source was already posted."""
    if source_id is not None:
        existing = (
            await session.execute(
                select(JournalEntry).where(JournalEntry.source_type == source_type, JournalEntry.source_id == source_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    clean: list[Line] = []  # noqa
    for code, debit, credit, lmemo in lines:
        d, c = q(debit), q(credit)
        if d < 0 or c < 0:
            raise UnbalancedEntry("Negative amounts are not allowed in a journal line")
        if d > 0 and c > 0:
            raise UnbalancedEntry(f"Account {code}: a line is either a debit or a credit, not both")
        if d == 0 and c == 0:
            continue
        clean.append((code, d, c, lmemo))
    total_d = sum((ln[1] for ln in clean), ZERO)
    total_c = sum((ln[2] for ln in clean), ZERO)
    if not clean or total_d != total_c:
        raise UnbalancedEntry(f"Entry does not balance: debit {total_d} vs credit {total_c}")

    entry = JournalEntry(
        entry_no="JE-" + uuid.uuid4().hex[:16],  # replaced with the gapless id-based number below
        entry_date=entry_date,
        memo=memo,
        source_type=source_type,
        source_id=source_id,
        department_key=department_key,
        total_debit=total_d,
        total_credit=total_c,
        created_by=created_by,
    )
    session.add(entry)
    await session.flush()
    entry.entry_no = f"JE-{entry.id:08d}"
    for code, d, c, lmemo in clean:
        acct = await account_by_code(session, code)
        session.add(JournalLine(journal_entry_id=entry.id, account_id=acct.id, debit=d, credit=c, memo=lmemo))
    await session.flush()
    return entry, True


async def reverse_entry(
    session: AsyncSession, entry_id: int, *, reason: str = "", created_by: int | None = None
) -> JournalEntry:
    """Mirror entry (debits<->credits). Idempotent: reversing twice returns the first reversal."""
    orig = (await session.execute(select(JournalEntry).where(JournalEntry.id == entry_id).with_for_update())).scalar_one_or_none()
    if orig is None:
        raise NotFound("Journal entry not found")
    if orig.status == "REVERSED" and orig.reversed_by:
        return (await session.execute(select(JournalEntry).where(JournalEntry.id == orig.reversed_by))).scalar_one()
    rows = (
        await session.execute(
            select(JournalLine, LedgerAccount.code).join(LedgerAccount, LedgerAccount.id == JournalLine.account_id)
            .where(JournalLine.journal_entry_id == orig.id)
        )
    ).all()
    mirror: list[Line] = [(code, ln.credit, ln.debit, f"Reversal: {ln.memo or ''}".strip()) for ln, code in rows]
    rev, _ = await post_entry(
        session,
        entry_date=utcnow().date(),
        memo=f"Reversal of {orig.entry_no}" + (f": {reason}" if reason else ""),
        source_type="reversal",
        source_id=orig.id,
        lines=mirror,
        department_key=orig.department_key,
        created_by=created_by,
    )
    rev.reversal_of = orig.id
    orig.status = "REVERSED"
    orig.reversed_by = rev.id
    await session.flush()
    return rev


_DEBIT_NORMAL = {"ASSET", "EXPENSE"}


async def balances_by_code(
    session: AsyncSession, upto: date | None = None, since: date | None = None
) -> dict[str, Decimal]:
    """Signed-by-nature balance per account code (assets/expenses = debit-credit, others = credit-debit)."""
    stmt = (
        select(LedgerAccount.code, LedgerAccount.type, func.sum(JournalLine.debit), func.sum(JournalLine.credit))
        .join(JournalLine, JournalLine.account_id == LedgerAccount.id, isouter=True)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id, isouter=True)
        .group_by(LedgerAccount.code, LedgerAccount.type)
    )
    if upto:
        stmt = stmt.where((JournalEntry.entry_date <= upto) | (JournalEntry.id.is_(None)))
    if since:
        stmt = stmt.where((JournalEntry.entry_date >= since) | (JournalEntry.id.is_(None)))
    out: dict[str, Decimal] = {}
    for code, typ, d, c in (await session.execute(stmt)).all():
        d, c = D(d or 0), D(c or 0)
        out[code] = q(d - c) if typ in _DEBIT_NORMAL else q(c - d)
    return out


async def trial_balance(session: AsyncSession, upto: date | None = None) -> dict[str, Decimal]:
    """Total debits, total credits, and whether they match. Must always be equal."""
    stmt = select(func.coalesce(func.sum(JournalLine.debit), 0), func.coalesce(func.sum(JournalLine.credit), 0))
    if upto:
        stmt = stmt.join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(JournalEntry.entry_date <= upto)
    d, c = (await session.execute(stmt)).one()
    return {"debit": q(D(d)), "credit": q(D(c)), "difference": q(D(d) - D(c))}
