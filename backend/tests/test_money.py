import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.core import money

VECTORS = json.loads((Path(__file__).parents[2] / "shared" / "money-vectors.json").read_text())


@pytest.mark.parametrize("raw,expected", VECTORS["q"])
def test_q(raw: str, expected: str) -> None:
    assert str(money.q(raw)) == expected


@pytest.mark.parametrize("a,b,expected", VECTORS["mul"])
def test_mul(a: str, b: str, expected: str) -> None:
    assert str(money.mul(a, b)) == expected


@pytest.mark.parametrize("gross,rate,expected", VECTORS["inclusive_tax"])
def test_inclusive_tax(gross: str, rate: str, expected: str) -> None:
    assert str(money.inclusive_tax(gross, rate)) == expected


@pytest.mark.parametrize("net,rate,expected", VECTORS["exclusive_tax"])
def test_exclusive_tax(net: str, rate: str, expected: str) -> None:
    assert str(money.exclusive_tax(net, rate)) == expected


@pytest.mark.parametrize("total,weights,expected", VECTORS["allocate"])
def test_allocate_vectors(total: str, weights: list[str], expected: list[str]) -> None:
    assert [str(x) for x in money.allocate(total, weights)] == expected


def test_allocate_always_sums_exactly() -> None:
    for total in ("0.01", "7", "99.9999", "1000.0001"):
        for ws in (["1", "1", "1"], ["3", "5", "7", "11"], ["0.01", "100"]):
            parts = money.allocate(total, ws)
            assert sum(parts, Decimal(0)) == money.q(total)


def test_floats_are_rejected() -> None:
    with pytest.raises(TypeError):
        money.q(1.1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        money.mul(Decimal("1"), 2.5)  # type: ignore[arg-type]


def test_half_up_not_bankers() -> None:
    # Python's default quantize is ROUND_HALF_EVEN; money must be HALF_UP (0.00005 -> 0.0001, and 0.00015 -> 0.0002)
    assert money.q("0.00005") == Decimal("0.0001")
    assert money.q("0.00015") == Decimal("0.0002")
