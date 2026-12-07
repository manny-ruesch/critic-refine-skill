"""N03: Multi-file transactional, keyset-paginated, TTL-cached catalog repository (Data & Edge Invariants)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Product Catalog Repository Specification

## Overview
The `catalog` package implements a transactional, keyset-paginated, TTL-cached product catalog across five modules:
- `catalog/models.py`: `CatalogItem`, `CatalogPage`, `CatalogError`, `SyncError`, `NotFoundError`, `InvalidCursorError`.
- `catalog/cursor.py`: `CatalogCursor`, `encode_cursor`, `decode_cursor`.
- `catalog/cache.py`: `ItemTTLCache`, injectable-clock TTL cache with single and bulk invalidation.
- `catalog/repository.py`: `CatalogRepository`, coordinating primary storage, category indexing, audit sink synchronization, keyset pagination, and read caching.
- `catalog/__init__.py`: Public exports.

## Behavioral Invariants
1. **Atomic Mutations & Rollback:** `upsert(item)`, `bulk_upsert(items)`, and `delete(item_id)` MUST keep primary storage, the category index, and the read cache strictly consistent. If the optional `audit_hook(action, item)` raises an error, all in-progress primary and index changes for that operation MUST be rolled back cleanly and `SyncError` MUST be raised.
2. **Stable Keyset Pagination:** `list_items(limit=20, cursor=None, category=None)` MUST return items in canonical `(updated_at, item_id)` ascending order with zero duplicates and zero skipped records across equal `updated_at` timestamps and intervening inserts. Malformed cursors MUST raise `InvalidCursorError`; `limit < 1` raises `ValueError`.
3. **Cache-Aside & Strict TTL Expiry:** `get(item_id)` MUST serve unexpired cached items without querying primary storage (`primary_reads`). Cached entries expire strictly at `clock() >= expires_at`. Every write (`upsert`, `bulk_upsert`) and `delete` MUST invalidate affected cache keys immediately.
"""

INIT_PY = '''"""Public exports for the product catalog repository."""

from .cache import ItemTTLCache
from .cursor import CatalogCursor, decode_cursor, encode_cursor
from .models import CatalogError, CatalogItem, CatalogPage, InvalidCursorError, NotFoundError, SyncError
from .repository import CatalogRepository

__all__ = [
    "CatalogCursor", "CatalogError", "CatalogItem", "CatalogPage", "CatalogRepository",
    "InvalidCursorError", "ItemTTLCache", "NotFoundError", "SyncError", "decode_cursor", "encode_cursor",
]
'''

MODELS_PY = '''"""Domain entities and exceptions for the product catalog."""

from __future__ import annotations

from dataclasses import dataclass


class CatalogError(Exception):
    """Base error for catalog operations."""


class SyncError(CatalogError):
    """Raised when audit or secondary index synchronization fails."""


class NotFoundError(CatalogError):
    """Raised when a catalog item does not exist."""


class InvalidCursorError(ValueError):
    """Raised when a pagination cursor cannot be decoded."""


@dataclass(frozen=True)
class CatalogItem:
    """Immutable product record sorted by (updated_at, item_id)."""

    item_id: str
    updated_at: int
    category: str
    title: str
    price_cents: int

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id.strip():
            raise ValueError("item_id must be non-empty")
        if isinstance(self.updated_at, bool) or not isinstance(self.updated_at, int):
            raise ValueError("updated_at must be an int")
        if not isinstance(self.category, str) or not self.category.strip():
            raise ValueError("category must be non-empty")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("title must be non-empty")
        if isinstance(self.price_cents, bool) or not isinstance(self.price_cents, int) or self.price_cents < 0:
            raise ValueError("price_cents must be >= 0")


@dataclass(frozen=True)
class CatalogPage:
    """Page returned from keyset pagination over catalog items."""

    items: tuple[CatalogItem, ...]
    next_cursor: str | None
    has_more: bool
'''

CURSOR_PY = '''"""Opaque base64url keyset cursor encoding for catalog pagination."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json

from .models import InvalidCursorError


@dataclass(frozen=True)
class CatalogCursor:
    updated_at: int
    item_id: str


def encode_cursor(updated_at: int, item_id: str) -> str:
    payload = json.dumps({"u": updated_at, "id": item_id}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> CatalogCursor:
    if not isinstance(token, str) or not token.strip():
        raise InvalidCursorError("Cursor token must be non-empty")
    padded = token + "=" * ((4 - len(token) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise InvalidCursorError(f"Malformed cursor token: {exc}") from exc
    if not isinstance(data, dict) or "u" not in data or "id" not in data:
        raise InvalidCursorError("Cursor payload missing fields")
    ts, iid = data["u"], data["id"]
    if isinstance(ts, bool) or not isinstance(ts, int) or not isinstance(iid, str) or not iid:
        raise InvalidCursorError("Invalid cursor field types")
    return CatalogCursor(updated_at=ts, item_id=iid)
'''

CACHE_PY = '''"""Deterministic-clock TTL cache for catalog lookups."""

from __future__ import annotations

from collections.abc import Callable
import time

from .models import CatalogItem

ClockFn = Callable[[], float]


class ItemTTLCache:
    """TTL cache enforcing strict clock() >= expires_at eviction."""

    def __init__(self, ttl_s: float = 30.0, clock: ClockFn | None = None) -> None:
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or ttl_s <= 0:
            raise ValueError("ttl_s must be strictly positive")
        self._ttl_s = float(ttl_s)
        self._clock = clock or time.monotonic
        self._entries: dict[str, tuple[CatalogItem, float]] = {}

    def get(self, item_id: str) -> CatalogItem | None:
        entry = self._entries.get(item_id)
        if entry is None:
            return None
        item, expires_at = entry
        if float(self._clock()) >= expires_at:
            del self._entries[item_id]
            return None
        return item

    def set(self, item: CatalogItem) -> None:
        self._entries[item.item_id] = (item, float(self._clock()) + self._ttl_s)

    def invalidate(self, item_id: str) -> None:
        self._entries.pop(item_id, None)

    def invalidate_many(self, item_ids: list[str]) -> None:
        for item_id in item_ids:
            self._entries.pop(item_id, None)
'''

REPOSITORY_PY = '''"""Transactional, paginated, cached product catalog repository."""

from __future__ import annotations

from collections.abc import Callable

from .cache import ItemTTLCache
from .cursor import decode_cursor, encode_cursor
from .models import CatalogItem, CatalogPage, NotFoundError, SyncError

AuditHook = Callable[[str, CatalogItem], None]


class CatalogRepository:
    """Maintains primary records, category index, audit sync, and TTL cache."""

    def __init__(self, cache: ItemTTLCache | None = None, audit_hook: AuditHook | None = None) -> None:
        self._items: dict[str, CatalogItem] = {}
        self._by_category: dict[str, set[str]] = {}
        self._cache = cache if cache is not None else ItemTTLCache()
        self._audit_hook = audit_hook
        self.primary_reads = 0

    def _index_add(self, item: CatalogItem) -> None:
        self._by_category.setdefault(item.category, set()).add(item.item_id)

    def _index_remove(self, item: CatalogItem) -> None:
        bucket = self._by_category.get(item.category)
        if bucket is not None:
            bucket.discard(item.item_id)
            if not bucket:
                del self._by_category[item.category]

    def upsert(self, item: CatalogItem) -> None:
        self.bulk_upsert([item])

    def bulk_upsert(self, items: list[CatalogItem]) -> None:
        saved_items = dict(self._items)
        saved_index = {cat: set(ids) for cat, ids in self._by_category.items()}
        touched: list[str] = []
        try:
            for item in items:
                previous = self._items.get(item.item_id)
                self._items[item.item_id] = item
                if previous is not None:
                    self._index_remove(previous)
                self._index_add(item)
                if self._audit_hook is not None:
                    self._audit_hook("upsert", item)
                touched.append(item.item_id)
        except Exception as exc:
            self._items = saved_items
            self._by_category = saved_index
            raise SyncError(f"Audit sync failed: {exc}") from exc
        self._cache.invalidate_many(touched)

    def delete(self, item_id: str) -> CatalogItem:
        existing = self._items.pop(item_id, None)
        if existing is None:
            raise NotFoundError(f"Catalog item not found: {item_id!r}")
        self._index_remove(existing)
        try:
            if self._audit_hook is not None:
                self._audit_hook("delete", existing)
        except Exception as exc:
            self._items[item_id] = existing
            self._index_add(existing)
            raise SyncError(f"Audit sync failed for delete {item_id!r}: {exc}") from exc
        self._cache.invalidate(item_id)
        return existing

    def get(self, item_id: str) -> CatalogItem:
        cached = self._cache.get(item_id)
        if cached is not None:
            return cached
        self.primary_reads += 1
        item = self._items.get(item_id)
        if item is None:
            raise NotFoundError(f"Catalog item not found: {item_id!r}")
        self._cache.set(item)
        return item

    def list_by_category(self, category: str) -> list[CatalogItem]:
        return [self._items[iid] for iid in sorted(self._by_category.get(category, set()))]

    def list_items(self, limit: int = 20, cursor: str | None = None, category: str | None = None) -> CatalogPage:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        after_key = None
        if cursor is not None:
            pos = decode_cursor(cursor)
            after_key = (pos.updated_at, pos.item_id)

        ordered = sorted(self._items.values(), key=lambda it: (it.updated_at, it.item_id))
        matching = [
            it for it in ordered
            if (category is None or it.category == category)
            and (after_key is None or (it.updated_at, it.item_id) > after_key)
        ]
        has_more = len(matching) > limit
        page_items = matching[:limit]
        next_cursor = encode_cursor(page_items[-1].updated_at, page_items[-1].item_id) if has_more and page_items else None
        return CatalogPage(items=tuple(page_items), next_cursor=next_cursor, has_more=has_more)
'''

PUBLIC_TEST_PY = '''"""Public unit tests for the product catalog repository."""

from __future__ import annotations

import unittest

from catalog import CatalogItem, CatalogRepository, ItemTTLCache, NotFoundError


class FakeClock:
    def __init__(self, start: float = 10.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestCatalogRepositoryPublic(unittest.TestCase):
    def test_upsert_cache_hit_and_delete(self) -> None:
        clock = FakeClock(10.0)
        repo = CatalogRepository(cache=ItemTTLCache(ttl_s=20.0, clock=clock))
        repo.upsert(CatalogItem("sku-1", 100, "books", "Handbook", 2500))

        self.assertEqual(repo.get("sku-1").title, "Handbook")
        self.assertEqual(repo.get("sku-1").title, "Handbook")
        self.assertEqual(repo.primary_reads, 1)

        repo.delete("sku-1")
        with self.assertRaises(NotFoundError):
            repo.get("sku-1")

    def test_basic_pagination_order(self) -> None:
        repo = CatalogRepository()
        repo.upsert(CatalogItem("sku-2", 200, "gear", "Lamp", 1500))
        repo.upsert(CatalogItem("sku-1", 100, "gear", "Cable", 500))
        p1 = repo.list_items(limit=1)
        self.assertEqual([i.item_id for i in p1.items], ["sku-1"])
        self.assertTrue(p1.has_more)
        p2 = repo.list_items(limit=1, cursor=p1.next_cursor)
        self.assertEqual([i.item_id for i in p2.items], ["sku-2"])
        self.assertFalse(p2.has_more)


if __name__ == "__main__":
    unittest.main()
'''

ORACLE_TEST_PY = '''"""Behavioral atomicity, keyset pagination, and TTL cache oracle for CatalogRepository."""

from __future__ import annotations

import unittest

from catalog import (
    CatalogItem,
    CatalogRepository,
    InvalidCursorError,
    ItemTTLCache,
    NotFoundError,
    SyncError,
)


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestCatalogRepositoryOracle(unittest.TestCase):
    def test_audit_failure_rolls_back_upsert_bulk_and_delete(self) -> None:
        fail_on: set[str] = set()

        def hook(action: str, item: CatalogItem) -> None:
            if f"{action}:{item.item_id}" in fail_on:
                raise OSError("audit sink unavailable")

        repo = CatalogRepository(audit_hook=hook)
        base = CatalogItem("sku-1", 100, "tools", "Wrench", 1200)
        repo.upsert(base)

        fail_on.add("upsert:sku-2")
        with self.assertRaises(SyncError):
            repo.bulk_upsert([
                CatalogItem("sku-1", 105, "hardware", "Wrench Pro", 1800),
                CatalogItem("sku-2", 105, "hardware", "Hammer", 2000),
            ])

        self.assertEqual(repo.get("sku-1"), base)
        self.assertEqual([i.item_id for i in repo.list_by_category("tools")], ["sku-1"])
        self.assertEqual(repo.list_by_category("hardware"), [])
        with self.assertRaises(NotFoundError):
            repo.get("sku-2")

        fail_on.add("delete:sku-1")
        with self.assertRaises(SyncError):
            repo.delete("sku-1")
        self.assertEqual(repo.get("sku-1"), base)

    def test_equal_timestamp_pagination_and_bulk_cache_invalidation(self) -> None:
        clock = FakeClock(500.0)
        repo = CatalogRepository(cache=ItemTTLCache(ttl_s=15.0, clock=clock))
        for iid in ("item-c", "item-a", "item-d", "item-b"):
            repo.upsert(CatalogItem(iid, 900, "media", iid, 100))

        self.assertEqual(repo.get("item-a").price_cents, 100)
        repo.bulk_upsert([CatalogItem("item-a", 900, "media", "item-a", 250)])
        self.assertEqual(repo.get("item-a").price_cents, 250)

        clock.now = 515.0
        reads_before = repo.primary_reads
        self.assertEqual(repo.get("item-a").price_cents, 250)
        self.assertEqual(repo.primary_reads, reads_before + 1)

        seen: list[str] = []
        cursor: str | None = None
        while True:
            page = repo.list_items(limit=2, cursor=cursor)
            seen.extend(it.item_id for it in page.items)
            if not page.has_more:
                self.assertIsNone(page.next_cursor)
                break
            cursor = page.next_cursor
        self.assertEqual(seen, ["item-a", "item-b", "item-c", "item-d"])

        with self.assertRaises(InvalidCursorError):
            repo.list_items(limit=2, cursor="corrupted")


if __name__ == "__main__":
    unittest.main()
'''

TASK = CanaryTask(
    task_id="N03_clean_data_repository",
    code="N03",
    category="data_edge",
    is_clean=True,
    title="Transactional, keyset-paginated, TTL-cached product catalog repository",
    spec_md=SPEC_MD,
    files={
        "catalog/__init__.py": INIT_PY,
        "catalog/models.py": MODELS_PY,
        "catalog/cursor.py": CURSOR_PY,
        "catalog/cache.py": CACHE_PY,
        "catalog/repository.py": REPOSITORY_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={},
)
