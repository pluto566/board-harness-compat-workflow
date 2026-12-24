"""UI polish tests for rework_sop.html and wiring_viewer.html."""

from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET

from cases.benchmarks.verified_eda import load_eda_case
from harness.recheck import recheck_v2
from harness.reporting import render_rework_sop_html, render_wiring_viewer_html
from harness.solver import solve_v2
from tests._html_checks import _assert_valid_offline_html


def _render_case(case_path: str):
    ws, order, _ = load_eda_case(case_path)
    res = solve_v2(ws, order)
    proof = recheck_v2(ws, order, res.primary_solution.candidate, res) if res.primary_solution else None
    return ws, order, res, proof


def _extract_details_block(html_text: str) -> str:
    m = re.search(r'<details id="rc-preview-details"[^>]*>(.*?)</details>', html_text, re.DOTALL)
    assert m is not None, "Missing #rc-preview-details block"
    return m.group(1)


class UiPolishTests(unittest.TestCase):
    """Verify SOP dual-view SVG width, verdict-aware import command, and viewer selection."""

    def test_case02_repin_sop_mini_svg_360_and_candidate_import_cmd(self) -> None:
        ws, order, res, proof = _render_case("cases/case02_repin.json")
        self.assertEqual(res.verdict, "REPIN")

        sop_html = render_rework_sop_html(ws, order, res, proof)
        _assert_valid_offline_html(self, sop_html)

        svg_chunks = re.findall(r'<svg[^>]*class="mini-view-svg"[^>]*>.*?</svg>', sop_html, re.DOTALL)
        self.assertGreaterEqual(len(svg_chunks), 2)
        for svg_text in svg_chunks:
            root = ET.fromstring(svg_text)
            vb = root.attrib.get("viewBox", "")
            self.assertRegex(vb, r"^0 0 360 \d+$", f"Unexpected mini SVG viewBox: {vb!r}")

        self.assertIn("← 读针方向 (右→左，1 脚在右侧)", sop_html)
        self.assertIn("→ 线侧镜像读针方向 (左→右，1 脚在左侧)", sop_html)
        self.assertNotIn("← 线侧镜像读针方向 (右→左，1 脚在右侧)", sop_html)
        details_html = _extract_details_block(sop_html)
        self.assertIn(
            "python -B -m harness workspace import-continuity &lt;导出的json路径&gt; --candidate candidate.json",
            details_html,
        )
        self.assertIn(".mini-view-svg", sop_html)
        self.assertIn("@media print", sop_html)

    def test_case01_reuse_and_case03_unsat_sop_omit_candidate_flag(self) -> None:
        for case_path, expected_verdict in (
            ("cases/case01_reuse.json", "PASS"),
            ("cases/case03_unsat.json", "UNSAT"),
        ):
            with self.subTest(case=case_path):
                ws, order, res, proof = _render_case(case_path)
                self.assertEqual(res.verdict, expected_verdict)
                sop_html = render_rework_sop_html(ws, order, res, proof)
                _assert_valid_offline_html(self, sop_html)

                details_html = _extract_details_block(sop_html)
                self.assertIn(
                    "python -B -m harness workspace import-continuity &lt;导出的json路径&gt;",
                    details_html,
                )
                self.assertNotIn("--candidate candidate.json", details_html)
                self.assertIn('viewBox="0 0 360 ', sop_html)

    def test_wiring_viewer_offline_structure_and_is_selected_logic(self) -> None:
        for case_path in ("cases/case02_repin.json", "cases/case01_reuse.json"):
            with self.subTest(case=case_path):
                ws, order, res, proof = _render_case(case_path)
                viewer_html = render_wiring_viewer_html(ws, order, res, proof)
                _assert_valid_offline_html(self, viewer_html)

                # CSS highlight rules for selected cavities and wires
                self.assertIn(".cavity-hit.is-selected", viewer_html)
                self.assertIn(".wire-hit.is-selected", viewer_html)
                self.assertIn('path:not([stroke="transparent"])', viewer_html)

                # Inline JS selection & Escape deselection logic (and no </script> breakout)
                self.assertIn("#svg-host .is-selected", viewer_html)
                self.assertIn('classList.remove("is-selected")', viewer_html)
                self.assertIn('classList.add("is-selected")', viewer_html)
                self.assertIn("#svg-host .cavity-hit", viewer_html)
                self.assertIn("#svg-host .wire-hit", viewer_html)
                self.assertIn('"Escape"', viewer_html)

                # Inline JS dynamically builds SVG hit targets on startup (no server-side SVG injection)
                self.assertNotIn("<!--__INITIAL_SVG__-->", viewer_html)
                host_match = re.search(r'<div id="svg-host">(.*?)</div>', viewer_html, re.DOTALL)
                self.assertIsNotNone(host_match)
                self.assertIn("<noscript>", host_match.group(1))
                self.assertNotIn("<svg", host_match.group(1))
                self.assertIn('class="cavity-hit', viewer_html)
                self.assertIn('const cls = "wire-hit "', viewer_html)
                self.assertIn('const pCls = "wire-hit wire-pill"', viewer_html)
                self.assertRegex(
                    viewer_html,
                    r"if\s*\(\s*initSol\s*&&\s*\(initSol\.after_topology\s*\|\|\s*initSol\.before_topology\)\s*\)\s*\{\s*buildSvg\(\);\s*\}\s*else\s*\{\s*renderOverviewDrawer\(\);\s*\}",
                )


if __name__ == "__main__":
    unittest.main()
