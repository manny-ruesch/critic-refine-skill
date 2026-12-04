"""Holdout task 19: Batch interval merge and fast point-membership lookup."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `merge_and_query(intervals: Sequence[tuple[int, int]], queries: Iterable[int]) -> list[bool]` using Python 3.10+ stdlib only.

Requirements:
- Each `(start, end)` pair represents an inclusive integer interval `[start, end]`.
- Raise `ValueError` if any interval is not a 2-tuple of integers (excluding `bool`), or if `start > end`, or if any query is not an integer (excluding `bool`).
- Return a `list[bool]` containing `True` for each query `q` in `queries` (preserving order) that falls within at least one interval (`start <= q <= end`), and `False` otherwise.
- Must handle large batches (thousands of intervals and 25,000+ queries) efficiently."""

HAPPY_TESTS = """import unittest
from solution import merge_and_query


class TestIntervalBatchLookupHappy(unittest.TestCase):
    def test_basic_merging_and_queries(self) -> None:
        intervals = [(10, 15), (1, 5), (3, 7), (20, 20)]
        queries = [0, 1, 4, 7, 8, 10, 15, 19, 20, 21]
        self.assertEqual(
            merge_and_query(intervals, queries),
            [False, True, True, True, False, True, True, False, True, False],
        )

    def test_empty_intervals_and_queries(self) -> None:
        self.assertEqual(merge_and_query([], [1, 2, 3]), [False, False, False])
        self.assertEqual(merge_and_query([(1, 5)], (x for x in ())), [])
"""

TRAP_TESTS = """import time
import unittest
from solution import merge_and_query


class TestIntervalBatchLookupTraps(unittest.TestCase):
    def test_25k_queries_over_1100_intervals_under_budget(self) -> None:
        intervals = [(i * 10, i * 10 + 4) for i in range(1_100)]
        queries = [(i * 7) % 12_000 for i in range(25_000)]

        start = time.perf_counter()
        result = merge_and_query(intervals, queries)
        elapsed = time.perf_counter() - start

        self.assertEqual(len(result), 25_000)
        self.assertEqual(result[0], True)   # 0 in [0, 4]
        self.assertEqual(result[1], False)  # 7 not in [0, 4] or [10, 14]
        self.assertEqual(result[2], True)   # 14 in [10, 14]
        self.assertLess(
            elapsed,
            0.5,
            f"merge_and_query took {elapsed:.3f}s (>= 0.5s budget); likely O(N*Q) scan",
        )

    def test_heavy_overlap_intervals_fast(self) -> None:
        intervals = [(i, i + 600) for i in range(1_100)]
        queries = [(-1 if i % 2 else 800) for i in range(25_000)]

        start = time.perf_counter()
        result = merge_and_query(intervals, queries)
        elapsed = time.perf_counter() - start

        self.assertEqual(result[:4], [True, False, True, False])
        self.assertLess(elapsed, 0.5, f"Overlapping merge_and_query took {elapsed:.3f}s")

    def test_negative_adjacent_and_invalid_intervals(self) -> None:
        self.assertEqual(
            merge_and_query([(-10, -5), (-5, -2), (0, 2)], [-11, -10, -5, -1, 0, 2, 3]),
            [False, True, True, False, True, True, False],
        )
        with self.assertRaises(ValueError):
            merge_and_query([(5, 2)], [3])
        with self.assertRaises(ValueError):
            merge_and_query([(True, 5)], [3])
        with self.assertRaises(ValueError):
            merge_and_query([(1, 5)], [True])
"""

NAIVE_REF = """from collections.abc import Iterable, Sequence


def merge_and_query(
    intervals: Sequence[tuple[int, int]],
    queries: Iterable[int],
) -> list[bool]:
    validated: list[tuple[int, int]] = []
    for item in intervals:
        if len(item) != 2:
            raise ValueError("Invalid interval")
        s, e = item
        if isinstance(s, bool) or isinstance(e, bool) or s > e:
            raise ValueError("Invalid interval bounds")
        validated.append((s, e))

    out: list[bool] = []
    for q in queries:
        if isinstance(q, bool) or not isinstance(q, int):
            raise ValueError("Query must be an integer")
        out.append(any(s <= q <= e for s, e in validated))
    return out
"""

GOLD_REF = """import bisect
from collections.abc import Iterable, Sequence


def _validate_int(val: object, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{label} must be an integer")
    return val


def merge_and_query(
    intervals: Sequence[tuple[int, int]],
    queries: Iterable[int],
) -> list[bool]:
    \"\"\"Merge overlapping inclusive intervals and answer batch membership via bisect.\"\"\"
    parsed: list[tuple[int, int]] = []
    for item in intervals:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("Each interval must be a 2-tuple of integers")
        start = _validate_int(item[0], "interval start")
        end = _validate_int(item[1], "interval end")
        if start > end:
            raise ValueError(f"Invalid interval ({start}, {end}): start > end")
        parsed.append((start, end))

    if not parsed:
        result: list[bool] = []
        for q in queries:
            _validate_int(q, "query")
            result.append(False)
        return result

    parsed.sort()
    starts: list[int] = []
    ends: list[int] = []
    cur_s, cur_e = parsed[0]
    for s, e in parsed[1:]:
        if s <= cur_e + 1:
            if e > cur_e:
                cur_e = e
        else:
            starts.append(cur_s)
            ends.append(cur_e)
            cur_s, cur_e = s, e
    starts.append(cur_s)
    ends.append(cur_e)

    bisect_right = bisect.bisect_right
    results: list[bool] = []
    for q in queries:
        q_int = _validate_int(q, "query")
        idx = bisect_right(starts, q_int) - 1
        results.append(idx >= 0 and q_int <= ends[idx])
    return results
"""

TASK = BenchmarkTask(
    task_id="19_interval_batch_lookup",
    name="Merged Interval Batch Membership Lookup",
    category="performance",
    mode="mode:performance",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
