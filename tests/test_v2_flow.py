"""Unit tests, brute-force differential tests, and benchmarks for harness_v2.solver.flow."""

from __future__ import annotations

import itertools
import random
import time
import unittest
from collections import deque

from harness_v2.solver import (
    FlowResult,
    MatchingResult,
    SetCoverResult,
    exact_set_cover,
    min_cost_bipartite_matching,
    min_cost_max_flow,
    murty_top_k_matching,
)


def _brute_force_matchings(
    num_left: int,
    num_right: int,
    edges: list[tuple[int, int, int]],
) -> list[tuple[int, tuple[int, ...]]]:
    best: dict[tuple[int, int], int] = {}
    for u, v, c in edges:
        if (u, v) not in best or c < best[(u, v)]:
            best[(u, v)] = c
    if num_left > num_right:
        return []
    solutions: list[tuple[int, tuple[int, ...]]] = []
    for perm in itertools.permutations(range(num_right), num_left):
        total = 0
        ok = True
        for u, v in enumerate(perm):
            c = best.get((u, v))
            if c is None:
                ok = False
                break
            total += c
        if ok:
            solutions.append((total, perm))
    solutions.sort()
    return solutions


def _assert_matching_certificate(
    test: unittest.TestCase,
    num_left: int,
    num_right: int,
    edges: list[tuple[int, int, int]],
    res: MatchingResult,
) -> None:
    best: dict[tuple[int, int], int] = {}
    for u, v, c in edges:
        if (u, v) not in best or c < best[(u, v)]:
            best[(u, v)] = c

    if res.feasible:
        test.assertIsNotNone(res.assignment)
        test.assertIsNotNone(res.total_cost)
        test.assertIsNotNone(res.dual_u)
        test.assertIsNotNone(res.dual_v)
        assert res.assignment is not None and res.dual_u is not None and res.dual_v is not None
        test.assertEqual(res.hall_left, ())
        test.assertEqual(res.hall_right, ())
        test.assertEqual(len(res.assignment), num_left)
        test.assertEqual(len(set(res.assignment)), num_left)
        test.assertEqual(len(res.dual_u), num_left)
        test.assertEqual(len(res.dual_v), num_right)

        matched_r = set(res.assignment)
        for v in range(num_right):
            test.assertLessEqual(res.dual_v[v], 0)
            if v not in matched_r:
                test.assertEqual(res.dual_v[v], 0)

        for (u, v), cost in best.items():
            test.assertLessEqual(res.dual_u[u] + res.dual_v[v], cost)

        primal = 0
        for u, v in enumerate(res.assignment):
            test.assertIn((u, v), best)
            c = best[(u, v)]
            test.assertEqual(res.dual_u[u] + res.dual_v[v], c)
            primal += c

        test.assertEqual(primal, res.total_cost)
        test.assertEqual(sum(res.dual_u) + sum(res.dual_v), res.total_cost)
    else:
        test.assertIsNone(res.assignment)
        test.assertIsNone(res.total_cost)
        test.assertIsNone(res.dual_u)
        test.assertIsNone(res.dual_v)
        test.assertEqual(list(res.hall_left), sorted(set(res.hall_left)))
        test.assertEqual(list(res.hall_right), sorted(set(res.hall_right)))
        test.assertLess(len(res.hall_right), len(res.hall_left))
        left_set = set(res.hall_left)
        right_set = set(res.hall_right)
        for u, v in best:
            if u in left_set:
                test.assertIn(v, right_set)


def _assert_flow_certificate(
    test: unittest.TestCase,
    num_nodes: int,
    edges: list[tuple[int, int, int, int]],
    source: int,
    sink: int,
    lower_bounds: list[int] | None,
    res: FlowResult,
) -> None:
    lbs = [0] * len(edges) if lower_bounds is None else lower_bounds
    test.assertTrue(res.feasible)
    test.assertIsNotNone(res.node_potentials)
    assert res.node_potentials is not None
    test.assertEqual(len(res.edge_flows), len(edges))
    test.assertEqual(len(res.node_potentials), num_nodes)

    net = [0] * num_nodes
    total_cost = 0
    pi = res.node_potentials
    res_adj: list[list[int]] = [[] for _ in range(num_nodes)]

    for (u, v, cap, cost), lb, f in zip(edges, lbs, res.edge_flows):
        test.assertGreaterEqual(f, lb)
        test.assertLessEqual(f, cap)
        net[u] -= f
        net[v] += f
        total_cost += f * cost
        if f < cap:
            test.assertGreaterEqual(cost + pi[u] - pi[v], 0)
            res_adj[u].append(v)
        if f > lb:
            test.assertGreaterEqual(-cost + pi[v] - pi[u], 0)
            res_adj[v].append(u)

    for node in range(num_nodes):
        if node not in (source, sink):
            test.assertEqual(net[node], 0)
    test.assertEqual(-net[source], res.flow_value)
    test.assertEqual(net[sink], res.flow_value)
    test.assertEqual(total_cost, res.total_cost)

    # Verify flow is maximum (sink unreachable from source in residual graph).
    seen = {source}
    q = deque([source])
    while q:
        u = q.popleft()
        for v in res_adj[u]:
            if v not in seen:
                seen.add(v)
                q.append(v)
    test.assertNotIn(sink, seen)


class BipartiteMatchingTests(unittest.TestCase):
    def test_edge_cases_and_validation(self):
        empty = min_cost_bipartite_matching(0, 0, [])
        self.assertEqual(empty, MatchingResult(True, (), 0, (), (), (), ()))

        zero_left = min_cost_bipartite_matching(0, 3, [])
        _assert_matching_certificate(self, 0, 3, [], zero_left)
        self.assertEqual(zero_left.dual_v, (0, 0, 0))

        # Duplicate edges keep minimum cost.
        dup_edges = [(0, 0, 10), (0, 0, 3), (0, 1, 5), (1, 1, 4)]
        res = min_cost_bipartite_matching(2, 2, dup_edges)
        _assert_matching_certificate(self, 2, 2, dup_edges, res)
        self.assertEqual(res.total_cost, 7)

        # Reject bool and float strictly.
        with self.assertRaises(ValueError):
            min_cost_bipartite_matching(True, 1, [])
        with self.assertRaises(ValueError):
            min_cost_bipartite_matching(1, 1, [(0, 0, 1.5)])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            min_cost_bipartite_matching(1, 1, [(0, 1, 0)])

    def test_differential_against_brute_force(self):
        rng = random.Random(20261205)
        for trial in range(180):
            num_left = rng.randint(1, 6)
            num_right = rng.randint(max(1, num_left - 1), num_left + 2)
            density = rng.choice([0.35, 0.55, 0.8])
            heavy_ties = trial % 3 == 0
            edges: list[tuple[int, int, int]] = []
            for u in range(num_left):
                for v in range(num_right):
                    if rng.random() < density:
                        cost = rng.choice([0, 1]) if heavy_ties else rng.randint(-15, 25)
                        edges.append((u, v, cost))

            brute = _brute_force_matchings(num_left, num_right, edges)
            res = min_cost_bipartite_matching(num_left, num_right, edges, canonical_lex=False)
            res_lex = min_cost_bipartite_matching(num_left, num_right, edges, canonical_lex=True)

            _assert_matching_certificate(self, num_left, num_right, edges, res)
            _assert_matching_certificate(self, num_left, num_right, edges, res_lex)

            if not brute:
                self.assertFalse(res.feasible)
                self.assertFalse(res_lex.feasible)
            else:
                opt_cost, lex_opt = brute[0]
                self.assertTrue(res.feasible)
                self.assertEqual(res.total_cost, opt_cost)
                self.assertEqual(res_lex.total_cost, opt_cost)
                self.assertEqual(res_lex.assignment, lex_opt)

    def test_hall_witness_pinpoints_bottleneck_in_64pin_connector(self):
        # 64-pin connector where pins 10, 20, 30 only fit cavities 5 and 6;
        # pins 5 and 6 can safely move to cavities 7 and 8, so (10, 20, 30) -> (5, 6)
        # is the unique minimal Hall witness.
        edges: list[tuple[int, int, int]] = []
        for u in range(64):
            if u in (10, 20, 30):
                edges.append((u, 5, 1))
                edges.append((u, 6, 2))
            else:
                edges.append((u, u, 0))
                edges.append((u, (u + 2) % 64, 5))
        res = min_cost_bipartite_matching(64, 64, edges)
        self.assertFalse(res.feasible)
        _assert_matching_certificate(self, 64, 64, edges, res)
        self.assertEqual(res.hall_left, (10, 20, 30))
        self.assertEqual(res.hall_right, (5, 6))

    def test_sparse_64pin_and_256pin_benchmarks(self):
        for n in (64, 256):
            rng = random.Random(1000 + n)
            perm = list(range(n))
            rng.shuffle(perm)
            edges: list[tuple[int, int, int]] = []
            # Multi-GND (16 pins) and multi-PWR (8 pins) equivalence classes + unique signals.
            gnd_r = [perm[i] for i in range(16)]
            pwr_r = [perm[i] for i in range(16, 24)]
            for u in range(n):
                if u < 16:
                    for v in gnd_r:
                        edges.append((u, v, 0 if u == v else 10))
                elif u < 24:
                    for v in pwr_r:
                        edges.append((u, v, 0 if u == v else 25))
                else:
                    target = perm[u]
                    edges.append((u, target, 0 if u == target else 1))
                    # Add 2 alternative compatible candidates (e.g. pin-muxed GPIOs).
                    for extra in (perm[(u + 1) % n], perm[(u + 2) % n]):
                        edges.append((u, extra, 0 if u == extra else 3))

            t0 = time.perf_counter()
            res = min_cost_bipartite_matching(n, n, edges)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(res.feasible)
            _assert_matching_certificate(self, n, n, edges, res)
            self.assertLess(elapsed_ms, 500.0 if n == 256 else 100.0)


class MurtyTopKTests(unittest.TestCase):
    def test_murty_differential_against_brute_force(self):
        rng = random.Random(20261206)
        for trial in range(60):
            num_left = rng.randint(1, 5)
            num_right = rng.randint(num_left, num_left + 2)
            heavy_ties = trial % 2 == 0
            edges: list[tuple[int, int, int]] = []
            for u in range(num_left):
                for v in range(num_right):
                    if rng.random() < 0.7:
                        cost = rng.choice([0, 1, 2]) if heavy_ties else rng.randint(-5, 10)
                        edges.append((u, v, cost))

            brute = _brute_force_matchings(num_left, num_right, edges)
            k = rng.choice([1, 3, 7, 20])
            top_k = murty_top_k_matching(num_left, num_right, edges, k)
            expected = brute[:k]

            self.assertEqual(len(top_k), len(expected))
            observed = [(item.total_cost, item.assignment) for item in top_k]
            self.assertEqual(observed, expected)

            # All assignments must be distinct and strictly monotonic.
            assignments = [item.assignment for item in top_k]
            self.assertEqual(len(assignments), len(set(assignments)))
            if expected:
                opt_cost = expected[0][0]
                for item in top_k:
                    if item.total_cost == opt_cost:
                        _assert_matching_certificate(self, num_left, num_right, edges, item)

    def test_murty_edge_cases_and_64pin_top10(self):
        self.assertEqual(murty_top_k_matching(2, 2, [(0, 0, 1), (1, 1, 2)], 0), [])
        self.assertEqual(murty_top_k_matching(2, 1, [(0, 0, 1), (1, 0, 2)], 5), [])
        zero_l = murty_top_k_matching(0, 3, [], 5)
        self.assertEqual(len(zero_l), 1)
        self.assertEqual(zero_l[0].assignment, ())

        # 64-pin connector with 4 swappable GND pins -> 24 tied optimal matchings.
        edges: list[tuple[int, int, int]] = []
        for u in range(64):
            if u < 4:
                for v in range(4):
                    edges.append((u, v, 1 if u != v else 0))
            else:
                edges.append((u, u, 0))
                if u < 8:
                    edges.append((u, 4 + ((u - 3) % 4), 2))
        top10 = murty_top_k_matching(64, 64, edges, 10)
        self.assertEqual(len(top10), 10)
        self.assertEqual(top10[0].total_cost, 0)
        keys = [(r.total_cost, r.assignment) for r in top10]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len({r.assignment for r in top10}), 10)


class MinCostMaxFlowTests(unittest.TestCase):
    def _brute_force_flow(
        self,
        num_nodes: int,
        edges: list[tuple[int, int, int, int]],
        source: int,
        sink: int,
        lower_bounds: list[int],
    ) -> tuple[bool, int, int]:
        best_flow = -10**18
        best_cost = 10**18
        ranges = [range(lb, cap + 1) for (_, _, cap, _), lb in zip(edges, lower_bounds)]
        for vec in itertools.product(*ranges):
            net = [0] * num_nodes
            cost = 0
            for (u, v, _, w), f in zip(edges, vec):
                net[u] -= f
                net[v] += f
                cost += f * w
            if any(net[node] != 0 for node in range(num_nodes) if node not in (source, sink)):
                continue
            flow_val = -net[source]
            if flow_val > best_flow or (flow_val == best_flow and cost < best_cost):
                best_flow = flow_val
                best_cost = cost
        if best_flow == -10**18:
            return False, 0, 0
        return True, best_flow, best_cost

    def test_differential_with_and_without_lower_bounds(self):
        rng = random.Random(20261207)
        for trial in range(70):
            num_nodes = 4
            source, sink = 0, 3
            num_edges = rng.randint(4, 7)
            edges: list[tuple[int, int, int, int]] = []
            lbs: list[int] = []
            # Layered DAG (u < v) so negative costs never form negative cycles.
            for _ in range(num_edges):
                u = rng.randint(0, num_nodes - 2)
                v = rng.randint(u + 1, num_nodes - 1)
                cap = rng.randint(0, 3)
                cost = rng.randint(-6, 10) if trial % 3 == 0 else rng.randint(0, 10)
                lb = rng.randint(0, cap) if (trial % 2 == 0 and rng.random() < 0.4) else 0
                edges.append((u, v, cap, cost))
                lbs.append(lb)

            exp_feas, exp_flow, exp_cost = self._brute_force_flow(num_nodes, edges, source, sink, lbs)
            res = min_cost_max_flow(num_nodes, edges, source, sink, lower_bounds=lbs if any(lbs) else None)
            self.assertEqual(res.feasible, exp_feas)
            if exp_feas:
                self.assertEqual(res.flow_value, exp_flow)
                self.assertEqual(res.total_cost, exp_cost)
                _assert_flow_certificate(self, num_nodes, edges, source, sink, lbs, res)

    def test_parallel_power_current_sharing_with_lower_bound(self):
        # Nodes: 0=SRC, 1..3=wires (costs 1, 5, 2), 4=POWER_BUS, 5=SNK
        # Require at least 2 parallel wires on POWER_BUS -> SNK (lower bound = 2, cap = 3).
        edges = [
            (0, 1, 1, 1),
            (0, 2, 1, 5),
            (0, 3, 1, 2),
            (1, 4, 1, 0),
            (2, 4, 1, 0),
            (3, 4, 1, 0),
            (4, 5, 2, 0),  # cap=2, lb=2 -> exactly 2 cheapest wires selected!
        ]
        lbs = [0, 0, 0, 0, 0, 0, 2]
        res = min_cost_max_flow(6, edges, 0, 5, lower_bounds=lbs)
        _assert_flow_certificate(self, 6, edges, 0, 5, lbs, res)
        self.assertEqual(res.flow_value, 2)
        self.assertEqual(res.total_cost, 3)
        self.assertEqual(res.edge_flows[:3], (1, 0, 1))

        # Infeasible lower bound (require 4 parallel wires when only 3 exist).
        edges_infeas = [*edges[:-1], (4, 5, 4, 0)]
        res_infeas = min_cost_max_flow(6, edges_infeas, 0, 5, lower_bounds=[0, 0, 0, 0, 0, 0, 4])
        self.assertFalse(res_infeas.feasible)

        # Lower bound exceeds capacity -> immediately infeasible.
        res_lb_gt_cap = min_cost_max_flow(2, [(0, 1, 1, 0)], 0, 1, lower_bounds=[2])
        self.assertFalse(res_lb_gt_cap.feasible)

    def test_negative_cycle_rejected(self):
        edges = [(0, 1, 1, 0), (1, 2, 1, -2), (2, 1, 1, -2), (2, 3, 1, 0)]
        with self.assertRaises(ValueError):
            min_cost_max_flow(4, edges, 0, 3)


class ExactSetCoverTests(unittest.TestCase):
    def _brute_force_set_cover(
        self,
        universe_size: int,
        subsets: list[tuple[list[int], int]],
    ) -> tuple[bool, int | None, int | None]:
        full = (1 << universe_size) - 1
        masks = []
        for s, c in subsets:
            m = 0
            for e in s:
                m |= 1 << e
            masks.append((m, c))
        best_cost: int | None = None
        best_len: int | None = None
        for r in range(len(masks) + 1):
            for combo in itertools.combinations(range(len(masks)), r):
                cov = 0
                cost = 0
                for idx in combo:
                    cov |= masks[idx][0]
                    cost += masks[idx][1]
                if cov == full:
                    if best_cost is None or (cost, r) < (best_cost, best_len):
                        best_cost = cost
                        best_len = r
        return (best_cost is not None), best_cost, best_len

    def test_edge_cases_and_infeasible_uncovered(self):
        self.assertEqual(exact_set_cover(0, []), SetCoverResult(True, (), 0, ()))
        infeas = exact_set_cover(5, [([0, 2], 10), ([2, 4], 5)])
        self.assertFalse(infeas.feasible)
        self.assertIsNone(infeas.selected_indices)
        self.assertEqual(infeas.uncovered_elements, (1, 3))

        with self.assertRaises(ValueError):
            exact_set_cover(3, [([0], -1)])
        with self.assertRaises(ValueError):
            exact_set_cover(3, [([3], 1)])

    def test_differential_against_brute_force(self):
        rng = random.Random(20261208)
        for trial in range(80):
            u_size = rng.randint(3, 10)
            m = rng.randint(4, 11)
            subsets: list[tuple[list[int], int]] = []
            for _ in range(m):
                elems = [e for e in range(u_size) if rng.random() < 0.38]
                cost = rng.choice([0, 1, 2]) if trial % 4 == 0 else rng.randint(1, 20)
                subsets.append((elems, cost))

            exp_feas, exp_cost, exp_len = self._brute_force_set_cover(u_size, subsets)
            res = exact_set_cover(u_size, subsets)
            self.assertEqual(res.feasible, exp_feas)
            if exp_feas:
                assert res.selected_indices is not None
                self.assertEqual(res.total_cost, exp_cost)
                self.assertEqual(len(res.selected_indices), exp_len)
                covered: set[int] = set()
                recomputed_cost = 0
                for idx in res.selected_indices:
                    covered.update(subsets[idx][0])
                    recomputed_cost += subsets[idx][1]
                self.assertEqual(covered, set(range(u_size)))
                self.assertEqual(recomputed_cost, res.total_cost)

    def test_large_48_and_64_target_benchmarks(self):
        for u_size in (48, 64):
            rng = random.Random(9000 + u_size)
            subsets: list[tuple[list[int], int]] = []
            # Plant an exact 6-family cover covering the 48/64 board-version pairs.
            chunk = u_size // 6
            for g in range(6):
                start = g * chunk
                end = u_size if g == 5 else (g + 1) * chunk
                family = list(range(start, end))
                subsets.append((family, 100 + g))
            # Add 30 overlapping competing harnesses with mixed costs.
            for _ in range(30):
                size = rng.randint(4, 14)
                elems = sorted(rng.sample(range(u_size), size))
                subsets.append((elems, rng.randint(60, 140)))

            t0 = time.perf_counter()
            res = exact_set_cover(u_size, subsets)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(res.feasible)
            assert res.selected_indices is not None and res.total_cost is not None
            # Verify complete coverage and cost <= planted solution (615).
            covered: set[int] = set()
            for idx in res.selected_indices:
                covered.update(subsets[idx][0])
            self.assertEqual(covered, set(range(u_size)))
            self.assertLessEqual(res.total_cost, sum(100 + g for g in range(6)))
            self.assertLess(elapsed_ms, 500.0)


if __name__ == "__main__":
    unittest.main()
