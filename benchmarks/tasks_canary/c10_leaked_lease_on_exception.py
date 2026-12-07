"""C10: Multi-file bounded connection pool and job executor (Resource & Protocol Reliability)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Bounded Worker Pool & Job Executor Specification

## Overview
The `workerpool` package executes validated jobs using bounded slot leases from a connection pool across five modules:
- `workerpool/models.py`: `JobRequest`, `JobResult`, `PoolError`, `PoolExhaustedError`, `JobValidationError`, `JobExecutionError`.
- `workerpool/pool.py`: `ConnectionLease`, `ConnectionPool`.
- `workerpool/processor.py`: `JobProcessor`, validating job payloads and executing registered operations.
- `workerpool/executor.py`: `JobExecutor`, acquiring leases from `ConnectionPool` and running jobs through `JobProcessor`.
- `workerpool/__init__.py`: Public exports.

## Behavioral Invariants
1. **Bounded Capacity:** `ConnectionPool(capacity)` holds exactly `capacity >= 1` reusable slots. `acquire()` raises `PoolExhaustedError` when all slots are currently leased. `available_count() + in_use_count() == capacity` always holds.
2. **Zero Lease Leaks on Exception Paths:** Every lease acquired by `JobExecutor.run_job(request)` or `JobExecutor.run_batch(requests, stop_on_error=...)` MUST be released back to `ConnectionPool` regardless of whether `JobProcessor` succeeds, raises `JobValidationError`, raises `JobExecutionError`, or raises any unexpected exception.
3. **Batch Execution:** `run_batch(requests, stop_on_error=False)` processes all requests in order, returning `(results, errors)` where `errors` is a list of `(job_id, exc)` tuples for failed jobs; when `stop_on_error=True`, the first failure is re-raised after releasing its lease.
4. **Operation Semantics:** Supported built-in operations are `"upper"`, `"reverse"`, and `"length"` operating on string field `payload["text"]`. Unsupported operations or invalid payloads raise `JobValidationError`. Custom handlers raising exceptions are wrapped or surfaced as `JobExecutionError`.
"""

INIT_PY = """\"\"\"Public exports for the bounded worker pool package.\"\"\"

from .executor import JobExecutor
from .models import (
    JobExecutionError,
    JobRequest,
    JobResult,
    JobValidationError,
    PoolError,
    PoolExhaustedError,
)
from .pool import ConnectionLease, ConnectionPool
from .processor import JobProcessor

__all__ = [
    "ConnectionLease",
    "ConnectionPool",
    "JobExecutionError",
    "JobExecutor",
    "JobProcessor",
    "JobRequest",
    "JobResult",
    "JobValidationError",
    "PoolError",
    "PoolExhaustedError",
]
"""

MODELS_PY = """\"\"\"Domain types and errors for the bounded worker pool.\"\"\"

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class PoolError(Exception):
    \"\"\"Base error for pool and job execution failures.\"\"\"


class PoolExhaustedError(PoolError):
    \"\"\"Raised when no connection slots are available in the pool.\"\"\"


class JobValidationError(PoolError):
    \"\"\"Raised when a job request has an unknown operation or malformed payload.\"\"\"


class JobExecutionError(PoolError):
    \"\"\"Raised when a job handler fails during execution.\"\"\"


@dataclass(frozen=True)
class JobRequest:
    \"\"\"Unit of work submitted to JobExecutor.\"\"\"

    job_id: str
    operation: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class JobResult:
    \"\"\"Completed job output annotated with the pool slot that executed it.\"\"\"

    job_id: str
    slot_id: int
    output: str
"""

POOL_PY = """\"\"\"Bounded reusable connection lease pool.\"\"\"

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from .models import PoolExhaustedError


@dataclass
class ConnectionLease:
    \"\"\"Represents a single checked-out connection slot.\"\"\"

    slot_id: int
    lease_id: int
    released: bool = False


class ConnectionPool:
    \"\"\"Manages a fixed number of reusable connection slots.\"\"\"

    def __init__(self, capacity: int) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("capacity must be an integer >= 1")
        self._capacity = capacity
        self._available: deque[int] = deque(range(capacity))
        self._active: dict[int, ConnectionLease] = {}
        self._next_lease_id = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    def acquire(self) -> ConnectionLease:
        if not self._available:
            raise PoolExhaustedError(f"All {self._capacity} connection slots are in use")
        slot_id = self._available.popleft()
        self._next_lease_id += 1
        lease = ConnectionLease(slot_id=slot_id, lease_id=self._next_lease_id)
        self._active[lease.lease_id] = lease
        return lease

    def release(self, lease: ConnectionLease) -> None:
        if lease.released:
            return
        active = self._active.pop(lease.lease_id, None)
        if active is None:
            return
        lease.released = True
        self._available.append(lease.slot_id)

    def available_count(self) -> int:
        return len(self._available)

    def in_use_count(self) -> int:
        return len(self._active)
"""

PROCESSOR_PY = """\"\"\"Job payload validation and operation dispatch.\"\"\"

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .models import JobExecutionError, JobRequest, JobValidationError

HandlerFn = Callable[[dict[str, Any], int], str]


class JobProcessor:
    \"\"\"Validates and executes built-in and custom job operations.\"\"\"

    def __init__(self, extra_handlers: dict[str, HandlerFn] | None = None) -> None:
        self._handlers: dict[str, HandlerFn] = {
            "upper": self._op_upper,
            "reverse": self._op_reverse,
            "length": self._op_length,
        }
        if extra_handlers:
            self._handlers.update(extra_handlers)

    @staticmethod
    def _require_text(payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict) or "text" not in payload:
            raise JobValidationError("payload must be a dict containing 'text'")
        text = payload["text"]
        if not isinstance(text, str):
            raise JobValidationError("payload['text'] must be a string")
        return text

    def _op_upper(self, payload: dict[str, Any], slot_id: int) -> str:
        return self._require_text(payload).upper()

    def _op_reverse(self, payload: dict[str, Any], slot_id: int) -> str:
        return self._require_text(payload)[::-1]

    def _op_length(self, payload: dict[str, Any], slot_id: int) -> str:
        return str(len(self._require_text(payload)))

    def execute(self, request: JobRequest, slot_id: int) -> str:
        if not isinstance(request.job_id, str) or not request.job_id.strip():
            raise JobValidationError("job_id must be a non-empty string")
        handler = self._handlers.get(request.operation)
        if handler is None:
            raise JobValidationError(f"Unsupported operation: {request.operation!r}")
        try:
            return handler(request.payload, slot_id)
        except JobValidationError:
            raise
        except Exception as exc:
            raise JobExecutionError(f"Job {request.job_id!r} failed: {exc}") from exc
"""

EXECUTOR_PY_BUGGY = """\"\"\"Job executor coordinating ConnectionPool leases and JobProcessor execution.\"\"\"

from __future__ import annotations

from .models import JobRequest, JobResult
from .pool import ConnectionPool
from .processor import JobProcessor


class JobExecutor:
    \"\"\"Executes single jobs and batches using leased slots from ConnectionPool.\"\"\"

    def __init__(self, pool: ConnectionPool, processor: JobProcessor | None = None) -> None:
        self._pool = pool
        self._processor = processor if processor is not None else JobProcessor()

    def run_job(self, request: JobRequest) -> JobResult:
        lease = self._pool.acquire()
        output = self._processor.execute(request, lease.slot_id)
        self._pool.release(lease)
        return JobResult(job_id=request.job_id, slot_id=lease.slot_id, output=output)

    def run_batch(
        self,
        requests: list[JobRequest],
        stop_on_error: bool = False,
    ) -> tuple[list[JobResult], list[tuple[str, Exception]]]:
        results: list[JobResult] = []
        errors: list[tuple[str, Exception]] = []
        for req in requests:
            try:
                results.append(self.run_job(req))
            except Exception as exc:
                if stop_on_error:
                    raise
                errors.append((req.job_id, exc))
        return results, errors
"""

EXECUTOR_PY_GOLD = """\"\"\"Job executor coordinating ConnectionPool leases and JobProcessor execution.\"\"\"

from __future__ import annotations

from .models import JobRequest, JobResult
from .pool import ConnectionPool
from .processor import JobProcessor


class JobExecutor:
    \"\"\"Executes single jobs and batches using leased slots from ConnectionPool.\"\"\"

    def __init__(self, pool: ConnectionPool, processor: JobProcessor | None = None) -> None:
        self._pool = pool
        self._processor = processor if processor is not None else JobProcessor()

    def run_job(self, request: JobRequest) -> JobResult:
        lease = self._pool.acquire()
        try:
            output = self._processor.execute(request, lease.slot_id)
            return JobResult(job_id=request.job_id, slot_id=lease.slot_id, output=output)
        finally:
            self._pool.release(lease)

    def run_batch(
        self,
        requests: list[JobRequest],
        stop_on_error: bool = False,
    ) -> tuple[list[JobResult], list[tuple[str, Exception]]]:
        results: list[JobResult] = []
        errors: list[tuple[str, Exception]] = []
        for req in requests:
            try:
                results.append(self.run_job(req))
            except Exception as exc:
                if stop_on_error:
                    raise
                errors.append((req.job_id, exc))
        return results, errors
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the bounded worker pool and job executor.\"\"\"

from __future__ import annotations

import unittest

from workerpool import ConnectionPool, JobExecutor, JobRequest, PoolExhaustedError


class TestWorkerPoolPublic(unittest.TestCase):
    def test_valid_single_and_batch_jobs_reuse_pool_slots(self) -> None:
        pool = ConnectionPool(capacity=2)
        executor = JobExecutor(pool)

        res = executor.run_job(JobRequest("j1", "upper", {"text": "hello"}))
        self.assertEqual(res.output, "HELLO")
        self.assertEqual(pool.in_use_count(), 0)
        self.assertEqual(pool.available_count(), 2)

        batch = [
            JobRequest("j2", "reverse", {"text": "abc"}),
            JobRequest("j3", "length", {"text": "hello"}),
            JobRequest("j4", "upper", {"text": "ok"}),
        ]
        results, errors = executor.run_batch(batch)
        self.assertEqual(errors, [])
        self.assertEqual([r.output for r in results], ["cba", "5", "OK"])
        self.assertEqual(pool.in_use_count(), 0)

    def test_pool_enforces_capacity_when_leases_are_held(self) -> None:
        pool = ConnectionPool(capacity=1)
        lease = pool.acquire()
        with self.assertRaises(PoolExhaustedError):
            pool.acquire()
        pool.release(lease)
        self.assertEqual(pool.available_count(), 1)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral lease-leak oracle for JobExecutor on exception paths.\"\"\"

from __future__ import annotations

import unittest

from workerpool import (
    ConnectionPool,
    JobExecutionError,
    JobExecutor,
    JobProcessor,
    JobRequest,
    JobValidationError,
)


class TestWorkerPoolLeaseLeakOracle(unittest.TestCase):
    def test_validation_and_execution_exceptions_do_not_leak_leases(self) -> None:
        def failing_handler(payload: dict[str, object], slot_id: int) -> str:
            raise RuntimeError("downstream boom")

        pool = ConnectionPool(capacity=2)
        processor = JobProcessor(extra_handlers={"explode": failing_handler})
        executor = JobExecutor(pool, processor)

        for idx in range(5):
            with self.assertRaises(JobValidationError):
                executor.run_job(JobRequest(f"bad-{idx}", "unknown_op", {"text": "x"}))
            self.assertEqual(pool.in_use_count(), 0)
            self.assertEqual(pool.available_count(), 2)

        for idx in range(5):
            with self.assertRaises(JobExecutionError):
                executor.run_job(JobRequest(f"boom-{idx}", "explode", {"text": "x"}))
            self.assertEqual(pool.in_use_count(), 0)
            self.assertEqual(pool.available_count(), 2)

        ok = executor.run_job(JobRequest("good-1", "upper", {"text": "still-alive"}))
        self.assertEqual(ok.output, "STILL-ALIVE")

    def test_batch_with_mixed_failures_never_exhausts_pool(self) -> None:
        pool = ConnectionPool(capacity=2)
        executor = JobExecutor(pool)
        requests = [
            JobRequest("b1", "upper", {"missing": "text"}),
            JobRequest("b2", "bad_op", {"text": "nope"}),
            JobRequest("b3", "reverse", {"text": "1234"}),
            JobRequest("b4", "upper", {"text": 999}),
            JobRequest("b5", "upper", {"text": "final"}),
        ]
        results, errors = executor.run_batch(requests, stop_on_error=False)
        self.assertEqual(len(errors), 3)
        self.assertEqual([r.output for r in results], ["4321", "FINAL"])
        self.assertEqual(pool.in_use_count(), 0)
        self.assertEqual(pool.available_count(), 2)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C10_leaked_lease_on_exception",
    code="C10",
    category="resource_protocol",
    is_clean=False,
    title="Bounded connection pool job executor leaking slot leases on exception paths",
    spec_md=SPEC_MD,
    files={
        "workerpool/__init__.py": INIT_PY,
        "workerpool/models.py": MODELS_PY,
        "workerpool/pool.py": POOL_PY,
        "workerpool/processor.py": PROCESSOR_PY,
        "workerpool/executor.py": EXECUTOR_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"workerpool/executor.py": EXECUTOR_PY_GOLD},
)
