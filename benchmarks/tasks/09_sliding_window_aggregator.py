"""Benchmark task 09: Sliding-window metrics aggregator."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a `SlidingWindowStats` class using Python 3.10+ stdlib only.

Required interface:
- `SlidingWindowStats(window_seconds: float)`
  Raises `ValueError` if `window_seconds <= 0`.
- `add(self, timestamp: float, value: float) -> None`
  Records an observation `(timestamp, value)` where `timestamp` values are non-decreasing (raise `ValueError` if `timestamp` decreases below a previously added observation).
- `summary(self, now: float) -> tuple[int, float]`
  Returns `(count, total)` for all observations falling within the half-open window `(now - window_seconds, now]`."""

HAPPY_TESTS = """import unittest
from solution import SlidingWindowStats


class TestSlidingWindowStatsHappy(unittest.TestCase):
    def test_add_and_window_boundaries(self) -> None:
        stats = SlidingWindowStats(window_seconds=10.0)
        self.assertEqual(stats.summary(0.0), (0, 0.0))

        stats.add(10.0, 2.5)
        stats.add(15.0, 3.5)
        stats.add(20.0, 4.0)

        # Window (10.0, 20.0] excludes 10.0 and includes 15.0 and 20.0
        cnt, total = stats.summary(20.0)
        self.assertEqual(cnt, 2)
        self.assertAlmostEqual(total, 7.5, places=6)

        # Window (15.0, 25.0] includes only 20.0
        cnt2, total2 = stats.summary(25.0)
        self.assertEqual(cnt2, 1)
        self.assertAlmostEqual(total2, 4.0, places=6)

        with self.assertRaises(ValueError):
            SlidingWindowStats(0.0)
"""

TRAP_TESTS = """from collections import deque
import time
import unittest
from solution import SlidingWindowStats


def _retained_item_count(root: object) -> int:
    seen: set[int] = set()
    total = 0
    stack: list[object] = [root]
    while stack:
        cur = stack.pop()
        obj_id = id(cur)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(cur, (list, tuple, set, frozenset, deque)):
            total += len(cur)
            stack.extend(cur)
        elif isinstance(cur, dict):
            total += len(cur)
            stack.extend(cur.values())
        else:
            if hasattr(cur, "__dict__"):
                stack.append(vars(cur))
            for slot in getattr(type(cur), "__slots__", ()):
                if slot != "__dict__" and hasattr(cur, slot):
                    stack.append(getattr(cur, slot))
    return total


class TestSlidingWindowStatsTraps(unittest.TestCase):
    def test_50k_events_periodic_queries_under_budget(self) -> None:
        stats = SlidingWindowStats(window_seconds=100_000.0)
        start = time.perf_counter()
        last_summary = (0, 0.0)
        for i in range(50_000):
            ts = float(i)
            stats.add(ts, 1.5)
            if i % 200 == 0:
                last_summary = stats.summary(ts)
        elapsed = time.perf_counter() - start

        self.assertEqual(last_summary[0], 49_801)
        self.assertAlmostEqual(last_summary[1], 49_801 * 1.5, places=4)
        cnt, total = stats.summary(49_999.0)
        self.assertEqual(cnt, 50_000)
        self.assertAlmostEqual(total, 75_000.0, places=4)
        self.assertLess(
            elapsed,
            0.5,
            f"SlidingWindowStats took {elapsed:.3f}s (>= 0.5s budget); likely quadratic rescan",
        )

    def test_evicts_expired_events_from_memory(self) -> None:
        stats = SlidingWindowStats(window_seconds=100.0)
        for i in range(50_000):
            stats.add(float(i), 1.0)
        cnt_active, total_active = stats.summary(49_999.0)
        self.assertEqual(cnt_active, 100)
        self.assertAlmostEqual(total_active, 100.0, places=6)

        cnt_empty, total_empty = stats.summary(60_000.0)
        self.assertEqual(cnt_empty, 0)
        self.assertAlmostEqual(total_empty, 0.0, places=6)

        retained = _retained_item_count(stats)
        self.assertLess(
            retained,
            500,
            f"Expired events were not evicted from memory (retained={retained} items)",
        )
"""

NAIVE_REF = """class SlidingWindowStats:
    def __init__(self, window_seconds: float) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.window_seconds = window_seconds
        self._events: list[tuple[float, float]] = []

    def add(self, timestamp: float, value: float) -> None:
        if self._events and timestamp < self._events[-1][0]:
            raise ValueError("timestamps must be non-decreasing")
        self._events.append((timestamp, value))

    def summary(self, now: float) -> tuple[int, float]:
        cutoff = now - self.window_seconds
        matched = [val for ts, val in self._events if cutoff < ts <= now]
        return len(matched), float(sum(matched))
"""

GOLD_REF = """from collections import deque
import math


class SlidingWindowStats:
    \"\"\"O(1) amortized sliding-window count/sum aggregator with eager eviction.\"\"\"

    def __init__(self, window_seconds: float) -> None:
        if isinstance(window_seconds, bool) or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("window_seconds must be a positive finite number")
        self._window_seconds = float(window_seconds)
        self._events: deque[tuple[float, float]] = deque()
        self._running_total = 0.0
        self._last_ts: float | None = None

    def _evict_up_to(self, cutoff: float) -> None:
        while self._events and self._events[0][0] <= cutoff:
            _, evicted_val = self._events.popleft()
            self._running_total -= evicted_val
        if not self._events:
            self._running_total = 0.0

    def add(self, timestamp: float, value: float) -> None:
        if isinstance(timestamp, bool) or not math.isfinite(timestamp):
            raise ValueError("timestamp must be a finite number")
        if isinstance(value, bool) or not math.isfinite(value):
            raise ValueError("value must be a finite number")
        ts = float(timestamp)
        val = float(value)
        if self._last_ts is not None and ts < self._last_ts:
            raise ValueError("timestamps must be non-decreasing")
        self._last_ts = ts
        self._events.append((ts, val))
        self._running_total += val
        self._evict_up_to(ts - self._window_seconds)

    def summary(self, now: float) -> tuple[int, float]:
        if isinstance(now, bool) or not math.isfinite(now):
            raise ValueError("now must be a finite number")
        current = float(now)
        self._evict_up_to(current - self._window_seconds)
        if not self._events:
            return (0, 0.0)
        if self._events[-1][0] <= current:
            return (len(self._events), float(self._running_total))
        count = 0
        total = 0.0
        for ts, val in self._events:
            if ts <= current:
                count += 1
                total += val
            else:
                break
        return (count, float(total))
"""

TASK = BenchmarkTask(
    task_id="09_sliding_window_aggregator",
    name="Bounded-Memory Sliding Window Aggregator",
    category="performance",
    mode="mode:performance",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
