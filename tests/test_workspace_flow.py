"""Tests for REPIN candidate continuity loop, `workspace init` scaffold, and CLI flags."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.adapters import get_adapter, parse_role_table
from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, build_parser, main
from harness.evidence import (
    apply_candidate_to_workspace,
    import_continuity_receipt,
    init_workspace_scaffold,
    load_workspace_manifest,
    parse_board_spec,
    workspace_continuity_status,
)
from harness.io_utils import ConfirmationRequiredV2, atomic_write_json, strict_json_object
from cases.benchmarks.verified_eda import load_eda_case
from harness.recheck import write_candidate_v2
from harness.reporting import build_continuity_receipt_template
from harness.solver import solve_v2

ROOT = Path(__file__).resolve().parents[1]
SIMPLEFOC_EXPORT = ROOT / "evidence" / "boards" / "simplefoc_shield_v4" / "export"
MAIN_A_EXPORT = ROOT / "exports" / "mainA"
SUB_B0_EXPORT = ROOT / "exports" / "subB0"

_MINIMAL_KICAD_NET = """(export (version "E")
  (components
    (comp (ref "J1") (value "Conn_01x04") (footprint "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical"))
    (comp (ref "U1") (value "MCU") (footprint "Package_QFP:LQFP-32"))
  )
  (nets
    (net (code "1") (name "GND") (node (ref "J1") (pin "1")) (node (ref "U1") (pin "1")))
    (net (code "2") (name "+3V3") (node (ref "J1") (pin "2")) (node (ref "U1") (pin "2")))
    (net (code "3") (name "/UART_TX") (node (ref "J1") (pin "3")) (node (ref "U1") (pin "3")))
    (net (code "4") (name "/UART_RX") (node (ref "J1") (pin "4")) (node (ref "U1") (pin "4")))
  )
)
"""


def _make_filled_receipt(template: dict) -> dict:
    receipt = dict(template)
    receipt["measurement_id"] = "meas-test-repin-001"
    receipt["measured_at"] = "2026-12-06T12:00:00Z"
    receipt["operator"] = "eng-test"
    receipt["instrument"] = "Fluke-87V"
    receipt["all_passed"] = True
    receipt["open_faults"] = []
    receipt["short_faults"] = []
    receipt["pairs"] = [
        {**p, "passed": True, "resistance_mohm": 90 + idx * 5}
        for idx, p in enumerate(template["pairs"])
    ]
    return receipt


class RepinCandidateContinuityTests(unittest.TestCase):
    """Verify REPIN `--candidate` continuity round-trip and snapshot mismatch guards."""

    def test_case02_repin_candidate_upgrades_to_measured_via_api_and_cli(self) -> None:
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertIsNotNone(res.primary_solution)
        assert res.primary_solution is not None

        tpl = build_continuity_receipt_template(ws, order, res)
        receipt = _make_filled_receipt(tpl)

        # Without candidate, pre-repin H01 disagrees with post-repin receipt -> failed
        ws_without_cand = import_continuity_receipt(ws, receipt)
        self.assertEqual(workspace_continuity_status(ws_without_cand, "H01"), "failed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cand_path = tmp_dir / "candidate.json"
            receipt_path = tmp_dir / "receipt.json"
            out_ws_path = tmp_dir / "ws_updated.json"
            write_candidate_v2(cand_path, res.primary_solution.candidate)
            atomic_write_json(receipt_path, receipt)

            # Applying candidate resets continuity_tier to unmeasured and preserves inventory metadata
            ws_rebuilt = apply_candidate_to_workspace(ws_without_cand, cand_path)
            h_after = ws_rebuilt.get_harness("H01")
            self.assertEqual(h_after.continuity_tier, "unmeasured")
            self.assertEqual(h_after.stock_qty, ws.get_harness("H01").stock_qty)
            self.assertEqual(h_after.unit_cost_cents, ws.get_harness("H01").unit_cost_cents)
            self.assertEqual(ws_rebuilt.continuity_measurements, ())

            # API round-trip with candidate -> measured
            ws_api = import_continuity_receipt(ws, receipt_path, candidate=cand_path)
            self.assertEqual(workspace_continuity_status(ws_api, "H01"), "measured")
            self.assertTrue(ws_api.continuity_measurements[-1].all_passed)

            # CLI round-trip with --candidate -> exit 0 and measured
            proc = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "workspace", "import-continuity",
                    str(receipt_path), "--candidate", str(cand_path), "--out", str(out_ws_path), "--json",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
            payload = strict_json_object(proc.stdout, "cli-repin-continuity")
            self.assertTrue(payload["imported"])
            self.assertTrue(payload["candidate_applied"])
            self.assertTrue(payload["all_passed"])
            self.assertEqual(payload["continuity_status"], "measured")
            self.assertTrue(out_ws_path.is_file())

    def test_candidate_snapshot_mismatch_and_schema_guards(self) -> None:
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        res = solve_v2(ws, order)
        assert res.primary_solution is not None
        cand_dict = res.primary_solution.candidate.to_dict()

        bad_snap = dict(cand_dict, snapshot_id="deadbeef" * 8)
        with self.assertRaises(ConfirmationRequiredV2) as ctx_snap:
            apply_candidate_to_workspace(ws, bad_snap)
        self.assertEqual(ctx_snap.exception.issue.code, "SNAPSHOT_MISMATCH")

        bad_schema = dict(cand_dict, schema="candidate-wiring/1")
        with self.assertRaises(ConfirmationRequiredV2) as ctx_schema:
            apply_candidate_to_workspace(ws, bad_schema)
        self.assertEqual(ctx_schema.exception.issue.code, "CANDIDATE_SCHEMA")

        bad_hid = dict(cand_dict, harness_id="H_NO_SUCH")
        with self.assertRaises(ConfirmationRequiredV2) as ctx_hid:
            apply_candidate_to_workspace(ws, bad_hid)
        self.assertEqual(ctx_hid.exception.issue.code, "UNKNOWN_INVENTORY")

        tpl = build_continuity_receipt_template(ws, order, res)
        receipt = _make_filled_receipt(tpl)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cand_path = tmp_dir / "bad_cand.json"
            receipt_path = tmp_dir / "receipt.json"
            atomic_write_json(cand_path, bad_snap)
            atomic_write_json(receipt_path, receipt)
            proc = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "workspace", "import-continuity",
                    str(receipt_path), "--candidate", str(cand_path), "--json",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, EXIT_NEEDS_CONFIRMATION)
            err_payload = strict_json_object(proc.stdout, "cli-snap-mismatch")
            self.assertEqual(err_payload["verdict"], "NEEDS_CONFIRMATION")
            self.assertEqual(err_payload["issues"][0]["code"], "SNAPSHOT_MISMATCH")


class WorkspaceInitScaffoldTests(unittest.TestCase):
    """Verify Windows drive parsing, real MIT export scaffolding, and write protection."""

    def test_parse_board_spec_preserves_windows_drive_colons(self) -> None:
        self.assertEqual(
            parse_board_spec(r"main=D:\projects\simplefoc\export"),
            ("main", Path(r"D:\projects\simplefoc\export"), None),
        )
        self.assertEqual(
            parse_board_spec(r"main=D:\projects\simplefoc\export:PCB_MAIN"),
            ("main", Path(r"D:\projects\simplefoc\export"), "PCB_MAIN"),
        )
        self.assertEqual(
            parse_board_spec("sub=C:/work/board/sub.kicad_net:SubPCB"),
            ("sub", Path("C:/work/board/sub.kicad_net"), "SubPCB"),
        )
        self.assertEqual(
            parse_board_spec(r"sub=C:relative\export"),
            ("sub", Path(r"C:relative\export"), None),
        )
        self.assertEqual(
            parse_board_spec("mainA=exports/mainA:PCB1"),
            ("mainA", Path("exports/mainA"), "PCB1"),
        )
        self.assertEqual(
            parse_board_spec("mainA=exports/mainA"),
            ("mainA", Path("exports/mainA"), None),
        )
        for bad in ("no_equals", "=exports/mainA", "mainA=", "mainA=exports/mainA:", "a/b=exports/mainA"):
            with self.assertRaises(ValueError):
                parse_board_spec(bad)

    def test_workspace_init_with_real_simplefoc_and_m1_exports_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "scaffold_ws"
            proc = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "workspace", "init",
                    "--out-dir", str(out_dir),
                    "--host", f"simplefoc={SIMPLEFOC_EXPORT}",
                    "--target", f"mainA={MAIN_A_EXPORT}",
                    "--target", f"subB0={SUB_B0_EXPORT}",
                    "--harness-id", "H_INIT_01",
                    "--json",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
            summary = strict_json_object(proc.stdout, "cli-ws-init")
            self.assertTrue(summary["ok"])
            self.assertEqual(len(summary["boards"]), 3)
            self.assertEqual(
                {c["designator"] for c in summary["discovered_connectors"]["simplefoc"]},
                {"CN1", "CN2"},
            )
            self.assertEqual(
                [c["designator"] for c in summary["discovered_connectors"]["mainA"]],
                ["J1"],
            )
            self.assertTrue(summary["pending_confirmations"])

            ws_manifest = Path(summary["workspace_manifest"])
            self.assertTrue(ws_manifest.is_file())
            harness_json = strict_json_object((out_dir / "harness_H_INIT_01.json").read_bytes(), "harness-init")
            self.assertEqual(harness_json["schema"], "harness-inventory/2")
            self.assertEqual(harness_json["continuity_tier"], "unmeasured")
            self.assertEqual(harness_json["ends"][0]["connector_ref"], "CN2")
            self.assertEqual(harness_json["ends"][0]["housing_part"], "SHR-04V-S-B")
            self.assertEqual(harness_json["ends"][1]["housing_part"], "XHP-4")

            # Verify draft roles CSV has semi-auto prefill (SUGGESTED_CONFIRM / AUTO_SAFE / TODO) & preserves TODO volts
            with (out_dir / "roles_simplefoc.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            # CN1 has 6 electrical cavities, CN2 has 4 electrical cavities (mechanical tabs excluded)
            self.assertEqual(len(rows), 10)
            by_pin = {(r["connector_ref"], r["cavity"]): r for r in rows}
            self.assertEqual(by_pin[("CN2", "1")]["confirm_status"], "AUTO_SAFE")
            self.assertEqual(by_pin[("CN2", "3")]["net_name"], "SDA")
            self.assertEqual(by_pin[("CN2", "3")]["protocol"], "I2C")
            self.assertEqual(by_pin[("CN2", "3")]["role"], "sda")
            self.assertEqual(by_pin[("CN2", "3")]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertEqual(by_pin[("CN2", "3")]["voltage_nom_mv"], "TODO")
            self.assertEqual(by_pin[("CN2", "3")]["max_tolerant_mv"], "TODO")
            self.assertEqual(by_pin[("CN2", "3")]["current_ma"], "TODO")
            self.assertEqual(by_pin[("CN1", "3")]["protocol"], "TODO")
            self.assertEqual(by_pin[("CN1", "3")]["confirm_status"], "TODO")
            self.assertIn("U1.5", by_pin[("CN2", "2")]["device_pins"])

            # Binding unconfirmed draft roles CSV must fail closed with UNCONFIRMED_ROLE_TABLE
            with self.assertRaises(ConfirmationRequiredV2) as role_ctx:
                parse_role_table(out_dir / "roles_simplefoc.csv")
            self.assertEqual(role_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")

            ws_obj = strict_json_object(ws_manifest.read_bytes(), "ws-bind-unconfirmed")
            ws_obj["boards"][0]["role_table"] = "roles_simplefoc.csv"
            unconf_ws = out_dir / "ws_unconfirmed.json"
            atomic_write_json(unconf_ws, ws_obj)
            with self.assertRaises(ConfirmationRequiredV2) as ws_role_ctx:
                load_workspace_manifest(unconf_ws)
            self.assertEqual(ws_role_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")

            # The onboarded evidence can be inspected, but the workspace is not ready to solve.
            with self.assertRaises(ConfirmationRequiredV2) as unbound_ctx:
                load_workspace_manifest(ws_manifest)
            self.assertEqual(unbound_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")
            self.assertEqual(len(ws_obj["boards"]), 3)
            for entry in ws_obj["boards"]:
                graph = get_adapter(entry["adapter"]).parse_graph(out_dir / entry["source"], board_id=entry["board_id"])
                self.assertEqual(graph.evidence_tier, "eda_verified")

            # Without overwrite=True, re-initializing the same directory fails safely
            with self.assertRaises(FileExistsError):
                init_workspace_scaffold(
                    out_dir,
                    host_specs=[f"simplefoc={SIMPLEFOC_EXPORT}"],
                    target_specs=[f"subB0={SUB_B0_EXPORT}"],
                    harness_id="H_INIT_01",
                )

    def test_workspace_init_detects_kicad_and_blocks_protected_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            kicad_file = tmp_dir / "sensor_node.kicad_net"
            kicad_file.write_text(_MINIMAL_KICAD_NET, encoding="utf-8")
            out_dir = tmp_dir / "kicad_ws"
            summary = init_workspace_scaffold(
                out_dir,
                host_specs=[f"mainA={MAIN_A_EXPORT}"],
                target_specs=[f"sensor={kicad_file}"],
                harness_id="H_KICAD",
            )
            self.assertEqual(summary["boards"][1]["adapter"], "kicad")
            with self.assertRaises(ConfirmationRequiredV2) as unbound_ctx:
                load_workspace_manifest(Path(summary["workspace_manifest"]))
            self.assertEqual(unbound_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")
            graph = get_adapter("kicad").parse_graph(out_dir / summary["boards"][1]["source"], board_id="sensor")
            self.assertEqual(graph.source_adapter, "kicad")

            # Verify peer IC pin name inference on anonymous nets and CONFIRMED/SUGGESTED_CONFIRM gate
            anon_net = """(export (version "E")
  (components
    (comp (ref "J1") (value "Conn_01x06") (footprint "Connector_JST:JST_XH_B6B-XH-A_1x06_P2.50mm_Vertical"))
    (comp (ref "U1") (value "MCU") (footprint "Package_QFP:LQFP-48"))
  )
  (nets
    (net (code "1") (name "GND") (node (ref "J1") (pin "1")) (node (ref "U1") (pin "1") (pinfunction "VSS")))
    (net (code "2") (name "$4N1") (node (ref "J1") (pin "2")) (node (ref "U1") (pin "2") (pinfunction "USART1_TX")))
    (net (code "3") (name "CAN_H") (node (ref "J1") (pin "3")) (node (ref "U1") (pin "3")))
    (net (code "4") (name "RS485_A") (node (ref "J1") (pin "4")) (node (ref "U1") (pin "4")))
    (net (code "5") (name "SWDIO") (node (ref "J1") (pin "5")) (node (ref "U1") (pin "5")))
    (net (code "6") (name "NRST") (node (ref "J1") (pin "6")) (node (ref "U1") (pin "6")))
  )
)"""
            anon_net_path = tmp_dir / "anon_node.kicad_net"
            anon_net_path.write_text(anon_net, encoding="utf-8")
            anon_out = tmp_dir / "anon_ws"
            anon_sum = init_workspace_scaffold(
                anon_out,
                host_specs=[f"anon={anon_net_path}"],
                harness_id="H_ANON",
            )
            self.assertEqual(anon_sum["boards"][0]["suggested_rows"], 5)
            self.assertEqual(anon_sum["boards"][0]["todo_rows"], 0)
            with (anon_out / "roles_anon.csv").open("r", encoding="utf-8", newline="") as fh:
                arows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual((arows["2"]["protocol"], arows["2"]["role"], arows["2"]["confirm_status"]), ("UART", "tx", "SUGGESTED_CONFIRM"))
            self.assertEqual((arows["3"]["protocol"], arows["3"]["role"]), ("CAN", "can_h"))
            self.assertEqual((arows["4"]["protocol"], arows["4"]["role"]), ("RS485", "a"))
            self.assertEqual((arows["5"]["protocol"], arows["5"]["role"]), ("SWD", "swdio"))
            self.assertEqual((arows["6"]["protocol"], arows["6"]["role"]), ("RESET", "reset"))

            # Confirming every non-AUTO_SAFE row allows parse_role_table to pass
            confirmed_csv = anon_out / "roles_confirmed.csv"
            with (anon_out / "roles_anon.csv").open("r", encoding="utf-8", newline="") as fh_in:
                reader = list(csv.DictReader(fh_in))
                fieldnames = list(reader[0].keys())
            with confirmed_csv.open("w", encoding="utf-8", newline="") as fh_out:
                w = csv.DictWriter(fh_out, fieldnames=fieldnames, lineterminator="\n")
                w.writeheader()
                for row in reader:
                    if row["confirm_status"] != "AUTO_SAFE":
                        row["voltage_nom_mv"] = "3300"
                        row["max_tolerant_mv"] = "3600"
                        row["current_ma"] = "20"
                        row["confirm_status"] = "CONFIRMED"
                    w.writerow(row)
            parsed_ok = parse_role_table(confirmed_csv)
            self.assertEqual(parsed_ok["by_pin"]["J1.2"]["protocol"], "UART")

            # Even with voltage/current filled, confirm_status=SUGGESTED_CONFIRM must still be blocked
            unconfirmed_sug = anon_out / "roles_still_suggested.csv"
            with confirmed_csv.open("r", encoding="utf-8", newline="") as fh_in:
                rows_c = list(csv.DictReader(fh_in))
            rows_c[1]["confirm_status"] = "SUGGESTED_CONFIRM"
            with unconfirmed_sug.open("w", encoding="utf-8", newline="") as fh_out:
                w = csv.DictWriter(fh_out, fieldnames=fieldnames, lineterminator="\n")
                w.writeheader()
                w.writerows(rows_c)
            with self.assertRaises(ConfirmationRequiredV2) as sug_ctx:
                parse_role_table(unconfirmed_sug)
            self.assertEqual(sug_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")

        for protected_rel in ("fixtures/bad_ws", "exports/bad_ws", "harness/bad_ws", "tests/bad_ws", ".git/bad_ws", "."):
            with self.subTest(protected=protected_rel):
                with self.assertRaises(ConfirmationRequiredV2) as ctx:
                    init_workspace_scaffold(
                        ROOT / protected_rel if protected_rel != "." else ROOT,
                        host_specs=[f"mainA={MAIN_A_EXPORT}"],
                        target_specs=[f"subB0={SUB_B0_EXPORT}"],
                    )
                self.assertEqual(ctx.exception.issue.code, "PROTECTED_OUTPUT_DIR")

    def test_cli_parser_registers_workspace_init_candidate_and_mcp_flags(self) -> None:
        parser = build_parser()
        ns_doc = parser.parse_args(["mcp", "--doctor", "--json"])
        self.assertTrue(ns_doc.doctor)
        self.assertTrue(ns_doc.json)

        ns_cfg = parser.parse_args(["mcp", "--print-config", "codex", "--json"])
        self.assertEqual(ns_cfg.print_config, "codex")
        self.assertTrue(ns_cfg.json)

        ns_all = parser.parse_args(["mcp", "--print-config", "all"])
        self.assertEqual(ns_all.print_config, "all")

        ns_cand = parser.parse_args(["workspace", "import-continuity", "r.json", "--candidate", "c.json"])
        self.assertEqual(ns_cand.candidate, "c.json")

        ns_init = parser.parse_args([
            "workspace", "init", "--out-dir", "out", "--host", "h=a", "--target", "t=b", "--overwrite",
        ])
        self.assertTrue(ns_init.overwrite)
        self.assertEqual(ns_init.harness_id, "H01")

    def test_cli_report_review_and_export_reject_protected_output_dir(self) -> None:
        cases = [
            (["report", "--case", "cases/case02_repin.json", "--out-dir", "fixtures/tmp_report", "--json"], ROOT / "fixtures" / "tmp_report"),
            (["review", "--case", "cases/case02_repin.json", "--report-dir", "fixtures/tmp_report", "--json"], ROOT / "fixtures" / "tmp_report"),
            (["export-jlceda", "exports/mainA", "--out", "exports/bad_out", "--json"], ROOT / "exports" / "bad_out"),
        ]
        for argv, blocked_path in cases:
            with self.subTest(argv=argv):
                buf_out, buf_err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                    rc = main(argv)
                self.assertEqual(rc, EXIT_NEEDS_CONFIRMATION)
                payload = json.loads(buf_out.getvalue())
                self.assertEqual(payload["verdict"], "NEEDS_CONFIRMATION")
                self.assertEqual(payload["issues"][0]["code"], "PROTECTED_OUTPUT_DIR")
                self.assertFalse(blocked_path.exists())


if __name__ == "__main__":
    unittest.main()
