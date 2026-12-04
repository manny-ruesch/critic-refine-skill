# Critic-Refine Skill (v2.1.0)

> **Stop coding agents from shipping silent TOCTOU races, `alg: none`/SSRF bypasses, or fabricated `"I ran mypy/tests"` claims.** `critic-refine` runs **Claude Code**, **Cursor**, **Hermes Agent**, and **OpenCode** through a 3-tier **Generator -> Polymorphic Critic -> Judge** loop backed by a deductive confidence rubric and an observed-stdout verification gate.

[![Version](https://img.shields.io/badge/version-2.1.0-amber.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agents](https://img.shields.io/badge/Agents-Hermes%20%7C%20Claude%20Code%20%7C%20Cursor%20%7C%20OpenCode-bronze.svg)](SKILL.md)
[![CI](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml)

![Critic-Refine v2.1.0 Isometric Architecture Schema](cover.png)

**Zero-dependency & empirically benchmarked:** A single canonical 84-line [`SKILL.md`](SKILL.md) syncs deterministically into agent adapters via [`scripts/build_adapters.py`](scripts/build_adapters.py) ([CI-verified](.github/workflows/ci.yml) on Linux and Windows, Python 3.10 & 3.12). Inspect the [11 before/after exploit tests](examples/) and the [168-run live A/B/C benchmark](benchmarks/REPORT.md) — including the honest finding that API-only lite models without shell tools regress (`20.5%–30.8%` vs baseline on `gemini-3.5-flash-lite`), confirming why tool-grounded verification matters.

---

## The Problem: First-Draft Sycophancy & Critic Theater

When an LLM or coding agent writes concurrent workers, auth middleware, or distributed migrations in a single pass, two failure patterns dominate:
1. **Retroactive Rationalization:** The model commits to an architecture in the first 150 tokens and spends its self-review defending why it is "production-ready."
2. **Critic Theater (Artificial Flaw Quotas):** Naive self-critique prompts with fixed flaw quotas force models to invent speculative nits or pile on defensive complexity where simple code was already sound.

`critic-refine` v2.1.0 solves both: it grounds generation in your actual codebase, grades real defects by severity (`[BLOCKER]` / `[MAJOR]` / `[NIT]`), empowers the Judge to preserve contracts and veto over-engineering (while protecting `[BLOCKER]` findings), and gates confidence scores on **observed tool-verified execution**.

---

## How `critic-refine` v2.1.0 Works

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

`critic-refine` trades extra reasoning latency and token spend for defect interception. Do **not** enable it globally on routine tasks or run it without execution tools on lightweight models.

| Task Type | Trigger `critic-refine`? | Measured API-Only Overhead *(see [`benchmarks/REPORT.md`](benchmarks/REPORT.md))* | Why |
|---|---|---|---|
| Concurrency, distributed queues, locks, idempotency | **Yes** (Auto / Explicit + CLI tools) | `~2.1x–2.3x` median output tokens (`592 -> 1,233–1,347`); `~1.0x–1.2x` LOC ratio *(interactive CLI runs with tool loops vary by test suite)* | Catches TOCTOU races, unsafe ACKs, and stale-lease bugs |
| Auth, JWT/HMAC verification, multi-tenant isolation | **Yes** (Auto / `mode:security` + CLI tools) | `~2.1x–2.3x` median output tokens; `~1.0x–1.2x` LOC ratio on `gemini-3.5-flash-lite` | Catches `alg:none`, IDOR headers, timing leaks, fail-open quotas |
| Multi-file payment/ledger/migration invariants | **Yes** (`/critic-refine deep` + CLI tools) | Multi-agent sub-agent budget (varies by codebase and test suite) | Eliminates confirmation bias via Zero-Context Blind Audit |
| API-only / chat-only runs on lightweight non-thinking models without shell execution tools | **No** *(Empirical Boundary)* | `20.5%–30.8%` regression rate vs baseline (`gemini-3.5-flash-lite`, `n=42`) | Unverified import/syntax/scratchpad glitches (`NameError`, `SyntaxError`, `AttributeError`) demonstrate why `critic-refine` relies on tool-grounded execution |
| Routine CRUD endpoints, copy edits, formatting | **No** | 0x (skipped) | Overhead outweighs risk; `alwaysApply: false` keeps this off |
| Trivial single-file refactors or direct Q&A | **No** | 0x (skipped) | Direct single-pass response is faster and cleaner |
| Standalone word `deep` in an unrelated prompt | **No** | 0x (skipped) | `deep` is only a modifier paired with `critic-refine` |

---

## Key Upgrades in v2.1.0

### 1. Codebase Grounding Before Blueprinting
In Phase 1, the Generator inspects local manifests/lockfiles (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`) and target files before drafting so library APIs and signatures come from the repo, not memory.

### 2. Severity Tiers, Anti-Theater & Judge Veto
- Findings use constrained categories (`Security | Concurrency | Performance | Reliability | Edge-Case | Architecture`) and severities (`[BLOCKER]`, `[MAJOR]`, `[NIT]`).
- If fewer than 3 real flaws exist, the Critic documents **Checked & Cleared** vectors instead of inventing fake issues.
- The Judge can veto over-engineered `[NIT]`/`[MAJOR]` suggestions (`Rejected [NIT/MAJOR]: <reason>`), must enforce **Contract Preservation** (rejecting speculative fixes that alter requested signatures/return semantics), and may **never veto a `[BLOCKER]`** unless it disproves the trigger with concrete evidence.

### 3. Tool-Grounded Verification & Evidence Gate (`v2.1.0`)
Confidence starts at **100** (floor **0**), prohibits claiming `Tool-Verified` or `Static-Only` unless command stdout/exit code was observed in the current session, and requires printing the exact arithmetic equation:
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

## Empirical Benchmark (`benchmarks/`)

We built a zero-dependency stdlib A/B/C benchmark harness ([`benchmarks/`](benchmarks/REPORT.md)) across **14 calibrated Python 3.10+ tasks** (`12` adversarial across `concurrency`, `security`, `performance`, `edge_case` + `2` `control` tasks) and executed **168 live API-only calls** (`126` in `v2.0.0` + `42` in `v2.1.0-rc`) on `gemini-3.5-flash-lite` (`temperature=0.2`, `n=3` runs per `(task, arm)`, zero shell/execution tools).

| Arm / Version | Happy Pass@1 | Security Full Pass@1 | Full Pass@1 | Regression Rate vs Arm A | `Mental-Only` Status Honesty | Median Output Tokens |
|---|---|---|---|---|---|---|
| **Arm A** (Baseline) | `92.9% (39/42)` | `66.7% (6/9)` | `69.0% (29/42)` | `0.0%` *(baseline)* | — | `592` |
| **Arm B** (Naive Self-Review) | `88.1% (37/42)` | `55.6% (5/9)` | `61.9% (26/42)` | `12.8% (5/39)` | — | `582` |
| **Arm C (`v2.0.0`)** | `83.3% (35/42)` | `44.4% (4/9)` | `66.7% (28/42)` | `20.5% (8/39)` | `0.0% (0/42)` | `1233` |
| **Arm C (`v2.1.0-rc`)** | `81.0% (34/42)` | `66.7% (6/9)` | `57.1% (24/42)` | `30.8% (12/39)` | `76.2% (32/42)` *(strict `-15 pts` math: `9.5%`)* | `1347` |

**Three factual takeaways from the raw logs:**
1. **Verification Evidence Gate (`v2.0.0 -> v2.1.0-rc`):** Prohibiting ungrounded `Tool-Verified` / `Static-Only` claims and replacing the `Static-Only: mypy` example lifted `Mental-Only` status honesty from **`0.0% (0/42)` to `76.2% (32/42)`** (strict `-15 pts` arithmetic subtraction remained `9.5% (4/42)` on the lite model).
2. **Contract Preservation Guard (`v2.0.0 -> v2.1.0-rc`):** Rejecting speculative signature/stdlib mutations lifted `security` `Full Pass@1` from **`44.4% (4/9)` to `66.7% (6/9)`** (`02_safe_archive_extract` `0/3 -> 2/3`) and made Arm C `v2.1.0-rc` the only arm to solve `12_dst_recurring_scheduler` (`2/3` vs `0/3` across A, B, and C `v2.0.0`).
3. **Operational Boundary Proved:** Without runtime tools, a lightweight non-thinking model (`gemini-3.5-flash-lite`, `thinking_tokens=0`) suffers syntax/import/scratchpad glitches (`NameError`, `SyntaxError`, `AttributeError`, mid-code `pass` stubs) that a 0.2s `py_compile`/unittest tool loop catches immediately — validating the tool-grounded CLI architecture.

- **Full Report & Raw Logs:** [`benchmarks/REPORT.md`](benchmarks/REPORT.md) · [`gemini-3.5-flash-lite_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl) · [`gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl)
- **Run offline calibration & harness suite (0 API calls):**
  ```bash
  python -B -m unittest benchmarks/test_harness.py -v
  ```
- **Run live A/B/C evaluation against your provider:**
  ```bash
  python -B benchmarks/run_eval.py --provider gemini --model gemini-3.5-flash-lite --runs 3
  ```
- **Security Note:** [`benchmarks/sandbox.py`](benchmarks/sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run [`benchmarks/run_eval.py`](benchmarks/run_eval.py) inside a `--network=none` container when evaluating untrusted third-party models.

---

## Strict Output Contract

Every response under `critic-refine` v2.1.0 is delivered in the **user's language**, omits Draft v1, and contains 4 deterministic blocks:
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
