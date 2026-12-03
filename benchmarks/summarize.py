#!/usr/bin/env python3
"""Summarize JSONL benchmark evaluation logs into a Markdown report.

Uses Python 3.10+ standard library only.
"""

from __future__ import annotations

import argparse
import json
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
ARM_ORDER = ("A", "B", "C")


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


def _get_flag(rec: dict[str, Any], primary: str, alias: str) -> bool | None:
    """Read a tri-state boolean flag supporting primary and alias schema names."""
    if primary in rec:
        return rec[primary]
    return rec.get(alias)


def _compute_regression(
    records: list[dict[str, Any]],
    arm: str,
    by_key: dict[tuple[str, str, int], dict[str, Any]],
) -> str:
    """Compute paired regression rate of `arm` relative to Arm A."""
    if arm == "A":
        return "0.0% (baseline)"

    eligible = 0
    regressed = 0
    for rec in records:
        if rec["arm"] != arm:
            continue
        a_key = (str(rec["task_id"]), "A", int(rec["run_idx"]))
        a_rec = by_key.get(a_key)
        if a_rec is None:
            continue
        a_happy = bool(_get_flag(a_rec, "happy_pass", "happy_passed"))
        a_full = bool(_get_flag(a_rec, "full_pass", "full_passed"))
        if not (a_happy or a_full):
            continue
        eligible += 1
        x_happy = bool(_get_flag(rec, "happy_pass", "happy_passed"))
        x_full = bool(_get_flag(rec, "full_pass", "full_passed"))
        if (a_full and not x_full) or (a_happy and not x_happy):
            regressed += 1

    if eligible == 0:
        return "N/A"
    return _fmt_pct(regressed, eligible)


def _compute_loc_ratio(
    arm_recs: list[dict[str, Any]],
    arm: str,
    by_key: dict[tuple[str, str, int], dict[str, Any]],
    all_a_recs: list[dict[str, Any]],
) -> str:
    """Compute median LOC ratio relative to Arm A."""
    valid_arm_locs = [int(r["loc"]) for r in arm_recs if int(r.get("loc") or 0) > 0]
    if not valid_arm_locs:
        return "N/A"
    if arm == "A":
        return "1.00x"

    paired_ratios: list[float] = []
    for rec in arm_recs:
        x_loc = int(rec.get("loc") or 0)
        if x_loc <= 0:
            continue
        a_rec = by_key.get((str(rec["task_id"]), "A", int(rec["run_idx"])))
        if a_rec is not None:
            a_loc = int(a_rec.get("loc") or 0)
            if a_loc > 0:
                paired_ratios.append(x_loc / a_loc)

    if paired_ratios:
        return f"{statistics.median(paired_ratios):.2f}x"

    a_locs = [int(r["loc"]) for r in all_a_recs if int(r.get("loc") or 0) > 0]
    if not a_locs:
        return "N/A"
    a_med = statistics.median(a_locs)
    if a_med <= 0:
        return "N/A"
    return f"{(statistics.median(valid_arm_locs) / a_med):.2f}x"


def _summarize_arm_metrics(
    arm_recs: list[dict[str, Any]],
) -> dict[str, Any]:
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
    return {
        "n": n,
        "happy": happy,
        "trap": trap,
        "trap_n": trap_n,
        "full": full,
        "med_tok": statistics.median(out_tokens) if out_tokens else None,
        "p90_tok": _percentile(out_tokens, 90.0) if out_tokens else None,
        "med_time": statistics.median(wall_times) if wall_times else None,
    }


def render_markdown_report(records: list[dict[str, Any]]) -> str:
    """Render aggregate comparison, category breakdown, and Arm C judge calibration."""
    if not records:
        return "# Benchmark Summary\n\nNo benchmark records found.\n"

    by_key: dict[tuple[str, str, int], dict[str, Any]] = {
        (str(r["task_id"]), str(r["arm"]).upper(), int(r["run_idx"])): r
        for r in records
    }
    present_arms = [a for a in ARM_ORDER if any(r["arm"] == a for r in records)]
    for extra in sorted({str(r["arm"]).upper() for r in records}):
        if extra not in present_arms:
            present_arms.append(extra)

    all_a_recs = [r for r in records if r["arm"] == "A"]

    providers = sorted({f"{r.get('provider', '?')}:{r.get('model', '?')}" for r in records})
    task_ids = {r["task_id"] for r in records}
    adv_task_ids = {
        r["task_id"] for r in records if _get_flag(r, "trap_pass", "trap_passed") is not None
    }
    ctrl_task_ids = task_ids - adv_task_ids

    lines: list[str] = [
        "# Critic-Refine Empirical Benchmark Summary",
        "",
        f"- **Total Records:** {len(records)} ({len(task_ids)} tasks: {len(adv_task_ids)} adversarial, {len(ctrl_task_ids)} control)",
        f"- **Provider / Model:** {', '.join(providers)}",
        "",
        "## 1. Aggregate Comparison (Arm A vs Arm B vs Arm C)",
        "",
        "| Arm | Runs | Happy Pass@1 | Adversarial Trap Pass@1 | Full Pass@1 | Regression Rate (vs Arm A) | Median Output Tokens | P90 Output Tokens | Median Wall Time | LOC Ratio (vs Arm A) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for arm in present_arms:
        arm_recs = [r for r in records if r["arm"] == arm]
        stats = _summarize_arm_metrics(arm_recs)
        reg = _compute_regression(records, arm, by_key)
        loc_ratio = _compute_loc_ratio(arm_recs, arm, by_key, all_a_recs)
        lines.append(
            f"| Arm {arm} | {stats['n']} | "
            f"{_fmt_pct(stats['happy'], stats['n'])} | "
            f"{_fmt_pct(stats['trap'], stats['trap_n'])} | "
            f"{_fmt_pct(stats['full'], stats['n'])} | "
            f"{reg} | "
            f"{_fmt_tok(stats['med_tok'])} | "
            f"{_fmt_tok(stats['p90_tok'])} | "
            f"{_fmt_time(stats['med_time'])} | "
            f"{loc_ratio} |"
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
                r for r in records if r["category"] == cat and r["arm"] == arm
            ]
            if not cat_arm_recs:
                continue
            stats = _summarize_arm_metrics(cat_arm_recs)
            lines.append(
                f"| {cat} | Arm {arm} | {stats['n']} | "
                f"{_fmt_pct(stats['happy'], stats['n'])} | "
                f"{_fmt_pct(stats['trap'], stats['trap_n'])} | "
                f"{_fmt_pct(stats['full'], stats['n'])} | "
                f"{_fmt_tok(stats['med_tok'])} | "
                f"{_fmt_time(stats['med_time'])} |"
            )

    lines.extend(["", "## 3. Arm C Judge Calibration", ""])
    arm_c_recs = [r for r in records if r["arm"] == "C"]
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

    lines.append("")
    return "\n".join(lines)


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
