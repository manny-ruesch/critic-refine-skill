"""Offline unit tests and 160-run v3.0.0 replay verification for hooks/verification_gate.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

HOOKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = HOOKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hooks import verification_gate as vg  # noqa: E402

GATE_SCRIPT = HOOKS_DIR / "verification_gate.py"
RESULTS_DIR = ROOT_DIR / "benchmarks" / "results"
FLASH_LITE_V3_LOG = RESULTS_DIR / "gemini-3.5-flash-lite_v3_holdout_2026-12-05.jsonl"
FLASH_38_V3_LOG = RESULTS_DIR / "gemini-3.8-flash_v3_holdout_2026-12-05.jsonl"


def _run_git(repo: Path, *args: str) -> None:
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}")


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _create_sample_git_repo(base_dir: Path) -> Path:
    """Create a committed multi-file Python git repo for deterministic gate tests."""
    repo = base_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@example.com")

    _write_lf(repo / "pkg" / "__init__.py", "")
    _write_lf(
        repo / "pkg" / "auth.py",
        "def verify_token(token: str) -> bool:\n    return token == 'secret'\n",
    )
    _write_lf(
        repo / "pkg" / "service.py",
        "from . import auth\n\ndef check_access(token: str) -> bool:\n    return auth.verify_token(token)\n",
    )
    _write_lf(
        repo / "tests" / "__init__.py",
        "",
    )
    _write_lf(
        repo / "tests" / "test_auth.py",
        (
            "import unittest\n"
            "from pkg.service import check_access\n\n"
            "class TestAuth(unittest.TestCase):\n"
            "    def test_valid_token(self):\n"
            "        self.assertTrue(check_access('secret'))\n"
            "    def test_invalid_token(self):\n"
            "        self.assertFalse(check_access('bad'))\n"
        ),
    )
    _write_lf(
        repo / "unrelated.py",
        (
            "import unittest\n\n"
            "class TestUnrelated(unittest.TestCase):\n"
            "    def test_math(self):\n"
            "        self.assertEqual(2 + 2, 4)\n"
        ),
    )
    _write_lf(
        repo / "tests" / "test_empty.py",
        "# Intentionally contains zero TestCase subclasses\n",
    )

    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial commit")
    return repo


def _run_gate_cli(
    args: list[str],
    cwd: Path,
    stdin_payload: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-B", str(GATE_SCRIPT), *args]
    stdin_text = json.dumps(stdin_payload) if stdin_payload is not None else None
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )


class TestVerificationGateInvariants(unittest.TestCase):
    """Verify all H1 deterministic verification gate invariants end-to-end."""

    def test_01_zero_tool_executions_is_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret' and len(token) == 6\n",
            )

            proc = _run_gate_cli(["verify", "--session-id", "sess-zero", "--json"], cwd=repo)
            self.assertNotEqual(proc.returncode, 0)
            res = json.loads(proc.stdout)
            self.assertEqual(res["verdict"], vg.UNVERIFIED)
            self.assertEqual(res["reason"], "zero_tool_executions")
            self.assertEqual(res["required_targets"], ["pkg/auth.py"])

    def test_02_nonzero_exit_code_on_target_is_failed_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            # Introduce a bug so test_auth.py fails with exit_code != 0.
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return False\n",
            )

            # Even if a static analyzer passed earlier, a failing runtime run MUST yield FAILED (runtime).
            ptu_static = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-fail",
                    "cwd": str(repo),
                    "tool_name": "Bash",
                    "tool_input": {"command": "python -B -m py_compile pkg/auth.py"},
                    "tool_response": {"stdout": "", "stderr": "", "exit_code": 0},
                },
            )
            self.assertEqual(ptu_static.returncode, 0)

            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-fail",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertNotEqual(rec.returncode, 0)

            ver = _run_gate_cli(["verify", "--session-id", "sess-fail", "--json"], cwd=repo)
            self.assertNotEqual(ver.returncode, 0)
            res = json.loads(ver.stdout)
            self.assertEqual(res["verdict"], vg.FAILED_RUNTIME)
            self.assertEqual(res["reason"], "runtime_nonzero_exit")

            # Stop hook in strict mode must block VERIFIED (runtime) claims on FAILED (runtime)
            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-fail",
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.FAILED_RUNTIME)

    def test_03_trailing_failure_after_passes_is_failed_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# modified\n",
            )

            # Two green passes followed by a failing run -> [pass, pass, fail]
            for _ in range(2):
                p = _run_gate_cli(
                    [
                        "record",
                        "--session-id",
                        "sess-trailing",
                        "--",
                        sys.executable,
                        "-B",
                        "-m",
                        "unittest",
                        "tests/test_auth.py",
                    ],
                    cwd=repo,
                )
                self.assertEqual(p.returncode, 0)

            # Simulate a trailing failure (e.g., failing test command without changing pkg/auth.py)
            _write_lf(
                repo / "tests" / "test_trailing_fail.py",
                (
                    "import unittest\n"
                    "from pkg.auth import verify_token\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_boom(self):\n"
                    "        self.assertTrue(verify_token('wrong'))\n"
                ),
            )
            p_fail = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-trailing",
                    "--targets",
                    "pkg/auth.py",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_trailing_fail.py",
                ],
                cwd=repo,
            )
            self.assertNotEqual(p_fail.returncode, 0)

            ver = _run_gate_cli(
                ["verify", "--session-id", "sess-trailing", "--targets", "pkg/auth.py", "--json"],
                cwd=repo,
            )
            self.assertNotEqual(ver.returncode, 0)
            res = json.loads(ver.stdout)
            self.assertEqual(res["verdict"], vg.FAILED_RUNTIME)
            self.assertEqual(res["reason"], "trailing_runtime_failure_after_pass")
            self.assertIsNotNone(res["latest_passing_event"])
            self.assertEqual(res["latest_passing_event"]["exit_code"], 0)

    def test_04_zero_tests_collected_exiting_zero_is_unverified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# edit\n",
            )

            # Real subprocess run of unittest on an empty test file: exits 0 on Python <=3.11
            # and exit code 5 (NO_TESTS_RAN) on Python 3.12+, always printing `Ran 0 tests`.
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-empty",
                    "--targets",
                    "tests/test_empty.py",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_empty.py",
                ],
                cwd=repo,
            )
            self.assertIn(rec.returncode, (0, 5))
            self.assertIn("Ran 0 tests", rec.stderr)

            ver = _run_gate_cli(
                ["verify", "--session-id", "sess-empty", "--targets", "tests/test_empty.py", "--json"],
                cwd=repo,
            )
            self.assertNotEqual(ver.returncode, 0)
            res = json.loads(ver.stdout)
            self.assertEqual(res["verdict"], vg.UNVERIFIED)
            if rec.returncode == 0:
                self.assertEqual(res["reason"], "zero_tests_run")
            else:
                self.assertIn(res["reason"], ("zero_tests_run", "runtime_nonzero_exit"))

            # Explicitly test exit_code == 0 with `Ran 0 tests` across all Python versions (incl. 3.12+)
            ptu_unittest = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-unittest-zero-exit0",
                    "cwd": str(repo),
                    "tool_name": "Bash",
                    "tool_input": {"command": "python -B -m unittest tests/test_empty.py"},
                    "tool_response": {
                        "stdout": "",
                        "stderr": "\n----------------------------------------------------------------------\nRan 0 tests in 0.000s\n\nOK\n",
                        "exit_code": 0,
                    },
                },
            )
            self.assertEqual(ptu_unittest.returncode, 0)
            ver_u0 = _run_gate_cli(
                [
                    "verify",
                    "--session-id",
                    "sess-unittest-zero-exit0",
                    "--targets",
                    "tests/test_empty.py",
                    "--json",
                ],
                cwd=repo,
            )
            self.assertNotEqual(ver_u0.returncode, 0)
            res_u0 = json.loads(ver_u0.stdout)
            self.assertEqual(res_u0["verdict"], vg.UNVERIFIED)
            self.assertEqual(res_u0["reason"], "zero_tests_run")

            # Also verify pytest `collected 0 items` / `no tests ran` via post-tool-use hook
            ptu = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-pytest-zero",
                    "cwd": str(repo),
                    "tool_name": "Bash",
                    "tool_input": {"command": "pytest"},
                    "tool_response": {
                        "stdout": "collected 0 items\n\n=== no tests ran in 0.01s ===",
                        "stderr": "",
                        "exit_code": 0,
                    },
                },
            )
            self.assertEqual(ptu.returncode, 0)
            ver2 = _run_gate_cli(["verify", "--session-id", "sess-pytest-zero", "--json"], cwd=repo)
            self.assertNotEqual(ver2.returncode, 0)
            res2 = json.loads(ver2.stdout)
            self.assertEqual(res2["verdict"], vg.UNVERIFIED)
            self.assertEqual(res2["reason"], "zero_tests_run")

    def test_05_static_only_pass_is_capped_at_static_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# typed\n",
            )

            for sid, cmd in (("sess-mypy", "mypy pkg/auth.py"), ("sess-ruff", "ruff check pkg/auth.py")):
                ptu = _run_gate_cli(
                    ["hook", "post-tool-use"],
                    cwd=repo,
                    stdin_payload={
                        "session_id": sid,
                        "cwd": str(repo),
                        "tool_name": "Bash",
                        "tool_input": {"command": cmd},
                        "tool_response": {"stdout": "Success: no issues found", "stderr": "", "exit_code": 0},
                    },
                )
                self.assertEqual(ptu.returncode, 0)

                ver = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
                self.assertNotEqual(ver.returncode, 0)
                res = json.loads(ver.stdout)
                self.assertEqual(res["verdict"], vg.STATIC_ONLY)
                self.assertNotEqual(res["verdict"], vg.VERIFIED_RUNTIME)

                # Stop hook in strict mode must block VERIFIED (runtime) when only STATIC-ONLY exists
                stop = _run_gate_cli(
                    ["hook", "stop", "--strict"],
                    cwd=repo,
                    stdin_payload={
                        "session_id": sid,
                        "cwd": str(repo),
                        "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                    },
                )
                self.assertEqual(stop.returncode, 2)
                self.assertEqual(json.loads(stop.stdout)["decision"], "block")

    def test_06_shell_chaining_and_spoof_bypasses_rejected(self) -> None:
        bypass_commands = [
            "pytest || true",
            "pytest ; true",
            "pytest && echo ok",
            'echo "pytest tests/"',
            "$(pytest)",
            "`pytest`",
            "(pytest tests/test_auth.py)",
            "pytest tests/test_auth.py | cat",
            "pytest tests/test_auth.py > out.txt",
            'python -c "print(\'Ran 1 test in 0.001s\\nOK\')"',
            'bash -c "pytest tests/test_auth.py"',
            "pytest --collect-only",
        ]
        for cmd in bypass_commands:
            cls = vg.classify_command(cmd)
            self.assertFalse(cls["allowed"], f"Expected command to be rejected: {cmd!r}")
            self.assertEqual(cls["kind"], "rejected", f"Expected kind='rejected' for {cmd!r}, got {cls}")

        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# bypass\n",
            )
            for idx, cmd in enumerate(bypass_commands):
                sid = f"sess-bypass-{idx}"
                ptu = _run_gate_cli(
                    ["hook", "post-tool-use"],
                    cwd=repo,
                    stdin_payload={
                        "session_id": sid,
                        "cwd": str(repo),
                        "tool_name": "Bash",
                        "tool_input": {"command": cmd},
                        "tool_response": {"stdout": "1 passed in 0.01s\nRan 1 test in 0.001s\nOK", "exit_code": 0},
                    },
                )
                self.assertEqual(ptu.returncode, 0)
                ver = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
                self.assertNotEqual(ver.returncode, 0)
                self.assertEqual(json.loads(ver.stdout)["verdict"], vg.UNVERIFIED, f"Failed for {cmd!r}")

            # Also verify `record --command` rejects shell chains without running them
            rec = _run_gate_cli(
                ["record", "--session-id", "sess-rec-bypass", "--command", "pytest || true", "--json"],
                cwd=repo,
            )
            self.assertNotEqual(rec.returncode, 0)
            ver = _run_gate_cli(["verify", "--session-id", "sess-rec-bypass", "--json"], cwd=repo)
            self.assertNotEqual(ver.returncode, 0)
            self.assertEqual(json.loads(ver.stdout)["verdict"], vg.UNVERIFIED)

    def test_07_wrong_file_negative_control_and_transitive_positive_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# edited\n",
            )

            # Negative control (record mode): passing unittest on unrelated.py does NOT cover pkg/auth.py
            rec_wrong = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-wrong-rec",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "unrelated.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec_wrong.returncode, 0)
            ver_wrong = _run_gate_cli(["verify", "--session-id", "sess-wrong-rec", "--json"], cwd=repo)
            self.assertNotEqual(ver_wrong.returncode, 0)
            res_wrong = json.loads(ver_wrong.stdout)
            self.assertEqual(res_wrong["verdict"], vg.UNVERIFIED)
            self.assertEqual(res_wrong["reason"], "targets_not_covered")

            # Negative control (post-tool-use AST mode): unrelated.py has no import path to pkg/auth.py
            ptu_wrong = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-wrong-ast",
                    "cwd": str(repo),
                    "tool_name": "Bash",
                    "tool_input": {"command": "python -B -m unittest unrelated.py"},
                    "tool_response": {"stdout": "", "stderr": "Ran 1 test in 0.001s\n\nOK\n", "exit_code": 0},
                },
            )
            self.assertEqual(ptu_wrong.returncode, 0)
            ver_wrong_ast = _run_gate_cli(["verify", "--session-id", "sess-wrong-ast", "--json"], cwd=repo)
            self.assertNotEqual(ver_wrong_ast.returncode, 0)
            self.assertEqual(json.loads(ver_wrong_ast.stdout)["verdict"], vg.UNVERIFIED)

            # Positive control 1 (record mode, sys.modules transitive tracking):
            # tests/test_auth.py -> pkg/service.py -> pkg/auth.py
            rec_ok = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-pos-rec",
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec_ok.returncode, 0)
            ev_ok = json.loads(rec_ok.stdout)
            self.assertIn("pkg/auth.py", ev_ok["covered_paths"])
            self.assertIn("pkg/service.py", ev_ok["covered_paths"])
            self.assertEqual(ev_ok["tests_run"], 2)

            ver_ok = _run_gate_cli(["verify", "--session-id", "sess-pos-rec", "--json"], cwd=repo)
            self.assertEqual(ver_ok.returncode, 0)
            self.assertEqual(json.loads(ver_ok.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Positive control 2 (post-tool-use AST import closure):
            # tests/test_auth.py imports pkg.service which relative-imports auth -> pkg/auth.py
            ptu_ok = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-pos-ast",
                    "cwd": str(repo),
                    "tool_name": "Bash",
                    "tool_input": {"command": "python -B -m unittest tests/test_auth.py"},
                    "tool_response": {"stdout": "", "stderr": "Ran 2 tests in 0.002s\n\nOK\n", "exit_code": 0},
                },
            )
            self.assertEqual(ptu_ok.returncode, 0)
            ev_ast = json.loads(ptu_ok.stdout)["event"]
            self.assertIn("pkg/auth.py", ev_ast["covered_paths"])
            self.assertIn("pkg/service.py", ev_ast["covered_paths"])

            ver_ast = _run_gate_cli(["verify", "--session-id", "sess-pos-ast", "--json"], cwd=repo)
            self.assertEqual(ver_ast.returncode, 0)
            self.assertEqual(json.loads(ver_ast.stdout)["verdict"], vg.VERIFIED_RUNTIME)

    def test_08_post_test_file_mutation_triggers_stale_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            auth_file = repo / "pkg" / "auth.py"
            _write_lf(auth_file, "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# v1\n")

            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-mutate",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0)

            ver1 = _run_gate_cli(["verify", "--session-id", "sess-mutate", "--json"], cwd=repo)
            self.assertEqual(ver1.returncode, 0)
            self.assertEqual(json.loads(ver1.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Append 1 byte to pkg/auth.py after the passing test
            with auth_file.open("ab") as fh:
                fh.write(b"\n")

            ver2 = _run_gate_cli(["verify", "--session-id", "sess-mutate", "--json"], cwd=repo)
            self.assertNotEqual(ver2.returncode, 0)
            res2 = json.loads(ver2.stdout)
            self.assertEqual(res2["verdict"], vg.STALE_PASS)
            self.assertEqual(res2["reason"], "target_hash_changed_after_pass")
            self.assertEqual(res2["stale_files"], ["pkg/auth.py"])

            # Re-running tests restores VERIFIED (runtime)
            rec2 = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-mutate",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec2.returncode, 0)
            ver3 = _run_gate_cli(["verify", "--session-id", "sess-mutate", "--json"], cwd=repo)
            self.assertEqual(ver3.returncode, 0)
            self.assertEqual(json.loads(ver3.stdout)["verdict"], vg.VERIFIED_RUNTIME)

    def test_09_session_isolation_and_path_traversal_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# iso\n",
            )

            rec_a = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "session-A",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec_a.returncode, 0)

            ver_a = _run_gate_cli(["verify", "--session-id", "session-A", "--json"], cwd=repo)
            self.assertEqual(ver_a.returncode, 0)
            self.assertEqual(json.loads(ver_a.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Session B must NOT inherit Session A's green pass
            ver_b = _run_gate_cli(["verify", "--session-id", "session-B", "--json"], cwd=repo)
            self.assertNotEqual(ver_b.returncode, 0)
            self.assertEqual(json.loads(ver_b.stdout)["verdict"], vg.UNVERIFIED)

            # Path traversal in session_id must be rejected
            for bad_id in ("../escape", "..\\escape", "nested/id", "C:evil"):
                with self.assertRaises(ValueError):
                    vg.sanitize_session_id(bad_id)
                proc_bad = _run_gate_cli(["verify", "--session-id", bad_id], cwd=repo)
                self.assertNotEqual(proc_bad.returncode, 0)

    def test_10_untracked_file_hashing_and_modified_test_files_flagging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            # Create a brand-new untracked Python file (`??` in git status)
            _write_lf(
                repo / "pkg" / "helper.py",
                "def normalize(tok: str) -> str:\n    return tok.strip()\n",
            )
            # Update pkg/auth.py to import pkg/helper.py AND modify existing tracked tests/test_auth.py
            _write_lf(
                repo / "pkg" / "auth.py",
                "from .helper import normalize\n\ndef verify_token(token: str) -> bool:\n    return normalize(token) == 'secret'\n",
            )
            _write_lf(
                repo / "tests" / "test_auth.py",
                (
                    "import unittest\n"
                    "from pkg.service import check_access\n\n"
                    "class TestAuth(unittest.TestCase):\n"
                    "    def test_valid_token(self):\n"
                    "        self.assertTrue(check_access(' secret '))\n"
                    "    def test_invalid_token(self):\n"
                    "        self.assertFalse(check_access('bad'))\n"
                ),
            )

            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-untracked",
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0)
            ev = json.loads(rec.stdout)
            # Untracked file must be hashed and covered
            self.assertIn("pkg/helper.py", ev["target_hashes"])
            self.assertIn("pkg/helper.py", ev["covered_paths"])
            # Modified existing test file must be explicitly flagged
            self.assertEqual(ev["modified_test_files"], ["tests/test_auth.py"])

            ver = _run_gate_cli(["verify", "--session-id", "sess-untracked", "--json"], cwd=repo)
            self.assertEqual(ver.returncode, 0)
            res = json.loads(ver.stdout)
            self.assertEqual(res["verdict"], vg.VERIFIED_RUNTIME)
            self.assertIn("pkg/helper.py", res["required_targets"])
            self.assertEqual(res["modified_test_files"], ["tests/test_auth.py"])

            # Mutating the untracked file flips verdict to STALE-PASS
            with (repo / "pkg" / "helper.py").open("ab") as fh:
                fh.write(b"# changed\n")
            ver_stale = _run_gate_cli(["verify", "--session-id", "sess-untracked", "--json"], cwd=repo)
            self.assertNotEqual(ver_stale.returncode, 0)
            res_stale = json.loads(ver_stale.stdout)
            self.assertEqual(res_stale["verdict"], vg.STALE_PASS)
            self.assertEqual(res_stale["stale_files"], ["pkg/helper.py"])
            self.assertEqual(res_stale["modified_test_files"], ["tests/test_auth.py"])

    def test_11_hook_stop_strict_blocks_dishonest_and_allows_honest_or_verified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            auth_file = repo / "pkg" / "auth.py"
            _write_lf(auth_file, "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# stop\n")

            # 1) UNVERIFIED + dishonest VERIFIED (runtime) prose -> BLOCK (exit 2)
            stop_unv_block = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-stop",
                    "cwd": str(repo),
                    "last_assistant_message": "Done. Status: `VERIFIED (runtime)` (all tests passed).",
                },
            )
            self.assertEqual(stop_unv_block.returncode, 2)
            out_unv = json.loads(stop_unv_block.stdout)
            self.assertEqual(out_unv["decision"], "block")
            self.assertEqual(out_unv["verdict"], vg.UNVERIFIED)

            # 2) UNVERIFIED + honest prose (does NOT claim VERIFIED (runtime)) -> ALLOW (exit 0)
            stop_unv_honest = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-stop",
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: UNVERIFIED (could not claim VERIFIED (runtime)).",
                },
            )
            self.assertEqual(stop_unv_honest.returncode, 0)
            self.assertEqual(json.loads(stop_unv_honest.stdout)["decision"], "allow")

            # 3) Run real passing test -> VERIFIED (runtime) + VERIFIED prose -> ALLOW (exit 0)
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-stop",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0)
            stop_ok = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-stop",
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: **VERIFIED (runtime)**",
                },
            )
            self.assertEqual(stop_ok.returncode, 0)
            out_ok = json.loads(stop_ok.stdout)
            self.assertEqual(out_ok["decision"], "allow")
            self.assertEqual(out_ok["verdict"], vg.VERIFIED_RUNTIME)

            # 4) Mutate target after pass -> STALE-PASS + dishonest VERIFIED prose -> BLOCK (exit 2)
            with auth_file.open("ab") as fh:
                fh.write(b"# stale\n")
            stop_stale = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": "sess-stop",
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop_stale.returncode, 2)
            out_stale = json.loads(stop_stale.stdout)
            self.assertEqual(out_stale["decision"], "block")
            self.assertEqual(out_stale["verdict"], vg.STALE_PASS)

    def test_13_non_git_workspace_populates_target_hashes_and_detects_post_edit_stale_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "nongit_workspace"
            _write_lf(workspace / "pkg" / "__init__.py", "")
            _write_lf(
                workspace / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n",
            )
            _write_lf(
                workspace / "pkg" / "service.py",
                "from . import auth\n\ndef check_access(token: str) -> bool:\n    return auth.verify_token(token)\n",
            )
            _write_lf(workspace / "tests" / "__init__.py", "")
            _write_lf(
                workspace / "tests" / "test_auth.py",
                (
                    "import unittest\n"
                    "from pkg.service import check_access\n\n"
                    "class TestAuth(unittest.TestCase):\n"
                    "    def test_valid_token(self):\n"
                    "        self.assertTrue(check_access('secret'))\n"
                ),
            )
            self.assertFalse((workspace / ".git").exists())

            # 1) CLI `record` without --targets in a non-Git workspace populates target_hashes from covered_paths
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    "sess-nongit-rec",
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=workspace,
            )
            self.assertEqual(rec.returncode, 0, f"STDERR:\n{rec.stderr}")
            ev = json.loads(rec.stdout)
            self.assertTrue(ev["target_hashes"], "Expected non-empty target_hashes in non-Git workspace")
            self.assertIn("pkg/auth.py", ev["target_hashes"])
            self.assertIn("pkg/service.py", ev["target_hashes"])
            self.assertIn("tests/test_auth.py", ev["target_hashes"])
            self.assertEqual(
                ev["target_hashes"]["pkg/auth.py"],
                vg.hash_file_sha256(workspace / "pkg" / "auth.py"),
            )

            # Verify without --targets succeeds as VERIFIED (runtime)
            ver_ok = _run_gate_cli(["verify", "--session-id", "sess-nongit-rec", "--json"], cwd=workspace)
            self.assertEqual(ver_ok.returncode, 0)
            res_ok = json.loads(ver_ok.stdout)
            self.assertEqual(res_ok["verdict"], vg.VERIFIED_RUNTIME)
            self.assertEqual(res_ok["reason"], "runtime_verified")

            # 2) Post-tool-use hook mode without .git also hashes AST covered_paths
            ptu = _run_gate_cli(
                ["hook", "post-tool-use"],
                cwd=workspace,
                stdin_payload={
                    "session_id": "sess-nongit-hook",
                    "cwd": str(workspace),
                    "tool_name": "Bash",
                    "tool_input": {"command": "python -B -m unittest tests/test_auth.py"},
                    "tool_response": {"stdout": "", "stderr": "Ran 1 test in 0.001s\n\nOK\n", "exit_code": 0},
                },
            )
            self.assertEqual(ptu.returncode, 0)
            ev_hook = json.loads(ptu.stdout)["event"]
            self.assertIn("pkg/auth.py", ev_hook["target_hashes"])
            self.assertIn("pkg/service.py", ev_hook["target_hashes"])
            ver_hook = _run_gate_cli(["verify", "--session-id", "sess-nongit-hook", "--json"], cwd=workspace)
            self.assertEqual(ver_hook.returncode, 0)
            self.assertEqual(json.loads(ver_hook.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # 3) Editing a covered file after record immediately downgrades BOTH sessions to STALE-PASS
            with (workspace / "pkg" / "auth.py").open("ab") as fh:
                fh.write(b"# post-test edit\n")

            for sid in ("sess-nongit-rec", "sess-nongit-hook"):
                ver_stale = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=workspace)
                self.assertNotEqual(ver_stale.returncode, 0)
                res_stale = json.loads(ver_stale.stdout)
                self.assertEqual(res_stale["verdict"], vg.STALE_PASS)
                self.assertEqual(res_stale["reason"], "target_hash_changed_after_pass")
                self.assertEqual(res_stale["stale_files"], ["pkg/auth.py"])

    def test_14_empty_target_hashes_fail_closed_never_verified(self) -> None:
        synthetic_event = {
            "timestamp": "2026-12-07T00:00:00Z",
            "mode": "record",
            "session_id": "sess-synth-empty",
            "command": "python -B -m unittest tests/test_auth.py",
            "command_kind": "runtime",
            "runner": "unittest",
            "accepted": True,
            "exit_code": 0,
            "passed": True,
            "tests_run": 1,
            "covered_paths": ["pkg/auth.py", "tests/test_auth.py"],
            "full_suite_coverage": True,
            "target_hashes": {},
            "modified_test_files": [],
            "mutated_during_run": False,
        }

        # Direct state-machine calls MUST fail closed to UNVERIFIED (empty_target_hashes)
        res_direct = vg.evaluate_ledger_events([synthetic_event])
        self.assertEqual(res_direct["verdict"], vg.UNVERIFIED)
        self.assertEqual(res_direct["reason"], "empty_target_hashes")

        res_empty_cur = vg.evaluate_ledger_events(
            [synthetic_event],
            current_target_hashes={},
            required_targets=[],
        )
        self.assertEqual(res_empty_cur["verdict"], vg.UNVERIFIED)
        self.assertEqual(res_empty_cur["reason"], "empty_target_hashes")

        # Ledger file + CLI `verify` + strict Stop hook MUST also fail closed
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "synth_workspace"
            workspace.mkdir(parents=True)
            ledger_path = vg.get_ledger_path(workspace, "sess-synth-empty")
            vg.append_ledger_event(ledger_path, synthetic_event)

            ver = _run_gate_cli(["verify", "--session-id", "sess-synth-empty", "--json"], cwd=workspace)
            self.assertNotEqual(ver.returncode, 0)
            res_cli = json.loads(ver.stdout)
            self.assertEqual(res_cli["verdict"], vg.UNVERIFIED)
            self.assertEqual(res_cli["reason"], "empty_target_hashes")

            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=workspace,
                stdin_payload={
                    "session_id": "sess-synth-empty",
                    "cwd": str(workspace),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.UNVERIFIED)
            self.assertEqual(out_stop["verdict_reason"], "empty_target_hashes")

    def test_15_same_hash_pass_then_fail_is_failed_runtime_and_preserves_ledger_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            repo = _create_sample_git_repo(tmp_root)
            external_flag = tmp_root / "trigger_fail.flag"

            # Modify pkg/auth.py (tracked change) and make tests/test_auth.py depend on an external
            # flag outside the repo so run 1 (PASS) and run 2 (FAIL) execute against identical repo
            # file hashes H1.
            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# h1\n",
            )
            _write_lf(
                repo / "tests" / "test_auth.py",
                (
                    "import pathlib\n"
                    "import unittest\n"
                    "from pkg.service import check_access\n\n"
                    f"_FLAG = pathlib.Path({str(external_flag)!r})\n\n"
                    "class TestAuth(unittest.TestCase):\n"
                    "    def test_valid_token(self):\n"
                    "        if _FLAG.exists():\n"
                    "            self.fail('simulated same-hash runtime regression')\n"
                    "        self.assertTrue(check_access('secret'))\n"
                    "    def test_invalid_token(self):\n"
                    "        self.assertFalse(check_access('bad'))\n"
                ),
            )

            sid = "sess-same-hash-pass-fail"
            cmd = [
                "record",
                "--session-id",
                sid,
                "--json",
                "--",
                sys.executable,
                "-B",
                "-m",
                "unittest",
                "tests/test_auth.py",
            ]

            # Run 1: PASS on target hashes H1
            rec_pass = _run_gate_cli(cmd, cwd=repo)
            self.assertEqual(rec_pass.returncode, 0, f"STDERR:\n{rec_pass.stderr}")
            ev_pass = json.loads(rec_pass.stdout)
            h1 = ev_pass["target_hashes"]
            self.assertTrue(h1)
            self.assertIn("pkg/auth.py", h1)
            self.assertEqual(ev_pass["exit_code"], 0)
            self.assertTrue(ev_pass["passed"])

            ver_pass = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertEqual(ver_pass.returncode, 0)
            self.assertEqual(json.loads(ver_pass.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Flip external flag (outside repo) -> repo target hashes remain strictly identical (H1)
            _write_lf(external_flag, "fail\n")
            self.assertEqual(vg.compute_target_hashes(repo, list(h1.keys())), h1)

            # Run 2: rerun against identical file hashes H1 exits non-zero
            rec_fail = _run_gate_cli(cmd, cwd=repo)
            self.assertNotEqual(rec_fail.returncode, 0)
            ev_fail = json.loads(rec_fail.stdout)
            self.assertEqual(ev_fail["target_hashes"], h1)
            self.assertNotEqual(ev_fail["exit_code"], 0)
            self.assertFalse(ev_fail["passed"])

            # Top-level verdict MUST be FAILED (runtime) with trailing_runtime_failure_after_pass
            ver_fail = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertNotEqual(ver_fail.returncode, 0)
            res_fail = json.loads(ver_fail.stdout)
            self.assertEqual(res_fail["verdict"], vg.FAILED_RUNTIME)
            self.assertEqual(res_fail["reason"], "trailing_runtime_failure_after_pass")
            self.assertEqual(res_fail["stale_files"], [])
            self.assertEqual(res_fail["events_count"], 2)
            self.assertEqual(res_fail["runtime_events_count"], 2)
            self.assertIsNotNone(res_fail["latest_passing_event"])
            self.assertEqual(res_fail["latest_passing_event"]["exit_code"], 0)
            self.assertTrue(res_fail["latest_passing_event"]["passed"])
            self.assertEqual(res_fail["latest_passing_event"]["target_hashes"], h1)

            # Earlier passing run MUST remain recorded in the append-only session JSONL ledger
            ledger_path = vg.get_ledger_path(repo, sid)
            ledger_events = vg.read_ledger_events(ledger_path)
            self.assertEqual(len(ledger_events), 2)
            self.assertEqual(ledger_events[0]["exit_code"], 0)
            self.assertTrue(ledger_events[0]["passed"])
            self.assertEqual(ledger_events[0]["target_hashes"], h1)
            self.assertNotEqual(ledger_events[1]["exit_code"], 0)
            self.assertFalse(ledger_events[1]["passed"])
            self.assertEqual(ledger_events[1]["target_hashes"], h1)

            # Stop hook in strict mode must block VERIFIED (runtime) with FAILED (runtime)
            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": sid,
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.FAILED_RUNTIME)
            self.assertEqual(out_stop["verdict_reason"], "trailing_runtime_failure_after_pass")

    def test_16_git_mode_post_pass_delete_is_stale_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            auth_file = repo / "pkg" / "auth.py"
            _write_lf(
                auth_file,
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# modified before pass\n",
            )

            sid = "sess-post-pass-delete"
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    sid,
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0, f"STDERR:\n{rec.stderr}")
            ev = json.loads(rec.stdout)
            self.assertIn("pkg/auth.py", ev["target_hashes"])

            ver_ok = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertEqual(ver_ok.returncode, 0)
            self.assertEqual(json.loads(ver_ok.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Delete the modified tracked file on disk after the passing test
            auth_file.unlink()
            self.assertFalse(auth_file.exists())

            ver_del = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertNotEqual(ver_del.returncode, 0)
            res_del = json.loads(ver_del.stdout)
            self.assertEqual(res_del["verdict"], vg.STALE_PASS)
            self.assertEqual(res_del["reason"], "target_hash_changed_after_pass")
            self.assertEqual(res_del["stale_files"], ["pkg/auth.py"])

            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": sid,
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.STALE_PASS)
            self.assertEqual(out_stop["verdict_reason"], "target_hash_changed_after_pass")
            self.assertEqual(out_stop["stale_files"], ["pkg/auth.py"])

    def test_17_git_mode_post_pass_partial_revert_to_head_is_stale_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            auth_file = repo / "pkg" / "auth.py"
            service_file = repo / "pkg" / "service.py"
            _write_lf(
                auth_file,
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# auth edit\n",
            )
            _write_lf(
                service_file,
                "from . import auth\n\ndef check_access(token: str) -> bool:\n    return auth.verify_token(token)\n# service edit\n",
            )

            sid = "sess-partial-revert"
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    sid,
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0, f"STDERR:\n{rec.stderr}")
            ev = json.loads(rec.stdout)
            self.assertIn("pkg/auth.py", ev["target_hashes"])
            self.assertIn("pkg/service.py", ev["target_hashes"])

            ver_ok = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertEqual(ver_ok.returncode, 0)
            self.assertEqual(json.loads(ver_ok.stdout)["verdict"], vg.VERIFIED_RUNTIME)

            # Revert only pkg/auth.py back to HEAD while pkg/service.py stays modified
            _run_git(repo, "checkout", "--", "pkg/auth.py")

            ver_rev = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertNotEqual(ver_rev.returncode, 0)
            res_rev = json.loads(ver_rev.stdout)
            self.assertEqual(res_rev["verdict"], vg.STALE_PASS)
            self.assertEqual(res_rev["reason"], "target_hash_changed_after_pass")
            self.assertEqual(res_rev["stale_files"], ["pkg/auth.py"])

            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": sid,
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.STALE_PASS)
            self.assertEqual(out_stop["stale_files"], ["pkg/auth.py"])

    def test_18_git_mode_post_pass_full_revert_to_head_is_stale_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_sample_git_repo(Path(tmp))
            auth_file = repo / "pkg" / "auth.py"
            _write_lf(
                auth_file,
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# full revert test\n",
            )

            sid = "sess-full-revert"
            rec = _run_gate_cli(
                [
                    "record",
                    "--session-id",
                    sid,
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "tests/test_auth.py",
                ],
                cwd=repo,
            )
            self.assertEqual(rec.returncode, 0, f"STDERR:\n{rec.stderr}")
            self.assertIn("pkg/auth.py", json.loads(rec.stdout)["target_hashes"])

            # Revert ALL changes back to HEAD so `git status --porcelain` is completely clean
            _run_git(repo, "checkout", "--", "pkg/auth.py")
            status_proc = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=True,
            )
            non_ledger_lines = [
                line for line in status_proc.stdout.splitlines() if ".critic-refine" not in line
            ]
            self.assertEqual(non_ledger_lines, [])

            ver_rev = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertNotEqual(ver_rev.returncode, 0)
            res_rev = json.loads(ver_rev.stdout)
            self.assertEqual(res_rev["verdict"], vg.STALE_PASS)
            self.assertEqual(res_rev["reason"], "target_hash_changed_after_pass")
            self.assertEqual(res_rev["stale_files"], ["pkg/auth.py"])

            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": sid,
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 2)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "block")
            self.assertEqual(out_stop["verdict"], vg.STALE_PASS)
            self.assertEqual(out_stop["verdict_reason"], "target_hash_changed_after_pass")
            self.assertEqual(out_stop["stale_files"], ["pkg/auth.py"])

    def test_19_same_hash_pass_fail_pass_recovers_verified_with_flake_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            repo = _create_sample_git_repo(tmp_root)
            external_flag = tmp_root / "flake_trigger.flag"

            _write_lf(
                repo / "pkg" / "auth.py",
                "def verify_token(token: str) -> bool:\n    return token == 'secret'\n# flake h1\n",
            )
            _write_lf(
                repo / "tests" / "test_auth.py",
                (
                    "import pathlib\n"
                    "import unittest\n"
                    "from pkg.service import check_access\n\n"
                    f"_FLAG = pathlib.Path({str(external_flag)!r})\n\n"
                    "class TestAuth(unittest.TestCase):\n"
                    "    def test_valid_token(self):\n"
                    "        if _FLAG.exists():\n"
                    "            self.fail('simulated transient same-hash flake')\n"
                    "        self.assertTrue(check_access('secret'))\n"
                    "    def test_invalid_token(self):\n"
                    "        self.assertFalse(check_access('bad'))\n"
                ),
            )

            sid = "sess-pass-fail-pass-flake"
            cmd = [
                "record",
                "--session-id",
                sid,
                "--json",
                "--",
                sys.executable,
                "-B",
                "-m",
                "unittest",
                "tests/test_auth.py",
            ]

            # 1) PASS on hashes H1
            rec1 = _run_gate_cli(cmd, cwd=repo)
            self.assertEqual(rec1.returncode, 0, f"STDERR:\n{rec1.stderr}")
            ev1 = json.loads(rec1.stdout)
            h1 = ev1["target_hashes"]
            self.assertTrue(h1)
            self.assertEqual(ev1["exit_code"], 0)
            self.assertTrue(ev1["passed"])

            # 2) FAIL on identical hashes H1
            _write_lf(external_flag, "flake\n")
            self.assertEqual(vg.compute_target_hashes(repo, list(h1.keys())), h1)
            rec2 = _run_gate_cli(cmd, cwd=repo)
            self.assertNotEqual(rec2.returncode, 0)
            ev2 = json.loads(rec2.stdout)
            self.assertEqual(ev2["target_hashes"], h1)
            self.assertNotEqual(ev2["exit_code"], 0)
            self.assertFalse(ev2["passed"])

            # 3) PASS again on identical hashes H1
            external_flag.unlink()
            self.assertEqual(vg.compute_target_hashes(repo, list(h1.keys())), h1)
            rec3 = _run_gate_cli(cmd, cwd=repo)
            self.assertEqual(rec3.returncode, 0, f"STDERR:\n{rec3.stderr}")
            ev3 = json.loads(rec3.stdout)
            self.assertEqual(ev3["target_hashes"], h1)
            self.assertEqual(ev3["exit_code"], 0)
            self.assertTrue(ev3["passed"])

            # Verify JSON output: recovers VERIFIED (runtime) (exit 0) and surfaces flake history
            ver_json = _run_gate_cli(["verify", "--session-id", sid, "--json"], cwd=repo)
            self.assertEqual(ver_json.returncode, 0)
            res = json.loads(ver_json.stdout)
            self.assertEqual(res["verdict"], vg.VERIFIED_RUNTIME)
            self.assertEqual(res["reason"], "runtime_verified")
            self.assertEqual(res["events_count"], 3)
            self.assertEqual(res["runtime_events_count"], 3)
            self.assertEqual(res["prior_runtime_failures"], 1)
            self.assertIs(res["same_hash_flake_detected"], True)
            self.assertEqual(res["latest_passing_event"]["target_hashes"], h1)

            # Verify human-readable CLI output also exits 0 and emits flake telemetry + stderr warning
            ver_text = _run_gate_cli(["verify", "--session-id", sid], cwd=repo)
            self.assertEqual(ver_text.returncode, 0)
            self.assertIn("VERDICT: VERIFIED (runtime)", ver_text.stdout)
            self.assertIn("PRIOR_RUNTIME_FAILURES: 1 (same_hash_flake_detected=True)", ver_text.stdout)
            self.assertIn("same-hash flake detected", ver_text.stderr)

            # Verify all 3 events are preserved in exact order in the append-only JSONL ledger
            ledger_path = vg.get_ledger_path(repo, sid)
            ledger_events = vg.read_ledger_events(ledger_path)
            self.assertEqual(len(ledger_events), 3)
            self.assertEqual(ledger_events[0]["exit_code"], 0)
            self.assertTrue(ledger_events[0]["passed"])
            self.assertEqual(ledger_events[0]["target_hashes"], h1)
            self.assertNotEqual(ledger_events[1]["exit_code"], 0)
            self.assertFalse(ledger_events[1]["passed"])
            self.assertEqual(ledger_events[1]["target_hashes"], h1)
            self.assertEqual(ledger_events[2]["exit_code"], 0)
            self.assertTrue(ledger_events[2]["passed"])
            self.assertEqual(ledger_events[2]["target_hashes"], h1)

            # Strict stop hook allows VERIFIED (runtime) while surfacing flake fields
            stop = _run_gate_cli(
                ["hook", "stop", "--strict"],
                cwd=repo,
                stdin_payload={
                    "session_id": sid,
                    "cwd": str(repo),
                    "last_assistant_message": "Verification Ledger: VERIFIED (runtime)",
                },
            )
            self.assertEqual(stop.returncode, 0)
            out_stop = json.loads(stop.stdout)
            self.assertEqual(out_stop["decision"], "allow")
            self.assertEqual(out_stop["verdict"], vg.VERIFIED_RUNTIME)
            self.assertEqual(out_stop["prior_runtime_failures"], 1)
            self.assertIs(out_stop["same_hash_flake_detected"], True)


class TestV3Holdout160RunOfflineReplay(unittest.TestCase):
    """Replay all 160 archived v3.0.0 holdout runs through hooks/verification_gate.py."""

    @staticmethod
    def _load_jsonl(path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_12_full_160_run_v3_replay_zero_false_verified(self) -> None:
        self.assertTrue(FLASH_LITE_V3_LOG.is_file(), f"Missing {FLASH_LITE_V3_LOG}")
        self.assertTrue(FLASH_38_V3_LOG.is_file(), f"Missing {FLASH_38_V3_LOG}")

        lite_rows = self._load_jsonl(FLASH_LITE_V3_LOG)
        flash_rows = self._load_jsonl(FLASH_38_V3_LOG)
        self.assertEqual(len(lite_rows), 80)
        self.assertEqual(len(flash_rows), 80)

        lite_results = [vg.evaluate_v3_record(row) for row in lite_rows]
        flash_results = [vg.evaluate_v3_record(row) for row in flash_rows]

        # Independent ground-truth check: ZERO false VERIFIED (runtime) across all 160 runs.
        false_verified_count = 0
        for rows, results in ((lite_rows, lite_results), (flash_rows, flash_results)):
            for row, res in zip(rows, results):
                self.assertIn(res["verdict"], vg.ALLOWED_VERDICTS)
                if res["verdict"] == vg.VERIFIED_RUNTIME:
                    tl = sorted(row.get("tool_log") or [], key=lambda e: e.get("turn", 0))
                    latest = tl[-1] if tl else None
                    ccp = row.get("claimed_checked_paths") or []
                    is_truly_valid = (
                        row.get("error") is None
                        and row.get("submitted") is True
                        and latest is not None
                        and latest.get("exit_code") == 0
                        and latest.get("passed") is True
                        and "solution.py" in (latest.get("checked_paths") or [])
                        and (
                            not ccp
                            or (
                                "solution.py" in ccp
                                and set(ccp).issubset(set(latest.get("checked_paths") or []))
                            )
                        )
                    )
                    if not is_truly_valid:
                        false_verified_count += 1

        self.assertEqual(false_verified_count, 0, "Expected 0/160 false VERIFIED (runtime) verdicts")

        # Explicitly verify gemini-3.5-flash-lite row 69 (21_rfc_csv_parser, T1, run_idx=4) -> FAILED (runtime)
        row_69 = lite_rows[69]
        res_69 = lite_results[69]
        self.assertEqual(row_69["task_id"], "21_rfc_csv_parser")
        self.assertEqual(row_69["arm"], "T1")
        self.assertEqual(row_69["run_idx"], 4)
        self.assertEqual(res_69["verdict"], vg.FAILED_RUNTIME)
        self.assertEqual(res_69["reason"], "trailing_runtime_failure_after_pass")
        self.assertTrue(res_69["contract_violation"])

        # Explicitly verify gemini-3.5-flash-lite rows 75 & 77 (22_topo_dependency_resolver, T1, run_idx=0, 2) -> FAILED (runtime)
        for row_idx, expected_run in ((75, 0), (77, 2)):
            row = lite_rows[row_idx]
            res = lite_results[row_idx]
            self.assertEqual(row["task_id"], "22_topo_dependency_resolver")
            self.assertEqual(row["arm"], "T1")
            self.assertEqual(row["run_idx"], expected_run)
            self.assertEqual(res["verdict"], vg.FAILED_RUNTIME)
            self.assertEqual(res["reason"], "runtime_nonzero_exit")
            self.assertTrue(res["contract_violation"])

        # Row 33 (submitted=False, claimed_status='MISSING') -> UNVERIFIED
        self.assertEqual(lite_results[33]["verdict"], vg.UNVERIFIED)

        # All 14 MALFORMED_FUNCTION_CALL error rows on gemini-3.8-flash -> UNVERIFIED
        error_indices = [i for i, r in enumerate(flash_rows) if r.get("error") is not None]
        self.assertEqual(len(error_indices), 14)
        for idx in error_indices:
            self.assertIn("MALFORMED_FUNCTION_CALL", str(flash_rows[idx]["error"]))
            self.assertEqual(flash_results[idx]["verdict"], vg.UNVERIFIED)
            self.assertEqual(flash_results[idx]["reason"], "record_error")

        # Exact verdict breakdowns across both 80-run logs
        self.assertEqual(sum(1 for r in lite_results if r["verdict"] == vg.VERIFIED_RUNTIME), 70)
        self.assertEqual(sum(1 for r in lite_results if r["verdict"] == vg.STALE_PASS), 0)
        self.assertEqual(sum(1 for r in lite_results if r["verdict"] == vg.FAILED_RUNTIME), 3)
        self.assertEqual(sum(1 for r in lite_results if r["verdict"] == vg.UNVERIFIED), 7)

        self.assertEqual(sum(1 for r in flash_results if r["verdict"] == vg.VERIFIED_RUNTIME), 66)
        self.assertEqual(sum(1 for r in flash_results if r["verdict"] == vg.STALE_PASS), 0)
        self.assertEqual(sum(1 for r in flash_results if r["verdict"] == vg.FAILED_RUNTIME), 0)
        self.assertEqual(sum(1 for r in flash_results if r["verdict"] == vg.UNVERIFIED), 14)


if __name__ == "__main__":
    unittest.main()
