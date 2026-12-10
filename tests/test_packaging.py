"""Unit tests for wheel packaging, resource loading, and non-source fallback behavior."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import tempfile
import tomllib
import unittest
from importlib import resources
from pathlib import Path
from unittest import mock

from harness import mcp_tools
from harness.adapters.jlceda_export import locate_export_script
from harness.cli import EXIT_OK, cmd_review
from harness.io_utils import sha256_bytes, strict_json_object
from harness.reporting import sop_html, viewer_html
from tools import lceda as tools_lceda

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_pyproject_package_data_and_zero_deps(self) -> None:
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["dependencies"], [])
        self.assertEqual(
            data["tool"]["setuptools"]["packages"]["find"]["include"],
            ["harness", "harness.*", "cases.benchmarks"],
        )
        pkg_data = data["tool"]["setuptools"]["package-data"]
        self.assertEqual(pkg_data["harness.reporting.templates"], ["*.html", "*.css", "*.js"])
        self.assertEqual(pkg_data["harness.adapters.assets"], ["*.js"])
        self.assertEqual(pkg_data["cases.benchmarks"], ["verified_eda.json"])

    def test_packaged_export_script_matches_tools_sha256(self) -> None:
        tools_js = ROOT / "tools" / "export_board_v2.js"
        pkg_js = ROOT / "harness" / "adapters" / "assets" / "export_board_v2.js"
        self.assertTrue(tools_js.is_file())
        self.assertTrue(pkg_js.is_file())
        self.assertEqual(sha256_bytes(pkg_js.read_bytes()), sha256_bytes(tools_js.read_bytes()))
        located = locate_export_script()
        self.assertEqual(located, pkg_js.resolve())

    def test_no_hardcoded_personal_lceda_path_in_active_code(self) -> None:
        forbidden = (
            "E:\\" + "lceda-pro",
            "E:/" + "lceda-pro",
        )
        hits: list[str] = []
        for directory in (ROOT / "harness", ROOT / "tools"):
            for py_file in sorted(directory.rglob("*.py")):
                if "__pycache__" in py_file.parts:
                    continue
                text = py_file.read_text(encoding="utf-8")
                for needle in forbidden:
                    if needle in text:
                        hits.append(f"{py_file.relative_to(ROOT).as_posix()}: {needle}")
        self.assertEqual(hits, [], f"Hardcoded personal path found: {hits}")

    def test_importlib_resources_templates_and_assets_accessible(self) -> None:
        tmpl_root = resources.files("harness.reporting.templates")
        for fname in (
            "wiring_viewer.html",
            "wiring_viewer.css",
            "wiring_viewer.js",
            "rework_sop.css",
            "rework_sop.js",
        ):
            self.assertTrue(tmpl_root.joinpath(fname).is_file(), f"Missing template {fname}")
        self.assertIn("<html", viewer_html._load_template("wiring_viewer.html").lower())
        self.assertTrue(len(sop_html._load_template("rework_sop.css").strip()) > 0)
        self.assertTrue(resources.files("harness.adapters.assets").joinpath("export_board_v2.js").is_file())

    def test_tools_lceda_exe_path_precedence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test-tools-lceda-") as tmp:
            root = Path(tmp)
            env_exe = root / "env.exe"
            path_exe = root / "path.exe"
            cand_exe = root / "cand.exe"
            for p in (env_exe, path_exe, cand_exe):
                p.write_text("stub", encoding="utf-8")

            with (
                mock.patch.dict(os.environ, {"LCEDA_PRO": str(env_exe)}, clear=False),
                mock.patch("shutil.which", return_value=str(path_exe)),
                mock.patch("tools.lceda._default_candidates", return_value=(cand_exe,)),
            ):
                self.assertEqual(tools_lceda.exe_path(), str(env_exe.resolve()))

            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch("shutil.which", return_value=str(path_exe)),
                mock.patch("tools.lceda._default_candidates", return_value=(cand_exe,)),
            ):
                os.environ.pop("LCEDA_PRO", None)
                self.assertEqual(tools_lceda.exe_path(), str(path_exe.resolve()))

            with (
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch("shutil.which", return_value=None),
                mock.patch("tools.lceda._default_candidates", return_value=(cand_exe,)),
            ):
                os.environ.pop("LCEDA_PRO", None)
                self.assertEqual(tools_lceda.exe_path(), str(cand_exe.resolve()))

    def test_non_source_mcp_tools_without_cases_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test-nosrc-mcp-") as tmp:
            empty_root = Path(tmp)
            out_dir = empty_root / "out_report"
            with (
                mock.patch.object(mcp_tools, "REPO_ROOT", empty_root),
                contextlib.chdir(empty_root),
            ):
                listed = mcp_tools.tool_list_scenarios({})
                self.assertFalse(listed["m1_cases_available"])
                self.assertEqual(listed["m1_cases"], [])
                self.assertTrue(listed["m1_cases_notice"])
                self.assertEqual(listed["counts"], {"m1_real_eda": 0, "synthetic_benchmark": 5, "total": 5})

                rev_payload, rev_err = mcp_tools.dispatch_tool(
                    "review_harness",
                    {"scenario": "industrial_16pin_mixed", "case_path": "cases/case01_reuse.json"},
                )
                self.assertTrue(rev_err)
                self.assertFalse(rev_payload["ok"])
                self.assertEqual(rev_payload["error_code"], "REVIEW_INPUT_ERROR")
                self.assertIn("list_scenarios", rev_payload["error"])

                rev_m1_payload, _ = mcp_tools.dispatch_tool(
                    "review_harness",
                    {"case_path": "cases/case01_reuse.json"},
                )
                self.assertIsInstance(rev_m1_payload, dict)

                rep_payload, rep_err = mcp_tools.dispatch_tool(
                    "generate_report",
                    {"out_dir": str(out_dir), "scenario": "industrial_16pin_mixed", "case_path": "cases/case01_reuse.json"},
                )
                self.assertTrue(rep_err)
                self.assertFalse(rep_payload["ok"])
                self.assertEqual(rep_payload["error_code"], "REPORT_INPUT_ERROR")
                self.assertIn("list_scenarios", rep_payload["error"])

                ok_rep, ok_err = mcp_tools.dispatch_tool(
                    "generate_report",
                    {"out_dir": str(out_dir), "scenario": "industrial_16pin_mixed"},
                )
                self.assertFalse(ok_err, ok_rep)
                self.assertTrue(ok_rep["exported"])
                self.assertTrue((out_dir / "wiring_viewer.html").is_file())
                self.assertTrue((out_dir / "rework_sop.html").is_file())

    def test_cmd_benchmark_non_source_mode_runs_synthetic_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test-nosrc-bench-") as tmp:
            empty_root = Path(tmp)
            with (
                mock.patch.object(cmd_review, "REPO_ROOT", empty_root),
                contextlib.chdir(empty_root),
            ):
                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    rc_json = cmd_review._cmd_benchmark(argparse.Namespace(out_dir=None, json=True))
                self.assertEqual(rc_json, EXIT_OK)
                data = strict_json_object(buf_json.getvalue(), "nosrc-bench-json")
                self.assertTrue(data["all_passed"])
                self.assertFalse(data["m1_cases_available"])
                self.assertEqual(data["count"], 5)

                buf_txt = io.StringIO()
                with contextlib.redirect_stdout(buf_txt):
                    rc_txt = cmd_review._cmd_benchmark(argparse.Namespace(out_dir=None, json=False))
                self.assertEqual(rc_txt, EXIT_OK)
                txt = buf_txt.getvalue()
                self.assertIn("5/5", txt)
                self.assertIn("合成基准", txt)

    def test_mcp_retired_snapshot_input_requires_v2_workspace(self) -> None:
        payload, is_error = mcp_tools.dispatch_tool(
            "review_harness",
            {"case_path": "cases/case02_repin.json", "v1_snapshot": "runs/eda01"},
        )
        self.assertFalse(is_error)
        self.assertEqual(payload["verdict"], "NEEDS_CONFIRMATION")
        self.assertEqual(payload["issues"][0]["code"], "UNSUPPORTED_SNAPSHOT")


if __name__ == "__main__":
    unittest.main()
