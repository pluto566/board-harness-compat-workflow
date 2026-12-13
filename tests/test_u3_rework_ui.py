"""Re-crimp SOP, LCSC BOM, and offline UI tests."""

from __future__ import annotations

import re
import unittest
from dataclasses import replace
from pathlib import Path

from harness.contracts import TargetSpec, WorkOrderV2

from cases.benchmarks.verified_eda import load_eda_case

from harness.recheck import recheck_v2

from harness.reporting import (
    plan_rework_steps,
    render_rework_sop_html,
    render_rework_sop_md,
    render_wiring_viewer_html,
)
from harness.reporting.sop_planner import _build_sop_context
from harness.solver import solve_v2

from tests._html_checks import _assert_valid_offline_html

from tests.test_u3_constraints_and_ui import _make_4pin_fixture


class U3ReworkUiTests(unittest.TestCase):

    def test_recrimp_new_and_lcsc_bom_in_sop_html_and_md(self) -> None:
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        order_recrimp = replace(order, repin_mode="recrimp_new")
        res = solve_v2(ws, order_recrimp)
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        proof = recheck_v2(ws, order_recrimp, res.primary_solution.candidate, res)

        ctx = _build_sop_context(ws, order_recrimp, res, proof)
        self.assertTrue(ctx["recrimp_summary"]["enabled"])
        self.assertEqual(ctx["recrimp_summary"]["total_new_crimps"], 2)
        self.assertTrue(ctx["lcsc_bom_items"])

        sop_html = render_rework_sop_html(ws, order_recrimp, res, proof)
        _assert_valid_offline_html(self, sop_html)
        self.assertIn("【重压新端子模式】原退针端子报废，严禁回插旧端子，须剪断重压新端子", sop_html)
        self.assertIn("recrimp-bom-box", sop_html)
        self.assertIn("btn-copy-lcsc-bom", sop_html)
        self.assertIn("一键复制立创商城料号清单", sop_html)
        self.assertIn("SXH-001T-P0.6", sop_html)

        sop_md = render_rework_sop_md(ws, order_recrimp, res, proof)
        self.assertIn("重压新端子模式", sop_md)
        self.assertIn("SXH-001T-P0.6", sop_md)

        # Verify housing/header lcsc_part also appear in LCSC BOM copy block when catalog provides them.
        ws_lcsc, _ = _make_4pin_fixture()
        ord_lcsc = WorkOrderV2(
            order_id="LCSC-BOM",
            host_board_id="main",
            targets=(TargetSpec("sub_near", "J1", "B"),),
            candidate_harnesses=("H_SPAN",),
            movable_ends=frozenset({"B"}),
            repin_mode="recrimp_new",
        )
        res_lcsc = solve_v2(ws_lcsc, ord_lcsc)
        sop_lcsc_html = render_rework_sop_html(ws_lcsc, ord_lcsc, res_lcsc)
        self.assertIn("C999999", sop_lcsc_html)
        self.assertIn("C158012", sop_lcsc_html)

        # Verify plan_rework_steps counts only move/add (not park) in recrimp summary context.
        steps = plan_rework_steps(
            ws.get_harness(res.primary_solution.harness_id),
            res.primary_solution.candidate.topology,
            res.primary_solution.moves,
            catalog=ws.connector_catalog_map(),
            repin_mode="recrimp_new",
        )
        self.assertTrue(any("【重压新端子模式】" in s.safety_check for s in steps))

    def test_offline_ui_controls_and_zero_external_urls(self) -> None:
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        res = solve_v2(ws, order)
        assert res.primary_solution is not None
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)

        viewer_html = render_wiring_viewer_html(ws, order, res, proof)
        _assert_valid_offline_html(self, viewer_html)
        for token in (
            'id="chk-diff-only"',
            'id="signal-filter-group"',
            'data-sig="PWR"',
            'data-sig="GND"',
            'data-sig="UART"',
            'data-sig="I2C"',
            'data-sig="SPI"',
            'data-sig="CAN_DIFF"',
            'data-sig="OTHER"',
            "has-sig-filter",
            "is-sig-match",
            ".cavity-hit.is-selected",
            ".wire-hit.is-selected",
        ):
            self.assertIn(token, viewer_html)

        sop_html = render_rework_sop_html(ws, order, res, proof)
        _assert_valid_offline_html(self, sop_html)
        for token in (
            "harness_sop_draft_v2:",
            "TEMPLATE.binding_sha256",
            "window.localStorage",
            'id="btn-reset-draft"',
            'id="rc-paste-csv"',
            'id="btn-apply-csv-res"',
            "@page",
            "size: A4",
            "✓ PASS",
            "✕ FAIL",
            "border: 2px dashed",
        ):
            self.assertIn(token, sop_html)

        tpl_dir = Path("harness/reporting/templates")
        for tpl in sorted(tpl_dir.iterdir()):
            if tpl.is_file():
                text = tpl.read_text(encoding="utf-8")
                cleaned = text.replace("http://www.w3.org/2000/svg", "")
                self.assertFalse(
                    re.search(r"https?://|//cdn|<link\b|<script\s+src", cleaned, re.IGNORECASE),
                    f"External URL or tag found in {tpl}",
                )


if __name__ == "__main__":
    unittest.main()
