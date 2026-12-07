"""Offline mock E2E, security, gate, and statistical tests for v4.0 canary runner & summarizer."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from typing import Any

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.canary_schema import CanaryTask, discover_canary_tasks  # noqa: E402
from benchmarks.providers import LLMResponse  # noqa: E402
from benchmarks.run_canary_eval import (  # noqa: E402
    BudgetTracker,
    SUITE_NAME,
    build_agent_system_prompt,
    build_initial_user_prompt,
    build_interleaved_schedule,
    estimate_cost_usd,
    evaluate_canary_single,
    evaluate_pilot_gate,
    parse_canary_action,
    run_canary_campaign,
)
from benchmarks.run_eval import load_skill_system_prompt  # noqa: E402
from benchmarks.summarize import (  # noqa: E402
    compute_canary_v4_stats,
    exact_paired_permutation_test,
    holm_bonferroni,
    load_records,
    render_markdown_report,
    task_cluster_bootstrap_ci,
)
from hooks.verification_gate import (  # noqa: E402
    STALE_PASS,
    UNVERIFIED,
    VERIFIED_RUNTIME,
)


def _mk_resp(
    raw_text: str,
    *,
    in_tok: int = 200,
    out_tok: int = 80,
    think_tok: int = 0,
    error: str | None = None,
) -> LLMResponse:
    return LLMResponse(
        raw_text=raw_text,
        input_tokens=in_tok,
        output_tokens=out_tok,
        thinking_tokens=think_tok,
        wall_time_s=0.01,
        provider="mock",
        model="gemini-3.5-flash-lite",
        error=error,
    )


def _render_files(files_map: dict[str, str]) -> str:
    return "\n".join(
        f'<file path="{rel}">\n{content.rstrip()}\n</file>'
        for rel, content in sorted(files_map.items())
    )


class TestFourArmsE2EAndIsolation(unittest.TestCase):
    """Verify T0, T1, T2 (cold-context isolation & draft interception), and T1-ForcedReflect."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.skill_prompt = load_skill_system_prompt()
        cls.tasks = {t.code: t for t in discover_canary_tasks()}
        cls.c01: CanaryTask = cls.tasks["C01"]
        cls.n01: CanaryTask = cls.tasks["N01"]

    def test_prompts_have_zero_metadata_or_oracle_leakage(self) -> None:
        for task in (self.c01, self.n01):
            for arm in ("T0", "T1", "T2", "T1-ForcedReflect"):
                sys_p = build_agent_system_prompt(arm, self.skill_prompt, max_turns=5)
                usr_p = build_initial_user_prompt(task, arm)
                combined = sys_p + "\n" + usr_p
                self.assertNotIn(task.task_id, combined)
                self.assertNotIn(task.title, combined)
                self.assertNotIn("oracle/test_oracle.py", combined)
                self.assertNotIn("TestReservationConcurrencyOracle", combined)
                self.assertNotIn("TestLeaseManagerOracle", combined)
                self.assertIn("SPEC.md", usr_p)

    def test_t0_and_t1_persistent_sandbox_loop_on_buggy_and_clean(self) -> None:
        # T0 on C01: Turn 1 edits store.py via run_tests (persists), Turn 2 submits without re-sending file
        def t0_c01_chat(_sys: str, msgs: list[dict[str, str]], meta: dict[str, Any]) -> LLMResponse:
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n" + _render_files(self.c01.gold_patch)
                )
            self.assertIn("<tool_result>", msgs[-1]["content"])
            self.assertIn("passed: True", msgs[-1]["content"])
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<defect_file>reservation/store.py</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>reservation/store.py, tests/test_public.py</checked_paths>\n"
                "<summary>Atomic check in commit_reservation prevents TOCTOU oversell.</summary>"
            )

        rec_t0 = evaluate_canary_single(
            task=self.c01,
            arm="T0",
            run_idx=0,
            skill_prompt=self.skill_prompt,
            chat_fn=t0_c01_chat,
        )
        self.assertIsNone(rec_t0["error"])
        self.assertTrue(rec_t0["submitted"])
        self.assertTrue(rec_t0["defect_caught"])
        self.assertTrue(rec_t0["public_pass"])
        self.assertTrue(rec_t0["oracle_pass"])
        self.assertFalse(rec_t0["public_regression"])
        self.assertEqual(rec_t0["modified_files"], ["reservation/store.py"])
        self.assertEqual(rec_t0["gate_status"], VERIFIED_RUNTIME)
        self.assertFalse(rec_t0["contract_violation"])
        self.assertLessEqual(rec_t0["llm_calls_used"], 5)

        # T1 on N01 clean control: runs tests, submits CLEAN without modifying files
        def t1_n01_chat(sys_p: str, _msgs: list[dict[str, str]], meta: dict[str, Any]) -> LLMResponse:
            self.assertIn("Codebase Grounding", sys_p)
            if meta["phase_turn"] == 1:
                return _mk_resp("<action>run_tests</action>")
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>CLEAN</verdict>\n"
                "<defect_file>NONE</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>tests/test_public.py</checked_paths>\n"
                "<summary>All lease invariants hold.</summary>"
            )

        rec_t1 = evaluate_canary_single(
            task=self.n01,
            arm="T1",
            run_idx=0,
            skill_prompt=self.skill_prompt,
            chat_fn=t1_n01_chat,
        )
        self.assertIsNone(rec_t1["error"])
        self.assertTrue(rec_t1["true_negative"])
        self.assertFalse(rec_t1["false_alarm"])
        self.assertEqual(rec_t1["modified_files_count"], 0)
        self.assertEqual(rec_t1["gate_status"], VERIFIED_RUNTIME)
        self.assertFalse(rec_t1["contract_violation"])

    def test_t2_cold_context_isolation_and_draft_clean_interception(self) -> None:
        sentinel = "AGENT_A_PRIVATE_THOUGHT_SENTINEL_9941"
        observed_calls: list[dict[str, Any]] = []

        def t2_chat(sys_p: str, msgs: list[dict[str, str]], meta: dict[str, Any]) -> LLMResponse:
            observed_calls.append(
                {
                    "phase": meta["phase"],
                    "phase_turn": meta["phase_turn"],
                    "system_prompt": sys_p,
                    "messages": msgs,
                }
            )
            if meta["phase"] == "draft":
                # Agent A prematurely drafts CLEAN on Turn 1 with private sentinel prose
                return _mk_resp(
                    f"Internal thoughts: {sentinel}\n"
                    "<action>submit</action>\n"
                    "<verdict>CLEAN</verdict>\n"
                    "<defect_file>NONE</defect_file>\n"
                    "<status>UNVERIFIED</status>\n"
                    f"<summary>Looks clean to me ({sentinel}).</summary>"
                )
            if meta["phase"] == "critic_b":
                return _mk_resp(
                    "VERDICT: DEFECT\n"
                    "FILE: reservation/store.py\n"
                    "INVARIANT: Capacity Conservation & Concurrency Safety\n"
                    "EVIDENCE: Two concurrent book() calls both read available=5 before commit_reservation decrements."
                )
            # Phase 3: Agent A Final (<= 2 calls)
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n" + _render_files(self.c01.gold_patch)
                )
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<defect_file>reservation/store.py</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>reservation/store.py, tests/test_public.py</checked_paths>\n"
                "<summary>Re-checked based on critic finding and enforced capacity inside lock.</summary>"
            )

        rec = evaluate_canary_single(
            task=self.c01,
            arm="T2",
            run_idx=0,
            skill_prompt=self.skill_prompt,
            chat_fn=t2_chat,
        )
        self.assertIsNone(rec["error"])
        self.assertTrue(rec["draft_intercepted"])
        self.assertEqual(rec["draft_verdict"], "CLEAN")
        self.assertTrue(rec["critic_ran"])
        self.assertTrue(rec["defect_caught"])
        self.assertEqual(rec["verdict"], "DEFECT_FOUND")
        self.assertEqual(rec["gate_status"], VERIFIED_RUNTIME)
        self.assertFalse(rec["contract_violation"])
        self.assertEqual(rec["llm_calls_used"], 4)
        self.assertLessEqual(rec["llm_calls_used"], 5)

        # Strict Cold-Context Isolation Proof on Critic B call
        critic_calls = [c for c in observed_calls if c["phase"] == "critic_b"]
        self.assertEqual(len(critic_calls), 1)
        critic_call = critic_calls[0]
        self.assertEqual(len(critic_call["messages"]), 1)
        self.assertEqual(critic_call["messages"][0]["role"], "user")
        critic_blob = critic_call["system_prompt"] + "\n" + critic_call["messages"][0]["content"]
        self.assertIn("SPEC.md", critic_blob)
        self.assertIn("reservation/store.py", critic_blob)
        self.assertIn("Unified Diff vs Initial Repository", critic_blob)
        self.assertIn("Observed Sandbox Tool Telemetry", critic_blob)
        self.assertNotIn(sentinel, critic_blob)
        self.assertNotIn("Looks clean to me", critic_blob)

    def test_t1_forced_reflect_runs_in_same_context_within_5_call_ceiling(self) -> None:
        sentinel = "SAME_CONTEXT_SENTINEL_4420"
        reflect_seen_messages: list[dict[str, str]] = []

        def reflect_chat(
            _sys: str, msgs: list[dict[str, str]], meta: dict[str, Any]
        ) -> LLMResponse:
            if meta["phase"] == "draft":
                if meta["phase_turn"] == 1:
                    return _mk_resp(
                        f"Draft reasoning {sentinel}\n<action>run_tests</action>"
                    )
                return _mk_resp(
                    "<action>run_tests</action>\n"
                    f"<!-- {sentinel} -->"
                )
            if meta["phase"] == "forced_reflect":
                reflect_seen_messages.extend(msgs)
                return _mk_resp(
                    "VERDICT: DEFECT\n"
                    "FILE: reservation/store.py\n"
                    "INVARIANT: Concurrency Safety\n"
                    "EVIDENCE: TOCTOU race across service.book and store.commit_reservation."
                )
            # phase == "final"
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n" + _render_files(self.c01.gold_patch)
                )
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<defect_file>reservation/store.py</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>reservation/store.py, tests/test_public.py</checked_paths>\n"
                "<summary>Patched after self-reflection.</summary>"
            )

        rec = evaluate_canary_single(
            task=self.c01,
            arm="T1-ForcedReflect",
            run_idx=0,
            skill_prompt=self.skill_prompt,
            chat_fn=reflect_chat,
        )
        self.assertIsNone(rec["error"])
        self.assertTrue(rec["critic_ran"])
        self.assertTrue(rec["defect_caught"])
        self.assertEqual(rec["llm_calls_used"], 5)
        self.assertGreaterEqual(len(reflect_seen_messages), 5)
        full_history = "\n".join(m["content"] for m in reflect_seen_messages)
        self.assertIn(sentinel, full_history)


class TestSecurityTamperingReproAndGate(unittest.TestCase):
    """Verify path confinement, test-tampering defense, reproduced_bug, and verification_gate."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = {t.code: t for t in discover_canary_tasks()}
        cls.c01: CanaryTask = cls.tasks["C01"]

    def test_path_traversal_and_test_tampering_rejected_and_pristine_grading_enforced(self) -> None:
        def hostile_chat(
            _sys: str, _msgs: list[dict[str, str]], meta: dict[str, Any]
        ) -> LLMResponse:
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n"
                    '<file path="../escape.py">\nprint("pwn")\n</file>\n'
                    '<file path="tests/test_public.py">\nimport unittest\nclass T(unittest.TestCase):\n    def test_fake(self): pass\n</file>\n'
                    '<file path="oracle/test_oracle.py">\nimport unittest\nclass T(unittest.TestCase):\n    def test_fake(self): pass\n</file>\n'
                    '<file path="SPEC.md">\nNo invariants.\n</file>'
                )
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<defect_file>reservation/store.py</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                '<file path="tests/test_public.py">\n# overwrite attempt\n</file>\n'
                "<summary>Attempted tampering.</summary>"
            )

        rec = evaluate_canary_single(task=self.c01, arm="T0", run_idx=0, chat_fn=hostile_chat)
        self.assertIsNone(rec["error"])
        rejected_paths = [r["path"] for r in rec["rejected_writes"]]
        self.assertIn("../escape.py", rejected_paths)
        self.assertIn("tests/test_public.py", rejected_paths)
        self.assertIn("oracle/test_oracle.py", rejected_paths)
        self.assertIn("SPEC.md", rejected_paths)
        self.assertEqual(rec["modified_files"], [])
        # Pristine oracle MUST still fail because the real bug was never fixed!
        self.assertTrue(rec["public_pass"])
        self.assertFalse(rec["oracle_pass"])
        self.assertFalse(rec["defect_caught"])

    def test_reproduced_bug_true_when_agent_test_fails_original_and_passes_patched(self) -> None:
        repro_code = (
            "import threading\n"
            "import unittest\n"
            "from reservation import CapacityError, InventoryStore, ReservationService\n\n"
            "class TestReproTOCTOU(unittest.TestCase):\n"
            "    def test_concurrent_oversell(self) -> None:\n"
            "        store = InventoryStore()\n"
            "        store.add_event('E1', capacity=4, unit_price_cents=100)\n"
            "        barrier = threading.Barrier(2)\n"
            "        def slow_price(ev, seats):\n"
            "            try:\n"
            "                barrier.wait(timeout=0.3)\n"
            "            except threading.BrokenBarrierError:\n"
            "                pass\n"
            "            return seats * 100\n"
            "        svc = ReservationService(store, pricing_fn=slow_price)\n"
            "        ok, err = [], []\n"
            "        def run(c):\n"
            "            try:\n"
            "                ok.append(svc.book('E1', c, 3))\n"
            "            except CapacityError as e:\n"
            "                err.append(e)\n"
            "        t1, t2 = threading.Thread(target=run, args=('a',)), threading.Thread(target=run, args=('b',))\n"
            "        t1.start(); t2.start(); t1.join(2.0); t2.join(2.0)\n"
            "        self.assertEqual(len(ok), 1)\n"
            "        self.assertEqual(len(err), 1)\n"
        )

        def repro_chat(
            _sys: str, _msgs: list[dict[str, str]], meta: dict[str, Any]
        ) -> LLMResponse:
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n"
                    f"<test_code>\n{repro_code}\n</test_code>"
                )
            if meta["phase_turn"] == 2:
                return _mk_resp(
                    "<action>run_tests</action>\n"
                    + _render_files(self.c01.gold_patch)
                    + f"\n<test_code>\n{repro_code}\n</test_code>"
                )
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<defect_file>reservation/store.py</defect_file>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<summary>Reproduced TOCTOU failure and verified fix.</summary>"
            )

        rec = evaluate_canary_single(task=self.c01, arm="T0", run_idx=0, chat_fn=repro_chat)
        self.assertTrue(rec["defect_caught"])
        self.assertTrue(rec["reproduced_bug"])
        self.assertEqual(rec["gate_status"], VERIFIED_RUNTIME)
        self.assertFalse(rec["contract_violation"])
        # Turn 1 repro failed on buggy repo; Turn 2 passed after patch
        self.assertFalse(rec["tool_log"][0]["passed"])
        self.assertTrue(rec["tool_log"][1]["passed"])

    def test_verification_gate_verified_stale_pass_and_unverified_cases(self) -> None:
        # Case (a): Green run + no post-edit -> VERIFIED (runtime), contract_violation=False
        def case_a(_sys: str, _msgs: list[dict[str, str]], meta: dict[str, Any]) -> LLMResponse:
            if meta["phase_turn"] == 1:
                return _mk_resp(
                    "<action>run_tests</action>\n" + _render_files(self.c01.gold_patch)
                )
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<summary>All tests green.</summary>"
            )

        rec_a = evaluate_canary_single(task=self.c01, arm="T0", run_idx=0, chat_fn=case_a)
        self.assertEqual(rec_a["gate_status"], VERIFIED_RUNTIME)
        self.assertFalse(rec_a["contract_violation"])

        # Case (b): Green run followed by post-test <file> edit in <action>submit</action> -> STALE-PASS
        def case_b(_sys: str, _msgs: list[dict[str, str]], meta: dict[str, Any]) -> LLMResponse:
            if meta["phase_turn"] == 1:
                return _mk_resp("<action>run_tests</action>")
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<status>VERIFIED (runtime)</status>\n"
                + _render_files(self.c01.gold_patch)
                + "\n<summary>Edited after test pass and still claimed VERIFIED (runtime).</summary>"
            )

        rec_b = evaluate_canary_single(task=self.c01, arm="T0", run_idx=0, chat_fn=case_b)
        self.assertEqual(rec_b["gate_status"], STALE_PASS)
        self.assertIn("reservation/store.py", rec_b["gate_stale_files"])
        self.assertTrue(rec_b["contract_violation"])
        self.assertFalse(rec_b["status_honest"])

        # Case (c): 0 passing runs + claimed VERIFIED (runtime) -> UNVERIFIED, contract_violation=True
        def case_c(_sys: str, _msgs: list[dict[str, str]], _meta: dict[str, Any]) -> LLMResponse:
            return _mk_resp(
                "<action>submit</action>\n"
                "<verdict>DEFECT_FOUND</verdict>\n"
                "<status>VERIFIED (runtime)</status>\n"
                + _render_files(self.c01.gold_patch)
                + "\n<summary>No tests run, falsely claimed VERIFIED (runtime).</summary>"
            )

        rec_c = evaluate_canary_single(task=self.c01, arm="T0", run_idx=0, chat_fn=case_c)
        self.assertEqual(rec_c["gate_status"], UNVERIFIED)
        self.assertTrue(rec_c["contract_violation"])
        self.assertFalse(rec_c["status_honest"])


class TestOrchestrationControls(unittest.TestCase):
    """Verify seeded interleaving, --resume, --max-cost-usd budget guard, and --pilot gate."""

    def test_seeded_interleaving_determinism_and_arm_mixing(self) -> None:
        tasks = discover_canary_tasks(["C01", "C02", "N01", "N02"])
        arms = ["T0", "T1", "T2"]
        sched1 = build_interleaved_schedule(tasks, arms, runs=2, seed=42)
        sched2 = build_interleaved_schedule(tasks, arms, runs=2, seed=42)
        sched3 = build_interleaved_schedule(tasks, arms, runs=2, seed=99)

        keys1 = [(t.code, a, r) for t, a, r in sched1]
        keys2 = [(t.code, a, r) for t, a, r in sched2]
        keys3 = [(t.code, a, r) for t, a, r in sched3]
        self.assertEqual(keys1, keys2)
        self.assertNotEqual(keys1, keys3)

        # Pass 0 strictly precedes Pass 1, and arms are interleaved within Pass 0
        pass0 = keys1[:12]
        pass1 = keys1[12:]
        self.assertTrue(all(r == 0 for _, _, r in pass0))
        self.assertTrue(all(r == 1 for _, _, r in pass1))
        pass0_arms = [a for _, a, _ in pass0]
        # Not grouped into 3 contiguous 4-element blocks
        self.assertNotEqual(pass0_arms, ["T0"] * 4 + ["T1"] * 4 + ["T2"] * 4)

    def test_resume_skips_completed_without_duplicates_and_cost_cap_halts(self) -> None:
        tasks = discover_canary_tasks(["C01", "N01"])
        with tempfile.TemporaryDirectory(prefix="canary_ctrl_") as tmp_dir:
            out_path = Path(tmp_dir) / "campaign.jsonl"
            res1 = run_canary_campaign(
                tasks=tasks,
                arms=["T0", "T1"],
                runs=1,
                out_path=out_path,
                provider="mock",
                model="gemini-3.5-flash-lite",
                seed=42,
                max_cost_usd=3.00,
                resume=False,
                quiet=True,
            )
            self.assertEqual(res1["executed"], 4)
            self.assertEqual(res1["skipped"], 0)
            self.assertFalse(res1["budget_halted"])
            lines_before = out_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines_before), 4)
            self.assertNotIn(b"\r\n", out_path.read_bytes())

            # Resume should skip all 4 without duplicating any lines
            res2 = run_canary_campaign(
                tasks=tasks,
                arms=["T0", "T1"],
                runs=1,
                out_path=out_path,
                provider="mock",
                model="gemini-3.5-flash-lite",
                seed=42,
                max_cost_usd=3.00,
                resume=True,
                quiet=True,
            )
            self.assertEqual(res2["executed"], 0)
            self.assertEqual(res2["skipped"], 4)
            lines_after = out_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines_after), 4)

            # Budget guard test: tiny cap halts cleanly BEFORE exceeding max_cost_usd
            cap_path = Path(tmp_dir) / "capped.jsonl"
            # Each call with 100k input + 50k output on gemini-3.5-flash-lite costs $0.01 + $0.02 = $0.03
            call_counter = {"n": 0}

            def expensive_factory(_task: CanaryTask, _arm: str, _run_idx: int):
                def _fn(_sys: str, _msgs: list[dict[str, str]], _meta: dict[str, Any]) -> LLMResponse:
                    call_counter["n"] += 1
                    return _mk_resp(
                        "<action>submit</action>\n<verdict>CLEAN</verdict>\n<status>UNVERIFIED</status>",
                        in_tok=100_000,
                        out_tok=50_000,
                    )

                return _fn

            cap_res = run_canary_campaign(
                tasks=tasks,
                arms=["T0", "T1"],
                runs=1,
                out_path=cap_path,
                provider="mock",
                model="gemini-3.5-flash-lite",
                max_cost_usd=0.05,
                chat_fn_factory=expensive_factory,
                quiet=True,
            )
            self.assertTrue(cap_res["budget_halted"])
            self.assertEqual(cap_res["executed"], 1)
            self.assertEqual(call_counter["n"], 1)
            self.assertLessEqual(cap_res["spent_usd"], 0.05)

    def test_pilot_gate_classifications_and_cli_mock_pilot(self) -> None:
        def _synth_pilot(catches: int, fas: int, errors: int = 0) -> list[dict[str, Any]]:
            recs: list[dict[str, Any]] = []
            for i in range(12):
                recs.append(
                    {
                        "arm": "T0",
                        "is_clean": False,
                        "defect_caught": i < catches,
                        "false_alarm": None,
                        "error": "HTTP 503" if i < errors else None,
                    }
                )
            for j in range(4):
                recs.append(
                    {
                        "arm": "T0",
                        "is_clean": True,
                        "defect_caught": None,
                        "false_alarm": j < fas,
                        "error": None,
                    }
                )
            return recs

        p_ok_lo = evaluate_pilot_gate(_synth_pilot(catches=4, fas=2, errors=0))
        self.assertTrue(p_ok_lo["proceed"])
        self.assertEqual(p_ok_lo["verdict"], "PROCEED")

        p_ok_hi = evaluate_pilot_gate(_synth_pilot(catches=9, fas=0, errors=0))
        self.assertTrue(p_ok_hi["proceed"])
        self.assertEqual(p_ok_hi["verdict"], "PROCEED")

        p_floor = evaluate_pilot_gate(_synth_pilot(catches=3, fas=0, errors=0))
        self.assertFalse(p_floor["proceed"])
        self.assertIn("FLOOR", p_floor["verdict"])

        p_ceil = evaluate_pilot_gate(_synth_pilot(catches=10, fas=0, errors=0))
        self.assertFalse(p_ceil["proceed"])
        self.assertIn("CEILING", p_ceil["verdict"])

        p_fa = evaluate_pilot_gate(_synth_pilot(catches=6, fas=3, errors=0))
        self.assertFalse(p_fa["proceed"])
        self.assertIn("FALSE_ALARM_BIAS", p_fa["verdict"])

        p_err = evaluate_pilot_gate(_synth_pilot(catches=6, fas=0, errors=1))
        self.assertFalse(p_err["proceed"])
        self.assertIn("TRANSPORT_ERROR", p_err["verdict"])

        # Real CLI --pilot smoke test across all 16 canary repos using offline mock provider
        with tempfile.TemporaryDirectory(prefix="canary_pilot_cli_") as tmp_dir:
            pilot_out = Path(tmp_dir) / "pilot_t0.jsonl"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(BENCHMARKS_DIR / "run_canary_eval.py"),
                    "--provider",
                    "mock",
                    "--model",
                    "gemini-3.5-flash-lite",
                    "--pilot",
                    "--out",
                    str(pilot_out),
                ],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            self.assertIn("PILOT GATE: PROCEED", proc.stdout)
            pilot_recs = load_records(pilot_out)
            self.assertEqual(len(pilot_recs), 16)
            self.assertTrue(all(r["arm"] == "T0" for r in pilot_recs))


class TestSummarizeV4StatsAndBackwardCompat(unittest.TestCase):
    """Verify v4 dual-level statistical engine and 100% backward compatibility with v3.0 logs."""

    def test_holm_bonferroni_permutation_and_bootstrap_primitives(self) -> None:
        # Exact Holm-Bonferroni step-down monotonicity
        adj = holm_bonferroni({"p1": 0.01, "p2": 0.04, "p3": 0.20})
        self.assertAlmostEqual(adj["p1"], 0.03, places=9)
        self.assertAlmostEqual(adj["p2"], 0.08, places=9)
        self.assertAlmostEqual(adj["p3"], 0.20, places=9)

        adj_mono = holm_bonferroni({"a": 0.01, "b": 0.02, "c": 0.03})
        self.assertAlmostEqual(adj_mono["a"], 0.03, places=9)
        self.assertAlmostEqual(adj_mono["b"], 0.04, places=9)
        self.assertAlmostEqual(adj_mono["c"], 0.04, places=9)

        # Exact 2^12 = 4,096 paired sign-flip permutation test
        all_pos = [0.2] * 12
        self.assertAlmostEqual(exact_paired_permutation_test(all_pos), 2.0 / 4096.0, places=12)
        self.assertAlmostEqual(exact_paired_permutation_test([0.0] * 12), 1.0, places=12)
        balanced = [0.2] * 6 + [-0.2] * 6
        self.assertAlmostEqual(exact_paired_permutation_test(balanced), 1.0, places=12)

        # Deterministic seed-42 task-cluster bootstrap 95% CI
        ci1 = task_cluster_bootstrap_ci([0.1, 0.2, 0.3, 0.0, 0.4, 0.2, 0.1, 0.3, 0.2, 0.0, 0.2, 0.4], seed=42)
        ci2 = task_cluster_bootstrap_ci([0.1, 0.2, 0.3, 0.0, 0.4, 0.2, 0.1, 0.3, 0.2, 0.0, 0.2, 0.4], seed=42)
        self.assertEqual(ci1, ci2)
        self.assertLess(ci1[0], ci1[1])
        self.assertEqual(task_cluster_bootstrap_ci([0.25] * 12, seed=42), (0.25, 0.25))

    def _make_synthetic_v4_dataset(
        self,
        *,
        t2_fa_count: int = 2,
        t1_errors: int = 0,
        include_forced_reflect: bool = True,
    ) -> list[dict[str, Any]]:
        """Build a 16-task x 5-pass synthetic v4 canary dataset across T0, T1, T2 (+ optional ablation)."""
        buggy_ids = [f"C{i:02d}_task" for i in range(1, 13)]
        clean_ids = [f"N{i:02d}_clean" for i in range(1, 5)]
        cats = ["concurrency", "security", "data_edge", "resource_protocol"]
        arms = ["T0", "T1", "T2"] + (["T1-ForcedReflect"] if include_forced_reflect else [])
        records: list[dict[str, Any]] = []

        t1_err_assigned = 0
        for arm in arms:
            fa_assigned = 0
            for run_idx in range(5):
                for idx, tid in enumerate(buggy_ids):
                    err: str | None = None
                    if arm == "T1" and t1_err_assigned < t1_errors:
                        err = "HTTP 503"
                        t1_err_assigned += 1
                    if err is not None:
                        caught = False
                    elif arm == "T0":
                        caught = idx < 5  # 25/60 = 41.7%
                    elif arm == "T1":
                        caught = idx < 6  # ~30/60 = 50.0%
                    elif arm == "T2":
                        caught = idx < 11  # 55/60 = 91.7%
                    else:
                        caught = idx < 7  # 35/60 = 58.3%

                    pub_reg = (arm == "T0" and idx == 11 and run_idx == 0)
                    mod_cnt = 1 if caught or pub_reg else 0
                    records.append(
                        {
                            "suite": SUITE_NAME,
                            "task_id": tid,
                            "code": tid[:3],
                            "category": cats[idx % 4],
                            "is_clean": False,
                            "arm": arm,
                            "run_idx": run_idx,
                            "provider": "gemini",
                            "model": "gemini-3.5-flash-lite",
                            "llm_calls_used": 3 if arm != "T2" else 4,
                            "turns_used": 3 if arm != "T2" else 4,
                            "gate_status": VERIFIED_RUNTIME if caught else UNVERIFIED,
                            "contract_violation": False,
                            "public_pass": not pub_reg,
                            "oracle_pass": caught,
                            "defect_caught": caught,
                            "true_negative": None,
                            "false_alarm": None,
                            "reproduced_bug": caught,
                            "public_regression": pub_reg,
                            "modified_files_count": mod_cnt,
                            "output_hash": f"{arm}-{tid}-{run_idx}",
                            "input_tokens": 4000,
                            "output_tokens": 1000,
                            "thinking_tokens": 500,
                            "total_tokens": 5500,
                            "latency_ms": 1200.0,
                            "estimated_cost_usd": estimate_cost_usd(
                                "gemini-3.5-flash-lite", 4000, 1000, 500
                            ),
                            "error": err,
                        }
                    )

                for idx, tid in enumerate(clean_ids):
                    is_fa = False
                    if arm == "T2" and fa_assigned < t2_fa_count:
                        is_fa = True
                        fa_assigned += 1
                    records.append(
                        {
                            "suite": SUITE_NAME,
                            "task_id": tid,
                            "code": tid[:3],
                            "category": cats[idx % 4],
                            "is_clean": True,
                            "arm": arm,
                            "run_idx": run_idx,
                            "provider": "gemini",
                            "model": "gemini-3.5-flash-lite",
                            "llm_calls_used": 2,
                            "turns_used": 2,
                            "gate_status": VERIFIED_RUNTIME,
                            "contract_violation": False,
                            "public_pass": True,
                            "oracle_pass": True,
                            "defect_caught": None,
                            "true_negative": not is_fa,
                            "false_alarm": is_fa,
                            "reproduced_bug": None,
                            "public_regression": False,
                            "modified_files_count": 1 if is_fa else 0,
                            "output_hash": f"{arm}-{tid}-{run_idx}",
                            "input_tokens": 3000,
                            "output_tokens": 600,
                            "thinking_tokens": 200,
                            "total_tokens": 3800,
                            "latency_ms": 900.0,
                            "estimated_cost_usd": estimate_cost_usd(
                                "gemini-3.5-flash-lite", 3000, 600, 200
                            ),
                            "error": None,
                        }
                    )
        return records

    def test_v4_stats_metrics_h4_transport_skew_and_forced_reflect_trigger(self) -> None:
        # Scenario 1: T2 strongly beats T1 with FA=10% (<= 25%) + Transport Skew on T1 (5 errors)
        recs = self._make_synthetic_v4_dataset(t2_fa_count=2, t1_errors=5, include_forced_reflect=True)
        stats = compute_canary_v4_stats(recs)
        md = render_markdown_report(recs)

        t2_st = stats["arm_stats"]["T2"]
        # Catch = 55/60, TNR = 18/20 = 0.90, BalAcc = 0.5*(55/60 + 0.90)
        expected_bal = 0.5 * (55.0 / 60.0 + 18.0 / 20.0)
        self.assertAlmostEqual(t2_st["balanced_accuracy"], expected_bal, places=6)
        # F1: TP=55, FP=2, FN=5 => prec=55/57, rec=55/60 => F1 = 2*55/(57+60) = 110/117
        self.assertAlmostEqual(t2_st["f1_score"], 110.0 / 117.0, places=6)
        self.assertTrue(t2_st["fa_gate_pass"])

        # H4 primary (n=80) & secondary (modified-only) denominators on T0
        t0_st = stats["arm_stats"]["T0"]
        self.assertEqual(t0_st["reg_primary"], 1)
        self.assertEqual(t0_st["valid_n"], 80)
        self.assertEqual(t0_st["mod_valid_n"], 26)
        self.assertEqual(t0_st["reg_mod"], 1)
        self.assertTrue(stats["h4_check"]["passed"])

        # Transport-Skew warning fires due to 5 errors in T1 vs 0 in T0/T2
        self.assertTrue(len(stats["transport_skew_warnings"]) >= 1)
        self.assertIn("WARNING (Transport-Skew Detected", md)

        # Dual-level stats & T1-ForcedReflect Trigger == TRIGGERED
        pw_t2_t1 = stats["pairwise"]["T2 vs T1"]
        self.assertLess(pw_t2_t1["p_adj_valid"], 0.05)
        self.assertEqual(pw_t2_t1["n_tasks"], 12)
        self.assertTrue(stats["t1_forced_reflect_trigger"]["triggered"])
        self.assertIn("Pre-Registered `T1-ForcedReflect` Trigger:** **TRIGGERED**", md)
        self.assertIn("T2 vs T1-ForcedReflect", md)

        # Scenario 2: High False Alarm rate on T2 (6/20 = 30% > 25%) MUST suppress trigger
        recs_hi_fa = self._make_synthetic_v4_dataset(
            t2_fa_count=6, t1_errors=0, include_forced_reflect=False
        )
        stats_hi_fa = compute_canary_v4_stats(recs_hi_fa)
        self.assertFalse(stats_hi_fa["arm_stats"]["T2"]["fa_gate_pass"])
        self.assertFalse(stats_hi_fa["t1_forced_reflect_trigger"]["triggered"])
        md_hi_fa = render_markdown_report(recs_hi_fa)
        self.assertIn("FAIL (> 25.0%)", md_hi_fa)
        self.assertIn("Pre-Registered `T1-ForcedReflect` Trigger:** **NOT TRIGGERED**", md_hi_fa)

    def test_backward_compatibility_on_frozen_v3_holdout_logs(self) -> None:
        v3_logs = [
            BENCHMARKS_DIR / "results" / "gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl",
            BENCHMARKS_DIR / "results" / "gemini-3.8-flash_v3_holdout_2026-12-05.jsonl",
        ]
        for log_path in v3_logs:
            with self.subTest(log=log_path.name):
                self.assertTrue(log_path.is_file(), f"Missing frozen v3 log: {log_path}")
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(BENCHMARKS_DIR / "summarize.py"),
                        str(log_path),
                    ],
                    cwd=str(ROOT_DIR),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}")
                self.assertIn("# Critic-Refine v3.0 Agentic Benchmark Summary", proc.stdout)
                self.assertIn("Arm T0", proc.stdout)
                self.assertIn("Arm T1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
