"""Scenario factories, rework cycles, and end-to-end report bundle tests."""

from __future__ import annotations

import csv
import io
import re
import tempfile
import unittest

from pathlib import Path

from cases.benchmarks import list_scenarios, load_scenario

from harness.contracts import (
    CompatibilityFinding,
    ContinuityMeasurement,
    HallWitness,
    MoveOperation,
    RecheckProofV2,
    RelaxationSuggestion,
    SolveResultV2,
    UnsatCertificate,
    WorkspaceEvidenceV2,
)
from harness.io_utils import sha256_bytes, strict_json_object
from harness.reporting import (
    compute_continuity_status,
    export_review_bundle,
    plan_rework_steps,
    render_rework_sop_html,
    render_rework_sop_md,
    render_stock_recommendation_md,
    render_wiring_viewer_html,
)
from cases.benchmarks.verified_eda import load_eda_case

from tests._html_checks import _assert_valid_offline_html
from tests._reporting_fixtures import _make_eda_repin_artifacts


def _simulate_rework_steps_invariant(
    tc: unittest.TestCase,
    initial_occ: dict[str, str],
    steps,
    expected_final_occ: dict[str, str],
    end_id: str,
) -> None:
    """Verify cavity occupancy invariant: destination is ALWAYS vacant before insertion."""
    occ = dict(initial_occ)  # cavity_id -> conductor_id
    temp_slot: str | None = None
    for st in steps:
        if st.end_id != end_id:
            continue
        if st.phase == "extract_to_temp":
            tc.assertIsNone(temp_slot, f"TEMP_PARK already occupied by {temp_slot} at step {st.step_no}")
            tc.assertEqual(occ.get(st.from_cavity), st.conductor_id)
            del occ[st.from_cavity]
            temp_slot = st.conductor_id
        elif st.phase == "move_to_vacant":
            tc.assertEqual(occ.get(st.from_cavity), st.conductor_id)
            tc.assertNotIn(st.to_cavity, occ, f"Target cavity {st.to_cavity} NOT vacant at step {st.step_no}")
            del occ[st.from_cavity]
            occ[st.to_cavity] = st.conductor_id
        elif st.phase == "insert_from_temp":
            tc.assertEqual(temp_slot, st.conductor_id)
            tc.assertNotIn(st.to_cavity, occ, f"Target cavity {st.to_cavity} NOT vacant at step {st.step_no}")
            temp_slot = None
            occ[st.to_cavity] = st.conductor_id
        elif st.phase in ("park", "remove"):
            tc.assertEqual(occ.get(st.from_cavity), st.conductor_id)
            del occ[st.from_cavity]
        elif st.phase == "add":
            tc.assertNotIn(st.to_cavity, occ, f"Target cavity {st.to_cavity} NOT vacant for add at step {st.step_no}")
            occ[st.to_cavity] = st.conductor_id
    tc.assertIsNone(temp_slot, "TEMP_PARK must be empty after completing all rework steps")
    tc.assertEqual(occ, expected_final_occ)


class ReworkCycleDecompositionTests(unittest.TestCase):
    """Verify deterministic permutation cycle decomposition & poka-yoke occupancy invariants."""

    def test_two_cycle_uses_temp_park_and_preserves_vacant_invariant(self) -> None:
        moves = [
            MoveOperation("W2", "B", "move", "2", "3", cost=100, step_order=1),
            MoveOperation("W3", "B", "move", "3", "2", cost=100, step_order=2),
        ]
        steps = plan_rework_steps(None, None, moves)
        self.assertEqual([s.phase for s in steps], ["extract_to_temp", "move_to_vacant", "insert_from_temp"])
        self.assertIn("2-cycle", steps[0].cycle_group)
        _simulate_rework_steps_invariant(
            self,
            {"1": "W1", "2": "W2", "3": "W3", "4": "W4"},
            steps,
            {"1": "W1", "2": "W3", "3": "W2", "4": "W4"},
            "B",
        )

    def test_three_cycle_plus_two_cycle_simultaneous(self) -> None:
        moves = [
            MoveOperation("W23", "B", "move", "23", "24", cost=100, step_order=1),
            MoveOperation("W24", "B", "move", "24", "25", cost=100, step_order=2),
            MoveOperation("W25", "B", "move", "25", "23", cost=100, step_order=3),
            MoveOperation("W29", "B", "move", "29", "30", cost=100, step_order=4),
            MoveOperation("W30", "B", "move", "30", "29", cost=100, step_order=5),
        ]
        steps = plan_rework_steps(None, None, moves)
        # 3-cycle => 4 bench steps, 2-cycle => 3 bench steps => 7 total
        self.assertEqual(len(steps), 7)
        self.assertTrue(any("3-cycle" in s.cycle_group for s in steps))
        self.assertTrue(any("2-cycle" in s.cycle_group for s in steps))
        initial = {"23": "W23", "24": "W24", "25": "W25", "29": "W29", "30": "W30"}
        expected = {"24": "W23", "25": "W24", "23": "W25", "30": "W29", "29": "W30"}
        _simulate_rework_steps_invariant(self, initial, steps, expected, "B")

    def test_open_chain_with_park_and_add_needs_no_temp_staging(self) -> None:
        moves = [
            MoveOperation("W7", "B", "park", "7", None, cost=200, step_order=1),
            MoveOperation("W5", "B", "move", "5", "6", cost=100, step_order=2),
            MoveOperation("W6", "B", "move", "6", "7", cost=100, step_order=3),
            MoveOperation("W_NEW", "B", "add", None, "5", cost=500, step_order=4),
        ]
        steps = plan_rework_steps(None, None, moves)
        self.assertFalse(any(s.phase == "extract_to_temp" for s in steps))
        self.assertEqual([s.phase for s in steps], ["park", "move_to_vacant", "move_to_vacant", "add"])
        _simulate_rework_steps_invariant(
            self,
            {"5": "W5", "6": "W6", "7": "W7"},
            steps,
            {"5": "W_NEW", "6": "W5", "7": "W6"},
            "B",
        )


class ScenarioFactoryTests(unittest.TestCase):
    """Validate all 5 complex synthetic benchmark scenarios and epistemic honesty."""

    def test_all_five_scenarios_load_and_mark_synthetic_benchmark(self) -> None:
        names = list_scenarios()
        self.assertEqual(
            names,
            (
                "industrial_16pin_mixed",
                "y_branch_dual_daughter",
                "both_end_weighted_repin",
                "high_density_40pin_benchmark",
                "fleet_set_cover_matrix",
            ),
        )
        for name in names:
            with self.subTest(scenario=name):
                ws, order = load_scenario(name)
                self.assertEqual(ws.evidence_tier, "synthetic_benchmark")
                self.assertFalse(ws.trust_verified)
                for b in ws.boards:
                    self.assertEqual(b.evidence_tier, "synthetic_benchmark")
                self.assertTrue(order.order_id)
                self.assertIn(order.host_board_id, ws.board_map())

    def test_scenario_structural_properties(self) -> None:
        ws16, ord16 = load_scenario("industrial_16pin_mixed")
        self.assertEqual(ws16.connectors[0].rows, 2)
        self.assertEqual(ws16.connectors[0].circuits, 16)
        self.assertIn("16", ord16.empty_locks_for_end("B"))

        ws_y, _ = load_scenario("y_branch_dual_daughter")
        y_harness = ws_y.get_harness("H_Y_DUAL_01")
        self.assertEqual(len(y_harness.ends), 3)
        self.assertTrue(y_harness.conductor_map()["W_PWR"].is_branch)
        self.assertTrue(y_harness.conductor_map()["W_GND"].is_branch)

        ws_wt, ord_wt = load_scenario("both_end_weighted_repin")
        self.assertEqual(ord_wt.movable_ends, frozenset({"A", "B"}))
        self.assertEqual(ord_wt.cost_model.weight_for_end("A"), 300)
        self.assertEqual(ord_wt.cost_model.weight_for_end("B"), 100)
        self.assertEqual(len(ws_wt.inventory), 3)

        ws40, ord40 = load_scenario("high_density_40pin_benchmark")
        self.assertEqual(ws40.connectors[0].rows, 2)
        self.assertEqual(ws40.connectors[0].circuits, 40)
        self.assertEqual(len(ws40.get_harness("H40_PARTIAL_37W").conductors), 37)
        self.assertEqual(ord40.empty_locks_for_end("B"), frozenset({"39", "40"}))

        ws_fl, _ = load_scenario("fleet_set_cover_matrix")
        hosts = [b for b in ws_fl.boards if b.role == "host"]
        daughters = [b for b in ws_fl.boards if b.role == "daughter"]
        self.assertEqual(len(hosts), 2)
        self.assertEqual(len(daughters), 6)
        self.assertEqual(len(ws_fl.inventory), 5)

        with self.assertRaises(KeyError):
            load_scenario("nonexistent_scenario")


class ReportingSuiteAndBundleTests(unittest.TestCase):

    def test_m1_real_bridge_full_bundle_and_determinism(self) -> None:
        ws, order, res, proof, cells = _make_eda_repin_artifacts()
        self.assertEqual(ws.evidence_tier, "eda_verified")

        with (
            tempfile.TemporaryDirectory() as tmp1,
            tempfile.TemporaryDirectory() as tmp2,
            tempfile.TemporaryDirectory() as tmp_extra,
            tempfile.TemporaryDirectory() as tmp_single,
        ):
            s1 = export_review_bundle(tmp1, ws, order, res, proof, cells)
            s2 = export_review_bundle(tmp2, ws, order, res, proof, cells)

            # Default bundle with len(cells) == 2 emits core files + matrix CSV/MD,
            # while omitting extras (rework_sop.md, continuity_receipt_template.json, stock_recommendation.md).
            expected_default_files = (
                "audit_summary.json",
                "candidate.json",
                "compat_matrix.md",
                "compat_matrix.csv",
                "rework_sop.html",
                "wiring_viewer.html",
            )
            self.assertEqual(set(p.name for p in Path(tmp1).iterdir()), set(expected_default_files))
            self.assertEqual(s1["bundle_id"], s2["bundle_id"])
            self.assertEqual(s1["audit_summary_sha256"], s2["audit_summary_sha256"])
            self.assertEqual(s1["matrix_summary"]["regression_count"], 1)
            self.assertEqual(s1["continuity_status"], "unmeasured")

            for fname in expected_default_files:
                p1 = Path(tmp1) / fname
                p2 = Path(tmp2) / fname
                self.assertTrue(p1.is_file(), f"Missing {fname}")
                b1 = p1.read_bytes()
                b2 = p2.read_bytes()
                self.assertEqual(b1, b2, f"Non-deterministic output for {fname}")
                if fname != "audit_summary.json":
                    self.assertEqual(s1["files"][fname]["sha256"], sha256_bytes(b1))
                    self.assertEqual(s1["files"][fname]["size"], len(b1))

            # Single-cell default bundle also omits compat_matrix.{md,csv}
            export_review_bundle(tmp_single, ws, order, res, proof, cells[:1])
            self.assertEqual(
                {p.name for p in Path(tmp_single).iterdir()},
                {"audit_summary.json", "candidate.json", "rework_sop.html", "wiring_viewer.html"},
            )

            # include_extras=True writes the full deliverable suite including standalone markdown and receipt template
            s_extra = export_review_bundle(tmp_extra, ws, order, res, proof, cells, include_extras=True)
            expected_extra_files = (
                "audit_summary.json",
                "candidate.json",
                "compat_matrix.md",
                "compat_matrix.csv",
                "rework_sop.md",
                "rework_sop.html",
                "wiring_viewer.html",
                "stock_recommendation.md",
                "continuity_receipt_template.json",
            )
            self.assertEqual({p.name for p in Path(tmp_extra).iterdir()}, set(expected_extra_files))
            for fname in expected_extra_files:
                if fname != "audit_summary.json":
                    data = (Path(tmp_extra) / fname).read_bytes()
                    self.assertEqual(s_extra["files"][fname]["sha256"], sha256_bytes(data))
                    self.assertEqual(s_extra["files"][fname]["size"], len(data))

            # Validate HTML structure and zero external links
            viewer_html = (Path(tmp1) / "wiring_viewer.html").read_text(encoding="utf-8")
            sop_html = (Path(tmp1) / "rework_sop.html").read_text(encoding="utf-8")
            v_val = _assert_valid_offline_html(self, viewer_html)
            _assert_valid_offline_html(self, sop_html)

            # Verify embedded viewer-data JSON & evidence drawer data completeness
            embedded_json = strict_json_object("".join(v_val.viewer_json_chunks), "viewer-data")
            self.assertEqual(embedded_json["workspace"]["evidence_tier"], "eda_verified")
            self.assertEqual(embedded_json["workspace"]["continuity_status"], "unmeasured")
            self.assertIn("mainA", embedded_json["boards"])
            self.assertIn("subB1", embedded_json["boards"])
            pin2 = embedded_json["boards"]["mainA"]["connectors"]["J1"]["pins"]["2"]
            self.assertEqual(pin2["net_name"], "MAIN_TX")
            self.assertIn("U1.3", pin2["device_pins"])
            self.assertTrue(pin2["sources"])
            self.assertIn("docs/connector-jst-xh4.md", embedded_json["housing_specs"]["XHP-4"]["citations"])

            # Verify CSV parses cleanly and flags regression
            csv_text = (Path(tmp1) / "compat_matrix.csv").read_text(encoding="utf-8")
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertEqual(len(rows), 2)
            reg_rows = [r for r in rows if r["regression_risk"] == "true"]
            self.assertEqual(len(reg_rows), 1)
            self.assertEqual(reg_rows[0]["target_board_id"], "subB0")

            # Verify embedded receipt template inside rework_sop.html matches standalone extra file & schema
            tpl_match = re.search(
                r'<script[^>]*id="continuity-receipt-template"[^>]*>(.*?)</script>',
                sop_html,
                re.DOTALL,
            )
            self.assertIsNotNone(tpl_match, "Missing embedded continuity-receipt-template script in rework_sop.html")
            tpl = strict_json_object(tpl_match.group(1), "embedded-tpl")
            tpl_extra = strict_json_object((Path(tmp_extra) / "continuity_receipt_template.json").read_bytes(), "tpl-extra")
            self.assertEqual(tpl, tpl_extra)
            self.assertEqual(tpl["schema"], "continuity-receipt/1")
            self.assertEqual(len(tpl["pairs"]), 4)
            filled_pairs = tuple(
                (p["end_a"], p["cavity_a"], p["end_b"], p["cavity_b"], 120) for p in tpl["pairs"]
            )
            meas = ContinuityMeasurement(
                snapshot_id=tpl["snapshot_id"], topology_sha256=tpl["topology_sha256"], max_resistance_mohm=500,
                measurement_id="meas-m1-verified",
                harness_id=tpl["harness_id"],
                measured_at="2026-12-05T20:30:00Z",
                operator="eng-zhang",
                instrument="Fluke-87V",
                pairs=filled_pairs,
                all_passed=True,
            )
            ws_measured = WorkspaceEvidenceV2(
                snapshot_id=ws.snapshot_id,
                source=ws.source,
                boards=ws.boards,
                connectors=ws.connectors,
                inventory=ws.inventory,
                protected_signals=ws.protected_signals,
                scope=ws.scope,
                continuity_measurements=(meas,),
                evidence_tier=ws.evidence_tier,
                trust_verified=ws.trust_verified,
            )
            status_after, readings = compute_continuity_status(ws_measured, "H01", res.primary_solution.candidate.topology)
            self.assertEqual(status_after, "measured")
            self.assertIn("A:1->B:1", readings)

            # Partial continuity test (only 1 of 4 pairs measured)
            meas_partial = ContinuityMeasurement(
                snapshot_id=tpl["snapshot_id"], topology_sha256=tpl["topology_sha256"], max_resistance_mohm=500,
                measurement_id="meas-m1-partial",
                harness_id="H01",
                measured_at="2026-12-05T20:30:00Z",
                operator="eng-zhang",
                instrument="Fluke-87V",
                pairs=(("A", "1", "B", "1", 110),),
                all_passed=False,
            )
            ws_partial = WorkspaceEvidenceV2(
                snapshot_id=ws.snapshot_id,
                source=ws.source,
                boards=ws.boards,
                connectors=ws.connectors,
                inventory=ws.inventory,
                protected_signals=ws.protected_signals,
                continuity_measurements=(meas_partial,),
            )
            status_partial, _ = compute_continuity_status(ws_partial, "H01", res.primary_solution.candidate.topology)
            self.assertEqual(status_partial, "partial")

    def test_unsat_case_renders_stop_banner_hall_witness_and_relaxations(self) -> None:
        ws, order, _ = load_eda_case("cases/case03_unsat.json")
        cert = UnsatCertificate(
            stage="HARD_PHYSICAL",
            reason="subB0 与 subB1 在孔 2/3 上 TX/RX 方向冲突，单一无源线束无法同时直连兼容",
            hall_witnesses=(HallWitness(("W2", "W3"), ("2",), ("subB0", "subB1"), "W2/W3 竞争同一空位"),),
            minimal_conflict_boards=("subB0", "subB1"),
            minimal_unsat_constraints=("require(subB0)", "require(subB1)"),
            findings=(CompatibilityFinding("S1", "CONFLICT_TX_RX", "孔 2/3 同时需要交叉与直通", "subB1", "J1", ("2", "3"), ("W2", "W3")),),
            relaxations=(
                RelaxationSuggestion(1, "SPLIT_HARNESS", "为 subB0 与 subB1 分别配置 H01 与 H02 两款线束", ("single_harness",), 200, "PASS", "H02", 0),
                RelaxationSuggestion(2, "ADAPTER_BOARD", "加装 UART 交叉跳线转接板", ("no_adapter",), 10000, "PASS"),
            ),
        )
        res = SolveResultV2("UNSAT", ws.snapshot_id, order.order_id, unsat_certificate=cert, reason=cert.reason)
        proof = RecheckProofV2(True, ws.snapshot_id, "UNSAT", hall_verified=True, detail="Hall 见证集独立核验通过")

        sop_md = render_rework_sop_md(ws, order, res, proof)
        sop_html = render_rework_sop_html(ws, order, res, proof)
        stock_md = render_stock_recommendation_md(ws, order, res, proof)
        viewer_html = render_wiring_viewer_html(ws, order, res, proof)

        self.assertIn("STOP · 禁止改针作业", sop_md)
        self.assertIn("SPLIT_HARNESS", sop_md)
        self.assertIn("STOP · 禁止改针作业", sop_html)
        self.assertIn("最小冲突板卡子集", stock_md)
        self.assertIn("Hall", viewer_html)
        _assert_valid_offline_html(self, sop_html)
        _assert_valid_offline_html(self, viewer_html)


if __name__ == "__main__":
    unittest.main()
