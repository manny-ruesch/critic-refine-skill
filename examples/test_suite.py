"""Unittest discovery bridge for hyphenated example benchmark directories.

Allows `python -m unittest discover -s examples -p "test_*.py" -v` to load all
example comparison suites cleanly while remaining inert under `pytest examples`.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent


def load_tests(
    loader: unittest.TestLoader,
    standard_tests: unittest.TestSuite,
    pattern: str | None,
) -> unittest.TestSuite:
    del pattern
    suite = unittest.TestSuite()
    suite.addTests(standard_tests)

    for test_path in sorted(EXAMPLES_DIR.glob("*/test_comparison.py")):
        mod_name = f"example_suite_{test_path.parent.name.replace('-', '_')}"
        if mod_name in sys.modules:
            module = sys.modules[mod_name]
        else:
            spec = importlib.util.spec_from_file_location(mod_name, test_path)
            if spec is None or spec.loader is None:
                raise ImportError(f"Unable to load test suite: {test_path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
        suite.addTests(loader.loadTestsFromModule(module))

    return suite
