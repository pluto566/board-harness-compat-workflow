"""Unit and real-subprocess integration tests for the pure-stdlib MCP stdio server."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from harness.io_utils import sha256_bytes
from harness.mcp_server import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    serve_stdio,
)

ROOT = Path(__file__).resolve().parents[1]


def _encode_ndjson(messages: list[dict[str, object]]) -> bytes:
    return b"".join(json.dumps(m, ensure_ascii=False).encode("utf-8") + b"\n" for m in messages)


def _decode_ndjson(raw: bytes) -> list[dict[str, object]]:
    return [json.loads(line.decode("utf-8")) for line in raw.splitlines() if line.strip()]


def _encode_content_length(messages: list[dict[str, object]]) -> bytes:
    chunks: list[bytes] = []
    for msg in messages:
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        chunks.append(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    return b"".join(chunks)


def _decode_content_length(raw: bytes) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    pos = 0
    while pos < len(raw):
        sep_idx = raw.find(b"\r\n\r\n", pos)
        if sep_idx == -1:
            raise AssertionError(f"Missing CRLF header terminator at offset {pos}: {raw[pos:]!r}")
        header_block = raw[pos:sep_idx].decode("ascii")
        length = None
        for line in header_block.split("\r\n"):
            name, _, val = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(val.strip())
        if length is None:
            raise AssertionError(f"Missing Content-Length header in: {header_block!r}")
        body_start = sep_idx + 4
        body_end = body_start + length
        body = raw[body_start:body_end]
        if len(body) != length:
            raise AssertionError(f"Expected {length} bytes, got {len(body)}")
        out.append(json.loads(body.decode("utf-8")))
        pos = body_end
    return out


def _tool_payload(resp: dict[str, object]) -> dict[str, object]:
    result = resp["result"]
    assert isinstance(result, dict)
    text = result["content"][0]["text"]
    return json.loads(text)


class MCPServerMemoryTests(unittest.TestCase):
    """In-memory stream tests covering NDJSON, Content-Length, all 5 tools, and error guards."""

    def _run_ndjson(self, messages: list[dict[str, object]]) -> list[dict[str, object]]:
        stdin = io.BytesIO(_encode_ndjson(messages))
        stdout = io.BytesIO()
        rc = serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(rc, 0)
        return _decode_ndjson(stdout.getvalue())

    def _run_cl(self, messages: list[dict[str, object]]) -> list[dict[str, object]]:
        stdin = io.BytesIO(_encode_content_length(messages))
        stdout = io.BytesIO()
        rc = serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(rc, 0)
        return _decode_content_length(stdout.getvalue())

    def test_handshake_ping_tools_list_ndjson_and_content_length(self) -> None:
        msgs: list[dict[str, object]] = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/templates/list"},
            {"jsonrpc": "2.0", "id": 6, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 7, "method": "logging/setLevel", "params": {"level": "info"}},
        ]
        expected_tools = [
            "list_scenarios",
            "review_harness",
            "check_mating",
            "resolve_connector_view",
            "generate_report",
            "compat_matrix",
            "fleet_cover",
            "dialog_step",
            "import_continuity",
            "export_jlceda",
            "register_connector",
            "draft_connector_from_eda",
            "workspace_init",
            "diff_boards",
            "confirm_board_roles",
        ]
        for label, runner in (("ndjson", self._run_ndjson), ("content_length", self._run_cl)):
            with self.subTest(framing=label):
                resps = runner(msgs)
                self.assertEqual([r["id"] for r in resps], [1, 2, 3, 4, 5, 6, 7])
                init_res = resps[0]["result"]
                self.assertEqual(init_res["protocolVersion"], PROTOCOL_VERSION)
                self.assertEqual(init_res["capabilities"], {"tools": {}})
                self.assertIn("name", init_res["serverInfo"])
                self.assertEqual(resps[1]["result"], {})
                tools = resps[2]["result"]["tools"]
                self.assertEqual([t["name"] for t in tools], expected_tools)
                for tool in tools:
                    ann = tool.get("annotations")
                    self.assertIsInstance(ann, dict, f"Missing annotations on {tool['name']}")
                    self.assertTrue({"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}.issubset(ann))
                self.assertEqual(resps[3]["result"], {"resources": []})
                self.assertEqual(resps[4]["result"], {"resourceTemplates": []})
                self.assertEqual(resps[5]["result"], {"prompts": []})
                self.assertEqual(resps[6]["result"], {})

    def test_protocol_version_negotiation_and_fallback(self) -> None:
        for req_ver in SUPPORTED_PROTOCOL_VERSIONS:
            with self.subTest(protocolVersion=req_ver):
                resps = self._run_ndjson(
                    [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": req_ver}}]
                )
                self.assertEqual(resps[0]["result"]["protocolVersion"], req_ver)

        fallback = self._run_ndjson(
            [{"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}]
        )
        self.assertEqual(fallback[0]["result"]["protocolVersion"], PROTOCOL_VERSION)

    def test_list_scenarios_tool(self) -> None:
        resps = self._run_ndjson(
            [{"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "list_scenarios", "arguments": {}}}]
        )
        self.assertFalse(resps[0]["result"]["isError"])
        data = _tool_payload(resps[0])
        self.assertEqual(data["counts"]["m1_real_eda"], 3)
        self.assertEqual(data["counts"]["synthetic_benchmark"], 5)
        self.assertEqual(data["counts"]["total"], 8)
        self.assertTrue(all(item["evidence_tier"] == "eda_verified" for item in data["m1_cases"]))
        self.assertTrue(all(item["evidence_tier"] == "synthetic_benchmark" for item in data["synthetic_benchmarks"]))

    def test_review_harness_four_verdicts_and_recheck_guard(self) -> None:
        resps = self._run_ndjson(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "review_harness", "arguments": {"case_path": "cases/case01_reuse.json"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "review_harness", "arguments": {"case_path": "cases/case02_repin.json"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "review_harness", "arguments": {"case_path": "cases/case03_unsat.json"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "review_harness", "arguments": {"order_text": "我要兼容 subB1，用 H01"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "review_harness", "arguments": {"scenario": "industrial_16pin_mixed"}},
                },
            ]
        )
        p1 = _tool_payload(resps[0])
        self.assertEqual(p1["verdict"], "PASS")
        self.assertTrue(p1["recheck_proof"]["passed"])
        self.assertEqual(p1["evidence_tier"], "eda_verified")
        self.assertIn("PASS", p1["summary_markdown"])

        p2 = _tool_payload(resps[1])
        self.assertEqual(p2["verdict"], "REPIN")
        self.assertEqual(p2["solve_result"]["solutions"][0]["moved_terminals"], 2)
        self.assertTrue(p2["recheck_proof"]["passed"])

        p3 = _tool_payload(resps[2])
        self.assertEqual(p3["verdict"], "UNSAT")
        self.assertTrue(p3["recheck_proof"]["passed"])
        self.assertTrue(p3["recheck_proof"]["hall_verified"])

        p4 = _tool_payload(resps[3])
        self.assertFalse(resps[3]["result"]["isError"])
        self.assertEqual(p4["verdict"], "NEEDS_CONFIRMATION")
        self.assertFalse(p4["checklist"]["is_complete"])

        p5 = _tool_payload(resps[4])
        self.assertEqual(p5["verdict"], "REPIN")
        self.assertEqual(p5["evidence_tier"], "synthetic_benchmark")
        self.assertTrue(p5["recheck_proof"]["passed"])

        # Recheck failure must block pass-through even if solver returned a candidate
        from harness.cli.common import solve_and_recheck as real_solve_and_recheck

        def _fake_failed_recheck(ws, order, candidate_dir=None, *, backend="stdlib_exact"):
            solve_res, real_proof = real_solve_and_recheck(ws, order, candidate_dir, backend=backend)
            bad_proof = replace(real_proof, passed=False, detail="simulated independent recheck failure")
            return solve_res, bad_proof

        with patch("harness.mcp_tools.solve_and_recheck", side_effect=_fake_failed_recheck):
            blocked = self._run_ndjson(
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": "review_harness", "arguments": {"case_path": "cases/case01_reuse.json"}},
                    }
                ]
            )
        self.assertTrue(blocked[0]["result"]["isError"])
        err_payload = _tool_payload(blocked[0])
        self.assertEqual(err_payload["error_code"], "RECHECK_FAILED")

    def test_check_mating_and_resolve_connector_view(self) -> None:
        resps = self._run_ndjson(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "check_mating", "arguments": {"header": "B4B-XH-A", "housing": "XHP-4"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "check_mating", "arguments": {"header": "B4B-XH-A", "housing": "PHR-4"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "resolve_connector_view",
                        "arguments": {
                            "part": "B4B-XH-A",
                            "face": "mounting_surface",
                            "key_orientation": "boss_right",
                            "position": 1,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "resolve_connector_view",
                        "arguments": {
                            "part": "HDR-1X4",
                            "face": "mounting_surface",
                            "key_orientation": "boss_right",
                            "position": 1,
                        },
                    },
                },
            ]
        )
        m_ok = _tool_payload(resps[0])
        self.assertTrue(m_ok["compatible"])
        self.assertIsInstance(m_ok["warnings"], list)

        m_bad = _tool_payload(resps[1])
        self.assertFalse(m_bad["compatible"])

        v_ok = _tool_payload(resps[2])
        self.assertTrue(v_ok["resolved"])
        self.assertFalse(v_ok["ambiguous_orientation"])
        self.assertEqual(v_ok["cavity_id"], "4")

        v_sym = _tool_payload(resps[3])
        self.assertFalse(resps[3]["result"]["isError"])
        self.assertFalse(v_sym["resolved"])
        self.assertTrue(v_sym["ambiguous_orientation"])

    def test_generate_report_write_protection_and_atomic_export(self) -> None:
        protected_targets = [
            "fixtures",
            "exports",
            "pintable",
            "eval",
            "cases",
            "cases/sub_report",
            "evidence",
            "evidence/sub_report",
            "harness",
            "tools",
            "tests",
            "docs",
            ".",
            str(ROOT / "cases" / "nested"),
            str(ROOT / "evidence" / "nested"),
        ]
        reqs = [
            {
                "jsonrpc": "2.0",
                "id": idx + 1,
                "method": "tools/call",
                "params": {
                    "name": "generate_report",
                    "arguments": {"out_dir": target, "case_path": "cases/case02_repin.json"},
                },
            }
            for idx, target in enumerate(protected_targets)
        ]
        resps = self._run_ndjson(reqs)
        for resp, target in zip(resps, protected_targets):
            self.assertTrue(resp["result"]["isError"], f"Expected write protection for {target}")
            err = _tool_payload(resp)
            self.assertEqual(err["error_code"], "PROTECTED_OUTPUT_DIR")
        self.assertFalse((ROOT / "cases" / "sub_report").exists())
        self.assertFalse((ROOT / "cases" / "nested").exists())
        self.assertFalse((ROOT / "evidence" / "sub_report").exists())
        self.assertFalse((ROOT / "evidence" / "nested").exists())

        # Direct validate_output_dir check for evidence/ write protection
        from harness.mcp_tools import ToolExecutionError, validate_output_dir

        for ev_target in ("evidence", "evidence/tmp_out", str(ROOT / "evidence" / "boards" / "hack")):
            with self.assertRaises(ToolExecutionError) as ev_ctx:
                validate_output_dir(ev_target)
            self.assertEqual(ev_ctx.exception.error_code, "PROTECTED_OUTPUT_DIR")
            self.assertEqual(ev_ctx.exception.extra.get("protected_dir"), "evidence")

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "bundle_out"
            ok_resps = self._run_ndjson(
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 100,
                        "method": "tools/call",
                        "params": {
                            "name": "generate_report",
                            "arguments": {"out_dir": str(out_dir), "case_path": "cases/case02_repin.json"},
                        },
                    }
                ]
            )
            self.assertFalse(ok_resps[0]["result"]["isError"])
            summary = _tool_payload(ok_resps[0])
            self.assertTrue(summary["exported"])
            self.assertEqual(summary["verdict"], "REPIN")
            for fname, meta in summary["files"].items():
                fpath = out_dir / fname
                self.assertTrue(fpath.is_file(), f"Missing exported file {fname}")
                self.assertEqual(sha256_bytes(fpath.read_bytes()), meta["sha256"])
            self.assertTrue((out_dir / "candidate.json").is_file())

    def test_invalid_json_and_unknown_tool_errors(self) -> None:
        # 1. Invalid JSON line (NDJSON) + unknown method + unknown tool
        raw_in = (
            b"{not valid json}\n"
            + _encode_ndjson(
                [
                    {"jsonrpc": "2.0", "id": 1, "method": "unknown/method"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
                ]
            )
        )
        stdout = io.BytesIO()
        rc = serve_stdio(stdin=io.BytesIO(raw_in), stdout=stdout)
        self.assertEqual(rc, 0)
        resps = _decode_ndjson(stdout.getvalue())
        self.assertEqual(len(resps), 3)
        self.assertEqual(resps[0]["error"]["code"], JSONRPC_PARSE_ERROR)
        self.assertEqual(resps[1]["error"]["code"], JSONRPC_METHOD_NOT_FOUND)
        self.assertEqual(resps[2]["error"]["code"], JSONRPC_INVALID_PARAMS)

        # 2. Content-Length framing with Content-Type header + StringIO support
        cl_body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
        cl_raw = f"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\nContent-Length: {len(cl_body)}\r\n\r\n".encode("ascii") + cl_body
        out_cl = io.BytesIO()
        serve_stdio(stdin=io.BytesIO(cl_raw), stdout=out_cl)
        parsed_cl = _decode_content_length(out_cl.getvalue())
        self.assertEqual(parsed_cl, [{"jsonrpc": "2.0", "id": 7, "result": {}}])

        str_in = io.StringIO('{"jsonrpc":"2.0","id":8,"method":"ping"}\n')
        str_out = io.StringIO()
        serve_stdio(stdin=str_in, stdout=str_out)
        self.assertEqual(json.loads(str_out.getvalue().strip()), {"jsonrpc": "2.0", "id": 8, "result": {}})


class MCPServerSubprocessTests(unittest.TestCase):
    """Real subprocess smoke tests for `python -B -m harness mcp` and `harness.mcp_server`."""

    def test_subprocess_cli_mcp_ndjson(self) -> None:
        msgs: list[dict[str, object]] = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_scenarios", "arguments": {}}},
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "review_harness", "arguments": {"case_path": "cases/case02_repin.json"}},
            },
        ]
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "harness", "mcp"],
            input=_encode_ndjson(msgs),
            capture_output=True,
            cwd=str(ROOT),
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        resps = _decode_ndjson(proc.stdout)
        self.assertEqual([r["id"] for r in resps], [1, 2, 3, 4, 5])
        self.assertEqual(resps[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(_tool_payload(resps[3])["counts"]["total"], 8)
        self.assertEqual(_tool_payload(resps[4])["verdict"], "REPIN")

    def test_subprocess_cli_mcp_content_length_with_utf8(self) -> None:
        msgs: list[dict[str, object]] = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "review_harness", "arguments": {"order_text": "我要兼容 subB1，用 H01"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "resolve_connector_view",
                    "arguments": {
                        "part": "HDR-1X4",
                        "face": "wire_side",
                        "key_orientation": "boss_left",
                        "position": 1,
                    },
                },
            },
        ]
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "harness", "mcp"],
            input=_encode_content_length(msgs),
            capture_output=True,
            cwd=str(ROOT),
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        resps = _decode_content_length(proc.stdout)
        self.assertEqual([r["id"] for r in resps], [1, 2, 3])
        self.assertEqual(_tool_payload(resps[1])["verdict"], "NEEDS_CONFIRMATION")
        self.assertTrue(_tool_payload(resps[2])["ambiguous_orientation"])

    def test_subprocess_module_mcp_server_entrypoint(self) -> None:
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "harness.mcp_server"],
            input=_encode_ndjson(msgs),
            capture_output=True,
            cwd=str(ROOT),
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        resps = _decode_ndjson(proc.stdout)
        self.assertEqual(len(resps), 2)
        self.assertEqual(resps[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(resps[1]["result"], {})


if __name__ == "__main__":
    unittest.main()
