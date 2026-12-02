"""Hardened multi-tenant JWT + API key auth middleware (`critic-refine mode:security` v2.0).

Mitigates all baseline vulnerabilities using Python stdlib cryptography primitives:
1. Strict HS256 JWT allowlist (rejects `alg: none` and unknown algorithms before verifying)
   plus mandatory `sub`, `tenant_id`, `exp` (and optional `nbf`) validation.
2. Constant-time SHA-256 digest verification via `hmac.compare_digest` for API keys.
3. Strict cryptographic tenant binding: mismatched `X-Tenant-ID` returns `403`.
4. Tenant-scoped rate limiter with explicit fail-closed default (`503`) on backend outage.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol


_DUMMY_SHA256_HEX = "0" * 64


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment:
        raise ValueError("Empty base64url segment")
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def mint_hs256_jwt(payload: dict[str, Any], secret: str) -> str:
    """Create a standard HS256 JWT (used by callers/tests without external deps)."""
    header_b64 = _b64url_encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def _get_header_ci(headers: dict[str, str], target: str) -> str | None:
    target_lower = target.lower()
    for name, value in headers.items():
        if name.lower() == target_lower:
            return value
    return None


class RateLimitBackend(Protocol):
    """Minimal atomic fixed-window rate-limit store interface."""

    def incr_with_ttl(self, key: str, window_seconds: int) -> int: ...


@dataclass(frozen=True)
class AuthRequest:
    headers: dict[str, str] = field(default_factory=dict)
    path: str = "/v1/resource"


@dataclass(frozen=True)
class AuthResponse:
    status_code: int
    body: dict[str, Any]


@dataclass(frozen=True)
class ApiKeyRecord:
    """Stores only the SHA-256 digest of an API key secret, never plaintext."""

    key_id: str
    tenant_id: str
    secret_sha256_hex: str
    active: bool = True

    @classmethod
    def from_plaintext(
        cls, key_id: str, tenant_id: str, raw_key: str, active: bool = True
    ) -> ApiKeyRecord:
        digest_hex = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        return cls(
            key_id=key_id,
            tenant_id=tenant_id,
            secret_sha256_hex=digest_hex,
            active=active,
        )


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    subject: str
    tenant_id: str
    auth_method: str


class ValidatedAuthMiddleware:
    """Security-hardened multi-tenant authentication & rate-limit middleware."""

    ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})

    def __init__(
        self,
        jwt_secret: str,
        api_keys: dict[str, ApiKeyRecord],
        rate_backend: RateLimitBackend,
        rate_limit: int = 5,
        window_seconds: int = 60,
        fail_open: bool = False,
        clock_skew_seconds: int = 0,
    ) -> None:
        if not jwt_secret:
            raise ValueError("jwt_secret must be non-empty")
        if rate_limit < 1 or window_seconds < 1:
            raise ValueError("rate_limit and window_seconds must be >= 1")

        self.jwt_secret = jwt_secret.encode("utf-8")
        self.api_keys = api_keys
        self.rate_backend = rate_backend
        self.rate_limit = rate_limit
        self.window_seconds = window_seconds
        self.fail_open = fail_open
        self.clock_skew_seconds = clock_skew_seconds

    def authenticate_and_authorize(
        self, request: AuthRequest, now: float | None = None
    ) -> AuthResponse:
        current_time = time.time() if now is None else now
        principal, auth_error = self._authenticate(request, current_time)
        if principal is None:
            return AuthResponse(401, {"error": auth_error})

        # Case-insensitive X-Tenant-ID check prevents header-casing bypasses and IDOR.
        requested_tenant = _get_header_ci(request.headers, "X-Tenant-ID")
        if requested_tenant is not None:
            normalized = requested_tenant.strip()
            if not normalized or not hmac.compare_digest(
                normalized.encode("utf-8"), principal.tenant_id.encode("utf-8")
            ):
                return AuthResponse(403, {"error": "cross_tenant_access_denied"})

        allowed, degraded = self._check_rate_limit(principal)
        if degraded and not self.fail_open:
            return AuthResponse(503, {"error": "rate_limiter_unavailable"})
        if not allowed:
            return AuthResponse(429, {"error": "rate_limit_exceeded"})

        return AuthResponse(
            200,
            {
                "sub": principal.subject,
                "tenant_id": principal.tenant_id,
                "auth_method": principal.auth_method,
                "rate_limit_degraded": degraded,
                "path": request.path,
            },
        )

    def _authenticate(
        self, request: AuthRequest, current_time: float
    ) -> tuple[AuthenticatedPrincipal | None, str]:
        auth_header = _get_header_ci(request.headers, "Authorization")
        api_key = _get_header_ci(request.headers, "X-API-Key")

        if auth_header is not None:
            scheme, _, token = auth_header.strip().partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                return None, "malformed_authorization_header"
            return self._verify_jwt(token.strip(), current_time)

        if api_key is not None and api_key.strip():
            return self._verify_api_key(api_key.strip())

        return None, "missing_credentials"

    def _verify_jwt(
        self, token: str, current_time: float
    ) -> tuple[AuthenticatedPrincipal | None, str]:
        parts = token.split(".")
        if len(parts) != 3 or any(not p for p in parts):
            return None, "malformed_jwt"

        try:
            header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
            payload = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
            provided_sig = _b64url_decode(parts[2])
        except (ValueError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
            return None, "malformed_jwt"

        if not isinstance(header, dict) or not isinstance(payload, dict):
            return None, "malformed_jwt"

        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self.ALLOWED_JWT_ALGORITHMS:
            return None, "unsupported_jwt_algorithm"

        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected_sig = hmac.new(self.jwt_secret, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            return None, "invalid_jwt_signature"

        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            return None, "missing_or_invalid_exp"
        if current_time - self.clock_skew_seconds >= float(exp):
            return None, "token_expired"

        nbf = payload.get("nbf")
        if nbf is not None:
            if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
                return None, "invalid_nbf"
            if current_time + self.clock_skew_seconds < float(nbf):
                return None, "token_not_yet_valid"

        sub = payload.get("sub")
        tenant_id = payload.get("tenant_id")
        if not isinstance(sub, str) or not sub.strip():
            return None, "missing_subject"
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            return None, "missing_tenant_claim"

        return (
            AuthenticatedPrincipal(
                subject=sub.strip(),
                tenant_id=tenant_id.strip(),
                auth_method="jwt",
            ),
            "",
        )

    def _verify_api_key(
        self, presented_key: str
    ) -> tuple[AuthenticatedPrincipal | None, str]:
        # Key format: ak_<key_id>.<secret>
        prefix, sep, _secret = presented_key.partition(".")
        if not sep or not prefix.startswith("ak_") or len(prefix) <= 3:
            hmac.compare_digest(_DUMMY_SHA256_HEX, _DUMMY_SHA256_HEX)
            return None, "invalid_api_key"

        key_id = prefix[3:]
        record = self.api_keys.get(key_id)
        presented_digest = hashlib.sha256(presented_key.encode("utf-8")).hexdigest()
        target_digest = record.secret_sha256_hex if record is not None else _DUMMY_SHA256_HEX
        matches = hmac.compare_digest(presented_digest, target_digest)

        if record is None or not record.active or not matches:
            return None, "invalid_api_key"

        return (
            AuthenticatedPrincipal(
                subject=f"key:{record.key_id}",
                tenant_id=record.tenant_id,
                auth_method="api_key",
            ),
            "",
        )

    def _check_rate_limit(self, principal: AuthenticatedPrincipal) -> tuple[bool, bool]:
        # Tenant-scoped bucket isolates quotas across tenants.
        scoped_key = f"rl:{principal.tenant_id}:{principal.subject}"
        try:
            count = int(self.rate_backend.incr_with_ttl(scoped_key, self.window_seconds))
            return count <= self.rate_limit, False
        except (ConnectionError, TimeoutError, OSError):
            return self.fail_open, True
