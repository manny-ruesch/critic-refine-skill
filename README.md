# Critic-Refine Skill (v4.2.0)

> **A hash-bound deterministic verification gate (`hooks/verification_gate.py`) + lean 37-line adversarial verification skill + zero-dependency multi-file canary benchmark (`benchmarks/`).** `critic-refine` v4.2.0 moves runtime verification enforcement out of prompt prose into fail-closed SHA-256 session telemetry (`VERIFIED (runtime)` | `STALE-PASS` | `FAILED (runtime)` | `STATIC-ONLY` | `UNVERIFIED`) for **Claude Code**, **Cursor**, **Hermes**, **OpenCode**, and standalone CI pipelines.

[![Version](https://img.shields.io/badge/version-4.2.0-amber.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-stone.svg)](LICENSE)
[![Agents](https://img.shields.io/badge/Agents-Claude%20Code%20%7C%20Cursor%20%7C%20Hermes%20%7C%20OpenCode-bronze.svg)](SKILL.md)
[![CI](https://github.com/manny-ruesch/critic-refine-skill/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

![Critic-Refine Architecture Schema](cover.png)

**Zero-dependency & empirically audited:** Canonical 37-line [`SKILL.md`](SKILL.md) syncs deterministically into harness adapters via [`scripts/build_adapters.py`](scripts/build_adapters.py) and [`scripts/validate_skill.py`](scripts/validate_skill.py) ([CI-verified](.github/workflows/ci.yml) on Linux and Windows, Python 3.10 & 3.12). Pre-registered architecture and falsification criteria live in [`docs/V4_SPEC.md`](docs/V4_SPEC.md); full zero-spin `v4.0.0` empirical findings live in [`benchmarks/REPORT_V4.md`](benchmarks/REPORT_V4.md) (historical `v2.x` & `v3.0.0` results in [`benchmarks/REPORT.md`](benchmarks/REPORT.md)).

---

## Primary Production Value-Add: Deterministic Verification Gate (`hooks/verification_gate.py`)

Prompt prose alone cannot stop coding agents from claiming `VERIFIED (runtime)` after editing a file post-test or ignoring a trailing failure (`25.0%` false claims even with `SKILL.md` v4.0 in live runs). [`hooks/verification_gate.py`](hooks/verification_gate.py) enforces verification deterministically with Python 3.10+ stdlib only:

- **5 Deterministic States & Flake Visibility:** `VERIFIED (runtime)` · `STALE-PASS` · `FAILED (runtime)` · `STATIC-ONLY` · `UNVERIFIED` — `FAILED (runtime)` covers any observed non-zero runtime test failure (including a trailing failure after an earlier pass, even on identical file hashes, while preserving prior passes in ledger history), `STALE-PASS` is strictly reserved for `target_hash_changed_after_pass` (post-test edits, deletions, or reverts with no subsequent failure), and `UNVERIFIED` covers missing/invalid evidence. On flaky `PASS -> FAIL -> PASS` recovery against identical file hashes, `verify` recovers to `VERIFIED (runtime)` (exit `0`) while surfacing `prior_runtime_failures` and `same_hash_flake_detected` in JSON output and CLI summary/stderr warnings.
- **Fail-Closed Union-Key SHA-256 Binding (Git & Non-Git):** Hashes modified tracked files and untracked non-ignored files (`rb`, POSIX relative paths). Outside Git (or when no explicit `--targets` or modified files exist), automatically falls back to hashing all repo-local `covered_paths` (`sys.modules` in `record` mode; AST import closure in `post-tool-use` mode) and **never** grants `VERIFIED (runtime)` on empty `target_hashes` (fails closed to `UNVERIFIED` / `empty_target_hashes`). During `verify`, checks the **sorted union** of `latest_passing_event["target_hashes"]` keys and current `required_targets` on disk, so editing 1 byte, deleting a tested file (`<missing>`), or running a partial/full `git checkout`/`git restore` back to `HEAD` after a green test downgrades the verdict to `STALE-PASS`.
- **Anti-Bypass Command Parsing & Transitive Coverage:** Rejects shell-chaining tricks (`|| true`, `; true`, subshells, `echo "pytest ..."`), rejects `Ran 0 tests`, caps static tools (`py_compile`/`ruff`/`mypy`/`pyright`/`flake8`) at `STATIC-ONLY`, verifies transitive target coverage (Python AST import closure in Hook mode, live `sys.modules` bootstrap tracker in CLI `record` mode), isolates session ledgers in `.critic-refine/sessions/<session_id>.jsonl`, and flags modified test files.

### Quickstart A — Claude Code Hooks (`PostToolUse` + `Stop --strict`)

Copy [`adapters/claude-code/hooks-settings.example.json`](adapters/claude-code/hooks-settings.example.json) into `.claude/settings.json` (or merge its `"hooks"` block):

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python -B hooks/verification_gate.py hook post-tool-use"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python -B hooks/verification_gate.py hook stop --strict"
          }
        ]
      }
    ]
  }
}
```
*(In [`adapters/claude-code/hooks-settings.example.json`](adapters/claude-code/hooks-settings.example.json), `Stop` runs `hook stop --strict` on every turn end and exits `2` to block completion if model prose claims `VERIFIED (runtime)` without matching non-stale SHA-256 session evidence.)*

### Quickstart B — Standalone Local / CI Wrapper (`record` + `verify`)

```bash
# 1. Record a runtime test command (captures exact sys.modules transitive coverage + target SHA-256)
python -B hooks/verification_gate.py record --session-id ci-build -- python -B -m unittest discover -s tests

# 2. Verify non-stale runtime proof before merge (exits 0 ONLY on VERIFIED (runtime))
python -B hooks/verification_gate.py verify --session-id ci-build --json
```

---

## Empirical v4.0.0 Benchmark Summary (Zero Spin)

Pre-registered protocol: [`docs/V4_SPEC.md`](docs/V4_SPEC.md) · Full report & forensics: [`benchmarks/REPORT_V4.md`](benchmarks/REPORT_V4.md) · Frozen dataset: `240/240` valid interleaved runs (`16` multi-file canary repos × `5` passes × `3` arms at equal `5`-call max budget on `gemini-3.5-flash-lite`, `$0.5928` complete archive / `$0.6379` total Phase 4 spend including pilot & pre-402 partials).

| Arm (`80` valid runs each, `0.0%` API errors) | Defect Catch Rate (`n=60`) | False-Alarm Rate (`n=20`, gate `<=25%`) | Balanced Acc | F1 | Public Reg (All Valid) | Gate Violations (`VERIFIED` Lies) | Mean Tokens / Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **T0** (Tool-Baseline) | 71.7% (43/60) `[59.2%, 81.5%]` | 10.0% (2/20) `[2.8%, 30.1%]` | 80.8% | 0.819 | 5.0% (4/80) | 20.0% (16/80) | `15,089` / `$0.1638` |
| **T1** (`SKILL.md` v4.0, same-context) | 75.0% (45/60) `[62.8%, 84.2%]` | 15.0% (3/20) `[5.2%, 36.0%]` | 80.0% | 0.833 | 2.5% (2/80) | 25.0% (20/80) | `18,254` / `$0.1952` |
| **T2** (Cold-Context Critic B Pipeline) | 73.3% (44/60) `[61.0%, 82.9%]` | **5.0% (1/20)** `[0.9%, 23.6%]` | **84.2%** | **0.838** | **1.2% (1/80)** | 22.5% (18/80) | `23,013` / `$0.2338` |

**Honest Hypothesis Verdicts:**
- **H1 (Deterministic Gate) — PASS:** `0/160` false `VERIFIED (runtime)` on full `v3.0.0` offline replay; intercepted **`22.5%` (`54/240`)** false `VERIFIED (runtime)` claims in live v4.0 runs (`52` `STALE-PASS`, `4` `UNVERIFIED`), including **`7/7` (`100.0%`)** of all public-test regressions as `STALE-PASS`.
- **H2 (Non-Ceiling Calibration) — PASS:** `T0` pilot caught `8/12` (`66.7%`) buggy canaries with `0/4` false alarms (`$0.0349`).
- **H3 (Cold-Context `T2` vs `T0`/`T1`) — NOT SIGNIFICANT:** All 3 primary paired McNemar comparisons yield Holm-Bonferroni **`p_adj = 1.0000`** (task-level `4,096` exact permutation `p ∈ [0.7500, 1.0000]`). Pre-registered `T1-ForcedReflect` ablation: **NOT TRIGGERED**. `T2` cut False Alarms (`5.0%`) and Public Regressions (`1.2%`) and led Balanced Accuracy (`84.2%`), with Critic B hitting `100%` precision (`8/8` `DEFECT` calls on real bugs, `0/20` semantic FP), at `+52.5%` tokens / `+42.7%` cost vs `T0`.
- **H4 (Patch Cleanliness) — PASS:** `T2` public regression rate `1.2%` vs `T0` `5.0%` (`delta = -3.8 pts`, well within the `<= +5.0 pts` guardrail).

*(Historical `v2.x` single-turn and `v3.0.0` 22-task single-file holdout evaluations are documented in [`benchmarks/REPORT.md`](benchmarks/REPORT.md).)*

---

## Lean 37-Line Skill (`SKILL.md` v4.2.0) & When to Use

[`SKILL.md`](SKILL.md) remains strictly concise (`37` lines, zero persona theater, zero `/100` scoring) and enforces four disciplines: **Codebase Grounding**, **Contract Preservation**, tool-first **Adversarial Verification (`Checked & Cleared`)**, and the 5-state **Strict Verification Evidence Gate** backed by `hooks/verification_gate.py`.

| Task Type | Trigger `critic-refine`? | Why |
|---|---|---|
| Concurrency, locks, rate limiters, single-flight coalescers, leases | **Yes** (Auto / Explicit) | Targets TOCTOU races, lock-ordering deadlocks, lost updates, and leaked leases |
| Auth, HMAC/session codecs, SQL query builders, multi-tenant isolation | **Yes** (Auto / `mode:security`) | Targets IDOR, path traversal, timing side-channels, and non-canonical encodings |
| Parsers, cache-aside stores, crash-safe writes, retry/pagination logic | **Yes** (Auto / `mode:performance`) | Targets partial writes, cursor ties, stale TTLs, retry amplification, and chunk boundaries |
| Multi-file cross-boundary changes (`deep`) | **Yes** (`/critic-refine deep`) | Delegates cold-context diff review to an isolated sub-agent (Claude Code `Agent` / Hermes `delegate_task`), or reports `No sub-agent isolation available` |
| Routine CRUD, trivial refactors, formatting/copy edits, simple Q&A | **No** | Overhead outweighs risk; `alwaysApply: false` keeps Cursor quiet |
| Standalone word `deep` in an unrelated prompt | **No** | `deep` is only a modifier paired with `critic-refine` |

---

## Installation

All adapters are generated from canonical [`SKILL.md`](SKILL.md) via [`scripts/build_adapters.py`](scripts/build_adapters.py).

### Claude Code (Native Skill + Optional Slash-Command + Verification Hook)
```bash
# Project-scoped native Skill (recommended)
mkdir -p .claude/skills/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o .claude/skills/critic-refine/SKILL.md

# Optional explicit /critic-refine command wrapper (uses Agent tool for deep review)
mkdir -p .claude/commands
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/claude-code/critic-refine.md \
  -o .claude/commands/critic-refine.md

# Deterministic SHA-256 verification gate hook
mkdir -p hooks
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/hooks/verification_gate.py \
  -o hooks/verification_gate.py
```
Then wire `hooks/verification_gate.py` in `.claude/settings.json` using [`adapters/claude-code/hooks-settings.example.json`](adapters/claude-code/hooks-settings.example.json).

### Cursor
```bash
mkdir -p .cursor/rules
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/adapters/cursor/critic-refine.mdc \
  -o .cursor/rules/critic-refine.mdc
```

### Hermes / OpenCode
```bash
mkdir -p ~/.hermes/skills/software-development/critic-refine
curl -sL https://raw.githubusercontent.com/manny-ruesch/critic-refine-skill/main/SKILL.md \
  -o ~/.hermes/skills/software-development/critic-refine/SKILL.md
```

---

## Standalone Benchmark Suites (`benchmarks/`)

1. **v4.0 Multi-File Canary Suite ([`benchmarks/tasks_canary/`](benchmarks/tasks_canary/), [`benchmarks/run_canary_eval.py`](benchmarks/run_canary_eval.py)):**
   - `16` self-contained multi-file Python repos (`12` planted-defect canaries `C01`–`C12` + `4` clean controls `N01`–`N04`), `5×` calibrated with deterministic concurrency oracles (`benchmarks/test_canary_calibration.py`).
   - 3-arm interleaved runner (`T0`/`T1`/`T2` + conditional `T1-ForcedReflect`), integrated with `hooks/verification_gate.py` and dual-level statistics in [`benchmarks/summarize.py`](benchmarks/summarize.py) (Holm-Bonferroni exact paired McNemar, exact `4,096` task permutation, seed-42 bootstrap CI, H4 regression check).
   - **Published v4.0 Datasets:** [`benchmarks/REPORT_V4.md`](benchmarks/REPORT_V4.md) · [`canary_gemini-3.5-flash-lite_v4_2026-12-07_complete.jsonl`](benchmarks/results/canary_gemini-3.5-flash-lite_v4_2026-12-07_complete.jsonl) · [`canary_gemini-3.5-flash-lite_v4_2026-12-07.jsonl`](benchmarks/results/canary_gemini-3.5-flash-lite_v4_2026-12-07.jsonl) · [`pilot_gemini-3.5-flash-lite_v4_2026-12-07.jsonl`](benchmarks/results/pilot_gemini-3.5-flash-lite_v4_2026-12-07.jsonl)
2. **v2.x / v3.0 22-Task Single-File Harness ([`benchmarks/run_agent_eval.py`](benchmarks/run_agent_eval.py), [`benchmarks/tasks/`](benchmarks/tasks/), [`benchmarks/tasks_holdout/`](benchmarks/tasks_holdout/)):**
   - `14` dev + `8` unseen holdout tasks (`benchmarks/REPORT.md`).

> **Security Note:** [`benchmarks/sandbox.py`](benchmarks/sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run evaluation scripts inside a `--network=none` container when evaluating untrusted models.

---

## Synthetic Reference Patterns (`examples/`)

Both case studies run using **Python 3 standard library only** (`11` before/after tests proving baseline bugs reproduce and validated implementations block them; synthetic reference patterns, not empirical benchmark runs):

| Pattern | Defects / Exploits Covered | Files |
|---|---|---|
| [01 — Idempotent Webhook Worker](examples/01-idempotent-webhook-worker/README.md) | Non-atomic `GET` TOCTOU race, premature `XACK`, missing DLQ, stale-lease CAS delete | [`baseline.py`](examples/01-idempotent-webhook-worker/baseline.py) · [`validated.py`](examples/01-idempotent-webhook-worker/validated.py) · [`test_comparison.py`](examples/01-idempotent-webhook-worker/test_comparison.py) |
| [02 — Multi-Tenant Auth Middleware](examples/02-multitenant-auth-middleware/README.md) | `alg: none` & `RS256` JWT forgery, `X-Tenant-ID` IDOR, `==` key check, fail-open rate limit | [`baseline.py`](examples/02-multitenant-auth-middleware/baseline.py) · [`validated.py`](examples/02-multitenant-auth-middleware/validated.py) · [`test_comparison.py`](examples/02-multitenant-auth-middleware/test_comparison.py) |

---

## Local Development & Full Offline Validation

```bash
python -B scripts/build_adapters.py --check
python -B scripts/validate_skill.py
python -B -m unittest hooks/test_verification_gate.py -v
python -B -m unittest benchmarks/test_canary_calibration.py -v
python -B -m unittest benchmarks/test_canary_runner.py -v
python -B -m unittest discover -s examples -p "test_*.py" -v
python -B -m unittest benchmarks/test_harness.py -v
python -B benchmarks/summarize.py benchmarks/results/canary_gemini-3.5-flash-lite_v4_2026-12-07_complete.jsonl
```

See [`CHANGELOG.md`](CHANGELOG.md) for full release history.

## License
MIT © [Manny Ruesch](LICENSE)
