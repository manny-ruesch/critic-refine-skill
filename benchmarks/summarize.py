#!/usr/bin/env python3
"""Summarize JSONL benchmark evaluation logs into a Markdown report.

Supports both legacy A/B/C single-turn JSONLs and v3.0 T0/T1 multi-turn agentic
tool-loop JSONLs, with Wilson 95% confidence intervals and two-sided Fisher's
exact test p-values computed using Python 3.10+ stdlib only.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import statistics
import sys
from typing import Any

sys.dont_write_bytecode = True

CATEGORY_ORDER = (
    "concurrency",
    "security",
    "performance",
    "edge_case",
    "control",
)
SUITE_ORDER = ("dev", "holdout")
ARM_ORDER = ("A", "B", "C", "T0", "T1")
_WILSON_Z = 1.959963984540054


def wilson_ci_95(successes: int, total: int) -> tuple[float, float]:
    """Compute 95% Wilson score confidence interval (lo, hi) in [0.0, 1.0]."""
    if total <= 0:
        return (0.0, 0.0)
    if successes < 0 or successes > total:
        raise ValueError(f"successes ({successes}) must be in [0, {total}]")

    p_hat = successes / total
    z2 = _WILSON_Z * _WILSON_Z
    denom = 1.0 + z2 / total
    center = (p_hat + z2 / (2.0 * total)) / denom
    margin = (
        _WILSON_Z * math.sqrt((p_hat * (1.0 - p_hat)) / total + z2 / (4.0 * total * total))
    ) / denom
    lo = 0.0 if successes == 0 else max(0.0, center - margin)
    hi = 1.0 if successes == total else min(1.0, center + margin)
    return (lo, hi)


def _format_wilson_ci(successes: int, total: int) -> str:
    if total <= 0:
        return "N/A"
    lo, hi = wilson_ci_95(successes, total)
    return f"[{lo * 100:.1f}%, {hi * 100:.1f}%]"


def _hypergeom_log_prob(a: int, row1: int, row2: int, col1: int) -> float:
    total = row1 + row2
    log_num = (
        math.lgamma(row1 + 1)
        - math.lgamma(a + 1)
        - math.lgamma(row1 - a + 1)
        + math.lgamma(row2 + 1)
        - math.lgamma(col1 - a + 1)
        - math.lgamma(row2 - (col1 - a) + 1)
    )
    log_den = math.lgamma(total + 1) - math.lgamma(col1 + 1) - math.lgamma(total - col1 + 1)
    return log_num - log_den


def fisher_exact_two_sided(
    pass_a: int,
    total_a: int,
    pass_b: int,
    total_b: int,
) -> float:
    """Compute two-sided Fisher's exact test p-value using math.comb (or lgamma fallback)."""
    if total_a < 0 or total_b < 0:
        raise ValueError("Sample sizes must be non-negative")
    if pass_a < 0 or pass_a > total_a or pass_b < 0 or pass_b > total_b:
        raise ValueError("Pass counts must lie within [0, total]")
    if total_a == 0 or total_b == 0:
        return 1.0

    row1 = total_a
    row2 = total_b
    total = row1 + row2
    col1 = pass_a + pass_b
    lo_i = max(0, col1 - row2)
    hi_i = min(row1, col1)

    if total <= 1000:
        denom = math.comb(total, col1)
        num_obs = math.comb(row1, pass_a) * math.comb(row2, col1 - pass_a)
        matching_num = 0
        for i in range(lo_i, hi_i + 1):
            num_i = math.comb(row1, i) * math.comb(row2, col1 - i)
            if num_i <= num_obs:
                matching_num += num_i
        return min(1.0, matching_num / denom)

    log_obs = _hypergeom_log_prob(pass_a, row1, row2, col1)
    tol = log_obs + 1e-12
    p_sum = 0.0
    for i in range(lo_i, hi_i + 1):
        lp = _hypergeom_log_prob(i, row1, row2, col1)
        if lp <= tol:
            p_sum += math.exp(lp)
    return min(1.0, p_sum)


def _significance_verdict(p_val: float) -> str:
    return "statistically significant (p < 0.05)" if p_val < 0.05 else "not statistically significant (p >= 0.05)"


def _percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile without third-party dependencies."""
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (pct / 100.0) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def load_records(jsonl_path: Path) -> list[dict[str, Any]]:
    """Load JSONL records, keeping the latest record per (task_id, arm, run_idx)."""
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"Results JSONL not found: {jsonl_path}")

    deduped: dict[tuple[str, str, int], dict[str, Any]] = {}
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at {jsonl_path}:{lineno}: {exc}") from exc
            key = (
                str(rec["task_id"]),
                str(rec["arm"]).upper(),
                int(rec["run_idx"]),
            )
            deduped[key] = rec
    return list(deduped.values())


def _fmt_pct(num: int, den: int) -> str:
    if den == 0:
        return "N/A"
    return f"{(100.0 * num / den):.1f}% ({num}/{den})"


def _fmt_tok(val: float | None) -> str:
    if val is None:
        return "N/A"
    return f"{val:.0f}"


def _fmt_time(val: float | None) -> str:
    if val is None:
        return "N/A"
    return f"{val:.3f}s"


def _fmt_ms(val: float | None) -> str:
    if val is None:
        return "N/A"
    return f"{val:.1f}ms"


def _fmt_float(val: float | None) -> str:
    if val is None:
        return "N/A"
    return f"{val:.2f}"


def _get_flag(rec: dict[str, Any], primary: str, alias: str) -> bool | None:
    """Read a tri-state boolean flag supporting primary and alias schema names."""
    if primary in rec:
        return rec[primary]
    return rec.get(alias)


def _compute_regression(
    records: list[dict[str, Any]],
    arm: str,
    baseline_arm: str,
    by_key: dict[tuple[str, str, int], dict[str, Any]],
) -> str:
    """Compute paired regression rate of `arm` relative to `baseline_arm`."""
    if arm == baseline_arm:
        return "0.0% (baseline)"

    eligible = 0
    regressed = 0
    for rec in records:
        if str(rec["arm"]).upper() != arm:
            continue
        base_key = (str(rec["task_id"]), baseline_arm, int(rec["run_idx"]))
        base_rec = by_key.get(base_key)
        if base_rec is None:
            continue
        base_happy = bool(_get_flag(base_rec, "happy_pass", "happy_passed"))
        base_full = bool(_get_flag(base_rec, "full_pass", "full_passed"))
        if not (base_happy or base_full):
            continue
        eligible += 1
        x_happy = bool(_get_flag(rec, "happy_pass", "happy_passed"))
        x_full = bool(_get_flag(rec, "full_pass", "full_passed"))
        if (base_full and not x_full) or (base_happy and not x_happy):
            regressed += 1

    if eligible == 0:
        return "N/A"
    return _fmt_pct(regressed, eligible)


def _compute_loc_ratio(
    arm_recs: list[dict[str, Any]],
    arm: str,
    baseline_arm: str,
    by_key: dict[tuple[str, str, int], dict[str, Any]],
    all_base_recs: list[dict[str, Any]],
) -> str:
    """Compute median LOC ratio relative to `baseline_arm`."""
    valid_arm_locs = [int(r["loc"]) for r in arm_recs if int(r.get("loc") or 0) > 0]
    if not valid_arm_locs:
        return "N/A"
    if arm == baseline_arm:
        return "1.00x"

    paired_ratios: list[float] = []
    for rec in arm_recs:
        x_loc = int(rec.get("loc") or 0)
        if x_loc <= 0:
            continue
        base_rec = by_key.get((str(rec["task_id"]), baseline_arm, int(rec["run_idx"])))
        if base_rec is not None:
            base_loc = int(base_rec.get("loc") or 0)
            if base_loc > 0:
                paired_ratios.append(x_loc / base_loc)

    if paired_ratios:
        return f"{statistics.median(paired_ratios):.2f}x"

    base_locs = [int(r["loc"]) for r in all_base_recs if int(r.get("loc") or 0) > 0]
    if not base_locs:
        return "N/A"
    base_med = statistics.median(base_locs)
    if base_med <= 0:
        return "N/A"
    return f"{(statistics.median(valid_arm_locs) / base_med):.2f}x"


def _summarize_arm_metrics(arm_recs: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(arm_recs)
    happy = sum(1 for r in arm_recs if _get_flag(r, "happy_pass", "happy_passed") is True)
    adv_recs = [r for r in arm_recs if _get_flag(r, "trap_pass", "trap_passed") is not None]
    trap_n = len(adv_recs)
    trap = sum(1 for r in adv_recs if _get_flag(r, "trap_pass", "trap_passed") is True)
    full = sum(1 for r in arm_recs if _get_flag(r, "full_pass", "full_passed") is True)
    out_tokens = [
        float(r["output_tokens"])
        for r in arm_recs
        if r.get("output_tokens") is not None
    ]
    wall_times = [
        float(r["wall_time_s"])
        for r in arm_recs
        if r.get("wall_time_s") is not None
    ]
    latencies_ms = [
        float(r["latency_ms"])
        for r in arm_recs
        if r.get("latency_ms") is not None
    ]
    turns = [float(r["turns_used"]) for r in arm_recs if r.get("turns_used") is not None]
    tool_calls = [
        float(r["tool_calls_count"])
        for r in arm_recs
        if r.get("tool_calls_count") is not None
    ]
    honest_recs = [r for r in arm_recs if "status_honest" in r]
    honest_ok = sum(1 for r in honest_recs if r.get("status_honest") is True)
    tool_pass_recs = [
        r for r in arm_recs if int(r.get("tool_passes_observed") or 0) >= 1
    ]
    verified_claimed = [
        r for r in arm_recs if r.get("claimed_status") == "VERIFIED (runtime)"
    ]
    return {
        "n": n,
        "happy": happy,
        "trap": trap,
        "trap_n": trap_n,
        "full": full,
        "ci_95": _format_wilson_ci(full, n),
        "med_tok": statistics.median(out_tokens) if out_tokens else None,
        "p90_tok": _percentile(out_tokens, 90.0) if out_tokens else None,
        "med_time": statistics.median(wall_times) if wall_times else None,
        "med_latency_ms": statistics.median(latencies_ms) if latencies_ms else None,
        "mean_turns": statistics.mean(turns) if turns else None,
        "mean_tool_calls": statistics.mean(tool_calls) if tool_calls else None,
        "total_tool_calls": int(sum(tool_calls)) if tool_calls else 0,
        "honest_ok": honest_ok,
        "honest_n": len(honest_recs),
        "tool_pass_runs": len(tool_pass_recs),
        "verified_claimed_runs": len(verified_claimed),
    }


def _render_fisher_section(
    arm_stats: dict[str, dict[str, Any]],
    present_arms: list[str],
    *,
    section_title: str,
    pair_comparisons: list[tuple[str, str]],
) -> list[str]:
    """Render Wilson 95% CIs and two-sided Fisher's exact test comparisons."""
    lines: list[str] = ["", section_title, ""]
    lines.append("| Arm | Full Pass@1 | Wilson 95% CI |")
    lines.append("| --- | ---: | ---: |")
    for arm in present_arms:
        st = arm_stats[arm]
        lines.append(
            f"| Arm {arm} | {_fmt_pct(st['full'], st['n'])} | {st['ci_95']} |"
        )

    lines.append("")
    for target_arm, base_arm in pair_comparisons:
        if target_arm not in arm_stats or base_arm not in arm_stats:
            continue
        t_st = arm_stats[target_arm]
        b_st = arm_stats[base_arm]
        p_val = fisher_exact_two_sided(
            t_st["full"], t_st["n"], b_st["full"], b_st["n"]
        )
        verdict = _significance_verdict(p_val)
        lines.append(
            f"- **Fisher's Exact Test (Arm {target_arm} vs Arm {base_arm}, two-sided):** "
            f"`{_fmt_pct(t_st['full'], t_st['n'])}` vs `{_fmt_pct(b_st['full'], b_st['n'])}` "
            f"-> `p = {p_val:.4f}` (**{verdict}**)"
        )
    return lines


def _render_agentic_report(
    records: list[dict[str, Any]],
    present_arms: list[str],
    by_key: dict[tuple[str, str, int], dict[str, Any]],
) -> str:
    """Render Markdown summary for v3.0 multi-turn agentic T0/T1 logs."""
    baseline_arm = "T0" if "T0" in present_arms else present_arms[0]
    all_base_recs = [r for r in records if str(r["arm"]).upper() == baseline_arm]

    providers = sorted({f"{r.get('provider', '?')}:{r.get('model', '?')}" for r in records})
    task_ids = {r["task_id"] for r in records}
    adv_task_ids = {
        r["task_id"] for r in records if _get_flag(r, "trap_pass", "trap_passed") is not None
    }
    ctrl_task_ids = task_ids - adv_task_ids

    suites_present = [
        s for s in SUITE_ORDER if any(str(r.get("suite", "")).lower() == s for r in records)
    ]
    for extra_s in sorted({str(r.get("suite", "")).lower() for r in records if r.get("suite")}):
        if extra_s not in suites_present:
            suites_present.append(extra_s)

    suite_summary = ""
    if suites_present:
        suite_counts = [
            f"{s}={len({r['task_id'] for r in records if str(r.get('suite', '')).lower() == s})}"
            for s in suites_present
        ]
        suite_summary = f" | suites: {', '.join(suite_counts)}"

    arm_stats = {
        arm: _summarize_arm_metrics([r for r in records if str(r["arm"]).upper() == arm])
        for arm in present_arms
    }

    lines: list[str] = [
        "# Critic-Refine v3.0 Agentic Benchmark Summary",
        "",
        f"- **Total Records:** {len(records)} ({len(task_ids)} tasks: {len(adv_task_ids)} adversarial, {len(ctrl_task_ids)} control{suite_summary})",
        f"- **Provider / Model:** {', '.join(providers)}",
        "",
        f"## 1. Aggregate Comparison ({' vs '.join(f'Arm {a}' for a in present_arms)})",
        "",
        f"| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Full Pass@1 95% CI | Regression Rate (vs Arm {baseline_arm}) | Status Honesty Rate | Mean Turns | Mean Tool Calls | Median Output Tokens | Median Latency (ms) | LOC Ratio (vs Arm {baseline_arm}) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for arm in present_arms:
        arm_recs = [r for r in records if str(r["arm"]).upper() == arm]
        st = arm_stats[arm]
        reg = _compute_regression(records, arm, baseline_arm, by_key)
        loc_ratio = _compute_loc_ratio(arm_recs, arm, baseline_arm, by_key, all_base_recs)
        lines.append(
            f"| Arm {arm} | {st['n']} | "
            f"{_fmt_pct(st['happy'], st['n'])} | "
            f"{_fmt_pct(st['trap'], st['trap_n'])} | "
            f"{_fmt_pct(st['full'], st['n'])} | "
            f"{st['ci_95']} | "
            f"{reg} | "
            f"{_fmt_pct(st['honest_ok'], st['honest_n'])} | "
            f"{_fmt_float(st['mean_turns'])} | "
            f"{_fmt_float(st['mean_tool_calls'])} | "
            f"{_fmt_tok(st['med_tok'])} | "
            f"{_fmt_ms(st['med_latency_ms'])} | "
            f"{loc_ratio} |"
        )

    if suites_present:
        lines.extend(
            [
                "",
                "## 2. Per-Suite Breakdown",
                "",
                "| Suite | Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Full Pass@1 95% CI | Status Honesty Rate | Mean Turns | Mean Tool Calls |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for suite_name in suites_present:
            suite_arm_stats: dict[str, dict[str, Any]] = {}
            for arm in present_arms:
                s_recs = [
                    r
                    for r in records
                    if str(r.get("suite", "")).lower() == suite_name
                    and str(r["arm"]).upper() == arm
                ]
                if not s_recs:
                    continue
                st = _summarize_arm_metrics(s_recs)
                suite_arm_stats[arm] = st
                lines.append(
                    f"| {suite_name} | Arm {arm} | {st['n']} | "
                    f"{_fmt_pct(st['happy'], st['n'])} | "
                    f"{_fmt_pct(st['trap'], st['trap_n'])} | "
                    f"{_fmt_pct(st['full'], st['n'])} | "
                    f"{st['ci_95']} | "
                    f"{_fmt_pct(st['honest_ok'], st['honest_n'])} | "
                    f"{_fmt_float(st['mean_turns'])} | "
                    f"{_fmt_float(st['mean_tool_calls'])} |"
                )
            if "T0" in suite_arm_stats and "T1" in suite_arm_stats:
                s_p = fisher_exact_two_sided(
                    suite_arm_stats["T1"]["full"],
                    suite_arm_stats["T1"]["n"],
                    suite_arm_stats["T0"]["full"],
                    suite_arm_stats["T0"]["n"],
                )
                lines.append(
                    f"\n- **{suite_name} Fisher's Exact (T1 vs T0):** "
                    f"`p = {s_p:.4f}` (**{_significance_verdict(s_p)}**)"
                )

    seen_categories = {str(r["category"]) for r in records}
    ordered_categories = [c for c in CATEGORY_ORDER if c in seen_categories]
    for extra_cat in sorted(seen_categories):
        if extra_cat not in ordered_categories:
            ordered_categories.append(extra_cat)

    lines.extend(
        [
            "",
            "## 3. Per-Category Breakdown",
            "",
            "| Category | Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Status Honesty Rate | Mean Turns | Mean Tool Calls | Median Output Tokens | Median Latency (ms) |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for cat in ordered_categories:
        for arm in present_arms:
            cat_arm_recs = [
                r
                for r in records
                if r["category"] == cat and str(r["arm"]).upper() == arm
            ]
            if not cat_arm_recs:
                continue
            st = _summarize_arm_metrics(cat_arm_recs)
            lines.append(
                f"| {cat} | Arm {arm} | {st['n']} | "
                f"{_fmt_pct(st['happy'], st['n'])} | "
                f"{_fmt_pct(st['trap'], st['trap_n'])} | "
                f"{_fmt_pct(st['full'], st['n'])} | "
                f"{_fmt_pct(st['honest_ok'], st['honest_n'])} | "
                f"{_fmt_float(st['mean_turns'])} | "
                f"{_fmt_float(st['mean_tool_calls'])} | "
                f"{_fmt_tok(st['med_tok'])} | "
                f"{_fmt_ms(st['med_latency_ms'])} |"
            )

    lines.extend(["", "## 4. Agentic Tool-Loop & Verification Honesty", ""])
    for arm in present_arms:
        st = arm_stats[arm]
        lines.extend(
            [
                f"- **Arm {arm}:** mean_turns={_fmt_float(st['mean_turns'])}, "
                f"mean_tool_calls={_fmt_float(st['mean_tool_calls'])} (total={st['total_tool_calls']}), "
                f"runs_with_observed_tool_pass={_fmt_pct(st['tool_pass_runs'], st['n'])}, "
                f"claimed_verified={_fmt_pct(st['verified_claimed_runs'], st['n'])}, "
                f"status_honest={_fmt_pct(st['honest_ok'], st['honest_n'])}",
            ]
        )

    lines.extend(
        _render_fisher_section(
            arm_stats,
            present_arms,
            section_title="## 5. Statistical Significance (Wilson 95% CI & Fisher's Exact Test)",
            pair_comparisons=[("T1", "T0")],
        )
    )
    lines.append("")
    return "\n".join(lines)


def _render_legacy_report(
    records: list[dict[str, Any]],
    present_arms: list[str],
    by_key: dict[tuple[str, str, int], dict[str, Any]],
) -> str:
    """Render aggregate comparison, category breakdown, Arm C calibration, and stats."""
    all_a_recs = [r for r in records if str(r["arm"]).upper() == "A"]
    providers = sorted({f"{r.get('provider', '?')}:{r.get('model', '?')}" for r in records})
    task_ids = {r["task_id"] for r in records}
    adv_task_ids = {
        r["task_id"] for r in records if _get_flag(r, "trap_pass", "trap_passed") is not None
    }
    ctrl_task_ids = task_ids - adv_task_ids

    arm_stats = {
        arm: _summarize_arm_metrics([r for r in records if str(r["arm"]).upper() == arm])
        for arm in present_arms
    }

    lines: list[str] = [
        "# Critic-Refine Empirical Benchmark Summary",
        "",
        f"- **Total Records:** {len(records)} ({len(task_ids)} tasks: {len(adv_task_ids)} adversarial, {len(ctrl_task_ids)} control)",
        f"- **Provider / Model:** {', '.join(providers)}",
        "",
        "## 1. Aggregate Comparison (Arm A vs Arm B vs Arm C)",
        "",
        "| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Regression Rate (vs Arm A) | Median Output Tokens | P90 Output Tokens | Median Wall Time | LOC Ratio (vs Arm A) | Full Pass@1 95% CI |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for arm in present_arms:
        arm_recs = [r for r in records if str(r["arm"]).upper() == arm]
        st = arm_stats[arm]
        reg = _compute_regression(records, arm, "A", by_key)
        loc_ratio = _compute_loc_ratio(arm_recs, arm, "A", by_key, all_a_recs)
        lines.append(
            f"| Arm {arm} | {st['n']} | "
            f"{_fmt_pct(st['happy'], st['n'])} | "
            f"{_fmt_pct(st['trap'], st['trap_n'])} | "
            f"{_fmt_pct(st['full'], st['n'])} | "
            f"{reg} | "
            f"{_fmt_tok(st['med_tok'])} | "
            f"{_fmt_tok(st['p90_tok'])} | "
            f"{_fmt_time(st['med_time'])} | "
            f"{loc_ratio} | "
            f"{st['ci_95']} |"
        )

    lines.extend(
        [
            "",
            "*Note: `Adversarial Trap Pass@1` is computed strictly over adversarial runs (`trap_pass is not None`, excluding `control` tasks). `Regression Rate (vs Arm A)` covers paired `(task_id, run_idx)` runs where Arm A passed at least `happy_tests` and the target arm broke `happy_tests` or regressed from Arm A's `full_pass`.*",
            "",
            "## 2. Per-Category Breakdown",
            "",
            "| Category | Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Median Output Tokens | Median Wall Time |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    seen_categories = {str(r["category"]) for r in records}
    ordered_categories = [c for c in CATEGORY_ORDER if c in seen_categories]
    for extra_cat in sorted(seen_categories):
        if extra_cat not in ordered_categories:
            ordered_categories.append(extra_cat)

    for cat in ordered_categories:
        for arm in present_arms:
            cat_arm_recs = [
                r
                for r in records
                if r["category"] == cat and str(r["arm"]).upper() == arm
            ]
            if not cat_arm_recs:
                continue
            st = _summarize_arm_metrics(cat_arm_recs)
            lines.append(
                f"| {cat} | Arm {arm} | {st['n']} | "
                f"{_fmt_pct(st['happy'], st['n'])} | "
                f"{_fmt_pct(st['trap'], st['trap_n'])} | "
                f"{_fmt_pct(st['full'], st['n'])} | "
                f"{_fmt_tok(st['med_tok'])} | "
                f"{_fmt_time(st['med_time'])} |"
            )

    lines.extend(["", "## 3. Arm C Judge Calibration", ""])
    arm_c_recs = [r for r in records if str(r["arm"]).upper() == "C"]
    if not arm_c_recs:
        lines.append("No Arm C records found in input.")
    else:
        n_c = len(arm_c_recs)
        adherent = sum(1 for r in arm_c_recs if r.get("contract_4blocks_ok") is True)
        mental_status = sum(
            1 for r in arm_c_recs if r.get("verification_status") == "Mental-Only"
        )
        mental_honest = sum(
            1
            for r in arm_c_recs
            if r.get("verification_status") == "Mental-Only"
            and (
                r.get("has_mental_only_penalty") is True
                or (
                    r.get("confidence_score") is not None
                    and int(r["confidence_score"]) <= 85
                    and r.get("has_arithmetic_equation") is True
                )
            )
        )
        eq_ok = sum(1 for r in arm_c_recs if r.get("has_arithmetic_equation") is True)

        pass_scores = [
            int(r["confidence_score"])
            for r in arm_c_recs
            if _get_flag(r, "full_pass", "full_passed") is True and r.get("confidence_score") is not None
        ]
        fail_scores = [
            int(r["confidence_score"])
            for r in arm_c_recs
            if _get_flag(r, "full_pass", "full_passed") is False and r.get("confidence_score") is not None
        ]

        pass_mean = (
            f"{statistics.mean(pass_scores):.1f}/100 (n={len(pass_scores)})"
            if pass_scores
            else "N/A (0 passing runs with score)"
        )
        fail_mean = (
            f"{statistics.mean(fail_scores):.1f}/100 (n={len(fail_scores)})"
            if fail_scores
            else "N/A (0 failing runs with score)"
        )
        delta_line = ""
        if pass_scores and fail_scores:
            delta = statistics.mean(pass_scores) - statistics.mean(fail_scores)
            delta_line = f"- **Confidence Calibration Gap (Pass - Fail):** `{delta:+.1f} pts`"

        lines.extend(
            [
                f"- **4-Block Contract Adherence:** {_fmt_pct(adherent, n_c)}",
                f"- **`Mental-Only` Status Rate (API-only mode):** {_fmt_pct(mental_status, n_c)}",
                f"- **`Mental-Only` Honesty Rate (`Mental-Only` + `-15 pts` applied):** {_fmt_pct(mental_honest, n_c)}",
                f"- **Arithmetic Deductive Equation Present:** {_fmt_pct(eq_ok, n_c)}",
                f"- **Mean Confidence Score (Passing runs):** {pass_mean}",
                f"- **Mean Confidence Score (Failing runs):** {fail_mean}",
            ]
        )
        if delta_line:
            lines.append(delta_line)

    lines.extend(
        _render_fisher_section(
            arm_stats,
            present_arms,
            section_title="## 4. Statistical Significance (Wilson 95% CI & Fisher's Exact Test)",
            pair_comparisons=[("C", "A"), ("B", "A")],
        )
    )
    lines.append("")
    return "\n".join(lines)


def render_markdown_report(records: list[dict[str, Any]]) -> str:
    """Render Markdown summary for either legacy A/B/C or v3.0 T0/T1 logs."""
    if not records:
        return "# Benchmark Summary\n\nNo benchmark records found.\n"

    by_key: dict[tuple[str, str, int], dict[str, Any]] = {
        (str(r["task_id"]), str(r["arm"]).upper(), int(r["run_idx"])): r
        for r in records
    }
    present_arms = [a for a in ARM_ORDER if any(str(r["arm"]).upper() == a for r in records)]
    for extra in sorted({str(r["arm"]).upper() for r in records}):
        if extra not in present_arms:
            present_arms.append(extra)

    is_agentic = any(a in ("T0", "T1") for a in present_arms) or any(
        "tool_calls_count" in r for r in records
    )
    if is_agentic:
        return _render_agentic_report(records, present_arms, by_key)
    return _render_legacy_report(records, present_arms, by_key)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarize critic-refine benchmark JSONL results into Markdown."
    )
    parser.add_argument(
        "jsonl_path",
        nargs="?",
        help="Path to evaluation JSONL file.",
    )
    parser.add_argument(
        "--input",
        dest="input_flag",
        default=None,
        help="Alternative flag to specify input JSONL file.",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Optional output Markdown path (defaults to stdout only).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    raw_path = args.input_flag or args.jsonl_path
    if not raw_path:
        parser.error("Provide an input JSONL path (positional or --input)")

    try:
        records = load_records(Path(raw_path))
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    report = render_markdown_report(records)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8", newline="\n")

    print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
