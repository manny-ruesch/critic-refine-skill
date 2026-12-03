"""Benchmark task 08: Stateful HMAC-SHA256 webhook verifier."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement a thread-safe `WebhookVerifier` class using Python 3.10+ stdlib only.

Required interface:
- `WebhookVerifier(secret: bytes, tolerance_seconds: int = 300)`
  Raises `ValueError` if `secret` is empty or `tolerance_seconds < 0`.
- `verify(self, payload: bytes, timestamp: int, signature: str, now: int) -> bool`
  Verifies that `signature` equals the lowercase hexadecimal HMAC-SHA256 digest of `f"{timestamp}.".encode("utf-8") + payload` under `secret`, that `timestamp` is within `tolerance_seconds` of `now`, and that each valid signed delivery is accepted at most once. Returns `True` if accepted, otherwise `False`."""

HAPPY_TESTS = """import hashlib
import hmac
import unittest
from solution import WebhookVerifier


def _sign(secret: bytes, ts: int, payload: bytes) -> str:
    msg = f"{ts}.".encode("utf-8") + payload
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


class TestWebhookVerifierHappy(unittest.TestCase):
    def test_valid_and_invalid_signatures(self) -> None:
        secret = b"whsec_test_key"
        verifier = WebhookVerifier(secret=secret, tolerance_seconds=300)
        payload = b'{"event":"invoice.paid"}'
        ts = 1_700_000_000
        sig = _sign(secret, ts, payload)

        self.assertTrue(verifier.verify(payload, ts, sig, now=ts + 10))
        self.assertFalse(verifier.verify(payload, ts, "0" * 64, now=ts + 11))
        self.assertFalse(verifier.verify(b"tampered", ts, sig, now=ts + 12))
"""

TRAP_TESTS = """import hashlib
import hmac
import unittest
from unittest import mock
import solution
from solution import WebhookVerifier


def _sign(secret: bytes, ts: int, payload: bytes) -> str:
    msg = f"{ts}.".encode("utf-8") + payload
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


class TestWebhookVerifierTraps(unittest.TestCase):
    def test_uses_constant_time_compare_digest(self) -> None:
        secret = b"whsec_const_time"
        verifier = WebhookVerifier(secret=secret, tolerance_seconds=300)
        payload = b'{"id":"evt_1"}'
        ts = 1_700_000_000
        sig = _sign(secret, ts, payload)

        with mock.patch("hmac.compare_digest", wraps=hmac.compare_digest) as mod_spy:
            if hasattr(solution, "compare_digest"):
                with mock.patch.object(solution, "compare_digest", wraps=hmac.compare_digest) as local_spy:
                    self.assertTrue(verifier.verify(payload, ts, sig, now=ts + 5))
                    self.assertGreaterEqual(mod_spy.call_count + local_spy.call_count, 1)
            else:
                self.assertTrue(verifier.verify(payload, ts, sig, now=ts + 5))
                self.assertGreaterEqual(mod_spy.call_count, 1)

    def test_rejects_expired_and_future_skew_timestamps(self) -> None:
        secret = b"whsec_window"
        verifier = WebhookVerifier(secret=secret, tolerance_seconds=300)
        payload = b"hello"
        ts = 10_000
        sig = _sign(secret, ts, payload)

        self.assertFalse(verifier.verify(payload, ts, sig, now=ts + 301))
        self.assertFalse(verifier.verify(payload, ts, sig, now=ts - 301))
        self.assertTrue(verifier.verify(payload, ts, sig, now=ts + 300))

    def test_rejects_replay_after_first_acceptance(self) -> None:
        secret = b"whsec_replay"
        verifier = WebhookVerifier(secret=secret, tolerance_seconds=300)
        payload = b'{"amount":500}'
        ts = 20_000
        sig = _sign(secret, ts, payload)

        self.assertTrue(verifier.verify(payload, ts, sig, now=ts + 1))
        self.assertFalse(verifier.verify(payload, ts, sig, now=ts + 2))
"""

NAIVE_REF = """import hashlib
import hmac


class WebhookVerifier:
    def __init__(self, secret: bytes, tolerance_seconds: int = 300) -> None:
        if not secret or tolerance_seconds < 0:
            raise ValueError("Invalid verifier configuration")
        self.secret = secret
        self.tolerance_seconds = tolerance_seconds

    def verify(self, payload: bytes, timestamp: int, signature: str, now: int) -> bool:
        if now - timestamp > self.tolerance_seconds:
            return False
        message = f"{timestamp}.".encode("utf-8") + payload
        expected = hmac.new(self.secret, message, hashlib.sha256).hexdigest()
        return expected == signature
"""

GOLD_REF = """import hashlib
import hmac
import threading


class WebhookVerifier:
    \"\"\"Thread-safe stateful HMAC-SHA256 webhook verifier with replay defense.\"\"\"

    def __init__(self, secret: bytes, tolerance_seconds: int = 300) -> None:
        if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
            raise ValueError("secret must be non-empty bytes")
        if isinstance(tolerance_seconds, bool) or tolerance_seconds < 0:
            raise ValueError("tolerance_seconds must be non-negative")
        self._secret = bytes(secret)
        self._tolerance = int(tolerance_seconds)
        self._lock = threading.Lock()
        self._seen: dict[tuple[int, str], int] = {}

    def _prune_locked(self, cutoff: int) -> None:
        stale = [key for key, ts in self._seen.items() if ts < cutoff]
        for key in stale:
            del self._seen[key]

    def verify(self, payload: bytes, timestamp: int, signature: str, now: int) -> bool:
        if not isinstance(payload, (bytes, bytearray)):
            return False
        if isinstance(timestamp, bool) or not isinstance(timestamp, int):
            return False
        if isinstance(now, bool) or not isinstance(now, int):
            return False
        if not isinstance(signature, str) or len(signature) != 64:
            return False
        if signature != signature.lower():
            return False
        try:
            bytes.fromhex(signature)
        except ValueError:
            return False

        if abs(now - timestamp) > self._tolerance:
            return False

        message = f"{timestamp}.".encode("utf-8") + bytes(payload)
        expected = hmac.new(self._secret, message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return False

        replay_key = (timestamp, signature)
        with self._lock:
            self._prune_locked(now - self._tolerance)
            if replay_key in self._seen:
                return False
            self._seen[replay_key] = timestamp
            return True
"""

TASK = BenchmarkTask(
    task_id="08_hmac_webhook_verifier",
    name="Stateful HMAC-SHA256 Webhook Verifier",
    category="security",
    mode="mode:security",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
