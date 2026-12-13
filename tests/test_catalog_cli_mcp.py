"""Integration tests for connector onboarding and MCP Doctor fallback."""

from __future__ import annotations

import json

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, main as cli_main
from harness.evidence import load_workspace_manifest
from harness.io_utils import json_bytes
from harness.mcp_config import run_mcp_doctor

from tests.test_catalog_onboarding import ROOT, _mcp_call


class CLIMCPIntegrationAndDoctorFallbackTests(unittest.TestCase):
    def test_cli_catalog_add_draft_and_mcp_end_to_end_workspace(self) -> None:
        import io

        # CLI protected path -> exit code 4
        with patch("sys.stdout", io.StringIO()):
            rc_blk = cli_main([
                "catalog", "add", "--out", "fixtures/bad_catalog.json",
                "--part", "CLI-BLK", "--series", "TEST", "--gender", "header",
                "--circuits", "2", "--pitch-mm", "2.54", "--json",
            ])
        self.assertEqual(rc_blk, EXIT_NEEDS_CONFIRMATION)

        # CLI draft-from-eda
        buf_draft = io.StringIO()
        with patch("sys.stdout", buf_draft):
            rc_dr = cli_main(["catalog", "draft-from-eda", str(ROOT / "exports" / "mainA"), "--ref", "J1", "--json"])
        self.assertEqual(rc_dr, EXIT_OK)
        self.assertEqual(json.loads(buf_draft.getvalue())["draft"]["pitch_um"], 2500)

        # MCP register_connector -> workspace binding -> check_mating / resolve_connector_view / review_harness
        blk_mcp, blk_err = _mcp_call("register_connector", {
            "part_number": "MCP-BLK", "series": "TEST", "gender": "header",
            "circuits": 2, "pitch_um": 2540, "out_path": "fixtures/bad_catalog.json",
        })
        self.assertTrue(blk_err)
        self.assertEqual(blk_mcp["error_code"], "PROTECTED_OUTPUT_DIR")

        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp)
            cat_path = ws_dir / "catalog.json"
            # Minimal valid workspace using custom connector CUSTOM-UART-4M on both boards
            (ws_dir / "host.csv").write_text(
                "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
                "host1,J1,1,3V3,PWR,PWR_3V3,source,3300,CUSTOM-UART-4M,U1.1,user\n"
                "host1,J1,2,TX,UART,UART0,tx,3300,CUSTOM-UART-4M,U1.2,user\n"
                "host1,J1,3,RX,UART,UART0,rx,3300,CUSTOM-UART-4M,U1.3,user\n"
                "host1,J1,4,GND,GND,GND_SYS,gnd,0,CUSTOM-UART-4M,U1.4,user\n",
                encoding="utf-8",
            )
            (ws_dir / "sub.csv").write_text(
                "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
                "sub1,J1,1,3V3,PWR,PWR_3V3,sink,3300,CUSTOM-UART-4M,U2.1,user\n"
                "sub1,J1,2,RX,UART,UART0,rx,3300,CUSTOM-UART-4M,U2.2,user\n"
                "sub1,J1,3,TX,UART,UART0,tx,3300,CUSTOM-UART-4M,U2.3,user\n"
                "sub1,J1,4,GND,GND,GND_SYS,gnd,0,CUSTOM-UART-4M,U2.4,user\n",
                encoding="utf-8",
            )
            (ws_dir / "H01.json").write_bytes(json_bytes({
                "schema": "harness-inventory/2", "harness_id": "H01", "source": "bench",
                "ends": [
                    {"end_id": "A", "connector_ref": "J1", "housing_part": "CUSTOM-UART-4F"},
                    {"end_id": "B", "connector_ref": "J1", "housing_part": "CUSTOM-UART-4F"},
                ],
                "conductors": [
                    {"conductor_id": f"W{i}", "terminals": [
                        {"end_id": "A", "cavity_id": str(i), "connector_ref": "J1"},
                        {"end_id": "B", "cavity_id": str(i), "connector_ref": "J1"},
                    ]} for i in (1, 2, 3, 4)
                ],
            }))
            ws_path = ws_dir / "workspace.json"
            ws_path.write_bytes(json_bytes({
                "schema": "harness-workspace/2", "workspace_id": "custom-e2e",
                "protected_signals": ["PWR", "GND"],
                "boards": [
                    {"board_id": "host1", "family": "host", "revision": "A", "role": "host", "adapter": "table-only", "source": "host.csv"},
                    {"board_id": "sub1", "family": "sub", "revision": "A", "role": "daughter", "adapter": "table-only", "source": "sub.csv"},
                ],
                "harnesses": ["H01.json"],
            }))

            header_args = {
                "part_number": "CUSTOM-UART-4M", "series": "CUART", "gender": "header",
                "circuits": 4, "pitch_mm": 2.0, "key_feature": "latch_top",
                "mating_parts": ["CUSTOM-UART-4F"],
                "views": [{"face": "mating_face", "key_orientation": "latch_top", "cavity_order": ["1", "2", "3", "4"]}],
                "out_path": str(cat_path), "workspace_path": str(ws_path),
            }
            reg_h, err_h = _mcp_call("register_connector", header_args)
            self.assertFalse(err_h, reg_h)
            self.assertEqual(reg_h["workspace_bound"], "catalog.json")

            # CLI catalog add adds the mating housing to the same catalog.json
            with patch("sys.stdout", io.StringIO()):
                rc_add = cli_main([
                    "catalog", "add", "--out", str(cat_path),
                    "--part", "CUSTOM-UART-4F", "--series", "CUART", "--gender", "housing",
                    "--circuits", "4", "--pitch-um", "2000", "--key-feature", "latch_top",
                    "--voltage-mv", "50000", "--current-ma", "1000",
                    "--mating-part", "CUSTOM-UART-4M", "--json",
                ])
            self.assertEqual(rc_add, EXIT_OK)

            # Immediately usable by MCP check_mating & resolve_connector_view
            mate, m_err = _mcp_call("check_mating", {
                "header": "CUSTOM-UART-4M", "housing": "CUSTOM-UART-4F", "catalog_path": str(cat_path),
            })
            self.assertFalse(m_err)
            self.assertTrue(mate["compatible"])

            view_ok, v_err = _mcp_call("resolve_connector_view", {
                "part": "CUSTOM-UART-4M", "face": "mating_face", "key_orientation": "latch_top",
                "position": 1, "catalog_path": str(cat_path),
            })
            self.assertFalse(v_err)
            self.assertTrue(view_ok["resolved"])

            # Loaded cleanly by workspace loader and reviewed via MCP review_harness
            loaded_ws = load_workspace_manifest(ws_path).workspace
            self.assertEqual(loaded_ws.get_board("host1").get_connector("J1").part_number, "CUSTOM-UART-4M")
            order_path = ws_dir / "order.json"
            order_path.write_bytes(json_bytes({
                "order_id": "ORD-CUART-1",
                "host_board_id": "host1",
                "targets": [{"board_id": "sub1", "connector_ref": "J1", "end_id": "B", "requirement": "required", "compat_group": "default"}],
                "candidate_harnesses": ["H01"],
                "movable_ends": ["B"],
                "allow_repin": True,
            }))
            review_args = {"workspace": str(ws_path), "case_path": str(order_path)}
            pending, err = _mcp_call("review_harness", review_args)
            self.assertFalse(err, pending)
            self.assertEqual(pending["verdict"], "NEEDS_CONFIRMATION")
            self.assertIn("CONNECTOR_RATING_UNKNOWN", {i["code"] for i in pending["solve_result"]["issues"]})
            updated, err = _mcp_call("register_connector", {
                **header_args, "rated_voltage_mv": 50000, "rated_current_ma": 1000,
            })
            self.assertFalse(err, updated)
            self.assertTrue(updated["updated_existing"])
            rev, rev_err = _mcp_call("review_harness", review_args)
            self.assertFalse(rev_err, rev)
            self.assertEqual(rev["verdict"], "PASS", rev)
            self.assertTrue(rev["recheck_proof"]["passed"])

    def test_mcp_doctor_without_local_cases_fallback(self) -> None:
        with (
            patch("harness.mcp_config._has_local_m1_evidence", return_value=False),
            patch("harness.mcp_tools.M1_BENCHMARK_CASES", ()),
        ):
            doc = run_mcp_doctor()
        self.assertTrue(doc["ok"], doc)
        self.assertEqual(doc["tool_count"], 15)
        self.assertEqual(doc["total_checks"], 22)
        self.assertEqual(doc["passed_count"], 22)
        names = {c["name"] for c in doc["checks"]}
        self.assertIn("smoke:industrial_16pin_mixed_repin", names)
        self.assertIn("smoke:mating_incompatible_guard", names)
        self.assertIn("smoke:register_connector_write_protection", names)
        self.assertIn("smoke:workspace_init_write_protection", names)
        self.assertIn("smoke:diff_boards", names)
        self.assertIn("smoke:evidence_write_protection", names)
        self.assertIn("smoke:confirm_board_roles_write_protection", names)
        self.assertIn("smoke:confirm_board_roles_no_auto_approve", names)

    def test_cli_mcp_doctor_alias_runs_same_22_checks(self) -> None:
        import io

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = cli_main(["mcp-doctor", "--json"])
        self.assertEqual(rc, EXIT_OK)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_checks"], 22)
        self.assertEqual(payload["passed_count"], 22)


if __name__ == "__main__":
    unittest.main()
