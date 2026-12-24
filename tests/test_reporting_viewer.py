"""Wiring viewer payload contract, offline self-containment, and view mapping tests."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from cases.benchmarks import load_scenario
from harness.catalog import ConnectorCatalog
from harness.contracts import (
    ACTION_TIER_REPIN_SINGLE_END,
    CandidateWiringV2,
    CompatibilityFinding,
    HazardAssessment,
    MoveOperation,
    RecheckProofV2,
    SolveResultV2,
    SolveSolutionV2,
)
from harness.io_utils import json_bytes, sha256_bytes, strict_json_object
from harness.reporting import (
    build_viewer_payload,
    export_review_bundle,
    render_rework_sop_html,
    render_wiring_viewer_html,
    resolve_connector_views,
)

from tests._html_checks import _assert_valid_offline_html
from tests._reporting_fixtures import _apply_moves_to_topology, _make_eda_repin_artifacts


class ReportingViewerTests(unittest.TestCase):

    def test_viewer_payload_contract_and_offline_bootstrap_on_16pin_and_40pin(self) -> None:
        for scen_name, expected_circuits, moves_spec in (
            (
                "industrial_16pin_mixed",
                16,
                [
                    MoveOperation("W09", "B", "move", "9", "10", cost=100, step_order=1),
                    MoveOperation("W10", "B", "move", "10", "9", cost=100, step_order=2),
                    MoveOperation("W12", "B", "move", "12", "13", cost=100, step_order=3),
                    MoveOperation("W13", "B", "move", "13", "12", cost=100, step_order=4),
                    MoveOperation("W14", "B", "move", "14", "15", cost=100, step_order=5),
                    MoveOperation("W15", "B", "move", "15", "14", cost=100, step_order=6),
                ],
            ),
            (
                "high_density_40pin_benchmark",
                40,
                [
                    MoveOperation("W23", "B", "move", "23", "24", cost=100, step_order=1),
                    MoveOperation("W24", "B", "move", "24", "25", cost=100, step_order=2),
                    MoveOperation("W25", "B", "move", "25", "23", cost=100, step_order=3),
                    MoveOperation("W29", "B", "move", "29", "30", cost=100, step_order=4),
                    MoveOperation("W30", "B", "move", "30", "29", cost=100, step_order=5),
                ],
            ),
        ):
            with self.subTest(scenario=scen_name):
                ws, order = load_scenario(scen_name)
                hid = order.candidate_harnesses[0]
                base_h = ws.get_harness(hid)
                after_h = _apply_moves_to_topology(base_h, moves_spec)
                cand = CandidateWiringV2(ws.snapshot_id, hid, after_h, tuple(moves_spec), order.order_id)
                sol = SolveSolutionV2(
                    rank=1,
                    harness_id=hid,
                    verdict="REPIN",
                    action_tier=ACTION_TIER_REPIN_SINGLE_END,
                    total_cost=len(moves_spec) * 100,
                    moved_terminals=len(moves_spec),
                    cycle_complexity=2,
                    candidate=cand,
                    moves=tuple(moves_spec),
                    compatible_boards=order.required_board_ids,
                )
                before_hazards = ()
                if scen_name == "industrial_16pin_mixed":
                    before_hazards = (
                        HazardAssessment(
                            "io_module_legacy_s0",
                            "J101",
                            hid,
                            "before",
                            False,
                            "S0",
                            "CRITICAL_POWER_HAZARD",
                            (
                                CompatibilityFinding(
                                    "S0",
                                    "OVERVOLTAGE_24V_TO_3V3",
                                    "24V 电源接入 3.3V 电源脚将立即烧毁主控板",
                                    "io_module_legacy_s0",
                                    "J101",
                                    ("1", "4"),
                                    ("W01", "W04"),
                                    ("V24_A", "V3V3_IO"),
                                ),
                            ),
                        ),
                    )
                res = SolveResultV2(
                    verdict="REPIN",
                    snapshot_id=ws.snapshot_id,
                    order_id=order.order_id,
                    solutions=(sol,),
                    before_hazards=before_hazards,
                )
                proof = RecheckProofV2(
                    True,
                    ws.snapshot_id,
                    "REPIN",
                    merged_net_count=expected_circuits - 1,
                    candidate_sha256=sha256_bytes(json_bytes(sol.candidate.to_dict())),
                    dual_verified=True,
                )
                payload = build_viewer_payload(ws, order, res, proof)

                # Core viewer_payload contract keys
                for key in (
                    "order",
                    "workspace",
                    "housing_specs",
                    "boards",
                    "solutions",
                    "hazards",
                    "locks_by_end",
                    "target_boards",
                    "default_mode",
                    "default_face",
                    "default_target_board",
                    "recheck",
                ):
                    self.assertIn(key, payload)

                # Solutions include before & after topologies with all ends
                sol_entry = payload["solutions"][0]
                self.assertEqual(sol_entry["harness_id"], hid)
                self.assertEqual(sol_entry["moved_terminals"], len(moves_spec))
                self.assertIsNotNone(sol_entry["before_topology"])
                self.assertIsNotNone(sol_entry["after_topology"])
                ends = sol_entry["after_topology"]["ends"]
                self.assertEqual({e["end_id"] for e in ends}, {"A", "B"})

                # Housing specs expose mirrored mating_face vs wire_side cavity ordering
                for end in ends:
                    spec = payload["housing_specs"][end["housing_part"]]
                    self.assertEqual(spec["circuits"], expected_circuits)
                    mating = spec["views"]["mating_face"]
                    wire = spec["views"]["wire_side"]
                    self.assertEqual(len(mating["order"]), expected_circuits)
                    self.assertEqual(len(wire["order"]), expected_circuits)
                    self.assertTrue(wire["mirrored"])
                    self.assertNotEqual(mating["order"], wire["order"])
                    self.assertEqual(set(mating["order"]), set(wire["order"]))

                # Board pins carry complete signal styling and evidence metadata
                host_pins = payload["boards"][order.host_board_id]["connectors"][order.host_connector_ref]["pins"]
                self.assertEqual(len(host_pins), expected_circuits)
                for cav, pin in host_pins.items():
                    for field in ("net_name", "style_key", "color", "bg_color", "text_color", "device_pins", "sources"):
                        self.assertIn(field, pin, f"{scen_name} pin {cav} missing {field}")

                # Empty locks propagate to viewer payload
                self.assertTrue(payload["locks_by_end"]["B"]["empty"])

                # S0 burn hazard preserved in hazards map
                if scen_name == "industrial_16pin_mixed":
                    haz_key = f"{hid}|io_module_legacy_s0|before"
                    self.assertIn(haz_key, payload["hazards"])
                    findings = payload["hazards"][haz_key]["findings"]
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0]["severity"], "S0")
                    self.assertEqual(findings[0]["code"], "OVERVOLTAGE_24V_TO_3V3")
                    self.assertEqual(tuple(findings[0]["conductor_ids"]), ("W01", "W04"))
                    self.assertEqual(tuple(findings[0]["cavity_ids"]), ("1", "4"))

                # Offline single-file HTML/JS self-containment & startup buildSvg() bootstrap
                with tempfile.TemporaryDirectory() as tmp:
                    summary = export_review_bundle(tmp, ws, order, res, proof)
                    self.assertEqual(summary["evidence_tier"], "synthetic_benchmark")
                    viewer_html = (Path(tmp) / "wiring_viewer.html").read_text(encoding="utf-8")
                    sop_html = (Path(tmp) / "rework_sop.html").read_text(encoding="utf-8")
                    v_val = _assert_valid_offline_html(self, viewer_html)
                    _assert_valid_offline_html(self, sop_html)

                    embedded = strict_json_object("".join(v_val.viewer_json_chunks), f"{scen_name}#viewer-data")
                    self.assertEqual(embedded["order"]["order_id"], order.order_id)
                    self.assertEqual(embedded["solutions"][0]["harness_id"], hid)
                    self.assertEqual(embedded["workspace"]["evidence_tier"], "synthetic_benchmark")

                    # No server-side pre-injected SVG or placeholder token inside #svg-host
                    self.assertNotIn("<!--__INITIAL_SVG__-->", viewer_html)
                    host_match = re.search(r'<div id="svg-host">(.*?)</div>', viewer_html, re.DOTALL)
                    self.assertIsNotNone(host_match)
                    self.assertIn("<noscript>", host_match.group(1))
                    self.assertNotIn("<svg", host_match.group(1))

                    # Client-side JS calls buildSvg() on startup with renderOverviewDrawer() fallback
                    self.assertRegex(
                        viewer_html,
                        r"if\s*\(\s*initSol\s*&&\s*\(initSol\.after_topology\s*\|\|\s*initSol\.before_topology\)\s*\)\s*\{\s*buildSvg\(\);\s*\}\s*else\s*\{\s*renderOverviewDrawer\(\);\s*\}",
                    )

    def test_s0_net_fallback_and_sop_reading_direction_with_client_svg_hooks(self) -> None:
        # 1. M1 case02 2-cycle (W2/W3) payload + viewer JS hooks + SOP reading direction
        ws_m1, ord_m1, res_m1, proof_m1, cells_m1 = _make_eda_repin_artifacts()
        payload_m1 = build_viewer_payload(ws_m1, ord_m1, res_m1, proof_m1, cells_m1)
        self.assertEqual(len(payload_m1["solutions"][0]["moves"]), 2)
        self.assertEqual(
            {m["conductor_id"] for m in payload_m1["solutions"][0]["moves"]},
            {"H01-W2", "H01-W3"},
        )
        viewer_m1_html = render_wiring_viewer_html(ws_m1, ord_m1, res_m1, proof_m1, cells_m1)
        _assert_valid_offline_html(self, viewer_m1_html)
        for token in (
            'data-role="wire-pill"',
            'data-role="key-boss"',
            'data-role="conn-subtitle"',
            'data-role="housing-body"',
            'class="empty-lock-icon"',
            'class="lock-icon"',
            "s0-pulse",
            "[镜像]",
            "buildSvg()",
        ):
            self.assertIn(token, viewer_m1_html)

        sop_m1_html = render_rework_sop_html(ws_m1, ord_m1, res_m1, proof_m1)
        self.assertIn("← 读针方向 (右→左，1 脚在右侧)", sop_m1_html)
        self.assertIn("→ 线侧镜像读针方向 (左→右，1 脚在左侧)", sop_m1_html)
        self.assertNotIn("← 线侧镜像读针方向 (右→左，1 脚在右侧)", sop_m1_html)

        # 2. industrial_16pin_mixed: W02 PWR_GND_SHORT carried only via net_names must survive in payload
        ws16, ord16 = load_scenario("industrial_16pin_mixed")
        base16 = ws16.get_harness("H16_STD")
        moves16 = (
            MoveOperation("W09", "B", "move", "9", "10", cost=100, step_order=1),
            MoveOperation("W10", "B", "move", "10", "9", cost=100, step_order=2),
            MoveOperation("W12", "B", "move", "12", "13", cost=100, step_order=3),
            MoveOperation("W13", "B", "move", "13", "12", cost=100, step_order=4),
            MoveOperation("W14", "B", "move", "14", "15", cost=100, step_order=5),
            MoveOperation("W15", "B", "move", "15", "14", cost=100, step_order=6),
        )
        after16 = _apply_moves_to_topology(base16, list(moves16))
        sol16 = SolveSolutionV2(
            1, "H16_STD", "REPIN", ACTION_TIER_REPIN_SINGLE_END, 600, 6, 3,
            CandidateWiringV2(ws16.snapshot_id, "H16_STD", after16, moves16, ord16.order_id),
            moves16, compatible_boards=("io_module_v2",),
        )
        haz_leg_after = HazardAssessment(
            "io_module_legacy_s0",
            "J101",
            "H16_STD",
            "after",
            False,
            "S0",
            "CRITICAL_POWER_HAZARD",
            (
                CompatibilityFinding("S0", "OVERVOLTAGE_INJECTION", "24V->3.3V", "io_module_legacy_s0", "J101", ("1",), ("W01",), ("V24_A", "V3V3_IO")),
                CompatibilityFinding("S0", "PWR_GND_SHORT", "24V->GND short", "io_module_legacy_s0", "J101", (), (), ("V24_B", "GND")),
                CompatibilityFinding("S0", "VOLTAGE_DOMAIN_MISMATCH", "3.3V->24V", "io_module_legacy_s0", "J101", ("4",), ("W04",), ("V3V3_IO", "V24_IN")),
            ),
        )
        res16 = SolveResultV2("REPIN", ws16.snapshot_id, ord16.order_id, solutions=(sol16,), after_hazards=(haz_leg_after,))
        payload16 = build_viewer_payload(ws16, ord16, res16)
        haz_key = "H16_STD|io_module_legacy_s0|after"
        self.assertIn(haz_key, payload16["hazards"])
        findings = payload16["hazards"][haz_key]["findings"]
        self.assertEqual([f["code"] for f in findings], ["OVERVOLTAGE_INJECTION", "PWR_GND_SHORT", "VOLTAGE_DOMAIN_MISMATCH"])
        self.assertEqual(findings[1]["net_names"], ["V24_B", "GND"])

        # Client-side JS retains s0NetGroups fallback matching & pill collision avoidance
        viewer16_html = render_wiring_viewer_html(ws16, ord16, res16)
        _assert_valid_offline_html(self, viewer16_html)
        self.assertIn("s0NetGroups", viewer16_html)
        self.assertIn("placedPills", viewer16_html)
        self.assertRegex(viewer16_html, r"if\s*\(\s*!baseTopo\s*\)")

        sop16_html = render_rework_sop_html(ws16, ord16, res16)
        self.assertIn("← 线侧镜像读针方向 (右→左，1 脚在右侧)", sop16_html)
        self.assertIn("→ 读针方向 (左→右，1 脚在左侧)", sop16_html)
        self.assertNotIn("← 线侧镜像读针方向 (左→右)", sop16_html)

    def test_resolve_connector_views_filters_mechanical_and_orders_by_physical_x_um(self) -> None:
        catalog = ConnectorCatalog.builtin()
        sm04 = catalog.lookup("SM04B-SRSS-TB")
        b6b = catalog.lookup("B6B-XH-A")
        phr4 = catalog.lookup("PHR-4")
        b4b = catalog.lookup("B4B-XH-A")
        assert sm04 and b6b and phr4 and b4b

        sm_views = resolve_connector_views(sm04)
        self.assertEqual(sm_views["mating_face"]["order"], ["1", "2", "3", "4"])
        self.assertEqual(sm_views["wire_side"]["order"], ["4", "3", "2", "1"])
        self.assertNotIn("5", sm_views["mating_face"]["order"])
        self.assertNotIn("6", sm_views["mating_face"]["order"])

        b6_views = resolve_connector_views(b6b)
        self.assertEqual(b6_views["mating_face"]["order"], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual(b6_views["wire_side"]["order"], ["1", "2", "3", "4", "5", "6"])

        ph_views = resolve_connector_views(phr4)
        self.assertEqual(tuple(ph_views["mating_face"]["order"]), ("4", "3", "2", "1"))
        self.assertEqual(tuple(ph_views["wire_side"]["order"]), ("1", "2", "3", "4"))

        xh_views = resolve_connector_views(b4b)
        self.assertEqual(tuple(xh_views["mating_face"]["order"]), ("4", "3", "2", "1"))
        self.assertEqual(tuple(xh_views["wire_side"]["order"]), ("1", "2", "3", "4"))


if __name__ == "__main__":
    unittest.main()
