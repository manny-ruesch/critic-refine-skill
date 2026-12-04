# Case Study 01: Crash-Safe Idempotent Webhook Worker (Redis Streams)

> **Note:** Synthetic before/after reference pattern illustrating common failure modes and fixes (not an empirical LLM benchmark output).

## Prompt Used
```text
/critic-refine Design an idempotent webhook ingestion worker in Python using Redis Streams that survives mid-batch crashes and concurrent worker retries without duplicate downstream side effects.
```

---

## 3-Tier Audit Summary (`critic-refine` v2.0.0)
- **Persona:** Principal Distributed Systems Engineer
- **Audit Mode:** Standard

### Findings Intercepted
- **`[BLOCKER] [Concurrency]`**: Non-atomic `GET` + `SET` idempotency check in `baseline.py` permits a TOCTOU race when two workers process overlapping deliveries for the same `event_id` -> **Replaced with atomic `SET webhook:idem:<event_id> PROCESSING:<owner> NX EX <lease_ttl>` claim.**
- **`[BLOCKER] [Reliability]`**: Calling `XACK` before durable handler execution silently loses messages whenever the downstream call fails -> **Deferred `XACK` strictly until after `STATE_DONE` or DLQ persistence succeeds.**
- **`[MAJOR] [Reliability]`**: No bounded retry threshold or Dead-Letter Queue lets poison payloads loop indefinitely or vanish silently -> **Added Redis `INCR` retry counter with structured `XADD` escalation to `<stream>:dlq` and `STATE_DLQ` deduplication.**
- **`[MAJOR] [Concurrency]`**: Naive `DELETE` on failure after a slow handler stalls past `lease_ttl` would delete another worker's fresh lease -> **Protected release via owner-checked Lua CAS (`EVAL` `RELEASE_IF_OWNER_LUA`).**

### Trade-offs (Judge)
- **At-Most-Once Concurrent Guard vs Lease Latency on Hard Worker Crash**: If a worker process receives `SIGKILL` mid-handler, the message waits `lease_ttl` (30s) before a reclaiming worker re-attempts execution. This prevents immediate duplicate execution during slow downstream calls, trading bounded recovery lag for overlap safety.

### Confidence Score
- `100 - 5 (Redis AOF/replication durability assumed in production) = 95/100`
- **Verification Status:** `Tool-Verified (python -m unittest discover -s examples -p "test_*.py" -v)` *(verified against an in-memory `FakeRedisStreams` test double; no live Redis daemon required)*

---

## Before / After Defect Matrix

| Scenario | `baseline.py` Behavior | `validated.py` Behavior | Reproducing Test |
|---|---|---|---|
| Happy path delivery | Executes once, ACKs | Executes once, records `DONE`, ACKs | `test_happy_path_both_workers` |
| Transient crash inside `handler` | `XACK` already cleared PEL -> **event silently dropped** | Releases CAS lease, leaves in PEL, `XAUTOCLAIM` recovers -> **executed once** | `test_crash_during_handler_drops_event_in_baseline_vs_recovers_in_validated` |
| Crash right before `XACK` | N/A (acked early) or duplicate if set late | `DONE` already persisted -> recovery ACKs without re-running | `test_crash_before_xack_after_handler_executes_once_in_validated` |
| Concurrent duplicate delivery | **2 executions** (TOCTOU race on `GET`) | **1 execution** (2nd worker defers on `PROCESSING:` then ACKs `DONE`) | `test_concurrent_worker_overlap_duplicates_in_baseline_vs_atomic_in_validated` |
| Poison payload (`ValueError`) | Silently dropped (`0` DLQ entries) | Retries `max_retries=3`, escalates to DLQ, ACKs primary | `test_poison_pill_routed_to_dlq_after_max_retries` |
| Stale worker wakes after lease TTL | Overwrites/deletes lock blindly | Lua CAS `EVAL` refuses to delete new owner's lock | `test_stale_lease_cas_prevents_stale_worker_unlocking_new_owner` |

---

## Token & Latency Overhead Note (Illustrative Estimate)
- *Illustrative estimate (not live-benchmarked):* Standard `critic-refine` adds ~1.5x–2.5x output/thinking tokens and ~1 extra LLM reasoning pass (~3–8s depending on model) compared to single-pass generation.
- For high-stakes ingestion workers, that extra pass eliminated 4 concurrency/reliability defects that typically cost hours of post-incident duplicate billing cleanup.

## Reproduce Locally
```bash
python -m unittest discover -s examples/01-idempotent-webhook-worker -p "test_*.py" -v
```
