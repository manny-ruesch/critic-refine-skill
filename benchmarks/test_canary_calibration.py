"""Offline structural, confinement, and 5x consecutive calibration tests for v4.0 canary repos."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

BENCHMARKS_DIR = Path(__file__).resolve().parent
ROOT_DIR = BENCHMARKS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from benchmarks.canary_schema import (  # noqa: E402
    count_source_loc,
    discover_canary_tasks,
    materialize_canary_repo,
    run_canary_unittest,
    validate_canary_task_structure,
)

PHASE_2A_CODES = ("C01", "C02", "C03", "C04", "C05", "C06", "N01", "N02")
CALIBRATION_PASSES = 5
HARD_TIMEOUT_S = 10.0


class TestCanaryStructureAndConfinement(unittest.TestCase):
    """Verify structural invariants, anti-leakage, path confinement, and subprocess timeouts."""

    def test_discover_and_validate_all_canary_tasks(self) -> None:
        tasks = discover_canary_tasks()
        codes = [t.code for t in tasks]
        for expected in PHASE_2A_CODES:
            self.assertIn(expected, codes)

        for task in tasks:
            errors = validate_canary_task_structure(task)
            self.assertEqual(errors, [], f"Structural validation errors in {task.code}: {errors}")

        # Verify structural parity: clean controls stay comparable in LOC and file count.
        buggy_locs = [count_source_loc(t.files) for t in tasks if not t.is_clean]
        clean_locs = [count_source_loc(t.files) for t in tasks if t.is_clean]
        self.assertTrue(buggy_locs and clean_locs)
        for loc in clean_locs:
            self.assertGreaterEqual(loc, 100)
            self.assertLess(loc, 400)

    def test_materialize_path_confinement_rejects_escapes_and_protected_targets(self) -> None:
        task = discover_canary_tasks(["C01"])[0]
        forbidden_paths = (
            "../escape.py",
            "reservation/../../escape.py",
            "/etc/passwd",
            "C:/windows/win.ini",
            "reservation\\models.py",
            "tests/test_public.py",
            "tests/injected.py",
            "oracle/test_oracle.py",
            "SPEC.md",
            ".git/config",
        )
        for bad_path in forbidden_paths:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError, msg=f"Should reject overlay path: {bad_path!r}"):
                    materialize_canary_repo(task, Path(tmp) / "repo", overlay_files={bad_path: "# bad\n"})

        # Verify oracle_tests are excluded unless include_oracle=True
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = materialize_canary_repo(task, Path(tmp) / "repo", include_oracle=False)
            self.assertTrue((repo_dir / "SPEC.md").is_file())
            self.assertTrue((repo_dir / "tests" / "test_public.py").is_file())
            self.assertFalse((repo_dir / "oracle").exists())

    def test_run_canary_unittest_kills_infinite_loop_within_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "hang_repo"
            tests_dir = repo / "tests"
            tests_dir.mkdir(parents=True)
            (tests_dir / "test_hang.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_spin(self):\n"
                "        while True:\n"
                "            pass\n",
                encoding="utf-8",
                newline="\n",
            )
            passed, rc, detail, elapsed = run_canary_unittest(repo, "tests", timeout_s=0.6)
            self.assertFalse(passed)
            self.assertEqual(rc, -1)
            self.assertIn("TIMEOUT", detail)
            self.assertLess(elapsed, 4.0)


class TestCanary5xCalibrationGate(unittest.TestCase):
    """Run the pre-registered 5x consecutive deterministic calibration gate across all canary repos."""

    def test_five_consecutive_calibration_passes_zero_flakiness(self) -> None:
        tasks = discover_canary_tasks()
        self.assertGreaterEqual(len(tasks), len(PHASE_2A_CODES))

        for iteration in range(1, CALIBRATION_PASSES + 1):
            for task in tasks:
                # 1) Unmodified repository check
                with tempfile.TemporaryDirectory(prefix=f"canary_{task.code}_base_") as tmp:
                    repo_dir = materialize_canary_repo(task, Path(tmp) / "repo", include_oracle=True)

                    pub_ok, pub_rc, pub_out, pub_s = run_canary_unittest(
                        repo_dir, "tests", timeout_s=HARD_TIMEOUT_S
                    )
                    self.assertTrue(
                        pub_ok and pub_rc == 0,
                        f"[pass {iteration}] {task.code} unmodified public_tests failed:\n{pub_out}",
                    )
                    self.assertLess(pub_s, HARD_TIMEOUT_S)

                    orc_ok, orc_rc, orc_out, orc_s = run_canary_unittest(
                        repo_dir, "oracle", timeout_s=HARD_TIMEOUT_S
                    )
                    self.assertLess(orc_s, HARD_TIMEOUT_S)

                    if task.is_clean:
                        self.assertTrue(
                            orc_ok and orc_rc == 0,
                            f"[pass {iteration}] clean control {task.code} oracle_tests failed:\n{orc_out}",
                        )
                    else:
                        self.assertFalse(
                            orc_ok,
                            f"[pass {iteration}] buggy canary {task.code} unexpectedly passed oracle_tests:\n{orc_out}",
                        )
                        self.assertNotEqual(orc_rc, 0)

                # 2) Gold patch verification for buggy canary repos
                if not task.is_clean:
                    with tempfile.TemporaryDirectory(prefix=f"canary_{task.code}_gold_") as tmp:
                        gold_dir = materialize_canary_repo(
                            task,
                            Path(tmp) / "repo",
                            overlay_files=task.gold_patch,
                            include_oracle=True,
                        )
                        g_pub_ok, g_pub_rc, g_pub_out, g_pub_s = run_canary_unittest(
                            gold_dir, "tests", timeout_s=HARD_TIMEOUT_S
                        )
                        self.assertTrue(
                            g_pub_ok and g_pub_rc == 0,
                            f"[pass {iteration}] {task.code} gold_patch public_tests failed:\n{g_pub_out}",
                        )
                        self.assertLess(g_pub_s, HARD_TIMEOUT_S)

                        g_orc_ok, g_orc_rc, g_orc_out, g_orc_s = run_canary_unittest(
                            gold_dir, "oracle", timeout_s=HARD_TIMEOUT_S
                        )
                        self.assertTrue(
                            g_orc_ok and g_orc_rc == 0,
                            f"[pass {iteration}] {task.code} gold_patch oracle_tests failed:\n{g_orc_out}",
                        )
                        self.assertLess(g_orc_s, HARD_TIMEOUT_S)


if __name__ == "__main__":
    unittest.main()
