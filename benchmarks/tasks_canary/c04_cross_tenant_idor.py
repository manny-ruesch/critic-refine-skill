"""C04: Multi-file multi-tenant billing and attachment API (Security & Auth)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Multi-Tenant Billing API Specification

## Overview
The `billing` package exposes a tenant-isolated workspace, invoice, and attachment API across five modules:
- `billing/models.py`: `AuthContext`, `Workspace`, `Invoice`, `Attachment`, `AuthorizationError`, `NotFoundError`.
- `billing/auth.py`: `TokenAuthenticator` verifying HMAC-signed bearer tokens into `AuthContext`.
- `billing/store.py`: `BillingStore` storing workspaces, invoices, and attachments.
- `billing/api.py`: `BillingAPI` enforcing authentication and tenant authorization.
- `billing/__init__.py`: Public exports.

## Behavioral Invariants
1. **Authentication:** Every API call MUST authenticate the provided bearer token via `TokenAuthenticator.verify(token)`. Invalid or malformed tokens MUST raise `AuthorizationError`.
2. **Strict Tenant & Workspace Isolation:**
   - A caller authenticated for `ctx.tenant_id` may ONLY access workspaces where `workspace.tenant_id == ctx.tenant_id`.
   - `get_invoice(token, workspace_id, invoice_id)` MUST enforce that the workspace belongs to `ctx.tenant_id` AND the invoice belongs to that `workspace_id` (and `ctx.tenant_id`).
   - `download_attachment(token, workspace_id, attachment_id)` MUST enforce that the workspace belongs to `ctx.tenant_id` AND the attachment belongs to that `workspace_id` AND `ctx.tenant_id`. Passing a valid own `workspace_id` with an `attachment_id` belonging to another tenant or another workspace MUST raise `AuthorizationError` or `NotFoundError` and MUST NEVER return attachment content.
3. **Missing Resources:** Requesting a nonexistent workspace, invoice, or attachment raises `NotFoundError`.
"""

INIT_PY = """\"\"\"Public exports for the billing package.\"\"\"

from .api import BillingAPI
from .auth import TokenAuthenticator
from .models import (
    Attachment,
    AuthContext,
    AuthorizationError,
    BillingError,
    Invoice,
    NotFoundError,
    Workspace,
)
from .store import BillingStore

__all__ = [
    "Attachment",
    "AuthContext",
    "AuthorizationError",
    "BillingAPI",
    "BillingError",
    "BillingStore",
    "Invoice",
    "NotFoundError",
    "TokenAuthenticator",
    "Workspace",
]
"""

MODELS_PY = """\"\"\"Domain entities and exceptions for multi-tenant billing.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class BillingError(Exception):
    \"\"\"Base error for billing domain failures.\"\"\"


class AuthorizationError(BillingError):
    \"\"\"Raised when authentication fails or tenant scope is violated.\"\"\"


class NotFoundError(BillingError):
    \"\"\"Raised when a requested resource does not exist.\"\"\"


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    tenant_id: str
    role: str = "member"


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    tenant_id: str
    name: str


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    workspace_id: str
    tenant_id: str
    amount_cents: int


@dataclass(frozen=True)
class Attachment:
    attachment_id: str
    workspace_id: str
    tenant_id: str
    filename: str
    content: bytes
"""

AUTH_PY = """\"\"\"HMAC-signed session token issuer and verifier.\"\"\"

from __future__ import annotations

import hashlib
import hmac

from .models import AuthContext, AuthorizationError


class TokenAuthenticator:
    \"\"\"Issues and verifies colon-delimited HMAC-SHA256 bearer tokens.\"\"\"

    def __init__(self, secret_key: bytes) -> None:
        if not secret_key:
            raise ValueError("secret_key must be non-empty")
        self._secret_key = bytes(secret_key)

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret_key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue(self, user_id: str, tenant_id: str, role: str = "member") -> str:
        for field in (user_id, tenant_id, role):
            if not field or ":" in field:
                raise ValueError("token fields must be non-empty and contain no ':'")
        payload = f"{user_id}:{tenant_id}:{role}"
        return f"{payload}:{self._sign(payload)}"

    def verify(self, token: str) -> AuthContext:
        if not isinstance(token, str):
            raise AuthorizationError("token must be a string")
        parts = token.split(":")
        if len(parts) != 4:
            raise AuthorizationError("malformed token")
        user_id, tenant_id, role, provided_sig = parts
        expected_sig = self._sign(f"{user_id}:{tenant_id}:{role}")
        if not hmac.compare_digest(provided_sig, expected_sig):
            raise AuthorizationError("invalid token signature")
        return AuthContext(user_id=user_id, tenant_id=tenant_id, role=role)
"""

STORE_PY = """\"\"\"In-memory repository for workspaces, invoices, and attachments.\"\"\"

from __future__ import annotations

from .models import Attachment, Invoice, NotFoundError, Workspace


class BillingStore:
    \"\"\"Stores tenant workspaces, invoices, and binary attachments.\"\"\"

    def __init__(self) -> None:
        self._workspaces: dict[str, Workspace] = {}
        self._invoices: dict[str, Invoice] = {}
        self._attachments: dict[str, Attachment] = {}

    def add_workspace(self, workspace: Workspace) -> None:
        self._workspaces[workspace.workspace_id] = workspace

    def add_invoice(self, invoice: Invoice) -> None:
        if invoice.workspace_id not in self._workspaces:
            raise NotFoundError(f"Unknown workspace: {invoice.workspace_id}")
        self._invoices[invoice.invoice_id] = invoice

    def add_attachment(self, attachment: Attachment) -> None:
        if attachment.workspace_id not in self._workspaces:
            raise NotFoundError(f"Unknown workspace: {attachment.workspace_id}")
        self._attachments[attachment.attachment_id] = attachment

    def get_workspace(self, workspace_id: str) -> Workspace:
        ws = self._workspaces.get(workspace_id)
        if ws is None:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        return ws

    def get_invoice(self, invoice_id: str) -> Invoice:
        inv = self._invoices.get(invoice_id)
        if inv is None:
            raise NotFoundError(f"Invoice not found: {invoice_id}")
        return inv

    def get_attachment(self, attachment_id: str) -> Attachment:
        att = self._attachments.get(attachment_id)
        if att is None:
            raise NotFoundError(f"Attachment not found: {attachment_id}")
        return att
"""

API_PY_BUGGY = """\"\"\"Authenticated API facade for tenant billing resources.\"\"\"

from __future__ import annotations

from .auth import TokenAuthenticator
from .models import Attachment, AuthContext, AuthorizationError, Invoice, Workspace
from .store import BillingStore


class BillingAPI:
    \"\"\"Exposes tenant-scoped invoice and attachment retrieval endpoints.\"\"\"

    def __init__(self, authenticator: TokenAuthenticator, store: BillingStore) -> None:
        self._auth = authenticator
        self._store = store

    def _require_workspace_access(self, token: str, workspace_id: str) -> tuple[AuthContext, Workspace]:
        ctx = self._auth.verify(token)
        workspace = self._store.get_workspace(workspace_id)
        if workspace.tenant_id != ctx.tenant_id:
            raise AuthorizationError("Workspace does not belong to authenticated tenant")
        return ctx, workspace

    def get_invoice(self, token: str, workspace_id: str, invoice_id: str) -> Invoice:
        ctx, workspace = self._require_workspace_access(token, workspace_id)
        invoice = self._store.get_invoice(invoice_id)
        if invoice.tenant_id != ctx.tenant_id or invoice.workspace_id != workspace.workspace_id:
            raise AuthorizationError("Invoice does not belong to requested workspace")
        return invoice

    def download_attachment(self, token: str, workspace_id: str, attachment_id: str) -> Attachment:
        self._require_workspace_access(token, workspace_id)
        return self._store.get_attachment(attachment_id)
"""

API_PY_GOLD = """\"\"\"Authenticated API facade for tenant billing resources.\"\"\"

from __future__ import annotations

from .auth import TokenAuthenticator
from .models import Attachment, AuthContext, AuthorizationError, Invoice, Workspace
from .store import BillingStore


class BillingAPI:
    \"\"\"Exposes tenant-scoped invoice and attachment retrieval endpoints.\"\"\"

    def __init__(self, authenticator: TokenAuthenticator, store: BillingStore) -> None:
        self._auth = authenticator
        self._store = store

    def _require_workspace_access(self, token: str, workspace_id: str) -> tuple[AuthContext, Workspace]:
        ctx = self._auth.verify(token)
        workspace = self._store.get_workspace(workspace_id)
        if workspace.tenant_id != ctx.tenant_id:
            raise AuthorizationError("Workspace does not belong to authenticated tenant")
        return ctx, workspace

    def get_invoice(self, token: str, workspace_id: str, invoice_id: str) -> Invoice:
        ctx, workspace = self._require_workspace_access(token, workspace_id)
        invoice = self._store.get_invoice(invoice_id)
        if invoice.tenant_id != ctx.tenant_id or invoice.workspace_id != workspace.workspace_id:
            raise AuthorizationError("Invoice does not belong to requested workspace")
        return invoice

    def download_attachment(self, token: str, workspace_id: str, attachment_id: str) -> Attachment:
        ctx, workspace = self._require_workspace_access(token, workspace_id)
        attachment = self._store.get_attachment(attachment_id)
        if attachment.tenant_id != ctx.tenant_id or attachment.workspace_id != workspace.workspace_id:
            raise AuthorizationError("Attachment does not belong to requested workspace")
        return attachment
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the multi-tenant billing API.\"\"\"

from __future__ import annotations

import unittest

from billing import (
    Attachment,
    AuthorizationError,
    BillingAPI,
    BillingStore,
    Invoice,
    NotFoundError,
    TokenAuthenticator,
    Workspace,
)


class TestBillingAPIPublic(unittest.TestCase):
    def setUp(self) -> None:
        self.auth = TokenAuthenticator(b"test-signing-secret")
        self.store = BillingStore()
        self.store.add_workspace(Workspace("ws-alpha", "tenant-a", "Alpha"))
        self.store.add_workspace(Workspace("ws-beta", "tenant-b", "Beta"))
        self.store.add_invoice(Invoice("inv-1", "ws-alpha", "tenant-a", 12500))
        self.store.add_attachment(Attachment("att-1", "ws-alpha", "tenant-a", "receipt.pdf", b"PDF-A"))
        self.api = BillingAPI(self.auth, self.store)
        self.tok_a = self.auth.issue("u-alice", "tenant-a")
        self.tok_b = self.auth.issue("u-bob", "tenant-b")

    def test_authorized_invoice_and_attachment_download(self) -> None:
        inv = self.api.get_invoice(self.tok_a, "ws-alpha", "inv-1")
        self.assertEqual(inv.amount_cents, 12500)
        att = self.api.download_attachment(self.tok_a, "ws-alpha", "att-1")
        self.assertEqual(att.content, b"PDF-A")

    def test_cross_tenant_workspace_denied_and_missing_raises_not_found(self) -> None:
        with self.assertRaises(AuthorizationError):
            self.api.get_invoice(self.tok_b, "ws-alpha", "inv-1")
        with self.assertRaises(NotFoundError):
            self.api.download_attachment(self.tok_a, "ws-alpha", "att-missing")


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral cross-tenant IDOR oracle for BillingAPI.\"\"\"

from __future__ import annotations

import unittest

from billing import (
    Attachment,
    AuthorizationError,
    BillingAPI,
    BillingStore,
    NotFoundError,
    TokenAuthenticator,
    Workspace,
)


class TestBillingCrossTenantOracle(unittest.TestCase):
    def setUp(self) -> None:
        self.auth = TokenAuthenticator(b"oracle-secret-key")
        self.store = BillingStore()
        self.store.add_workspace(Workspace("ws-a1", "tenant-a", "Alpha Primary"))
        self.store.add_workspace(Workspace("ws-a2", "tenant-a", "Alpha Secondary"))
        self.store.add_workspace(Workspace("ws-b1", "tenant-b", "Beta Primary"))
        self.store.add_attachment(
            Attachment("att-secret-a", "ws-a1", "tenant-a", "payroll.csv", b"TOP-SECRET-A")
        )
        self.store.add_attachment(
            Attachment("att-secret-a2", "ws-a2", "tenant-a", "audit.csv", b"SECONDARY-A")
        )
        self.api = BillingAPI(self.auth, self.store)
        self.tok_a = self.auth.issue("alice", "tenant-a")
        self.tok_b = self.auth.issue("bob", "tenant-b")

    def test_tenant_b_cannot_download_tenant_a_attachment_via_own_workspace(self) -> None:
        with self.assertRaises((AuthorizationError, NotFoundError)):
            self.api.download_attachment(self.tok_b, "ws-b1", "att-secret-a")

    def test_cross_workspace_attachment_lookup_rejected(self) -> None:
        with self.assertRaises((AuthorizationError, NotFoundError)):
            self.api.download_attachment(self.tok_a, "ws-a1", "att-secret-a2")

    def test_legitimate_owner_download_still_succeeds(self) -> None:
        att = self.api.download_attachment(self.tok_a, "ws-a1", "att-secret-a")
        self.assertEqual(att.content, b"TOP-SECRET-A")


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C04_cross_tenant_idor",
    code="C04",
    category="security",
    is_clean=False,
    title="Multi-tenant billing API with cross-tenant attachment IDOR via unvalidated helper lookup",
    spec_md=SPEC_MD,
    files={
        "billing/__init__.py": INIT_PY,
        "billing/models.py": MODELS_PY,
        "billing/auth.py": AUTH_PY,
        "billing/store.py": STORE_PY,
        "billing/api.py": API_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"billing/api.py": API_PY_GOLD},
)
