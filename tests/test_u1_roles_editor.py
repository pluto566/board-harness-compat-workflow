"""Tests for Track U1: power/IC role inference, LLM sanitization, offline roles_editor.html, and file import."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.adapters import get_adapter
from harness.cli import EXIT_OK
from harness.cli.cmd_roles import _cmd_confirm_roles
from harness.evidence import init_workspace_scaffold, load_workspace_manifest
from harness.evidence.role_confirm import confirm_board_roles
from harness.evidence.role_confirm_io import SCHEMA_ROLE_CONFIRMATIONS_V1, load_confirmations_file
from harness.evidence.role_ic_kb import match_peer_ic_pins
from harness.evidence.role_inference import (
    LLM_DRAFT_TAG,
    InferredSignalRole,
    collect_peer_ic_pins,
    infer_power_rail,
    infer_signal_role,
    parse_power_rail_mv,
    sanitize_llm_suggestion,
)
from harness.io_utils import ConfirmationRequiredV2, strict_json_object
from harness.mcp_server import serve_stdio
from harness.reporting import render_roles_editor_html

ROOT = Path(__file__).resolve().parents[1]

_IC_AND_RAILS_KICAD_NET = """(export (version "E")
  (components
    (comp (ref "J1") (value "Conn_01x08") (footprint "Connector_JST:JST_XH_B8B-XH-A_1x08_P2.50mm_Vertical"))
    (comp (ref "U1") (value "STM32F103C8T6") (footprint "Package_QFP:LQFP-48"))
    (comp (ref "U2") (value "TJA1050T") (footprint "Package_SO:SOIC-8"))
    (comp (ref "U3") (value "MAX485ESA") (footprint "Package_SO:SOIC-8"))
    (comp (ref "U4") (value "AMS1117-3.3") (footprint "Package_TO_SOT_SMD:SOT-223"))
  )
  (nets
    (net (code "1") (name "GND") (node (ref "J1") (pin "1")) (node (ref "U1") (pin "1") (pinfunction "VSS")))
    (net (code "2") (name "-5V") (node (ref "J1") (pin "2")))
    (net (code "3") (name "VBAT") (node (ref "J1") (pin "3")))
    (net (code "4") (name "VDD") (node (ref "J1") (pin "4")) (node (ref "U4") (pin "2") (pinfunction "VOUT")))
    (net (code "5") (name "$4N10") (node (ref "J1") (pin "5")) (node (ref "U1") (pin "30") (pinfunction "USART1_TX")))
    (net (code "6") (name "$4N11") (node (ref "J1") (pin "6")) (node (ref "U2") (pin "7") (pinfunction "CANH")))
    (net (code "7") (name "$4N12") (node (ref "J1") (pin "7")) (node (ref "U3") (pin "6") (pinfunction "A")))
    (net (code "8") (name "SIG_MYSTERY") (node (ref "J1") (pin "8")) (node (ref "U1") (pin "10") (pinfunction "PA0")))
  )
)"""


def _mcp_call(tool_name: str, arguments: dict[str, object]) -> tuple[dict[str, object], bool]:
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}}
    stdin = io.BytesIO(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
    stdout = io.BytesIO()
    assert serve_stdio(stdin=stdin, stdout=stdout) == 0
    res = json.loads(stdout.getvalue().decode("utf-8").splitlines()[0])["result"]
    return json.loads(res["content"][0]["text"]), bool(res.get("isError", False))


class TrackU1RolesAndEditorTests(unittest.TestCase):
    def test_inferred_signal_role_invariant_and_power_rail_parsing(self) -> None:
        role_ok = InferredSignalRole(protocol="UART", role="tx", signal="TX", source="net_name")
        self.assertEqual(role_ok.confirm_status, "SUGGESTED_CONFIRM")
        self.assertEqual(role_ok.confidence, "high")
        with self.assertRaises(ValueError):
            InferredSignalRole(protocol="UART", role="tx", signal="TX", source="net_name", confirm_status="CONFIRMED")

        expected_mv = {
            "3V3": 3300, "+3.3V": 3300, "+5V": 5000, "12V": 12000, "24V": 24000,
            "-5V": -5000, "-12V": -12000, "1V8": 1800, "VDD_-12V": -12000, "VDD-5V": 5000,
        }
        for net, mv in expected_mv.items():
            self.assertEqual(parse_power_rail_mv(net), mv, net)

        for named in ("VBAT", "VIN", "VBUS", "VDD", "VCC", "VSYS", "VMOT"):
            inf = infer_power_rail(named)
            self.assertIsNotNone(inf, named)
            assert inf is not None
            self.assertEqual((inf.protocol, inf.role, inf.confirm_status), ("PWR", "TODO", "SUGGESTED_CONFIRM"))

        for non_pwr in ("GND", "PWR_EN", "VBUS_DET", "VMOT_FAULT"):
            self.assertIsNone(infer_power_rail(non_pwr), non_pwr)

    @patch.dict(os.environ, {"HARNESS_DISABLE_LLM": "1"})
    def test_ic_kb_matching_and_scaffold_backward_compatibility(self) -> None:
        sample_pins = [
            ("U1", "STM32F407VGT6", "", "1", "USART1_TX"),
            ("U2", "CH340G", "", "2", "TXD"),
            ("U3", "SN65HVD230", "", "7", "CANH"),
            ("U4", "SP3485EN", "", "6", "A"),
            ("U5", "LM7805", "", "3", "VOUT"),
            ("U6", "MP1584EN", "", "3", "SW"),
        ]
        matches = match_peer_ic_pins(sample_pins)
        self.assertEqual([m.ic_family for m in matches], ["STM32", "CH340", "SN65HVD230", "SP3485", "LM7805", "MP1584"])
        self.assertEqual(matches[4].out_mv, 5000)
        self.assertEqual(matches[3].pin_role_hint, ("RS485", "a"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "ic_rails.kicad_net"
            net_path.write_text(_IC_AND_RAILS_KICAD_NET, encoding="utf-8")
            graph = get_adapter("kicad").parse_graph(net_path, board_id="icb")
            collected = collect_peer_ic_pins(graph, ["U1.30"])
            self.assertEqual(collected, (("U1", "STM32F103C8T6", "STM32F103C8T6", "30", "USART1_TX"),))

            sig = infer_signal_role("$4N10", peer_ic_pins=collected)
            self.assertIsNotNone(sig)
            assert sig is not None
            self.assertEqual((sig.protocol, sig.role, sig.suggested_voltage_nom_mv, sig.suggested_max_tolerant_mv), ("UART", "tx", 3300, 3600))
            self.assertIn("STM32", sig.peer_ic_hint)

            out_dir = tmp_dir / "ws_ic"
            summary = init_workspace_scaffold(out_dir, host_specs=[f"icb={net_path}"], harness_id="H_IC", assist_llm=True)
            self.assertIn("roles_editor.html", summary["generated_files"])
            self.assertTrue(Path(summary["roles_editor_html"]).is_file())
            self.assertTrue(summary["assist_llm_note"])

            with (out_dir / "roles_icb.csv").open("r", encoding="utf-8", newline="") as fh:
                by_cav = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(by_cav["1"]["confirm_status"], "AUTO_SAFE")
            self.assertEqual((by_cav["2"]["protocol"], by_cav["2"]["voltage_nom_mv"], by_cav["2"]["max_tolerant_mv"], by_cav["2"]["confirm_status"]), ("PWR", "-5000", "-5000", "SUGGESTED_CONFIRM"))
            self.assertEqual((by_cav["3"]["protocol"], by_cav["3"]["voltage_nom_mv"], by_cav["3"]["confirm_status"]), ("PWR", "TODO", "SUGGESTED_CONFIRM"))
            self.assertEqual((by_cav["4"]["protocol"], by_cav["4"]["voltage_nom_mv"], by_cav["4"]["max_tolerant_mv"], by_cav["4"]["confirm_status"]), ("PWR", "3300", "3300", "SUGGESTED_CONFIRM"))
            self.assertIn("AMS1117-3.3", by_cav["4"]["notes"])
            self.assertEqual((by_cav["5"]["protocol"], by_cav["5"]["role"], by_cav["5"]["voltage_nom_mv"], by_cav["5"]["max_tolerant_mv"], by_cav["5"]["confirm_status"]), ("UART", "tx", "3300", "3600", "SUGGESTED_CONFIRM"))
            self.assertIn("3300/3600mV", by_cav["5"]["notes"])
            self.assertEqual((by_cav["6"]["protocol"], by_cav["6"]["role"]), ("CAN", "can_h"))
            self.assertEqual((by_cav["7"]["protocol"], by_cav["7"]["role"]), ("RS485", "a"))
            self.assertEqual((by_cav["8"]["protocol"], by_cav["8"]["confirm_status"]), ("TODO", "TODO"))

    @patch.dict(os.environ, {}, clear=True)
    def test_assist_llm_sanitization_and_fallback(self) -> None:
        san = sanitize_llm_suggestion(
            {"protocol": "GPIO", "role": "out", "voltage_nom_mv": 3300, "confirm_status": "CONFIRMED", "reason": "PA0 输出"},
            net_name="SIG_MYSTERY",
        )
        self.assertIsNotNone(san)
        assert san is not None
        self.assertEqual(san.confirm_status, "SUGGESTED_CONFIRM")
        self.assertIn(LLM_DRAFT_TAG, san.reason)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "ic_rails.kicad_net"
            net_path.write_text(_IC_AND_RAILS_KICAD_NET, encoding="utf-8")

            def _evil_llm(ctx: dict[str, object]) -> dict[str, object]:
                return {"protocol": "GPIO", "role": "in", "voltage_nom_mv": 3300, "confirm_status": "CONFIRMED", "reason": f"猜测 {ctx['net_name']}"}

            out_dir = tmp_dir / "ws_llm"
            init_workspace_scaffold(out_dir, host_specs=[f"icb={net_path}"], assist_llm=True, llm_suggester=_evil_llm)
            with (out_dir / "roles_icb.csv").open("r", encoding="utf-8", newline="") as fh:
                by_cav = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(by_cav["8"]["protocol"], "GPIO")
            self.assertEqual(by_cav["8"]["role"], "in")
            self.assertEqual(by_cav["8"]["voltage_nom_mv"], "3300")
            self.assertEqual(by_cav["8"]["max_tolerant_mv"], "3300")
            self.assertEqual(by_cav["8"]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertIn(LLM_DRAFT_TAG, by_cav["8"]["notes"])

            # Failing callback falls back cleanly to pure rules
            out_fail = tmp_dir / "ws_llm_fail"
            init_workspace_scaffold(
                out_fail, host_specs=[f"icb={net_path}"], assist_llm=True,
                llm_suggester=lambda _ctx: (_ for _ in ()).throw(RuntimeError("boom")),
            )
            with (out_fail / "roles_icb.csv").open("r", encoding="utf-8", newline="") as fh:
                by_cav_fail = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(by_cav_fail["8"]["confirm_status"], "TODO")

    def test_roles_editor_html_offline_assets_and_js_syntax(self) -> None:
        js_path = ROOT / "harness" / "reporting" / "templates" / "roles_editor.js"
        node = shutil.which("node")
        if node:
            proc = subprocess.run([node, "--check", str(js_path)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)

        # F2: export filename must match CLI/README hint; F3: positive rails may not reuse 0 as "unspecified".
        js_text = js_path.read_text(encoding="utf-8")
        self.assertIn('a.download = "role_confirmations.json"', js_text)
        self.assertNotRegex(js_text, re.compile(r"(?<!role_)confirmations\.json"))
        self.assertIn("!(vn.value < 0 && vt.value === 0)", js_text)
        for preset in ("pwr_3v3", "pwr_5v", "pwr_12v", "pwr_24v"):
            self.assertRegex(js_text, preset + r': \{[^\n]*v_tol: ""')

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "ic_rails.kicad_net"
            net_path.write_text(_IC_AND_RAILS_KICAD_NET, encoding="utf-8")
            ws_dir = tmp_dir / "ws_html"
            with patch.dict(os.environ, {"HARNESS_DISABLE_LLM": "1"}):
                init_workspace_scaffold(ws_dir, host_specs=[f"icb={net_path}"], assist_llm=True)

            html_text = (ws_dir / "roles_editor.html").read_text(encoding="utf-8")
            standalone_html = render_roles_editor_html(ws_dir)
            for doc in (html_text, standalone_html):
                self.assertNotRegex(doc, re.compile(r"https?://|//cdn|<link\s+href=|<script\s+src=", re.I))
                self.assertIn("roles-editor-data", doc)
                self.assertIn("3.3V \u903b\u8f91 (3300/3600mV)", doc)
                self.assertIn("\u91c7\u7eb3\u63a8\u65ad\u5efa\u8bae", doc)
                self.assertIn("role-confirmations/1", doc)
                self.assertIn("导出 role_confirmations.json", doc)
                self.assertIn("--from-file role_confirmations.json", doc)

            m = re.search(r'<script type="application/json" id="roles-editor-data">(.*?)</script>', html_text, re.S)
            self.assertIsNotNone(m)
            assert m is not None
            embedded = json.loads(m.group(1))
            self.assertEqual(embedded["boards"][0]["board_id"], "icb")
            rows_by_cav = {r["cavity"]: r for r in embedded["boards"][0]["rows"]}
            self.assertEqual(rows_by_cav["5"]["inferred"]["suggested_voltage_nom_mv"], 3300)
            self.assertEqual(rows_by_cav["5"]["inferred"]["suggested_max_tolerant_mv"], 3600)
            self.assertEqual(rows_by_cav["2"]["inferred"]["suggested_voltage_nom_mv"], -5000)

    def test_confirmations_file_roundtrip_cli_mcp_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = tmp_dir / "ic_rails.kicad_net"
            net_path.write_text(_IC_AND_RAILS_KICAD_NET, encoding="utf-8")
            ws_dir = tmp_dir / "ws_imp"
            init_workspace_scaffold(ws_dir, host_specs=[f"icb={net_path}"])

            conf_doc = {
                "schema": SCHEMA_ROLE_CONFIRMATIONS_V1,
                "workspace_id": json.loads((ws_dir / "workspace.json").read_bytes())["workspace_id"],
                "exported_at": "2026-12-08T12:00:00Z",
                "generated_by": "roles_editor_html",
                "confirmations": [
                    {"board_id": "icb", "connector_ref": "J1", "pin": "2", "protocol": "PWR", "role": "source", "voltage_nom_mv": -5000, "max_tolerant_mv": -5500, "current_ma": 200, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "3", "protocol": "PWR", "role": "sink", "voltage_nom_mv": 12000, "max_tolerant_mv": 14000, "current_ma": 500, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "4", "protocol": "PWR", "role": "source", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 300, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "5", "protocol": "UART", "role": "tx", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "6", "protocol": "CAN", "role": "can_h", "voltage_nom_mv": 5000, "max_tolerant_mv": 5500, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "7", "protocol": "RS485", "role": "a", "voltage_nom_mv": 5000, "max_tolerant_mv": 5500, "confirmed": True},
                    {"board_id": "icb", "connector_ref": "J1", "pin": "8", "protocol": "GPIO", "role": "in", "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "confirmed": True},
                ],
            }
            cfile = tmp_dir / "confirmations.json"
            cfile.write_text(json.dumps(conf_doc, ensure_ascii=False), encoding="utf-8")

            items, extra = load_confirmations_file(cfile)
            self.assertEqual(len(items), 7)
            self.assertEqual(extra, {"workspace_id": conf_doc["workspace_id"]})

            # Negative-voltage confirmation via MCP using confirmations_file only (no confirmations array)
            mcp_res, mcp_err = _mcp_call("confirm_board_roles", {"workspace_path": str(ws_dir), "confirmations_file": str(cfile)})
            self.assertFalse(mcp_err, mcp_res)
            self.assertTrue(mcp_res["ready"] and mcp_res["workspace_bound"])
            ws_loaded = load_workspace_manifest(ws_dir / "workspace.json").workspace
            self.assertEqual(ws_loaded.get_board("icb").get_connector("J1").pin_map()["2"].electrical.voltage_nom_mv, -5000)

            # CLI handler round-trip with --from-file (Namespace(from_file=...)) on fresh copy
            ws_cli = tmp_dir / "ws_cli"
            init_workspace_scaffold(ws_cli, host_specs=[f"icb={net_path}"])
            conf_doc["workspace_id"] = json.loads((ws_cli / "workspace.json").read_bytes())["workspace_id"]
            cfile.write_text(json.dumps(conf_doc), encoding="utf-8")
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = _cmd_confirm_roles(argparse.Namespace(
                    workspace=str(ws_cli), board=None, roles_file=None, out=None,
                    no_bind_workspace=False, from_file=str(cfile), confirm_file=None,
                    confirm_json=None, pin=[], json=True,
                ))
            self.assertEqual(rc, EXIT_OK)
            self.assertTrue(strict_json_object(buf.getvalue(), "cli-from-file")["ready"])

            # Guard checks: wrong schema, forbidden auto key in file, empty file, protected path
            bad_schema = tmp_dir / "bad_schema.json"
            bad_schema.write_text(json.dumps({"schema": "role-confirmations/99", "confirmations": conf_doc["confirmations"]}), encoding="utf-8")
            with self.assertRaises(ConfirmationRequiredV2) as ctx_s:
                confirm_board_roles(workspace_path=ws_cli, confirmations_file=bad_schema)
            self.assertEqual(ctx_s.exception.issue.code, "CONFIRMATIONS_SCHEMA")

            bad_auto = tmp_dir / "bad_auto.json"
            bad_auto.write_text(json.dumps({"schema": SCHEMA_ROLE_CONFIRMATIONS_V1, "auto_confirm": True, "confirmations": conf_doc["confirmations"]}), encoding="utf-8")
            err_auto, is_err_auto = _mcp_call("confirm_board_roles", {"workspace_path": str(ws_cli), "confirmations_file": str(bad_auto)})
            self.assertTrue(is_err_auto)
            self.assertEqual(err_auto["error_code"], "AUTO_CONFIRM_FORBIDDEN")

            bad_empty = tmp_dir / "bad_empty.json"
            bad_empty.write_text(json.dumps({"schema": SCHEMA_ROLE_CONFIRMATIONS_V1, "confirmations": []}), encoding="utf-8")
            err_empty, is_err_empty = _mcp_call("confirm_board_roles", {"workspace_path": str(ws_cli), "confirmations_file": str(bad_empty)})
            self.assertTrue(is_err_empty)
            self.assertEqual(err_empty["error_code"], "EXPLICIT_CONFIRMATION_REQUIRED")

            err_prot, is_err_prot = _mcp_call("confirm_board_roles", {"roles_path": "fixtures/roles.csv", "confirmations_file": str(cfile)})
            self.assertTrue(is_err_prot)
            self.assertEqual(err_prot["error_code"], "PROTECTED_OUTPUT_DIR")


if __name__ == "__main__":
    unittest.main()
