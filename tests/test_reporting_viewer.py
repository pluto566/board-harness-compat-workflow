"""Wiring viewer and SVG geometry tests."""

from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET

from pathlib import Path

from cases.benchmarks import load_scenario
from harness.catalog import ConnectorCatalog
from harness.io_utils import json_bytes, sha256_bytes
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

from harness.reporting import (
    build_viewer_payload,
    export_review_bundle,
    render_rework_sop_html,
    render_wiring_svg,
    resolve_connector_views,
)

from tests._reporting_fixtures import _apply_moves_to_topology, _make_eda_repin_artifacts
from tests._html_checks import _assert_valid_offline_html


class ReportingViewerTests(unittest.TestCase):

    def test_svg_view_switching_and_zero_overlap_on_16pin_and_40pin(self) -> None:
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
                # Inject an S0 burn hazard on historical board in 16-pin scenario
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
                proof = RecheckProofV2(True, ws.snapshot_id, "REPIN", merged_net_count=expected_circuits - 1,
                                       candidate_sha256=sha256_bytes(json_bytes(sol.candidate.to_dict())), dual_verified=True)
                payload = build_viewer_payload(ws, order, res, proof)

                # Test mating_face vs wire_side SVG rendering & zero label Y overlap!
                svg_mating = render_wiring_svg(payload, mode="diff", face="mating_face")
                svg_wire = render_wiring_svg(payload, mode="diff", face="wire_side")
                root_m = ET.fromstring(svg_mating)
                root_w = ET.fromstring(svg_wire)

                ns = {"svg": "http://www.w3.org/2000/svg"}
                cav_groups_m = [g for g in root_m.findall(".//svg:g", ns) if g.attrib.get("data-kind") == "pin"]
                cav_groups_w = [g for g in root_w.findall(".//svg:g", ns) if g.attrib.get("data-kind") == "pin"]
                # Both A and B ends have expected_circuits cavities
                self.assertEqual(len(cav_groups_m), expected_circuits * 2)
                self.assertEqual(len(cav_groups_w), expected_circuits * 2)

                # Prove zero vertical text overlap on each end!
                for end_id in ("A", "B"):
                    ys: list[float] = []
                    for g in cav_groups_m:
                        if g.attrib.get("data-end") == end_id:
                            txt = g.find("svg:text", ns)
                            self.assertIsNotNone(txt)
                            ys.append(float(txt.attrib["y"]))
                    ys.sort()
                    min_gap = min(ys[i + 1] - ys[i] for i in range(len(ys) - 1))
                    self.assertGreaterEqual(min_gap, 24.0, f"{scen_name} end {end_id} labels overlap (gap={min_gap})")

                # Prove mating_face vs wire_side mirrors cavity '1' position!
                def _pin1_pos(root: ET.Element, end_id: str) -> tuple[float, float]:
                    for g in root.findall(".//svg:g", ns):
                        if g.attrib.get("data-kind") == "pin" and g.attrib.get("data-end") == end_id and g.attrib.get("data-cavity") == "1":
                            txt = g.find("svg:text", ns)
                            return float(txt.attrib["x"]), float(txt.attrib["y"])
                    raise AssertionError("pin 1 not found")

                self.assertNotEqual(_pin1_pos(root_m, "B"), _pin1_pos(root_w, "B"))
                self.assertIn("[镜像]", svg_wire)
                # Diff view contains both ghost before wires and solid changed after wires
                self.assertIn("wire-before", svg_mating)
                self.assertIn("wire-changed", svg_mating)
                self.assertIn("empty-lock-icon", svg_mating)
                self.assertIn("lock-icon", svg_mating)

                # Verify S0 burn pulse renders when inspecting the S0-hazard board in Before mode
                if scen_name == "industrial_16pin_mixed":
                    svg_s0 = render_wiring_svg(payload, mode="before", face="mating_face", target_board_id="io_module_legacy_s0")
                    self.assertIn("s0-pulse", svg_s0)
                    self.assertIn("S0! W01", svg_s0)

                # Full bundle generation succeeds cleanly
                with tempfile.TemporaryDirectory() as tmp:
                    summary = export_review_bundle(tmp, ws, order, res, proof)
                    self.assertEqual(summary["evidence_tier"], "synthetic_benchmark")
                    _assert_valid_offline_html(self, (Path(tmp) / "wiring_viewer.html").read_text(encoding="utf-8"))
                    _assert_valid_offline_html(self, (Path(tmp) / "rework_sop.html").read_text(encoding="utf-8"))

    def test_ui_polish_pill_separation_key_clearance_s0_w02_and_sop_direction(self) -> None:
        ns = {"svg": "http://www.w3.org/2000/svg"}

        def _assert_zero_pill_overlap(svg_text: str, label: str, min_pills: int) -> dict[str, tuple[float, float, float, float]]:
            root = ET.fromstring(svg_text)
            pills: list[tuple[str, float, float, float, float]] = []
            for g in root.findall(".//svg:g", ns):
                if g.attrib.get("data-role") == "wire-pill":
                    pills.append(
                        (
                            g.attrib["data-cid"],
                            float(g.attrib["data-cx"]),
                            float(g.attrib["data-cy"]),
                            float(g.attrib["data-w"]),
                            float(g.attrib["data-h"]),
                        )
                    )
            self.assertGreaterEqual(len(pills), min_pills, f"{label}: expected >= {min_pills} pills, got {len(pills)}")
            for i in range(len(pills)):
                c1, x1, y1, w1, h1 = pills[i]
                for j in range(i + 1, len(pills)):
                    c2, x2, y2, w2, h2 = pills[j]
                    overlap_x = abs(x1 - x2) < (w1 + w2) / 2.0 + 4.0
                    overlap_y = abs(y1 - y2) < (h1 + h2) / 2.0 + 2.0
                    self.assertFalse(
                        overlap_x and overlap_y,
                        f"{label}: pills {c1}({x1},{y1},{w1}x{h1}) and {c2}({x2},{y2},{w2}x{h2}) overlap!",
                    )
            return {cid: (cx, cy, w, h) for cid, cx, cy, w, h in pills}

        def _assert_header_key_clearance(svg_text: str, label: str) -> None:
            root = ET.fromstring(svg_text)
            subtitles = {el.attrib["data-end"]: float(el.attrib["y"]) for el in root.findall(".//svg:text", ns) if el.attrib.get("data-role") == "conn-subtitle"}
            bosses = {el.attrib["data-end"]: float(el.attrib["y"]) for el in root.findall(".//svg:rect", ns) if el.attrib.get("data-role") == "key-boss"}
            bodies = {el.attrib["data-end"]: float(el.attrib["y"]) for el in root.findall(".//svg:rect", ns) if el.attrib.get("data-role") == "housing-body"}
            self.assertTrue(subtitles and bosses and bodies, f"{label}: missing connector header/boss/body roles")
            for eid, sub_y in subtitles.items():
                top_edge = min(bosses[eid], bodies[eid])
                # Subtitle font-size=10 -> descender extends ~3px below baseline; require >= 10px gap to top red bar / housing
                self.assertGreaterEqual(
                    top_edge - (sub_y + 3.0),
                    10.0,
                    f"{label} end={eid}: subtitle y={sub_y} collides with top edge y={top_edge}",
                )

        # 1. M1 case02 2-cycle (W2/W3) pill zero-overlap + header/KEY clearance + SOP direction text
        ws_m1, ord_m1, res_m1, proof_m1, cells_m1 = _make_eda_repin_artifacts()
        payload_m1 = build_viewer_payload(ws_m1, ord_m1, res_m1, proof_m1, cells_m1)
        for face in ("mating_face", "wire_side"):
            svg_m1 = render_wiring_svg(payload_m1, mode="diff", face=face)
            pills_m1 = _assert_zero_pill_overlap(svg_m1, f"m1-{face}", 2)
            self.assertIn("H01-W2", pills_m1)
            self.assertIn("H01-W3", pills_m1)
            _assert_header_key_clearance(svg_m1, f"m1-{face}")
        sop_m1_html = render_rework_sop_html(ws_m1, ord_m1, res_m1, proof_m1)
        self.assertIn("← 读针方向 (右→左，1 脚在右侧)", sop_m1_html)
        self.assertIn("→ 线侧镜像读针方向 (左→右，1 脚在左侧)", sop_m1_html)
        self.assertNotIn("← 线侧镜像读针方向 (右→左，1 脚在右侧)", sop_m1_html)

        # 2. industrial_16pin_mixed: W02 S0 PWR_GND_SHORT highlight (even if finding only carries net_names/cavity)
        #    + W09/W10/W12/W13/W14/W15 2-cycles zero overlap with S0! W01/W02/W04 + SOP mirrored reading text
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
        # Include W02 PWR_GND_SHORT with ONLY net_names (no conductor_ids) to verify fallback net/cavity S0 matching too!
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
        for face in ("mating_face", "wire_side"):
            svg16_s0 = render_wiring_svg(payload16, mode="diff", face=face, target_board_id="io_module_legacy_s0")
            # All 3 S0 wires (W01, W02, W04) + 6 changed 2-cycle wires = 9 non-overlapping pills!
            pills16 = _assert_zero_pill_overlap(svg16_s0, f"16pin-s0-{face}", 9)
            for s0_cid in ("W01", "W02", "W04"):
                self.assertIn(s0_cid, pills16)
                self.assertIn(f"S0! {s0_cid}", svg16_s0)
            _assert_header_key_clearance(svg16_s0, f"16pin-s0-{face}")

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
