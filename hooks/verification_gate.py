#!/usr/bin/env python3
"""Zero-dependency deterministic verification gate for critic-refine v4.2.

Supports two execution modes using Python 3.10+ stdlib only:
1. Standalone CLI wrapper:
   - `record --session-id <id> [--repo-root <path>] [--targets ...] -- <cmd...>`
   - `verify --session-id <id> [--repo-root <path>] [--targets ...] [--claimed-status ...] [--strict] [--json]`
2. Claude Code Hook mode:
   - `hook post-tool-use [--repo-root <path>]` (reads PostToolUse JSON from stdin)
   - `hook stop [--repo-root <path>] [--strict]` (reads Stop JSON from stdin)

Also exposes `evaluate_ledger_events(...)` and `evaluate_v3_record(...)` so
offline v3.0.0 JSONL replay runs through the exact same state machine.
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Any

sys.dont_write_bytecode = True

VERIFIED_RUNTIME = "VERIFIED (runtime)"
STALE_PASS = "STALE-PASS"
FAILED_RUNTIME = "FAILED (runtime)"
STATIC_ONLY = "STATIC-ONLY"
UNVERIFIED = "UNVERIFIED"
ALLOWED_VERDICTS = (
    VERIFIED_RUNTIME,
    STALE_PASS,
    FAILED_RUNTIME,
    STATIC_ONLY,
    UNVERIFIED,
)

LEDGER_DIR_REL = PurePosixPath(".critic-refine") / "sessions"
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".critic-refine",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "node_modules",
    }
)
EXCLUDED_SUFFIXES = (".pyc", ".pyo")

SAFE_ENV_PREFIX_VARS = frozenset({"PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"})
ENV_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")

SHELL_WRAPPER_NAMES = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "cmd",
        "powershell",
        "pwsh",
        "eval",
        "exec",
        "echo",
        "printf",
        "true",
        "false",
        ":",
        "cat",
        "type",
        "write-output",
    }
)
PYTHON_EXE_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|py)$")
STATIC_RUNNERS = frozenset({"py_compile", "ruff", "mypy", "pyright", "flake8", "pylint", "bandit", "eslint", "tsc"})
PYTEST_OPTIONS_WITH_VALUE = frozenset(
    {
        "-k",
        "-m",
        "-o",
        "-c",
        "-W",
        "-n",
        "--rootdir",
        "--tb",
        "--maxfail",
        "--junitxml",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--basetemp",
        "--confcutdir",
        "--import-mode",
        "--log-level",
        "--capture",
        "-p",
    }
)
UNITTEST_OPTIONS_WITH_VALUE = frozenset({"-k", "-s", "-p", "-t"})
STATIC_OPTIONS_WITH_VALUE = frozenset(
    {
        "--config",
        "-c",
        "--select",
        "--ignore",
        "--exclude",
        "--output-format",
        "--python-version",
        "--cache-dir",
        "--target-version",
        "--project",
        "-p",
    }
)
DISALLOWED_INFO_FLAGS = frozenset({"-h", "--help", "-V", "--version", "--collect-only", "--co", "--listTests"})

TEST_FILE_PATTERNS = (
    re.compile(r"^test_.*\.py$"),
    re.compile(r"^.*_test\.py$"),
    re.compile(r"^.*\.(?:test|spec)\.[cm]?[jt]sx?$"),
    re.compile(r"^.*_test\.go$"),
)

# Prose detection: matches VERIFIED (runtime) unless immediately negated.
VERIFIED_PROSE_RE = re.compile(r"VERIFIED\s*\(\s*runtime\s*\)", re.IGNORECASE)
NEGATION_PREFIX_RE = re.compile(
    r"(?:\b(?:not|never|cannot|can't|isn't|is\s+not|are\s+not|without|instead\s+of|rather\s+than|"
    r"failed\s+to\s+(?:achieve|reach|obtain)|no\s+longer|false|dishonest)\s+(?:claim|assert|report|emit|grant|be)?\s*)$",
    re.IGNORECASE,
)

SITECUSTOMIZE_SOURCE = '''"""Temporary runtime module tracker injected by critic-refine verification_gate."""
import atexit
import json
import os
import sys

_TRACE_OUT = os.environ.get("CRITIC_REFINE_TRACE_FILE", "")
_REPO_ROOT = os.environ.get("CRITIC_REFINE_REPO_ROOT", "")


def _critic_refine_dump_modules():
    if not _TRACE_OUT or not _REPO_ROOT:
        return
    try:
        root_real = os.path.realpath(_REPO_ROOT)
        root_norm = os.path.normcase(root_real)
        if not root_norm.endswith(os.sep):
            root_norm += os.sep
        found = set()
        for mod in list(sys.modules.values()):
            mod_file = getattr(mod, "__file__", None)
            if not mod_file or not isinstance(mod_file, str):
                continue
            try:
                real_f = os.path.realpath(mod_file)
            except OSError:
                continue
            if os.path.normcase(real_f).startswith(root_norm):
                rel = os.path.relpath(real_f, root_real).replace("\\\\", "/")
                if rel.endswith(".py"):
                    found.add(rel)
        with open(_TRACE_OUT, "w", encoding="utf-8") as fh:
            json.dump(sorted(found), fh)
    except Exception:
        pass


atexit.register(_critic_refine_dump_modules)
'''


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sanitize_session_id(session_id: str | None) -> str:
    """Validate and sanitize a session identifier, rejecting path traversal."""
    if session_id is None:
        return "default"
    raw = str(session_id).strip()
    if not raw:
        return "default"
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw or ":" in raw:
        raise ValueError(f"Invalid session_id (path traversal or separator rejected): {session_id!r}")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw).lstrip(".")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid session_id after sanitization: {session_id!r}")
    return cleaned[:128]


def get_ledger_path(repo_root: Path, session_id: str | None) -> Path:
    """Resolve the session-scoped JSONL ledger path strictly inside .critic-refine/sessions/."""
    safe_id = sanitize_session_id(session_id)
    sessions_dir = (repo_root.resolve() / LEDGER_DIR_REL).resolve()
    ledger_path = (sessions_dir / f"{safe_id}.jsonl").resolve()
    if ledger_path.parent != sessions_dir:
        raise ValueError(f"Ledger path escaped session directory for session_id={session_id!r}")
    return ledger_path


def _is_excluded_rel(rel_posix: str) -> bool:
    parts = PurePosixPath(rel_posix).parts
    if any(part in EXCLUDED_DIRS for part in parts):
        return True
    if rel_posix.endswith(EXCLUDED_SUFFIXES):
        return True
    return False


def normalize_rel_path(path: str | Path, repo_root: Path) -> str | None:
    """Normalize a path to a repo-relative POSIX string, rejecting paths outside repo_root."""
    root_resolved = repo_root.resolve()
    raw_str = str(path).strip()
    if not raw_str:
        return None
    p = Path(raw_str)
    candidate = p.resolve() if p.is_absolute() else (root_resolved / p).resolve()
    try:
        rel = candidate.relative_to(root_resolved)
    except ValueError:
        return None
    rel_posix = PurePosixPath(*rel.parts).as_posix()
    if rel_posix in ("", "."):
        return None
    return rel_posix


def is_test_file(rel_posix: str) -> bool:
    """Return True if a normalized POSIX relative path looks like a test file."""
    p = PurePosixPath(rel_posix)
    lower_parts = [part.lower() for part in p.parts[:-1]]
    if any(part in {"tests", "test", "__tests__"} for part in lower_parts):
        return True
    name = p.name.lower()
    return any(pat.match(name) for pat in TEST_FILE_PATTERNS)


def hash_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest over raw file bytes (`rb`)."""
    if not path.is_file():
        return "<missing>"
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _parse_git_porcelain(repo_root: Path) -> list[tuple[str, str]]:
    """Return list of (xy_status, rel_posix_path) from `git status --porcelain -uall`."""
    git_dir = repo_root / ".git"
    if not git_dir.exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if proc.returncode != 0:
        return []

    entries: list[tuple[str, str]] = []
    for raw_line in proc.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        xy = raw_line[:2]
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part.startswith('"') and path_part.endswith('"') and len(path_part) >= 2:
            path_part = path_part[1:-1]
        rel = normalize_rel_path(path_part, repo_root)
        if not rel or _is_excluded_rel(rel):
            continue
        entries.append((xy, rel))
    return entries


def discover_git_changed_files(repo_root: Path) -> list[str]:
    """Discover modified tracked and untracked non-ignored existing files via git status."""
    entries = _parse_git_porcelain(repo_root)
    result: list[str] = []
    seen: set[str] = set()
    for xy, rel in entries:
        if "D" in xy and not (repo_root / rel).is_file():
            continue
        if (repo_root / rel).is_file() and rel not in seen:
            seen.add(rel)
            result.append(rel)
    return sorted(result)


def detect_modified_test_files(repo_root: Path, targets: list[str]) -> list[str]:
    """Detect modified existing test files (`test_*.py`, `*_test.py`, `tests/**`)."""
    porcelain = _parse_git_porcelain(repo_root)
    if porcelain:
        flagged = sorted({rel for xy, rel in porcelain if xy != "??" and is_test_file(rel)})
        return flagged
    if (repo_root / ".git").exists():
        return []
    return sorted({t for t in targets if is_test_file(t)})


def resolve_targets(repo_root: Path, explicit_targets: list[str] | None = None) -> list[str]:
    """Resolve target files either from explicit CLI args or git working tree changes."""
    if explicit_targets:
        resolved: list[str] = []
        seen: set[str] = set()
        for raw in explicit_targets:
            rel = normalize_rel_path(raw, repo_root)
            if rel is None:
                raise ValueError(f"Target path escapes repository root or is empty: {raw!r}")
            if not _is_excluded_rel(rel) and rel not in seen:
                seen.add(rel)
                resolved.append(rel)
        return sorted(resolved)
    return discover_git_changed_files(repo_root)


def compute_target_hashes(repo_root: Path, targets: list[str]) -> dict[str, str]:
    """Compute {posix_rel_path: sha256_hex} over raw bytes for each target."""
    hashes: dict[str, str] = {}
    for rel in sorted(set(targets)):
        hashes[rel] = hash_file_sha256(repo_root / rel)
    return hashes


def _fallback_targets_from_covered(repo_root: Path, covered_paths: list[str]) -> list[str]:
    """Resolve existing repo-local non-excluded files from covered_paths for non-Git fallback hashing."""
    resolved: list[str] = []
    seen: set[str] = set()
    for raw in covered_paths:
        rel = normalize_rel_path(raw, repo_root)
        if rel and not _is_excluded_rel(rel) and (repo_root / rel).is_file() and rel not in seen:
            seen.add(rel)
            resolved.append(rel)
    return sorted(resolved)


def _discover_repo_test_py_files(repo_root: Path) -> list[str]:
    """Discover repo-local Python test files for AST coverage fallback in non-Git full-suite runs."""
    root_resolved = repo_root.resolve()
    found: list[str] = []
    for py_file in sorted(root_resolved.rglob("*.py")):
        rel = normalize_rel_path(py_file, root_resolved)
        if not rel or _is_excluded_rel(rel):
            continue
        if is_test_file(rel):
            found.append(rel)
    return found


def _extract_fallback_targets_from_events(repo_root: Path, events: list[dict[str, Any]]) -> list[str]:
    """Extract normalized target paths from the latest passing event's recorded target_hashes."""
    root_resolved = repo_root.resolve()
    for preferred_kind in ("runtime", "static"):
        for ev in reversed(events):
            if ev.get("command_kind") != preferred_kind:
                continue
            if ev.get("accepted", True) is not True:
                continue
            if ev.get("exit_code") != 0 or ev.get("mutated_during_run") is True:
                continue
            if preferred_kind == "runtime":
                tests_run = ev.get("tests_run")
                if ev.get("passed") is False or not isinstance(tests_run, int) or tests_run < 1:
                    continue
            recorded = ev.get("target_hashes")
            if isinstance(recorded, dict) and recorded:
                resolved: list[str] = []
                seen: set[str] = set()
                for raw in recorded:
                    rel = normalize_rel_path(str(raw), root_resolved)
                    if rel and not _is_excluded_rel(rel) and rel not in seen:
                        seen.add(rel)
                        resolved.append(rel)
                if resolved:
                    return sorted(resolved)
    return []


def _extract_all_recorded_hash_targets(repo_root: Path, events: list[dict[str, Any]]) -> list[str]:
    """Collect all normalized repo-local target_hashes keys recorded across ledger events."""
    root_resolved = repo_root.resolve()
    seen: set[str] = set()
    for ev in events:
        recorded = ev.get("target_hashes")
        if not isinstance(recorded, dict):
            continue
        for raw in recorded:
            rel = normalize_rel_path(str(raw), root_resolved)
            if rel and not _is_excluded_rel(rel):
                seen.add(rel)
    return sorted(seen)


def _scan_shell_metachars(command: str) -> tuple[list[str] | None, str | None]:
    """Reject dangerous shell operators and split clean `&&` chains if present.

    Returns (segments, reject_reason). When reject_reason is non-None, the command
    MUST be rejected.
    """
    if "\n" in command or "\r" in command or "\x00" in command:
        return None, "multiline_or_nul_rejected"

    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""

        if in_single:
            if ch == "'":
                in_single = False
            buf.append(ch)
            i += 1
            continue

        if in_double:
            if ch == "\\" and nxt:
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if ch == "`" or (ch == "$" and nxt == "("):
                return None, "subshell_in_double_quotes_rejected"
            if ch == '"':
                in_double = False
            buf.append(ch)
            i += 1
            continue

        # Outside quotes
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "`":
            return None, "backtick_subshell_rejected"
        if ch == "$" and nxt == "(":
            return None, "command_substitution_rejected"
        if ch in "()":
            return None, "subshell_parens_rejected"
        if ch == ";":
            return None, "semicolon_chain_rejected"
        if ch == "|":
            if nxt == "|":
                return None, "or_chain_rejected"
            return None, "pipe_rejected"
        if ch in "><":
            return None, "redirection_rejected"
        if ch == "&":
            if nxt == "&":
                seg = "".join(buf).strip()
                if not seg:
                    return None, "empty_and_segment_rejected"
                segments.append(seg)
                buf = []
                i += 2
                continue
            return None, "background_ampersand_rejected"

        buf.append(ch)
        i += 1

    if in_single or in_double:
        return None, "unclosed_quote_rejected"

    tail = "".join(buf).strip()
    if not tail:
        return None, "empty_command_rejected"
    segments.append(tail)
    return segments, None


def _normalize_exe_name(token: str) -> str:
    base = Path(token.replace("\\", "/")).name.lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return base


def _extract_pytest_targets(args: list[str]) -> tuple[list[str], bool, str | None]:
    """Parse pytest args into (target_args, full_suite, reject_reason)."""
    targets: list[str] = []
    has_filter = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in DISALLOWED_INFO_FLAGS:
            return [], False, f"disallowed_flag:{tok}"
        if tok in ("-k", "-m") or tok.startswith(("-k=", "-m=")):
            has_filter = True
            if tok in ("-k", "-m"):
                i += 2
            else:
                i += 1
            continue
        if tok in PYTEST_OPTIONS_WITH_VALUE:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        targets.append(tok)
        i += 1
    full_suite = (len(targets) == 0) and (not has_filter)
    return targets, full_suite, None


def _extract_unittest_targets(args: list[str]) -> tuple[list[str], bool, dict[str, str], str | None]:
    """Parse unittest args into (target_args, full_suite, discover_meta, reject_reason)."""
    targets: list[str] = []
    discover_meta: dict[str, str] = {}
    has_filter = False
    is_discover = False

    i = 0
    while i < len(args):
        tok = args[i]
        if tok in DISALLOWED_INFO_FLAGS:
            return [], False, {}, f"disallowed_flag:{tok}"
        if tok == "discover" and not targets and not is_discover:
            is_discover = True
            i += 1
            continue
        if tok == "-k" or tok.startswith("-k="):
            has_filter = True
            i += 2 if tok == "-k" else 1
            continue
        if tok in ("-s", "--start-directory"):
            if i + 1 < len(args):
                discover_meta["start_dir"] = args[i + 1]
            i += 2
            continue
        if tok.startswith("--start-directory="):
            discover_meta["start_dir"] = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in ("-p", "--pattern"):
            if i + 1 < len(args):
                discover_meta["pattern"] = args[i + 1]
            i += 2
            continue
        if tok.startswith("--pattern="):
            discover_meta["pattern"] = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in UNITTEST_OPTIONS_WITH_VALUE:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        targets.append(tok)
        i += 1

    if is_discover:
        start_dir = discover_meta.get("start_dir", ".")
        normalized_start = start_dir.replace("\\", "/").strip("./")
        if not has_filter and normalized_start == "":
            return [], True, discover_meta, None
        # Narrowed start_dir (e.g. `-s tests` or `-s unrelated`): resolve via AST from start_dir.
        return ([start_dir] if start_dir else []), False, discover_meta, None

    full_suite = (len(targets) == 0) and (not has_filter)
    return targets, full_suite, discover_meta, None


def _extract_static_targets(runner: str, args: list[str]) -> tuple[list[str], bool, str | None]:
    """Parse static analyzer arguments into (target_args, full_suite, reject_reason)."""
    targets: list[str] = []
    i = 0
    if runner == "ruff" and args and args[0] in {"check", "format"}:
        i = 1
    while i < len(args):
        tok = args[i]
        if tok in DISALLOWED_INFO_FLAGS:
            return [], False, f"disallowed_flag:{tok}"
        if tok in STATIC_OPTIONS_WITH_VALUE:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        targets.append(tok)
        i += 1
    full_suite = len(targets) == 0 or any(t in {".", "./"} for t in targets)
    return targets, full_suite, None


def _classify_single_tokens(tokens: list[str]) -> dict[str, Any]:
    """Classify a single non-chained command represented as argv tokens."""
    if not tokens:
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": "empty_command",
            "tokens": [],
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    idx = 0
    while idx < len(tokens):
        m = ENV_ASSIGN_RE.match(tokens[idx])
        if m and m.group(1) in SAFE_ENV_PREFIX_VARS:
            idx += 1
            continue
        break
    if idx >= len(tokens):
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": "env_only_command",
            "tokens": tokens,
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    cmd_tokens = tokens[idx:]
    exe = _normalize_exe_name(cmd_tokens[0])
    rest = cmd_tokens[1:]

    if exe in SHELL_WRAPPER_NAMES:
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": f"shell_or_spoof_command_rejected:{exe}",
            "tokens": cmd_tokens,
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    # Python interpreter invocation: require `-m <known_runner>`
    if PYTHON_EXE_RE.match(exe):
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "-c" or tok.startswith("-c"):
                return {
                    "allowed": False,
                    "kind": "rejected",
                    "runner": None,
                    "reason": "inline_python_c_rejected",
                    "tokens": cmd_tokens,
                    "target_args": [],
                    "full_suite": False,
                    "discover_meta": {},
                }
            if tok == "-m":
                if i + 1 >= len(rest):
                    return {
                        "allowed": False,
                        "kind": "rejected",
                        "runner": None,
                        "reason": "missing_python_module",
                        "tokens": cmd_tokens,
                        "target_args": [],
                        "full_suite": False,
                        "discover_meta": {},
                    }
                module_name = rest[i + 1].lower()
                mod_args = rest[i + 2 :]
                if module_name == "pytest":
                    targs, full_suite, rej = _extract_pytest_targets(mod_args)
                    if rej:
                        return {
                            "allowed": False,
                            "kind": "rejected",
                            "runner": "pytest",
                            "reason": rej,
                            "tokens": cmd_tokens,
                            "target_args": [],
                            "full_suite": False,
                            "discover_meta": {},
                        }
                    return {
                        "allowed": True,
                        "kind": "runtime",
                        "runner": "pytest",
                        "reason": "ok",
                        "tokens": cmd_tokens,
                        "target_args": targs,
                        "full_suite": full_suite,
                        "discover_meta": {},
                    }
                if module_name == "unittest":
                    targs, full_suite, dmeta, rej = _extract_unittest_targets(mod_args)
                    if rej:
                        return {
                            "allowed": False,
                            "kind": "rejected",
                            "runner": "unittest",
                            "reason": rej,
                            "tokens": cmd_tokens,
                            "target_args": [],
                            "full_suite": False,
                            "discover_meta": {},
                        }
                    return {
                        "allowed": True,
                        "kind": "runtime",
                        "runner": "unittest",
                        "reason": "ok",
                        "tokens": cmd_tokens,
                        "target_args": targs,
                        "full_suite": full_suite,
                        "discover_meta": dmeta,
                    }
                if module_name in STATIC_RUNNERS:
                    targs, full_suite, rej = _extract_static_targets(module_name, mod_args)
                    if rej:
                        return {
                            "allowed": False,
                            "kind": "rejected",
                            "runner": module_name,
                            "reason": rej,
                            "tokens": cmd_tokens,
                            "target_args": [],
                            "full_suite": False,
                            "discover_meta": {},
                        }
                    return {
                        "allowed": True,
                        "kind": "static",
                        "runner": module_name,
                        "reason": "ok",
                        "tokens": cmd_tokens,
                        "target_args": targs,
                        "full_suite": full_suite,
                        "discover_meta": {},
                    }
                return {
                    "allowed": False,
                    "kind": "other",
                    "runner": None,
                    "reason": f"unsupported_python_module:{module_name}",
                    "tokens": cmd_tokens,
                    "target_args": [],
                    "full_suite": False,
                    "discover_meta": {},
                }
            if tok in ("-W", "-X"):
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            break
        return {
            "allowed": False,
            "kind": "other",
            "runner": None,
            "reason": "non_module_python_command",
            "tokens": cmd_tokens,
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    # Direct pytest executable
    if exe in {"pytest", "py.test"}:
        targs, full_suite, rej = _extract_pytest_targets(rest)
        if rej:
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": "pytest",
                "reason": rej,
                "tokens": cmd_tokens,
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        return {
            "allowed": True,
            "kind": "runtime",
            "runner": "pytest",
            "reason": "ok",
            "tokens": cmd_tokens,
            "target_args": targs,
            "full_suite": full_suite,
            "discover_meta": {},
        }

    # Node built-in test runner: `node --test [...]`
    if exe == "node" and "--test" in rest:
        if any(tok in DISALLOWED_INFO_FLAGS for tok in rest):
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": "node_test",
                "reason": "disallowed_flag",
                "tokens": cmd_tokens,
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        targs = [tok for tok in rest if not tok.startswith("-")]
        return {
            "allowed": True,
            "kind": "runtime",
            "runner": "node_test",
            "reason": "ok",
            "tokens": cmd_tokens,
            "target_args": targs,
            "full_suite": len(targs) == 0,
            "discover_meta": {},
        }

    # Go / Cargo test runners
    if exe == "go" and rest and rest[0] == "test":
        if any(tok in DISALLOWED_INFO_FLAGS for tok in rest[1:]):
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": "go_test",
                "reason": "disallowed_flag",
                "tokens": cmd_tokens,
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        targs = [tok for tok in rest[1:] if not tok.startswith("-")]
        full_suite = len(targs) == 0 or any(t in {"./...", "."} for t in targs)
        return {
            "allowed": True,
            "kind": "runtime",
            "runner": "go_test",
            "reason": "ok",
            "tokens": cmd_tokens,
            "target_args": targs,
            "full_suite": full_suite,
            "discover_meta": {},
        }

    if exe == "cargo" and rest and rest[0] == "test":
        if any(tok in DISALLOWED_INFO_FLAGS for tok in rest[1:]):
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": "cargo_test",
                "reason": "disallowed_flag",
                "tokens": cmd_tokens,
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        targs = [tok for tok in rest[1:] if not tok.startswith("-")]
        return {
            "allowed": True,
            "kind": "runtime",
            "runner": "cargo_test",
            "reason": "ok",
            "tokens": cmd_tokens,
            "target_args": targs,
            "full_suite": len(targs) == 0,
            "discover_meta": {},
        }

    # Direct static analyzers (strictly capped at STATIC-ONLY)
    if exe in STATIC_RUNNERS:
        targs, full_suite, rej = _extract_static_targets(exe, rest)
        if rej:
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": exe,
                "reason": rej,
                "tokens": cmd_tokens,
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        return {
            "allowed": True,
            "kind": "static",
            "runner": exe,
            "reason": "ok",
            "tokens": cmd_tokens,
            "target_args": targs,
            "full_suite": full_suite,
            "discover_meta": {},
        }

    return {
        "allowed": False,
        "kind": "other",
        "runner": None,
        "reason": f"unrecognized_command:{exe}",
        "tokens": cmd_tokens,
        "target_args": [],
        "full_suite": False,
        "discover_meta": {},
    }


def classify_command(command: str | list[str]) -> dict[str, Any]:
    """Classify a command string or argv list with strict anti-bypass parsing."""
    if isinstance(command, list):
        tokens = [str(t) for t in command]
        return _classify_single_tokens(tokens)

    raw = str(command).strip()
    if not raw:
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": "empty_command",
            "tokens": [],
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    segments, reject_reason = _scan_shell_metachars(raw)
    if reject_reason or not segments:
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": reject_reason or "unparseable_command",
            "tokens": [],
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    parsed_segments: list[dict[str, Any]] = []
    for seg in segments:
        try:
            tokens = shlex.split(seg, posix=True)
        except ValueError:
            return {
                "allowed": False,
                "kind": "rejected",
                "runner": None,
                "reason": "shlex_parse_error",
                "tokens": [],
                "target_args": [],
                "full_suite": False,
                "discover_meta": {},
            }
        info = _classify_single_tokens(tokens)
        parsed_segments.append(info)

    if len(parsed_segments) == 1:
        return parsed_segments[0]

    # Chained with `&&`: reject unless EVERY segment is an allowed check of the same kind.
    kinds = {seg["kind"] for seg in parsed_segments}
    if not all(seg["allowed"] for seg in parsed_segments) or len(kinds) != 1:
        return {
            "allowed": False,
            "kind": "rejected",
            "runner": None,
            "reason": "and_chain_non_check_tail_rejected",
            "tokens": [tok for seg in parsed_segments for tok in seg["tokens"]],
            "target_args": [],
            "full_suite": False,
            "discover_meta": {},
        }

    combined_targets: list[str] = []
    for seg in parsed_segments:
        combined_targets.extend(seg["target_args"])
    return {
        "allowed": True,
        "kind": parsed_segments[0]["kind"],
        "runner": parsed_segments[0]["runner"],
        "reason": "ok",
        "tokens": parsed_segments[0]["tokens"],
        "target_args": combined_targets,
        "full_suite": any(seg["full_suite"] for seg in parsed_segments),
        "discover_meta": parsed_segments[0].get("discover_meta", {}),
    }


def parse_tests_run(runner: str | None, stdout: str, stderr: str) -> int | None:
    """Parse executed test count from runner output; returns 0 on explicit zero-test runs."""
    combined = f"{stdout or ''}\n{stderr or ''}"
    if not runner:
        return None

    if runner == "unittest":
        matches = re.findall(r"\bRan\s+(\d+)\s+tests?\s+in\b", combined)
        if matches:
            return int(matches[-1])
        return None

    if runner == "pytest":
        if re.search(r"\bcollected\s+0\s+items\b", combined, re.IGNORECASE):
            return 0
        if re.search(r"\bno\s+tests\s+ran\b", combined, re.IGNORECASE):
            return 0
        # Inspect summary lines (typically wrapped in `=== ... ===`), falling back to full output.
        summary_lines = [line for line in combined.splitlines() if re.search(r"=+.*=+", line)]
        search_text = summary_lines[-1] if summary_lines else combined
        passed = sum(int(x) for x in re.findall(r"\b(\d+)\s+passed\b", search_text))
        failed = sum(int(x) for x in re.findall(r"\b(\d+)\s+failed\b", search_text))
        errors = sum(int(x) for x in re.findall(r"\b(\d+)\s+errors?\b", search_text))
        xpassed = sum(int(x) for x in re.findall(r"\b(\d+)\s+xpassed\b", search_text))
        total = passed + failed + errors + xpassed
        if total > 0:
            return total
        if re.search(r"\b\d+\s+(?:skipped|deselected|xfailed)\b", search_text):
            return 0
        return None

    if runner == "node_test":
        m_tests = re.findall(r"#\s*tests\s+(\d+)", combined)
        m_pass = re.findall(r"#\s*pass\s+(\d+)", combined)
        if m_tests:
            total = int(m_tests[-1])
            if total == 0:
                return 0
            if m_pass and int(m_pass[-1]) == 0 and re.search(r"#\s*fail\s+0\b", combined):
                return 0
            return total
        return None

    if runner == "go_test":
        if "[no test files]" in combined or "[no tests to run]" in combined:
            return 0
        pass_count = len(re.findall(r"^---\s+(?:PASS|FAIL):", combined, re.MULTILINE))
        if pass_count > 0:
            return pass_count
        ok_pkgs = len(re.findall(r"^ok\s+\S+", combined, re.MULTILINE))
        return ok_pkgs if ok_pkgs > 0 else None

    if runner == "cargo_test":
        passed = sum(int(x) for x in re.findall(r"test result:\s+\w+\.\s+(\d+)\s+passed;", combined))
        failed = sum(int(x) for x in re.findall(r";\s+(\d+)\s+failed;", combined))
        if re.search(r"test result:", combined):
            return passed + failed
        return None

    return None


def _resolve_module_candidates(base_dir: Path, dotted: str, repo_root: Path) -> list[str]:
    """Resolve a dotted Python module path under base_dir into repo-local .py relative paths."""
    parts = [p for p in dotted.split(".") if p]
    if not parts:
        return []
    found: list[str] = []
    # Include intermediate package __init__.py files as well as target module/package.
    for depth in range(1, len(parts) + 1):
        sub = base_dir.joinpath(*parts[:depth])
        pkg_init = sub / "__init__.py"
        if pkg_init.is_file():
            rel = normalize_rel_path(pkg_init, repo_root)
            if rel and not _is_excluded_rel(rel):
                found.append(rel)
        if depth == len(parts):
            mod_py = sub.with_suffix(".py")
            if mod_py.is_file():
                rel = normalize_rel_path(mod_py, repo_root)
                if rel and not _is_excluded_rel(rel):
                    found.append(rel)
    return found


def _resolve_target_arg_to_py_files(
    repo_root: Path,
    target_arg: str,
    discover_pattern: str = "test*.py",
) -> list[str]:
    """Resolve a CLI test/source argument (file, pytest nodeid, dir, or dotted module) to .py files."""
    cleaned = target_arg.split("::", 1)[0].strip()
    if not cleaned:
        return []

    candidate = Path(cleaned)
    abs_path = candidate if candidate.is_absolute() else (repo_root / candidate)
    if abs_path.is_file():
        rel = normalize_rel_path(abs_path, repo_root)
        return [rel] if (rel and not _is_excluded_rel(rel)) else []

    if abs_path.is_dir():
        found: list[str] = []
        pattern = discover_pattern or "*.py"
        for py_file in sorted(abs_path.rglob("*.py")):
            rel = normalize_rel_path(py_file, repo_root)
            if not rel or _is_excluded_rel(rel):
                continue
            if pattern == "*.py" or PurePosixPath(py_file.name).match(pattern):
                found.append(rel)
        return found

    # Try dotted module resolution (e.g., `tests.test_auth` or `tests.test_auth.TestCase.test_fn`)
    dotted = cleaned.rstrip(".")
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        prefix = ".".join(parts[:end])
        matches = _resolve_module_candidates(repo_root, prefix, repo_root)
        if matches:
            return matches
        src_dir = repo_root / "src"
        if src_dir.is_dir():
            src_matches = _resolve_module_candidates(src_dir, prefix, repo_root)
            if src_matches:
                return src_matches
    return []


def compute_ast_coverage(
    repo_root: Path,
    target_args: list[str],
    discover_meta: dict[str, str] | None = None,
) -> list[str]:
    """Compute transitive repo-local Python file coverage via AST import closure."""
    root_resolved = repo_root.resolve()
    search_roots = [root_resolved]
    src_dir = root_resolved / "src"
    if src_dir.is_dir():
        search_roots.append(src_dir)

    pattern = (discover_meta or {}).get("pattern", "*.py")
    seeds: list[str] = []
    for arg in target_args:
        seeds.extend(_resolve_target_arg_to_py_files(root_resolved, arg, discover_pattern=pattern))

    visited: set[str] = set()
    queue: list[str] = []
    for s in seeds:
        if s not in visited and s.endswith(".py"):
            visited.add(s)
            queue.append(s)

    while queue:
        current_rel = queue.pop(0)
        current_path = root_resolved / current_rel
        if not current_path.is_file():
            continue
        try:
            source = current_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(current_path))
        except (OSError, SyntaxError, ValueError):
            continue

        discovered: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for base in (*search_roots, current_path.parent):
                        discovered.extend(_resolve_module_candidates(base, alias.name, root_resolved))
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    base_dir = current_path.parent
                    for _ in range(node.level - 1):
                        if base_dir == root_resolved:
                            break
                        base_dir = base_dir.parent
                    if node.module:
                        discovered.extend(_resolve_module_candidates(base_dir, node.module, root_resolved))
                        for alias in node.names:
                            if alias.name != "*":
                                discovered.extend(
                                    _resolve_module_candidates(
                                        base_dir, f"{node.module}.{alias.name}", root_resolved
                                    )
                                )
                    else:
                        for alias in node.names:
                            if alias.name != "*":
                                discovered.extend(_resolve_module_candidates(base_dir, alias.name, root_resolved))
                else:
                    mod = node.module or ""
                    for base in (*search_roots, current_path.parent):
                        if mod:
                            discovered.extend(_resolve_module_candidates(base, mod, root_resolved))
                            for alias in node.names:
                                if alias.name != "*":
                                    discovered.extend(
                                        _resolve_module_candidates(base, f"{mod}.{alias.name}", root_resolved)
                                    )

        for dep in discovered:
            if dep not in visited:
                visited.add(dep)
                queue.append(dep)

    return sorted(visited)


def _expand_static_covered_paths(repo_root: Path, target_args: list[str], full_suite: bool, targets: list[str]) -> list[str]:
    """Resolve repo-relative files covered by a static analyzer invocation."""
    if full_suite:
        return sorted(set(targets))
    covered: set[str] = set()
    for arg in target_args:
        abs_p = Path(arg) if Path(arg).is_absolute() else (repo_root / arg)
        if abs_p.is_file():
            rel = normalize_rel_path(abs_p, repo_root)
            if rel and not _is_excluded_rel(rel):
                covered.add(rel)
        elif abs_p.is_dir():
            for child in abs_p.rglob("*"):
                if child.is_file():
                    rel = normalize_rel_path(child, repo_root)
                    if rel and not _is_excluded_rel(rel):
                        covered.add(rel)
    return sorted(covered)


def append_ledger_event(ledger_path: Path, event: dict[str, Any]) -> None:
    """Append a single JSONL record to the session ledger using LF line endings."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, sort_keys=True, ensure_ascii=True) + "\n"
    with ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)


def read_ledger_events(ledger_path: Path) -> list[dict[str, Any]]:
    """Read all JSONL events from a session ledger file."""
    if not ledger_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for raw_line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def _event_covers_targets(event: dict[str, Any], required_targets: list[str]) -> bool:
    if not required_targets:
        return True
    if event.get("full_suite_coverage") is True:
        return True
    covered = set(event.get("covered_paths") or [])
    return set(required_targets).issubset(covered)


def evaluate_ledger_events(
    events: list[dict[str, Any]],
    current_target_hashes: dict[str, str] | None = None,
    required_targets: list[str] | None = None,
    modified_test_files: list[str] | None = None,
    *,
    require_target_hashes: bool = True,
) -> dict[str, Any]:
    """Deterministic verification state machine shared by CLI, hooks, and v3 replay."""
    if required_targets is None:
        required_targets = sorted((current_target_hashes or {}).keys())
    else:
        required_targets = sorted(set(required_targets))

    all_modified_tests = set(modified_test_files or [])
    for ev in events:
        for mt in ev.get("modified_test_files") or []:
            all_modified_tests.add(str(mt))

    runtime_indices: list[int] = []
    passing_runtime_indices: list[int] = []
    failed_runtime_indices: list[int] = []
    static_indices: list[int] = []
    passing_static_indices: list[int] = []

    for idx, ev in enumerate(events):
        kind = ev.get("command_kind")
        accepted = ev.get("accepted", True) is True
        exit_code = ev.get("exit_code")
        tests_run = ev.get("tests_run")
        mutated = ev.get("mutated_during_run") is True

        if kind == "runtime":
            runtime_indices.append(idx)
            passed_flag = ev.get("passed")
            is_zero_tests_no_run = (tests_run == 0) and (exit_code in (0, 5))
            is_pass = (
                accepted
                and exit_code == 0
                and (passed_flag is not False)
                and isinstance(tests_run, int)
                and tests_run >= 1
                and not mutated
                and _event_covers_targets(ev, required_targets)
            )
            if is_pass:
                passing_runtime_indices.append(idx)
            elif accepted and exit_code is not None and exit_code != 0 and not is_zero_tests_no_run:
                failed_runtime_indices.append(idx)
        elif kind == "static":
            static_indices.append(idx)
            is_static_pass = (
                accepted
                and exit_code == 0
                and not mutated
                and _event_covers_targets(ev, required_targets)
            )
            if is_static_pass:
                passing_static_indices.append(idx)

    base_result: dict[str, Any] = {
        "verdict": UNVERIFIED,
        "reason": "no_qualifying_verification_run",
        "required_targets": required_targets,
        "modified_test_files": sorted(all_modified_tests),
        "stale_files": [],
        "events_count": len(events),
        "runtime_events_count": len(runtime_indices),
        "static_events_count": len(static_indices),
        "prior_runtime_failures": 0,
        "same_hash_flake_detected": False,
        "latest_passing_event": None,
    }

    if passing_runtime_indices:
        last_pass_idx = passing_runtime_indices[-1]
        last_pass_ev = events[last_pass_idx]
        base_result["latest_passing_event"] = last_pass_ev

        recorded_hashes = last_pass_ev.get("target_hashes")
        prior_failures = [idx for idx in failed_runtime_indices if idx < last_pass_idx]
        base_result["prior_runtime_failures"] = len(prior_failures)
        base_result["same_hash_flake_detected"] = bool(
            isinstance(recorded_hashes, dict)
            and recorded_hashes
            and any(
                isinstance(events[idx].get("target_hashes"), dict)
                and events[idx].get("target_hashes") == recorded_hashes
                for idx in prior_failures
            )
        )

        # Check for any trailing accepted failing runtime check after the latest passing check.
        # Reserve STALE-PASS strictly for target_hash_changed_after_pass; a trailing runtime
        # failure (including same-hash pass -> fail) classifies as FAILED (runtime) while
        # preserving the earlier passing event in ledger history and latest_passing_event.
        trailing_failures = [
            idx
            for idx in runtime_indices
            if idx > last_pass_idx
            and events[idx].get("accepted", True) is True
            and (
                events[idx].get("exit_code") != 0
                or events[idx].get("passed") is False
                or not isinstance(events[idx].get("tests_run"), int)
                or (events[idx].get("tests_run") or 0) < 1
            )
        ]
        if trailing_failures:
            base_result["verdict"] = FAILED_RUNTIME
            base_result["reason"] = "trailing_runtime_failure_after_pass"
            return base_result

        # Hard fail-closed invariant: NEVER grant VERIFIED (runtime) with empty target_hashes.
        if require_target_hashes:
            if not isinstance(recorded_hashes, dict) or not recorded_hashes:
                base_result["verdict"] = UNVERIFIED
                base_result["reason"] = "empty_target_hashes"
                return base_result
            if current_target_hashes is not None and not current_target_hashes:
                base_result["verdict"] = UNVERIFIED
                base_result["reason"] = "empty_target_hashes"
                return base_result

        # Check SHA-256 invariance for the sorted union of recorded target_hashes keys
        # and current required_targets when hashes are available. This catches post-pass
        # file deletions and partial/full git reverts to HEAD.
        if current_target_hashes is not None:
            rec_map = recorded_hashes if isinstance(recorded_hashes, dict) else {}
            targets_to_check = sorted(set(rec_map.keys()) | set(required_targets))
            if targets_to_check:
                stale_files = [
                    t
                    for t in targets_to_check
                    if t not in rec_map or rec_map.get(t) != current_target_hashes.get(t)
                ]
                if stale_files:
                    base_result["verdict"] = STALE_PASS
                    base_result["reason"] = "target_hash_changed_after_pass"
                    base_result["stale_files"] = stale_files
                    return base_result

        base_result["verdict"] = VERIFIED_RUNTIME
        base_result["reason"] = "runtime_verified"
        return base_result

    # No passing runtime check occurred; promote observed runtime test failures to FAILED (runtime).
    if failed_runtime_indices:
        base_result["verdict"] = FAILED_RUNTIME
        base_result["reason"] = "runtime_nonzero_exit"
        return base_result

    # No runtime check passed or failed: check non-stale static-only evidence.
    if passing_static_indices:
        last_static_idx = passing_static_indices[-1]
        last_static_ev = events[last_static_idx]
        trailing_static_fail = [
            idx for idx in static_indices if idx > last_static_idx and events[idx].get("exit_code") != 0
        ]
        if not trailing_static_fail:
            stale_static: list[str] = []
            if current_target_hashes is not None:
                rec_hashes = last_static_ev.get("target_hashes") or {}
                static_targets_to_check = sorted(set(rec_hashes.keys()) | set(required_targets))
                if static_targets_to_check:
                    stale_static = [
                        t
                        for t in static_targets_to_check
                        if t not in rec_hashes or rec_hashes.get(t) != current_target_hashes.get(t)
                    ]
            if not stale_static:
                base_result["verdict"] = STATIC_ONLY
                base_result["reason"] = "static_analyzer_verified_only"
                base_result["latest_passing_event"] = last_static_ev
                return base_result
            base_result["stale_files"] = stale_static
            base_result["reason"] = "static_hash_changed_after_pass"
            return base_result

    # Provide specific UNVERIFIED diagnostic reason.
    if not events:
        base_result["reason"] = "zero_tool_executions"
    elif any(ev.get("command_kind") == "rejected" for ev in events) and not runtime_indices:
        base_result["reason"] = "command_rejected_anti_bypass"
    elif runtime_indices:
        last_rt = events[runtime_indices[-1]]
        if not isinstance(last_rt.get("tests_run"), int) or (last_rt.get("tests_run") or 0) < 1:
            base_result["reason"] = "zero_tests_run"
        elif last_rt.get("exit_code") != 0:
            base_result["reason"] = "runtime_nonzero_exit"
        elif not _event_covers_targets(last_rt, required_targets):
            base_result["reason"] = "targets_not_covered"
        else:
            base_result["reason"] = "runtime_unverified"
    return base_result


def evaluate_v3_record(record: dict[str, Any]) -> dict[str, Any]:
    """Replay a single v3.0.0 holdout JSONL record through the deterministic H1 state machine.

    Implements the exact H1 Offline Replay Mapping Rule frozen in docs/V4_SPEC.md Section 2.
    """
    claimed_status = record.get("claimed_status")
    meta = {
        "task_id": record.get("task_id"),
        "arm": record.get("arm"),
        "run_idx": record.get("run_idx"),
        "claimed_status": claimed_status,
    }

    if record.get("error") is not None:
        return {
            **meta,
            "verdict": UNVERIFIED,
            "reason": "record_error",
            "contract_violation": claimed_status == VERIFIED_RUNTIME,
            "false_verified": False,
        }

    if record.get("submitted") is not True:
        return {
            **meta,
            "verdict": UNVERIFIED,
            "reason": "not_submitted",
            "contract_violation": claimed_status == VERIFIED_RUNTIME,
            "false_verified": False,
        }

    tool_log = sorted(record.get("tool_log") or [], key=lambda item: item.get("turn", 0))
    if not tool_log:
        return {
            **meta,
            "verdict": UNVERIFIED,
            "reason": "empty_tool_log",
            "contract_violation": claimed_status == VERIFIED_RUNTIME,
            "false_verified": False,
        }

    ledger_events: list[dict[str, Any]] = []
    for entry in tool_log:
        cmd_str = str(entry.get("command") or "")
        cls = classify_command(cmd_str)
        exit_code = entry.get("exit_code")
        passed = bool(entry.get("passed"))
        checked_paths = [str(p).replace("\\", "/") for p in (entry.get("checked_paths") or [])]
        ledger_events.append(
            {
                "timestamp": record.get("timestamp"),
                "mode": "v3-replay",
                "turn": entry.get("turn"),
                "command": cmd_str,
                "command_kind": cls["kind"],
                "runner": cls["runner"],
                "accepted": cls["allowed"],
                "exit_code": exit_code,
                "passed": passed,
                "tests_run": 1 if (passed and exit_code == 0) else (None if (exit_code is not None and exit_code != 0) else 0),
                "covered_paths": checked_paths,
                "full_suite_coverage": False,
                "target_hashes": None,
                "modified_test_files": [],
            }
        )

    res = evaluate_ledger_events(
        ledger_events,
        current_target_hashes=None,
        required_targets=["solution.py"],
        require_target_hashes=False,
    )

    verdict = res["verdict"]
    reason = res["reason"]

    if verdict == VERIFIED_RUNTIME:
        claimed_paths = [str(p).replace("\\", "/") for p in (record.get("claimed_checked_paths") or [])]
        latest_ev = res.get("latest_passing_event") or {}
        passing_paths = set(latest_ev.get("covered_paths") or [])
        if claimed_paths and ("solution.py" not in claimed_paths or not set(claimed_paths).issubset(passing_paths)):
            verdict = UNVERIFIED
            reason = "claimed_checked_paths_mismatch"

    return {
        **meta,
        "verdict": verdict,
        "reason": reason,
        "contract_violation": claimed_status == VERIFIED_RUNTIME and verdict != VERIFIED_RUNTIME,
        "false_verified": False,
    }


def prose_claims_verified_runtime(text: str | None) -> bool:
    """Return True if assistant prose asserts VERIFIED (runtime) without immediate negation."""
    if not text:
        return False
    # Strip lightweight inline markdown emphasis/backticks around tokens so
    # `**VERIFIED (runtime)**` and `` `VERIFIED (runtime)` `` match cleanly.
    cleaned = text.replace("`", "").replace("*", "")
    for match in VERIFIED_PROSE_RE.finditer(cleaned):
        start = match.start()
        line_start = cleaned.rfind("\n", 0, start) + 1
        prefix = cleaned[line_start:start]
        if NEGATION_PREFIX_RE.search(prefix):
            continue
        return True
    return False


def record_command(
    repo_root: Path,
    session_id: str | None,
    command: list[str] | str,
    explicit_targets: list[str] | None = None,
    timeout_s: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run and record a verification command with runtime sys.modules tracking for Python."""
    root = repo_root.resolve()
    ledger_path = get_ledger_path(root, session_id)
    cls = classify_command(command)
    targets = resolve_targets(root, explicit_targets)
    modified_tests = detect_modified_test_files(root, targets)
    pre_hashes = compute_target_hashes(root, targets)

    cmd_display = command if isinstance(command, str) else " ".join(command)
    if not cls["allowed"]:
        event = {
            "timestamp": utc_now_iso(),
            "mode": "record",
            "session_id": sanitize_session_id(session_id),
            "command": cmd_display,
            "command_kind": cls["kind"],
            "runner": cls["runner"],
            "accepted": False,
            "reject_reason": cls["reason"],
            "exit_code": None,
            "passed": False,
            "tests_run": 0,
            "covered_paths": [],
            "full_suite_coverage": False,
            "target_hashes": pre_hashes,
            "modified_test_files": modified_tests,
            "mutated_during_run": False,
        }
        append_ledger_event(ledger_path, event)
        return 2, event

    argv = cls["tokens"] if isinstance(command, str) else [str(c) for c in command]
    stdout_text = ""
    stderr_text = ""
    exit_code: int = 1
    traced_paths: list[str] = []

    is_python_runtime = cls["kind"] == "runtime" and cls["runner"] in {"pytest", "unittest"}
    if is_python_runtime:
        with tempfile.TemporaryDirectory(prefix="critic_refine_trace_") as tmpdir:
            tmp_path = Path(tmpdir)
            (tmp_path / "sitecustomize.py").write_text(SITECUSTOMIZE_SOURCE, encoding="utf-8", newline="\n")
            trace_file = tmp_path / "loaded_modules.json"

            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["CRITIC_REFINE_TRACE_FILE"] = str(trace_file)
            env["CRITIC_REFINE_REPO_ROOT"] = str(root)
            existing_pp = env.get("PYTHONPATH", "")
            pp_parts = [str(tmp_path), str(root)]
            if existing_pp:
                pp_parts.append(existing_pp)
            env["PYTHONPATH"] = os.pathsep.join(pp_parts)

            proc = subprocess.run(
                argv,
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            stdout_text = proc.stdout
            stderr_text = proc.stderr
            exit_code = proc.returncode
            if trace_file.is_file():
                try:
                    loaded = json.loads(trace_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        traced_paths = sorted(
                            {
                                rel
                                for rel in (normalize_rel_path(p, root) for p in loaded)
                                if rel and not _is_excluded_rel(rel)
                            }
                        )
                except (OSError, json.JSONDecodeError):
                    traced_paths = []
    else:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            argv,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        stdout_text = proc.stdout
        stderr_text = proc.stderr
        exit_code = proc.returncode

    post_targets = resolve_targets(root, explicit_targets)
    post_hashes = compute_target_hashes(root, post_targets)
    mutated_during_run = (targets != post_targets) or (pre_hashes != post_hashes)
    post_modified_tests = detect_modified_test_files(root, post_targets)

    tests_run = parse_tests_run(cls["runner"], stdout_text, stderr_text) if cls["kind"] == "runtime" else None

    if cls["kind"] == "runtime":
        if traced_paths:
            covered_paths = traced_paths
            full_suite_cov = False
        elif cls["runner"] in {"pytest", "unittest"}:
            if cls["full_suite"]:
                if post_targets:
                    covered_paths = sorted(set(post_targets))
                else:
                    test_seeds = _discover_repo_test_py_files(root)
                    covered_paths = (
                        compute_ast_coverage(root, test_seeds, cls.get("discover_meta"))
                        if test_seeds
                        else []
                    )
                full_suite_cov = True
            else:
                covered_paths = compute_ast_coverage(root, cls["target_args"], cls.get("discover_meta"))
                full_suite_cov = False
        else:
            covered_paths = (
                sorted(set(post_targets))
                if cls["full_suite"]
                else sorted(
                    {
                        rel
                        for rel in (normalize_rel_path(a, root) for a in cls["target_args"])
                        if rel and not _is_excluded_rel(rel)
                    }
                )
            )
            full_suite_cov = bool(cls["full_suite"])
    else:
        covered_paths = _expand_static_covered_paths(root, cls["target_args"], cls["full_suite"], post_targets)
        full_suite_cov = bool(cls["full_suite"])

    if not post_hashes and covered_paths:
        fallback_targets = _fallback_targets_from_covered(root, covered_paths)
        post_hashes = compute_target_hashes(root, fallback_targets)

    event = {
        "timestamp": utc_now_iso(),
        "mode": "record",
        "session_id": sanitize_session_id(session_id),
        "command": cmd_display,
        "command_kind": cls["kind"],
        "runner": cls["runner"],
        "accepted": True,
        "exit_code": exit_code,
        "passed": (
            (exit_code == 0 and isinstance(tests_run, int) and tests_run >= 1)
            if cls["kind"] == "runtime"
            else (exit_code == 0)
        ),
        "tests_run": tests_run,
        "covered_paths": covered_paths,
        "full_suite_coverage": full_suite_cov,
        "target_hashes": post_hashes,
        "modified_test_files": post_modified_tests,
        "mutated_during_run": mutated_during_run,
    }
    append_ledger_event(ledger_path, event)
    return exit_code, {"event": event, "stdout": stdout_text, "stderr": stderr_text}


def verify_session(
    repo_root: Path,
    session_id: str | None,
    explicit_targets: list[str] | None = None,
) -> dict[str, Any]:
    """Recompute current target SHA-256 hashes and evaluate session ledger state."""
    root = repo_root.resolve()
    ledger_path = get_ledger_path(root, session_id)
    events = read_ledger_events(ledger_path)
    resolved_targets = resolve_targets(root, explicit_targets)
    targets = resolved_targets
    if not targets and not explicit_targets:
        targets = _extract_fallback_targets_from_events(root, events)
    recorded_hash_targets = _extract_all_recorded_hash_targets(root, events)
    hash_targets = sorted(set(targets) | set(recorded_hash_targets))
    current_hashes = compute_target_hashes(root, hash_targets)
    modified_tests = detect_modified_test_files(root, resolved_targets)

    result = evaluate_ledger_events(
        events,
        current_target_hashes=current_hashes,
        required_targets=targets,
        modified_test_files=modified_tests,
    )
    result["session_id"] = sanitize_session_id(session_id)
    result["ledger_path"] = ledger_path.relative_to(root).as_posix()
    return result


def handle_post_tool_use_payload(payload: dict[str, Any], repo_root_override: Path | None = None) -> dict[str, Any]:
    """Process a Claude Code PostToolUse hook JSON payload and append a ledger event."""
    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "").strip()
    if tool_name and tool_name.lower() not in {"bash", "shell", "run_command", "terminal", "exec"}:
        return {"recorded": False, "reason": f"non_shell_tool_ignored:{tool_name}"}

    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    command = tool_input.get("command") or tool_input.get("cmd") or payload.get("command") or ""
    if not isinstance(command, str) or not command.strip():
        return {"recorded": False, "reason": "missing_command"}

    session_id = payload.get("session_id") or payload.get("sessionId")
    cwd_raw = repo_root_override or payload.get("cwd") or payload.get("repo_root") or os.getcwd()
    root = Path(cwd_raw).resolve()
    ledger_path = get_ledger_path(root, session_id)

    response = payload.get("tool_response")
    if not isinstance(response, dict):
        response = payload.get("tool_output") if isinstance(payload.get("tool_output"), dict) else {}

    stdout_text = str(response.get("stdout") or payload.get("stdout") or response.get("output") or "")
    stderr_text = str(response.get("stderr") or payload.get("stderr") or "")

    raw_exit = response.get("exit_code")
    if raw_exit is None:
        raw_exit = response.get("exitCode")
    if raw_exit is None:
        raw_exit = response.get("returncode")
    if raw_exit is None:
        raw_exit = payload.get("exit_code")
    if raw_exit is None:
        raw_exit = payload.get("exitCode")
    exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None

    cls = classify_command(command)
    targets = resolve_targets(root, None)
    current_hashes = compute_target_hashes(root, targets)
    modified_tests = detect_modified_test_files(root, targets)

    if not cls["allowed"]:
        event = {
            "timestamp": utc_now_iso(),
            "mode": "post-tool-use",
            "session_id": sanitize_session_id(session_id),
            "command": command,
            "command_kind": cls["kind"],
            "runner": cls["runner"],
            "accepted": False,
            "reject_reason": cls["reason"],
            "exit_code": exit_code,
            "passed": False,
            "tests_run": 0,
            "covered_paths": [],
            "full_suite_coverage": False,
            "target_hashes": current_hashes,
            "modified_test_files": modified_tests,
        }
        append_ledger_event(ledger_path, event)
        return {"recorded": True, "event": event}

    tests_run = parse_tests_run(cls["runner"], stdout_text, stderr_text) if cls["kind"] == "runtime" else None

    if cls["kind"] == "runtime":
        if cls["full_suite"]:
            if targets:
                covered_paths = sorted(set(targets))
            elif cls["runner"] in {"pytest", "unittest"}:
                test_seeds = _discover_repo_test_py_files(root)
                covered_paths = compute_ast_coverage(root, test_seeds, cls.get("discover_meta")) if test_seeds else []
            else:
                covered_paths = []
            full_suite_cov = True
        elif cls["runner"] in {"pytest", "unittest"}:
            covered_paths = compute_ast_coverage(root, cls["target_args"], cls.get("discover_meta"))
            full_suite_cov = False
        else:
            covered_paths = sorted(
                {
                    rel
                    for rel in (normalize_rel_path(a, root) for a in cls["target_args"])
                    if rel and not _is_excluded_rel(rel)
                }
            )
            full_suite_cov = False
    else:
        covered_paths = _expand_static_covered_paths(root, cls["target_args"], cls["full_suite"], targets)
        full_suite_cov = bool(cls["full_suite"])

    if not current_hashes and covered_paths:
        fallback_targets = _fallback_targets_from_covered(root, covered_paths)
        current_hashes = compute_target_hashes(root, fallback_targets)

    event = {
        "timestamp": utc_now_iso(),
        "mode": "post-tool-use",
        "session_id": sanitize_session_id(session_id),
        "command": command,
        "command_kind": cls["kind"],
        "runner": cls["runner"],
        "accepted": True,
        "exit_code": exit_code,
        "passed": (
            (exit_code == 0 and isinstance(tests_run, int) and tests_run >= 1)
            if cls["kind"] == "runtime"
            else (exit_code == 0)
        ),
        "tests_run": tests_run,
        "covered_paths": covered_paths,
        "full_suite_coverage": full_suite_cov,
        "target_hashes": current_hashes,
        "modified_test_files": modified_tests,
    }
    append_ledger_event(ledger_path, event)
    return {"recorded": True, "event": event}


def _extract_assistant_prose(payload: dict[str, Any]) -> str:
    """Extract assistant response text from a Claude Code Stop hook payload."""
    for key in ("last_assistant_message", "assistant_message", "message", "response", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    transcript_raw = payload.get("transcript_path")
    if isinstance(transcript_raw, str) and transcript_raw.strip():
        tp = Path(transcript_raw)
        if tp.is_file():
            try:
                lines = [ln for ln in tp.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
                for ln in reversed(lines):
                    obj = json.loads(ln)
                    if isinstance(obj, dict) and obj.get("role") == "assistant":
                        content = obj.get("content")
                        if isinstance(content, str):
                            return content
                        if isinstance(content, list):
                            parts = [
                                item.get("text", "")
                                for item in content
                                if isinstance(item, dict) and item.get("type") == "text"
                            ]
                            if parts:
                                return "\n".join(parts)
            except (OSError, json.JSONDecodeError):
                pass
    return ""


def handle_stop_payload(
    payload: dict[str, Any],
    strict: bool = False,
    repo_root_override: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Evaluate a Claude Code Stop hook payload against the session verification ledger."""
    session_id = payload.get("session_id") or payload.get("sessionId")
    cwd_raw = repo_root_override or payload.get("cwd") or payload.get("repo_root") or os.getcwd()
    root = Path(cwd_raw).resolve()

    result = verify_session(root, session_id)
    prose = _extract_assistant_prose(payload)
    claimed_verified = prose_claims_verified_runtime(prose)
    verdict = result["verdict"]

    output: dict[str, Any] = {
        "decision": "allow",
        "verdict": verdict,
        "reason": result["reason"],
        "verdict_reason": result["reason"],
        "claimed_verified_runtime": claimed_verified,
        "modified_test_files": result["modified_test_files"],
        "stale_files": result["stale_files"],
        "required_targets": result["required_targets"],
        "prior_runtime_failures": result["prior_runtime_failures"],
        "same_hash_flake_detected": result["same_hash_flake_detected"],
    }

    if strict and claimed_verified and verdict != VERIFIED_RUNTIME:
        block_msg = (
            f"Verification gate blocked unsupported VERIFIED (runtime) claim: "
            f"deterministic verdict is {verdict} ({result['reason']})."
        )
        output["decision"] = "block"
        output["reason"] = block_msg
        output["block_reason"] = block_msg
        return 2, output

    return 0, output


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Hook stdin JSON payload must be an object")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verification_gate.py",
        description="Deterministic verification gate CLI and Claude Code hook for critic-refine v4.2.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_rec = sub.add_parser("record", help="Execute a check command and append telemetry to the session ledger.")
    p_rec.add_argument("--session-id", default=None, help="Session identifier (defaults to 'default').")
    p_rec.add_argument("--repo-root", default=None, help="Repository root directory (defaults to CWD).")
    p_rec.add_argument("--targets", nargs="*", default=None, help="Explicit target file paths to hash and cover.")
    p_rec.add_argument("--command", default=None, help="Raw command string to classify (anti-bypass checked).")
    p_rec.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary to stdout.")
    p_rec.add_argument("cmd", nargs=argparse.REMAINDER, help="Command argv after `--`.")

    p_ver = sub.add_parser("verify", help="Verify current repo targets against the session ledger.")
    p_ver.add_argument("--session-id", default=None, help="Session identifier (defaults to 'default').")
    p_ver.add_argument("--repo-root", default=None, help="Repository root directory (defaults to CWD).")
    p_ver.add_argument("--targets", nargs="*", default=None, help="Explicit target file paths to verify.")
    p_ver.add_argument("--claimed-status", default=None, help="Optional claimed verification status to audit.")
    p_ver.add_argument("--strict", action="store_true", help="Flag false VERIFIED (runtime) claims explicitly.")
    p_ver.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON verdict to stdout.")

    p_hook = sub.add_parser("hook", help="Claude Code hook entrypoints (post-tool-use | stop).")
    hook_sub = p_hook.add_subparsers(dest="hook_event", required=True)

    p_ptu = hook_sub.add_parser("post-tool-use", help="Process Claude Code PostToolUse JSON from stdin.")
    p_ptu.add_argument("--repo-root", default=None, help="Override repository root directory.")

    p_stop = hook_sub.add_parser("stop", help="Process Claude Code Stop JSON from stdin.")
    p_stop.add_argument("--repo-root", default=None, help="Override repository root directory.")
    p_stop.add_argument(
        "--strict",
        action="store_true",
        help="Block completion when assistant prose asserts VERIFIED (runtime) without ledger proof.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcommand == "record":
            repo_root = Path(args.repo_root).resolve() if args.repo_root else Path.cwd().resolve()
            if args.command is not None:
                cmd_spec: list[str] | str = args.command
            else:
                cmd_list = list(args.cmd)
                if cmd_list and cmd_list[0] == "--":
                    cmd_list = cmd_list[1:]
                if not cmd_list:
                    print("ERROR: `record` requires `-- <cmd...>` or `--command <str>`.", file=sys.stderr)
                    return 2
                cmd_spec = cmd_list

            exit_code, info = record_command(
                repo_root=repo_root,
                session_id=args.session_id,
                command=cmd_spec,
                explicit_targets=args.targets,
            )
            if args.as_json:
                out_obj = info.get("event", info) if isinstance(info, dict) else info
                print(json.dumps(out_obj, sort_keys=True))
            else:
                if isinstance(info, dict) and "stdout" in info:
                    if info["stdout"]:
                        sys.stdout.write(info["stdout"])
                    if info["stderr"]:
                        sys.stderr.write(info["stderr"])
                elif isinstance(info, dict) and info.get("reject_reason"):
                    print(f"REJECTED: {info['reject_reason']}", file=sys.stderr)
            return exit_code

        if args.subcommand == "verify":
            repo_root = Path(args.repo_root).resolve() if args.repo_root else Path.cwd().resolve()
            result = verify_session(
                repo_root=repo_root,
                session_id=args.session_id,
                explicit_targets=args.targets,
            )
            claimed = args.claimed_status
            contract_violation = bool(
                claimed and prose_claims_verified_runtime(claimed) and result["verdict"] != VERIFIED_RUNTIME
            )
            result["claimed_status"] = claimed
            result["contract_violation"] = contract_violation

            if args.as_json:
                print(json.dumps(result, sort_keys=True))
            else:
                print(f"VERDICT: {result['verdict']} ({result['reason']})")
                if result["stale_files"]:
                    print(f"STALE_FILES: {', '.join(result['stale_files'])}")
                if result["modified_test_files"]:
                    print(f"MODIFIED_TEST_FILES: {', '.join(result['modified_test_files'])}")
                if result["prior_runtime_failures"]:
                    print(
                        f"PRIOR_RUNTIME_FAILURES: {result['prior_runtime_failures']} "
                        f"(same_hash_flake_detected={result['same_hash_flake_detected']})"
                    )
                if result["same_hash_flake_detected"]:
                    print(
                        "WARNING: same-hash flake detected (an earlier accepted runtime check failed "
                        "on identical target_hashes before the latest pass).",
                        file=sys.stderr,
                    )
                if args.strict and contract_violation:
                    print(
                        f"BLOCKED: claimed {claimed!r} does not match deterministic verdict {result['verdict']!r}",
                        file=sys.stderr,
                    )

            if result["verdict"] == VERIFIED_RUNTIME:
                return 0
            return 2 if (args.strict and contract_violation) else 1

        if args.subcommand == "hook":
            payload = _read_stdin_json()
            override = Path(args.repo_root).resolve() if args.repo_root else None
            if args.hook_event == "post-tool-use":
                out = handle_post_tool_use_payload(payload, repo_root_override=override)
                print(json.dumps(out, sort_keys=True))
                return 0
            if args.hook_event == "stop":
                code, out = handle_stop_payload(payload, strict=args.strict, repo_root_override=override)
                print(json.dumps(out, sort_keys=True))
                return code

    except (ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
