"""First-draft Redis Streams webhook worker (pre-audit baseline).

Represents a typical plausible LLM initial implementation: clean happy path,
but vulnerable to check-then-act duplicate execution under worker overlap,
message loss from premature XACK before durable completion, and silent drops
with no dead-letter queue for poison payloads.
"""

from __future__ import annotations

from typing import Any, Callable


class BaselineWebhookWorker:
    """Naive Redis Streams webhook consumer with subtle reliability defects."""

    def __init__(
        self,
        redis_client: Any,
        stream: str,
        group: str,
        consumer: str,
        handler: Callable[[dict[str, str]], None],
        idempotency_ttl: int = 86_400,
    ) -> None:
        self.redis = redis_client
        self.stream = stream
        self.group = group
        self.consumer = consumer
        self.handler = handler
        self.idempotency_ttl = idempotency_ttl

    def process_batch(self, count: int = 10) -> int:
        """Read and process up to `count` new messages from the stream."""
        batches = self.redis.xreadgroup(
            self.group,
            self.consumer,
            {self.stream: ">"},
            count=count,
        )
        if not batches:
            return 0

        processed = 0
        for _stream_name, messages in batches:
            for msg_id, fields in messages:
                event_id = fields["event_id"]
                idem_key = f"webhook:done:{event_id}"

                # DEFECT 1 (TOCTOU race): non-atomic GET before side effect.
                # Concurrent deliveries for the same event_id both pass this check.
                if self.redis.get(idem_key) is not None:
                    self.redis.xack(self.stream, self.group, msg_id)
                    continue

                # DEFECT 2 (Unsafe XACK ordering): acknowledging before durable
                # completion causes silent message loss if handler crashes.
                self.redis.xack(self.stream, self.group, msg_id)

                # DEFECT 3 (No bounded retry / no DLQ): failures raise out of the
                # batch or vanish because the message was already acknowledged.
                self.handler(fields)
                self.redis.set(idem_key, "1", ex=self.idempotency_ttl)
                processed += 1

        return processed
