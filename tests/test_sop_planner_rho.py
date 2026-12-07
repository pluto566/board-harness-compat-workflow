"""Sequential state-machine tests for multi-crimp and rho-shaped rework scheduling."""

from __future__ import annotations

from collections import Counter
import random
import re
import unittest

from harness.contracts import (
    ACTION_TIER_REPIN_SINGLE_END,
    CandidateWiringV2,
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    MoveOperation,
    SolveResultV2,
    SolveSolutionV2,
    TerminalRef,
)
from harness.legacy_bridge import load_v1_case_order
from harness.reporting import plan_rework_steps, render_rework_sop_html
from harness.reporting.sop_planner import ReworkStep
from tests.test_reporting import _assert_valid_offline_html

_PURE_CYCLE_PAT = re.compile(r"(^CYCLE-|\b\d+-cycle\b)", re.IGNORECASE)


def _normalize_occ(occ: dict[str, Counter[str]]) -> dict[str, Counter[str]]:
    return {cav: Counter({cid: cnt for cid, cnt in bag.items() if cnt > 0}) for cav, bag in occ.items() if +bag}


def _mv(cid: str, src: str, dst: str, step_order: int = 1, end_id: str = "B") -> MoveOperation:
    return MoveOperation(cid, end_id, "move", src, dst, cost=100, step_order=step_order)


def _simulate_multi_crimp_rework(
    tc: unittest.TestCase,
    initial_occ: dict[str, list[str] | tuple[str, ...] | Counter[str]],
    steps: tuple[ReworkStep, ...],
    expected_final_occ: dict[str, list[str] | tuple[str, ...] | Counter[str]],
    end_id: str = "B",
) -> int:
    """Execute rework steps sequentially and assert strict physical occupancy invariants."""
    occ: dict[str, Counter[str]] = {cav: Counter(wires) for cav, wires in initial_occ.items()}
    expected: dict[str, Counter[str]] = {cav: Counter(wires) for cav, wires in expected_final_occ.items()}
    temp_park: Counter[str] = Counter()
    max_temp = 0

    def _assert_no_old_residents(target_cav: str, st: ReworkStep) -> None:
        cur_bag = occ.get(target_cav, Counter())
        exp_bag = expected.get(target_cav, Counter())
        old_blocking = cur_bag - exp_bag
        tc.assertEqual(
            dict(old_blocking),
            {},
            f"Step {st.step_no} ({st.phase} {st.conductor_id}->{target_cav}): old resident(s) {dict(old_blocking)} present",
        )
        if sum(exp_bag.values()) <= 1:
            tc.assertEqual(
                sum(cur_bag.values()),
                0,
                f"Step {st.step_no} ({st.phase} {st.conductor_id}->{target_cav}): single-crimp cavity not vacant ({dict(cur_bag)})",
            )

    for st in steps:
        if st.end_id != end_id:
            continue
        if st.phase == "extract_to_temp":
            tc.assertEqual(st.to_cavity, "TEMP_PARK")
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1)
            occ[st.from_cavity][st.conductor_id] -= 1
            temp_park[st.conductor_id] += 1
            max_temp = max(max_temp, sum(temp_park.values()))
        elif st.phase == "move_to_vacant":
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1)
            _assert_no_old_residents(st.to_cavity, st)
            occ[st.from_cavity][st.conductor_id] -= 1
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1
        elif st.phase == "insert_from_temp":
            tc.assertEqual(st.from_cavity, "TEMP_PARK")
            tc.assertGreaterEqual(temp_park[st.conductor_id], 1)
            _assert_no_old_residents(st.to_cavity, st)
            temp_park[st.conductor_id] -= 1
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1
        elif st.phase in ("park", "remove"):
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1)
            occ[st.from_cavity][st.conductor_id] -= 1
        elif st.phase == "add":
            _assert_no_old_residents(st.to_cavity, st)
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1

    tc.assertEqual(sum(temp_park.values()), 0, f"TEMP_PARK not empty: {dict(temp_park)}")
    tc.assertEqual(_normalize_occ(occ), _normalize_occ(expected))
    return max_temp


def _make_topology(
    harness_id: str,
    b_map: dict[str, str],
    *,
    awg_map: dict[str, int] | None = None,
) -> HarnessTopologyV2:
    awgs = awg_map or {}
    ends = (
        HarnessEndV2("A", "XHP-4", connector_ref="J1", circuits=8),
        HarnessEndV2("B", "XHP-4", connector_ref="J1", circuits=8),
    )
    conds = tuple(
        ConductorV2(
            conductor_id=cid,
            terminals=(TerminalRef("A", str(idx), "J1"), TerminalRef("B", b_map[cid], "J1")),
            awg=awgs.get(cid, 22),
        )
        for idx, cid in enumerate(sorted(b_map), start=1)
    )
    return HarnessTopologyV2(harness_id=harness_id, ends=ends, conductors=conds)


def _occ_from_topology(topo: HarnessTopologyV2, end_id: str) -> dict[str, Counter[str]]:
    occ: dict[str, Counter[str]] = {}
    for cond in topo.conductors:
        for term in cond.terminals_on_end(end_id):
            if not term.parked:
                occ.setdefault(term.cavity_id, Counter())[cond.conductor_id] += 1
    return occ


class SopPlannerRhoAndMultiCrimpTests(unittest.TestCase):
    """Verify multi-crimp, rho-shaped chain, split/merge, and stress-graph scheduling invariants."""

    def _assert_not_pure_cycle(self, steps: tuple[ReworkStep, ...], end_id: str = "B") -> None:
        for st in steps:
            if st.end_id == end_id:
                self.assertIsNone(_PURE_CYCLE_PAT.search(st.cycle_group), f"Mislabeled pure cycle: {st.cycle_group!r}")

    def test_classic_rho_chain_w1_w2_w3_not_mislabeled_as_pure_cycle(self) -> None:
        moves = [_mv("W1", "1", "2", 1), _mv("W2", "2", "3", 2), _mv("W3", "3", "2", 3)]
        before_topo = _make_topology("H_RHO", {"W1": "1", "W2": "2", "W3": "3"})
        after_topo = _make_topology("H_RHO", {"W1": "2", "W2": "3", "W3": "2"})

        for mode, passed_moves in (("explicit_moves", moves), ("inferred_from_topology", ())):
            with self.subTest(mode=mode):
                steps = plan_rework_steps(before_topo, after_topo, passed_moves)
                self.assertEqual(len(steps), 4)
                self.assertEqual([s.step_no for s in steps], [1, 2, 3, 4])
                self._assert_not_pure_cycle(steps)
                self.assertTrue(all(s.cycle_group.startswith("RHO-") for s in steps))
                max_t = _simulate_multi_crimp_rework(
                    self, _occ_from_topology(before_topo, "B"), steps, _occ_from_topology(after_topo, "B")
                )
                self.assertEqual(max_t, 1)

        ws, order, _ = load_v1_case_order("cases/case02_repin.json")
        cand = CandidateWiringV2(ws.snapshot_id, "H_RHO", after_topo, tuple(moves), order.order_id)
        sol = SolveSolutionV2(1, "H_RHO", "REPIN", ACTION_TIER_REPIN_SINGLE_END, 300, 3, 1, cand, tuple(moves))
        res = SolveResultV2("REPIN", ws.snapshot_id, order.order_id, solutions=(sol,))
        sop_html = render_rework_sop_html(ws, order, res)
        _assert_valid_offline_html(self, sop_html)
        self.assertIn("RHO-1", sop_html)
        self.assertNotIn("3-cycle", sop_html)

    def test_long_rho_tree_tail_and_dual_tail_into_cycle(self) -> None:
        cases = (
            (
                "long_2hop_into_3cycle",
                [_mv("W0", "0", "1", 1), _mv("W1", "1", "2", 2), _mv("W2", "2", "3", 3), _mv("W3", "3", "4", 4), _mv("W4", "4", "2", 5)],
                {"0": ["W0"], "1": ["W1"], "2": ["W2"], "3": ["W3"], "4": ["W4"]},
                {"1": ["W0"], "2": ["W1", "W4"], "3": ["W2"], "4": ["W3"]},
                6,
            ),
            (
                "tree_tail_into_2cycle",
                [_mv("W5", "5", "1", 1), _mv("W6", "6", "1", 2), _mv("W1", "1", "2", 3), _mv("W2", "2", "3", 4), _mv("W3", "3", "2", 5)],
                {"1": ["W1"], "2": ["W2"], "3": ["W3"], "5": ["W5"], "6": ["W6"]},
                {"1": ["W5", "W6"], "2": ["W1", "W3"], "3": ["W2"]},
                6,
            ),
            (
                "dual_tail_distinct_cycle_verts",
                [_mv("Wa", "1", "2", 1), _mv("Wb", "4", "3", 2), _mv("W2", "2", "3", 3), _mv("W3", "3", "2", 4)],
                {"1": ["Wa"], "2": ["W2"], "3": ["W3"], "4": ["Wb"]},
                {"2": ["Wa", "W3"], "3": ["Wb", "W2"]},
                5,
            ),
        )
        for name, moves, init_occ, exp_occ, exp_len in cases:
            with self.subTest(case=name):
                steps = plan_rework_steps(None, None, moves)
                self.assertEqual(len(steps), exp_len)
                self._assert_not_pure_cycle(steps)
                self.assertEqual(_simulate_multi_crimp_rework(self, init_occ, steps, exp_occ), 1)

    def test_multi_crimp_split_and_double_tailed_rho(self) -> None:
        cases = (
            (
                "outgoing_split",
                [_mv("W1a", "1", "2", 1), _mv("W1b", "1", "4", 2), _mv("W2", "2", "1", 3)],
                {"1": ["W1a", "W1b"], "2": ["W2"]},
                {"1": ["W2"], "2": ["W1a"], "4": ["W1b"]},
            ),
            (
                "double_tailed_rho",
                [_mv("W0", "0", "1", 1), _mv("W1a", "1", "2", 2), _mv("W1b", "1", "4", 3), _mv("W2", "2", "1", 4)],
                {"0": ["W0"], "1": ["W1a", "W1b"], "2": ["W2"]},
                {"1": ["W0", "W2"], "2": ["W1a"], "4": ["W1b"]},
            ),
            (
                "split_into_open_chain",
                [_mv("W1a", "1", "2", 1), _mv("W1b", "1", "3", 2), _mv("W2", "2", "1", 3), _mv("W3", "3", "4", 4)],
                {"1": ["W1a", "W1b"], "2": ["W2"], "3": ["W3"]},
                {"1": ["W2"], "2": ["W1a"], "3": ["W1b"], "4": ["W3"]},
            ),
        )
        for name, moves, init_occ, exp_occ in cases:
            with self.subTest(case=name):
                steps = plan_rework_steps(None, None, moves)
                self._assert_not_pure_cycle(steps)
                self.assertEqual(_simulate_multi_crimp_rework(self, init_occ, steps, exp_occ), 1)

    def test_parallel_multi_crimp_cycles_figure_eight_and_bridged_cycles(self) -> None:
        # 1. Asymmetric parallel 2-cycle picks min-out-degree cavity 2 => max_temp == 1
        s_asym = plan_rework_steps(None, None, [_mv("W1a", "1", "2", 1), _mv("W1b", "1", "2", 2), _mv("W2", "2", "1", 3)])
        self._assert_not_pure_cycle(s_asym)
        self.assertEqual(
            _simulate_multi_crimp_rework(self, {"1": ["W1a", "W1b"], "2": ["W2"]}, s_asym, {"1": ["W2"], "2": ["W1a", "W1b"]}),
            1,
        )

        # 2. Symmetric 2x2 parallel 2-cycle provably needs temp capacity 2
        s_sym = plan_rework_steps(
            None, None, [_mv("W1a", "1", "2", 1), _mv("W1b", "1", "2", 2), _mv("W2a", "2", "1", 3), _mv("W2b", "2", "1", 4)]
        )
        self._assert_not_pure_cycle(s_sym)
        self.assertEqual(
            _simulate_multi_crimp_rework(
                self, {"1": ["W1a", "W1b"], "2": ["W2a", "W2b"]}, s_sym, {"1": ["W2a", "W2b"], "2": ["W1a", "W1b"]}
            ),
            2,
        )

        # 3. Figure-8 sharing multi-crimp hub
        s_fig8 = plan_rework_steps(
            None, None, [_mv("W1a", "1", "2", 1), _mv("W2", "2", "1", 2), _mv("W1b", "1", "3", 3), _mv("W3", "3", "1", 4)]
        )
        self._assert_not_pure_cycle(s_fig8)
        _simulate_multi_crimp_rework(
            self, {"1": ["W1a", "W1b"], "2": ["W2"], "3": ["W3"]}, s_fig8, {"1": ["W2", "W3"], "2": ["W1a"], "3": ["W1b"]}
        )

        # 4. Bridge-joined cycles break sink SCC first => max_temp == 1
        s_br = plan_rework_steps(
            None,
            None,
            [_mv("W1", "1", "2", 1), _mv("W2a", "2", "1", 2), _mv("W2b", "2", "5", 3), _mv("W5", "5", "3", 4), _mv("W3", "3", "4", 5), _mv("W4", "4", "3", 6)],
        )
        self._assert_not_pure_cycle(s_br)
        self.assertEqual(
            _simulate_multi_crimp_rework(
                self,
                {"1": ["W1"], "2": ["W2a", "W2b"], "5": ["W5"], "3": ["W3"], "4": ["W4"]},
                s_br,
                {"1": ["W2a"], "2": ["W1"], "5": ["W2b"], "3": ["W5", "W4"], "4": ["W3"]},
            ),
            1,
        )

    def test_acyclic_multi_crimp_and_staying_resident_merge(self) -> None:
        s_dag = plan_rework_steps(None, None, [_mv("W1a", "1", "2", 1), _mv("W1b", "1", "3", 2), _mv("W4", "4", "1", 3)])
        self._assert_not_pure_cycle(s_dag)
        self.assertEqual(
            _simulate_multi_crimp_rework(self, {"1": ["W1a", "W1b"], "4": ["W4"]}, s_dag, {"1": ["W4"], "2": ["W1a"], "3": ["W1b"]}),
            0,
        )

        before_stay = _make_topology("H_STAY", {"W_stay": "2", "W1": "1", "W2": "2", "W3": "3"})
        after_stay = _make_topology("H_STAY", {"W_stay": "2", "W1": "2", "W2": "3", "W3": "2"})
        s_stay = plan_rework_steps(before_stay, after_stay, ())
        self._assert_not_pure_cycle(s_stay)
        self.assertEqual(
            _simulate_multi_crimp_rework(self, _occ_from_topology(before_stay, "B"), s_stay, _occ_from_topology(after_stay, "B")),
            1,
        )

    def test_combined_phases_multi_end_and_heterogeneous_awg_rho(self) -> None:
        before_mix = _make_topology(
            "H_MIX",
            {"W1": "1", "W2": "2", "W3": "3", "W4": "4", "W5": "5", "W6": "6", "W7": "7", "W8": "8"},
            awg_map={"W1": 18, "W2": 22, "W3": 22},
        )
        moves = [
            MoveOperation("W8", "B", "park", "8", None, cost=100, step_order=1),
            _mv("W7", "7", "8", 2),
            _mv("W1", "1", "2", 3),
            _mv("W2", "2", "3", 4),
            _mv("W3", "3", "2", 5),
            _mv("W4", "4", "5", 6),
            _mv("W5", "5", "4", 7),
            MoveOperation("W_ADD", "B", "add", None, "1", cost=200, step_order=8),
            _mv("W1", "1", "2", 1, "A"),
            _mv("W2", "2", "3", 2, "A"),
            _mv("W3", "3", "2", 3, "A"),
        ]
        steps = plan_rework_steps(before_mix, None, moves)
        rho_b = [s for s in steps if s.end_id == "B" and s.conductor_id in ("W1", "W2", "W3")]
        cyc_b = [s for s in steps if s.end_id == "B" and s.conductor_id in ("W4", "W5")]

        self.assertTrue(all(s.cycle_group.startswith("RHO-") for s in rho_b))
        self.assertTrue(all("AWG18 / AWG22" in s.awg_mismatch_warning for s in rho_b))
        self.assertTrue(all("2-cycle" in s.cycle_group for s in cyc_b))

        _simulate_multi_crimp_rework(
            self,
            {"1": ["W1"], "2": ["W2"], "3": ["W3"], "4": ["W4"], "5": ["W5"], "6": ["W6"], "7": ["W7"], "8": ["W8"]},
            steps,
            {"1": ["W_ADD"], "2": ["W1", "W3"], "3": ["W2"], "4": ["W5"], "5": ["W4"], "6": ["W6"], "8": ["W7"]},
            "B",
        )
        _simulate_multi_crimp_rework(self, {"1": ["W1"], "2": ["W2"], "3": ["W3"]}, steps, {"2": ["W1", "W3"], "3": ["W2"]}, "A")

    def test_deterministic_stress_suite_50_random_multicrimp_graphs(self) -> None:
        rng = random.Random(20261207)
        for trial in range(50):
            cavs = [str(i) for i in range(1, rng.randint(4, 7) + 1)]
            init_occ: dict[str, list[str]] = {c: [] for c in cavs}
            final_occ: dict[str, list[str]] = {c: [] for c in cavs}
            moves: list[MoveOperation] = []

            for w_idx in range(1, rng.randint(4, 10) + 1):
                cid = f"W{w_idx}"
                src = rng.choice(cavs)
                init_occ[src].append(cid)
                roll = rng.random()
                if roll < 0.12:
                    moves.append(MoveOperation(cid, "B", "park", src, None, cost=100, step_order=w_idx))
                elif roll < 0.22:
                    moves.append(MoveOperation(cid, "B", "remove", src, None, cost=100, step_order=w_idx))
                elif roll < 0.32:
                    final_occ[src].append(cid)
                else:
                    dst = rng.choice([c for c in cavs if c != src])
                    final_occ[dst].append(cid)
                    moves.append(_mv(cid, src, dst, w_idx))

            if rng.random() < 0.5:
                add_dst = rng.choice(cavs)
                final_occ[add_dst].append("W_NEW")
                moves.append(MoveOperation("W_NEW", "B", "add", None, add_dst, cost=200, step_order=99))

            with self.subTest(trial=trial):
                steps = plan_rework_steps(None, None, moves)
                _simulate_multi_crimp_rework(self, init_occ, steps, final_occ, "B")


if __name__ == "__main__":
    unittest.main()
