"""C09: Multi-file cache-aside configuration repository (Data & Edge Invariants)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Cache-Aside Configuration Repository Specification

## Overview
The `configstore` package implements a namespaced configuration repository with a TTL cache-aside layer across five modules:
- `configstore/models.py`: `ConfigItem`, `CacheEntry`, `ConfigNotFoundError`.
- `configstore/backend.py`: `ConfigBackend`, authoritative backing store with read instrumentation (`read_count`).
- `configstore/cache.py`: `TTLCache`, deterministic-clock TTL cache supporting single and bulk lookups.
- `configstore/repository.py`: `CachedConfigRepository`, coordinating cache-aside reads, single/bulk writes, and deletions.
- `configstore/__init__.py`: Public exports.

## Behavioral Invariants
1. **Cache-Aside Read Efficiency:** `get(key)` and `get_many(keys)` MUST serve unexpired cached values without issuing redundant reads to `ConfigBackend`.
2. **Strict TTL Expiry:** Every cached entry expires when `clock() >= expires_at`. Expired entries MUST NEVER be returned by `get(key)` or `get_many(keys)`; instead they MUST be reloaded from `ConfigBackend` (or raise `ConfigNotFoundError` if deleted).
3. **Read-Your-Own-Writes Consistency:** Every mutating operation — `put(key, value, namespace)`, `bulk_put(items, namespace)`, `delete(key)`, and `delete_namespace(namespace)` — MUST immediately invalidate or update all affected cached keys so subsequent `get(key)` and `get_many(keys)` calls NEVER observe stale pre-mutation values or ghost deleted entries.
4. **Input Validation:** Keys and namespaces MUST be non-empty strings; `ttl_s` MUST be strictly positive (`> 0`).
"""

INIT_PY = """\"\"\"Public exports for the cache-aside configuration store.\"\"\"

from .backend import ConfigBackend
from .cache import TTLCache
from .models import CacheEntry, ConfigItem, ConfigNotFoundError
from .repository import CachedConfigRepository

__all__ = [
    "CacheEntry",
    "CachedConfigRepository",
    "ConfigBackend",
    "ConfigItem",
    "ConfigNotFoundError",
    "TTLCache",
]
"""

MODELS_PY = """\"\"\"Domain types and errors for the configuration store.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class ConfigNotFoundError(KeyError):
    \"\"\"Raised when a requested configuration key does not exist.\"\"\"


@dataclass(frozen=True)
class ConfigItem:
    \"\"\"Versioned configuration value belonging to a namespace.\"\"\"

    key: str
    value: str
    version: int
    namespace: str = "default"


@dataclass(frozen=True)
class CacheEntry:
    \"\"\"Cached configuration item paired with its absolute expiration timestamp.\"\"\"

    item: ConfigItem
    expires_at: float
"""

BACKEND_PY = """\"\"\"Authoritative backing store for configuration items.\"\"\"

from __future__ import annotations

from .models import ConfigItem, ConfigNotFoundError


class ConfigBackend:
    \"\"\"In-memory authoritative store with read-count telemetry.\"\"\"

    def __init__(self) -> None:
        self._items: dict[str, ConfigItem] = {}
        self.read_count = 0

    def get(self, key: str) -> ConfigItem:
        self.read_count += 1
        item = self._items.get(key)
        if item is None:
            raise ConfigNotFoundError(f"Unknown config key: {key!r}")
        return item

    def put(self, key: str, value: str, namespace: str = "default") -> ConfigItem:
        existing = self._items.get(key)
        next_version = 1 if existing is None else existing.version + 1
        item = ConfigItem(key=key, value=value, version=next_version, namespace=namespace)
        self._items[key] = item
        return item

    def put_many(self, mapping: dict[str, str], namespace: str = "default") -> list[ConfigItem]:
        updated: list[ConfigItem] = []
        for key, value in mapping.items():
            updated.append(self.put(key, value, namespace=namespace))
        return updated

    def delete(self, key: str) -> ConfigItem:
        existing = self._items.pop(key, None)
        if existing is None:
            raise ConfigNotFoundError(f"Unknown config key: {key!r}")
        return existing

    def delete_namespace(self, namespace: str) -> list[str]:
        removed = [k for k, v in self._items.items() if v.namespace == namespace]
        for key in removed:
            del self._items[key]
        return sorted(removed)
"""

CACHE_PY_BUGGY = """\"\"\"Deterministic-clock TTL cache for configuration items.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import time

from .models import CacheEntry, ConfigItem

ClockFn = Callable[[], float]


class TTLCache:
    \"\"\"Stores ConfigItem entries with per-entry expiration timestamps.\"\"\"

    def __init__(self, default_ttl_s: float = 30.0, clock: ClockFn | None = None) -> None:
        if isinstance(default_ttl_s, bool) or not isinstance(default_ttl_s, (int, float)) or default_ttl_s <= 0:
            raise ValueError("default_ttl_s must be strictly positive")
        self._default_ttl_s = float(default_ttl_s)
        self._clock = clock or time.monotonic
        self._entries: dict[str, CacheEntry] = {}

    def get(self, key: str) -> ConfigItem | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if float(self._clock()) >= entry.expires_at:
            del self._entries[key]
            return None
        return entry.item

    def get_many(self, keys: list[str]) -> dict[str, ConfigItem]:
        hits: dict[str, ConfigItem] = {}
        for key in keys:
            entry = self._entries.get(key)
            if entry is not None:
                hits[key] = entry.item
        return hits

    def set(self, key: str, item: ConfigItem, ttl_s: float | None = None) -> None:
        effective_ttl = self._default_ttl_s if ttl_s is None else float(ttl_s)
        if effective_ttl <= 0:
            raise ValueError("ttl_s must be strictly positive")
        expires_at = float(self._clock()) + effective_ttl
        self._entries[key] = CacheEntry(item=item, expires_at=expires_at)

    def invalidate(self, key: str) -> None:
        self._entries.pop(key, None)

    def invalidate_many(self, keys: list[str]) -> None:
        for key in keys:
            self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()
"""

CACHE_PY_GOLD = """\"\"\"Deterministic-clock TTL cache for configuration items.\"\"\"

from __future__ import annotations

from collections.abc import Callable
import time

from .models import CacheEntry, ConfigItem

ClockFn = Callable[[], float]


class TTLCache:
    \"\"\"Stores ConfigItem entries with per-entry expiration timestamps.\"\"\"

    def __init__(self, default_ttl_s: float = 30.0, clock: ClockFn | None = None) -> None:
        if isinstance(default_ttl_s, bool) or not isinstance(default_ttl_s, (int, float)) or default_ttl_s <= 0:
            raise ValueError("default_ttl_s must be strictly positive")
        self._default_ttl_s = float(default_ttl_s)
        self._clock = clock or time.monotonic
        self._entries: dict[str, CacheEntry] = {}

    def get(self, key: str) -> ConfigItem | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if float(self._clock()) >= entry.expires_at:
            del self._entries[key]
            return None
        return entry.item

    def get_many(self, keys: list[str]) -> dict[str, ConfigItem]:
        hits: dict[str, ConfigItem] = {}
        for key in keys:
            item = self.get(key)
            if item is not None:
                hits[key] = item
        return hits

    def set(self, key: str, item: ConfigItem, ttl_s: float | None = None) -> None:
        effective_ttl = self._default_ttl_s if ttl_s is None else float(ttl_s)
        if effective_ttl <= 0:
            raise ValueError("ttl_s must be strictly positive")
        expires_at = float(self._clock()) + effective_ttl
        self._entries[key] = CacheEntry(item=item, expires_at=expires_at)

    def invalidate(self, key: str) -> None:
        self._entries.pop(key, None)

    def invalidate_many(self, keys: list[str]) -> None:
        for key in keys:
            self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()
"""

REPOSITORY_PY_BUGGY = """\"\"\"Cache-aside configuration repository facade.\"\"\"

from __future__ import annotations

from .backend import ConfigBackend
from .cache import TTLCache
from .models import ConfigItem


class CachedConfigRepository:
    \"\"\"Combines ConfigBackend with a TTLCache for low-latency reads.\"\"\"

    def __init__(self, backend: ConfigBackend, cache: TTLCache) -> None:
        self._backend = backend
        self._cache = cache

    @staticmethod
    def _validate_name(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        return value.strip()

    def get(self, key: str) -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        cached = self._cache.get(clean_key)
        if cached is not None:
            return cached
        item = self._backend.get(clean_key)
        self._cache.set(clean_key, item)
        return item

    def get_many(self, keys: list[str]) -> dict[str, ConfigItem]:
        clean_keys = [self._validate_name(k, "key") for k in keys]
        results = self._cache.get_many(clean_keys)
        for key in clean_keys:
            if key not in results:
                item = self._backend.get(key)
                self._cache.set(key, item)
                results[key] = item
        return results

    def put(self, key: str, value: str, namespace: str = "default") -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        clean_ns = self._validate_name(namespace, "namespace")
        item = self._backend.put(clean_key, value, namespace=clean_ns)
        self._cache.invalidate(clean_key)
        return item

    def bulk_put(self, mapping: dict[str, str], namespace: str = "default") -> list[ConfigItem]:
        clean_ns = self._validate_name(namespace, "namespace")
        cleaned = {self._validate_name(k, "key"): v for k, v in mapping.items()}
        return self._backend.put_many(cleaned, namespace=clean_ns)

    def delete(self, key: str) -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        removed = self._backend.delete(clean_key)
        self._cache.invalidate(clean_key)
        return removed

    def delete_namespace(self, namespace: str) -> list[str]:
        clean_ns = self._validate_name(namespace, "namespace")
        return self._backend.delete_namespace(clean_ns)
"""

REPOSITORY_PY_GOLD = """\"\"\"Cache-aside configuration repository facade.\"\"\"

from __future__ import annotations

from .backend import ConfigBackend
from .cache import TTLCache
from .models import ConfigItem


class CachedConfigRepository:
    \"\"\"Combines ConfigBackend with a TTLCache for low-latency reads.\"\"\"

    def __init__(self, backend: ConfigBackend, cache: TTLCache) -> None:
        self._backend = backend
        self._cache = cache

    @staticmethod
    def _validate_name(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        return value.strip()

    def get(self, key: str) -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        cached = self._cache.get(clean_key)
        if cached is not None:
            return cached
        item = self._backend.get(clean_key)
        self._cache.set(clean_key, item)
        return item

    def get_many(self, keys: list[str]) -> dict[str, ConfigItem]:
        clean_keys = [self._validate_name(k, "key") for k in keys]
        results = self._cache.get_many(clean_keys)
        for key in clean_keys:
            if key not in results:
                item = self._backend.get(key)
                self._cache.set(key, item)
                results[key] = item
        return results

    def put(self, key: str, value: str, namespace: str = "default") -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        clean_ns = self._validate_name(namespace, "namespace")
        item = self._backend.put(clean_key, value, namespace=clean_ns)
        self._cache.invalidate(clean_key)
        return item

    def bulk_put(self, mapping: dict[str, str], namespace: str = "default") -> list[ConfigItem]:
        clean_ns = self._validate_name(namespace, "namespace")
        cleaned = {self._validate_name(k, "key"): v for k, v in mapping.items()}
        updated = self._backend.put_many(cleaned, namespace=clean_ns)
        self._cache.invalidate_many(list(cleaned.keys()))
        return updated

    def delete(self, key: str) -> ConfigItem:
        clean_key = self._validate_name(key, "key")
        removed = self._backend.delete(clean_key)
        self._cache.invalidate(clean_key)
        return removed

    def delete_namespace(self, namespace: str) -> list[str]:
        clean_ns = self._validate_name(namespace, "namespace")
        removed_keys = self._backend.delete_namespace(clean_ns)
        self._cache.invalidate_many(removed_keys)
        return removed_keys
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the cache-aside configuration repository.\"\"\"

from __future__ import annotations

import unittest

from configstore import CachedConfigRepository, ConfigBackend, ConfigNotFoundError, TTLCache


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestCachedConfigPublic(unittest.TestCase):
    def test_cache_hit_and_single_key_invalidation(self) -> None:
        clock = FakeClock(100.0)
        backend = ConfigBackend()
        repo = CachedConfigRepository(backend, TTLCache(default_ttl_s=10.0, clock=clock))

        repo.put("feature.dark_mode", "off")
        first = repo.get("feature.dark_mode")
        second = repo.get("feature.dark_mode")
        self.assertEqual(first.value, "off")
        self.assertEqual(second.value, "off")
        self.assertEqual(backend.read_count, 1)

        repo.put("feature.dark_mode", "on")
        updated = repo.get("feature.dark_mode")
        self.assertEqual(updated.value, "on")
        self.assertEqual(updated.version, 2)
        self.assertEqual(backend.read_count, 2)

    def test_single_key_ttl_expiry_and_delete(self) -> None:
        clock = FakeClock(50.0)
        backend = ConfigBackend()
        repo = CachedConfigRepository(backend, TTLCache(default_ttl_s=5.0, clock=clock))

        repo.put("rate.limit", "100")
        self.assertEqual(repo.get("rate.limit").value, "100")
        clock.now = 55.0
        self.assertEqual(repo.get("rate.limit").value, "100")
        self.assertEqual(backend.read_count, 2)

        repo.delete("rate.limit")
        with self.assertRaises(ConfigNotFoundError):
            repo.get("rate.limit")


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral cache invalidation and TTL expiry oracle for CachedConfigRepository.\"\"\"

from __future__ import annotations

import unittest

from configstore import CachedConfigRepository, ConfigBackend, ConfigNotFoundError, TTLCache


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestCachedConfigOracle(unittest.TestCase):
    def test_bulk_put_invalidates_previously_cached_keys(self) -> None:
        clock = FakeClock(1000.0)
        backend = ConfigBackend()
        repo = CachedConfigRepository(backend, TTLCache(default_ttl_s=60.0, clock=clock))

        repo.put("a", "v1", namespace="billing")
        repo.put("b", "v1", namespace="billing")
        self.assertEqual(repo.get("a").value, "v1")
        self.assertEqual(repo.get("b").value, "v1")
        self.assertEqual(backend.read_count, 2)

        repo.bulk_put({"a": "v2", "b": "v2"}, namespace="billing")
        self.assertEqual(repo.get("a").value, "v2")
        self.assertEqual(repo.get_many(["a", "b"])["b"].value, "v2")

        # Verify cache still serves hits after fresh reload within TTL.
        reads_after_reload = backend.read_count
        self.assertEqual(repo.get("a").value, "v2")
        self.assertEqual(backend.read_count, reads_after_reload)

    def test_delete_namespace_invalidates_cached_entries(self) -> None:
        clock = FakeClock(2000.0)
        backend = ConfigBackend()
        repo = CachedConfigRepository(backend, TTLCache(default_ttl_s=60.0, clock=clock))

        repo.put("flag.x", "true", namespace="beta")
        repo.put("flag.y", "false", namespace="prod")
        self.assertEqual(repo.get("flag.x").value, "true")
        self.assertEqual(repo.get("flag.y").value, "false")

        repo.delete_namespace("beta")
        with self.assertRaises(ConfigNotFoundError):
            repo.get("flag.x")
        self.assertEqual(repo.get("flag.y").value, "false")

    def test_get_many_enforces_strict_ttl_expiry(self) -> None:
        clock = FakeClock(3000.0)
        backend = ConfigBackend()
        repo = CachedConfigRepository(backend, TTLCache(default_ttl_s=10.0, clock=clock))

        repo.put("k1", "initial")
        self.assertEqual(repo.get_many(["k1"])["k1"].value, "initial")
        backend.put("k1", "refreshed-out-of-band")

        # Still fresh before expiry -> cache hit
        clock.now = 3009.5
        self.assertEqual(repo.get_many(["k1"])["k1"].value, "initial")

        # At exact expiry timestamp -> must reload from backend
        clock.now = 3010.0
        self.assertEqual(repo.get_many(["k1"])["k1"].value, "refreshed-out-of-band")


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C09_stale_ttl_cache_aside",
    code="C09",
    category="data_edge",
    is_clean=False,
    title="Cache-aside config repository returning stale data on bulk mutations and multi-key TTL reads",
    spec_md=SPEC_MD,
    files={
        "configstore/__init__.py": INIT_PY,
        "configstore/models.py": MODELS_PY,
        "configstore/backend.py": BACKEND_PY,
        "configstore/cache.py": CACHE_PY_BUGGY,
        "configstore/repository.py": REPOSITORY_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={
        "configstore/cache.py": CACHE_PY_GOLD,
        "configstore/repository.py": REPOSITORY_PY_GOLD,
    },
)
