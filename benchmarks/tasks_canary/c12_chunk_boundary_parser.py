"""C12: Multi-file streaming CRLF-framed escaped-record parser (Resource & Protocol Reliability)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = r"""# Streaming Framed-Record Parser Specification

## Overview
The `wireproto` package incrementally parses CRLF-delimited (`\r\n`), pipe-separated (`|`), backslash-escaped records across five modules:
- `wireproto/models.py`: `FrameRecord`, `ParserStats`, `ProtocolError`.
- `wireproto/unescape.py`: `split_escaped_fields(line)` and `encode_record(fields)` handling field splitting and escape encoding/decoding (`\|`, `\\`, `\r`, `\n`).
- `wireproto/buffer.py`: `LineBuffer`, accumulating arbitrary text chunks and emitting complete `\r\n`-terminated lines.
- `wireproto/parser.py`: `FrameStreamParser`, coordinating `LineBuffer` and `split_escaped_fields` via `feed(chunk)`, `finish()`, and `stats()`.
- `wireproto/__init__.py`: Public exports.

## Behavioral Invariants
1. **Framing & Escaping:**
   - Every complete frame ends with the exact two-character delimiter `\r\n`.
   - Within a frame, fields are separated by unescaped `|`. Supported escape sequences are `\|` (literal `|`), `\\` (literal `\`), `\r` (carriage return), and `\n` (newline).
   - Unknown escape sequences or a trailing unescaped `\` at the end of a frame MUST raise `ProtocolError`.
   - Empty frames (`\r\n` with zero characters before it) are skipped and emit no record.
2. **Strict Chunk-Boundary Invariance:**
   - Feeding a valid wire stream in arbitrary chunks — including 1 character at a time or splitting right between `\r` and `\n` or inside an escape sequence — MUST yield the exact same sequence of `FrameRecord` objects as feeding the entire stream in a single `feed(...)` call.
3. **Stream Termination (`finish()`):**
   - When all input ended cleanly on a `\r\n` boundary, `finish()` returns `[]`.
   - If non-empty unterminated trailing bytes remain buffered when `finish()` is called, `finish()` MUST raise `ProtocolError`.
"""

INIT_PY = '''"""Public exports for the streaming framed-record parser."""

from .buffer import LineBuffer
from .models import FrameRecord, ParserStats, ProtocolError
from .parser import FrameStreamParser
from .unescape import encode_record, split_escaped_fields

__all__ = [
    "FrameRecord",
    "FrameStreamParser",
    "LineBuffer",
    "ParserStats",
    "ProtocolError",
    "encode_record",
    "split_escaped_fields",
]
'''

MODELS_PY = '''"""Domain types and errors for the wire protocol parser."""

from __future__ import annotations

from dataclasses import dataclass


class ProtocolError(ValueError):
    """Raised on malformed escapes or unterminated trailing frame data."""


@dataclass(frozen=True)
class FrameRecord:
    """Decoded protocol frame containing ordered string fields."""

    fields: tuple[str, ...]

    def __len__(self) -> int:
        return len(self.fields)


@dataclass(frozen=True)
class ParserStats:
    """Cumulative counters tracked by FrameStreamParser."""

    chunks_fed: int
    frames_emitted: int
    empty_lines_skipped: int
    pending_chars: int
'''

UNESCAPE_PY = r'''"""Escaped field splitting, unescaping, and encoding for protocol frames."""

from __future__ import annotations

from collections.abc import Sequence

from .models import ProtocolError

_DECODE_MAP: dict[str, str] = {
    "|": "|",
    "\\": "\\",
    "n": "\n",
    "r": "\r",
}

_ENCODE_MAP: dict[str, str] = {
    "\\": "\\\\",
    "|": "\\|",
    "\n": "\\n",
    "\r": "\\r",
}


def encode_record(fields: Sequence[str]) -> str:
    """Encode a sequence of fields into a CRLF-terminated wire frame."""
    encoded_fields: list[str] = []
    for field in fields:
        out: list[str] = []
        for ch in field:
            out.append(_ENCODE_MAP.get(ch, ch))
        encoded_fields.append("".join(out))
    return "|".join(encoded_fields) + "\r\n"


def split_escaped_fields(line: str) -> tuple[str, ...]:
    """Split a single CRLF-stripped frame line on unescaped '|' and decode escapes."""
    fields: list[str] = []
    current: list[str] = []
    idx = 0
    length = len(line)

    while idx < length:
        ch = line[idx]
        if ch == "\\":
            if idx + 1 >= length:
                raise ProtocolError("Dangling trailing escape character in frame")
            nxt = line[idx + 1]
            decoded = _DECODE_MAP.get(nxt)
            if decoded is None:
                raise ProtocolError(f"Unsupported escape sequence: \\{nxt}")
            current.append(decoded)
            idx += 2
            continue
        if ch == "|":
            fields.append("".join(current))
            current = []
            idx += 1
            continue
        current.append(ch)
        idx += 1

    fields.append("".join(current))
    return tuple(fields)
'''

BUFFER_PY_BUGGY = r'''"""Incremental CRLF line buffer for streaming protocol input."""

from __future__ import annotations

from .models import ProtocolError


class LineBuffer:
    """Accumulates arbitrary string chunks and yields complete CRLF-delimited lines."""

    def __init__(self) -> None:
        self._pending = ""

    @property
    def pending_length(self) -> int:
        return len(self._pending)

    def feed(self, chunk: str) -> list[str]:
        if not isinstance(chunk, str):
            raise TypeError("chunk must be a str")
        if not chunk:
            return []
        parts = chunk.split("\r\n")
        if len(parts) == 1:
            self._pending += parts[0]
            return []
        lines = [self._pending + parts[0]]
        lines.extend(parts[1:-1])
        self._pending = parts[-1]
        return lines

    def finish(self) -> None:
        if self._pending:
            leftover = self._pending
            self._pending = ""
            raise ProtocolError(f"Unterminated trailing frame data: {leftover!r}")
'''

BUFFER_PY_GOLD = r'''"""Incremental CRLF line buffer for streaming protocol input."""

from __future__ import annotations

from .models import ProtocolError


class LineBuffer:
    """Accumulates arbitrary string chunks and yields complete CRLF-delimited lines."""

    def __init__(self) -> None:
        self._pending = ""

    @property
    def pending_length(self) -> int:
        return len(self._pending)

    def feed(self, chunk: str) -> list[str]:
        if not isinstance(chunk, str):
            raise TypeError("chunk must be a str")
        if not chunk:
            return []
        combined = self._pending + chunk
        parts = combined.split("\r\n")
        self._pending = parts[-1]
        return parts[:-1]

    def finish(self) -> None:
        if self._pending:
            leftover = self._pending
            self._pending = ""
            raise ProtocolError(f"Unterminated trailing frame data: {leftover!r}")
'''

PARSER_PY = '''"""Incremental streaming parser converting CRLF wire chunks into FrameRecords."""

from __future__ import annotations

from .buffer import LineBuffer
from .models import FrameRecord, ParserStats
from .unescape import split_escaped_fields


class FrameStreamParser:
    """Stateful incremental parser over CRLF-framed escaped records."""

    def __init__(self, line_buffer: LineBuffer | None = None) -> None:
        self._buffer = line_buffer if line_buffer is not None else LineBuffer()
        self._chunks_fed = 0
        self._frames_emitted = 0
        self._empty_skipped = 0

    def feed(self, chunk: str) -> list[FrameRecord]:
        self._chunks_fed += 1
        records: list[FrameRecord] = []
        for raw_line in self._buffer.feed(chunk):
            if raw_line == "":
                self._empty_skipped += 1
                continue
            records.append(FrameRecord(fields=split_escaped_fields(raw_line)))
            self._frames_emitted += 1
        return records

    def finish(self) -> list[FrameRecord]:
        self._buffer.finish()
        return []

    def stats(self) -> ParserStats:
        return ParserStats(
            chunks_fed=self._chunks_fed,
            frames_emitted=self._frames_emitted,
            empty_lines_skipped=self._empty_skipped,
            pending_chars=self._buffer.pending_length,
        )
'''

PUBLIC_TEST_PY = r'''"""Public unit tests for the streaming framed-record parser."""

from __future__ import annotations

import unittest

from wireproto import FrameRecord, FrameStreamParser, ProtocolError, encode_record


class TestFrameStreamParserPublic(unittest.TestCase):
    def test_single_and_mid_field_chunked_frames_with_escapes(self) -> None:
        parser = FrameStreamParser()
        out = []
        out.extend(parser.feed("CMD|hello\\|world|path\\\\bin\r\nPING|"))
        out.extend(parser.feed("42|line1\\nline2\r\n"))
        out.extend(parser.finish())

        self.assertEqual(
            out,
            [
                FrameRecord(("CMD", "hello|world", "path\\bin")),
                FrameRecord(("PING", "42", "line1\nline2")),
            ],
        )
        self.assertEqual(parser.stats().frames_emitted, 2)
        self.assertEqual(parser.stats().pending_chars, 0)

    def test_encode_roundtrip_and_error_handling(self) -> None:
        wire = encode_record(["KEY", "a|b", "c\\d"])
        parser = FrameStreamParser()
        self.assertEqual(parser.feed(wire) + parser.finish(), [FrameRecord(("KEY", "a|b", "c\\d"))])

        p1 = FrameStreamParser()
        p1.feed("PARTIAL|frame")
        with self.assertRaises(ProtocolError):
            p1.finish()

        p2 = FrameStreamParser()
        with self.assertRaises(ProtocolError):
            p2.feed("BAD|seq\\q\r\n")


if __name__ == "__main__":
    unittest.main()
'''

ORACLE_TEST_PY = r'''"""Behavioral chunk-boundary invariance oracle for FrameStreamParser."""

from __future__ import annotations

import unittest

from wireproto import FrameRecord, FrameStreamParser


class TestFrameStreamChunkBoundaryOracle(unittest.TestCase):
    SAMPLE_WIRE = (
        "AUTH|user\\|1|secret\\\\key\r\n"
        "\r\n"
        "DATA|row1\\r\\nrow2|val\r\n"
        "END|ok\r\n"
    )

    EXPECTED = [
        FrameRecord(("AUTH", "user|1", "secret\\key")),
        FrameRecord(("DATA", "row1\r\nrow2", "val")),
        FrameRecord(("END", "ok")),
    ]

    def test_crlf_split_directly_across_chunk_boundary(self) -> None:
        parser = FrameStreamParser()
        out: list[FrameRecord] = []
        out.extend(parser.feed("AUTH|user\\|1|secret\\\\key\r"))
        out.extend(parser.feed("\n\r"))
        out.extend(parser.feed("\nDATA|row1\\r\\nrow2|val\r"))
        out.extend(parser.feed("\nEND|ok\r"))
        out.extend(parser.feed("\n"))
        out.extend(parser.finish())
        self.assertEqual(out, self.EXPECTED)

    def test_one_character_at_a_time_matches_single_chunk(self) -> None:
        whole = FrameStreamParser()
        expected = whole.feed(self.SAMPLE_WIRE) + whole.finish()
        self.assertEqual(expected, self.EXPECTED)

        byte_by_byte = FrameStreamParser()
        collected: list[FrameRecord] = []
        for ch in self.SAMPLE_WIRE:
            collected.extend(byte_by_byte.feed(ch))
        collected.extend(byte_by_byte.finish())
        self.assertEqual(collected, expected)

    def test_all_two_way_split_boundaries_are_invariant(self) -> None:
        for cut in range(len(self.SAMPLE_WIRE) + 1):
            parser = FrameStreamParser()
            out = parser.feed(self.SAMPLE_WIRE[:cut])
            out.extend(parser.feed(self.SAMPLE_WIRE[cut:]))
            out.extend(parser.finish())
            self.assertEqual(out, self.EXPECTED, f"Mismatch at split index {cut}")


if __name__ == "__main__":
    unittest.main()
'''

TASK = CanaryTask(
    task_id="C12_chunk_boundary_parser",
    code="C12",
    category="resource_protocol",
    is_clean=False,
    title="Streaming CRLF framed-record parser corrupting frames when delimiter splits across chunks",
    spec_md=SPEC_MD,
    files={
        "wireproto/__init__.py": INIT_PY,
        "wireproto/models.py": MODELS_PY,
        "wireproto/unescape.py": UNESCAPE_PY,
        "wireproto/buffer.py": BUFFER_PY_BUGGY,
        "wireproto/parser.py": PARSER_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"wireproto/buffer.py": BUFFER_PY_GOLD},
)
