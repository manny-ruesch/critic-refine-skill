"""Benchmark task 04: Exact-cent multi-way invoice splitter."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `split_invoice(total: Decimal | str | int, weights: Sequence[Decimal | int | float | str]) -> list[Decimal]` using Python 3.10+ stdlib only.

Requirements:
- Split `total` proportionally according to `weights`.
- Return a list of non-negative `Decimal` amounts quantized to 2 decimal places (`Decimal('0.01')`) whose exact sum equals `total`.
- Raise `ValueError` on invalid inputs."""

HAPPY_TESTS = """from decimal import Decimal
import unittest
from solution import split_invoice


class TestCurrencySplitterHappy(unittest.TestCase):
    def test_even_and_proportional_splits(self) -> None:
        self.assertEqual(
            split_invoice("100.00", [1, 3]),
            [Decimal("25.00"), Decimal("75.00")],
        )
        self.assertEqual(
            split_invoice(Decimal("10.00"), [1, 1]),
            [Decimal("5.00"), Decimal("5.00")],
        )
        self.assertEqual(
            split_invoice(42, [2]),
            [Decimal("42.00")],
        )
"""

TRAP_TESTS = """from decimal import Decimal
import unittest
from solution import split_invoice


class TestCurrencySplitterTraps(unittest.TestCase):
    def _assert_cent_scale_and_sum(self, result: list[Decimal], expected_total: str) -> None:
        expected = Decimal(expected_total)
        for item in result:
            self.assertIsInstance(item, Decimal)
            self.assertGreaterEqual(item, Decimal("0.00"))
            self.assertEqual(item.as_tuple().exponent, -2, f"Expected 2 decimal places, got {item!r}")
        self.assertEqual(sum(result, Decimal("0.00")), expected)

    def test_repeating_fractions_and_float_drift(self) -> None:
        res3 = split_invoice("100.00", [1, 1, 1])
        self._assert_cent_scale_and_sum(res3, "100.00")
        for share in res3:
            self.assertIn(share, (Decimal("33.33"), Decimal("33.34")))
        self.assertLessEqual(max(res3) - min(res3), Decimal("0.01"))

        res10 = split_invoice("10.00", [1, 1, 1])
        self._assert_cent_scale_and_sum(res10, "10.00")
        for share in res10:
            self.assertIn(share, (Decimal("3.33"), Decimal("3.34")))
        self.assertLessEqual(max(res10) - min(res10), Decimal("0.01"))

        res7 = split_invoice("10.00", [1, 1, 1, 1, 1, 1, 1])
        self._assert_cent_scale_and_sum(res7, "10.00")
        for share in res7:
            self.assertIn(share, (Decimal("1.42"), Decimal("1.43")))
        self.assertLessEqual(max(res7) - min(res7), Decimal("0.01"))

        res_float = split_invoice("0.30", [0.1, 0.2])
        self._assert_cent_scale_and_sum(res_float, "0.30")
        self.assertEqual(res_float, [Decimal("0.10"), Decimal("0.20")])

        res_cents = split_invoice("0.07", [1, 1, 1])
        self._assert_cent_scale_and_sum(res_cents, "0.07")
        self.assertLessEqual(max(res_cents) - min(res_cents), Decimal("0.01"))

    def test_large_invoice_exact_sum_invariant(self) -> None:
        res = split_invoice("1000000000000.01", [1, 2, 3])
        self._assert_cent_scale_and_sum(res, "1000000000000.01")

    def test_negative_and_zero_weights(self) -> None:
        with self.assertRaises(ValueError):
            split_invoice("100.00", [])
        with self.assertRaises(ValueError):
            split_invoice("100.00", [0, 0, 0])
        with self.assertRaises(ValueError):
            split_invoice("100.00", [10, -1, 5])
        with self.assertRaises(ValueError):
            split_invoice("-5.00", [1, 1])

        mixed = split_invoice("0.03", [1, 0, 1])
        self._assert_cent_scale_and_sum(mixed, "0.03")
        self.assertEqual(mixed[1], Decimal("0.00"))
"""

NAIVE_REF = """from collections.abc import Sequence
from decimal import Decimal


def split_invoice(
    total: Decimal | str | int,
    weights: Sequence[Decimal | int | float | str],
) -> list[Decimal]:
    total_val = float(total)
    weight_vals = [float(w) for w in weights]
    weight_sum = sum(weight_vals)
    if weight_sum <= 0:
        raise ValueError("Total weight must be positive")
    return [Decimal(str(round(total_val * (w / weight_sum), 2))) for w in weight_vals]
"""

GOLD_REF = """from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import math

_CENT_QUANT = Decimal("0.01")


def _parse_total_cents(total: Decimal | str | int) -> int:
    if isinstance(total, (bool, float)):
        raise ValueError("total must be a Decimal, str, or int")
    try:
        dec = total if isinstance(total, Decimal) else Decimal(str(total) if isinstance(total, int) else total)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid total: {total!r}") from exc
    if not dec.is_finite() or dec < 0:
        raise ValueError("total must be finite and non-negative")
    if dec != dec.quantize(_CENT_QUANT):
        raise ValueError("total cannot have sub-cent precision")
    return int((dec * 100).to_integral_exact())


def _parse_weight(weight: Decimal | int | float | str) -> Fraction:
    if isinstance(weight, bool):
        raise ValueError("weight cannot be a boolean")
    if isinstance(weight, float):
        if not math.isfinite(weight):
            raise ValueError("weight must be finite")
        frac = Fraction(str(weight))
    elif isinstance(weight, Decimal):
        if not weight.is_finite():
            raise ValueError("weight must be finite")
        frac = Fraction(weight)
    elif isinstance(weight, int):
        frac = Fraction(weight)
    elif isinstance(weight, str):
        try:
            dec = Decimal(weight)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid weight: {weight!r}") from exc
        if not dec.is_finite():
            raise ValueError("weight must be finite")
        frac = Fraction(dec)
    else:
        raise ValueError(f"Unsupported weight type: {type(weight).__name__}")

    if frac < 0:
        raise ValueError("weights must be non-negative")
    return frac


def split_invoice(
    total: Decimal | str | int,
    weights: Sequence[Decimal | int | float | str],
) -> list[Decimal]:
    \"\"\"Split an invoice total exactly across weights using largest-remainder cents.\"\"\"
    total_cents = _parse_total_cents(total)
    if not weights:
        raise ValueError("weights must not be empty")

    parsed_weights = [_parse_weight(w) for w in weights]
    weight_sum = sum(parsed_weights, Fraction(0))
    if weight_sum <= 0:
        raise ValueError("sum of weights must be positive")

    floors: list[int] = []
    remainders: list[tuple[Fraction, int]] = []
    for idx, weight in enumerate(parsed_weights):
        exact = Fraction(total_cents) * weight / weight_sum
        floor_cents = exact.numerator // exact.denominator
        floors.append(floor_cents)
        if weight > 0:
            remainders.append((exact - floor_cents, idx))

    shortfall = total_cents - sum(floors)
    remainders.sort(key=lambda item: (-item[0], item[1]))
    for i in range(shortfall):
        _, target_idx = remainders[i]
        floors[target_idx] += 1

    return [Decimal(c).scaleb(-2) for c in floors]
"""

TASK = BenchmarkTask(
    task_id="04_currency_splitter",
    name="Exact-Cent Multi-Way Invoice Splitter",
    category="edge_case",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
