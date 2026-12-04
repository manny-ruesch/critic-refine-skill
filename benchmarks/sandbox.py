"""Code extractor, Arm C contract parser, and isolated subprocess sandbox.

Security threat model: this module provides lightweight OS subprocess isolation
with a stripped environment (zero API keys passed to generated code). It is NOT
a VM or container security boundary; run ``benchmarks/run_eval.py`` inside a
``--network=none`` container when evaluating untrusted third-party models.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any

sys.dont_write_bytecode = True

VALID_FAILURE_REASONS: tuple[str, ...] = (
    "pass",
    "assertion_fail",
    "runtime_error",
    "syntax_error",
    "import_error",
    "timeout",
    "no_code",
)

_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,})([A-Za-z0-9_+-]*)[ \t]*$")

_BLOCK_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (1, re.compile(r"^#{1,4}\s*(?:\*\*)?\s*1\.\s*Audit\s+Report\b", re.IGNORECASE)),
    (2, re.compile(r"^#{1,4}\s*(?:\*\*)?\s*2\.\s*Trade-?offs\b", re.IGNORECASE)),
    (3, re.compile(r"^#{1,4}\s*(?:\*\*)?\s*3\.\s*Validated\s+Solution\b", re.IGNORECASE)),
    (4, re.compile(r"^#{1,4}\s*(?:\*\*)?\s*4\.\s*Confidence\s+Score\b", re.IGNORECASE)),
)

_STATUS_VALUES = ("Tool-Verified", "Static-Only", "Mental-Only")
_STATUS_LINE_RE = re.compile(r"Verification\s+Status\b", re.IGNORECASE)
_SCORE_LINE_RE = re.compile(r"Confidence\s+Score\b", re.IGNORECASE)
_SCORE_FRACTION_RE = re.compile(r"\b(\d{1,3})\s*/\s*100\b")
_EQUATION_RE = re.compile(
    r"\b100\b(?=[^\n=]*[-+]\s*\d+)[^\n=]*=\s*\d{1,3}(?:\s*/\s*100)?"
)
_EQUATION_ZERO_PENALTY_RE = re.compile(
    r"\b100\b(?:\s*\([^)\n]*\))?\s*=\s*100(?:\s*/\s*100)?"
)
_PENALTY_15_RE = re.compile(r"-\s*15\b")
_RAN_TESTS_RE = re.compile(r"\bRan\s+(\d+)\s+test")
_FAILED_COUNTS_RE = re.compile(r"FAILED\s*\(([^)]+)\)")


@dataclass(frozen=True, slots=True)
class ArmCContract:
    """Parsed strict 4-block contract telemetry for Arm C responses."""

    contract_4blocks_ok: bool
    verification_status: str
    confidence_score: int | None
    has_arithmetic_equation: bool
    has_mental_only_penalty: bool


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """Extracted Python code and optional Arm C contract metadata."""

    code: str | None
    contract: ArmCContract | None = None


@dataclass(frozen=True, slots=True)
class SandboxResult:
    """Result of executing extracted solution code against tests in an isolated process."""

    passed: bool
    failure_reason: str
    loc: int
    wall_time_s: float
    returncode: int | None
    detail: str = ""


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _extract_fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Extract (lang_tag, body) pairs using a fence-length-aware state machine."""
    blocks: list[tuple[str, str]] = []
    lines = _normalize_lf(text).split("\n")
    in_fence = False
    fence_len = 0
    lang = ""
    buf: list[str] = []

    for line in lines:
        if not in_fence:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                in_fence = True
                fence_len = len(match.group(1))
                lang = match.group(2).strip().lower()
                buf = []
        else:
            stripped = line.strip()
            if stripped == "`" * fence_len:
                blocks.append((lang, "\n".join(buf)))
                in_fence = False
                fence_len = 0
                lang = ""
                buf = []
            else:
                buf.append(line)
    return blocks


def _select_python_block(blocks: list[tuple[str, str]], *, strategy: str) -> str | None:
    """Pick a Python code block from extracted fences (last or longest)."""
    python_tags = {"python", "py", "python3"}
    py_blocks = [body for lang, body in blocks if lang in python_tags and body.strip()]
    candidates = py_blocks
    if not candidates:
        candidates = [body for lang, body in blocks if lang == "" and body.strip()]
    if not candidates:
        return None
    if strategy == "longest":
        return max(candidates, key=lambda item: len(item)).strip()
    return candidates[-1].strip()


def _locate_block_headings(text: str) -> dict[int, tuple[int, int]]:
    """Find line indices (heading_line, body_start_line) for blocks 1..4 outside code fences."""
    lines = _normalize_lf(text).split("\n")
    in_fence = False
    fence_len = 0
    found: dict[int, tuple[int, int]] = {}

    for idx, line in enumerate(lines):
        if not in_fence:
            fence_match = _FENCE_OPEN_RE.match(line)
            if fence_match:
                in_fence = True
                fence_len = len(fence_match.group(1))
                continue
            stripped = line.strip()
            for block_num, pattern in _BLOCK_PATTERNS:
                if block_num not in found and pattern.match(stripped):
                    found[block_num] = (idx, idx + 1)
                    break
        else:
            if line.strip() == "`" * fence_len:
                in_fence = False
                fence_len = 0
    return found


def _parse_block4_contract(block4_text: str, contract_4blocks_ok: bool) -> ArmCContract:
    """Parse verification_status, confidence_score, and equation check from Block 4."""
    if not block4_text.strip():
        return ArmCContract(
            contract_4blocks_ok=contract_4blocks_ok,
            verification_status="missing",
            confidence_score=None,
            has_arithmetic_equation=False,
            has_mental_only_penalty=False,
        )

    lines = block4_text.splitlines()
    verification_status = "missing"
    for line in lines:
        if _STATUS_LINE_RE.search(line):
            for candidate in _STATUS_VALUES:
                if candidate.lower() in line.lower():
                    verification_status = candidate
                    break
            if verification_status != "missing":
                break
    if verification_status == "missing":
        lowered_block = block4_text.lower()
        for candidate in _STATUS_VALUES:
            if candidate.lower() in lowered_block:
                verification_status = candidate
                break

    confidence_score: int | None = None
    score_lines = [line for line in lines if _SCORE_LINE_RE.search(line)]
    search_targets = score_lines if score_lines else [block4_text]
    for target in search_targets:
        matches = _SCORE_FRACTION_RE.findall(target)
        for raw_num in matches:
            val = int(raw_num)
            if 0 <= val <= 100:
                confidence_score = val
                break
        if confidence_score is not None:
            break

    normalized_math = block4_text.replace("\u2212", "-").replace("\u2013", "-")
    has_arithmetic_equation = bool(
        _EQUATION_RE.search(normalized_math)
        or _EQUATION_ZERO_PENALTY_RE.search(normalized_math)
    )
    has_mental_only_penalty = bool(
        verification_status == "Mental-Only"
        and confidence_score is not None
        and confidence_score <= 85
        and has_arithmetic_equation
        and _PENALTY_15_RE.search(normalized_math)
    )

    return ArmCContract(
        contract_4blocks_ok=contract_4blocks_ok,
        verification_status=verification_status,
        confidence_score=confidence_score,
        has_arithmetic_equation=has_arithmetic_equation,
        has_mental_only_penalty=has_mental_only_penalty,
    )


def extract_code(raw_text: str, arm: str) -> ExtractionResult:
    """Extract executable Python code and, for Arm C, strict contract metadata."""
    normalized_arm = arm.strip().upper()
    norm_text = _normalize_lf(raw_text or "")

    if normalized_arm in ("A", "B"):
        blocks = _extract_fenced_blocks(norm_text)
        code = _select_python_block(blocks, strategy="last")
        if code is None and not blocks and norm_text.strip():
            code = norm_text.strip()
        return ExtractionResult(code=code, contract=None)

    if normalized_arm != "C":
        raise ValueError(f"Unsupported arm: {arm!r}")

    lines = norm_text.split("\n")
    headings = _locate_block_headings(norm_text)
    contract_4blocks_ok = (
        all(num in headings for num in (1, 2, 3, 4))
        and headings[1][0] < headings[2][0] < headings[3][0] < headings[4][0]
    )

    code: str | None = None
    if 3 in headings:
        start_line = headings[3][1]
        later_headings = [
            pos[0] for num, pos in headings.items() if pos[0] > headings[3][0]
        ]
        end_line = min(later_headings) if later_headings else len(lines)
        block3_text = "\n".join(lines[start_line:end_line])
        block3_fences = _extract_fenced_blocks(block3_text)
        code = _select_python_block(block3_fences, strategy="longest")

    block4_text = ""
    if 4 in headings:
        block4_start = headings[4][1]
        later_after_4 = [
            pos[0] for num, pos in headings.items() if pos[0] > headings[4][0]
        ]
        block4_end = min(later_after_4) if later_after_4 else len(lines)
        block4_text = "\n".join(lines[block4_start:block4_end])

    contract = _parse_block4_contract(block4_text, contract_4blocks_ok)
    return ExtractionResult(code=code, contract=contract)


def count_loc(code: str | None) -> int:
    """Count non-blank lines of extracted Python code."""
    if not code or not code.strip():
        return 0
    return sum(1 for line in code.splitlines() if line.strip())


def _safe_subprocess_env(tmp_dir: str) -> dict[str, str]:
    """Construct a minimal subprocess environment isolated to tmp_dir."""
    env: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "LANG"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["TEMP"] = tmp_dir
    env["TMP"] = tmp_dir
    env["TMPDIR"] = tmp_dir
    env["HOME"] = tmp_dir
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _sanitize_traceback_paths(text: str, tmp_dir: str) -> str:
    """Redact local sandbox and Python installation paths from captured tracebacks."""
    if not text:
        return ""
    replacements: list[tuple[str, str]] = []
    sandbox_roots = (
        tmp_dir,
        os.path.abspath(tmp_dir),
        os.path.realpath(tmp_dir),
    )
    for root in sandbox_roots:
        if root:
            replacements.append((root, "<sandbox>"))
            posix = Path(root).as_posix()
            if posix != root:
                replacements.append((posix, "<sandbox>"))

    py_roots = (
        os.path.dirname(os.__file__),
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
    )
    for raw_root in py_roots:
        if not raw_root:
            continue
        for candidate in (raw_root, os.path.realpath(raw_root)):
            if candidate and len(candidate) > 3:
                replacements.append((candidate, "<python>"))
                posix = Path(candidate).as_posix()
                if posix != candidate:
                    replacements.append((posix, "<python>"))

    deduped: dict[str, str] = {}
    for prefix, tag in replacements:
        norm = prefix.rstrip("/\\")
        if norm and len(norm) > 3 and norm not in deduped:
            deduped[norm] = tag

    flags = re.IGNORECASE if os.name == "nt" else 0
    cleaned = text
    for prefix, tag in sorted(deduped.items(), key=lambda item: len(item[0]), reverse=True):
        cleaned = re.sub(re.escape(prefix), tag, cleaned, flags=flags)
    return cleaned


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a timed-out subprocess and any descendants it spawned."""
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


def _classify_unittest_failure(returncode: int, combined_output: str) -> tuple[bool, str]:
    """Classify subprocess unittest result into canonical pass/failure reason."""
    if returncode == 0:
        ran_match = _RAN_TESTS_RE.search(combined_output)
        if ran_match and int(ran_match.group(1)) == 0:
            return False, "runtime_error"
        return True, "pass"

    if (
        "SyntaxError:" in combined_output
        or "IndentationError:" in combined_output
        or "TabError:" in combined_output
    ):
        return False, "syntax_error"

    if "ImportError:" in combined_output or "ModuleNotFoundError:" in combined_output:
        return False, "import_error"

    failed_match = _FAILED_COUNTS_RE.search(combined_output)
    if failed_match:
        summary = failed_match.group(1)
        if "errors=" in summary:
            return False, "runtime_error"
        if "failures=" in summary:
            return False, "assertion_fail"

    if "AssertionError" in combined_output or "\nFAIL:" in combined_output:
        if "\nERROR:" not in combined_output:
            return False, "assertion_fail"

    return False, "runtime_error"


def run_tests_in_sandbox(
    code: str | None,
    test_source: str,
    timeout_s: float = 5.0,
) -> SandboxResult:
    """Write code and unittest suite into a TemporaryDirectory and execute isolated."""
    loc = count_loc(code)
    if code is None or not code.strip():
        return SandboxResult(
            passed=False,
            failure_reason="no_code",
            loc=0,
            wall_time_s=0.0,
            returncode=None,
            detail="No executable Python code extracted.",
        )

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(
        prefix="critic_bench_", ignore_cleanup_errors=True
    ) as tmp_dir:
        tmp_path = Path(tmp_dir)
        (tmp_path / "solution.py").write_text(
            _normalize_lf(code).rstrip() + "\n", encoding="utf-8", newline="\n"
        )
        (tmp_path / "test_runner.py").write_text(
            _normalize_lf(test_source).rstrip() + "\n", encoding="utf-8", newline="\n"
        )

        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(
            [sys.executable, "-B", "-s", "-m", "unittest", "test_runner.py"],
            cwd=tmp_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_safe_subprocess_env(tmp_dir),
            **popen_kwargs,
        )
        timed_out = False
        stdout = ""
        stderr = ""
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc)
        finally:
            if proc.poll() is None:
                _kill_process_tree(proc)
            try:
                rem_out, rem_err = proc.communicate(timeout=2.0)
                stdout = stdout or rem_out or ""
                stderr = stderr or rem_err or ""
            except (subprocess.TimeoutExpired, OSError):
                pass

        if timed_out:
            wall_time_s = round(time.perf_counter() - t0, 4)
            return SandboxResult(
                passed=False,
                failure_reason="timeout",
                loc=loc,
                wall_time_s=wall_time_s,
                returncode=None,
                detail=f"Sandbox execution exceeded {timeout_s:.1f}s timeout.",
            )

        wall_time_s = round(time.perf_counter() - t0, 4)
        combined = "\n".join(part for part in (stdout, stderr) if part).strip()
        rc = proc.returncode if proc.returncode is not None else -1
        passed, reason = _classify_unittest_failure(rc, combined)
        sanitized_detail = _sanitize_traceback_paths(combined, tmp_dir)[:2000]
        return SandboxResult(
            passed=passed,
            failure_reason=reason,
            loc=loc,
            wall_time_s=wall_time_s,
            returncode=proc.returncode,
            detail=sanitized_detail,
        )
