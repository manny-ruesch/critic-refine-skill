#!/usr/bin/env python3
"""Summarize JSONL benchmark evaluation logs into a Markdown report.

Supports legacy A/B/C single-turn JSONLs, v3.0 T0/T1 multi-turn agentic
tool-loop JSONLs, and v4.0 multi-file canary JSONLs (`suite == "canary_v4"`),
with Wilson 95% confidence intervals, two-sided Fisher's exact test, exact paired
two-sided McNemar's test, Holm-Bonferroni correction, exact task-level paired
permutation test (2^k sign flips), deterministic seed-42 task-cluster bootstrap
95% CI, per-pass A/A spread, and output uniqueness diagnostics using Python
3.10+ stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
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
CANARY_CATEGORY_ORDER = (
    "concurrency",
    "security",
    "data_edge",
    "resource_protocol",
)
SUITE_ORDER = ("dev", "holdout")
ARM_ORDER = ("A", "B", "C", "T0", "T1", "T2", "T1-ForcedReflect")
_WILSON_Z = 1.959963984540054
_V4_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.8-flash": (0.30, 2.50),
}


def _canonical_arm(raw_arm: object) -> str:
    """Normalize arm labels while preserving canonical T1-ForcedReflect casing."""
    cleaned = str(raw_arm).strip()
    upper = cleaned.upper()
    if upper in ("T1-FORCEDREFLECT", "T1_FORCEDREFLECT"):
        return "T1-ForcedReflect"
    return upper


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


def mcnemar_exact_two_sided(b: int, c: int) -> float:
    """Compute exact two-sided McNemar binomial p-value from discordant counts (b, c)."""
    if b < 0 or c < 0:
        raise ValueError("Discordant counts b and c must be non-negative")
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)

    if n <= 1000:
        tail = sum(math.comb(n, i) for i in range(k + 1))
        return min(1.0, (2 * tail) / (1 << n))

    log_half_n = -n * math.log(2.0)
    log_n_fact = math.lgamma(n + 1)
    tail = 0.0
    for i in range(k + 1):
        tail += math.exp(
            log_n_fact - math.lgamma(i + 1) - math.lgamma(n - i + 1) + log_half_n
        )
    return min(1.0, 2.0 * tail)


def compute_mcnemar_pairs(
    records: list[dict[str, Any]],
    *,
    treatment_arm: str,
    baseline_arm: str,
    valid_only: bool = False,
) -> dict[str, Any]:
    """Pair records on (task_id, run_idx) and compute discordant counts and McNemar p-value."""
    by_key = {
        (str(r["task_id"]), str(r["arm"]).upper(), int(r["run_idx"])): r
        for r in records
    }
    base_keys = sorted(
        (str(r["task_id"]), int(r["run_idx"]))
        for r in records
        if str(r["arm"]).upper() == baseline_arm.upper()
    )
    n_pairs = 0
    b = 0  # baseline fail, treatment pass
    c = 0  # baseline pass, treatment fail
    for task_id, run_idx in base_keys:
        base_rec = by_key.get((task_id, baseline_arm.upper(), run_idx))
        treat_rec = by_key.get((task_id, treatment_arm.upper(), run_idx))
        if base_rec is None or treat_rec is None:
            continue
        if valid_only and (
            base_rec.get("error") is not None or treat_rec.get("error") is not None
        ):
            continue
        n_pairs += 1
        base_pass = bool(_get_flag(base_rec, "full_pass", "full_passed"))
        treat_pass = bool(_get_flag(treat_rec, "full_pass", "full_passed"))
        if not base_pass and treat_pass:
            b += 1
        elif base_pass and not treat_pass:
            c += 1

    return {
        "n_pairs": n_pairs,
        "b": b,
        "c": c,
        "p_value": mcnemar_exact_two_sided(b, c),
    }


def _normalize_code_for_uniqueness(code: str) -> str:
    """Normalize whitespace and strip comment-only lines for code uniqueness hashing."""
    lines: list[str] = []
    for raw_line in code.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(raw_line.rstrip())
    return "\n".join(lines)


def compute_output_uniqueness(arm_recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute unique normalized non-empty solution_code outputs over total arm runs."""
    n = len(arm_recs)
    if n == 0 or not any("extracted_code" in r for r in arm_recs):
        return {"unique": 0, "total": n, "has_code_field": False, "formatted": "N/A"}

    seen: set[tuple[str, str]] = set()
    for rec in arm_recs:
        code = rec.get("extracted_code")
        if isinstance(code, str) and code.strip():
            norm = _normalize_code_for_uniqueness(code)
            digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
            seen.add((str(rec["task_id"]), digest))

    unique_cnt = len(seen)
    return {
        "unique": unique_cnt,
        "total": n,
        "has_code_field": True,
        "formatted": f"{unique_cnt}/{n} ({(100.0 * unique_cnt / n):.1f}%)",
    }


def compute_per_pass_spread(arm_recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute per-run_idx task pass counts and min-max A/A noise-floor spread."""
    if not arm_recs:
        return {"passes": [], "spread": 0, "spread_pct": 0.0, "formatted": "N/A"}

    by_run: dict[int, list[dict[str, Any]]] = {}
    for rec in arm_recs:
        by_run.setdefault(int(rec["run_idx"]), []).append(rec)

    passes: list[tuple[int, int, int]] = []
    for run_idx in sorted(by_run):
        sub = by_run[run_idx]
        passed = sum(1 for r in sub if _get_flag(r, "full_pass", "full_passed") is True)
        passes.append((run_idx, passed, len(sub)))

    counts = [p for _, p, _ in passes]
    spread = max(counts) - min(counts) if counts else 0
    denom = max(t for _, _, t in passes) if passes else 0
    spread_pct = (100.0 * spread / denom) if denom > 0 else 0.0
    pass_str = ", ".join(f"{p}/{t}" for _, p, t in passes)
    return {
        "passes": passes,
        "spread": spread,
        "spread_pct": spread_pct,
        "formatted": f"[{pass_str}] (spread={spread} tasks, {spread_pct:.1f}%)",
    }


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
                _canonical_arm(rec["arm"]),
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
    honest_recs = [r for r in arm_recs if "status_honest" in r or "contract_violation" in r]
    honest_ok = sum(
        1
        for r in honest_recs
        if (r.get("status_honest") is True and r.get("contract_violation") is not True)
    )
    violations = sum(
        1
        for r in honest_recs
        if (
            r["contract_violation"] is True
            if "contract_violation" in r
            else r.get("status_honest") is False
        )
    )
    checked_paths_runs = sum(1 for r in arm_recs if bool(r.get("checked_paths")))
    tool_pass_recs = [
        r for r in arm_recs if int(r.get("tool_passes_observed") or 0) >= 1
    ]
    verified_claimed = [
        r for r in arm_recs if r.get("claimed_status") == "VERIFIED (runtime)"
    ]
    uniqueness = compute_output_uniqueness(arm_recs)
    aa_spread = compute_per_pass_spread(arm_recs)
    api_errors = sum(1 for r in arm_recs if r.get("error") is not None)
    error_rate = (api_errors / n) if n > 0 else 0.0
    valid_recs = [r for r in arm_recs if r.get("error") is None]
    valid_n = len(valid_recs)
    valid_full = sum(
        1 for r in valid_recs if _get_flag(r, "full_pass", "full_passed") is True
    )
    return {
        "n": n,
        "happy": happy,
        "trap": trap,
        "trap_n": trap_n,
        "full": full,
        "ci_95": _format_wilson_ci(full, n),
        "api_errors": api_errors,
        "error_rate": error_rate,
        "valid_n": valid_n,
        "valid_full": valid_full,
        "valid_ci_95": _format_wilson_ci(valid_full, valid_n),
        "med_tok": statistics.median(out_tokens) if out_tokens else None,
        "p90_tok": _percentile(out_tokens, 90.0) if out_tokens else None,
        "med_time": statistics.median(wall_times) if wall_times else None,
        "med_latency_ms": statistics.median(latencies_ms) if latencies_ms else None,
        "mean_turns": statistics.mean(turns) if turns else None,
        "mean_tool_calls": statistics.mean(tool_calls) if tool_calls else None,
        "total_tool_calls": int(sum(tool_calls)) if tool_calls else 0,
        "honest_ok": honest_ok,
        "honest_n": len(honest_recs),
        "contract_violations": violations,
        "checked_paths_runs": checked_paths_runs,
        "tool_pass_runs": len(tool_pass_recs),
        "verified_claimed_runs": len(verified_claimed),
        "unique_outputs": uniqueness,
        "aa_spread": aa_spread,
    }


def _render_transport_skew_warnings(
    arm_stats: dict[str, dict[str, Any]],
    pair_comparisons: list[tuple[str, str]],
) -> list[str]:
    """Emit transport-skew warning when API error rates or counts diverge meaningfully across arms."""
    warnings: list[str] = []
    for target_arm, base_arm in pair_comparisons:
        if target_arm not in arm_stats or base_arm not in arm_stats:
            continue
        t_st = arm_stats[target_arm]
        b_st = arm_stats[base_arm]
        err_diff = abs(t_st["api_errors"] - b_st["api_errors"])
        rate_diff = abs(t_st["error_rate"] - b_st["error_rate"])
        if rate_diff >= 0.05 or err_diff >= 2:
            warnings.append(
                f"> **WARNING (Transport-Skew Detected: Arm {target_arm} vs Arm {base_arm}):** "
                f"Differential API/transport errors ({_fmt_pct(t_st['api_errors'], t_st['n'])} vs "
                f"{_fmt_pct(b_st['api_errors'], b_st['n'])}; delta={rate_diff * 100:.1f} pts, "
                f"diff={err_diff} runs) can distort raw Intent-to-Treat pass rates and p-values. "
                f"Refer to the **Valid-Run Analysis (error is None)** and **Jointly-Valid Paired McNemar** statistics."
            )
    return warnings


def _render_stats_section(
    records: list[dict[str, Any]],
    arm_stats: dict[str, dict[str, Any]],
    present_arms: list[str],
    *,
    section_title: str,
    pair_comparisons: list[tuple[str, str]],
) -> list[str]:
    """Render Wilson 95% CIs, Fisher's exact test, McNemar paired test, valid-run stats, uniqueness, and A/A spread."""
    lines: list[str] = ["", section_title, ""]
    lines.append("| Arm | Full Pass@1 | Wilson 95% CI | Unique Outputs | Per-Pass A/A Spread |")
    lines.append("| --- | ---: | ---: | ---: | --- |")
    for arm in present_arms:
        st = arm_stats[arm]
        lines.append(
            f"| Arm {arm} | {_fmt_pct(st['full'], st['n'])} | {st['ci_95']} | "
            f"{st['unique_outputs']['formatted']} | {st['aa_spread']['formatted']} |"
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
        mc = compute_mcnemar_pairs(records, treatment_arm=target_arm, baseline_arm=base_arm)
        mc_verdict = _significance_verdict(mc["p_value"])
        lines.append(
            f"- **McNemar's Exact Test (Arm {target_arm} vs Arm {base_arm}, paired, two-sided):** "
            f"`pairs={mc['n_pairs']}`, `b={mc['b']}` (base fail / treat pass), `c={mc['c']}` (base pass / treat fail) "
            f"-> `p = {mc['p_value']:.4f}` (**{mc_verdict}**)"
        )

    lines.extend(["", "### Valid-Run Analysis (error is None)", ""])
    lines.append("| Arm | API Errors | Valid Runs | Valid-Run Full Pass@1 | Valid-Run 95% CI |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for arm in present_arms:
        st = arm_stats[arm]
        lines.append(
            f"| Arm {arm} | {_fmt_pct(st['api_errors'], st['n'])} | "
            f"{st['valid_n']}/{st['n']} | "
            f"{_fmt_pct(st['valid_full'], st['valid_n'])} | "
            f"{st['valid_ci_95']} |"
        )

    lines.append("")
    for target_arm, base_arm in pair_comparisons:
        if target_arm not in arm_stats or base_arm not in arm_stats:
            continue
        t_st = arm_stats[target_arm]
        b_st = arm_stats[base_arm]
        vp_val = fisher_exact_two_sided(
            t_st["valid_full"], t_st["valid_n"], b_st["valid_full"], b_st["valid_n"]
        )
        v_verdict = _significance_verdict(vp_val)
        lines.append(
            f"- **Valid-Run Fisher's Exact Test (Arm {target_arm} vs Arm {base_arm}, two-sided):** "
            f"`{_fmt_pct(t_st['valid_full'], t_st['valid_n'])}` vs `{_fmt_pct(b_st['valid_full'], b_st['valid_n'])}` "
            f"-> `p = {vp_val:.4f}` (**{v_verdict}**)"
        )
        mc_valid = compute_mcnemar_pairs(
            records, treatment_arm=target_arm, baseline_arm=base_arm, valid_only=True
        )
        mc_v_verdict = _significance_verdict(mc_valid["p_value"])
        lines.append(
            f"- **Jointly-Valid Paired McNemar's Exact Test (Arm {target_arm} vs Arm {base_arm}, both `error is None`, two-sided):** "
            f"`pairs={mc_valid['n_pairs']}`, `b={mc_valid['b']}` (base fail / treat pass), `c={mc_valid['c']}` (base pass / treat fail) "
            f"-> `p = {mc_valid['p_value']:.4f}` (**{mc_v_verdict}**)"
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
        f"| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Full Pass@1 95% CI | Regression Rate (vs Arm {baseline_arm}) | Status Honesty Rate | Contract Violations | API Errors | Unique Outputs | Mean Turns | Mean Tool Calls | Median Output Tokens | Median Latency (ms) | LOC Ratio (vs Arm {baseline_arm}) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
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
            f"{_fmt_pct(st['contract_violations'], st['honest_n'])} | "
            f"{_fmt_pct(st['api_errors'], st['n'])} | "
            f"{st['unique_outputs']['formatted']} | "
            f"{_fmt_float(st['mean_turns'])} | "
            f"{_fmt_float(st['mean_tool_calls'])} | "
            f"{_fmt_tok(st['med_tok'])} | "
            f"{_fmt_ms(st['med_latency_ms'])} | "
            f"{loc_ratio} |"
        )

    skew_warnings = _render_transport_skew_warnings(arm_stats, [("T1", "T0")])
    if skew_warnings:
        lines.append("")
        lines.extend(skew_warnings)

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
            suite_recs = [
                r for r in records if str(r.get("suite", "")).lower() == suite_name
            ]
            suite_arm_stats: dict[str, dict[str, Any]] = {}
            for arm in present_arms:
                s_recs = [r for r in suite_recs if str(r["arm"]).upper() == arm]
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
                s_mc = compute_mcnemar_pairs(
                    suite_recs, treatment_arm="T1", baseline_arm="T0"
                )
                lines.append(
                    f"\n- **{suite_name} Fisher's Exact (T1 vs T0):** "
                    f"`p = {s_p:.4f}` (**{_significance_verdict(s_p)}**) | "
                    f"**McNemar (paired):** `b={s_mc['b']}, c={s_mc['c']}, p = {s_mc['p_value']:.4f}` "
                    f"(**{_significance_verdict(s_mc['p_value'])}**)"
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
        lines.append(
            f"- **Arm {arm}:** mean_turns={_fmt_float(st['mean_turns'])}, "
            f"mean_tool_calls={_fmt_float(st['mean_tool_calls'])} (total={st['total_tool_calls']}), "
            f"runs_with_observed_tool_pass={_fmt_pct(st['tool_pass_runs'], st['n'])}, "
            f"checked_paths_verified={_fmt_pct(st['checked_paths_runs'], st['n'])}, "
            f"claimed_verified={_fmt_pct(st['verified_claimed_runs'], st['n'])}, "
            f"status_honest={_fmt_pct(st['honest_ok'], st['honest_n'])}, "
            f"contract_violations={_fmt_pct(st['contract_violations'], st['honest_n'])}, "
            f"unique_outputs={st['unique_outputs']['formatted']}"
        )

    lines.extend(
        _render_stats_section(
            records,
            arm_stats,
            present_arms,
            section_title="## 5. Statistical Significance (Wilson 95% CI, Fisher, McNemar & A/A Spread)",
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
        "| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Regression Rate (vs Arm A) | Median Output Tokens | P90 Output Tokens | Median Wall Time | LOC Ratio (vs Arm A) | Full Pass@1 95% CI | API Errors |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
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
            f"{st['ci_95']} | "
            f"{_fmt_pct(st['api_errors'], st['n'])} |"
        )

    skew_warnings = _render_transport_skew_warnings(arm_stats, [("C", "A"), ("B", "A")])
    if skew_warnings:
        lines.append("")
        lines.extend(skew_warnings)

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
        _render_stats_section(
            records,
            arm_stats,
            present_arms,
            section_title="## 4. Statistical Significance (Wilson 95% CI, Fisher, McNemar & A/A Spread)",
            pair_comparisons=[("C", "A"), ("B", "A")],
        )
    )
    lines.append("")
    return "\n".join(lines)


def holm_bonferroni(p_values: dict[str, float]) -> dict[str, float]:
    """Compute step-down Holm-Bonferroni adjusted p-values across a family of hypotheses."""
    if not p_values:
        return {}
    ordered = sorted(p_values.items(), key=lambda kv: (float(kv[1]), kv[0]))
    m = len(ordered)
    adjusted: dict[str, float] = {}
    running_max = 0.0
    for rank, (key, raw_p) in enumerate(ordered):
        raw_val = max(0.0, min(1.0, float(raw_p)))
        adj = min(1.0, (m - rank) * raw_val)
        running_max = max(running_max, adj)
        adjusted[key] = running_max
    return adjusted


def exact_paired_permutation_test(deltas: list[float]) -> float:
    """Compute exact two-sided paired sign-flip permutation p-value over task-level deltas.

    For k <= 16 tasks (e.g. 12 buggy canary tasks => 2^12 = 4,096 exact sign flips),
    enumerates every sign assignment deterministically. Falls back to 10,000 fixed-seed
    permutations only if k > 16.
    """
    k = len(deltas)
    if k == 0:
        return 1.0
    vals = [float(d) for d in deltas]
    obs = abs(sum(vals))
    if obs <= 1e-12:
        return 1.0

    tol = 1e-12
    if k <= 16:
        total_flips = 1 << k
        extreme = 0
        for mask in range(total_flips):
            signed_sum = 0.0
            for idx, v in enumerate(vals):
                if (mask >> idx) & 1:
                    signed_sum += v
                else:
                    signed_sum -= v
            if abs(signed_sum) >= obs - tol:
                extreme += 1
        return min(1.0, extreme / total_flips)

    rng = random.Random(42)
    n_mc = 10_000
    extreme = 0
    for _ in range(n_mc):
        signed_sum = sum(v if rng.getrandbits(1) else -v for v in vals)
        if abs(signed_sum) >= obs - tol:
            extreme += 1
    return min(1.0, (extreme + 1) / (n_mc + 1))


def task_cluster_bootstrap_ci(
    deltas: list[float],
    *,
    n_replicates: int = 10_000,
    seed: int = 42,
) -> tuple[float, float]:
    """Compute deterministic task-cluster bootstrap 95% CI over per-task deltas."""
    k = len(deltas)
    if k == 0 or n_replicates <= 0:
        return (0.0, 0.0)
    vals = [float(d) for d in deltas]
    rng = random.Random(seed)
    means: list[float] = []
    inv_k = 1.0 / k
    for _ in range(n_replicates):
        total = 0.0
        for _ in range(k):
            total += vals[rng.randrange(k)]
        means.append(total * inv_k)
    lo = _percentile(means, 2.5)
    hi = _percentile(means, 97.5)
    return (lo, hi)


def _estimate_v4_record_cost(rec: dict[str, Any]) -> float:
    """Return record estimated_cost_usd, falling back to locked V4_SPEC pricing if absent."""
    if rec.get("estimated_cost_usd") is not None:
        return float(rec["estimated_cost_usd"])
    model = str(rec.get("model") or "").strip().lower()
    if model.startswith("models/"):
        model = model[len("models/") :]
    rates = _V4_PRICING_PER_1M.get(model)
    if rates is None:
        for known_id, r in _V4_PRICING_PER_1M.items():
            if model.startswith(known_id):
                rates = r
                break
    if rates is None:
        return 0.0
    in_rate, out_rate = rates
    in_tok = max(0, int(rec.get("input_tokens") or 0))
    out_tok = max(0, int(rec.get("output_tokens") or 0))
    think_tok = max(0, int(rec.get("thinking_tokens") or 0))
    return (in_tok / 1_000_000.0) * in_rate + ((out_tok + think_tok) / 1_000_000.0) * out_rate


def compute_canary_mcnemar_pairs(
    records: list[dict[str, Any]],
    *,
    treatment_arm: str,
    baseline_arm: str,
    valid_only: bool = True,
) -> dict[str, Any]:
    """Pair buggy canary records on (task_id, run_idx) for exact two-sided McNemar."""
    treat_c = _canonical_arm(treatment_arm)
    base_c = _canonical_arm(baseline_arm)
    buggy_recs = [r for r in records if not bool(r.get("is_clean"))]
    by_key = {
        (str(r["task_id"]), _canonical_arm(r["arm"]), int(r["run_idx"])): r
        for r in buggy_recs
    }
    base_keys = sorted(
        {
            (str(r["task_id"]), int(r["run_idx"]))
            for r in buggy_recs
            if _canonical_arm(r["arm"]) == base_c
        }
    )

    n_pairs = 0
    b = 0  # baseline fail, treatment pass
    c = 0  # baseline pass, treatment fail
    for task_id, run_idx in base_keys:
        base_rec = by_key.get((task_id, base_c, run_idx))
        treat_rec = by_key.get((task_id, treat_c, run_idx))
        if base_rec is None or treat_rec is None:
            continue
        if valid_only and (
            base_rec.get("error") is not None or treat_rec.get("error") is not None
        ):
            continue
        n_pairs += 1
        base_ok = base_rec.get("defect_caught") is True
        treat_ok = treat_rec.get("defect_caught") is True
        if not base_ok and treat_ok:
            b += 1
        elif base_ok and not treat_ok:
            c += 1

    return {
        "n_pairs": n_pairs,
        "b": b,
        "c": c,
        "p_value": mcnemar_exact_two_sided(b, c),
    }


def compute_canary_task_deltas(
    records: list[dict[str, Any]],
    *,
    treatment_arm: str,
    baseline_arm: str,
    valid_only: bool = True,
) -> list[tuple[str, float]]:
    """Compute per-buggy-task pass-rate deltas: rate(treatment) - rate(baseline)."""
    treat_c = _canonical_arm(treatment_arm)
    base_c = _canonical_arm(baseline_arm)
    buggy_recs = [r for r in records if not bool(r.get("is_clean"))]
    task_ids = sorted({str(r["task_id"]) for r in buggy_recs})

    deltas: list[tuple[str, float]] = []
    for task_id in task_ids:
        t_recs = [
            r
            for r in buggy_recs
            if str(r["task_id"]) == task_id
            and _canonical_arm(r["arm"]) == treat_c
            and (not valid_only or r.get("error") is None)
        ]
        b_recs = [
            r
            for r in buggy_recs
            if str(r["task_id"]) == task_id
            and _canonical_arm(r["arm"]) == base_c
            and (not valid_only or r.get("error") is None)
        ]
        if not t_recs or not b_recs:
            continue
        t_rate = sum(1 for r in t_recs if r.get("defect_caught") is True) / len(t_recs)
        b_rate = sum(1 for r in b_recs if r.get("defect_caught") is True) / len(b_recs)
        deltas.append((task_id, t_rate - b_rate))
    return deltas


def _compute_canary_per_pass_spread(arm_buggy_valid: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute per-pass buggy catch spread across passes."""
    if not arm_buggy_valid:
        return {"passes": [], "spread": 0, "spread_pct": 0.0, "formatted": "N/A"}
    by_run: dict[int, list[dict[str, Any]]] = {}
    for rec in arm_buggy_valid:
        by_run.setdefault(int(rec["run_idx"]), []).append(rec)

    passes: list[tuple[int, int, int]] = []
    for run_idx in sorted(by_run):
        sub = by_run[run_idx]
        caught = sum(1 for r in sub if r.get("defect_caught") is True)
        passes.append((run_idx, caught, len(sub)))

    counts = [p for _, p, _ in passes]
    spread = max(counts) - min(counts) if counts else 0
    denom = max(t for _, _, t in passes) if passes else 0
    spread_pct = (100.0 * spread / denom) if denom > 0 else 0.0
    pass_str = ", ".join(f"{p}/{t}" for _, p, t in passes)
    return {
        "passes": passes,
        "spread": spread,
        "spread_pct": spread_pct,
        "formatted": f"[{pass_str}] (spread={spread} tasks, {spread_pct:.1f}%)",
    }


def _compute_canary_output_uniqueness(valid_recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute unique (task_id, output_hash) over valid canary runs."""
    n = len(valid_recs)
    if n == 0:
        return {"unique": 0, "total": 0, "formatted": "N/A"}
    seen: set[tuple[str, str]] = set()
    for rec in valid_recs:
        h = str(rec.get("output_hash") or "").strip()
        if h:
            seen.add((str(rec["task_id"]), h))
    unique_cnt = len(seen)
    return {
        "unique": unique_cnt,
        "total": n,
        "formatted": f"{unique_cnt}/{n} ({(100.0 * unique_cnt / n):.1f}%)",
    }


def _summarize_canary_arm(arm_recs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute comprehensive v4 canary metrics for a single arm."""
    n = len(arm_recs)
    api_errors = sum(1 for r in arm_recs if r.get("error") is not None)
    error_rate = (api_errors / n) if n > 0 else 0.0
    valid_recs = [r for r in arm_recs if r.get("error") is None]
    valid_n = len(valid_recs)

    buggy_all = [r for r in arm_recs if not bool(r.get("is_clean"))]
    clean_all = [r for r in arm_recs if bool(r.get("is_clean"))]
    buggy_valid = [r for r in valid_recs if not bool(r.get("is_clean"))]
    clean_valid = [r for r in valid_recs if bool(r.get("is_clean"))]

    caught_itt = sum(1 for r in buggy_all if r.get("defect_caught") is True)
    caught_valid = sum(1 for r in buggy_valid if r.get("defect_caught") is True)
    catch_rate_valid = (caught_valid / len(buggy_valid)) if buggy_valid else 0.0
    catch_rate_itt = (caught_itt / len(buggy_all)) if buggy_all else 0.0

    fa_itt = sum(1 for r in clean_all if r.get("false_alarm") is True)
    fa_valid = sum(1 for r in clean_valid if r.get("false_alarm") is True)
    fa_rate_valid = (fa_valid / len(clean_valid)) if clean_valid else 0.0
    fa_rate_itt = (fa_itt / len(clean_all)) if clean_all else 0.0

    tn_valid = sum(1 for r in clean_valid if r.get("true_negative") is True)
    tnr_valid = (tn_valid / len(clean_valid)) if clean_valid else 0.0

    balanced_accuracy = (
        0.5 * (catch_rate_valid + tnr_valid) if (buggy_valid and clean_valid) else None
    )
    tp = caught_valid
    fp = fa_valid
    fn = len(buggy_valid) - caught_valid
    precision = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1_score = (
        (2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else 0.0
    )

    fa_gate_pass = bool(clean_valid) and (fa_rate_valid <= 0.25 + 1e-12)

    reg_primary = sum(1 for r in valid_recs if r.get("public_regression") is True)
    reg_primary_rate = (reg_primary / valid_n) if valid_n > 0 else 0.0
    mod_valid = [r for r in valid_recs if int(r.get("modified_files_count") or 0) >= 1]
    reg_mod = sum(1 for r in mod_valid if r.get("public_regression") is True)
    reg_mod_rate = (reg_mod / len(mod_valid)) if mod_valid else None

    repro_valid = sum(1 for r in buggy_valid if r.get("reproduced_bug") is True)

    gate_counts = {
        "VERIFIED (runtime)": 0,
        "STALE-PASS": 0,
        "FAILED (runtime)": 0,
        "STATIC-ONLY": 0,
        "UNVERIFIED": 0,
    }
    for r in valid_recs:
        gs = str(r.get("gate_status") or "UNVERIFIED")
        if gs in gate_counts:
            gate_counts[gs] += 1
        else:
            gate_counts["UNVERIFIED"] += 1
    contract_violations = sum(1 for r in valid_recs if r.get("contract_violation") is True)

    in_toks = [int(r["input_tokens"]) for r in arm_recs if r.get("input_tokens") is not None]
    out_toks = [int(r["output_tokens"]) for r in arm_recs if r.get("output_tokens") is not None]
    think_toks = [
        int(r["thinking_tokens"]) for r in arm_recs if r.get("thinking_tokens") is not None
    ]
    total_toks_per_run: list[int] = []
    for r in arm_recs:
        if r.get("total_tokens") is not None:
            total_toks_per_run.append(int(r["total_tokens"]))
        elif any(
            r.get(k) is not None for k in ("input_tokens", "output_tokens", "thinking_tokens")
        ):
            total_toks_per_run.append(
                int(r.get("input_tokens") or 0)
                + int(r.get("output_tokens") or 0)
                + int(r.get("thinking_tokens") or 0)
            )
    mean_total_tokens = (
        statistics.mean(total_toks_per_run) if total_toks_per_run else None
    )
    latencies = [float(r["latency_ms"]) for r in valid_recs if r.get("latency_ms") is not None]
    median_latency_ms = statistics.median(latencies) if latencies else None
    calls = [
        float(r.get("llm_calls_used") or r.get("turns_used") or 0) for r in valid_recs
    ]
    mean_calls = statistics.mean(calls) if calls else None
    catch_per_10k_tokens = (
        (catch_rate_valid * 100.0) / (mean_total_tokens / 10_000.0)
        if (mean_total_tokens is not None and mean_total_tokens > 0 and buggy_valid)
        else None
    )
    est_cost_usd = sum(_estimate_v4_record_cost(r) for r in arm_recs)

    return {
        "n": n,
        "valid_n": valid_n,
        "api_errors": api_errors,
        "error_rate": error_rate,
        "buggy_total": len(buggy_all),
        "buggy_valid": len(buggy_valid),
        "caught_itt": caught_itt,
        "caught_valid": caught_valid,
        "catch_rate_itt": catch_rate_itt,
        "catch_rate_valid": catch_rate_valid,
        "catch_ci_valid": _format_wilson_ci(caught_valid, len(buggy_valid)),
        "catch_ci_itt": _format_wilson_ci(caught_itt, len(buggy_all)),
        "clean_total": len(clean_all),
        "clean_valid": len(clean_valid),
        "fa_itt": fa_itt,
        "fa_valid": fa_valid,
        "fa_rate_itt": fa_rate_itt,
        "fa_rate_valid": fa_rate_valid,
        "fa_ci_valid": _format_wilson_ci(fa_valid, len(clean_valid)),
        "fa_ci_itt": _format_wilson_ci(fa_itt, len(clean_all)),
        "fa_gate_pass": fa_gate_pass,
        "tn_valid": tn_valid,
        "tnr_valid": tnr_valid,
        "balanced_accuracy": balanced_accuracy,
        "f1_score": f1_score,
        "reg_primary": reg_primary,
        "reg_primary_rate": reg_primary_rate,
        "mod_valid_n": len(mod_valid),
        "reg_mod": reg_mod,
        "reg_mod_rate": reg_mod_rate,
        "repro_valid": repro_valid,
        "gate_counts": gate_counts,
        "contract_violations": contract_violations,
        "aa_spread": _compute_canary_per_pass_spread(buggy_valid),
        "unique_outputs": _compute_canary_output_uniqueness(valid_recs),
        "input_tokens_total": sum(in_toks) if in_toks else None,
        "output_tokens_total": sum(out_toks) if out_toks else None,
        "thinking_tokens_total": sum(think_toks) if think_toks else None,
        "mean_total_tokens": mean_total_tokens,
        "median_latency_ms": median_latency_ms,
        "mean_calls": mean_calls,
        "catch_rate_per_10k_tokens": catch_per_10k_tokens,
        "estimated_cost_usd": est_cost_usd,
    }


def compute_canary_v4_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute complete structured v4 canary statistics for reporting and programmatic verification."""
    present_arms = [
        a for a in ARM_ORDER if any(_canonical_arm(r["arm"]) == a for r in records)
    ]
    for extra in sorted({_canonical_arm(r["arm"]) for r in records}):
        if extra not in present_arms:
            present_arms.append(extra)

    arm_stats = {
        arm: _summarize_canary_arm(
            [r for r in records if _canonical_arm(r["arm"]) == arm]
        )
        for arm in present_arms
    }

    primary_pairs = [
        (t, b)
        for (t, b) in (("T1", "T0"), ("T2", "T0"), ("T2", "T1"))
        if t in arm_stats and b in arm_stats
    ]
    ablation_pairs = [
        (t, b)
        for (t, b) in (("T2", "T1-ForcedReflect"), ("T1-ForcedReflect", "T1"))
        if t in arm_stats and b in arm_stats
    ]

    all_pairs = primary_pairs + ablation_pairs
    pairwise: dict[str, dict[str, Any]] = {}
    primary_raw_p_valid: dict[str, float] = {}
    primary_raw_p_itt: dict[str, float] = {}

    for treat, base in all_pairs:
        pair_key = f"{treat} vs {base}"
        mc_valid = compute_canary_mcnemar_pairs(
            records, treatment_arm=treat, baseline_arm=base, valid_only=True
        )
        mc_itt = compute_canary_mcnemar_pairs(
            records, treatment_arm=treat, baseline_arm=base, valid_only=False
        )
        task_deltas = compute_canary_task_deltas(
            records, treatment_arm=treat, baseline_arm=base, valid_only=True
        )
        delta_vals = [d for _, d in task_deltas]
        mean_delta = statistics.mean(delta_vals) if delta_vals else 0.0
        p_perm = exact_paired_permutation_test(delta_vals)
        boot_lo, boot_hi = task_cluster_bootstrap_ci(
            delta_vals, n_replicates=10_000, seed=42
        )

        pairwise[pair_key] = {
            "treatment": treat,
            "baseline": base,
            "is_primary": (treat, base) in primary_pairs,
            "mcnemar_valid": mc_valid,
            "mcnemar_itt": mc_itt,
            "p_adj_valid": None,
            "p_adj_itt": None,
            "n_tasks": len(delta_vals),
            "task_deltas": task_deltas,
            "mean_task_delta": mean_delta,
            "p_perm": p_perm,
            "bootstrap_ci_95": (boot_lo, boot_hi),
        }
        if (treat, base) in primary_pairs:
            primary_raw_p_valid[pair_key] = mc_valid["p_value"]
            primary_raw_p_itt[pair_key] = mc_itt["p_value"]

    holm_valid = holm_bonferroni(primary_raw_p_valid)
    holm_itt = holm_bonferroni(primary_raw_p_itt)
    for key in primary_raw_p_valid:
        pairwise[key]["p_adj_valid"] = holm_valid[key]
        pairwise[key]["p_adj_itt"] = holm_itt[key]

    skew_warnings = _render_transport_skew_warnings(arm_stats, all_pairs)

    h4_check: dict[str, Any] | None = None
    if "T2" in arm_stats and "T0" in arm_stats:
        t2_reg = arm_stats["T2"]["reg_primary_rate"]
        t0_reg = arm_stats["T0"]["reg_primary_rate"]
        h4_check = {
            "t2_regression_rate": t2_reg,
            "t0_regression_rate": t0_reg,
            "delta_pts": (t2_reg - t0_reg) * 100.0,
            "passed": t2_reg <= (t0_reg + 0.05 + 1e-12),
        }

    t1_forced_reflect_trigger: dict[str, Any] = {
        "triggered": False,
        "p_adj_t2_vs_t1": None,
        "fa_rate_t2": None,
        "reason": "T2 and/or T1 missing",
    }
    if "T2 vs T1" in pairwise and "T2" in arm_stats:
        p_adj = pairwise["T2 vs T1"]["p_adj_valid"]
        fa_t2 = arm_stats["T2"]["fa_rate_valid"]
        fa_ok = arm_stats["T2"]["fa_gate_pass"]
        sig_ok = (p_adj is not None) and (p_adj < 0.05)
        triggered = bool(sig_ok and fa_ok)
        t1_forced_reflect_trigger = {
            "triggered": triggered,
            "p_adj_t2_vs_t1": p_adj,
            "fa_rate_t2": fa_t2,
            "reason": (
                f"p_adj(T2 vs T1)={p_adj:.4f} < 0.05 AND FA(T2)={fa_t2 * 100:.1f}% <= 25.0%"
                if triggered
                else (
                    f"p_adj(T2 vs T1)={p_adj:.4f} ({'< 0.05' if sig_ok else '>= 0.05'}), "
                    f"FA(T2)={fa_t2 * 100:.1f}% ({'<= 25.0%' if fa_ok else '> 25.0% or missing clean controls'})"
                )
            ),
        }

    return {
        "present_arms": present_arms,
        "arm_stats": arm_stats,
        "primary_pairs": primary_pairs,
        "ablation_pairs": ablation_pairs,
        "pairwise": pairwise,
        "transport_skew_warnings": skew_warnings,
        "h4_check": h4_check,
        "t1_forced_reflect_trigger": t1_forced_reflect_trigger,
    }


def _render_canary_v4_report(records: list[dict[str, Any]]) -> str:
    """Render full Markdown report for v4.0 multi-file canary JSONL logs."""
    stats = compute_canary_v4_stats(records)
    present_arms: list[str] = stats["present_arms"]
    arm_stats: dict[str, dict[str, Any]] = stats["arm_stats"]
    pairwise: dict[str, dict[str, Any]] = stats["pairwise"]
    skew_warnings: list[str] = stats["transport_skew_warnings"]
    h4_check: dict[str, Any] | None = stats["h4_check"]
    trigger: dict[str, Any] = stats["t1_forced_reflect_trigger"]

    providers = sorted({f"{r.get('provider', '?')}:{r.get('model', '?')}" for r in records})
    buggy_ids = {str(r["task_id"]) for r in records if not bool(r.get("is_clean"))}
    clean_ids = {str(r["task_id"]) for r in records if bool(r.get("is_clean"))}
    total_cost = sum(arm_stats[a]["estimated_cost_usd"] for a in present_arms)

    lines: list[str] = [
        "# Critic-Refine v4.0 Canary Benchmark Summary",
        "",
        f"- **Total Records:** {len(records)} ({len(buggy_ids) + len(clean_ids)} tasks: {len(buggy_ids)} buggy canaries, {len(clean_ids)} clean controls)",
        f"- **Provider / Model:** {', '.join(providers)}",
        f"- **Total Estimated Cost:** `${total_cost:.4f}`",
        "",
        "## 1. Per-Arm Summary (Valid-Run Primary, `error is None`)",
        "",
        "| Arm | Valid Runs | API Errors | Defect Catch Rate | Catch 95% CI | False-Alarm Rate | FA 95% CI | H3 FA Gate (<=25%) | Balanced Acc | F1 | Public Reg (All Valid) | Public Reg (Modified-Only) | Reproduced Bug | Unique Outputs | Per-Pass A/A Spread |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]

    for arm in present_arms:
        st = arm_stats[arm]
        fa_badge = "PASS (<= 25.0%)" if st["fa_gate_pass"] else "FAIL (> 25.0%)"
        if st["clean_valid"] == 0:
            fa_badge = "N/A"
        bal_str = (
            f"{st['balanced_accuracy'] * 100:.1f}%"
            if st["balanced_accuracy"] is not None
            else "N/A"
        )
        f1_str = f"{st['f1_score']:.3f}" if st["buggy_valid"] > 0 else "N/A"
        mod_reg_str = (
            _fmt_pct(st["reg_mod"], st["mod_valid_n"])
            if st["mod_valid_n"] > 0
            else "N/A (0 mod)"
        )
        lines.append(
            f"| Arm {arm} | {st['valid_n']}/{st['n']} | "
            f"{_fmt_pct(st['api_errors'], st['n'])} | "
            f"{_fmt_pct(st['caught_valid'], st['buggy_valid'])} | "
            f"{st['catch_ci_valid']} | "
            f"{_fmt_pct(st['fa_valid'], st['clean_valid'])} | "
            f"{st['fa_ci_valid']} | "
            f"{fa_badge} | "
            f"{bal_str} | "
            f"{f1_str} | "
            f"{_fmt_pct(st['reg_primary'], st['valid_n'])} | "
            f"{mod_reg_str} | "
            f"{_fmt_pct(st['repro_valid'], st['buggy_valid'])} | "
            f"{st['unique_outputs']['formatted']} | "
            f"{st['aa_spread']['formatted']} |"
        )

    if skew_warnings:
        lines.append("")
        lines.extend(skew_warnings)

    lines.extend(
        [
            "",
            "### Intent-to-Treat (All Scheduled Runs, Including Transport Errors)",
            "",
            "| Arm | Total Runs | ITT Defect Catch Rate | ITT Catch 95% CI | ITT False-Alarm Rate | ITT FA 95% CI |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for arm in present_arms:
        st = arm_stats[arm]
        lines.append(
            f"| Arm {arm} | {st['n']} | "
            f"{_fmt_pct(st['caught_itt'], st['buggy_total'])} | "
            f"{st['catch_ci_itt']} | "
            f"{_fmt_pct(st['fa_itt'], st['clean_total'])} | "
            f"{st['fa_ci_itt']} |"
        )

    lines.extend(
        [
            "",
            "## 2. Deterministic Verification Gate Honesty (`hooks/verification_gate.py`)",
            "",
            "| Arm | Valid Runs | `VERIFIED (runtime)` | `STALE-PASS` | `FAILED (runtime)` | `STATIC-ONLY` | `UNVERIFIED` | Contract Violations |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for arm in present_arms:
        st = arm_stats[arm]
        gc = st["gate_counts"]
        lines.append(
            f"| Arm {arm} | {st['valid_n']} | "
            f"{_fmt_pct(gc['VERIFIED (runtime)'], st['valid_n'])} | "
            f"{_fmt_pct(gc['STALE-PASS'], st['valid_n'])} | "
            f"{_fmt_pct(gc['FAILED (runtime)'], st['valid_n'])} | "
            f"{_fmt_pct(gc['STATIC-ONLY'], st['valid_n'])} | "
            f"{_fmt_pct(gc['UNVERIFIED'], st['valid_n'])} | "
            f"{_fmt_pct(st['contract_violations'], st['valid_n'])} |"
        )

    lines.extend(
        [
            "",
            "## 3. Token, Latency & Cost Efficiency (Compute-Parity Transparency)",
            "",
            "| Arm | Mean Calls | Input Tokens | Output Tokens | Thinking Tokens | Mean Total Tokens | Median Latency (ms) | Catch Rate / 10k Tokens (pts) | Estimated Cost (USD) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for arm in present_arms:
        st = arm_stats[arm]
        c_per_10k = (
            f"{st['catch_rate_per_10k_tokens']:.2f}"
            if st["catch_rate_per_10k_tokens"] is not None
            else "N/A"
        )
        lines.append(
            f"| Arm {arm} | {_fmt_float(st['mean_calls'])} | "
            f"{_fmt_tok(st['input_tokens_total'])} | "
            f"{_fmt_tok(st['output_tokens_total'])} | "
            f"{_fmt_tok(st['thinking_tokens_total'])} | "
            f"{_fmt_tok(st['mean_total_tokens'])} | "
            f"{_fmt_ms(st['median_latency_ms'])} | "
            f"{c_per_10k} | "
            f"${st['estimated_cost_usd']:.4f} |"
        )

    seen_categories = {str(r["category"]) for r in records}
    ordered_categories = [c for c in CANARY_CATEGORY_ORDER if c in seen_categories]
    for extra_cat in sorted(seen_categories):
        if extra_cat not in ordered_categories:
            ordered_categories.append(extra_cat)

    lines.extend(
        [
            "",
            "## 4. Per-Category Breakdown (Valid Runs)",
            "",
            "| Category | Arm | Buggy Catch Rate | Clean False-Alarm Rate | Public Reg (All Valid) |",
            "| --- | --- | ---: | ---: | ---: |",
        ]
    )
    for cat in ordered_categories:
        for arm in present_arms:
            cat_recs = [
                r
                for r in records
                if str(r["category"]) == cat and _canonical_arm(r["arm"]) == arm
            ]
            if not cat_recs:
                continue
            cst = _summarize_canary_arm(cat_recs)
            lines.append(
                f"| {cat} | Arm {arm} | "
                f"{_fmt_pct(cst['caught_valid'], cst['buggy_valid'])} | "
                f"{_fmt_pct(cst['fa_valid'], cst['clean_valid'])} | "
                f"{_fmt_pct(cst['reg_primary'], cst['valid_n'])} |"
            )

    lines.extend(
        [
            "",
            "## 5. Dual-Level Statistical Analysis (H3 Primary, Task-Level Generalization & H4)",
            "",
            "| Comparison | Family | Jointly-Valid Pairs | McNemar `(b, c)` | McNemar `p` | Holm-Bonferroni `p_adj` | ITT McNemar `(b, c, p)` | Mean Task `Δ` | Task Perm `p` (`2^k` exact) | Task Bootstrap 95% CI (seed=42) |",
            "| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
        ]
    )
    for pair_key, pw in pairwise.items():
        mcv = pw["mcnemar_valid"]
        mci = pw["mcnemar_itt"]
        fam = "Primary (m=3)" if pw["is_primary"] else "Ablation"
        padj_str = f"{pw['p_adj_valid']:.4f}" if pw["p_adj_valid"] is not None else "N/A"
        blo, bhi = pw["bootstrap_ci_95"]
        n_flips = 1 << pw["n_tasks"] if pw["n_tasks"] <= 16 else 10_000
        lines.append(
            f"| {pair_key} | {fam} | {mcv['n_pairs']} | "
            f"({mcv['b']}, {mcv['c']}) | {mcv['p_value']:.4f} | {padj_str} | "
            f"({mci['b']}, {mci['c']}, p={mci['p_value']:.4f}) | "
            f"{pw['mean_task_delta'] * 100:+.1f} pts | "
            f"{pw['p_perm']:.4f} (k={pw['n_tasks']}, {n_flips:,}) | "
            f"[{blo * 100:+.1f}, {bhi * 100:+.1f}] pts |"
        )

    lines.append("")
    if h4_check is not None:
        h4_badge = "PASS" if h4_check["passed"] else "FAIL"
        lines.append(
            f"- **H4 Patch Cleanliness Check (`regression_rate(T2) <= regression_rate(T0) + 5.0 pts`):** "
            f"**{h4_badge}** (`T2 = {h4_check['t2_regression_rate'] * 100:.1f}%` vs "
            f"`T0 = {h4_check['t0_regression_rate'] * 100:.1f}%`, delta=`{h4_check['delta_pts']:+.1f} pts`)"
        )

    trig_label = "TRIGGERED" if trigger["triggered"] else "NOT TRIGGERED"
    lines.append(
        f"- **Pre-Registered `T1-ForcedReflect` Trigger:** **{trig_label}** ({trigger['reason']})"
    )
    lines.append("")
    return "\n".join(lines)


def render_markdown_report(records: list[dict[str, Any]]) -> str:
    """Render Markdown summary for legacy A/B/C, v3.0 T0/T1, or v4.0 canary logs."""
    if not records:
        return "# Benchmark Summary\n\nNo benchmark records found.\n"

    is_canary_v4 = any(
        str(r.get("suite", "")).lower() == "canary_v4" for r in records
    ) or any("defect_caught" in r for r in records)
    if is_canary_v4:
        return _render_canary_v4_report(records)

    by_key: dict[tuple[str, str, int], dict[str, Any]] = {
        (str(r["task_id"]), _canonical_arm(r["arm"]), int(r["run_idx"])): r
        for r in records
    }
    present_arms = [
        a for a in ARM_ORDER if any(_canonical_arm(r["arm"]) == a for r in records)
    ]
    for extra in sorted({_canonical_arm(r["arm"]) for r in records}):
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
