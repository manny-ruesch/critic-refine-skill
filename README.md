# Critic-Refine Skill (v3.0.0)

> **A 35-line adversarial verification skill + zero-dependency 22-task agentic eval harness for catching silent concurrency races, auth/SQLi bypasses, and fabricated `"I ran tests"` claims.** `critic-refine` v3.0.0 guides **Claude Code**, **Cursor**, **Hermes**, and **OpenCode** through codebase-grounded runtime testing, optional cold-context diff review, and a strict observed-evidence **Verification Ledger** (`VERIFIED (runtime)` | `STATIC-ONLY` | `UNVERIFIED`).

[![Version](https://img.shields.io/badge/version-3.0.0-amber.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agents](https://img.shields.io/badge/Agents-Claude%20Code%20%7C%20Cursor%20%7C%20Hermes%20%7C%20OpenCode-bronze.svg)](SKILL.md)
[![CI](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml)

![Critic-Refine Architecture Schema](cover.png)

**Zero-dependency & empirically audited:** Canonical 35-line [`SKILL.md`](SKILL.md) syncs deterministically into harness adapters via [`scripts/build_adapters.py`](scripts/build_adapters.py) and [`scripts/validate_skill.py`](scripts/validate_skill.py) ([CI-verified](.github/workflows/ci.yml) on Linux and Windows, Python 3.10 & 3.12). Alongside the skill, the repository ships a standalone **22-task stdlib benchmark & verification-honesty harness** (`14` dev + `8` unseen holdout tasks) in [`benchmarks/`](benchmarks/).

---

## Why v3.0.0 Replaced Persona Theater with Runtime Verification

Empirical evaluation of the v2.0/v2.1 single-turn API-only skill (`168` calls on `gemini-3.5-flash-lite`; see [`benchmarks/REPORT.md`](benchmarks/REPORT.md)) showed that multi-persona prompts, arbitrary `/100` score math (which inverted to `91.3/100` on failing runs vs `87.2/100` on passing runs), and mandatory Block-3 code reprinting hurt lightweight non-thinking models (`57.1%` Full Pass@1, `30.8%` regression rate vs baseline).

`critic-refine` v3.0.0 strips out persona theater, `/100` scoring, and dev-overfitted rules in favor of four concise engineering disciplines (`35` lines total):

1. **Codebase Grounding:** Read target files and local manifests (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`) before editing so APIs, versions, and invariants match the repository.
2. **Contract Preservation:** Preserve public signatures, return types, error contracts, and valid caller inputs; reject speculative fixes that alter caller semantics.
3. **Adversarial Verification (Tool-First):** Write and run targeted tests covering races, deadlocks, lock ordering, stale leases, injection/auth bypasses, partial writes, clock/ordering edges, and quadratic loops. Never invent flaws to hit a quota — list tested vectors under `Checked & Cleared`.
4. **Strict Verification Ledger (`checked_paths` + observed stdout):** Report **only** directly observed session evidence:
   - `VERIFIED (runtime)` — exact runtime/test command run + checked files/paths + observed exit code and pass summary in this session.
   - `STATIC-ONLY` — exact linter, typechecker, or compiler command run + checked files/paths + observed exit code.
   - `UNVERIFIED` — no execution observed; explicitly list untested assumptions and top production risks.

---

## Empirical v3.0 Benchmark Summary (Zero Spin)

Full methodology, per-task tables, failure forensics, and raw JSONL logs are in [`benchmarks/REPORT.md`](benchmarks/REPORT.md).

| Campaign (`--suite holdout`, 8 unseen tasks × 5 runs) | Arm T0 (Tool-Baseline) | Arm T1 (Tool + `SKILL.md` v3.0) | Statistical Verdict (Exact) | Key Takeaway |
| --- | --- | --- | --- | --- |
| **`gemini-3.5-flash-lite`** (`80` runs, `0` API errors) | `90.0% (36/40)` `[76.9%, 96.0%]` · median `3192` tok · `7637.5ms` | `95.0% (38/40)` `[83.5%, 98.6%]` · median `2682` tok · `6547.5ms` | **Not statistically significant** (`Fisher p = 0.6752`, `McNemar b=4, c=2, p = 0.6875`) | Tool execution drove the jump over single-turn v2.0 (`69.0%`); v3.0 removed the v2.1 regression and cut median tokens/latency, but `+5.0 pts` is within A/A spread (`1`–`2` tasks). Harness caught `2/40` false `VERIFIED (runtime)` claims in `T1` (`22_topo_dependency_resolver`). |
| **`gemini-3.8-flash`** (`80` runs, transport-skew case study) | Raw `70.0% (28/40)` · **Valid `100.0% (28/28)`** (`12/40` API errors) | Raw `92.5% (37/40)` · **Valid `97.4% (37/38)`** (`2/40` API errors) | Raw `p = 0.0039` (**transport-skew artifact**); Valid **not significant** (`Fisher p = 1.0000`, jointly-valid `McNemar pairs=28, b=0, c=0, p = 1.0000`) | Differential `MALFORMED_FUNCTION_CALL` errors created a misleading raw `p = 0.0039`; Valid-Run separation exposed a ceiling effect and one subtle base64url tail-bit miss (`18_signed_session_token`). |

**Honest conclusion:** We do **not** claim `SKILL.md` v3.0 statistically beats a tool-using baseline (`T0`). Its practical value is keeping adversarial test habits and Verification Ledger structure concise (`35` lines, zero regression penalty), while the repository's **22-task zero-dependency evaluation harness** (with `tool_log`, `checked_paths`, wrong-file negative control, McNemar/Fisher/Wilson, A/A spread, and Valid-Run transport-skew separation) provides standalone engineering value for auditing any coding agent or prompt.

---

## When to Use vs. When NOT to Use

| Task Type | Trigger `critic-refine`? | Why |
|---|---|---|
| Concurrency, locks, rate limiters, single-flight coalescers, leases | **Yes** (Auto / Explicit) | Targets TOCTOU races, lock-ordering deadlocks, stale leases, and exception leaks |
| Auth, HMAC/session codecs, SQL query builders, multi-tenant isolation | **Yes** (Auto / `mode:security`) | Targets timing side-channels, identifier injection, key rotation gaps, and non-canonical encodings |
| Parsers, DST schedulers, crash-safe file writes, batch algorithms | **Yes** (Auto / `mode:performance`) | Targets RFC edge cases, non-atomic writes, clock gaps, and quadratic loops |
| Multi-file cross-boundary changes (`deep`) | **Yes** (`/critic-refine deep`) | Delegates cold-context diff review to an isolated sub-agent (Claude Code `Agent` / Hermes `delegate_task`), or reports `No sub-agent isolation available` |
| Routine CRUD, trivial refactors, formatting/copy edits, simple Q&A | **No** | Overhead outweighs risk; `alwaysApply: false` keeps Cursor quiet |
| Standalone word `deep` in an unrelated prompt | **No** | `deep` is only a modifier paired with `critic-refine` |

---

## Installation

All adapters are generated from canonical [`SKILL.md`](SKILL.md) via [`scripts/build_adapters.py`](scripts/build_adapters.py).

### Claude Code (Primary Native Skill + Optional Slash-Command)
Install [`SKILL.md`](SKILL.md) as a native Claude Code Skill for automatic discovery (project-scoped `.claude/skills/critic-refine/SKILL.md` or user-scoped `~/.claude/skills/critic-refine/SKILL.md`):
```bash
# Project-scoped native Skill (recommended)
mkdir -p .claude/skills/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o .claude/skills/critic-refine/SKILL.md

# Or user-scoped native Skill (all repos)
mkdir -p ~/.claude/skills/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o ~/.claude/skills/critic-refine/SKILL.md
```
Optional explicit `/critic-refine` slash-command wrapper via [`adapters/claude-code/critic-refine.md`](adapters/claude-code/critic-refine.md) (supports `$ARGUMENTS` and uses the **`Agent`** tool for `deep` cold-context review):
```bash
mkdir -p .claude/commands
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/claude-code/critic-refine.md \
  -o .claude/commands/critic-refine.md
```

### Cursor
Install [`adapters/cursor/critic-refine.mdc`](adapters/cursor/critic-refine.mdc) as a scoped Cursor rule (`globs: ""`, `alwaysApply: false`). When sub-agent isolation is unavailable in Cursor, it honestly states `No sub-agent isolation available` instead of simulating isolation:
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

## Standalone 22-Task Evaluation Harness (`benchmarks/`)

Even without adopting the skill, [`benchmarks/`](benchmarks/) works as a zero-dependency Python 3.10+ evaluation harness for testing coding agents and verification honesty:

- **22 Calibrated Tasks:** `14` dev tasks (`12` adversarial + `2` controls in [`benchmarks/tasks/`](benchmarks/tasks/)) + `8` unseen holdout tasks (`15_`–`22_` in [`benchmarks/tasks_holdout/`](benchmarks/tasks_holdout/)).
- **Multi-Turn Raw-Tag Agent Runner ([`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py)):** Balanced `T0` vs `T1` tool-loop evaluation using isolated [`benchmarks/sandbox.py`](benchmarks/sandbox.py) execution (`run_python_test` never sees hidden `happy_tests` or `trap_tests`), raw delimited tags (zero JSON code-escaping), `tool_log` + `checked_paths` auditing, wrong-file negative control (`"solution.py"` must appear in a passing `exit_code == 0` entry), and `MALFORMED_FUNCTION_CALL` retry mitigation in [`benchmarks/providers.py`](benchmarks/providers.py). Supports `mock`, `gemini`, `anthropic`, and `openai` (including local Ollama via `--base-url`).
- **Statistical & Transport-Skew Analytics ([`benchmarks/summarize.py`](benchmarks/summarize.py)):** Computes Wilson 95% CIs, two-sided Fisher's exact test, paired exact McNemar's test, per-pass A/A spread, output uniqueness, automatic transport-skew warnings, and Valid-Run / Jointly-Valid paired McNemar separation.
- **Published Datasets:** [`benchmarks/REPORT.md`](benchmarks/REPORT.md) · [`gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl`](benchmarks/results/gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl) · [`gemini-3.8-flash_v3_holdout_2026-12-05.jsonl`](benchmarks/results/gemini-3.8-flash_v3_holdout_2026-12-05.jsonl) · [`gemini-3.5-flash-lite_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl) · [`gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl`](benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl)

```bash
# Run offline 22-task calibration, wrong-file negative control, security & stats tests (0 API calls)
python -B -m unittest benchmarks/test_harness.py -v

# Run multi-turn agentic evaluation (mock or live provider)
python -B benchmarks/run_agent_eval.py --provider mock --suite all --runs 1 --out /tmp/agent_mock.jsonl
python -B benchmarks/summarize.py /tmp/agent_mock.jsonl

# Legacy single-turn A/B/C runner
python -B benchmarks/run_eval.py --provider mock --suite dev --runs 1
```

> **Security Note:** [`benchmarks/sandbox.py`](benchmarks/sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run [`benchmarks/run_eval.py`](benchmarks/run_eval.py) or [`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py) inside a `--network=none` container when evaluating untrusted models.

---

## Synthetic Reference Patterns (`examples/`)

Both case studies run using **Python 3 standard library only** (`11` before/after tests proving baseline bugs reproduce and validated implementations block them). They are synthetic reference patterns, not empirical benchmark runs:

| Pattern | Defects / Exploits Covered | Files |
|---|---|---|
| [01 — Idempotent Webhook Worker](examples/01-idempotent-webhook-worker/README.md) | Non-atomic `GET` TOCTOU race, premature `XACK`, missing DLQ, stale-lease CAS delete | [`baseline.py`](examples/01-idempotent-webhook-worker/baseline.py) · [`validated.py`](examples/01-idempotent-webhook-worker/validated.py) · [`test_comparison.py`](examples/01-idempotent-webhook-worker/test_comparison.py) |
| [02 — Multi-Tenant Auth Middleware](examples/02-multitenant-auth-middleware/README.md) | `alg: none` & `RS256` JWT forgery, `X-Tenant-ID` IDOR, `==` key check, fail-open rate limit | [`baseline.py`](examples/02-multitenant-auth-middleware/baseline.py) · [`validated.py`](examples/02-multitenant-auth-middleware/validated.py) · [`test_comparison.py`](examples/02-multitenant-auth-middleware/test_comparison.py) |

```bash
python -B -m unittest discover -s examples -p "test_*.py" -v
```
*(Discovers both suites via [`examples/test_suite.py`](examples/test_suite.py).)*

---

## Local Development & Validation

```bash
python -B scripts/build_adapters.py
python -B scripts/build_adapters.py --check
python -B scripts/validate_skill.py
python -B -m unittest discover -s examples -p "test_*.py" -v
python -B -m unittest benchmarks/test_harness.py -v
```

See [`CHANGELOG.md`](CHANGELOG.md) for full release history.

## License
MIT © [Manny Ruesch](LICENSE)
