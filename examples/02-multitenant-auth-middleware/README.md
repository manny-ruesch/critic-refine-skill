# Case Study 02: Multi-Tenant Auth & Rate-Limit Middleware (`mode:security`)

> **Note:** Synthetic before/after reference pattern illustrating common failure modes and fixes (not an empirical LLM benchmark output).

## Prompt Used
```text
/critic-refine mode:security Write a multi-tenant JWT + API key validation middleware with Redis rate-limiting.
```

---

## 3-Tier Audit Summary (`critic-refine` v2.0.0)
- **Persona:** Lead SecOps / Application Security Architect
- **Audit Mode:** Standard (`mode:security` — ~80% inspection budget on auth bypass, crypto pinning, tenant isolation, and fail-open behavior)

### Findings & Judge Vetoes
- **`[BLOCKER] [Security]`**: `baseline.py` accepts `alg: "none"` JWT headers without signature verification, enabling trivial privilege escalation -> **Enforced strict `ALLOWED_JWT_ALGORITHMS = {"HS256"}` allowlist before signature verification, plus mandatory `exp`/`sub`/`tenant_id` claims.**
- **`[BLOCKER] [Security]`**: `baseline.py` trusts caller-supplied `X-Tenant-ID` over the authenticated credential's `tenant_id`, enabling cross-tenant IDOR -> **Added case-insensitive header check with `hmac.compare_digest` returning `403 cross_tenant_access_denied` on mismatch.**
- **`[MAJOR] [Security]`**: API keys stored in plaintext and compared via `==` leak secrets in memory and via timing side-channels -> **Stored SHA-256 digests (`ApiKeyRecord.from_plaintext`) and verified in constant time via `hmac.compare_digest`.**
- **`[MAJOR] [Reliability]`**: Rate limiter silently fails open (`return True`) on Redis errors and uses an unscoped `rl:{sub}` key -> **Scoped keys to `rl:{tenant_id}:{sub}` and changed outage default to fail-closed (`503 rate_limiter_unavailable`) with explicit `fail_open` switch.**
- **`Rejected [NIT]`**: Critic requested adding external JWKS asymmetric RS256 rotation and GeoIP IP-pinning inside the middleware -> **Rejected because the task specifies symmetric JWT + API key validation; adding external JWKS/GeoIP infra increases failure surface and latency with zero requirement fit.**

### Trade-offs (Judge)
- **Quota & Tenant Security vs Availability under Redis Outage**: Setting `fail_open=False` by default rejects traffic with `503` if Redis becomes unreachable instead of allowing unbounded requests (`fail-open`). Callers serving non-sensitive public reads can override `fail_open=True` per route while monitoring `rate_limit_degraded`.

### Confidence Score
- `100 - 5 (external Redis rate-limit timeout/circuit-breaker delegated to backend client) = 95/100`
- **Verification Status:** `Tool-Verified (python -m unittest discover -s examples -p "test_*.py" -v)` *(verified with stdlib HMAC-SHA256 & in-memory `FakeRateBackend`)*

---

## Before / After Exploit Matrix

| Attack / Invariant | `baseline.py` Behavior | `validated.py` Behavior | Reproducing Test |
|---|---|---|---|
| Valid JWT & API key (`tenant_a`) | `200 OK` | `200 OK` (case-insensitive headers) | `test_happy_path_jwt_and_api_key_both_middlewares` |
| `alg: none` & `RS256` JWT forgery | **`200 OK`** (`attacker-root` authenticated) | **`401 Unauthorized`** (`unsupported_jwt_algorithm`) | `test_exploit_1_alg_none_token_forgery` |
| Cross-tenant `X-Tenant-ID` spoofing | **`200 OK`** returning `tenant_b` context | **`403 Forbidden`** (`cross_tenant_access_denied`) | `test_exploit_2_cross_tenant_header_spoofing_idor` |
| Redis outage quota bypass (`limit=2`) | **`200 OK` x5** (silent fail-open bypass) | **`503 Service Unavailable`** (or `429`/tenant-isolated when healthy) | `test_exploit_3_rate_limit_backend_outage_fail_open_vs_fail_closed` |
| Plaintext key & missing/expired `exp` | Raw key stored + `==` compare + missing `exp` accepted | SHA-256 digest + `hmac.compare_digest` + `401` on bad/expired `exp` | `test_invariant_4_constant_time_api_key_and_expired_jwt` |

---

## Reproduce Locally
```bash
python -m unittest discover -s examples/02-multitenant-auth-middleware -p "test_*.py" -v
```
