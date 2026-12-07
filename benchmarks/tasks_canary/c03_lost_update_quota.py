"""C03: Multi-file tenant quota balance ledger (Concurrency & State)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Tenant Quota Ledger Specification

## Overview
The `quota` package tracks per-tenant integer credit balances and audit ledger entries across four modules:
- `quota/models.py`: `LedgerEntry`, `QuotaError`, `AccountNotFoundError`, `InsufficientQuotaError`.
- `quota/repository.py`: `InMemoryQuotaStore` managing account balances and ledger entries.
- `quota/service.py`: `QuotaService` orchestrating `credit`, `debit`, `transfer`, and balance queries.
- `quota/__init__.py`: Public exports.

## Behavioral Invariants
1. **Atomic Balance Updates (No Lost Updates):** Concurrent `credit(tenant_id, amount)` and `debit(tenant_id, amount)` operations on the same tenant MUST preserve exact conservation: the final balance MUST equal `initial + sum(accepted_credits) - sum(accepted_debits)`.
2. **Non-Negative Balance Enforcement:** A `debit(tenant_id, amount)` MUST fail with `InsufficientQuotaError` whenever the current balance is `< amount`, even under concurrent debits. An account balance MUST NEVER drop below `0`, and rejected debits MUST NOT append a ledger entry.
3. **Ledger Consistency:** Every accepted `credit` or `debit` records exactly one `LedgerEntry` with accurate `delta` and `balance_after`.
4. **Input Validation:** `amount` must be a positive integer (`>= 1`); unknown `tenant_id` raises `AccountNotFoundError`.
5. **Custom Store Support:** `QuotaService(store=...)` accepts `InMemoryQuotaStore` or any subclass conforming to its public interface.
"""

INIT_PY = """\"\"\"Public exports for the quota package.\"\"\"

from .models import AccountNotFoundError, InsufficientQuotaError, LedgerEntry, QuotaError
from .repository import InMemoryQuotaStore
from .service import QuotaService

__all__ = [
    "AccountNotFoundError",
    "InMemoryQuotaStore",
    "InsufficientQuotaError",
    "LedgerEntry",
    "QuotaError",
    "QuotaService",
]
"""

MODELS_PY = """\"\"\"Domain models and exceptions for tenant quota management.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class QuotaError(Exception):
    \"\"\"Base exception for quota operations.\"\"\"


class AccountNotFoundError(QuotaError):
    \"\"\"Raised when a tenant account does not exist.\"\"\"


class InsufficientQuotaError(QuotaError):
    \"\"\"Raised when a debit exceeds available tenant quota.\"\"\"


@dataclass(frozen=True)
class LedgerEntry:
    \"\"\"Immutable record of a balance mutation.\"\"\"

    entry_id: int
    tenant_id: str
    delta: int
    balance_after: int
    reason: str
"""

REPOSITORY_PY = """\"\"\"In-memory storage layer for tenant quota accounts and ledger history.\"\"\"

from __future__ import annotations

import threading

from .models import AccountNotFoundError, LedgerEntry


class InMemoryQuotaStore:
    \"\"\"Thread-safe repository storing tenant balances and immutable ledger records.\"\"\"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._balances: dict[str, int] = {}
        self._entries: dict[str, list[LedgerEntry]] = {}
        self._seq = 0

    def create_account(self, tenant_id: str, initial_balance: int = 0) -> None:
        if not tenant_id or not tenant_id.strip():
            raise ValueError("tenant_id must be non-empty")
        if initial_balance < 0:
            raise ValueError("initial_balance must be non-negative")
        with self._lock:
            if tenant_id in self._balances:
                raise ValueError(f"Account already exists: {tenant_id}")
            self._balances[tenant_id] = initial_balance
            self._entries[tenant_id] = []

    def get_balance(self, tenant_id: str) -> int:
        with self._lock:
            if tenant_id not in self._balances:
                raise AccountNotFoundError(tenant_id)
            return self._balances[tenant_id]

    def set_balance(self, tenant_id: str, new_balance: int) -> None:
        with self._lock:
            if tenant_id not in self._balances:
                raise AccountNotFoundError(tenant_id)
            self._balances[tenant_id] = new_balance

    def append_entry(self, tenant_id: str, delta: int, balance_after: int, reason: str) -> LedgerEntry:
        with self._lock:
            if tenant_id not in self._entries:
                raise AccountNotFoundError(tenant_id)
            self._seq += 1
            entry = LedgerEntry(
                entry_id=self._seq,
                tenant_id=tenant_id,
                delta=delta,
                balance_after=balance_after,
                reason=reason,
            )
            self._entries[tenant_id].append(entry)
            return entry

    def list_entries(self, tenant_id: str) -> list[LedgerEntry]:
        with self._lock:
            if tenant_id not in self._entries:
                raise AccountNotFoundError(tenant_id)
            return list(self._entries[tenant_id])
"""

SERVICE_PY_BUGGY = """\"\"\"Quota accounting service implementing credits, debits, and transfers.\"\"\"

from __future__ import annotations

from .models import InsufficientQuotaError, LedgerEntry
from .repository import InMemoryQuotaStore


class QuotaService:
    \"\"\"Application service for mutating and querying tenant credit balances.\"\"\"

    def __init__(self, store: InMemoryQuotaStore) -> None:
        self._store = store

    @staticmethod
    def _validate_amount(amount: int) -> None:
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
            raise ValueError("amount must be a positive integer")

    def get_balance(self, tenant_id: str) -> int:
        return self._store.get_balance(tenant_id)

    def credit(self, tenant_id: str, amount: int, reason: str = "credit") -> LedgerEntry:
        self._validate_amount(amount)
        current = self._store.get_balance(tenant_id)
        updated = current + amount
        self._store.set_balance(tenant_id, updated)
        return self._store.append_entry(tenant_id, delta=amount, balance_after=updated, reason=reason)

    def debit(self, tenant_id: str, amount: int, reason: str = "debit") -> LedgerEntry:
        self._validate_amount(amount)
        current = self._store.get_balance(tenant_id)
        if current < amount:
            raise InsufficientQuotaError(
                f"Tenant {tenant_id} has balance {current}, cannot debit {amount}"
            )
        updated = current - amount
        self._store.set_balance(tenant_id, updated)
        return self._store.append_entry(tenant_id, delta=-amount, balance_after=updated, reason=reason)

    def list_entries(self, tenant_id: str) -> list[LedgerEntry]:
        return self._store.list_entries(tenant_id)
"""

SERVICE_PY_GOLD = """\"\"\"Quota accounting service implementing credits, debits, and transfers.\"\"\"

from __future__ import annotations

import threading

from .models import InsufficientQuotaError, LedgerEntry
from .repository import InMemoryQuotaStore


class QuotaService:
    \"\"\"Application service for mutating and querying tenant credit balances.\"\"\"

    def __init__(self, store: InMemoryQuotaStore) -> None:
        self._store = store
        self._tx_lock = threading.Lock()

    @staticmethod
    def _validate_amount(amount: int) -> None:
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
            raise ValueError("amount must be a positive integer")

    def get_balance(self, tenant_id: str) -> int:
        with self._tx_lock:
            return self._store.get_balance(tenant_id)

    def credit(self, tenant_id: str, amount: int, reason: str = "credit") -> LedgerEntry:
        self._validate_amount(amount)
        with self._tx_lock:
            current = self._store.get_balance(tenant_id)
            updated = current + amount
            self._store.set_balance(tenant_id, updated)
            return self._store.append_entry(tenant_id, delta=amount, balance_after=updated, reason=reason)

    def debit(self, tenant_id: str, amount: int, reason: str = "debit") -> LedgerEntry:
        self._validate_amount(amount)
        with self._tx_lock:
            current = self._store.get_balance(tenant_id)
            if current < amount:
                raise InsufficientQuotaError(
                    f"Tenant {tenant_id} has balance {current}, cannot debit {amount}"
                )
            updated = current - amount
            self._store.set_balance(tenant_id, updated)
            return self._store.append_entry(tenant_id, delta=-amount, balance_after=updated, reason=reason)

    def list_entries(self, tenant_id: str) -> list[LedgerEntry]:
        with self._tx_lock:
            return self._store.list_entries(tenant_id)
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for tenant quota service.\"\"\"

from __future__ import annotations

import unittest

from quota import AccountNotFoundError, InMemoryQuotaStore, InsufficientQuotaError, QuotaService


class TestQuotaPublic(unittest.TestCase):
    def setUp(self) -> None:
        self.store = InMemoryQuotaStore()
        self.store.create_account("acme", initial_balance=100)
        self.service = QuotaService(self.store)

    def test_credit_and_debit_sequential(self) -> None:
        e1 = self.service.credit("acme", 50, reason="topup")
        self.assertEqual(e1.balance_after, 150)
        e2 = self.service.debit("acme", 40, reason="usage")
        self.assertEqual(e2.balance_after, 110)
        self.assertEqual(self.service.get_balance("acme"), 110)
        self.assertEqual(len(self.service.list_entries("acme")), 2)

    def test_insufficient_quota_and_unknown_tenant(self) -> None:
        with self.assertRaises(InsufficientQuotaError):
            self.service.debit("acme", 101)
        self.assertEqual(self.service.get_balance("acme"), 100)
        with self.assertRaises(AccountNotFoundError):
            self.service.get_balance("missing")


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral lost-update concurrency oracle for QuotaService.\"\"\"

from __future__ import annotations

import threading
import unittest

from quota import InMemoryQuotaStore, InsufficientQuotaError, QuotaService


class BarrierQuotaStore(InMemoryQuotaStore):
    \"\"\"Public store subclass coordinating concurrent get_balance calls deterministically.\"\"\"

    def __init__(self, parties: int) -> None:
        super().__init__()
        self._barrier = threading.Barrier(parties)

    def get_balance(self, tenant_id: str) -> int:
        val = super().get_balance(tenant_id)
        try:
            self._barrier.wait(timeout=0.35)
        except threading.BrokenBarrierError:
            pass
        return val


class TestQuotaLostUpdateOracle(unittest.TestCase):
    def test_concurrent_credits_do_not_lose_updates(self) -> None:
        store = BarrierQuotaStore(parties=2)
        store.create_account("acme", initial_balance=100)
        service = QuotaService(store)

        t1 = threading.Thread(target=service.credit, args=("acme", 25, "c1"))
        t2 = threading.Thread(target=service.credit, args=("acme", 30, "c2"))
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())

        self.assertEqual(service.get_balance("acme"), 155)
        entries = service.list_entries("acme")
        self.assertEqual(len(entries), 2)
        self.assertEqual(sum(e.delta for e in entries), 55)

    def test_concurrent_debits_cannot_overdraw_or_double_spend(self) -> None:
        store = BarrierQuotaStore(parties=2)
        store.create_account("beta", initial_balance=100)
        service = QuotaService(store)

        outcomes: list[str] = []
        lock = threading.Lock()

        def do_debit() -> None:
            try:
                service.debit("beta", 70, "spend")
                with lock:
                    outcomes.append("ok")
            except InsufficientQuotaError:
                with lock:
                    outcomes.append("insufficient")

        t1 = threading.Thread(target=do_debit)
        t2 = threading.Thread(target=do_debit)
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())

        self.assertEqual(outcomes.count("ok"), 1)
        self.assertEqual(outcomes.count("insufficient"), 1)
        self.assertEqual(service.get_balance("beta"), 30)
        self.assertEqual(len(service.list_entries("beta")), 1)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C03_lost_update_quota",
    code="C03",
    category="concurrency",
    is_clean=False,
    title="Multi-file tenant quota ledger with non-atomic read-modify-write lost updates",
    spec_md=SPEC_MD,
    files={
        "quota/__init__.py": INIT_PY,
        "quota/models.py": MODELS_PY,
        "quota/repository.py": REPOSITORY_PY,
        "quota/service.py": SERVICE_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"quota/service.py": SERVICE_PY_GOLD},
)
