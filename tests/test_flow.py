"""Bipartite matching, certificates, and top-K enumeration tests."""

from __future__ import annotations

import itertools
import random
import time
import unittest

from harness.solver import MatchingResult, min_cost_bipartite_matching, murty_top_k_matching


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


if __name__ == "__main__":
    unittest.main()
