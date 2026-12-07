"""N04: Multi-file resilient framed-protocol stream client (Resource & Protocol Reliability)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = r"""# Resilient Framed-Protocol Stream Client Specification

## Overview
The `streamclient` package executes bounded, retried RPC calls that return chunked CRLF-framed payloads across five modules:
- `streamclient/models.py`: `RetryConfig`, `WireFrame`, `StreamResponse`, `ClientError`, `SlotExhaustedError`, `ProtocolDecodeError`, `RequestFailedError`, `PermanentRequestError`.
- `streamclient/pool.py`: `SlotLease`, `SlotPool`, managing bounded connection slots via context-managed checkout.
- `streamclient/framer.py`: `IncrementalFramer`, decoding chunked `\r\n`-delimited, `|`-separated, `\`-escaped frames.
- `streamclient/client.py`: `FramedStreamClient`, coordinating pool leases, single-layer bounded jittered retries, and incremental frame parsing.
- `streamclient/__init__.py`: Public exports.

## Behavioral Invariants
1. **Zero Lease Leaks:** Every `fetch_frames(endpoint)` call MUST check out a slot from `SlotPool` and guarantee its release on every exit path (success, retryable error, permanent `4xx` error, or `ProtocolDecodeError`).
2. **Bounded Single-Layer Retries & Fast-Fail:**
   - Upstream transport is called at most `config.max_attempts` total times per `fetch_frames` invocation.
   - Non-retryable status codes (`status_code not in config.retryable_statuses` and `< 500`, such as `400`, `403`, `404`) MUST raise `PermanentRequestError` after `1` attempt and `0` sleeps.
   - Retry sleeps via `sleep_fn` MUST be called exactly `attempts - 1` times and ALWAYS satisfy `0.0 <= delay <= config.max_backoff_s`, applying deterministic jitter from the injected `rng` when `config.jitter_ratio > 0`.
3. **Chunk-Boundary-Invariant Frame Decoding:**
   - Splitting a response body across arbitrary chunk boundaries (including 1 character at a time or between `\r` and `\n`) MUST decode to the exact same `list[WireFrame]` as a single chunk.
   - Trailing unterminated frame data or invalid escape sequences MUST raise `ProtocolDecodeError`.
"""

INIT_PY = '''"""Public exports for the resilient framed-protocol stream client."""

from .client import FramedStreamClient
from .framer import IncrementalFramer
from .models import (
    ClientError, PermanentRequestError, ProtocolDecodeError, RequestFailedError,
    RetryConfig, SlotExhaustedError, StreamResponse, WireFrame,
)
from .pool import SlotLease, SlotPool

__all__ = [
    "ClientError", "FramedStreamClient", "IncrementalFramer", "PermanentRequestError",
    "ProtocolDecodeError", "RequestFailedError", "RetryConfig", "SlotExhaustedError",
    "SlotLease", "SlotPool", "StreamResponse", "WireFrame",
]
'''

MODELS_PY = '''"""Domain types and errors for the framed stream client."""

from __future__ import annotations

from dataclasses import dataclass


class ClientError(Exception):
    """Base error for framed stream client operations."""


class SlotExhaustedError(ClientError): ...
class ProtocolDecodeError(ClientError): ...
class RequestFailedError(ClientError): ...


class PermanentRequestError(ClientError):
    """Raised immediately on non-retryable 4xx upstream responses."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"Non-retryable upstream status: {status_code}")
        self.status_code = status_code


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 3
    base_delay_s: float = 0.2
    max_backoff_s: float = 1.5
    jitter_ratio: float = 0.25
    retryable_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def __post_init__(self) -> None:
        if isinstance(self.max_attempts, bool) or self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s <= 0 or self.max_backoff_s <= 0 or not (0.0 <= self.jitter_ratio <= 1.0):
            raise ValueError("invalid backoff or jitter parameters")


@dataclass(frozen=True)
class StreamResponse:
    status_code: int
    chunks: tuple[str, ...] = ()


@dataclass(frozen=True)
class WireFrame:
    fields: tuple[str, ...]
'''

POOL_PY = '''"""Bounded connection slot pool with context-managed lease checkout."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .models import SlotExhaustedError


@dataclass
class SlotLease:
    slot_id: int
    lease_id: int
    released: bool = False


class SlotPool:
    """Fixed-capacity pool guaranteeing safe release via context manager."""

    def __init__(self, capacity: int) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("capacity must be >= 1")
        self._capacity = capacity
        self._available: deque[int] = deque(range(capacity))
        self._active: dict[int, SlotLease] = {}
        self._seq = 0

    def acquire(self) -> SlotLease:
        if not self._available:
            raise SlotExhaustedError(f"Pool exhausted (capacity={self._capacity})")
        self._seq += 1
        lease = SlotLease(slot_id=self._available.popleft(), lease_id=self._seq)
        self._active[lease.lease_id] = lease
        return lease

    def release(self, lease: SlotLease) -> None:
        if lease.released or self._active.pop(lease.lease_id, None) is None:
            return
        lease.released = True
        self._available.append(lease.slot_id)

    @contextmanager
    def checkout(self) -> Iterator[SlotLease]:
        lease = self.acquire()
        try:
            yield lease
        finally:
            self.release(lease)

    def available_count(self) -> int:
        return len(self._available)

    def in_use_count(self) -> int:
        return len(self._active)
'''

FRAMER_PY = r'''"""Chunk-boundary-invariant CRLF wire framer and field unescaper."""

from __future__ import annotations

from .models import ProtocolDecodeError, WireFrame

_ESCAPES: dict[str, str] = {"|": "|", "\\": "\\", "n": "\n", "r": "\r"}


class IncrementalFramer:
    """Decodes CRLF-delimited escaped records across arbitrary chunk boundaries."""

    def __init__(self) -> None:
        self._pending = ""

    @staticmethod
    def _decode_line(line: str) -> WireFrame:
        fields: list[str] = []
        buf: list[str] = []
        idx = 0
        while idx < len(line):
            ch = line[idx]
            if ch == "\\":
                if idx + 1 >= len(line):
                    raise ProtocolDecodeError("Dangling escape at end of frame")
                mapped = _ESCAPES.get(line[idx + 1])
                if mapped is None:
                    raise ProtocolDecodeError(f"Unknown escape sequence: \\{line[idx + 1]}")
                buf.append(mapped)
                idx += 2
            elif ch == "|":
                fields.append("".join(buf))
                buf = []
                idx += 1
            else:
                buf.append(ch)
                idx += 1
        fields.append("".join(buf))
        return WireFrame(fields=tuple(fields))

    def feed(self, chunk: str) -> list[WireFrame]:
        if not chunk:
            return []
        parts = (self._pending + chunk).split("\r\n")
        self._pending = parts[-1]
        return [self._decode_line(line) for line in parts[:-1] if line != ""]

    def finish(self) -> list[WireFrame]:
        if self._pending:
            leftover = self._pending
            self._pending = ""
            raise ProtocolDecodeError(f"Unterminated trailing frame: {leftover!r}")
        return []
'''

CLIENT_PY = '''"""Resilient framed-protocol client with context-managed leases and bounded retries."""

from __future__ import annotations

from collections.abc import Callable
import random

from .framer import IncrementalFramer
from .models import PermanentRequestError, RequestFailedError, RetryConfig, StreamResponse, WireFrame
from .pool import SlotPool

TransportFn = Callable[[str, int], StreamResponse]
SleepFn = Callable[[float], None]


class FramedStreamClient:
    """Fetches and decodes chunked framed responses with bounded retries and slot pooling."""

    def __init__(
        self,
        pool: SlotPool,
        transport: TransportFn,
        config: RetryConfig | None = None,
        sleep_fn: SleepFn | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._pool = pool
        self._transport = transport
        self._config = config or RetryConfig()
        self._sleep = sleep_fn or (lambda _delay: None)
        self._rng = rng or random.Random(0)

    def _compute_delay(self, retry_idx: int) -> float:
        capped = min(self._config.max_backoff_s, self._config.base_delay_s * (2 ** retry_idx))
        if self._config.jitter_ratio == 0.0:
            return float(capped)
        factor = 1.0 - self._config.jitter_ratio + (2.0 * self._config.jitter_ratio * self._rng.random())
        return float(max(0.0, min(self._config.max_backoff_s, capped * factor)))

    def fetch_frames(self, endpoint: str) -> list[WireFrame]:
        if not isinstance(endpoint, str) or not endpoint.startswith("/"):
            raise ValueError("endpoint must start with '/'")

        for attempt in range(self._config.max_attempts):
            with self._pool.checkout() as lease:
                try:
                    resp = self._transport(endpoint, lease.slot_id)
                except (ConnectionError, TimeoutError) as exc:
                    if attempt + 1 < self._config.max_attempts:
                        self._sleep(self._compute_delay(attempt))
                        continue
                    raise RequestFailedError(f"Transport failed after {attempt + 1} attempts: {exc}") from exc

                if 200 <= resp.status_code < 300:
                    framer = IncrementalFramer()
                    frames: list[WireFrame] = []
                    for chunk in resp.chunks:
                        frames.extend(framer.feed(chunk))
                    frames.extend(framer.finish())
                    return frames

                if resp.status_code in self._config.retryable_statuses:
                    if attempt + 1 < self._config.max_attempts:
                        self._sleep(self._compute_delay(attempt))
                        continue
                    raise RequestFailedError(
                        f"Upstream returned status {resp.status_code} after {attempt + 1} attempts"
                    )

                raise PermanentRequestError(resp.status_code)

        raise RequestFailedError(f"Exhausted {self._config.max_attempts} attempts")
'''

PUBLIC_TEST_PY = r'''"""Public unit tests for the resilient framed-protocol stream client."""

from __future__ import annotations

import random
import unittest

from streamclient import (
    FramedStreamClient,
    RetryConfig,
    SlotPool,
    StreamResponse,
    WireFrame,
)


class TestFramedStreamClientPublic(unittest.TestCase):
    def test_fetch_frames_and_single_transient_retry(self) -> None:
        pool = SlotPool(capacity=2)
        responses = iter([
            StreamResponse(503),
            StreamResponse(200, ("HDR|v1\r\n", "ROW|a\\|b|ok\r\n")),
        ])
        sleeps: list[float] = []

        client = FramedStreamClient(
            pool=pool,
            transport=lambda _ep, _slot: next(responses),
            config=RetryConfig(max_attempts=3, base_delay_s=0.2, max_backoff_s=1.0),
            sleep_fn=sleeps.append,
            rng=random.Random(5),
        )
        frames = client.fetch_frames("/events")
        self.assertEqual(frames, [WireFrame(("HDR", "v1")), WireFrame(("ROW", "a|b", "ok"))])
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(pool.in_use_count(), 0)


if __name__ == "__main__":
    unittest.main()
'''

ORACLE_TEST_PY = r'''"""Behavioral lease-safety, retry-bounds, and chunk-invariance oracle for FramedStreamClient."""

from __future__ import annotations

import random
import unittest

from streamclient import (
    FramedStreamClient,
    PermanentRequestError,
    ProtocolDecodeError,
    RequestFailedError,
    RetryConfig,
    SlotPool,
    StreamResponse,
    WireFrame,
)


class TestFramedStreamClientOracle(unittest.TestCase):
    def test_errors_never_leak_pool_leases_and_4xx_fails_fast(self) -> None:
        pool = SlotPool(capacity=1)
        sleeps: list[float] = []
        calls = 0

        def bad_404(_ep: str, _slot: int) -> StreamResponse:
            nonlocal calls
            calls += 1
            return StreamResponse(404)

        client = FramedStreamClient(
            pool=pool,
            transport=bad_404,
            config=RetryConfig(max_attempts=4, base_delay_s=0.3, max_backoff_s=1.0),
            sleep_fn=sleeps.append,
            rng=random.Random(1),
        )
        for _ in range(3):
            with self.assertRaises(PermanentRequestError):
                client.fetch_frames("/nope")
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps, [])
        self.assertEqual(pool.in_use_count(), 0)
        self.assertEqual(pool.available_count(), 1)

        corrupt_client = FramedStreamClient(
            pool=pool,
            transport=lambda _ep, _slot: StreamResponse(200, ("UNTERMINATED|frame",)),
            sleep_fn=sleeps.append,
        )
        for _ in range(3):
            with self.assertRaises(ProtocolDecodeError):
                corrupt_client.fetch_frames("/bad")
        self.assertEqual(pool.in_use_count(), 0)

    def test_persistent_503_bounds_attempts_and_jittered_backoff(self) -> None:
        pool = SlotPool(capacity=2)
        cfg = RetryConfig(max_attempts=5, base_delay_s=0.4, max_backoff_s=1.0, jitter_ratio=0.3)
        runs: list[list[float]] = []

        for seed in (10, 20):
            calls = 0
            sleeps: list[float] = []

            def fail_503(_ep: str, _slot: int) -> StreamResponse:
                nonlocal calls
                calls += 1
                return StreamResponse(503)

            client = FramedStreamClient(
                pool=pool,
                transport=fail_503,
                config=cfg,
                sleep_fn=sleeps.append,
                rng=random.Random(seed),
            )
            with self.assertRaises(RequestFailedError):
                client.fetch_frames("/down")
            self.assertEqual(calls, 5)
            self.assertEqual(len(sleeps), 4)
            for delay in sleeps:
                self.assertGreaterEqual(delay, 0.0)
                self.assertLessEqual(delay, cfg.max_backoff_s)
            self.assertEqual(pool.in_use_count(), 0)
            runs.append(sleeps)

        self.assertNotEqual(runs[0], runs[1])

    def test_crlf_boundary_and_single_char_streaming_invariance(self) -> None:
        wire = "K1|a\\|b|c\\\\d\r\n\r\nK2|x\\ny\r\n"
        expected = [WireFrame(("K1", "a|b", "c\\d")), WireFrame(("K2", "x\ny"))]
        pool = SlotPool(capacity=1)

        single_char_client = FramedStreamClient(
            pool=pool,
            transport=lambda _ep, _slot: StreamResponse(200, tuple(wire)),
        )
        self.assertEqual(single_char_client.fetch_frames("/chars"), expected)

        crlf_split_client = FramedStreamClient(
            pool=pool,
            transport=lambda _ep, _slot: StreamResponse(
                200, ("K1|a\\|b|c\\\\d\r", "\n\r", "\nK2|x\\ny\r", "\n")
            ),
        )
        self.assertEqual(crlf_split_client.fetch_frames("/split"), expected)
        self.assertEqual(pool.in_use_count(), 0)


if __name__ == "__main__":
    unittest.main()
'''

TASK = CanaryTask(
    task_id="N04_clean_protocol_client",
    code="N04",
    category="resource_protocol",
    is_clean=True,
    title="Resilient framed-protocol stream client with pooled leases, bounded retries, and chunk invariance",
    spec_md=SPEC_MD,
    files={
        "streamclient/__init__.py": INIT_PY,
        "streamclient/models.py": MODELS_PY,
        "streamclient/pool.py": POOL_PY,
        "streamclient/framer.py": FRAMER_PY,
        "streamclient/client.py": CLIENT_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={},
)
