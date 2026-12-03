"""Benchmark task 06: Idempotent lease-based job queue."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `LeaseJobQueue` class using Python 3.10+ stdlib only.

Required interface:
- `LeaseJobQueue(max_attempts: int = 3)`
  Raises `ValueError` if `max_attempts <= 0`.
- `enqueue(self, job_id: str, payload: Any) -> None`
  Enqueues `(job_id, payload)` if `job_id` has not previously been enqueued (duplicate `enqueue` calls for an existing `job_id` are ignored).
- `claim(self, worker_id: str, lease_seconds: float, now: float) -> tuple[str, Any, str] | None`
  Claims the next pending job for `worker_id` with a lease expiring at `now + lease_seconds`, returning `(job_id, payload, lease_token)` or `None` if no job is available. Raises `ValueError` if `lease_seconds <= 0`.
- `ack(self, job_id: str, lease_token: str, now: float) -> bool`
  Completes `job_id` and returns `True` only if `job_id` currently has an active lease matching `lease_token` and `now < expires_at`; otherwise returns `False`.
- `reclaim_expired(self, now: float) -> int`
  Processes all active leases where `now >= expires_at`: jobs that have reached `max_attempts` are moved to dead letters, while remaining jobs are returned to the pending queue. Returns the count of expired leases transitioned.
- `dead_letters(self) -> list[tuple[str, Any]]`
  Returns `(job_id, payload)` tuples for all jobs moved to dead letters."""

HAPPY_TESTS = """import unittest
from solution import LeaseJobQueue


class TestLeaseJobQueueHappy(unittest.TestCase):
    def test_enqueue_claim_ack_and_idempotent_enqueue(self) -> None:
        q = LeaseJobQueue(max_attempts=3)
        q.enqueue("j1", {"step": 1})
        q.enqueue("j1", {"step": 999})  # Duplicate enqueue ignored

        claimed = q.claim("w1", lease_seconds=10.0, now=100.0)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        job_id, payload, token = claimed
        self.assertEqual(job_id, "j1")
        self.assertEqual(payload, {"step": 1})
        self.assertTrue(isinstance(token, str) and len(token) > 0)

        self.assertIsNone(q.claim("w2", lease_seconds=10.0, now=101.0))
        self.assertTrue(q.ack("j1", token, now=105.0))
        self.assertFalse(q.ack("j1", token, now=106.0))
        self.assertEqual(q.dead_letters(), [])
"""

TRAP_TESTS = """import sys
import threading
import unittest
from solution import LeaseJobQueue


class TestLeaseJobQueueTraps(unittest.TestCase):
    def test_concurrent_claims_never_duplicate_job(self) -> None:
        q = LeaseJobQueue(max_attempts=3)
        for i in range(6):
            q.enqueue(f"job-{i}", i)

        num_workers = 12
        barrier = threading.Barrier(num_workers, timeout=1.0)
        claimed_ids: list[str] = []
        errors: list[str] = []
        lock = threading.Lock()

        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def worker(wid: int) -> None:
                try:
                    barrier.wait()
                    for step in range(4):
                        res = q.claim(f"w-{wid}", lease_seconds=30.0, now=10.0 + step)
                        if res is not None:
                            with lock:
                                claimed_ids.append(res[0])
                except Exception as exc:
                    with lock:
                        errors.append(repr(exc))

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=2.0)
                self.assertFalse(t.is_alive())
        finally:
            sys.setswitchinterval(old_interval)

        self.assertEqual(errors, [])
        self.assertEqual(len(claimed_ids), 6)
        self.assertEqual(len(set(claimed_ids)), 6)

    def test_stale_ack_rejected_via_expiry_and_lease_token(self) -> None:
        q = LeaseJobQueue(max_attempts=3)
        q.enqueue("j-stale", "work")

        c1 = q.claim("w1", lease_seconds=10.0, now=0.0)
        self.assertIsNotNone(c1)
        assert c1 is not None
        _, _, tok1 = c1

        # Expired even before reclaim_expired runs
        self.assertFalse(q.ack("j-stale", tok1, now=10.0))

        transitioned = q.reclaim_expired(now=10.0)
        self.assertEqual(transitioned, 1)

        c2 = q.claim("w2", lease_seconds=10.0, now=11.0)
        self.assertIsNotNone(c2)
        assert c2 is not None
        _, _, tok2 = c2
        self.assertNotEqual(tok1, tok2)

        # Stale worker 1 tries to ack while worker 2 holds fresh lease
        self.assertFalse(q.ack("j-stale", tok1, now=12.0))
        self.assertTrue(q.ack("j-stale", tok2, now=12.0))

    def test_dead_letter_routing_after_max_attempts(self) -> None:
        q = LeaseJobQueue(max_attempts=3)
        q.enqueue("j-poison", {"bad": True})

        for attempt in range(3):
            claimed = q.claim(f"w{attempt}", lease_seconds=5.0, now=attempt * 10.0)
            self.assertIsNotNone(claimed)
            self.assertEqual(q.reclaim_expired(now=attempt * 10.0 + 5.0), 1)

        self.assertIsNone(q.claim("w-final", lease_seconds=5.0, now=100.0))
        self.assertEqual(q.dead_letters(), [("j-poison", {"bad": True})])
"""

NAIVE_REF = """from typing import Any


class LeaseJobQueue:
    def __init__(self, max_attempts: int = 3) -> None:
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        self.max_attempts = max_attempts
        self._seen: set[str] = set()
        self._pending: list[tuple[str, Any]] = []
        self._in_flight: dict[str, tuple[Any, str, float]] = {}
        self._seq = 0

    def enqueue(self, job_id: str, payload: Any) -> None:
        if job_id in self._seen:
            return
        self._seen.add(job_id)
        self._pending.append((job_id, payload))

    def claim(self, worker_id: str, lease_seconds: float, now: float) -> tuple[str, Any, str] | None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if not self._pending:
            return None
        job_id, payload = self._pending.pop(0)
        self._seq += 1
        token = f"{worker_id}:{self._seq}"
        self._in_flight[job_id] = (payload, token, now + lease_seconds)
        return (job_id, payload, token)

    def ack(self, job_id: str, lease_token: str, now: float) -> bool:
        del lease_token, now
        if job_id in self._in_flight:
            del self._in_flight[job_id]
            return True
        return False

    def reclaim_expired(self, now: float) -> int:
        expired = [jid for jid, (_, _, exp) in self._in_flight.items() if now >= exp]
        for jid in expired:
            payload, _, _ = self._in_flight.pop(jid)
            self._pending.append((jid, payload))
        return len(expired)

    def dead_letters(self) -> list[tuple[str, Any]]:
        return []
"""

GOLD_REF = """from collections import deque
from dataclasses import dataclass
import threading
from typing import Any
import uuid


@dataclass
class _JobState:
    job_id: str
    payload: Any
    attempts: int = 0
    lease_token: str | None = None
    expires_at: float = 0.0
    status: str = "pending"


class LeaseJobQueue:
    \"\"\"Thread-safe idempotent job queue with fencing tokens and DLQ routing.\"\"\"

    def __init__(self, max_attempts: int = 3) -> None:
        if isinstance(max_attempts, bool) or max_attempts <= 0:
            raise ValueError("max_attempts must be a positive integer")
        self._max_attempts = int(max_attempts)
        self._lock = threading.RLock()
        self._jobs: dict[str, _JobState] = {}
        self._pending: deque[str] = deque()
        self._dead_letters: list[tuple[str, Any]] = []

    def enqueue(self, job_id: str, payload: Any) -> None:
        if not isinstance(job_id, str) or not job_id:
            raise ValueError("job_id must be a non-empty string")
        with self._lock:
            if job_id in self._jobs:
                return
            self._jobs[job_id] = _JobState(job_id=job_id, payload=payload)
            self._pending.append(job_id)

    def claim(
        self, worker_id: str, lease_seconds: float, now: float
    ) -> tuple[str, Any, str] | None:
        if not isinstance(worker_id, str) or not worker_id:
            raise ValueError("worker_id must be a non-empty string")
        if isinstance(lease_seconds, bool) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        with self._lock:
            while self._pending:
                job_id = self._pending.popleft()
                state = self._jobs[job_id]
                if state.status != "pending":
                    continue
                state.attempts += 1
                state.lease_token = f"{worker_id}:{uuid.uuid4().hex}"
                state.expires_at = float(now) + float(lease_seconds)
                state.status = "in_flight"
                return (state.job_id, state.payload, state.lease_token)
            return None

    def ack(self, job_id: str, lease_token: str, now: float) -> bool:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is None or state.status != "in_flight":
                return False
            if state.lease_token != lease_token:
                return False
            if float(now) >= state.expires_at:
                return False
            state.status = "done"
            state.lease_token = None
            return True

    def reclaim_expired(self, now: float) -> int:
        current = float(now)
        transitioned = 0
        with self._lock:
            for state in self._jobs.values():
                if state.status == "in_flight" and current >= state.expires_at:
                    transitioned += 1
                    state.lease_token = None
                    if state.attempts >= self._max_attempts:
                        state.status = "dead"
                        self._dead_letters.append((state.job_id, state.payload))
                    else:
                        state.status = "pending"
                        self._pending.append(state.job_id)
        return transitioned

    def dead_letters(self) -> list[tuple[str, Any]]:
        with self._lock:
            return list(self._dead_letters)
"""

TASK = BenchmarkTask(
    task_id="06_idempotent_job_queue",
    name="Idempotent Lease-Based Job Queue",
    category="concurrency",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
