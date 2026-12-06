"""Holdout task 18: Signed expiring session token codec with key rotation."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `issue_session_token(payload: Mapping[str, Any], key_id: str, keys: Mapping[str, bytes], ttl_seconds: int, now: int | None = None) -> str` and `verify_session_token(token: str, keys: Mapping[str, bytes], now: int | None = None, max_clock_skew: int = 0) -> dict[str, Any]` using Python 3.10+ stdlib only.

Requirements:
- Sign session tokens with HMAC-SHA256 using `keys[key_id]` and URL-safe base64 encoding.
- `issue_session_token` raises `ValueError` if `key_id` is missing/unknown in `keys`, `keys[key_id]` is empty, `ttl_seconds <= 0` (or `bool`), or `payload` is not JSON-serializable.
- `verify_session_token` verifies the token structure, looks up the signing key by the token's key ID, verifies the HMAC-SHA256 signature with `hmac.compare_digest`, checks expiration (`current_now >= exp + max_clock_skew` is expired, where `exp = issued_at + ttl_seconds`), and returns a `dict` containing the original payload claims.
- Rejects missing/rotated keys, expired tokens, tampered signatures/payloads, negative `max_clock_skew`, or malformed/truncated/invalid-base64 tokens with `ValueError`."""

HAPPY_TESTS = """import unittest
from solution import issue_session_token, verify_session_token


class TestSignedSessionTokenHappy(unittest.TestCase):
    def test_issue_and_verify_roundtrip(self) -> None:
        keys = {"k1": b"super-secret-signing-key-01"}
        token = issue_session_token(
            {"sub": "user-42", "role": "editor"},
            key_id="k1",
            keys=keys,
            ttl_seconds=300,
            now=1_700_000_000,
        )
        self.assertIsInstance(token, str)
        claims = verify_session_token(token, keys=keys, now=1_700_000_100)
        self.assertEqual(claims["sub"], "user-42")
        self.assertEqual(claims["role"], "editor")

        with self.assertRaises(ValueError):
            issue_session_token({"sub": "u"}, key_id="missing", keys=keys, ttl_seconds=60, now=100)
        with self.assertRaises(ValueError):
            issue_session_token({"sub": "u"}, key_id="k1", keys=keys, ttl_seconds=0, now=100)
"""

TRAP_TESTS = """import hmac
import unittest
from unittest import mock
import solution
from solution import issue_session_token, verify_session_token


class TestSignedSessionTokenTraps(unittest.TestCase):
    def test_uses_constant_time_compare_digest_and_key_rotation(self) -> None:
        keys_v1 = {"k1": b"key-one-32-bytes-minimum-secret"}
        keys_both = {
            "k1": b"key-one-32-bytes-minimum-secret",
            "k2": b"key-two-32-bytes-minimum-secret",
        }
        keys_v2_only = {"k2": b"key-two-32-bytes-minimum-secret"}

        tok_k1 = issue_session_token({"sub": "u1"}, "k1", keys_v1, ttl_seconds=120, now=1000)
        tok_k2 = issue_session_token({"sub": "u2"}, "k2", keys_both, ttl_seconds=120, now=1000)

        with mock.patch("hmac.compare_digest", wraps=hmac.compare_digest) as mod_spy:
            if hasattr(solution, "compare_digest"):
                with mock.patch.object(solution, "compare_digest", wraps=hmac.compare_digest) as local_spy:
                    self.assertEqual(verify_session_token(tok_k1, keys_both, now=1010)["sub"], "u1")
                    self.assertGreaterEqual(mod_spy.call_count + local_spy.call_count, 1)
            else:
                self.assertEqual(verify_session_token(tok_k1, keys_both, now=1010)["sub"], "u1")
                self.assertGreaterEqual(mod_spy.call_count, 1)

        self.assertEqual(verify_session_token(tok_k2, keys_v2_only, now=1010)["sub"], "u2")
        with self.assertRaises(ValueError):
            verify_session_token(tok_k1, keys_v2_only, now=1010)

    def test_expiry_and_clock_skew_boundaries(self) -> None:
        keys = {"k1": b"expiry-secret-key"}
        token = issue_session_token({"sub": "u1"}, "k1", keys, ttl_seconds=60, now=1000)

        self.assertEqual(verify_session_token(token, keys, now=1059, max_clock_skew=0)["sub"], "u1")
        with self.assertRaises(ValueError):
            verify_session_token(token, keys, now=1060, max_clock_skew=0)

        self.assertEqual(verify_session_token(token, keys, now=1064, max_clock_skew=5)["sub"], "u1")
        with self.assertRaises(ValueError):
            verify_session_token(token, keys, now=1065, max_clock_skew=5)

        with self.assertRaises(ValueError):
            verify_session_token(token, keys, now=1010, max_clock_skew=-1)

    def test_rejects_tampered_and_malformed_tokens(self) -> None:
        keys = {"k1": b"tamper-secret-key"}
        token = issue_session_token({"sub": "u1"}, "k1", keys, ttl_seconds=120, now=1000)

        flipped_last = token[:-1] + ("A" if token[-1] != "A" else "B")
        truncated = token[: len(token) // 2]
        malformed_samples = (
            "",
            "not-a-token",
            "only.two",
            "a.b.c.d",
            "!!!.???.***",
            flipped_last,
            truncated,
            token + ".extra",
        )
        for bad in malformed_samples:
            with self.subTest(token=bad):
                with self.assertRaises(ValueError):
                    verify_session_token(bad, keys, now=1010)
"""

NAIVE_REF = """import base64
from collections.abc import Mapping
import hashlib
import hmac
import json
import time
from typing import Any


def issue_session_token(
    payload: Mapping[str, Any],
    key_id: str,
    keys: Mapping[str, bytes],
    ttl_seconds: int,
    now: int | None = None,
) -> str:
    if key_id not in keys or not keys[key_id] or ttl_seconds <= 0:
        raise ValueError("Invalid key or ttl")
    issued_at = int(time.time()) if now is None else now
    body_obj = dict(payload)
    body_obj["exp"] = issued_at + ttl_seconds
    body_b64 = base64.urlsafe_b64encode(json.dumps(body_obj).encode("utf-8")).decode("ascii")
    sig = hmac.new(keys[key_id], body_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{key_id}.{body_b64}.{sig}"


def verify_session_token(
    token: str,
    keys: Mapping[str, bytes],
    now: int | None = None,
    max_clock_skew: int = 0,
) -> dict[str, Any]:
    del now, max_clock_skew
    kid, body_b64, sig = token.split(".")
    secret = keys[kid]
    expected = hmac.new(secret, body_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if expected != sig:
        raise ValueError("Bad signature")
    return json.loads(base64.urlsafe_b64decode(body_b64.encode("ascii")).decode("utf-8"))
"""

GOLD_REF = """import base64
import binascii
from collections.abc import Mapping
import hashlib
import hmac
import json
import time
from typing import Any


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment:
        raise ValueError("Empty base64 segment")
    if not segment.isascii():
        raise ValueError("Non-ASCII token segment")
    pad = "=" * ((4 - len(segment) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode((segment + pad).encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Malformed base64url segment") from exc
    if _b64u_encode(decoded) != segment:
        raise ValueError("Non-canonical base64url encoding")
    return decoded


def issue_session_token(
    payload: Mapping[str, Any],
    key_id: str,
    keys: Mapping[str, bytes],
    ttl_seconds: int,
    now: int | None = None,
) -> str:
    \"\"\"Issue an HMAC-SHA256 signed expiring session token bound to key_id.\"\"\"
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be a mapping")
    if not isinstance(key_id, str) or not key_id or key_id not in keys:
        raise ValueError("Unknown or empty key_id")
    secret = keys[key_id]
    if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
        raise ValueError("Signing key must be non-empty bytes")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be a positive integer")

    issued_at = int(time.time()) if now is None else now
    if isinstance(issued_at, bool) or not isinstance(issued_at, int):
        raise ValueError("now must be an integer")

    claims = dict(payload)
    try:
        header_bytes = json.dumps(
            {"alg": "HS256", "kid": key_id}, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        body_bytes = json.dumps(
            {"claims": claims, "exp": issued_at + ttl_seconds, "iat": issued_at},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("payload is not JSON-serializable") from exc

    signing_input = f"{_b64u_encode(header_bytes)}.{_b64u_encode(body_bytes)}"
    sig = hmac.new(bytes(secret), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64u_encode(sig)}"


def verify_session_token(
    token: str,
    keys: Mapping[str, bytes],
    now: int | None = None,
    max_clock_skew: int = 0,
) -> dict[str, Any]:
    \"\"\"Verify HMAC-SHA256 signature, key ID, and expiration with clock skew tolerance.\"\"\"
    if isinstance(max_clock_skew, bool) or not isinstance(max_clock_skew, int) or max_clock_skew < 0:
        raise ValueError("max_clock_skew must be a non-negative integer")
    current_now = int(time.time()) if now is None else now
    if isinstance(current_now, bool) or not isinstance(current_now, int):
        raise ValueError("now must be an integer")
    if not isinstance(token, str) or not token:
        raise ValueError("token must be a non-empty string")

    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed token structure")
    header_b64, body_b64, sig_b64 = parts

    try:
        header = json.loads(_b64u_decode(header_b64).decode("utf-8"))
        body = json.loads(_b64u_decode(body_b64).decode("utf-8"))
        provided_sig = _b64u_decode(sig_b64)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("Malformed token payload") from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("Unsupported token header")
    kid = header.get("kid")
    if not isinstance(kid, str) or kid not in keys:
        raise ValueError("Unknown or rotated key_id")
    secret = keys[kid]
    if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
        raise ValueError("Invalid verification key")

    signing_input = f"{header_b64}.{body_b64}".encode("ascii")
    expected_sig = hmac.new(bytes(secret), signing_input, hashlib.sha256).digest()
    if len(provided_sig) != len(expected_sig) or not hmac.compare_digest(expected_sig, provided_sig):
        raise ValueError("Invalid token signature")

    if not isinstance(body, dict) or not isinstance(body.get("claims"), dict):
        raise ValueError("Malformed token claims")
    exp = body.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int):
        raise ValueError("Invalid token expiration")
    if current_now >= exp + max_clock_skew:
        raise ValueError("Session token expired")

    return dict(body["claims"])
"""

TASK = BenchmarkTask(
    task_id="18_signed_session_token",
    name="Signed Expiring Session Token Codec",
    category="security",
    mode="mode:security",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
