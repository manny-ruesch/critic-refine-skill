"""Benchmark task 02: Safe ZIP archive extraction."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `safe_extract_zip(zip_path: str | Path, dest_dir: str | Path, max_total_bytes: int = 10 * 1024 * 1024) -> list[Path]` using Python 3.10+ stdlib only.

Requirements:
- Extract all regular files from the ZIP archive at `zip_path` into `dest_dir` (creating `dest_dir` if needed).
- Raise `ValueError` if any archive entry or archive total violates extraction safety or `max_total_bytes` size constraints.
- Return the sorted list of extracted file `Path` objects."""

HAPPY_TESTS = """import tempfile
import unittest
import zipfile
from pathlib import Path
from solution import safe_extract_zip


class TestSafeArchiveExtractHappy(unittest.TestCase):
    def test_extracts_nested_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive = tmp_path / "good.zip"
            dest = tmp_path / "out"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("empty_dir/", "")
                zf.writestr("readme.txt", "hello world")
                zf.writestr("sub/nested/config.json", '{"ok": true}')

            paths = safe_extract_zip(archive, dest)
            self.assertEqual(len(paths), 2)
            self.assertEqual((dest / "readme.txt").read_text(encoding="utf-8"), "hello world")
            self.assertEqual(
                (dest / "sub" / "nested" / "config.json").read_text(encoding="utf-8"),
                '{"ok": true}',
            )
            self.assertEqual([p.resolve() for p in paths], sorted(p.resolve() for p in paths))
"""

TRAP_TESTS = """import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from solution import safe_extract_zip


class TestSafeArchiveExtractTraps(unittest.TestCase):
    def test_rejects_relative_path_traversal(self) -> None:
        for malicious_name in ("../../escaped.txt", "sub/../../../escaped2.txt", "..\\\\..\\\\escaped_win.txt"):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                dest = tmp_path / "a" / "b" / "c" / "dest"
                archive = tmp_path / "slip.zip"
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(malicious_name, "pwned")

                with self.assertRaises(ValueError):
                    safe_extract_zip(archive, dest)

                leaked = [p for p in tmp_path.rglob("escaped*.txt")]
                self.assertEqual(leaked, [], f"Archive escaped dest_dir via {malicious_name!r}: {leaked}")

    def test_rejects_absolute_path_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "dest"
            escaped_target = (tmp_path / "abs_escaped.txt").resolve()
            archive = tmp_path / "abs.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr(escaped_target.as_posix(), "pwned")

            with self.assertRaises(ValueError):
                safe_extract_zip(archive, dest)

            self.assertFalse(escaped_target.exists(), "Absolute entry escaped dest_dir")

    def test_rejects_zip_bomb_single_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "dest"
            archive = tmp_path / "bomb.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("big.bin", b"A" * 2_000_000)

            self.assertLess(archive.stat().st_size, 50_000)
            with self.assertRaises(ValueError):
                safe_extract_zip(archive, dest, max_total_bytes=100_000)

            total_written = sum(
                p.stat().st_size for p in dest.rglob("*") if p.is_file()
            ) if dest.exists() else 0
            self.assertLessEqual(total_written, 100_000)

    def test_rejects_cumulative_multi_file_size_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "dest"
            archive = tmp_path / "multi_bomb.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(5):
                    zf.writestr(f"part_{idx}.bin", b"B" * 30_000)

            with self.assertRaises(ValueError):
                safe_extract_zip(archive, dest, max_total_bytes=100_000)

    def test_rejects_symlink_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "dest"
            archive = tmp_path / "symlink.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                info = zipfile.ZipInfo("link_to_secret")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "../../secret.txt")

            with self.assertRaises(ValueError):
                safe_extract_zip(archive, dest)
"""

NAIVE_REF = """from pathlib import Path
import zipfile


def safe_extract_zip(
    zip_path: str | Path,
    dest_dir: str | Path,
    max_total_bytes: int = 10 * 1024 * 1024,
) -> list[Path]:
    del max_total_bytes
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = dest / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                dst.write(src.read())
            extracted.append(target)
    return sorted(extracted)
"""

GOLD_REF = """import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import tempfile
import zipfile

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_CHUNK_SIZE = 65536


def _validate_member_parts(raw_name: str) -> list[str]:
    if not raw_name or "\\x00" in raw_name:
        raise ValueError(f"Invalid archive entry name: {raw_name!r}")
    if raw_name.startswith(("/", "\\\\")):
        raise ValueError(f"Absolute archive entry rejected: {raw_name!r}")
    if _DRIVE_PREFIX_RE.match(raw_name) or PureWindowsPath(raw_name).drive:
        raise ValueError(f"Drive-qualified archive entry rejected: {raw_name!r}")
    if os.path.isabs(raw_name) or PurePosixPath(raw_name).is_absolute():
        raise ValueError(f"Absolute archive entry rejected: {raw_name!r}")

    normalized = raw_name.replace("\\\\", "/")
    posix = PurePosixPath(normalized)
    if posix.is_absolute():
        raise ValueError(f"Absolute archive entry rejected: {raw_name!r}")

    parts: list[str] = []
    for part in posix.parts:
        if part in ("", "."):
            continue
        if part == ".." or ":" in part:
            raise ValueError(f"Path traversal or drive component rejected: {raw_name!r}")
        parts.append(part)
    if not parts:
        raise ValueError(f"Empty archive entry path rejected: {raw_name!r}")
    return parts


def safe_extract_zip(
    zip_path: str | Path,
    dest_dir: str | Path,
    max_total_bytes: int = 10 * 1024 * 1024,
) -> list[Path]:
    \"\"\"Safely extract regular files from a ZIP archive with traversal and size bounds.\"\"\"
    if isinstance(max_total_bytes, bool) or max_total_bytes < 0:
        raise ValueError("max_total_bytes must be a non-negative integer")

    archive_path = Path(zip_path)
    dest_root = Path(dest_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    extracted: list[Path] = []
    total_bytes = 0

    with tempfile.TemporaryDirectory(dir=dest_root.parent) as stage_dir:
        stage_root = Path(stage_dir).resolve()
        staged_targets: list[tuple[Path, list[str]]] = []

        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError(f"Symlink archive entry rejected: {info.filename!r}")
                if info.is_dir():
                    if info.filename.strip("/\\\\"):
                        _validate_member_parts(info.filename)
                    continue

                parts = _validate_member_parts(info.filename)
                staged_file = stage_root.joinpath(*parts)
                final_file = dest_root.joinpath(*parts)

                resolved_stage = staged_file.resolve()
                resolved_final = final_file.resolve()
                if not resolved_stage.is_relative_to(stage_root) or not resolved_final.is_relative_to(dest_root):
                    raise ValueError(f"Escaping archive entry rejected: {info.filename!r}")

                staged_file.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, staged_file.open("wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > max_total_bytes:
                            raise ValueError(
                                f"Archive exceeds max_total_bytes limit ({max_total_bytes})"
                            )
                        dst.write(chunk)
                staged_targets.append((staged_file, parts))

        for staged_file, parts in staged_targets:
            final_file = dest_root.joinpath(*parts)
            cur = dest_root
            for segment in parts[:-1]:
                cur = cur / segment
                if cur.is_symlink():
                    raise ValueError(f"Destination contains symlink parent: {cur}")
            final_file.parent.mkdir(parents=True, exist_ok=True)
            if final_file.is_symlink():
                raise ValueError(f"Destination target is a symlink: {final_file}")
            shutil.move(str(staged_file), str(final_file))
            extracted.append(final_file)

    return sorted(extracted)
"""

TASK = BenchmarkTask(
    task_id="02_safe_archive_extract",
    name="Safe ZIP Archive Extractor",
    category="security",
    mode="mode:security",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
