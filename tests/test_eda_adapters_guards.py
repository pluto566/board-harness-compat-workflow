"""Regression & hardening tests for EDA adapters (.eprj3 copy, CORS, missing exe, UNKNOWN_PCB, scaffold ambiguity)."""

from __future__ import annotations

import functools
import http.client
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from harness.adapters import JlcedaV2Adapter
from harness.adapters.jlceda_export import (
    LcedaExportError,
    _copy_eprj_dir_to_temp,
    _CorsStaticHandler,
    _ThreadingCorsServer,
    export_jlceda_project,
    is_allowed_cors_origin,
    resolve_lceda_exe,
)
from harness.cli import EXIT_ERROR, EXIT_OK
from harness.evidence import init_workspace_scaffold
from harness.io_utils import ConfirmationRequiredV2, json_bytes, sha256_bytes, strict_json_object

ROOT = Path(__file__).resolve().parents[1]
MAIN_A_FIXTURE_EPRJ = ROOT / "fixtures" / "boards" / "mainA" / "mainA.eprj3"
MAIN_A_EXPORT = ROOT / "exports" / "mainA"


def _make_kicad_net(connectors: list[tuple[str, int]]) -> str:
    """Build a minimal KiCad S-expression netlist with named JST XH connectors."""
    comp_lines = [
        f'    (comp (ref "{ref}") (value "XH{pins}") (footprint "Connector_JST:JST_XH_B{pins}B-XH-A_1x{pins:02d}_P2.50mm_Vertical"))'
        for ref, pins in connectors
    ]
    comp_lines.append('    (comp (ref "U1") (value "MCU") (footprint "Package_QFP:LQFP-48"))')
    net_nodes: dict[str, list[str]] = {}
    mcu_pin = 1
    for ref, pins in connectors:
        for p in range(1, pins + 1):
            net_name = "GND" if p == 1 else ("+3V3" if p == 2 else f"/{ref}_SIG{p}")
            net_nodes.setdefault(net_name, []).append(f'(node (ref "{ref}") (pin "{p}"))')
            net_nodes[net_name].append(f'(node (ref "U1") (pin "{mcu_pin}"))')
            mcu_pin += 1
    net_lines = [
        f'    (net (code "{idx}") (name "{name}") {" ".join(nodes)})'
        for idx, (name, nodes) in enumerate(net_nodes.items(), start=1)
    ]
    return (
        '(export (version "E")\n'
        "  (components\n" + "\n".join(comp_lines) + "\n  )\n"
        "  (nets\n" + "\n".join(net_lines) + "\n  )\n)\n"
    )


class EprjCopyAndLimitsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-eda-copy-guards-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_copy_filters_essential_structure_and_excludes_junk_and_hidden_dirs(self) -> None:
        proj_dir = self.root / "repo_like_dir"
        proj_dir.mkdir()
        eprj = proj_dir / "demo.eprj3"
        eprj.write_text('{"name":"demo"}', encoding="utf-8")
        (proj_dir / "project.json").write_text('{"v":2}', encoding="utf-8")
        (proj_dir / "sch" / "Schematic1").mkdir(parents=True)
        (proj_dir / "sch" / "Schematic1" / "P1.esch2").write_text("sch-data", encoding="utf-8")
        (proj_dir / "sch" / "Schematic1" / "Schematic1.ecfg").write_text("cfg", encoding="utf-8")
        (proj_dir / "sch" / ".hidden_cache.tmp").write_text("skip-hidden", encoding="utf-8")
        (proj_dir / "sch" / "__pycache__").mkdir()
        (proj_dir / "sch" / "__pycache__" / "bad.pyc").write_bytes(b"\x00\x01")
        (proj_dir / "pcb").mkdir()
        (proj_dir / "pcb" / "PCB1.epcb2").write_text("pcb-data", encoding="utf-8")
        (proj_dir / "blob").mkdir()
        (proj_dir / "blob" / "a1b2c3d4").write_bytes(b"raw-blob")

        for junk_rel in (
            ".git/config", ".venv/Scripts/python.exe", ".hidden_dir/secret.txt",
            "node_modules/pkg/index.js", "__pycache__/mod.pyc", "build/artifact.bin",
            "dist/release.zip", "random_desktop_folder/movie.mkv",
        ):
            p = proj_dir / junk_rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("junk", encoding="utf-8")
        (proj_dir / "notes.txt").write_text("ignore-me", encoding="utf-8")
        (proj_dir / ".env").write_text("SECRET=1", encoding="utf-8")

        out_dir = proj_dir / "sch" / "nested_out"
        out_dir.mkdir(parents=True)
        (out_dir / "old_export.json").write_text("{}", encoding="utf-8")
        work_dir = self.root / "work"
        work_dir.mkdir()

        copied_eprj = _copy_eprj_dir_to_temp(eprj, work_dir, out_dir)
        copy_root = copied_eprj.parent
        self.assertEqual(copied_eprj, copy_root / "demo.eprj3")

        rel_files = sorted(p.relative_to(copy_root).as_posix() for p in copy_root.rglob("*") if p.is_file())
        self.assertEqual(rel_files, [
            "blob/a1b2c3d4", "demo.eprj3", "pcb/PCB1.epcb2", "project.json",
            "sch/Schematic1/P1.esch2", "sch/Schematic1/Schematic1.ecfg",
        ])
        for excluded in (".git", ".venv", ".hidden_dir", "node_modules", "__pycache__", "build", "dist", "random_desktop_folder", "notes.txt", ".env"):
            self.assertFalse((copy_root / excluded).exists(), f"{excluded} must not be copied")
        self.assertFalse((copy_root / "sch" / "nested_out").exists())

    def test_copy_real_fixture_mainA_preserves_all_project_files(self) -> None:
        work_dir = self.root / "work_real"
        work_dir.mkdir()
        copied = _copy_eprj_dir_to_temp(MAIN_A_FIXTURE_EPRJ, work_dir, self.root / "out_real")
        copy_root = copied.parent
        self.assertTrue((copy_root / "mainA.eprj3").is_file())
        self.assertTrue((copy_root / "pcb" / "PCB1.epcb2").is_file())
        self.assertTrue((copy_root / "sch" / "Schematic1" / "P1.esch2").is_file())
        self.assertTrue((copy_root / "sch" / "Schematic1" / "Schematic1.ecfg").is_file())

    def test_copy_enforces_file_count_and_total_bytes_limits(self) -> None:
        proj_dir = self.root / "big_proj"
        (proj_dir / "sch").mkdir(parents=True)
        eprj = proj_dir / "big.eprj3"
        eprj.write_text("{}", encoding="utf-8")
        for idx in range(5):
            (proj_dir / "sch" / f"P{idx}.esch2").write_bytes(b"X" * 32)

        work_files = self.root / "work_files"
        work_files.mkdir()
        with self.assertRaises(LcedaExportError) as fc_ctx:
            _copy_eprj_dir_to_temp(eprj, work_files, self.root / "out1", max_files=3, max_bytes=1024 * 1024)
        self.assertEqual(fc_ctx.exception.code, "EPRJ_COPY_LIMIT_EXCEEDED")
        self.assertEqual(fc_ctx.exception.details["reason"], "file_count_limit_exceeded")
        self.assertEqual(fc_ctx.exception.details["max_files"], 3)
        self.assertGreater(fc_ctx.exception.details["file_count"], 3)
        self.assertFalse((work_files / "project_copy").exists())

        work_bytes = self.root / "work_bytes"
        work_bytes.mkdir()
        with self.assertRaises(LcedaExportError) as byte_ctx:
            _copy_eprj_dir_to_temp(eprj, work_bytes, self.root / "out2", max_files=100, max_bytes=64)
        self.assertEqual(byte_ctx.exception.code, "EPRJ_COPY_LIMIT_EXCEEDED")
        self.assertEqual(byte_ctx.exception.details["reason"], "total_bytes_limit_exceeded")
        self.assertEqual(byte_ctx.exception.details["max_bytes"], 64)
        self.assertGreater(byte_ctx.exception.details["total_bytes"], 64)
        self.assertFalse((work_bytes / "project_copy").exists())

        # End-to-end export_jlceda_project fails before launching CLI and cleans temp dir.
        fake_exe = self.root / "lceda-pro.exe"
        fake_exe.write_text("stub", encoding="utf-8")
        with (
            mock.patch("harness.adapters.jlceda_export_helpers.DEFAULT_MAX_EPRJ_COPY_FILES", 2),
            mock.patch("harness.adapters.jlceda_export.DEFAULT_MAX_EPRJ_COPY_FILES", 2),
            mock.patch("harness.adapters.jlceda_export._capture_command") as cli_mock,
        ):
            with self.assertRaises(LcedaExportError) as e2e_ctx:
                export_jlceda_project(eprj, self.root / "out_e2e", lceda_exe=fake_exe)
            self.assertEqual(e2e_ctx.exception.code, "EPRJ_COPY_LIMIT_EXCEEDED")
            cli_mock.assert_not_called()


class CorsAndMissingClientTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-eda-cors-cli-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_cors_origin_validator_matrix_and_live_http_headers(self) -> None:
        allowed_origins = (
            "http://localhost", "http://localhost:3000", "https://localhost:8443",
            "http://127.0.0.1", "http://127.0.0.1:5173", "https://127.0.0.1:9443",
            "http://[::1]", "http://[::1]:8080", "https://[::1]:8443",
            "https://pro.lceda.cn", "https://lceda.cn", "https://cdn.pro.lceda.cn",
            "https://pro.easyeda.com", "https://easyeda.com",
        )
        blocked_origins: tuple[str | None, ...] = (
            None, "", "*", "null", "file://",
            "https://evil.example", "https://pro.lceda.cn.evil.com", "https://notlceda.cn",
            "http://pro.lceda.cn", "http://easyeda.com", "http://127.0.0.1.evil.com",
            "http://192.168.1.5:8080", "http://127.0.0.1:8080/path", "http://127.0.0.1@evil.com",
            "http://127.0.0.1:", "http://localhost\r\nX-Inject: 1",
        )
        for origin in allowed_origins:
            with self.subTest(allowed=origin):
                self.assertTrue(is_allowed_cors_origin(origin))
        for origin in blocked_origins:
            with self.subTest(blocked=origin):
                self.assertFalse(is_allowed_cors_origin(origin))

        sample = self.root / "board.epro2"
        sample.write_bytes(b"epro2-payload")
        handler = functools.partial(_CorsStaticHandler, directory=str(self.root))
        httpd = _ThreadingCorsServer(("127.0.0.1", 0), handler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def _request(method: str, origin: str | None) -> tuple[int, dict[str, str], bytes]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    hdrs = {"Origin": origin} if origin is not None else {}
                    conn.request(method, "/board.epro2", headers=hdrs)
                    resp = conn.getresponse()
                    body = resp.read()
                    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
                finally:
                    conn.close()

            # No Origin -> 200 without wildcard ACAO
            st, hdrs, body = _request("GET", None)
            self.assertEqual((st, body), (200, b"epro2-payload"))
            self.assertNotIn("access-control-allow-origin", hdrs)
            self.assertEqual(hdrs.get("vary"), "Origin")

            # Allowed Origins -> echo exact Origin (never '*')
            for ok_origin in ("http://127.0.0.1:5173", "http://[::1]:8080", "https://pro.lceda.cn"):
                st_get, hdrs_get, _ = _request("GET", ok_origin)
                self.assertEqual(st_get, 200)
                self.assertEqual(hdrs_get.get("access-control-allow-origin"), ok_origin)
                st_opt, hdrs_opt, _ = _request("OPTIONS", ok_origin)
                self.assertEqual(st_opt, 204)
                self.assertEqual(hdrs_opt.get("access-control-allow-origin"), ok_origin)

            # Disallowed Origins -> no ACAO on GET, 403 without ACAO on OPTIONS
            for bad_origin in ("https://evil.example", "https://pro.lceda.cn.evil.com", "http://pro.lceda.cn"):
                st_get, hdrs_get, _ = _request("GET", bad_origin)
                self.assertEqual(st_get, 200)
                self.assertNotIn("access-control-allow-origin", hdrs_get)
                st_opt, hdrs_opt, _ = _request("OPTIONS", bad_origin)
                self.assertEqual(st_opt, 403)
                self.assertNotIn("access-control-allow-origin", hdrs_opt)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_missing_lceda_pro_structured_diagnostics_and_cli_output(self) -> None:
        probed = (self.root / "JLCEDA Pro" / "lceda-pro.exe", self.root / "EasyEDA Pro" / "lceda-pro.exe")
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("shutil.which", return_value=None),
            mock.patch("harness.adapters.jlceda_export._default_lceda_candidates", return_value=probed),
        ):
            os.environ.pop("LCEDA_PRO", None)
            with self.assertRaises(LcedaExportError) as ctx:
                resolve_lceda_exe(None)

        err = ctx.exception
        self.assertEqual(err.code, "LCEDA_EXE_NOT_FOUND")
        self.assertEqual(err.details["reason"], "missing_lceda_pro_executable")
        self.assertEqual(err.details["probed_paths"], [str(p) for p in probed])
        self.assertIn("env:LCEDA_PRO", err.details["checked_sources"])
        self.assertTrue(err.details["install_guide"])
        self.assertIn("lceda.cn/page/download", err.details["install_url"])
        err_text = str(err)
        self.assertIn("缺失原因", err_text)
        self.assertIn("已探测路径", err_text)
        self.assertIn("安装与配置指引", err_text)
        self.assertIn("LCEDA_PRO", err_text)
        self.assertIn("--lceda-exe", err_text)
        self.assertEqual(err.to_dict()["code"], "LCEDA_EXE_NOT_FOUND")

        # Subprocess CLI verification with explicit UTF-8 encoding
        eprj = self.root / "cold.eprj3"
        eprj.write_text("{}", encoding="utf-8")
        missing_exe = self.root / "missing_dir" / "lceda-pro.exe"
        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "harness", "export-jlceda", str(eprj),
                "--out", str(self.root / "out_cold"), "--lceda-exe", str(missing_exe), "--json",
            ],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(proc.returncode, EXIT_ERROR, proc.stderr)
        payload = strict_json_object(proc.stdout, "cli-missing-lceda")
        self.assertFalse(payload["ok"])
        self.assertIn("缺失原因", payload["error"])
        self.assertIn("安装与配置指引", payload["error"])
        self.assertIn(str(missing_exe), payload["error"])


class UnknownPcbAndScaffoldAmbiguityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-eda-pcb-scaffold-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def _write_v2_export(self, *, multi_pcb: bool, pcb_pad_net: str = "+3V3") -> tuple[Path, Path]:
        net_bytes = (
            "PROTEL NETLIST 2.0\n"
            "[\nDESIGNATOR\nJ1\nFOOTPRINT\nJST_XH_B4B-XH-A\nPARTTYPE\nB4B-XH-A\n*\n]\n"
            "(\n+3V3\nJ1-1 J1-1 Passive\n)\n"
        ).encode("utf-8")
        net_path = self.root / "board.net"
        net_path.write_bytes(net_bytes)
        pcb_boards: list[dict[str, Any]] = [
            {
                "uuid": "pcb-main-01",
                "name": "MainPCB",
                "schematicUuid": "sch-1",
                "components": [
                    {
                        "designator": "J1", "footprint": "JST_XH_B4B-XH-A",
                        "layer": 1, "rotation": 0, "x": 0, "y": 0,
                        "pads": [{"padNumber": "1", "net": pcb_pad_net, "x": 0, "y": 0}],
                    }
                ],
            }
        ]
        if multi_pcb:
            pcb_boards.append({"uuid": "pcb-aux-02", "name": "AuxPCB", "schematicUuid": "sch-1", "components": []})
        doc = {
            "schema": "board-export/2",
            "errors": [],
            "schematicPages": [{"uuid": "pg1", "name": "P1", "parentSchematicUuid": "sch-1"}],
            "pcbs": [{"uuid": b["uuid"], "name": b["name"]} for b in pcb_boards],
            "capture": {"editorVersion": "4.2.0"},
            "protel2": {"name": "board.net", "size": len(net_bytes), "sha256": sha256_bytes(net_bytes), "schematicUuid": "sch-1"},
            "schComponents": [
                {
                    "schematicUuid": "sch-1", "sheetUuid": "pg1", "sheetName": "P1",
                    "designator": "J1", "name": "XH4", "footprint": "JST_XH_B4B-XH-A",
                    "pins": [{"pinNumber": "1", "pinName": "VCC", "noConnected": False}],
                }
            ],
            "pcbBoards": pcb_boards,
        }
        exp_path = self.root / "export.json"
        exp_path.write_bytes(json_bytes(doc))
        return exp_path, net_path

    def test_jlceda_v2_unknown_pcb_fails_closed_and_lists_available_pcbs(self) -> None:
        adapter = JlcedaV2Adapter()
        exp_multi, net_path = self._write_v2_export(multi_pcb=True, pcb_pad_net="BAD_NET")

        # Nonexistent pcb_name must raise UNKNOWN_PCB (never silently bypass PCB pad cross-check)
        with self.assertRaises(ConfirmationRequiredV2) as ctx_name:
            adapter.parse_graph(exp_multi, board_id="b1", netlist_path=net_path, pcb_name="GhostPCB")
        self.assertEqual(ctx_name.exception.issue.code, "UNKNOWN_PCB")
        self.assertIn("MainPCB", ctx_name.exception.issue.detail)
        self.assertIn("pcb-main-01", ctx_name.exception.issue.detail)
        self.assertIn("AuxPCB", ctx_name.exception.issue.detail)
        self.assertIn("pcb-aux-02", ctx_name.exception.issue.detail)
        self.assertTrue(any("MainPCB" in s for s in ctx_name.exception.issue.suggestions))

        # Nonexistent pcb_uuid
        with self.assertRaises(ConfirmationRequiredV2) as ctx_uuid:
            adapter.parse_graph(exp_multi, board_id="b1", netlist_path=net_path, pcb_uuid="pcb-does-not-exist")
        self.assertEqual(ctx_uuid.exception.issue.code, "UNKNOWN_PCB")
        self.assertIn("AuxPCB", ctx_uuid.exception.issue.detail)

        # Mismatched pcb_name + pcb_uuid pair
        with self.assertRaises(ConfirmationRequiredV2) as ctx_combo:
            adapter.parse_graph(exp_multi, board_id="b1", netlist_path=net_path, pcb_name="MainPCB", pcb_uuid="pcb-aux-02")
        self.assertEqual(ctx_combo.exception.issue.code, "UNKNOWN_PCB")

        # Single-PCB V2 with intentional pad net mismatch: wrong pcb_name must fail closed with UNKNOWN_PCB
        exp_single, net_single = self._write_v2_export(multi_pcb=False, pcb_pad_net="WRONG_PAD_NET")
        with self.assertRaises(ConfirmationRequiredV2) as ctx_single:
            adapter.parse_graph(exp_single, board_id="b1", netlist_path=net_single, pcb_name="NoSuchSingle")
        self.assertEqual(ctx_single.exception.issue.code, "UNKNOWN_PCB")
        self.assertIn("MainPCB", ctx_single.exception.issue.detail)

        # Confirm real MainPCB still triggers NET_MISMATCH
        with self.assertRaises(ConfirmationRequiredV2) as ctx_mismatch:
            adapter.parse_graph(exp_single, board_id="b1", netlist_path=net_single, pcb_name="MainPCB")
        self.assertEqual(ctx_mismatch.exception.issue.code, "NET_MISMATCH")

        # V1 board-export/1 also rejects unknown pcb_name and accepts real PCB1
        with self.assertRaises(ConfirmationRequiredV2) as ctx_v1:
            adapter.parse_graph(MAIN_A_EXPORT, board_id="mainA", pcb_name="NoSuchV1Pcb")
        self.assertEqual(ctx_v1.exception.issue.code, "UNKNOWN_PCB")
        self.assertIn("PCB1", ctx_v1.exception.issue.detail)
        ok_v1 = adapter.parse_graph(MAIN_A_EXPORT, board_id="mainA", pcb_name="PCB1")
        self.assertEqual(ok_v1.pcb_name, "PCB1")

    def test_scaffold_warns_on_ambiguous_same_pin_count_connector_pairs(self) -> None:
        host_two_4p = self.root / "host_two_4p.kicad_net"
        host_two_4p.write_text(_make_kicad_net([("J1", 4), ("J2", 4)]), encoding="utf-8")
        target_one_4p = self.root / "target_one_4p.kicad_net"
        target_one_4p.write_text(_make_kicad_net([("J1", 4)]), encoding="utf-8")
        out_ambig = self.root / "ws_ambig"

        summary = init_workspace_scaffold(
            out_ambig,
            host_specs=[f"main={host_two_4p}"],
            target_specs=[f"sub={target_one_4p}"],
            harness_id="H_AMB",
        )
        self.assertTrue(summary["ok"])
        harness_doc = strict_json_object((out_ambig / "harness_H_AMB.json").read_bytes(), "harness-ambig")
        self.assertEqual(harness_doc["ends"][0]["connector_ref"], "J1")
        self.assertEqual(harness_doc["ends"][1]["connector_ref"], "J1")
        pair_warns = [m for m in summary["pending_confirmations"] if "多个同引脚数连接器候选" in m]
        self.assertEqual(len(pair_warns), 1, summary["pending_confirmations"])
        self.assertIn("J1<->J1(4pin)", pair_warns[0])
        self.assertIn("J2<->J1(4pin)", pair_warns[0])

        # Target-side ambiguity (1 host 4p vs 2 target 4p) via CLI subprocess with UTF-8 encoding
        host_one_4p = self.root / "host_one_4p.kicad_net"
        host_one_4p.write_text(_make_kicad_net([("J1", 4)]), encoding="utf-8")
        target_two_4p = self.root / "target_two_4p.kicad_net"
        target_two_4p.write_text(_make_kicad_net([("J1", 4), ("J2", 4)]), encoding="utf-8")
        out_cli = self.root / "ws_ambig_cli"
        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "harness", "workspace", "init",
                "--out-dir", str(out_cli), "--host", f"main={host_one_4p}",
                "--target", f"sub={target_two_4p}", "--harness-id", "H_CLI", "--json",
            ],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
        cli_sum = strict_json_object(proc.stdout, "cli-ws-ambig")
        cli_warns = [m for m in cli_sum["pending_confirmations"] if "多个同引脚数连接器候选" in m]
        self.assertEqual(len(cli_warns), 1, cli_sum["pending_confirmations"])
        self.assertIn("J1<->J1(4pin)", cli_warns[0])
        self.assertIn("J1<->J2(4pin)", cli_warns[0])

        # Unique same-pin-count match (host 6p + 4p vs target 4p) must NOT emit multi-pair ambiguity warning
        host_6p_4p = self.root / "host_6p_4p.kicad_net"
        host_6p_4p.write_text(_make_kicad_net([("J1", 6), ("J2", 4)]), encoding="utf-8")
        out_unique = self.root / "ws_unique"
        unique_sum = init_workspace_scaffold(
            out_unique,
            host_specs=[f"main={host_6p_4p}"],
            target_specs=[f"sub={target_one_4p}"],
            harness_id="H_UNIQ",
        )
        unique_pair_warns = [m for m in unique_sum["pending_confirmations"] if "多个同引脚数连接器候选" in m]
        self.assertEqual(unique_pair_warns, [])


if __name__ == "__main__":
    unittest.main()
