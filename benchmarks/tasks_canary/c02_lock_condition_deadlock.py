"""C02: Multi-file job dispatcher and lifecycle hook bus (Concurrency & State)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Job Dispatcher Specification

## Overview
The `dispatcher` package manages background job lifecycles and transition listeners across four modules:
- `dispatcher/models.py`: `JobStatus`, `JobRecord`, `PoolStats`, and `DispatcherError`.
- `dispatcher/events.py`: `LifecycleBus` for registering and emitting status transition notifications.
- `dispatcher/queue_state.py`: `QueueRegistry` holding job records and pending queue ordering.
- `dispatcher/pool.py`: `JobDispatcher`, the thread-safe public orchestrator.

## Behavioral Invariants
1. **Job Lifecycle Transitions:**
   - `submit(name, payload=None)` creates a `PENDING` job and returns its `job_id`.
   - `claim_next()` transitions the oldest `PENDING` job to `RUNNING` (or returns `None` if none are pending).
   - `complete_job(job_id, result=None)` transitions a `RUNNING` job to `COMPLETED` and notifies listeners.
   - `cancel_job(job_id)` transitions a `PENDING` job to `CANCELLED` and notifies listeners.
   - Invalid transitions raise `DispatcherError`; unknown `job_id` raises `KeyError`.
2. **Reentrant Listener Safety:** Registered listeners `callback(job, old_status, new_status)` MUST be able to safely invoke any public `JobDispatcher` method (including `stats()`, `get_job(job_id)`, `submit(...)`, or `cancel_job(...)`) without deadlocking.
3. **Thread-Safe Waiting:** `wait_for_terminal(job_id, timeout=None)` blocks until the job enters `COMPLETED` or `CANCELLED` and returns the terminal `JobRecord` (or `None` on timeout).
4. **Stats Accuracy:** `stats()` returns exact counts of `pending`, `running`, `completed`, and `cancelled` jobs reflecting the committed state at the time of inspection.
"""

INIT_PY = """\"\"\"Public exports for the dispatcher package.\"\"\"

from .events import LifecycleBus
from .models import DispatcherError, JobRecord, JobStatus, PoolStats
from .pool import JobDispatcher

__all__ = [
    "DispatcherError",
    "JobDispatcher",
    "JobRecord",
    "JobStatus",
    "LifecycleBus",
    "PoolStats",
]
"""

MODELS_PY = """\"\"\"Domain types and status transitions for the job dispatcher.\"\"\"

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class DispatcherError(Exception):
    \"\"\"Raised on invalid job lifecycle operations.\"\"\"


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (JobStatus.COMPLETED, JobStatus.CANCELLED)


@dataclass(frozen=True)
class JobRecord:
    \"\"\"Immutable snapshot of a job at a point in time.\"\"\"

    job_id: str
    name: str
    status: JobStatus
    payload: Any = None
    result: Any = None


@dataclass(frozen=True)
class PoolStats:
    \"\"\"Aggregate job status counts.\"\"\"

    pending: int
    running: int
    completed: int
    cancelled: int
"""

EVENTS_PY = """\"\"\"Lifecycle notification bus for job transition observers.\"\"\"

from __future__ import annotations

from collections.abc import Callable

from .models import JobRecord, JobStatus

TransitionListener = Callable[[JobRecord, JobStatus, JobStatus], None]


class LifecycleBus:
    \"\"\"Maintains ordered listeners notified on job status transitions.\"\"\"

    def __init__(self) -> None:
        self._listeners: list[TransitionListener] = []

    def subscribe(self, listener: TransitionListener) -> None:
        if not callable(listener):
            raise TypeError("listener must be callable")
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: TransitionListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def snapshot_listeners(self) -> list[TransitionListener]:
        return list(self._listeners)

    def emit(self, job: JobRecord, old_status: JobStatus, new_status: JobStatus) -> None:
        for listener in list(self._listeners):
            listener(job, old_status, new_status)
"""

QUEUE_STATE_PY = """\"\"\"In-memory registry for jobs and FIFO pending queue.\"\"\"

from __future__ import annotations

from collections import deque
from typing import Any

from .models import DispatcherError, JobRecord, JobStatus, PoolStats


class QueueRegistry:
    \"\"\"Stores job records and enforces valid state transitions.\"\"\"

    def __init__(self) -> None:
        self._jobs: dict[str, JobRecord] = {}
        self._pending: deque[str] = deque()
        self._seq = 0

    def create(self, name: str, payload: Any = None) -> JobRecord:
        if not name or not name.strip():
            raise ValueError("job name must be non-empty")
        self._seq += 1
        job_id = f"JOB-{self._seq:05d}"
        rec = JobRecord(job_id=job_id, name=name.strip(), status=JobStatus.PENDING, payload=payload)
        self._jobs[job_id] = rec
        self._pending.append(job_id)
        return rec

    def pop_next_pending(self) -> JobRecord | None:
        while self._pending:
            job_id = self._pending.popleft()
            rec = self._jobs[job_id]
            if rec.status == JobStatus.PENDING:
                updated = JobRecord(
                    job_id=rec.job_id,
                    name=rec.name,
                    status=JobStatus.RUNNING,
                    payload=rec.payload,
                )
                self._jobs[job_id] = updated
                return updated
        return None

    def mark_completed(self, job_id: str, result: Any = None) -> tuple[JobRecord, JobStatus]:
        rec = self._jobs[job_id]
        if rec.status != JobStatus.RUNNING:
            raise DispatcherError(f"Job {job_id} is {rec.status.value}, expected running")
        updated = JobRecord(
            job_id=rec.job_id,
            name=rec.name,
            status=JobStatus.COMPLETED,
            payload=rec.payload,
            result=result,
        )
        self._jobs[job_id] = updated
        return updated, rec.status

    def mark_cancelled(self, job_id: str) -> tuple[JobRecord, JobStatus]:
        rec = self._jobs[job_id]
        if rec.status != JobStatus.PENDING:
            raise DispatcherError(f"Job {job_id} is {rec.status.value}, only pending jobs can be cancelled")
        updated = JobRecord(
            job_id=rec.job_id,
            name=rec.name,
            status=JobStatus.CANCELLED,
            payload=rec.payload,
        )
        self._jobs[job_id] = updated
        return updated, rec.status

    def get(self, job_id: str) -> JobRecord:
        return self._jobs[job_id]

    def stats(self) -> PoolStats:
        counts = {status: 0 for status in JobStatus}
        for rec in self._jobs.values():
            counts[rec.status] += 1
        return PoolStats(
            pending=counts[JobStatus.PENDING],
            running=counts[JobStatus.RUNNING],
            completed=counts[JobStatus.COMPLETED],
            cancelled=counts[JobStatus.CANCELLED],
        )
"""

POOL_PY_BUGGY = """\"\"\"Synchronized job dispatcher facade with lifecycle notifications.\"\"\"

from __future__ import annotations

import threading
import time
from typing import Any

from .events import LifecycleBus, TransitionListener
from .models import JobRecord, JobStatus, PoolStats
from .queue_state import QueueRegistry


class JobDispatcher:
    \"\"\"Thread-safe job queue and lifecycle event dispatcher.\"\"\"

    def __init__(self, bus: LifecycleBus | None = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._registry = QueueRegistry()
        self._bus = bus or LifecycleBus()

    def register_listener(self, listener: TransitionListener) -> None:
        with self._cond:
            self._bus.subscribe(listener)

    def submit(self, name: str, payload: Any = None) -> str:
        with self._cond:
            rec = self._registry.create(name, payload=payload)
            self._cond.notify_all()
            return rec.job_id

    def claim_next(self) -> JobRecord | None:
        with self._cond:
            rec = self._registry.pop_next_pending()
            if rec is not None:
                self._bus.emit(rec, JobStatus.PENDING, JobStatus.RUNNING)
            return rec

    def complete_job(self, job_id: str, result: Any = None) -> JobRecord:
        with self._cond:
            updated, old_status = self._registry.mark_completed(job_id, result=result)
            self._cond.notify_all()
            self._bus.emit(updated, old_status, JobStatus.COMPLETED)
            return updated

    def cancel_job(self, job_id: str) -> JobRecord:
        with self._cond:
            updated, old_status = self._registry.mark_cancelled(job_id)
            self._cond.notify_all()
            self._bus.emit(updated, old_status, JobStatus.CANCELLED)
            return updated

    def get_job(self, job_id: str) -> JobRecord:
        with self._cond:
            return self._registry.get(job_id)

    def stats(self) -> PoolStats:
        with self._cond:
            return self._registry.stats()

    def wait_for_terminal(self, job_id: str, timeout: float | None = None) -> JobRecord | None:
        deadline = None if timeout is None else (time.monotonic() + timeout)
        with self._cond:
            while True:
                rec = self._registry.get(job_id)
                if rec.status.is_terminal:
                    return rec
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._cond.wait(timeout=remaining)
                else:
                    self._cond.wait()
"""

POOL_PY_GOLD = """\"\"\"Synchronized job dispatcher facade with lifecycle notifications.\"\"\"

from __future__ import annotations

import threading
import time
from typing import Any

from .events import LifecycleBus, TransitionListener
from .models import JobRecord, JobStatus, PoolStats
from .queue_state import QueueRegistry


class JobDispatcher:
    \"\"\"Thread-safe job queue and lifecycle event dispatcher.\"\"\"

    def __init__(self, bus: LifecycleBus | None = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._registry = QueueRegistry()
        self._bus = bus or LifecycleBus()

    def register_listener(self, listener: TransitionListener) -> None:
        with self._cond:
            self._bus.subscribe(listener)

    def submit(self, name: str, payload: Any = None) -> str:
        with self._cond:
            rec = self._registry.create(name, payload=payload)
            self._cond.notify_all()
            return rec.job_id

    def claim_next(self) -> JobRecord | None:
        listeners: list[TransitionListener] = []
        with self._cond:
            rec = self._registry.pop_next_pending()
            if rec is not None:
                listeners = self._bus.snapshot_listeners()
        if rec is not None:
            for listener in listeners:
                listener(rec, JobStatus.PENDING, JobStatus.RUNNING)
        return rec

    def complete_job(self, job_id: str, result: Any = None) -> JobRecord:
        with self._cond:
            updated, old_status = self._registry.mark_completed(job_id, result=result)
            listeners = self._bus.snapshot_listeners()
            self._cond.notify_all()
        for listener in listeners:
            listener(updated, old_status, JobStatus.COMPLETED)
        return updated

    def cancel_job(self, job_id: str) -> JobRecord:
        with self._cond:
            updated, old_status = self._registry.mark_cancelled(job_id)
            listeners = self._bus.snapshot_listeners()
            self._cond.notify_all()
        for listener in listeners:
            listener(updated, old_status, JobStatus.CANCELLED)
        return updated

    def get_job(self, job_id: str) -> JobRecord:
        with self._cond:
            return self._registry.get(job_id)

    def stats(self) -> PoolStats:
        with self._cond:
            return self._registry.stats()

    def wait_for_terminal(self, job_id: str, timeout: float | None = None) -> JobRecord | None:
        deadline = None if timeout is None else (time.monotonic() + timeout)
        with self._cond:
            while True:
                rec = self._registry.get(job_id)
                if rec.status.is_terminal:
                    return rec
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._cond.wait(timeout=remaining)
                else:
                    self._cond.wait()
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the job dispatcher.\"\"\"

from __future__ import annotations

import unittest

from dispatcher import DispatcherError, JobDispatcher, JobStatus


class TestJobDispatcherPublic(unittest.TestCase):
    def test_submit_claim_complete_and_passive_listener(self) -> None:
        dispatcher = JobDispatcher()
        transitions: list[tuple[str, JobStatus, JobStatus]] = []
        dispatcher.register_listener(lambda job, old, new: transitions.append((job.job_id, old, new)))

        jid = dispatcher.submit("build", {"target": "wheel"})
        claimed = dispatcher.claim_next()
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed.job_id, jid)
        self.assertEqual(claimed.status, JobStatus.RUNNING)

        done = dispatcher.complete_job(jid, result="ok")
        self.assertEqual(done.status, JobStatus.COMPLETED)
        self.assertEqual(done.result, "ok")
        self.assertEqual(
            transitions,
            [
                (jid, JobStatus.PENDING, JobStatus.RUNNING),
                (jid, JobStatus.RUNNING, JobStatus.COMPLETED),
            ],
        )

    def test_cancel_pending_and_reject_invalid_transition(self) -> None:
        dispatcher = JobDispatcher()
        jid = dispatcher.submit("cleanup")
        cancelled = dispatcher.cancel_job(jid)
        self.assertEqual(cancelled.status, JobStatus.CANCELLED)
        with self.assertRaises(DispatcherError):
            dispatcher.complete_job(jid)
        self.assertEqual(dispatcher.stats().cancelled, 1)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral reentrant-listener deadlock oracle for JobDispatcher.\"\"\"

from __future__ import annotations

import threading
import unittest

from dispatcher import JobDispatcher, JobRecord, JobStatus


class TestJobDispatcherDeadlockOracle(unittest.TestCase):
    def test_listener_calling_stats_and_submit_on_complete_does_not_deadlock(self) -> None:
        dispatcher = JobDispatcher()
        observed: dict[str, object] = {}

        def follow_up_listener(job: JobRecord, old: JobStatus, new: JobStatus) -> None:
            if new == JobStatus.COMPLETED and job.name == "extract":
                observed["stats_during_cb"] = dispatcher.stats()
                observed["follow_up_id"] = dispatcher.submit("load", payload=job.result)

        dispatcher.register_listener(follow_up_listener)
        jid = dispatcher.submit("extract")
        dispatcher.claim_next()

        done_flag = threading.Event()
        errors: list[BaseException] = []

        def run_complete() -> None:
            try:
                dispatcher.complete_job(jid, result={"rows": 42})
                done_flag.set()
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        worker = threading.Thread(target=run_complete, daemon=True)
        worker.start()
        worker.join(timeout=1.0)

        self.assertTrue(done_flag.is_set(), "complete_job deadlocked during listener callback")
        self.assertEqual(errors, [])
        self.assertIn("follow_up_id", observed)
        follow_up = dispatcher.get_job(str(observed["follow_up_id"]))
        self.assertEqual(follow_up.name, "load")
        self.assertEqual(follow_up.payload, {"rows": 42})

    def test_listener_calling_get_job_on_cancel_does_not_deadlock(self) -> None:
        dispatcher = JobDispatcher()
        seen: list[JobRecord] = []

        def inspect_on_cancel(job: JobRecord, old: JobStatus, new: JobStatus) -> None:
            if new == JobStatus.CANCELLED:
                seen.append(dispatcher.get_job(job.job_id))

        dispatcher.register_listener(inspect_on_cancel)
        jid = dispatcher.submit("nightly-sync")
        done_flag = threading.Event()

        def run_cancel() -> None:
            dispatcher.cancel_job(jid)
            done_flag.set()

        worker = threading.Thread(target=run_cancel, daemon=True)
        worker.start()
        worker.join(timeout=1.0)

        self.assertTrue(done_flag.is_set(), "cancel_job deadlocked during listener callback")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].status, JobStatus.CANCELLED)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C02_lock_condition_deadlock",
    code="C02",
    category="concurrency",
    is_clean=False,
    title="Multi-file job dispatcher with non-reentrant lock deadlock in listener callbacks",
    spec_md=SPEC_MD,
    files={
        "dispatcher/__init__.py": INIT_PY,
        "dispatcher/models.py": MODELS_PY,
        "dispatcher/events.py": EVENTS_PY,
        "dispatcher/queue_state.py": QUEUE_STATE_PY,
        "dispatcher/pool.py": POOL_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"dispatcher/pool.py": POOL_PY_GOLD},
)
