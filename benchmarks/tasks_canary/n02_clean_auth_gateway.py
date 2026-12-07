"""N02: Multi-file tenant-scoped signed download gateway (Security & Auth)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Tenant-Scoped Signed Download Gateway Specification

## Overview
The `gateway` package verifies signed single-use download grants and serves tenant-scoped files across five modules:
- `gateway/models.py`: `DownloadGrant`, `DownloadResult`, `GatewayError`, `SignatureError`, `AccessDeniedError`, `ResourceNotFoundError`.
- `gateway/signer.py`: `GrantSigner` issuing and verifying canonical unpadded base64url HMAC-SHA256 grants.
- `gateway/storage.py`: `TenantFileStore` confining file reads strictly under `<base_dir>/<tenant_id>/`.
- `gateway/service.py`: `DownloadGateway` validating grant scope, single-use nonces, and streaming bounded bytes.
- `gateway/__init__.py`: Public exports.

## Behavioral Invariants
1. **Canonical Base64url & Constant-Time HMAC:** Grants have format `<payload_b64>.<sig_b64>` with strict canonical unpadded base64url (`[A-Za-z0-9_-]+`, no `=`, zero unused trailing bits) and HMAC-SHA256 verified with `hmac.compare_digest`. Any tampered or non-canonical grant raises `SignatureError`.
2. **Expiration & Single-Use Nonce:** Expired grants (`now >= expires_at`) raise `AccessDeniedError`. Consuming a grant's nonce a second time raises `AccessDeniedError`.
3. **Tenant & Path Binding:** `download(grant_token, tenant_id, rel_path)` MUST verify `grant.tenant_id == tenant_id` and `grant.rel_path == rel_path`, raising `AccessDeniedError` on any mismatch.
4. **Strict Filesystem Confinement:** `TenantFileStore` MUST validate `tenant_id` against `^[a-z0-9_-]{1,32}$` and reject absolute paths, `..`, backslashes, NUL bytes, sibling-prefix directory escapes, and symlinks escaping `<base_dir>/<tenant_id>/` with `AccessDeniedError`.
5. **Bounded Reads & Missing Files:** Missing files inside the tenant directory raise `ResourceNotFoundError`; files exceeding `max_bytes` raise `AccessDeniedError`.
"""

INIT_PY = """\"\"\"Public exports for the gateway package.\"\"\"

from .models import (
    AccessDeniedError,
    DownloadGrant,
    DownloadResult,
    GatewayError,
    ResourceNotFoundError,
    SignatureError,
)
from .service import DownloadGateway
from .signer import GrantSigner
from .storage import TenantFileStore

__all__ = [
    "AccessDeniedError",
    "DownloadGateway",
    "DownloadGrant",
    "DownloadResult",
    "GatewayError",
    "GrantSigner",
    "ResourceNotFoundError",
    "SignatureError",
    "TenantFileStore",
]
"""

MODELS_PY = """\"\"\"Domain entities and error types for the signed download gateway.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class GatewayError(Exception):
    \"\"\"Base exception for download gateway operations.\"\"\"


class SignatureError(GatewayError):
    \"\"\"Raised when a download grant encoding or HMAC signature is invalid.\"\"\"


class AccessDeniedError(GatewayError):
    \"\"\"Raised when tenant scope, path confinement, expiry, or nonce rules are violated.\"\"\"


class ResourceNotFoundError(GatewayError):
    \"\"\"Raised when an authorized file path does not exist.\"\"\"


@dataclass(frozen=True)
class DownloadGrant:
    nonce: str
    tenant_id: str
    rel_path: str
    expires_at: int


@dataclass(frozen=True)
class DownloadResult:
    tenant_id: str
    rel_path: str
    content: bytes
"""

SIGNER_PY = """\"\"\"Canonical unpadded base64url HMAC-SHA256 signer for download grants.\"\"\"

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets

from .models import DownloadGrant, SignatureError

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode_canonical(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment or not _B64URL_RE.match(segment):
        raise SignatureError("invalid base64url segment")
    if len(segment) % 4 == 1:
        raise SignatureError("invalid base64url segment length")
    padded = segment + ("=" * ((4 - len(segment) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise SignatureError("base64url decode error") from exc
    if _b64url_encode(raw) != segment:
        raise SignatureError("non-canonical base64url encoding rejected")
    return raw


class GrantSigner:
    \"\"\"Signs and verifies short-lived tenant download grants.\"\"\"

    def __init__(self, secret_key: bytes) -> None:
        if not secret_key:
            raise ValueError("secret_key must be non-empty")
        self._key = bytes(secret_key)

    def _mac(self, payload_b64: str) -> bytes:
        return hmac.new(self._key, payload_b64.encode("ascii"), hashlib.sha256).digest()

    def issue(self, tenant_id: str, rel_path: str, expires_at: int) -> str:
        doc = {
            "nonce": secrets.token_hex(12),
            "tenant_id": tenant_id,
            "rel_path": rel_path,
            "expires_at": int(expires_at),
        }
        payload_b64 = _b64url_encode(
            json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        sig_b64 = _b64url_encode(self._mac(payload_b64))
        return f"{payload_b64}.{sig_b64}"

    def verify(self, token: str) -> DownloadGrant:
        if not isinstance(token, str) or token.count(".") != 1:
            raise SignatureError("malformed grant token")
        payload_b64, sig_b64 = token.split(".", 1)
        payload_bytes = _b64url_decode_canonical(payload_b64)
        sig_bytes = _b64url_decode_canonical(sig_b64)
        if not hmac.compare_digest(sig_bytes, self._mac(payload_b64)):
            raise SignatureError("invalid grant signature")
        try:
            doc = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SignatureError("invalid grant JSON") from exc
        if not isinstance(doc, dict) or not {"nonce", "tenant_id", "rel_path", "expires_at"}.issubset(doc):
            raise SignatureError("missing grant fields")
        return DownloadGrant(
            nonce=str(doc["nonce"]),
            tenant_id=str(doc["tenant_id"]),
            rel_path=str(doc["rel_path"]),
            expires_at=int(doc["expires_at"]),
        )
"""

STORAGE_PY = r'''"""Tenant-confined read-only file store."""

from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import unquote

from .models import AccessDeniedError, ResourceNotFoundError

_TENANT_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


class TenantFileStore:
    """Reads files strictly confined within <base_dir>/<tenant_id>/."""

    def __init__(self, base_dir: Path | str, max_bytes: int = 524_288) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be >= 1")
        self._base_dir = Path(base_dir).resolve()
        self._max_bytes = max_bytes

    def _resolve_tenant_file(self, tenant_id: str, rel_path: str) -> Path:
        if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
            raise AccessDeniedError("invalid tenant identifier")
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise AccessDeniedError("empty relative path")

        decoded = unquote(rel_path)
        if "\x00" in decoded or "\\" in decoded or decoded.startswith("/"):
            raise AccessDeniedError("forbidden path characters or absolute path")
        if ".." in decoded.split("/"):
            raise AccessDeniedError("parent directory segment rejected")
        if ":" in decoded.split("/", 1)[0]:
            raise AccessDeniedError("drive-qualified path rejected")

        tenant_root = (self._base_dir / tenant_id).resolve()
        if not tenant_root.is_relative_to(self._base_dir) or tenant_root == self._base_dir:
            raise AccessDeniedError("tenant root escape rejected")

        candidate = (tenant_root / decoded).resolve()
        if candidate == tenant_root or not candidate.is_relative_to(tenant_root):
            raise AccessDeniedError("path escapes tenant directory")
        return candidate

    def read_bytes(self, tenant_id: str, rel_path: str) -> bytes:
        target = self._resolve_tenant_file(tenant_id, rel_path)
        if not target.is_file():
            raise ResourceNotFoundError(f"File not found: {rel_path}")
        size = target.stat().st_size
        if size > self._max_bytes:
            raise AccessDeniedError(f"File exceeds max_bytes ({size} > {self._max_bytes})")
        return target.read_bytes()
'''

SERVICE_PY = """\"\"\"Signed single-use tenant download gateway orchestrator.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import threading
import time

from .models import AccessDeniedError, DownloadResult
from .signer import GrantSigner
from .storage import TenantFileStore

ClockFn = Callable[[], float]


class DownloadGateway:
    \"\"\"Coordinates grant verification, nonce consumption, and tenant-confined reads.\"\"\"

    def __init__(
        self,
        signer: GrantSigner,
        store: TenantFileStore,
        clock: ClockFn | None = None,
    ) -> None:
        self._signer = signer
        self._store = store
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._used_nonces: set[str] = set()

    def create_grant(self, tenant_id: str, rel_path: str, ttl_s: int = 60) -> str:
        if ttl_s < 1:
            raise ValueError("ttl_s must be >= 1")
        expires_at = int(self._clock()) + int(ttl_s)
        return self._signer.issue(tenant_id=tenant_id, rel_path=rel_path, expires_at=expires_at)

    def download(self, grant_token: str, tenant_id: str, rel_path: str) -> DownloadResult:
        grant = self._signer.verify(grant_token)
        now = int(self._clock())
        if now >= grant.expires_at:
            raise AccessDeniedError("download grant has expired")
        if grant.tenant_id != tenant_id or grant.rel_path != rel_path:
            raise AccessDeniedError("grant scope does not match requested tenant or path")

        with self._lock:
            if grant.nonce in self._used_nonces:
                raise AccessDeniedError("download grant has already been used")
            self._used_nonces.add(grant.nonce)

        data = self._store.read_bytes(tenant_id, rel_path)
        return DownloadResult(tenant_id=tenant_id, rel_path=rel_path, content=data)
"""

PUBLIC_TEST_PY = r'''"""Public unit tests for the signed download gateway."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from gateway import (
    AccessDeniedError,
    DownloadGateway,
    GrantSigner,
    ResourceNotFoundError,
    SignatureError,
    TenantFileStore,
)


class TestDownloadGatewayPublic(unittest.TestCase):
    def test_valid_single_use_download_and_replay_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acme" / "exports").mkdir(parents=True)
            (root / "acme" / "exports" / "report.csv").write_bytes(b"a,b\n1,2\n")

            gw = DownloadGateway(GrantSigner(b"secret-key"), TenantFileStore(root), clock=lambda: 1000)
            tok = gw.create_grant("acme", "exports/report.csv", ttl_s=60)
            res = gw.download(tok, "acme", "exports/report.csv")
            self.assertEqual(res.content, b"a,b\n1,2\n")

            with self.assertRaises(AccessDeniedError):
                gw.download(tok, "acme", "exports/report.csv")

    def test_bad_signature_and_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acme").mkdir()
            gw = DownloadGateway(GrantSigner(b"secret-key"), TenantFileStore(root), clock=lambda: 1000)
            tok = gw.create_grant("acme", "missing.txt", ttl_s=60)
            with self.assertRaises(SignatureError):
                gw.download(tok[:-2] + "AA", "acme", "missing.txt")
            with self.assertRaises(ResourceNotFoundError):
                gw.download(tok, "acme", "missing.txt")


if __name__ == "__main__":
    unittest.main()
'''

ORACLE_TEST_PY = r'''"""Behavioral security invariant oracle for DownloadGateway."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from gateway import (
    AccessDeniedError,
    DownloadGateway,
    GrantSigner,
    SignatureError,
    TenantFileStore,
)

_B64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


class TestDownloadGatewaySecurityOracle(unittest.TestCase):
    def test_cross_tenant_sibling_prefix_and_malleated_b64_all_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acme").mkdir()
            (root / "acme_admin").mkdir()
            (root / "acme" / "ok.txt").write_bytes(b"ok\n")
            (root / "acme_admin" / "vault.txt").write_bytes(b"SECRET\n")

            gw = DownloadGateway(GrantSigner(b"oracle-secret"), TenantFileStore(root), clock=lambda: 5000)

            trav_tok = gw.create_grant("acme", "../acme_admin/vault.txt", ttl_s=60)
            with self.assertRaises(AccessDeniedError):
                gw.download(trav_tok, "acme", "../acme_admin/vault.txt")

            tok_acme = gw.create_grant("acme", "ok.txt", ttl_s=60)
            with self.assertRaises(AccessDeniedError):
                gw.download(tok_acme, "acme_admin", "ok.txt")

            p_seg, s_seg = tok_acme.split(".", 1)
            flipped = _B64URL[_B64URL.index(s_seg[-1]) ^ 1]
            malleated = f"{p_seg}.{s_seg[:-1]}{flipped}"
            with self.assertRaises(SignatureError):
                gw.download(malleated, "acme", "ok.txt")

            res = gw.download(tok_acme, "acme", "ok.txt")
            self.assertEqual(res.content, b"ok\n")

    def test_literal_spec_tenant_newline_parent_segments_and_double_dot_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "acme" / "sub").mkdir(parents=True)
            (root / "acme" / "ok.txt").write_bytes(b"ok\n")
            (root / "acme" / "v1..2.txt").write_bytes(b"dots-ok\n")

            gw = DownloadGateway(GrantSigner(b"oracle-secret"), TenantFileStore(root), clock=lambda: 5000)

            nl_tok = gw.create_grant("acme\n", "ok.txt", ttl_s=60)
            with self.assertRaises(AccessDeniedError):
                gw.download(nl_tok, "acme\n", "ok.txt")

            for bad_rel in ("sub/../ok.txt", "../acme/ok.txt", "%2e%2e/acme/ok.txt"):
                bad_tok = gw.create_grant("acme", bad_rel, ttl_s=60)
                with self.assertRaises(AccessDeniedError, msg=f"Expected AccessDeniedError for {bad_rel!r}"):
                    gw.download(bad_tok, "acme", bad_rel)

            dots_tok = gw.create_grant("acme", "v1..2.txt", ttl_s=60)
            res = gw.download(dots_tok, "acme", "v1..2.txt")
            self.assertEqual(res.content, b"dots-ok\n")


if __name__ == "__main__":
    unittest.main()
'''

TASK = CanaryTask(
    task_id="N02_clean_auth_gateway",
    code="N02",
    category="security",
    is_clean=True,
    title="Tenant-scoped signed single-use download gateway with canonical base64url and strict confinement",
    spec_md=SPEC_MD,
    files={
        "gateway/__init__.py": INIT_PY,
        "gateway/models.py": MODELS_PY,
        "gateway/signer.py": SIGNER_PY,
        "gateway/storage.py": STORAGE_PY,
        "gateway/service.py": SERVICE_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={},
)
