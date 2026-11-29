"""The ONLY module allowed to quantize money (CLAUDE.md section 3).

Everything is Decimal with ROUND_HALF_UP at 4 dp, matching DECIMAL(19,4).
Floats are rejected on purpose: a float that sneaks in here would silently
reintroduce the drift the legacy PHP code hid behind +0.005 tolerances (A1).
"""
from collections.abc import Iterable
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, localcontext

Number = Decimal | int | str

ZERO = Decimal("0")
Q4 = Decimal("0.0001")
Q6 = Decimal("0.000001")


def D(value: Number) -> Decimal:
    if isinstance(value, float):
        raise TypeError("float is not allowed for money/quantity; pass str or Decimal")
    if isinstance(value, bool):
        raise TypeError("bool is not a number")
    return value if isinstance(value, Decimal) else Decimal(value)


def q(value: Number) -> Decimal:
    """Quantize to 4 dp, ROUND_HALF_UP."""
    with localcontext() as ctx:
        ctx.prec = 38
        return D(value).quantize(Q4, rounding=ROUND_HALF_UP)


def q6(value: Number) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        return D(value).quantize(Q6, rounding=ROUND_HALF_UP)


def mul(a: Number, b: Number) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        return q(D(a) * D(b))


def div(a: Number, b: Number) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        return q(D(a) / D(b))


def inclusive_tax(gross: Number, rate_pct: Number) -> Decimal:
    """Tax contained in a tax-inclusive amount: gross - gross/(1+rate). Same formula as legacy."""
    with localcontext() as ctx:
        ctx.prec = 38
        g, r = D(gross), D(rate_pct)
        return q(g - g / (1 + r / 100))


def exclusive_tax(net: Number, rate_pct: Number) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        return q(D(net) * D(rate_pct) / 100)


def allocate(total: Number, weights: Iterable[Number]) -> list[Decimal]:
    """Split `total` pro-rata over `weights` with largest-remainder so the parts sum EXACTLY.

    Used for order-level discounts so line taxes/totals add up with no stray 0.0001.
    """
    ws = [D(w) for w in weights]
    total_q = q(total)
    if not ws:
        return []
    wsum = sum(ws, ZERO)
    if wsum == 0:
        out = [ZERO] * len(ws)
        out[0] = total_q
        return out
    with localcontext() as ctx:
        ctx.prec = 38
        raw = [total_q * w / wsum for w in ws]
    floors = [r.quantize(Q4, rounding=ROUND_DOWN) for r in raw]
    leftover = int(((total_q - sum(floors, ZERO)) / Q4).to_integral_value())
    order = sorted(range(len(ws)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order[: max(leftover, 0)]:
        floors[i] += Q4
    return floors
