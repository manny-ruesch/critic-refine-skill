"""Empirical before/after test suite for idempotent Redis Streams webhook workers.

Runs with zero external services using a thread-safe, clock-controllable in-memory
FakeRedisStreams implementation. Proves every baseline defect reproduces and is
eliminated by the critic-refine v2.0 validated implementation.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import threading
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any

EXAMPLE_DIR = Path(__file__).resolve().parent


def _load_local_module(alias: str, filename: str) -> ModuleType:
    if alias in sys.modules:
        return sys.modules[alias]
    path = EXAMPLE_DIR / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


_baseline_mod = _load_local_module("ex01_webhook_baseline", "baseline.py")
_validated_mod = _load_local_module("ex01_webhook_validated", "validated.py")
BaselineWebhookWorker = _baseline_mod.BaselineWebhookWorker
ValidatedWebhookWorker = _validated_mod.ValidatedWebhookWorker


class FakeRedisStreams:
    """Thread-safe in-memory Redis Streams + KV test double with TTL and fault injection."""

    _CAS_DEL_PATTERN = re.compile(
        r'if\s+redis\.call\("get",\s*KEYS\[1\]\)\s*==\s*ARGV\[1\]\s+then\s+'
        r'return\s+redis\.call\("del",\s*KEYS\[1\]\)'
    )

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._now = 1_000.0
        self._seq = 0
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._groups: dict[tuple[str, str], dict[str, Any]] = {}
        self._kv: dict[str, tuple[str, float | None]] = {}
        self._faults: dict[str, tuple[int, Exception]] = {}
        self._call_counts: dict[str, int] = {}

    def advance_time(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds

    def inject_fault(self, method: str, exc: Exception, on_call: int = 1) -> None:
        with self._lock:
            self._faults[method] = (on_call, exc)
            self._call_counts[method] = 0

    def _maybe_fault(self, method: str) -> None:
        if method in self._faults:
            self._call_counts[method] = self._call_counts.get(method, 0) + 1
            target_call, exc = self._faults[method]
            if self._call_counts[method] == target_call:
                del self._faults[method]
                raise exc

    def _purge_if_expired(self, key: str) -> None:
        entry = self._kv.get(key)
        if entry is not None and entry[1] is not None and self._now >= entry[1]:
            del self._kv[key]

    def xgroup_create(
        self, name: str, groupname: str, id: str = "0", mkstream: bool = False
    ) -> None:
        del id
        with self._lock:
            if name not in self._streams:
                if not mkstream:
                    raise RuntimeError(f"Stream {name!r} does not exist")
                self._streams[name] = []
            key = (name, groupname)
            if key not in self._groups:
                self._groups[key] = {"cursor": 0, "pel": {}}

    def xadd(self, name: str, fields: dict[str, str]) -> str:
        with self._lock:
            self._seq += 1
            msg_id = f"{self._seq}-0"
            self._streams.setdefault(name, []).append((msg_id, dict(fields)))
            return msg_id

    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        with self._lock:
            result: list[tuple[str, list[tuple[str, dict[str, str]]]]] = []
            for stream_name, cursor in streams.items():
                group = self._groups[(stream_name, groupname)]
                entries = self._streams.get(stream_name, [])
                delivered: list[tuple[str, dict[str, str]]] = []
                if cursor == ">":
                    start = group["cursor"]
                    end = len(entries) if count is None else min(len(entries), start + count)
                    for msg_id, fields in entries[start:end]:
                        copied = dict(fields)
                        group["pel"][msg_id] = {
                            "consumer": consumername,
                            "delivered_at": self._now,
                            "fields": copied,
                        }
                        delivered.append((msg_id, dict(copied)))
                    group["cursor"] = end
                elif cursor == "0":
                    for msg_id, pel_entry in group["pel"].items():
                        if pel_entry["consumer"] == consumername:
                            delivered.append((msg_id, dict(pel_entry["fields"])))
                            if count is not None and len(delivered) >= count:
                                break
                if delivered:
                    result.append((stream_name, delivered))
            return result

    def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str = "0-0",
        count: int | None = None,
    ) -> tuple[str, list[tuple[str, dict[str, str]]], list[str]]:
        del start_id
        with self._lock:
            group = self._groups[(name, groupname)]
            claimed: list[tuple[str, dict[str, str]]] = []
            for msg_id, pel_entry in list(group["pel"].items()):
                idle_ms = (self._now - pel_entry["delivered_at"]) * 1000.0
                if idle_ms >= min_idle_time:
                    pel_entry["consumer"] = consumername
                    pel_entry["delivered_at"] = self._now
                    claimed.append((msg_id, dict(pel_entry["fields"])))
                    if count is not None and len(claimed) >= count:
                        break
            return ("0-0", claimed, [])

    def xack(self, name: str, groupname: str, *ids: str) -> int:
        with self._lock:
            self._maybe_fault("xack")
            pel = self._groups[(name, groupname)]["pel"]
            acked = 0
            for msg_id in ids:
                if msg_id in pel:
                    del pel[msg_id]
                    acked += 1
            return acked

    def get(self, key: str) -> str | None:
        with self._lock:
            self._purge_if_expired(key)
            entry = self._kv.get(key)
            return None if entry is None else entry[0]

    def set(
        self, key: str, value: str, nx: bool = False, ex: int | None = None
    ) -> bool:
        with self._lock:
            self._purge_if_expired(key)
            if nx and key in self._kv:
                return False
            expires_at = None if ex is None else self._now + ex
            self._kv[key] = (value, expires_at)
            return True

    def incr(self, key: str) -> int:
        with self._lock:
            self._purge_if_expired(key)
            entry = self._kv.get(key)
            current = int(entry[0]) if entry is not None else 0
            new_val = current + 1
            expires_at = None if entry is None else entry[1]
            self._kv[key] = (str(new_val), expires_at)
            return new_val

    def expire(self, key: str, seconds: int) -> bool:
        with self._lock:
            self._purge_if_expired(key)
            entry = self._kv.get(key)
            if entry is None:
                return False
            self._kv[key] = (entry[0], self._now + seconds)
            return True

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        if numkeys != 1 or len(keys_and_args) != 2:
            raise ValueError("FakeRedisStreams.eval expects 1 key and 1 arg")
        if not self._CAS_DEL_PATTERN.search(script):
            raise ValueError("Unsupported Lua script in FakeRedisStreams")
        key, expected = keys_and_args
        with self._lock:
            self._purge_if_expired(key)
            entry = self._kv.get(key)
            if entry is not None and entry[0] == expected:
                del self._kv[key]
                return 1
            return 0

    def pending_count(self, name: str, groupname: str) -> int:
        with self._lock:
            return len(self._groups[(name, groupname)]["pel"])

    def xlen(self, name: str) -> int:
        with self._lock:
            return len(self._streams.get(name, []))

    def xrange(self, name: str) -> list[tuple[str, dict[str, str]]]:
        with self._lock:
            return [(mid, dict(fields)) for mid, fields in self._streams.get(name, [])]


class WebhookWorkerComparisonTests(unittest.TestCase):
    """Compare baseline vs validated webhook workers on real reliability hazards."""

    STREAM = "webhooks:events"
    GROUP = "billing-workers"

    def _setup_redis(self) -> FakeRedisStreams:
        redis = FakeRedisStreams()
        redis.xgroup_create(self.STREAM, self.GROUP, mkstream=True)
        return redis

    def test_happy_path_both_workers(self) -> None:
        base_redis = self._setup_redis()
        base_calls: list[str] = []
        base_redis.xadd(self.STREAM, {"event_id": "evt-1", "amount": "4900"})
        base_worker = BaselineWebhookWorker(
            base_redis, self.STREAM, self.GROUP, "w1", lambda f: base_calls.append(f["event_id"])
        )
        self.assertEqual(base_worker.process_batch(), 1)
        self.assertEqual(base_calls, ["evt-1"])
        self.assertEqual(base_redis.pending_count(self.STREAM, self.GROUP), 0)

        val_redis = self._setup_redis()
        val_calls: list[str] = []
        val_redis.xadd(self.STREAM, {"event_id": "evt-1", "amount": "4900"})
        val_worker = ValidatedWebhookWorker(
            val_redis, self.STREAM, self.GROUP, "w1", lambda f: val_calls.append(f["event_id"])
        )
        stats = val_worker.process_batch()
        self.assertEqual(stats.succeeded, 1)
        self.assertEqual(val_calls, ["evt-1"])
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 0)

    def test_crash_during_handler_drops_event_in_baseline_vs_recovers_in_validated(self) -> None:
        # Baseline: premature XACK silently loses the event when downstream fails transiently.
        base_redis = self._setup_redis()
        base_redis.xadd(self.STREAM, {"event_id": "evt-crash-1"})
        base_attempts = 0
        base_delivered: list[str] = []

        def flaky_base(fields: dict[str, str]) -> None:
            nonlocal base_attempts
            base_attempts += 1
            if base_attempts == 1:
                raise ConnectionError("downstream 503")
            base_delivered.append(fields["event_id"])

        base_worker = BaselineWebhookWorker(base_redis, self.STREAM, self.GROUP, "w1", flaky_base)
        with self.assertRaises(ConnectionError):
            base_worker.process_batch()
        # Message was already ACKed before handler, so recovery sees 0 pending messages.
        self.assertEqual(base_redis.pending_count(self.STREAM, self.GROUP), 0)
        self.assertEqual(base_delivered, [])

        # Validated: keeps message in PEL, releases lease, and recovers via XAUTOCLAIM.
        val_redis = self._setup_redis()
        val_redis.xadd(self.STREAM, {"event_id": "evt-crash-1"})
        val_attempts = 0
        val_delivered: list[str] = []

        def flaky_val(fields: dict[str, str]) -> None:
            nonlocal val_attempts
            val_attempts += 1
            if val_attempts == 1:
                raise ConnectionError("downstream 503")
            val_delivered.append(fields["event_id"])

        w1 = ValidatedWebhookWorker(val_redis, self.STREAM, self.GROUP, "w1", flaky_val)
        first_stats = w1.process_batch()
        self.assertEqual(first_stats.retried, 1)
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 1)

        w2 = ValidatedWebhookWorker(val_redis, self.STREAM, self.GROUP, "w2", flaky_val)
        recovery_stats = w2.reclaim_and_process(min_idle_ms=0)
        self.assertEqual(recovery_stats.succeeded, 1)
        self.assertEqual(val_delivered, ["evt-crash-1"])
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 0)
        self.assertEqual(val_redis.get("webhook:idem:evt-crash-1"), "DONE")

    def test_crash_before_xack_after_handler_executes_once_in_validated(self) -> None:
        redis = self._setup_redis()
        redis.xadd(self.STREAM, {"event_id": "evt-xack-crash"})
        redis.inject_fault("xack", RuntimeError("process crashed before XACK"), on_call=1)
        delivered: list[str] = []

        w1 = ValidatedWebhookWorker(
            redis, self.STREAM, self.GROUP, "w1", lambda f: delivered.append(f["event_id"])
        )
        with self.assertRaises(RuntimeError):
            w1.process_batch()

        # Handler executed once, DONE was recorded, but message remains in PEL.
        self.assertEqual(delivered, ["evt-xack-crash"])
        self.assertEqual(redis.pending_count(self.STREAM, self.GROUP), 1)

        # Recovery worker sees DONE, skips side effect, and completes XACK cleanly.
        w2 = ValidatedWebhookWorker(
            redis, self.STREAM, self.GROUP, "w2", lambda f: delivered.append(f["event_id"])
        )
        stats = w2.reclaim_and_process(min_idle_ms=0)
        self.assertEqual(stats.deduplicated, 1)
        self.assertEqual(delivered, ["evt-xack-crash"])
        self.assertEqual(redis.pending_count(self.STREAM, self.GROUP), 0)

    def test_concurrent_worker_overlap_duplicates_in_baseline_vs_atomic_in_validated(self) -> None:
        # Baseline: two concurrent workers race past non-atomic GET and double-execute.
        base_redis = self._setup_redis()
        base_redis.xadd(self.STREAM, {"event_id": "evt-race"})
        base_redis.xadd(self.STREAM, {"event_id": "evt-race"})
        barrier = threading.Barrier(2, timeout=2.0)
        base_calls: list[str] = []
        calls_lock = threading.Lock()

        def slow_base_handler(fields: dict[str, str]) -> None:
            barrier.wait()
            with calls_lock:
                base_calls.append(fields["event_id"])

        bw1 = BaselineWebhookWorker(base_redis, self.STREAM, self.GROUP, "w1", slow_base_handler)
        bw2 = BaselineWebhookWorker(base_redis, self.STREAM, self.GROUP, "w2", slow_base_handler)
        t1 = threading.Thread(target=lambda: bw1.process_batch(count=1))
        t2 = threading.Thread(target=lambda: bw2.process_batch(count=1))
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertEqual(len(base_calls), 2, "Expected baseline race condition to duplicate side effect")

        # Validated: atomic SET NX EX claim ensures single execution across overlap.
        val_redis = self._setup_redis()
        val_redis.xadd(self.STREAM, {"event_id": "evt-race"})
        val_redis.xadd(self.STREAM, {"event_id": "evt-race"})
        entered_handler = threading.Event()
        release_handler = threading.Event()
        val_calls: list[str] = []

        def controlled_val_handler(fields: dict[str, str]) -> None:
            entered_handler.set()
            if not release_handler.wait(timeout=2.0):
                raise TimeoutError("Test release event timed out")
            with calls_lock:
                val_calls.append(fields["event_id"])

        vw1 = ValidatedWebhookWorker(val_redis, self.STREAM, self.GROUP, "w1", controlled_val_handler)
        vw2 = ValidatedWebhookWorker(val_redis, self.STREAM, self.GROUP, "w2", controlled_val_handler)

        w1_result: list[Any] = []
        t_w1 = threading.Thread(target=lambda: w1_result.append(vw1.process_batch(count=1)))
        t_w1.start()
        self.assertTrue(entered_handler.wait(timeout=2.0))

        # Worker 2 arrives while Worker 1 holds PROCESSING lease: must defer without executing or ACKing.
        w2_stats = vw2.process_batch(count=1)
        self.assertEqual(w2_stats.deferred, 1)
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 2)

        release_handler.set()
        t_w1.join(timeout=3.0)
        self.assertEqual(w1_result[0].succeeded, 1)

        # Once Worker 1 marks DONE, Worker 2 reclaims its deferred duplicate and safely ACKs it.
        reclaim_stats = vw2.reclaim_and_process(min_idle_ms=0)
        self.assertEqual(reclaim_stats.deduplicated, 1)
        self.assertEqual(val_calls, ["evt-race"])
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 0)

    def test_poison_pill_routed_to_dlq_after_max_retries(self) -> None:
        # Baseline loses poison pill with zero DLQ trace.
        base_redis = self._setup_redis()
        base_redis.xadd(self.STREAM, {"event_id": "evt-poison", "bad": "1"})
        base_worker = BaselineWebhookWorker(
            base_redis,
            self.STREAM,
            self.GROUP,
            "w1",
            lambda _f: (_ for _ in ()).throw(ValueError("malformed payload")),
        )
        with self.assertRaises(ValueError):
            base_worker.process_batch()
        self.assertEqual(base_redis.xlen(f"{self.STREAM}:dlq"), 0)

        # Validated retries up to max_retries=3 then escalates to DLQ and ACKs primary stream.
        val_redis = self._setup_redis()
        val_redis.xadd(self.STREAM, {"event_id": "evt-poison", "bad": "1"})
        attempts = 0

        def always_fail(_fields: dict[str, str]) -> None:
            nonlocal attempts
            attempts += 1
            raise ValueError("malformed payload")

        worker = ValidatedWebhookWorker(
            val_redis, self.STREAM, self.GROUP, "w1", always_fail, max_retries=3
        )
        s1 = worker.process_batch()
        s2 = worker.reclaim_and_process(min_idle_ms=0)
        s3 = worker.reclaim_and_process(min_idle_ms=0)

        self.assertEqual((s1.retried, s2.retried, s3.dead_lettered), (1, 1, 1))
        self.assertEqual(attempts, 3)
        self.assertEqual(val_redis.pending_count(self.STREAM, self.GROUP), 0)
        dlq_entries = val_redis.xrange(f"{self.STREAM}:dlq")
        self.assertEqual(len(dlq_entries), 1)
        self.assertEqual(dlq_entries[0][1]["event_id"], "evt-poison")
        self.assertEqual(dlq_entries[0][1]["attempts"], "3")

        # Duplicate replay of the dead-lettered event_id is safely deduplicated without re-running.
        val_redis.xadd(self.STREAM, {"event_id": "evt-poison", "bad": "1"})
        s4 = worker.process_batch()
        self.assertEqual(s4.deduplicated, 1)
        self.assertEqual(attempts, 3)

    def test_stale_lease_cas_prevents_stale_worker_unlocking_new_owner(self) -> None:
        redis = self._setup_redis()
        redis.xadd(self.STREAM, {"event_id": "evt-lease"})
        redis.xadd(self.STREAM, {"event_id": "evt-lease"})
        w1_started = threading.Event()
        w1_fail = threading.Event()

        def handler_router(fields: dict[str, str]) -> None:
            if not w1_started.is_set():
                w1_started.set()
                w1_fail.wait(timeout=2.0)
                raise ConnectionError("w1 timed out")

        w1 = ValidatedWebhookWorker(redis, self.STREAM, self.GROUP, "w1", handler_router, lease_ttl=5)
        t1 = threading.Thread(target=lambda: w1.process_batch(count=1))
        t1.start()
        self.assertTrue(w1_started.wait(timeout=2.0))

        # Lease expires while w1 stalls; w2 legitimately claims the lock.
        redis.advance_time(10.0)
        w2_lock_acquired = redis.set("webhook:idem:evt-lease", "PROCESSING:w2:fresh", nx=True, ex=30)
        self.assertTrue(w2_lock_acquired)

        # w1 wakes up, fails, and attempts CAS lock release: must NOT delete w2's lease.
        w1_fail.set()
        t1.join(timeout=3.0)
        self.assertEqual(redis.get("webhook:idem:evt-lease"), "PROCESSING:w2:fresh")


if __name__ == "__main__":
    unittest.main()
