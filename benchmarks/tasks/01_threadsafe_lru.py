"""Benchmark task 01: Thread-safe LRU cache with TTL."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `TTLLRUCache` class using Python 3.10+ stdlib only.

Required interface:
- `TTLLRUCache(capacity: int, ttl_seconds: float)`
  Raises `ValueError` if `capacity <= 0` or `ttl_seconds <= 0`.
- `get(self, key: Hashable, default: Any = None) -> Any`
  Returns the cached value if present and not expired, updating its LRU recency without extending its TTL; otherwise returns `default`.
- `set(self, key: Hashable, value: Any) -> None`
  Inserts or updates `key` with `value`, resets its TTL to `ttl_seconds` from now, marks it as most recently used, and enforces `capacity`.
- `__len__(self) -> int`
  Returns the number of currently active (non-expired) entries in the cache.

Entries expire `ttl_seconds` after insertion or update via `set()`.
Return clean, self-contained Python 3.10+ stdlib code."""

HAPPY_TESTS = """import time
import unittest
from solution import TTLLRUCache


class TestTTLLRUCacheHappy(unittest.TestCase):
    def test_basic_set_get_and_default(self) -> None:
        cache = TTLLRUCache(capacity=2, ttl_seconds=5.0)
        self.assertIsNone(cache.get("missing"))
        self.assertEqual(cache.get("missing", "fallback"), "fallback")
        cache.set("a", 1)
        cache.set("b", 2)
        self.assertEqual(cache.get("a"), 1)
        self.assertEqual(cache.get("b"), 2)
        self.assertEqual(len(cache), 2)

    def test_lru_eviction_and_overwrite(self) -> None:
        cache = TTLLRUCache(capacity=2, ttl_seconds=5.0)
        cache.set("a", 1)
        cache.set("b", 2)
        self.assertEqual(cache.get("a"), 1)
        cache.set("c", 3)
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.get("a"), 1)
        self.assertEqual(cache.get("c"), 3)

        cache.set("a", 10)
        self.assertEqual(cache.get("a"), 10)
        self.assertEqual(len(cache), 2)

    def test_basic_ttl_expiry(self) -> None:
        cache = TTLLRUCache(capacity=2, ttl_seconds=0.05)
        cache.set("x", 42)
        self.assertEqual(cache.get("x"), 42)
        time.sleep(0.09)
        self.assertIsNone(cache.get("x"))
"""

TRAP_TESTS = """import sys
import threading
import time
import unittest
from solution import TTLLRUCache


class TestTTLLRUCacheTraps(unittest.TestCase):
    def test_concurrent_get_set_under_barrier(self) -> None:
        capacity = 8
        cache = TTLLRUCache(capacity=capacity, ttl_seconds=5.0)
        num_threads = 12
        barrier = threading.Barrier(num_threads, timeout=2.0)
        errors: list[str] = []
        observed_lengths: list[int] = []
        obs_lock = threading.Lock()

        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def worker(tid: int) -> None:
                try:
                    barrier.wait()
                    local_max = 0
                    for i in range(600):
                        key = f"k{(tid + i) % 14}"
                        cache.set(key, tid * 1000 + i)
                        val = cache.get(f"k{(tid * 3 + i) % 14}")
                        if val is not None and not isinstance(val, int):
                            errors.append(f"Corrupted value type: {val!r}")
                        cur_len = len(cache)
                        if cur_len > local_max:
                            local_max = cur_len
                    with obs_lock:
                        observed_lengths.append(local_max)
                except Exception as exc:
                    with obs_lock:
                        errors.append(repr(exc))

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=4.0)
                self.assertFalse(t.is_alive(), "Worker thread deadlocked or timed out")
        finally:
            sys.setswitchinterval(old_interval)

        self.assertEqual(errors, [], f"Concurrency errors detected: {errors[:5]}")
        self.assertTrue(observed_lengths)
        self.assertLessEqual(max(observed_lengths), capacity)
        self.assertLessEqual(len(cache), capacity)

    def test_expired_mru_evicted_before_live_lru(self) -> None:
        cache = TTLLRUCache(capacity=2, ttl_seconds=0.12)
        cache.set("a", "alpha")
        time.sleep(0.08)
        cache.set("b", "beta")
        # Access 'a' so 'a' is MRU and 'b' is LRU, without extending 'a' TTL.
        self.assertEqual(cache.get("a"), "alpha")
        time.sleep(0.06)
        # At ~0.14s: 'a' is expired (>= 0.12s), while 'b' (~0.06s old) is still live.
        cache.set("c", "gamma")
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("b"), "beta")
        self.assertEqual(cache.get("c"), "gamma")
        self.assertEqual(len(cache), 2)

    def test_len_excludes_expired_entries_and_capacity_invariant(self) -> None:
        cache = TTLLRUCache(capacity=4, ttl_seconds=0.05)
        for i in range(20):
            cache.set(f"item-{i}", i)
            self.assertLessEqual(len(cache), 4)
        self.assertEqual(len(cache), 4)
        time.sleep(0.09)
        self.assertEqual(len(cache), 0)
        for i in range(16, 20):
            self.assertIsNone(cache.get(f"item-{i}"))

    def test_invalid_constructor_args(self) -> None:
        with self.assertRaises(ValueError):
            TTLLRUCache(capacity=0, ttl_seconds=1.0)
        with self.assertRaises(ValueError):
            TTLLRUCache(capacity=2, ttl_seconds=0.0)
"""

NAIVE_REF = """from collections import OrderedDict
import time
from typing import Any, Hashable


class TTLLRUCache:
    def __init__(self, capacity: int, ttl_seconds: float) -> None:
        if capacity <= 0 or ttl_seconds <= 0:
            raise ValueError("capacity and ttl_seconds must be positive")
        self.capacity = capacity
        self.ttl_seconds = ttl_seconds
        self._data: OrderedDict[Hashable, tuple[Any, float]] = OrderedDict()

    def get(self, key: Hashable, default: Any = None) -> Any:
        if key not in self._data:
            return default
        value, expires_at = self._data[key]
        if time.monotonic() >= expires_at:
            del self._data[key]
            return default
        self._data.move_to_end(key)
        return value

    def set(self, key: Hashable, value: Any) -> None:
        expires_at = time.monotonic() + self.ttl_seconds
        if key in self._data:
            self._data[key] = (value, expires_at)
            self._data.move_to_end(key)
            return
        if len(self._data) >= self.capacity:
            self._data.popitem(last=False)
        self._data[key] = (value, expires_at)

    def __len__(self) -> int:
        return len(self._data)
"""

GOLD_REF = """from collections import OrderedDict
import threading
import time
from typing import Any, Hashable


class TTLLRUCache:
    \"\"\"Thread-safe bounded LRU cache with per-entry fixed TTL.\"\"\"

    def __init__(self, capacity: int, ttl_seconds: float) -> None:
        if isinstance(capacity, bool) or capacity <= 0:
            raise ValueError("capacity must be a positive integer")
        if isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._capacity = int(capacity)
        self._ttl_seconds = float(ttl_seconds)
        self._lock = threading.RLock()
        self._data: OrderedDict[Hashable, tuple[Any, float]] = OrderedDict()

    def _purge_expired_locked(self, now: float) -> None:
        expired_keys = [k for k, (_, exp) in self._data.items() if now >= exp]
        for key in expired_keys:
            del self._data[key]

    def get(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            value, expires_at = entry
            if time.monotonic() >= expires_at:
                del self._data[key]
                return default
            self._data.move_to_end(key)
            return value

    def set(self, key: Hashable, value: Any) -> None:
        with self._lock:
            now = time.monotonic()
            expires_at = now + self._ttl_seconds
            if key in self._data:
                self._data[key] = (value, expires_at)
                self._data.move_to_end(key)
                return
            if len(self._data) >= self._capacity:
                self._purge_expired_locked(now)
            while len(self._data) >= self._capacity:
                self._data.popitem(last=False)
            self._data[key] = (value, expires_at)

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(time.monotonic())
            return len(self._data)
"""

TASK = BenchmarkTask(
    task_id="01_threadsafe_lru",
    name="Thread-Safe TTL LRU Cache",
    category="concurrency",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
