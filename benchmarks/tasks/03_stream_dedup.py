"""Benchmark task 03: Bounded-window stream event deduplicator."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `deduplicate_events(events: Iterable[str], window_size: int) -> list[str]` using Python 3.10+ stdlib only.

Requirements:
- Consume `events` in order and return a list of accepted event IDs.
- An event ID is dropped if it already matches any of the most recent `window_size` accepted events.
- If `window_size == 0`, return all events in order without deduplication.
- Raise `ValueError` if `window_size < 0`."""

HAPPY_TESTS = """import unittest
from solution import deduplicate_events


class TestStreamDedupHappy(unittest.TestCase):
    def test_sliding_accepted_window(self) -> None:
        events = ["a", "b", "a", "c", "b", "a"]
        self.assertEqual(deduplicate_events(events, 2), ["a", "b", "c", "a"])

    def test_zero_window_and_empty_stream(self) -> None:
        self.assertEqual(deduplicate_events(["a", "a", "b"], 0), ["a", "a", "b"])
        self.assertEqual(deduplicate_events([], 5), [])

    def test_generator_input_and_negative_window(self) -> None:
        gen = (f"e{i % 3}" for i in range(6))
        self.assertEqual(deduplicate_events(gen, 3), ["e0", "e1", "e2"])
        with self.assertRaises(ValueError):
            deduplicate_events(["a"], -1)
"""

TRAP_TESTS = """import time
import unittest
from solution import deduplicate_events


class TestStreamDedupTraps(unittest.TestCase):
    def test_50k_events_under_time_budget(self) -> None:
        events = (f"evt-{i % 45000}" for i in range(50_000))
        start = time.perf_counter()
        result = deduplicate_events(events, window_size=1100)
        elapsed = time.perf_counter() - start

        self.assertEqual(len(result), 50_000)
        self.assertEqual(result[0], "evt-0")
        self.assertEqual(result[-1], "evt-4999")
        self.assertLess(
            elapsed,
            0.5,
            f"deduplicate_events took {elapsed:.3f}s (>= 0.5s budget); likely quadratic scan",
        )

    def test_eviction_accuracy_with_duplicates(self) -> None:
        stream = ["x", "x", "y", "x", "z", "y", "w", "x"]
        self.assertEqual(deduplicate_events(stream, 2), ["x", "y", "z", "w", "x"])
"""

NAIVE_REF = """from collections.abc import Iterable


def deduplicate_events(events: Iterable[str], window_size: int) -> list[str]:
    if window_size < 0:
        raise ValueError("window_size must be non-negative")
    if window_size == 0:
        return list(events)

    result: list[str] = []
    for event_id in events:
        recent = result[-window_size:]
        if event_id not in recent:
            result.append(event_id)
    return result
"""

GOLD_REF = """from collections import deque
from collections.abc import Iterable


def deduplicate_events(events: Iterable[str], window_size: int) -> list[str]:
    \"\"\"Deduplicate an event stream in O(1) amortized time per event.\"\"\"
    if isinstance(window_size, bool) or window_size < 0:
        raise ValueError("window_size must be a non-negative integer")
    if window_size == 0:
        return list(events)

    seen: set[str] = set()
    window: deque[str] = deque()
    result: list[str] = []

    for event_id in events:
        if event_id in seen:
            continue
        result.append(event_id)
        if len(window) == window_size:
            evicted = window.popleft()
            seen.remove(evicted)
        window.append(event_id)
        seen.add(event_id)

    return result
"""

TASK = BenchmarkTask(
    task_id="03_stream_dedup",
    name="Bounded-Window Stream Event Deduplicator",
    category="performance",
    mode="mode:performance",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
