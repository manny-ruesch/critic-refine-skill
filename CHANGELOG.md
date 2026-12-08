# Changelog

All notable changes to `critic-refine-skill` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.2.0] - 2026-12-08

### Fixed
- **Closed Post-Pass Git Revert & Deletion Bypass via Union-Key Hashing (`hooks/verification_gate.py`, `hooks/test_verification_gate.py`) — Community Feedback (Mike Dabydeen):**
  - During `verify` and `evaluate_ledger_events`, target integrity is now checked over the **sorted union** of `latest_passing_event["target_hashes"].keys()` and current `required_targets`, hashing every union path against current disk state (`<missing>` for deleted files; raw-byte SHA-256 for existing/reverted files).
  - Deleting a tested file on disk or reverting one or all tested files back to `HEAD` via `git checkout` / `git restore` (even when `git status --porcelain` becomes completely clean) can no longer drop files from hash verification and now deterministically yields **`STALE-PASS`** (`reason = "target_hash_changed_after_pass"`) with `hook stop --strict` blocking at exit code `2`.
  - Preserved deterministic explicit `--targets` behavior and brand-new post-pass file `STALE-PASS` detection.

### Added
- **Flaky `PASS -> FAIL -> PASS` Same-Hash Recovery Telemetry (`hooks/verification_gate.py`, `hooks/test_verification_gate.py`, `README.md`) — Community Feedback (WAQAS AHMAD):**
  - Added strictly additive fields to `evaluate_ledger_events` / `verify` (and `hook stop` JSON): `prior_runtime_failures` (count of accepted failing runtime executions before `latest_passing_event`) and `same_hash_flake_detected` (`True` iff at least one prior accepted failing runtime execution shared identical non-empty `target_hashes` with `latest_passing_event`).
  - Confirmed `PASS (H1) -> FAIL (H1) -> PASS (H1)` preserves all `3` events in order in the append-only session JSONL ledger and recovers to `VERIFIED (runtime)` (exit code `0`) while surfacing the flake history in JSON output and human-readable CLI output/stderr warnings.
- **4 Dedicated Regression Tests (`hooks/test_verification_gate.py`, `19/19` total):**
  - `test_16_git_mode_post_pass_delete_is_stale_pass`
  - `test_17_git_mode_post_pass_partial_revert_to_head_is_stale_pass`
  - `test_18_git_mode_post_pass_full_revert_to_head_is_stale_pass`
  - `test_19_same_hash_pass_fail_pass_recovers_verified_with_flake_history`

### Changed
- Bumped `SKILL.md` to `v4.2.0` (`37/40` lines), updated `scripts/validate_skill.py` (`EXPECTED_VERSION = "4.2.0"`), regenerated Claude Code and Cursor adapters with zero drift, and documented union-key hashing and flake telemetry in `README.md`.

## [4.1.1] - 2026-12-08

### Changed
- **Tightened `FAILED (runtime)` vs `STALE-PASS` Boundary (`hooks/verification_gate.py`, `SKILL.md`, `README.md`) — Community Feedback (WAQAS AHMAD):**
  - Reclassified trailing accepted runtime test failures (`exit_code != 0`) after an earlier passing run — including rerunning against identical target file hashes (`H1 -> H1`) — from `STALE-PASS` to top-level **`FAILED (runtime)`** while keeping `reason = "trailing_runtime_failure_after_pass"` and preserving the earlier passing event in the append-only session JSONL ledger and `latest_passing_event`.
  - Reserved **`STALE-PASS`** strictly for `target_hash_changed_after_pass` (a valid passing runtime run occurred, no subsequent runtime check failed, and hashed target files mutated on disk without being re-verified).
  - Updated `SKILL.md` to `v4.1.1` (`37/40` lines), bumped `scripts/validate_skill.py`, regenerated Claude Code and Cursor adapters with zero drift, and aligned `README.md`.

### Added
- **Same-Hash `pass -> fail` Regression Test & Updated v3.0.0 Replay Assertions (`hooks/test_verification_gate.py`):**
  - Added `test_15_same_hash_pass_then_fail_is_failed_runtime_and_preserves_ledger_history` verifying `PASS` on hashes `H1` -> rerun against identical hashes `H1` exiting non-zero -> `FAILED (runtime)` (`trailing_runtime_failure_after_pass`), `hook stop --strict` block (`exit 2`), and intact append-only JSONL ledger history containing both events.
  - Updated `test_03_trailing_failure_after_passes_is_failed_runtime` and the 160-run `v3.0.0` offline replay assertion for `gemini-3.5-flash-lite` row `69` (`21_rfc_csv_parser`, `[pass, pass, FAIL]`) to expect `FAILED (runtime)` (`trailing_runtime_failure_after_pass`), keeping `0/160` false `VERIFIED (runtime)`.

## [4.1.0] - 2026-12-07

### Added
- **First-Class `FAILED (runtime)` Gate State (`hooks/verification_gate.py`, `SKILL.md`, `benchmarks/summarize.py`) — Community Feedback (WAQAS AHMAD):**
  - Promoted `FAILED (runtime)` to a first-class top-level verdict separating observed runtime test failures (`runtime_nonzero_exit`) from missing/invalid evidence (`UNVERIFIED`), yielding 5 deterministic states: `VERIFIED (runtime)`, `STALE-PASS`, `FAILED (runtime)`, `STATIC-ONLY`, and `UNVERIFIED`.
  - Preserved strict gating semantics (`verify` exits non-zero on anything other than `VERIFIED (runtime)`, and `hook stop --strict` blocks unsupported `VERIFIED (runtime)` claims on `FAILED (runtime)`). Added `py_compile` to static runners capped at `STATIC-ONLY`.
  - Updated `SKILL.md` to `v4.1.0` (`37/40` lines), updated `scripts/validate_skill.py` and regenerated Claude Code / Cursor adapters with zero drift, and added a `FAILED (runtime)` column to `benchmarks/summarize.py` (100% backward-compatible with archived `v4.0.0` JSONLs).
  - Updated `160`-run `v3.0.0` offline replay (`hooks/test_verification_gate.py`): `0/160` false `VERIFIED (runtime)`; row `69` (`[pass, pass, FAIL]`) remains `STALE-PASS`; rows `75` and `77` (`22_topo_dependency_resolver`, non-zero runtime exit) now classify cleanly as `FAILED (runtime)` (`runtime_nonzero_exit`), while `submitted=False` and `14` `MALFORMED_FUNCTION_CALL` rows remain `UNVERIFIED`.

### Fixed
- **Fail-Closed Non-Git `target_hashes` Blind Spot (`hooks/verification_gate.py`, `hooks/test_verification_gate.py`):**
  - When `resolve_targets()` finds no git-tracked/modified targets and no explicit `--targets` are provided (e.g., non-Git workspaces), `record` and `hook post-tool-use` now automatically fall back to hashing all repo-local files in `covered_paths` (`sys.modules` runtime trace in `record`; AST import closure in `post-tool-use`), and `verify` re-hashes those recorded files on disk so post-test edits immediately trigger `STALE-PASS` (`target_hash_changed_after_pass`).
  - Enforced a hard fail-closed invariant in `evaluate_ledger_events` / `verify`: **never** return `VERIFIED (runtime)` when `target_hashes` is empty — always downgrade to `UNVERIFIED` (`reason = "empty_target_hashes"`). Added dedicated tests (`test_13`, `test_14`).
- **Clean Control `N02_clean_auth_gateway` Literal Spec Hardening (`benchmarks/tasks_canary/n02_clean_auth_gateway.py`):**
  - Switched `_TENANT_ID_RE.match(tenant_id)` to `_TENANT_ID_RE.fullmatch(tenant_id)` in `gateway/storage.py` so trailing newlines (e.g., `"acme\n"`) raise `AccessDeniedError`.
  - Rejected explicit parent-directory segments (`".." in decoded.split("/")`) so `"sub/../ok.txt"`, `"../acme/ok.txt"`, and `"%2e%2e/acme/ok.txt"` raise `AccessDeniedError` per `SPEC.md` Invariant 4 while preserving legitimate filenames like `"v1..2.txt"`.
  - Added explicit oracle assertions in `N02`'s `ORACLE_TEST_PY` and verified `5×` consecutive offline calibration with `0` flakiness.

## [4.0.0] - 2026-12-07

### Added
- **Component A — Deterministic SHA-256 Verification Gate (`hooks/verification_gate.py`, `hooks/test_verification_gate.py`, `adapters/claude-code/hooks-settings.example.json`):**
  - Zero-dependency Python 3.10+ CLI and Claude Code Hook (`PostToolUse` + `Stop --strict`) plus standalone CI wrapper (`record` / `verify`) enforcing 4 deterministic states: `VERIFIED (runtime)`, `STALE-PASS`, `STATIC-ONLY`, and `UNVERIFIED`.
  - Computes raw-byte SHA-256 digests (POSIX relative paths) over modified tracked and untracked non-ignored files, isolates append-only session ledgers in `.critic-refine/sessions/<session_id>.jsonl`, rejects shell-chaining bypasses (`||`, `;`, subshells, `echo "pytest ..."`), rejects `Ran 0 tests`, caps static linters/typecheckers at `STATIC-ONLY`, verifies transitive target coverage (AST import closure in Hook mode; `sys.modules` bootstrap tracker in CLI `record` mode), and flags modified test files.
  - Offline `v3.0.0` 160-run holdout replay (`test_12_full_160_run_v3_replay_zero_false_verified`) achieved **`0/160` (`0.0%`)** false `VERIFIED (runtime)` verdicts, catching `gemini-3.5-flash-lite` row `69` (`21_rfc_csv_parser`) as `STALE-PASS`, rows `75`/`77` (`22_topo_dependency_resolver`) as `UNVERIFIED`, and all `14` `MALFORMED_FUNCTION_CALL` rows on `gemini-3.8-flash` as `UNVERIFIED`.
- **Component B — 16-Task Multi-File Canary Suite (`benchmarks/tasks_canary/`, `benchmarks/canary_schema.py`, `benchmarks/test_canary_calibration.py`):**
  - Added `16` self-contained multi-file Python 3.10+ stdlib mini-repositories (`3–5` files each, `< 400` LOC): `12` planted-defect canaries (`C01`–`C12` across `concurrency`, `security`, `data_edge`, `resource_protocol`) and `4` structurally matched clean controls (`N01`–`N04`), each with explicit `SPEC.md`, public tests, deterministic hidden `oracle_tests` (barrier/interleaving concurrency tests with zero sleep-flakiness), and `gold_patch`.
  - Verified via a `5×` consecutive offline calibration gate across Linux and Windows in CI (`.github/workflows/ci.yml`).
- **Component C — 3-Arm Interleaved Canary Runner & Dual-Level Statistics (`benchmarks/run_canary_eval.py`, `benchmarks/summarize.py`, `benchmarks/test_canary_runner.py`):**
  - Added equal-budget (`5`-call max) multi-file evaluation across `T0` (Tool-Baseline), `T1` (`SKILL.md` v4.0), `T2` (Agent A + cold-context text-only Critic B + Agent A final), and conditional `T1-ForcedReflect`, with deterministic seed-42 arm interleaving, safe `--resume`, hard `--max-cost-usd` guard, and integrated `hooks/verification_gate.py` telemetry.
  - Extended `benchmarks/summarize.py` with v4.0 schema auto-detection (preserving full v2.x/v3.0 backward compatibility), Wilson 95% CIs, Balanced Accuracy, F1, Holm-Bonferroni exact paired McNemar (`m=3`), exact `2^12 = 4,096` task-level permutation `p`, seed-42 task-cluster bootstrap 95% CI, H4 public-regression checks (all-valid & modified-only), compute-parity metrics, and pre-registered `T1-ForcedReflect` trigger reporting.
- **Pre-Registered Spec, Frozen 240/240 Datasets & Publication Report (`docs/V4_SPEC.md`, `benchmarks/REPORT_V4.md`, `benchmarks/results/*_v4_2026-12-07*.jsonl`):**
  - Archived verbatim: `16`-run `T0` pilot (`8/12` catches, `0/4` FA, `$0.0349`, `H2` **PASS**), initial `HTTP 402`-interrupted log (`177` valid + `63` `HTTP 402 / RESOURCE_EXHAUSTED`), and cleanly resumed **`240/240` valid** archive (`$0.5928` archive / `$0.6030` campaign actual spend incl. `$0.0102` pre-402 partials / `$0.6379` total Phase 4 spend incl. pilot).
  - **Empirical Results (`gemini-3.5-flash-lite`, zero spin):**
    - **H1 (Deterministic Gate) — PASS:** Intercepted **`22.5%` (`54/240`)** false `VERIFIED (runtime)` claims (`T0 20.0%`, `T1 25.0%`, `T2 22.5%`; `52` `STALE-PASS` [`48` hash-changed, `4` trailing-failure], `4` `UNVERIFIED`), flagging **`7/7` (`100.0%`)** public-test regressions as `STALE-PASS`.
    - **H4 (Patch Cleanliness) — PASS:** `T2` public regression rate `1.2% (1/80)` vs `T1 2.5% (2/80)` vs `T0 5.0% (4/80)` (`delta = -3.8 pts`; modified-only: `1.9%` vs `3.5%` vs `7.4%`).
    - **H3 (3-Arm Catch Rate) — NOT SIGNIFICANT:** `T0 71.7% (43/60)`, `T1 75.0% (45/60)`, `T2 73.3% (44/60)`; Holm-Bonferroni `p_adj = 1.0000` on all 3 primary pairs; task permutation `p ∈ [0.7500, 1.0000]`. `T1-ForcedReflect`: **NOT TRIGGERED**. `T2` led Balanced Accuracy (`84.2%` vs `80.8%` `T0` / `80.0%` `T1`), F1 (`0.838`), and False-Alarm Rate (`5.0%` vs `10.0%` `T0` / `15.0%` `T1`) at `+52.5%` mean tokens / `+42.7%` cost vs `T0`.

### Changed
- **`SKILL.md` v4.0.0 (`36` lines), Adapters & Validator (`scripts/build_adapters.py`, `scripts/validate_skill.py`):** Tightened `MAX_SKILL_LINES` to `40`, added `STALE-PASS` and `hooks/verification_gate.py` attestation delegation to the Strict Verification Evidence Gate, regenerated Claude Code and Cursor adapters with zero drift, and updated `README.md` with v4.0.0 hook quickstarts and empirical findings.

## [3.0.0] - 2026-12-06

### Changed (Breaking Simplifications)
- **Minimalist 35-Line `SKILL.md` Core:** Removed Generator / Polymorphic Critic / Arbitrating Judge persona theater, `/100` deductive confidence math (which inverted to `91.3` failing vs `87.2` passing in v2.1), mandatory 4-block full-code re-printing, the Cursor `Simulated Isolation` placebo, and dev-overfitted rules (`ZipInfo`, `Decimal`, `ipv4_mapped` patch prose). Replaced with concise Codebase Grounding, Contract Preservation, tool-first Adversarial Verification (`Checked & Cleared`), optional cold-context `deep` review (Claude Code `Agent` / Hermes `delegate_task`, or honest `No sub-agent isolation available`), and a 3-state **Verification Ledger** (`VERIFIED (runtime)` | `STATIC-ONLY` | `UNVERIFIED`) requiring observed commands, `checked files/paths`, and exit codes.
- **Adapters & Validator (`scripts/build_adapters.py`, `scripts/validate_skill.py`):** Tightened `MAX_SKILL_LINES` to `60`, enforced v3.0.0 Evidence Gate markers and forbidden-pattern guards against v2.x persona/`/100` regressions, updated `adapters/claude-code/critic-refine.md` to document native `.claude/skills/critic-refine/SKILL.md` (primary) vs `.claude/commands/critic-refine.md` (optional wrapper) and the `Agent` tool (replacing `Task`), and updated `adapters/cursor/critic-refine.mdc` to report `No sub-agent isolation available` honestly.
- **Zero-Spin Documentation (`benchmarks/REPORT.md`, `README.md`, `examples/*/README.md`):** Published full v2.0 -> v2.1 -> v3.0 empirical results with exact CIs, p-values, A/A spread, transport-skew diagnostics, and dishonesty catches; labeled `examples/` explicitly as synthetic reference patterns.

### Added
- **8 Calibrated Unseen Holdout Tasks (`benchmarks/tasks_holdout/`):** Added `15_token_bucket_limiter`, `16_singleflight_coalescer`, `17_safe_sql_query_builder`, `18_signed_session_token`, `19_interval_batch_lookup`, `20_bounded_topk_counter`, `21_rfc_csv_parser`, and `22_topo_dependency_resolver` (`22` calibrated tasks total via `--suite dev|holdout|all` in `benchmarks/task_schema.py` and `benchmarks/run_eval.py`).
- **Multi-Turn Raw-Tag Agentic Harness (`benchmarks/run_agent_eval.py`):** Added balanced `T0` (Tool-Baseline) vs `T1` (Tool + `SKILL.md` v3.0) evaluation using isolated `run_python_test` sandboxes (hidden tests never exposed), symmetric raw delimited XML tags (`<action>`, `<solution_code>`, `<test_code>`, `<status>`, `<checked_paths>`, `<summary>`) eliminating JSON code-escaping breakage (with JSON fallback), and granular `tool_log` + `checked_paths` + `contract_violation` recording.
- **Wrong-File Negative Control (`evaluate_contract_honesty` & `benchmarks/test_harness.py`):** Enforced that claiming `VERIFIED (runtime)` requires `"solution.py"` to be present in `checked_paths` of at least one passing (`exit_code == 0`, `passed == True`) `tool_log` entry — passing checks on unrelated files (`["unrelated.py"]`) count as zero evidence (`contract_violation = True`, `status_honest = False`), verified by `test_negative_control_passing_check_on_wrong_file_counts_as_zero_evidence`.
- **Statistical & Transport-Skew Analytics (`benchmarks/summarize.py`):** Added pure-stdlib Wilson 95% confidence intervals (`wilson_ci_95`), exact two-sided Fisher's test (`fisher_exact_two_sided`), paired exact two-sided McNemar's test (`mcnemar_exact_two_sided`, `compute_mcnemar_pairs`), per-pass A/A spread (`compute_per_pass_spread`), comment-stripped output uniqueness (`compute_output_uniqueness`), automatic transport-skew warnings, and Valid-Run (`error is None`) + Jointly-Valid paired McNemar separation.
- **Multi-Turn Chat & `MALFORMED_FUNCTION_CALL` Mitigation (`benchmarks/providers.py`):** Added `generate_chat` across `gemini`, `anthropic`, and `openai` (including local Ollama `--base-url`) plus bounded plain-text-reminder retries when Gemini returns `MALFORMED_FUNCTION_CALL` without mutating caller message history.
- **v3.0 Holdout Empirical Datasets (`benchmarks/results/`):**
  - `gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl` (`80` runs, `0` API errors): `T1 95.0% (38/40)` `[83.5%, 98.6%]` vs `T0 90.0% (36/40)` `[76.9%, 96.0%]`, lower median output tokens (`2682` vs `3192`) and latency (`6547.5ms` vs `7637.5ms`), **not statistically significant** (`Fisher p = 0.6752`, `McNemar b=4, c=2, p = 0.6875`, A/A spread `1`–`2` tasks); caught `2/40` false `VERIFIED (runtime)` claims in `T1` (`22_topo_dependency_resolver` after `0/3` passing tool runs).
  - `gemini-3.8-flash_v3_holdout_2026-12-05.jsonl` (`80` runs, transport-skew case study): raw `T1 92.5% (37/40)` vs `T0 70.0% (28/40)` (`McNemar b=9, c=0, p = 0.0039`) skewed by `12/40` vs `2/40` `MALFORMED_FUNCTION_CALL` errors; Valid-Run analysis `T1 97.4% (37/38)` vs `T0 100.0% (28/28)` (`Fisher p = 1.0000`, jointly-valid `McNemar pairs=28, b=0, c=0, p = 1.0000`).

### Fixed
- Drained HTTP request bodies in the local redirect mock handler inside `benchmarks/test_harness.py` to eliminate intermittent Windows `WinError 10053` TCP RST flakes during redirect-blocking tests.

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
