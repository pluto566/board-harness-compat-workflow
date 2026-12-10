"""Tests for board revision pinout diff, cross-revision hazard evaluation, and `diff-boards` CLI."""

from __future__ import annotations

import contextlib
import io
import unittest
from dataclasses import replace

from cases.benchmarks import load_scenario
from harness.cli import EXIT_OK, main as cli_main, solve_and_recheck
from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ElectricalAttr,
)
from harness.io_utils import strict_json_object
from cases.benchmarks.verified_eda import load_eda_workspace
from harness.solver import diff_board_revisions, finalize_board_diff_report


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue()


class BoardDiffWorkflowTests(unittest.TestCase):
    def test_m1_subb0_to_subb1_diff_and_repin(self) -> None:
        ws = load_eda_workspace()
        diff_base, order = diff_board_revisions(ws, "mainA", "subB0", "subB1", harness_id="H01")

        self.assertEqual(diff_base["host_connector_ref"], "J1")
        self.assertEqual(diff_base["target_connector_ref"], "J1")
        self.assertEqual(diff_base["host_end_id"], "A")
        self.assertEqual(diff_base["target_end_id"], "B")
        self.assertEqual(order.movable_ends, frozenset({"B"}))
        self.assertEqual(order.candidate_harnesses, ("H01",))

        ds = diff_base["diff_summary"]
        self.assertEqual(ds["total_cavities"], 4)
        self.assertEqual(ds["unchanged"], 2)
        self.assertEqual(ds["modified"], 2)
        self.assertEqual(ds["added"], 0)
        self.assertEqual(ds["removed"], 0)
        self.assertEqual(ds["changed_cavities"], ["2", "3"])

        by_cav = {d["cavity_id"]: d for d in diff_base["pin_diffs"]}
        self.assertEqual(by_cav["1"]["status"], "unchanged")
        self.assertEqual(by_cav["2"]["status"], "modified")
        self.assertIn("role", by_cav["2"]["changed_fields"])
        self.assertIn("net_name", by_cav["2"]["changed_fields"])
        self.assertTrue(diff_base["before_on_old_target"]["compatible"])
        self.assertFalse(diff_base["before_on_new_target"]["compatible"])

        solve_res, proof = solve_and_recheck(ws, order)
        self.assertEqual(solve_res.verdict, "REPIN")
        self.assertTrue(proof.passed)
        assert solve_res.primary_solution is not None
        self.assertEqual(solve_res.primary_solution.moved_terminals, 2)

        report = finalize_board_diff_report(ws, diff_base, order, solve_res, proof)
        self.assertEqual(report["verdict"], "REPIN")
        self.assertFalse(report["after_on_old_target_hazard"]["compatible"])
        self.assertIn("subB0", report["summary_markdown"])
        self.assertIn("subB1", report["summary_markdown"])

        # Auto-select without --harness picks H02 directly with PASS (0 moves).
        diff_auto, order_auto = diff_board_revisions(ws, "mainA", "subB0", "subB1")
        self.assertEqual(order_auto.inventory_mode, "auto_select")
        self.assertEqual(order_auto.candidate_harnesses, ())
        res_auto, proof_auto = solve_and_recheck(ws, order_auto)
        self.assertEqual(res_auto.verdict, "PASS")
        self.assertTrue(proof_auto.passed)
        assert res_auto.primary_solution is not None
        self.assertEqual(res_auto.primary_solution.harness_id, "H02")
        self.assertEqual(diff_auto["diff_summary"]["modified"], 2)

    def test_industrial_16pin_v1_to_v2_and_s0_cross_plug_detection(self) -> None:
        ws, _ = load_scenario("industrial_16pin_mixed")
        diff_base, order = diff_board_revisions(
            ws, "plc_host_r2", "io_module_v1", "io_module_v2", harness_id="H16_STD"
        )
        ds = diff_base["diff_summary"]
        self.assertEqual(ds["total_cavities"], 16)
        self.assertEqual(ds["unchanged"], 10)
        self.assertEqual(ds["modified"], 6)
        self.assertEqual(ds["changed_cavities"], ["9", "10", "12", "13", "14", "15"])
        self.assertTrue(diff_base["before_on_old_target"]["compatible"])
        self.assertFalse(diff_base["before_on_new_target"]["compatible"])

        solve_res, proof = solve_and_recheck(ws, order)
        self.assertEqual(solve_res.verdict, "REPIN")
        self.assertTrue(proof.passed)
        report = finalize_board_diff_report(ws, diff_base, order, solve_res, proof)
        self.assertFalse(report["after_on_old_target_hazard"]["compatible"])
        self.assertEqual(report["before_hazards"]["before_on_old_target"]["max_severity"], "SAFE")

        # Diffing legacy S0 revision -> v2 surfaces S0 burn hazard when repinned harness is plugged into legacy board.
        diff_leg, order_leg = diff_board_revisions(
            ws, "plc_host_r2", "io_module_legacy_s0", "io_module_v2", harness_id="H16_STD"
        )
        res_leg, proof_leg = solve_and_recheck(ws, order_leg)
        self.assertTrue(proof_leg.passed)
        rep_leg = finalize_board_diff_report(ws, diff_leg, order_leg, res_leg, proof_leg)
        self.assertEqual(rep_leg["after_on_old_target_hazard"]["max_severity"], "S0")
        self.assertIn("S0", rep_leg["summary_markdown"])

    def test_added_and_removed_cavities_diff_status(self) -> None:
        ws = load_eda_workspace()
        sub0 = ws.get_board("subB0")
        sub0_conn = sub0.get_connector("J1")
        # old_target drops cavity 4; new_target keeps 4 and adds cavity 5.
        old_conn = replace(sub0_conn, board_id="sub_old", pins=sub0_conn.pins[:3])
        extra_pin = BoardPinV2(
            board_id="sub_new",
            connector_ref="J1",
            cavity_id="5",
            pad_id="5",
            net_name="NC_5",
            electrical=ElectricalAttr("NC", "NC", "nc", signal_name="NC"),
        )
        new_conn = replace(sub0_conn, board_id="sub_new", pins=sub0_conn.pins + (extra_pin,))
        ws2 = replace(
            ws,
            boards=(
                ws.boards[0],
                BoardArtifactV2("a_old", "sub_old", "subB", "old", "daughter", "synth", "synthetic_benchmark", (old_conn,)),
                BoardArtifactV2("a_new", "sub_new", "subB", "new", "daughter", "synth", "synthetic_benchmark", (new_conn,)),
            ),
        )
        diff_base, _ = diff_board_revisions(ws2, "mainA", "sub_old", "sub_new", harness_id="H01")
        self.assertEqual(diff_base["diff_summary"]["added"], 2)
        by_cav = {d["cavity_id"]: d for d in diff_base["pin_diffs"]}
        self.assertEqual(by_cav["4"]["status"], "added")
        self.assertEqual(by_cav["5"]["status"], "added")
        self.assertIsNone(by_cav["5"]["old"])
        self.assertIsNotNone(by_cav["5"]["new"])

        diff_rev, _ = diff_board_revisions(ws2, "mainA", "sub_new", "sub_old", harness_id="H01")
        self.assertEqual(diff_rev["diff_summary"]["removed"], 2)
        by_cav_rev = {d["cavity_id"]: d for d in diff_rev["pin_diffs"]}
        self.assertEqual(by_cav_rev["5"]["status"], "removed")
        self.assertIsNone(by_cav_rev["5"]["new"])

    def test_cli_diff_boards_json_and_markdown(self) -> None:
        rc1, out1, err1 = _run_cli(
            [
                "diff-boards", "--host", "mainA", "--old-target", "subB0",
                "--new-target", "subB1", "--harness", "H01", "--json",
            ]
        )
        self.assertEqual(rc1, EXIT_OK, err1)
        d1 = strict_json_object(out1, "cli-diff-m1")
        self.assertEqual(d1["verdict"], "REPIN")
        self.assertTrue(d1["recheck_proof"]["passed"])
        self.assertEqual(d1["diff_summary"]["modified"], 2)
        self.assertFalse(d1["after_on_old_target_hazard"]["compatible"])

        rc2, out2, err2 = _run_cli(
            [
                "diff-boards", "--scenario", "industrial_16pin_mixed",
                "--old-target", "io_module_v1", "--new-target", "io_module_v2",
                "--harness", "H16_STD", "--l3-node-budget", "50000", "--json",
            ]
        )
        self.assertEqual(rc2, EXIT_OK, err2)
        d2 = strict_json_object(out2, "cli-diff-16pin")
        self.assertEqual(d2["verdict"], "REPIN")
        self.assertTrue(d2["recheck_proof"]["passed"])
        self.assertEqual(d2["diff_summary"]["changed_cavities"], ["9", "10", "12", "13", "14", "15"])

        rc3, out3, err3 = _run_cli(
            ["diff-boards", "--host", "mainA", "--old-target", "subB0", "--new-target", "subB1", "--harness", "H01"]
        )
        self.assertEqual(rc3, EXIT_OK, err3)
        self.assertIn("板卡改版差异与兼容审查报告", out3)

    def test_diff_boards_connector_ref_rename_explicit_auto_and_multi_conn(self) -> None:
        ws = load_eda_workspace()
        sub0 = ws.get_board("subB0")
        sub1 = ws.get_board("subB1")
        sub1_j1 = sub1.get_connector("J1")
        sub1_j2 = replace(
            sub1_j1,
            board_id="subB1_j2",
            connector_ref="J2",
            pins=tuple(replace(p, board_id="subB1_j2", connector_ref="J2") for p in sub1_j1.pins),
        )
        b_new_j2 = BoardArtifactV2(
            "a_sub1_j2", "subB1_j2", "subB", "v2", "daughter", "synth", "synthetic_benchmark", (sub1_j2,)
        )
        ws_ren = replace(ws, boards=(ws.boards[0], sub0, b_new_j2))

        # 1. Explicit old_target_conn / new_target_conn aliases and full solve+recheck+finalize.
        diff_base, order = diff_board_revisions(
            ws_ren, "mainA", "subB0", "subB1_j2",
            harness_id="H01", old_target_conn="J1", new_target_conn="J2",
        )
        self.assertEqual(diff_base["old_target_connector_ref"], "J1")
        self.assertEqual(diff_base["new_target_connector_ref"], "J2")
        self.assertEqual(diff_base["target_connector_ref"], "J2")
        self.assertTrue(diff_base["diff_summary"]["connector_ref_changed"])
        self.assertEqual(diff_base["diff_summary"]["old_connector_ref"], "J1")
        self.assertEqual(diff_base["diff_summary"]["new_connector_ref"], "J2")
        self.assertEqual(diff_base["diff_summary"]["modified"], 2)
        self.assertTrue(diff_base["before_on_old_target"]["compatible"])
        self.assertFalse(diff_base["before_on_new_target"]["compatible"])

        res, proof = solve_and_recheck(ws_ren, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertTrue(proof.passed)
        report = finalize_board_diff_report(ws_ren, diff_base, order, res, proof)
        self.assertEqual(report["old_target_connector_ref"], "J1")
        self.assertEqual(report["new_target_connector_ref"], "J2")
        self.assertEqual(report["after_on_old_target_hazard"]["connector_ref"], "J1")
        self.assertFalse(report["after_on_old_target_hazard"]["compatible"])
        self.assertIn("`J1` -> 新版 `J2`", report["summary_markdown"])

        # 2. Full keyword names old_target_connector_ref / new_target_connector_ref match identically.
        diff_kw, _ = diff_board_revisions(
            ws_ren, "mainA", "subB0", "subB1_j2",
            harness_id="H01", old_target_connector_ref="J1", new_target_connector_ref="J2",
        )
        self.assertEqual(diff_kw["diff_summary"], diff_base["diff_summary"])

        # 3. Single-connector rename auto-infers J1 -> J2 without explicit args.
        diff_auto, _ = diff_board_revisions(ws_ren, "mainA", "subB0", "subB1_j2", harness_id="H01")
        self.assertEqual(diff_auto["old_target_connector_ref"], "J1")
        self.assertEqual(diff_auto["new_target_connector_ref"], "J2")

        # 4. Disjoint multi-connector boards require explicit args; explicit args succeed.
        sub0_j1 = sub0.get_connector("J1")
        sub0_j3 = replace(sub0_j1, connector_ref="J3", pins=tuple(replace(p, connector_ref="J3") for p in sub0_j1.pins))
        sub1_j4 = replace(sub1_j2, connector_ref="J4", pins=tuple(replace(p, connector_ref="J4") for p in sub1_j2.pins))
        ws_multi = replace(
            ws,
            boards=(
                ws.boards[0],
                replace(sub0, connectors=(sub0_j1, sub0_j3)),
                replace(b_new_j2, connectors=(sub1_j2, sub1_j4)),
            ),
        )
        with self.assertRaises(ValueError):
            diff_board_revisions(ws_multi, "mainA", "subB0", "subB1_j2", harness_id="H01")
        diff_m, order_m = diff_board_revisions(
            ws_multi, "mainA", "subB0", "subB1_j2",
            harness_id="H01", old_target_conn="J3", new_target_conn="J4",
        )
        self.assertEqual((diff_m["old_target_connector_ref"], diff_m["new_target_connector_ref"]), ("J3", "J4"))
        res_m, proof_m = solve_and_recheck(ws_multi, order_m)
        self.assertEqual(res_m.verdict, "REPIN")
        self.assertTrue(proof_m.passed)

        # 5. Conflicting alias vs canonical kwarg raises ValueError; single target_connector_ref stays backward compatible.
        with self.assertRaises(ValueError):
            diff_board_revisions(
                ws_ren, "mainA", "subB0", "subB1_j2",
                old_target_connector_ref="J1", old_target_conn="J3",
            )
        diff_compat, _ = diff_board_revisions(ws, "mainA", "subB0", "subB1", harness_id="H01", target_connector_ref="J1")
        self.assertFalse(diff_compat["diff_summary"]["connector_ref_changed"])
        self.assertEqual(diff_compat["target_connector_ref"], "J1")


if __name__ == "__main__":
    unittest.main()
