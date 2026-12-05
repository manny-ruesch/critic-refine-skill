---
name: critic-refine
description: "Adversarial verification for high-stakes code (concurrency, auth/security, persistence/crash-safety, distributed state, parsers, schedulers). Activate on '/critic-refine' or 'critic-refine' (optional 'deep' or 'mode:security|performance|low-latency|cost'). Never trigger on standalone 'deep', routine CRUD, trivial refactors, or simple Q&A."
version: 3.0.0
author: Manny Ruesch
license: MIT
platforms: [linux, macos, windows]
---

# Critic-Refine (v3.0.0)

Codebase-grounded adversarial verification backed by targeted runtime tests and an observed-evidence gate.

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
   - Fix confirmed failures and re-run tests. Never invent findings for a quota; list tested vectors under `Checked & Cleared`.
4. **Cold-Context Review (`deep` mode, optional):** When `deep` is requested or >= 3 coupled files change, delegate review of the task and diff to an isolated sub-agent with zero prior drafting context (Claude Code `Agent` tool / Hermes `delegate_task`). If the host lacks isolated sub-agents, state `No sub-agent isolation available` instead of simulating it.

## Strict Verification Evidence Gate
Respond in the user's language with confirmed findings, key trade-offs, `Checked & Cleared` vectors (omit re-printing files edited in place), and a **Verification Ledger** reporting ONLY observed status:
- `VERIFIED (runtime)` — exact runtime/test command run + checked files/paths + observed exit code and pass summary in this session.
- `STATIC-ONLY` — exact linter, typechecker, or compiler command run + checked files/paths + observed exit code.
- `UNVERIFIED` — no execution observed; explicitly list untested assumptions and top production risks.

NEVER claim `VERIFIED (runtime)` or `STATIC-ONLY` without observed command stdout/exit code in the current session.
