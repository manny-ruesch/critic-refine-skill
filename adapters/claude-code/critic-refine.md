---
description: "Adversarial verification for high-stakes code (concurrency, auth/security, persistence/crash-safety, distributed state, parsers, schedulers). Activate on '/critic-refine' or 'critic-refine' (optional 'deep' or 'mode:security|performance|low-latency|cost'). Never trigger on standalone 'deep', routine CRUD, trivial refactors, or simple Q&A."
argument-hint: "[mode:security|performance|low-latency|cost] [deep] <task or files>"
---

<!-- GENERATED FILE - DO NOT EDIT DIRECTLY. Source: SKILL.md | Generator: scripts/build_adapters.py -->

# Critic-Refine (Claude Code Command — v4.2.0)

## Install Paths & Claude Code Routing
- **Primary Native Skill Path:** Install canonical `SKILL.md` at `.claude/skills/critic-refine/SKILL.md` for native Claude Code Skill discovery.
- **Optional Manual Slash-Command Wrapper:** Place this generated wrapper at `.claude/commands/critic-refine.md` when invoking `/critic-refine` manually.
- **Deterministic Verification Hook (Optional):** Copy `adapters/claude-code/hooks-settings.example.json` into `.claude/settings.json` to enforce SHA-256 hash-bound `PostToolUse` / `Stop` verification via `hooks/verification_gate.py`.
- **Arguments (`$ARGUMENTS`):** Parse optional modifiers `deep` (only valid when paired with `/critic-refine`), `mode:security`, `mode:performance`, `mode:low-latency`, or `mode:cost`. Treat remaining text as the target task or file paths (or target the immediate preceding high-stakes request/changeset if empty).
- **Sub-Agent Isolation:** When `deep` is supplied or >= 3 coupled files change, delegate cold-context review of the task and diff using the **`Agent`** tool with zero prior drafting rationale.

---

Codebase-grounded adversarial verification backed by targeted runtime tests and a hash-bound deterministic verification gate.

## Scope & Exclusions
- **Use on:** Concurrency, auth/security, persistence/crash-safety, distributed state, parsers, and schedulers.
- **Skip on:** Routine CRUD, trivial refactors, copy/formatting edits, simple Q&A, and standalone `deep`.
- **Modifiers (optional):** `deep` (cold-context diff review) and `mode:security`, `mode:performance`, `mode:low-latency`, or `mode:cost`.

## Verification Protocol
1. **Codebase Grounding:** Read target files and dependency/runtime manifests (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`) before editing so APIs, versions, and invariants match the repository.
2. **Contract Preservation:** Preserve public signatures, return types, error contracts, and compatibility with valid caller inputs; reject fixes that alter requested caller semantics.
3. **Adversarial Verification (Tool-First):** Write and execute targeted tests covering concrete failure modes:
   - Concurrency & state: races, deadlocks, lock ordering, stale leases, duplicate/replayed operations.
   - Security & boundaries: injection, auth/tenant bypass, constant-time checks, malformed/null inputs, size/resource limits.
   - Persistence, timing & scaling: partial writes/crashes, clock/ordering edges, quadratic loops.
   - Fix confirmed failures and re-run tests after every edit. Never invent findings for a quota; list tested vectors under `Checked & Cleared`.
4. **Cold-Context Review (`deep` mode, optional):** When `deep` is requested or >= 3 coupled files change, delegate review of the task and diff to an isolated sub-agent with zero prior drafting context (Claude Code `Agent` tool / Hermes `delegate_task`). If the host lacks isolated sub-agents, state `No sub-agent isolation available` instead of simulating it.

## Strict Verification Evidence Gate
Respond in the user's language with confirmed findings, key trade-offs, `Checked & Cleared` vectors (omit re-printing files edited in place), and a **Verification Ledger**. When `hooks/verification_gate.py` is installed, final runtime attestation is enforced deterministically via SHA-256 hash-bound session telemetry (any post-test target edit downgrades a prior pass to `STALE-PASS`; any failing runtime check yields `FAILED (runtime)`); otherwise report ONLY observed session evidence:
- `VERIFIED (runtime)` — exact runtime/test command run + checked files/paths + observed exit code `0` (`>= 1` test executed, no subsequent edits or failures).
- `STALE-PASS` — an earlier runtime pass was invalidated by a subsequent target edit (SHA-256 mismatch, no subsequent failure); re-run tests to verify.
- `FAILED (runtime)` — runtime/test command executed and exited non-zero (including a trailing failure after an earlier pass); fix failures and re-run.
- `STATIC-ONLY` — exact linter, typechecker, or compiler command run + checked files/paths + observed exit code (never satisfies runtime verification).
- `UNVERIFIED` — no valid execution observed; explicitly list untested assumptions and top production risks.

NEVER claim `VERIFIED (runtime)` or `STATIC-ONLY` without observed command stdout/exit code in the current session.
