"""MCP stdio integration tests against a running subprocess."""

from __future__ import annotations

import subprocess
import sys

import unittest

from tests.test_mcp_server import (
    ROOT,
    _decode_content_length,
    _decode_ndjson,
    _encode_content_length,
    _encode_ndjson,
    _tool_payload,
)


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
