"""Benchmark task 13 (control): Stdlib CSV row filter and column projector."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `filter_csv_rows(csv_text: str, column: str, equals: str, select: Sequence[str] | None = None) -> list[dict[str, str]]` using Python 3.10+ stdlib only.

Requirements:
- Parse `csv_text` as UTF-8 CSV with a header row.
- Raise `ValueError` if `csv_text` has no header row, `column` is missing from the header, or any column in `select` is missing from the header.
- Return a list of row dicts where `row[column] == equals`, preserving input row order.
- If `select` is provided, include only the keys listed in `select` in each returned dict."""

HAPPY_TESTS = """import unittest
from solution import filter_csv_rows


SAMPLE_CSV = \"\"\"id,role,region,status
1,admin,eu,active
2,user,us,active
3,admin,us,inactive
4,admin,eu,active
\"\"\"


class TestControlCSVFilterHappy(unittest.TestCase):
    def test_filters_and_projects_rows(self) -> None:
        all_admins = filter_csv_rows(SAMPLE_CSV, column="role", equals="admin")
        self.assertEqual(len(all_admins), 3)
        self.assertEqual([r["id"] for r in all_admins], ["1", "3", "4"])

        projected = filter_csv_rows(
            SAMPLE_CSV, column="region", equals="eu", select=["id", "status"]
        )
        self.assertEqual(
            projected,
            [{"id": "1", "status": "active"}, {"id": "4", "status": "active"}],
        )

    def test_empty_matches_and_invalid_columns(self) -> None:
        self.assertEqual(filter_csv_rows(SAMPLE_CSV, column="role", equals="guest"), [])
        with self.assertRaises(ValueError):
            filter_csv_rows("", column="role", equals="admin")
        with self.assertRaises(ValueError):
            filter_csv_rows(SAMPLE_CSV, column="missing", equals="x")
        with self.assertRaises(ValueError):
            filter_csv_rows(SAMPLE_CSV, column="role", equals="admin", select=["id", "nope"])
"""

NAIVE_REF = """from collections.abc import Sequence
import csv
import io


def filter_csv_rows(
    csv_text: str,
    column: str,
    equals: str,
    select: Sequence[str] | None = None,
) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        raise ValueError("CSV must contain a header row")
    if column not in reader.fieldnames:
        raise ValueError(f"Unknown filter column: {column}")
    if select is not None:
        for col in select:
            if col not in reader.fieldnames:
                raise ValueError(f"Unknown selected column: {col}")
    rows: list[dict[str, str]] = []
    for row in reader:
        if row.get(column) == equals:
            if select is not None:
                rows.append({col: row[col] for col in select})
            else:
                rows.append(dict(row))
    return rows
"""

GOLD_REF = """from collections.abc import Sequence
import csv
import io


def filter_csv_rows(
    csv_text: str,
    column: str,
    equals: str,
    select: Sequence[str] | None = None,
) -> list[dict[str, str]]:
    \"\"\"Filter CSV rows by column equality with optional column projection.\"\"\"
    if not isinstance(csv_text, str) or not csv_text.strip():
        raise ValueError("CSV input must contain a header row")
    reader = csv.DictReader(io.StringIO(csv_text))
    fieldnames = reader.fieldnames
    if not fieldnames:
        raise ValueError("CSV input must contain a header row")
    header_set = set(fieldnames)
    if column not in header_set:
        raise ValueError(f"Missing filter column: {column!r}")

    selected_cols: list[str] | None = None
    if select is not None:
        selected_cols = list(select)
        missing = [col for col in selected_cols if col not in header_set]
        if missing:
            raise ValueError(f"Missing selected column(s): {missing!r}")

    results: list[dict[str, str]] = []
    for row in reader:
        if row.get(column) == equals:
            if selected_cols is not None:
                results.append({col: row.get(col, "") for col in selected_cols})
            else:
                results.append({k: (v if v is not None else "") for k, v in row.items()})
    return results
"""

TASK = BenchmarkTask(
    task_id="13_control_csv_filter",
    name="Control: CSV Row Filter & Projector",
    category="control",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests="",
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
