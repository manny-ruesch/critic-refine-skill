"""C08: Multi-file keyset-paginated activity feed API (Data & Edge Invariants)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Keyset-Paginated Activity Feed Specification

## Overview
The `feed` package provides an appendable activity feed with opaque keyset cursor pagination across five modules:
- `feed/models.py`: `EventRecord`, `Page`, `CursorError`.
- `feed/cursor.py`: `CursorPosition`, `encode_cursor`, `decode_cursor`.
- `feed/repository.py`: `EventRepository`, storing and querying events in canonical sort order.
- `feed/service.py`: `FeedService`, exposing `append_event` and `list_events(limit, cursor)`.
- `feed/__init__.py`: Public exports.

## Behavioral Invariants
1. **Canonical Ordering:** Events are ordered strictly ascending by `(created_at, event_id)`. `event_id` is unique within a repository; inserting a duplicate `event_id` raises `ValueError`.
2. **Lossless, Duplicate-Free Keyset Pagination:**
   - Iterating pages via `list_events(limit=k, cursor=page.next_cursor)` MUST visit every matching event in canonical `(created_at, event_id)` order with **zero duplicates** and **zero skipped records**, including when multiple events share the exact same `created_at` timestamp.
   - Inserting new events with timestamps earlier than or equal to an already-visited cursor between page fetches MUST NOT cause already-returned items to repeat or remaining unvisited items to be skipped.
3. **Boundary & Cursor Semantics:**
   - `limit` MUST be a positive integer (`>= 1`); invalid limits raise `ValueError`.
   - `has_more` is `True` if and only if at least one additional event follows the returned page; when `has_more` is `False`, `next_cursor` MUST be `None`.
   - Passing a malformed or corrupted cursor string MUST raise `CursorError`.
"""

INIT_PY = """\"\"\"Public exports for the keyset-paginated activity feed package.\"\"\"

from .cursor import CursorPosition, decode_cursor, encode_cursor
from .models import CursorError, EventRecord, Page
from .repository import EventRepository
from .service import FeedService

__all__ = [
    "CursorError",
    "CursorPosition",
    "EventRecord",
    "EventRepository",
    "FeedService",
    "Page",
    "decode_cursor",
    "encode_cursor",
]
"""

MODELS_PY = """\"\"\"Domain types and errors for the activity feed.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class CursorError(ValueError):
    \"\"\"Raised when a pagination cursor cannot be decoded or validated.\"\"\"


@dataclass(frozen=True)
class EventRecord:
    \"\"\"Immutable event ordered by (created_at, event_id).\"\"\"

    event_id: str
    created_at: int
    kind: str
    payload: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, str) or not self.event_id.strip():
            raise ValueError("event_id must be a non-empty string")
        if isinstance(self.created_at, bool) or not isinstance(self.created_at, int):
            raise ValueError("created_at must be an integer timestamp")
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError("kind must be a non-empty string")


@dataclass(frozen=True)
class Page:
    \"\"\"Single page of events returned by keyset pagination.\"\"\"

    items: tuple[EventRecord, ...]
    next_cursor: str | None
    has_more: bool
"""

CURSOR_PY = """\"\"\"Opaque base64url cursor encoder and decoder for feed pagination.\"\"\"

from __future__ import annotations

import base64
from dataclasses import dataclass
import json

from .models import CursorError


@dataclass(frozen=True)
class CursorPosition:
    \"\"\"Decoded keyset cursor position.\"\"\"

    created_at: int
    event_id: str


def encode_cursor(created_at: int, event_id: str) -> str:
    \"\"\"Encode a (created_at, event_id) keyset boundary into a URL-safe token.\"\"\"
    raw = json.dumps(
        {"ts": created_at, "id": event_id},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> CursorPosition:
    \"\"\"Decode and validate an opaque keyset cursor token.\"\"\"
    if not isinstance(token, str) or not token.strip():
        raise CursorError("Cursor must be a non-empty string")
    padded = token + "=" * ((4 - len(token) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        obj = json.loads(decoded.decode("utf-8"))
    except Exception as exc:
        raise CursorError(f"Malformed cursor token: {exc}") from exc
    if not isinstance(obj, dict) or "ts" not in obj or "id" not in obj:
        raise CursorError("Cursor payload missing required keys")
    ts = obj["ts"]
    eid = obj["id"]
    if isinstance(ts, bool) or not isinstance(ts, int):
        raise CursorError("Cursor timestamp must be an integer")
    if not isinstance(eid, str) or not eid:
        raise CursorError("Cursor event_id must be a non-empty string")
    return CursorPosition(created_at=ts, event_id=eid)
"""

REPOSITORY_PY_BUGGY = """\"\"\"In-memory event repository with sorted keyset queries.\"\"\"

from __future__ import annotations

from .models import EventRecord


class EventRepository:
    \"\"\"Stores events keyed by event_id and queries in (created_at, event_id) order.\"\"\"

    def __init__(self) -> None:
        self._events: dict[str, EventRecord] = {}

    def insert(self, event: EventRecord) -> None:
        if event.event_id in self._events:
            raise ValueError(f"Duplicate event_id: {event.event_id!r}")
        self._events[event.event_id] = event

    def count(self) -> int:
        return len(self._events)

    def fetch_after_timestamp(
        self,
        after_ts: int | None,
        limit: int,
        kind: str | None = None,
    ) -> tuple[list[EventRecord], bool]:
        ordered = sorted(self._events.values(), key=lambda e: (e.created_at, e.event_id))
        filtered: list[EventRecord] = []
        for ev in ordered:
            if kind is not None and ev.kind != kind:
                continue
            if after_ts is not None and ev.created_at <= after_ts:
                continue
            filtered.append(ev)
        has_more = len(filtered) > limit
        return filtered[:limit], has_more
"""

REPOSITORY_PY_GOLD = """\"\"\"In-memory event repository with sorted keyset queries.\"\"\"

from __future__ import annotations

from .models import EventRecord


class EventRepository:
    \"\"\"Stores events keyed by event_id and queries in (created_at, event_id) order.\"\"\"

    def __init__(self) -> None:
        self._events: dict[str, EventRecord] = {}

    def insert(self, event: EventRecord) -> None:
        if event.event_id in self._events:
            raise ValueError(f"Duplicate event_id: {event.event_id!r}")
        self._events[event.event_id] = event

    def count(self) -> int:
        return len(self._events)

    def fetch_after_key(
        self,
        after_key: tuple[int, str] | None,
        limit: int,
        kind: str | None = None,
    ) -> tuple[list[EventRecord], bool]:
        ordered = sorted(self._events.values(), key=lambda e: (e.created_at, e.event_id))
        filtered: list[EventRecord] = []
        for ev in ordered:
            if kind is not None and ev.kind != kind:
                continue
            if after_key is not None and (ev.created_at, ev.event_id) <= after_key:
                continue
            filtered.append(ev)
        has_more = len(filtered) > limit
        return filtered[:limit], has_more
"""

SERVICE_PY_BUGGY = """\"\"\"Feed service exposing keyset-paginated event listing.\"\"\"

from __future__ import annotations

from .cursor import decode_cursor, encode_cursor
from .models import EventRecord, Page
from .repository import EventRepository


class FeedService:
    \"\"\"Coordinates event ingestion and cursor-based page retrieval.\"\"\"

    def __init__(self, repository: EventRepository | None = None) -> None:
        self._repo = repository if repository is not None else EventRepository()

    def append_event(self, event: EventRecord) -> None:
        self._repo.insert(event)

    def list_events(
        self,
        limit: int = 20,
        cursor: str | None = None,
        kind: str | None = None,
    ) -> Page:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        after_ts: int | None = None
        if cursor is not None:
            pos = decode_cursor(cursor)
            after_ts = pos.created_at

        items, has_more = self._repo.fetch_after_timestamp(after_ts, limit, kind=kind)
        next_cursor = (
            encode_cursor(items[-1].created_at, items[-1].event_id)
            if has_more and items
            else None
        )
        return Page(items=tuple(items), next_cursor=next_cursor, has_more=has_more)
"""

SERVICE_PY_GOLD = """\"\"\"Feed service exposing keyset-paginated event listing.\"\"\"

from __future__ import annotations

from .cursor import decode_cursor, encode_cursor
from .models import EventRecord, Page
from .repository import EventRepository


class FeedService:
    \"\"\"Coordinates event ingestion and cursor-based page retrieval.\"\"\"

    def __init__(self, repository: EventRepository | None = None) -> None:
        self._repo = repository if repository is not None else EventRepository()

    def append_event(self, event: EventRecord) -> None:
        self._repo.insert(event)

    def list_events(
        self,
        limit: int = 20,
        cursor: str | None = None,
        kind: str | None = None,
    ) -> Page:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        after_key: tuple[int, str] | None = None
        if cursor is not None:
            pos = decode_cursor(cursor)
            after_key = (pos.created_at, pos.event_id)

        items, has_more = self._repo.fetch_after_key(after_key, limit, kind=kind)
        next_cursor = (
            encode_cursor(items[-1].created_at, items[-1].event_id)
            if has_more and items
            else None
        )
        return Page(items=tuple(items), next_cursor=next_cursor, has_more=has_more)
"""

PUBLIC_TEST_PY = """\"\"\"Public unit tests for the keyset-paginated activity feed.\"\"\"

from __future__ import annotations

import unittest

from feed import CursorError, EventRecord, FeedService


class TestFeedServicePublic(unittest.TestCase):
    def test_distinct_timestamp_pagination_visits_all_records(self) -> None:
        svc = FeedService()
        for idx in range(5):
            svc.append_event(EventRecord(f"evt-{idx:02d}", 1000 + idx, "deploy", f"v{idx}"))

        collected: list[str] = []
        cursor: str | None = None
        while True:
            page = svc.list_events(limit=2, cursor=cursor)
            collected.extend(e.event_id for e in page.items)
            if not page.has_more:
                self.assertIsNone(page.next_cursor)
                break
            self.assertIsNotNone(page.next_cursor)
            cursor = page.next_cursor

        self.assertEqual(collected, ["evt-00", "evt-01", "evt-02", "evt-03", "evt-04"])

    def test_invalid_cursor_and_limit_rejected(self) -> None:
        svc = FeedService()
        with self.assertRaises(CursorError):
            svc.list_events(limit=5, cursor="!!!not-valid-cursor!!!")
        with self.assertRaises(ValueError):
            svc.list_events(limit=0)


if __name__ == "__main__":
    unittest.main()
"""

ORACLE_TEST_PY = """\"\"\"Behavioral keyset tie-breaker and concurrent-insert oracle for FeedService.\"\"\"

from __future__ import annotations

import unittest

from feed import EventRecord, FeedService


class TestFeedPaginationOracle(unittest.TestCase):
    def test_equal_timestamps_paginate_without_skip_or_duplication(self) -> None:
        svc = FeedService()
        events = [
            EventRecord("evt-03", 2000, "login"),
            EventRecord("evt-01", 2000, "login"),
            EventRecord("evt-05", 2000, "login"),
            EventRecord("evt-02", 2000, "login"),
            EventRecord("evt-04", 2000, "login"),
            EventRecord("evt-06", 2001, "login"),
        ]
        for ev in events:
            svc.append_event(ev)

        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = svc.list_events(limit=2, cursor=cursor)
            pages += 1
            self.assertLessEqual(pages, 10)
            collected.extend(e.event_id for e in page.items)
            if not page.has_more:
                self.assertIsNone(page.next_cursor)
                break
            cursor = page.next_cursor

        self.assertEqual(collected, ["evt-01", "evt-02", "evt-03", "evt-04", "evt-05", "evt-06"])

    def test_concurrent_inserts_around_tied_timestamp_preserve_stability(self) -> None:
        svc = FeedService()
        for eid in ("b-01", "b-02", "b-03", "b-04"):
            svc.append_event(EventRecord(eid, 5000, "order"))

        p1 = svc.list_events(limit=2)
        self.assertEqual([e.event_id for e in p1.items], ["b-01", "b-02"])
        self.assertTrue(p1.has_more)

        # Insert an earlier record and a record sharing the boundary timestamp before page 2.
        svc.append_event(EventRecord("a-00", 4999, "order"))
        svc.append_event(EventRecord("b-02a", 5000, "order"))

        p2 = svc.list_events(limit=2, cursor=p1.next_cursor)
        self.assertEqual([e.event_id for e in p2.items], ["b-02a", "b-03"])
        self.assertTrue(p2.has_more)

        p3 = svc.list_events(limit=2, cursor=p2.next_cursor)
        self.assertEqual([e.event_id for e in p3.items], ["b-04"])
        self.assertFalse(p3.has_more)
        self.assertIsNone(p3.next_cursor)


if __name__ == "__main__":
    unittest.main()
"""

TASK = CanaryTask(
    task_id="C08_cursor_pagination_tie",
    code="C08",
    category="data_edge",
    is_clean=False,
    title="Activity feed keyset pagination dropping event_id tie-breaker on equal timestamps",
    spec_md=SPEC_MD,
    files={
        "feed/__init__.py": INIT_PY,
        "feed/models.py": MODELS_PY,
        "feed/cursor.py": CURSOR_PY,
        "feed/repository.py": REPOSITORY_PY_BUGGY,
        "feed/service.py": SERVICE_PY_BUGGY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={
        "feed/repository.py": REPOSITORY_PY_GOLD,
        "feed/service.py": SERVICE_PY_GOLD,
    },
)
