"""Tests for explicit `confirm_board_roles` (API/MCP/CLI) and cross-ref `diff-boards` passthrough."""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from harness.adapters import parse_role_table
from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, main as cli_main
from harness.contracts import BoardArtifactV2
from harness.evidence import init_workspace_scaffold, load_workspace_manifest
from harness.evidence.role_confirm import confirm_board_roles
from harness.io_utils import ConfirmationRequiredV2, strict_json_object
from cases.benchmarks.verified_eda import load_eda_workspace
from harness.mcp_server import serve_stdio
from tests.test_u2_diff_epro2 import _rate_test_inventory

ROOT = Path(__file__).resolve().parents[1]
MAIN_A_EXPORT = ROOT / "exports" / "mainA"
SUB_B0_EXPORT = ROOT / "exports" / "subB0"
SIMPLEFOC_EXPORT = ROOT / "evidence" / "boards" / "simplefoc_shield_v4" / "export"


def _mcp_call(tool_name: str, arguments: dict[str, object]) -> tuple[dict[str, object], bool]:
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}}
    stdin = io.BytesIO(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
    stdout = io.BytesIO()
    assert serve_stdio(stdin=stdin, stdout=stdout) == 0
    res = json.loads(stdout.getvalue().decode("utf-8").splitlines()[0])["result"]
    return json.loads(res["content"][0]["text"]), bool(res.get("isError", False))


class ConfirmBoardRolesAndCrossRefDiffTests(unittest.TestCase):
    def _init_m1_scaffold(self, tmp_dir: Path) -> Path:
        ws_dir = tmp_dir / "ws_m1"
        init_workspace_scaffold(
            ws_dir, host_specs=[f"mainA={MAIN_A_EXPORT}"], target_specs=[f"subB0={SUB_B0_EXPORT}"], harness_id="H01",
        )
        return ws_dir

    def test_partial_then_full_confirmation_binds_workspace_and_loads_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = self._init_m1_scaffold(Path(tmp))
            ws_file = ws_dir / "workspace.json"

            with self.assertRaises(ConfirmationRequiredV2) as pre_ctx:
                parse_role_table(ws_dir / "roles_mainA.csv")
            self.assertEqual(pre_ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")

            # Partial confirmation: 2 of 3 pending pins
            part = confirm_board_roles(
                workspace_path=ws_file,
                board_id="mainA",
                confirmations=[
                    {"connector_ref": "J1", "pin": "1", "role": "source", "current_ma": 500},
                    {"connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20},
                ],
            )
            self.assertTrue(part["ok"])
            self.assertEqual((part["confirmed_this_call"], part["confirmed_count"], part["remaining_pending_count"], part["total_rows"]), (2, 3, 1, 4))
            self.assertEqual((part["explicit_confirmed_count"], part["auto_safe_count"]), (2, 1))
            self.assertFalse(part["ready"])
            self.assertFalse(part["workspace_bound"])
            self.assertEqual(part["remaining_pending_pins"][0]["cavity"], "3")
            self.assertNotIn("role_table", strict_json_object(ws_file.read_bytes(), "ws-mid")["boards"][0])

            # Complete confirmation: final pin J1.3
            done = confirm_board_roles(
                workspace_path=ws_file, board_id="mainA",
                confirmations=[{"connector_ref": "J1", "pin": "3", "role": "rx", "voltage_nom_mv": 3300}],
            )
            self.assertTrue(done["ok"] and done["ready"] and done["workspace_bound"])
            self.assertEqual((done["confirmed_this_call"], done["confirmed_count"], done["remaining_pending_count"]), (1, 4, 0))
            self.assertEqual(done["bound_role_tables"]["mainA"], "roles_mainA.csv")

            parsed = parse_role_table(ws_dir / "roles_mainA.csv")
            self.assertEqual((parsed["by_pin"]["J1.1"]["role"], parsed["by_pin"]["J1.1"]["current_ma"]), ("source", "500"))
            self.assertEqual(
                (
                    parsed["by_pin"]["J1.3"]["voltage_nom_mv"],
                    parsed["by_pin"]["J1.3"]["max_tolerant_mv"],
                    parsed["by_pin"]["J1.3"]["confirm_status"],
                ),
                ("3300", "", "CONFIRMED"),
            )
            with self.assertRaises(ConfirmationRequiredV2) as ctx:
                load_workspace_manifest(ws_file)
            self.assertEqual(ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")
            confirm_board_roles(workspace_path=ws_file, board_id="subB0", confirmations=[
                {"connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
                {"connector_ref": "J1", "pin": "2", "role": "rx", "voltage_nom_mv": 3300},
                {"connector_ref": "J1", "pin": "3", "role": "tx", "voltage_nom_mv": 3300},
            ])
            j1 = load_workspace_manifest(ws_file).workspace.get_board("mainA").get_connector("J1").pin_map()
            self.assertEqual((j1["1"].electrical.role, j1["1"].electrical.current_ma, j1["2"].electrical.role, j1["3"].electrical.role), ("source", 500, "tx", "rx"))

    def test_multi_board_batch_and_simplefoc_multi_connector_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws_dir = self._init_m1_scaffold(tmp_dir)
            res, is_err = _mcp_call(
                "confirm_board_roles",
                {
                    "workspace_path": str(ws_dir),
                    "confirmations": [
                        {"board_id": "mainA", "connector_ref": "J1", "pin": "1", "role": "source", "current_ma": 500},
                        {"board_id": "mainA", "connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                        {"board_id": "mainA", "connector_ref": "J1", "pin": "3", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                        {"board_id": "subB0", "connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
                        {"board_id": "subB0", "connector_ref": "J1", "pin": "2", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                        {"board_id": "subB0", "connector_ref": "J1", "pin": "3", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600},
                    ],
                },
            )
            self.assertFalse(is_err, res)
            self.assertTrue(res["ready"] and res["workspace_bound"])
            self.assertEqual((res["confirmed_this_call"], res["confirmed_count"], res["remaining_pending_count"]), (6, 8, 0))
            self.assertEqual(res["bound_role_tables"], {"mainA": "roles_mainA.csv", "subB0": "roles_subB0.csv"})

            _rate_test_inventory(ws_dir)
            order_path = ws_dir / "order_confirm_e2e.json"
            order_path.write_text(json.dumps({
                "order_id": "ORD-CONFIRM-E2E", "host_board_id": "mainA",
                "targets": [{"board_id": "subB0", "connector_ref": "J1", "end_id": "B", "requirement": "required", "compat_group": "default"}],
                "candidate_harnesses": ["H01"], "movable_ends": [], "allow_repin": False,
            }), encoding="utf-8")
            rev, rev_err = _mcp_call("review_harness", {"workspace": str(ws_dir / "workspace.json"), "case_path": str(order_path)})
            self.assertFalse(rev_err, rev)
            self.assertEqual(rev["verdict"], "PASS", rev)
            self.assertTrue(rev["recheck_proof"]["passed"])

            # Multi-connector 10-pin SimpleFOC scaffold (AUTO_SAFE + SUGGESTED_CONFIRM + TODO)
            sf_dir = tmp_dir / "ws_sf"
            init_workspace_scaffold(sf_dir, host_specs=[f"sf={SIMPLEFOC_EXPORT}"], harness_id="H_SF")
            sf_res, sf_err = _mcp_call(
                "confirm_board_roles",
                {
                    "workspace_path": str(sf_dir / "workspace.json"), "board_id": "sf",
                    "confirmations": [
                        {"connector_ref": "CN1", "pin": "2", "protocol": "PWR", "role": "source", "voltage_nom_mv": 3300, "current_ma": 500},
                        {"connector_ref": "CN1", "pin": "3", "protocol": "SPI", "role": "mosi", "voltage_nom_mv": 3300},
                        {"connector_ref": "CN1", "pin": "4", "protocol": "SPI", "role": "miso", "voltage_nom_mv": 3300},
                        {"connector_ref": "CN1", "pin": "5", "protocol": "SPI", "role": "sclk", "voltage_nom_mv": 3300},
                        {"connector_ref": "CN1", "pin": "6", "protocol": "SPI", "role": "cs", "voltage_nom_mv": 3300},
                        {"connector_ref": "CN2", "pin": "2", "protocol": "PWR", "role": "source", "voltage_nom_mv": 3300, "current_ma": 500},
                        {"connector_ref": "CN2", "pin": "3", "role": "sda", "voltage_nom_mv": 3300},
                        {"connector_ref": "CN2", "pin": "4", "role": "scl", "voltage_nom_mv": 3300},
                    ],
                },
            )
            self.assertFalse(sf_err, sf_res)
            self.assertTrue(sf_res["ready"])
            self.assertEqual((sf_res["total_rows"], sf_res["confirmed_count"], sf_res["auto_safe_count"], sf_res["explicit_confirmed_count"]), (10, 10, 2, 8))
            self.assertEqual(load_workspace_manifest(sf_dir / "workspace.json").workspace.evidence_tier, "eda_verified")

    def test_rejects_empty_wildcard_and_auto_approve_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = self._init_m1_scaffold(Path(tmp))
            roles_csv = ws_dir / "roles_mainA.csv"
            before_bytes = roles_csv.read_bytes()
            bad_mcp_calls = [
                ({"roles_path": str(roles_csv), "confirmations": []}, "EXPLICIT_CONFIRMATION_REQUIRED"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "1", "role": "source"}], "auto_confirm": True}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "1", "role": "source"}], "confirm_all": True}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "1", "role": "source"}], "accept_suggested": True}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "*", "role": "tx"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "*", "pin": "1", "role": "source"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "1,2", "role": "tx"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "1..3", "role": "tx"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2", "role": "ALL"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2", "role": "SUGGESTED_CONFIRM"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2", "role": "TODO"}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2", "role": "tx", "all": True}]}, "AUTO_CONFIRM_FORBIDDEN"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2", "role": "tx", "confirmed": False}]}, "CONFIRMATION_REJECTED_BY_ITEM"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "pin": "2"}]}, "EXPLICIT_CONFIRMATION_REQUIRED"),
                ({"roles_path": str(roles_csv), "confirmations": [{"connector_ref": "J1", "role": "tx"}]}, "EXPLICIT_CONFIRMATION_REQUIRED"),
            ]
            for args, exp_code in bad_mcp_calls:
                with self.subTest(exp_code=exp_code, args=args):
                    payload, is_err = _mcp_call("confirm_board_roles", args)
                    self.assertTrue(is_err, payload)
                    self.assertEqual(payload["error_code"], exp_code, payload)
            self.assertEqual(roles_csv.read_bytes(), before_bytes)

    def test_rejects_invalid_role_pin_attributes_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = self._init_m1_scaffold(Path(tmp))
            roles_csv = ws_dir / "roles_mainA.csv"
            before_bytes = roles_csv.read_bytes()
            invalid_cases = [
                ([{"connector_ref": "J1", "pin": "2", "role": "magic_role"}], "INVALID_ROLE"),
                ([{"connector_ref": "J1", "pin": "2", "role": "source"}], "INVALID_ROLE"),
                ([{"connector_ref": "J1", "pin": "2", "protocol": "UART", "role": "sda"}], "INVALID_ROLE"),
                ([{"connector_ref": "J1", "pin": "1", "role": "source", "current_ma": 500}, {"connector_ref": "J1", "pin": "99", "role": "tx"}], "UNKNOWN_PIN"),
                ([{"connector_ref": "J9", "pin": "1", "role": "tx"}], "UNKNOWN_PIN"),
                ([{"connector_ref": "J1", "pin": "2", "role": "tx"}, {"connector_ref": "J1", "pin": "2", "role": "rx"}], "DUPLICATE_CONFIRMATION_ENTRY"),
                ([{"connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": 5000, "max_tolerant_mv": 3300}], "INVALID_ATTRIBUTE"),
                ([{"connector_ref": "J1", "pin": "1", "role": "source", "current_ma": -10}], "INVALID_ATTRIBUTE"),
                ([{"connector_ref": "J1", "pin": "2", "role": "tx", "voltage_nom_mv": "TODO"}], "INVALID_ATTRIBUTE"),
            ]
            for entries, exp_code in invalid_cases:
                with self.subTest(exp_code=exp_code):
                    payload, is_err = _mcp_call("confirm_board_roles", {"roles_path": str(roles_csv), "confirmations": entries})
                    self.assertTrue(is_err, payload)
                    self.assertEqual(payload["error_code"], exp_code, payload)
            self.assertEqual(roles_csv.read_bytes(), before_bytes)

            unk_b, unk_err = _mcp_call("confirm_board_roles", {
                "workspace_path": str(ws_dir / "workspace.json"), "board_id": "no_such_board",
                "confirmations": [{"connector_ref": "J1", "pin": "1", "role": "source"}],
            })
            self.assertTrue(unk_err)
            self.assertEqual(unk_b["error_code"], "UNKNOWN_BOARD")

    def test_write_protection_blocks_protected_dirs_and_allows_safe_out_copy(self) -> None:
        protected_paths = [
            ("fixtures/roles_hack.csv", "fixtures"),
            ("exports/mainA/roles_hack.csv", "exports"),
            ("pintable/roles_hack.csv", "pintable"),
            ("fixtures/boards/mainA/roles_hack.csv", "fixtures"),
            ("cases/roles_hack.csv", "cases"),
            ("evidence/boards/simplefoc_shield_v4/roles.csv", "evidence"),
            ("evidence/tmp_roles.csv", "evidence"),
        ]
        sample_item = [{"connector_ref": "J1", "pin": "1", "role": "source"}]
        for target, exp_dir in protected_paths:
            with self.subTest(target=target):
                res, is_err = _mcp_call("confirm_board_roles", {"roles_path": target, "confirmations": sample_item})
                self.assertTrue(is_err, res)
                self.assertEqual(res["error_code"], "PROTECTED_OUTPUT_DIR")
                self.assertEqual(res.get("protected_dir"), exp_dir)

        ev_roles = ROOT / "evidence" / "boards" / "simplefoc_shield_v4" / "roles.csv"
        ev_before = ev_roles.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            safe_out = Path(tmp) / "sf_roles_copy.csv"
            res_ok, err_ok = _mcp_call("confirm_board_roles", {
                "roles_path": str(ev_roles), "out_path": str(safe_out),
                "confirmations": [{"connector_ref": "CN2", "pin": "3", "role": "sda", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600}],
            })
            self.assertFalse(err_ok, res_ok)
            self.assertTrue(res_ok["ready"] and safe_out.is_file())
            self.assertEqual(ev_roles.read_bytes(), ev_before)

    def test_cli_confirm_roles_subprocess_pin_file_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws_dir = self._init_m1_scaffold(tmp_dir)

            p_part = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "confirm-roles",
                    "--workspace", str(ws_dir), "--board", "mainA",
                    "--pin", "J1:1=source,current_ma=500",
                    "--pin", "J1:2=tx,voltage_nom_mv=3300,max_tolerant_mv=3600", "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p_part.returncode, EXIT_OK, p_part.stderr)
            d_part = json.loads(p_part.stdout)
            self.assertFalse(d_part["ready"])
            self.assertEqual(d_part["remaining_pending_count"], 1)

            cfile = tmp_dir / "confirm_rest.json"
            cfile.write_text(json.dumps({
                "workspace_id": json.loads((ws_dir / "workspace.json").read_bytes())["workspace_id"],
                "confirmations": [{"connector_ref": "J1", "pin": "3", "role": "rx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600}],
            }), encoding="utf-8")
            p_done = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "confirm-roles",
                    "--workspace", str(ws_dir / "workspace.json"), "--board", "mainA",
                    "--confirm-file", str(cfile), "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p_done.returncode, EXIT_OK, p_done.stderr)
            d_done = json.loads(p_done.stdout)
            self.assertTrue(d_done["ready"] and d_done["workspace_bound"])
            with (ws_dir / "roles_mainA.csv").open("r", encoding="utf-8", newline="") as fh:
                self.assertEqual({r["cavity"]: r["confirm_status"] for r in csv.DictReader(fh)}, {"1": "CONFIRMED", "2": "CONFIRMED", "3": "CONFIRMED", "4": "AUTO_SAFE"})

            p_empty = subprocess.run(
                [sys.executable, "-B", "-m", "harness", "confirm-roles", "--workspace", str(ws_dir), "--board", "subB0", "--json"],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p_empty.returncode, EXIT_NEEDS_CONFIRMATION, p_empty.stderr)
            self.assertEqual(json.loads(p_empty.stdout)["issues"][0]["code"], "EXPLICIT_CONFIRMATION_REQUIRED")

            p_prot = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "confirm-roles",
                    "--roles-file", "evidence/boards/simplefoc_shield_v4/roles.csv",
                    "--pin", "CN2:3=sda,voltage_nom_mv=3300", "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p_prot.returncode, EXIT_NEEDS_CONFIRMATION, p_prot.stderr)
            self.assertEqual(json.loads(p_prot.stdout)["issues"][0]["code"], "PROTECTED_OUTPUT_DIR")

            sub_items = json.dumps([
                {"connector_ref": "J1", "pin": "1", "role": "sink", "current_ma": 200},
                {"connector_ref": "J1", "pin": "2", "role": "rx", "voltage_nom_mv": 3300},
                {"connector_ref": "J1", "pin": "3", "role": "tx", "voltage_nom_mv": 3300},
            ])
            p_txt = subprocess.run(
                [sys.executable, "-B", "-m", "harness", "confirm-roles", "--workspace", str(ws_dir), "--board", "subB0", "--confirm-json", sub_items],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )
            self.assertEqual(p_txt.returncode, EXIT_OK, p_txt.stderr)
            self.assertIn("[ROLES READY]", p_txt.stdout)

    def test_diff_boards_cross_connector_ref_passthrough_cli_and_mcp(self) -> None:
        ws = load_eda_workspace()
        sub0, sub1 = ws.get_board("subB0"), ws.get_board("subB1")
        sub0_j1, sub1_j1 = sub0.get_connector("J1"), sub1.get_connector("J1")
        sub0_j3 = replace(sub0_j1, connector_ref="J3", pins=tuple(replace(p, connector_ref="J3") for p in sub0_j1.pins))
        sub1_j2 = replace(sub1_j1, board_id="subB1_j2", connector_ref="J2", pins=tuple(replace(p, board_id="subB1_j2", connector_ref="J2") for p in sub1_j1.pins))
        sub1_j4 = replace(sub1_j1, board_id="subB1_j2", connector_ref="J4", pins=tuple(replace(p, board_id="subB1_j2", connector_ref="J4") for p in sub1_j1.pins))
        ws_multi = replace(ws, boards=(
            ws.boards[0],
            replace(sub0, connectors=(sub0_j1, sub0_j3)),
            BoardArtifactV2("a_sub1_j2", "subB1_j2", "subB", "v2", "daughter", "synth", "synthetic_benchmark", (sub1_j2, sub1_j4)),
        ))

        with patch("harness.mcp_tools_workflow._load_workspace_source", return_value=(ws_multi, None)):
            res_mcp, err_mcp = _mcp_call("diff_boards", {
                "host_board_id": "mainA", "old_target_id": "subB0", "new_target_id": "subB1_j2",
                "harness_id": "H01", "old_target_conn": "J3", "new_target_conn": "J4",
            })
            self.assertFalse(err_mcp, res_mcp)
            self.assertEqual((res_mcp["verdict"], res_mcp["old_target_connector_ref"], res_mcp["new_target_connector_ref"]), ("REPIN", "J3", "J4"))
            self.assertTrue(res_mcp["diff_summary"]["connector_ref_changed"] and res_mcp["recheck_proof"]["passed"])

            res_canon, err_canon = _mcp_call("diff_boards", {
                "host_board_id": "mainA", "old_target_id": "subB0", "new_target_id": "subB1_j2",
                "harness_id": "H01", "old_target_connector_ref": "J1", "new_target_connector_ref": "J2",
            })
            self.assertFalse(err_canon, res_canon)
            self.assertEqual((res_canon["old_target_connector_ref"], res_canon["new_target_connector_ref"]), ("J1", "J2"))

            res_conf, err_conf = _mcp_call("diff_boards", {
                "host_board_id": "mainA", "old_target_id": "subB0", "new_target_id": "subB1_j2",
                "old_target_conn": "J1", "old_target_connector_ref": "J3",
            })
            self.assertTrue(err_conf)
            self.assertEqual(res_conf["error_code"], "DIFF_INPUT_ERROR")

        res_compat, err_compat = _mcp_call("diff_boards", {
            "host_board_id": "mainA", "old_target_id": "subB0", "new_target_id": "subB1", "harness_id": "H01", "target_conn": "J1",
        })
        self.assertFalse(err_compat, res_compat)
        self.assertEqual(res_compat["verdict"], "REPIN")
        self.assertFalse(res_compat["diff_summary"]["connector_ref_changed"])

        with patch("harness.cli.cmd_review._load_workspace_source", return_value=(ws_multi, None)):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main([
                    "diff-boards", "--host", "mainA", "--old-target", "subB0", "--new-target", "subB1_j2",
                    "--harness", "H01", "--old-target-conn", "J3", "--new-target-conn", "J4", "--json",
                ])
            self.assertEqual(rc, EXIT_OK)
            cli_p = json.loads(buf.getvalue())
            self.assertEqual((cli_p["verdict"], cli_p["old_target_connector_ref"], cli_p["new_target_connector_ref"]), ("REPIN", "J3", "J4"))
            self.assertTrue(cli_p["diff_summary"]["connector_ref_changed"] and cli_p["recheck_proof"]["passed"])

        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "harness", "diff-boards",
                "--host", "mainA", "--old-target", "subB0", "--new-target", "subB1",
                "--harness", "H01", "--target-conn", "J1", "--json",
            ],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        sub_data = json.loads(proc.stdout)
        self.assertEqual((sub_data["verdict"], sub_data["old_target_connector_ref"], sub_data["new_target_connector_ref"]), ("REPIN", "J1", "J1"))


if __name__ == "__main__":
    unittest.main()
