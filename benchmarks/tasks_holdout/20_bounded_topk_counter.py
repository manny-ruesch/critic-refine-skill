"""Holdout task 20: Streaming bounded top-K counter with deterministic ties."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a `TopKCounter` class using Python 3.10+ stdlib only.

Required interface:
- `TopKCounter(k: int)`
  Raises `ValueError` if `k <= 0` or `k` is a `bool` / non-integer.
- `add(self, key: str, count: int = 1) -> None`
  Increments `key`'s count by `count`. Raises `ValueError` if `not isinstance(key, str)` or if `count <= 0` or `count` is a `bool` / non-integer.
- `top(self) -> list[tuple[str, int]]`
  Returns up to `k` `(key, count)` pairs sorted by `count` descending, breaking ties by ascending lexicographical `key`.
- `count(self, key: str) -> int`
  Returns the current count for `key` (or `0` if unseen)."""

HAPPY_TESTS = """import unittest
from solution import TopKCounter


class TestTopKCounterHappy(unittest.TestCase):
    def test_add_top_and_count(self) -> None:
        counter = TopKCounter(k=2)
        self.assertEqual(counter.top(), [])
        self.assertEqual(counter.count("missing"), 0)

        counter.add("apple", 3)
        counter.add("banana", 5)
        counter.add("apple", 4)
        counter.add("cherry", 1)

        self.assertEqual(counter.count("apple"), 7)
        self.assertEqual(counter.top(), [("apple", 7), ("banana", 5)])
"""

TRAP_TESTS = """import time
import unittest
from solution import TopKCounter


class TestTopKCounterTraps(unittest.TestCase):
    def test_deterministic_tie_breaking_across_cutoff(self) -> None:
        counter = TopKCounter(k=3)
        for name in ("zeta", "alpha", "mu", "beta", "gamma"):
            counter.add(name, 5)
        self.assertEqual(
            counter.top(),
            [("alpha", 5), ("beta", 5), ("gamma", 5)],
        )
        counter.add("zeta", 1)
        self.assertEqual(
            counter.top(),
            [("zeta", 6), ("alpha", 5), ("beta", 5)],
        )

    def test_streaming_updates_and_queries_under_budget(self) -> None:
        counter = TopKCounter(k=20)
        start = time.perf_counter()
        for i in range(3_200):
            counter.add(f"key_{i % 2_000:04d}", (i % 5) + 1)
            if i % 10 == 0:
                _ = counter.top()
        elapsed = time.perf_counter() - start

        top20 = counter.top()
        self.assertEqual(len(top20), 20)
        self.assertGreaterEqual(top20[0][1], 5)
        self.assertLess(
            elapsed,
            0.5,
            f"TopKCounter took {elapsed:.3f}s (>= 0.5s budget); likely repeated full sort",
        )

    def test_invalid_inputs_raise_value_error(self) -> None:
        for bad_k in (0, -3, True):
            with self.assertRaises(ValueError):
                TopKCounter(bad_k)
        c = TopKCounter(2)
        for bad_count in (0, -1, True):
            with self.assertRaises(ValueError):
                c.add("x", bad_count)
"""

NAIVE_REF = """class TopKCounter:
    def __init__(self, k: int) -> None:
        if isinstance(k, bool) or k <= 0:
            raise ValueError("k must be positive")
        self._k = k
        self._counts: dict[str, int] = {}
        self._cached_top: list[tuple[str, int]] = []

    def add(self, key: str, count: int = 1) -> None:
        if not isinstance(key, str) or isinstance(count, bool) or count <= 0:
            raise ValueError("Invalid key or count")
        self._counts[key] = self._counts.get(key, 0) + count
        self._cached_top = sorted(
            self._counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[: self._k]

    def top(self) -> list[tuple[str, int]]:
        return list(self._cached_top)

    def count(self, key: str) -> int:
        return self._counts.get(key, 0)
"""

GOLD_REF = """from __future__ import annotations

import heapq


class _DescKey:
    __slots__ = ("val",)

    def __init__(self, val: str) -> None:
        self.val = val

    def __lt__(self, other: _DescKey) -> bool:
        return self.val > other.val

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _DescKey) and self.val == other.val


class TopKCounter:
    \"\"\"O(log k) amortized streaming top-K counter with deterministic tie-breaking.\"\"\"

    def __init__(self, k: int) -> None:
        if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
            raise ValueError("k must be a positive integer")
        self._k = k
        self._counts: dict[str, int] = {}
        self._top_keys: set[str] = set()
        self._heap: list[tuple[int, _DescKey, str]] = []
        self._cache: list[tuple[str, int]] | None = None

    def _prune_heap(self) -> None:
        while self._heap:
            cnt, _, key = self._heap[0]
            if key not in self._top_keys or self._counts[key] != cnt:
                heapq.heappop(self._heap)
            else:
                break

    def _rebuild_heap(self) -> None:
        self._heap = [
            (self._counts[k], _DescKey(k), k) for k in self._top_keys
        ]
        heapq.heapify(self._heap)

    def add(self, key: str, count: int = 1) -> None:
        if not isinstance(key, str):
            raise ValueError("key must be a string")
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError("count must be a positive integer")

        new_count = self._counts.get(key, 0) + count
        self._counts[key] = new_count
        self._cache = None

        if key in self._top_keys:
            heapq.heappush(self._heap, (new_count, _DescKey(key), key))
            if len(self._heap) > 4 * self._k:
                self._rebuild_heap()
            return

        if len(self._top_keys) < self._k:
            self._top_keys.add(key)
            heapq.heappush(self._heap, (new_count, _DescKey(key), key))
            return

        self._prune_heap()
        worst_count, worst_desc, worst_key = self._heap[0]
        cand_desc = _DescKey(key)
        if (new_count, cand_desc) > (worst_count, worst_desc):
            heapq.heappop(self._heap)
            self._top_keys.remove(worst_key)
            self._top_keys.add(key)
            heapq.heappush(self._heap, (new_count, cand_desc, key))
            if len(self._heap) > 4 * self._k:
                self._rebuild_heap()

    def top(self) -> list[tuple[str, int]]:
        if self._cache is None:
            self._cache = sorted(
                ((k, self._counts[k]) for k in self._top_keys),
                key=lambda item: (-item[1], item[0]),
            )
        return list(self._cache)

    def count(self, key: str) -> int:
        return self._counts.get(key, 0)
"""

TASK = BenchmarkTask(
    task_id="20_bounded_topk_counter",
    name="Streaming Bounded Top-K Counter",
    category="performance",
    mode="mode:performance",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
