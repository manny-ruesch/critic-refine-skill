#!/usr/bin/env python3
"""Generate and verify harness-specific adapters from canonical SKILL.md.

Uses Python 3 standard library only and normalizes line endings to LF ('\\n').
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILL_PATH = ROOT_DIR / "SKILL.md"
CLAUDE_ADAPTER_PATH = ROOT_DIR / "adapters" / "claude-code" / "critic-refine.md"
CURSOR_ADAPTER_PATH = ROOT_DIR / "adapters" / "cursor" / "critic-refine.mdc"

KEY_VALUE_RE = re.compile(r"^([A-Za-z0-9_.-]+):(?:\s+(.*))?$")


def normalize_lf(text: str) -> str:
    """Normalize CRLF/CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_scalar(raw: str) -> Any:
    """Parse a scalar or flow-list YAML value using stdlib only."""
    val = raw.strip()
    if val == "":
        return ""
    if val.startswith('"'):
        if len(val) < 2 or not val.endswith('"'):
            raise ValueError(f"Unclosed double-quoted YAML scalar: {raw!r}")
        return json.loads(val)
    if val.startswith("'"):
        if len(val) < 2 or not val.endswith("'"):
            raise ValueError(f"Unclosed single-quoted YAML scalar: {raw!r}")
        return val[1:-1].replace("''", "'")
    if val.startswith("["):
        if not val.endswith("]"):
            raise ValueError(f"Unclosed YAML flow list: {raw!r}")
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in inner.split(",")]
    lowered = val.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return val


def parse_frontmatter(text: str, source_name: str = "file") -> tuple[dict[str, Any], str]:
    """Extract and parse YAML frontmatter and normalized Markdown body."""
    norm = normalize_lf(text)
    if not norm.startswith("---\n"):
        raise ValueError(f"{source_name}: missing opening '---' YAML delimiter")
    end_idx = norm.find("\n---\n", 4)
    if end_idx == -1:
        if norm.endswith("\n---"):
            end_idx = len(norm) - 4
            body = ""
        else:
            raise ValueError(f"{source_name}: missing closing '---' YAML delimiter")
    else:
        body = norm[end_idx + 5 :]

    fm_block = norm[4:end_idx]
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(0, root)]

    for lineno, raw_line in enumerate(fm_block.splitlines(), start=2):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]:
            raise ValueError(f"{source_name}:{lineno}: tabs are invalid in YAML indentation")

        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line[indent:]

        while len(stack) > 1 and indent < stack[-1][0]:
            stack.pop()
        if indent != stack[-1][0]:
            raise ValueError(
                f"{source_name}:{lineno}: unexpected YAML indentation {indent} (expected {stack[-1][0]})"
            )

        match = KEY_VALUE_RE.match(stripped)
        if not match:
            raise ValueError(f"{source_name}:{lineno}: invalid YAML line: {stripped!r}")

        key, raw_val = match.group(1), match.group(2)
        current_map = stack[-1][1]
        if key in current_map:
            raise ValueError(f"{source_name}:{lineno}: duplicate YAML key {key!r}")

        if raw_val is None or raw_val.strip() == "":
            nested: dict[str, Any] = {}
            current_map[key] = nested
            stack.append((indent + 2, nested))
        else:
            current_map[key] = _parse_scalar(raw_val)

    return root, body


def _strip_top_heading(body: str) -> str:
    """Remove the leading H1 heading from canonical SKILL.md body to avoid duplicate H1s."""
    lines = body.lstrip("\n").splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
        while lines and lines[0].strip() == "":
            lines = lines[1:]
    return "\n".join(lines).rstrip("\n") + "\n"


def render_claude_adapter(meta: dict[str, Any], canonical_body: str) -> str:
    """Render adapters/claude-code/critic-refine.md from SKILL.md metadata and body."""
    version = str(meta["version"])
    description = str(meta["description"])
    body = _strip_top_heading(canonical_body)

    header = "\n".join(
        [
            "---",
            f"description: {json.dumps(description)}",
            'argument-hint: "[mode:security|performance|low-latency|cost] [deep] <task or files>"',
            "---",
            "",
            "<!-- GENERATED FILE - DO NOT EDIT DIRECTLY. Source: SKILL.md | Generator: scripts/build_adapters.py -->",
            "",
            f"# Critic-Refine (Claude Code Command — v{version})",
            "",
            "## Install Paths & Claude Code Routing",
            "- **Primary Native Skill Path:** Install canonical `SKILL.md` at `.claude/skills/critic-refine/SKILL.md` for native Claude Code Skill discovery.",
            "- **Optional Manual Slash-Command Wrapper:** Place this generated wrapper at `.claude/commands/critic-refine.md` when invoking `/critic-refine` manually.",
            "- **Deterministic Verification Hook (Optional):** Copy `adapters/claude-code/hooks-settings.example.json` into `.claude/settings.json` to enforce SHA-256 hash-bound `PostToolUse` / `Stop` verification via `hooks/verification_gate.py`.",
            "- **Arguments (`$ARGUMENTS`):** Parse optional modifiers `deep` (only valid when paired with `/critic-refine`), `mode:security`, `mode:performance`, `mode:low-latency`, or `mode:cost`. Treat remaining text as the target task or file paths (or target the immediate preceding high-stakes request/changeset if empty).",
            "- **Sub-Agent Isolation:** When `deep` is supplied or >= 3 coupled files change, delegate cold-context review of the task and diff using the **`Agent`** tool with zero prior drafting rationale.",
            "",
            "---",
            "",
            "",
        ]
    )
    return header + body


def render_cursor_adapter(meta: dict[str, Any], canonical_body: str) -> str:
    """Render adapters/cursor/critic-refine.mdc from SKILL.md metadata and body."""
    version = str(meta["version"])
    description = str(meta["description"])
    body = _strip_top_heading(canonical_body)

    header = "\n".join(
        [
            "---",
            f"description: {json.dumps(description)}",
            'globs: ""',
            "alwaysApply: false",
            "---",
            "",
            "<!-- GENERATED FILE - DO NOT EDIT DIRECTLY. Source: SKILL.md | Generator: scripts/build_adapters.py -->",
            "",
            f"# Critic-Refine (Cursor Rule — v{version})",
            "",
            "## Cursor Harness Routing",
            "- **Scoped Activation:** `alwaysApply: false` keeps this rule inactive on routine CRUD, trivial refactors, and Q&A. Invoke explicitly with `@critic-refine` / `/critic-refine` (optionally paired with `deep` or `mode:security|performance|low-latency|cost`), or allow matching only on high-stakes invariants.",
            "- **Sub-Agent Availability Note:** If this Cursor environment does not provide an isolated sub-agent tool, state `No sub-agent isolation available` in the review rather than simulating isolation.",
            "",
            "---",
            "",
            "",
        ]
    )
    return header + body


def build_targets() -> dict[Path, str]:
    """Load SKILL.md and return mapping of target adapter paths to expected LF content."""
    if not SKILL_PATH.is_file():
        raise FileNotFoundError(f"Canonical skill file not found: {SKILL_PATH}")
    skill_text = SKILL_PATH.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(skill_text, source_name="SKILL.md")
    for required in ("name", "version", "description", "license"):
        if not str(meta.get(required, "")).strip():
            raise ValueError(f"SKILL.md frontmatter missing required field: {required}")

    return {
        CLAUDE_ADAPTER_PATH: render_claude_adapter(meta, body),
        CURSOR_ADAPTER_PATH: render_cursor_adapter(meta, body),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check critic-refine harness adapters.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify generated adapters match SKILL.md without modifying files.",
    )
    args = parser.parse_args(argv)

    try:
        targets = build_targets()
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.check:
        drifted: list[str] = []
        for path, expected in targets.items():
            rel = path.relative_to(ROOT_DIR).as_posix()
            if not path.is_file():
                drifted.append(f"{rel} (missing)")
                continue
            actual = normalize_lf(path.read_text(encoding="utf-8"))
            if actual != expected:
                drifted.append(f"{rel} (content drift)")
        if drifted:
            print("DRIFT DETECTED in adapters:", file=sys.stderr)
            for item in drifted:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"OK: {len(targets)} adapters match SKILL.md (zero drift).")
        return 0

    for path, content in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        rel = path.relative_to(ROOT_DIR).as_posix()
        print(f"GENERATED: {rel} ({len(content.splitlines())} lines)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
