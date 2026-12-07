"""Tests for extended MCP tools (6-10), client config generator, --doctor, and pyproject.toml."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from harness.cli.cmd_mcp import _cmd_mcp
from harness.mcp_config import SUPPORTED_CLIENTS, build_all_client_configs, build_client_config, run_mcp_doctor
from harness.mcp_server import serve_stdio

ROOT = Path(__file__).resolve().parents[1]


def _call_mcp(tool_name: str, arguments: dict[str, object]) -> tuple[dict[str, object], bool]:
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}}
    stdin = io.BytesIO(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
    stdout = io.BytesIO()
    rc = serve_stdio(stdin=stdin, stdout=stdout)
    assert rc == 0
    resp = json.loads(stdout.getvalue().decode("utf-8").splitlines()[0])
    res = resp["result"]
    return json.loads(res["content"][0]["text"]), bool(res.get("isError", False))


class MCPExtendedToolsTests(unittest.TestCase):
    def test_compat_matrix_and_fleet_cover(self) -> None:
        mat, is_err = _call_mcp("compat_matrix", {"scenario": "fleet_set_cover_matrix", "repin": False})
        self.assertFalse(is_err)
        self.assertGreater(mat["cell_count"], 0)
        self.assertGreater(mat["s0_count"], 0)
        self.assertIn("summary_markdown", mat)

        mat_m1, is_err_m1 = _call_mcp("compat_matrix", {"case_path": "cases/case02_repin.json", "repin": True})
        self.assertFalse(is_err_m1)
        self.assertTrue(any(c["verdict"] == "REPIN" and c["after_compatible"] for c in mat_m1["cells"]))

        fl_raw, fl_err = _call_mcp("fleet_cover", {"scenario": "fleet_set_cover_matrix", "avoid_s0_mismating": False})
        self.assertFalse(fl_err)
        self.assertTrue(fl_raw["feasible"])
        self.assertGreater(len(fl_raw["fleet_cover"]["s0_mismating_pairs"]), 0)

        fl_safe, fl_safe_err = _call_mcp("fleet_cover", {"scenario": "fleet_set_cover_matrix", "avoid_s0_mismating": True})
        self.assertFalse(fl_safe_err)
        self.assertFalse(fl_safe["feasible"])
        self.assertIn("防 S0 误插过滤", fl_safe["fleet_cover"]["reason"])

    def test_dialog_step_full_flow_and_safety_guards(self) -> None:
        # 1. Write-protection blocks protected orders_root
        blocked, b_err = _call_mcp(
            "dialog_step",
            {"action": "start", "order_id": "ORD-BLK", "orders_root": "cases/orders", "text": "我要兼容 subB1"},
        )
        self.assertTrue(b_err)
        self.assertEqual(blocked["error_code"], "PROTECTED_OUTPUT_DIR")

        with tempfile.TemporaryDirectory() as tmp:
            orders_root = str(Path(tmp) / "orders")
            report_dir = str(Path(tmp) / "report_out")

            s1, e1 = _call_mcp(
                "dialog_step",
                {"action": "start", "order_id": "ORD-MCP-1", "orders_root": orders_root, "text": "我要兼容 subB1"},
            )
            self.assertFalse(e1)
            self.assertIsNone(s1["confirmation_digest"])
            self.assertFalse(s1["record"]["checklist"]["is_complete"])

            s2, e2 = _call_mcp(
                "dialog_step",
                {
                    "action": "resume",
                    "order_id": "ORD-MCP-1",
                    "orders_root": orders_root,
                    "from_rev": "r001",
                    "patches": [
                        {
                            "op": "set",
                            "field": "targets",
                            "value": [{"board_id": "subB1", "connector_ref": "J1", "end_id": "B", "requirement": "required", "compat_group": "default"}],
                        },
                        {"op": "set", "field": "candidate_harnesses", "value": ["H01"]},
                        {"op": "set", "field": "movable_ends", "value": ["B"]},
                        {"op": "set", "field": "allow_repin", "value": True},
                    ],
                },
            )
            self.assertFalse(e2)
            digest = s2["confirmation_digest"]
            self.assertIsInstance(digest, str)
            self.assertTrue(s2["record"]["checklist"]["is_complete"])

            w1, ew = _call_mcp(
                "dialog_step",
                {
                    "action": "whatif",
                    "order_id": "ORD-MCP-1",
                    "orders_root": orders_root,
                    "from_rev": "r002",
                    "scenarios": [
                        {"name": "try_h02", "patches": [{"op": "set", "field": "candidate_harnesses", "value": ["H02"]}]},
                        {"name": "lock_b2", "patches": [{"op": "add", "field": "locks", "value": {"kind": "physical", "end_id": "B", "connector_ref": None, "cavities": ["2"]}}]},
                    ],
                },
            )
            self.assertFalse(ew)
            by_sc = {row["name"]: row for row in w1["comparison"]["scenarios"]}
            self.assertEqual(by_sc["try_h02"]["outcome"]["verdict"], "PASS")
            self.assertEqual(by_sc["lock_b2"]["outcome"]["verdict"], "UNSAT")

            # Confirm with wrong digest must fail
            bad_c, bad_ce = _call_mcp(
                "dialog_step",
                {
                    "action": "confirm",
                    "order_id": "ORD-MCP-1",
                    "orders_root": orders_root,
                    "from_rev": "r002",
                    "approve_digest": "0" * 64,
                },
            )
            self.assertTrue(bad_ce)
            self.assertEqual(bad_c["error_code"], "DIALOG_ERROR")

            # Confirm with simulated recheck failure must fail
            from harness.cli.common import solve_and_recheck as real_solve

            def _bad_recheck(ws, order, cand_dir=None, *, backend="stdlib_exact"):
                sr, rp = real_solve(ws, order, cand_dir, backend=backend)
                return sr, replace(rp, passed=False, detail="forced recheck fail")

            with patch("harness.mcp_tools_ext.solve_and_recheck", side_effect=_bad_recheck):
                rc_fail, rc_err = _call_mcp(
                    "dialog_step",
                    {
                        "action": "confirm",
                        "order_id": "ORD-MCP-1",
                        "orders_root": orders_root,
                        "from_rev": "r002",
                        "approve_digest": digest,
                    },
                )
            self.assertTrue(rc_err)
            self.assertEqual(rc_fail["error_code"], "RECHECK_FAILED")

            # Valid confirm with matching digest and report_dir export
            ok_c, ok_ce = _call_mcp(
                "dialog_step",
                {
                    "action": "confirm",
                    "order_id": "ORD-MCP-1",
                    "orders_root": orders_root,
                    "from_rev": "r002",
                    "approve_digest": digest,
                    "report_dir": report_dir,
                },
            )
            self.assertFalse(ok_ce)
            self.assertEqual(ok_c["verdict"], "REPIN")
            self.assertTrue((Path(report_dir) / "candidate.json").is_file())

    def test_import_continuity_with_candidate_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bundle_dir = tmp_dir / "repin_bundle"
            rep, rep_err = _call_mcp(
                "generate_report",
                {"out_dir": str(bundle_dir), "case_path": "cases/case02_repin.json"},
            )
            self.assertFalse(rep_err)
            self.assertEqual(rep["verdict"], "REPIN")

            cand_path = bundle_dir / "candidate.json"
            cand_data = json.loads(cand_path.read_text(encoding="utf-8"))
            # Build matching measured continuity receipt from the repinned topology
            pairs = []
            for cond in cand_data["topology"]["conductors"]:
                active = [t for t in cond["terminals"] if not t.get("parked")]
                if len(active) == 2:
                    pairs.append(
                        {
                            "end_a": active[0]["end_id"],
                            "cavity_a": active[0]["cavity_id"],
                            "end_b": active[1]["end_id"],
                            "cavity_b": active[1]["cavity_id"],
                            "passed": True,
                            "resistance_mohm": 120,
                        }
                    )
            receipt_path = tmp_dir / "receipt.json"
            receipt_path.write_text(
                json.dumps(
                    {
                        "schema": "continuity-receipt/1",
                        "harness_id": cand_data["harness_id"],
                        "measurement_id": "BENCH-REPIN-001",
                        "measured_at": "2026-12-06T12:00:00Z",
                        "operator": "qa",
                        "instrument": "DMM-4W",
                        "max_resistance_mohm": 2000,
                        "pairs": pairs,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Protected out_path parent must be rejected
            prot, prot_err = _call_mcp(
                "import_continuity",
                {"receipt_path": str(receipt_path), "candidate_path": str(cand_path), "out_path": "fixtures/ws.json"},
            )
            self.assertTrue(prot_err)
            self.assertEqual(prot["error_code"], "PROTECTED_OUTPUT_DIR")

            # Valid import with candidate_path upgrades REPIN topology to measured
            out_ws = tmp_dir / "updated_ws.json"
            imp, imp_err = _call_mcp(
                "import_continuity",
                {"receipt_path": str(receipt_path), "candidate_path": str(cand_path), "out_path": str(out_ws)},
            )
            self.assertFalse(imp_err, imp)
            self.assertTrue(imp["imported"])
            self.assertTrue(imp["candidate_applied"])
            self.assertTrue(imp["all_passed"])
            self.assertEqual(imp["continuity_status"], "measured")
            self.assertTrue(out_ws.is_file())

            # Snapshot mismatch on candidate must fail
            bad_cand = tmp_dir / "bad_cand.json"
            cand_data["snapshot_id"] = "0" * 64
            bad_cand.write_text(json.dumps(cand_data), encoding="utf-8")
            mis, mis_err = _call_mcp(
                "import_continuity",
                {"receipt_path": str(receipt_path), "candidate_path": str(bad_cand)},
            )
            self.assertTrue(mis_err)
            self.assertEqual(mis["error_code"], "SNAPSHOT_MISMATCH")

    def test_export_jlceda_write_protection_and_mocked_dispatch(self) -> None:
        blk, blk_err = _call_mcp(
            "export_jlceda",
            {"project_path": "exports/mainA", "out_dir": "exports/bad_target"},
        )
        self.assertTrue(blk_err)
        self.assertEqual(blk["error_code"], "PROTECTED_OUTPUT_DIR")

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "eda_out"
            fake_ret = {"ok": True, "out_dir": str(out_dir), "pcbs": ["PCB1"]}
            with patch("harness.mcp_tools_ext.export_jlceda_project", return_value=fake_ret) as mock_exp:
                res, is_err = _call_mcp(
                    "export_jlceda",
                    {"project_path": "exports/mainA", "out_dir": str(out_dir), "board": "PCB1"},
                )
            self.assertFalse(is_err)
            self.assertTrue(res["ok"])
            self.assertEqual(mock_exp.call_args.args[1], out_dir.resolve())


class MCPConfigDoctorAndPackagingTests(unittest.TestCase):
    def test_client_configs_doctor_and_pyproject(self) -> None:
        self.assertEqual(len(SUPPORTED_CLIENTS), 10)
        for domestic in ("dsh", "workbuddy", "kimi", "zcode", "minimax"):
            self.assertIn(domestic, SUPPORTED_CLIENTS)
        for intl in ("claude-code", "codex", "cursor", "antigravity", "cline"):
            self.assertIn(intl, SUPPORTED_CLIENTS)
        all_cfgs = build_all_client_configs()
        self.assertEqual(tuple(all_cfgs.keys()), SUPPORTED_CLIENTS)
        for client, cfg in all_cfgs.items():
            self.assertEqual(cfg["env"]["PYTHONUTF8"], "1", client)
            self.assertEqual(Path(cfg["env"]["PYTHONPATH"]).resolve(), ROOT.resolve(), client)
            if client == "codex":
                parsed_toml = tomllib.loads(cfg["rendered"])
                self.assertIn("mcp_servers", parsed_toml)
            else:
                parsed_json = json.loads(cfg["rendered"])
                self.assertIn("mcpServers", parsed_json)

        doc = run_mcp_doctor()
        self.assertTrue(doc["ok"], doc)
        self.assertEqual(doc["tool_count"], 11)
        self.assertEqual(doc["total_checks"], 17)
        self.assertEqual(doc["passed_count"], doc["total_checks"])
        self.assertIn("11 个确定性工具", all_cfgs["workbuddy"]["notes"])

        # cmd_mcp compatibility with --doctor & --print-config
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc_doc = _cmd_mcp(argparse.Namespace(doctor=True, print_config=None, json=True))
        self.assertEqual(rc_doc, 0)
        self.assertTrue(json.loads(buf.getvalue())["ok"])

        buf_cfg = io.StringIO()
        with patch("sys.stdout", buf_cfg):
            rc_cfg = _cmd_mcp(argparse.Namespace(doctor=False, print_config="all", json=True))
        self.assertEqual(rc_cfg, 0)
        self.assertEqual(set(json.loads(buf_cfg.getvalue()).keys()), set(SUPPORTED_CLIENTS))

        # Subprocess CLI entrypoints on harness.mcp_server
        p_doc = subprocess.run(
            [sys.executable, "-B", "-m", "harness.mcp_server", "--doctor", "--json"],
            capture_output=True, cwd=str(ROOT), timeout=30, check=False,
        )
        self.assertEqual(p_doc.returncode, 0, p_doc.stderr.decode("utf-8", errors="replace"))
        self.assertTrue(json.loads(p_doc.stdout.decode("utf-8"))["ok"])

        p_cfg = subprocess.run(
            [sys.executable, "-B", "-m", "harness.mcp_server", "--print-config", "claude-code", "--json"],
            capture_output=True, cwd=str(ROOT), timeout=30, check=False,
        )
        self.assertEqual(p_cfg.returncode, 0, p_cfg.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(json.loads(p_cfg.stdout.decode("utf-8"))["client"], "claude-code")

        # Validate PEP 621 pyproject.toml
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["project"]["dependencies"], [])
        self.assertEqual(pyproject["project"]["requires-python"], ">=3.12")
        self.assertEqual(pyproject["project"]["scripts"]["harness"], "harness.cli:main")
        self.assertEqual(pyproject["project"]["scripts"]["harness-mcp"], "harness.mcp_server:main")


if __name__ == "__main__":
    unittest.main()
