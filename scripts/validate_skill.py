#!/usr/bin/env python3
"""Zero-dependency validator for SKILL.md v4.1.1, hooks, adapters, and release docs.

Uses Python 3 standard library only. Enforces frontmatter validity, line-count
budget (<= 40 lines), v4.1.1 contract markers, Evidence Gate states (including
STALE-PASS and FAILED (runtime)), hooks/verification_gate.py presence, zero /100
score regressions, canonical mode flags, tight adapter wrapper checks, version &
README local path integrity, LF line endings across tracked files, and zero
adapter drift.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_adapters import (  # noqa: E402
    CLAUDE_ADAPTER_PATH,
    CURSOR_ADAPTER_PATH,
    SKILL_PATH,
    normalize_lf,
    parse_frontmatter,
)

README_PATH = ROOT_DIR / "README.md"
CHANGELOG_PATH = ROOT_DIR / "CHANGELOG.md"
HOOK_GATE_PATH = ROOT_DIR / "hooks" / "verification_gate.py"
CLAUDE_HOOKS_EXAMPLE_PATH = ROOT_DIR / "adapters" / "claude-code" / "hooks-settings.example.json"
V4_SPEC_PATH = ROOT_DIR / "docs" / "V4_SPEC.md"

MAX_SKILL_LINES = 40
EXPECTED_VERSION = "4.1.1"
PRERELEASE_DOC_BASELINE_VERSION = "3.0.0"
EXPECTED_AUTHOR = "Manny Ruesch"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
RAW_GH_PATH_RE = re.compile(
    r"https://raw\.githubusercontent\.com/manny-ruesch/critic-refine-skill/main/([A-Za-z0-9_./-]+)"
)
BACKTICK_REPO_PATH_RE = re.compile(
    r"`((?:adapters|benchmarks|examples|scripts)/[A-Za-z0-9_./-]*)`"
)
BACKTICK_ROOT_FILE_RE = re.compile(
    r"(?<![/~.])`((?:SKILL|README|CHANGELOG)\.md|LICENSE|cover\.png)`"
)

CANONICAL_MODES = (
    "mode:security",
    "mode:performance",
    "mode:low-latency",
    "mode:cost",
)
LEGACY_FRENCH_MODES = (
    "mode:sécurité",
    "mode:faible-latence",
    "mode:coût",
)
EVIDENCE_GATE_STATES = (
    "VERIFIED (runtime)",
    "STALE-PASS",
    "FAILED (runtime)",
    "STATIC-ONLY",
    "UNVERIFIED",
)
REQUIRED_SECTIONS = (
    "Scope & Exclusions",
    "Verification Protocol",
    "Strict Verification Evidence Gate",
)
REQUIRED_MARKERS = (
    "Codebase Grounding",
    "Contract Preservation",
    "Checked & Cleared",
    "No sub-agent isolation available",
    "Verification Ledger",
    "checked files/paths",
    "hooks/verification_gate.py",
    "Agent",
    "delegate_task",
)
FORBIDDEN_PATTERNS = (
    "/100",
    "-15 pts",
    "-8 pts",
    "-10 pts",
    "-5 pts",
    "Polymorphic Critic",
    "Arbitrating Judge",
    "Simulated Isolation",
    "Mental-Only",
    "Tool-Verified",
    "Hermes Agent",
    "Draft v1",
    "Strict Output Contract",
    "ZipInfo",
    "Decimal",
    "ipv4_mapped",
    "harshest",
    "tribunal",
)


def _check_forbidden_patterns(text: str, label: str, errors: list[str]) -> None:
    """Reject removed v2.x theater, /100 scoring, or task-specific rule regressions."""
    lowered = text.lower()
    for pat in FORBIDDEN_PATTERNS:
        if pat.lower() in lowered:
            errors.append(f"{label}: forbidden v2/regression marker detected: {pat!r}")


def _check_skill_md(errors: list[str]) -> dict[str, str | int] | None:
    """Validate SKILL.md v3.0.0 structure, frontmatter, budget, and invariants."""
    if not SKILL_PATH.is_file():
        errors.append(f"Missing canonical skill file: {SKILL_PATH}")
        return None

    raw_text = normalize_lf(SKILL_PATH.read_text(encoding="utf-8"))
    lines = raw_text.splitlines()
    if len(lines) > MAX_SKILL_LINES:
        errors.append(f"SKILL.md exceeds {MAX_SKILL_LINES} lines ({len(lines)} lines)")

    try:
        meta, body = parse_frontmatter(raw_text, source_name="SKILL.md")
    except ValueError as exc:
        errors.append(f"YAML frontmatter parse error: {exc}")
        return None

    for key in ("name", "version", "author", "description", "license"):
        val = meta.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"SKILL.md frontmatter missing or empty string key: {key!r}")

    if meta.get("name") != "critic-refine":
        errors.append(f"SKILL.md frontmatter 'name' must be 'critic-refine', got {meta.get('name')!r}")

    version = str(meta.get("version", ""))
    if not SEMVER_RE.match(version):
        errors.append(f"SKILL.md frontmatter 'version' must be semver (X.Y.Z), got {version!r}")
    elif version != EXPECTED_VERSION:
        errors.append(f"SKILL.md frontmatter 'version' must be {EXPECTED_VERSION!r}, got {version!r}")

    if meta.get("author") != EXPECTED_AUTHOR:
        errors.append(
            f"SKILL.md frontmatter 'author' must be {EXPECTED_AUTHOR!r}, got {meta.get('author')!r}"
        )

    desc = str(meta.get("description", ""))
    if "standalone 'deep'" not in desc and 'standalone "deep"' not in desc:
        errors.append("SKILL.md description must explicitly exclude standalone 'deep' triggers")

    for section in REQUIRED_SECTIONS:
        if not re.search(rf"^#{{1,4}}\s+.*{re.escape(section)}", body, flags=re.MULTILINE):
            errors.append(f"SKILL.md missing required section heading containing: {section!r}")

    for mode in CANONICAL_MODES:
        if mode not in body:
            errors.append(f"SKILL.md missing canonical mode flag: {mode!r}")

    for legacy in LEGACY_FRENCH_MODES:
        if legacy in raw_text:
            errors.append(f"SKILL.md contains legacy non-English flag: {legacy!r}")

    for state in EVIDENCE_GATE_STATES:
        if state not in body:
            errors.append(f"SKILL.md missing Evidence Gate state: {state!r}")

    for marker in REQUIRED_MARKERS:
        if marker not in body:
            errors.append(f"SKILL.md missing required contract marker: {marker!r}")

    if "NEVER claim" not in body or "stdout" not in body:
        errors.append("SKILL.md missing explicit observed-stdout verification guard")

    _check_forbidden_patterns(raw_text, "SKILL.md", errors)

    return {"lines": len(lines), "version": version}


def _check_adapters(errors: list[str], expected_version: str | None) -> None:
    """Validate generated adapter wrappers, frontmatter, versions, and zero drift."""
    adapter_specs = (
        ("claude-code", CLAUDE_ADAPTER_PATH),
        ("cursor", CURSOR_ADAPTER_PATH),
    )
    for name, path in adapter_specs:
        rel = path.relative_to(ROOT_DIR).as_posix()
        if not path.is_file():
            errors.append(f"Missing generated adapter: {rel}")
            continue

        text = normalize_lf(path.read_text(encoding="utf-8"))
        try:
            meta, body = parse_frontmatter(text, source_name=rel)
        except ValueError as exc:
            errors.append(f"{rel}: YAML frontmatter parse error: {exc}")
            continue

        if not isinstance(meta.get("description"), str) or not meta["description"].strip():
            errors.append(f"{rel}: frontmatter 'description' must be a non-empty string")

        if expected_version and f"v{expected_version}" not in body:
            errors.append(f"{rel}: missing expected version 'v{expected_version}'")

        for mode in CANONICAL_MODES:
            if mode not in text:
                errors.append(f"{rel}: missing canonical mode flag {mode!r}")
        for legacy in LEGACY_FRENCH_MODES:
            if legacy in text:
                errors.append(f"{rel}: contains legacy non-English flag {legacy!r}")
        for state in EVIDENCE_GATE_STATES:
            if state not in body:
                errors.append(f"{rel}: missing Evidence Gate state {state!r}")

        _check_forbidden_patterns(text, rel, errors)

        if name == "claude-code":
            if "## Install Paths & Claude Code Routing" not in body:
                errors.append(f"{rel}: missing '## Install Paths & Claude Code Routing' section")
            if ".claude/skills/critic-refine/SKILL.md" not in body:
                errors.append(f"{rel}: missing primary native Skill path '.claude/skills/critic-refine/SKILL.md'")
            if ".claude/commands/critic-refine.md" not in body:
                errors.append(f"{rel}: missing optional command path '.claude/commands/critic-refine.md'")
            if "$ARGUMENTS" not in body:
                errors.append(f"{rel}: missing '$ARGUMENTS' handling")
            if "**`Agent`**" not in body:
                errors.append(f"{rel}: missing explicit '**`Agent`**' sub-agent guidance")
            if "**`Task`**" in body:
                errors.append(f"{rel}: contains obsolete '**`Task`**' sub-agent reference")
            if not isinstance(meta.get("argument-hint"), str) or not meta["argument-hint"].strip():
                errors.append(f"{rel}: frontmatter missing 'argument-hint'")
        elif name == "cursor":
            if "## Cursor Harness Routing" not in body:
                errors.append(f"{rel}: missing '## Cursor Harness Routing' wrapper section")
            if "No sub-agent isolation available" not in body:
                errors.append(f"{rel}: missing honest 'No sub-agent isolation available' guidance")
            if meta.get("globs") != "":
                errors.append(f"{rel}: frontmatter 'globs' must be empty string \"\", got {meta.get('globs')!r}")
            if meta.get("alwaysApply") is not False:
                errors.append(f"{rel}: frontmatter 'alwaysApply' must be boolean false, got {meta.get('alwaysApply')!r}")

    build_script = SCRIPT_DIR / "build_adapters.py"
    proc = subprocess.run(
        [sys.executable, "-B", str(build_script), "--check"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        errors.append(f"Adapter sync check failed (build_adapters.py --check): {detail}")


def _extract_readme_local_paths(readme_text: str) -> list[str]:
    """Extract repository-relative file/directory references from README.md."""
    candidates: list[str] = []

    for match in MD_LINK_RE.finditer(readme_text):
        target = match.group(1).strip()
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_only = target.split("#", 1)[0].strip()
        if path_only:
            candidates.append(path_only)

    for match in RAW_GH_PATH_RE.finditer(readme_text):
        candidates.append(match.group(1))

    for match in BACKTICK_REPO_PATH_RE.finditer(readme_text):
        candidates.append(match.group(1))

    for match in BACKTICK_ROOT_FILE_RE.finditer(readme_text):
        candidates.append(match.group(1))

    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        cleaned = item.rstrip("/") if item.endswith("/") else item
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def _check_hooks(errors: list[str]) -> None:
    """Validate deterministic verification gate script and Claude Code hook config."""
    if not HOOK_GATE_PATH.is_file():
        errors.append("Missing deterministic verification gate: hooks/verification_gate.py")
    elif HOOK_GATE_PATH.stat().st_size == 0:
        errors.append("Empty deterministic verification gate: hooks/verification_gate.py")

    if not CLAUDE_HOOKS_EXAMPLE_PATH.is_file():
        errors.append("Missing Claude Code hook example: adapters/claude-code/hooks-settings.example.json")
    else:
        try:
            cfg = json.loads(CLAUDE_HOOKS_EXAMPLE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in adapters/claude-code/hooks-settings.example.json: {exc}")
        else:
            hooks_obj = cfg.get("hooks") if isinstance(cfg, dict) else None
            if not isinstance(hooks_obj, dict) or "PostToolUse" not in hooks_obj or "Stop" not in hooks_obj:
                errors.append("adapters/claude-code/hooks-settings.example.json must define PostToolUse and Stop hooks")
            raw_cfg = json.dumps(cfg)
            if "hooks/verification_gate.py" not in raw_cfg:
                errors.append("adapters/claude-code/hooks-settings.example.json must reference hooks/verification_gate.py")


def _check_docs_and_versions(errors: list[str], expected_version: str | None) -> tuple[int, str]:
    """Validate README.md, CHANGELOG.md, version consistency, and local path links."""
    checked_paths = 0
    doc_version_mode = expected_version or "unknown"

    if not README_PATH.is_file():
        errors.append("Missing README.md")
    else:
        readme_text = normalize_lf(README_PATH.read_text(encoding="utf-8"))
        if expected_version:
            has_expected = (
                f"v{expected_version}" in readme_text and f"version-{expected_version}" in readme_text
            )
            is_prerelease_baseline = (
                V4_SPEC_PATH.is_file()
                and f"v{expected_version}" not in readme_text
                and f"v{PRERELEASE_DOC_BASELINE_VERSION}" in readme_text
                and f"version-{PRERELEASE_DOC_BASELINE_VERSION}" in readme_text
            )
            if has_expected:
                doc_version_mode = expected_version
            elif is_prerelease_baseline:
                doc_version_mode = f"{expected_version} (pre-release docs on v{PRERELEASE_DOC_BASELINE_VERSION})"
            else:
                errors.append(
                    f"README.md version mismatch: expected both 'v{expected_version}' and 'version-{expected_version}'"
                )

        local_refs = _extract_readme_local_paths(readme_text)
        checked_paths = len(local_refs)
        if checked_paths == 0:
            errors.append("README.md did not yield any local repository path references to validate")
        for ref in local_refs:
            resolved = (ROOT_DIR / ref).resolve()
            try:
                resolved.relative_to(ROOT_DIR.resolve())
            except ValueError:
                errors.append(f"README.md references path escaping repository root: {ref!r}")
                continue
            if not resolved.exists():
                errors.append(f"README.md references missing repository path: {ref!r}")

    if not CHANGELOG_PATH.is_file():
        errors.append("Missing CHANGELOG.md")
    else:
        changelog_text = normalize_lf(CHANGELOG_PATH.read_text(encoding="utf-8"))
        if expected_version:
            if f"## [{expected_version}]" not in changelog_text:
                if not (
                    "pre-release docs" in doc_version_mode
                    and f"## [{PRERELEASE_DOC_BASELINE_VERSION}]" in changelog_text
                ):
                    errors.append(f"CHANGELOG.md missing heading '## [{expected_version}]'")
        if "## [1.1.0]" not in changelog_text:
            errors.append("CHANGELOG.md missing historical heading '## [1.1.0]'")

    return checked_paths, doc_version_mode


def _check_lf_line_endings(errors: list[str]) -> int:
    """Ensure repo code, hooks, docs, adapters, benchmarks, and CI configs contain zero CRLF bytes."""
    allowed_exts = {".py", ".md", ".jsonl", ".json", ".yml", ".yaml", ".mdc"}
    targets_set: set[Path] = {
        SKILL_PATH,
        README_PATH,
        CHANGELOG_PATH,
        ROOT_DIR / ".gitignore",
        ROOT_DIR / ".gitattributes",
    }
    for folder in (
        ROOT_DIR / "hooks",
        ROOT_DIR / "docs",
        ROOT_DIR / "scripts",
        ROOT_DIR / "adapters",
        ROOT_DIR / "examples",
        ROOT_DIR / "benchmarks",
        ROOT_DIR / ".github" / "workflows",
    ):
        if folder.is_dir():
            for p in folder.rglob("*"):
                if p.is_file() and p.suffix in allowed_exts and "__pycache__" not in p.parts:
                    targets_set.add(p)

    # Also include all git-tracked text files to guarantee zero CRLF across tracked files.
    proc = subprocess.run(
        ["git", "-C", str(ROOT_DIR), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        for rel in proc.stdout.splitlines():
            p = ROOT_DIR / rel.strip()
            if p.is_file() and (p.suffix in allowed_exts or p.name in {".gitignore", ".gitattributes", "LICENSE"}):
                targets_set.add(p)

    checked = 0
    for path in sorted(targets_set):
        if not path.is_file():
            continue
        checked += 1
        if b"\r\n" in path.read_bytes():
            rel = path.relative_to(ROOT_DIR).as_posix()
            errors.append(f"{rel}: contains CRLF ('\\r\\n') line endings; expected LF ('\\n')")
    return checked


def main() -> int:
    errors: list[str] = []
    skill_info = _check_skill_md(errors)
    expected_version = str(skill_info["version"]) if skill_info else None
    _check_hooks(errors)
    _check_adapters(errors, expected_version)
    doc_paths_count, doc_version_mode = _check_docs_and_versions(errors, expected_version)
    lf_files_count = _check_lf_line_endings(errors)

    if errors:
        print(f"VALIDATION FAILED ({len(errors)} error(s)):", file=sys.stderr)
        for err in errors:
            print(f"  [FAIL] {err}", file=sys.stderr)
        return 1

    lines = skill_info["lines"] if skill_info else "?"
    version = skill_info["version"] if skill_info else "?"
    print(f"VALIDATION PASSED: SKILL.md v{version} ({lines}/{MAX_SKILL_LINES} lines)")
    print("  [PASS] YAML frontmatter & wrapper contracts (SKILL.md, claude-code, cursor)")
    print("  [PASS] Deterministic verification gate (hooks/verification_gate.py & Claude Code hook config)")
    print("  [PASS] Canonical mode flags (security, performance, low-latency, cost)")
    print(
        "  [PASS] Evidence Gate states (VERIFIED (runtime), STALE-PASS, FAILED (runtime), STATIC-ONLY, UNVERIFIED) & zero /100 regressions"
    )
    print("  [PASS] Required sections, Agent/delegate_task isolation, and Checked & Cleared markers")
    print(f"  [PASS] Docs & version check ({doc_version_mode}; {doc_paths_count} README refs checked)")
    print(f"  [PASS] LF line endings verified across {lf_files_count} files")
    print("  [PASS] Adapter zero-drift sync (build_adapters.py --check)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
