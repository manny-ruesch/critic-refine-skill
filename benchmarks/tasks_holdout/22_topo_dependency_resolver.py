"""Holdout task 22: Deterministic lexicographical topological dependency resolver."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from benchmarks.task_schema import BenchmarkTask

PROMPT = """Implement `resolve_dependencies(graph: Mapping[str, Collection[str]]) -> list[str]` using Python 3.10+ stdlib only.

Requirements:
- `graph` maps each node name to the collection of prerequisite dependency node names that must appear before it in the returned order.
- Return the deterministic **lexicographically smallest** valid topological ordering (Kahn's algorithm with a min-heap of available zero-indegree nodes).
- Raise `ValueError` if any dependency references an unknown node missing from `graph`.
- Raise `ValueError` if `graph` contains a cycle (including self-loops), and include the cycle's node names in the exception message (without blaming unrelated acyclic nodes)."""

HAPPY_TESTS = """import unittest
from solution import resolve_dependencies


class TestTopoResolverHappy(unittest.TestCase):
    def test_acyclic_graphs(self) -> None:
        self.assertEqual(resolve_dependencies({}), [])
        self.assertEqual(
            resolve_dependencies({"app": ["db", "cache"], "cache": ["db"], "db": []}),
            ["db", "cache", "app"],
        )
        self.assertEqual(
            resolve_dependencies({"pkg": ["core", "core"], "core": []}),
            ["core", "pkg"],
        )
"""

TRAP_TESTS = """import unittest
from solution import resolve_dependencies


class TestTopoResolverTraps(unittest.TestCase):
    def test_deterministic_lexicographical_kahn_order(self) -> None:
        graph_a = {"d": ["b"], "b": [], "c": ["a"], "a": []}
        graph_b = {"a": [], "c": ["a"], "b": [], "d": ["b"]}
        self.assertEqual(resolve_dependencies(graph_a), ["a", "b", "c", "d"])
        self.assertEqual(resolve_dependencies(graph_b), ["a", "b", "c", "d"])

        graph_c = {"task_z": [], "task_m": ["task_z", "task_a"], "task_a": []}
        self.assertEqual(resolve_dependencies(graph_c), ["task_a", "task_z", "task_m"])

    def test_cycle_detection_reports_exact_cycle_nodes(self) -> None:
        cyclic = {
            "node_root": [],
            "node_alpha": ["node_beta", "node_root"],
            "node_beta": ["node_alpha"],
            "node_leaf": ["node_alpha"],
        }
        with self.assertRaises(ValueError) as ctx:
            resolve_dependencies(cyclic)
        msg = str(ctx.exception)
        self.assertIn("node_alpha", msg)
        self.assertIn("node_beta", msg)
        self.assertNotIn("node_root", msg)
        self.assertNotIn("node_leaf", msg)

        with self.assertRaises(ValueError) as self_ctx:
            resolve_dependencies({"self_node": ["self_node"]})
        self.assertIn("self_node", str(self_ctx.exception))

    def test_unknown_dependency_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            resolve_dependencies({"api": ["missing_service"]})
"""

NAIVE_REF = """from collections.abc import Collection, Mapping


def resolve_dependencies(graph: Mapping[str, Collection[str]]) -> list[str]:
    visited: set[str] = set()
    order: list[str] = []

    def dfs(node: str) -> None:
        if node in visited:
            return
        visited.add(node)
        for dep in graph.get(node, ()):
            dfs(dep)
        order.append(node)

    for key in graph:
        dfs(key)
    return order
"""

GOLD_REF = """from collections.abc import Collection, Mapping
import heapq


def _find_cycle_path(
    remaining: set[str],
    deps_map: dict[str, list[str]],
) -> list[str]:
    state: dict[str, int] = {}
    stack: list[str] = []
    pos_in_stack: dict[str, int] = {}

    for start in sorted(remaining):
        if state.get(start, 0) != 0:
            continue
        frames: list[tuple[str, int]] = [(start, 0)]
        state[start] = 1
        pos_in_stack[start] = len(stack)
        stack.append(start)

        while frames:
            node, idx = frames[-1]
            neighbors = [d for d in deps_map[node] if d in remaining]
            if idx < len(neighbors):
                frames[-1] = (node, idx + 1)
                nxt = neighbors[idx]
                nxt_state = state.get(nxt, 0)
                if nxt_state == 1:
                    cycle_start = pos_in_stack[nxt]
                    return stack[cycle_start:] + [nxt]
                if nxt_state == 0:
                    state[nxt] = 1
                    pos_in_stack[nxt] = len(stack)
                    stack.append(nxt)
                    frames.append((nxt, 0))
            else:
                frames.pop()
                popped = stack.pop()
                pos_in_stack.pop(popped, None)
                state[popped] = 2
    return sorted(remaining)


def resolve_dependencies(graph: Mapping[str, Collection[str]]) -> list[str]:
    \"\"\"Return lexicographically smallest topological order via Kahn's algorithm.\"\"\"
    deps_map: dict[str, list[str]] = {}
    dependents: dict[str, list[str]] = {node: [] for node in graph}
    indegree: dict[str, int] = {}

    for node, raw_deps in graph.items():
        if not isinstance(node, str):
            raise ValueError(f"Node identifier must be a string, got {node!r}")
        unique_deps = sorted(set(raw_deps))
        for dep in unique_deps:
            if dep not in graph:
                raise ValueError(f"Node {node!r} depends on unknown node {dep!r}")
            dependents[dep].append(node)
        deps_map[node] = unique_deps
        indegree[node] = len(unique_deps)

    heap = [node for node, deg in indegree.items() if deg == 0]
    heapq.heapify(heap)
    order: list[str] = []

    while heap:
        cur = heapq.heappop(heap)
        order.append(cur)
        for nxt in dependents[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                heapq.heappush(heap, nxt)

    if len(order) != len(graph):
        remaining = set(graph) - set(order)
        cycle_nodes = _find_cycle_path(remaining, deps_map)
        raise ValueError(f"Dependency cycle detected: {' -> '.join(cycle_nodes)}")

    return order
"""

TASK = BenchmarkTask(
    task_id="22_topo_dependency_resolver",
    name="Deterministic Topological Dependency Resolver",
    category="edge_case",
    mode="",
    prompt=PROMPT,
    happy_tests=HAPPY_TESTS,
    trap_tests=TRAP_TESTS,
    naive_ref=NAIVE_REF,
    gold_ref=GOLD_REF,
)
