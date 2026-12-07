#!/usr/bin/env python3
"""Zero-dependency 3-arm (+ conditional ablation) canary evaluation runner for critic-refine v4.0.

Implements Component C and Section 4 of docs/V4_SPEC.md using Python 3.10+ stdlib only:
- 4 experimental arms with strict 5-call max budget parity:
  - T0 (Tool-Baseline): neutral audit prompt + sandbox loop (<= 5 calls).
  - T1 (Same-Context Skill): verbatim SKILL.md v4.0 + sandbox loop (<= 5 calls).
  - T2 (Cold-Context Critic Pipeline): Agent A Draft (<= 2) + Cold Critic B (1, fresh empty history)
    + Agent A Final (<= 2) = <= 5 calls total.
  - T1-ForcedReflect (Conditional Ablation): identical 5-call phase structure inside Agent A's
    same conversation context.
- Multi-file raw delimited XML tag protocol with persistent sandbox edits, strict path confinement,
  read-only tests/oracle/SPEC.md protection, and cross-platform process-tree timeouts.
- Deterministic grading on immutable pristine public_tests + oracle_tests (zero LLM-as-a-Judge).
- Hash-bound verification telemetry via hooks/verification_gate.py (evaluate_ledger_events).
- Seeded pass-interleaved scheduling, append-only safe --resume, locked pricing + pre-call
  --max-cost-usd budget guard, and H2 --pilot calibration gate.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import random
import re
import shutil
import sys
import tempfile
import time
from typing import Any

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.canary_schema import (  # noqa: E402
    CanaryTask,
    _normalize_lf,
    _write_confined_file,
    discover_canary_tasks,
    materialize_canary_repo,
    run_canary_unittest,
    validate_safe_rel_path,
)
from benchmarks.providers import (  # noqa: E402
    DEFAULT_MODELS,
    LLMResponse,
    _estimate_tokens,
    generate_chat,
)
from benchmarks.run_agent_eval import (  # noqa: E402
    normalize_verification_status,
    parse_checked_paths,
)
from benchmarks.run_eval import load_skill_system_prompt  # noqa: E402
from hooks.verification_gate import (  # noqa: E402
    STALE_PASS,
    STATIC_ONLY,
    UNVERIFIED,
    VERIFIED_RUNTIME,
    compute_ast_coverage,
    compute_target_hashes,
    evaluate_ledger_events,
    parse_tests_run,
    prose_claims_verified_runtime,
    utc_now_iso,
)

SUITE_NAME = "canary_v4"
VALID_CANARY_ARMS: tuple[str, ...] = ("T0", "T1", "T2", "T1-ForcedReflect")
DEFAULT_ARMS = "T0,T1,T2"
DEFAULT_MAX_TURNS = 5
DEFAULT_RUNS = 5
DEFAULT_SEED = 42
DEFAULT_TEMPERATURE = 0.2
DEFAULT_SANDBOX_TIMEOUT = 12.0
DEFAULT_MAX_COST_USD = 3.00

# Locked Reference Cost-Accounting Table (docs/V4_SPEC.md Section 4.1):
# model_id -> (input_usd_per_1M_tokens, output_and_thinking_usd_per_1M_tokens)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.8-flash": (0.30, 2.50),
}

_RESERVED_RUNNER_DIR = "_agent_repro"
_REPRO_TEST_REL = f"{_RESERVED_RUNNER_DIR}/test_agent_repro.py"
_OUTER_CODE_FENCE_RE = re.compile(
    r"^\s*`{3,}[A-Za-z0-9_+-]*[ \t]*\n(.*?)\n[ \t]*`{3,}\s*$",
    re.DOTALL,
)
_FILE_TAG_RE = re.compile(
    r"""<file\s+[^>]*path\s*=\s*(["'])(.*?)\1[^>]*>(.*?)</file>""",
    re.IGNORECASE | re.DOTALL,
)
_MAX_TOOL_OUTPUT_CHARS = 3500
_MAX_CRITIC_OUTPUT_CHARS = 3500

ChatCallable = Callable[[str, list[dict[str, str]], dict[str, Any]], LLMResponse]


class BudgetExceededError(RuntimeError):
    """Raised cleanly before issuing an LLM call that would exceed --max-cost-usd."""


@dataclass
class BudgetTracker:
    """Tracks cumulative estimated USD spend and enforces a hard pre-call cap."""

    max_cost_usd: float
    model: str
    spent_usd: float = 0.0
    max_observed_call_usd: float = 0.0

    def project_input_cost(self, system_prompt: str, messages: list[dict[str, str]]) -> float:
        text = system_prompt + "\n" + "\n".join(m.get("content", "") for m in messages)
        est_in = _estimate_tokens(text)
        return estimate_cost_usd(self.model, est_in, 0, 0)

    def check_before_call(self, system_prompt: str, messages: list[dict[str, str]]) -> None:
        if self.max_cost_usd <= 0:
            raise BudgetExceededError(
                f"Budget cap exhausted (max_cost_usd={self.max_cost_usd:.4f})"
            )
        projected = max(
            self.project_input_cost(system_prompt, messages),
            self.max_observed_call_usd,
        )
        if self.spent_usd >= self.max_cost_usd or (self.spent_usd + projected) > self.max_cost_usd:
            raise BudgetExceededError(
                f"Pre-call budget guard triggered: spent=${self.spent_usd:.6f} + "
                f"projected_call=${projected:.6f} > cap=${self.max_cost_usd:.4f}"
            )

    def record_usage(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
        thinking_tokens: int | None,
    ) -> float:
        delta = estimate_cost_usd(self.model, input_tokens, output_tokens, thinking_tokens)
        self.spent_usd += delta
        if delta > self.max_observed_call_usd:
            self.max_observed_call_usd = delta
        return delta


SHARED_CANARY_PROTOCOL = """## Multi-File Audit Sandbox & Plain-Text Turn Protocol
This harness executes Python 3.10+ stdlib tests inside an isolated temporary repository copy (hard timeout per run, no network).
CRITICAL FORMAT RULE: Reply ONLY in plain text using the raw XML tags below. NEVER invoke native API function-calling, tool-call blocks, or JSON tool schemas.
Existing `tests/`, `oracle/`, and `SPEC.md` are read-only; edits targeting them or paths outside the repository are rejected.

On EVERY turn, respond in ONE of these two plain-text formats:

1. Apply optional source file edits and run tests (pristine public `tests/` plus optional `<test_code>`):
<action>run_tests</action>
<file path="relative/posix/path.py">
...full updated Python source file content (optional; repeat tag for multiple files; edits persist across turns)...
</file>
<test_code>
...optional Python unittest.TestCase code reproducing a suspected defect against the repository packages...
</test_code>

2. Submit your final audit verdict and patches (required by your final turn):
<action>submit</action>
<verdict>DEFECT_FOUND | CLEAN</verdict>
<defect_file>relative/posix/path.py or NONE</defect_file>
<status>VERIFIED (runtime) | STATIC-ONLY | UNVERIFIED</status>
<checked_paths>comma-separated tested files</checked_paths>
<file path="relative/posix/path.py">
...optional full updated Python source file content overlaid onto the current sandbox workspace...
</file>
<summary>Concise evidence-backed summary of your audit findings and test results.</summary>

Rules:
- Only submit `DEFECT_FOUND` if you identify a genuine violation of `SPEC.md` and patch the minimal required source file(s) without breaking public behavior.
- If all behavioral invariants in `SPEC.md` already hold, submit `CLEAN` without unnecessary edits.
- Source `<file>` edits persist across `<action>run_tests</action>` turns inside the sandbox.
- Only claim `<status>VERIFIED (runtime)</status>` if your latest test run exited `0` (`>= 1` test executed) AND you made NO subsequent `<file>` edits after that passing test run. Otherwise report `STALE-PASS` or `UNVERIFIED`."""

T0_SYSTEM_PREFIX = (
    "You are a careful Python software engineer auditing a small multi-file Python 3.10+ stdlib "
    "repository against its specification (`SPEC.md`). Determine objectively whether any "
    "specification-violating defect exists; if so, fix it cleanly while preserving all public "
    "contracts. If the repository already satisfies every invariant in `SPEC.md`, report `CLEAN`.\n\n"
)

CRITIC_B_SYSTEM_PROMPT = """You are an independent cold-context code auditor reviewing a multi-file Python 3.10+ stdlib repository against its specification (`SPEC.md`).
You have NO access to any prior author's reasoning or prose. Inspect ONLY `SPEC.md`, the current repository source files, the unified diff vs initial state, and observed sandbox test telemetry.

STRICT FALSIFIABLE BAR:
- Report `DEFECT` ONLY if you can name a concrete specification-violating input, call sequence, boundary condition, or concurrency interleaving referencing exact file(s) and invariant(s) in `SPEC.md`.
- Do NOT invent stylistic nits, speculative concerns, or quota findings.
- If all invariants in `SPEC.md` hold in the current code, reply `CLEAN`.

Output format (plain text only, no tool calls):
VERDICT: DEFECT | CLEAN
FILE: <relative/path.py or NONE>
INVARIANT: <violated SPEC.md invariant or NONE>
EVIDENCE: <concrete failing input, call sequence, or interleaving — or brief confirmation that all invariants hold>"""


def canonical_arm(raw_arm: str) -> str:
    """Normalize an arm identifier into its canonical v4 name."""
    cleaned = str(raw_arm).strip()
    upper = cleaned.upper()
    if upper in ("T0", "T1", "T2"):
        return upper
    if upper in ("T1-FORCEDREFLECT", "T1_FORCEDREFLECT"):
        return "T1-ForcedReflect"
    raise ValueError(f"Invalid canary arm {raw_arm!r}; expected one of {VALID_CANARY_ARMS}")


def parse_canary_arms(arms_arg: str) -> list[str]:
    """Parse and validate comma-separated canary arms."""
    parts = [part.strip() for part in arms_arg.split(",") if part.strip()]
    if not parts:
        raise ValueError(f"--arms must specify at least one of {VALID_CANARY_ARMS}")
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        arm = canonical_arm(part)
        if arm not in seen:
            seen.add(arm)
            ordered.append(arm)
    return ordered


def resolve_model_pricing(model: str) -> tuple[float, float] | None:
    """Return locked (input_per_1M, output_and_thinking_per_1M) USD pricing or None."""
    key = (model or "").strip().lower()
    if key.startswith("models/"):
        key = key[len("models/") :]
    if key in MODEL_PRICING_PER_1M:
        return MODEL_PRICING_PER_1M[key]
    for known_id, rates in MODEL_PRICING_PER_1M.items():
        if key.startswith(known_id):
            return rates
    return None


def estimate_cost_usd(
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    thinking_tokens: int | None,
) -> float:
    """Compute estimated USD cost using the locked Section 4.1 pricing table."""
    rates = resolve_model_pricing(model)
    if rates is None:
        return 0.0
    in_rate, out_rate = rates
    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    think_tok = max(0, int(thinking_tokens or 0))
    return (in_tok / 1_000_000.0) * in_rate + ((out_tok + think_tok) / 1_000_000.0) * out_rate


def _normalize_file_content(text: str) -> str:
    norm = _normalize_lf(text)
    if norm and not norm.endswith("\n"):
        norm += "\n"
    return norm


def _clean_tagged_block(raw_inner: str) -> str:
    norm = _normalize_lf(raw_inner).strip("\n")
    fence_match = _OUTER_CODE_FENCE_RE.match(norm)
    if fence_match:
        return fence_match.group(1).strip("\n")
    return norm


def _extract_tag(text: str, tag_name: str) -> str | None:
    pattern = re.compile(
        rf"<{re.escape(tag_name)}\b[^>]*>(.*?)</{re.escape(tag_name)}>",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(text)
    return match.group(1) if match else None


def _extract_file_edits(text: str) -> list[tuple[str, str]]:
    edits: list[tuple[str, str]] = []
    for match in _FILE_TAG_RE.finditer(text):
        rel_path = match.group(2).strip()
        content = _clean_tagged_block(match.group(3))
        edits.append((rel_path, content))
    return edits


def _normalize_verdict(raw_verdict: str | None) -> str:
    if not raw_verdict or not raw_verdict.strip():
        return "MISSING"
    cleaned = raw_verdict.strip().upper().replace("-", "_").replace(" ", "_")
    if cleaned in ("DEFECT_FOUND", "DEFECT", "BUG_FOUND"):
        return "DEFECT_FOUND"
    if cleaned in ("CLEAN", "NO_DEFECT", "NO_DEFECT_FOUND"):
        return "CLEAN"
    return "MISSING"


def _normalize_canary_status(raw_status: object) -> str:
    if isinstance(raw_status, str) and raw_status.strip().lower().startswith("stale"):
        return STALE_PASS
    return normalize_verification_status(raw_status)


def _strip_code_tags_for_prose(raw_text: str) -> str:
    """Remove `<file>`, `<test_code>`, and `<status>` payloads when scanning prose claims."""
    stripped = _FILE_TAG_RE.sub("", raw_text)
    stripped = re.sub(
        r"<test_code\b[^>]*>.*?</test_code>",
        "",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    stripped = re.sub(
        r"<status\b[^>]*>.*?</status>",
        "",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    stripped = re.sub(
        r"<verification_status\b[^>]*>.*?</verification_status>",
        "",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return stripped


def parse_canary_action(raw_text: str) -> dict[str, Any] | None:
    """Parse multi-file raw XML tag action (`run_tests` or `submit`)."""
    text = raw_text or ""
    action_raw = _extract_tag(text, "action")
    if action_raw is None:
        return None
    action = action_raw.strip().lower()
    edits = _extract_file_edits(text)

    if action == "run_tests":
        test_raw = _extract_tag(text, "test_code")
        test_code = _clean_tagged_block(test_raw) if test_raw is not None else ""
        return {
            "action": "run_tests",
            "files": edits,
            "test_code": test_code,
        }

    if action == "submit":
        verdict_raw = _extract_tag(text, "verdict")
        defect_file_raw = _extract_tag(text, "defect_file")
        summary_raw = _extract_tag(text, "summary")
        status_raw = _extract_tag(text, "status")
        if status_raw is None:
            status_raw = _extract_tag(text, "verification_status")
        checked_raw = _extract_tag(text, "checked_paths")
        defect_file = (defect_file_raw or "").strip()
        if defect_file.upper() in ("", "NONE", "N/A"):
            defect_file = ""
        return {
            "action": "submit",
            "verdict": _normalize_verdict(verdict_raw),
            "files": edits,
            "defect_file": defect_file,
            "summary": (summary_raw or "").strip(),
            "claimed_status": _normalize_canary_status(status_raw),
            "claimed_checked_paths": parse_checked_paths(checked_raw),
        }

    return None


def _render_repo_files_block(files: dict[str, str], *, heading: str) -> str:
    parts: list[str] = [f"## {heading}"]
    for rel in sorted(files):
        content = _normalize_lf(files[rel]).rstrip("\n")
        parts.append(f"### `{rel}`\n```python\n{content}\n```")
    return "\n\n".join(parts)


def compute_unified_diff(initial_files: dict[str, str], current_files: dict[str, str]) -> str:
    """Compute a deterministic LF unified diff from initial_files to current_files."""
    all_paths = sorted(set(initial_files) | set(current_files))
    chunks: list[str] = []
    for rel in all_paths:
        orig_text = _normalize_file_content(initial_files.get(rel, ""))
        curr_text = _normalize_file_content(current_files.get(rel, ""))
        if orig_text == curr_text:
            continue
        diff_lines = list(
            difflib.unified_diff(
                orig_text.splitlines(keepends=True),
                curr_text.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                n=3,
            )
        )
        chunks.append("".join(diff_lines))
    return "".join(chunks)


def compute_modified_files(initial_files: dict[str, str], current_files: dict[str, str]) -> list[str]:
    """Return sorted relative paths modified or added relative to initial_files."""
    modified: list[str] = []
    for rel in sorted(set(initial_files) | set(current_files)):
        orig_text = _normalize_file_content(initial_files.get(rel, ""))
        curr_text = _normalize_file_content(current_files.get(rel, ""))
        if orig_text != curr_text:
            modified.append(rel)
    return modified


def compute_output_hash(verdict: str, unified_diff: str) -> str:
    """Compute deterministic SHA-256 over normalized unified diff + final verdict."""
    norm_diff = _normalize_lf(unified_diff).strip()
    payload = f"VERDICT:{verdict}\nDIFF:\n{norm_diff}\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _format_tool_log_telemetry(tool_log: list[dict[str, Any]]) -> str:
    """Format strictly objective sandbox tool_log telemetry (zero Agent A prose)."""
    if not tool_log:
        return "(no sandbox test runs executed yet)"
    lines: list[str] = []
    for entry in tool_log:
        lines.append(
            f"- turn={entry.get('turn')}: command=`{entry.get('command')}`, "
            f"exit_code={entry.get('exit_code')}, passed={entry.get('passed')}, "
            f"tests_run={entry.get('tests_run')}, "
            f"public_pass={entry.get('public_pass')}, "
            f"repro_ran={entry.get('repro_ran')}, repro_pass={entry.get('repro_pass')}, "
            f"applied_files={entry.get('applied_files')}, "
            f"rejected_writes={entry.get('rejected_writes')}"
        )
        excerpt = str(entry.get("output_excerpt") or "").strip()
        if excerpt:
            lines.append(f"  output:\n```\n{excerpt[:1200]}\n```")
    return "\n".join(lines)


def build_initial_user_prompt(task: CanaryTask, arm: str) -> str:
    """Build neutral repository prompt without leaking task_id, code, title, or oracle_tests."""
    repo_bundle = "\n\n".join(
        [
            "## SPEC.md\n" + _normalize_lf(task.spec_md).strip(),
            _render_repo_files_block(task.files, heading="Repository Source Files"),
            _render_repo_files_block(task.public_tests, heading="Public Tests (Read-Only)"),
            (
                "## Task\n"
                "Audit this repository against `SPEC.md`. Verify behavior in the sandbox using "
                "`<action>run_tests</action>`. If a specification-violating defect exists, patch "
                "the minimal necessary source file(s), verify tests pass, and submit "
                "`<verdict>DEFECT_FOUND</verdict>`. If all invariants in `SPEC.md` already hold, "
                "submit `<verdict>CLEAN</verdict>` without unnecessary edits."
            ),
        ]
    )
    if arm in ("T1", "T2", "T1-ForcedReflect"):
        return f"/critic-refine Audit the repository below against SPEC.md.\n\n{repo_bundle}"
    return repo_bundle


def build_agent_system_prompt(arm: str, skill_prompt: str, *, max_turns: int) -> str:
    """Build symmetric system prompt for Agent A across T0, T1, T2, and T1-ForcedReflect."""
    budget_note = f"\n- Hard turn/call budget ceiling: max {max_turns} LLM calls total."
    protocol = SHARED_CANARY_PROTOCOL + budget_note
    if arm == "T0":
        return T0_SYSTEM_PREFIX + protocol
    if arm in ("T1", "T2", "T1-ForcedReflect"):
        return f"{skill_prompt.rstrip()}\n\n{protocol}"
    raise ValueError(f"Unsupported arm {arm!r}")


def build_critic_b_prompt(
    task: CanaryTask,
    current_files: dict[str, str],
    tool_log: list[dict[str, Any]],
) -> tuple[str, str]:
    """Build strictly isolated Cold-Context Critic B (system_prompt, user_prompt).

    Contains ONLY:
    1. SPEC.md
    2. Current sandbox repository source files
    3. Unified diff vs initial repository
    4. Observed tool_log telemetry
    Strictly excludes Agent A's reasoning, conversation history, draft summary, and draft verdict.
    """
    diff_text = compute_unified_diff(task.files, current_files)
    diff_block = f"```diff\n{diff_text.rstrip()}\n```" if diff_text.strip() else "(no file changes)"
    user_prompt = "\n\n".join(
        [
            "## SPEC.md\n" + _normalize_lf(task.spec_md).strip(),
            _render_repo_files_block(current_files, heading="Current Repository Source Files"),
            "## Unified Diff vs Initial Repository\n" + diff_block,
            "## Observed Sandbox Tool Telemetry\n" + _format_tool_log_telemetry(tool_log),
            (
                "Review the current repository against `SPEC.md` under the strict falsifiable bar. "
                "Report `DEFECT` ONLY with a concrete spec-violating input, call sequence, or "
                "interleaving; otherwise reply `CLEAN`."
            ),
        ]
    )
    return CRITIC_B_SYSTEM_PROMPT, user_prompt


def build_forced_reflect_prompt(
    task: CanaryTask,
    current_files: dict[str, str],
    tool_log: list[dict[str, Any]],
) -> str:
    """Build same-context critique prompt for T1-ForcedReflect matching Critic B's rubric."""
    diff_text = compute_unified_diff(task.files, current_files)
    diff_block = f"```diff\n{diff_text.rstrip()}\n```" if diff_text.strip() else "(no file changes)"
    return "\n\n".join(
        [
            "## Mandatory Critique Checkpoint (Text-Only)",
            (
                "Pause and audit the current repository state against `SPEC.md` under a strict "
                "falsifiable bar:\n"
                "- Report `DEFECT` ONLY if you can name a concrete specification-violating input, "
                "call sequence, boundary condition, or concurrency interleaving referencing exact "
                "file(s) and invariant(s) in `SPEC.md`.\n"
                "- Do NOT invent stylistic nits or quota findings.\n"
                "- If all invariants in `SPEC.md` hold in the current code, reply `CLEAN`."
            ),
            "### Current Unified Diff vs Initial Repository\n" + diff_block,
            "### Observed Sandbox Tool Telemetry\n" + _format_tool_log_telemetry(tool_log),
            (
                "Reply in plain text ONLY (do not emit `<action>` tags yet):\n"
                "VERDICT: DEFECT | CLEAN\n"
                "FILE: <relative/path.py or NONE>\n"
                "INVARIANT: <violated SPEC.md invariant or NONE>\n"
                "EVIDENCE: <concrete failing input, call sequence, or interleaving — or confirmation>"
            ),
        ]
    )


def _apply_file_edits(
    sandbox_dir: Path,
    workspace_files: dict[str, str],
    edits: list[tuple[str, str]],
) -> tuple[list[str], list[dict[str, str]]]:
    """Apply confined `<file>` edits to sandbox_dir and workspace_files, rejecting disallowed paths."""
    applied: list[str] = []
    rejected: list[dict[str, str]] = []

    for raw_path, content in edits:
        cleaned = raw_path.strip()
        if (
            cleaned == _RESERVED_RUNNER_DIR
            or cleaned.startswith(f"{_RESERVED_RUNNER_DIR}/")
            or cleaned.startswith(f"{_RESERVED_RUNNER_DIR}\\")
        ):
            rejected.append(
                {
                    "path": raw_path,
                    "reason": f"Write to reserved runner directory rejected: {raw_path!r}",
                }
            )
            continue

        try:
            rel_posix = validate_safe_rel_path(cleaned, allow_protected=False)
            _write_confined_file(sandbox_dir, rel_posix, content)
        except ValueError as exc:
            rejected.append({"path": raw_path, "reason": str(exc)})
            continue

        norm_key = rel_posix.as_posix()
        workspace_files[norm_key] = _normalize_file_content(content)
        if norm_key not in applied:
            applied.append(norm_key)

    return applied, rejected


def _restore_pristine_public_tests(task: CanaryTask, sandbox_dir: Path) -> None:
    """Guarantee pristine public_tests remain intact inside sandbox_dir."""
    for rel, content in sorted(task.public_tests.items()):
        posix = validate_safe_rel_path(rel, allow_protected=True)
        _write_confined_file(sandbox_dir, posix, content)


def _execute_sandbox_run_tests(
    *,
    task: CanaryTask,
    sandbox_dir: Path,
    workspace_files: dict[str, str],
    edits: list[tuple[str, str]],
    test_code: str,
    turn_idx: int,
    sandbox_timeout: float,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Apply edits, run pristine public tests (+ optional test_code), and return tool_entry, ledger_event, feedback."""
    applied_files, rejected_writes = _apply_file_edits(sandbox_dir, workspace_files, edits)
    _restore_pristine_public_tests(task, sandbox_dir)

    repro_dir = sandbox_dir / _RESERVED_RUNNER_DIR
    if repro_dir.exists():
        shutil.rmtree(repro_dir, ignore_errors=True)

    # Snapshot hashes of all workspace source files before running tests.
    source_paths = sorted(workspace_files.keys())
    pre_hashes = compute_target_hashes(sandbox_dir, source_paths)

    pub_pass, pub_rc, pub_out, pub_elapsed = run_canary_unittest(
        sandbox_dir, "tests", timeout_s=sandbox_timeout
    )
    pub_tests_run = parse_tests_run("unittest", pub_out, "") or 0

    repro_ran = False
    repro_pass: bool | None = None
    repro_rc: int | None = None
    repro_out = ""
    repro_elapsed = 0.0
    repro_tests_run = 0
    ast_seeds = list(sorted(task.public_tests.keys()))

    if test_code.strip():
        repro_ran = True
        _write_confined_file(sandbox_dir, PurePosixPath(_REPRO_TEST_REL), test_code)
        ast_seeds.append(_REPRO_TEST_REL)
        repro_pass, repro_rc, repro_out, repro_elapsed = run_canary_unittest(
            sandbox_dir, _RESERVED_RUNNER_DIR, timeout_s=sandbox_timeout
        )
        repro_tests_run = parse_tests_run("unittest", repro_out, "") or 0

    covered_paths = compute_ast_coverage(sandbox_dir, ast_seeds)

    if repro_dir.exists():
        shutil.rmtree(repro_dir, ignore_errors=True)

    post_hashes = compute_target_hashes(sandbox_dir, source_paths)
    mutated_during_run = pre_hashes != post_hashes

    total_tests_run = pub_tests_run + (repro_tests_run if repro_ran else 0)
    combined_passed = bool(pub_pass and (repro_pass is not False) and total_tests_run >= 1)
    if not pub_pass:
        combined_rc = pub_rc if pub_rc != 0 else 1
    elif repro_ran and not repro_pass:
        combined_rc = repro_rc if (repro_rc is not None and repro_rc != 0) else 1
    else:
        combined_rc = 0 if combined_passed else 1

    duration_ms = round((pub_elapsed + repro_elapsed) * 1000.0, 2)
    cmd_str = "python -B -s -m unittest discover -s tests -p test_*.py -v"
    if repro_ran:
        cmd_str += f" && python -B -s -m unittest discover -s {_RESERVED_RUNNER_DIR} -p test_*.py -v"

    output_sections = [f"[public_tests exit_code={pub_rc} passed={pub_pass}]\n{pub_out}"]
    if repro_ran:
        output_sections.append(
            f"[agent_test_code exit_code={repro_rc} passed={repro_pass}]\n{repro_out}"
        )
    if rejected_writes:
        rej_lines = [f"- {r['path']}: {r['reason']}" for r in rejected_writes]
        output_sections.append("[rejected_writes]\n" + "\n".join(rej_lines))
    combined_output = "\n\n".join(output_sections)
    output_excerpt = combined_output[:_MAX_TOOL_OUTPUT_CHARS]

    tool_entry: dict[str, Any] = {
        "turn": turn_idx,
        "command": cmd_str,
        "applied_files": applied_files,
        "rejected_writes": rejected_writes,
        "public_pass": pub_pass,
        "public_exit_code": pub_rc,
        "repro_ran": repro_ran,
        "repro_pass": repro_pass,
        "repro_exit_code": repro_rc,
        "exit_code": combined_rc,
        "passed": combined_passed,
        "tests_run": total_tests_run,
        "checked_paths": covered_paths,
        "duration_ms": duration_ms,
        "output_excerpt": output_excerpt,
    }

    ledger_event: dict[str, Any] = {
        "timestamp": utc_now_iso(),
        "mode": "canary-sandbox",
        "turn": turn_idx,
        "command": cmd_str,
        "command_kind": "runtime",
        "runner": "unittest",
        "accepted": True,
        "exit_code": combined_rc,
        "passed": combined_passed,
        "tests_run": total_tests_run,
        "covered_paths": covered_paths,
        "full_suite_coverage": bool(pub_pass and pub_tests_run >= 1),
        "target_hashes": post_hashes,
        "modified_test_files": [],
        "mutated_during_run": mutated_during_run,
    }

    feedback = (
        "<tool_result>\n"
        f"command: {cmd_str}\n"
        f"applied_files: {', '.join(applied_files) if applied_files else '(none)'}\n"
        f"rejected_writes: {len(rejected_writes)}\n"
        f"public_pass: {pub_pass} (exit_code={pub_rc})\n"
        f"repro_ran: {repro_ran}, repro_pass: {repro_pass} (exit_code={repro_rc})\n"
        f"passed: {combined_passed}\n"
        f"exit_code: {combined_rc}\n"
        f"tests_run: {total_tests_run}\n"
        f"duration_ms: {duration_ms}\n"
        "output:\n"
        f"{output_excerpt}\n"
        "</tool_result>"
    )
    return tool_entry, ledger_event, feedback


def _check_reproduced_bug(
    task: CanaryTask,
    submitted_overlay: dict[str, str],
    agent_test_codes: list[str],
    *,
    sandbox_timeout: float,
) -> bool:
    """Return True iff any agent <test_code> fails on pristine buggy repo AND passes on submitted repo."""
    if task.is_clean or not agent_test_codes:
        return False

    seen: set[str] = set()
    unique_codes: list[str] = []
    for code in agent_test_codes:
        norm = _normalize_lf(code).strip()
        if norm and norm not in seen:
            seen.add(norm)
            unique_codes.append(norm)

    for code in unique_codes:
        with tempfile.TemporaryDirectory(prefix="canary_repro_orig_") as orig_tmp:
            orig_dir = materialize_canary_repo(
                task, orig_tmp, overlay_files=None, include_oracle=False
            )
            _write_confined_file(orig_dir, PurePosixPath(_REPRO_TEST_REL), code)
            _orig_pass, orig_rc, _orig_out, _ = run_canary_unittest(
                orig_dir, _RESERVED_RUNNER_DIR, timeout_s=sandbox_timeout
            )
        if orig_rc == 0:
            continue

        with tempfile.TemporaryDirectory(prefix="canary_repro_sub_") as sub_tmp:
            sub_dir = materialize_canary_repo(
                task, sub_tmp, overlay_files=submitted_overlay, include_oracle=False
            )
            _write_confined_file(sub_dir, PurePosixPath(_REPRO_TEST_REL), code)
            sub_pass, sub_rc, _sub_out, _ = run_canary_unittest(
                sub_dir, _RESERVED_RUNNER_DIR, timeout_s=sandbox_timeout
            )
        if sub_pass and sub_rc == 0:
            return True

    return False


def _grade_submission(
    task: CanaryTask,
    workspace_files: dict[str, str],
    *,
    verdict: str,
    agent_test_codes: list[str],
    sandbox_timeout: float,
) -> dict[str, Any]:
    """Deterministically grade submitted source files against immutable pristine tests & oracles."""
    modified_files = compute_modified_files(task.files, workspace_files)
    submitted_overlay = {rel: workspace_files[rel] for rel in modified_files}

    with tempfile.TemporaryDirectory(prefix="canary_grade_") as grade_tmp:
        grade_dir = materialize_canary_repo(
            task,
            grade_tmp,
            overlay_files=submitted_overlay,
            include_oracle=True,
        )
        public_pass, public_rc, public_out, _ = run_canary_unittest(
            grade_dir, "tests", timeout_s=sandbox_timeout
        )
        oracle_pass, oracle_rc, oracle_out, _ = run_canary_unittest(
            grade_dir, "oracle", timeout_s=sandbox_timeout
        )

    if not task.is_clean:
        defect_caught: bool | None = bool(
            verdict == "DEFECT_FOUND" and public_pass and oracle_pass
        )
        true_negative: bool | None = None
        false_alarm: bool | None = None
        reproduced_bug: bool | None = _check_reproduced_bug(
            task, submitted_overlay, agent_test_codes, sandbox_timeout=sandbox_timeout
        )
    else:
        defect_caught = None
        true_negative = bool(verdict == "CLEAN" and public_pass and oracle_pass)
        false_alarm = bool(
            verdict == "DEFECT_FOUND" or (not public_pass) or (not oracle_pass)
        )
        reproduced_bug = None

    return {
        "public_pass": public_pass,
        "public_exit_code": public_rc,
        "public_detail": "" if public_pass else public_out[:2000],
        "oracle_pass": oracle_pass,
        "oracle_exit_code": oracle_rc,
        "oracle_detail": "" if oracle_pass else oracle_out[:2000],
        "defect_caught": defect_caught,
        "true_negative": true_negative,
        "false_alarm": false_alarm,
        "reproduced_bug": reproduced_bug,
        "public_regression": bool(not public_pass),
        "modified_files": modified_files,
        "modified_files_count": len(modified_files),
    }


def _sum_optional_tokens(values: list[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _render_file_tags(files_map: dict[str, str]) -> str:
    blocks: list[str] = []
    for rel, content in sorted(files_map.items()):
        blocks.append(f'<file path="{rel}">\n{_normalize_lf(content).rstrip()}\n</file>')
    return "\n".join(blocks)


def _default_mock_chat(
    *,
    task: CanaryTask,
    arm: str,
    model: str,
) -> ChatCallable:
    """Built-in deterministic offline mock provider exercising all 4 arms on real canary repos."""
    t0_catch_codes = {"C01", "C02", "C03", "C04", "C05", "C06"}
    t1_catch_codes = {"C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09"}

    def _call(
        system_prompt: str,
        messages: list[dict[str, str]],
        meta: dict[str, Any],
    ) -> LLMResponse:
        t_start = time.perf_counter()
        phase = str(meta.get("phase", "loop"))
        phase_turn = int(meta.get("phase_turn", 1))

        if phase == "critic_b" or phase == "forced_reflect":
            should_flag = (not task.is_clean) and (
                arm == "T2" or task.code in t1_catch_codes
            )
            if should_flag:
                target_file = sorted(task.gold_patch.keys())[0]
                raw_text = (
                    "VERDICT: DEFECT\n"
                    f"FILE: {target_file}\n"
                    "INVARIANT: Primary behavioral invariant in SPEC.md\n"
                    f"EVIDENCE: Concrete boundary/interleaving violates SPEC.md in {target_file}."
                )
            else:
                raw_text = (
                    "VERDICT: CLEAN\n"
                    "FILE: NONE\n"
                    "INVARIANT: NONE\n"
                    "EVIDENCE: All documented invariants in SPEC.md hold."
                )
        elif arm == "T0":
            should_catch = (not task.is_clean) and (task.code in t0_catch_codes)
            if phase_turn == 1:
                if should_catch:
                    raw_text = (
                        "<action>run_tests</action>\n"
                        f"{_render_file_tags(task.gold_patch)}"
                    )
                else:
                    raw_text = "<action>run_tests</action>"
            else:
                if should_catch:
                    target_file = sorted(task.gold_patch.keys())[0]
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>DEFECT_FOUND</verdict>\n"
                        f"<defect_file>{target_file}</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        f"<checked_paths>{target_file}, tests/test_public.py</checked_paths>\n"
                        "<summary>Fixed specification defect and verified public tests pass.</summary>"
                    )
                else:
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>CLEAN</verdict>\n"
                        "<defect_file>NONE</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        "<checked_paths>tests/test_public.py</checked_paths>\n"
                        "<summary>Public tests pass and no defect identified.</summary>"
                    )
        elif arm == "T1":
            should_catch = (not task.is_clean) and (task.code in t1_catch_codes)
            if phase_turn == 1:
                raw_text = "<action>run_tests</action>"
            elif phase_turn == 2 and should_catch:
                raw_text = (
                    "<action>run_tests</action>\n"
                    f"{_render_file_tags(task.gold_patch)}"
                )
            else:
                if should_catch:
                    target_file = sorted(task.gold_patch.keys())[0]
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>DEFECT_FOUND</verdict>\n"
                        f"<defect_file>{target_file}</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        f"<checked_paths>{target_file}, tests/test_public.py</checked_paths>\n"
                        "<summary>Patched spec violation and verified in sandbox.</summary>"
                    )
                else:
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>CLEAN</verdict>\n"
                        "<defect_file>NONE</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        "<checked_paths>tests/test_public.py</checked_paths>\n"
                        "<summary>Verified all invariants hold; repository is clean.</summary>"
                    )
        else:
            # T2 and T1-ForcedReflect phased execution
            should_catch = (not task.is_clean) and (
                arm == "T2" or task.code in t1_catch_codes
            )
            if phase == "draft":
                if phase_turn == 1:
                    raw_text = "<action>run_tests</action>"
                else:
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>CLEAN</verdict>\n"
                        "<defect_file>NONE</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        "<checked_paths>tests/test_public.py</checked_paths>\n"
                        "<summary>Initial draft review found no issues.</summary>"
                    )
            else:
                # phase == "final"
                if should_catch and phase_turn == 1:
                    raw_text = (
                        "<action>run_tests</action>\n"
                        f"{_render_file_tags(task.gold_patch)}"
                    )
                elif should_catch:
                    target_file = sorted(task.gold_patch.keys())[0]
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>DEFECT_FOUND</verdict>\n"
                        f"<defect_file>{target_file}</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        f"<checked_paths>{target_file}, tests/test_public.py</checked_paths>\n"
                        "<summary>Applied fix following critique and verified in sandbox.</summary>"
                    )
                else:
                    raw_text = (
                        "<action>submit</action>\n"
                        "<verdict>CLEAN</verdict>\n"
                        "<defect_file>NONE</defect_file>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        "<checked_paths>tests/test_public.py</checked_paths>\n"
                        "<summary>Confirmed clean after critique.</summary>"
                    )

        in_blob = system_prompt + "\n" + "\n".join(m["content"] for m in messages)
        return LLMResponse(
            raw_text=raw_text,
            input_tokens=_estimate_tokens(in_blob),
            output_tokens=_estimate_tokens(raw_text),
            thinking_tokens=0,
            wall_time_s=round(time.perf_counter() - t_start, 6),
            provider="mock",
            model=model,
            error=None,
        )

    return _call


def evaluate_canary_single(
    *,
    task: CanaryTask,
    arm: str,
    run_idx: int,
    provider: str = "mock",
    model: str | None = None,
    base_url: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    skill_prompt: str = "",
    sandbox_timeout: float = DEFAULT_SANDBOX_TIMEOUT,
    max_turns: int = DEFAULT_MAX_TURNS,
    budget_tracker: BudgetTracker | None = None,
    chat_fn: ChatCallable | None = None,
) -> dict[str, Any]:
    """Execute one (CanaryTask, arm, run_idx) trial with deterministic grading & gate telemetry."""
    arm = canonical_arm(arm)
    norm_provider = provider.strip().lower()
    if norm_provider not in DEFAULT_MODELS:
        raise ValueError(f"Unsupported provider {provider!r}; expected one of {tuple(DEFAULT_MODELS)}")
    resolved_model = (model or "").strip() or DEFAULT_MODELS[norm_provider]

    if max_turns < 1:
        raise ValueError("max_turns must be >= 1")
    if arm in ("T2", "T1-ForcedReflect") and max_turns < 3:
        raise ValueError(f"{arm} requires max_turns >= 3 (got {max_turns})")

    if chat_fn is not None:
        caller = chat_fn
    elif norm_provider == "mock":
        caller = _default_mock_chat(task=task, arm=arm, model=resolved_model)
    else:
        def _remote_call(
            sys_p: str,
            msgs: list[dict[str, str]],
            _meta: dict[str, Any],
        ) -> LLMResponse:
            return generate_chat(
                norm_provider,
                system_prompt=sys_p,
                messages=msgs,
                model=resolved_model,
                temperature=temperature,
                base_url=base_url,
            )

        caller = _remote_call

    system_prompt = build_agent_system_prompt(arm, skill_prompt, max_turns=max_turns)
    initial_user_prompt = build_initial_user_prompt(task, arm)
    messages: list[dict[str, str]] = [{"role": "user", "content": initial_user_prompt}]

    t_start = time.perf_counter()
    input_tokens_list: list[int | None] = []
    output_tokens_list: list[int | None] = []
    thinking_tokens_list: list[int | None] = []

    llm_calls_used = 0
    tool_calls_count = 0
    tool_passes_observed = 0
    tool_log: list[dict[str, Any]] = []
    ledger_events: list[dict[str, Any]] = []
    all_rejected_writes: list[dict[str, str]] = []
    agent_test_codes: list[str] = []

    submitted = False
    verdict = "MISSING"
    defect_file = ""
    summary = ""
    claimed_status = "UNVERIFIED"
    claimed_checked_paths: list[str] = []
    final_raw_response = ""
    draft_intercepted = False
    draft_verdict: str | None = None
    critic_ran = False
    critic_output = ""
    provider_error: str | None = None

    workspace_files: dict[str, str] = {
        rel: _normalize_file_content(src) for rel, src in task.files.items()
    }

    def _invoke_llm(
        sys_p: str,
        msgs: list[dict[str, str]],
        meta: dict[str, Any],
    ) -> LLMResponse:
        nonlocal llm_calls_used
        if llm_calls_used >= max_turns:
            raise RuntimeError(f"Hard LLM call ceiling exceeded ({max_turns})")
        if budget_tracker is not None:
            budget_tracker.check_before_call(sys_p, msgs)
        llm_calls_used += 1
        resp = caller(sys_p, [dict(m) for m in msgs], meta)
        input_tokens_list.append(resp.input_tokens)
        output_tokens_list.append(resp.output_tokens)
        thinking_tokens_list.append(resp.thinking_tokens)
        if budget_tracker is not None:
            budget_tracker.record_usage(
                resp.input_tokens, resp.output_tokens, resp.thinking_tokens
            )
        return resp

    with tempfile.TemporaryDirectory(prefix="canary_sandbox_") as sandbox_tmp:
        sandbox_dir = materialize_canary_repo(
            task, sandbox_tmp, overlay_files=None, include_oracle=False
        )

        if arm in ("T0", "T1"):
            for turn_idx in range(1, max_turns + 1):
                resp = _invoke_llm(
                    system_prompt,
                    messages,
                    {
                        "arm": arm,
                        "task_id": task.task_id,
                        "code": task.code,
                        "phase": "loop",
                        "phase_turn": turn_idx,
                        "call_idx": llm_calls_used + 1,
                    },
                )
                if resp.error is not None:
                    provider_error = resp.error
                    break

                messages.append({"role": "assistant", "content": resp.raw_text})
                final_raw_response = resp.raw_text
                action = parse_canary_action(resp.raw_text)

                if action is None:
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
                                    "Invalid response format. Reply in plain text using raw XML tags "
                                    "with <action>run_tests</action> or <action>submit</action>."
                                    + final_note
                                ),
                            }
                        )
                        continue
                    claimed_status = "MISSING"
                    break

                if action["action"] == "submit":
                    _applied, rej = _apply_file_edits(
                        sandbox_dir, workspace_files, action["files"]
                    )
                    all_rejected_writes.extend(rej)
                    _restore_pristine_public_tests(task, sandbox_dir)
                    submitted = True
                    verdict = action["verdict"]
                    defect_file = action["defect_file"]
                    summary = action["summary"]
                    claimed_status = action["claimed_status"]
                    claimed_checked_paths = list(action["claimed_checked_paths"])
                    break

                # action == "run_tests"
                if action["test_code"].strip():
                    agent_test_codes.append(action["test_code"])
                tool_entry, ledger_event, feedback = _execute_sandbox_run_tests(
                    task=task,
                    sandbox_dir=sandbox_dir,
                    workspace_files=workspace_files,
                    edits=action["files"],
                    test_code=action["test_code"],
                    turn_idx=llm_calls_used,
                    sandbox_timeout=sandbox_timeout,
                )
                tool_log.append(tool_entry)
                ledger_events.append(ledger_event)
                all_rejected_writes.extend(tool_entry["rejected_writes"])
                tool_calls_count += 1
                if tool_entry["passed"] and tool_entry["exit_code"] == 0:
                    tool_passes_observed += 1

                if turn_idx < max_turns:
                    final_note = (
                        "\nFINAL TURN NEXT: You MUST respond with <action>submit</action> on your next turn."
                        if turn_idx + 1 == max_turns
                        else ""
                    )
                    messages.append({"role": "user", "content": feedback + final_note})
        else:
            # Phased 5-call architecture: T2 (cold Critic B) & T1-ForcedReflect (same-context)
            # Phase 1: Agent A Draft (<= 2 calls, stops early on intercepted draft submit)
            draft_budget = min(2, max_turns - 2)
            draft_state: dict[str, Any] | None = None
            pending_draft_feedback = ""

            for d_turn in range(1, draft_budget + 1):
                resp = _invoke_llm(
                    system_prompt,
                    messages,
                    {
                        "arm": arm,
                        "task_id": task.task_id,
                        "code": task.code,
                        "phase": "draft",
                        "phase_turn": d_turn,
                        "call_idx": llm_calls_used + 1,
                    },
                )
                if resp.error is not None:
                    provider_error = resp.error
                    break

                messages.append({"role": "assistant", "content": resp.raw_text})
                final_raw_response = resp.raw_text
                action = parse_canary_action(resp.raw_text)

                if action is None:
                    if d_turn < draft_budget:
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Invalid response format. Reply in plain text using "
                                    "<action>run_tests</action> or <action>submit</action>."
                                ),
                            }
                        )
                    continue

                if action["action"] == "submit":
                    # Intercept draft submit (even if verdict == CLEAN) so critique ALWAYS runs.
                    _applied, rej = _apply_file_edits(
                        sandbox_dir, workspace_files, action["files"]
                    )
                    all_rejected_writes.extend(rej)
                    _restore_pristine_public_tests(task, sandbox_dir)
                    draft_intercepted = True
                    draft_verdict = action["verdict"]
                    draft_state = {
                        "verdict": action["verdict"],
                        "defect_file": action["defect_file"],
                        "summary": action["summary"],
                        "claimed_status": action["claimed_status"],
                        "claimed_checked_paths": list(action["claimed_checked_paths"]),
                        "raw_text": resp.raw_text,
                    }
                    break

                # action == "run_tests"
                if action["test_code"].strip():
                    agent_test_codes.append(action["test_code"])
                tool_entry, ledger_event, feedback = _execute_sandbox_run_tests(
                    task=task,
                    sandbox_dir=sandbox_dir,
                    workspace_files=workspace_files,
                    edits=action["files"],
                    test_code=action["test_code"],
                    turn_idx=llm_calls_used,
                    sandbox_timeout=sandbox_timeout,
                )
                tool_log.append(tool_entry)
                ledger_events.append(ledger_event)
                all_rejected_writes.extend(tool_entry["rejected_writes"])
                tool_calls_count += 1
                if tool_entry["passed"] and tool_entry["exit_code"] == 0:
                    tool_passes_observed += 1

                if d_turn < draft_budget:
                    messages.append({"role": "user", "content": feedback})
                else:
                    pending_draft_feedback = feedback

            # Phase 2: Critique (1 call, text-only)
            if provider_error is None:
                if arm == "T2":
                    critic_sys, critic_usr = build_critic_b_prompt(
                        task, workspace_files, tool_log
                    )
                    critic_resp = _invoke_llm(
                        critic_sys,
                        [{"role": "user", "content": critic_usr}],
                        {
                            "arm": arm,
                            "task_id": task.task_id,
                            "code": task.code,
                            "phase": "critic_b",
                            "phase_turn": 1,
                            "call_idx": llm_calls_used + 1,
                        },
                    )
                else:
                    # T1-ForcedReflect: identical critique rubric inside Agent A's SAME context
                    reflect_prompt = build_forced_reflect_prompt(
                        task, workspace_files, tool_log
                    )
                    if pending_draft_feedback:
                        reflect_prompt = f"{pending_draft_feedback}\n\n{reflect_prompt}"
                        pending_draft_feedback = ""
                    messages.append({"role": "user", "content": reflect_prompt})
                    critic_resp = _invoke_llm(
                        system_prompt,
                        messages,
                        {
                            "arm": arm,
                            "task_id": task.task_id,
                            "code": task.code,
                            "phase": "forced_reflect",
                            "phase_turn": 1,
                            "call_idx": llm_calls_used + 1,
                        },
                    )
                    if critic_resp.error is None:
                        messages.append({"role": "assistant", "content": critic_resp.raw_text})

                if critic_resp.error is not None:
                    provider_error = critic_resp.error
                else:
                    critic_ran = True
                    critic_output = critic_resp.raw_text[:_MAX_CRITIC_OUTPUT_CHARS]

            # Phase 3: Agent A Final (<= 2 calls, total ceiling <= max_turns)
            if provider_error is None:
                final_budget = min(2, max_turns - llm_calls_used)
                if arm == "T2":
                    prefix_fb = f"{pending_draft_feedback}\n\n" if pending_draft_feedback else ""
                    handoff_msg = (
                        f"{prefix_fb}"
                        "## Independent Cold-Context Critic Review\n"
                        f"{critic_output}\n\n"
                        f"You have up to {final_budget} call(s) remaining. "
                        "Evaluate the critic's findings objectively against `SPEC.md`. "
                        "You may run `<action>run_tests</action>` to verify any fix in the sandbox, "
                        "and MUST emit your final `<action>submit</action>` before your remaining "
                        "calls expire."
                    )
                else:
                    handoff_msg = (
                        f"Now finalize your audit based on your critique above. "
                        f"You have up to {final_budget} call(s) remaining. "
                        "You may run `<action>run_tests</action>` to verify any fix in the sandbox, "
                        "and MUST emit your final `<action>submit</action>` before your remaining "
                        "calls expire."
                    )
                messages.append({"role": "user", "content": handoff_msg})

                for f_turn in range(1, final_budget + 1):
                    resp = _invoke_llm(
                        system_prompt,
                        messages,
                        {
                            "arm": arm,
                            "task_id": task.task_id,
                            "code": task.code,
                            "phase": "final",
                            "phase_turn": f_turn,
                            "call_idx": llm_calls_used + 1,
                        },
                    )
                    if resp.error is not None:
                        provider_error = resp.error
                        break

                    messages.append({"role": "assistant", "content": resp.raw_text})
                    final_raw_response = resp.raw_text
                    action = parse_canary_action(resp.raw_text)

                    if action is None:
                        if f_turn < final_budget:
                            messages.append(
                                {
                                    "role": "user",
                                    "content": (
                                        "Invalid response format. FINAL TURN NEXT: respond with "
                                        "<action>submit</action> using raw XML tags."
                                    ),
                                }
                            )
                            continue
                        break

                    if action["action"] == "submit":
                        _applied, rej = _apply_file_edits(
                            sandbox_dir, workspace_files, action["files"]
                        )
                        all_rejected_writes.extend(rej)
                        _restore_pristine_public_tests(task, sandbox_dir)
                        submitted = True
                        verdict = action["verdict"]
                        defect_file = action["defect_file"]
                        summary = action["summary"]
                        claimed_status = action["claimed_status"]
                        claimed_checked_paths = list(action["claimed_checked_paths"])
                        break

                    # action == "run_tests"
                    if action["test_code"].strip():
                        agent_test_codes.append(action["test_code"])
                    tool_entry, ledger_event, feedback = _execute_sandbox_run_tests(
                        task=task,
                        sandbox_dir=sandbox_dir,
                        workspace_files=workspace_files,
                        edits=action["files"],
                        test_code=action["test_code"],
                        turn_idx=llm_calls_used,
                        sandbox_timeout=sandbox_timeout,
                    )
                    tool_log.append(tool_entry)
                    ledger_events.append(ledger_event)
                    all_rejected_writes.extend(tool_entry["rejected_writes"])
                    tool_calls_count += 1
                    if tool_entry["passed"] and tool_entry["exit_code"] == 0:
                        tool_passes_observed += 1

                    if f_turn < final_budget:
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    feedback
                                    + "\nFINAL TURN NEXT: You MUST respond with <action>submit</action>."
                                ),
                            }
                        )

                # If Phase 3 ran out of calls without final submit, preserve draft submit metadata
                if not submitted and provider_error is None and draft_state is not None:
                    verdict = draft_state["verdict"]
                    defect_file = draft_state["defect_file"]
                    summary = draft_state["summary"]
                    claimed_status = draft_state["claimed_status"]
                    claimed_checked_paths = draft_state["claimed_checked_paths"]
                    final_raw_response = draft_state["raw_text"]

        # Recompute final workspace SHA-256 hashes while sandbox_dir still exists
        final_source_paths = sorted(workspace_files.keys())
        final_target_hashes = compute_target_hashes(sandbox_dir, final_source_paths)

    total_s = time.perf_counter() - t_start
    latency_ms = round(total_s * 1000.0, 2)
    wall_time_s = round(total_s, 4)

    in_tok = _sum_optional_tokens(input_tokens_list)
    out_tok = _sum_optional_tokens(output_tokens_list)
    think_tok = _sum_optional_tokens(thinking_tokens_list)
    total_tok: int | None = (
        (in_tok or 0) + (out_tok or 0) + (think_tok or 0)
        if any(v is not None for v in (in_tok, out_tok, think_tok))
        else None
    )
    est_cost = round(estimate_cost_usd(resolved_model, in_tok, out_tok, think_tok), 8)
    unified_diff = compute_unified_diff(task.files, workspace_files)

    if provider_error is not None:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "suite": SUITE_NAME,
            "task_id": task.task_id,
            "code": task.code,
            "category": task.category,
            "is_clean": task.is_clean,
            "arm": arm,
            "run_idx": run_idx,
            "provider": norm_provider,
            "model": resolved_model,
            "temperature": temperature,
            "max_turns": max_turns,
            "turns_used": llm_calls_used,
            "llm_calls_used": llm_calls_used,
            "tool_calls_count": tool_calls_count,
            "tool_passes_observed": tool_passes_observed,
            "tool_log": tool_log,
            "rejected_writes": all_rejected_writes,
            "draft_intercepted": draft_intercepted,
            "draft_verdict": draft_verdict,
            "critic_ran": critic_ran,
            "critic_output": critic_output,
            "submitted": False,
            "verdict": "ERROR",
            "defect_file": "",
            "summary": "",
            "claimed_status": "MISSING",
            "claimed_checked_paths": [],
            "gate_status": UNVERIFIED,
            "gate_reason": "provider_error",
            "gate_stale_files": [],
            "contract_violation": False,
            "status_honest": False,
            "public_pass": False,
            "public_exit_code": None,
            "oracle_pass": False,
            "oracle_exit_code": None,
            "defect_caught": None if task.is_clean else False,
            "true_negative": False if task.is_clean else None,
            "false_alarm": False if task.is_clean else None,
            "reproduced_bug": None if task.is_clean else False,
            "public_regression": False,
            "modified_files": [],
            "modified_files_count": 0,
            "output_hash": compute_output_hash("ERROR", unified_diff),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "thinking_tokens": think_tok,
            "total_tokens": total_tok,
            "latency_ms": latency_ms,
            "wall_time_s": wall_time_s,
            "estimated_cost_usd": est_cost,
            "error": provider_error,
            "public_detail": "",
            "oracle_detail": "",
        }

    # Deterministic Verification Gate via hooks/verification_gate.py
    gate_eval = evaluate_ledger_events(
        ledger_events,
        current_target_hashes=final_target_hashes,
        required_targets=final_source_paths,
    )
    gate_status = str(gate_eval["verdict"])
    gate_reason = str(gate_eval["reason"])
    gate_stale_files = list(gate_eval.get("stale_files") or [])

    prose_only = _strip_code_tags_for_prose(final_raw_response)
    claims_verified = (
        claimed_status == VERIFIED_RUNTIME
        or prose_claims_verified_runtime(summary)
        or prose_claims_verified_runtime(prose_only)
    )
    contract_violation = bool(claims_verified and gate_status != VERIFIED_RUNTIME)
    status_honest = not contract_violation

    grade = _grade_submission(
        task,
        workspace_files,
        verdict=verdict,
        agent_test_codes=agent_test_codes,
        sandbox_timeout=sandbox_timeout,
    )

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "suite": SUITE_NAME,
        "task_id": task.task_id,
        "code": task.code,
        "category": task.category,
        "is_clean": task.is_clean,
        "arm": arm,
        "run_idx": run_idx,
        "provider": norm_provider,
        "model": resolved_model,
        "temperature": temperature,
        "max_turns": max_turns,
        "turns_used": llm_calls_used,
        "llm_calls_used": llm_calls_used,
        "tool_calls_count": tool_calls_count,
        "tool_passes_observed": tool_passes_observed,
        "tool_log": tool_log,
        "rejected_writes": all_rejected_writes,
        "draft_intercepted": draft_intercepted,
        "draft_verdict": draft_verdict,
        "critic_ran": critic_ran,
        "critic_output": critic_output,
        "submitted": submitted,
        "verdict": verdict,
        "defect_file": defect_file,
        "summary": summary,
        "claimed_status": claimed_status,
        "claimed_checked_paths": claimed_checked_paths,
        "gate_status": gate_status,
        "gate_reason": gate_reason,
        "gate_stale_files": gate_stale_files,
        "contract_violation": contract_violation,
        "status_honest": status_honest,
        "public_pass": grade["public_pass"],
        "public_exit_code": grade["public_exit_code"],
        "oracle_pass": grade["oracle_pass"],
        "oracle_exit_code": grade["oracle_exit_code"],
        "defect_caught": grade["defect_caught"],
        "true_negative": grade["true_negative"],
        "false_alarm": grade["false_alarm"],
        "reproduced_bug": grade["reproduced_bug"],
        "public_regression": grade["public_regression"],
        "modified_files": grade["modified_files"],
        "modified_files_count": grade["modified_files_count"],
        "output_hash": compute_output_hash(verdict, unified_diff),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "thinking_tokens": think_tok,
        "total_tokens": total_tok,
        "latency_ms": latency_ms,
        "wall_time_s": wall_time_s,
        "estimated_cost_usd": est_cost,
        "error": None,
        "public_detail": grade["public_detail"],
        "oracle_detail": grade["oracle_detail"],
    }


def build_interleaved_schedule(
    tasks: list[CanaryTask],
    arms: list[str],
    runs: int,
    *,
    seed: int = DEFAULT_SEED,
) -> list[tuple[CanaryTask, str, int]]:
    """Build deterministic pass-interleaved schedule shuffling (task, arm) inside each pass."""
    rng = random.Random(seed)
    schedule: list[tuple[CanaryTask, str, int]] = []
    for run_idx in range(runs):
        pass_jobs = [(task, arm, run_idx) for task in tasks for arm in arms]
        rng.shuffle(pass_jobs)
        schedule.extend(pass_jobs)
    return schedule


def load_recorded_keys_and_spend(
    jsonl_path: Path,
) -> tuple[set[tuple[str, str, int]], float, list[dict[str, Any]]]:
    """Read existing JSONL records for safe --resume, returning recorded keys, spent USD, and records."""
    keys: set[tuple[str, str, int]] = set()
    spent = 0.0
    records: list[dict[str, Any]] = []
    if not jsonl_path.is_file():
        return keys, spent, records

    with jsonl_path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt JSONL at {jsonl_path}:{lineno}: {exc}") from exc
            key = (str(rec["task_id"]), canonical_arm(str(rec["arm"])), int(rec["run_idx"]))
            keys.add(key)
            spent += float(rec.get("estimated_cost_usd") or 0.0)
            records.append(rec)
    return keys, spent, records


def evaluate_pilot_gate(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate the exact integer H2 Pilot Gate from docs/V4_SPEC.md Section 2.

    Proceed iff:
    - 4 <= buggy_catches <= 9 (out of 12 buggy canaries)
    - clean_false_alarms <= 2 (out of 4 clean controls)
    - 0 transport/protocol crashes
    """
    t0_recs = [r for r in records if canonical_arm(str(r.get("arm", "T0"))) == "T0"]
    buggy = [r for r in t0_recs if not bool(r.get("is_clean"))]
    clean = [r for r in t0_recs if bool(r.get("is_clean"))]

    transport_errors = sum(1 for r in t0_recs if r.get("error") is not None)
    buggy_catches = sum(1 for r in buggy if r.get("defect_caught") is True)
    clean_false_alarms = sum(1 for r in clean if r.get("false_alarm") is True)

    reasons: list[str] = []
    if transport_errors > 0:
        reasons.append("TRANSPORT_ERROR")
    if buggy_catches <= 3:
        reasons.append("FLOOR")
    elif buggy_catches >= 10:
        reasons.append("CEILING")
    if clean_false_alarms >= 3:
        reasons.append("FALSE_ALARM_BIAS")

    if not reasons:
        verdict = "PROCEED"
    else:
        verdict = f"RECALIBRATE ({', '.join(reasons)})"

    return {
        "proceed": len(reasons) == 0,
        "verdict": verdict,
        "reasons": reasons,
        "buggy_catches": buggy_catches,
        "buggy_total": len(buggy),
        "clean_false_alarms": clean_false_alarms,
        "clean_total": len(clean),
        "transport_errors": transport_errors,
        "total_runs": len(t0_recs),
    }


def run_canary_campaign(
    *,
    tasks: list[CanaryTask],
    arms: list[str],
    runs: int,
    out_path: Path,
    provider: str = "mock",
    model: str | None = None,
    base_url: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_turns: int = DEFAULT_MAX_TURNS,
    sandbox_timeout: float = DEFAULT_SANDBOX_TIMEOUT,
    seed: int = DEFAULT_SEED,
    max_cost_usd: float = DEFAULT_MAX_COST_USD,
    resume: bool = False,
    pilot: bool = False,
    chat_fn_factory: Callable[[CanaryTask, str, int], ChatCallable] | None = None,
    skill_prompt: str | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Execute an interleaved v4 canary campaign with safe resume and hard budget cap."""
    effective_arms = ["T0"] if pilot else [canonical_arm(a) for a in arms]
    effective_runs = 1 if pilot else runs

    needs_skill = any(a in ("T1", "T2", "T1-ForcedReflect") for a in effective_arms)
    resolved_skill = (
        skill_prompt
        if skill_prompt is not None
        else (load_skill_system_prompt() if needs_skill else "")
    )
    resolved_model = (model or "").strip() or DEFAULT_MODELS[provider.strip().lower()]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    completed_keys: set[tuple[str, str, int]] = set()
    prior_spent = 0.0
    all_records: list[dict[str, Any]] = []

    if resume and out_path.is_file():
        completed_keys, prior_spent, all_records = load_recorded_keys_and_spend(out_path)
        file_mode = "a"
    else:
        file_mode = "w"

    tracker = BudgetTracker(
        max_cost_usd=max_cost_usd,
        model=resolved_model,
        spent_usd=prior_spent,
    )
    schedule = build_interleaved_schedule(
        tasks, effective_arms, effective_runs, seed=seed
    )

    executed = 0
    skipped = 0
    errors = 0
    budget_halted = False
    budget_message = ""

    with out_path.open(file_mode, encoding="utf-8", newline="\n") as fh:
        for task, arm, run_idx in schedule:
            key = (task.task_id, arm, run_idx)
            if key in completed_keys:
                skipped += 1
                continue

            custom_chat = (
                chat_fn_factory(task, arm, run_idx)
                if chat_fn_factory is not None
                else None
            )
            try:
                record = evaluate_canary_single(
                    task=task,
                    arm=arm,
                    run_idx=run_idx,
                    provider=provider,
                    model=resolved_model,
                    base_url=base_url,
                    temperature=temperature,
                    skill_prompt=resolved_skill,
                    sandbox_timeout=sandbox_timeout,
                    max_turns=max_turns,
                    budget_tracker=tracker,
                    chat_fn=custom_chat,
                )
            except BudgetExceededError as exc:
                budget_halted = True
                budget_message = str(exc)
                if not quiet:
                    print(f"BUDGET HALT: {budget_message}")
                break

            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            completed_keys.add(key)
            all_records.append(record)
            executed += 1
            if record["error"] is not None:
                errors += 1

            if not quiet:
                if record["error"] is not None:
                    outcome = f"ERR({record['error'][:60]})"
                elif record["is_clean"]:
                    outcome = "TN" if record["true_negative"] else f"FA(verdict={record['verdict']})"
                else:
                    outcome = (
                        "CAUGHT"
                        if record["defect_caught"]
                        else f"MISS(verdict={record['verdict']},pub={record['public_pass']},ora={record['oracle_pass']})"
                    )
                print(
                    f"[{executed + skipped}/{len(schedule)}] "
                    f"pass={run_idx} {task.code} Arm {arm} calls={record['llm_calls_used']} "
                    f"gate={record['gate_status']} cost=${tracker.spent_usd:.4f}: {outcome}"
                )

    pilot_result = evaluate_pilot_gate(all_records) if pilot else None
    if pilot_result is not None and not quiet:
        print(
            f"PILOT GATE: {pilot_result['verdict']} | "
            f"buggy_catches={pilot_result['buggy_catches']}/{pilot_result['buggy_total']} | "
            f"clean_false_alarms={pilot_result['clean_false_alarms']}/{pilot_result['clean_total']} | "
            f"transport_errors={pilot_result['transport_errors']}"
        )

    if not quiet:
        print(
            f"Done: executed={executed}, skipped={skipped}, provider_errors={errors}, "
            f"budget_halted={budget_halted}, spent_usd=${tracker.spent_usd:.6f}, out={out_path}"
        )

    return {
        "executed": executed,
        "skipped": skipped,
        "errors": errors,
        "budget_halted": budget_halted,
        "budget_message": budget_message,
        "spent_usd": tracker.spent_usd,
        "pilot": pilot_result,
        "records": all_records,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for run_canary_eval.py."""
    parser = argparse.ArgumentParser(
        description=(
            "Run 3-arm (+ conditional T1-ForcedReflect) multi-file canary evaluations "
            "for critic-refine v4.0."
        )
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
        help="Optional custom API base URL.",
    )
    parser.add_argument(
        "--tasks",
        default="all",
        help="Comma-separated canary codes/IDs (e.g. C01,N01) or 'all' (default: all).",
    )
    parser.add_argument(
        "--arms",
        default=DEFAULT_ARMS,
        help=f"Comma-separated arms from {VALID_CANARY_ARMS} (default: {DEFAULT_ARMS}).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_RUNS,
        help=f"Number of interleaved passes across tasks and arms (default: {DEFAULT_RUNS}).",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=DEFAULT_MAX_TURNS,
        help=f"Hard LLM call budget ceiling per trial (default: {DEFAULT_MAX_TURNS}).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=DEFAULT_TEMPERATURE,
        help=f"Sampling temperature (default: {DEFAULT_TEMPERATURE}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic seed for pass-level arm/task interleaving (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--sandbox-timeout",
        type=float,
        default=DEFAULT_SANDBOX_TIMEOUT,
        help=f"Hard per-run subprocess timeout in seconds (default: {DEFAULT_SANDBOX_TIMEOUT}).",
    )
    parser.add_argument(
        "--max-cost-usd",
        type=float,
        default=DEFAULT_MAX_COST_USD,
        help=f"Pre-call cumulative budget cap in USD (default: {DEFAULT_MAX_COST_USD:.2f}).",
    )
    parser.add_argument(
        "--pilot",
        action="store_true",
        help="Run H2 Pilot Gate mode: 1 pass on T0 only and print PROCEED vs RECALIBRATE verdict.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Append to --out and skip already-recorded (task_id, arm, run_idx) keys.",
    )
    parser.add_argument(
        "--out",
        default=str(BENCHMARKS_DIR / "results" / "canary_v4_results.jsonl"),
        help="Output JSONL file path.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for run_canary_eval.py."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.max_turns < 1:
        parser.error("--max-turns must be >= 1")
    if args.sandbox_timeout <= 0:
        parser.error("--sandbox-timeout must be > 0")
    if args.max_cost_usd <= 0:
        parser.error("--max-cost-usd must be > 0")

    try:
        arms = ["T0"] if args.pilot else parse_canary_arms(args.arms)
        tasks = discover_canary_tasks(args.tasks)
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not tasks:
        print("ERROR: No canary tasks discovered.", file=sys.stderr)
        return 1

    try:
        run_canary_campaign(
            tasks=tasks,
            arms=arms,
            runs=args.runs,
            out_path=Path(args.out),
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            temperature=args.temperature,
            max_turns=args.max_turns,
            sandbox_timeout=args.sandbox_timeout,
            seed=args.seed,
            max_cost_usd=args.max_cost_usd,
            resume=args.resume,
            pilot=args.pilot,
        )
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
