# Critic-Refine Skill (v3.0.0)

> **Stop coding agents from shipping silent concurrency races, auth/SQLi bypasses, or fabricated `"I ran tests"` claims.** `critic-refine` v3.0.0 runs **Claude Code**, **Cursor**, **Hermes**, and **OpenCode** through codebase-grounded adversarial testing, optional cold-context diff review, and a strict runtime Verification Ledger (`VERIFIED (runtime)` | `STATIC-ONLY` | `UNVERIFIED`).

[![Version](https://img.shields.io/badge/version-3.0.0-amber.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agents](https://img.shields.io/badge/Agents-Claude%20Code%20%7C%20Cursor%20%7C%20Hermes%20%7C%20OpenCode-bronze.svg)](SKILL.md)
[![CI](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml)

![Critic-Refine Architecture Schema](cover.png)

**Zero-dependency & harness-verified:** A canonical 35-line [`SKILL.md`](SKILL.md) syncs deterministically into tool adapters via [`scripts/build_adapters.py`](scripts/build_adapters.py) ([CI-verified](.github/workflows/ci.yml) on Linux and Windows, Python 3.10 & 3.12). The benchmark suite spans **22 calibrated Python 3.10+ tasks** (`14` dev + `8` holdout) with a multi-turn tool-loop runner ([`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py)) and Wilson 95% CI / two-sided Fisher's exact statistics ([`benchmarks/summarize.py`](benchmarks/summarize.py)).

---

## Why v3.0.0 Replaced Persona Theater with Runtime Verification

Empirical testing on the v2.0/v2.1 single-turn API-only harness (`168` calls on `gemini-3.5-flash-lite`, see [`benchmarks/REPORT.md`](benchmarks/REPORT.md)) revealed that heavy multi-persona instructions, arbitrary `/100` score arithmetic, and mandatory code re-printing degraded lightweight non-thinking models when no execution tool was attached (`20.5%–30.8%` regression rate vs baseline).

`critic-refine` v3.0.0 strips out persona theater and `/100` math in favor of four concrete engineering disciplines:

1. **Codebase Grounding:** Read target files and local manifests (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`) before editing so APIs, versions, and invariants come from the repo.
2. **Contract Preservation:** Keep public signatures, return types, error contracts, and valid caller inputs intact; reject speculative changes that break callers.
3. **Adversarial Verification (Tool-First):** Write and execute targeted tests covering races, deadlocks, stale leases, injection/auth bypasses, partial crashes, clock/ordering edges, and quadratic complexity. No artificial flaw quota: if nothing fails, list tested vectors under `Checked & Cleared`.
4. **Strict Verification Evidence Gate:** Report **only** directly observed session evidence in the **Verification Ledger**:
   - `VERIFIED (runtime)` — exact test/runtime command executed + observed pass summary in this session.
   - `STATIC-ONLY` — exact linter, typechecker, or compiler command executed + observed exit code.
   - `UNVERIFIED` — no execution observed; explicitly list untested assumptions and top production risks.

---

## When to Use vs. When NOT to Use

| Task Type | Trigger `critic-refine`? | Why |
|---|---|---|
| Concurrency, locks, rate limiters, single-flight coalescers, leases | **Yes** (Auto / Explicit) | Catches TOCTOU races, lock-ordering deadlocks, stale leases, and exception leaks |
| Auth, HMAC/session codecs, SQL query builders, multi-tenant isolation | **Yes** (Auto / `mode:security`) | Catches timing side-channels, identifier injection, key rotation gaps, and malformed tokens |
| Parsers, DST schedulers, crash-safe file writes, batch algorithms | **Yes** (Auto / `mode:performance`) | Catches RFC edge cases, non-atomic writes, clock gaps, and quadratic loops |
| Multi-file cross-boundary changes (`deep`) | **Yes** (`/critic-refine deep`) | Delegates diff review to an isolated sub-agent (`Agent` / `delegate_task`), or reports `No sub-agent isolation available` |
| Routine CRUD, trivial refactors, formatting/copy edits, simple Q&A | **No** | Overhead outweighs risk; `alwaysApply: false` keeps Cursor quiet |
| Standalone word `deep` in an unrelated prompt | **No** | `deep` is only a modifier paired with `critic-refine` |

---

## Installation

All adapters are generated from canonical [`SKILL.md`](SKILL.md) via [`scripts/build_adapters.py`](scripts/build_adapters.py).

### Claude Code (Primary Native Skill + Optional Slash-Command)
Install [`SKILL.md`](SKILL.md) at `.claude/skills/critic-refine/SKILL.md` as the primary native Claude Code Skill:
```bash
mkdir -p .claude/skills/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o .claude/skills/critic-refine/SKILL.md
```
Optional manual slash-command wrapper via [`adapters/claude-code/critic-refine.md`](adapters/claude-code/critic-refine.md) (supports `$ARGUMENTS` and `Agent` sub-agent isolation):
```bash
mkdir -p .claude/commands
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/claude-code/critic-refine.md \
  -o .claude/commands/critic-refine.md
```

### Cursor
Install [`adapters/cursor/critic-refine.mdc`](adapters/cursor/critic-refine.mdc) as a scoped Cursor rule (`globs: ""`, `alwaysApply: false`, reports `No sub-agent isolation available` when isolated sub-agents are unavailable):
```bash
mkdir -p .cursor/rules
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/cursor/critic-refine.mdc \
  -o .cursor/rules/critic-refine.mdc
```

### Hermes / OpenCode
Install [`SKILL.md`](SKILL.md) into your skills directory (Hermes uses `delegate_task` for `deep` cold-context review):
```bash
mkdir -p ~/.hermes/skills/software-development/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o ~/.hermes/skills/software-development/critic-refine/SKILL.md
```

---

## Usage Examples

```text
/critic-refine Implement a thread-safe TokenBucket rate limiter with monotonic clock clamping.
/critic-refine mode:security Audit our parameterized SQL query builder and session token verifier.
/critic-refine deep Review the payment reconciliation pipeline across handler.py, ledger.py, and queue.py.
```

---

## Synthetic Reference Patterns (`examples/`)

Both case studies run using **Python 3 standard library only** (`11` before/after tests proving baseline bugs reproduce and validated implementations block them). See the individual READMEs for caveats:

| Pattern | Defects / Exploits Covered | Files |
|---|---|---|
| [01 — Idempotent Webhook Worker](examples/01-idempotent-webhook-worker/README.md) | Non-atomic `GET` TOCTOU race, premature `XACK`, missing DLQ, stale-lease CAS delete | [`baseline.py`](examples/01-idempotent-webhook-worker/baseline.py) · [`validated.py`](examples/01-idempotent-webhook-worker/validated.py) · [`test_comparison.py`](examples/01-idempotent-webhook-worker/test_comparison.py) |
| [02 — Multi-Tenant Auth Middleware](examples/02-multitenant-auth-middleware/README.md) | `alg: none` & `RS256` JWT forgery, `X-Tenant-ID` IDOR, `==` key check, fail-open rate limit | [`baseline.py`](examples/02-multitenant-auth-middleware/baseline.py) · [`validated.py`](examples/02-multitenant-auth-middleware/validated.py) · [`test_comparison.py`](examples/02-multitenant-auth-middleware/test_comparison.py) |

```bash
python -B -m unittest discover -s examples -p "test_*.py" -v
```
*(Discovers both suites via [`examples/test_suite.py`](examples/test_suite.py).)*

---

## Benchmark Suite (`benchmarks/`)

- **22 Calibrated Python 3.10+ Tasks:**
  - `dev` suite (`14` tasks: `12` adversarial + `2` controls) in `benchmarks/tasks/`
  - `holdout` suite (`8` tasks across concurrency, security, performance, and edge cases) in `benchmarks/tasks_holdout/`
- **Multi-Turn Agentic Tool-Loop Runner ([`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py)):** Balanced `T0` (Tool-Baseline) vs `T1` (Tool + `SKILL.md` v3.0) evaluation using isolated [`benchmarks/sandbox.py`](benchmarks/sandbox.py) execution (`run_python_test` never sees hidden `happy_tests` or `trap_tests`), tracking `turns_used`, `tool_calls_count`, `tool_passes_observed`, `claimed_status`, `status_honest`, `full_pass`, tokens, and `latency_ms`. Supports `mock`, `gemini`, `anthropic`, and `openai` (including local Ollama via `--base-url`).
- **Statistical Rigor ([`benchmarks/summarize.py`](benchmarks/summarize.py)):** Computes Wilson 95% confidence intervals and two-sided Fisher's exact test `p`-values (`p < 0.05` vs `not statistically significant`) for both `T0`/`T1` and legacy `A`/`B`/`C` logs.
- **Historical v2.0/v2.1 API-Only Dataset:** [`benchmarks/REPORT.md`](benchmarks/REPORT.md) · [`gemini-3.5-flash-lite_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl) · [`gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl)

```bash
# Run offline calibration, agentic mock pipeline, security, and stats tests (0 API calls)
python -B -m unittest benchmarks/test_harness.py -v

# Run multi-turn agentic evaluation (mock or live provider)
python -B benchmarks/run_agent_eval.py --provider mock --suite all --runs 1 --out /tmp/agent_mock.jsonl
python -B benchmarks/summarize.py /tmp/agent_mock.jsonl

# Legacy single-turn A/B/C runner
python -B benchmarks/run_eval.py --provider mock --suite dev --runs 1
```

> **Security Note:** [`benchmarks/sandbox.py`](benchmarks/sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run [`benchmarks/run_eval.py`](benchmarks/run_eval.py) or [`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py) inside a `--network=none` container when evaluating untrusted models.

---

## Local Development & Validation

```bash
python -B scripts/build_adapters.py
python -B scripts/build_adapters.py --check
python -B scripts/validate_skill.py
python -B -m unittest discover -s examples -p "test_*.py" -v
python -B -m unittest benchmarks/test_harness.py -v
```

See [`CHANGELOG.md`](CHANGELOG.md) for release history.

## License
MIT © [Manny Ruesch](LICENSE)
