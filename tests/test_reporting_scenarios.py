"""Multi-end and fleet report tests, including mixed wire gauges."""

from __future__ import annotations

import json
import re
import tempfile
import unittest

from pathlib import Path

from cases.benchmarks import load_scenario

from harness.contracts import (
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    CandidateWiringV2,
    CompatibilityFinding,
    ConductorV2,
    FleetCoverResultV2,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    MoveOperation,
    SolveResultV2,
    SolveSolutionV2,
    WorkspaceEvidenceV2,
)

from harness.reporting import (
    build_continuity_receipt_template,
    export_review_bundle,
    plan_rework_steps,
    render_rework_sop_html,
    render_rework_sop_md,
    render_stock_recommendation_md,
    render_wiring_viewer_html,
)

from tests._reporting_fixtures import _apply_moves_to_topology, _make_eda_repin_artifacts
from tests._html_checks import _assert_valid_offline_html


class ReportingScenarioTests(unittest.TestCase):

    def test_y_branch_and_both_end_and_fleet_set_cover_reports(self) -> None:
        # 1. Y-branch multi-end SVG & SOP continuity template
        ws_y, ord_y = load_scenario("y_branch_dual_daughter")
        base_y = ws_y.get_harness("H_Y_DUAL_01")
        y_moves = (
            MoveOperation("W_U2_TX", "B2", "move", "4", "3", cost=100, step_order=1),
            MoveOperation("W_U2_RX", "B2", "move", "3", "4", cost=100, step_order=2),
        )
        after_y = _apply_moves_to_topology(base_y, list(y_moves))
        sol_y = SolveSolutionV2(
            1, "H_Y_DUAL_01", "REPIN", ACTION_TIER_REPIN_SINGLE_END, 200, 2, 1,
            CandidateWiringV2(ws_y.snapshot_id, "H_Y_DUAL_01", after_y, y_moves, ord_y.order_id),
            y_moves, compatible_boards=("sensor_node_a", "actuator_node_b"),
        )
        res_y = SolveResultV2("REPIN", ws_y.snapshot_id, ord_y.order_id, solutions=(sol_y,))
        html_y = render_wiring_viewer_html(ws_y, ord_y, res_y)
        _assert_valid_offline_html(self, html_y)
        m_data = re.search(r'<script type="application/json" id="viewer-data">(.*?)</script>', html_y, re.S)
        self.assertIsNotNone(m_data)
        payload_y = json.loads(m_data.group(1))
        conds_y = {c["conductor_id"]: c for c in payload_y["solutions"][0]["after_topology"]["conductors"]}
        self.assertEqual(len([t for t in conds_y["W_PWR"]["terminals"] if not t["parked"]]), 3)
        self.assertEqual(len([t for t in conds_y["W_GND"]["terminals"] if not t["parked"]]), 3)
        self.assertIn("Y:${esc(cid)}", html_y)
        tpl_y = build_continuity_receipt_template(ws_y, ord_y, res_y)
        # 2 splice conductors x C(3,2)=3 unordered pairs + 4 P2P conductors = 10 receipt pairs; 8 spanning checklist rows
        self.assertEqual(len(tpl_y["pairs"]), 10)
        self.assertEqual(len(tpl_y["expected_checks"]), 8)

        # 2. Both-end weighted repin with Top-K stock ranking
        ws_wt, ord_wt = load_scenario("both_end_weighted_repin")
        sol1 = SolveSolutionV2(
            1, "H8_STOCK_B", "REPIN", ACTION_TIER_REPIN_SINGLE_END, 200, 2, 1,
            CandidateWiringV2(ws_wt.snapshot_id, "H8_STOCK_B", ws_wt.get_harness("H8_STOCK_B")), (),
            compatible_boards=("servo_drive_v2",),
        )
        sol2 = SolveSolutionV2(
            2, "H8_STOCK_C", "REPIN", ACTION_TIER_REPIN_BOTH, 600, 2, 1,
            CandidateWiringV2(ws_wt.snapshot_id, "H8_STOCK_C", ws_wt.get_harness("H8_STOCK_C")), (),
            compatible_boards=("servo_drive_v2",),
        )
        res_wt = SolveResultV2("REPIN", ws_wt.snapshot_id, ord_wt.order_id, solutions=(sol1, sol2))
        stock_md = render_stock_recommendation_md(ws_wt, ord_wt, res_wt)
        self.assertIn("H8_STOCK_B", stock_md)
        self.assertIn("H8_STOCK_C", stock_md)
        self.assertIn("H8_STOCK_A", stock_md)
        self.assertLess(stock_md.index("H8_STOCK_B"), stock_md.index("H8_STOCK_C"))

        # 3. Fleet Set Cover matrix + S0 cross-plugging warnings
        ws_fl, ord_fl = load_scenario("fleet_set_cover_matrix")
        s0_haz = HazardAssessment(
            "sub_r5", "J1", "HF_01", "before", False, "S0", "CRITICAL_POWER_HAZARD",
            (CompatibilityFinding("S0", "PWR_GND_REVERSE", "HF_01 误插 sub_r5 导致 12V 电源与 I2C/GND 短接烧板", "sub_r5", "J1", ("1", "6"), ("W1", "W6")),),
        )
        fl_cells = (
            MatrixCellV2("host_gen1", "sub_r1", "HF_01", True, True, True, "PASS", 0, 0),
            MatrixCellV2("host_gen2", "sub_r5", "HF_01", False, False, False, "UNSAT", None, None, s0_haz, s0_haz, False),
            MatrixCellV2("host_gen2", "sub_r5", "HF_03", False, True, True, "PASS", 0, 0),
        )
        cover = FleetCoverResultV2(
            covered_pairs=(("host_gen1", "sub_r1"), ("host_gen1", "sub_r2"), ("host_gen1", "sub_r3"), ("host_gen1", "sub_r4"), ("host_gen2", "sub_r5"), ("host_gen2", "sub_r6")),
            uncovered_pairs=(),
            selected_harnesses=("HF_01", "HF_02", "HF_03", "HF_04"),
            assignments=(
                ("host_gen1", "sub_r1", "HF_01"),
                ("host_gen1", "sub_r2", "HF_01"),
                ("host_gen1", "sub_r3", "HF_02"),
                ("host_gen1", "sub_r4", "HF_04"),
                ("host_gen2", "sub_r5", "HF_03"),
                ("host_gen2", "sub_r6", "HF_03"),
            ),
            total_sku_count=4,
            total_cost=1810,
            s0_mismating_pairs=(("host_gen2", "sub_r5", "HF_01"), ("host_gen1", "sub_r1", "HF_03")),
            feasible=True,
            reason="精确集合覆盖找到 4 SKU 覆盖全部 6 组配对",
        )
        res_fl = SolveResultV2(
            "PASS", ws_fl.snapshot_id, ord_fl.order_id,
            solutions=(SolveSolutionV2(1, "HF_01", "PASS", ACTION_TIER_REUSE, 0, 0, 0, CandidateWiringV2(ws_fl.snapshot_id, "HF_01", ws_fl.get_harness("HF_01")), (), compatible_boards=("sub_r1", "sub_r2")),),
            matrix=fl_cells,
        )
        with tempfile.TemporaryDirectory() as tmp:
            summary = export_review_bundle(tmp, ws_fl, ord_fl, res_fl, None, fl_cells, fleet_cover=cover)
            self.assertEqual(summary["fleet_cover"]["total_sku_count"], 4)
            self.assertEqual(summary["fleet_cover"]["s0_mismating_count"], 2)
            fl_stock_md = (Path(tmp) / "stock_recommendation.md").read_text(encoding="utf-8")
            self.assertIn("最小线束族覆盖方案", fl_stock_md)
            self.assertNotIn("最小 SKU 数量", fl_stock_md)
            self.assertIn("本方案 SKU 数量", fl_stock_md)
            self.assertIn("S0 烧板误插防控清单", fl_stock_md)
            fl_mat_md = (Path(tmp) / "compat_matrix.md").read_text(encoding="utf-8")
            self.assertIn("S0", fl_mat_md)

    def test_heterogeneous_awg_cycle_renders_terminal_part_awg_and_mismatch_warning(self) -> None:
        ws_m1, ord_m1, res_m1, proof_m1, _ = _make_eda_repin_artifacts()
        base_h = ws_m1.get_harness("H01")
        sol = res_m1.primary_solution
        assert sol is not None

        def _override_awg(topo: HarnessTopologyV2) -> HarnessTopologyV2:
            new_conds = tuple(
                ConductorV2(
                    conductor_id=c.conductor_id,
                    terminals=c.terminals,
                    awg=18 if c.conductor_id.endswith("W2") else (22 if c.conductor_id.endswith("W3") else c.awg),
                    rated_current_ma=c.rated_current_ma,
                    length_mm=c.length_mm,
                    twisted_pair_group=c.twisted_pair_group,
                    shield_of=c.shield_of,
                    repin_cost_weight=c.repin_cost_weight,
                    wire_color=c.wire_color,
                    signal_hint=c.signal_hint,
                )
                for c in topo.conductors
            )
            return HarnessTopologyV2(
                harness_id=topo.harness_id,
                ends=topo.ends,
                conductors=new_conds,
                source=topo.source,
                continuity_tier=topo.continuity_tier,
                stock_qty=topo.stock_qty,
                unit_cost_cents=topo.unit_cost_cents,
            )

        before_mix = _override_awg(base_h)
        after_mix = _override_awg(sol.candidate.topology)
        ws_mix = WorkspaceEvidenceV2(
            snapshot_id=ws_m1.snapshot_id,
            source=ws_m1.source,
            boards=ws_m1.boards,
            connectors=ws_m1.connectors,
            inventory=(before_mix,),
            protected_signals=ws_m1.protected_signals,
            scope=ws_m1.scope,
            evidence_tier=ws_m1.evidence_tier,
            trust_verified=ws_m1.trust_verified,
        )
        sol_mix = SolveSolutionV2(
            rank=sol.rank,
            harness_id=sol.harness_id,
            verdict=sol.verdict,
            action_tier=sol.action_tier,
            total_cost=sol.total_cost,
            moved_terminals=sol.moved_terminals,
            cycle_complexity=sol.cycle_complexity,
            candidate=CandidateWiringV2(ws_mix.snapshot_id, sol.harness_id, after_mix, sol.moves, ord_m1.order_id),
            moves=sol.moves,
            compatible_boards=sol.compatible_boards,
        )
        res_mix = SolveResultV2(
            verdict="REPIN",
            snapshot_id=ws_mix.snapshot_id,
            order_id=ord_m1.order_id,
            solutions=(sol_mix,),
            before_hazards=res_m1.before_hazards,
            after_hazards=res_m1.after_hazards,
        )
        steps = plan_rework_steps(before_mix, after_mix, sol.moves, catalog=ws_mix.connector_catalog_map())
        self.assertEqual(len(steps), 3)
        self.assertTrue(all(st.terminal_part == "SXH-001T-P0.6" for st in steps))
        self.assertEqual([st.awg for st in steps], [18, 22, 18])
        self.assertTrue(all("异线径对调告警" in st.awg_mismatch_warning and "AWG18 / AWG22" in st.awg_mismatch_warning for st in steps))

        sop_html = render_rework_sop_html(ws_mix, ord_m1, res_mix, proof_m1)
        sop_md = render_rework_sop_md(ws_mix, ord_m1, res_mix, proof_m1)
        _assert_valid_offline_html(self, sop_html)
        for text in (sop_html, sop_md):
            self.assertIn("AWG18 / SXH-001T-P0.6", text)
            self.assertIn("AWG22 / SXH-001T-P0.6", text)
            self.assertIn("异线径告警", text)
            self.assertIn("异线径对调告警", text)
            self.assertIn("AWG18 / AWG22", text)


if __name__ == "__main__":
    unittest.main()
