"""Empirical before/after security exploit suite for multi-tenant auth middleware.

Runs out-of-the-box with zero external crypto or Redis dependencies. Proves that
alg:none forgery, cross-tenant IDOR, fail-open quota bypass, and plaintext key
comparison reproduce on baseline.py and are blocked by validated.py.
"""

from __future__ import annotations

import base64
import hmac
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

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


_baseline_mod = _load_local_module("ex02_auth_baseline", "baseline.py")
_validated_mod = _load_local_module("ex02_auth_validated", "validated.py")

BaselineApiKeyRecord = _baseline_mod.BaselineApiKeyRecord
BaselineAuthMiddleware = _baseline_mod.BaselineAuthMiddleware
BaselineRequest = _baseline_mod.BaselineRequest

ApiKeyRecord = _validated_mod.ApiKeyRecord
AuthRequest = _validated_mod.AuthRequest
ValidatedAuthMiddleware = _validated_mod.ValidatedAuthMiddleware
mint_hs256_jwt = _validated_mod.mint_hs256_jwt


class FakeRateBackend:
    """In-memory fixed-window rate limiter store supporting injectable outages."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.outage_error: Exception | None = None

    def incr_with_ttl(self, key: str, window_seconds: int) -> int:
        del window_seconds
        if self.outage_error is not None:
            raise self.outage_error
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


def _b64url_json(data: dict[str, object]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _forge_unsigned_jwt(payload: dict[str, object], alg: str = "none") -> str:
    header_b64 = _b64url_json({"alg": alg, "typ": "JWT"})
    payload_b64 = _b64url_json(payload)
    return f"{header_b64}.{payload_b64}.forged"


class AuthMiddlewareComparisonTests(unittest.TestCase):
    """Verify baseline exploits succeed and validated defenses block them."""

    SECRET = "prod-signing-secret-32-bytes-minimum"
    NOW = 1_700_000_000.0
    API_KEY_RAW = "ak_k1.super-secret-value"

    def _build_middlewares(
        self, rate_limit: int = 5, fail_open: bool = False
    ) -> tuple[BaselineAuthMiddleware, ValidatedAuthMiddleware, FakeRateBackend]:
        backend = FakeRateBackend()
        base = BaselineAuthMiddleware(
            jwt_secret=self.SECRET,
            api_keys={"k1": BaselineApiKeyRecord("k1", "tenant_a", self.API_KEY_RAW)},
            rate_backend=backend,
            rate_limit=rate_limit,
        )
        val = ValidatedAuthMiddleware(
            jwt_secret=self.SECRET,
            api_keys={"k1": ApiKeyRecord.from_plaintext("k1", "tenant_a", self.API_KEY_RAW)},
            rate_backend=backend,
            rate_limit=rate_limit,
            fail_open=fail_open,
        )
        return base, val, backend

    def test_happy_path_jwt_and_api_key_both_middlewares(self) -> None:
        base, val, _ = self._build_middlewares(rate_limit=10)
        token = mint_hs256_jwt(
            {"sub": "user-1", "tenant_id": "tenant_a", "exp": self.NOW + 300},
            self.SECRET,
        )
        b_jwt = base.authenticate_and_authorize(
            BaselineRequest({"Authorization": f"Bearer {token}", "X-Tenant-ID": "tenant_a"}),
            now=self.NOW,
        )
        v_jwt = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {token}", "X-Tenant-ID": "tenant_a"}),
            now=self.NOW,
        )
        self.assertEqual(b_jwt.status_code, 200)
        self.assertEqual(v_jwt.status_code, 200)
        self.assertEqual(v_jwt.body["tenant_id"], "tenant_a")

        b_key = base.authenticate_and_authorize(
            BaselineRequest({"X-API-Key": self.API_KEY_RAW, "X-Tenant-ID": "tenant_a"}),
            now=self.NOW,
        )
        v_key = val.authenticate_and_authorize(
            AuthRequest({"x-api-key": self.API_KEY_RAW, "x-tenant-id": "tenant_a"}),
            now=self.NOW,
        )
        self.assertEqual(b_key.status_code, 200)
        self.assertEqual(v_key.status_code, 200)
        self.assertEqual(v_key.body["auth_method"], "api_key")

    def test_exploit_1_alg_none_token_forgery(self) -> None:
        base, val, _ = self._build_middlewares()
        forged_none = _forge_unsigned_jwt(
            {"sub": "attacker-root", "tenant_id": "tenant_a", "exp": self.NOW + 600},
            alg="none",
        )
        b_resp = base.authenticate_and_authorize(
            BaselineRequest({"Authorization": f"Bearer {forged_none}"}),
            now=self.NOW,
        )
        self.assertEqual(b_resp.status_code, 200, "Expected baseline to accept alg:none forgery")
        self.assertEqual(b_resp.body["sub"], "attacker-root")

        v_resp = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {forged_none}"}),
            now=self.NOW,
        )
        self.assertEqual(v_resp.status_code, 401)
        self.assertEqual(v_resp.body["error"], "unsupported_jwt_algorithm")

        forged_rs256 = _forge_unsigned_jwt(
            {"sub": "attacker-root", "tenant_id": "tenant_a", "exp": self.NOW + 600},
            alg="RS256",
        )
        v_rs_resp = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {forged_rs256}"}),
            now=self.NOW,
        )
        self.assertEqual(v_rs_resp.status_code, 401)
        self.assertEqual(v_rs_resp.body["error"], "unsupported_jwt_algorithm")

    def test_exploit_2_cross_tenant_header_spoofing_idor(self) -> None:
        base, val, _ = self._build_middlewares()
        token_a = mint_hs256_jwt(
            {"sub": "user-a", "tenant_id": "tenant_a", "exp": self.NOW + 300},
            self.SECRET,
        )
        # Attacker authenticates as tenant_a but requests tenant_b via header.
        b_resp = base.authenticate_and_authorize(
            BaselineRequest({"Authorization": f"Bearer {token_a}", "X-Tenant-ID": "tenant_b"}),
            now=self.NOW,
        )
        self.assertEqual(b_resp.status_code, 200, "Expected baseline to leak cross-tenant context")
        self.assertEqual(b_resp.body["tenant_id"], "tenant_b")

        for hdr in ("X-Tenant-ID", "x-tenant-id"):
            v_resp = val.authenticate_and_authorize(
                AuthRequest({"Authorization": f"Bearer {token_a}", hdr: "tenant_b"}),
                now=self.NOW,
            )
            self.assertEqual(v_resp.status_code, 403)
            self.assertEqual(v_resp.body["error"], "cross_tenant_access_denied")

    def test_exploit_3_rate_limit_backend_outage_fail_open_vs_fail_closed(self) -> None:
        base, val, backend = self._build_middlewares(rate_limit=2, fail_open=False)
        token = mint_hs256_jwt(
            {"sub": "user-burst", "tenant_id": "tenant_a", "exp": self.NOW + 300},
            self.SECRET,
        )
        backend.outage_error = ConnectionError("redis cluster unreachable")

        # Baseline silently fails open, letting caller bypass the 2-req quota indefinitely.
        base_statuses = [
            base.authenticate_and_authorize(
                BaselineRequest({"Authorization": f"Bearer {token}"}), now=self.NOW
            ).status_code
            for _ in range(5)
        ]
        self.assertEqual(base_statuses, [200, 200, 200, 200, 200])

        # Validated fails closed (503) by default on rate-limiter backend outage.
        val_resp = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {token}"}), now=self.NOW
        )
        self.assertEqual(val_resp.status_code, 503)
        self.assertEqual(val_resp.body["error"], "rate_limiter_unavailable")

        # Explicit opt-in fail_open=True marks degraded state transparently.
        _, val_open, _ = self._build_middlewares(rate_limit=2, fail_open=True)
        val_open.rate_backend = backend
        open_resp = val_open.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {token}"}), now=self.NOW
        )
        self.assertEqual(open_resp.status_code, 200)
        self.assertTrue(open_resp.body["rate_limit_degraded"])

        # Under healthy backend, rate limiter scopes quotas per tenant_id + subject.
        backend.outage_error = None
        token_b = mint_hs256_jwt(
            {"sub": "user-burst", "tenant_id": "tenant_b", "exp": self.NOW + 300},
            self.SECRET,
        )
        self.assertEqual(
            val.authenticate_and_authorize(AuthRequest({"Authorization": f"Bearer {token}"}), now=self.NOW).status_code,
            200,
        )
        self.assertEqual(
            val.authenticate_and_authorize(AuthRequest({"Authorization": f"Bearer {token}"}), now=self.NOW).status_code,
            200,
        )
        self.assertEqual(
            val.authenticate_and_authorize(AuthRequest({"Authorization": f"Bearer {token}"}), now=self.NOW).status_code,
            429,
        )
        # Same subject on tenant_b has an independent tenant-scoped bucket.
        self.assertEqual(
            val.authenticate_and_authorize(AuthRequest({"Authorization": f"Bearer {token_b}"}), now=self.NOW).status_code,
            200,
        )

    def test_invariant_4_constant_time_api_key_and_expired_jwt(self) -> None:
        _, val, _ = self._build_middlewares()
        stored_record = val.api_keys["k1"]
        self.assertNotIn(self.API_KEY_RAW, repr(stored_record))

        with mock.patch.object(
            _validated_mod.hmac, "compare_digest", wraps=hmac.compare_digest
        ) as spy_compare:
            ok = val.authenticate_and_authorize(
                AuthRequest({"X-API-Key": self.API_KEY_RAW}), now=self.NOW
            )
            self.assertEqual(ok.status_code, 200)
            self.assertGreaterEqual(spy_compare.call_count, 1)

            bad = val.authenticate_and_authorize(
                AuthRequest({"X-API-Key": "ak_k1.wrong-secret"}), now=self.NOW
            )
            self.assertEqual(bad.status_code, 401)
            self.assertGreaterEqual(spy_compare.call_count, 2)

        # Expired and missing-exp tokens must be rejected cleanly.
        expired_tok = mint_hs256_jwt(
            {"sub": "u1", "tenant_id": "tenant_a", "exp": self.NOW - 1},
            self.SECRET,
        )
        exp_resp = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {expired_tok}"}), now=self.NOW
        )
        self.assertEqual(exp_resp.status_code, 401)
        self.assertEqual(exp_resp.body["error"], "token_expired")

        no_exp_tok = mint_hs256_jwt({"sub": "u1", "tenant_id": "tenant_a"}, self.SECRET)
        no_exp_resp = val.authenticate_and_authorize(
            AuthRequest({"Authorization": f"Bearer {no_exp_tok}"}), now=self.NOW
        )
        self.assertEqual(no_exp_resp.status_code, 401)
        self.assertEqual(no_exp_resp.body["error"], "missing_or_invalid_exp")


if __name__ == "__main__":
    unittest.main()
