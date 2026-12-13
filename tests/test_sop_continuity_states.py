"""Tests verifying continuity status parity across rework_sop.html, rework_sop.md, and wiring_viewer.html."""

from __future__ import annotations

import tempfile
import unittest

from harness.contracts import HarnessTopologyV2, WorkspaceEvidenceV2
from harness.evidence import import_continuity_receipt, workspace_continuity_status
from harness.io_utils import strict_json_object
from cases.benchmarks.verified_eda import load_eda_case
from harness.recheck import recheck_v2
from harness.reporting import (
    build_continuity_receipt_template,
    export_review_bundle,
    render_rework_sop_html,
    render_rework_sop_md,
    render_wiring_viewer_html,
)
from harness.solver import solve_v2
from tests._html_checks import _assert_valid_offline_html
from tests.test_sop_continuity_export import _simulate_js_export, _workspace_with_after_harness


class SopContinuityStatusParityTests(unittest.TestCase):
    """Cover failed, partial, unmeasured, and measured states across SOP and Viewer outputs."""

    def _assert_state_parity(
        self,
        ws_case: WorkspaceEvidenceV2,
        order,
        res,
        proof,
        hid: str,
        expected_status: str,
        sop_badge_cls: str,
        viewer_badge_cls: str,
        alert_kind: str | None = None,
        fault_snippet: str | None = None,
    ) -> None:
        self.assertEqual(workspace_continuity_status(ws_case, hid), expected_status)
        sop_html = render_rework_sop_html(ws_case, order, res, proof)
        viewer_html = render_wiring_viewer_html(ws_case, order, res, proof)
        sop_md = render_rework_sop_md(ws_case, order, res, proof)

        _assert_valid_offline_html(self, sop_html)
        v_val = _assert_valid_offline_html(self, viewer_html)
        embedded = strict_json_object("".join(v_val.viewer_json_chunks), f"viewer-{expected_status}")

        self.assertEqual(embedded["workspace"]["continuity_status"], expected_status)
        self.assertIn(
            f'<span class="badge {sop_badge_cls}" data-continuity-status="{expected_status}">通断: {expected_status}</span>',
            sop_html,
        )
        self.assertIn(
            f'<span class="badge {viewer_badge_cls}">continuity: {expected_status}</span>',
            viewer_html,
        )
        self.assertIn(f"**通断状态**: `{expected_status}`", sop_md)

        if expected_status != "measured":
            self.assertNotIn("通断: measured", sop_html)
            self.assertNotIn("continuity: measured", viewer_html)

        if alert_kind == "failed":
            self.assertIn('<section class="stop-box" data-continuity-alert="failed">', sop_html)
            self.assertIn("严禁上电或放行", sop_html)
            self.assertIn("通断实测未通过", sop_md)
            if fault_snippet:
                self.assertIn(fault_snippet, sop_html)
                self.assertIn(fault_snippet, sop_md)
        elif alert_kind == "partial":
            self.assertIn('<section class="warn-box" data-continuity-alert="partial">', sop_html)
            self.assertIn("严禁按已实测放行", sop_html)
            self.assertIn("通断实测不完整", sop_md)
        else:
            self.assertNotIn('data-continuity-alert="failed"', sop_html)
            self.assertNotIn('data-continuity-alert="partial"', sop_html)

        with tempfile.TemporaryDirectory() as tmp:
            summary = export_review_bundle(tmp, ws_case, order, res, proof)
            self.assertEqual(summary["continuity_status"], expected_status)

    def test_case01_all_four_continuity_states_and_failure_modes(self) -> None:
        ws_base, ord1, _ = load_eda_case("cases/case01_reuse.json")
        res1 = solve_v2(ws_base, ord1)
        proof1 = recheck_v2(ws_base, ord1, res1.primary_solution.candidate, res1) if res1.primary_solution else None
        tpl = build_continuity_receipt_template(ws_base, ord1, res1)
        hid = tpl["harness_id"]

        partial_receipt = _simulate_js_export(tpl)
        partial_receipt["pairs"] = [partial_receipt["pairs"][0]]
        ok_receipt = _simulate_js_export(tpl, pair_overrides={0: (True, 85), 1: (True, 90), 2: (True, 95), 3: (True, 80)})

        cases = (
            ("unmeasured", ws_base, "badge-warn", "b-warn", None, None),
            ("partial", import_continuity_receipt(ws_base, partial_receipt), "badge-warn", "b-warn", "partial", None),
            ("measured", import_continuity_receipt(ws_base, ok_receipt), "badge-pass", "b-pass", None, None),
            (
                "failed",
                import_continuity_receipt(ws_base, _simulate_js_export(tpl, pair_overrides={1: (False, None)})),
                "badge-unsat",
                "b-unsat",
                "failed",
                "实测断路",
            ),
            (
                "failed",
                import_continuity_receipt(
                    ws_base, _simulate_js_export(tpl, max_resistance_mohm=500, pair_overrides={2: (True, 720)})
                ),
                "badge-unsat",
                "b-unsat",
                "failed",
                "720 mΩ",
            ),
            (
                "failed",
                import_continuity_receipt(
                    ws_base, _simulate_js_export(tpl, extra_short_pairs=[("A", "1", "B", "2", 15)])
                ),
                "badge-unsat",
                "b-unsat",
                "failed",
                "未声明短路导通",
            ),
        )
        for idx, (status, ws_case, sop_cls, viewer_cls, alert, snippet) in enumerate(cases):
            with self.subTest(idx=idx, status=status, snippet=snippet):
                self._assert_state_parity(
                    ws_case, ord1, res1, proof1, hid, status, sop_cls, viewer_cls, alert, snippet
                )

    def test_case02_repin_and_case03_unsat_failed_partial_measured_states(self) -> None:
        ws2, ord2, _ = load_eda_case("cases/case02_repin.json")
        res2 = solve_v2(ws2, ord2)
        proof2 = recheck_v2(ws2, ord2, res2.primary_solution.candidate, res2) if res2.primary_solution else None
        tpl2 = build_continuity_receipt_template(ws2, ord2, res2)
        ws2_after = _workspace_with_after_harness(ws2, res2)

        ws2_failed = import_continuity_receipt(ws2_after, _simulate_js_export(tpl2, pair_overrides={0: (False, None)}))
        self._assert_state_parity(ws2_failed, ord2, res2, proof2, "H01", "failed", "badge-unsat", "b-unsat", "failed", "实测断路")

        ws2_measured = import_continuity_receipt(ws2_after, _simulate_js_export(tpl2))
        self._assert_state_parity(ws2_measured, ord2, res2, proof2, "H01", "measured", "badge-pass", "b-pass")

        ws3, ord3, _ = load_eda_case("cases/case03_unsat.json")
        res3 = solve_v2(ws3, ord3)
        tpl3 = build_continuity_receipt_template(ws3, ord3, res3)
        ws3_failed = import_continuity_receipt(ws3, _simulate_js_export(tpl3, pair_overrides={0: (False, None)}))
        self._assert_state_parity(ws3_failed, ord3, res3, None, "H01", "failed", "badge-unsat", "b-unsat", "failed", "实测断路")

    def test_continuity_status_isolated_per_harness_in_multi_harness_workspace(self) -> None:
        ws_base, ord1, _ = load_eda_case("cases/case01_reuse.json")
        res1 = solve_v2(ws_base, ord1)
        h01 = ws_base.get_harness("H01")
        h02 = HarnessTopologyV2(
            harness_id="H02",
            ends=h01.ends,
            conductors=h01.conductors,
            source=h01.source,
            continuity_tier="unmeasured",
        )
        ws_two = WorkspaceEvidenceV2(
            snapshot_id=ws_base.snapshot_id,
            source=ws_base.source,
            boards=ws_base.boards,
            connectors=ws_base.connectors,
            inventory=(h01, h02),
            protected_signals=ws_base.protected_signals,
            scope=ws_base.scope,
            evidence_tier=ws_base.evidence_tier,
            trust_verified=ws_base.trust_verified,
        )
        tpl = build_continuity_receipt_template(ws_base, ord1, res1)
        from harness.evidence.continuity import receipt_identity
        second = {**tpl, **receipt_identity(ws_two, h02, ord1.order_id)}
        ws_h02_measured = import_continuity_receipt(ws_two, _simulate_js_export(second))

        self.assertEqual(workspace_continuity_status(ws_h02_measured, "H02"), "measured")
        self._assert_state_parity(ws_h02_measured, ord1, res1, None, "H01", "unmeasured", "badge-warn", "b-warn")


if __name__ == "__main__":
    unittest.main()
