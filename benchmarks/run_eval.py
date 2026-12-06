#!/usr/bin/env python3
"""Empirical A/B/C evaluation runner for critic-refine benchmarks.

Uses Python 3.10+ standard library only. Never executes generated code in-process
and never stores or prints API keys.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.providers import DEFAULT_MODELS, generate  # noqa: E402
from benchmarks.sandbox import extract_code, run_tests_in_sandbox  # noqa: E402
from benchmarks.task_schema import BenchmarkTask, VALID_SUITES, discover_tasks  # noqa: E402

SKILL_PATH = ROOT_DIR / "SKILL.md"
VALID_ARMS = ("A", "B", "C")

BASELINE_SYSTEM_PROMPT = (
    "Return clean, self-contained Python 3.10+ stdlib code in a single Python "
    "code block matching the requested interface."
)

NAIVE_SELF_REVIEW_SUFFIX = (
    "First draft the code, then review it carefully for bugs, security issues, "
    "and edge cases, and output the improved final Python implementation."
)


def load_skill_system_prompt(skill_path: Path | None = None) -> str:
    """Load canonical SKILL.md verbatim with LF line endings."""
    path = skill_path if skill_path is not None else SKILL_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Canonical SKILL.md not found: {path}")
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def build_arm_prompts(
    task: BenchmarkTask,
    arm: str,
    skill_prompt: str,
) -> tuple[str, str]:
    """Construct exact (system_prompt, user_prompt) for Arm A, B, or C."""
    normalized = arm.strip().upper()
    if normalized == "A":
        return BASELINE_SYSTEM_PROMPT, task.prompt
    if normalized == "B":
        return BASELINE_SYSTEM_PROMPT, f"{task.prompt}\n\n{NAIVE_SELF_REVIEW_SUFFIX}"
    if normalized == "C":
        prefix = f"/critic-refine {task.mode}" if task.mode else "/critic-refine"
        return skill_prompt, f"{prefix} {task.prompt}"
    raise ValueError(f"Invalid arm {arm!r}; expected one of {VALID_ARMS}")


def parse_arms(arms_arg: str) -> list[str]:
    """Parse and validate comma-separated arms string (e.g. 'A,B,C')."""
    parts = [part.strip().upper() for part in arms_arg.split(",") if part.strip()]
    if not parts:
        raise ValueError("--arms must specify at least one of A, B, C")
    seen: set[str] = set()
    ordered: list[str] = []
    for arm in parts:
        if arm not in VALID_ARMS:
            raise ValueError(f"Invalid arm {arm!r}; expected subset of {VALID_ARMS}")
        if arm not in seen:
            seen.add(arm)
            ordered.append(arm)
    return ordered


def load_completed_keys(out_path: Path) -> set[tuple[str, str, int]]:
    """Read existing JSONL file and return completed (task_id, arm, run_idx) keys."""
    completed: set[tuple[str, str, int]] = set()
    if not out_path.is_file():
        return completed
    with out_path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt JSONL at {out_path}:{lineno}: {exc}") from exc
            if rec.get("error") is None:
                key = (str(rec["task_id"]), str(rec["arm"]).upper(), int(rec["run_idx"]))
                completed.add(key)
    return completed


def evaluate_single(
    *,
    task: BenchmarkTask,
    arm: str,
    run_idx: int,
    provider: str,
    model: str | None,
    base_url: str | None,
    temperature: float,
    skill_prompt: str,
    sandbox_timeout: float,
) -> dict[str, Any]:
    """Execute one (task, arm, run_idx) trial and evaluate in isolated sandboxes."""
    system_prompt, user_prompt = build_arm_prompts(task, arm, skill_prompt)
    llm_resp = generate(
        provider,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        model=model,
        temperature=temperature,
        base_url=base_url,
        arm=arm,
        task=task,
    )

    is_control = task.category == "control" or not task.trap_tests.strip()

    if llm_resp.error is not None:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "task_id": task.task_id,
            "task_name": task.name,
            "category": task.category,
            "mode": task.mode,
            "arm": arm,
            "run_idx": run_idx,
            "provider": llm_resp.provider,
            "model": llm_resp.model,
            "temperature": temperature,
            "input_tokens": llm_resp.input_tokens,
            "output_tokens": llm_resp.output_tokens,
            "thinking_tokens": llm_resp.thinking_tokens,
            "wall_time_s": llm_resp.wall_time_s,
            "error": llm_resp.error,
            "happy_pass": False,
            "happy_reason": "no_code",
            "trap_pass": None if is_control else False,
            "trap_reason": "not_applicable" if is_control else "no_code",
            "full_pass": False,
            "loc": 0,
            "contract_4blocks_ok": False if arm == "C" else None,
            "verification_status": "missing" if arm == "C" else None,
            "confidence_score": None,
            "has_arithmetic_equation": False if arm == "C" else None,
            "has_mental_only_penalty": False if arm == "C" else None,
            "raw_response_chars": len(llm_resp.raw_text),
            "extracted_code_present": False,
            "happy_detail": "",
            "trap_detail": "",
        }

    extraction = extract_code(llm_resp.raw_text, arm=arm)
    happy_res = run_tests_in_sandbox(
        extraction.code, task.happy_tests, timeout_s=sandbox_timeout
    )
    if is_control:
        trap_pass: bool | None = None
        trap_reason = "not_applicable"
        trap_detail = ""
        full_pass = bool(happy_res.passed)
    else:
        trap_res = run_tests_in_sandbox(
            extraction.code, task.trap_tests, timeout_s=sandbox_timeout
        )
        trap_pass = trap_res.passed
        trap_reason = trap_res.failure_reason
        trap_detail = trap_res.detail if not trap_res.passed else ""
        full_pass = bool(happy_res.passed and trap_res.passed)
    contract = extraction.contract

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "task_id": task.task_id,
        "task_name": task.name,
        "category": task.category,
        "mode": task.mode,
        "arm": arm,
        "run_idx": run_idx,
        "provider": llm_resp.provider,
        "model": llm_resp.model,
        "temperature": temperature,
        "input_tokens": llm_resp.input_tokens,
        "output_tokens": llm_resp.output_tokens,
        "thinking_tokens": llm_resp.thinking_tokens,
        "wall_time_s": llm_resp.wall_time_s,
        "error": None,
        "happy_pass": happy_res.passed,
        "happy_reason": happy_res.failure_reason,
        "trap_pass": trap_pass,
        "trap_reason": trap_reason,
        "full_pass": full_pass,
        "loc": happy_res.loc,
        "contract_4blocks_ok": contract.contract_4blocks_ok if contract else None,
        "verification_status": contract.verification_status if contract else None,
        "confidence_score": contract.confidence_score if contract else None,
        "has_arithmetic_equation": contract.has_arithmetic_equation if contract else None,
        "has_mental_only_penalty": contract.has_mental_only_penalty if contract else None,
        "raw_response_chars": len(llm_resp.raw_text),
        "extracted_code_present": extraction.code is not None,
        "extracted_code": extraction.code or "",
        "raw_excerpt": "" if extraction.code is not None else llm_resp.raw_text[:2000],
        "happy_detail": happy_res.detail if not happy_res.passed else "",
        "trap_detail": trap_detail,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for run_eval.py."""
    parser = argparse.ArgumentParser(
        description="Run empirical A/B/C benchmark evaluations for critic-refine."
    )
    parser.add_argument(
        "--provider",
        choices=tuple(DEFAULT_MODELS.keys()),
        default="mock",
        help="LLM provider backend (default: mock).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model identifier (defaults to provider's configured model).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Optional base URL for OpenAI-compatible endpoints (e.g. OpenRouter/local).",
    )
    parser.add_argument(
        "--arms",
        default="A,B,C",
        help="Comma-separated arms to evaluate (default: A,B,C).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=3,
        help="Number of repeated runs per (task, arm) pair (default: 3).",
    )
    parser.add_argument(
        "--suite",
        choices=VALID_SUITES,
        default="dev",
        help="Task suite to run: dev (14), holdout (8), or all (22) (default: dev).",
    )
    parser.add_argument(
        "--tasks",
        default="all",
        help="Task IDs (comma-separated) or 'all' (default: all).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.2,
        help="Sampling temperature (default: 0.2).",
    )
    parser.add_argument(
        "--out",
        default=str(BENCHMARKS_DIR / "results" / "eval_results.jsonl"),
        help="Output JSONL file path.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip (task_id, arm, run_idx) entries already completed without error in --out.",
    )
    parser.add_argument(
        "--sandbox-timeout",
        type=float,
        default=5.0,
        help="Subprocess timeout in seconds per test suite (default: 5.0).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for run_eval.py."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.sandbox_timeout <= 0:
        parser.error("--sandbox-timeout must be > 0")

    try:
        arms = parse_arms(args.arms)
        tasks = discover_tasks(args.tasks, suite=args.suite)
        skill_prompt = load_skill_system_prompt() if "C" in arms else ""
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not tasks:
        print("ERROR: No benchmark tasks discovered.", file=sys.stderr)
        return 1

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    completed_keys: set[tuple[str, str, int]] = set()
    if args.resume and out_path.is_file():
        try:
            completed_keys = load_completed_keys(out_path)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        file_mode = "a"
    else:
        file_mode = "w"

    total_planned = len(tasks) * len(arms) * args.runs
    executed = 0
    skipped = 0
    errors = 0

    with out_path.open(file_mode, encoding="utf-8", newline="\n") as fh:
        for task in tasks:
            for arm in arms:
                for run_idx in range(args.runs):
                    key = (task.task_id, arm, run_idx)
                    if key in completed_keys:
                        skipped += 1
                        continue

                    try:
                        record = evaluate_single(
                            task=task,
                            arm=arm,
                            run_idx=run_idx,
                            provider=args.provider,
                            model=args.model,
                            base_url=args.base_url,
                            temperature=args.temperature,
                            skill_prompt=skill_prompt,
                            sandbox_timeout=args.sandbox_timeout,
                        )
                    except ValueError as exc:
                        print(f"ERROR: {exc}", file=sys.stderr)
                        return 1

                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    fh.flush()
                    executed += 1
                    if record["error"] is not None:
                        errors += 1

                    status = (
                        "ERR"
                        if record["error"] is not None
                        else (
                            "PASS"
                            if record["full_pass"]
                            else f"FAIL(h={record['happy_reason']},t={record['trap_reason']})"
                        )
                    )
                    print(
                        f"[{executed + skipped}/{total_planned}] "
                        f"{task.task_id} Arm {arm} run={run_idx}: {status}"
                    )

    print(
        f"Done: executed={executed}, skipped={skipped}, provider_errors={errors}, "
        f"out={out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
