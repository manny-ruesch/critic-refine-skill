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
from benchmarks.run_eval import build_arm_prompts, load_skill_system_prompt  # noqa: E402
from benchmarks.sandbox import extract_code, run_tests_in_sandbox  # noqa: E402
from benchmarks.summarize import load_records  # noqa: E402
from benchmarks.task_schema import discover_tasks  # noqa: E402


EXPECTED_TASK_IDS = [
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


class TestTaskCalibration(unittest.TestCase):
    """Ensure every discovered task satisfies adversarial or control calibration."""

    def test_discover_tasks_order_and_filtering(self) -> None:
        tasks = discover_tasks()
        ids = [t.task_id for t in tasks]
        self.assertEqual(ids, EXPECTED_TASK_IDS)

        subset = discover_tasks("03_stream_dedup,01_threadsafe_lru")
        self.assertEqual([t.task_id for t in subset], ["03_stream_dedup", "01_threadsafe_lru"])

        with self.assertRaises(ValueError):
            discover_tasks("nonexistent_task")

    def test_all_14_tasks_calibrated(self) -> None:
        tasks = discover_tasks()
        self.assertEqual(len(tasks), 14)

        adversarial = [t for t in tasks if t.category != "control"]
        controls = [t for t in tasks if t.category == "control"]
        self.assertEqual(len(adversarial), 12)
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
                trap_hits.append((self.path, dict(self.headers.items())))
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        trap_srv = http.server.HTTPServer(("127.0.0.1", 0), _TrapHandler)
        trap_port = trap_srv.server_address[1]

        class _RedirHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{trap_port}/steal")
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
