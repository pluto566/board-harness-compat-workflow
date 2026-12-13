"""Tests for L3 Branch-and-Bound exact node-budget truncation and optimality semantics."""

from __future__ import annotations

import contextlib
import io
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cases.benchmarks import load_scenario
from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, main as cli_main, solve_and_recheck
from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.io_utils import strict_json_object
from harness.order_flow import render_engineering_summary
from harness.recheck import recheck_v2, write_candidate_v2
from harness.solver import get_backend, register_backend, solve_v2
from harness.solver.l3_bnb import DEFAULT_L3_NODE_BUDGET, _solve_l3_constrained_bnb


def _make_connector_spec(part: str, series: str, gender: str, circuits: int, mating_part: str) -> ConnectorSpec:
    cavs = tuple(
        CavitySpec(
            cavity_id=str(i),
            default_pad=str(i),
            row=1,
            col=i,
            x_um=(i - 1) * 2500,
            y_um=0,
            rated_current_ma=3000,
            min_awg=18,
            max_awg=30,
            max_crimps=1,
        )
        for i in range(1, circuits + 1)
    )
    return ConnectorSpec(
        part_number=part,
        manufacturer="Generic",
        series=series,
        gender=gender,
        mounting="tht_vertical" if gender == "header" else "cable_free",
        pitch_um=2500,
        rows=1,
        circuits=circuits,
        cavities=cavs,
        keying=KeyingSpec(keying_code=f"{series}-{circuits}", key_feature="slot_top", mating_series=(series,)),
        mating_parts=(mating_part,),
        rated_voltage_mv=250000,
        rated_current_ma=3000,
    )


def _pin(board: str, cav: str, net: str, elec: ElectricalAttr) -> BoardPinV2:
    return BoardPinV2(board_id=board, connector_ref="J1", cavity_id=cav, pad_id=cav, net_name=net, electrical=elec)


def _board(board_id: str, role: str, part: str, pins: Sequence[BoardPinV2]) -> BoardArtifactV2:
    bc = BoardConnectorV2(board_id=board_id, connector_ref="J1", part_number=part, footprint_name=part, pins=tuple(pins))
    return BoardArtifactV2(
        artifact_id=f"art-{board_id}",
        board_id=board_id,
        family="test",
        revision="r1",
        role=role,
        source_adapter="synthetic_test",
        evidence_tier="synthetic_benchmark",
        connectors=(bc,),
    )


def _build_l3_twisted_pair_fixture(
    *,
    unsat_no_pair: bool = False,
) -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """Build an 8-pin dual-end workspace that escalates to L3 B&B via DIFF_PAIR_TWISTED_MISMATCH.

    Pinout (host & target identical):
      1: 3V3 PWR (protected), 2: GND (protected)
      3, 4: GPIO3, GPIO4 -> stock has W03, W04 (TP_CHEAP, weight=50)
      5, 6: CAN_H, CAN_L (CAN0_DIFF) -> stock has W05, W06 (untwisted, weight=100)
      7, 8: GPIO7, GPIO8 -> stock has W07, W08 (TP_EXP, weight=300)
    Optimal solution moves cheap TP_CHEAP (W03, W04) onto CAN (total_cost=600);
    suboptimal feasible solution moves expensive TP_EXP (W07, W08) onto CAN (total_cost=1600).
    """
    hdr = _make_connector_spec("XH8-H", "XH", "header", 8, "XH8-P")
    hsg = _make_connector_spec("XH8-P", "XH", "housing", 8, "XH8-H")

    pwr_s = ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3200, 3400, 3600, 2000, signal_name="PWR")
    pwr_k = ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3100, 3500, 3600, 500, signal_name="PWR")
    gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
    can_h = ElectricalAttr("CAN0", "CAN", "can_h", 5000, 0, 5000, 12000, isolation_domain="ISO_CAN", diff_pair_id="CAN0_DIFF", signal_name="CAN_H")
    can_l = ElectricalAttr("CAN0", "CAN", "can_l", 5000, 0, 5000, 12000, isolation_domain="ISO_CAN", diff_pair_id="CAN0_DIFF", signal_name="CAN_L")

    def gpio(idx: int, direction: str) -> ElectricalAttr:
        role = "out" if direction == "out" else "in"
        return ElectricalAttr(f"GPIO_{idx}", "GPIO", role, 3300, 0, 3300, 3600, signal_name=f"G{idx}", direction=direction)

    host_pins = [
        _pin("host8", "1", "3V3", pwr_s),
        _pin("host8", "2", "GND", gnd),
        _pin("host8", "3", "G3", gpio(3, "out")),
        _pin("host8", "4", "G4", gpio(4, "out")),
        _pin("host8", "5", "CAN_H", can_h),
        _pin("host8", "6", "CAN_L", can_l),
        _pin("host8", "7", "G7", gpio(7, "out")),
        _pin("host8", "8", "G8", gpio(8, "out")),
    ]
    tgt_pins = [
        _pin("tgt8", "1", "3V3", pwr_k),
        _pin("tgt8", "2", "GND", gnd),
        _pin("tgt8", "3", "G3", gpio(3, "in")),
        _pin("tgt8", "4", "G4", gpio(4, "in")),
        _pin("tgt8", "5", "CAN_H", can_h),
        _pin("tgt8", "6", "CAN_L", can_l),
        _pin("tgt8", "7", "G7", gpio(7, "in")),
        _pin("tgt8", "8", "G8", gpio(8, "in")),
    ]

    if unsat_no_pair:
        # Singleton twisted-pair groups only: harness_has_twisted_pairs=True, yet no pair shares a group.
        tp_map = {7: "TP_SINGLE_A", 8: "TP_SINGLE_B"}
        weights = {i: 100 for i in range(1, 9)}
        end_range = range(1, 9)
    else:
        tp_map = {3: "TP_CHEAP", 4: "TP_CHEAP", 7: "TP_EXP", 8: "TP_EXP"}
        weights = {3: 50, 4: 50, 7: 300, 8: 300}
        end_range = range(1, 9)

    conductors = tuple(
        ConductorV2(
            conductor_id=f"H8-W{i:02d}",
            rated_current_ma=3000,
            terminals=(TerminalRef("A", str(i), "J1"), TerminalRef("B", str(i), "J1")),
            twisted_pair_group=tp_map.get(i),
            repin_cost_weight=weights.get(i, 100),
        )
        for i in end_range
    )
    stock = HarnessTopologyV2(
        harness_id="H8_MIX",
        ends=(
            HarnessEndV2("A", "XH8-P", keying_code="XH-8", board_slot="host", connector_ref="J1", circuits=8),
            HarnessEndV2("B", "XH8-P", keying_code="XH-8", board_slot="target", connector_ref="J1", circuits=8),
        ),
        conductors=conductors,
    )
    ws = WorkspaceEvidenceV2(
        snapshot_id="snap-l3-budget",
        source="synthetic-l3-budget",
        boards=(_board("host8", "host", "XH8-H", host_pins), _board("tgt8", "daughter", "XH8-H", tgt_pins)),
        connectors=(hdr, hsg),
        inventory=(stock,),
        protected_signals=frozenset({"PWR", "GND"}),
        evidence_tier="synthetic_benchmark",
    )
    order = WorkOrderV2(
        order_id="l3-budget-order",
        host_board_id="host8",
        targets=(TargetSpec("tgt8", "J1", "B"),),
        inventory_mode="specific",
        candidate_harnesses=("H8_MIX",),
        movable_ends=frozenset({"A", "B"}),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(objective="min_cost"),
    )
    return ws, order


class L3BudgetTruncationTests(unittest.TestCase):
    def test_tiny_budget_returns_needs_confirmation_never_unsat(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        res = solve_v2(ws, order, l3_node_budget=2)

        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
        self.assertEqual(res.solver_level, "L3")
        self.assertIsNone(res.unsat_certificate)
        self.assertEqual(res.solutions, ())
        self.assertTrue(res.budget_exhausted)
        self.assertFalse(res.optimality_proven)
        self.assertTrue(res.issues)
        self.assertEqual(res.issues[0].code, "SOLVER_BUDGET_EXHAUSTED")
        self.assertIn("预算耗尽", res.reason)

        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed)
        self.assertEqual(proof.verdict, "NEEDS_CONFIRMATION")

    def test_medium_budget_returns_feasible_repin_with_unproven_optimality_and_recheck(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        host_conn = ws.get_board(order.host_board_id).get_connector(order.host_connector_ref)
        tgt_conn = ws.get_board("tgt8").get_connector("J1")
        stock = ws.get_harness("H8_MIX")

        # Locate exact node threshold where first (suboptimal, cost=1600) solution is found
        # while the global optimum (cost=600) has not yet been reached.
        full_outcome = _solve_l3_constrained_bnb(
            ws, order, stock, host_conn, [tgt_conn], order.targets, "B",
            is_primary_requested=True, node_budget=DEFAULT_L3_NODE_BUDGET,
        )
        self.assertFalse(full_outcome.budget_exhausted)
        self.assertEqual(full_outcome.solutions[0].total_cost, 600)

        med_budget: int | None = None
        for probe in range(10, full_outcome.nodes_visited):
            probe_out = _solve_l3_constrained_bnb(
                ws, order, stock, host_conn, [tgt_conn], order.targets, "B",
                is_primary_requested=True, node_budget=probe,
            )
            if probe_out.solutions and probe_out.budget_exhausted and probe_out.solutions[0].total_cost > 600:
                med_budget = probe
                break
        self.assertIsNotNone(med_budget, "Expected a medium node budget that finds a suboptimal feasible solution before exhaustion")
        assert med_budget is not None

        res = solve_v2(ws, order, l3_node_budget=med_budget)
        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual(res.solver_level, "L3")
        self.assertTrue(res.budget_exhausted)
        self.assertFalse(res.optimality_proven)
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.total_cost, 1600)
        self.assertIn("预算耗尽", res.reason)
        self.assertIn("最优性尚未获数学证明", res.reason)

        with TemporaryDirectory() as tmp:
            cand_path = Path(tmp) / "candidate.json"
            digest = write_candidate_v2(cand_path, res.primary_solution.candidate)
            proof = recheck_v2(ws, order, cand_path, res, written_digest=digest)
            self.assertTrue(proof.passed)
            self.assertEqual(proof.cost_verified, 1600)

        summary = render_engineering_summary(ws, order, res, proof)
        self.assertIn("optimality_proven=false", summary)
        self.assertIn("预算", summary)
        self.assertIn("未获数学证明", summary)

    def test_sufficient_default_budget_proves_global_optimum(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        res = solve_v2(ws, order)

        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual(res.solver_level, "L3")
        self.assertFalse(res.budget_exhausted)
        self.assertTrue(res.optimality_proven)
        self.assertEqual(res.reason, "")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.total_cost, 600)
        self.assertEqual(res.primary_solution.moved_terminals, 8)

        with TemporaryDirectory() as tmp:
            cand_path = Path(tmp) / "candidate_opt.json"
            digest = write_candidate_v2(cand_path, res.primary_solution.candidate)
            proof = recheck_v2(ws, order, cand_path, res, written_digest=digest)
            self.assertTrue(proof.passed)
            self.assertEqual(proof.cost_verified, 600)

        summary = render_engineering_summary(ws, order, res, proof)
        self.assertNotIn("optimality_proven=false", summary)

    def test_true_unsat_under_sufficient_budget_not_exhausted(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture(unsat_no_pair=True)
        res = solve_v2(ws, order, l3_node_budget=DEFAULT_L3_NODE_BUDGET)

        self.assertEqual(res.verdict, "UNSAT")
        self.assertEqual(res.solver_level, "L3")
        self.assertIsNotNone(res.unsat_certificate)
        self.assertFalse(res.budget_exhausted)
        self.assertTrue(res.optimality_proven)

        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed)
        self.assertEqual(proof.verdict, "UNSAT")

    def test_budget_validation_empty_domain_and_custom_backend_compat(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        for bad_budget in (0, -5, True, "10"):
            with self.assertRaises(ValueError):
                solve_v2(ws, order, l3_node_budget=bad_budget)  # type: ignore[arg-type]

        # Empty domain early-return is a mathematical UNSAT proof (budget_exhausted=False).
        ws_empty = replace(
            ws,
            boards=(
                ws.boards[0],
                _board(
                    "tgt8",
                    "daughter",
                    "XH8-H",
                    [
                        _pin("tgt8", str(i), f"NC{i}", ElectricalAttr("NC", "NC", "nc", signal_name="NC"))
                        for i in range(1, 9)
                    ],
                ),
            ),
        )
        host_conn = ws_empty.get_board("host8").get_connector("J1")
        tgt_conn = ws_empty.get_board("tgt8").get_connector("J1")
        empty_out = _solve_l3_constrained_bnb(
            ws_empty, order, ws_empty.get_harness("H8_MIX"), host_conn, [tgt_conn], order.targets, "B",
            is_primary_requested=True, node_budget=1,
        )
        self.assertEqual(empty_out.solutions, [])
        self.assertFalse(empty_out.budget_exhausted)
        self.assertEqual(empty_out.nodes_visited, 0)

        # Custom 2-arg SolverBackend without l3_node_budget parameter stays 100% compatible.
        class _TwoArgBackend:
            name = "custom_two_arg_test"

            def solve(self, workspace: WorkspaceEvidenceV2, work_order: WorkOrderV2) -> SolveResultV2:
                return SolveResultV2(
                    verdict="NEEDS_CONFIRMATION",
                    snapshot_id=workspace.snapshot_id,
                    order_id=work_order.order_id,
                    solver_backend=self.name,
                )

        register_backend(_TwoArgBackend())
        self.addCleanup(lambda: get_backend("stdlib_exact"))
        custom_res = solve_v2(ws, order, backend="custom_two_arg_test")
        self.assertEqual(custom_res.solver_backend, "custom_two_arg_test")
        self.assertFalse(custom_res.budget_exhausted)
        self.assertTrue(custom_res.optimality_proven)

    def test_l3_objective_min_moves_vs_min_cost(self) -> None:
        hdr, hsg = _make_connector_spec("XH5-H", "XH", "header", 5, "XH5-P"), _make_connector_spec("XH5-P", "XH", "housing", 5, "XH5-H")
        can_h = ElectricalAttr("CAN0", "CAN", "can_h", 5000, 0, 5000, 12000, diff_pair_id="CAN0_DIFF", signal_name="CAN_H")
        can_l = ElectricalAttr("CAN0", "CAN", "can_l", 5000, 0, 5000, 12000, diff_pair_id="CAN0_DIFF", signal_name="CAN_L")
        gs_out = ElectricalAttr("GS", "GPIO", "out", 3300, 0, 3300, 3600, signal_name="GS", direction="out")
        gs_in = ElectricalAttr("GS", "GPIO", "in", 3300, 0, 3300, 3600, signal_name="GS", direction="in")
        host_pins = [_pin("h5", "1", "CAN_H", can_h), _pin("h5", "2", "CAN_L", can_l)] + [_pin("h5", str(i), f"GS_{i}", gs_out) for i in (3, 4, 5)]
        tgt_pins = [_pin("t5", "1", "CAN_H", can_h), _pin("t5", "2", "CAN_L", can_l)] + [_pin("t5", str(i), f"GS_{i}", gs_in) for i in (3, 4, 5)]
        # (W01,W03) on CAN gives 4 moves / cost 1020; (W04,W05) on CAN gives 8 moves / cost 80.
        tp_map, weights = {1: "TP_EXP", 3: "TP_EXP", 4: "TP_CHEAP", 5: "TP_CHEAP"}, {1: 10, 2: 10, 3: 500, 4: 10, 5: 10}
        stock = HarnessTopologyV2(
            "H5_OBJ",
            (HarnessEndV2("A", "XH5-P", "XH-5", "host", "J1", 5), HarnessEndV2("B", "XH5-P", "XH-5", "target", "J1", 5)),
            tuple(ConductorV2(f"H5-W{i:02d}", (TerminalRef("A", str(i), "J1"), TerminalRef("B", str(i), "J1")), twisted_pair_group=tp_map.get(i), repin_cost_weight=weights[i]) for i in range(1, 6)),
        )
        ws = WorkspaceEvidenceV2(
            "snap-l3-obj", "synth",
            (_board("h5", "host", "XH5-H", host_pins), _board("t5", "daughter", "XH5-H", tgt_pins)),
            (hdr, hsg), (stock,), frozenset({"PWR", "GND"}), evidence_tier="synthetic_benchmark",
        )
        base_order = WorkOrderV2(
            "l3-obj-order", "h5", (TargetSpec("t5", "J1", "B"),),
            inventory_mode="specific", candidate_harnesses=("H5_OBJ",),
            movable_ends=frozenset({"A", "B"}), protected_signals=frozenset({"PWR", "GND"}),
        )
        for obj, exp_moves, exp_cost in (("min_moves", 4, 1020), ("min_cost", 8, 80)):
            ord_obj = replace(base_order, cost_model=CostModel(objective=obj))
            res = solve_v2(ws, ord_obj)
            self.assertEqual((res.verdict, res.solver_level, res.optimality_proven), ("REPIN", "L3", True))
            assert res.primary_solution is not None
            self.assertEqual((res.primary_solution.moved_terminals, res.primary_solution.total_cost), (exp_moves, exp_cost))
            self.assertTrue(recheck_v2(ws, ord_obj, res.primary_solution.candidate, res).passed)

    def test_y_branch_optimality_proven_false_and_explainer(self) -> None:
        ws, order = load_scenario("y_branch_dual_daughter")
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual(res.solver_level, "L3")
        self.assertFalse(res.budget_exhausted)
        self.assertFalse(res.optimality_proven)
        self.assertIn("optimality_proven=false", res.reason)
        self.assertIn("启发式", res.reason)

        proof = recheck_v2(ws, order, res.primary_solution.candidate if res.primary_solution else None, res)
        self.assertTrue(proof.passed)
        summary = render_engineering_summary(ws, order, res, proof)
        self.assertIn("optimality_proven=false", summary)
        self.assertIn("启发式", summary)
        self.assertNotIn("预算耗尽", summary)

        unsat_res = solve_v2(ws, replace(order, movable_ends=frozenset()))
        self.assertEqual(unsat_res.verdict, "UNSAT")
        self.assertFalse(unsat_res.budget_exhausted)
        self.assertFalse(unsat_res.optimality_proven)

    def test_cli_l3_node_budget_passthrough(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        sr_res, sr_proof = solve_and_recheck(ws, order, l3_node_budget=2)
        self.assertEqual(sr_res.verdict, "NEEDS_CONFIRMATION")
        self.assertTrue(sr_res.budget_exhausted)
        self.assertTrue(sr_proof.passed)

        with patch("harness.cli.cmd_review._load_workspace_source", return_value=(ws, order)):
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                rc_rev = cli_main(["review", "--l3-node-budget", "2", "--json"])
            self.assertEqual(rc_rev, EXIT_NEEDS_CONFIRMATION, err_buf.getvalue())
            d_rev = strict_json_object(out_buf.getvalue(), "cli-review-budget")
            self.assertEqual(d_rev["verdict"], "NEEDS_CONFIRMATION")
            self.assertTrue(d_rev["solve_result"]["budget_exhausted"])
            self.assertFalse(d_rev["solve_result"]["optimality_proven"])

            with TemporaryDirectory() as tmp:
                out_rep, err_rep = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out_rep), contextlib.redirect_stderr(err_rep):
                    rc_rep = cli_main(["report", "--out-dir", tmp, "--l3-node-budget", "50000", "--json"])
                self.assertEqual(rc_rep, EXIT_OK, err_rep.getvalue())
                d_rep = strict_json_object(out_rep.getvalue(), "cli-report-budget")
                self.assertEqual(d_rep["verdict"], "REPIN")


if __name__ == "__main__":
    unittest.main()
