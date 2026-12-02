"""Hardened Redis Streams webhook worker produced via critic-refine v2.0.0.

Fixes the baseline defects with:
1. Atomic idempotency claim (`SET ... NX EX`) and explicit PROCESSING/DONE/DLQ states.
2. Crash-safe ordering: `XACK` only runs after `DONE` or DLQ routing succeeds.
3. Bounded retries tracked in Redis with Dead-Letter Queue (`XADD`) escalation.
4. Owner-checked CAS lock release (`EVAL`) so expired leases never break new owners.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Protocol


RELEASE_IF_OWNER_LUA = (
    'if redis.call("get", KEYS[1]) == ARGV[1] then '
    'return redis.call("del", KEYS[1]) '
    "else return 0 end"
)

STATE_DONE = "DONE"
STATE_DLQ = "DLQ"
PROCESSING_PREFIX = "PROCESSING:"


class RedisStreamsClient(Protocol):
    """Minimal subset of redis-py Streams + KV operations required by the worker."""

    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]: ...

    def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str = "0-0",
        count: int | None = None,
    ) -> tuple[str, list[tuple[str, dict[str, str]]], list[str]]: ...

    def xack(self, name: str, groupname: str, *ids: str) -> int: ...

    def xadd(self, name: str, fields: dict[str, str]) -> str: ...

    def get(self, key: str) -> str | None: ...

    def set(
        self, key: str, value: str, nx: bool = False, ex: int | None = None
    ) -> bool: ...

    def incr(self, key: str) -> int: ...

    def expire(self, key: str, seconds: int) -> bool: ...

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int: ...


@dataclass(frozen=True)
class BatchStats:
    """Deterministic counters returned per batch/recovery invocation."""

    succeeded: int = 0
    deduplicated: int = 0
    deferred: int = 0
    retried: int = 0
    dead_lettered: int = 0


class ValidatedWebhookWorker:
    """Crash-safe, idempotent Redis Streams webhook consumer with bounded DLQ."""

    def __init__(
        self,
        redis_client: RedisStreamsClient,
        stream: str,
        group: str,
        consumer: str,
        handler: Callable[[dict[str, str]], None],
        dlq_stream: str | None = None,
        max_retries: int = 3,
        lease_ttl: int = 30,
        idempotency_ttl: int = 86_400,
    ) -> None:
        if max_retries < 1:
            raise ValueError("max_retries must be >= 1")
        if lease_ttl < 1 or idempotency_ttl < 1:
            raise ValueError("TTL values must be >= 1 second")

        self.redis = redis_client
        self.stream = stream
        self.group = group
        self.consumer = consumer
        self.handler = handler
        self.dlq_stream = dlq_stream or f"{stream}:dlq"
        self.max_retries = max_retries
        self.lease_ttl = lease_ttl
        self.idempotency_ttl = idempotency_ttl

    def process_batch(self, count: int = 10) -> BatchStats:
        """Consume newly delivered messages from the stream."""
        batches = self.redis.xreadgroup(
            self.group,
            self.consumer,
            {self.stream: ">"},
            count=count,
        )
        messages: list[tuple[str, dict[str, str]]] = []
        for _stream_name, batch_msgs in batches:
            messages.extend(batch_msgs)
        return self._process_messages(messages)

    def reclaim_and_process(self, min_idle_ms: int = 0, count: int = 10) -> BatchStats:
        """Reclaim stalled PEL messages via XAUTOCLAIM and safely re-process them."""
        _next_id, messages, _deleted = self.redis.xautoclaim(
            self.stream,
            self.group,
            self.consumer,
            min_idle_time=min_idle_ms,
            start_id="0-0",
            count=count,
        )
        return self._process_messages(messages)

    def _process_messages(self, messages: list[tuple[str, dict[str, str]]]) -> BatchStats:
        stats = {"succeeded": 0, "deduplicated": 0, "deferred": 0, "retried": 0, "dead_lettered": 0}
        for msg_id, fields in messages:
            outcome = self._handle_one(msg_id, fields)
            stats[outcome] += 1
        return BatchStats(**stats)

    def _handle_one(self, msg_id: str, fields: dict[str, str]) -> str:
        event_id = fields.get("event_id", "").strip()
        if not event_id:
            self._route_to_dlq(msg_id, fields, "missing event_id", attempts=1)
            self.redis.xack(self.stream, self.group, msg_id)
            return "dead_lettered"

        idem_key = f"webhook:idem:{event_id}"
        retry_key = f"webhook:retries:{event_id}"
        owner_token = f"{PROCESSING_PREFIX}{self.consumer}:{uuid.uuid4().hex}"

        # Atomic claim prevents concurrent workers from executing the same event_id.
        acquired = self.redis.set(idem_key, owner_token, nx=True, ex=self.lease_ttl)
        if not acquired:
            current_state = self.redis.get(idem_key)
            if current_state in (STATE_DONE, STATE_DLQ):
                self.redis.xack(self.stream, self.group, msg_id)
                return "deduplicated"
            if current_state is not None and current_state.startswith(PROCESSING_PREFIX):
                # Another worker holds an active lease; leave pending until done or lease expiry.
                return "deferred"
            # Lease expired between SET NX and GET: attempt one immediate re-claim.
            if not self.redis.set(idem_key, owner_token, nx=True, ex=self.lease_ttl):
                return "deferred"

        try:
            self.handler(fields)
        except Exception as exc:
            # Release claim ONLY if this worker still owns the active lease token.
            self.redis.eval(RELEASE_IF_OWNER_LUA, 1, idem_key, owner_token)
            attempts = self.redis.incr(retry_key)
            self.redis.expire(retry_key, self.idempotency_ttl)

            if attempts >= self.max_retries:
                self._route_to_dlq(msg_id, fields, repr(exc), attempts=attempts)
                self.redis.set(idem_key, STATE_DLQ, ex=self.idempotency_ttl)
                self.redis.xack(self.stream, self.group, msg_id)
                return "dead_lettered"
            return "retried"

        # Mark DONE before XACK so crash on XACK never triggers duplicate execution.
        self.redis.set(idem_key, STATE_DONE, ex=self.idempotency_ttl)
        self.redis.xack(self.stream, self.group, msg_id)
        return "succeeded"

    def _route_to_dlq(
        self, msg_id: str, fields: dict[str, str], error: str, attempts: int
    ) -> None:
        self.redis.xadd(
            self.dlq_stream,
            {
                "event_id": fields.get("event_id", ""),
                "original_msg_id": msg_id,
                "attempts": str(attempts),
                "error": error,
                "payload": json.dumps(fields, sort_keys=True),
            },
        )
