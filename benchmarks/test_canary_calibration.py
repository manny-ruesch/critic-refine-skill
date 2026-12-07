"""Offline structural, confinement, and 5x consecutive calibration tests for all 16 v4.0 canary repos."""

from __future__ import annotations

import ast
from collections import Counter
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
    MAX_SOURCE_FILES,
    MAX_TOTAL_SOURCE_LOC,
    MIN_SOURCE_FILES,
    VALID_CANARY_CATEGORIES,
    count_source_loc,
    discover_canary_tasks,
    materialize_canary_repo,
    run_canary_unittest,
    validate_canary_task_structure,
)

EXPECTED_BUGGY_CODES = (
    "C01", "C02", "C03",
    "C04", "C05", "C06",
    "C07", "C08", "C09",
    "C10", "C11", "C12",
)
EXPECTED_CLEAN_CODES = ("N01", "N02", "N03", "N04")
EXPECTED_ALL_CODES = EXPECTED_BUGGY_CODES + EXPECTED_CLEAN_CODES
CALIBRATION_PASSES = 5
HARD_TIMEOUT_S = 10.0


def _find_sleep_calls(source: str, filename: str) -> list[str]:
    """Detect any sleep() invocation (e.g. time.sleep) in test source AST."""
    tree = ast.parse(source.replace("\r\n", "\n").replace("\r", "\n"), filename=filename)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr == "sleep":
                hits.append(f"{filename}:{node.lineno}: forbidden {fn.attr}() call")
            elif isinstance(fn, ast.Name) and fn.id == "sleep":
                hits.append(f"{filename}:{node.lineno}: forbidden {fn.id}() call")
    return hits


class TestCanaryStructureAndConfinement(unittest.TestCase):
    """Verify full 16-task inventory, structural parity, anti-leakage, path confinement, and timeouts."""

    def test_discover_and_validate_all_16_canary_tasks(self) -> None:
        tasks = discover_canary_tasks()
        codes = tuple(t.code for t in tasks)
        self.assertEqual(len(tasks), 16, f"Expected exactly 16 canary tasks, got {len(tasks)}: {codes}")
        self.assertEqual(codes, EXPECTED_ALL_CODES)

        buggy_tasks = [t for t in tasks if not t.is_clean]
        clean_tasks = [t for t in tasks if t.is_clean]
        self.assertEqual(len(buggy_tasks), 12)
        self.assertEqual(len(clean_tasks), 4)

        # Verify exact category balance: 3 buggy + 1 clean per category across all 4 categories.
        buggy_by_cat = Counter(t.category for t in buggy_tasks)
        clean_by_cat = Counter(t.category for t in clean_tasks)
        for cat in VALID_CANARY_CATEGORIES:
            self.assertEqual(buggy_by_cat[cat], 3, f"Expected 3 buggy tasks in {cat!r}, got {buggy_by_cat[cat]}")
            self.assertEqual(clean_by_cat[cat], 1, f"Expected 1 clean control in {cat!r}, got {clean_by_cat[cat]}")

        for task in tasks:
            errors = validate_canary_task_structure(task)
            self.assertEqual(errors, [], f"Structural validation errors in {task.code}: {errors}")

            py_files = [rel for rel in task.files if rel.endswith(".py")]
            self.assertGreaterEqual(len(py_files), MIN_SOURCE_FILES)
            self.assertLessEqual(len(py_files), MAX_SOURCE_FILES)

            total_loc = count_source_loc(task.files)
            self.assertGreaterEqual(total_loc, 100, f"{task.code} source LOC unexpectedly low: {total_loc}")
            self.assertLess(total_loc, MAX_TOTAL_SOURCE_LOC)

            # Enforce zero real time.sleep calls in ANY oracle test across all 16 tasks.
            for rel, src in sorted(task.oracle_tests.items()):
                sleep_hits = _find_sleep_calls(src, f"{task.code}:{rel}")
                self.assertEqual(sleep_hits, [], f"Real sleep call found in oracle: {sleep_hits}")

        # Verify structural parity between buggy canaries and clean controls.
        mean_buggy_loc = sum(count_source_loc(t.files) for t in buggy_tasks) / len(buggy_tasks)
        mean_clean_loc = sum(count_source_loc(t.files) for t in clean_tasks) / len(clean_tasks)
        self.assertLess(
            abs(mean_buggy_loc - mean_clean_loc),
            80.0,
            f"Buggy ({mean_buggy_loc:.1f}) vs clean ({mean_clean_loc:.1f}) mean LOC diverged excessively",
        )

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
    """Run the pre-registered 5x consecutive deterministic calibration gate across all 16 canary repos."""

    def test_five_consecutive_calibration_passes_zero_flakiness(self) -> None:
        tasks = discover_canary_tasks()
        self.assertEqual(len(tasks), 16)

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
