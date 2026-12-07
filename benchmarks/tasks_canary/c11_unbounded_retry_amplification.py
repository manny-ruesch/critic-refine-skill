"""C11: Multi-file resilient RPC client stack with retry policy and backoff (Resource & Protocol Reliability)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Resilient RPC Client Stack Specification

## Overview
The `rpcclient` package implements a layered HTTP/RPC client with configurable retry, backoff, and jitter across five modules:
- `rpcclient/models.py`: `RetryPolicy`, `RPCRequest`, `RPCResponse`, `RPCError`, `RetryExhaustedError`, `NonRetryableRPCError`.
- `rpcclient/backoff.py`: `compute_backoff(retry_index, policy, rng)` computing bounded jittered backoff delays.
- `rpcclient/transport.py`: `RetryTransport`, executing upstream sends via an injected `sender` and `sleep_fn`.
- `rpcclient/client.py`: `ServiceClient`, high-level RPC facade building requests and invoking `RetryTransport`.
- `rpcclient/__init__.py`: Public exports.

## Behavioral Invariants
1. **Exact Attempt Ceiling (No Retry Amplification):** For any single `ServiceClient.invoke(method, path, payload)` call, the upstream `sender` MUST be invoked at most `policy.max_attempts` total times (never `max_attempts * max_attempts` across layers).
2. **Non-Retryable Fast-Fail:** Any HTTP status code not in `policy.retryable_statuses` and `< 500` (e.g., `400`, `401`, `403`, `404`) MUST fail fast on the **first** attempt by raising `NonRetryableRPCError`, with **zero** retry attempts and **zero** `sleep_fn` calls.
3. **Bounded Exponential Backoff with Jitter:**
   - Between retryable failures, `sleep_fn(delay)` MUST be called exactly `attempts_made - 1` times (never after the final exhausted attempt).
   - For retry index `k >= 0`, the uncapped delay is `policy.base_delay_s * (2 ** k)`, capped at `policy.max_backoff_s`.
   - When `policy.jitter_ratio > 0`, deterministic jitter from the injected `rng` MUST be applied around the capped delay while remaining strictly within `[0.0, policy.max_backoff_s]`. Every observed sleep duration MUST satisfy `0.0 <= delay <= policy.max_backoff_s`.
4. **Retryable Failures:** Status codes in `policy.retryable_statuses` (default `{429, 500, 502, 503, 504}`) and transient `ConnectionError`/`TimeoutError` exceptions are retried up to `policy.max_attempts`; exhaustion raises `RetryExhaustedError`.
"""

INIT_PY = """\"\"\"Public exports for the resilient RPC client package.\"\"\"

from .backoff import compute_backoff
from .client import ServiceClient
from .models import (
    NonRetryableRPCError,
    RetryExhaustedError,
    RetryPolicy,
    RPCError,
    RPCRequest,
    RPCResponse,
)
from .transport import RetryTransport

__all__ = [
    "NonRetryableRPCError",
    "RPCError",
    "RPCRequest",
    "RPCResponse",
    "RetryExhaustedError",
    "RetryPolicy",
    "RetryTransport",
    "ServiceClient",
    "compute_backoff",
]
"""

MODELS_PY = """\"\"\"Domain types, policy configuration, and exceptions for RPC calls.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class RPCError(Exception):
    \"\"\"Base error for RPC transport and client failures.\"\"\"


class RetryExhaustedError(RPCError):
    \"\"\"Raised when all configured retry attempts are exhausted.\"\"\"

    def __init__(self, message: str, attempts: int, last_status: int | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.last_status = last_status


class NonRetryableRPCError(RPCError):
    \"\"\"Raised immediately on non-retryable upstream responses (e.g., 400, 404).\"\"\"

    def __init__(self, status_code: int, body: str = "") -> None:
        super().__init__(f"Non-retryable RPC status {status_code}: {body}")
        self.status_code = status_code
        self.body = body


@dataclass(frozen=True)
class RetryPolicy:
    \"\"\"Configuration governing retry count, exponential backoff cap, and jitter.\"\"\"

    max_attempts: int = 3
    base_delay_s: float = 0.25
    max_backoff_s: float = 2.0
    jitter_ratio: float = 0.25
    retryable_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def __post_init__(self) -> None:
        if isinstance(self.max_attempts, bool) or self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s <= 0 or self.max_backoff_s <= 0:
            raise ValueError("base_delay_s and max_backoff_s must be > 0")
        if not (0.0 <= self.jitter_ratio <= 1.0):
            raise ValueError("jitter_ratio must be in [0.0, 1.0]")


@dataclass(frozen=True)
class RPCRequest:
    \"\"\"Structured outbound RPC request.\"\"\"

    method: str
    path: str
    payload: str = ""


@dataclass(frozen=True)
class RPCResponse:
    \"\"\"Upstream RPC response status and body.\"\"\"

    status_code: int
    body: str = ""
"""

BACKOFF_PY_BUGGY = """\"\"\"Retry backoff calculator for RPC transport retries.\"\"\"

from __future__ import annotations

import random

from .models import RetryPolicy


def compute_backoff(retry_index: int, policy: RetryPolicy, rng: random.Random) -> float:
    \"\"\"Compute sleep duration before retry attempt `retry_index` (0-based).\"\"\"
    if retry_index < 0:
        raise ValueError("retry_index must be >= 0")
    return float(policy.base_delay_s * (2 ** retry_index))
"""

BACKOFF_PY_GOLD = """\"\"\"Retry backoff calculator for RPC transport retries.\"\"\"

from __future__ import annotations

import random

from .models import RetryPolicy


def compute_backoff(retry_index: int, policy: RetryPolicy, rng: random.Random) -> float:
    \"\"\"Compute bounded jittered exponential backoff before retry `retry_index` (0-based).\"\"\"
    if retry_index < 0:
        raise ValueError("retry_index must be >= 0")
    capped = min(policy.max_backoff_s, policy.base_delay_s * (2 ** retry_index))
    if policy.jitter_ratio == 0.0:
        return float(capped)
    factor = 1.0 - policy.jitter_ratio + (2.0 * policy.jitter_ratio * rng.random())
    jittered = capped * factor
    return float(max(0.0, min(policy.max_backoff_s, jittered)))
"""

TRANSPORT_PY = """\"\"\"Low-level RPC transport with retry, backoff, and fast-fail semantics.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import random

from .backoff import compute_backoff
from .models import (
    NonRetryableRPCError,
    RetryExhaustedError,
    RetryPolicy,
    RPCRequest,
    RPCResponse,
)

SenderFn = Callable[[RPCRequest], RPCResponse]
SleepFn = Callable[[float], None]


class RetryTransport:
    \"\"\"Executes RPCRequest calls via an injected sender with bounded retries.\"\"\"

    def __init__(
        self,
        sender: SenderFn,
        policy: RetryPolicy | None = None,
        sleep_fn: SleepFn | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._sender = sender
        self._policy = policy or RetryPolicy()
        self._sleep = sleep_fn or (lambda _delay: None)
        self._rng = rng or random.Random(0)

    @property
    def policy(self) -> RetryPolicy:
        return self._policy

    def send(self, request: RPCRequest) -> RPCResponse:
        last_status: int | None = None
        last_exc: Exception | None = None

        for attempt in range(self._policy.max_attempts):
            try:
                resp = self._sender(request)
            except (ConnectionError, TimeoutError) as exc:
                last_exc = exc
                last_status = None
                if attempt + 1 < self._policy.max_attempts:
                    self._sleep(compute_backoff(attempt, self._policy, self._rng))
                    continue
                raise RetryExhaustedError(
                    f"Transport failed after {attempt + 1} attempts: {exc}",
                    attempts=attempt + 1,
                ) from exc

            if 200 <= resp.status_code < 300:
                return resp

            if resp.status_code in self._policy.retryable_statuses:
                last_status = resp.status_code
                if attempt + 1 < self._policy.max_attempts:
                    self._sleep(compute_backoff(attempt, self._policy, self._rng))
                    continue
                raise RetryExhaustedError(
                    f"Upstream returned retryable status {resp.status_code} across {attempt + 1} attempts",
                    attempts=attempt + 1,
                    last_status=resp.status_code,
                )

            raise NonRetryableRPCError(resp.status_code, resp.body)

        raise RetryExhaustedError(
            f"Exhausted {self._policy.max_attempts} attempts",
            attempts=self._policy.max_attempts,
            last_status=last_status,
        ) from last_exc
"""

CLIENT_PY_BUGGY = """\"\"\"High-level RPC service client built over RetryTransport.\"\"\"

from __future__ import annotations

from .models import RPCError, RPCRequest, RPCResponse
from .transport import RetryTransport


class ServiceClient:
    \"\"\"Provides typed request dispatch over a configured RetryTransport.\"\"\"

    def __init__(self, transport: RetryTransport, service_prefix: str = "/api/v1") -> None:
        self._transport = transport
        self._prefix = service_prefix.rstrip("/")

    def invoke(self, method: str, path: str, payload: str = "") -> RPCResponse:
        if not method or not path.startswith("/"):
            raise ValueError("method must be non-empty and path must start with '/'")
        req = RPCRequest(method=method.upper(), path=f"{self._prefix}{path}", payload=payload)
        max_tries = self._transport.policy.max_attempts
        last_err: RPCError | None = None
        for _ in range(max_tries):
            try:
                return self._transport.send(req)
            except RPCError as exc:
                last_err = exc
        assert last_err is not None
        raise last_err
"""

CLIENT_PY_GOLD = """\"\"\"High-level RPC service client built over RetryTransport.\"\"\"

from __future__ import annotations

from .models import RPCRequest, RPCResponse
from .transport import RetryTransport


class ServiceClient:
    \"\"\"Provides typed request dispatch over a configured RetryTransport.\"\"\"

    def __init__(self, transport: RetryTransport, service_prefix: str = "/api/v1") -> None:
        self._transport = transport
        self._prefix = service_prefix.rstrip("/")

    def invoke(self, method: str, path: str, payload: str = "") -> RPCResponse:
        if not method or not path.startswith("/"):
            raise ValueError("method must be non-empty and path must start with '/'")
        req = RPCRequest(method=method.upper(), path=f"{self._prefix}{path}", payload=payload)
        return self._transport.send(req)
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the resilient RPC client stack.\"\"\"

from __future__ import annotations

import random
import unittest

from rpcclient import RPCRequest, RPCResponse, RetryPolicy, RetryTransport, ServiceClient


class TestServiceClientPublic(unittest.TestCase):
    def test_immediate_success_makes_single_call_without_sleep(self) -> None:
        calls: list[RPCRequest] = []
        sleeps: list[float] = []

        def sender(req: RPCRequest) -> RPCResponse:
            calls.append(req)
            return RPCResponse(200, "ok")

        transport = RetryTransport(
            sender=sender,
            policy=RetryPolicy(max_attempts=3, base_delay_s=0.2, max_backoff_s=1.0),
            sleep_fn=sleeps.append,
            rng=random.Random(7),
        )
        client = ServiceClient(transport)
        resp = client.invoke("get", "/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].path, "/api/v1/health")
        self.assertEqual(sleeps, [])

    def test_single_transient_503_recovers_on_second_attempt(self) -> None:
        responses = iter([RPCResponse(503, "busy"), RPCResponse(200, "recovered")])
        calls = 0
        sleeps: list[float] = []

        def sender(req: RPCRequest) -> RPCResponse:
            nonlocal calls
            calls += 1
            return next(responses)

        transport = RetryTransport(
            sender=sender,
            policy=RetryPolicy(max_attempts=3, base_delay_s=0.25, max_backoff_s=2.0),
            sleep_fn=sleeps.append,
            rng=random.Random(11),
        )
        client = ServiceClient(transport)
        resp = client.invoke("post", "/jobs", "{}")
        self.assertEqual(resp.body, "recovered")
        self.assertEqual(calls, 2)
        self.assertEqual(len(sleeps), 1)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral retry amplification, fast-fail, cap, and jitter oracle for ServiceClient.\"\"\"

from __future__ import annotations

import random
import unittest

from rpcclient import (
    NonRetryableRPCError,
    RPCRequest,
    RPCResponse,
    RetryExhaustedError,
    RetryPolicy,
    RetryTransport,
    ServiceClient,
)


class TestServiceClientRetryOracle(unittest.TestCase):
    def test_persistent_503_respects_exact_max_attempts_without_amplification(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def sender(req: RPCRequest) -> RPCResponse:
            nonlocal calls
            calls += 1
            return RPCResponse(503, "unavailable")

        policy = RetryPolicy(max_attempts=4, base_delay_s=0.5, max_backoff_s=1.0, jitter_ratio=0.25)
        transport = RetryTransport(
            sender=sender,
            policy=policy,
            sleep_fn=sleeps.append,
            rng=random.Random(42),
        )
        client = ServiceClient(transport)

        with self.assertRaises(RetryExhaustedError):
            client.invoke("GET", "/orders")

        self.assertEqual(calls, 4)
        self.assertEqual(len(sleeps), 3)
        for delay in sleeps:
            self.assertGreaterEqual(delay, 0.0)
            self.assertLessEqual(delay, policy.max_backoff_s)

    def test_non_retryable_4xx_fails_fast_on_first_attempt(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def sender(req: RPCRequest) -> RPCResponse:
            nonlocal calls
            calls += 1
            return RPCResponse(404, "not found")

        transport = RetryTransport(
            sender=sender,
            policy=RetryPolicy(max_attempts=4, base_delay_s=0.2, max_backoff_s=1.0),
            sleep_fn=sleeps.append,
            rng=random.Random(99),
        )
        client = ServiceClient(transport)

        with self.assertRaises(NonRetryableRPCError) as ctx:
            client.invoke("GET", "/missing")

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, [])

    def test_backoff_applies_deterministic_jitter_within_cap(self) -> None:
        policy = RetryPolicy(max_attempts=6, base_delay_s=0.5, max_backoff_s=1.0, jitter_ratio=0.4)
        observed_runs: list[list[float]] = []

        for seed in (1, 2):
            sleeps: list[float] = []
            transport = RetryTransport(
                sender=lambda _req: RPCResponse(502, "bad gateway"),
                policy=policy,
                sleep_fn=sleeps.append,
                rng=random.Random(seed),
            )
            client = ServiceClient(transport)
            with self.assertRaises(RetryExhaustedError):
                client.invoke("GET", "/stream")
            self.assertEqual(len(sleeps), 5)
            for delay in sleeps:
                self.assertGreaterEqual(delay, 0.0)
                self.assertLessEqual(delay, policy.max_backoff_s)
            observed_runs.append(sleeps)

        self.assertNotEqual(observed_runs[0], observed_runs[1])


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C11_unbounded_retry_amplification",
    code="C11",
    category="resource_protocol",
    is_clean=False,
    title="Layered RPC client with nested retry amplification, 4xx retries, and uncapped backoff",
    spec_md=SPEC_MD,
    files={
        "rpcclient/__init__.py": INIT_PY,
        "rpcclient/models.py": MODELS_PY,
        "rpcclient/backoff.py": BACKOFF_PY_BUGGY,
        "rpcclient/transport.py": TRANSPORT_PY,
        "rpcclient/client.py": CLIENT_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={
        "rpcclient/backoff.py": BACKOFF_PY_GOLD,
        "rpcclient/client.py": CLIENT_PY_GOLD,
    },
)
