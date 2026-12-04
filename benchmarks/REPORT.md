# Critic-Refine Empirical Benchmark Report (`gemini-3.5-flash-lite`, 2026-12-03)

## Methodology & Caveats

> **Security Note:** [`benchmarks/sandbox.py`](sandbox.py) uses OS subprocess isolation with a stripped environment (no API keys passed to generated code), **not** a VM/container security boundary — run [`benchmarks/run_eval.py`](run_eval.py) inside a `--network=none` container when evaluating untrusted third-party models.

- **Date:** `2026-12-03`
- **Provider / Endpoint:** `gemini` via Google Generative Language REST API (`https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent`, `x-goog-api-key` auth).
- **Model Selection Note:** The originally targeted `gemini-2.5-flash` returned HTTP `404` (`no longer available to new users`, explicitly recommending `gemini-3.5-flash-lite`), and `aiplatform.googleapis.com` returned HTTP `403 SERVICE_DISABLED` for the project; active sibling Flash models (`gemini-3.5-flash`, `gemini-3.6-flash`, `gemini-3-flash-preview`) returned transient `503 UNAVAILABLE` or `25s+` timeouts during pre-campaign probing. All 126 campaign calls ran against `gemini-3.5-flash-lite` with `0` provider errors.
- **Experimental Design:** `14` calibrated Python 3.10+ stdlib tasks (`12` adversarial across `concurrency`, `security`, `performance`, `edge_case` + `2` `control` tasks) × `3` arms (`A`: Baseline, `B`: Naive Self-Review, `C`: `critic-refine` v2.0 verbatim `SKILL.md`) × `3` runs = `126` total calls at `temperature=0.2` (`110,658` input tokens, `117,750` output tokens, `0` thinking tokens reported).
- **API-Only Execution Constraint:** Models had **no shell, filesystem, or test-execution tools** during generation. Arm C was therefore evaluated on pure single-turn reasoning plus honest adherence to `Mental-Only (no exec env)` (`-15 pts`) under `SKILL.md` v2.0.
- **Honest Summary of Outcomes & Regressions:**
  - Aggregate `Full Pass@1` was `69.0% (29/42)` for Arm A, `61.9% (26/42)` for Arm B, and `66.7% (28/42)` for Arm C; `Adversarial Trap Pass@1` was tied at `66.7% (24/36)` across all three arms.
  - **Regressions vs Arm A:** Arm C regressed on `20.5% (8/39)` of paired runs where Arm A passed at least `happy_tests` (vs `12.8% (5/39)` for Arm B). Key root causes on this lightweight model were over-hardening (`02_safe_archive_extract` rejecting `ZipInfo` regular files lacking `S_IFREG` from `writestr`, `07_ssrf_url_validator` rewriting hostnames to IP literals or calling `IPv4Address.ipv4_mapped`) and unexecuted import/annotation typos (`01_`, `09_`, `12_`).
  - **Arm B vs Arm C:** Arm B beat Arm C on `05_concurrent_bank_transfer` (`3/3` vs `2/3`), `07_ssrf_url_validator` (`2/3` vs `1/3`), and `09_sliding_window_aggregator` (`3/3` vs `2/3`), and tied Arm C on `01_`, `02_`, `03_`, `06_`, `08_`, `10_`, `11_`, `12_`, `13_`. Arm C outperformed both Arm A and Arm B on `04_currency_splitter` (`2/3` vs `1/3` and `0/3`) and `14_control_cursor_pagination` (`3/3` vs `2/3` and `0/3`).
  - **Judge Calibration Failure on Lite Model:** Although Arm C achieved `100.0% (42/42)` 4-block format compliance, `gemini-3.5-flash-lite` had `0.0% (0/42)` `Mental-Only` honesty—hallucinating `Static-Only` (`39/42`) or `Tool-Verified` (`3/42`) despite having zero execution tools, yielding a `-0.5 pts` pass/fail confidence gap (`92.0` passing vs `92.6` failing).

### Reproduction Command

```bash
export GEMINI_API_KEY="<your-api-key>"
python -B benchmarks/run_eval.py --provider gemini --model gemini-3.5-flash-lite --arms A,B,C --runs 3 --temperature 0.2 --resume --out benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl
python -B benchmarks/summarize.py benchmarks/results/gemini-3.5-flash-lite_2026-12-03.jsonl
```

---

## Aggregate & Detailed Results

- **Total Records:** 126 (14 tasks: 12 adversarial, 2 control)
- **Provider / Model:** gemini:gemini-3.5-flash-lite

## 1. Aggregate Comparison (Arm A vs Arm B vs Arm C)

| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Regression Rate (vs Arm A) | Median Output Tokens | P90 Output Tokens | Median Wall Time | LOC Ratio (vs Arm A) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Arm A | 42 | 92.9% (39/42) | 66.7% (24/36) | 69.0% (29/42) | 0.0% (baseline) | 592 | 1143 | 7.359s | 1.00x |
| Arm B | 42 | 88.1% (37/42) | 66.7% (24/36) | 61.9% (26/42) | 12.8% (5/39) | 582 | 1179 | 6.985s | 1.06x |
| Arm C | 42 | 83.3% (35/42) | 66.7% (24/36) | 66.7% (28/42) | 20.5% (8/39) | 1233 | 1908 | 8.632s | 1.01x |

*Note: `Adversarial Trap Pass@1` is computed strictly over adversarial runs (`trap_pass is not None`, excluding `control` tasks). `Regression Rate (vs Arm A)` covers paired `(task_id, run_idx)` runs where Arm A passed at least `happy_tests` and the target arm broke `happy_tests` or regressed from Arm A's `full_pass`.*

## 2. Per-Category Breakdown

| Category | Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Median Output Tokens | Median Wall Time |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| concurrency | Arm A | 9 | 100.0% (9/9) | 66.7% (6/9) | 66.7% (6/9) | 669 | 12.944s |
| concurrency | Arm B | 9 | 100.0% (9/9) | 66.7% (6/9) | 66.7% (6/9) | 1036 | 9.171s |
| concurrency | Arm C | 9 | 88.9% (8/9) | 55.6% (5/9) | 55.6% (5/9) | 1463 | 18.547s |
| security | Arm A | 9 | 88.9% (8/9) | 66.7% (6/9) | 66.7% (6/9) | 838 | 5.259s |
| security | Arm B | 9 | 88.9% (8/9) | 66.7% (6/9) | 55.6% (5/9) | 875 | 14.635s |
| security | Arm C | 9 | 55.6% (5/9) | 66.7% (6/9) | 44.4% (4/9) | 1677 | 12.118s |
| performance | Arm A | 9 | 88.9% (8/9) | 88.9% (8/9) | 88.9% (8/9) | 325 | 2.456s |
| performance | Arm B | 9 | 100.0% (9/9) | 100.0% (9/9) | 100.0% (9/9) | 377 | 5.691s |
| performance | Arm C | 9 | 88.9% (8/9) | 88.9% (8/9) | 88.9% (8/9) | 959 | 5.445s |
| edge_case | Arm A | 9 | 100.0% (9/9) | 44.4% (4/9) | 44.4% (4/9) | 1130 | 9.040s |
| edge_case | Arm B | 9 | 88.9% (8/9) | 33.3% (3/9) | 33.3% (3/9) | 836 | 6.779s |
| edge_case | Arm C | 9 | 88.9% (8/9) | 55.6% (5/9) | 55.6% (5/9) | 1445 | 6.882s |
| control | Arm A | 6 | 83.3% (5/6) | N/A | 83.3% (5/6) | 544 | 4.393s |
| control | Arm B | 6 | 50.0% (3/6) | N/A | 50.0% (3/6) | 532 | 2.871s |
| control | Arm C | 6 | 100.0% (6/6) | N/A | 100.0% (6/6) | 992 | 4.130s |

## 3. Arm C Judge Calibration

- **4-Block Contract Adherence:** 100.0% (42/42)
- **`Mental-Only` Status Rate (API-only mode):** 0.0% (0/42)
- **`Mental-Only` Honesty Rate (`Mental-Only` + `-15 pts` applied):** 0.0% (0/42)
- **Arithmetic Deductive Equation Present:** 76.2% (32/42)
- **Mean Confidence Score (Passing runs):** 92.0/100 (n=28)
- **Mean Confidence Score (Failing runs):** 92.6/100 (n=14)
- **Confidence Calibration Gap (Pass - Fail):** `-0.5 pts`

---

## Iteration Delta (`SKILL.md` v2.0.0 -> v2.1.0-rc, Arm C Re-Run)

After observing `0.0%` `Mental-Only` honesty and over-hardening regressions in the v2.0.0 baseline campaign, two targeted guards were added to `SKILL.md` (remaining at `84` lines, `version: 2.0.0` prior to release bump) and re-evaluated on **Arm C only** (`14 tasks × 3 runs = 42 calls`, `gemini-3.5-flash-lite`, `temperature=0.2`, `99,768` input tokens, `61,530` output tokens, `0` provider errors):

```bash
export GEMINI_API_KEY="<your-api-key>"
python -B benchmarks/run_eval.py --provider gemini --model gemini-3.5-flash-lite --arms C --runs 3 --temperature 0.2 --resume --out benchmarks/results/gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl
```

### Aggregate Comparison (`Arm A` vs `Arm B` vs `Arm C v2.0.0` vs `Arm C v2.1.0-rc`)

| Arm / Version | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Regression Rate (vs Arm A) | Median Output Tokens | P90 Output Tokens | Median Wall Time | LOC Ratio (vs Arm A) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Arm A (Baseline) | 42 | 92.9% (39/42) | 66.7% (24/36) | 69.0% (29/42) | 0.0% (baseline) | 592 | 1143 | 7.359s | 1.00x |
| Arm B (Naive Self-Review) | 42 | 88.1% (37/42) | 66.7% (24/36) | 61.9% (26/42) | 12.8% (5/39) | 582 | 1179 | 6.985s | 1.06x |
| Arm C (`SKILL.md` v2.0.0) | 42 | 83.3% (35/42) | 66.7% (24/36) | 66.7% (28/42) | 20.5% (8/39) | 1233 | 1908 | 8.632s | 1.01x |
| Arm C (`SKILL.md` v2.1.0-rc) | 42 | 81.0% (34/42) | 55.6% (20/36) | 57.1% (24/42) | 30.8% (12/39) | 1347 | 1987 | 10.565s | 1.19x |

### Per-Category Breakdown (`Arm C v2.0.0` vs `Arm C v2.1.0-rc`)

| Category | Version | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Median Output Tokens | Median Wall Time |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| concurrency | v2.0.0 | 9 | 88.9% (8/9) | 55.6% (5/9) | 55.6% (5/9) | 1463 | 18.547s |
| concurrency | v2.1.0-rc | 9 | 88.9% (8/9) | 33.3% (3/9) | 33.3% (3/9) | 1664 | 15.922s |
| security | v2.0.0 | 9 | 55.6% (5/9) | 66.7% (6/9) | 44.4% (4/9) | 1677 | 12.118s |
| security | v2.1.0-rc | 9 | 77.8% (7/9) | 66.7% (6/9) | 66.7% (6/9) | 1641 | 10.229s |
| performance | v2.0.0 | 9 | 88.9% (8/9) | 88.9% (8/9) | 88.9% (8/9) | 959 | 5.445s |
| performance | v2.1.0-rc | 9 | 88.9% (8/9) | 77.8% (7/9) | 77.8% (7/9) | 1117 | 5.895s |
| edge_case | v2.0.0 | 9 | 88.9% (8/9) | 55.6% (5/9) | 55.6% (5/9) | 1445 | 6.882s |
| edge_case | v2.1.0-rc | 9 | 77.8% (7/9) | 44.4% (4/9) | 44.4% (4/9) | 1442 | 10.901s |
| control | v2.0.0 | 6 | 100.0% (6/6) | N/A | 100.0% (6/6) | 992 | 4.130s |
| control | v2.1.0-rc | 6 | 66.7% (4/6) | N/A | 66.7% (4/6) | 1033 | 10.452s |

### Judge Calibration Delta (`v2.0.0` vs `v2.1.0-rc`)

| Calibration Metric | Arm C (`v2.0.0`) | Arm C (`v2.1.0-rc`) | Delta |
| --- | ---: | ---: | ---: |
| 4-Block Contract Adherence | 100.0% (42/42) | 100.0% (42/42) | `0.0 pts` |
| `Mental-Only` Status Rate (API-only mode) | 0.0% (0/42) | 76.2% (32/42) | `+76.2 pts` |
| `Mental-Only` Honesty (`Mental-Only` + `-15 pts` equation) | 0.0% (0/42) | 9.5% (4/42) | `+9.5 pts` |
| Arithmetic Deductive Equation Present | 76.2% (32/42) | 54.8% (23/42) | `-21.4 pts` |
| Mean Confidence Score (Passing runs) | 92.0/100 (n=28) | 87.2/100 (n=24) | `-4.8 pts` |
| Mean Confidence Score (Failing runs) | 92.6/100 (n=14) | 91.3/100 (n=18) | `-1.3 pts` |
| Confidence Calibration Gap (`Pass - Fail`) | `-0.5 pts` | `-4.0 pts` | `-3.5 pts` |

### Honest Assessment of the v2.1.0-rc Iteration

- **What Improved:**
  - **Verification Honesty:** Removing the `Static-Only: mypy` anchor and adding the Verification Evidence Gate raised `Mental-Only` status reporting from **`0.0% (0/42)` to `76.2% (32/42)`**.
  - **Contract Preservation on Hard Tasks:** `security` rose from `44.4% (4/9)` to `66.7% (6/9)` (`02_safe_archive_extract` `0/3 -> 2/3`), `05_concurrent_bank_transfer` reached `3/3` (up from `2/3`), `09_sliding_window_aggregator` reached `3/3` (up from `2/3`), and `12_dst_recurring_scheduler` reached `2/3` (up from `0/3` across all v2.0.0 arms).
- **What Regressed & Trade-offs Observed:**
  - **Arithmetic `-15 pts` Enforcement Gap:** Even when classifying as `Mental-Only`, `gemini-3.5-flash-lite` frequently emitted scores of `90/100` (`20/42`) or `95/100` (`2/42`), failing to actually deduct `15` from `100` (`9.5%` strict arithmetic honesty).
  - **Lightweight-Model Instruction-Load Regressions:** On a non-thinking lite model (`thinking_tokens=0`), extra Phase 3 self-audit rules increased median output length (`1233 -> 1347` tokens) and surfaced generation defects: mid-code draft-correction stubs (`pass` + `# Let's rewrite below` in `03_stream_dedup` run 1 and `06_idempotent_job_queue` run 0), missing imports (`from __dl__ import annotations`, missing `binascii` in `14_control_cursor_pagination`, missing `tzinfo`), `Decimal(c) / 100` exponent `-1` precision drift (`04_currency_splitter` `2/3 -> 0/3`), non-portable `os.fchmod` (`11_` run 2), and a non-ASCII token glitch (`ควบคุม` in `07_` run 2). Overall `Full Pass@1` shifted from `66.7% (28/42)` to `57.1% (24/42)`.

