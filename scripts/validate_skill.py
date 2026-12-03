#!/usr/bin/env python3
"""Zero-dependency validator for SKILL.md v2.0.0, adapters, and release docs.

Uses Python 3 standard library only. Enforces frontmatter validity, line-count
budget, canonical mode flags, verification tiers, deductive rubric penalties,
required sections, tight adapter wrapper checks, version sync across docs,
README local path integrity, LF line endings, and zero adapter drift.
"""

from __future__ import annotations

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

MAX_SKILL_LINES = 120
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
VERIFICATION_TIERS = (
    "Tool-Verified",
    "Static-Only",
    "Mental-Only",
)
DEDUCTIVE_PENALTIES = (
    "-15 pts",
    "-8 pts",
    "-10 pts",
    "-5 pts",
)
REQUIRED_SECTIONS = (
    "Scope & Triggering",
    "Phase 1",
    "Phase 2",
    "Phase 3",
    "Deep Mode",
    "Calibrated Deductive Scoring Rubric",
    "Strict Output Contract",
)
ALLOWED_CATEGORIES = (
    "Security",
    "Concurrency",
    "Performance",
    "Reliability",
    "Edge-Case",
    "Architecture",
)


def _check_skill_md(errors: list[str]) -> dict[str, str | int] | None:
    """Validate SKILL.md structure, frontmatter, budget, and semantic invariants."""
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

    for key in ("name", "version", "description", "license"):
        val = meta.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"SKILL.md frontmatter missing or empty string key: {key!r}")

    if meta.get("name") != "critic-refine":
        errors.append(f"SKILL.md frontmatter 'name' must be 'critic-refine', got {meta.get('name')!r}")

    version = str(meta.get("version", ""))
    if not SEMVER_RE.match(version):
        errors.append(f"SKILL.md frontmatter 'version' must be semver (X.Y.Z), got {version!r}")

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

    for tier in VERIFICATION_TIERS:
        if tier not in body:
            errors.append(f"SKILL.md missing verification status tier: {tier!r}")

    for penalty in DEDUCTIVE_PENALTIES:
        if penalty not in body:
            errors.append(f"SKILL.md missing deductive rubric penalty: {penalty!r}")

    if not re.search(r"NEVER veto a `?\[BLOCKER\]`?", body):
        errors.append("SKILL.md missing explicit '[BLOCKER]' Judge veto guard")

    for marker in ("Rejected [NIT/MAJOR]", "Checked & Cleared", "user's language"):
        if marker not in body:
            errors.append(f"SKILL.md missing required contract marker: {marker!r}")

    for category in ALLOWED_CATEGORIES:
        if category not in body:
            errors.append(f"SKILL.md missing constrained Block 1 category: {category!r}")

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

        if name == "claude-code":
            if "## Command Input & Claude Code Routing" not in body:
                errors.append(f"{rel}: missing '## Command Input & Claude Code Routing' wrapper section")
            if "$ARGUMENTS" not in body:
                errors.append(f"{rel}: missing '$ARGUMENTS' handling")
            if "**`Task`**" not in body:
                errors.append(f"{rel}: missing explicit '**`Task`**' sub-agent guidance")
            if not isinstance(meta.get("argument-hint"), str) or not meta["argument-hint"].strip():
                errors.append(f"{rel}: frontmatter missing 'argument-hint'")
        elif name == "cursor":
            if "## Cursor Harness Routing" not in body:
                errors.append(f"{rel}: missing '## Cursor Harness Routing' wrapper section")
            if "Simulated Isolation" not in body:
                errors.append(f"{rel}: missing 'Simulated Isolation' fallback guidance")
            if meta.get("globs") != "":
                errors.append(f"{rel}: frontmatter 'globs' must be empty string \"\", got {meta.get('globs')!r}")
            if meta.get("alwaysApply") is not False:
                errors.append(f"{rel}: frontmatter 'alwaysApply' must be boolean false, got {meta.get('alwaysApply')!r}")

    build_script = SCRIPT_DIR / "build_adapters.py"
    proc = subprocess.run(
        [sys.executable, str(build_script), "--check"],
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

    # Deduplicate while preserving deterministic order.
    seen: set[str] = set()
    ordered: list[str] = []
    for item in candidates:
        cleaned = item.rstrip("/") if item.endswith("/") else item
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def _check_docs_and_versions(errors: list[str], expected_version: str | None) -> int:
    """Validate README.md, CHANGELOG.md, version consistency, and local path links."""
    checked_paths = 0

    if not README_PATH.is_file():
        errors.append("Missing README.md")
    else:
        readme_text = normalize_lf(README_PATH.read_text(encoding="utf-8"))
        if expected_version:
            if f"v{expected_version}" not in readme_text or f"version-{expected_version}" not in readme_text:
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
        if expected_version and f"## [{expected_version}]" not in changelog_text:
            errors.append(f"CHANGELOG.md missing heading '## [{expected_version}]'")
        if "## [1.1.0]" not in changelog_text:
            errors.append("CHANGELOG.md missing historical heading '## [1.1.0]'")

    return checked_paths


def _check_lf_line_endings(errors: list[str]) -> int:
    """Ensure repo code, docs, adapters, benchmarks, and CI configs contain zero CRLF bytes."""
    allowed_exts = {".py", ".md", ".jsonl", ".yml", ".mdc"}
    targets: list[Path] = [SKILL_PATH, README_PATH, CHANGELOG_PATH]
    for folder in (
        ROOT_DIR / "scripts",
        ROOT_DIR / "adapters",
        ROOT_DIR / "examples",
        ROOT_DIR / "benchmarks",
        ROOT_DIR / ".github" / "workflows",
    ):
        if folder.is_dir():
            targets.extend(
                sorted(
                    p
                    for p in folder.rglob("*")
                    if p.is_file()
                    and p.suffix in allowed_exts
                    and "__pycache__" not in p.parts
                )
            )

    checked = 0
    for path in targets:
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
    _check_adapters(errors, expected_version)
    doc_paths_count = _check_docs_and_versions(errors, expected_version)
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
    print("  [PASS] Canonical mode flags (security, performance, low-latency, cost)")
    print("  [PASS] Verification tiers (Tool-Verified, Static-Only, Mental-Only) & rubric")
    print("  [PASS] Required sections, [BLOCKER] guard & constrained categories")
    print(f"  [PASS] Version sync ({version}) & README path integrity ({doc_paths_count} refs checked)")
    print(f"  [PASS] LF line endings verified across {lf_files_count} files")
    print("  [PASS] Adapter zero-drift sync (build_adapters.py --check)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
