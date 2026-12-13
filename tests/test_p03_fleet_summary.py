"""Phase 3 P0-3 regressions: multi-target fleet/stock summary consistency & order invariance."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cases.benchmarks import load_scenario
from cases.benchmarks.verified_eda import load_eda_workspace
from cases.benchmarks.y_branch_dual import y_branch_dual_daughter
from harness.cli.cmd_matrix import scoped_fleet_cover
from harness.cli.common import solve_and_recheck
from harness.contracts import (
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.mcp_tools import dispatch_tool
from harness.reporting.matrix_report import render_compat_matrix_csv, render_compat_matrix_md
from harness.reporting.stock_report import build_stock_ranking
from harness.solver import solve_fleet_cover
from tests.test_u2_diff_epro2 import _run_cli_inproc


def _aligned_y_scenario(*, host_ma: int = 2000, wire_ma: int = 3000, gnd_ma: int = 3000):
    """Build a valid aligned Y-branch workspace+order (both B1 & B2 pass directly unless overloaded)."""
    ws, order = y_branch_dual_daughter()
    h = ws.get_harness("H_Y_DUAL_01")
    fixed_conds = []
    for c in h.conductors:
        if c.conductor_id == "W_U2_TX":
            c = replace(c, terminals=(TerminalRef("A", "5", "J1"), TerminalRef("B2", "3", "J1")))
        elif c.conductor_id == "W_U2_RX":
            c = replace(c, terminals=(TerminalRef("A", "6", "J1"), TerminalRef("B2", "4", "J1")))
        elif c.conductor_id == "W_PWR":
            c = replace(c, rated_current_ma=wire_ma)
        elif c.conductor_id == "W_GND":
            c = replace(c, rated_current_ma=gnd_ma)
        fixed_conds.append(c)
    h_aligned = replace(h, conductors=tuple(fixed_conds))

    boards = []
    for b in ws.boards:
        if b.board_id == "gateway_main":
            conn = b.connectors[0]
            new_pins = tuple(
                replace(p, electrical=replace(p.electrical, current_ma=host_ma))
                if p.net_name in ("V5_BUS", "GND")
                else p
                for p in conn.pins
            )
            b = replace(b, connectors=(replace(conn, pins=new_pins),))
        boards.append(b)
    return replace(ws, boards=tuple(boards), inventory=(h_aligned,)), replace(order, movable_ends=frozenset())


def _dup_signal_y_scenario():
    """Both daughters use UART1 on J1; B1 passes (UART1), B2 fails (UART2 mismatch)."""
    ws, order = _aligned_y_scenario()
    d1 = ws.get_board("sensor_node_a")
    d2 = ws.get_board("actuator_node_b")
    d2_uart1_pins = tuple(replace(p, board_id="actuator_node_b") for p in d1.connectors[0].pins)
    d2_new = replace(d2, connectors=(replace(d2.connectors[0], pins=d2_uart1_pins),))
    boards = tuple(d2_new if b.board_id == "actuator_node_b" else b for b in ws.boards)
    return replace(ws, boards=boards), order


def _same_board_diff_conn_scenario(*, include_swap_stock: bool = False):
    """Single target board `sensor_node_a` with J1 (PASS with H_STRAIGHT) and J2 (TX/RX swapped -> FAIL)."""
    ws, _ = _aligned_y_scenario()
    host = ws.get_board("gateway_main")
    host_c = replace(host.connectors[0], part_number="B4B-XH-A", pins=host.connectors[0].pins[:4])
    host = replace(host, connectors=(host_c,))

    sub = ws.get_board("sensor_node_a")
    j1 = sub.connectors[0]
    j2_pins = []
    for p in j1.pins:
        cav = "4" if p.cavity_id == "3" else ("3" if p.cavity_id == "4" else p.cavity_id)
        j2_pins.append(replace(p, connector_ref="J2", cavity_id=cav))
    j2 = replace(j1, connector_ref="J2", pins=tuple(j2_pins))
    sub = replace(sub, connectors=(j1, j2))

    ends = (
        HarnessEndV2("A", "XHP-4", "XH-4", "gateway_main", "J1", 4),
        HarnessEndV2("B", "XHP-4", "XH-4", "sensor_node_a", "J1", 4),
    )

    def _mk(hid: str, mapping: tuple[tuple[str, str], ...], cents: int) -> HarnessTopologyV2:
        conds = tuple(
            ConductorV2(f"W{i}", (TerminalRef("A", a, "J1"), TerminalRef("B", b, "J1")), awg=22, rated_current_ma=3000)
            for i, (a, b) in enumerate(mapping, 1)
        )
        return HarnessTopologyV2(hid, ends, conds, f"synth:{hid}", "unmeasured", stock_qty=10, unit_cost_cents=cents)

    h_straight = _mk("H_STRAIGHT", (("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")), 300)
    h_swap = _mk("H_SWAP", (("1", "1"), ("2", "2"), ("3", "4"), ("4", "3")), 350)
    inv = (h_straight, h_swap) if include_swap_stock else (h_straight,)
    ws_new = replace(ws, boards=(host, sub), inventory=inv)
    order = WorkOrderV2(
        order_id="P03-DIFF-CONN",
        host_board_id="gateway_main",
        host_connector_ref="J1",
        host_end_id="A",
        targets=(
            TargetSpec("sensor_node_a", "J1", "B", "required", "default", "gateway_main", "J1"),
            TargetSpec("sensor_node_a", "J2", "B", "required", "default", "gateway_main", "J1"),
        ),
        inventory_mode="specific",
        candidate_harnesses=("H_STRAIGHT", "H_SWAP") if include_swap_stock else ("H_STRAIGHT",),
        movable_ends=frozenset(),
        protected_signals=frozenset({"PWR", "GND"}),
    )
    return ws_new, order


def _write_table_workspace(root: Path, ws, order_12: WorkOrderV2) -> tuple[Path, Path, Path]:
    """Serialize a WorkspaceEvidenceV2 + order_12/order_21 (swapped targets) to disk for CLI+MCP tests."""
    root.mkdir(parents=True, exist_ok=True)
    board_entries = []
    for b in ws.boards:
        pins = []
        for c in b.connectors:
            for p in c.pins:
                e = p.electrical
                pins.append({
                    "board": b.board_id, "connector": c.connector_ref, "cavity": p.cavity_id,
                    "net": p.net_name, "part_number": c.part_number,
                    "bus_group": e.bus_group, "protocol": e.protocol, "role": e.role,
                    "voltage_nom_mv": e.voltage_nom_mv, "voltage_min_mv": e.voltage_min_mv,
                    "voltage_max_mv": e.voltage_max_mv, "max_tolerant_mv": e.max_tolerant_mv,
                    "current_ma": e.current_ma, "isolation_domain": e.isolation_domain,
                    "pull_type": e.pull_type, "signal_name": e.signal_name, "direction": e.direction,
                })
        bf = f"{b.board_id}.json"
        (root / bf).write_text(json.dumps({"pins": pins}, ensure_ascii=False), encoding="utf-8")
        board_entries.append({
            "board_id": b.board_id, "revision": b.revision, "role": b.role,
            "family": b.family, "adapter": "table-only", "source": bf,
        })
    h_files = []
    for h in ws.inventory:
        hf = f"{h.harness_id}.json"
        (root / hf).write_text(json.dumps(h.to_dict(), ensure_ascii=False), encoding="utf-8")
        h_files.append(hf)
    ws_path = root / "workspace.json"
    ws_path.write_text(
        json.dumps({
            "schema": "harness-workspace/2", "workspace_id": "p03-test-ws",
            "boards": board_entries, "harnesses": h_files,
            "protected_signals": sorted(ws.protected_signals),
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    o12_path = root / "order_12.json"
    o21_path = root / "order_21.json"
    o21 = replace(order_12, targets=tuple(reversed(order_12.targets)))
    o12_path.write_text(json.dumps(order_12.to_dict(), ensure_ascii=False), encoding="utf-8")
    o21_path.write_text(json.dumps(o21.to_dict(), ensure_ascii=False), encoding="utf-8")
    return ws_path, o12_path, o21_path


class P03FleetSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _assert_cli_mcp_order_invariant(
        self, ws, order: WorkOrderV2, *, expected_verdict: str, expected_fleet_feasible: bool,
        expected_fleet_rc: int, expected_skus: list[str],
    ) -> tuple[dict, dict]:
        ws_p, o12_p, o21_p = _write_table_workspace(self.root, ws, order)
        outputs = []
        for op in (o12_p, o21_p):
            base_cli = ["--workspace", str(ws_p), "--case", str(op), "--json"]
            base_mcp = {"workspace": str(ws_p), "case_path": str(op)}

            rc_r, out_r, _ = _run_cli_inproc(["review", *base_cli])
            rc_m, out_m, _ = _run_cli_inproc(["matrix", *base_cli])
            rc_f, out_f, _ = _run_cli_inproc(["fleet", *base_cli])
            jr, jm, jf = json.loads(out_r), json.loads(out_m), json.loads(out_f)

            mr, er = dispatch_tool("review_harness", base_mcp)
            mm, em = dispatch_tool("compat_matrix", {**base_mcp, "repin": False})
            mf, ef = dispatch_tool("fleet_cover", base_mcp)
            self.assertFalse(er or em or ef, (mr, mm, mf))

            for v in (jr["verdict"], jm["verdict"], jf["verdict"], mr["verdict"], mm["verdict"], mf["verdict"]):
                self.assertEqual(v, expected_verdict)
            self.assertEqual(rc_f, expected_fleet_rc)
            self.assertEqual(jf["fleet_cover"]["feasible"], expected_fleet_feasible)
            self.assertEqual(mf["fleet_cover"]["feasible"], expected_fleet_feasible)
            self.assertEqual(mf["feasible"], expected_fleet_feasible)
            self.assertEqual(jf["fleet_cover"]["selected_harnesses"], expected_skus)
            self.assertEqual(mf["fleet_cover"]["selected_harnesses"], expected_skus)
            self.assertEqual(jm["cell_count"], mm["cell_count"])
            self.assertEqual(jm["compatible_cell_count"], mm["compatible_cell_count"])
            outputs.append({"review": jr, "matrix": jm, "fleet": jf, "mcp_matrix": mm, "mcp_fleet": mf})

        # Order 12 and Order 21 must produce identical fleet cover, matrix payloads, and stock/fleet sections
        self.assertEqual(outputs[0]["fleet"]["fleet_cover"], outputs[1]["fleet"]["fleet_cover"])
        self.assertEqual(outputs[0]["matrix"]["cells"], outputs[1]["matrix"]["cells"])
        self.assertEqual(outputs[0]["mcp_matrix"]["summary_markdown"], outputs[1]["mcp_matrix"]["summary_markdown"])
        for marker in ("## 1. 库存线束推荐排行表", "最小线束族覆盖方案（Fleet Set Cover）"):
            s0 = outputs[0]["mcp_fleet"]["summary_markdown"].split(marker, 1)[1].split("## 2. 无解根因", 1)[0]
            s1 = outputs[1]["mcp_fleet"]["summary_markdown"].split(marker, 1)[1].split("## 2. 无解根因", 1)[0]
            self.assertEqual(s0, s1)
        return outputs[0], outputs[1]

    def test_valid_dual_branch_y_covers_all_targets_and_is_order_invariant(self) -> None:
        ws, order = _aligned_y_scenario()
        o12, _ = self._assert_cli_mcp_order_invariant(
            ws, order, expected_verdict="PASS", expected_fleet_feasible=True,
            expected_fleet_rc=0, expected_skus=["H_Y_DUAL_01"],
        )
        fc = o12["fleet"]["fleet_cover"]
        self.assertEqual(len(fc["covered_pairs"]), 2)
        self.assertEqual(fc["uncovered_pairs"], [])
        self.assertEqual(len(fc["covered_slots"]), 2)

    def test_duplicate_signals_explicit_y_order_invariant_and_infeasible(self) -> None:
        ws, order = _dup_signal_y_scenario()
        o12, _ = self._assert_cli_mcp_order_invariant(
            ws, order, expected_verdict="UNSAT", expected_fleet_feasible=False,
            expected_fleet_rc=3, expected_skus=[],
        )
        self.assertEqual(len(o12["fleet"]["fleet_cover"]["uncovered_slots"]), 2)

    def test_same_board_different_ends_not_merged_and_order_invariant(self) -> None:
        ws, base_order = _aligned_y_scenario()
        order = replace(
            base_order,
            targets=(
                TargetSpec("sensor_node_a", "J1", "B1", "required", "default", "gateway_main", "J1"),
                TargetSpec("sensor_node_a", "J1", "B2", "required", "default", "gateway_main", "J1"),
            ),
        )
        o12, _ = self._assert_cli_mcp_order_invariant(
            ws, order, expected_verdict="UNSAT", expected_fleet_feasible=False,
            expected_fleet_rc=3, expected_skus=[],
        )
        # Pivot table must keep both B1 and B2 distinct (no overwrite)
        md = o12["mcp_matrix"]["summary_markdown"]
        self.assertIn("sensor_node_a.J1[B1]", md)
        self.assertIn("sensor_node_a.J1[B2]", md)
        self.assertEqual(len(o12["fleet"]["fleet_cover"]["uncovered_slots"]), 2)

    def test_same_board_different_connectors_not_merged_negative_and_positive(self) -> None:
        # Negative control: only H_STRAIGHT -> J1 passes, J2 fails -> infeasible in both orders
        ws_neg, ord_neg = _same_board_diff_conn_scenario(include_swap_stock=False)
        o12, _ = self._assert_cli_mcp_order_invariant(
            ws_neg, ord_neg, expected_verdict="UNSAT", expected_fleet_feasible=False,
            expected_fleet_rc=3, expected_skus=[],
        )
        fc = o12["fleet"]["fleet_cover"]
        self.assertEqual(len(fc["covered_slots"]), 1)
        self.assertEqual(len(fc["uncovered_slots"]), 1)
        self.assertIn("sensor_node_a.J1[B]", o12["mcp_matrix"]["summary_markdown"])
        self.assertIn("sensor_node_a.J2[B]", o12["mcp_matrix"]["summary_markdown"])

        # Positive control: both H_STRAIGHT and H_SWAP allowed -> 2 SKUs cover J1 and J2 separately
        ws_pos, ord_pos = _same_board_diff_conn_scenario(include_swap_stock=True)
        c12, _, _ = scoped_fleet_cover(ws_pos, ord_pos, raw_pairs=None, harnesses=None, avoid_s0_mismating=False)
        c21, _, _ = scoped_fleet_cover(
            ws_pos, replace(ord_pos, targets=tuple(reversed(ord_pos.targets))),
            raw_pairs=None, harnesses=None, avoid_s0_mismating=False,
        )
        self.assertEqual(c12, c21)
        self.assertTrue(c12.feasible)
        self.assertEqual(c12.total_sku_count, 2)
        self.assertEqual(set(c12.selected_harnesses), {"H_STRAIGHT", "H_SWAP"})
        self.assertEqual(len(c12.slot_assignments), 2)

    def test_joint_y_overload_rejected_in_fleet_and_stock_ranking(self) -> None:
        # 1699 mA fails joint load (800+900=1700 mA); 1700 mA passes
        for kwargs in ({"host_ma": 1699}, {"wire_ma": 1699}, {"gnd_ma": 1699}):
            with self.subTest(overload=kwargs):
                ws, order = _aligned_y_scenario(**kwargs)
                res, proof = solve_and_recheck(ws, order)
                self.assertTrue(proof.passed)
                self.assertEqual(res.verdict, "UNSAT")
                cover, _, _ = scoped_fleet_cover(ws, order, raw_pairs=None, harnesses=None, avoid_s0_mismating=False)
                self.assertFalse(cover.feasible)
                self.assertEqual(cover.selected_harnesses, ())
                ranking = build_stock_ranking(ws, order, res, proof)
                self.assertEqual(ranking[0]["verdict"], "NOT_SELECTED")
                self.assertFalse(ranking[0]["feasible"])

        ws_ok, ord_ok = _aligned_y_scenario(host_ma=1700, wire_ma=1700, gnd_ma=1700)
        res_ok, proof_ok = solve_and_recheck(ws_ok, ord_ok)
        self.assertTrue(proof_ok.passed)
        self.assertEqual(res_ok.verdict, "PASS")
        cover_ok, _, _ = scoped_fleet_cover(ws_ok, ord_ok, raw_pairs=None, harnesses=None, avoid_s0_mismating=False)
        self.assertTrue(cover_ok.feasible)
        self.assertEqual(cover_ok.selected_harnesses, ("H_Y_DUAL_01",))

    def test_two_broken_y_harnesses_cannot_combine_on_one_host_connector(self) -> None:
        # H_Y_B1_ONLY passes B1 & fails B2; H_Y_B2_ONLY passes B2 & fails B1 -> neither satisfies joint Y assembly!
        ws, order = _aligned_y_scenario()
        h_good = ws.get_harness("H_Y_DUAL_01")
        h_b1_only = replace(
            h_good, harness_id="H_Y_B1_ONLY",
            conductors=tuple(
                replace(c, terminals=(TerminalRef("A", "5", "J1"), TerminalRef("B2", "4", "J1")))
                if c.conductor_id == "W_U2_TX"
                else (replace(c, terminals=(TerminalRef("A", "6", "J1"), TerminalRef("B2", "3", "J1")))
                      if c.conductor_id == "W_U2_RX" else c)
                for c in h_good.conductors
            ),
        )
        h_b2_only = replace(
            h_good, harness_id="H_Y_B2_ONLY",
            conductors=tuple(
                replace(c, terminals=(TerminalRef("A", "3", "J1"), TerminalRef("B1", "4", "J1")))
                if c.conductor_id == "W_U1_TX"
                else (replace(c, terminals=(TerminalRef("A", "4", "J1"), TerminalRef("B1", "3", "J1")))
                      if c.conductor_id == "W_U1_RX" else c)
                for c in h_good.conductors
            ),
        )
        ws_broken = replace(ws, inventory=(h_b1_only, h_b2_only))
        ord_both = replace(order, candidate_harnesses=("H_Y_B1_ONLY", "H_Y_B2_ONLY"), inventory_mode="auto_select")
        res, proof = solve_and_recheck(ws_broken, ord_both)
        self.assertTrue(proof.passed)
        self.assertEqual(res.verdict, "UNSAT")
        cover, _, _ = scoped_fleet_cover(ws_broken, ord_both, raw_pairs=None, harnesses=None, avoid_s0_mismating=False)
        self.assertFalse(cover.feasible)
        self.assertEqual(cover.selected_harnesses, ())

    def test_designated_stock_failure_not_masked_by_optional_or_other_stock(self) -> None:
        # M1 workspace: H01 designated, subB1 required (FAIL), subB0 optional (PASS), H02 exists in stock
        for targets in (
            [{"board_id": "subB0", "requirement": "optional"}, {"board_id": "subB1", "requirement": "required"}],
            [{"board_id": "subB1", "requirement": "required"}, {"board_id": "subB0", "requirement": "optional"}],
        ):
            case_p = self.root / f"opt_{targets[0]['board_id']}.json"
            case_p.write_text(json.dumps({
                "candidate_harnesses": ["H01"], "movable_ends": [], "targets": targets,
            }), encoding="utf-8")
            rc_r, out_r, _ = _run_cli_inproc(["review", "--case", str(case_p), "--json"])
            rc_f, out_f, _ = _run_cli_inproc(["fleet", "--case", str(case_p), "--json"])
            mf, ef = dispatch_tool("fleet_cover", {"case_path": str(case_p)})
            self.assertFalse(ef, mf)
            self.assertEqual(rc_r, 3)
            self.assertEqual(rc_f, 3)
            self.assertEqual(json.loads(out_r)["verdict"], "UNSAT")
            self.assertEqual(json.loads(out_f)["verdict"], "UNSAT")
            self.assertFalse(json.loads(out_f)["fleet_cover"]["feasible"])
            self.assertFalse(mf["feasible"])
            self.assertNotIn("H02", mf["fleet_cover"]["selected_harnesses"])

            # Attempting to drop mandatory subB1 via --pairs or substitute H02 via --harnesses must fail
            bad_p, err_p = dispatch_tool("fleet_cover", {"case_path": str(case_p), "pairs": ["mainA:subB0"]})
            bad_h, err_h = dispatch_tool("fleet_cover", {"case_path": str(case_p), "harnesses": ["H02"]})
            self.assertTrue(err_p and "必选" in bad_p["error"])
            self.assertTrue(err_h and "库存" in bad_h["error"])

    def test_fleet_set_cover_order_invariant_and_cli_mcp_matrix_consistency(self) -> None:
        ws_fl, ord_fl = load_scenario("fleet_set_cover_matrix")
        c1, _, _ = scoped_fleet_cover(ws_fl, ord_fl, raw_pairs=None, harnesses=None, avoid_s0_mismating=False)
        c2, _, _ = scoped_fleet_cover(
            ws_fl, replace(ord_fl, targets=tuple(reversed(ord_fl.targets))),
            raw_pairs=None, harnesses=None, avoid_s0_mismating=False,
        )
        self.assertEqual(c1, c2)
        self.assertTrue(c1.feasible)
        self.assertEqual(c1.total_sku_count, 4)

        # No-order matrix --repin must match between CLI and MCP
        rc, out, _ = _run_cli_inproc(["matrix", "--repin", "--json"])
        self.assertEqual(rc, 0)
        cli_cells = json.loads(out)["cells"]
        mcp_res, mcp_err = dispatch_tool("compat_matrix", {"repin": True})
        self.assertFalse(mcp_err)
        self.assertEqual(cli_cells, mcp_res["cells"])

        # Wrong connector yields 0 cells in JSON, Markdown, and CSV (no phantom synthesized rows)
        rc_w, out_w, _ = _run_cli_inproc(["matrix", "--case", "cases/case01_reuse.json", "--target-conn", "J99", "--json"])
        self.assertEqual(rc_w, 0)
        self.assertEqual(json.loads(out_w)["cell_count"], 0)
        mcp_w, err_w = dispatch_tool("compat_matrix", {"case_path": "cases/case01_reuse.json", "target_conn": "J99"})
        self.assertFalse(err_w)
        self.assertEqual(mcp_w["cell_count"], 0)
        self.assertIn("当前无矩阵评估条目", mcp_w["summary_markdown"])

        # Multi-connector override must be rejected regardless of target order
        ws_dc, ord_dc = _same_board_diff_conn_scenario()
        ws_p, o12_p, o21_p = _write_table_workspace(self.root / "ov", ws_dc, ord_dc)
        for op in (o12_p, o21_p):
            for tool in ("compat_matrix", "fleet_cover"):
                reply, err = dispatch_tool(tool, {"workspace": str(ws_p), "case_path": str(op), "target_conn": "J1"})
                self.assertTrue(err, (tool, op, reply))

    def test_empty_matrix_render_respects_allow_synthesize_false(self) -> None:
        ws = load_eda_workspace()
        _, order = load_scenario("fleet_set_cover_matrix")
        res, _ = solve_and_recheck(ws, WorkOrderV2(
            order_id="e1", host_board_id="mainA", host_connector_ref="J1", host_end_id="A",
            targets=(TargetSpec("subB0", "J1", "B", "required", "default", "mainA", "J1"),),
            candidate_harnesses=("H01",), movable_ends=frozenset(),
        ))
        md = render_compat_matrix_md(ws, order, res, None, (), allow_synthesize=False)
        csv_txt = render_compat_matrix_csv(ws, order, res, None, (), allow_synthesize=False)
        self.assertIn("共 `0` 组", md)
        self.assertEqual(len(csv_txt.strip().splitlines()), 1)

    def test_direct_solve_fleet_cover_slot_order_invariance(self) -> None:
        ws, order = _aligned_y_scenario()
        s1 = ("gateway_main", "J1", "sensor_node_a", "J1", "A", "B1")
        s2 = ("gateway_main", "J1", "actuator_node_b", "J1", "A", "B2")
        c12 = solve_fleet_cover(ws, [], target_slots=[s1, s2], mandatory_slots=[s1, s2])
        c21 = solve_fleet_cover(ws, [], target_slots=[s2, s1], mandatory_slots=[s2, s1])
        self.assertEqual(c12, c21)
        self.assertTrue(c12.feasible)
        self.assertEqual(c12.selected_harnesses, ("H_Y_DUAL_01",))


if __name__ == "__main__":
    unittest.main()
