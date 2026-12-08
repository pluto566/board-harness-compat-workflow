"""TDD regression tests for audit edge fixes B4 (L3 park/add), B5 (Y joint hazards), D1 (zip script)."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

from harness.adapters import jlceda_export
from harness.adapters.jlceda_export import locate_export_script
from harness.contracts import (
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import recheck_v2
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
_Y_HAZARD_CODES = frozenset({"CURRENT_CAPACITY_EXCEEDED", "POWER_SOURCE_CURRENT_INSUFFICIENT"})


def _wire(cid: str, host_cav: str, target_cav: str, awg: int, rated_ma: int) -> ConductorV2:
    return ConductorV2(
        cid,
        (TerminalRef("A", host_cav, "J1"), TerminalRef("B", target_cav, "J1")),
        awg=awg,
        rated_current_ma=rated_ma,
    )


def _mixed_gauge_stock() -> tuple[WorkspaceEvidenceV2, HarnessTopologyV2]:
    """3-wire 20/22/26AWG stock whose target cavity 3 is unpopulated -> park is the only option."""
    hdr = make_spec("B4H3", "XH", "header", 3, "B4P3", rated_ma=5000)
    hsg = make_spec("B4P3", "XH", "housing", 3, "B4H3", rated_ma=5000)
    host = make_board(
        "B4_HOST",
        "host",
        [
            make_board_conn(
                "B4_HOST",
                "J1",
                "B4H3",
                [
                    ("1", "5V", attr_pwr("source", 5000, 3000)),
                    ("2", "GND", attr_gnd()),
                    ("3", "U0_TX", attr_uart("tx", "U0")),
                ],
            )
        ],
    )
    sub = make_board(
        "B4_SUB",
        "daughter",
        [
            make_board_conn(
                "B4_SUB",
                "J1",
                "B4H3",
                [
                    ("1", "5V", attr_pwr("sink", 5000, 1000)),
                    ("2", "GND", attr_gnd()),
                ],
            )
        ],
    )
    stock = HarnessTopologyV2(
        "B4_MIX3",
        (
            HarnessEndV2("A", "B4P3", "XH-3", "B4_HOST", "J1", 3),
            HarnessEndV2("B", "B4P3", "XH-3", "B4_SUB", "J1", 3),
        ),
        (
            _wire("W1", "1", "1", 20, 3000),
            _wire("W2", "2", "2", 22, 3000),
            _wire("W3", "3", "3", 26, 1500),
        ),
    )
    return make_ws("snap-b4-park", (host, sub), (hdr, hsg), (stock,)), stock


def _park_order(stock: HarnessTopologyV2) -> WorkOrderV2:
    return WorkOrderV2(
        "b4-park",
        "B4_HOST",
        (TargetSpec("B4_SUB", "J1", "B"),),
        host_end_id="A",
        candidate_harnesses=(stock.harness_id,),
        movable_ends=frozenset({"A", "B"}),
        allow_park_wire=True,
        cost_model=CostModel(park_wire_cost=200, objective="min_moves"),
    )


def _branch_wire(cid: str, host_cav: str, target_cav: str, awg: int, rated_ma: int) -> ConductorV2:
    return ConductorV2(
        cid,
        (
            TerminalRef("A", host_cav, "J1"),
            TerminalRef("B1", target_cav, "J1"),
            TerminalRef("B2", target_cav, "J1"),
        ),
        awg=awg,
        rated_current_ma=rated_ma,
    )


def _y_overload_fixture() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """500mA host source feeding two 300mA Y-branch daughters: each alone fits, jointly overloads."""
    hdr4 = make_spec("B5H4", "XH", "header", 4, "B5P4", rated_ma=5000)
    hsg4 = make_spec("B5P4", "XH", "housing", 4, "B5H4", rated_ma=5000)
    hdr3 = make_spec("B5H3", "XH", "header", 3, "B5P3", rated_ma=5000)
    hsg3 = make_spec("B5P3", "XH", "housing", 3, "B5H3", rated_ma=5000)
    host = make_board(
        "B5_HOST",
        "host",
        [
            make_board_conn(
                "B5_HOST",
                "J1",
                "B5H4",
                [
                    ("1", "5V", attr_pwr("source", 5000, 500)),
                    ("2", "GND", attr_gnd()),
                    ("3", "U1_TX", attr_uart("tx", "U1")),
                    ("4", "U2_TX", attr_uart("tx", "U2")),
                ],
            )
        ],
    )
    boards = [host]
    for board_id, bus in (("B5_D1", "U1"), ("B5_D2", "U2")):
        boards.append(
            make_board(
                board_id,
                "daughter",
                [
                    make_board_conn(
                        board_id,
                        "J1",
                        "B5H3",
                        [
                            ("1", "5V", attr_pwr("sink", 5000, 300)),
                            ("2", "GND", attr_gnd()),
                            ("3", "RX", attr_uart("rx", bus)),
                        ],
                    )
                ],
            )
        )
    stock = HarnessTopologyV2(
        "B5_Y",
        (
            HarnessEndV2("A", "B5P4", "XH-4", "B5_HOST", "J1", 4),
            HarnessEndV2("B1", "B5P3", "XH-3", "B5_D1", "J1", 3),
            HarnessEndV2("B2", "B5P3", "XH-3", "B5_D2", "J1", 3),
        ),
        (
            _branch_wire("W_PWR", "1", "1", 20, 2000),
            _branch_wire("W_GND", "2", "2", 20, 2000),
            ConductorV2("W_U1", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1")), awg=24, rated_current_ma=1500),
            ConductorV2("W_U2", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "3", "J1")), awg=24, rated_current_ma=1500),
        ),
    )
    order = WorkOrderV2(
        "b5-y",
        "B5_HOST",
        (TargetSpec("B5_D1", "J1", "B1"), TargetSpec("B5_D2", "J1", "B2")),
        host_end_id="A",
        candidate_harnesses=("B5_Y",),
        movable_ends=frozenset({"B1", "B2"}),
    )
    ws = make_ws("snap-b5-y", tuple(boards), (hdr4, hsg4, hdr3, hsg3), (stock,))
    return ws, order


def _y_hazard_codes(hazards: tuple) -> set[str]:
    return {f.code for hazard in hazards for f in hazard.findings}


class B4L3ParkAndAddWireTests(unittest.TestCase):
    """B4: mixed-gauge L3 escalation must support park and never fake UNSAT for add-wire."""

    def test_b4_l3_parks_spare_mixed_gauge_wire_and_recheck_passes(self) -> None:
        ws, stock = _mixed_gauge_stock()
        order = _park_order(stock)
        res = solve_v2(ws, order)
        self.assertEqual(res.solver_level, "L3")
        self.assertEqual(res.verdict, "REPIN")
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        par = [m for m in sol.moves if m.action == "park"]
        self.assertEqual([(m.conductor_id, m.end_id) for m in par], [("W3", "B")])
        self.assertEqual(sol.total_cost, order.cost_model.park_wire_cost)
        w3_terms = {t.end_id: t for t in sol.candidate.topology.conductor_map()["W3"].terminals}
        self.assertTrue(w3_terms["B"].parked)
        self.assertFalse(w3_terms["A"].parked)
        proof = recheck_v2(ws, order, sol.candidate, res)
        self.assertTrue(proof.passed, proof.detail)
        self.assertEqual(proof.cost_verified, order.cost_model.park_wire_cost)

    def test_b4_allow_add_wire_l3_dead_end_downgrades_to_needs_confirmation(self) -> None:
        ws, stock = _mixed_gauge_stock()
        order = replace(
            _park_order(stock),
            order_id="b4-add",
            allow_park_wire=False,
            allow_add_wire=True,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
        self.assertEqual(res.solutions, ())
        self.assertTrue(any(i.code == "L3_ADD_WIRE_UNSUPPORTED" for i in res.issues))
        self.assertIn("补线", res.reason)
        self.assertTrue(recheck_v2(ws, order, None, res).passed)


class B5YBranchJointHazardTests(unittest.TestCase):
    """B5: Y-branch hazards must be evaluated jointly, not branch-by-branch."""

    def test_b5_y_branch_joint_overload_appears_in_before_hazards(self) -> None:
        ws, order = _y_overload_fixture()
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        self.assertEqual(len(res.before_hazards), 2)
        for hazard in res.before_hazards:
            self.assertFalse(hazard.compatible)
            self.assertTrue({f.code for f in hazard.findings} & _Y_HAZARD_CODES)
        self.assertTrue(_Y_HAZARD_CODES & _y_hazard_codes(res.before_hazards))
        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed, proof.detail)
        self.assertEqual(len(proof.before_hazards), 2)
        for hazard in proof.before_hazards:
            self.assertFalse(hazard.compatible)
            self.assertTrue({f.code for f in hazard.findings} & _Y_HAZARD_CODES)


class D1ZipPackagedScriptTests(unittest.TestCase):
    """D1: locate_export_script must survive zipimport (Traversable without a real path)."""

    def test_locate_export_script_materializes_zipimport_resource(self) -> None:
        expected = (ROOT / "harness" / "adapters" / "assets" / "export_board_v2.js").read_bytes()
        with tempfile.TemporaryDirectory(prefix="test-zip-script-") as tmp:
            zip_path = Path(tmp) / "pkg.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("harness/adapters/assets/__init__.py", "")
                zf.writestr("harness/adapters/assets/export_board_v2.js", expected)
            with zipfile.ZipFile(zip_path) as zf:
                pkg_root = zipfile.Path(zf, "harness/adapters/assets/")
                with mock.patch.object(jlceda_export.resources, "files", return_value=pkg_root):
                    located = locate_export_script()
                self.assertTrue(located.is_file(), f"zipimport script path not usable: {located}")
                self.assertEqual(located.read_bytes(), expected)


if __name__ == "__main__":
    unittest.main()
