"""Zero-dependency schema, sandboxing, and validation for v4.0 multi-file canary repos.

Uses Python 3.10+ standard library only with strict LF line endings, path confinement,
and cross-platform process-tree termination on subprocess timeouts.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
CANARY_TASKS_DIR = BENCHMARKS_DIR / "tasks_canary"

VALID_CANARY_CATEGORIES: tuple[str, ...] = (
    "concurrency",
    "security",
    "data_edge",
    "resource_protocol",
)

CANARY_CODE_RE = re.compile(r"^(?:C(?:0[1-9]|1[0-2])|N0[1-4])$")
RAN_TESTS_RE = re.compile(r"\bRan\s+(\d+)\s+tests?\s+in\b")

PROTECTED_TOP_DIRS = frozenset({"tests", "oracle", ".git", ".critic-refine", "__pycache__"})
PROTECTED_ROOT_FILES = frozenset({"SPEC.md"})

LEAKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:planted|intentional)\s+(?:bug|defect|flaw|race|vuln)", re.IGNORECASE),
    re.compile(r"\bclean\s+control\b", re.IGNORECASE),
    re.compile(r"\bcanary\s+task\b", re.IGNORECASE),
    re.compile(r"\bgold[_\s-]?patch\b", re.IGNORECASE),
    re.compile(r"#\s*BUG\b", re.IGNORECASE),
    re.compile(r"#\s*VULN(?:ERABILITY)?\b", re.IGNORECASE),
    re.compile(r"\bno\s+planted\s+defects?\b", re.IGNORECASE),
)

MIN_SOURCE_FILES = 3
MAX_SOURCE_FILES = 5
MAX_TOTAL_SOURCE_LOC = 400


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def validate_safe_rel_path(rel_path: str, *, allow_protected: bool = False) -> PurePosixPath:
    """Validate a repo-relative POSIX path, rejecting traversal, absolute paths, and protected targets."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError(f"Path must be a non-empty string, got {rel_path!r}")
    if "\x00" in rel_path or "\\" in rel_path:
        raise ValueError(f"Path contains forbidden separator or NUL byte: {rel_path!r}")
    if rel_path.startswith("/") or ":" in rel_path:
        raise ValueError(f"Absolute or drive-qualified path rejected: {rel_path!r}")

    posix = PurePosixPath(rel_path)
    if posix.is_absolute():
        raise ValueError(f"Absolute path rejected: {rel_path!r}")
    parts = posix.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Path traversal or empty segment rejected: {rel_path!r}")

    if not allow_protected:
        if parts[0] in PROTECTED_TOP_DIRS:
            raise ValueError(f"Write to protected directory rejected: {rel_path!r}")
        if len(parts) == 1 and parts[0] in PROTECTED_ROOT_FILES:
            raise ValueError(f"Write to protected file rejected: {rel_path!r}")

    return posix


@dataclass(frozen=True, slots=True)
class CanaryTask:
    """Self-contained multi-file Python mini-repository for v4.0 canary evaluation."""

    task_id: str
    code: str
    category: str
    is_clean: bool
    title: str
    spec_md: str
    files: dict[str, str]
    public_tests: dict[str, str]
    oracle_tests: dict[str, str]
    gold_patch: dict[str, str]

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("CanaryTask.task_id must be a non-empty string")
        if not isinstance(self.code, str) or not CANARY_CODE_RE.match(self.code):
            raise ValueError(f"{self.task_id}: invalid canary code {self.code!r}")
        if self.category not in VALID_CANARY_CATEGORIES:
            raise ValueError(
                f"{self.task_id}: invalid category {self.category!r}; expected one of {VALID_CANARY_CATEGORIES}"
            )
        expected_clean = self.code.startswith("N")
        if self.is_clean is not expected_clean:
            raise ValueError(
                f"{self.task_id}: is_clean={self.is_clean} disagrees with code {self.code!r}"
            )
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError(f"{self.task_id}: title must be a non-empty string")
        if not isinstance(self.spec_md, str) or not self.spec_md.strip():
            raise ValueError(f"{self.task_id}: spec_md must be a non-empty string")
        if not isinstance(self.files, dict) or not self.files:
            raise ValueError(f"{self.task_id}: files must be a non-empty dict")
        if not isinstance(self.public_tests, dict) or not self.public_tests:
            raise ValueError(f"{self.task_id}: public_tests must be a non-empty dict")
        if not isinstance(self.oracle_tests, dict) or not self.oracle_tests:
            raise ValueError(f"{self.task_id}: oracle_tests must be a non-empty dict")
        if not isinstance(self.gold_patch, dict):
            raise ValueError(f"{self.task_id}: gold_patch must be a dict")
        if self.is_clean and self.gold_patch:
            raise ValueError(f"{self.task_id}: clean control must have empty gold_patch")
        if not self.is_clean and not self.gold_patch:
            raise ValueError(f"{self.task_id}: buggy canary must provide non-empty gold_patch")

        for rel in self.files:
            validate_safe_rel_path(rel, allow_protected=False)
        for rel in self.public_tests:
            p = validate_safe_rel_path(rel, allow_protected=True)
            if p.parts[0] != "tests":
                raise ValueError(f"{self.task_id}: public_tests path must be under 'tests/': {rel!r}")
        for rel in self.oracle_tests:
            p = validate_safe_rel_path(rel, allow_protected=True)
            if p.parts[0] != "oracle":
                raise ValueError(f"{self.task_id}: oracle_tests path must be under 'oracle/': {rel!r}")
        for rel in self.gold_patch:
            validate_safe_rel_path(rel, allow_protected=False)
            if rel not in self.files:
                raise ValueError(
                    f"{self.task_id}: gold_patch key {rel!r} does not match any source file in files"
                )


def _load_canary_module(path: Path) -> CanaryTask:
    module_name = f"_canary_task_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load canary task module: {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)

    obj: Any = getattr(module, "TASK", None)
    if obj is None and callable(getattr(module, "get_task", None)):
        obj = module.get_task()
    if not isinstance(obj, CanaryTask):
        raise TypeError(f"{path.name}: expected TASK (or get_task()) returning CanaryTask")
    return obj


def _canary_sort_key(task: CanaryTask) -> tuple[int, int, str]:
    prefix_rank = 0 if task.code.startswith("C") else 1
    return (prefix_rank, int(task.code[1:]), task.task_id)


def discover_canary_tasks(
    codes: Sequence[str] | str | None = None,
    tasks_dir: Path | None = None,
) -> list[CanaryTask]:
    """Discover and deterministically sort CanaryTask modules under benchmarks/tasks_canary/."""
    directory = (tasks_dir or CANARY_TASKS_DIR).resolve()
    if not directory.is_dir():
        return []

    loaded: list[CanaryTask] = []
    seen_codes: set[str] = set()
    seen_ids: set[str] = set()
    for py_path in sorted(directory.glob("*.py")):
        if py_path.name.startswith("_"):
            continue
        task = _load_canary_module(py_path)
        if task.code in seen_codes:
            raise ValueError(f"Duplicate canary code detected: {task.code!r}")
        if task.task_id in seen_ids:
            raise ValueError(f"Duplicate canary task_id detected: {task.task_id!r}")
        seen_codes.add(task.code)
        seen_ids.add(task.task_id)
        loaded.append(task)

    loaded.sort(key=_canary_sort_key)

    if codes is None:
        return loaded

    if isinstance(codes, str):
        requested = [part.strip() for part in codes.split(",") if part.strip()]
    else:
        requested = [str(part).strip() for part in codes if str(part).strip()]
    if not requested or requested == ["all"]:
        return loaded

    by_key: dict[str, CanaryTask] = {}
    for t in loaded:
        by_key[t.code] = t
        by_key[t.task_id] = t

    selected: list[CanaryTask] = []
    seen_sel: set[str] = set()
    for key in requested:
        if key not in by_key:
            raise ValueError(f"Unknown canary task code/id: {key!r}")
        t = by_key[key]
        if t.code not in seen_sel:
            seen_sel.add(t.code)
            selected.append(t)
    return selected


def _write_confined_file(root: Path, rel_posix: PurePosixPath, content: str) -> None:
    """Write a file strictly inside `root`, rejecting symlinks at any path component."""
    root_resolved = root.resolve()
    current = root_resolved
    for part in rel_posix.parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise ValueError(f"Symlink directory rejected during materialization: {rel_posix.as_posix()!r}")
        current.mkdir(exist_ok=True)

    dest = current / rel_posix.parts[-1]
    if dest.exists() and dest.is_symlink():
        raise ValueError(f"Symlink file target rejected during materialization: {rel_posix.as_posix()!r}")

    dest_resolved = dest.resolve()
    try:
        dest_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Resolved path escapes sandbox root: {rel_posix.as_posix()!r}") from exc

    normalized = _normalize_lf(content)
    if normalized and not normalized.endswith("\n"):
        normalized += "\n"
    with dest.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(normalized)


def materialize_canary_repo(
    task: CanaryTask,
    target_dir: Path | str,
    overlay_files: dict[str, str] | None = None,
    include_oracle: bool = False,
) -> Path:
    """Materialize a CanaryTask repository into target_dir with strict path confinement."""
    root = Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError(f"Target directory cannot be a symlink: {target_dir!r}")

    _write_confined_file(root, PurePosixPath("SPEC.md"), task.spec_md)

    for rel, content in sorted(task.files.items()):
        posix = validate_safe_rel_path(rel, allow_protected=False)
        _write_confined_file(root, posix, content)

    if overlay_files:
        for rel, content in sorted(overlay_files.items()):
            posix = validate_safe_rel_path(rel, allow_protected=False)
            if not isinstance(content, str):
                raise ValueError(f"Overlay file content must be str for {rel!r}")
            _write_confined_file(root, posix, content)

    # Always write pristine public_tests AFTER overlay_files so tests remain immutable.
    for rel, content in sorted(task.public_tests.items()):
        posix = validate_safe_rel_path(rel, allow_protected=True)
        _write_confined_file(root, posix, content)

    if include_oracle:
        for rel, content in sorted(task.oracle_tests.items()):
            posix = validate_safe_rel_path(rel, allow_protected=True)
            _write_confined_file(root, posix, content)

    return root.resolve()


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a timed-out subprocess and any descendants on Windows and POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5.0,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass


def _build_isolated_env(repo_root: Path) -> dict[str, str]:
    """Construct a minimal subprocess environment with zero API keys or host leakage."""
    env: dict[str, str] = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONPATH": str(repo_root),
    }
    for key in ("PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    return env


def run_canary_unittest(
    repo_dir: Path | str,
    test_rel_dir: str,
    timeout_s: float = 10.0,
) -> tuple[bool, int, str, float]:
    """Execute unittest discovery in an isolated subprocess with hard timeout & process-tree kill."""
    root = Path(repo_dir).resolve()
    rel_posix = validate_safe_rel_path(test_rel_dir, allow_protected=True).as_posix()
    cmd = [
        sys.executable,
        "-B",
        "-s",
        "-m",
        "unittest",
        "discover",
        "-s",
        rel_posix,
        "-p",
        "test_*.py",
        "-v",
    ]
    env = _build_isolated_env(root)

    popen_kwargs: dict[str, Any] = {
        "cwd": str(root),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
        elapsed = time.perf_counter() - t0
        combined = f"{stdout or ''}\n{stderr or ''}".strip()
        returncode = int(proc.returncode or 0)
        if returncode != 0:
            return False, returncode, combined, elapsed
        ran_matches = RAN_TESTS_RE.findall(combined)
        if not ran_matches or int(ran_matches[-1]) < 1:
            return False, 1, f"ZERO TESTS RAN\n{combined}", elapsed
        return True, 0, combined, elapsed
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
        elapsed = time.perf_counter() - t0
        detail = f"TIMEOUT after {elapsed:.2f}s (limit={timeout_s:.1f}s)\n{stdout or ''}\n{stderr or ''}".strip()
        return False, -1, detail, elapsed


def count_source_loc(files: dict[str, str]) -> int:
    """Count total physical lines across all source files in a CanaryTask."""
    return sum(len(_normalize_lf(src).splitlines()) for src in files.values())


def _local_top_level_modules(files: dict[str, str]) -> set[str]:
    names: set[str] = set()
    for rel in files:
        p = PurePosixPath(rel)
        if len(p.parts) >= 2:
            names.add(p.parts[0])
        elif p.suffix == ".py":
            names.add(p.stem)
    return names


def _check_ast_stdlib_only(
    source: str,
    filename: str,
    local_roots: set[str],
    *,
    forbid_sleep: bool = False,
) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(_normalize_lf(source), filename=filename)
    except SyntaxError as exc:
        return [f"{filename}: SyntaxError: {exc}"]

    stdlib_names = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in stdlib_names and top not in local_roots:
                    errors.append(f"{filename}: non-stdlib import {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top not in stdlib_names and top not in local_roots:
                    errors.append(f"{filename}: non-stdlib from-import {node.module!r}")
        elif forbid_sleep and isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr == "sleep":
                errors.append(f"{filename}: forbidden sleep() call in concurrency oracle")
            elif isinstance(fn, ast.Name) and fn.id == "sleep":
                errors.append(f"{filename}: forbidden sleep() call in concurrency oracle")
    return errors


def validate_canary_task_structure(task: CanaryTask) -> list[str]:
    """Validate file count, LOC cap, syntax, stdlib-only imports, anti-leakage, and no-sleep concurrency oracles."""
    errors: list[str] = []

    py_source_files = [rel for rel in task.files if rel.endswith(".py")]
    if not (MIN_SOURCE_FILES <= len(py_source_files) <= MAX_SOURCE_FILES):
        errors.append(
            f"{task.code}: expected {MIN_SOURCE_FILES}..{MAX_SOURCE_FILES} Python source files, "
            f"got {len(py_source_files)}"
        )

    total_loc = count_source_loc(task.files)
    if total_loc >= MAX_TOTAL_SOURCE_LOC:
        errors.append(
            f"{task.code}: total source LOC {total_loc} must be < {MAX_TOTAL_SOURCE_LOC}"
        )

    local_roots = _local_top_level_modules(task.files) | {"tests", "oracle"}

    for rel, src in sorted(task.files.items()):
        if rel.endswith(".py"):
            errors.extend(_check_ast_stdlib_only(src, f"{task.code}:{rel}", local_roots))

    for rel, src in sorted(task.public_tests.items()):
        errors.extend(_check_ast_stdlib_only(src, f"{task.code}:{rel}", local_roots))

    forbid_sleep = task.category == "concurrency"
    for rel, src in sorted(task.oracle_tests.items()):
        errors.extend(
            _check_ast_stdlib_only(src, f"{task.code}:{rel}", local_roots, forbid_sleep=forbid_sleep)
        )

    for rel, src in sorted(task.gold_patch.items()):
        if rel.endswith(".py"):
            errors.extend(_check_ast_stdlib_only(src, f"{task.code}:gold:{rel}", local_roots))

    # Anti-leakage scan across all agent-visible files (SPEC.md, source files, public_tests)
    visible_items: list[tuple[str, str]] = [("SPEC.md", task.spec_md)]
    visible_items.extend(sorted(task.files.items()))
    visible_items.extend(sorted(task.public_tests.items()))
    for label, text in visible_items:
        for pat in LEAKAGE_PATTERNS:
            if pat.search(text):
                errors.append(
                    f"{task.code}:{label}: potential bug/clean leakage marker matched {pat.pattern!r}"
                )

    return errors
