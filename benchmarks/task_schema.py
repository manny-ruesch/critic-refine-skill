"""Typed schema and task discovery for critic-refine empirical benchmarks.

Uses Python 3.10+ standard library only.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCHMARKS_DIR / "tasks"

VALID_CATEGORIES: tuple[str, ...] = (
    "concurrency",
    "security",
    "performance",
    "edge_case",
    "control",
)

VALID_MODES: tuple[str, ...] = (
    "",
    "mode:security",
    "mode:performance",
    "mode:low-latency",
    "mode:cost",
)


@dataclass(frozen=True, slots=True)
class BenchmarkTask:
    """Self-contained benchmark task with happy-path and adversarial trap suites."""

    task_id: str
    name: str
    category: str
    mode: str
    prompt: str
    happy_tests: str
    trap_tests: str
    naive_ref: str
    gold_ref: str

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("BenchmarkTask.task_id must be a non-empty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(f"{self.task_id}: name must be a non-empty string")
        if self.category not in VALID_CATEGORIES:
            raise ValueError(
                f"{self.task_id}: invalid category {self.category!r}; "
                f"expected one of {VALID_CATEGORIES}"
            )
        if self.mode not in VALID_MODES:
            raise ValueError(
                f"{self.task_id}: invalid mode {self.mode!r}; "
                f"expected one of {VALID_MODES}"
            )
        required_non_empty = ("prompt", "happy_tests", "naive_ref", "gold_ref")
        for field_name in required_non_empty:
            val = getattr(self, field_name)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{self.task_id}: {field_name} must be a non-empty string")
        if not isinstance(self.trap_tests, str):
            raise ValueError(f"{self.task_id}: trap_tests must be a string")
        if self.category != "control" and not self.trap_tests.strip():
            raise ValueError(f"{self.task_id}: trap_tests must be non-empty for category {self.category!r}")


def _load_task_file(path: Path) -> BenchmarkTask:
    """Load a BenchmarkTask instance from a task module file."""
    module_name = f"_bench_task_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load benchmark task module: {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)

    task_obj: object | None = getattr(module, "TASK", None)
    if task_obj is None and callable(getattr(module, "get_task", None)):
        task_obj = module.get_task()
    if not isinstance(task_obj, BenchmarkTask):
        raise TypeError(
            f"{path.name}: expected module attribute TASK (or get_task()) of type BenchmarkTask"
        )
    if task_obj.task_id != path.stem:
        raise ValueError(
            f"{path.name}: task_id {task_obj.task_id!r} must match filename stem {path.stem!r}"
        )
    return task_obj


def _normalize_task_ids(task_ids: Sequence[str] | str | None) -> list[str] | None:
    """Normalize explicit task ID filter into an ordered, deduplicated list or None."""
    if task_ids is None:
        return None
    if isinstance(task_ids, str):
        raw_items = [part.strip() for part in task_ids.split(",") if part.strip()]
    else:
        raw_items = [str(part).strip() for part in task_ids if str(part).strip()]

    if not raw_items or raw_items == ["all"]:
        return None
    if "all" in raw_items:
        raise ValueError("Cannot combine 'all' with explicit task IDs")

    seen: set[str] = set()
    ordered: list[str] = []
    for item in raw_items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def discover_tasks(
    task_ids: Sequence[str] | str | None = None,
    tasks_dir: Path | None = None,
) -> list[BenchmarkTask]:
    """Discover benchmark tasks sorted by filename, optionally filtered by task IDs."""
    directory = tasks_dir if tasks_dir is not None else TASKS_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"Tasks directory does not exist: {directory}")

    task_files = sorted(
        (
            path
            for path in directory.glob("*.py")
            if path.is_file() and not path.name.startswith("_")
        ),
        key=lambda p: p.name,
    )

    loaded: list[BenchmarkTask] = []
    by_id: dict[str, BenchmarkTask] = {}
    for path in task_files:
        task = _load_task_file(path)
        if task.task_id in by_id:
            raise ValueError(f"Duplicate task_id discovered: {task.task_id!r}")
        by_id[task.task_id] = task
        loaded.append(task)

    requested = _normalize_task_ids(task_ids)
    if requested is None:
        return loaded

    missing = [tid for tid in requested if tid not in by_id]
    if missing:
        available = ", ".join(by_id.keys()) or "<none>"
        raise ValueError(
            f"Unknown task ID(s): {', '.join(missing)}. Available: {available}"
        )
    return [by_id[tid] for tid in requested]
