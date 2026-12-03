# Critic-Refine Skill (v2.0.0)

> **Stop trusting the first LLM draft.** `critic-refine` is an adversarial 3-tier verification skill for autonomous coding agents (**Hermes Agent**, **Claude Code**, **Cursor**, and **OpenCode**) that forces your agent to act as a **Generator**, a **Polymorphic Critic**, and an **Arbitrating Judge** before emitting production code.

[![Version](https://img.shields.io/badge/version-2.0.0-amber.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agents](https://img.shields.io/badge/Agents-Hermes%20%7C%20Claude%20Code%20%7C%20Cursor%20%7C%20OpenCode-bronze.svg)](SKILL.md)
[![CI](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml)

![Critic-Refine v2.0.0 Isometric Architecture Schema](cover.png)

---

## The Problem: First-Draft Sycophancy & Critic Theater

When an LLM or coding agent writes concurrent workers, auth middleware, or distributed migrations in a single pass, two failure patterns dominate:
1. **Retroactive Rationalization:** The model commits to an architecture in the first 150 tokens and spends its self-review defending why it is "production-ready."
2. **Critic Theater (Artificial Flaw Quotas):** Naive self-critique prompts with fixed flaw quotas force models to invent speculative nits or pile on defensive complexity where simple code was already sound.

`critic-refine` v2.0.0 solves both: it grounds generation in your actual codebase, grades real defects by severity (`[BLOCKER]` / `[MAJOR]` / `[NIT]`), empowers the Judge to veto over-engineering (while protecting `[BLOCKER]` findings), and scores solutions against **tool-verified execution**.

---

## How `critic-refine` v2.0.0 Works

```text
+-----------------------------------------------------------------------------+
| PHASE 1: GENERATOR (Codebase Grounding + Dense Logical Blueprint v1)        |
| -> Inspects package.json / pyproject.toml / Cargo.toml / go.mod & targets   |
| -> Emits compact blueprint: signatures, state transitions, locks, failure   |
|    boundaries, complexity — zero boilerplate, omitted from final output     |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| PHASE 2: POLYMORPHIC CRITIC (Severity-Tiered Audit & Anti-Theater Rule)     |
| -> Instantiates domain expert (Principal Systems Eng, Staff DBA, SecOps)    |
| -> Optional `mode:security | performance | low-latency | cost` (~80% focus) |
| -> Tags findings [BLOCKER] / [MAJOR] / [NIT] with concrete failure triggers |
| -> No fake quotas: if < 3 real flaws exist, logs Checked & Cleared vectors  |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| PHASE 3: ARBITRATING JUDGE (Tool Verification, Veto & Deductive Rubric)     |
| -> Runs tests/compiler (`Tool-Verified`, 0 pts) before falling back to      |
|    `Static-Only` (-8 pts) or `Mental-Only` (-15 pts)                        |
| -> Up to 2 internal refinement loops; may veto [NIT]/[MAJOR] bloat          |
| -> NEVER vetoes a [BLOCKER] without concrete counter-evidence               |
| -> Logs Trade-offs & exact arithmetic confidence score (100 base, floor 0)  |
+--------------------------------------+--------------------------------------+
                                       |
         (When `/critic-refine deep` or >= 3 coupled files audited)
                                       v
+-----------------------------------------------------------------------------+
| DEEP MODE: HARNESS-AGNOSTIC ZERO-CONTEXT BLIND AUDIT                        |
| -> Strips Generator rationale; Critic sees ONLY raw prompt + Draft v1       |
| -> Hermes: `delegate_task` | Claude Code: `Task` | Cursor: `Simulated       |
|    Isolation` (explicit Context-Isolation Protocol)                         |
+-----------------------------------------------------------------------------+
```

---

## When to Use vs. When NOT to Use

`critic-refine` trades extra reasoning latency and token spend for defect interception. Do **not** enable it globally on routine tasks.

| Task Type | Trigger `critic-refine`? | Estimated Overhead *(illustrative, model-dependent)* | Why |
|---|---|---|---|
| Concurrency, distributed queues, locks, idempotency | **Yes** (Auto / Explicit) | ~1.5x–2.5x tokens; +3–10s *(not live-benchmarked)* | Catches TOCTOU races, unsafe ACKs, and stale-lease bugs |
| Auth, JWT/HMAC verification, multi-tenant isolation | **Yes** (Auto / `mode:security`) | ~1.5x–2.5x tokens; +3–10s *(not live-benchmarked)* | Catches `alg:none`, IDOR headers, timing leaks, fail-open quotas |
| Multi-file payment/ledger/migration invariants | **Yes** (`/critic-refine deep`) | ~3x–4x tokens via sub-agent *(not live-benchmarked)* | Eliminates confirmation bias via Zero-Context Blind Audit |
| Routine CRUD endpoints, copy edits, formatting | **No** | 0x (skipped) | Overhead outweighs risk; `alwaysApply: false` keeps this off |
| Trivial single-file refactors or direct Q&A | **No** | 0x (skipped) | Direct single-pass response is faster and cleaner |
| Standalone word `deep` in an unrelated prompt | **No** | 0x (skipped) | `deep` is only a modifier paired with `critic-refine` |

---

## Key Upgrades in v2.0.0

### 1. Codebase Grounding Before Blueprinting
In Phase 1, the Generator inspects local manifests/lockfiles (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`) and target files before drafting so library APIs and signatures come from the repo, not memory.

### 2. Severity Tiers, Anti-Theater & Judge Veto
- Findings use constrained categories (`Security | Concurrency | Performance | Reliability | Edge-Case | Architecture`) and severities (`[BLOCKER]`, `[MAJOR]`, `[NIT]`).
- If fewer than 3 real flaws exist, the Critic documents **Checked & Cleared** vectors instead of inventing fake issues.
- The Judge can veto over-engineered `[NIT]`/`[MAJOR]` suggestions (`Rejected [NIT/MAJOR]: <reason>`), and may **never veto a `[BLOCKER]`** unless it disproves the trigger with concrete evidence.

### 3. Tool-Grounded Verification & Calibrated Deductive Rubric
Confidence starts at **100** (floor **0**) and requires printing the exact arithmetic equation:
- **`0 pts`**: `Tool-Verified (<exact commands run>)` — compiled, executed, or unit tests passed when executable code is produced.
- **`-8 pts`**: `Static-Only (<exact commands run>)` — linter/typechecker only, no runtime execution or tests.
- **`-15 pts`**: `Mental-Only (no exec env)` — Mental Dry-Run fallback only.
- **`-10 pts`**: Per unverified external API/library signature not checked against lockfiles/codebase.
- **`-10 pts`**: Per critical edge case delegated to the caller without guardrails.
- **`-5 pts`**: Per unverified environment or infrastructure assumption.
- **`-5 pts`**: Per non-isolated critical external dependency (missing timeout, retry bound, or circuit breaker).

### 4. Polymorphic Focus Modes (`mode:<focus>`)
Steer ~80% of the Critic's inspection effort onto one axis:
- `mode:security` — injection, auth/tenant bypass, SSRF, timing side-channels, unpinned crypto, secret leaks
- `mode:performance` — allocations, hidden `O(n^2)` loops, lock contention, N+1 queries, batching
- `mode:low-latency` — P99 tail latency, blocking event-loop I/O, zero-copy paths, pooling/timeouts
- `mode:cost` — token/API call volume, egress, unbounded retries, caching tiers, compute footprint

---

## Installation

All harness adapters are generated directly from canonical [`SKILL.md`](SKILL.md) via [`scripts/build_adapters.py`](scripts/build_adapters.py).

### Hermes Agent
Install [`SKILL.md`](SKILL.md) into your Hermes skills directory:
```bash
mkdir -p ~/.hermes/skills/software-development/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o ~/.hermes/skills/software-development/critic-refine/SKILL.md
```

### Claude Code
Install [`adapters/claude-code/critic-refine.md`](adapters/claude-code/critic-refine.md) as a project or user slash command (supports `$ARGUMENTS` and `Task` sub-agent isolation):
```bash
mkdir -p .claude/commands
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/claude-code/critic-refine.md \
  -o .claude/commands/critic-refine.md
```

### Cursor
Install [`adapters/cursor/critic-refine.mdc`](adapters/cursor/critic-refine.mdc) as a scoped Cursor rule (`alwaysApply: false`, `Simulated Isolation` deep fallback):
```bash
mkdir -p .cursor/rules
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/cursor/critic-refine.mdc \
  -o .cursor/rules/critic-refine.mdc
```

---

## Usage Examples

**Standard Adversarial Audit:**
```text
/critic-refine Design an idempotent webhook ingestion worker in Python using Redis Streams that survives mid-batch crashes and worker retries.
```

**Security-Focused Audit (`mode:security`):**
```text
/critic-refine mode:security Write a multi-tenant JWT + API key validation middleware with Redis rate-limiting.
```

**Multi-File Blind Sub-Agent Audit (`deep` paired with `/critic-refine`):**
```text
/critic-refine deep Audit and refactor our payment reconciliation pipeline across webhook_handler.py, ledger.py, and retry_queue.py.
```

---

## Empirical Before/After Benchmarks (`examples/`)

Both case studies run out-of-the-box using **Python 3 standard library only** (no Docker or live Redis server required). Every test suite reproduces real defects/exploits on `baseline.py` and proves `validated.py` blocks or handles them safely.

| Case Study | Defects / Exploits Caught | Baseline vs. Validated Caveat | Files |
|---|---|---|---|
| [01 — Idempotent Webhook Worker](examples/01-idempotent-webhook-worker/README.md) | Non-atomic `GET` TOCTOU race, premature `XACK` dropping events, missing DLQ on poison pills, unsafe stale-lease deletion | Provides overlap guard + crash recovery; post-handler `SIGKILL` before `SET DONE` remains *at-least-once* after `lease_ttl` unless downstream honors `event_id` idempotency | [`baseline.py`](examples/01-idempotent-webhook-worker/baseline.py) · [`validated.py`](examples/01-idempotent-webhook-worker/validated.py) · [`test_comparison.py`](examples/01-idempotent-webhook-worker/test_comparison.py) |
| [02 — Multi-Tenant Auth Middleware](examples/02-multitenant-auth-middleware/README.md) | `alg: none` & `RS256` JWT forgery, cross-tenant `X-Tenant-ID` IDOR, plaintext `==` key check, silent fail-open rate limiter on Redis outage | Default `fail_open=False` returns `503` on Redis outage (prioritizes quota/tenant integrity over availability; configurable per route) | [`baseline.py`](examples/02-multitenant-auth-middleware/baseline.py) · [`validated.py`](examples/02-multitenant-auth-middleware/validated.py) · [`test_comparison.py`](examples/02-multitenant-auth-middleware/test_comparison.py) |

**Reproduce all 11 benchmark assertions locally:**
```bash
python -m unittest discover -s examples -p "test_*.py" -v
```
*(Discovers both suites cleanly via [`examples/test_suite.py`](examples/test_suite.py); also compatible with `pytest examples -v`.)*

---

## Strict Output Contract

Every response under `critic-refine` v2.0.0 is delivered in the **user's language**, omits Draft v1, and contains 4 deterministic blocks:
1. **Audit Report (`Persona` | `Audit Mode: Isolated Sub-Agent | Simulated Isolation | Standard`)** — Severity-tagged findings (`[BLOCKER|MAJOR|NIT]`), Judge vetoes (`Rejected [NIT/MAJOR]`), and `Checked & Cleared` vectors when `< 3` flaws exist.
2. **Trade-offs (Judge)** — Explicit `[Privileged Axis] vs [Sacrificed Axis]` operational impact.
3. **Validated Solution (Production-Ready)** — Complete, typed, error-handled implementation.
4. **Confidence Score & Residual Risks (Judge)** — Exact arithmetic equation (`/100`), `Verification Status` (`Tool-Verified (<exact commands run>)` | `Static-Only (<exact commands run>)` | `Mental-Only (no exec env)`), and 2 production monitoring alerts.

---

## Local Development & Validation

Never edit `adapters/` manually—regenerate them from [`SKILL.md`](SKILL.md) and run the zero-dependency validator before committing:

```bash
# Regenerate Claude Code and Cursor adapters from SKILL.md
python scripts/build_adapters.py

# Verify adapters are in sync (non-zero exit on drift)
python scripts/build_adapters.py --check

# Validate YAML frontmatter, line budget, modes, rubric, docs paths, and LF endings
python scripts/validate_skill.py
```

See [`CHANGELOG.md`](CHANGELOG.md) for full release history.

## License
MIT © [Manny Ruesch](LICENSE)
