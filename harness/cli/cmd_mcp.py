"""CLI subcommand handler for `mcp` (pure-stdlib JSON-RPC 2.0 stdio server)."""

from __future__ import annotations

import argparse


def _cmd_mcp(args: argparse.Namespace) -> int:
    """Start the pure-stdlib MCP stdio server."""
    from ..mcp_server import serve_stdio

    _ = args
    return serve_stdio()
