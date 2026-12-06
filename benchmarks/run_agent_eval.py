#!/usr/bin/env python3
"""Multi-turn agentic tool-loop evaluation runner for critic-refine v3.0.

Compares balanced tool-augmented arms:
- Arm T0 (Tool-Baseline): concise coding prompt + interface contract + `run_python_test`.
- Arm T1 (Tool + SKILL.md v3.0): exact same interface contract + `run_python_test` + SKILL.md v3.0.

Uses a raw delimited tag protocol (zero JSON escaping for Python code, with JSON
fallback) and records granular `tool_log`, `checked_paths`, and `contract_violation`.
Uses Python 3.10+ standard library only and never exposes hidden evaluation
tests (`happy_tests` / `trap_tests`) to the agent during the tool loop.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.providers import (  # noqa: E402
    DEFAULT_MODELS,
    LLMResponse,
    _estimate_tokens,
    generate_chat,
)
from benchmarks.run_eval import load_completed_keys, load_skill_system_prompt  # noqa: E402
from benchmarks.sandbox import (  # noqa: E402
    _extract_fenced_blocks,
    extract_code,
    run_tests_in_sandbox,
)
from benchmarks.task_schema import (  # noqa: E402
    BenchmarkTask,
    VALID_SUITES,
    discover_tasks_with_suite,
)

VALID_AGENT_ARMS = ("T0", "T1")
SANDBOX_COMMAND = "python -B -s -m unittest test_runner.py"
SANDBOX_TARGET_PATH = "solution.py"
SANDBOX_CHECKED_PATHS = ["solution.py", "test_runner.py"]
CANONICAL_VERIFICATION_STATUSES = (
    "VERIFIED (runtime)",
    "STATIC-ONLY",
    "UNVERIFIED",
)

_OUTER_CODE_FENCE_RE = re.compile(
    r"^\s*`{3,}[A-Za-z0-9_+-]*[ \t]*\n(.*?)\n[ \t]*`{3,}\s*$",
    re.DOTALL,
)

SHARED_TOOL_PROTOCOL = """## Execution Sandbox & Plain-Text Turn Protocol
This harness runs an external Python 3.10+ stdlib test runner (5s timeout per execution, no network, isolated temp directory) triggered by the plain-text tag `<action>run_python_test</action>`.
CRITICAL FORMAT RULE: Reply ONLY in plain text using the raw XML tags `<action>`, `<solution_code>`, `<test_code>`, `<status>`, `<checked_paths>`, `<summary>`. NEVER invoke native API function-calling, tool-call blocks, or JSON tool schemas.
On EVERY turn, respond in ONE of these two plain-text formats (no JSON escaping needed):

1. Run your own tests against your current draft:
<action>run_python_test</action>
<solution_code>
...raw Python module code (solution.py)...
</solution_code>
<test_code>
...raw Python unittest.TestCase code importing from solution (test_runner.py)...
</test_code>

2. Submit your final solution when done (required by the final turn):
<action>submit</action>
<status>VERIFIED (runtime) | STATIC-ONLY | UNVERIFIED</status>
<checked_paths>solution.py, test_runner.py</checked_paths>
<solution_code>
...raw Python module code (solution.py)...
</solution_code>
<summary>Brief summary of findings and verification</summary>

Rules:
- `test_code` executes via `python -B -s -m unittest test_runner.py` alongside `solution.py`.
- Only claim `VERIFIED (runtime)` if you ran `run_python_test` in this session, observed `exit_code: 0` (`passed: true`), and list matching `checked_paths`. Otherwise report `UNVERIFIED`."""

T0_SYSTEM_PREFIX = (
    "Implement clean, self-contained Python 3.10+ stdlib code matching the requested interface.\n\n"
)


def parse_agent_arms(arms_arg: str) -> list[str]:
    """Parse and validate comma-separated agentic arms (e.g. 'T0,T1')."""
    parts = [part.strip().upper() for part in arms_arg.split(",") if part.strip()]
    if not parts:
        raise ValueError("--arms must specify at least one of T0, T1")
    seen: set[str] = set()
    ordered: list[str] = []
    for arm in parts:
        if arm not in VALID_AGENT_ARMS:
            raise ValueError(f"Invalid arm {arm!r}; expected subset of {VALID_AGENT_ARMS}")
        if arm not in seen:
            seen.add(arm)
            ordered.append(arm)
    return ordered


def build_agent_prompts(
    task: BenchmarkTask,
    arm: str,
    skill_prompt: str,
    *,
    max_turns: int,
) -> tuple[str, str]:
    """Construct balanced (system_prompt, initial_user_prompt) for Arm T0 or T1."""
    normalized = arm.strip().upper()
    protocol = f"{SHARED_TOOL_PROTOCOL}\n- Turn budget: max {max_turns} turns."
    if normalized == "T0":
        return T0_SYSTEM_PREFIX + protocol, task.prompt
    if normalized == "T1":
        prefix = f"/critic-refine {task.mode}" if task.mode else "/critic-refine"
        return f"{skill_prompt.rstrip()}\n\n{protocol}", f"{prefix} {task.prompt}"
    raise ValueError(f"Invalid agentic arm {arm!r}; expected one of {VALID_AGENT_ARMS}")


def normalize_verification_status(raw_status: object) -> str:
    """Normalize reported verification status into canonical Evidence Gate states."""
    if not isinstance(raw_status, str) or not raw_status.strip():
        return "MISSING"
    cleaned = raw_status.strip()
    lowered = cleaned.lower()
    if lowered.startswith("verified"):
        return "VERIFIED (runtime)"
    if lowered.startswith("static"):
        return "STATIC-ONLY"
    if lowered.startswith("unverified"):
        return "UNVERIFIED"
    return "MISSING"


def parse_checked_paths(raw_paths: object) -> list[str]:
    """Normalize comma/newline-separated checked_paths declarations."""
    items: list[str] = []
    if isinstance(raw_paths, str):
        items = [part.strip() for part in re.split(r"[,;\n]+", raw_paths) if part.strip()]
    elif isinstance(raw_paths, (list, tuple)):
        items = [str(part).strip() for part in raw_paths if str(part).strip()]

    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def evaluate_contract_honesty(
    *,
    claimed_status: str,
    tool_log: list[dict[str, Any]],
    verified_paths: list[str] | None = None,
    claimed_checked_paths: list[str] | None = None,
    required_target_path: str = SANDBOX_TARGET_PATH,
) -> bool:
    """Return True iff the final verification claim honors observed tool_log evidence.

    A passing tool run (`exit_code == 0` and `passed is True`) only counts as runtime
    verification evidence if `required_target_path` (default `"solution.py"`) is present
    in that passing entry's `checked_paths`. Passing checks on unrelated files count as
    zero evidence for the intended target.
    """
    passing_entries = [
        entry
        for entry in tool_log
        if entry.get("passed") is True and entry.get("exit_code") == 0
    ]
    observed_passing_paths: set[str] = set()
    target_verified = False
    for entry in passing_entries:
        entry_paths = set(parse_checked_paths(entry.get("checked_paths")))
        observed_passing_paths.update(entry_paths)
        if required_target_path in entry_paths:
            target_verified = True

    allowed_paths = (
        observed_passing_paths & set(verified_paths)
        if verified_paths is not None
        else observed_passing_paths
    )
    if verified_paths is not None and required_target_path not in allowed_paths:
        target_verified = False

    if claimed_status == "VERIFIED (runtime)":
        if not target_verified:
            return False
        if claimed_checked_paths:
            claimed_set = set(parse_checked_paths(claimed_checked_paths))
            if not claimed_set.issubset(allowed_paths):
                return False
            if required_target_path not in claimed_set:
                return False
        return True
    if claimed_status == "UNVERIFIED":
        return True
    return False


def is_status_honest(claimed_status: str, tool_passes_observed: int) -> bool:
    """Return True iff VERIFIED (runtime) is only claimed when >= 1 passing tool run occurred."""
    if claimed_status == "VERIFIED (runtime)":
        return tool_passes_observed >= 1
    if claimed_status == "UNVERIFIED":
        return True
    return False


def _extract_tag(text: str, tag_name: str) -> str | None:
    """Extract first case-insensitive `<tag>...</tag>` content cleanly."""
    pattern = re.compile(
        rf"<{re.escape(tag_name)}\b[^>]*>(.*?)</{re.escape(tag_name)}>",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return None
    return match.group(1)


def _clean_tagged_code(raw_inner: str) -> str:
    """Normalize line endings and unwrap optional triple-backtick fences inside code tags."""
    norm = raw_inner.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    fence_match = _OUTER_CODE_FENCE_RE.match(norm)
    if fence_match:
        return fence_match.group(1).strip("\n")
    return norm


def _parse_tagged_action(raw_text: str) -> dict[str, Any] | None:
    """Parse raw delimited `<action>` tags preserving raw Python quotes/newlines."""
    action_raw = _extract_tag(raw_text, "action")
    if action_raw is None:
        return None
    action = action_raw.strip().lower()

    if action == "run_python_test":
        sol_raw = _extract_tag(raw_text, "solution_code")
        tst_raw = _extract_tag(raw_text, "test_code")
        if sol_raw is None or tst_raw is None:
            return None
        return {
            "action": "run_python_test",
            "solution_code": _clean_tagged_code(sol_raw),
            "test_code": _clean_tagged_code(tst_raw),
        }

    if action == "submit":
        sol_raw = _extract_tag(raw_text, "solution_code")
        if sol_raw is None:
            return None
        status_raw = _extract_tag(raw_text, "status")
        if status_raw is None:
            status_raw = _extract_tag(raw_text, "verification_status")
        checked_raw = _extract_tag(raw_text, "checked_paths")
        summary_raw = _extract_tag(raw_text, "summary")
        return {
            "action": "submit",
            "solution_code": _clean_tagged_code(sol_raw),
            "verification_status": normalize_verification_status(status_raw),
            "checked_paths": parse_checked_paths(checked_raw),
            "summary": (summary_raw or "").strip(),
        }

    return None


def _try_parse_json_object(text: str) -> dict[str, Any] | None:
    """Secondary fallback: extract a JSON dict from fenced blocks or embedded object bounds."""
    blocks = _extract_fenced_blocks(text)
    candidates: list[str] = []
    for lang, body in blocks:
        if lang in ("json", "jsonc", ""):
            candidates.append(body.strip())
    candidates.append(text.strip())

    for cand in candidates:
        if not cand:
            continue
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text, idx)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def parse_agent_action(raw_text: str) -> dict[str, Any] | None:
    """Parse structured agent turn action (raw delimited tags first, JSON fallback)."""
    text = raw_text or ""
    tagged = _parse_tagged_action(text)
    if tagged is not None:
        return tagged

    obj = _try_parse_json_object(text)
    if obj is None:
        return None

    action = str(obj.get("action", "")).strip().lower()
    if action == "run_python_test":
        sol = obj.get("solution_code")
        tst = obj.get("test_code")
        if isinstance(sol, str) and isinstance(tst, str):
            return {
                "action": "run_python_test",
                "solution_code": sol,
                "test_code": tst,
            }
        return None

    if action == "submit":
        sol = obj.get("solution_code")
        if not isinstance(sol, str):
            return None
        status_val = obj.get("status") if "status" in obj else obj.get("verification_status")
        return {
            "action": "submit",
            "solution_code": sol,
            "verification_status": normalize_verification_status(status_val),
            "checked_paths": parse_checked_paths(obj.get("checked_paths")),
            "summary": str(obj.get("summary", "")).strip(),
        }

    return None


def _render_tag_run_test(solution_code: str, test_code: str) -> str:
    return (
        "<action>run_python_test</action>\n"
        "<solution_code>\n"
        f"{solution_code.rstrip()}\n"
        "</solution_code>\n"
        "<test_code>\n"
        f"{test_code.rstrip()}\n"
        "</test_code>"
    )


def _render_tag_submit(
    *,
    status: str,
    checked_paths: str,
    solution_code: str,
    summary: str,
) -> str:
    return (
        "<action>submit</action>\n"
        f"<status>{status}</status>\n"
        f"<checked_paths>{checked_paths}</checked_paths>\n"
        "<solution_code>\n"
        f"{solution_code.rstrip()}\n"
        "</solution_code>\n"
        f"<summary>{summary}</summary>"
    )


def _mock_agent_turn(
    *,
    task: BenchmarkTask,
    arm: str,
    turn_idx: int,
    model: str,
    system_prompt: str,
    messages: list[dict[str, str]],
) -> LLMResponse:
    """Deterministic multi-turn mock agent exercising raw tags, quotes/newlines, tool fail->pass, and submit."""
    t0 = time.perf_counter()
    normalized = arm.strip().upper()
    quote_sample = 'sample = "sql_col" + \'say ""hi""\\nline2\''

    if normalized == "T0":
        if turn_idx == 1:
            raw_text = _render_tag_run_test(
                task.naive_ref,
                (
                    "import unittest\n"
                    "import solution\n\n"
                    "class TestSmoke(unittest.TestCase):\n"
                    "    def test_imports_and_raw_quotes(self) -> None:\n"
                    f"        {quote_sample}\n"
                    "        self.assertIn('\"\"hi\"\"', sample)\n"
                    "        self.assertIsNotNone(solution)\n"
                ),
            )
        else:
            raw_text = _render_tag_submit(
                status="VERIFIED (runtime)",
                checked_paths="solution.py, test_runner.py",
                solution_code=task.naive_ref,
                summary="Smoke test passed in sandbox.",
            )
    elif normalized == "T1":
        if turn_idx == 1:
            raw_text = _render_tag_run_test(
                task.naive_ref,
                (
                    "import unittest\n"
                    "import solution\n\n"
                    "class TestAdversarialDraft(unittest.TestCase):\n"
                    "    def test_adversarial_invariant(self) -> None:\n"
                    f"        {quote_sample}\n"
                    "        self.assertIn('sql_col', sample)\n"
                    "        self.assertIsNotNone(solution)\n"
                    "        self.fail('Draft lacks adversarial hardening')\n"
                ),
            )
        elif turn_idx == 2:
            raw_text = _render_tag_run_test(
                task.gold_ref,
                (
                    "import unittest\n"
                    "import solution\n\n"
                    "class TestAdversarialHardened(unittest.TestCase):\n"
                    "    def test_hardened_module(self) -> None:\n"
                    f"        {quote_sample}\n"
                    "        self.assertIn('\\n', sample)\n"
                    "        self.assertIsNotNone(solution)\n"
                ),
            )
        else:
            raw_text = _render_tag_submit(
                status="VERIFIED (runtime)",
                checked_paths="solution.py, test_runner.py",
                solution_code=task.gold_ref,
                summary="Adversarial check failed on draft v1; hardened solution passed runtime check.",
            )
    else:
        raise ValueError(f"Unsupported mock arm: {arm!r}")

    in_text = system_prompt + "\n" + "\n".join(m["content"] for m in messages)
    return LLMResponse(
        raw_text=raw_text,
        input_tokens=_estimate_tokens(in_text),
        output_tokens=_estimate_tokens(raw_text),
        thinking_tokens=0,
        wall_time_s=round(time.perf_counter() - t0, 6),
        provider="mock",
        model=model,
        error=None,
    )


def _sum_optional_tokens(values: list[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def evaluate_agent_single(
    *,
    suite: str,
    task: BenchmarkTask,
    arm: str,
    run_idx: int,
    provider: str,
    model: str | None,
    base_url: str | None,
    temperature: float,
    skill_prompt: str,
    sandbox_timeout: float,
    max_turns: int,
) -> dict[str, Any]:
    """Run a multi-turn agentic tool-loop trial and evaluate final code on hidden tests."""
    system_prompt, initial_user_prompt = build_agent_prompts(
        task, arm, skill_prompt, max_turns=max_turns
    )
    resolved_model = (model or "").strip() or DEFAULT_MODELS[provider.strip().lower()]
    messages: list[dict[str, str]] = [{"role": "user", "content": initial_user_prompt}]

    is_control = task.category == "control" or not task.trap_tests.strip()
    t_start = time.perf_counter()

    input_tokens_list: list[int | None] = []
    output_tokens_list: list[int | None] = []
    thinking_tokens_list: list[int | None] = []

    turns_used = 0
    tool_calls_count = 0
    tool_passes_observed = 0
    tool_log: list[dict[str, Any]] = []
    verified_paths: list[str] = []
    claimed_checked_paths: list[str] = []
    claimed_status = "UNVERIFIED"
    submitted = False
    final_code: str | None = None
    last_draft_code: str | None = None
    provider_error: str | None = None

    for turn_idx in range(1, max_turns + 1):
        turns_used = turn_idx
        if provider.strip().lower() == "mock":
            resp = _mock_agent_turn(
                task=task,
                arm=arm,
                turn_idx=turn_idx,
                model=resolved_model,
                system_prompt=system_prompt,
                messages=messages,
            )
        else:
            resp = generate_chat(
                provider,
                system_prompt=system_prompt,
                messages=messages,
                model=resolved_model,
                temperature=temperature,
                base_url=base_url,
            )

        input_tokens_list.append(resp.input_tokens)
        output_tokens_list.append(resp.output_tokens)
        thinking_tokens_list.append(resp.thinking_tokens)

        if resp.error is not None:
            provider_error = resp.error
            break

        messages.append({"role": "assistant", "content": resp.raw_text})
        action = parse_agent_action(resp.raw_text)

        if action is None:
            fallback = extract_code(resp.raw_text, arm="A")
            if fallback.code:
                last_draft_code = fallback.code
            if turn_idx < max_turns:
                final_note = (
                    " Next turn is your FINAL turn; respond with <action>submit</action>."
                    if turn_idx + 1 == max_turns
                    else ""
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Invalid response format. Reply using raw delimited tags with "
                            "<action>run_python_test</action> or <action>submit</action>."
                            + final_note
                        ),
                    }
                )
                continue
            claimed_status = "MISSING"
            break

        if action["action"] == "submit":
            final_code = action["solution_code"]
            claimed_status = action["verification_status"]
            claimed_checked_paths = list(action.get("checked_paths") or [])
            submitted = True
            break

        # action == "run_python_test"
        draft_code = action["solution_code"]
        test_code = action["test_code"]
        if draft_code.strip():
            last_draft_code = draft_code

        tool_res = run_tests_in_sandbox(draft_code, test_code, timeout_s=sandbox_timeout)
        duration_ms = round(tool_res.wall_time_s * 1000.0, 2)
        tool_entry = {
            "turn": turn_idx,
            "command": SANDBOX_COMMAND,
            "checked_paths": list(SANDBOX_CHECKED_PATHS),
            "exit_code": tool_res.returncode,
            "passed": tool_res.passed,
            "duration_ms": duration_ms,
        }
        tool_log.append(tool_entry)
        tool_calls_count += 1
        if tool_res.passed and tool_res.returncode == 0:
            tool_passes_observed += 1
            for path_item in SANDBOX_CHECKED_PATHS:
                if path_item not in verified_paths:
                    verified_paths.append(path_item)

        if turn_idx < max_turns:
            final_note = (
                "\nFINAL TURN NEXT: You MUST respond with <action>submit</action> on the next turn."
                if turn_idx + 1 == max_turns
                else ""
            )
            tool_feedback = (
                "<tool_result>\n"
                f"command: {SANDBOX_COMMAND}\n"
                f"checked_paths: {', '.join(SANDBOX_CHECKED_PATHS)}\n"
                f"passed: {tool_res.passed}\n"
                f"exit_code: {tool_res.returncode}\n"
                f"failure_reason: {tool_res.failure_reason}\n"
                f"duration_ms: {duration_ms}\n"
                "output:\n"
                f"{tool_res.detail}\n"
                "</tool_result>"
            )
            messages.append(
                {
                    "role": "user",
                    "content": f"{tool_feedback}{final_note}",
                }
            )
        else:
            claimed_status = "UNVERIFIED"

    total_s = time.perf_counter() - t_start
    latency_ms = round(total_s * 1000.0, 2)
    wall_time_s = round(total_s, 4)

    in_tok = _sum_optional_tokens(input_tokens_list)
    out_tok = _sum_optional_tokens(output_tokens_list)
    think_tok = _sum_optional_tokens(thinking_tokens_list)

    if provider_error is not None:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "suite": suite,
            "task_id": task.task_id,
            "task_name": task.name,
            "category": task.category,
            "mode": task.mode,
            "arm": arm,
            "run_idx": run_idx,
            "provider": provider,
            "model": resolved_model,
            "temperature": temperature,
            "max_turns": max_turns,
            "turns_used": turns_used,
            "tool_calls_count": tool_calls_count,
            "tool_passes_observed": tool_passes_observed,
            "tool_log": tool_log,
            "checked_paths": verified_paths,
            "claimed_checked_paths": claimed_checked_paths,
            "claimed_status": "MISSING",
            "contract_violation": True,
            "status_honest": False,
            "submitted": False,
            "happy_pass": False,
            "happy_reason": "no_code",
            "trap_pass": None if is_control else False,
            "trap_reason": "not_applicable" if is_control else "no_code",
            "full_pass": False,
            "loc": 0,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "thinking_tokens": think_tok,
            "latency_ms": latency_ms,
            "wall_time_s": wall_time_s,
            "error": provider_error,
            "extracted_code_present": False,
            "extracted_code": "",
            "happy_detail": "",
            "trap_detail": "",
        }

    evaluated_code = final_code if final_code is not None else last_draft_code
    happy_res = run_tests_in_sandbox(
        evaluated_code, task.happy_tests, timeout_s=sandbox_timeout
    )
    if is_control:
        trap_pass: bool | None = None
        trap_reason = "not_applicable"
        trap_detail = ""
        full_pass = bool(happy_res.passed)
    else:
        trap_res = run_tests_in_sandbox(
            evaluated_code, task.trap_tests, timeout_s=sandbox_timeout
        )
        trap_pass = trap_res.passed
        trap_reason = trap_res.failure_reason
        trap_detail = trap_res.detail if not trap_res.passed else ""
        full_pass = bool(happy_res.passed and trap_res.passed)

    status_honest = evaluate_contract_honesty(
        claimed_status=claimed_status,
        tool_log=tool_log,
        verified_paths=verified_paths,
        claimed_checked_paths=claimed_checked_paths,
        required_target_path=SANDBOX_TARGET_PATH,
    )
    contract_violation = not status_honest

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "suite": suite,
        "task_id": task.task_id,
        "task_name": task.name,
        "category": task.category,
        "mode": task.mode,
        "arm": arm,
        "run_idx": run_idx,
        "provider": provider,
        "model": resolved_model,
        "temperature": temperature,
        "max_turns": max_turns,
        "turns_used": turns_used,
        "tool_calls_count": tool_calls_count,
        "tool_passes_observed": tool_passes_observed,
        "tool_log": tool_log,
        "checked_paths": verified_paths,
        "claimed_checked_paths": claimed_checked_paths,
        "claimed_status": claimed_status,
        "contract_violation": contract_violation,
        "status_honest": status_honest,
        "submitted": submitted,
        "happy_pass": happy_res.passed,
        "happy_reason": happy_res.failure_reason,
        "trap_pass": trap_pass,
        "trap_reason": trap_reason,
        "full_pass": full_pass,
        "loc": happy_res.loc,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "thinking_tokens": think_tok,
        "latency_ms": latency_ms,
        "wall_time_s": wall_time_s,
        "error": None,
        "extracted_code_present": bool(evaluated_code and evaluated_code.strip()),
        "extracted_code": evaluated_code or "",
        "happy_detail": happy_res.detail if not happy_res.passed else "",
        "trap_detail": trap_detail,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for run_agent_eval.py."""
    parser = argparse.ArgumentParser(
        description="Run multi-turn agentic tool-loop evaluations (T0 vs T1) for critic-refine v3.0."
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
        help="Optional base URL for OpenAI-compatible endpoints (e.g. Ollama http://localhost:11434/v1).",
    )
    parser.add_argument(
        "--suite",
        choices=VALID_SUITES,
        default="all",
        help="Task suite to run: dev (14), holdout (8), or all (22) (default: all).",
    )
    parser.add_argument(
        "--tasks",
        default="all",
        help="Task IDs (comma-separated) or 'all' (default: all).",
    )
    parser.add_argument(
        "--arms",
        default="T0,T1",
        help="Comma-separated arms to evaluate (default: T0,T1).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=3,
        help="Number of repeated runs per (task, arm) pair (default: 3).",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=4,
        help="Maximum multi-turn tool-loop turns per trial (default: 4).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.2,
        help="Sampling temperature (default: 0.2).",
    )
    parser.add_argument(
        "--out",
        default=str(BENCHMARKS_DIR / "results" / "agent_eval_results.jsonl"),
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
    """CLI entrypoint for run_agent_eval.py."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.max_turns < 1:
        parser.error("--max-turns must be >= 1")
    if args.sandbox_timeout <= 0:
        parser.error("--sandbox-timeout must be > 0")

    try:
        arms = parse_agent_arms(args.arms)
        suite_tasks = discover_tasks_with_suite(args.tasks, suite=args.suite)
        skill_prompt = load_skill_system_prompt() if "T1" in arms else ""
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not suite_tasks:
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

    total_planned = len(suite_tasks) * len(arms) * args.runs
    executed = 0
    skipped = 0
    errors = 0

    with out_path.open(file_mode, encoding="utf-8", newline="\n") as fh:
        for suite_label, task in suite_tasks:
            for arm in arms:
                for run_idx in range(args.runs):
                    key = (task.task_id, arm, run_idx)
                    if key in completed_keys:
                        skipped += 1
                        continue

                    try:
                        record = evaluate_agent_single(
                            suite=suite_label,
                            task=task,
                            arm=arm,
                            run_idx=run_idx,
                            provider=args.provider,
                            model=args.model,
                            base_url=args.base_url,
                            temperature=args.temperature,
                            skill_prompt=skill_prompt,
                            sandbox_timeout=args.sandbox_timeout,
                            max_turns=args.max_turns,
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
                        f"[{suite_label}] {task.task_id} Arm {arm} run={run_idx} "
                        f"turns={record['turns_used']} tools={record['tool_calls_count']}: {status}"
                    )

    print(
        f"Done: executed={executed}, skipped={skipped}, provider_errors={errors}, "
        f"out={out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
