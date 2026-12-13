"""Regression tests for five audited bugs plus the JLCEDA multi-pad net-conflict guard.

Each test was written before the corresponding production fix and observed to fail
(or raise) on baseline eb16c1c for the expected reason.
"""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.adapters.jlceda_v2 import JlcedaV2Adapter
from harness.cli import EXIT_NEEDS_CONFIRMATION, main as cli_main
from harness.contracts import (
    ACTION_TIER_REUSE,
    CandidateWiringV2,
    ConductorV2,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.evidence.role_inference import infer_power_rail, parse_power_rail_mv
from harness.io_utils import ConfirmationRequiredV2
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.solver import solve_v2
from tests._fuzz_helpers import (
    attr_gnd,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)

ROOT = Path(__file__).resolve().parents[1]
MAIN_A_EXPORT = ROOT / "exports" / "mainA"
SUB_B0_EXPORT = ROOT / "exports" / "subB0"
SUB_B1_EXPORT = ROOT / "exports" / "subB1"
_PROTECTED = frozenset({"PWR", "GND"})


def _harness(
    harness_id: str,
    housing_part: str,
    circuits: int,
    wires: list[tuple[str, str, str, int, int]],
) -> HarnessTopologyV2:
    ends = (HarnessEndV2("A", housing_part, "", "HOST", "J1", circuits),
            HarnessEndV2("B", housing_part, "", "SUB", "J1", circuits))
    conductors = tuple(
        ConductorV2(
            cid,
            (TerminalRef("A", ca, "J1"), TerminalRef("B", cb, "J1")),
            awg=awg,
            rated_current_ma=ma,
        )
        for cid, ca, cb, awg, ma in wires
    )
    return HarnessTopologyV2(harness_id, ends, conductors)


def _pure_power_workspace(*, with_gnd_wire: bool):
    header = make_spec("PPWR_H2", "PPWR", "header", 2, "PPWR_P2")
    housing = make_spec("PPWR_P2", "PPWR", "housing", 2, "PPWR_H2")
    host = make_board(
        "power_host", "host", [make_board_conn("power_host", "J1", "PPWR_H2", [
            ("1", "24V", attr_pwr("source", 24000, 1000)),
            ("2", "GND", attr_gnd()),
        ])],
    )
    target = make_board(
        "power_target", "daughter", [make_board_conn("power_target", "J1", "PPWR_H2", [
            ("1", "24V", attr_pwr("sink", 24000, 500)),
            ("2", "GND", attr_gnd()),
        ])],
    )
    wires = [("W1", "1", "1", 20, 3000)]
    if with_gnd_wire:
        wires.append(("W2", "2", "2", 20, 3000))
    stock = _harness("PPWR_H", "PPWR_P2", 2, wires)
    workspace = make_ws("snap-pure-power", (host, target), (header, housing), (stock,), _PROTECTED)
    return workspace, stock


def _forge_pass(stock: HarnessTopologyV2, workspace, order: WorkOrderV2) -> tuple[CandidateWiringV2, SolveResultV2]:
    candidate = CandidateWiringV2(workspace.snapshot_id, stock.harness_id, stock, (), order.order_id)
    solution = SolveSolutionV2(1, stock.harness_id, "PASS", ACTION_TIER_REUSE, 0, 0, 0, candidate, ())
    result = SolveResultV2(verdict="PASS", snapshot_id=workspace.snapshot_id, order_id=order.order_id,
                           solver_level="L1", solutions=(solution,))
    return candidate, result


class PurePowerCommonGroundTests(unittest.TestCase):
    """Bug 1: a wired PWR domain must require a connected GND return."""

    def test_power_only_wire_without_gnd_flags_missing_common_ground_in_solver_and_recheck(self) -> None:
        workspace, stock = _pure_power_workspace(with_gnd_wire=False)
        order = WorkOrderV2("o-pure-power", "power_host", (TargetSpec("power_target", "J1", "B"),),
                            candidate_harnesses=(stock.harness_id,), movable_ends=frozenset({"B"}))

        result = solve_v2(workspace, order)
        self.assertEqual(result.verdict, "UNSAT", result.reason)
        hazard_codes = {f.code for h in result.before_hazards for f in h.findings}
        self.assertIn("MISSING_COMMON_GROUND", hazard_codes)

        candidate, forged = _forge_pass(stock, workspace, order)
        with self.assertRaisesRegex(RecheckErrorV2, "MISSING_COMMON_GROUND"):
            recheck_v2(workspace, order, candidate, forged)

    def test_grounded_power_pair_still_passes_both_sides(self) -> None:
        workspace, stock = _pure_power_workspace(with_gnd_wire=True)
        order = WorkOrderV2("o-pure-power-good", "power_host", (TargetSpec("power_target", "J1", "B"),),
                            candidate_harnesses=(stock.harness_id,), movable_ends=frozenset({"B"}))

        result = solve_v2(workspace, order)
        self.assertEqual(result.verdict, "PASS", result.reason)
        self.assertIsNotNone(result.primary_solution)
        assert result.primary_solution is not None
        proof = recheck_v2(workspace, order, result.primary_solution.candidate, result)
        self.assertTrue(proof.passed, proof.detail)

    def test_l2_adds_gnd_return_for_power_only_harness_and_rechecks(self) -> None:
        workspace, stock = _pure_power_workspace(with_gnd_wire=False)
        order = WorkOrderV2("o-pure-power-l2", "power_host", (TargetSpec("power_target", "J1", "B"),),
                            candidate_harnesses=(stock.harness_id,), movable_ends=frozenset({"A", "B"}),
                            allow_add_wire=True)
        result = solve_v2(workspace, order)
        self.assertEqual((result.verdict, result.solver_level), ("REPIN", "L2"), result.reason)
        assert result.primary_solution is not None
        added = [m for m in result.primary_solution.moves if m.action == "add" and m.to_cavity == "2"]
        self.assertEqual({m.end_id for m in added}, {"A", "B"})
        proof = recheck_v2(workspace, order, result.primary_solution.candidate, result)
        self.assertTrue(proof.passed, proof.detail)


class RoleInferenceRailParsingTests(unittest.TestCase):
    """Bug 2: control/status suffixes are not power rails; >3 decimals must not truncate."""

    def test_control_suffix_nets_are_not_power_rails(self) -> None:
        for net in ("5V_EN", "3V3_PG", "12V_FAULT", "24V_SENSE", "3V3_CTRL"):
            with self.subTest(net=net):
                self.assertIsNone(parse_power_rail_mv(net))
                self.assertIsNone(infer_power_rail(net))

    def test_millivolt_scaling_preserves_more_than_three_fraction_digits(self) -> None:
        self.assertEqual(parse_power_rail_mv("1V2500"), 1250)
        self.assertEqual(parse_power_rail_mv("3V3333"), 3333)
        self.assertEqual(parse_power_rail_mv("4V096"), 4096)

    def test_common_rails_keep_expected_voltages(self) -> None:
        self.assertEqual(parse_power_rail_mv("3V3"), 3300)
        self.assertEqual(parse_power_rail_mv("1V8"), 1800)
        self.assertEqual(parse_power_rail_mv("+5V"), 5000)
        self.assertEqual(parse_power_rail_mv("-12V"), -12000)


def _run_cli_inproc(argv: list[str]) -> tuple[int, str, str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out_buf), patch("sys.stderr", err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


def _read_roles_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [{k: (v or "") for k, v in row.items()} for row in csv.DictReader(fh)]


def _write_roles_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


class DiffEpro2ConfirmationBeforeInheritanceTests(unittest.TestCase):
    """Bug 3: explicit confirmations must land before old-role inheritance reads them."""

    def test_single_invocation_confirms_old_board_then_inherits_into_new_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "diff_run"
            base_argv = [
                "diff-epro2",
                "--host", str(MAIN_A_EXPORT),
                "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT),
                "--out-dir", str(out_dir),
                "--json",
            ]

            rc1, out1, err1 = _run_cli_inproc(base_argv)
            self.assertEqual(rc1, EXIT_NEEDS_CONFIRMATION, err1)
            self.assertEqual(json.loads(out1)["verdict"], "NEEDS_CONFIRMATION")

            ws_dir = out_dir / "workspace"
            previous_rows = _read_roles_csv(ws_dir / "roles_subB0.csv")
            for row in previous_rows:
                if row["cavity"] == "1":
                    row.update({
                        "protocol": "PWR", "role": "sink", "voltage_nom_mv": "3300",
                        "max_tolerant_mv": "3600", "current_ma": "200",
                        "confirm_status": "CONFIRMED",
                    })
            partial_prev_csv = tmp_dir / "partial_previous_subB0.csv"
            _write_roles_csv(partial_prev_csv, previous_rows)

            confirmations = tmp_dir / "confirmations.json"
            confirmations.write_text(json.dumps({
                "schema": "role-confirmations/1",
                "workspace_id": json.loads((ws_dir / "workspace.json").read_bytes())["workspace_id"],
                "confirmations": [
                    {"board_id": "subB0", "connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
                    {"board_id": "subB0", "connector_ref": "J1", "pin": "2", "role": "rx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                    {"board_id": "subB0", "connector_ref": "J1", "pin": "3", "role": "tx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            rc2, out2, err2 = _run_cli_inproc([
                *base_argv,
                "--inherit-old-roles", str(partial_prev_csv),
                "--confirmations", str(confirmations),
            ])
            self.assertEqual(rc2, EXIT_NEEDS_CONFIRMATION, err2)
            payload = json.loads(out2)
            report = payload["role_inheritance"]
            self.assertEqual(report["new_board_status"], "applied", report)
            self.assertGreaterEqual(report["new_board"]["inherited_count"], 1, report)
            new_rows = {row["cavity"]: row for row in _read_roles_csv(ws_dir / "roles_subB1.csv")}
            self.assertEqual(new_rows["1"]["confirm_status"], "CONFIRMED")
            self.assertIn("inherited_from=subB0:J1.1", new_rows["1"]["notes"])


class EmptyHarnessLockedCavitiesTests(unittest.TestCase):
    """Bug 4: empty harness + allow_add_wire + all cavities locked must return UNSAT, not IndexError."""

    def test_all_empty_locked_host_cavities_return_structured_unsat(self) -> None:
        header = make_spec("EH_H2", "EH", "header", 2, "EH_P2")
        housing = make_spec("EH_P2", "EH", "housing", 2, "EH_H2")
        host = make_board(
            "empty_host",
            "host",
            [make_board_conn("empty_host", "J1", "EH_H2", [
                ("1", "TX0", attr_uart("tx", "UART0")),
                ("2", "RX0", attr_uart("rx", "UART0")),
            ])],
        )
        target = make_board(
            "empty_target",
            "daughter",
            [make_board_conn("empty_target", "J1", "EH_H2", [
                ("1", "RX0", attr_uart("rx", "UART0")),
                ("2", "TX0", attr_uart("tx", "UART0")),
            ])],
        )
        stock = _harness("EH_H", "EH_P2", 2, [])
        workspace = make_ws("snap-empty", (host, target), (header, housing), (stock,), _PROTECTED)
        order = WorkOrderV2(
            "o-empty",
            "empty_host",
            (TargetSpec("empty_target", "J1", "B"),),
            candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"A", "B"}),
            allow_add_wire=True,
            locks=(LockConstraint(kind="empty", end_id="A", cavities=("1", "2")),),
        )

        result = solve_v2(workspace, order)
        self.assertEqual(result.verdict, "UNSAT", result.reason)
        self.assertIsNotNone(result.unsat_certificate)
        proof = recheck_v2(workspace, order, None, result)
        self.assertTrue(proof.passed, proof.detail)


def _attr_gpio(signal: str) -> ElectricalAttr:
    return ElectricalAttr("GPIO0", "GPIO", "gpio", 3300, 0, 3300, 3600, None, "ISO0",
                          signal_name=signal, direction="bidir")


class L1ParkExtraSignalSymmetryTests(unittest.TestCase):
    """Bug 5: parking an unlocked extra signal must work when moving the B end, like the A end."""

    def test_moving_b_end_parks_host_extra_signal_and_recheck_passes(self) -> None:
        header = make_spec("PARK_H3", "PARK", "header", 3, "PARK_P3")
        housing = make_spec("PARK_P3", "PARK", "housing", 3, "PARK_H3")
        host = make_board(
            "park_host",
            "host",
            [make_board_conn("park_host", "J1", "PARK_H3", [
                ("1", "MAIN_TX", attr_uart("tx", "UART0")),
                ("2", "GND", attr_gnd()),
                ("3", "GPIO_EXTRA", _attr_gpio("GPIO_EXTRA")),
            ])],
        )
        target = make_board(
            "park_target",
            "daughter",
            [make_board_conn("park_target", "J1", "PARK_H3", [
                ("1", "SUB_RX", attr_uart("rx", "UART0")),
                ("2", "GND", attr_gnd()),
                ("3", "PWR5", attr_pwr("bidir_pwr", 5000, 500)),
            ])],
        )
        stock = _harness("PARK_H", "PARK_P3", 3, [
            ("W1", "1", "1", 22, 3000),
            ("W2", "2", "2", 22, 3000),
            ("W3", "3", "3", 22, 3000),
        ])
        workspace = make_ws("snap-park", (host, target), (header, housing), (stock,), _PROTECTED)
        order = WorkOrderV2(
            "o-park",
            "park_host",
            (TargetSpec("park_target", "J1", "B"),),
            candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"B"}),
            allow_park_wire=True,
            protected_signals=frozenset({"GND"}),
        )

        result = solve_v2(workspace, order)
        self.assertEqual(result.verdict, "REPIN", result.reason)
        self.assertIsNotNone(result.primary_solution)
        assert result.primary_solution is not None
        parked = [
            t for t in result.primary_solution.candidate.topology.conductor_map()["W3"].terminals
            if t.end_id == "B"
        ]
        self.assertTrue(parked and parked[0].parked, parked)
        proof = recheck_v2(workspace, order, result.primary_solution.candidate, result)
        self.assertTrue(proof.passed, proof.detail)

    def test_parking_that_unwires_a_protected_power_pin_is_still_rejected(self) -> None:
        header = make_spec("PARK2_H3", "PARK2", "header", 3, "PARK2_P3")
        housing = make_spec("PARK2_P3", "PARK2", "housing", 3, "PARK2_H3")
        host = make_board(
            "park2_host",
            "host",
            [make_board_conn("park2_host", "J1", "PARK2_H3", [
                ("1", "MAIN_TX", attr_uart("tx", "UART0")),
                ("2", "GND", attr_gnd()),
                ("3", "GPIO_EXTRA", _attr_gpio("GPIO_EXTRA")),
            ])],
        )
        target = make_board(
            "park2_target",
            "daughter",
            [make_board_conn("park2_target", "J1", "PARK2_H3", [
                ("1", "SUB_RX", attr_uart("rx", "UART0")),
                ("2", "GND", attr_gnd()),
                ("3", "PWR5", attr_pwr("bidir_pwr", 5000, 500)),
            ])],
        )
        stock = _harness("PARK2_H", "PARK2_P3", 3, [
            ("W1", "1", "1", 22, 3000),
            ("W2", "2", "2", 22, 3000),
            ("W3", "3", "3", 22, 3000),
        ])
        workspace = make_ws("snap-park2", (host, target), (header, housing), (stock,), _PROTECTED)
        order = WorkOrderV2(
            "o-park2",
            "park2_host",
            (TargetSpec("park2_target", "J1", "B"),),
            candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"B"}),
            allow_park_wire=True,
        )

        result = solve_v2(workspace, order)
        self.assertEqual(result.verdict, "UNSAT", result.reason)
        self.assertIsNone(result.primary_solution)


class JlcedaMultiPadNetConflictTests(unittest.TestCase):
    """Bug 6: duplicate (designator, padNumber) pads with conflicting nets block verification."""

    def test_conflicting_duplicate_pad_net_blocks_but_same_net_pads_do_not(self) -> None:
        export = {
            "schema": "board-export/1",
            "errors": [],
            "schComponents": [
                {
                    "designator": "J1",
                    "name": "HDR3",
                    "footprint": "HDR_3",
                    "pins": [
                        {"pinNumber": "1", "pinName": "A"},
                        {"pinNumber": "2", "pinName": "GND"},
                        {"pinNumber": "3", "pinName": "SH"},
                    ],
                },
                {"designator": "J2", "name": "SHIELD", "footprint": "SHD",
                 "pins": [{"pinNumber": "SHIELD", "pinName": "SHIELD"}]},
            ],
            "pcbComponents": [
                {
                    "designator": "J1",
                    "footprint": "HDR_3",
                    "pads": [
                        {"padNumber": "1", "net": "NET_A"},
                        {"padNumber": "1", "net": "NET_B"},
                        {"padNumber": "2", "net": "GND"},
                        {"padNumber": "3", "net": "GND"},
                    ],
                },
                {
                    "designator": "J2",
                    "footprint": "SHD",
                    "pads": [
                        {"padNumber": "SHIELD", "net": "GND"},
                        {"padNumber": "SHIELD", "net": "GND"},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            export_path = Path(tmp) / "export.json"
            export_path.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ConfirmationRequiredV2) as ctx:
                JlcedaV2Adapter().parse_graph(export_path, board_id="pad_conflict_board")
            self.assertEqual(ctx.exception.issue.code, "PAD_NET_CONFLICT")
            export["pcbComponents"][0]["pads"][1]["net"] = "NET_A"
            export_path.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
            graph = JlcedaV2Adapter().parse_graph(export_path, board_id="pad_conflict_board")

        message = ctx.exception.issue.detail
        self.assertIn("J1", message)
        self.assertIn("1", message)
        self.assertIn("NET_A", message)
        self.assertIn("NET_B", message)
        self.assertNotIn("J2", message)
        self.assertEqual(graph.net_by_pin[("J1", "2")], "GND")
        self.assertEqual(graph.net_by_pin[("J2", "SHIELD")], "GND")


if __name__ == "__main__":
    unittest.main()
