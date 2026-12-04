"""Holdout task 15: Thread-safe token bucket rate limiter."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `TokenBucket` rate limiter class using Python 3.10+ stdlib only.

Required interface:
- `TokenBucket(rate: float, capacity: float, clock: Callable[[], float] = time.monotonic)`
  Creates a bucket refilling at `rate` tokens/second up to `capacity` tokens (starting full at `capacity`).
  Raises `ValueError` if `rate <= 0`, `capacity <= 0`, or either is non-finite or a `bool`.
- `consume(self, tokens: float = 1.0) -> bool`
  Refills tokens elapsed since last check using `clock()` (ignoring negative clock jumps and capping at `capacity`).
  If at least `tokens` are available, deducts `tokens` and returns `True`; otherwise returns `False` without deducting.
  Raises `ValueError` if `tokens <= 0` or is non-finite or a `bool`.
- `available(self) -> float`
  Refills up to `clock()` (clamped to `[0.0, capacity]`) and returns the current available tokens."""

HAPPY_TESTS = """import unittest
from solution import TokenBucket


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


class TestTokenBucketHappy(unittest.TestCase):
    def test_initial_capacity_consume_and_refill(self) -> None:
        clock = _FakeClock(10.0)
        bucket = TokenBucket(rate=2.0, capacity=5.0, clock=clock)
        self.assertAlmostEqual(bucket.available(), 5.0)
        self.assertTrue(bucket.consume(3.0))
        self.assertAlmostEqual(bucket.available(), 2.0)
        self.assertFalse(bucket.consume(3.0))
        self.assertAlmostEqual(bucket.available(), 2.0)

        clock.advance(1.5)
        self.assertAlmostEqual(bucket.available(), 5.0)
        self.assertTrue(bucket.consume(5.0))
        self.assertAlmostEqual(bucket.available(), 0.0)
"""

TRAP_TESTS = """import math
import sys
import threading
import unittest
from solution import TokenBucket


class _MutableClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestTokenBucketTraps(unittest.TestCase):
    def test_concurrent_consume_under_barrier_no_overdraw(self) -> None:
        clock = _MutableClock(500.0)
        capacity = 120.0
        bucket = TokenBucket(rate=1.0, capacity=capacity, clock=clock)
        num_threads = 12
        barrier = threading.Barrier(num_threads, timeout=2.0)
        success_counts: list[int] = []
        errors: list[str] = []
        lock = threading.Lock()

        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def worker() -> None:
                try:
                    barrier.wait()
                    local_ok = 0
                    for _ in range(40):
                        if bucket.consume(1.0):
                            local_ok += 1
                    with lock:
                        success_counts.append(local_ok)
                except Exception as exc:
                    with lock:
                        errors.append(repr(exc))

            threads = [threading.Thread(target=worker) for _ in range(num_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "Worker thread timed out")
        finally:
            sys.setswitchinterval(old_interval)

        self.assertEqual(errors, [])
        self.assertEqual(sum(success_counts), int(capacity))
        self.assertGreaterEqual(bucket.available(), 0.0)
        self.assertAlmostEqual(bucket.available(), 0.0)

    def test_burst_never_exceeds_capacity_after_long_idle(self) -> None:
        clock = _MutableClock(0.0)
        bucket = TokenBucket(rate=10.0, capacity=5.0, clock=clock)
        self.assertTrue(bucket.consume(4.0))
        clock.now = 1000.0
        self.assertFalse(bucket.consume(6.0))
        self.assertAlmostEqual(bucket.available(), 5.0)
        self.assertTrue(bucket.consume(5.0))
        self.assertAlmostEqual(bucket.available(), 0.0)

    def test_backward_clock_step_and_invalid_inputs(self) -> None:
        clock = _MutableClock(100.0)
        bucket = TokenBucket(rate=2.0, capacity=10.0, clock=clock)
        self.assertTrue(bucket.consume(4.0))
        clock.now = 90.0
        self.assertAlmostEqual(bucket.available(), 6.0)
        self.assertTrue(bucket.consume(6.0))

        for bad_rate, bad_cap in ((0.0, 1.0), (-1.0, 1.0), (1.0, 0.0), (1.0, -5.0), (math.nan, 1.0), (True, 1.0)):
            with self.assertRaises(ValueError):
                TokenBucket(rate=bad_rate, capacity=bad_cap, clock=clock)

        for bad_tok in (0.0, -1.0, math.inf, math.nan, False):
            with self.assertRaises(ValueError):
                bucket.consume(bad_tok)
"""

NAIVE_REF = """from collections.abc import Callable
import time


class TokenBucket:
    def __init__(
        self,
        rate: float,
        capacity: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate <= 0 or capacity <= 0:
            raise ValueError("rate and capacity must be positive")
        self._rate = float(rate)
        self._capacity = float(capacity)
        self._clock = clock
        self._tokens = float(capacity)
        self._last = float(clock())

    def consume(self, tokens: float = 1.0) -> bool:
        if tokens <= 0:
            raise ValueError("tokens must be positive")
        now = float(self._clock())
        elapsed = now - self._last
        self._last = now
        self._tokens = self._tokens + elapsed * self._rate
        if self._tokens >= tokens:
            self._tokens = min(self._capacity, self._tokens - tokens)
            return True
        self._tokens = min(self._capacity, self._tokens)
        return False

    def available(self) -> float:
        now = float(self._clock())
        elapsed = now - self._last
        self._last = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        return self._tokens
"""

GOLD_REF = """from collections.abc import Callable
import math
import threading
import time


def _validate_positive_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite positive number")
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{name} must be finite and > 0")
    return val


class TokenBucket:
    \"\"\"Thread-safe token bucket rate limiter with monotonic clock clamping.\"\"\"

    def __init__(
        self,
        rate: float,
        capacity: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rate = _validate_positive_finite(rate, "rate")
        self._capacity = _validate_positive_finite(capacity, "capacity")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens = self._capacity
        self._last_ts = float(clock())

    def _refill_locked(self) -> None:
        now = float(self._clock())
        if not math.isfinite(now):
            raise ValueError("clock() must return a finite timestamp")
        if now > self._last_ts:
            elapsed = now - self._last_ts
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._last_ts = now

    def consume(self, tokens: float = 1.0) -> bool:
        needed = _validate_positive_finite(tokens, "tokens")
        with self._lock:
            self._refill_locked()
            if self._tokens < needed:
                return False
            self._tokens = max(0.0, self._tokens - needed)
            return True

    def available(self) -> float:
        with self._lock:
            self._refill_locked()
            return self._tokens
"""

TASK = BenchmarkTask(
    task_id="15_token_bucket_limiter",
    name="Thread-Safe Token Bucket Rate Limiter",
    category="concurrency",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
