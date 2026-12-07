"""Comprehensive tests for V2 deterministic reporting suite and complex engineering scenarios."""

from __future__ import annotations

import csv
import io
import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

from cases.benchmarks import list_scenarios, load_scenario
from harness.catalog import ConnectorCatalog
from harness.contracts import (
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    CandidateWiringV2,
    CompatibilityFinding,
    ConductorV2,
    ContinuityMeasurement,
    DualCertificate,
    FleetCoverResultV2,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    MoveOperation,
    RecheckProofV2,
    RelaxationSuggestion,
    SolveResultV2,
    SolveSolutionV2,
    TerminalRef,
    UnsatCertificate,
    WorkspaceEvidenceV2,
)
from harness.io_utils import sha256_bytes, strict_json_object
from harness.reporting import (
    build_continuity_receipt_template,
    build_viewer_payload,
    compute_continuity_status,
    export_review_bundle,
    plan_rework_steps,
    render_compat_matrix_csv,
    render_compat_matrix_md,
    render_rework_sop_html,
    render_rework_sop_md,
    render_stock_recommendation_md,
    render_wiring_svg,
    render_wiring_viewer_html,
    resolve_connector_views,
)
from harness.legacy_bridge import load_v1_case_order

_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})


class _HTMLStructureValidator(HTMLParser):
    """Lightweight HTML5 structural and zero-external-asset validator."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.external_refs: list[str] = []
        self.viewer_json_chunks: list[str] = []
        self._in_viewer_json = False
        self._in_raw_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("script", "link", "img", "iframe"):
            for key in ("src", "href"):
                val = attr_map.get(key, "").strip()
                if val and (val.startswith(("http://", "https://", "//")) or "cdn" in val.lower()):
                    self.external_refs.append(f"<{t} {key}={val!r}>")
        if t == "script" and attr_map.get("id") == "viewer-data":
            self._in_viewer_json = True
        if t in ("script", "style"):
            self._in_raw_tag = t
        if t not in _VOID_TAGS:
            self.stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_viewer_json:
            self._in_viewer_json = False
        if t == self._in_raw_tag:
            self._in_raw_tag = None
        if t in _VOID_TAGS:
            return
        if not self.stack or self.stack[-1] != t:
            self.errors.append(f"Mismatched closing tag </{t}> (stack tail: {self.stack[-3:]})")
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_viewer_json:
            self.viewer_json_chunks.append(data)
        if self._in_raw_tag == "style" and "@import" in data.lower() and "http" in data.lower():
            self.external_refs.append("CSS @import external URL")


def _assert_valid_offline_html(tc: unittest.TestCase, html_text: str) -> _HTMLStructureValidator:
    tc.assertTrue(html_text.lstrip().startswith("<!DOCTYPE html>"))
    validator = _HTMLStructureValidator()
    validator.feed(html_text)
    validator.close()
    tc.assertEqual(validator.errors, [], f"HTML structure errors: {validator.errors}")
    tc.assertEqual(validator.stack, [], f"Unclosed HTML tags: {validator.stack}")
    tc.assertEqual(validator.external_refs, [], f"External asset references found: {validator.external_refs}")
    for forbidden in ("cdnjs.", "unpkg.com", "jsdelivr", "fonts.googleapis.com"):
        tc.assertNotIn(forbidden, html_text.lower())
    return validator


def _apply_moves_to_topology(
    topo: HarnessTopologyV2,
    moves: list[MoveOperation],
) -> HarnessTopologyV2:
    """Apply MoveOperations to a HarnessTopologyV2 to produce an after-topology for tests."""
    move_map = {(m.conductor_id, m.end_id): m for m in moves if m.action == "move"}
    new_conds = []
    for cond in topo.conductors:
        new_terms = []
        for t in cond.terminals:
            op = move_map.get((cond.conductor_id, t.end_id))
            if op is not None and op.from_cavity == t.cavity_id and op.to_cavity is not None:
                new_terms.append(
                    TerminalRef(
                        end_id=t.end_id,
                        cavity_id=op.to_cavity,
                        connector_ref=t.connector_ref,
                        crimp_part=t.crimp_part,
                        parked=t.parked,
                    )
                )
            else:
                new_terms.append(t)
        new_conds.append(
            ConductorV2(
                conductor_id=cond.conductor_id,
                terminals=tuple(new_terms),
                awg=cond.awg,
                rated_current_ma=cond.rated_current_ma,
                length_mm=cond.length_mm,
                twisted_pair_group=cond.twisted_pair_group,
                shield_of=cond.shield_of,
                repin_cost_weight=cond.repin_cost_weight,
                wire_color=cond.wire_color,
                signal_hint=cond.signal_hint,
            )
        )
    return HarnessTopologyV2(
        harness_id=topo.harness_id,
        ends=topo.ends,
        conductors=tuple(new_conds),
        source=topo.source,
        continuity_tier=topo.continuity_tier,
        stock_qty=topo.stock_qty,
        unit_cost_cents=topo.unit_cost_cents,
    )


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
    """End-to-end verification of all reporting generators on M1 real evidence and V2 scenarios."""

    def _make_m1_repin_artifacts(self):
        ws, order, _ = load_v1_case_order("cases/case02_repin.json")
        base_h = ws.get_harness("H01")
        moves = (
            MoveOperation("H01-W2", "B", "move", "2", "3", cost=100, step_order=1, note="TX->RX"),
            MoveOperation("H01-W3", "B", "move", "3", "2", cost=100, step_order=2, note="RX->TX"),
        )
        after_h = _apply_moves_to_topology(base_h, list(moves))
        cand = CandidateWiringV2(ws.snapshot_id, "H01", after_h, moves, order.order_id)
        sol = SolveSolutionV2(
            rank=1,
            harness_id="H01",
            verdict="REPIN",
            action_tier=ACTION_TIER_REPIN_SINGLE_END,
            total_cost=200,
            moved_terminals=2,
            cycle_complexity=1,
            candidate=cand,
            moves=moves,
            dual_certificate=DualCertificate("sap", ("H01-W1", "H01-W2", "H01-W3", "H01-W4"), ("1", "2", "3", "4"), (0, 0, 0, 0), (0, 100, 100, 0), 200, True),
            compatible_boards=("subB1",),
            incompatible_boards=("subB0",),
        )
        h_before_b1 = HazardAssessment(
            "subB1", "J1", "H01", "before", False, "S1", "SIGNAL_CONTENTION",
            (CompatibilityFinding("S1", "TX_TX_CONTENTION", "mainA.TX 与 subB1.TX 推挽互顶", "subB1", "J1", ("2",), ("H01-W2",), ("MAIN_TX", "SUB_TX")),),
        )
        h_after_b0 = HazardAssessment(
            "subB0", "J1", "H01", "after", False, "S1", "SIGNAL_CONTENTION",
            (CompatibilityFinding("S1", "TX_TX_CONTENTION", "改后线束误插 subB0 触发 TX-TX 冲突", "subB0", "J1", ("2",), ("H01-W3",), ("MAIN_TX", "SUB_TX")),),
        )
        h_before_b0 = HazardAssessment("subB0", "J1", "H01", "before", True, "SAFE", "COMPATIBLE")
        h_after_b1 = HazardAssessment("subB1", "J1", "H01", "after", True, "SAFE", "COMPATIBLE")
        cells = (
            MatrixCellV2("mainA", "subB1", "H01", True, False, True, "REPIN", 2, 200, h_before_b1, h_after_b1, False),
            MatrixCellV2("mainA", "subB0", "H01", False, True, False, "REPIN", 2, 200, h_before_b0, h_after_b0, True),
        )
        res = SolveResultV2(
            verdict="REPIN",
            snapshot_id=ws.snapshot_id,
            order_id=order.order_id,
            solutions=(sol,),
            before_hazards=(h_before_b1, h_before_b0),
            after_hazards=(h_after_b1, h_after_b0),
            matrix=cells,
        )
        proof = RecheckProofV2(
            passed=True,
            snapshot_id=ws.snapshot_id,
            verdict="REPIN",
            candidate_sha256="a" * 64,
            candidate_bytes=512,
            merged_net_count=4,
            s0_findings_count=0,
            s1_findings_count=0,
            dual_verified=True,
            moves_verified=2,
            cost_verified=200,
            matrix_verified=True,
            before_hazards=(h_before_b1,),
            after_hazards=(h_after_b0,),
            detail="独立并查集连通与互补松弛核验通过",
        )
        return ws, order, res, proof, cells

    def test_m1_real_bridge_full_bundle_and_determinism(self) -> None:
        ws, order, res, proof, cells = self._make_m1_repin_artifacts()
        self.assertEqual(ws.evidence_tier, "eda_verified")

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            s1 = export_review_bundle(tmp1, ws, order, res, proof, cells)
            s2 = export_review_bundle(tmp2, ws, order, res, proof, cells)

            expected_files = (
                "audit_summary.json",
                "compat_matrix.md",
                "compat_matrix.csv",
                "rework_sop.md",
                "rework_sop.html",
                "wiring_viewer.html",
                "stock_recommendation.md",
                "continuity_receipt_template.json",
            )
            self.assertEqual(s1["bundle_id"], s2["bundle_id"])
            self.assertEqual(s1["audit_summary_sha256"], s2["audit_summary_sha256"])
            self.assertEqual(s1["matrix_summary"]["regression_count"], 1)
            self.assertEqual(s1["continuity_status"], "unmeasured")

            for fname in expected_files:
                p1 = Path(tmp1) / fname
                p2 = Path(tmp2) / fname
                self.assertTrue(p1.is_file(), f"Missing {fname}")
                b1 = p1.read_bytes()
                b2 = p2.read_bytes()
                self.assertEqual(b1, b2, f"Non-deterministic output for {fname}")
                if fname != "audit_summary.json":
                    self.assertEqual(s1["files"][fname]["sha256"], sha256_bytes(b1))
                    self.assertEqual(s1["files"][fname]["size"], len(b1))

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

            # Verify continuity receipt template is directly compatible with ContinuityMeasurement & import_continuity_receipt
            tpl = strict_json_object((Path(tmp1) / "continuity_receipt_template.json").read_bytes(), "tpl")
            self.assertEqual(tpl["schema"], "continuity-receipt/1")
            self.assertEqual(len(tpl["pairs"]), 4)
            filled_pairs = tuple(
                (p["end_a"], p["cavity_a"], p["end_b"], p["cavity_b"], 120) for p in tpl["pairs"]
            )
            meas = ContinuityMeasurement(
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
                proof = RecheckProofV2(True, ws.snapshot_id, "REPIN", merged_net_count=expected_circuits - 1, dual_verified=True)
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
        self.assertIn("Y:W_PWR", html_y)
        self.assertIn("Y:W_GND", html_y)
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
            self.assertIn("S0 烧板误插防控清单", fl_stock_md)
            fl_mat_md = (Path(tmp) / "compat_matrix.md").read_text(encoding="utf-8")
            self.assertIn("S0", fl_mat_md)

    def test_unsat_case_renders_stop_banner_hall_witness_and_relaxations(self) -> None:
        ws, order, _ = load_v1_case_order("cases/case03_unsat.json")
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
        ws_m1, ord_m1, res_m1, proof_m1, cells_m1 = self._make_m1_repin_artifacts()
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

    def test_heterogeneous_awg_cycle_renders_terminal_part_awg_and_mismatch_warning(self) -> None:
        ws_m1, ord_m1, res_m1, proof_m1, _ = self._make_m1_repin_artifacts()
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
