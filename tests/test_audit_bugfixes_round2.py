"""Round-2 audit regressions: single-end Y guard, min_moves lexicographic weights, L3 host park, role strictness.

Each class documents the audited defect it protects. The P0 guard, L3 park ordering,
L3 host-only park, L1 composite dual weight and both role-table cases were observed to
fail on baseline 590c44d before the production fixes.
"""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from harness.contracts import (
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_REPIN_SINGLE_END,
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.evidence.role_inherit import apply_role_inheritance
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from harness.solver.common import move_cost_for_conductor
from harness.solver.electrical import evaluate_wiring_hazards
from tests._fuzz_helpers import (
    attr_gnd,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)

_PROTECTED = frozenset({"PWR", "GND"})


def _two_end_harness(
    harness_id: str,
    housing: str,
    circuits: int,
    wires: list[tuple[str, str, str, int, int]],
) -> HarnessTopologyV2:
    return HarnessTopologyV2(
        harness_id,
        (HarnessEndV2("A", housing, "", "HOST", "J1", circuits),
         HarnessEndV2("B", housing, "", "SUB", "J1", circuits)),
        tuple(
            ConductorV2(
                cid,
                (TerminalRef("A", host_cav, "J1"), TerminalRef("B", target_cav, "J1")),
                awg=awg,
                rated_current_ma=ma,
            )
            for cid, host_cav, target_cav, awg, ma in wires
        ),
    )


def _single_end_multi_target_fixture() -> tuple:
    hdr = make_spec("R2H2", "R2", "header", 2, "R2P2")
    hsg = make_spec("R2P2", "R2", "housing", 2, "R2H2")
    host = make_board("P0_HOST", "host", [make_board_conn("P0_HOST", "J1", "R2H2", [
        ("1", "5V", attr_pwr("source", 5000, 1000)),
        ("2", "GND", attr_gnd()),
    ])])
    good = make_board("P0_GOOD", "daughter", [make_board_conn("P0_GOOD", "J1", "R2H2", [
        ("1", "5V", attr_pwr("sink", 5000, 400)),
        ("2", "GND", attr_gnd()),
    ])])
    bad = make_board("P0_BAD", "daughter", [make_board_conn("P0_BAD", "J1", "R2H2", [
        ("1", "5V", attr_pwr("sink", 5000, 99999)),
        ("2", "GND", attr_gnd()),
    ])])
    stock = _two_end_harness("P0_H", "R2P2", 2, [
        ("W1", "1", "1", 20, 3000),
        ("W2", "2", "2", 20, 3000),
    ])
    ws = make_ws("snap-r2-p0", (host, good, bad), (hdr, hsg), (stock,), _PROTECTED)
    order = WorkOrderV2(
        "o-r2-p0",
        "P0_HOST",
        (TargetSpec("P0_GOOD", "J1", "B"), TargetSpec("P0_BAD", "J1", "B")),
        candidate_harnesses=("P0_H",),
        movable_ends=frozenset({"B"}),
    )
    return ws, order


def _true_y_branch_fixture() -> tuple:
    hdr4 = make_spec("R2Y4H", "R2Y", "header", 4, "R2Y4P")
    hsg4 = make_spec("R2Y4P", "R2Y", "housing", 4, "R2Y4H")
    hdr3 = make_spec("R2Y3H", "R2Y", "header", 3, "R2Y3P")
    hsg3 = make_spec("R2Y3P", "R2Y", "housing", 3, "R2Y3H")
    host = make_board("Y_HOST", "host", [make_board_conn("Y_HOST", "J1", "R2Y4H", [
        ("1", "5V", attr_pwr("source", 5000, 500)),
        ("2", "GND", attr_gnd()),
        ("3", "U1_TX", attr_uart("tx", "U1")),
        ("4", "U2_TX", attr_uart("tx", "U2")),
    ])])
    boards = [host]
    for board_id, bus in (("Y_D1", "U1"), ("Y_D2", "U2")):
        boards.append(make_board(board_id, "daughter", [make_board_conn(board_id, "J1", "R2Y3H", [
            ("1", "5V", attr_pwr("sink", 5000, 300)),
            ("2", "GND", attr_gnd()),
            ("3", "RX", attr_uart("rx", bus)),
        ])]))
    stock = HarnessTopologyV2(
        "Y_H",
        (
            HarnessEndV2("A", "R2Y4P", "", "Y_HOST", "J1", 4),
            HarnessEndV2("B1", "R2Y3P", "", "Y_D1", "J1", 3),
            HarnessEndV2("B2", "R2Y3P", "", "Y_D2", "J1", 3),
        ),
        (
            ConductorV2("W_PWR", (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"),
                                  TerminalRef("B2", "1", "J1")), awg=20, rated_current_ma=2000),
            ConductorV2("W_GND", (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"),
                                  TerminalRef("B2", "2", "J1")), awg=20, rated_current_ma=2000),
            ConductorV2("W_U1", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1")),
                        awg=24, rated_current_ma=1500),
            ConductorV2("W_U2", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "3", "J1")),
                        awg=24, rated_current_ma=1500),
        ),
    )
    ws = make_ws("snap-r2-y", tuple(boards), (hdr4, hsg4, hdr3, hsg3), (stock,), _PROTECTED)
    order = WorkOrderV2(
        "o-r2-y",
        "Y_HOST",
        (TargetSpec("Y_D1", "J1", "B1"), TargetSpec("Y_D2", "J1", "B2")),
        candidate_harnesses=("Y_H",),
        movable_ends=frozenset({"B1", "B2"}),
    )
    return ws, order


def _park_ordering_fixture() -> tuple:
    hdr = make_spec("RPG4H", "RPG", "header", 4, "RPG4P")
    hsg = make_spec("RPG4P", "RPG", "housing", 4, "RPG4H")
    host = make_board("RPG_HOST", "host", [make_board_conn("RPG_HOST", "J1", "RPG4H", [
        ("1", "5V", attr_pwr("source", 5000, 1000)),
        ("2", "GND", attr_gnd()),
        ("3", "GND", attr_gnd()),
        ("4", "GND", attr_gnd()),
    ])])
    target = make_board("RPG_TGT", "daughter", [make_board_conn("RPG_TGT", "J1", "RPG4H", [
        ("1", "5V", attr_pwr("sink", 5000, 400)),
        ("2", "GND", attr_gnd()),
        ("3", "GND", attr_gnd()),
        ("4", "GND", attr_gnd()),
    ])])
    stock = HarnessTopologyV2(
        "RPG_H",
        (HarnessEndV2("A", "RPG4P", "", "RPG_HOST", "J1", 4),
         HarnessEndV2("B", "RPG4P", "", "RPG_TGT", "J1", 4)),
        (
            ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "1", "J1")),
                        awg=20, rated_current_ma=3000),
            ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "2", "J1")),
                        awg=26, rated_current_ma=1500),
            ConductorV2("W3", (TerminalRef("A", "4", "J1"), TerminalRef("B", "4", "J1")),
                        awg=22, rated_current_ma=3000),
        ),
    )
    ws = make_ws("snap-r2-park", (host, target), (hdr, hsg), (stock,), frozenset({"PWR"}))
    order = WorkOrderV2(
        "o-r2-park",
        "RPG_HOST",
        (TargetSpec("RPG_TGT", "J1", "B"),),
        candidate_harnesses=("RPG_H",),
        movable_ends=frozenset({"A", "B"}),
        protected_signals=frozenset({"PWR"}),
        locks=(LockConstraint(kind="empty", end_id="B", cavities=("2",)),),
        allow_park_wire=True,
        cost_model=CostModel(repin_default_cost=10, park_wire_cost=500, objective="min_moves"),
    )
    return ws, order


def _l1_nonuniform_fixture() -> tuple:
    hdr = make_spec("RL3H", "RL", "header", 3, "RL3P")
    hsg = make_spec("RL3P", "RL", "housing", 3, "RL3H")
    host = make_board("RL_HOST", "host", [make_board_conn("RL_HOST", "J1", "RL3H", [
        ("1", "UTX", attr_uart("tx", "U0")),
        ("2", "URX", attr_uart("rx", "U0")),
        ("3", "GND", attr_gnd()),
    ])])
    target = make_board("RL_TGT", "daughter", [make_board_conn("RL_TGT", "J1", "RL3H", [
        ("1", "URX", attr_uart("rx", "U0")),
        ("2", "UTX", attr_uart("tx", "U0")),
        ("3", "GND", attr_gnd()),
    ])])
    stock = HarnessTopologyV2(
        "RL_H",
        (HarnessEndV2("A", "RL3P", "", "RL_HOST", "J1", 3),
         HarnessEndV2("B", "RL3P", "", "RL_TGT", "J1", 3)),
        (
            ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "2", "J1")),
                        awg=22, rated_current_ma=3000, repin_cost_weight=100),
            ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "1", "J1")),
                        awg=22, rated_current_ma=3000, repin_cost_weight=10),
            ConductorV2("W3", (TerminalRef("A", "3", "J1"), TerminalRef("B", "3", "J1")),
                        awg=22, rated_current_ma=3000, repin_cost_weight=100),
        ),
    )
    ws = make_ws("snap-r2-l1", (host, target), (hdr, hsg), (stock,), _PROTECTED)
    order = WorkOrderV2(
        "o-r2-l1",
        "RL_HOST",
        (TargetSpec("RL_TGT", "J1", "B"),),
        candidate_harnesses=("RL_H",),
        movable_ends=frozenset({"B"}),
        cost_model=CostModel(repin_default_cost=100, objective="min_moves"),
    )
    return ws, order


def _l2_nonuniform_fixture() -> tuple:
    hdr = make_spec("RL2H4", "RL2", "header", 3, "RL2P3")
    hsg = make_spec("RL2P3", "RL2", "housing", 3, "RL2H4")
    host = make_board("L2_HOST", "host", [make_board_conn("L2_HOST", "J1", "RL2H4", [
        ("1", "UTX", attr_uart("tx", "U0")),
        ("2", "GND", attr_gnd()),
    ])])
    target = make_board("L2_TGT", "daughter", [make_board_conn("L2_TGT", "J1", "RL2H4", [
        ("1", "URX", attr_uart("rx", "U0")),
        ("2", "GND", attr_gnd()),
        ("3", "GND", attr_gnd()),
    ])])
    stock = HarnessTopologyV2(
        "L2_H",
        (HarnessEndV2("A", "RL2P3", "", "L2_HOST", "J1", 3),
         HarnessEndV2("B", "RL2P3", "", "L2_TGT", "J1", 3)),
        (
            ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "2", "J1")),
                        awg=22, rated_current_ma=3000),
            ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "3", "J1")),
                        awg=22, rated_current_ma=3000),
        ),
    )
    ws = make_ws("snap-r2-l2", (host, target), (hdr, hsg), (stock,), _PROTECTED)
    order = WorkOrderV2(
        "o-r2-l2",
        "L2_HOST",
        (TargetSpec("L2_TGT", "J1", "B"),),
        candidate_harnesses=("L2_H",),
        movable_ends=frozenset({"A", "B"}),
        protected_signals=frozenset({"PWR"}),
        cost_model=CostModel(
            repin_default_cost=100,
            end_weights=(("A", 100), ("B", 1)),
            objective="min_moves",
        ),
    )
    return ws, order


def _host_only_park_fixture() -> tuple:
    hdr = make_spec("RH2H", "RH", "header", 2, "RH2P", max_crimps=2)
    hsg = make_spec("RH2P", "RH", "housing", 2, "RH2H", max_crimps=2)
    host = make_board("RH_HOST", "host", [make_board_conn("RH_HOST", "J1", "RH2H", [
        ("1", "5V", attr_pwr("source", 5000, 1000)),
        ("2", "UTX", attr_uart("tx", "U1")),
    ])])
    target = make_board("RH_TGT", "daughter", [make_board_conn("RH_TGT", "J1", "RH2H", [
        ("1", "5V", attr_pwr("sink", 5000, 400)),
    ])])
    stock = _two_end_harness("RH_H", "RH2P", 2, [
        ("W1", "1", "1", 20, 3000),
        ("W2", "1", "2", 22, 3000),
    ])
    ws = make_ws("snap-r2-host-park", (host, target), (hdr, hsg), (stock,), _PROTECTED)
    order = WorkOrderV2(
        "o-r2-host-park",
        "RH_HOST",
        (TargetSpec("RH_TGT", "J1", "B"),),
        candidate_harnesses=("RH_H",),
        movable_ends=frozenset({"A"}),
        allow_park_wire=True,
        protected_signals=frozenset(),
        cost_model=CostModel(repin_default_cost=10, park_wire_cost=500, objective="min_moves"),
    )
    return ws, order


class SingleEndMultiTargetJointHazardTests(unittest.TestCase):
    """P0: a single end_id with several target boards is not a Y branch."""

    def test_good_board_stays_compatible_and_bad_board_reports_once(self) -> None:
        ws, order = _single_end_multi_target_fixture()
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "UNSAT", result.reason)

        before = {hazard.board_id: hazard for hazard in result.before_hazards}
        self.assertTrue(before["P0_GOOD"].compatible, before["P0_GOOD"].findings)
        self.assertFalse(before["P0_BAD"].compatible)
        good_codes = [f.code for f in before["P0_GOOD"].findings]
        bad_codes = [f.code for f in before["P0_BAD"].findings]
        self.assertNotIn("CURRENT_CAPACITY_EXCEEDED", good_codes)
        self.assertEqual(bad_codes.count("CURRENT_CAPACITY_EXCEEDED"), 1, bad_codes)

        proof = recheck_v2(ws, order, None, result)
        self.assertTrue(proof.passed, proof.detail)
        checked = {hazard.board_id: hazard for hazard in proof.before_hazards}
        self.assertTrue(checked["P0_GOOD"].compatible, checked["P0_GOOD"].findings)
        self.assertFalse(checked["P0_BAD"].compatible)

    def test_true_two_end_y_branch_joint_overload_is_still_detected(self) -> None:
        ws, order = _true_y_branch_fixture()
        hazards = evaluate_wiring_hazards(ws, order, ws.inventory[0])
        self.assertEqual(len(hazards), 2)
        joint_codes = {"CURRENT_CAPACITY_EXCEEDED", "POWER_SOURCE_CURRENT_INSUFFICIENT"}
        for hazard in hazards:
            self.assertFalse(hazard.compatible)
            self.assertTrue(joint_codes & {f.code for f in hazard.findings})


class MinMovesParkOrderingTests(unittest.TestCase):
    """P1: a single cheap repin must outrank an expensive target-end park."""

    def test_l3_prefers_one_cheap_repin_over_expensive_park(self) -> None:
        ws, order = _park_ordering_fixture()
        result = solve_v2(ws, order)
        self.assertEqual((result.verdict, result.solver_level), ("REPIN", "L3"), result.reason)
        solution = result.primary_solution
        self.assertIsNotNone(solution)
        assert solution is not None
        self.assertEqual(solution.action_tier, ACTION_TIER_REPIN_SINGLE_END)
        self.assertEqual((solution.moved_terminals, solution.total_cost), (1, 10))
        self.assertFalse(any(move.action == "park" for move in solution.moves), solution.moves)
        w2_terms = {t.end_id: t for t in solution.candidate.topology.conductor_map()["W2"].terminals}
        self.assertEqual(w2_terms["B"].cavity_id, "3")
        self.assertFalse(w2_terms["B"].parked)
        proof = recheck_v2(ws, order, solution.candidate, result)
        self.assertTrue(proof.passed, proof.detail)
        self.assertEqual(proof.cost_verified, 10)


class MinMovesLexicographicWeightTests(unittest.TestCase):
    """P1: min_moves must minimize repinned terminals before total weighted cost."""

    def test_l1_composite_dual_weight_and_recheck(self) -> None:
        ws, order = _l1_nonuniform_fixture()
        result = solve_v2(ws, order)
        self.assertEqual((result.verdict, result.solver_level), ("REPIN", "L1"), result.reason)
        solution = result.primary_solution
        self.assertIsNotNone(solution)
        assert solution is not None
        self.assertEqual((solution.moved_terminals, solution.total_cost), (2, 110))
        certificate = solution.dual_certificate
        self.assertIsNotNone(certificate)
        assert certificate is not None
        stock = ws.inventory[0]
        unit_costs = [move_cost_for_conductor(order.cost_model, c, "B") for c in stock.conductors]
        big = 1 + sum(unit_costs)
        self.assertEqual(certificate.objective_value, 2 * big + 110)
        proof = recheck_v2(ws, order, solution.candidate, result)
        self.assertTrue(proof.passed, proof.detail)
        self.assertTrue(proof.dual_verified)

    def test_l2_nonuniform_weights_return_fewest_moves_and_recheck(self) -> None:
        ws, order = _l2_nonuniform_fixture()
        result = solve_v2(ws, order)
        self.assertEqual((result.verdict, result.solver_level), ("REPIN", "L2"), result.reason)
        solution = result.primary_solution
        self.assertIsNotNone(solution)
        assert solution is not None
        self.assertEqual((solution.moved_terminals, solution.total_cost), (1, 1))
        self.assertTrue(recheck_v2(ws, order, solution.candidate, result).passed)


class L3HostOnlyParkTests(unittest.TestCase):
    """P2: host-only-movable orders must be able to park the host terminal."""

    def test_host_terminal_is_parked_and_rechecks(self) -> None:
        ws, order = _host_only_park_fixture()
        result = solve_v2(ws, order)
        self.assertEqual((result.verdict, result.solver_level), ("REPIN", "L3"), result.reason)
        solution = result.primary_solution
        self.assertIsNotNone(solution)
        assert solution is not None
        self.assertEqual(solution.action_tier, ACTION_TIER_ADD_OR_PARK_WIRE)
        self.assertEqual((solution.moved_terminals, solution.total_cost), (0, 500))
        parks = [(m.conductor_id, m.end_id) for m in solution.moves if m.action == "park"]
        self.assertEqual(parks, [("W2", "A")])
        w2_a = next(t for t in solution.candidate.topology.conductor_map()["W2"].terminals if t.end_id == "A")
        self.assertTrue(w2_a.parked)
        self.assertTrue(recheck_v2(ws, order, solution.candidate, result).passed)


_ROLE_COLUMNS = (
    "connector_ref", "cavity", "net_name", "device_pins", "series_components",
    "protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma",
    "signal", "notes", "confirm_status",
)


def _role_row(**overrides: str) -> dict[str, str]:
    row = {
        "connector_ref": "J1", "cavity": "2", "net_name": "SIG_A", "device_pins": "U1.1",
        "series_components": "", "protocol": "UART", "role": "tx", "voltage_nom_mv": "3300",
        "max_tolerant_mv": "3600", "current_ma": "20", "signal": "TX", "notes": "",
        "confirm_status": "SUGGESTED_CONFIRM",
    }
    row.update(overrides)
    return row


def _write_roles(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(_ROLE_COLUMNS), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


class RoleInheritanceStrictnessTests(unittest.TestCase):
    """P2: series components are part of the identity and empty device pins are never inherited."""

    def test_series_components_change_blocks_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "prev.csv"
            _write_roles(previous, [_role_row(confirm_status="CONFIRMED", series_components="R1=10k")])
            current = [_role_row(confirm_status="TODO", protocol="TODO", role="TODO",
                                 series_components="R1=4k7")]
            result = apply_role_inheritance(current, prev_roles_csv=previous, prev_board_label="revA")
            self.assertEqual((result.inherited_count, result.changed_count), (0, 1))
            self.assertEqual(result.rows[0]["confirm_status"], "TODO")
            self.assertNotIn("inherited_from=", result.rows[0]["notes"])

    def test_both_empty_device_pins_are_not_inherited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "prev.csv"
            _write_roles(previous, [_role_row(confirm_status="CONFIRMED", device_pins="")])
            current = [_role_row(confirm_status="TODO", protocol="TODO", role="TODO", device_pins="")]
            result = apply_role_inheritance(current, prev_roles_csv=previous, prev_board_label="revA")
            self.assertEqual(result.inherited_count, 0)
            self.assertEqual(result.rows[0]["confirm_status"], "TODO")
            self.assertNotIn("inherited_from=", result.rows[0]["notes"])

if __name__ == "__main__":
    unittest.main()
