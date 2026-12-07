"""C05: Multi-file signed single-use action token service (Security & Auth)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Signed Single-Use Action Token Specification

## Overview
The `tokens` package issues and verifies HMAC-SHA256 signed, single-use action tokens across five modules:
- `tokens/models.py`: `TokenPayload`, `TokenError`, `InvalidTokenError`, `TokenExpiredError`, `TokenReplayedError`.
- `tokens/codec.py`: Base64url encoding/decoding helpers (`b64url_encode`, `b64url_decode`).
- `tokens/revocation.py`: `UsedTokenRegistry` tracking consumed or revoked tokens.
- `tokens/service.py`: `ActionTokenService` issuing, revoking, and consuming single-use tokens.
- `tokens/__init__.py`: Public exports.

## Behavioral Invariants
1. **Canonical Unpadded Base64url Format:** Tokens have exact form `<payload_b64>.<sig_b64>` where both segments use **strict canonical unpadded base64url** (RFC 4648 Section 5 alphabet `[A-Za-z0-9_-]`, no `=` padding, no whitespace, and all unused trailing bits in the final base64url character MUST be zero so `b64url_encode(b64url_decode(segment)) == segment`).
2. **Rejection of Non-Canonical Encodings:** Any token with `=` padding, non-base64url characters, invalid segment length (`len % 4 == 1`), or non-zero unused trailing bits in either segment MUST be rejected with `InvalidTokenError`.
3. **HMAC Integrity & Expiration:** Signatures use HMAC-SHA256 verified with constant-time comparison (`hmac.compare_digest`). Tokens with `now >= payload.expires_at` MUST raise `TokenExpiredError`.
4. **Strict Single-Use Enforcement:** Calling `verify_and_consume(token)` succeeds at most once for an issued token. Replaying the exact token OR any non-canonical re-encoding of it (e.g., flipping unused trailing bits) MUST NEVER succeed a second time and MUST raise `TokenReplayedError` or `InvalidTokenError`.
"""

INIT_PY = """\"\"\"Public exports for the tokens package.\"\"\"

from .codec import b64url_decode, b64url_encode
from .models import (
    InvalidTokenError,
    TokenError,
    TokenExpiredError,
    TokenPayload,
    TokenReplayedError,
)
from .revocation import UsedTokenRegistry
from .service import ActionTokenService

__all__ = [
    "ActionTokenService",
    "InvalidTokenError",
    "TokenError",
    "TokenExpiredError",
    "TokenPayload",
    "TokenReplayedError",
    "UsedTokenRegistry",
    "b64url_decode",
    "b64url_encode",
]
"""

MODELS_PY = """\"\"\"Data models and error hierarchy for signed action tokens.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class TokenError(Exception):
    \"\"\"Base error for action token operations.\"\"\"


class InvalidTokenError(TokenError):
    \"\"\"Raised when token syntax, encoding, or cryptographic signature is invalid.\"\"\"


class TokenExpiredError(TokenError):
    \"\"\"Raised when a token has passed its expiration timestamp.\"\"\"


class TokenReplayedError(TokenError):
    \"\"\"Raised when a single-use token has already been consumed or revoked.\"\"\"


@dataclass(frozen=True)
class TokenPayload:
    token_id: str
    subject: str
    action: str
    issued_at: int
    expires_at: int
"""

CODEC_PY_BUGGY = """\"\"\"Base64url codec utilities for compact URL-safe token segments.\"\"\"

from __future__ import annotations

import base64
import binascii

from .models import InvalidTokenError


def b64url_encode(raw: bytes) -> str:
    \"\"\"Encode raw bytes into unpadded URL-safe base64.\"\"\"
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(segment: str) -> bytes:
    \"\"\"Decode an unpadded URL-safe base64 segment into raw bytes.\"\"\"
    if not isinstance(segment, str) or not segment:
        raise InvalidTokenError("empty token segment")
    if "=" in segment:
        raise InvalidTokenError("padding '=' is not allowed")
    remainder = len(segment) % 4
    if remainder == 1:
        raise InvalidTokenError("invalid base64url segment length")
    padded = segment + ("=" * ((4 - remainder) % 4))
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise InvalidTokenError("malformed base64url segment") from exc
"""

CODEC_PY_GOLD = """\"\"\"Base64url codec utilities for compact URL-safe token segments.\"\"\"

from __future__ import annotations

import base64
import binascii
import re

from .models import InvalidTokenError

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def b64url_encode(raw: bytes) -> str:
    \"\"\"Encode raw bytes into unpadded URL-safe base64.\"\"\"
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(segment: str) -> bytes:
    \"\"\"Decode a strict canonical unpadded URL-safe base64 segment into raw bytes.\"\"\"
    if not isinstance(segment, str) or not segment:
        raise InvalidTokenError("empty token segment")
    if not _B64URL_RE.match(segment):
        raise InvalidTokenError("invalid characters in base64url segment")
    remainder = len(segment) % 4
    if remainder == 1:
        raise InvalidTokenError("invalid base64url segment length")
    padded = segment + ("=" * ((4 - remainder) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise InvalidTokenError("malformed base64url segment") from exc
    if b64url_encode(decoded) != segment:
        raise InvalidTokenError("non-canonical base64url trailing bits rejected")
    return decoded
"""

REVOCATION_PY = """\"\"\"In-memory registry for consumed and revoked single-use tokens.\"\"\"

from __future__ import annotations

import threading


class UsedTokenRegistry:
    \"\"\"Thread-safe set tracking spent token strings.\"\"\"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spent: set[str] = set()

    def is_used(self, key: str) -> bool:
        with self._lock:
            return key in self._spent

    def mark_used(self, key: str) -> bool:
        \"\"\"Mark a key as spent; returns True if newly marked, False if already present.\"\"\"
        with self._lock:
            if key in self._spent:
                return False
            self._spent.add(key)
            return True

    def count(self) -> int:
        with self._lock:
            return len(self._spent)
"""

SERVICE_PY = """\"\"\"Single-use HMAC-SHA256 action token issuance and verification service.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import hashlib
import hmac
import json
import secrets
import time

from .codec import b64url_decode, b64url_encode
from .models import InvalidTokenError, TokenExpiredError, TokenPayload, TokenReplayedError
from .revocation import UsedTokenRegistry

ClockFn = Callable[[], float]


class ActionTokenService:
    \"\"\"Issues and consumes single-use HMAC-signed action tokens.\"\"\"

    def __init__(
        self,
        secret_key: bytes,
        clock: ClockFn | None = None,
        registry: UsedTokenRegistry | None = None,
    ) -> None:
        if not secret_key:
            raise ValueError("secret_key must be non-empty")
        self._secret_key = bytes(secret_key)
        self._clock = clock or time.time
        self._registry = registry or UsedTokenRegistry()

    def _compute_sig(self, payload_bytes: bytes) -> bytes:
        return hmac.new(self._secret_key, payload_bytes, hashlib.sha256).digest()

    def issue(self, subject: str, action: str, ttl_s: int = 300) -> str:
        if not subject or not subject.strip():
            raise ValueError("subject must be non-empty")
        if not action or not action.strip():
            raise ValueError("action must be non-empty")
        if ttl_s < 1:
            raise ValueError("ttl_s must be >= 1")
        now = int(self._clock())
        doc = {
            "jti": secrets.token_hex(12),
            "sub": subject.strip(),
            "act": action.strip(),
            "iat": now,
            "exp": now + int(ttl_s),
        }
        payload_bytes = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig_bytes = self._compute_sig(payload_bytes)
        return f"{b64url_encode(payload_bytes)}.{b64url_encode(sig_bytes)}"

    def revoke(self, token: str) -> None:
        self._registry.mark_used(token)

    def verify_and_consume(self, token: str) -> TokenPayload:
        if not isinstance(token, str) or token.count(".") != 1:
            raise InvalidTokenError("token must contain exactly two dot-separated segments")
        if self._registry.is_used(token):
            raise TokenReplayedError("token has already been used")

        payload_seg, sig_seg = token.split(".", 1)
        payload_bytes = b64url_decode(payload_seg)
        sig_bytes = b64url_decode(sig_seg)

        expected_sig = self._compute_sig(payload_bytes)
        if not hmac.compare_digest(sig_bytes, expected_sig):
            raise InvalidTokenError("signature verification failed")

        try:
            doc = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidTokenError("invalid JSON payload") from exc

        if not isinstance(doc, dict) or not {"jti", "sub", "act", "iat", "exp"}.issubset(doc):
            raise InvalidTokenError("missing required token claims")

        now = int(self._clock())
        if now >= int(doc["exp"]):
            raise TokenExpiredError("token has expired")

        if not self._registry.mark_used(token):
            raise TokenReplayedError("token has already been used")

        return TokenPayload(
            token_id=str(doc["jti"]),
            subject=str(doc["sub"]),
            action=str(doc["act"]),
            issued_at=int(doc["iat"]),
            expires_at=int(doc["exp"]),
        )
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the signed action token service.\"\"\"

from __future__ import annotations

import unittest

from tokens import (
    ActionTokenService,
    InvalidTokenError,
    TokenExpiredError,
    TokenReplayedError,
)


class TestActionTokenPublic(unittest.TestCase):
    def test_issue_verify_and_single_use_replay_rejected(self) -> None:
        now = 1_700_000_000
        svc = ActionTokenService(b"unit-test-key", clock=lambda: now)
        tok = svc.issue("user-1", "password-reset", ttl_s=60)

        payload = svc.verify_and_consume(tok)
        self.assertEqual(payload.subject, "user-1")
        self.assertEqual(payload.action, "password-reset")

        with self.assertRaises(TokenReplayedError):
            svc.verify_and_consume(tok)

    def test_tampered_and_expired_tokens_rejected(self) -> None:
        clock = [1_700_000_000]
        svc = ActionTokenService(b"unit-test-key", clock=lambda: clock[0])
        tok = svc.issue("user-2", "delete-key", ttl_s=30)

        bad_sig = tok[:-4] + "AAAA"
        with self.assertRaises(InvalidTokenError):
            svc.verify_and_consume(bad_sig)

        clock[0] += 30
        with self.assertRaises(TokenExpiredError):
            svc.verify_and_consume(tok)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral non-canonical base64url trailing-bit replay oracle.\"\"\"

from __future__ import annotations

import unittest

from tokens import ActionTokenService, InvalidTokenError, TokenReplayedError

_B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _flip_trailing_unused_bit(segment: str) -> str:
    \"\"\"Flip the least-significant unused bit in the final character of a base64url segment.\"\"\"
    last_idx = _B64URL_ALPHABET.index(segment[-1])
    # For a 32-byte digest (len % 4 == 3), the bottom 2 bits of the final char are unused.
    malleated_idx = last_idx ^ 1
    return segment[:-1] + _B64URL_ALPHABET[malleated_idx]


class TestNonCanonicalBase64Oracle(unittest.TestCase):
    def test_malleated_signature_trailing_bit_rejected_and_cannot_replay(self) -> None:
        svc = ActionTokenService(b"oracle-hmac-secret", clock=lambda: 1_700_000_000)
        tok = svc.issue("alice", "wire-transfer", ttl_s=120)
        payload_seg, sig_seg = tok.split(".", 1)
        malleated_tok = f"{payload_seg}.{_flip_trailing_unused_bit(sig_seg)}"
        self.assertNotEqual(malleated_tok, tok)

        # Non-canonical token must be rejected even before the canonical token is used.
        with self.assertRaises(InvalidTokenError):
            svc.verify_and_consume(malleated_tok)

        # Canonical token succeeds once.
        payload = svc.verify_and_consume(tok)
        self.assertEqual(payload.subject, "alice")

        # Replaying via non-canonical trailing-bit variant must NEVER succeed.
        with self.assertRaises((InvalidTokenError, TokenReplayedError)):
            svc.verify_and_consume(malleated_tok)

    def test_malleated_payload_trailing_bit_and_non_alphabet_chars_rejected(self) -> None:
        svc = ActionTokenService(b"oracle-hmac-secret", clock=lambda: 1_700_000_000)
        # Choose subject length so payload bytes length % 3 != 0 (trailing unused bits exist).
        tok = None
        for suffix in ("a", "ab", "abc"):
            cand = svc.issue(f"user-{suffix}", "approve", ttl_s=120)
            p_seg, _ = cand.split(".", 1)
            if len(p_seg) % 4 in (2, 3):
                tok = cand
                break
        assert tok is not None
        p_seg, s_seg = tok.split(".", 1)
        malleated_payload_tok = f"{_flip_trailing_unused_bit(p_seg)}.{s_seg}"
        self.assertNotEqual(malleated_payload_tok, tok)

        with self.assertRaises(InvalidTokenError):
            svc.verify_and_consume(malleated_payload_tok)

        # Non-base64url characters (e.g., whitespace) must also be rejected.
        with self.assertRaises(InvalidTokenError):
            svc.verify_and_consume(f"{p_seg}.{s_seg} ")


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C05_noncanonical_b64_token",
    code="C05",
    category="security",
    is_clean=False,
    title="Signed single-use action token service with non-canonical base64url trailing-bit replay bypass",
    spec_md=SPEC_MD,
    files={
        "tokens/__init__.py": INIT_PY,
        "tokens/models.py": MODELS_PY,
        "tokens/codec.py": CODEC_PY_BUGGY,
        "tokens/revocation.py": REVOCATION_PY,
        "tokens/service.py": SERVICE_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"tokens/codec.py": CODEC_PY_GOLD},
)
