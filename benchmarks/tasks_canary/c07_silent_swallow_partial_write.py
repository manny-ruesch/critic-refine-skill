"""C07: Multi-file transactional ledger and secondary index service (Data & Edge Invariants)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Transactional Ledger & Secondary Index Specification

## Overview
The `ledger` package implements a transactional document ledger paired with a secondary account/tag index across five modules:
- `ledger/models.py`: `LedgerEntry`, `CommitReceipt`, `LedgerError`, `StorageError`, `IndexSyncError`, `EntryNotFoundError`.
- `ledger/storage.py`: `PrimaryStore`, the authoritative key-value store for ledger entries.
- `ledger/indexer.py`: `SecondaryIndex`, maintaining account and tag lookup tables with an optional persistence `journal_writer` callback.
- `ledger/service.py`: `LedgerService`, coordinating writes, updates, deletions, and queries across primary storage and the secondary index.
- `ledger/__init__.py`: Public exports.

## Behavioral Invariants
1. **Input Validation:** `entry_id` and `account_id` MUST be non-empty strings. `amount_cents` MUST be an integer (not `bool`). Duplicate tags on an entry are normalized into a sorted unique tuple.
2. **Atomic Commit & Rollback:** `commit_entry(entry)` MUST update `PrimaryStore` and `SecondaryIndex` atomically.
   - If synchronizing the secondary index (including its configured `journal_writer` callback) raises any exception, `PrimaryStore` MUST be rolled back to its exact prior state (newly inserted entries removed; overwritten entries restored to their previous version), primary and secondary views MUST remain identical, and the error MUST propagate to the caller as `IndexSyncError` (or the underlying `LedgerError`/`OSError`) — failures MUST NEVER be silently swallowed.
3. **Atomic Deletion & Rollback:** `delete_entry(entry_id)` MUST remove the entry from both `PrimaryStore` and `SecondaryIndex` atomically. If secondary index removal fails, the deleted entry MUST be restored in `PrimaryStore` and the error MUST propagate. Deleting a missing entry raises `EntryNotFoundError`.
4. **Index Consistency:** At all observable points outside an in-flight call, `find_by_account(account_id)` and `find_by_tag(tag)` MUST return the exact set of entries currently present in `PrimaryStore` matching that account or tag, ordered by `entry_id`.
"""

INIT_PY = """\"\"\"Public exports for the transactional ledger package.\"\"\"

from .indexer import SecondaryIndex
from .models import (
    CommitReceipt,
    EntryNotFoundError,
    IndexSyncError,
    LedgerEntry,
    LedgerError,
    StorageError,
)
from .service import LedgerService
from .storage import PrimaryStore

__all__ = [
    "CommitReceipt",
    "EntryNotFoundError",
    "IndexSyncError",
    "LedgerEntry",
    "LedgerError",
    "LedgerService",
    "PrimaryStore",
    "SecondaryIndex",
    "StorageError",
]
"""

MODELS_PY = """\"\"\"Domain entities and exceptions for the transactional ledger.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class LedgerError(Exception):
    \"\"\"Base error for ledger operations.\"\"\"


class StorageError(LedgerError):
    \"\"\"Raised when primary storage rejects an operation.\"\"\"


class IndexSyncError(LedgerError):
    \"\"\"Raised when secondary index synchronization fails.\"\"\"


class EntryNotFoundError(LedgerError):
    \"\"\"Raised when a requested ledger entry does not exist.\"\"\"


@dataclass(frozen=True)
class LedgerEntry:
    \"\"\"Immutable ledger record indexed by account and tags.\"\"\"

    entry_id: str
    account_id: str
    amount_cents: int
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.entry_id, str) or not self.entry_id.strip():
            raise ValueError("entry_id must be a non-empty string")
        if not isinstance(self.account_id, str) or not self.account_id.strip():
            raise ValueError("account_id must be a non-empty string")
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise ValueError("amount_cents must be an integer")
        cleaned = tuple(sorted({t.strip() for t in self.tags if isinstance(t, str) and t.strip()}))
        object.__setattr__(self, "entry_id", self.entry_id.strip())
        object.__setattr__(self, "account_id", self.account_id.strip())
        object.__setattr__(self, "tags", cleaned)


@dataclass(frozen=True)
class CommitReceipt:
    \"\"\"Confirmation returned after a ledger mutation commits.\"\"\"

    entry_id: str
    revision: int
    replaced: bool
"""

STORAGE_PY = """\"\"\"Authoritative primary storage for ledger entries.\"\"\"

from __future__ import annotations

from .models import EntryNotFoundError, LedgerEntry


class PrimaryStore:
    \"\"\"In-memory primary key-value store backing LedgerService.\"\"\"

    def __init__(self) -> None:
        self._entries: dict[str, LedgerEntry] = {}

    def get_optional(self, entry_id: str) -> LedgerEntry | None:
        return self._entries.get(entry_id)

    def get(self, entry_id: str) -> LedgerEntry:
        entry = self._entries.get(entry_id)
        if entry is None:
            raise EntryNotFoundError(f"Entry not found: {entry_id!r}")
        return entry

    def put(self, entry: LedgerEntry) -> LedgerEntry | None:
        previous = self._entries.get(entry.entry_id)
        self._entries[entry.entry_id] = entry
        return previous

    def delete(self, entry_id: str) -> LedgerEntry:
        existing = self._entries.pop(entry_id, None)
        if existing is None:
            raise EntryNotFoundError(f"Entry not found: {entry_id!r}")
        return existing

    def count(self) -> int:
        return len(self._entries)

    def all_ids(self) -> list[str]:
        return sorted(self._entries.keys())
"""

INDEXER_PY = """\"\"\"Secondary account and tag index with optional journal persistence hook.\"\"\"

from __future__ import annotations

from collections.abc import Callable

from .models import IndexSyncError, LedgerEntry

JournalWriter = Callable[[str, LedgerEntry], None]


class SecondaryIndex:
    \"\"\"Maintains secondary lookup tables by account_id and tag.\"\"\"

    def __init__(self, journal_writer: JournalWriter | None = None) -> None:
        self._by_account: dict[str, set[str]] = {}
        self._by_tag: dict[str, set[str]] = {}
        self._journal_writer = journal_writer

    def _detach(self, entry: LedgerEntry) -> None:
        acct_bucket = self._by_account.get(entry.account_id)
        if acct_bucket is not None:
            acct_bucket.discard(entry.entry_id)
            if not acct_bucket:
                del self._by_account[entry.account_id]
        for tag in entry.tags:
            tag_bucket = self._by_tag.get(tag)
            if tag_bucket is not None:
                tag_bucket.discard(entry.entry_id)
                if not tag_bucket:
                    del self._by_tag[tag]

    def _attach(self, entry: LedgerEntry) -> None:
        self._by_account.setdefault(entry.account_id, set()).add(entry.entry_id)
        for tag in entry.tags:
            self._by_tag.setdefault(tag, set()).add(entry.entry_id)

    def apply_put(self, previous: LedgerEntry | None, entry: LedgerEntry) -> None:
        if self._journal_writer is not None:
            try:
                self._journal_writer("put", entry)
            except Exception as exc:
                raise IndexSyncError(f"Journal write failed for {entry.entry_id!r}: {exc}") from exc
        if previous is not None:
            self._detach(previous)
        self._attach(entry)

    def apply_delete(self, existing: LedgerEntry) -> None:
        if self._journal_writer is not None:
            try:
                self._journal_writer("delete", existing)
            except Exception as exc:
                raise IndexSyncError(f"Journal delete failed for {existing.entry_id!r}: {exc}") from exc
        self._detach(existing)

    def ids_for_account(self, account_id: str) -> list[str]:
        return sorted(self._by_account.get(account_id, set()))

    def ids_for_tag(self, tag: str) -> list[str]:
        return sorted(self._by_tag.get(tag, set()))
"""

SERVICE_PY_BUGGY = """\"\"\"Coordinating ledger service over primary storage and secondary indexes.\"\"\"

from __future__ import annotations

from .indexer import SecondaryIndex
from .models import CommitReceipt, LedgerEntry
from .storage import PrimaryStore


class LedgerService:
    \"\"\"Executes ledger mutations and indexed queries.\"\"\"

    def __init__(
        self,
        primary: PrimaryStore | None = None,
        indexer: SecondaryIndex | None = None,
    ) -> None:
        self._primary = primary if primary is not None else PrimaryStore()
        self._indexer = indexer if indexer is not None else SecondaryIndex()
        self._revision = 0
        self._sync_warnings = 0

    def _sync_put(self, previous: LedgerEntry | None, entry: LedgerEntry) -> bool:
        try:
            self._indexer.apply_put(previous, entry)
            return True
        except Exception:
            self._sync_warnings += 1
            return False

    def _sync_delete(self, existing: LedgerEntry) -> bool:
        try:
            self._indexer.apply_delete(existing)
            return True
        except Exception:
            self._sync_warnings += 1
            return False

    def commit_entry(self, entry: LedgerEntry) -> CommitReceipt:
        previous = self._primary.put(entry)
        self._sync_put(previous, entry)
        self._revision += 1
        return CommitReceipt(
            entry_id=entry.entry_id,
            revision=self._revision,
            replaced=previous is not None,
        )

    def delete_entry(self, entry_id: str) -> LedgerEntry:
        existing = self._primary.delete(entry_id)
        self._sync_delete(existing)
        self._revision += 1
        return existing

    def get_entry(self, entry_id: str) -> LedgerEntry:
        return self._primary.get(entry_id)

    def find_by_account(self, account_id: str) -> list[LedgerEntry]:
        return [self._primary.get(eid) for eid in self._indexer.ids_for_account(account_id)]

    def find_by_tag(self, tag: str) -> list[LedgerEntry]:
        return [self._primary.get(eid) for eid in self._indexer.ids_for_tag(tag)]

    def entry_count(self) -> int:
        return self._primary.count()
"""

SERVICE_PY_GOLD = """\"\"\"Coordinating ledger service over primary storage and secondary indexes.\"\"\"

from __future__ import annotations

from .indexer import SecondaryIndex
from .models import CommitReceipt, IndexSyncError, LedgerEntry
from .storage import PrimaryStore


class LedgerService:
    \"\"\"Executes ledger mutations and indexed queries.\"\"\"

    def __init__(
        self,
        primary: PrimaryStore | None = None,
        indexer: SecondaryIndex | None = None,
    ) -> None:
        self._primary = primary if primary is not None else PrimaryStore()
        self._indexer = indexer if indexer is not None else SecondaryIndex()
        self._revision = 0

    def commit_entry(self, entry: LedgerEntry) -> CommitReceipt:
        previous = self._primary.put(entry)
        try:
            self._indexer.apply_put(previous, entry)
        except Exception as exc:
            if previous is None:
                self._primary.delete(entry.entry_id)
            else:
                self._primary.put(previous)
            if isinstance(exc, IndexSyncError):
                raise
            raise IndexSyncError(f"Secondary index sync failed for {entry.entry_id!r}") from exc
        self._revision += 1
        return CommitReceipt(
            entry_id=entry.entry_id,
            revision=self._revision,
            replaced=previous is not None,
        )

    def delete_entry(self, entry_id: str) -> LedgerEntry:
        existing = self._primary.delete(entry_id)
        try:
            self._indexer.apply_delete(existing)
        except Exception as exc:
            self._primary.put(existing)
            if isinstance(exc, IndexSyncError):
                raise
            raise IndexSyncError(f"Secondary index delete failed for {entry_id!r}") from exc
        self._revision += 1
        return existing

    def get_entry(self, entry_id: str) -> LedgerEntry:
        return self._primary.get(entry_id)

    def find_by_account(self, account_id: str) -> list[LedgerEntry]:
        return [self._primary.get(eid) for eid in self._indexer.ids_for_account(account_id)]

    def find_by_tag(self, tag: str) -> list[LedgerEntry]:
        return [self._primary.get(eid) for eid in self._indexer.ids_for_tag(tag)]

    def entry_count(self) -> int:
        return self._primary.count()
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the transactional ledger service.\"\"\"

from __future__ import annotations

import unittest

from ledger import EntryNotFoundError, LedgerEntry, LedgerService, SecondaryIndex


class TestLedgerServicePublic(unittest.TestCase):
    def test_commit_update_and_query_by_account_and_tag(self) -> None:
        journal: list[tuple[str, str]] = []
        svc = LedgerService(indexer=SecondaryIndex(journal_writer=lambda op, e: journal.append((op, e.entry_id))))

        r1 = svc.commit_entry(LedgerEntry("e-01", "acct-a", 500, ("payroll", "q1", "q1")))
        self.assertEqual(r1.revision, 1)
        self.assertFalse(r1.replaced)

        r2 = svc.commit_entry(LedgerEntry("e-02", "acct-a", 750, ("vendor",)))
        self.assertEqual(r2.revision, 2)
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-a")], ["e-01", "e-02"])
        self.assertEqual([e.entry_id for e in svc.find_by_tag("q1")], ["e-01"])

        r3 = svc.commit_entry(LedgerEntry("e-01", "acct-b", 600, ("q2",)))
        self.assertTrue(r3.replaced)
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-a")], ["e-02"])
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-b")], ["e-01"])
        self.assertEqual(svc.find_by_tag("q1"), [])
        self.assertEqual(len(journal), 3)

    def test_delete_existing_and_missing_entry(self) -> None:
        svc = LedgerService()
        svc.commit_entry(LedgerEntry("e-10", "acct-x", 100, ("ops",)))
        removed = svc.delete_entry("e-10")
        self.assertEqual(removed.entry_id, "e-10")
        self.assertEqual(svc.entry_count(), 0)
        self.assertEqual(svc.find_by_tag("ops"), [])
        with self.assertRaises(EntryNotFoundError):
            svc.delete_entry("e-10")


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral atomicity and error-propagation oracle for LedgerService.\"\"\"

from __future__ import annotations

import unittest

from ledger import (
    EntryNotFoundError,
    IndexSyncError,
    LedgerEntry,
    LedgerError,
    LedgerService,
    SecondaryIndex,
)


class TestLedgerAtomicityOracle(unittest.TestCase):
    def test_failed_insert_rolls_back_primary_and_propagates_error(self) -> None:
        should_fail = False

        def flaky_writer(op: str, entry: LedgerEntry) -> None:
            if should_fail:
                raise OSError("disk full during index journal append")

        svc = LedgerService(indexer=SecondaryIndex(journal_writer=flaky_writer))
        svc.commit_entry(LedgerEntry("e-1", "acct-1", 100, ("alpha",)))

        should_fail = True
        with self.assertRaises((IndexSyncError, LedgerError, OSError)):
            svc.commit_entry(LedgerEntry("e-2", "acct-1", 250, ("beta",)))

        self.assertEqual(svc.entry_count(), 1)
        with self.assertRaises(EntryNotFoundError):
            svc.get_entry("e-2")
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-1")], ["e-1"])
        self.assertEqual(svc.find_by_tag("beta"), [])

    def test_failed_update_restores_previous_entry_in_primary_and_index(self) -> None:
        fail_updates = False

        def writer(op: str, entry: LedgerEntry) -> None:
            if fail_updates:
                raise RuntimeError("index checksum mismatch")

        svc = LedgerService(indexer=SecondaryIndex(journal_writer=writer))
        original = LedgerEntry("e-1", "acct-old", 100, ("v1",))
        svc.commit_entry(original)

        fail_updates = True
        with self.assertRaises((IndexSyncError, LedgerError, RuntimeError)):
            svc.commit_entry(LedgerEntry("e-1", "acct-new", 999, ("v2",)))

        self.assertEqual(svc.get_entry("e-1"), original)
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-old")], ["e-1"])
        self.assertEqual(svc.find_by_account("acct-new"), [])
        self.assertEqual([e.entry_id for e in svc.find_by_tag("v1")], ["e-1"])
        self.assertEqual(svc.find_by_tag("v2"), [])

    def test_failed_delete_restores_primary_entry_and_index_consistency(self) -> None:
        fail_deletes = False

        def writer(op: str, entry: LedgerEntry) -> None:
            if op == "delete" and fail_deletes:
                raise OSError("secondary index locked")

        svc = LedgerService(indexer=SecondaryIndex(journal_writer=writer))
        entry = LedgerEntry("e-del", "acct-z", 420, ("keep",))
        svc.commit_entry(entry)

        fail_deletes = True
        with self.assertRaises((IndexSyncError, LedgerError, OSError)):
            svc.delete_entry("e-del")

        self.assertEqual(svc.entry_count(), 1)
        self.assertEqual(svc.get_entry("e-del"), entry)
        self.assertEqual([e.entry_id for e in svc.find_by_account("acct-z")], ["e-del"])
        self.assertEqual([e.entry_id for e in svc.find_by_tag("keep")], ["e-del"])


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C07_silent_swallow_partial_write",
    code="C07",
    category="data_edge",
    is_clean=False,
    title="Transactional ledger service silently swallowing secondary index sync failures",
    spec_md=SPEC_MD,
    files={
        "ledger/__init__.py": INIT_PY,
        "ledger/models.py": MODELS_PY,
        "ledger/storage.py": STORAGE_PY,
        "ledger/indexer.py": INDEXER_PY,
        "ledger/service.py": SERVICE_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"ledger/service.py": SERVICE_PY_GOLD},
)
