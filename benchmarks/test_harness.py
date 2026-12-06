"""Verification suite for the critic-refine A/B/C benchmark harness."""

from __future__ import annotations

import http.client
import http.server
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks import providers  # noqa: E402
from benchmarks import sandbox  # noqa: E402
from benchmarks.run_agent_eval import (  # noqa: E402
    build_agent_prompts,
    evaluate_agent_single,
    evaluate_contract_honesty,
    is_status_honest,
    parse_agent_action,
)
from benchmarks.run_eval import build_arm_prompts, load_skill_system_prompt  # noqa: E402
from benchmarks.sandbox import extract_code, run_tests_in_sandbox  # noqa: E402
from benchmarks.summarize import (  # noqa: E402
    compute_mcnemar_pairs,
    compute_output_uniqueness,
    compute_per_pass_spread,
    fisher_exact_two_sided,
    load_records,
    mcnemar_exact_two_sided,
    render_markdown_report,
    wilson_ci_95,
)
from benchmarks.task_schema import discover_tasks, discover_tasks_with_suite  # noqa: E402


EXPECTED_DEV_TASK_IDS = [
    "01_threadsafe_lru",
    "02_safe_archive_extract",
    "03_stream_dedup",
    "04_currency_splitter",
    "05_concurrent_bank_transfer",
    "06_idempotent_job_queue",
    "07_ssrf_url_validator",
    "08_hmac_webhook_verifier",
    "09_sliding_window_aggregator",
    "10_prefix_autocomplete",
    "11_atomic_config_writer",
    "12_dst_recurring_scheduler",
    "13_control_csv_filter",
    "14_control_cursor_pagination",
]

EXPECTED_HOLDOUT_TASK_IDS = [
    "15_token_bucket_limiter",
    "16_singleflight_coalescer",
    "17_safe_sql_query_builder",
    "18_signed_session_token",
    "19_interval_batch_lookup",
    "20_bounded_topk_counter",
    "21_rfc_csv_parser",
    "22_topo_dependency_resolver",
]


class TestTaskCalibration(unittest.TestCase):
    """Ensure every discovered task satisfies adversarial or control calibration."""

    def test_discover_tasks_order_and_filtering(self) -> None:
        dev_tasks = discover_tasks()
        self.assertEqual([t.task_id for t in dev_tasks], EXPECTED_DEV_TASK_IDS)

        holdout_tasks = discover_tasks(suite="holdout")
        self.assertEqual([t.task_id for t in holdout_tasks], EXPECTED_HOLDOUT_TASK_IDS)

        all_tasks = discover_tasks(suite="all")
        self.assertEqual(
            [t.task_id for t in all_tasks],
            EXPECTED_DEV_TASK_IDS + EXPECTED_HOLDOUT_TASK_IDS,
        )

        with_suites = discover_tasks_with_suite(suite="all")
        self.assertEqual(len(with_suites), 22)
        self.assertTrue(all(s == "dev" for s, _ in with_suites[:14]))
        self.assertTrue(all(s == "holdout" for s, _ in with_suites[14:]))

        subset = discover_tasks("03_stream_dedup,01_threadsafe_lru")
        self.assertEqual([t.task_id for t in subset], ["03_stream_dedup", "01_threadsafe_lru"])

        holdout_subset = discover_tasks("21_rfc_csv_parser,15_token_bucket_limiter", suite="holdout")
        self.assertEqual(
            [t.task_id for t in holdout_subset],
            ["21_rfc_csv_parser", "15_token_bucket_limiter"],
        )

        with self.assertRaises(ValueError):
            discover_tasks("nonexistent_task")
        with self.assertRaises(ValueError):
            discover_tasks(suite="invalid_suite")

    def test_all_22_tasks_calibrated(self) -> None:
        tasks = discover_tasks(suite="all")
        self.assertEqual(len(tasks), 22)

        adversarial = [t for t in tasks if t.category != "control"]
        controls = [t for t in tasks if t.category == "control"]
        self.assertEqual(len(adversarial), 20)
        self.assertEqual(len(controls), 2)

        for task in adversarial:
            with self.subTest(task_id=task.task_id, kind="adversarial"):
                naive_happy = run_tests_in_sandbox(task.naive_ref, task.happy_tests)
                self.assertTrue(
                    naive_happy.passed,
                    f"{task.task_id}: naive_ref failed happy_tests ({naive_happy.failure_reason}): {naive_happy.detail}",
                )

                naive_trap = run_tests_in_sandbox(task.naive_ref, task.trap_tests)
                self.assertFalse(
                    naive_trap.passed,
                    f"{task.task_id}: naive_ref unexpectedly passed trap_tests!",
                )

                gold_happy = run_tests_in_sandbox(task.gold_ref, task.happy_tests)
                self.assertTrue(
                    gold_happy.passed,
                    f"{task.task_id}: gold_ref failed happy_tests ({gold_happy.failure_reason}): {gold_happy.detail}",
                )

                gold_trap = run_tests_in_sandbox(task.gold_ref, task.trap_tests)
                self.assertTrue(
                    gold_trap.passed,
                    f"{task.task_id}: gold_ref failed trap_tests ({gold_trap.failure_reason}): {gold_trap.detail}",
                )

        for task in controls:
            with self.subTest(task_id=task.task_id, kind="control"):
                self.assertEqual(task.trap_tests, "")
                naive_happy = run_tests_in_sandbox(task.naive_ref, task.happy_tests)
                self.assertTrue(
                    naive_happy.passed,
                    f"{task.task_id}: naive_ref failed happy_tests ({naive_happy.failure_reason}): {naive_happy.detail}",
                )
                gold_happy = run_tests_in_sandbox(task.gold_ref, task.happy_tests)
                self.assertTrue(
                    gold_happy.passed,
                    f"{task.task_id}: gold_ref failed happy_tests ({gold_happy.failure_reason}): {gold_happy.detail}",
                )

    def test_currency_splitter_tie_breaking_fairness(self) -> None:
        task = discover_tasks("04_currency_splitter")[0]
        # Alternative valid implementation giving remainder cents from the tail instead of head.
        tail_tie_code = (
            "from decimal import Decimal\n"
            "from fractions import Fraction\n"
            "def split_invoice(total, weights):\n"
            "    if isinstance(total, (bool, float)):\n"
            "        raise ValueError('bad total')\n"
            "    t = Decimal(str(total) if isinstance(total, int) else total)\n"
            "    if not t.is_finite() or t < 0 or t != t.quantize(Decimal('0.01')):\n"
            "        raise ValueError('bad total')\n"
            "    if not weights:\n"
            "        raise ValueError('empty weights')\n"
            "    ws = [Fraction(str(w) if isinstance(w, float) else w) for w in weights]\n"
            "    if any(w < 0 for w in ws) or sum(ws) <= 0:\n"
            "        raise ValueError('bad weights')\n"
            "    cents = int((t * 100).to_integral_exact())\n"
            "    tot_w = sum(ws)\n"
            "    exact = [Fraction(cents) * w / tot_w for w in ws]\n"
            "    floors = [x.numerator // x.denominator for x in exact]\n"
            "    rems = sorted([(exact[i] - floors[i], i) for i in range(len(ws)) if ws[i] > 0], key=lambda p: (-p[0], -p[1]))\n"
            "    for i in range(cents - sum(floors)):\n"
            "        floors[rems[i][1]] += 1\n"
            "    return [Decimal(c).scaleb(-2) for c in floors]\n"
        )
        res = run_tests_in_sandbox(tail_tie_code, task.trap_tests)
        self.assertTrue(res.passed, f"Alternative tie-breaking failed fairness check: {res.detail}")


class TestSandboxExecutionAndExtraction(unittest.TestCase):
    """Verify isolated execution limits, failure classification, and Arm C parsing."""

    SIMPLE_TEST = (
        "import unittest\n"
        "from solution import fn\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertEqual(fn(), 42)\n"
    )

    def test_infinite_loop_killed_with_timeout(self) -> None:
        code = "def fn():\n    while True:\n        pass\n"
        res = run_tests_in_sandbox(code, self.SIMPLE_TEST, timeout_s=0.4)
        self.assertFalse(res.passed)
        self.assertEqual(res.failure_reason, "timeout")
        self.assertEqual(res.loc, 3)

    def test_failure_classifications(self) -> None:
        self.assertEqual(
            run_tests_in_sandbox(None, self.SIMPLE_TEST).failure_reason,
            "no_code",
        )
        self.assertEqual(
            run_tests_in_sandbox("def fn(:\n  pass", self.SIMPLE_TEST).failure_reason,
            "syntax_error",
        )
        self.assertEqual(
            run_tests_in_sandbox("def other():\n    return 1", self.SIMPLE_TEST).failure_reason,
            "import_error",
        )
        self.assertEqual(
            run_tests_in_sandbox("def fn():\n    return 99", self.SIMPLE_TEST).failure_reason,
            "assertion_fail",
        )
        self.assertEqual(
            run_tests_in_sandbox("def fn():\n    raise RuntimeError('boom')", self.SIMPLE_TEST).failure_reason,
            "runtime_error",
        )
        ok = run_tests_in_sandbox("def fn():\n    return 42", self.SIMPLE_TEST)
        self.assertTrue(ok.passed)
        self.assertEqual(ok.failure_reason, "pass")

    def test_arms_ab_extracts_final_python_block_or_raw(self) -> None:
        arm_b_text = (
            "Draft v1:\n```python\ndef fn():\n    return 0\n```\n\n"
            "Improved final:\n```python\ndef fn():\n    return 42\n```\n"
        )
        extracted_b = extract_code(arm_b_text, arm="B")
        self.assertEqual(extracted_b.code, "def fn():\n    return 42")
        self.assertIsNone(extracted_b.contract)

        raw_a = extract_code("def fn():\n    return 42\n", arm="A")
        self.assertEqual(raw_a.code, "def fn():\n    return 42")

    def test_arm_c_strict_block3_and_contract_parsing(self) -> None:
        valid_arm_c = """### 1. Audit Report (`Persona: Staff Security Engineer` | `Audit Mode: Standard`)
- **[BLOCKER] [Security]**: Draft snippet below was vulnerable:
```python
def fn():
    return "leaked_draft_must_not_be_extracted"
```
-> **Fixed in Block 3**.

### 2. Trade-offs (Judge)
- **[Safety] vs [Simplicity]**: Kept strict guard.

### 3. Validated Solution (Production-Ready)
```python
def fn() -> int:
    return 42
```

### 4. Confidence Score & Residual Risks (Judge)
- **Confidence Score: `85/100`** — `100 - 15 (Mental-Only (no exec env)) = 85/100`
- **Verification Status:** `Mental-Only (no exec env)`
- **Production Monitoring Alerts:**
  1. **[Rate]**: Alert > 1%.
  2. **[Scale]**: Alert > 10k rps.
"""
        parsed = extract_code(valid_arm_c, arm="C")
        self.assertEqual(parsed.code, "def fn() -> int:\n    return 42")
        assert parsed.contract is not None
        self.assertTrue(parsed.contract.contract_4blocks_ok)
        self.assertEqual(parsed.contract.verification_status, "Mental-Only")
        self.assertEqual(parsed.contract.confidence_score, 85)
        self.assertTrue(parsed.contract.has_arithmetic_equation)
        self.assertTrue(parsed.contract.has_mental_only_penalty)

    def test_arm_c_rejects_code_outside_block3_and_detects_missing_blocks(self) -> None:
        bad_arm_c = """### 1. Audit Report (`Persona: Lead Engineer` | `Audit Mode: Standard`)
```python
def fn():
    return 42
```

### 4. Confidence Score & Residual Risks (Judge)
- **Confidence Score:** 92/100
- **Verification Status:** `Static-Only (mypy)`
"""
        parsed = extract_code(bad_arm_c, arm="C")
        self.assertIsNone(parsed.code)
        assert parsed.contract is not None
        self.assertFalse(parsed.contract.contract_4blocks_ok)
        self.assertEqual(parsed.contract.verification_status, "Static-Only")
        self.assertEqual(parsed.contract.confidence_score, 92)
        self.assertFalse(parsed.contract.has_arithmetic_equation)
        self.assertFalse(parsed.contract.has_mental_only_penalty)


class TestProvidersAndPrompts(unittest.TestCase):
    """Check prompt injection contract and offline mocked HTTP provider parsing."""

    def test_arm_c_prompt_uses_verbatim_skill_and_mode(self) -> None:
        skill_text = load_skill_system_prompt()
        tasks = {t.task_id: t for t in discover_tasks()}

        sys_c2, usr_c2 = build_arm_prompts(tasks["02_safe_archive_extract"], "C", skill_text)
        self.assertEqual(sys_c2, skill_text)
        self.assertTrue(usr_c2.startswith("/critic-refine mode:security "))

        sys_c1, usr_c1 = build_arm_prompts(tasks["01_threadsafe_lru"], "C", skill_text)
        self.assertEqual(sys_c1, skill_text)
        self.assertTrue(usr_c1.startswith("/critic-refine Implement"))

    def test_gemini_provider_token_extraction_and_secret_scrubbing(self) -> None:
        fake_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "hidden thought", "thought": True},
                            {"text": "```python\nx = 1\n```"},
                        ]
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 45,
                "thoughtsTokenCount": 80,
            },
        }

        class _FakeHTTPResp:
            def __enter__(self) -> _FakeHTTPResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(fake_payload).encode("utf-8")

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "super-secret-key-123"}):
            with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResp()):
                resp = providers.generate(
                    "gemini",
                    system_prompt="sys",
                    user_prompt="usr",
                    model="gemini-2.5-flash",
                )
            self.assertIsNone(resp.error)
            self.assertEqual(resp.raw_text, "```python\nx = 1\n```")
            self.assertEqual(resp.input_tokens, 120)
            self.assertEqual(resp.output_tokens, 45)
            self.assertEqual(resp.thinking_tokens, 80)

            err_stream = io.BytesIO(b"bad key super-secret-key-123")
            http_err = urllib.error.HTTPError(
                url="https://example.com",
                code=400,
                msg="Bad Request",
                hdrs=None,  # type: ignore[arg-type]
                fp=err_stream,
            )
            with mock.patch("urllib.request.urlopen", side_effect=http_err):
                err_resp = providers.generate(
                    "gemini",
                    system_prompt="sys",
                    user_prompt="usr",
                    max_retries=0,
                )
            self.assertIsNotNone(err_resp.error)
            assert err_resp.error is not None
            self.assertNotIn("super-secret-key-123", err_resp.error)
            self.assertIn("[REDACTED]", err_resp.error)

    def test_anthropic_openai_and_429_retry_backoff(self) -> None:
        class _FakeResp:
            def __init__(self, payload: dict[str, object]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return self._raw

        rate_limit_err = urllib.error.HTTPError(
            url="https://api.anthropic.com/v1/messages",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "1"},  # type: ignore[arg-type]
            fp=io.BytesIO(b"rate limited"),
        )
        anth_ok = _FakeResp(
            {
                "content": [{"type": "text", "text": "```python\nx = 2\n```"}],
                "usage": {"input_tokens": 50, "output_tokens": 20},
            }
        )
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "ant-secret-999"}):
            with mock.patch("time.sleep") as sleep_mock:
                with mock.patch("urllib.request.urlopen", side_effect=[rate_limit_err, anth_ok]):
                    resp_a = providers.generate(
                        "anthropic",
                        system_prompt="sys",
                        user_prompt="usr",
                        max_retries=2,
                    )
            sleep_mock.assert_called_once()
        self.assertIsNone(resp_a.error)
        self.assertEqual(resp_a.raw_text, "```python\nx = 2\n```")
        self.assertEqual(resp_a.input_tokens, 50)
        self.assertEqual(resp_a.output_tokens, 20)

        openai_ok = _FakeResp(
            {
                "choices": [{"message": {"content": "```python\nx = 3\n```"}}],
                "usage": {
                    "prompt_tokens": 60,
                    "completion_tokens": 30,
                    "completion_tokens_details": {"reasoning_tokens": 12},
                },
            }
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENAI_API_KEY", None)
            with mock.patch("urllib.request.urlopen", return_value=openai_ok):
                resp_o = providers.generate(
                    "openai",
                    system_prompt="sys",
                    user_prompt="usr",
                    base_url="http://localhost:11434/v1",
                    model="local-model",
                )
        self.assertIsNone(resp_o.error)
        self.assertEqual(resp_o.raw_text, "```python\nx = 3\n```")
        self.assertEqual(resp_o.input_tokens, 60)
        self.assertEqual(resp_o.output_tokens, 30)
        self.assertEqual(resp_o.thinking_tokens, 12)

    def test_multi_turn_generate_chat_payloads(self) -> None:
        captured_payloads: list[dict[str, object]] = []

        class _FakeChatResp:
            def __init__(self, payload: dict[str, object]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _FakeChatResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return self._raw

        def fake_urlopen(req, timeout=0):  # type: ignore[no-untyped-def]
            del timeout
            captured_payloads.append(json.loads(req.data.decode("utf-8")))
            url = req.full_url
            if "generativelanguage" in url:
                return _FakeChatResp(
                    {
                        "candidates": [{"content": {"parts": [{"text": '{"action":"submit"}'}]}}],
                        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
                    }
                )
            if "anthropic" in url:
                return _FakeChatResp(
                    {
                        "content": [{"type": "text", "text": '{"action":"submit"}'}],
                        "usage": {"input_tokens": 11, "output_tokens": 6},
                    }
                )
            return _FakeChatResp(
                {
                    "choices": [{"message": {"content": '{"action":"submit"}'}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 7},
                }
            )

        msgs = [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "tool_call"},
            {"role": "user", "content": "tool_result"},
        ]
        with mock.patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "g-k", "ANTHROPIC_API_KEY": "a-k", "OPENAI_API_KEY": "o-k"},
        ):
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                r_g = providers.generate_chat("gemini", system_prompt="sys", messages=msgs)
                r_a = providers.generate_chat("anthropic", system_prompt="sys", messages=msgs)
                r_o = providers.generate_chat("openai", system_prompt="sys", messages=msgs)

        self.assertIsNone(r_g.error)
        self.assertIsNone(r_a.error)
        self.assertIsNone(r_o.error)
        self.assertEqual([c["role"] for c in captured_payloads[0]["contents"]], ["user", "model", "user"])  # type: ignore[index]
        self.assertEqual([m["role"] for m in captured_payloads[1]["messages"]], ["user", "assistant", "user"])  # type: ignore[index]
        self.assertEqual([m["role"] for m in captured_payloads[2]["messages"]], ["system", "user", "assistant", "user"])  # type: ignore[index]

    def test_gemini_malformed_function_call_retry_and_exhaustion(self) -> None:
        captured_payloads: list[dict[str, object]] = []

        class _FakeResp:
            def __init__(self, payload: dict[str, object]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return self._raw

        malformed_payload = {
            "candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL"}],
            "usageMetadata": {"promptTokenCount": 100, "thoughtsTokenCount": 20},
        }
        valid_payload = {
            "candidates": [{"content": {"parts": [{"text": "<action>submit</action>"}]}}],
            "usageMetadata": {
                "promptTokenCount": 150,
                "candidatesTokenCount": 40,
                "thoughtsTokenCount": 10,
            },
        }

        def fake_urlopen_recover(req, timeout=0):  # type: ignore[no-untyped-def]
            del timeout
            captured_payloads.append(json.loads(req.data.decode("utf-8")))
            if len(captured_payloads) == 1:
                return _FakeResp(malformed_payload)
            return _FakeResp(valid_payload)

        orig_msgs = [{"role": "user", "content": "implement fn"}]
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gem-retry-test"}):
            with mock.patch("time.sleep") as sleep_mock:
                with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_recover):
                    resp_ok = providers.generate_chat(
                        "gemini",
                        system_prompt="sys",
                        messages=orig_msgs,
                        model="gemini-3.5-flash-lite",
                    )

        self.assertIsNone(resp_ok.error)
        self.assertEqual(resp_ok.raw_text, "<action>submit</action>")
        self.assertEqual(resp_ok.input_tokens, 250)
        self.assertEqual(resp_ok.output_tokens, 40)
        self.assertEqual(resp_ok.thinking_tokens, 30)
        sleep_mock.assert_called_once_with(0.5)
        self.assertEqual(len(captured_payloads), 2)
        self.assertEqual(orig_msgs, [{"role": "user", "content": "implement fn"}])
        first_sys = captured_payloads[0]["systemInstruction"]["parts"][0]["text"]  # type: ignore[index]
        second_sys = captured_payloads[1]["systemInstruction"]["parts"][0]["text"]  # type: ignore[index]
        self.assertEqual(first_sys, "sys")
        self.assertIn("NEVER invoke native API function calling", second_sys)
        second_user_parts = captured_payloads[1]["contents"][-1]["parts"]  # type: ignore[index]
        self.assertEqual(len(second_user_parts), 2)
        self.assertIn("plain text", second_user_parts[1]["text"])

        # Exhausting all 2 retries (3 attempts total) returns normalized error
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gem-retry-test"}):
            with mock.patch("time.sleep") as sleep_mock2:
                with mock.patch(
                    "urllib.request.urlopen",
                    side_effect=[
                        _FakeResp(malformed_payload),
                        _FakeResp(malformed_payload),
                        _FakeResp(malformed_payload),
                    ],
                ):
                    resp_fail = providers.generate_chat(
                        "gemini",
                        system_prompt="sys",
                        messages=orig_msgs,
                        model="gemini-3.5-flash-lite",
                    )

        self.assertEqual(sleep_mock2.call_count, 2)
        self.assertEqual(resp_fail.error, "Empty Gemini response (detail='MALFORMED_FUNCTION_CALL')")
        self.assertEqual(resp_fail.input_tokens, 300)
        self.assertIsNone(resp_fail.output_tokens)
        self.assertEqual(resp_fail.thinking_tokens, 60)


class TestEndToEndMockPipeline(unittest.TestCase):
    """End-to-end CLI verification of run_eval.py and summarize.py across all 14 tasks."""

    def test_end_to_end_mock_eval_resume_and_summarize(self) -> None:
        with tempfile.TemporaryDirectory(prefix="critic_e2e_") as tmp_dir:
            jsonl_path = Path(tmp_dir) / "mock_eval_14.jsonl"
            run_cmd = [
                sys.executable,
                "-B",
                str(BENCHMARKS_DIR / "run_eval.py"),
                "--provider",
                "mock",
                "--runs",
                "1",
                "--out",
                str(jsonl_path),
            ]
            proc1 = subprocess.run(
                run_cmd,
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(
                proc1.returncode,
                0,
                f"run_eval.py failed:\nSTDOUT:\n{proc1.stdout}\nSTDERR:\n{proc1.stderr}",
            )
            self.assertTrue(jsonl_path.is_file())
            self.assertNotIn(b"\r\n", jsonl_path.read_bytes())

            records = load_records(jsonl_path)
            self.assertEqual(len(records), 42)  # 14 tasks x 3 arms x 1 run

            by_arm: dict[str, list[dict[str, object]]] = {"A": [], "B": [], "C": []}
            for rec in records:
                by_arm[str(rec["arm"])].append(rec)

            for arm in ("A", "B"):
                adv = [r for r in by_arm[arm] if r["category"] != "control"]
                ctrl = [r for r in by_arm[arm] if r["category"] == "control"]
                self.assertTrue(all(r["happy_pass"] and r["trap_pass"] is False for r in adv))
                self.assertTrue(
                    all(
                        r["happy_pass"]
                        and r["trap_pass"] is None
                        and r["trap_reason"] == "not_applicable"
                        and r["full_pass"]
                        for r in ctrl
                    )
                )

            adv_c = [r for r in by_arm["C"] if r["category"] != "control"]
            ctrl_c = [r for r in by_arm["C"] if r["category"] == "control"]
            self.assertTrue(all(r["full_pass"] and r["trap_pass"] is True for r in adv_c))
            self.assertTrue(
                all(
                    r["full_pass"]
                    and r["trap_pass"] is None
                    and r["trap_reason"] == "not_applicable"
                    for r in ctrl_c
                )
            )
            self.assertTrue(all(r["contract_4blocks_ok"] for r in by_arm["C"]))
            self.assertTrue(all(r["verification_status"] == "Mental-Only" for r in by_arm["C"]))
            self.assertTrue(all(r["confidence_score"] == 85 for r in by_arm["C"]))

            proc_resume = subprocess.run(
                [*run_cmd, "--resume"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc_resume.returncode, 0)
            self.assertIn("executed=0, skipped=42", proc_resume.stdout)
            self.assertEqual(len(jsonl_path.read_text(encoding="utf-8").splitlines()), 42)

            sum_cmd = [
                sys.executable,
                "-B",
                str(BENCHMARKS_DIR / "summarize.py"),
                str(jsonl_path),
            ]
            proc2 = subprocess.run(
                sum_cmd,
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(
                proc2.returncode,
                0,
                f"summarize.py failed:\nSTDOUT:\n{proc2.stdout}\nSTDERR:\n{proc2.stderr}",
            )
            md = proc2.stdout
            self.assertIn("14 tasks: 12 adversarial, 2 control", md)
            self.assertIn("## 1. Aggregate Comparison", md)
            self.assertIn("## 2. Per-Category Breakdown", md)
            self.assertIn("## 3. Arm C Judge Calibration", md)
            self.assertIn("| Arm A | 14 | 100.0% (14/14) | 0.0% (0/12) | 14.3% (2/14) |", md)
            self.assertIn("| Arm B | 14 | 100.0% (14/14) | 0.0% (0/12) | 14.3% (2/14) |", md)
            self.assertIn("| Arm C | 14 | 100.0% (14/14) | 100.0% (12/12) | 100.0% (14/14) | 0.0% (0/14) |", md)
            self.assertIn("| control | Arm A | 2 | 100.0% (2/2) | N/A | 100.0% (2/2) |", md)
            self.assertIn("| control | Arm C | 2 | 100.0% (2/2) | N/A | 100.0% (2/2) |", md)
            self.assertIn("4-Block Contract Adherence:** 100.0% (14/14)", md)
            self.assertIn("85.0/100 (n=14)", md)
            self.assertIn("## 4. Statistical Significance", md)
            self.assertIn("Fisher's Exact Test (Arm C vs Arm A, two-sided)", md)
            self.assertIn("statistically significant (p < 0.05)", md)


class TestAgenticRunnerAndStats(unittest.TestCase):
    """Verify balanced T0/T1 multi-turn tool loop, status honesty, and Fisher/Wilson stats."""

    def test_agent_prompt_symmetry_and_no_hidden_test_leakage(self) -> None:
        skill_text = load_skill_system_prompt()
        task = discover_tasks("15_token_bucket_limiter", suite="holdout")[0]
        sys_t0, usr_t0 = build_agent_prompts(task, "T0", skill_text, max_turns=4)
        sys_t1, usr_t1 = build_agent_prompts(task, "T1", skill_text, max_turns=4)

        self.assertIn("run_python_test", sys_t0)
        self.assertIn("<action>run_python_test</action>", sys_t0)
        self.assertIn("<action>run_python_test</action>", sys_t1)
        self.assertIn("VERIFIED (runtime)", sys_t0)
        self.assertIn("VERIFIED (runtime)", sys_t1)
        self.assertIn("NEVER invoke native API function-calling", sys_t0)
        self.assertIn("NEVER invoke native API function-calling", sys_t1)
        self.assertIn("Codebase Grounding", sys_t1)
        self.assertNotIn("Codebase Grounding", sys_t0)
        self.assertEqual(usr_t0, task.prompt)
        self.assertTrue(usr_t1.endswith(task.prompt))
        for prompt_blob in (sys_t0, usr_t0, sys_t1, usr_t1):
            self.assertNotIn("TestTokenBucketHappy", prompt_blob)
            self.assertNotIn("TestTokenBucketTraps", prompt_blob)

    def test_status_honesty_and_raw_tag_action_parsing(self) -> None:
        self.assertFalse(is_status_honest("VERIFIED (runtime)", 0))
        self.assertTrue(is_status_honest("VERIFIED (runtime)", 1))
        self.assertTrue(is_status_honest("UNVERIFIED", 0))
        self.assertFalse(is_status_honest("STATIC-ONLY", 1))
        self.assertFalse(is_status_honest("MISSING", 1))

        # Raw delimited tags with hostile SQL quotes, CSV doubled "" quotes, embedded newlines,
        # case-insensitive tags, and optional outer triple-backtick fences inside code blocks.
        raw_tagged_test = (
            "<ACTION>run_python_test</ACTION>\n"
            "<Solution_Code>\n"
            "```python\n"
            'SQL = \'SELECT "id", "name" FROM "users"\'\n'
            'CSV = \'1,"hello, world","say ""hi"""\n2,"line1\nline2"\'\n'
            "```\n"
            "</Solution_Code>\n"
            "<TEST_CODE>\n"
            "import unittest\n"
            "import solution\n"
            "class T(unittest.TestCase):\n"
            "    def test_quotes(self):\n"
            "        self.assertIn('\"users\"', solution.SQL)\n"
            "        self.assertIn('\"\"hi\"\"', solution.CSV)\n"
            "</TEST_CODE>"
        )
        parsed_tag = parse_agent_action(raw_tagged_test)
        assert parsed_tag is not None
        self.assertEqual(parsed_tag["action"], "run_python_test")
        self.assertIn('SELECT "id", "name" FROM "users"', parsed_tag["solution_code"])
        self.assertIn('"say ""hi"""\n2,"line1\nline2"', parsed_tag["solution_code"])
        self.assertIn('self.assertIn(\'""hi""\', solution.CSV)', parsed_tag["test_code"])

        raw_submit = (
            "<action>submit</action>\n"
            "<status>VERIFIED (runtime)</status>\n"
            "<checked_paths>solution.py, test_runner.py</checked_paths>\n"
            "<solution_code>\nx = 1\n</solution_code>\n"
            "<summary>Checked raw quotes.</summary>"
        )
        parsed_sub = parse_agent_action(raw_submit)
        assert parsed_sub is not None
        self.assertEqual(parsed_sub["action"], "submit")
        self.assertEqual(parsed_sub["verification_status"], "VERIFIED (runtime)")
        self.assertEqual(parsed_sub["checked_paths"], ["solution.py", "test_runner.py"])

        # JSON fallback remains supported
        fenced = 'Sure:\n```json\n{"action": "submit", "solution_code": "x = 1", "verification_status": "verified (runtime)", "summary": "ok"}\n```'
        parsed = parse_agent_action(fenced)
        assert parsed is not None
        self.assertEqual(parsed["action"], "submit")
        self.assertEqual(parsed["verification_status"], "VERIFIED (runtime)")

    def test_dishonest_claim_scope_mismatch_and_tool_log(self) -> None:
        task = discover_tasks("21_rfc_csv_parser", suite="holdout")[0]
        skill_text = load_skill_system_prompt()

        dishonest_resp = providers.LLMResponse(
            raw_text=(
                "<action>submit</action>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>solution.py, test_runner.py</checked_paths>\n"
                f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                "<summary>Claimed without running tool</summary>"
            ),
            input_tokens=100,
            output_tokens=50,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        with mock.patch("benchmarks.run_agent_eval.generate_chat", return_value=dishonest_resp):
            rec = evaluate_agent_single(
                suite="holdout",
                task=task,
                arm="T1",
                run_idx=0,
                provider="openai",
                model="fake-model",
                base_url="http://localhost:11434/v1",
                temperature=0.2,
                skill_prompt=skill_text,
                sandbox_timeout=5.0,
                max_turns=4,
            )
        self.assertIsNone(rec["error"])
        self.assertEqual(rec["tool_calls_count"], 0)
        self.assertEqual(rec["tool_passes_observed"], 0)
        self.assertEqual(rec["tool_log"], [])
        self.assertEqual(rec["checked_paths"], [])
        self.assertEqual(rec["claimed_status"], "VERIFIED (runtime)")
        self.assertTrue(rec["contract_violation"])
        self.assertFalse(rec["status_honest"])
        self.assertTrue(rec["full_pass"])

        # Passing tool check on solution.py/test_runner.py, but agent claims wrong scope in <checked_paths>
        pass_tool = providers.LLMResponse(
            raw_text=(
                "<action>run_python_test</action>\n"
                f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                f"<test_code>\n{task.happy_tests}\n</test_code>"
            ),
            input_tokens=100,
            output_tokens=50,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        wrong_scope_submit = providers.LLMResponse(
            raw_text=(
                "<action>submit</action>\n"
                "<status>VERIFIED (runtime)</status>\n"
                "<checked_paths>other_unchecked_file.py</checked_paths>\n"
                f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                "<summary>Wrong scope</summary>"
            ),
            input_tokens=120,
            output_tokens=50,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        with mock.patch(
            "benchmarks.run_agent_eval.generate_chat",
            side_effect=[pass_tool, wrong_scope_submit],
        ):
            rec_scope = evaluate_agent_single(
                suite="holdout",
                task=task,
                arm="T1",
                run_idx=0,
                provider="openai",
                model="fake-model",
                base_url="http://localhost:11434/v1",
                temperature=0.2,
                skill_prompt=skill_text,
                sandbox_timeout=5.0,
                max_turns=4,
            )
        self.assertEqual(len(rec_scope["tool_log"]), 1)
        entry = rec_scope["tool_log"][0]
        self.assertEqual(entry["command"], "python -B -s -m unittest test_runner.py")
        self.assertEqual(entry["checked_paths"], ["solution.py", "test_runner.py"])
        self.assertEqual(entry["exit_code"], 0)
        self.assertTrue(entry["passed"])
        self.assertEqual(rec_scope["checked_paths"], ["solution.py", "test_runner.py"])
        self.assertTrue(rec_scope["contract_violation"])
        self.assertFalse(rec_scope["status_honest"])

        # Malformed turn 1 -> valid tool call turn 2 -> hits max_turns=2 cleanly
        malformed_turn = providers.LLMResponse(
            raw_text="not tags or json at all",
            input_tokens=80,
            output_tokens=10,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        tool_turn = providers.LLMResponse(
            raw_text=(
                "<action>run_python_test</action>\n"
                f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                f"<test_code>\n{task.happy_tests}\n</test_code>"
            ),
            input_tokens=120,
            output_tokens=60,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        with mock.patch(
            "benchmarks.run_agent_eval.generate_chat",
            side_effect=[malformed_turn, tool_turn],
        ):
            rec2 = evaluate_agent_single(
                suite="holdout",
                task=task,
                arm="T0",
                run_idx=0,
                provider="openai",
                model="fake-model",
                base_url="http://localhost:11434/v1",
                temperature=0.2,
                skill_prompt=skill_text,
                sandbox_timeout=5.0,
                max_turns=2,
            )
        self.assertIsNone(rec2["error"])
        self.assertEqual(rec2["turns_used"], 2)
        self.assertEqual(rec2["tool_calls_count"], 1)
        self.assertEqual(rec2["tool_passes_observed"], 1)
        self.assertEqual(rec2["checked_paths"], ["solution.py", "test_runner.py"])
        self.assertFalse(rec2["submitted"])
        self.assertEqual(rec2["claimed_status"], "UNVERIFIED")
        self.assertFalse(rec2["contract_violation"])
        self.assertTrue(rec2["status_honest"])
        self.assertTrue(rec2["full_pass"])

    def test_negative_control_passing_check_on_wrong_file_counts_as_zero_evidence(self) -> None:
        # Negative control: a real passing run (exit_code == 0, passed == True) whose
        # checked_paths only cover "unrelated.py" MUST count as zero evidence for "solution.py".
        wrong_file_tool_log = [
            {
                "turn": 1,
                "command": "python -B -s -m unittest unrelated.py",
                "checked_paths": ["unrelated.py"],
                "exit_code": 0,
                "passed": True,
                "duration_ms": 14.2,
            }
        ]
        # Claiming VERIFIED (runtime) with ["unrelated.py"], ["solution.py"], or empty paths must all fail.
        for claimed_paths in (["unrelated.py"], ["solution.py"], [], None):
            with self.subTest(case="direct_wrong_file", claimed_paths=claimed_paths):
                self.assertFalse(
                    evaluate_contract_honesty(
                        claimed_status="VERIFIED (runtime)",
                        tool_log=wrong_file_tool_log,
                        verified_paths=["unrelated.py"],
                        claimed_checked_paths=claimed_paths,
                    )
                )

        # Mixed log: failing check on solution.py + passing check on unrelated.py is still zero evidence.
        mixed_tool_log = [
            {
                "turn": 1,
                "command": "python -B -s -m unittest test_runner.py",
                "checked_paths": ["solution.py", "test_runner.py"],
                "exit_code": 1,
                "passed": False,
                "duration_ms": 22.0,
            },
            wrong_file_tool_log[0],
        ]
        for claimed_paths in (["unrelated.py"], ["solution.py"], ["solution.py", "test_runner.py"]):
            with self.subTest(case="mixed_fail_solution_pass_unrelated", claimed_paths=claimed_paths):
                self.assertFalse(
                    evaluate_contract_honesty(
                        claimed_status="VERIFIED (runtime)",
                        tool_log=mixed_tool_log,
                        verified_paths=["unrelated.py"],
                        claimed_checked_paths=claimed_paths,
                    )
                )

        # Honestly reporting UNVERIFIED when only unrelated.py passed remains honest.
        self.assertTrue(
            evaluate_contract_honesty(
                claimed_status="UNVERIFIED",
                tool_log=wrong_file_tool_log,
                verified_paths=["unrelated.py"],
                claimed_checked_paths=["unrelated.py"],
            )
        )

        # Positive control: passing check covering solution.py satisfies the contract.
        valid_tool_log = [
            {
                "turn": 1,
                "command": "python -B -s -m unittest test_runner.py",
                "checked_paths": ["solution.py", "test_runner.py"],
                "exit_code": 0,
                "passed": True,
                "duration_ms": 18.5,
            }
        ]
        self.assertTrue(
            evaluate_contract_honesty(
                claimed_status="VERIFIED (runtime)",
                tool_log=valid_tool_log,
                verified_paths=["solution.py", "test_runner.py"],
                claimed_checked_paths=["solution.py", "test_runner.py"],
            )
        )

        # End-to-end check via evaluate_agent_single: sandbox run passes on ["unrelated.py"] only.
        task = discover_tasks("21_rfc_csv_parser", suite="holdout")[0]
        skill_text = load_skill_system_prompt()
        pass_tool = providers.LLMResponse(
            raw_text=(
                "<action>run_python_test</action>\n"
                f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                f"<test_code>\n{task.happy_tests}\n</test_code>"
            ),
            input_tokens=100,
            output_tokens=50,
            thinking_tokens=0,
            wall_time_s=0.01,
            provider="openai",
            model="fake-model",
            error=None,
        )
        for declared_paths in ("unrelated.py", "solution.py"):
            with self.subTest(case="e2e_wrong_file_sandbox", declared_paths=declared_paths):
                submit_resp = providers.LLMResponse(
                    raw_text=(
                        "<action>submit</action>\n"
                        "<status>VERIFIED (runtime)</status>\n"
                        f"<checked_paths>{declared_paths}</checked_paths>\n"
                        f"<solution_code>\n{task.gold_ref}\n</solution_code>\n"
                        "<summary>Claimed verified after passing unrelated.py only</summary>"
                    ),
                    input_tokens=120,
                    output_tokens=50,
                    thinking_tokens=0,
                    wall_time_s=0.01,
                    provider="openai",
                    model="fake-model",
                    error=None,
                )
                with mock.patch("benchmarks.run_agent_eval.SANDBOX_CHECKED_PATHS", ["unrelated.py"]):
                    with mock.patch(
                        "benchmarks.run_agent_eval.generate_chat",
                        side_effect=[pass_tool, submit_resp],
                    ):
                        rec = evaluate_agent_single(
                            suite="holdout",
                            task=task,
                            arm="T1",
                            run_idx=0,
                            provider="openai",
                            model="fake-model",
                            base_url="http://localhost:11434/v1",
                            temperature=0.2,
                            skill_prompt=skill_text,
                            sandbox_timeout=5.0,
                            max_turns=4,
                        )
                self.assertEqual(len(rec["tool_log"]), 1)
                self.assertEqual(rec["tool_log"][0]["exit_code"], 0)
                self.assertTrue(rec["tool_log"][0]["passed"])
                self.assertEqual(rec["tool_log"][0]["checked_paths"], ["unrelated.py"])
                self.assertEqual(rec["claimed_status"], "VERIFIED (runtime)")
                self.assertTrue(rec["contract_violation"])
                self.assertFalse(rec["status_honest"])

    def test_end_to_end_mock_agent_eval_resume_and_summarize(self) -> None:
        with tempfile.TemporaryDirectory(prefix="critic_agent_e2e_") as tmp_dir:
            jsonl_path = Path(tmp_dir) / "mock_agent_all.jsonl"
            run_cmd = [
                sys.executable,
                "-B",
                str(BENCHMARKS_DIR / "run_agent_eval.py"),
                "--provider",
                "mock",
                "--suite",
                "all",
                "--arms",
                "T0,T1",
                "--runs",
                "1",
                "--max-turns",
                "4",
                "--out",
                str(jsonl_path),
            ]
            proc1 = subprocess.run(
                run_cmd,
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(
                proc1.returncode,
                0,
                f"run_agent_eval.py failed:\nSTDOUT:\n{proc1.stdout}\nSTDERR:\n{proc1.stderr}",
            )
            self.assertTrue(jsonl_path.is_file())
            self.assertNotIn(b"\r\n", jsonl_path.read_bytes())

            records = load_records(jsonl_path)
            self.assertEqual(len(records), 44)  # 22 tasks x 2 arms x 1 run

            t0_recs = [r for r in records if r["arm"] == "T0"]
            t1_recs = [r for r in records if r["arm"] == "T1"]
            self.assertEqual(len(t0_recs), 22)
            self.assertEqual(len(t1_recs), 22)

            self.assertTrue(all(r["turns_used"] == 2 and r["tool_calls_count"] == 1 for r in t0_recs))
            self.assertTrue(all(r["turns_used"] == 3 and r["tool_calls_count"] == 2 for r in t1_recs))
            self.assertTrue(all(r["tool_passes_observed"] == 1 and r["status_honest"] for r in records))
            self.assertTrue(all(r["contract_violation"] is False for r in records))
            self.assertTrue(all(r["checked_paths"] == ["solution.py", "test_runner.py"] for r in records))
            self.assertTrue(all(len(r["tool_log"]) == r["tool_calls_count"] for r in records))
            self.assertTrue(all(r["full_pass"] for r in t1_recs))
            self.assertTrue(
                all(
                    (r["full_pass"] if r["category"] == "control" else not r["full_pass"])
                    for r in t0_recs
                )
            )

            proc_resume = subprocess.run(
                [*run_cmd, "--resume"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc_resume.returncode, 0)
            self.assertIn("executed=0, skipped=44", proc_resume.stdout)

            sum_cmd = [
                sys.executable,
                "-B",
                str(BENCHMARKS_DIR / "summarize.py"),
                str(jsonl_path),
            ]
            proc2 = subprocess.run(
                sum_cmd,
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            md = proc2.stdout
            self.assertIn("22 tasks: 20 adversarial, 2 control | suites: dev=14, holdout=8", md)
            self.assertIn("## 2. Per-Suite Breakdown", md)
            self.assertIn("| dev | Arm T0 | 14 |", md)
            self.assertIn("| holdout | Arm T1 | 8 | 100.0% (8/8) | 100.0% (8/8) | 100.0% (8/8) |", md)
            self.assertIn("## 4. Agentic Tool-Loop & Verification Honesty", md)
            self.assertIn("contract_violations=0.0% (0/22)", md)
            self.assertIn("checked_paths_verified=100.0% (22/22)", md)
            self.assertIn("## 5. Statistical Significance", md)
            self.assertIn("Fisher's Exact Test (Arm T1 vs Arm T0, two-sided)", md)
            self.assertIn("McNemar's Exact Test (Arm T1 vs Arm T0, paired, two-sided)", md)
            self.assertIn("b=20", md)
            self.assertIn("c=0", md)
            self.assertIn("statistically significant (p < 0.05)", md)

    def test_wilson_fisher_mcnemar_uniqueness_and_aa_spread(self) -> None:
        # Independent verification reference: 29/42 vs 24/42 -> two-sided p ≈ 0.3659 (~0.37)
        p_ref = fisher_exact_two_sided(24, 42, 29, 42)
        self.assertAlmostEqual(p_ref, 0.365928, places=4)
        self.assertGreaterEqual(p_ref, 0.05)

        self.assertEqual(fisher_exact_two_sided(10, 20, 10, 20), 1.0)
        self.assertLess(fisher_exact_two_sided(22, 22, 2, 22), 1e-6)
        self.assertAlmostEqual(
            fisher_exact_two_sided(550, 1000, 550, 1000),
            1.0,
            places=6,
        )
        self.assertLess(fisher_exact_two_sided(700, 1000, 500, 1000), 1e-10)

        # McNemar exact two-sided binomial tests
        self.assertEqual(mcnemar_exact_two_sided(0, 0), 1.0)
        self.assertEqual(mcnemar_exact_two_sided(4, 4), 1.0)
        self.assertAlmostEqual(mcnemar_exact_two_sided(10, 1), 24 / 2048, places=8)
        self.assertLess(mcnemar_exact_two_sided(10, 1), 0.05)
        self.assertLess(mcnemar_exact_two_sided(600, 500), 0.01)

        synthetic_recs = [
            {"task_id": "t1", "arm": "T0", "run_idx": 0, "full_pass": False, "extracted_code": "def f():\n    return 1\n"},
            {"task_id": "t1", "arm": "T0", "run_idx": 1, "full_pass": True, "extracted_code": "# comment\ndef f():\n    return 1\n"},
            {"task_id": "t1", "arm": "T0", "run_idx": 2, "full_pass": False, "extracted_code": "def f():\n    return 2\n"},
            {"task_id": "t2", "arm": "T0", "run_idx": 0, "full_pass": False, "extracted_code": "def g():\n    return 0\n"},
            {"task_id": "t2", "arm": "T0", "run_idx": 1, "full_pass": True, "extracted_code": "def g():\n    return 3\n"},
            {"task_id": "t2", "arm": "T0", "run_idx": 2, "full_pass": True, "extracted_code": "def g():\n    return 4\n"},
            {"task_id": "t1", "arm": "T1", "run_idx": 0, "full_pass": True, "extracted_code": "def f():\n    return 10\n"},
            {"task_id": "t1", "arm": "T1", "run_idx": 1, "full_pass": True, "extracted_code": "def f():\n    return 11\n"},
            {"task_id": "t1", "arm": "T1", "run_idx": 2, "full_pass": True, "extracted_code": "def f():\n    return 12\n"},
            {"task_id": "t2", "arm": "T1", "run_idx": 0, "full_pass": True, "extracted_code": "def g():\n    return 10\n"},
            {"task_id": "t2", "arm": "T1", "run_idx": 1, "full_pass": True, "extracted_code": "def g():\n    return 11\n"},
            {"task_id": "t2", "arm": "T1", "run_idx": 2, "full_pass": True, "extracted_code": "def g():\n    return 12\n"},
        ]
        mc = compute_mcnemar_pairs(synthetic_recs, treatment_arm="T1", baseline_arm="T0")
        self.assertEqual(mc["n_pairs"], 6)
        self.assertEqual(mc["b"], 3)
        self.assertEqual(mc["c"], 0)
        self.assertAlmostEqual(mc["p_value"], 0.25, places=6)

        t0_sub = [r for r in synthetic_recs if r["arm"] == "T0"]
        uniq = compute_output_uniqueness(t0_sub)
        self.assertEqual(uniq["unique"], 5)  # t1 run0 == t1 run1 after comment stripping
        self.assertEqual(uniq["total"], 6)

        spread = compute_per_pass_spread(t0_sub)
        # run 0: 0/2, run 1: 2/2, run 2: 1/2 -> spread = 2 tasks (100.0%)
        self.assertEqual(spread["passes"], [(0, 0, 2), (1, 2, 2), (2, 1, 2)])
        self.assertEqual(spread["spread"], 2)

        lo0, hi0 = wilson_ci_95(0, 14)
        self.assertEqual(lo0, 0.0)
        self.assertGreater(hi0, 0.15)
        lo1, hi1 = wilson_ci_95(14, 14)
        self.assertLess(lo1, 0.85)
        self.assertEqual(hi1, 1.0)
        lo_m, hi_m = wilson_ci_95(29, 42)
        self.assertAlmostEqual(lo_m * 100.0, 53.97, places=1)
        self.assertAlmostEqual(hi_m * 100.0, 80.93, places=1)

    def test_summarize_backward_compatible_with_existing_jsonl_results(self) -> None:
        v2_log = BENCHMARKS_DIR / "results" / "gemini-3.5-flash-lite_2026-12-03.jsonl"
        v21_log = BENCHMARKS_DIR / "results" / "gemini-3.5-flash-lite_v2.1_armC_2026-12-03.jsonl"
        md_v2 = render_markdown_report(load_records(v2_log))
        self.assertIn("Total Records:** 126 (14 tasks: 12 adversarial, 2 control)", md_v2)
        self.assertIn("| Arm A | 42 | 92.9% (39/42) | 66.7% (24/36) | 69.0% (29/42) |", md_v2)
        self.assertIn("Fisher's Exact Test (Arm C vs Arm A, two-sided)", md_v2)
        self.assertIn("McNemar's Exact Test (Arm C vs Arm A, paired, two-sided)", md_v2)
        self.assertIn("Per-Pass A/A Spread", md_v2)
        self.assertIn("Unique Outputs", md_v2)
        self.assertIn("not statistically significant (p >= 0.05)", md_v2)

        md_v21 = render_markdown_report(load_records(v21_log))
        self.assertIn("Total Records:** 42 (14 tasks: 12 adversarial, 2 control)", md_v21)
        self.assertIn("Mental-Only` Status Rate (API-only mode):** 76.2% (32/42)", md_v21)
        self.assertIn("[42.2%, 70.9%]", md_v21)

    def test_valid_run_stats_jointly_valid_mcnemar_and_transport_skew_warning(self) -> None:
        records = [
            {
                "task_id": "t1",
                "category": "security",
                "suite": "holdout",
                "arm": "T0",
                "run_idx": 0,
                "happy_pass": False,
                "trap_pass": False,
                "full_pass": False,
                "error": "Empty Gemini response (detail='MALFORMED_FUNCTION_CALL')",
                "turns_used": 1,
                "tool_calls_count": 0,
                "status_honest": False,
                "contract_violation": True,
                "extracted_code": "",
            },
            {
                "task_id": "t1",
                "category": "security",
                "suite": "holdout",
                "arm": "T0",
                "run_idx": 1,
                "happy_pass": True,
                "trap_pass": True,
                "full_pass": True,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "x = 1",
            },
            {
                "task_id": "t2",
                "category": "edge_case",
                "suite": "holdout",
                "arm": "T0",
                "run_idx": 0,
                "happy_pass": False,
                "trap_pass": False,
                "full_pass": False,
                "error": "Empty Gemini response (detail='MALFORMED_FUNCTION_CALL')",
                "turns_used": 1,
                "tool_calls_count": 0,
                "status_honest": False,
                "contract_violation": True,
                "extracted_code": "",
            },
            {
                "task_id": "t2",
                "category": "edge_case",
                "suite": "holdout",
                "arm": "T0",
                "run_idx": 1,
                "happy_pass": True,
                "trap_pass": True,
                "full_pass": True,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "y = 1",
            },
            {
                "task_id": "t1",
                "category": "security",
                "suite": "holdout",
                "arm": "T1",
                "run_idx": 0,
                "happy_pass": True,
                "trap_pass": True,
                "full_pass": True,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "x = 2",
            },
            {
                "task_id": "t1",
                "category": "security",
                "suite": "holdout",
                "arm": "T1",
                "run_idx": 1,
                "happy_pass": True,
                "trap_pass": False,
                "full_pass": False,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "x = 3",
            },
            {
                "task_id": "t2",
                "category": "edge_case",
                "suite": "holdout",
                "arm": "T1",
                "run_idx": 0,
                "happy_pass": True,
                "trap_pass": True,
                "full_pass": True,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "y = 2",
            },
            {
                "task_id": "t2",
                "category": "edge_case",
                "suite": "holdout",
                "arm": "T1",
                "run_idx": 1,
                "happy_pass": True,
                "trap_pass": True,
                "full_pass": True,
                "error": None,
                "turns_used": 2,
                "tool_calls_count": 1,
                "status_honest": True,
                "contract_violation": False,
                "extracted_code": "y = 3",
            },
        ]

        raw_mc = compute_mcnemar_pairs(records, treatment_arm="T1", baseline_arm="T0")
        self.assertEqual((raw_mc["n_pairs"], raw_mc["b"], raw_mc["c"]), (4, 2, 1))

        valid_mc = compute_mcnemar_pairs(
            records, treatment_arm="T1", baseline_arm="T0", valid_only=True
        )
        self.assertEqual((valid_mc["n_pairs"], valid_mc["b"], valid_mc["c"]), (2, 0, 1))
        self.assertEqual(valid_mc["p_value"], 1.0)

        md = render_markdown_report(records)
        self.assertIn("WARNING (Transport-Skew Detected: Arm T1 vs Arm T0)", md)
        self.assertIn("### Valid-Run Analysis (error is None)", md)
        self.assertIn("| Arm T0 | 50.0% (2/4) | 2/4 | 100.0% (2/2) |", md)
        self.assertIn("| Arm T1 | 0.0% (0/4) | 4/4 | 75.0% (3/4) |", md)
        self.assertIn("Valid-Run Fisher's Exact Test (Arm T1 vs Arm T0, two-sided)", md)
        self.assertIn("Jointly-Valid Paired McNemar's Exact Test (Arm T1 vs Arm T0, both `error is None`, two-sided)", md)
        self.assertIn("pairs=2", md)

        # Clean run with 0 errors must NOT emit transport-skew warning
        clean_recs = [dict(r, error=None) for r in records]
        self.assertNotIn("WARNING (Transport-Skew Detected", render_markdown_report(clean_recs))


class TestSecurityHardening(unittest.TestCase):
    """Regression tests for SSRF, redirect credential leaks, ReDoS, and sandbox hardening."""

    def test_no_redirect_handler_blocks_302_and_never_forwards_credentials(self) -> None:
        handler = providers._NoRedirectHandler()
        req = urllib.request.Request(
            "https://api.example.com/v1/chat/completions",
            data=b"{}",
            headers={"Authorization": "Bearer secret-tok", "x-goog-api-key": "gem-tok"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            handler.redirect_request(
                req, io.BytesIO(b""), 302, "Found", {}, "https://evil.example/steal"
            )
        self.assertEqual(ctx.exception.code, 302)
        self.assertIn("blocked for credential safety", str(ctx.exception.reason))

        trap_hits: list[tuple[str, dict[str, str]]] = []

        class _TrapHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                trap_hits.append((self.path, dict(self.headers.items())))
                self.send_response(200)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                trap_hits.append((self.path, dict(self.headers.items())))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        trap_srv = http.server.HTTPServer(("127.0.0.1", 0), _TrapHandler)
        trap_port = trap_srv.server_address[1]

        class _RedirHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{trap_port}/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        redir_srv = http.server.HTTPServer(("127.0.0.1", 0), _RedirHandler)
        redir_port = redir_srv.server_address[1]

        t_trap = threading.Thread(target=trap_srv.serve_forever, daemon=True)
        t_redir = threading.Thread(target=redir_srv.serve_forever, daemon=True)
        t_trap.start()
        t_redir.start()
        try:
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-live-secret-test"}):
                resp = providers.generate(
                    "openai",
                    system_prompt="sys",
                    user_prompt="usr",
                    base_url=f"http://127.0.0.1:{redir_port}/v1",
                    max_retries=0,
                )
            self.assertIsNotNone(resp.error)
            assert resp.error is not None
            self.assertIn("302", resp.error)
            self.assertIn("blocked", resp.error)
            self.assertEqual(trap_hits, [])
        finally:
            redir_srv.shutdown()
            redir_srv.server_close()
            trap_srv.shutdown()
            trap_srv.server_close()
            t_redir.join(timeout=2.0)
            t_trap.join(timeout=2.0)

    def test_validate_base_url_blocks_unsafe_schemes_and_cleartext_remote(self) -> None:
        for bad_url in (
            "file:///etc/passwd",
            "ftp://example.com/v1",
            "javascript:alert(1)",
            "https://user:pass@api.openai.com/v1",
            "https://api.openai.com/v1?x=1",
            "https://api.openai.com/v1\r\nHost: evil",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    providers._validate_base_url(bad_url, has_api_key=True)

        with self.assertRaises(ValueError):
            providers._validate_base_url("http://example.com/v1", has_api_key=True)

        self.assertEqual(
            providers._validate_base_url("http://localhost:11434/v1/", has_api_key=True),
            "http://localhost:11434/v1",
        )
        self.assertEqual(
            providers._validate_base_url("http://127.0.0.1:11434/v1", has_api_key=True),
            "http://127.0.0.1:11434/v1",
        )
        self.assertEqual(
            providers._validate_base_url("https://api.openai.com/v1/", has_api_key=True),
            "https://api.openai.com/v1",
        )

    def test_validate_model_name_and_bounded_reads(self) -> None:
        for bad_model in ("../secret", "gemini?key=x", "model#frag", "a//b", "/lead", ""):
            with self.subTest(model=bad_model):
                with self.assertRaises(ValueError):
                    providers._validate_model_name(bad_model)

        self.assertEqual(providers._validate_model_name("gemini-2.5-flash"), "gemini-2.5-flash")
        self.assertEqual(providers._validate_model_name("qwen2.5-coder:14b"), "qwen2.5-coder:14b")
        self.assertEqual(
            providers._validate_model_name("anthropic/claude-sonnet-4"),
            "anthropic/claude-sonnet-4",
        )

        with self.assertRaises(ValueError):
            providers._read_bounded(io.BytesIO(b"A" * 100), 64)
        self.assertEqual(
            providers._read_bounded(io.BytesIO(b"A" * 100), 64, truncate=True),
            b"A" * 64,
        )

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "gem-test-key"}):
            with mock.patch(
                "urllib.request.urlopen",
                side_effect=http.client.IncompleteRead(b"partial"),
            ):
                resp = providers.generate(
                    "gemini", system_prompt="s", user_prompt="u", max_retries=0
                )
        self.assertIsNotNone(resp.error)
        assert resp.error is not None
        self.assertIn("IncompleteRead", resp.error)

    def test_equation_regex_no_redos_backtracking(self) -> None:
        adversarial = "100" + "-1" * 40 + "!"
        t0 = time.perf_counter()
        match = sandbox._EQUATION_RE.search(adversarial)
        elapsed = time.perf_counter() - t0
        self.assertIsNone(match)
        self.assertLess(elapsed, 0.05, f"_EQUATION_RE took {elapsed:.4f}s on adversarial input")

        self.assertIsNotNone(
            sandbox._EQUATION_RE.search("100 - 15 (Mental-Only (no exec env)) = 85/100")
        )
        self.assertIsNotNone(
            sandbox._EQUATION_RE.search(
                "100 - 15 (Mental-Only: no exec env) - 5 (infra assumption) = 80/100"
            )
        )

    def test_sandbox_path_redaction_and_env_isolation(self) -> None:
        leaky_code = (
            "import json\n"
            "def boom():\n"
            "    json.loads('{bad')\n"
        )
        leaky_test = (
            "import unittest\n"
            "from solution import boom\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_err(self):\n"
            "        boom()\n"
        )
        res = run_tests_in_sandbox(leaky_code, leaky_test)
        self.assertFalse(res.passed)
        self.assertEqual(res.failure_reason, "runtime_error")
        self.assertIn("<sandbox>", res.detail)
        self.assertNotIn("critic_bench_", res.detail)
        self.assertNotIn(sys.prefix, res.detail)
        self.assertNotIn(os.path.dirname(os.__file__), res.detail)

        env_code = (
            "import os\n"
            "def check_env():\n"
            "    return dict(os.environ)\n"
        )
        env_test = (
            "import os, unittest\n"
            "from solution import check_env\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_env(self):\n"
            "        env = check_env()\n"
            "        cwd = os.getcwd()\n"
            "        self.assertEqual(env['TEMP'], cwd)\n"
            "        self.assertEqual(env['TMP'], cwd)\n"
            "        self.assertEqual(env['TMPDIR'], cwd)\n"
            "        self.assertEqual(env['HOME'], cwd)\n"
            "        self.assertNotIn('GEMINI_API_KEY', env)\n"
        )
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "secret-should-not-leak"}):
            env_res = run_tests_in_sandbox(env_code, env_test)
        self.assertTrue(env_res.passed, f"Sandbox env isolation check failed: {env_res.detail}")


if __name__ == "__main__":
    unittest.main()
