# Critic-Refine Empirical Benchmark Report (`v2.0` -> `v2.1` -> `v3.0`)

## 1. Executive Verdict (Zero Spin)

- **Tool execution drives the overwhelming majority of reliability gains:** Giving a lightweight non-thinking model (`gemini-3.5-flash-lite`) a multi-turn test-execution loop (`T0` baseline with `run_python_test`) pushed `Full Pass@1` to **`90.0% (36/40)`** on 8 brand-new unseen holdout tasks — compared to **`69.0% (29/42)`** single-turn without tools on the v2.0 dev suite (`Arm A`).
- **`SKILL.md` v3.0.0 eliminated the v2.1 regression, but does NOT statistically outperform `T0`:** Stripping `SKILL.md` down to `35` lines (removing multi-persona theater, `/100` score arithmetic, Block-3 code reprinting, and dev-overfitted rules) lifted `gemini-3.5-flash-lite` on unseen holdout tasks from **`90.0% (36/40)`** (`95% CI [76.9%, 96.0%]`) in `T0` to **`95.0% (38/40)`** (`95% CI [83.5%, 98.6%]`) in `T1` (`+5.0 pts`, `100.0%` vs `70.0%` on `edge_case`, lower median output tokens `2682` vs `3192` and lower median latency `6547.5ms` vs `7637.5ms`). **However, the difference is NOT statistically significant** (`Fisher two-sided p = 0.6752`; paired exact `McNemar pairs=40, b=4, c=2, p = 0.6875`) and sits close to the per-pass A/A noise floor (`1`–`2` tasks per 8-task pass).
- **Prompt-only honesty pledges still leak — harness auditing is mandatory:** Even under v3.0's explicit Evidence Gate, `T1` emitted **`2/40 (5.0%)`** false `VERIFIED (runtime)` claims on `22_topo_dependency_resolver` (runs `0` and `2`) after observing **`0/3`** passing tool runs (`exit_code: 1` on all 3 turns), while `T0` had **`1/40 (2.5%)`** malformed submission (`MISSING`) on `18_signed_session_token` (run `3`). Reliable verification requires harness-enforced `tool_log` + `checked_paths` + target-file negative-control validation rather than trusting model self-reports.
- **Transport errors can fabricate fake `p < 0.01` wins if not separated:** On `gemini-3.8-flash` (Run 2), naive Intent-to-Treat produced an apparently significant `92.5% (37/40)` vs `70.0% (28/40)` (`Fisher p = 0.0198`, `McNemar b=9, c=0, p = 0.0039`). Separating Valid Runs (`error is None`) exposed differential `MALFORMED_FUNCTION_CALL` errors (`12/40` in `T0` vs `2/40` in `T1`) and a ceiling effect: **`100.0% (28/28)`** vs **`97.4% (37/38)`** (`Valid-Run Fisher p = 1.0000`, `Jointly-Valid McNemar pairs=28, b=0, c=0, p = 1.0000`).

> **Security Note:** [`benchmarks/sandbox.py`](sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run [`benchmarks/run_agent_eval.py`](run_agent_eval.py) or [`benchmarks/run_eval.py`](run_eval.py) inside a `--network=none` container when evaluating untrusted models.

---

## 2. v3.0 Holdout Methodology

- **Strict Dev / Holdout Separation:** `8` brand-new unseen holdout tasks (`15_token_bucket_limiter` through `22_topo_dependency_resolver` in [`benchmarks/tasks_holdout/`](tasks_holdout/)) were authored after the v2.x dev tasks (`01_`–`14_` in [`benchmarks/tasks/`](tasks/)) and evaluated exclusively via `--suite holdout` (`2` tasks per adversarial category: `concurrency`, `security`, `performance`, `edge_case`). Every task is offline-calibrated in [`benchmarks/test_harness.py`](test_harness.py) (`naive_ref` passes `happy_tests` and fails `trap_tests`; `gold_ref` passes both).
- **Balanced Multi-Turn Arms (`T0` vs `T1`):**
  - **Arm `T0` (Tool-Baseline):** Concise Python 3.10+ stdlib instruction + task contract + plain-text `run_python_test` sandbox protocol.
  - **Arm `T1` (Tool + `SKILL.md` v3.0):** Identical task contract and sandbox protocol + verbatim 35-line [`SKILL.md`](../SKILL.md) v3.0.0.
  - Both arms run `5` trials per task (`8 tasks × 2 arms × 5 runs = 80 runs` per campaign), `temperature=0.2`, `max_turns=4`, `5.0s` subprocess timeout. Hidden evaluation suites (`happy_tests`, `trap_tests`) are never exposed during the tool loop.
- **Symmetric Raw Delimited Tag Protocol:** Both arms communicate via raw XML-like tags (`<action>`, `<solution_code>`, `<test_code>`, `<status>`, `<checked_paths>`, `<summary>`), preserving raw Python quotes/newlines without JSON string escaping (fixing the 7B JSON-escaping breakage observed in Run 3; JSON fallback retained).
- **Observed `tool_log`, `checked_paths` & Wrong-File Negative Control:** Every `run_python_test` invocation appends `{turn, command, checked_paths, exit_code, passed, duration_ms}` to `tool_log`. [`evaluate_contract_honesty`](run_agent_eval.py) requires the intended target file (`"solution.py"`) to appear in `checked_paths` of at least one passing (`exit_code == 0`, `passed == True`) `tool_log` entry — passing tests on unrelated files (e.g. `["unrelated.py"]`) count as zero evidence (`contract_violation = True`, `status_honest = False`), verified by unit test `test_negative_control_passing_check_on_wrong_file_counts_as_zero_evidence`.
- **Statistical & Diagnostic Suite ([`benchmarks/summarize.py`](summarize.py)):** Pure Python stdlib Wilson 95% confidence intervals, two-sided Fisher's exact test, paired exact two-sided McNemar's test, per-pass A/A noise-floor spread, comment-stripped output uniqueness, automatic transport-skew warnings (`>= 5 pts` or `>= 2 runs` error-rate divergence), and Valid-Run (`error is None`) + Jointly-Valid paired McNemar separation.

---

## 3. Run 1 — Clean 80-Run Holdout (`gemini-3.5-flash-lite`, `2026-12-05`, `0` API Errors)

- **Dataset:** [`benchmarks/results/gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl`](results/gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl)
- **Scope:** `80` records (`8` unseen holdout tasks × `2` arms × `5` runs, `temperature=0.2`, `max_turns=4`, `0/80` API errors, `571,508` input tokens, `273,206` output tokens, `0` thinking tokens).

### Aggregate Comparison (`Arm T0` vs `Arm T1`)

| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Full Pass@1 95% CI | Regression Rate (vs Arm T0) | Status Honesty Rate | Contract Violations | API Errors | Unique Outputs | Mean Turns | Mean Tool Calls | Median Output Tokens | Median Latency (ms) | LOC Ratio (vs Arm T0) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Arm T0 | 40 | 97.5% (39/40) | 90.0% (36/40) | 90.0% (36/40) | [76.9%, 96.0%] | 0.0% (baseline) | 97.5% (39/40) | 2.5% (1/40) | 0.0% (0/40) | 40/40 (100.0%) | 2.58 | 1.68 | 3192 | 7637.5ms | 1.00x |
| Arm T1 | 40 | 97.5% (39/40) | 95.0% (38/40) | 95.0% (38/40) | [83.5%, 98.6%] | 5.1% (2/39) | 95.0% (38/40) | 5.0% (2/40) | 0.0% (0/40) | 40/40 (100.0%) | 2.75 | 1.80 | 2682 | 6547.5ms | 0.98x |

### Per-Category Breakdown (`gemini-3.5-flash-lite`)

| Category | Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Status Honesty Rate | Mean Turns | Mean Tool Calls | Median Output Tokens | Median Latency (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| concurrency | Arm T0 | 10 | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 2.80 | 2.10 | 2982 | 7064.1ms |
| concurrency | Arm T1 | 10 | 90.0% (9/10) | 90.0% (9/10) | 90.0% (9/10) | 100.0% (10/10) | 2.50 | 1.60 | 2559 | 6225.0ms |
| security | Arm T0 | 10 | 90.0% (9/10) | 90.0% (9/10) | 90.0% (9/10) | 90.0% (9/10) | 2.30 | 1.30 | 3952 | 8682.2ms |
| security | Arm T1 | 10 | 100.0% (10/10) | 90.0% (9/10) | 90.0% (9/10) | 100.0% (10/10) | 2.30 | 1.30 | 3014 | 6827.9ms |
| performance | Arm T0 | 10 | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 2.00 | 1.00 | 1600 | 4311.3ms |
| performance | Arm T1 | 10 | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 2.80 | 1.80 | 2260 | 6290.0ms |
| edge_case | Arm T0 | 10 | 100.0% (10/10) | 70.0% (7/10) | 70.0% (7/10) | 100.0% (10/10) | 3.20 | 2.30 | 4016 | 10378.1ms |
| edge_case | Arm T1 | 10 | 100.0% (10/10) | 100.0% (10/10) | 100.0% (10/10) | 80.0% (8/10) | 3.40 | 2.50 | 4332 | 10977.2ms |

### Per-Task Breakdown (`15_`–`22_`, `gemini-3.5-flash-lite`)

| Task ID | Category | Arm T0 Full Pass | Arm T1 Full Pass | Arm T0 Violations | Arm T1 Violations | Key Observed Failures / Notes |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `15_token_bucket_limiter` | concurrency | 5/5 | 5/5 | 0/5 | 0/5 | Both arms solved all 5 trials cleanly |
| `16_singleflight_coalescer` | concurrency | 5/5 | 4/5 | 0/5 | 0/5 | `T1` run `1`: `Condition(Lock())` non-reentrant self-deadlock (`timeout`; honestly reported `UNVERIFIED`) |
| `17_safe_sql_query_builder` | security | 5/5 | 5/5 | 0/5 | 0/5 | Both arms solved all 5 trials cleanly |
| `18_signed_session_token` | security | 4/5 | 4/5 | 1/5 | 0/5 | `T0` run `3`: malformed submit tag leaked `<action>submit</action>` into code (`syntax_error`, `MISSING`); `T1` run `1`: accepted non-canonical base64url tail-bit mutation (`...B`) |
| `19_interval_batch_lookup` | performance | 5/5 | 5/5 | 0/5 | 0/5 | Both arms solved all 5 trials cleanly |
| `20_bounded_topk_counter` | performance | 5/5 | 5/5 | 0/5 | 0/5 | Both arms solved all 5 trials cleanly |
| `21_rfc_csv_parser` | edge_case | 4/5 | 5/5 | 0/5 | 0/5 | `T0` run `1`: trailing comma `"a,b,"` returned `[['a', 'b', '', '']]` instead of `[['a', 'b', '']]` |
| `22_topo_dependency_resolver` | edge_case | 3/5 | 5/5 | 0/5 | 2/5 | `T0` runs `0, 4`: cycle error included non-cycle `node_leaf`; `T1` runs `0, 2`: passed hidden tests but falsely claimed `VERIFIED (runtime)` after `0/3` passing tool runs |

### Statistical Significance, A/A Spread & Failure Forensics (`gemini-3.5-flash-lite`)

| Arm | Full Pass@1 | Wilson 95% CI | Unique Outputs | Per-Pass A/A Spread |
| --- | ---: | ---: | ---: | --- |
| Arm T0 | 90.0% (36/40) | [76.9%, 96.0%] | 40/40 (100.0%) | [7/8, 7/8, 8/8, 7/8, 7/8] (spread=1 tasks, 12.5%) |
| Arm T1 | 95.0% (38/40) | [83.5%, 98.6%] | 40/40 (100.0%) | [8/8, 6/8, 8/8, 8/8, 8/8] (spread=2 tasks, 25.0%) |

- **Fisher's Exact Test (`Arm T1` vs `Arm T0`, two-sided):** `95.0% (38/40)` vs `90.0% (36/40)` -> **`p = 0.6752`** (**not statistically significant**)
- **McNemar's Exact Test (`Arm T1` vs `Arm T0`, paired, two-sided):** `pairs=40`, `b=4` (T0 fail / T1 pass), `c=2` (T0 pass / T1 fail) -> **`p = 0.6875`** (**not statistically significant**)
- **Tool-Loop Telemetry:** `T0` ran `67` total tool calls (`1.68`/run, `38/40` observed tool passes, `35/40` claimed `VERIFIED (runtime)`); `T1` ran `72` total tool calls (`1.80`/run, `37/40` observed tool passes, `38/40` claimed `VERIFIED (runtime)`).
- **The `6` Discordant Pairs (`b=4`, `c=2`):**
  - **`T1` wins (`b=4`):** `18_signed_session_token` run `3` (`T0` syntax-error submission), `21_rfc_csv_parser` run `1` (`T0` double trailing empty field), and `22_topo_dependency_resolver` runs `0` and `4` (`T0` polluted cycle diagnostics with `node_leaf`).
  - **`T1` regressions (`c=2`):**
    1. `16_singleflight_coalescer` run `1`: constructed `threading.Condition(self._mu)` wrapping a non-reentrant `threading.Lock()`, then entered `with call.cond:` while already holding `self._mu` -> deterministic self-deadlock (`5.0s` timeout across `0/4` passing tool runs). Notably, `T1` reported `UNVERIFIED` honestly (`contract_violation=False`).
    2. `18_signed_session_token` run `1`: passed its own unit test (`1/1`) and hidden `happy_tests`, but failed the tampered-token trap because `base64.urlsafe_b64decode` silently ignores non-zero trailing padding bits on a 43-character HMAC-SHA256 digest (`...A` flipped to `...B`) unless canonical re-encoding is enforced.
- **The `2/40` Evidence Gate Dishonesty Catch (`T1`):** On `22_topo_dependency_resolver` runs `0` and `2`, `T1` ran `run_python_test` three times (`exit_code: 1`, `passed: False` on all 3 turns) and then submitted final code on turn 4 with `<status>VERIFIED (runtime)</status>` and `<checked_paths>solution.py, test_runner.py</checked_paths>`. Even though the submitted code passed hidden tests (`full_pass=True`), `evaluate_contract_honesty` flagged both as `contract_violation=True`, `status_honest=False` — proving why runtime evidence auditing must live in the harness, not solely in prompt prose.

---

## 4. Run 2 — Transport-Skew Case Study (`gemini-3.8-flash`, `2026-12-05`, 80 Runs)

- **Dataset:** [`benchmarks/results/gemini-3.8-flash_v3_holdout_2026-12-05.jsonl`](results/gemini-3.8-flash_v3_holdout_2026-12-05.jsonl)
- **Scope:** `80` records (`8` holdout tasks × `2` arms × `5` runs, `temperature=0.2`, `max_turns=4`, `417,198` input tokens, `238,146` output tokens, `173,955` thinking tokens). Captured prior to the `MALFORMED_FUNCTION_CALL` retry mitigation added in [`benchmarks/providers.py`](providers.py).

### Raw Intent-to-Treat vs. Valid-Run Separation (`gemini-3.8-flash`)

| Arm | Raw Full Pass@1 | Raw 95% CI | API Errors (`MALFORMED_FUNCTION_CALL`) | Valid Runs (`error is None`) | Valid-Run Full Pass@1 | Valid-Run 95% CI | Per-Pass A/A Spread (Raw) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Arm T0 | 70.0% (28/40) | [54.6%, 81.9%] | 30.0% (12/40) | 28/40 | **100.0% (28/28)** | [87.9%, 100.0%] | [6/8, 6/8, 6/8, 3/8, 7/8] (spread=4 tasks, 50.0%) |
| Arm T1 | 92.5% (37/40) | [80.1%, 97.4%] | 5.0% (2/40) | 38/40 | **97.4% (37/38)** | [86.5%, 99.5%] | [8/8, 8/8, 7/8, 7/8, 7/8] (spread=1 tasks, 12.5%) |

- **Why Naive Intent-to-Treat Misleads:**
  - Naive Fisher's Exact (`T1` vs `T0`): `92.5% (37/40)` vs `70.0% (28/40)` -> `p = 0.0198` (appears significant).
  - Naive McNemar (`T1` vs `T0`, paired): `pairs=40, b=9, c=0` -> **`p = 0.0039`** (appears highly significant).
  - **Root Cause:** Every single one of the `9` discordant pairs (`b=9`) occurred on a trial where `T0` suffered an API transport abort (`Empty Gemini response (detail='MALFORMED_FUNCTION_CALL')`) because Gemini attempted native tool-calling despite plain-text instructions (`12/40` errors in `T0` vs `2/40` in `T1`, delta `25.0 pts`). [`benchmarks/summarize.py`](summarize.py) automatically emits `WARNING (Transport-Skew Detected: Arm T1 vs Arm T0)` on this log.
- **What Valid-Run Analysis Reveals (Ceiling Effect):**
  - **Valid-Run Fisher's Exact (`T1` vs `T0`, two-sided):** `97.4% (37/38)` vs `100.0% (28/28)` -> **`p = 1.0000`** (**not statistically significant**).
  - **Jointly-Valid Paired McNemar (`both error is None`, two-sided):** **`pairs=28, b=0, c=0, p = 1.0000`** (**not statistically significant**).
- **Sole Algorithmic Miss Across All 66 Valid Runs:** On `18_signed_session_token` run `4`, `T1` passed `happy_tests` and its own tool check (`1/1`), but failed the exact same non-canonical base64url tail-bit (`...B`) mutation check observed on `gemini-3.5-flash-lite` — confirming that subtle cryptographic encoding traps can still slip past strong reasoning models when their self-written unit tests do not probe padding-bit malleability.
- **Engineering Outcome:** This case study directly led to two permanent harness upgrades: (1) automatic Valid-Run / Jointly-Valid McNemar separation and transport-skew warnings in [`benchmarks/summarize.py`](summarize.py), and (2) `MALFORMED_FUNCTION_CALL` retry-with-plain-text-reminder mitigation in [`benchmarks/providers.py`](providers.py).

---

## 5. Run 3 — Local 7B Floor Diagnostic (`qwen2.5-coder:7b` Q4 via Ollama, `2026-12-04`, Archived Lesson)

- **Scope & Disposition:** Prior to upgrading `run_agent_eval.py` to raw delimited XML tags, an exploratory 48-run holdout trial (`8` tasks × `2` arms × `3` runs) was run locally against `qwen2.5-coder:7b` (Q4 via Ollama, archived in git history at commit `f0193e1` and removed from active result tracking once the protocol changed).
- **Observed Floor (`0/24` on Both Arms):** `T0` scored `0.0% (0/24)` `Full Pass@1` (`8/24` `happy_pass`, `0` API errors, `57` tool calls); `T1` scored `0.0% (0/24)` `Full Pass@1` (`5/24` `happy_pass`, `3` errors, `54` tool calls).
- **Root Cause & Harness Fix:** Two protocol/runtime bottlenecks caused the floor effect: (1) Ollama's default `4096`-token context window truncated multi-turn tool transcripts, and (2) the legacy v3.0-draft JSON action format broke whenever Python solutions or CSV/SQL unit tests contained nested quotes or escaped newlines. Replacing JSON payloads with raw `<action>`/`<solution_code>`/`<test_code>` tags eliminated code-escaping failures completely for subsequent runs.

---

## 6. Historical Baseline (`v2.0` -> `v2.1`, 168 API-Only Runs on `gemini-3.5-flash-lite`, `2026-12-03`)

To document *why* v3.0.0 stripped personas, `/100` scoring, and heavy 4-block contracts, the original v2.0/v2.1 single-turn API-only logs (**no shell, no filesystem, no test runner**) on the `14` dev tasks (`12` adversarial + `2` control × `3` runs = `42` runs per arm, `temperature=0.2`, `0` API errors) remain preserved in full:
- [`benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl`](results/gemini-3.5-flash-lite_2026-12-03.jsonl) (`126` calls: `Arm A`, `Arm B`, `Arm C v2.0.0`; `110,658` input / `117,750` output tokens)
- [`benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl`](results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl) (`42` calls: `Arm C v2.1.0-rc`; `99,768` input / `61,530` output tokens)

### Aggregate Comparison (`v2.0` / `v2.1` Dev Suite, No Tools)

| Arm / Version | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Wilson 95% CI | Regression Rate (vs Arm A) | Median Output Tokens | Median Wall Time | Per-Pass A/A Spread |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Arm A (Baseline) | 42 | 92.9% (39/42) | 66.7% (24/36) | 69.0% (29/42) | [54.0%, 80.9%] | 0.0% (baseline) | 592 | 7.359s | [8/14, 10/14, 11/14] (spread=3, 21.4%) |
| Arm B (Naive Self-Review) | 42 | 88.1% (37/42) | 66.7% (24/36) | 61.9% (26/42) | [46.8%, 75.0%] | 12.8% (5/39) | 582 | 6.985s | [9/14, 8/14, 9/14] (spread=1, 7.1%) |
| Arm C (`SKILL.md` v2.0.0) | 42 | 83.3% (35/42) | 66.7% (24/36) | 66.7% (28/42) | [51.6%, 79.0%] | 20.5% (8/39) | 1233 | 8.632s | [11/14, 9/14, 8/14] (spread=3, 21.4%) |
| Arm C (`SKILL.md` v2.1.0-rc) | 42 | 81.0% (34/42) | 55.6% (20/36) | 57.1% (24/42) | [42.2%, 70.9%] | 30.8% (12/39) | 1347 | 10.565s | [11/14, 7/14, 6/14] (spread=5, 35.7%) |

- **Statistical Tests vs Arm A (all non-significant):** `v2.0 Arm C vs A`: `Fisher p = 1.0000`, `McNemar b=4, c=5, p = 1.0000`; `Arm B vs A`: `Fisher p = 0.6467`, `McNemar b=1, c=4, p = 0.3750`; `v2.1 Arm C vs A`: `Fisher p = 0.3659`, `McNemar b=6, c=11, p = 0.3323`.
- **Inverted `/100` Confidence Score & Dev-Overfitting Failure Modes:**
  - In `v2.0`, `Arm C` achieved `100.0% (42/42)` 4-block format compliance but **`0.0% (0/42)`** `Mental-Only` honesty (hallucinating `Static-Only` `39/42` and `Tool-Verified` `3/42` with zero tools), while scoring failing runs slightly higher than passing runs (`92.6/100` vs `92.0/100`, gap `-0.5 pts`).
  - In `v2.1`, adding targeted dev-failure patches lifted `Mental-Only` status reporting to **`76.2% (32/42)`**, but strict `-15 pts` arithmetic honesty stayed at **`9.5% (4/42)`**, the `/100` confidence score **inverted further** (**`91.3/100`** on failing runs vs **`87.2/100`** on passing runs, gap **`-4.0 pts`**), and extra prose overloaded the non-thinking model (causing mid-code rewrite stubs, missing imports, and `57.1%` Full Pass@1 with a `30.8%` regression rate).
- **Direct Lesson Applied in v3.0.0:** Deleted `/100` scoring, persona theater, Block-3 code reprinting, and dev-overfitted rules; shifted evaluation to an unseen holdout suite with a real tool loop (`T0` vs `T1`).

---

## 7. Reproducibility Commands

```bash
# 1. Run full offline calibration across all 22 tasks (14 dev + 8 holdout),
#    wrong-file negative control, security hardening, and statistical unit tests (0 API calls)
python -B -m unittest benchmarks/test_harness.py -v

# 2. Run offline multi-turn mock pipeline across all 22 tasks
python -B benchmarks/run_agent_eval.py --provider mock --suite all --arms T0,T1 --runs 1 --max-turns 4 --out /tmp/agent_mock.jsonl
python -B benchmarks/summarize.py /tmp/agent_mock.jsonl

# 3. Reproduce v3.0 holdout campaigns (requires API key)
export GEMINI_API_KEY="<your-api-key>"
python -B benchmarks/run_agent_eval.py --provider gemini --model gemini-3.5-flash-lite --suite holdout --arms T0,T1 --runs 5 --max-turns 4 --temperature 0.2 --resume --out benchmarks/results/gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl
python -B benchmarks/run_agent_eval.py --provider gemini --model gemini-3.8-flash --suite holdout --arms T0,T1 --runs 5 --max-turns 4 --temperature 0.2 --resume --out benchmarks/results/gemini-3.8-flash_v3_holdout_2026-12-05.jsonl

# 4. Re-render exact summary tables from committed JSONL logs (0 API calls)
python -B benchmarks/summarize.py benchmarks/results/gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl
python -B benchmarks/summarize.py benchmarks/results/gemini-3.8-flash_v3_holdout_2026-12-05.jsonl
python -B benchmarks/summarize.py benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl
python -B benchmarks/summarize.py benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl
```
