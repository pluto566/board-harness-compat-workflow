"""Regression tests for audit findings B1 (bidirectional/fan-out logic level) and B6 (negative rails)."""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path

from harness.contracts import BoardPinV2, ElectricalAttr
from harness.evidence.role_confirm import confirm_board_roles
from harness.io_utils import ConfirmationRequiredV2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver.net_eval import evaluate_net_compatibility

_HEADER = (
    "connector_ref,cavity,net_name,protocol,role,voltage_nom_mv,max_tolerant_mv,current_ma,"
    "signal,notes,confirm_status\n"
)


def _pin(
    board_id: str, net_name: str, *, protocol: str, role: str, nom_mv: int,
    direction: str, max_tolerant_mv: int | None = None,
) -> BoardPinV2:
    attr = ElectricalAttr(
        bus_group=f"{protocol}0", protocol=protocol, role=role,
        voltage_nom_mv=nom_mv, max_tolerant_mv=max_tolerant_mv,
        isolation_domain="ISO0", signal_name=net_name, direction=direction,
    )
    return BoardPinV2(board_id, "J1", "1", "1", net_name, attr)


def _codes(pins: tuple[BoardPinV2, ...]) -> tuple[list[str], list[str]]:
    solver = [f.code for f in evaluate_net_compatibility(pins, board_id="SUB")]
    recheck = [f.code for f in _rc_audit_merged_net(pins, (), board_id="SUB")]
    return solver, recheck


class BusLogicLevelRegressionTests(unittest.TestCase):
    """B1: I2C/bidir and one-to-many fan-out must not silently miss S1 logic-level mismatches."""

    def test_i2c_18v_to_33v_without_tolerance_flags_mismatch_in_solver_and_recheck(self) -> None:
        pins = (
            _pin("MAIN", "I2C0_SDA", protocol="I2C", role="sda", nom_mv=1800, direction="bidir"),
            _pin("SUB", "I2C0_SDA", protocol="I2C", role="sda", nom_mv=3300, direction="bidir"),
        )
        solver, recheck = _codes(pins)
        self.assertEqual(solver.count("LOGIC_LEVEL_MISMATCH"), 1, solver)
        self.assertEqual(recheck.count("LOGIC_LEVEL_MISMATCH"), 1, recheck)
        self.assertEqual(sorted(solver), sorted(recheck))

    def test_uart_18v_tx_fanout_to_18v_and_33v_rx_flags_mismatch_in_solver_and_recheck(self) -> None:
        pins = (
            _pin("MAIN", "UART_TX", protocol="UART", role="tx", nom_mv=1800, direction="out"),
            _pin("SUB_A", "UART_TX", protocol="UART", role="rx", nom_mv=1800, direction="in"),
            _pin("SUB_B", "UART_TX", protocol="UART", role="rx", nom_mv=3300, direction="in"),
        )
        solver, recheck = _codes(pins)
        self.assertEqual(solver.count("LOGIC_LEVEL_MISMATCH"), 1, solver)
        self.assertEqual(recheck.count("LOGIC_LEVEL_MISMATCH"), 1, recheck)
        self.assertEqual(sorted(solver), sorted(recheck))

    def test_overvoltage_injection_suppresses_bus_level_duplicate(self) -> None:
        pins = (
            _pin("MAIN", "I2C0_SDA", protocol="I2C", role="sda", nom_mv=1800, direction="bidir", max_tolerant_mv=2800),
            _pin("SUB", "I2C0_SDA", protocol="I2C", role="sda", nom_mv=3300, direction="bidir"),
        )
        solver, recheck = _codes(pins)
        self.assertIn("OVERVOLTAGE_INJECTION", solver)
        self.assertIn("OVERVOLTAGE_INJECTION", recheck)
        self.assertNotIn("LOGIC_LEVEL_MISMATCH", solver)
        self.assertNotIn("LOGIC_LEVEL_MISMATCH", recheck)


class NegativeRailConfirmationTests(unittest.TestCase):
    """B6: negative rails must be confirmable and max_tolerant must not be auto-filled from nominal."""

    def _write_roles(self, tmp: Path, rows: list[str]) -> Path:
        roles = tmp / "roles_rail.csv"
        roles.write_text(_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
        return roles

    def _read_rows(self, roles: Path) -> dict[str, dict[str, str]]:
        reader = csv.DictReader(io.StringIO(roles.read_text(encoding="utf-8"), newline=""))
        return {row["cavity"]: row for row in reader}

    def test_confirm_negative_rail_and_keep_signal_tolerance_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            roles = self._write_roles(Path(tmp), [
                "J1,1,VNEG,PWR,TODO,TODO,TODO,TODO,,,SUGGESTED_CONFIRM",
                "J1,2,SIG,UART,tx,TODO,TODO,TODO,,,SUGGESTED_CONFIRM",
            ])
            res = confirm_board_roles(
                roles_path=roles,
                confirmations=[
                    {
                        "connector_ref": "J1", "pin": "1", "role": "source",
                        "voltage_nom_mv": -5000, "max_tolerant_mv": -6000, "current_ma": 120,
                    },
                    {"connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 3300},
                ],
            )
            self.assertTrue(res["ok"], res)
            rows = self._read_rows(roles)
            self.assertEqual(rows["1"]["voltage_nom_mv"], "-5000")
            self.assertEqual(rows["1"]["max_tolerant_mv"], "-6000")
            self.assertEqual(rows["1"]["confirm_status"], "CONFIRMED")
            self.assertEqual(rows["2"]["voltage_nom_mv"], "3300")
            self.assertEqual(rows["2"]["max_tolerant_mv"], "")
            self.assertTrue(any("max_tolerant_mv" in warn for warn in res["warnings"]), res["warnings"])

    def test_pwr_without_explicit_voltage_nom_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            roles = self._write_roles(Path(tmp), ["J1,1,VUNKNOWN,PWR,TODO,TODO,TODO,TODO,,,SUGGESTED_CONFIRM"])
            before = roles.read_bytes()
            with self.assertRaises(ConfirmationRequiredV2) as ctx:
                confirm_board_roles(
                    roles_path=roles,
                    confirmations=[{"connector_ref": "J1", "pin": "1", "role": "source", "current_ma": 100}],
                )
            self.assertEqual(ctx.exception.issue.code, "EXPLICIT_CONFIRMATION_REQUIRED")
            self.assertIn("voltage_nom_mv", ctx.exception.issue.detail)
            self.assertEqual(roles.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
