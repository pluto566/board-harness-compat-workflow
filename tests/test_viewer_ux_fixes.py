"""Regression tests for UNSAT banner severity, mechanical uncertainty, hazard codes and end labels."""

from __future__ import annotations

import re
import unittest
from importlib import resources

from cases.benchmarks.verified_eda import load_eda_case
from harness.recheck import recheck_v2
from harness.reporting import render_wiring_viewer_html
from harness.solver import solve_v2


def _render_case(case_path: str) -> tuple[object, str]:
    ws, order, _ = load_eda_case(case_path)
    res = solve_v2(ws, order)
    proof = recheck_v2(ws, order, res.primary_solution.candidate, res) if res.primary_solution else None
    return res, render_wiring_viewer_html(ws, order, res, proof)


def _viewer_js() -> str:
    return resources.files("harness.reporting.templates").joinpath("wiring_viewer.js").read_text(encoding="utf-8")


def _render_banner_body(js: str) -> str:
    match = re.search(r"function renderBanner\(sol, rightEnds, singleTarget\) \{(.*?)\n  \}", js, re.DOTALL)
    assert match is not None, "renderBanner not found in wiring_viewer.js"
    return match.group(1)


class ViewerUxFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repin_res, cls.repin_html = _render_case("cases/case02_repin.json")
        cls.unsat_res, cls.unsat_html = _render_case("cases/case03_unsat.json")
        cls.js = _viewer_js()

    def test_unsat_banner_uses_before_hazards_and_never_falls_back_to_s1(self) -> None:
        self.assertEqual(self.unsat_res.verdict, "UNSAT")
        body = _render_banner_body(self.js)
        compact = re.sub(r"\s+", " ", body)
        self.assertNotIn('worst = "S1"', compact)
        self.assertIn('"|before"', compact)
        self.assertIn('"UNSAT"', compact)
        self.assertIn('worst === "UNSAT"', compact)
        self.assertIn("hazard-s0", compact)
        self.assertIn("DATA.unsat && state.mode !== \"before\"", compact)
        self.assertIn("UNSAT", self.unsat_html)

    def test_geometry_unverified_is_explicitly_marked_when_clear(self) -> None:
        body = _render_banner_body(self.js)
        compact = re.sub(r"\s+", " ", body)
        self.assertIn("geometry_verified === false", re.sub(r"\s+", " ", self.js))
        self.assertIn("仅电气通过", compact)
        self.assertIn("机械未验证", compact)
        self.assertIn("setMechBadge", compact)
        self.assertIn('worst === "SAFE"', compact)
        self.assertIn('id="mech-badge"', self.repin_html)
        self.assertIn(".badge[hidden]", self.repin_html)

    def test_banner_prefers_specific_finding_codes_over_hazard_class(self) -> None:
        body = _render_banner_body(self.js)
        compact = re.sub(r"\s+", " ", body)
        self.assertIn("new Set", self.js)
        self.assertIn("f.code", self.js)
        self.assertIn("findingCodes(haz)", compact)
        self.assertRegex(compact, r"codes\.length \? codes\.join[^:]*: haz\.hazard_class")
        self.assertNotIn("SIGNAL_CONTENTION", compact)

    def test_board_side_and_harness_side_parts_are_labeled_separately(self) -> None:
        self.assertIn("板端", self.js)
        self.assertIn("线束端", self.js)
        self.assertIn("bconn.part_number", self.js)
        self.assertIn("板端", self.repin_html)
        self.assertIn("线束端", self.repin_html)

    def test_recheck_header_is_scoped_to_after_candidate(self) -> None:
        self.assertEqual(self.repin_res.verdict, "REPIN")
        self.assertIn("改后复核 VERIFIED", self.repin_html)
        self.assertIn("改后 S0=", self.repin_html)
        self.assertNotIn("recheck: VERIFIED", self.repin_html)
        self.assertIn("改后复核 NOT_RUN", self.unsat_html)


if __name__ == "__main__":
    unittest.main()
