"""CLI subcommand handler for `mcp` (pure-stdlib JSON-RPC 2.0 stdio server, --doctor, --print-config)."""

from __future__ import annotations

import argparse


def _cmd_mcp(args: argparse.Namespace) -> int:
    """Start the pure-stdlib MCP stdio server or execute --doctor / --print-config."""
    from ..mcp_config import run_mcp_cli_action
    from ..mcp_server import serve_stdio

    rc = run_mcp_cli_action(
        doctor=bool(getattr(args, "doctor", False)),
        print_config=getattr(args, "print_config", None),
        as_json=bool(getattr(args, "json", False)),
    )
    if rc is not None:
        return rc
    return serve_stdio()
