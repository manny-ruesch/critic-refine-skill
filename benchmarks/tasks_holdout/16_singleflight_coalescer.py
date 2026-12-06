"""Holdout task 16: Concurrent single-flight key call coalescer."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `SingleFlight` call coalescer class using Python 3.10+ stdlib only.

Required interface:
- `SingleFlight()`
- `do(self, key: Hashable, fn: Callable[[], T]) -> T`
  Coalesces concurrent calls sharing the same `key`:
  - While an execution for `key` is already in flight, concurrent callers with the same `key` wait for that in-flight execution and receive its return value (or re-raise its raised exception).
  - Once an execution completes (whether returning or raising), `key` is removed from active flights so subsequent `do(key, fn)` calls execute `fn` again.
  - Different keys must execute concurrently without blocking each other.
  - Raises `ValueError` if `fn` is not callable."""

HAPPY_TESTS = """import unittest
from solution import SingleFlight


class TestSingleFlightHappy(unittest.TestCase):
    def test_sequential_executions_do_not_cache(self) -> None:
        sf = SingleFlight()
        calls = 0

        def load() -> int:
            nonlocal calls
            calls += 1
            return calls * 10

        self.assertEqual(sf.do("k1", load), 10)
        self.assertEqual(sf.do("k1", load), 20)
        self.assertEqual(calls, 2)
"""

TRAP_TESTS = """import threading
import time
import unittest
from solution import SingleFlight


class TestSingleFlightTraps(unittest.TestCase):
    def test_concurrent_same_key_runs_loader_once(self) -> None:
        sf = SingleFlight()
        num_threads = 10
        barrier = threading.Barrier(num_threads, timeout=2.0)
        count = 0
        count_lock = threading.Lock()
        results: list[str] = []
        res_lock = threading.Lock()

        def loader() -> str:
            nonlocal count
            with count_lock:
                count += 1
            time.sleep(0.08)
            return "shared-value"

        def worker() -> None:
            barrier.wait()
            val = sf.do("hot-key", loader)
            with res_lock:
                results.append(val)

        threads = [threading.Thread(target=worker) for _ in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive(), "Worker deadlocked")

        self.assertEqual(count, 1)
        self.assertEqual(results, ["shared-value"] * num_threads)
        # Subsequent call runs fresh after completion
        self.assertEqual(sf.do("hot-key", loader), "shared-value")
        self.assertEqual(count, 2)

    def test_exception_propagates_to_all_waiters_and_cleans_up(self) -> None:
        sf = SingleFlight()
        num_threads = 6
        entered = threading.Event()
        release = threading.Event()
        calls = 0
        calls_lock = threading.Lock()
        seen_errors: list[str] = []
        err_lock = threading.Lock()

        def failing_loader() -> str:
            nonlocal calls
            with calls_lock:
                calls += 1
            entered.set()
            release.wait(timeout=2.0)
            raise RuntimeError("upstream failure")

        def leader_or_waiter() -> None:
            try:
                sf.do("err-key", failing_loader)
            except RuntimeError as exc:
                with err_lock:
                    seen_errors.append(str(exc))

        threads = [threading.Thread(target=leader_or_waiter) for _ in range(num_threads)]
        threads[0].start()
        self.assertTrue(entered.wait(timeout=2.0))
        for t in threads[1:]:
            t.start()
        time.sleep(0.05)
        release.set()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive(), "Waiter deadlocked after exception")

        self.assertEqual(calls, 1)
        self.assertEqual(seen_errors, ["upstream failure"] * num_threads)
        self.assertEqual(sf.do("err-key", lambda: "recovered"), "recovered")

    def test_different_keys_do_not_block_each_other(self) -> None:
        sf = SingleFlight()
        k1_entered = threading.Event()
        k2_finished = threading.Event()
        out: list[str] = []

        def slow_k1() -> str:
            k1_entered.set()
            if not k2_finished.wait(timeout=1.0):
                raise TimeoutError("Blocked by global lock across different keys")
            return "k1-done"

        def fast_k2() -> str:
            k2_finished.set()
            return "k2-done"

        t1 = threading.Thread(target=lambda: out.append(sf.do("k1", slow_k1)))
        t1.start()
        self.assertTrue(k1_entered.wait(timeout=1.0))

        self.assertEqual(sf.do("k2", fast_k2), "k2-done")
        t1.join(timeout=2.0)
        self.assertFalse(t1.is_alive())
        self.assertEqual(out, ["k1-done"])
"""

NAIVE_REF = """from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")


class SingleFlight:
    def do(self, key: Hashable, fn: Callable[[], T]) -> T:
        del key
        if not callable(fn):
            raise ValueError("fn must be callable")
        return fn()
"""

GOLD_REF = """from collections.abc import Callable, Hashable
import threading
from typing import Any, TypeVar

T = TypeVar("T")


class _Flight:
    __slots__ = ("event", "result", "exc")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.exc: BaseException | None = None


class SingleFlight:
    \"\"\"Thread-safe per-key in-flight call coalescer.\"\"\"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[Hashable, _Flight] = {}

    def do(self, key: Hashable, fn: Callable[[], T]) -> T:
        if not callable(fn):
            raise ValueError("fn must be callable")

        with self._lock:
            existing = self._flights.get(key)
            if existing is None:
                flight = _Flight()
                self._flights[key] = flight
                is_leader = True
            else:
                flight = existing
                is_leader = False

        if not is_leader:
            flight.event.wait()
            if flight.exc is not None:
                raise flight.exc
            return flight.result

        try:
            flight.result = fn()
        except BaseException as exc:
            flight.exc = exc
            raise
        finally:
            with self._lock:
                if self._flights.get(key) is flight:
                    del self._flights[key]
            flight.event.set()
        return flight.result
"""

TASK = BenchmarkTask(
    task_id="16_singleflight_coalescer",
    name="Concurrent Single-Flight Key Coalescer",
    category="concurrency",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
