# Changelog

All notable changes to `critic-refine-skill` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.0] - 2026-12-04

### Changed
- **Minimalist v3.0.0 Core (`SKILL.md`):** Rewrote `SKILL.md` (`35` lines, `author: Manny Ruesch`) removing Generator/Polymorphic Critic/Arbitrating Judge persona theater, `/100` deductive math, mandatory 4-block full-code re-printing, Cursor `Simulated Isolation`, and task-specific rules; replaced with concise Codebase Grounding, Contract Preservation, tool-first Adversarial Verification (`Checked & Cleared`), optional cold-context `deep` review (`Agent` / `delegate_task` or honest `No sub-agent isolation available`), and the 3-state Verification Evidence Gate (`VERIFIED (runtime)` | `STATIC-ONLY` | `UNVERIFIED`).
- **Adapters & Validator (`scripts/build_adapters.py`, `scripts/validate_skill.py`):** Enforced v3.0.0 contract (`<= 60` line budget, Evidence Gate states, zero `/100` or persona regressions, `Agent` tool reference), updated `adapters/claude-code/critic-refine.md` to document `.claude/skills/critic-refine/SKILL.md` as primary native Skill path and `.claude/commands/critic-refine.md` as optional slash-command wrapper, and updated `adapters/cursor/critic-refine.mdc` to report `No sub-agent isolation available` honestly.
- **Examples Documentation (`examples/*/README.md`):** Added explicit disclaimers noting that the examples are synthetic before/after reference patterns rather than empirical benchmark outputs.

### Added
- **8 Calibrated Holdout Tasks (`benchmarks/tasks_holdout/`):** Added `15_token_bucket_limiter`, `16_singleflight_coalescer`, `17_safe_sql_query_builder`, `18_signed_session_token`, `19_interval_batch_lookup`, `20_bounded_topk_counter`, `21_rfc_csv_parser`, and `22_topo_dependency_resolver`, plus `--suite dev|holdout|all` discovery in `benchmarks/task_schema.py` and `benchmarks/run_eval.py`.
- **Multi-Turn Agentic Tool-Loop Harness (`benchmarks/run_agent_eval.py` & `benchmarks/providers.py`):** Added multi-turn `generate_chat` support across `gemini`, `anthropic`, and `openai` (including local Ollama `--base-url`), deterministic `mock` mode, balanced `T0` vs `T1` tool-loop comparison using isolated `run_python_test` sandboxes, and `status_honest` enforcement.
- **Statistical Rigor (`benchmarks/summarize.py`):** Added pure-stdlib Wilson 95% confidence intervals (`wilson_ci_95`) and two-sided Fisher's exact test p-values (`fisher_exact_two_sided`) for both `T0`/`T1` agentic logs and legacy `A`/`B`/`C` logs.

## [2.1.0] - 2026-12-03

### Added
- **Empirical A/B/C Benchmark Harness (`benchmarks/`):** 100% Python 3.10+ stdlib harness featuring an isolated `TemporaryDirectory` subprocess sandbox ([`benchmarks/sandbox.py`](benchmarks/sandbox.py)), multi-provider REST clients (`mock`, `gemini`, `anthropic`, `openai`) with exponential backoff and secret scrubbing ([`benchmarks/providers.py`](benchmarks/providers.py)), 14 calibrated tasks (`12` adversarial across `concurrency`, `security`, `performance`, `edge_case` + `2` `control` tasks), offline calibration tests (`benchmarks/test_harness.py`), and a `168`-call live evaluation dataset and report (`benchmarks/REPORT.md`, `benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl`, `benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl`).

### Changed
- **Verification Evidence Gate (`SKILL.md` & Adapters):** Prohibited claiming `Tool-Verified` or `Static-Only` unless an actual tool/shell command was invoked and its stdout/exit code was observed in the current session, and replaced the Block 4 `Static-Only: mypy` anchor example with a `Mental-Only (no exec env)` equation (lifting `Mental-Only` status honesty from `0.0%` to `76.2%` on `gemini-3.5-flash-lite`).
- **Contract Preservation Guard & Pre-Emission Check (`SKILL.md` & Adapters):** Required the Judge to reject Critic fixes that mutate requested public signatures/return semantics or break valid stdlib inputs via speculative checks, plus explicit line-by-line mental checks of imports, type-specific attributes, and return annotations in `Mental-Only` mode.
- **Empirical Documentation (`README.md`):** Updated overhead guidance with measured API-only numbers, added an explicit empirical boundary under *When NOT to Use*, and published the full 4-arm comparison table and raw result links.

### Hardened
- **Validator (`scripts/validate_skill.py`):** Tightened `MAX_SKILL_LINES` from `180` to `120`, extended LF line-ending verification across `scripts/`, `adapters/`, `examples/`, `benchmarks/`, `.github/workflows/`, and root docs, and extended README local path checks to cover `benchmarks/...` paths.
- **CI Pipeline (`.github/workflows/ci.yml`):** Added `python -B -m unittest benchmarks/test_harness.py -v` to the matrix test workflow (`ubuntu-latest` / `windows-latest`, Python `3.10` / `3.12`).

## [2.0.0] - 2026-12-02

### Added
- **Codebase Grounding (Phase 1):** Mandatory inspection of local manifests/lockfiles (`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`) and target files before drafting Draft v1.
- **Severity-Tiered Audit & Anti-Theater Rule (Phase 2):** Replaced the rigid 3-flaw quota with `[BLOCKER]`, `[MAJOR]`, and `[NIT]` tags across constrained categories (`Security | Concurrency | Performance | Reliability | Edge-Case | Architecture`), plus mandatory `Checked & Cleared` reporting when fewer than 3 genuine flaws exist.
- **Judge Veto Power & Blocker Protection (Phase 3):** Judge may reject over-engineered `[NIT]`/`[MAJOR]` findings (`Rejected [NIT/MAJOR]: <reason>`), while `[BLOCKER]` findings may never be vetoed without concrete counter-evidence.
- **Three-Tier Verification Status:** Explicit distinction between `Tool-Verified (<exact commands run>)` (`0 pts`), `Static-Only (<exact commands run>)` (`-8 pts`), and `Mental-Only (no exec env)` (`-15 pts`).
- **Harness-Agnostic Deep Mode:** Abstracts blind zero-context auditing across Hermes Agent (`delegate_task`), Claude Code (`Task`), and single-agent environments (`Simulated Isolation` Context-Isolation Protocol).
- **Multi-Harness Adapter Generator (`scripts/build_adapters.py`):** Python 3 stdlib generator producing `adapters/claude-code/critic-refine.md` (with `$ARGUMENTS` and `Task` routing) and `adapters/cursor/critic-refine.mdc` (`alwaysApply: false`, `globs: ""`) with `--check` drift detection.
- **Zero-Dependency Validator (`scripts/validate_skill.py`):** Stdlib validator verifying YAML frontmatter, line budget (`<= 180` lines), canonical modes, verification tiers, rubric penalties, adapter wrapper contracts, version sync, README path integrity, and LF line endings.
- **Empirical Before/After Benchmarks (`examples/`):** Runnable, zero-dependency stdlib test suites reproducing real defects and exploits on `baseline.py` vs. fixes on `validated.py` (`01-idempotent-webhook-worker` and `02-multitenant-auth-middleware`).
- **Repository Hygiene:** Added `.gitattributes` (`* text=auto eol=lf`) and `.gitignore`.

### Changed
- Rewrote `SKILL.md` in crisp English (83 lines, well under the 180-line context budget) while explicitly instructing host agents to respond in the user's language.
- Tightened `description` and `Scope & Triggering` so automatic activation excludes routine CRUD, trivial refactors, direct Q&A, and standalone `deep`.
- Standardized focus mode flags to English: `mode:security`, `mode:performance`, `mode:low-latency`, `mode:cost`.
- Upgraded deductive scoring rubric to require explicit arithmetic equations from 100 (floor 0).
- Updated `README.md` with v2.0.0 architecture, honest overhead guidance, verified adapter installation commands, benchmark summaries, and local validation workflows.

### Fixed
- Closed the `Tool-Verified` loophole where lint-only static checks could bypass verification penalties on executable code.
- Eliminated Windows CRLF/LF drift across `SKILL.md`, adapters, scripts, documentation, and examples.

## [1.1.0] - 2026-10-16

### Added
- Initial release of `critic-refine` (`SKILL.md`, `README.md`, `LICENSE`, `cover.png`) introducing the 3-tier Generator -> Polymorphic Critic -> Judge adversarial workflow, `mode:<focus>` targeting, `delegate_task` blind audit mode, and 100-base deductive scoring rubric.
