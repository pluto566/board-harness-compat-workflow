"""Tests for U2 `diff-epro2` quickstart flow, CLI aliases/flags, and write-protection."""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.adapters.jlceda_export import LcedaExportError
from harness.cli import EXIT_ERROR, EXIT_NEEDS_CONFIRMATION, EXIT_OK, build_parser, main as cli_main
from harness.cli.cmd_quickstart import _resolve_board_input
from harness.evidence import init_workspace_scaffold

ROOT = Path(__file__).resolve().parents[1]
MAIN_A_EXPORT = ROOT / "exports" / "mainA"
SUB_B0_EXPORT = ROOT / "exports" / "subB0"
SUB_B1_EXPORT = ROOT / "exports" / "subB1"


def _m1_confirmations_payload() -> dict[str, object]:
    """Explicit role-confirmations/1 payload for mainA, subB0, and subB1."""
    return {
        "schema": "role-confirmations/1",
        "workspace_id": "diff-epro2-test",
        "exported_at": "2026-12-08T12:00:00Z",
        "generated_by": "roles_editor.html",
        "confirmations": [
            {"board_id": "mainA", "connector_ref": "J1", "pin": "1", "role": "source", "current_ma": 500},
            {"board_id": "mainA", "connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
            {"board_id": "mainA", "connector_ref": "J1", "pin": "3", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
            {"board_id": "subB0", "connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
            {"board_id": "subB0", "connector_ref": "J1", "pin": "2", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
            {"board_id": "subB0", "connector_ref": "J1", "pin": "3", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
            {"board_id": "subB1", "connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
            {"board_id": "subB1", "connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
            {"board_id": "subB1", "connector_ref": "J1", "pin": "3", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
        ],
    }


def _run_cli_inproc(argv: list[str]) -> tuple[int, str, str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out_buf), patch("sys.stderr", err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class U2DiffEpro2Tests(unittest.TestCase):
    def test_parser_flags_and_board_input_resolution(self) -> None:
        parser = build_parser()

        ns_diff = parser.parse_args([
            "diff-epro2", "--host", "main.epro2", "--old", "old.epro2", "--new", "new.epro2",
            "--out-dir", "out/d1", "--old-target-conn", "J1", "--new-target-conn", "J2",
            "--host-conn", "J1", "--harness-id", "H02", "--l3-node-budget", "1234", "--overwrite", "--json",
        ])
        self.assertEqual(ns_diff.command, "diff-epro2")
        self.assertEqual((ns_diff.harness_id, ns_diff.l3_node_budget, ns_diff.overwrite), ("H02", 1234, True))

        ns_cr = parser.parse_args(["confirm-roles", "--workspace", "out/ws", "--from-file", "c.json", "--json"])
        self.assertEqual(ns_cr.confirm_file, "c.json")

        ns_wi = parser.parse_args([
            "workspace", "init", "--out-dir", "out/ws", "--host", "m=exports/mainA",
            "--target", "s=exports/subB0", "--assist-llm",
        ])
        self.assertTrue(ns_wi.assist_llm)

        # Plain path, export.json parent, Windows drive letters, and collision fallbacks
        used: set[str] = set()
        self.assertEqual(_resolve_board_input(r"D:\boards\main\export.json", "host", used), ("main", Path(r"D:\boards\main\export.json"), None))
        self.assertEqual(_resolve_board_input(r"C:\rev1\board.epro2:PCB_A", "old_target", used), ("board", Path(r"C:\rev1\board.epro2"), "PCB_A"))
        self.assertEqual(_resolve_board_input(r"C:\rev2\board.epro2", "new_target", used), ("new_target", Path(r"C:\rev2\board.epro2"), None))

    def test_diff_epro2_exported_dirs_two_step_gate_and_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "diff_run"
            conf_file = tmp_dir / "confirmations.json"
            conf_file.write_text(json.dumps(_m1_confirmations_payload(), ensure_ascii=False), encoding="utf-8")

            # Step 1: without --confirmations -> exit 4 NEEDS_CONFIRMATION
            p1 = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p1.returncode, EXIT_NEEDS_CONFIRMATION, p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertEqual(d1["verdict"], "NEEDS_CONFIRMATION")
            self.assertEqual(d1["status"], "NEEDS_CONFIRMATION")
            self.assertTrue(Path(d1["workspace_manifest"]).is_file())
            editor_html = out_dir / "workspace" / "roles_editor.html"
            self.assertEqual(Path(d1["roles_editor_html"]).resolve(), editor_html.resolve())
            self.assertTrue(editor_html.is_file(), "Missing roles_editor.html in out_dir/workspace/")
            editor_text = editor_html.read_text(encoding="utf-8")
            self.assertIn("role-confirmations/1", editor_text)
            self.assertGreater(d1["pending_count"], 0)
            self.assertIn("--confirmations", d1["next_command"])

            # Step 2: with --confirmations -> REPIN + review_bundle
            p2 = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--confirmations", str(conf_file),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p2.returncode, EXIT_OK, p2.stderr)
            d2 = json.loads(p2.stdout)
            self.assertEqual(d2["verdict"], "REPIN")
            self.assertEqual(d2["moved_terminals"], 2)
            self.assertTrue(d2["recheck_passed"])
            self.assertFalse(d2["cross_plugging_hazard"]["compatible"])

            bundle_dir = out_dir / "review_bundle"
            for name in ("wiring_viewer.html", "rework_sop.html", "audit_summary.json", "diff_report.json", "diff_report.md"):
                self.assertTrue((bundle_dir / name).is_file(), f"Missing {name} in review_bundle")

    def test_diff_epro2_rejects_protected_outdir_and_forbidden_confirm_keys(self) -> None:
        for bad_dir in ("fixtures/u2_bad", "exports/u2_bad", "cases/u2_bad", "harness/u2_bad"):
            rc, out, _ = _run_cli_inproc([
                "diff-epro2",
                "--host", str(MAIN_A_EXPORT),
                "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT),
                "--out-dir", bad_dir,
                "--json",
            ])
            self.assertEqual(rc, EXIT_NEEDS_CONFIRMATION)
            self.assertEqual(json.loads(out)["issues"][0]["code"], "PROTECTED_OUTPUT_DIR")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "diff_bad_conf"
            bad_conf = tmp_dir / "bad_confirm.json"
            payload = _m1_confirmations_payload()
            payload["auto_confirm"] = True  # type: ignore[index]
            bad_conf.write_text(json.dumps(payload), encoding="utf-8")

            rc, out, _ = _run_cli_inproc([
                "diff-epro2",
                "--host", str(MAIN_A_EXPORT),
                "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT),
                "--out-dir", str(out_dir),
                "--confirmations", str(bad_conf),
                "--json",
            ])
            self.assertEqual(rc, EXIT_NEEDS_CONFIRMATION)
            self.assertEqual(json.loads(out)["issues"][0]["code"], "AUTO_CONFIRM_FORBIDDEN")

    def test_diff_epro2_mocked_epro2_export_and_error_wrapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            proj_dir = tmp_dir / "projects"
            proj_dir.mkdir()
            for name in ("mainA.epro2", "subB0.epro2", "subB1.epro2"):
                (proj_dir / name).write_bytes(b"MOCK_EPRO2")

            conf_file = tmp_dir / "conf.json"
            conf_file.write_text(json.dumps(_m1_confirmations_payload()), encoding="utf-8")
            out_dir = tmp_dir / "epro2_out"
            source_map = {"mainA.epro2": MAIN_A_EXPORT, "subB0.epro2": SUB_B0_EXPORT, "subB1.epro2": SUB_B1_EXPORT}
            calls: list[str] = []

            def fake_export(src: Path, dst: Path, **_kwargs: object) -> dict[str, object]:
                calls.append(Path(src).name)
                shutil.copytree(source_map[Path(src).name], dst, dirs_exist_ok=True)
                return {"export_json": str(dst / "export.json")}

            with patch("harness.cli.cmd_quickstart.export_jlceda_project", side_effect=fake_export):
                rc1, out1, err1 = _run_cli_inproc([
                    "diff-epro2",
                    "--host", str(proj_dir / "mainA.epro2"),
                    "--old", str(proj_dir / "subB0.epro2"),
                    "--new", str(proj_dir / "subB1.epro2"),
                    "--out-dir", str(out_dir),
                    "--json",
                ])
                self.assertEqual(rc1, EXIT_NEEDS_CONFIRMATION, err1)
                self.assertEqual(len(calls), 3)
                self.assertEqual(json.loads(out1)["verdict"], "NEEDS_CONFIRMATION")

                # Re-run with --confirmations: cached exports are reused (no additional export_jlceda_project calls)
                rc2, out2, err2 = _run_cli_inproc([
                    "diff-epro2",
                    "--host", str(proj_dir / "mainA.epro2"),
                    "--old", str(proj_dir / "subB0.epro2"),
                    "--new", str(proj_dir / "subB1.epro2"),
                    "--out-dir", str(out_dir),
                    "--confirmations", str(conf_file),
                    "--json",
                ])
                self.assertEqual(rc2, EXIT_OK, err2)
                self.assertEqual(len(calls), 3)
                d2 = json.loads(out2)
                self.assertEqual(d2["verdict"], "REPIN")
                self.assertTrue((out_dir / "review_bundle" / "diff_report.md").is_file())

            with patch("harness.cli.cmd_quickstart.export_jlceda_project", side_effect=LcedaExportError("mock missing lceda")):
                rc_err, out_err, _ = _run_cli_inproc([
                    "diff-epro2",
                    "--host", str(proj_dir / "mainA.epro2"),
                    "--old", str(proj_dir / "subB0.epro2"),
                    "--new", str(proj_dir / "subB1.epro2"),
                    "--out-dir", str(tmp_dir / "err_out"),
                    "--json",
                ])
                self.assertEqual(rc_err, EXIT_ERROR)
                self.assertEqual(json.loads(out_err)["error_code"], "LCEDA_EXPORT_ERROR")

    def test_confirm_roles_from_file_alias_and_manual_csv_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws_dir = tmp_dir / "ws_alias"
            init_workspace_scaffold(
                ws_dir,
                host_specs=[f"mainA={MAIN_A_EXPORT}"],
                target_specs=[f"subB0={SUB_B0_EXPORT}", f"subB1={SUB_B1_EXPORT}"],
                harness_id="H01",
            )
            conf_file = tmp_dir / "from_file.json"
            conf_file.write_text(json.dumps(_m1_confirmations_payload()["confirmations"]), encoding="utf-8")
            rc, out, err = _run_cli_inproc([
                "confirm-roles", "--workspace", str(ws_dir), "--from-file", str(conf_file), "--json",
            ])
            self.assertEqual(rc, EXIT_OK, err)
            res = json.loads(out)
            self.assertTrue(res["ready"] and res["workspace_bound"])

            # Manually filled roles_*.csv without workspace role_table binding -> diff-epro2 binds and completes
            out_manual = tmp_dir / "manual_run"
            rc_init, _, _ = _run_cli_inproc([
                "diff-epro2",
                "--host", str(MAIN_A_EXPORT),
                "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT),
                "--out-dir", str(out_manual),
            ])
            self.assertEqual(rc_init, EXIT_NEEDS_CONFIRMATION)

            role_updates = {
                ("mainA", "1"): ("PWR", "source", "3300", "3300", "500"),
                ("mainA", "2"): ("UART", "tx", "3300", "3600", "20"),
                ("mainA", "3"): ("UART", "rx", "3300", "3600", "20"),
                ("subB0", "1"): ("PWR", "sink", "3300", "3600", "200"),
                ("subB0", "2"): ("UART", "rx", "3300", "3600", "20"),
                ("subB0", "3"): ("UART", "tx", "3300", "3600", "20"),
                ("subB1", "1"): ("PWR", "sink", "3300", "3600", "200"),
                ("subB1", "2"): ("UART", "tx", "3300", "3600", "20"),
                ("subB1", "3"): ("UART", "rx", "3300", "3600", "20"),
            }
            for bid in ("mainA", "subB0", "subB1"):
                csv_p = out_manual / "workspace" / f"roles_{bid}.csv"
                with csv_p.open("r", encoding="utf-8-sig", newline="") as fh:
                    reader = csv.DictReader(fh)
                    fields = list(reader.fieldnames or [])
                    rows = list(reader)
                for row in rows:
                    if (bid, row["cavity"]) in role_updates:
                        p, r, vn, vt, c = role_updates[(bid, row["cavity"])]
                        row.update({"protocol": p, "role": r, "voltage_nom_mv": vn, "max_tolerant_mv": vt, "current_ma": c, "confirm_status": "CONFIRMED"})
                with csv_p.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(rows)

            rc_done, out_done, err_done = _run_cli_inproc([
                "diff-epro2",
                "--host", str(MAIN_A_EXPORT),
                "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT),
                "--out-dir", str(out_manual),
                "--json",
            ])
            self.assertEqual(rc_done, EXIT_OK, err_done)
            self.assertEqual(json.loads(out_done)["verdict"], "REPIN")


if __name__ == "__main__":
    unittest.main()
