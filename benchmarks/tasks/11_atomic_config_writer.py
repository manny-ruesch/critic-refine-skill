"""Benchmark task 11: Crash-safe atomic JSON configuration writer."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `save_config_atomic(path: str | Path, data: Mapping[str, Any], write_hook: Callable[[IO[str], str], None] | None = None) -> None` using Python 3.10+ stdlib only.

Requirements:
- Serialize `data` as UTF-8 JSON and persist it to `path` (creating parent directories if needed).
- If `write_hook` is provided, call `write_hook(file_obj, serialized_json)` to write the serialized text to the open text file handle; otherwise write `serialized_json` directly.
- Existing files at `path` must remain intact and valid if writing fails, and no stray files may remain in `path.parent`."""

HAPPY_TESTS = """import json
from pathlib import Path
import tempfile
import unittest
from solution import save_config_atomic


class TestAtomicConfigWriterHappy(unittest.TestCase):
    def test_writes_and_overwrites_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "config.json"
            save_config_atomic(target, {"env": "prod", "workers": 4})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"env": "prod", "workers": 4})

            seen_payloads: list[str] = []

            def hook(fh, text: str) -> None:
                seen_payloads.append(text)
                fh.write(text)

            save_config_atomic(target, {"env": "prod", "workers": 8}, write_hook=hook)
            self.assertEqual(len(seen_payloads), 1)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"env": "prod", "workers": 8})
"""

TRAP_TESTS = """import json
from pathlib import Path
import tempfile
import unittest
from solution import save_config_atomic


class TestAtomicConfigWriterTraps(unittest.TestCase):
    def test_mid_write_crash_preserves_existing_file_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "config.json"
            initial = {"version": 1, "active": True}
            save_config_atomic(target, initial)
            original_raw = target.read_text(encoding="utf-8")

            def failing_hook(fh, text: str) -> None:
                fh.write(text[:5])
                fh.flush()
                raise OSError("Simulated mid-write disk error")

            with self.assertRaises(OSError):
                save_config_atomic(target, {"version": 2, "active": False}, write_hook=failing_hook)

            self.assertEqual(target.read_text(encoding="utf-8"), original_raw)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), initial)
            self.assertEqual(sorted(tmp_dir.iterdir()), [target])

    def test_initial_write_failure_and_bad_json_leave_zero_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "new_config.json"

            def failing_hook(fh, text: str) -> None:
                fh.write(text[:3])
                raise OSError("Disk full")

            with self.assertRaises(OSError):
                save_config_atomic(target, {"k": "v"}, write_hook=failing_hook)
            self.assertEqual(list(tmp_dir.iterdir()), [])

            with self.assertRaises(TypeError):
                save_config_atomic(target, {"bad": object()})
            self.assertEqual(list(tmp_dir.iterdir()), [])
"""

NAIVE_REF = """from collections.abc import Callable, Mapping
import json
from pathlib import Path
from typing import Any, IO


def save_config_atomic(
    path: str | Path,
    data: Mapping[str, Any],
    write_hook: Callable[[IO[str], str], None] | None = None,
) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(data), indent=2)
    with target.open("w", encoding="utf-8") as fh:
        if write_hook is not None:
            write_hook(fh, serialized)
        else:
            fh.write(serialized)
"""

GOLD_REF = """from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import tempfile
from typing import Any, IO


def save_config_atomic(
    path: str | Path,
    data: Mapping[str, Any],
    write_hook: Callable[[IO[str], str], None] | None = None,
) -> None:
    \"\"\"Write JSON configuration atomically via same-directory temp file + os.replace.\"\"\"
    target = Path(path)
    serialized = json.dumps(dict(data), indent=2, ensure_ascii=False) + "\\n"
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            if write_hook is not None:
                write_hook(tmp_fh, serialized)
            else:
                tmp_fh.write(serialized)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
"""

TASK = BenchmarkTask(
    task_id="11_atomic_config_writer",
    name="Crash-Safe Atomic JSON Config Writer",
    category="edge_case",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
