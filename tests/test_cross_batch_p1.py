"""P1 cross-batch regressions: mixed-sign tolerance, host-move park, Y add-wire, duplicate S1."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from harness.contracts import (
    BoardPinV2,
    ConductorV2,
    CostModel,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.evidence.role_checks import check_voltage_tolerance
from harness.evidence.role_confirm import confirm_board_roles
from harness.io_utils import ConfirmationRequiredV2
from harness.recheck import recheck_v2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import solve_v2
from harness.solver.net_eval import evaluate_net_compatibility
from tests._fuzz_helpers import (
    attr_gnd,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)

_HEADER = (
    "connector_ref,cavity,net_name,protocol,role,voltage_nom_mv,max_tolerant_mv,current_ma,"
    "signal,notes,confirm_status\n"
)


def _write_roles(tmp: Path, rows: list[str]) -> Path:
    roles = tmp / "roles_p1.csv"
    roles.write_text(_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    return roles


class MixedSignToleranceTests(unittest.TestCase):
    """U6: opposite-sign nominal/tolerance is rejected instead of silently accepted."""

    def test_opposite_sign_tolerance_is_rejected(self) -> None:
        for nom, tol in ((3300, -6000), (-5000, 6000)):
            with self.subTest(nom=nom, tol=tol), tempfile.TemporaryDirectory() as tmp:
                roles = _write_roles(Path(tmp), ["J1,1,RAIL,PWR,TODO,TODO,TODO,TODO,,,SUGGESTED_CONFIRM"])
                with self.assertRaises(ConfirmationRequiredV2) as ctx:
                    confirm_board_roles(
                        roles_path=roles,
                        confirmations=[{
                            "connector_ref": "J1", "pin": "1", "role": "source",
                            "voltage_nom_mv": nom, "max_tolerant_mv": tol, "current_ma": 100,
                        }],
                    )
                self.assertEqual(ctx.exception.issue.code, "INVALID_ATTRIBUTE")

    def test_zero_tolerance_on_negative_rail_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            roles = _write_roles(Path(tmp), ["J1,1,RAIL,PWR,TODO,TODO,TODO,TODO,,,SUGGESTED_CONFIRM"])
            res = confirm_board_roles(
                roles_path=roles,
                confirmations=[{
                    "connector_ref": "J1", "pin": "1", "role": "source",
                    "voltage_nom_mv": -5000, "max_tolerant_mv": 0, "current_ma": 100,
                }],
            )
            self.assertTrue(res["ok"], res)
            self.assertIn("-5000", roles.read_text(encoding="utf-8"))

    def test_zero_tolerance_on_positive_rail_is_rejected(self) -> None:
        # 0 V (GND-like) and negative rails still treat max_tolerant_mv=0 as "unspecified".
        check_voltage_tolerance(0, 0, loc="GND.1")
        check_voltage_tolerance(-5000, 0, loc="PWR.2")
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            check_voltage_tolerance(3300, 0, loc="PWR.3")
        self.assertEqual(ctx.exception.issue.code, "INVALID_ATTRIBUTE")

        # End-to-end: the confirmation path must reject positive rails with zero tolerance.
        with tempfile.TemporaryDirectory() as tmp:
            roles = _write_roles(Path(tmp), ["J1,1,RAIL,PWR,TODO,TODO,TODO,TODO,,,SUGGESTED_CONFIRM"])
            with self.assertRaises(ConfirmationRequiredV2) as e2e_ctx:
                confirm_board_roles(
                    roles_path=roles,
                    confirmations=[{
                        "connector_ref": "J1", "pin": "1", "role": "source",
                        "voltage_nom_mv": 3300, "max_tolerant_mv": 0, "current_ma": 100,
                    }],
                )
            self.assertEqual(e2e_ctx.exception.issue.code, "INVALID_ATTRIBUTE")


class HostMoveParkTests(unittest.TestCase):
    """U7: park target terminal while moving the host terminal to a legal cavity."""

    def test_l3_parks_target_after_moving_host_terminal(self) -> None:
        hdr = make_spec("H4", "XH", "header", 4, "P4")
        hsg = make_spec("P4", "XH", "housing", 4, "H4")
        host = make_board("HOST", "host", [make_board_conn("HOST", "J1", "H4", [
            ("1", "HTX", attr_uart("tx", "U1")),
            ("2", "GND", attr_gnd()),
            ("3", "HTX2", attr_uart("tx", "U2")),
            ("4", "GND2", attr_gnd()),
        ])])
        target = make_board("TGT", "daughter", [
            make_board_conn("TGT", "J1", "H4", [("2", "GND", attr_gnd())]),
        ])
        stock = HarnessTopologyV2(
            "H4_MIX",
            (HarnessEndV2("A", "P4", "XH-4", "HOST", "J1", 4),
             HarnessEndV2("B", "P4", "XH-4", "TGT", "J1", 4)),
            (
                ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "1", "J1")),
                            awg=26, rated_current_ma=1500),
                ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "2", "J1")),
                            awg=20, rated_current_ma=3000),
            ),
        )
        ws = make_ws("snap-p1-park", (host, target), (hdr, hsg), (stock,))
        order = WorkOrderV2(
            "p1-park", "HOST", (TargetSpec("TGT", "J1", "B"),),
            host_end_id="A", candidate_harnesses=("H4_MIX",),
            movable_ends=frozenset({"A", "B"}),
            locks=(LockConstraint(kind="empty", end_id="A", cavities=("1",)),),
            allow_park_wire=True, cost_model=CostModel(park_wire_cost=200, objective="min_moves"),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN", res.reason)
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        w1 = {t.end_id: (t.cavity_id, t.parked) for t in sol.candidate.topology.conductor_map()["W1"].terminals}
        self.assertEqual(w1, {"A": ("3", False), "B": ("1", True)})
        self.assertTrue(recheck_v2(ws, order, sol.candidate, res).passed)

    def test_l2_park_falls_back_to_l3_for_host_move(self) -> None:
        hdr = make_spec("H4", "XH", "header", 4, "P4")
        hsg = make_spec("P4", "XH", "housing", 4, "H4")
        host = make_board("HOST", "host", [make_board_conn("HOST", "J1", "H4", [
            ("1", "HTX", attr_uart("tx", "U1")),
            ("2", "GND", attr_gnd()),
            ("3", "HTX2", attr_uart("tx", "U2")),
            ("4", "GND2", attr_gnd()),
        ])])
        target = make_board("TGT", "daughter", [
            make_board_conn("TGT", "J1", "H4", [("2", "GND", attr_gnd())]),
        ])
        stock = HarnessTopologyV2(
            "H4_UNI",
            (HarnessEndV2("A", "P4", "XH-4", "HOST", "J1", 4),
             HarnessEndV2("B", "P4", "XH-4", "TGT", "J1", 4)),
            (
                ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "1", "J1")),
                            awg=20, rated_current_ma=3000),
                ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "2", "J1")),
                            awg=20, rated_current_ma=3000),
            ),
        )
        ws = make_ws("snap-p1-park-l2", (host, target), (hdr, hsg), (stock,))
        order = WorkOrderV2(
            "p1-park-l2", "HOST", (TargetSpec("TGT", "J1", "B"),),
            host_end_id="A", candidate_harnesses=("H4_UNI",),
            movable_ends=frozenset({"A", "B"}),
            locks=(LockConstraint(kind="empty", end_id="A", cavities=("1",)),),
            allow_park_wire=True, cost_model=CostModel(park_wire_cost=200, objective="min_moves"),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN", res.reason)
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        w1 = {t.end_id: (t.cavity_id, t.parked) for t in sol.candidate.topology.conductor_map()["W1"].terminals}
        self.assertEqual(w1, {"A": ("3", False), "B": ("1", True)})
        self.assertTrue(recheck_v2(ws, order, sol.candidate, res).passed)


class YAddWireDowngradeTests(unittest.TestCase):
    """U8: Y-branch + allow_add_wire must downgrade instead of returning a silent UNSAT."""

    def _y_missing_wire(self) -> tuple:
        hdr4 = make_spec("Z4H", "ZH", "header", 4, "Z4P")
        hsg4 = make_spec("Z4P", "ZH", "housing", 4, "Z4H")
        hdr3 = make_spec("Z3H", "ZH", "header", 3, "Z3P")
        hsg3 = make_spec("Z3P", "ZH", "housing", 3, "Z3H")
        host = make_board("ZH", "host", [make_board_conn("ZH", "J1", "Z4H", [
            ("1", "5V", attr_pwr("source", 5000, 3000)),
            ("2", "GND", attr_gnd()),
            ("3", "TX0", attr_uart("tx", "U0", 1800)),
            ("4", "TX1", attr_uart("tx", "U1", 1800)),
        ])])
        d1 = make_board("ZD1", "daughter", [make_board_conn("ZD1", "J1", "Z3H", [
            ("1", "5V", attr_pwr("sink", 5000, 500)),
            ("2", "GND", attr_gnd()),
            ("3", "RX0", attr_uart("rx", "U0", 1800)),
        ])])
        d2 = make_board("ZD2", "daughter", [make_board_conn("ZD2", "J1", "Z3H", [
            ("1", "5V", attr_pwr("sink", 5000, 500)),
            ("2", "GND", attr_gnd()),
            ("3", "RX1", attr_uart("rx", "U1", 1800)),
        ])])
        stock = HarnessTopologyV2("HZ", (
            HarnessEndV2("A", "Z4P", "ZH-4", "ZH", "J1", 4),
            HarnessEndV2("B1", "Z3P", "ZH-3", "ZD1", "J1", 3),
            HarnessEndV2("B2", "Z3P", "ZH-3", "ZD2", "J1", 3),
        ), (
            ConductorV2("W_PWR", (TerminalRef("A", "1"), TerminalRef("B1", "1"), TerminalRef("B2", "1")),
                        awg=20, rated_current_ma=2000),
            ConductorV2("W_GND", (TerminalRef("A", "2"), TerminalRef("B1", "2"), TerminalRef("B2", "2")),
                        awg=20, rated_current_ma=2000),
            ConductorV2("W_TX0", (TerminalRef("A", "3"), TerminalRef("B1", "3")), awg=24, rated_current_ma=1500),
        ))
        return make_ws("snap-p1-y", (host, d1, d2), (hdr4, hsg4, hdr3, hsg3), (stock,)), stock

    def test_y_branch_add_wire_downgrades_to_needs_confirmation(self) -> None:
        ws, stock = self._y_missing_wire()
        order = WorkOrderV2(
            "p1-y-add", "ZH",
            (TargetSpec("ZD1", "J1", "B1"), TargetSpec("ZD2", "J1", "B2")),
            host_end_id="A", candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"B1", "B2"}), allow_add_wire=True,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION", res.reason)
        self.assertIsNone(res.primary_solution)
        self.assertTrue(any(i.code == "L3_ADD_WIRE_UNSUPPORTED" for i in res.issues), res.issues)
        self.assertTrue(recheck_v2(ws, order, None, res).passed)


class LogicDuplicateTests(unittest.TestCase):
    """U12: a net matching both under-voltage and multi-driver conditions reports one S1 finding."""

    def _pin(self, board_id: str, role: str, nom_mv: int, direction: str) -> BoardPinV2:
        attr = ElectricalAttr(
            bus_group="UART0", protocol="UART", role=role, voltage_nom_mv=nom_mv,
            isolation_domain="ISO0", signal_name="UART_TX", direction=direction,
        )
        return BoardPinV2(board_id, "J1", "1", "1", "UART_TX", attr)

    def test_duplicate_logic_level_mismatch_is_deduplicated(self) -> None:
        pins = (
            self._pin("A", "tx", 1800, "out"),
            self._pin("B", "tx", 3300, "out"),
            self._pin("C", "rx", 3300, "in"),
        )
        solver = [f.code for f in evaluate_net_compatibility(pins, board_id="C")]
        recheck = [f.code for f in _rc_audit_merged_net(pins, (), board_id="C")]
        self.assertEqual(solver.count("LOGIC_LEVEL_MISMATCH"), 1, solver)
        self.assertEqual(recheck.count("LOGIC_LEVEL_MISMATCH"), 1, recheck)


if __name__ == "__main__":
    unittest.main()
