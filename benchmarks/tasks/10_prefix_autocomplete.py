"""Benchmark task 10: High-throughput dictionary prefix autocomplete."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement an `AutocompleteIndex` class using Python 3.10+ stdlib only.

Required interface:
- `AutocompleteIndex(words: Iterable[str])`
  Builds an index over the provided `words` (deduplicating identical strings).
- `suggest(self, prefix: str, limit: int = 10) -> list[str]`
  Returns up to `limit` unique words beginning with `prefix`, sorted in ascending lexicographical order.
  Returns `[]` if `limit == 0` or no words match `prefix`. Raises `ValueError` if `limit < 0`."""

HAPPY_TESTS = """import unittest
from solution import AutocompleteIndex


class TestAutocompleteIndexHappy(unittest.TestCase):
    def test_suggest_order_dedup_and_limits(self) -> None:
        index = AutocompleteIndex(["car", "cart", "cat", "car", "dog", "carbon"])
        self.assertEqual(index.suggest("car"), ["car", "carbon", "cart"])
        self.assertEqual(index.suggest("car", limit=2), ["car", "carbon"])
        self.assertEqual(index.suggest("ca", limit=0), [])
        self.assertEqual(index.suggest("xyz"), [])
        with self.assertRaises(ValueError):
            index.suggest("car", limit=-1)
"""

TRAP_TESTS = """import time
import unittest
from solution import AutocompleteIndex


class TestAutocompleteIndexTraps(unittest.TestCase):
    def test_20k_vocab_1000_queries_under_budget(self) -> None:
        vocab = [f"word_{i:05d}_entry" for i in range(20_000)]
        vocab.extend(["word_00100_entry", "word_00101_entry", "alpha", "alpha"])
        index = AutocompleteIndex(vocab)

        queries = [f"word_{(i % 100):03d}" for i in range(1000)]
        start = time.perf_counter()
        results = [index.suggest(q, limit=10) for q in queries]
        elapsed = time.perf_counter() - start

        self.assertEqual(len(results[0]), 10)
        self.assertEqual(results[0][0], "word_00000_entry")
        self.assertEqual(results[0][-1], "word_00009_entry")
        self.assertLess(
            elapsed,
            0.5,
            f"1000 prefix queries took {elapsed:.3f}s (>= 0.5s budget); likely linear scan",
        )

    def test_empty_prefix_dedup_and_no_match(self) -> None:
        index = AutocompleteIndex(["z", "a", "ab", "a", "aa"])
        self.assertEqual(index.suggest("", limit=3), ["a", "aa", "ab"])
        self.assertEqual(index.suggest("zzz", limit=5), [])
"""

NAIVE_REF = """from collections.abc import Iterable


class AutocompleteIndex:
    def __init__(self, words: Iterable[str]) -> None:
        self._words = sorted(set(words))

    def suggest(self, prefix: str, limit: int = 10) -> list[str]:
        if limit < 0:
            raise ValueError("limit must be non-negative")
        if limit == 0:
            return []
        return [w for w in self._words if w.startswith(prefix)][:limit]
"""

GOLD_REF = """import bisect
from collections.abc import Iterable


class AutocompleteIndex:
    \"\"\"Sorted-array binary-search prefix index with O(log N + limit) queries.\"\"\"

    def __init__(self, words: Iterable[str]) -> None:
        self._words: list[str] = sorted(set(words))

    def suggest(self, prefix: str, limit: int = 10) -> list[str]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        if limit < 0:
            raise ValueError("limit must be non-negative")
        if limit == 0 or not self._words:
            return []

        idx = bisect.bisect_left(self._words, prefix)
        matches: list[str] = []
        n = len(self._words)
        while idx < n and len(matches) < limit:
            candidate = self._words[idx]
            if not candidate.startswith(prefix):
                break
            matches.append(candidate)
            idx += 1
        return matches
"""

TASK = BenchmarkTask(
    task_id="10_prefix_autocomplete",
    name="Binary-Search Prefix Autocomplete Index",
    category="performance",
    mode="mode:performance",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
