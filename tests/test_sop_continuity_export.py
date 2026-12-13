"""Tests for offline continuity receipt editing and JSON export in rework_sop.html."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from cases.benchmarks import load_scenario
from harness.cli.common import EXIT_OK, EXIT_UNSAT
from harness.contracts import (
    ConductorV2,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    SolveResultV2,
    SolveSolutionV2,
    CandidateWiringV2,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
    ACTION_TIER_REUSE,
)
from harness.evidence import import_continuity_receipt, workspace_continuity_status
from harness.io_utils import atomic_write_json, strict_json_object
from cases.benchmarks.verified_eda import load_eda_case
from harness.recheck import recheck_v2
from harness.reporting import build_continuity_receipt_template, render_rework_sop_html
from harness.solver import solve_v2
from tests._html_checks import _assert_valid_offline_html

ROOT = Path(__file__).resolve().parents[1]


class _ScriptExtractor(HTMLParser):
    """Extract embedded script contents by id or inline script order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.template_chunks: list[str] = []
        self.inline_js_chunks: list[str] = []
        self._in_tpl = False
        self._in_js = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if attr_map.get("id") == "continuity-receipt-template":
            self._in_tpl = True
        elif not attr_map.get("type"):
            self._in_js = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self._in_tpl = False
            self._in_js = False

    def handle_data(self, data: str) -> None:
        if self._in_tpl:
            self.template_chunks.append(data)
        elif self._in_js:
            self.inline_js_chunks.append(data)


def _extract_sop_scripts(html_text: str) -> tuple[str, str]:
    ext = _ScriptExtractor()
    ext.feed(html_text)
    ext.close()
    return "".join(ext.template_chunks), "".join(ext.inline_js_chunks)


def _build_power_ysplice_branch_fixture() -> tuple[WorkspaceEvidenceV2, WorkOrderV2, SolveResultV2]:
    """Build a 3-terminal power_ysplice_branch fixture (1 host -> 2 branch daughters)."""
    ws_y, ord_y = load_scenario("y_branch_dual_daughter")
    base_h = ws_y.get_harness("H_Y_DUAL_01")
    pwr_cond = ConductorV2(
        "W_PWR_YSPLICE",
        (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "1", "J1")),
        awg=20,
        rated_current_ma=4000,
        length_mm=320,
        wire_color="red",
        signal_hint="PWR_5V_YSPLICE",
    )
    gnd_cond = ConductorV2(
        "W_GND_YSPLICE",
        (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"), TerminalRef("B2", "2", "J1")),
        awg=20,
        rated_current_ma=4000,
        length_mm=320,
        wire_color="black",
        signal_hint="GND_YSPLICE",
    )
    other_conds = tuple(c for c in base_h.conductors if not c.is_branch)
    ysplice_h = HarnessTopologyV2(
        harness_id="power_ysplice_branch",
        ends=base_h.ends,
        conductors=(pwr_cond, gnd_cond, *other_conds),
        source="synthetic_benchmark/power_ysplice_branch",
    )
    ws = WorkspaceEvidenceV2(
        snapshot_id=ws_y.snapshot_id,
        source=ws_y.source,
        boards=ws_y.boards,
        connectors=ws_y.connectors,
        inventory=(ysplice_h,),
        protected_signals=ws_y.protected_signals,
        scope=ws_y.scope,
        evidence_tier=ws_y.evidence_tier,
        trust_verified=ws_y.trust_verified,
    )
    order = WorkOrderV2(
        order_id="ord-power-ysplice-branch",
        title="Y-Splice Power Branch Continuity Check",
        host_board_id=ord_y.host_board_id,
        host_connector_ref=ord_y.host_connector_ref,
        host_end_id=ord_y.host_end_id,
        targets=ord_y.targets,
        candidate_harnesses=("power_ysplice_branch",),
        movable_ends=ord_y.movable_ends,
        source="tests/test_sop_continuity_export.py",
    )
    sol = SolveSolutionV2(
        rank=1,
        harness_id="power_ysplice_branch",
        verdict="PASS",
        action_tier=ACTION_TIER_REUSE,
        total_cost=0,
        moved_terminals=0,
        cycle_complexity=0,
        candidate=CandidateWiringV2(ws.snapshot_id, "power_ysplice_branch", ysplice_h, (), order.order_id),
        moves=(),
        compatible_boards=("sensor_node_a", "actuator_node_b"),
    )
    res = SolveResultV2("PASS", ws.snapshot_id, order.order_id, solutions=(sol,))
    return ws, order, res


def _simulate_js_export(
    template: dict,
    *,
    operator: str = "eng-lin",
    instrument: str = "Fluke-87V",
    measured_at: str = "2026-12-06T14:00:00Z",
    max_resistance_mohm: int = 500,
    pair_overrides: dict[int, tuple[bool, int | None]] | None = None,
    extra_short_pairs: list[tuple[str, str, str, str, int | None]] | None = None,
    manual_short_faults: list[str] | None = None,
) -> dict:
    """Mirror `rework_sop.js` `buildReceipt()` deterministic JSON output structure."""
    overrides = pair_overrides or {}
    declared_pairs: list[dict] = []
    pair_by_key: dict[tuple[str, str, str, str, str], dict] = {}
    auto_open_faults: list[str] = []

    for idx, base in enumerate(template["pairs"]):
        passed, res_mohm = overrides.get(idx, (True, 95))
        pair_obj = {
            "end_a": base["end_a"],
            "cavity_a": base["cavity_a"],
            "end_b": base["end_b"],
            "cavity_b": base["cavity_b"],
            "passed": bool(passed),
            "resistance_mohm": res_mohm,
            "conductor_id": base["conductor_id"],
            "wire_color": base.get("wire_color", ""),
            "signal_hint": base.get("signal_hint", ""),
        }
        declared_pairs.append(pair_obj)
        pair_by_key[(pair_obj["conductor_id"], pair_obj["end_a"], pair_obj["cavity_a"], pair_obj["end_b"], pair_obj["cavity_b"])] = pair_obj
        pair_by_key[(pair_obj["conductor_id"], pair_obj["end_b"], pair_obj["cavity_b"], pair_obj["end_a"], pair_obj["cavity_a"])] = pair_obj

        label = f"{pair_obj['end_a']}.{pair_obj['cavity_a']}↔{pair_obj['end_b']}.{pair_obj['cavity_b']}"
        if not pair_obj["passed"]:
            auto_open_faults.append(f"{label}（实测断路）")
        elif res_mohm is not None and res_mohm > max_resistance_mohm:
            auto_open_faults.append(f"{label}（接触电阻 {res_mohm} mΩ > 阈值 {max_resistance_mohm} mΩ）")

    short_pairs_entries: list[dict] = []
    short_faults: list[str] = []
    for ea, ca, eb, cb, res_mohm in extra_short_pairs or ():
        short_pairs_entries.append(
            {
                "end_a": ea,
                "cavity_a": ca,
                "end_b": eb,
                "cavity_b": cb,
                "passed": True,
                "resistance_mohm": res_mohm,
                "conductor_id": "SHORT_FAULT",
                "wire_color": "",
                "signal_hint": "未声明短路实测",
            }
        )
        short_faults.append(f"{ea}.{ca}↔{eb}.{cb}（未声明短路导通）")
    short_faults.extend(manual_short_faults or ())

    synced_checks = []
    for chk in template["expected_checks"]:
        copy_chk = dict(chk)
        copy_chk["max_resistance_mohm"] = max_resistance_mohm
        matched = pair_by_key.get((chk["conductor_id"], chk["end_a"], chk["cavity_a"], chk["end_b"], chk["cavity_b"]))
        if matched is not None:
            copy_chk["measured_resistance_mohm"] = matched["resistance_mohm"]
            over = matched["resistance_mohm"] is not None and matched["resistance_mohm"] > max_resistance_mohm
            copy_chk["pass"] = bool(matched["passed"] and not over)
        else:
            copy_chk["measured_resistance_mohm"] = None
            copy_chk["pass"] = None
        synced_checks.append(copy_chk)

    all_passed = not auto_open_faults and not short_faults
    return {
        "schema": "continuity-receipt/1",
        "measurement_id": template["measurement_id"],
        "harness_id": template["harness_id"],
        "snapshot_id": template["snapshot_id"],
        "binding_sha256": template["binding_sha256"],
        "topology_sha256": template["topology_sha256"],
        "order_id": template["order_id"],
        "verdict": template["verdict"],
        "measured_at": measured_at,
        "operator": operator,
        "instrument": instrument,
        "max_resistance_mohm": max_resistance_mohm,
        "all_passed": all_passed,
        "open_faults": auto_open_faults,
        "short_faults": short_faults,
        "source": "sop_html_offline_receipt",
        "pairs": [*declared_pairs, *short_pairs_entries],
        "expected_checks": synced_checks,
        "instructions": template.get("instructions", ""),
    }


def _workspace_with_after_harness(ws: WorkspaceEvidenceV2, res: SolveResultV2) -> WorkspaceEvidenceV2:
    sol = res.primary_solution
    assert sol is not None
    after_h = sol.candidate.topology
    inv = tuple(after_h if h.harness_id == after_h.harness_id else h for h in ws.inventory)
    return WorkspaceEvidenceV2(
        snapshot_id=ws.snapshot_id,
        source=ws.source,
        boards=ws.boards,
        connectors=ws.connectors,
        inventory=inv,
        protected_signals=ws.protected_signals,
        scope=ws.scope,
        continuity_measurements=ws.continuity_measurements,
        evidence_tier=ws.evidence_tier,
        trust_verified=ws.trust_verified,
    )


class SopContinuityExportTests(unittest.TestCase):
    """Verify offline rework_sop.html continuity UI, escaping, and CLI/API round-trips."""

    def test_cases_and_ysplice_valid_offline_html5_and_full_pair_coverage(self) -> None:
        cases_to_check: list[tuple[str, WorkspaceEvidenceV2, WorkOrderV2, SolveResultV2, object | None]] = []
        for case_path in ("cases/case01_reuse.json", "cases/case02_repin.json", "cases/case03_unsat.json"):
            ws, order, _ = load_eda_case(case_path)
            res = solve_v2(ws, order)
            proof = recheck_v2(ws, order, res.primary_solution.candidate, res) if res.primary_solution else None
            cases_to_check.append((case_path, ws, order, res, proof))

        ws_ys, ord_ys, res_ys = _build_power_ysplice_branch_fixture()
        cases_to_check.append(("power_ysplice_branch", ws_ys, ord_ys, res_ys, None))

        for label, ws, order, res, proof in cases_to_check:
            with self.subTest(case=label):
                html_text = render_rework_sop_html(ws, order, res, proof)
                _assert_valid_offline_html(self, html_text)
                self.assertIn("@media print", html_text)
                self.assertIn(".no-print", html_text)
                self.assertIn('id="btn-export-receipt"', html_text)
                self.assertIn('id="btn-copy-receipt"', html_text)
                self.assertIn('id="btn-mark-all-pass"', html_text)

                tpl_raw, js_raw = _extract_sop_scripts(html_text)
                self.assertTrue(tpl_raw)
                self.assertTrue(js_raw)
                self.assertNotIn("</script", js_raw.lower())

                tpl_data = strict_json_object(tpl_raw, f"{label}#tpl")
                expected_tpl = build_continuity_receipt_template(ws, order, res)
                self.assertEqual(tpl_data, expected_tpl)

                row_idxs = [int(m) for m in re.findall(r"data-pair-idx='(\d+)'", html_text)]
                # Each pair row renders data-pair-idx on tr, input, div, and 2 radios => unique set covers 0..len(pairs)-1
                self.assertEqual(sorted(set(row_idxs)), list(range(len(expected_tpl["pairs"]))))

                if label == "power_ysplice_branch":
                    # 2 splice conductors * C(3,2)=3 pairs + 4 P2P conductors = 10 pairs (> 8 expected_checks)
                    self.assertEqual(len(expected_tpl["pairs"]), 10)
                    self.assertEqual(len(expected_tpl["expected_checks"]), 8)
                    self.assertEqual(html_text.count("Y分支"), 6)

    def test_embedded_template_escapes_script_breakout_and_line_separators(self) -> None:
        ws, order, _ = load_eda_case("cases/case01_reuse.json")
        evil = "</script><script>alert('xss')</script>\u2028\u2029"
        evil_order = WorkOrderV2(
            order_id=f"ord-{evil}",
            title=order.title,
            host_board_id=order.host_board_id,
            host_connector_ref=order.host_connector_ref,
            host_end_id=order.host_end_id,
            targets=order.targets,
            candidate_harnesses=order.candidate_harnesses,
            movable_ends=order.movable_ends,
        )
        res = solve_v2(ws, evil_order)
        html_text = render_rework_sop_html(ws, evil_order, res)
        _assert_valid_offline_html(self, html_text)

        m = re.search(r'<script type="application/json" id="continuity-receipt-template">(.*?)</script>', html_text, re.DOTALL)
        self.assertIsNotNone(m)
        raw_embedded = m.group(1)
        self.assertNotIn("</script>", raw_embedded)
        self.assertIn("<\\/script>", raw_embedded)
        self.assertNotIn("\u2028", raw_embedded)
        self.assertNotIn("\u2029", raw_embedded)

        parsed = json.loads(raw_embedded)
        self.assertEqual(parsed["order_id"], f"ord-{evil}")

    def test_export_roundtrip_api_and_cli_upgrades_to_measured_and_failed(self) -> None:
        # 1. case01_reuse: direct API + CLI round-trip to measured, then fail / over-res / short to failed
        ws1, ord1, _ = load_eda_case("cases/case01_reuse.json")
        res1 = solve_v2(ws1, ord1)
        html1 = render_rework_sop_html(ws1, ord1, res1)
        tpl1_raw, _ = _extract_sop_scripts(html1)
        tpl1 = strict_json_object(tpl1_raw, "case01-tpl")

        exported_ok = _simulate_js_export(tpl1, pair_overrides={0: (True, 80), 1: (True, 95), 2: (True, 110), 3: (True, 75)})
        self.assertTrue(exported_ok["all_passed"])
        self.assertTrue(all(c["pass"] is True for c in exported_ok["expected_checks"]))

        ws_measured = import_continuity_receipt(ws1, exported_ok)
        self.assertEqual(workspace_continuity_status(ws_measured, tpl1["harness_id"]), "measured")
        self.assertTrue(ws_measured.continuity_measurements[-1].all_passed)

        with tempfile.TemporaryDirectory() as tmp:
            ok_path = Path(tmp) / "receipt_ok.json"
            out_ws = Path(tmp) / "ws_measured.json"
            atomic_write_json(ok_path, exported_ok)
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "harness", "workspace", "import-continuity", str(ok_path), "--out", str(out_ws), "--json"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
            cli_data = strict_json_object(proc.stdout, "cli-measured")
            self.assertTrue(cli_data["imported"])
            self.assertTrue(cli_data["all_passed"])
            self.assertEqual(cli_data["continuity_status"], "measured")
            self.assertTrue(out_ws.is_file())

            # Fail / over-threshold / undeclared short -> failed
            for label, exp_bad in (
                ("open_fail", _simulate_js_export(tpl1, pair_overrides={1: (False, None)})),
                ("over_resistance", _simulate_js_export(tpl1, max_resistance_mohm=500, pair_overrides={2: (True, 650)})),
                ("undeclared_short", _simulate_js_export(tpl1, extra_short_pairs=[("A", "1", "B", "2", 12)])),
            ):
                with self.subTest(failure_mode=label):
                    self.assertFalse(exp_bad["all_passed"])
                    ws_bad = import_continuity_receipt(ws1, exp_bad)
                    self.assertEqual(workspace_continuity_status(ws_bad, tpl1["harness_id"]), "failed")
                    self.assertFalse(ws_bad.continuity_measurements[-1].all_passed)

                    bad_path = Path(tmp) / f"receipt_{label}.json"
                    atomic_write_json(bad_path, exp_bad)
                    proc_bad = subprocess.run(
                        [sys.executable, "-B", "-m", "harness", "workspace", "import-continuity", str(bad_path), "--json"],
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        check=False,
                    )
                    self.assertEqual(proc_bad.returncode, EXIT_UNSAT, proc_bad.stderr)
                    cli_bad = strict_json_object(proc_bad.stdout, f"cli-{label}")
                    self.assertFalse(cli_bad["all_passed"])
                    self.assertEqual(cli_bad["continuity_status"], "failed")

        # 2. case02_repin (post-repin candidate topology) & power_ysplice_branch round-trip to measured
        ws2, ord2, _ = load_eda_case("cases/case02_repin.json")
        res2 = solve_v2(ws2, ord2)
        html2 = render_rework_sop_html(ws2, ord2, res2)
        tpl2_raw, _ = _extract_sop_scripts(html2)
        tpl2 = strict_json_object(tpl2_raw, "case02-tpl")
        exp2 = _simulate_js_export(tpl2)
        ws2_after = _workspace_with_after_harness(ws2, res2)
        ws2_measured = import_continuity_receipt(ws2_after, exp2)
        self.assertEqual(workspace_continuity_status(ws2_measured, "H01"), "measured")

        ws_ys, ord_ys, res_ys = _build_power_ysplice_branch_fixture()
        html_ys = render_rework_sop_html(ws_ys, ord_ys, res_ys)
        tpl_ys_raw, _ = _extract_sop_scripts(html_ys)
        tpl_ys = strict_json_object(tpl_ys_raw, "ysplice-tpl")
        exp_ys = _simulate_js_export(tpl_ys)
        self.assertEqual(len(exp_ys["pairs"]), 10)
        ws_ys_measured = import_continuity_receipt(ws_ys, exp_ys)
        self.assertEqual(workspace_continuity_status(ws_ys_measured, "power_ysplice_branch"), "measured")


if __name__ == "__main__":
    unittest.main()
