"""First-draft multi-tenant JWT + API key auth middleware (pre-audit baseline).

Represents a plausible initial implementation with realistic security flaws:
1. Unpinned JWT algorithm handling that accepts `alg: none` without a signature.
2. Trusting caller-supplied `X-Tenant-ID` without binding to token/key tenant_id (IDOR).
3. Plaintext API key comparison using `==` (timing side-channel).
4. Silent fail-open rate limiter on Redis backend outage and unscoped key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


@dataclass(frozen=True)
class BaselineRequest:
    headers: dict[str, str] = field(default_factory=dict)
    path: str = "/v1/resource"


@dataclass(frozen=True)
class BaselineResponse:
    status_code: int
    body: dict[str, Any]


@dataclass(frozen=True)
class BaselineApiKeyRecord:
    key_id: str
    tenant_id: str
    raw_key: str
    active: bool = True


class BaselineAuthMiddleware:
    """Naive multi-tenant authentication and rate-limiting middleware."""

    def __init__(
        self,
        jwt_secret: str,
        api_keys: dict[str, BaselineApiKeyRecord],
        rate_backend: Any,
        rate_limit: int = 5,
        window_seconds: int = 60,
    ) -> None:
        self.jwt_secret = jwt_secret.encode("utf-8")
        self.api_keys = api_keys
        self.rate_backend = rate_backend
        self.rate_limit = rate_limit
        self.window_seconds = window_seconds

    def authenticate_and_authorize(
        self, request: BaselineRequest, now: float | None = None
    ) -> BaselineResponse:
        current_time = time.time() if now is None else now
        auth_header = request.headers.get("Authorization", "")
        api_key = request.headers.get("X-API-Key", "")

        principal_sub: str | None = None
        principal_tenant: str | None = None

        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer ") :].strip()
            claims = self._verify_jwt_naive(token, current_time)
            if claims is None:
                return BaselineResponse(401, {"error": "invalid_token"})
            principal_sub = str(claims.get("sub", ""))
            principal_tenant = str(claims.get("tenant_id", ""))
        elif api_key:
            record = self._verify_api_key_naive(api_key)
            if record is None:
                return BaselineResponse(401, {"error": "invalid_api_key"})
            principal_sub = f"key:{record.key_id}"
            principal_tenant = record.tenant_id
        else:
            return BaselineResponse(401, {"error": "missing_credentials"})

        # DEFECT 2 (Cross-tenant IDOR): Caller header overrides authenticated tenant_id.
        requested_tenant = request.headers.get("X-Tenant-ID")
        effective_tenant = requested_tenant or principal_tenant

        # DEFECT 4 (Fail-open & unscoped key): Outage silently bypasses quota.
        if not self._allow_request_naive(principal_sub):
            return BaselineResponse(429, {"error": "rate_limit_exceeded"})

        return BaselineResponse(
            200,
            {"sub": principal_sub, "tenant_id": effective_tenant, "path": request.path},
        )

    def _verify_jwt_naive(self, token: str, current_time: float) -> dict[str, Any] | None:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        try:
            header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
            payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        except Exception:
            return None

        alg = str(header.get("alg", ""))
        # DEFECT 1 (Unpinned algorithm): accepts unsigned `alg: none` tokens.
        if alg == "none":
            return payload if isinstance(payload, dict) else None

        if alg != "HS256":
            return None

        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected = base64.urlsafe_b64encode(
            hmac.new(self.jwt_secret, signing_input, hashlib.sha256).digest()
        ).rstrip(b"=").decode("ascii")
        if parts[2] != expected:
            return None

        exp = payload.get("exp")
        if exp is not None and current_time >= float(exp):
            return None
        return payload

    def _verify_api_key_naive(self, presented_key: str) -> BaselineApiKeyRecord | None:
        for record in self.api_keys.values():
            # DEFECT 3 (Timing side-channel): non-constant-time plaintext `==`.
            if record.active and presented_key == record.raw_key:
                return record
        return None

    def _allow_request_naive(self, subject: str) -> bool:
        key = f"rl:{subject}"
        try:
            count = int(self.rate_backend.incr_with_ttl(key, self.window_seconds))
            return count <= self.rate_limit
        except Exception:
            # DEFECT 4: Silent fail-open lets attacker bypass quotas during Redis outages.
            return True
