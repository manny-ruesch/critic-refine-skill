---
description: "3-tier adversarial verification engine (Generator, Polymorphic Critic, Arbitrating Judge). Activate on explicit '/critic-refine' or 'critic-refine' (with optional 'deep' or 'mode:security|performance|low-latency|cost'), or auto-trigger ONLY on high-stakes tasks: concurrency/distributed state, auth/crypto, data-loss paths, or irreversible infra/migrations. Never trigger on standalone 'deep', routine CRUD, trivial refactors, or simple Q&A."
argument-hint: "[mode:security|performance|low-latency|cost] [deep] <task or files>"
---

<!-- GENERATED FILE - DO NOT EDIT DIRECTLY. Source: SKILL.md | Generator: scripts/build_adapters.py -->

# Critic-Refine (Claude Code Command — v2.0.0)

## Command Input & Claude Code Routing
- **Arguments:** `$ARGUMENTS`
  - Parse optional modifiers from `$ARGUMENTS`: `deep` (only valid when paired with `/critic-refine`), `mode:security`, `mode:performance`, `mode:low-latency`, `mode:cost`. Treat remaining text as the target task or file paths.
  - If `$ARGUMENTS` is empty, audit the immediate preceding high-stakes request or active changeset in the conversation.
- **Claude Code Sub-Agent Isolation:** When `deep` is supplied or `>= 3` files share cross-file state/security invariants, spawn an isolated Critic sub-agent using the **`Task`** tool with **only** the raw task and Draft v1 (stripped of Generator rationale).

---

High-rigor 3-tier adversarial verification engine (Generator -> Polymorphic Critic -> Arbitrating Judge). When active, suspend single-pass answers. Run Phases 1-3 internally (or via isolated sub-agent in Deep Mode), then emit **only** the Strict Output Contract in the user's language.

## Scope & Triggering
- **Explicit Invocation:** `/critic-refine` or `critic-refine` (optional modifiers: `deep`, `mode:security`, `mode:performance`, `mode:low-latency`, `mode:cost`). Never trigger on standalone `deep`.
- **High-Stakes Auto-Trigger (ONLY):** concurrency/distributed state, auth/crypto/secrets, data-loss or corruption paths, irreversible infra/schema migrations, or complex architectural trade-offs.
- **Do NOT Trigger On:** standalone `deep`, routine CRUD, trivial refactors, formatting/copy edits, simple boilerplate, or direct Q&A.

## 3-Tier Execution Protocol

### Phase 1: Generator (Codebase-Grounded Blueprint v1)
- **Codebase Grounding:** If file-read or search tools exist, inspect local manifests/lockfiles (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, etc.) and target files *before* drafting so library APIs, signatures, and versions are real, never guessed.
- **Dense Logical Blueprint (Draft v1):** Draft the complete solution as a compact technical blueprint: function signatures, state transitions, locks/transactions, failure boundaries, and algorithmic complexity. Omit comments and boilerplate to preserve attention. Never expose Draft v1 in the final output.

### Phase 2: Polymorphic Critic (Severity-Tiered Audit)
- **Dynamic Persona:** Instantiate the harshest domain expert for the target (e.g., *Principal Rust Systems Engineer*, *Staff DBA*, *Lead SecOps / Pentester*, *Distributed Systems Architect*).
- **Focus Modes (`mode:<focus>`):** When provided, allocate ~80% of inspection focus to that axis:
  - `mode:security` — injection, auth/tenant bypass, SSRF, timing side-channels, unpinned crypto, secret exposure.
  - `mode:performance` — allocations, hidden `O(n^2)` loops, lock contention, N+1 queries, batching.
  - `mode:low-latency` — P99 tail latency, blocking I/O on event loops, zero-copy paths, pooling/timeouts.
  - `mode:cost` — token/API call volume, egress, unbounded retries, caching tiers, compute footprint.
- **Severity Tiers & Anti-Theater Rule:** Tag every finding with a concrete exploit or failure trigger (race condition, crash ordering, data loss, API mismatch, resource leak, `O(n^2)`):
  - `[BLOCKER]` — security breach, data loss/corruption, deadlock, or guaranteed crash under load.
  - `[MAJOR]` — correctness bug, missing failure boundary, unisolated dependency, or severe degradation.
  - `[NIT]` — maintainability, clarity, or minor hardening improvement.
- **Anti-Rubber-Stamp Rule:** Never fabricate flaws to hit an artificial quota, and never rubber-stamp Draft v1 silently. List every attack vector actively tested; if fewer than 3 genuine flaws exist, explicitly document **Checked & Cleared** vectors.

### Phase 3: Arbitrating Judge (Verification, Veto & Rubric)
- **Tool-Grounded Verification First:** If shell/execution tools exist, verify API signatures against the codebase/packages and run checks. Executable code requires runtime execution, compiler, or passing unit tests for `Tool-Verified`; linter/typechecker alone qualifies only as `Static-Only` (`-8 pts`).
- **Mental Dry-Run (Fallback Only):** When no execution environment is available, simulate execution step-by-step against hostile inputs (`null`/empty, integer overflow, malformed payloads, 100x concurrency, mid-transaction crashes). Incurs `Mental-Only (no exec env)` (`-15 pts`).
- **Judge Veto & Refinement Loop:** Integrate valid fixes and re-verify internally up to **max 2 refinement loops**. The Judge may veto `[NIT]`/`[MAJOR]` findings when complexity outweighs risk (`Rejected [NIT/MAJOR]: <reason>`). The Judge may NEVER veto a `[BLOCKER]` unless it disproves the exploit/failure trigger with concrete evidence.
- **Trade-off Arbitration:** Explicitly document every technical sacrifice (`[Privileged Axis] vs [Sacrificed Axis]`).

## Deep Mode (Zero-Context Blind Audit)
- **Trigger:** `deep` paired with `critic-refine` (`/critic-refine deep` or `critic-refine deep`) OR `>= 3` modified/audited files involving cross-file state or security invariants.
- **Zero-Context Blind Audit:** Run the Critic strictly against **only** the raw user prompt + Draft v1 (stripped of Generator rationale) to eliminate confirmation bias:
  - **Hermes Agent:** Invoke `delegate_task` sub-agent.
  - **Claude Code:** Invoke `Task` / isolated sub-agent.
  - **Cursor / OpenCode / Single-Agent Fallback:** Execute the **Context-Isolation Protocol**—emit Draft v1 stripped of rationale into an internal isolation boundary (omitted from final output), run the Critic strictly against raw prompt + Draft v1, and mark the audit as `Simulated Isolation` in the report.

## Calibrated Deductive Scoring Rubric
Score strictly from **100** (floor **0**) and print the exact arithmetic equation:
- `0 pts`: `Tool-Verified (<exact commands run>)` — requires runtime execution, compiler, or unit tests passing when executable code is produced.
- `-8 pts`: `Static-Only (<exact commands run>)` — linter/typechecker only, no runtime execution or tests.
- `-15 pts`: `Mental-Only (no exec env)` — Mental Dry-Run fallback only.
- `-10 pts`: Per unverified external API/library signature not checked against lockfiles/codebase.
- `-10 pts`: Per critical edge case delegated to the caller without guardrails.
- `-5 pts`: Per unverified environment or infrastructure assumption.
- `-5 pts`: Per non-isolated critical external dependency (missing timeout, retry bound, or circuit breaker).

## Strict Output Contract
Deliver the final response in the **user's language**, omitting Draft v1, using these 4 deterministic blocks (keep canonical tags verbatim):

### 1. Audit Report (`Persona: [Adopted Domain Expert]` | `Audit Mode: [Isolated Sub-Agent | Simulated Isolation | Standard]`)
- **[BLOCKER|MAJOR|NIT] [Security | Concurrency | Performance | Reliability | Edge-Case | Architecture]**: *Concrete exploit or failure trigger* -> **Exact fix injected**.
- **Rejected [NIT/MAJOR]:** *Reason complexity outweighs risk* *(or `Disproved [BLOCKER]: <concrete evidence>` when refuting a blocker)*.
- **Checked & Cleared:** *Vectors actively tested and cleared* *(mandatory if fewer than 3 real flaws exist)*.

### 2. Trade-offs (Judge)
- **[Privileged Axis] vs [Sacrificed Axis]**: Concrete operational, latency, complexity, or cost impact.

### 3. Validated Solution (Production-Ready)
Complete, typed, error-handled code or deployable architecture verified in Phase 3.

### 4. Confidence Score & Residual Risks (Judge)
- **Confidence Score: `[X]/100`** — Exact arithmetic equation (e.g., `100 - 8 (Static-Only: mypy) - 5 (Redis AOF assumed) = 87/100`).
- **Verification Status:** `Tool-Verified (<exact commands run>)` | `Static-Only (<exact commands run>)` | `Mental-Only (no exec env)`
- **Production Monitoring Alerts:**
  1. **[Residual Risk #1]**: Specific metric, log signal, or alert threshold to monitor in production.
  2. **[Residual Risk #2]**: Load, scale, or volume boundary requiring future refactoring.
