"""Cavity-span and re-crimp contract and solver tests."""

from __future__ import annotations

import unittest
from dataclasses import replace

from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.evidence.workspace import parse_harness_topology

from harness.order_flow.order_builder import build_work_order_v2
from harness.recheck import recheck_v2
from harness.recheck.span_check import rc_cavity_span_distance
from harness.recheck.verifier import _parse_candidate_dict

from harness.solver import solve_v2
from harness.solver.cavity_span import cavity_span_distance


def _pin(board_id: str, cav: str, net: str, proto: str, role: str, bus: str) -> BoardPinV2:
    return BoardPinV2(
        board_id=board_id,
        connector_ref="J1",
        cavity_id=cav,
        pad_id=cav,
        net_name=net,
        electrical=ElectricalAttr(
            bus_group=bus,
            protocol=proto,
            role=role,
            voltage_nom_mv=3300 if proto != "GND" else 0,
            voltage_min_mv=3000 if proto != "GND" else 0,
            voltage_max_mv=3600 if proto != "GND" else 0,
            max_tolerant_mv=3600,
            signal_name=net,
        ),
    )


def _make_4pin_fixture() -> tuple[WorkspaceEvidenceV2, HarnessTopologyV2]:
    cavs = tuple(CavitySpec(str(i), str(i), row=1, col=i, x_um=(i - 1) * 2500, y_um=0,
                           rated_current_ma=3000) for i in range(1, 5))
    hdr = ConnectorSpec(
        part_number="XH4-HDR",
        manufacturer="JST",
        series="XH",
        gender="header",
        mounting="tht_vertical",
        pitch_um=2500,
        rows=1,
        circuits=4,
        cavities=cavs,
        keying=KeyingSpec("XH-4", "boss_right", True, True, False, ("XH",)),
        mating_parts=("XH4-HSG",),
        terminal_parts=("SXH-001T-P0.6",),
        lcsc_part="C158012",
        rated_voltage_mv=250000, rated_current_ma=3000,
    )
    hsg = ConnectorSpec(
        part_number="XH4-HSG",
        manufacturer="JST",
        series="XH",
        gender="housing",
        mounting="cable_free",
        pitch_um=2500,
        rows=1,
        circuits=4,
        cavities=cavs,
        keying=KeyingSpec("XH-4", "boss_right", True, True, False, ("XH",)),
        mating_parts=("XH4-HDR",),
        terminal_parts=("SXH-001T-P0.6",),
        lcsc_part="C999999",
        rated_voltage_mv=250000, rated_current_ma=3000,
    )
    main_b = BoardArtifactV2(
        artifact_id="art-main",
        board_id="main",
        family="main",
        revision="r1",
        role="host",
        source_adapter="unit",
        evidence_tier="eda_verified",
        connectors=(
            BoardConnectorV2(
                board_id="main",
                connector_ref="J1",
                part_number="XH4-HDR",
                footprint_name="XH4-HDR",
                pins=(
                    _pin("main", "1", "VCC_3V3", "PWR", "source", "PWR"),
                    _pin("main", "2", "GND", "GND", "gnd", "GND"),
                    _pin("main", "3", "UART_TX", "UART", "tx", "UART1"),
                    _pin("main", "4", "UART_RX", "UART", "rx", "UART1"),
                ),
            ),
        ),
    )
    # Target swaps pins 3 and 4, and also has an alternate pinout requiring span=2 on sub_far.
    sub_near = BoardArtifactV2(
        artifact_id="art-sub-near",
        board_id="sub_near",
        family="sub",
        revision="r1",
        role="daughter",
        source_adapter="unit",
        evidence_tier="eda_verified",
        connectors=(
            BoardConnectorV2(
                board_id="sub_near",
                connector_ref="J1",
                part_number="XH4-HDR",
                footprint_name="XH4-HDR",
                pins=(
                    _pin("sub_near", "1", "VCC_3V3", "PWR", "sink", "PWR"),
                    _pin("sub_near", "2", "GND", "GND", "gnd", "GND"),
                    _pin("sub_near", "3", "UART_TX", "UART", "tx", "UART1"),
                    _pin("sub_near", "4", "UART_RX", "UART", "rx", "UART1"),
                ),
            ),
        ),
    )
    sub_far = BoardArtifactV2(
        artifact_id="art-sub-far",
        board_id="sub_far",
        family="sub",
        revision="r2",
        role="daughter",
        source_adapter="unit",
        evidence_tier="eda_verified",
        connectors=(
            BoardConnectorV2(
                board_id="sub_far",
                connector_ref="J1",
                part_number="XH4-HDR",
                footprint_name="XH4-HDR",
                pins=(
                    _pin("sub_far", "1", "UART_RX", "UART", "rx", "UART1"),
                    _pin("sub_far", "2", "GND", "GND", "gnd", "GND"),
                    _pin("sub_far", "3", "VCC_3V3", "PWR", "sink", "PWR"),
                    _pin("sub_far", "4", "UART_TX", "UART", "tx", "UART1"),
                ),
            ),
        ),
    )
    # Stock wire W1: A1->B1, W2: A2->B2, W3: A3->B3, W4: A4->B4
    stock = HarnessTopologyV2(
        harness_id="H_SPAN",
        ends=(
            HarnessEndV2("A", "XH4-HSG", "XH-4", "main", "J1", 4),
            HarnessEndV2("B", "XH4-HSG", "XH-4", "sub", "J1", 4),
        ),
        conductors=(
            ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), signal_hint="3V3"),
            ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), signal_hint="GND"),
            ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), signal_hint="TX"),
            ConductorV2("W4", (TerminalRef("A", "4"), TerminalRef("B", "4")), signal_hint="RX"),
        ),
    )
    ws = WorkspaceEvidenceV2(
        snapshot_id="snap-u3-test",
        source="unit-test",
        boards=(main_b, sub_near, sub_far),
        connectors=(hdr, hsg),
        inventory=(stock,),
        protected_signals=frozenset({"PWR", "GND"}),
    )
    return ws, stock


class U3ConstraintsTests(unittest.TestCase):

    def test_contracts_and_parsers_validate_max_cavity_span_and_repin_mode(self) -> None:
        c = ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), max_cavity_span=2)
        self.assertEqual(c.max_cavity_span, 2)
        with self.assertRaises(ValueError):
            ConductorV2("W1", (TerminalRef("A", "1"),), max_cavity_span=-1)

        o = WorkOrderV2("ORD1", "main", (TargetSpec("sub_near"),), max_cavity_span=1, repin_mode="recrimp_new")
        self.assertEqual(o.max_cavity_span, 1)
        self.assertEqual(o.repin_mode, "recrimp_new")
        with self.assertRaises(ValueError):
            WorkOrderV2("ORD1", "main", (TargetSpec("sub_near"),), max_cavity_span=-1)
        with self.assertRaises(ValueError):
            WorkOrderV2("ORD1", "main", (TargetSpec("sub_near"),), repin_mode="bad_mode")

        raw_topo = {
            "schema": "harness-inventory/2",
            "harness_id": "H1",
            "ends": [
                {"end_id": "A", "housing_part": "XH4-HSG"},
                {"end_id": "B", "housing_part": "XH4-HSG"},
            ],
            "conductors": [
                {
                    "conductor_id": "W1",
                    "terminals": [
                        {"end_id": "A", "cavity_id": "1"},
                        {"end_id": "B", "cavity_id": "1"},
                    ],
                    "max_cavity_span": 2,
                }
            ],
        }
        topo = parse_harness_topology(raw_topo, "mem")
        self.assertEqual(topo.conductors[0].max_cavity_span, 2)

        cand_raw = CandidateWiringV2("snap", "H1", topo).to_dict()
        parsed_cand = _parse_candidate_dict(cand_raw, "mem")
        self.assertEqual(parsed_cand.topology.conductors[0].max_cavity_span, 2)

        ws, _ = _make_4pin_fixture()
        built, issues = build_work_order_v2(
            {
                "host_board": "main",
                "targets": [{"board_id": "sub_near", "connector_ref": "J1"}],
                "candidate_harnesses": ["H_SPAN"],
                "movable_ends": ["B"],
                "max_cavity_span": 2,
                "repin_mode": "recrimp_new",
            },
            ws,
            order_id="OB-OK",
        )
        self.assertEqual(issues, [])
        assert built is not None
        self.assertEqual(built.max_cavity_span, 2)
        self.assertEqual(built.repin_mode, "recrimp_new")

        bad_built, bad_issues = build_work_order_v2(
            {
                "host_board": "main",
                "targets": [{"board_id": "sub_near", "connector_ref": "J1"}],
                "candidate_harnesses": ["H_SPAN"],
                "movable_ends": ["B"],
                "max_cavity_span": -3,
                "repin_mode": "invalid",
            },
            ws,
            order_id="OB-BAD",
        )
        self.assertIsNone(bad_built)
        codes = {i.code for i in bad_issues}
        self.assertIn("MOVE_LIMIT", codes)
        self.assertIn("REPIN_MODE", codes)

    def test_cavity_span_distance_parity_solver_and_recheck(self) -> None:
        spec_2x2 = ConnectorSpec(
            part_number="MF-2X2",
            manufacturer="Molex",
            series="MF",
            gender="housing",
            mounting="cable_free",
            pitch_um=3000,
            rows=2,
            circuits=4,
            cavities=(
                CavitySpec("1", "1", row=2, col=1),
                CavitySpec("2", "2", row=2, col=2),
                CavitySpec("3", "3", row=1, col=1),
                CavitySpec("4", "4", row=1, col=2),
            ),
            keying=KeyingSpec("MF", "latch_top"),
        )
        cases = [
            ("1", "1", spec_2x2, (), 0),
            ("1", "3", spec_2x2, (), 1),
            ("1", "4", spec_2x2, (), 2),
            ("2", "5", None, (), 3),
            ("A1", "B3", None, (), 3),
            ("SHIELD", "1", None, ("1", "2", "SHIELD"), 2),
            ("X", "Y", None, (), 1),
        ]
        for c1, c2, sp, order_cavs, expected in cases:
            self.assertEqual(cavity_span_distance(c1, c2, sp, order_cavs), expected)
            self.assertEqual(rc_cavity_span_distance(c1, c2, sp, order_cavs), expected)

    def test_l1_max_cavity_span_unsat_relax_and_recheck_rejection(self) -> None:
        ws, stock = _make_4pin_fixture()
        # Swapping W1 (B1->B3) and W3 (B3->B1) on sub_far requires span=2; span=1 -> UNSAT.
        # Note: W1 is PWR so allow_fix_miswired_protected=True allows moving W1/W3 on B.
        order_span1 = WorkOrderV2(
            order_id="SPAN-L1-UNSAT",
            host_board_id="main",
            targets=(TargetSpec("sub_far", "J1", "B"),),
            candidate_harnesses=("H_SPAN",),
            movable_ends=frozenset({"B"}),
            allow_fix_miswired_protected=True,
            max_cavity_span=1,
        )
        res_unsat = solve_v2(ws, order_span1)
        self.assertEqual(res_unsat.verdict, "UNSAT")
        assert res_unsat.unsat_certificate is not None
        self.assertEqual(res_unsat.unsat_certificate.stage, "SOFT_POLICY")
        self.assertIn("MAX_CAVITY_SPAN:1", res_unsat.unsat_certificate.minimal_unsat_constraints)
        self.assertTrue(any(r.kind == "RELAX_MAX_CAVITY_SPAN" for r in res_unsat.unsat_certificate.relaxations))
        self.assertTrue(recheck_v2(ws, order_span1, None, res_unsat).passed)

        # Increasing order.max_cavity_span=2 makes it feasible (L1 + DualCertificate verified).
        order_span2 = replace(order_span1, max_cavity_span=2)
        res_ok = solve_v2(ws, order_span2)
        self.assertEqual(res_ok.verdict, "REPIN")
        assert res_ok.primary_solution is not None
        proof = recheck_v2(ws, order_span2, res_ok.primary_solution.candidate, res_ok)
        self.assertTrue(proof.passed)
        self.assertTrue(proof.dual_verified)

        # Independent recheck MUST reject a candidate violating per-conductor max_cavity_span=1.
        tight_conds = tuple(
            replace(c, max_cavity_span=1) if c.conductor_id == "W1" else c
            for c in stock.conductors
        )
        ws_tight = replace(ws, inventory=(replace(stock, conductors=tight_conds),))
        res_tight = solve_v2(ws_tight, order_span2)
        self.assertEqual(res_tight.verdict, "UNSAT")
        # Feed the span=2 solution against ws_tight -> recheck_v2 must reject!
        bad_proof = recheck_v2(ws_tight, order_span2, res_ok.primary_solution.candidate, res_ok, raise_on_fail=False)
        self.assertFalse(bad_proof.passed)
        self.assertIn("跨孔距离", bad_proof.detail)

    def test_l2_escalates_to_l3_and_enforces_span(self) -> None:
        ws, _ = _make_4pin_fixture()
        # Both ends movable with max_cavity_span=1 on sub_near (needs swap 3<->4, span=1) -> escalates to L3!
        order_l2 = WorkOrderV2(
            order_id="SPAN-L2-ESC",
            host_board_id="main",
            targets=(TargetSpec("sub_near", "J1", "B"),),
            candidate_harnesses=("H_SPAN",),
            movable_ends=frozenset({"A", "B"}),
            max_cavity_span=1,
        )
        res = solve_v2(ws, order_l2)
        self.assertEqual(res.solver_level, "L3")
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        self.assertTrue(recheck_v2(ws, order_l2, res.primary_solution.candidate, res).passed)

        # With max_cavity_span=0, swap 3<->4 is impossible even with both ends movable -> UNSAT.
        order_span0 = replace(order_l2, max_cavity_span=0)
        res0 = solve_v2(ws, order_span0)
        self.assertEqual(res0.verdict, "UNSAT")
        assert res0.unsat_certificate is not None
        self.assertTrue(any(r.kind == "RELAX_MAX_CAVITY_SPAN" for r in res0.unsat_certificate.relaxations))


if __name__ == "__main__":
    unittest.main()
