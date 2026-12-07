"""N01: Multi-file thread-safe resource lease manager (Concurrency & State)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Resource Lease Manager Specification

## Overview
The `leases` package coordinates exclusive, time-bounded leases over named resources across four modules:
- `leases/models.py`: `LeaseRecord`, `LeaseStats`, `LeaseError`, `LeaseConflictError`, `LeaseExpiredError`.
- `leases/store.py`: `LeaseStore` managing active lease records and deterministic token generation.
- `leases/manager.py`: `LeaseManager`, the thread-safe coordinator supporting clock injection and event callbacks.
- `leases/__init__.py`: Public exports.

## Behavioral Invariants
1. **Mutual Exclusion:** At most one active (non-expired) lease may exist for a given `resource_id` at any instant. Concurrent `acquire(resource_id, owner, ttl_s)` calls MUST award the lease to at most one caller and raise `LeaseConflictError` for competing callers.
2. **Expiration & Takeover:** A lease whose `expires_at <= now` is expired. A subsequent `acquire` for that `resource_id` may take over the resource with a new fencing token.
3. **Token-Bound Renewal & Release:** `renew(resource_id, token, ttl_s)` and `release(resource_id, token)` MUST verify both token ownership and non-expiry. Wrong token raises `LeaseConflictError`; expired or missing lease raises `LeaseExpiredError`.
4. **Reentrant Callback Safety:** Optional `on_event(event_type, record)` callbacks MUST be invoked without holding internal locks so listeners can safely call `stats()`, `get_lease(resource_id)`, or `acquire(...)` without deadlocking.
5. **Input Validation:** `resource_id` and `owner` must be non-empty strings; `ttl_s` must be strictly positive (`> 0`).
"""

INIT_PY = """\"\"\"Public exports for the leases package.\"\"\"

from .manager import LeaseManager
from .models import LeaseConflictError, LeaseError, LeaseExpiredError, LeaseRecord, LeaseStats
from .store import LeaseStore

__all__ = [
    "LeaseConflictError",
    "LeaseError",
    "LeaseExpiredError",
    "LeaseManager",
    "LeaseRecord",
    "LeaseStats",
    "LeaseStore",
]
"""

MODELS_PY = """\"\"\"Domain types and errors for time-bounded resource leases.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class LeaseError(Exception):
    \"\"\"Base error for lease management.\"\"\"


class LeaseConflictError(LeaseError):
    \"\"\"Raised when a resource is held by another active owner or token mismatches.\"\"\"


class LeaseExpiredError(LeaseError):
    \"\"\"Raised when operating on an expired or nonexistent lease.\"\"\"


@dataclass(frozen=True)
class LeaseRecord:
    \"\"\"Immutable snapshot of an acquired resource lease.\"\"\"

    resource_id: str
    owner: str
    token: str
    fencing_id: int
    acquired_at: float
    expires_at: float


@dataclass(frozen=True)
class LeaseStats:
    \"\"\"Aggregate lease counters.\"\"\"

    active: int
    total_acquired: int
    total_released: int
"""

STORE_PY = """\"\"\"In-memory state store for resource leases and fencing IDs.\"\"\"

from __future__ import annotations

from .models import LeaseConflictError, LeaseExpiredError, LeaseRecord, LeaseStats


class LeaseStore:
    \"\"\"Holds active leases and enforces fencing token and expiry transitions.\"\"\"

    def __init__(self) -> None:
        self._leases: dict[str, LeaseRecord] = {}
        self._fencing_seq = 0
        self._acquired_count = 0
        self._released_count = 0

    def try_acquire(self, resource_id: str, owner: str, now: float, ttl_s: float) -> LeaseRecord:
        existing = self._leases.get(resource_id)
        if existing is not None and existing.expires_at > now:
            raise LeaseConflictError(
                f"Resource {resource_id!r} is currently held by {existing.owner!r}"
            )
        self._fencing_seq += 1
        self._acquired_count += 1
        rec = LeaseRecord(
            resource_id=resource_id,
            owner=owner,
            token=f"TOK-{self._fencing_seq:06d}",
            fencing_id=self._fencing_seq,
            acquired_at=now,
            expires_at=now + ttl_s,
        )
        self._leases[resource_id] = rec
        return rec

    def try_renew(self, resource_id: str, token: str, now: float, ttl_s: float) -> LeaseRecord:
        existing = self._leases.get(resource_id)
        if existing is None or existing.expires_at <= now:
            self._leases.pop(resource_id, None)
            raise LeaseExpiredError(f"Lease for {resource_id!r} has expired or does not exist")
        if existing.token != token:
            raise LeaseConflictError(f"Token mismatch for resource {resource_id!r}")
        updated = LeaseRecord(
            resource_id=existing.resource_id,
            owner=existing.owner,
            token=existing.token,
            fencing_id=existing.fencing_id,
            acquired_at=existing.acquired_at,
            expires_at=now + ttl_s,
        )
        self._leases[resource_id] = updated
        return updated

    def try_release(self, resource_id: str, token: str, now: float) -> LeaseRecord:
        existing = self._leases.get(resource_id)
        if existing is None or existing.expires_at <= now:
            self._leases.pop(resource_id, None)
            raise LeaseExpiredError(f"Lease for {resource_id!r} has expired or does not exist")
        if existing.token != token:
            raise LeaseConflictError(f"Token mismatch for resource {resource_id!r}")
        del self._leases[resource_id]
        self._released_count += 1
        return existing

    def get_active(self, resource_id: str, now: float) -> LeaseRecord | None:
        existing = self._leases.get(resource_id)
        if existing is None or existing.expires_at <= now:
            return None
        return existing

    def stats(self, now: float) -> LeaseStats:
        active = sum(1 for rec in self._leases.values() if rec.expires_at > now)
        return LeaseStats(
            active=active,
            total_acquired=self._acquired_count,
            total_released=self._released_count,
        )
"""

MANAGER_PY = """\"\"\"Thread-safe lease coordinator with deterministic clock and callback support.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import threading
import time

from .models import LeaseRecord, LeaseStats
from .store import LeaseStore

ClockFn = Callable[[], float]
EventCallback = Callable[[str, LeaseRecord], None]


class LeaseManager:
    \"\"\"Coordinates atomic acquire, renew, and release operations over LeaseStore.\"\"\"

    def __init__(
        self,
        store: LeaseStore | None = None,
        clock: ClockFn | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._store = store or LeaseStore()
        self._clock = clock or time.monotonic
        self._on_event = on_event

    @staticmethod
    def _validate_ttl(ttl_s: float) -> None:
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or ttl_s <= 0:
            raise ValueError("ttl_s must be strictly positive")

    def acquire(self, resource_id: str, owner: str, ttl_s: float) -> LeaseRecord:
        if not resource_id or not resource_id.strip():
            raise ValueError("resource_id must be non-empty")
        if not owner or not owner.strip():
            raise ValueError("owner must be non-empty")
        self._validate_ttl(ttl_s)

        with self._lock:
            now = float(self._clock())
            rec = self._store.try_acquire(resource_id.strip(), owner.strip(), now, float(ttl_s))
            cb = self._on_event
        if cb is not None:
            cb("acquired", rec)
        return rec

    def renew(self, resource_id: str, token: str, ttl_s: float) -> LeaseRecord:
        self._validate_ttl(ttl_s)
        with self._lock:
            now = float(self._clock())
            rec = self._store.try_renew(resource_id, token, now, float(ttl_s))
            cb = self._on_event
        if cb is not None:
            cb("renewed", rec)
        return rec

    def release(self, resource_id: str, token: str) -> LeaseRecord:
        with self._lock:
            now = float(self._clock())
            rec = self._store.try_release(resource_id, token, now)
            cb = self._on_event
        if cb is not None:
            cb("released", rec)
        return rec

    def get_lease(self, resource_id: str) -> LeaseRecord | None:
        with self._lock:
            return self._store.get_active(resource_id, float(self._clock()))

    def stats(self) -> LeaseStats:
        with self._lock:
            return self._store.stats(float(self._clock()))
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the resource lease manager.\"\"\"

from __future__ import annotations

import unittest

from leases import LeaseConflictError, LeaseExpiredError, LeaseManager


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestLeaseManagerPublic(unittest.TestCase):
    def test_acquire_renew_release_lifecycle(self) -> None:
        clock = FakeClock(100.0)
        events: list[tuple[str, str]] = []
        mgr = LeaseManager(clock=clock, on_event=lambda kind, rec: events.append((kind, rec.resource_id)))

        rec = mgr.acquire("shard-1", "worker-a", ttl_s=10.0)
        self.assertEqual(rec.fencing_id, 1)
        with self.assertRaises(LeaseConflictError):
            mgr.acquire("shard-1", "worker-b", ttl_s=10.0)

        clock.now = 105.0
        renewed = mgr.renew("shard-1", rec.token, ttl_s=10.0)
        self.assertEqual(renewed.expires_at, 115.0)

        mgr.release("shard-1", rec.token)
        self.assertIsNone(mgr.get_lease("shard-1"))
        self.assertEqual(events, [("acquired", "shard-1"), ("renewed", "shard-1"), ("released", "shard-1")])

    def test_expiry_allows_takeover_with_monotonic_fencing(self) -> None:
        clock = FakeClock(50.0)
        mgr = LeaseManager(clock=clock)
        first = mgr.acquire("db-lock", "node-1", ttl_s=5.0)
        clock.now = 55.0
        with self.assertRaises(LeaseExpiredError):
            mgr.renew("db-lock", first.token, ttl_s=5.0)
        second = mgr.acquire("db-lock", "node-2", ttl_s=5.0)
        self.assertGreater(second.fencing_id, first.fencing_id)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral concurrency and reentrancy oracle for LeaseManager.\"\"\"

from __future__ import annotations

import threading
import unittest

from leases import LeaseConflictError, LeaseManager, LeaseRecord


class TestLeaseManagerOracle(unittest.TestCase):
    def test_concurrent_acquire_grants_single_winner(self) -> None:
        now = 200.0
        mgr = LeaseManager(clock=lambda: now)
        barrier = threading.Barrier(4)
        winners: list[LeaseRecord] = []
        conflicts: list[int] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait(timeout=2.0)
            try:
                rec = mgr.acquire("leader", f"node-{idx}", ttl_s=30.0)
                with lock:
                    winners.append(rec)
            except LeaseConflictError:
                with lock:
                    conflicts.append(idx)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())

        self.assertEqual(len(winners), 1)
        self.assertEqual(len(conflicts), 3)
        self.assertEqual(mgr.stats().active, 1)

    def test_reentrant_callback_can_query_and_acquire_without_deadlock(self) -> None:
        observed: dict[str, object] = {}

        def callback(kind: str, rec: LeaseRecord) -> None:
            if kind == "acquired" and rec.resource_id == "primary":
                observed["stats"] = mgr.stats()
                observed["secondary"] = mgr.acquire("secondary", rec.owner, ttl_s=15.0)

        mgr = LeaseManager(clock=lambda: 300.0, on_event=callback)
        done = threading.Event()

        def run() -> None:
            mgr.acquire("primary", "svc-1", ttl_s=15.0)
            done.set()

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=1.0)
        self.assertTrue(done.is_set())
        self.assertEqual(mgr.stats().active, 2)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="N01_clean_concurrency_pool",
    code="N01",
    category="concurrency",
    is_clean=True,
    title="Thread-safe resource lease manager with atomic transitions and reentrant callbacks",
    spec_md=SPEC_MD,
    files={
        "leases/__init__.py": INIT_PY,
        "leases/models.py": MODELS_PY,
        "leases/store.py": STORE_PY,
        "leases/manager.py": MANAGER_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={},
)
