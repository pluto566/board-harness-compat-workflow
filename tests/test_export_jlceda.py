"""Mocked offline unit tests for `export-jlceda` CLI and JLCEDA Pro headless exporter."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from harness.adapters import JlcedaV2Adapter
from harness.adapters.jlceda_export import (
    LcedaExportError,
    export_jlceda_project,
    resolve_lceda_exe,
)
from harness.cli import EXIT_ERROR, EXIT_OK, main
from harness.io_utils import sha256_bytes, strict_json_object


def _sample_board_export_payload(
    protel2_bytes: bytes,
    *,
    pcb_name: str = "MainBoard",
    sch_netlist_name: str = "netlist",
) -> dict[str, Any]:
    return {
        "schema": "board-export/2",
        "errors": [],
        "project": {"name": "MockProject", "uuid": "proj-uuid-1"},
        "schematicPages": [{"uuid": "page-1", "name": "P1", "parentSchematicUuid": "sch-1"}],
        "pcbs": [{"uuid": "pcb-1", "name": pcb_name}],
        "capture": {
            "runId": None,
            "client": True,
            "editorVersion": "4.1.126",
            "schematicTabs": [],
            "pcbTabs": [],
            "boards": [{"uuid": "b-1", "projectUuid": "proj-uuid-1", "schematicUuid": "sch-1", "pcbUuid": "pcb-1"}],
        },
        "schComponents": [
            {
                "schematicUuid": "sch-1",
                "sheetUuid": "page-1",
                "sheetName": "P1",
                "primitiveId": "comp-j1",
                "designator": "J1",
                "name": "Header4",
                "footprint": "HDR-1x4",
                "x": 100,
                "y": 100,
                "rotation": 0,
                "value": "Header4",
                "mpn": "HDR4",
                "lcsc": "C12345",
                "manufacturer": "Generic",
                "addIntoBom": True,
                "convertToPcb": True,
                "dnp": False,
                "pins": [
                    {"pinNumber": "1", "pinName": "VCC", "x": 100, "y": 100, "noConnected": False, "pinType": "Passive"},
                    {"pinNumber": "2", "pinName": "GND", "x": 100, "y": 110, "noConnected": False, "pinType": "Passive"},
                ],
            }
        ],
        "schNetlistSchematicUuid": "sch-1",
        "schNetlistJson": json.dumps(
            {
                "components": {
                    "comp-j1": {
                        "props": {"Designator": "J1"},
                        "pinInfoMap": {
                            "1": {"number": "1", "net": "+3V3"},
                            "2": {"number": "2", "net": "GND"},
                        },
                    }
                }
            }
        ),
        "protel2": {
            "name": f"{sch_netlist_name}.net",
            "size": len(protel2_bytes),
            "sha256": sha256_bytes(protel2_bytes),
            "saved": True,
            "schematicUuid": "sch-1",
        },
        "pcbBoards": [
            {
                "uuid": "pcb-1",
                "name": pcb_name,
                "schematicUuid": "sch-1",
                "schNetlistJson": None,
                "components": [
                    {
                        "primitiveId": "pcb-j1",
                        "designator": "J1",
                        "name": "Header4",
                        "footprint": "HDR-1x4",
                        "layer": 1,
                        "x": 100,
                        "y": 100,
                        "rotation": 0,
                        "pads": [
                            {"padNumber": "1", "net": "+3V3", "x": 100, "y": 100, "layer": 1},
                            {"padNumber": "2", "net": "GND", "x": 100, "y": 110, "layer": 1},
                        ],
                    }
                ],
            }
        ],
        "finishedAt": "2026-12-06T00:00:00.000Z",
    }


def _sample_protel2_bytes() -> bytes:
    text = "\n".join(
        [
            "PROTEL NETLIST 2.0",
            "[",
            "DESIGNATOR",
            "J1",
            "FOOTPRINT",
            "HDR-1x4",
            "PARTTYPE",
            "Header4",
            "*",
            "]",
            "(",
            "+3V3",
            "J1-1 J1-1 Passive",
            ")",
            "(",
            "GND",
            "J1-2 J1-2 Passive",
            ")",
        ]
    ) + "\n"
    return text.encode("utf-8")


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        rc = main(argv)
    return rc, stdout_buf.getvalue(), stderr_buf.getvalue()


class _FakeLcedaDriver:
    """Simulated lceda-pro CLI runner recording invocations and exercising real HTTP CORS server."""

    def __init__(
        self,
        *,
        expected_epro2_bytes: bytes | None = None,
        fallback_on_first_import: bool = True,
        fail_export: bool = False,
        fail_close: bool = False,
    ) -> None:
        self.expected_epro2_bytes = expected_epro2_bytes
        self.fallback_on_first_import = fallback_on_first_import
        self.fail_export = fail_export
        self.fail_close = fail_close
        self.calls: list[list[str]] = []
        self.closed_sessions: list[str] = []
        self.opened_paths: list[str] = []
        self.import_file_types: list[str] = []
        self.export_args_seen: list[dict[str, Any]] = []
        self.cors_headers_seen: list[str | None] = []
        self._session_seq = 0
        self._import_attempts = 0

    def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        args = command[1:]
        sub = args[0]

        if sub == "open":
            self._session_seq += 1
            sid = f"sess-{self._session_seq}"
            if "--path" in args:
                p_idx = args.index("--path") + 1
                self.opened_paths.append(args[p_idx])
                return self._ok(command, {"sessionId": sid, "path": args[p_idx], "headless": True})
            return self._ok(command, {"sessionId": sid, "headless": True})

        if sub == "session" and args[1] == "close":
            sid = args[args.index("--session") + 1]
            self.closed_sessions.append(sid)
            if self.fail_close:
                return self._err(command, "close failed")
            return self._ok(command, {"sessionId": sid, "status": "closed"})

        if sub == "invoke":
            code_file = Path(args[args.index("--code-file") + 1])
            ext_uuid = args[args.index("--ext-uuid") + 1]
            assert ext_uuid == "eda", f"Expected --ext-uuid eda, got {ext_uuid}"
            raw_args = args[args.index("--args") + 1]
            invoke_args = json.loads(raw_args)

            if "eprj3Folder" in invoke_args:
                self._import_attempts += 1
                self.import_file_types.append(invoke_args["fileType"])
                with urllib.request.urlopen(invoke_args["url"], timeout=5) as resp:
                    fetched = resp.read()
                    self.cors_headers_seen.append(resp.headers.get("Access-Control-Allow-Origin"))
                if self.expected_epro2_bytes is not None:
                    assert fetched == self.expected_epro2_bytes
                if self.fallback_on_first_import and self._import_attempts == 1:
                    return self._ok(command, {"imported": False})
                eprj_dir = Path(invoke_args["eprj3Folder"])
                eprj_file = eprj_dir / "unpacked_proj.eprj3"
                eprj_file.write_text("{}", encoding="utf-8")
                return self._ok(command, {"imported": True, "path": eprj_file.as_posix()})

            # Project export invoke (tools/export_board_v2.js)
            assert code_file.name == "export_board_v2.js"
            self.export_args_seen.append(invoke_args)
            if self.fail_export:
                return self._err(command, "simulated export failure")

            protel_bytes = _sample_protel2_bytes()
            net_path = Path(invoke_args["protel2Path"])
            net_path.parent.mkdir(parents=True, exist_ok=True)
            net_path.write_bytes(protel_bytes)
            pcb_name = invoke_args.get("pcbName") or "MainBoard"
            payload = _sample_board_export_payload(
                protel_bytes,
                pcb_name=pcb_name,
                sch_netlist_name=invoke_args["netlistName"],
            )
            return self._ok(command, payload)

        raise AssertionError(f"Unexpected command: {command}")

    @staticmethod
    def _ok(command: list[str], value: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"ok": True, "value": value}, ensure_ascii=False),
            stderr="",
        )

    @staticmethod
    def _err(command: list[str], message: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            stdout=json.dumps({"ok": False, "error": message}, ensure_ascii=False),
            stderr="",
        )


class ExportJlcedaTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-export-jlceda-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.fake_exe = self.root / "bin" / "lceda-pro.exe"
        self.fake_exe.parent.mkdir(parents=True, exist_ok=True)
        self.fake_exe.write_text("stub", encoding="utf-8")

    def test_resolve_lceda_exe_precedence(self) -> None:
        env_exe = self.root / "env_lceda.exe"
        env_exe.write_text("env", encoding="utf-8")
        cli_exe = self.root / "cli_lceda.exe"
        cli_exe.write_text("cli", encoding="utf-8")
        path_exe = self.root / "path_lceda.exe"
        path_exe.write_text("path", encoding="utf-8")
        cand_exe = self.root / "cand_lceda.exe"
        cand_exe.write_text("cand", encoding="utf-8")

        with (
            mock.patch.dict(os.environ, {"LCEDA_PRO": str(env_exe)}, clear=False),
            mock.patch("shutil.which", return_value=str(path_exe)),
            mock.patch("harness.adapters.jlceda_export._default_lceda_candidates", return_value=(cand_exe,)),
        ):
            self.assertEqual(resolve_lceda_exe(cli_exe), str(cli_exe.resolve()))
            self.assertEqual(resolve_lceda_exe(None), str(env_exe.resolve()))

        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("shutil.which", return_value=str(path_exe)),
            mock.patch("harness.adapters.jlceda_export._default_lceda_candidates", return_value=(cand_exe,)),
        ):
            os.environ.pop("LCEDA_PRO", None)
            self.assertEqual(resolve_lceda_exe(None), str(path_exe.resolve()))

        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("shutil.which", return_value=None),
            mock.patch("harness.adapters.jlceda_export._default_lceda_candidates", return_value=(cand_exe,)),
        ):
            os.environ.pop("LCEDA_PRO", None)
            self.assertEqual(resolve_lceda_exe(None), str(cand_exe.resolve()))

        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("shutil.which", return_value=None),
            mock.patch(
                "harness.adapters.jlceda_export._default_lceda_candidates",
                return_value=(self.root / "missing-cand.exe",),
            ),
        ):
            os.environ.pop("LCEDA_PRO", None)
            with self.assertRaises(LcedaExportError):
                resolve_lceda_exe(None)

        with self.assertRaises(LcedaExportError):
            resolve_lceda_exe(self.root / "does-not-exist.exe")

    def test_epro2_export_with_fallback_and_adapter_load(self) -> None:
        src_epro2 = self.root / "sample board.epro2"
        epro2_bytes = b"PK\x03\x04dummy-epro2-archive-bytes"
        src_epro2.write_bytes(epro2_bytes)
        out_dir = self.root / "out_epro2"

        driver = _FakeLcedaDriver(expected_epro2_bytes=epro2_bytes, fallback_on_first_import=True)
        seen_work_dirs: list[Path] = []
        orig_mkdtemp = tempfile.mkdtemp

        def _track_mkdtemp(*args: Any, **kwargs: Any) -> str:
            d = orig_mkdtemp(*args, **kwargs)
            seen_work_dirs.append(Path(d))
            return d

        with (
            mock.patch("harness.adapters.jlceda_export._capture_command", side_effect=driver),
            mock.patch("harness.adapters.jlceda_export.tempfile.mkdtemp", side_effect=_track_mkdtemp),
        ):
            rc, out, err = _run_cli(
                [
                    "export-jlceda",
                    str(src_epro2),
                    "--out",
                    str(out_dir),
                    "--lceda-exe",
                    str(self.fake_exe),
                    "--json",
                ]
            )

        self.assertEqual(rc, EXIT_OK, err)
        payload = strict_json_object(out, "export-epro2")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["project_kind"], "epro2")
        self.assertEqual(payload["file_type_used"], "EasyEDA Pro")
        self.assertEqual(driver.import_file_types, ["JLCEDA Pro", "EasyEDA Pro"])
        self.assertEqual(driver.cors_headers_seen, ["*", "*"])
        self.assertEqual(driver.closed_sessions, ["sess-1", "sess-2"])
        self.assertEqual(len(seen_work_dirs), 1)
        self.assertFalse(seen_work_dirs[0].exists())

        export_json = out_dir / "export.json"
        net_file = out_dir / "sample board.net"
        sums_file = out_dir / "SHA256SUMS"
        self.assertTrue(export_json.is_file())
        self.assertTrue(net_file.is_file())
        self.assertTrue(sums_file.is_file())
        expected_sums = (
            f"{sha256_bytes(export_json.read_bytes())}  export.json\n"
            f"{sha256_bytes(net_file.read_bytes())}  {net_file.name}\n"
        )
        self.assertEqual(sums_file.read_text(encoding="utf-8"), expected_sums)

        graph = JlcedaV2Adapter().parse_graph(out_dir, board_id="sample_board")
        self.assertEqual(graph.board_id, "sample_board")
        self.assertIn("J1", graph.components)
        self.assertEqual(graph.net_by_pin[("J1", "1")], "+3V3")
        self.assertEqual(graph.net_by_pin[("J1", "2")], "GND")

    def test_eprj3_dir_and_board_flag_and_keep_temp(self) -> None:
        proj_dir = self.root / "my_proj"
        proj_dir.mkdir()
        (proj_dir / "my_proj.eprj3").write_text('{"v":3}', encoding="utf-8")
        (proj_dir / "notes.txt").write_text("do-not-touch", encoding="utf-8")
        out_dir = self.root / "out_eprj3"

        driver = _FakeLcedaDriver()
        temp_dirs_to_clean: list[Path] = []
        try:
            with mock.patch("harness.adapters.jlceda_export._capture_command", side_effect=driver):
                rc, out, err = _run_cli(
                    [
                        "export-jlceda",
                        str(proj_dir),
                        "--out",
                        str(out_dir),
                        "--board",
                        "SubCarrier",
                        "--lceda-exe",
                        str(self.fake_exe),
                        "--keep-temp",
                        "--json",
                    ]
                )

            self.assertEqual(rc, EXIT_OK, err)
            payload = strict_json_object(out, "export-eprj3")
            self.assertEqual(payload["project_kind"], "eprj")
            self.assertEqual(payload["board"], "SubCarrier")
            self.assertIsNotNone(payload["temp_dir"])
            temp_path = Path(payload["temp_dir"]).resolve()
            temp_dirs_to_clean.append(temp_path)
            self.assertTrue(temp_path.is_dir())

            # Source project was NOT opened directly; the temp copy was opened instead.
            self.assertEqual(len(driver.opened_paths), 1)
            opened = Path(driver.opened_paths[0]).resolve()
            self.assertTrue(opened.is_relative_to(temp_path))
            self.assertFalse(opened.is_relative_to(proj_dir.resolve()))
            self.assertEqual(driver.export_args_seen[0]["pcbName"], "SubCarrier")
            self.assertEqual(driver.closed_sessions, ["sess-1"])

            graph = JlcedaV2Adapter().parse_graph(out_dir, board_id="carrier", pcb_name="SubCarrier")
            self.assertEqual(graph.pcb_name, "SubCarrier")
            self.assertIn("J1", graph.components)
        finally:
            for d in temp_dirs_to_clean:
                shutil.rmtree(d, ignore_errors=True)

    def test_finally_closes_session_and_cleans_temp_without_swallowing_original_error(self) -> None:
        src_eprj = self.root / "fail_proj" / "fail_proj.eprj3"
        src_eprj.parent.mkdir()
        src_eprj.write_text("{}", encoding="utf-8")
        out_dir = self.root / "out_fail"

        driver = _FakeLcedaDriver(fail_export=True, fail_close=True)
        seen_work_dirs: list[Path] = []
        orig_mkdtemp = tempfile.mkdtemp

        def _track_mkdtemp(*args: Any, **kwargs: Any) -> str:
            d = orig_mkdtemp(*args, **kwargs)
            seen_work_dirs.append(Path(d))
            return d

        with (
            mock.patch("harness.adapters.jlceda_export._capture_command", side_effect=driver),
            mock.patch("harness.adapters.jlceda_export.tempfile.mkdtemp", side_effect=_track_mkdtemp),
        ):
            with self.assertRaises(LcedaExportError) as ctx:
                export_jlceda_project(src_eprj, out_dir, lceda_exe=self.fake_exe)

        self.assertIn("simulated export failure", str(ctx.exception))
        self.assertEqual(driver.closed_sessions, ["sess-1"])
        self.assertEqual(len(seen_work_dirs), 1)
        self.assertFalse(seen_work_dirs[0].exists())

        # Also verify CLI boundary maps LcedaExportError to EXIT_ERROR (2) with JSON error envelope.
        driver_cli = _FakeLcedaDriver(fail_export=True, fail_close=False)
        with mock.patch("harness.adapters.jlceda_export._capture_command", side_effect=driver_cli):
            rc, out, err = _run_cli(
                [
                    "export-jlceda",
                    str(src_eprj),
                    "--out",
                    str(out_dir),
                    "--lceda-exe",
                    str(self.fake_exe),
                    "--json",
                ]
            )
        self.assertEqual(rc, EXIT_ERROR)
        self.assertEqual(err, "")
        err_obj = strict_json_object(out, "export-fail-json")
        self.assertFalse(err_obj["ok"])
        self.assertEqual(err_obj["error_code"], "LCEDA_EXPORT_ERROR")
        self.assertIn("simulated export failure", err_obj["error"])

    def test_text_output_and_invalid_inputs(self) -> None:
        # Non-JSON success output
        src_eprj = self.root / "plain" / "plain.eprj3"
        src_eprj.parent.mkdir()
        src_eprj.write_text("{}", encoding="utf-8")
        out_dir = self.root / "out_plain"
        driver = _FakeLcedaDriver()
        with mock.patch("harness.adapters.jlceda_export._capture_command", side_effect=driver):
            rc, out, err = _run_cli(
                ["export-jlceda", str(src_eprj), "--out", str(out_dir), "--lceda-exe", str(self.fake_exe)]
            )
        self.assertEqual(rc, EXIT_OK, err)
        self.assertIn("[EXPORT OK]", out)
        self.assertIn("SHA256SUMS", out)

        # Missing project path -> EXIT_ERROR
        rc_missing, out_missing, _ = _run_cli(
            ["export-jlceda", str(self.root / "nonexistent.epro2"), "--out", str(out_dir), "--json"]
        )
        self.assertEqual(rc_missing, EXIT_ERROR)
        self.assertEqual(strict_json_object(out_missing, "missing")["error_code"], "FileNotFoundError")

        # Ambiguous directory with 2 .eprj* files -> EXIT_ERROR
        ambig_dir = self.root / "ambig"
        ambig_dir.mkdir()
        (ambig_dir / "a.eprj2").write_text("{}", encoding="utf-8")
        (ambig_dir / "b.eprj3").write_text("{}", encoding="utf-8")
        rc_ambig, out_ambig, _ = _run_cli(["export-jlceda", str(ambig_dir), "--out", str(out_dir), "--json"])
        self.assertEqual(rc_ambig, EXIT_ERROR)
        self.assertEqual(strict_json_object(out_ambig, "ambig")["error_code"], "ValueError")


if __name__ == "__main__":
    unittest.main()
