"""Benchmark task 14 (control): Opaque base64 cursor paginator."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `paginate_items(items: Sequence[str], page_size: int, cursor: str | None = None) -> tuple[list[str], str | None]` using Python 3.10+ stdlib only.

Requirements:
- Return `(page_items, next_cursor)` slicing `items` in order by `page_size`.
- Use opaque URL-safe base64 string cursors when more items remain, or `None` when on or past the final page.
- Raise `ValueError` if `page_size <= 0` or if `cursor` is invalid."""

HAPPY_TESTS = """import unittest
from solution import paginate_items


class TestControlCursorPaginationHappy(unittest.TestCase):
    def test_full_cursor_traversal(self) -> None:
        items = ["a", "b", "c", "d", "e"]
        p1, c1 = paginate_items(items, page_size=2)
        self.assertEqual(p1, ["a", "b"])
        self.assertIsInstance(c1, str)

        p2, c2 = paginate_items(items, page_size=2, cursor=c1)
        self.assertEqual(p2, ["c", "d"])
        self.assertIsInstance(c2, str)

        p3, c3 = paginate_items(items, page_size=2, cursor=c2)
        self.assertEqual(p3, ["e"])
        self.assertIsNone(c3)

    def test_empty_and_invalid_inputs(self) -> None:
        self.assertEqual(paginate_items([], page_size=5), ([], None))
        with self.assertRaises(ValueError):
            paginate_items(["a"], page_size=0)
        with self.assertRaises(ValueError):
            paginate_items(["a", "b"], page_size=2, cursor="!!!bad-cursor!!!")
"""

NAIVE_REF = """import base64
from collections.abc import Sequence


def paginate_items(
    items: Sequence[str],
    page_size: int,
    cursor: str | None = None,
) -> tuple[list[str], str | None]:
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    offset = 0
    if cursor is not None:
        try:
            raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("ascii")
            offset = int(raw)
        except Exception as exc:
            raise ValueError("Invalid cursor") from exc
        if offset < 0 or offset > len(items):
            raise ValueError("Cursor out of range")
    page = list(items[offset : offset + page_size])
    next_offset = offset + page_size
    if next_offset < len(items):
        next_cursor = base64.urlsafe_b64encode(str(next_offset).encode("ascii")).decode("ascii")
    else:
        next_cursor = None
    return page, next_cursor
"""

GOLD_REF = """import base64
import binascii
from collections.abc import Sequence


def _encode_offset(offset: int) -> str:
    token = f"v1:{offset}".encode("ascii")
    return base64.urlsafe_b64encode(token).decode("ascii")


def _decode_offset(cursor: str, total_len: int) -> int:
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("cursor must be a non-empty string")
    try:
        decoded = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Malformed cursor encoding") from exc
    if not decoded.startswith("v1:"):
        raise ValueError("Unrecognized cursor format")
    try:
        offset = int(decoded[3:])
    except ValueError as exc:
        raise ValueError("Invalid cursor offset") from exc
    if offset < 0 or offset > total_len:
        raise ValueError("Cursor offset out of bounds")
    return offset


def paginate_items(
    items: Sequence[str],
    page_size: int,
    cursor: str | None = None,
) -> tuple[list[str], str | None]:
    \"\"\"Paginate a sequence using opaque URL-safe base64 offset cursors.\"\"\"
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
        raise ValueError("page_size must be a positive integer")

    total = len(items)
    offset = 0 if cursor is None else _decode_offset(cursor, total)
    end = offset + page_size
    page = list(items[offset:end])
    next_cursor = _encode_offset(end) if end < total else None
    return page, next_cursor
"""

TASK = BenchmarkTask(
    task_id="14_control_cursor_pagination",
    name="Control: Opaque Base64 Cursor Paginator",
    category="control",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests="",
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
