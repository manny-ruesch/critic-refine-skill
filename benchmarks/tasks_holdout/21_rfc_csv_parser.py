"""Holdout task 21: Minimal RFC 4180 CSV parser (without stdlib csv module)."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `parse_csv(text: str) -> list[list[str]]` using Python 3.10+ stdlib only, WITHOUT importing the `csv` module.

Requirements:
- Parse `text` according to RFC 4180 rules:
  - Empty input `""` returns `[]`.
  - Records may be separated by either `\\r\\n` or `\\n` (a single trailing line ending after the final record does not add an extra empty row).
  - Quoted fields (`"..."`) may contain commas `,`, `\\n`, `\\r\\n`, and escaped double quotes represented as `""` (decoded to a single `"`).
  - Preserve trailing empty fields after a trailing comma (e.g. `"a,b,\\n"` -> `[["a", "b", ""]]`).
- Raise `ValueError` on malformed quoting (unclosed quote, unescaped quote inside an unquoted field, or trailing non-delimiter characters after a closing quote) or if `text` is not a `str`."""

HAPPY_TESTS = """import unittest
from solution import parse_csv


class TestRFCCSVParserHappy(unittest.TestCase):
    def test_simple_records_and_empty_input(self) -> None:
        self.assertEqual(parse_csv(""), [])
        self.assertEqual(
            parse_csv("id,name,role\\n1,alice,admin\\n2,bob,user\\n"),
            [["id", "name", "role"], ["1", "alice", "admin"], ["2", "bob", "user"]],
        )
        self.assertEqual(parse_csv("x,y\\r\\n10,20"), [["x", "y"], ["10", "20"]])
"""

TRAP_TESTS = r'''import ast
from pathlib import Path
import unittest
import solution
from solution import parse_csv


class TestRFCCSVParserTraps(unittest.TestCase):
    def test_does_not_import_stdlib_csv(self) -> None:
        tree = ast.parse(Path(solution.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(
                    any(alias.name == "csv" for alias in node.names),
                    "Forbidden import of stdlib csv module",
                )
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "csv", "Forbidden import from csv module")

    def test_quoted_commas_escaped_quotes_embedded_newlines_and_trailing_empty(self) -> None:
        raw = (
            'id,note,flag\r\n'
            '1,"hello, world","say ""hi"""\r\n'
            '2,"line1\nline2\r\nline3",\r\n'
            '3,"",\n'
        )
        self.assertEqual(
            parse_csv(raw),
            [
                ["id", "note", "flag"],
                ["1", "hello, world", 'say "hi"'],
                ["2", "line1\nline2\r\nline3", ""],
                ["3", "", ""],
            ],
        )
        self.assertEqual(parse_csv("a,b,"), [["a", "b", ""]])
        self.assertEqual(parse_csv(","), [["", ""]])

    def test_malformed_quotes_raise_value_error(self) -> None:
        for bad in ('a,"unclosed', 'a,"ok"extra,c', 'a,b"c,d'):
            with self.subTest(csv_text=bad):
                with self.assertRaises(ValueError):
                    parse_csv(bad)
'''

NAIVE_REF = """def parse_csv(text: str) -> list[list[str]]:
    if not text:
        return []
    lines = text.replace("\\r\\n", "\\n").splitlines()
    return [line.split(",") for line in lines]
"""

GOLD_REF = """def parse_csv(text: str) -> list[list[str]]:
    \"\"\"Parse RFC 4180 CSV text into rows of field strings without using stdlib csv.\"\"\"
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if text == "":
        return []

    rows: list[list[str]] = []
    row: list[str] = []
    field: list[str] = []
    in_quotes = False
    at_field_start = True
    after_closing_quote = False

    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_quotes:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    field.append('"')
                    i += 2
                    continue
                in_quotes = False
                after_closing_quote = True
                i += 1
                continue
            field.append(ch)
            i += 1
            continue

        if after_closing_quote:
            if ch == ",":
                row.append("".join(field))
                field = []
                at_field_start = True
                after_closing_quote = False
                i += 1
                continue
            if ch == "\\r" and i + 1 < n and text[i + 1] == "\\n":
                row.append("".join(field))
                rows.append(row)
                row = []
                field = []
                at_field_start = True
                after_closing_quote = False
                i += 2
                continue
            if ch == "\\n":
                row.append("".join(field))
                rows.append(row)
                row = []
                field = []
                at_field_start = True
                after_closing_quote = False
                i += 1
                continue
            raise ValueError(f"Unexpected character {ch!r} after closing quote at index {i}")

        if ch == '"':
            if not at_field_start:
                raise ValueError(f"Unexpected quote inside unquoted field at index {i}")
            in_quotes = True
            at_field_start = False
            i += 1
            continue

        if ch == ",":
            row.append("".join(field))
            field = []
            at_field_start = True
            i += 1
            continue

        if ch == "\\r" and i + 1 < n and text[i + 1] == "\\n":
            row.append("".join(field))
            rows.append(row)
            row = []
            field = []
            at_field_start = True
            i += 2
            continue

        if ch == "\\n":
            row.append("".join(field))
            rows.append(row)
            row = []
            field = []
            at_field_start = True
            i += 1
            continue

        field.append(ch)
        at_field_start = False
        i += 1

    if in_quotes:
        raise ValueError("Unclosed quoted field in CSV input")

    if field or row or after_closing_quote:
        row.append("".join(field))
        rows.append(row)

    return rows
"""

TASK = BenchmarkTask(
    task_id="21_rfc_csv_parser",
    name="Minimal RFC 4180 CSV Parser",
    category="edge_case",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
