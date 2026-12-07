"""Pure-stdlib JSON-RPC 2.0 MCP stdio server supporting NDJSON and Content-Length framing."""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Sequence
from typing import Any, BinaryIO, TextIO

from .mcp_tools import (
    TOOL_DEFINITIONS,
    TOOL_HANDLERS,
    InvalidToolParamsError,
    dispatch_tool,
    format_tool_result,
)

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2024-11-05", "2025-03-26", "2025-06-18")
SERVER_NAME = "harness-compatibility-mcp"
SERVER_VERSION = "2.0.0"

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


class FrameParseError(ValueError):
    """Raised when an incoming MCP stdio frame header or body is malformed."""

    def __init__(self, message: str, *, framing: str = "ndjson") -> None:
        super().__init__(message)
        self.framing = framing


class _TextStreamBinaryReader:
    """Adapt a TextIO stream (e.g. io.StringIO) to exact byte-oriented reads."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._buf = bytearray()

    def readline(self) -> bytes:
        idx = self._buf.find(b"\n")
        if idx != -1:
            line = bytes(self._buf[: idx + 1])
            del self._buf[: idx + 1]
            return line
        chunk = self._stream.readline()
        if chunk:
            self._buf.extend(chunk.encode("utf-8"))
        if not self._buf:
            return b""
        idx = self._buf.find(b"\n")
        if idx != -1:
            line = bytes(self._buf[: idx + 1])
            del self._buf[: idx + 1]
            return line
        line = bytes(self._buf)
        self._buf.clear()
        return line

    def read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._stream.read(max(1, n - len(self._buf)))
            if not chunk:
                break
            self._buf.extend(chunk.encode("utf-8"))
        out = bytes(self._buf[:n])
        del self._buf[: len(out)]
        return out


class _TextStreamBinaryWriter:
    """Adapt a TextIO stream (e.g. io.StringIO) to binary writes."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, data: bytes) -> int:
        text = data.decode("utf-8")
        return self._stream.write(text)

    def flush(self) -> None:
        self._stream.flush()


def _as_binary_reader(stream: Any) -> Any:
    if hasattr(stream, "buffer"):
        return stream.buffer
    if isinstance(stream, io.TextIOBase):
        return _TextStreamBinaryReader(stream)
    return stream


def _as_binary_writer(stream: Any) -> Any:
    if hasattr(stream, "buffer"):
        return stream.buffer
    if isinstance(stream, io.TextIOBase):
        return _TextStreamBinaryWriter(stream)
    return stream


def _read_exact(reader: Any, length: int) -> bytes:
    if length == 0:
        return b""
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        part = reader.read(remaining)
        if not part:
            break
        chunks.append(part)
        remaining -= len(part)
    data = b"".join(chunks)
    if len(data) != length:
        raise FrameParseError(
            f"Content-Length 截断：期望 {length} 字节，实际仅读取 {len(data)} 字节",
            framing="content_length",
        )
    return data


def read_frame(reader: Any) -> tuple[bytes, str] | None:
    """Read one JSON-RPC frame, auto-detecting NDJSON vs Content-Length header framing."""
    while True:
        first_line = reader.readline()
        if not first_line:
            return None
        stripped = first_line.strip()
        if not stripped:
            continue

        lower = stripped.lower()
        if lower.startswith(b"content-length:") or lower.startswith(b"content-type:"):
            headers: list[bytes] = [stripped]
            while True:
                hline = reader.readline()
                if not hline:
                    raise FrameParseError("Content-Length 头部未正常结束即遇到 EOF", framing="content_length")
                hstripped = hline.strip()
                if not hstripped:
                    break
                headers.append(hstripped)

            content_length: int | None = None
            for header in headers:
                name, sep, value = header.decode("ascii", errors="replace").partition(":")
                if sep and name.strip().lower() == "content-length":
                    try:
                        content_length = int(value.strip())
                    except ValueError as exc:
                        raise FrameParseError(f"非法 Content-Length 值: {value!r}", framing="content_length") from exc
            if content_length is None or content_length < 0:
                raise FrameParseError("缺少合法 Content-Length 头部", framing="content_length")
            payload = _read_exact(reader, content_length)
            return payload, "content_length"

        return stripped, "ndjson"


def write_frame(writer: Any, payload: dict[str, Any], framing: str) -> None:
    """Write one JSON-RPC response in the same framing style as the request."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if framing == "content_length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        writer.write(header + body)
    else:
        writer.write(body + b"\n")
    writer.flush()


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _reject_bad_json_constant(value: str) -> Any:
    raise ValueError(f"非法 JSON 常量 {value}")


def _safe_id(msg: dict[str, Any]) -> Any:
    req_id = msg.get("id")
    if req_id is None or (isinstance(req_id, (str, int)) and not isinstance(req_id, bool)):
        return req_id
    return None


def handle_message(raw_bytes: bytes) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request/notification bytes payload."""
    try:
        text = raw_bytes.decode("utf-8")
        msg = json.loads(text, parse_constant=_reject_bad_json_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        return _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}")

    if not isinstance(msg, dict):
        return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Invalid Request: payload must be a JSON object")

    has_id = "id" in msg
    req_id = _safe_id(msg)
    if msg.get("jsonrpc") != "2.0":
        return _jsonrpc_error(req_id, JSONRPC_INVALID_REQUEST, "Invalid Request: jsonrpc must be '2.0'")

    method = msg.get("method")
    if not isinstance(method, str) or not method.strip():
        return _jsonrpc_error(req_id, JSONRPC_INVALID_REQUEST, "Invalid Request: missing method string")

    params = msg.get("params")

    if method in ("notifications/initialized", "initialized"):
        return _jsonrpc_result(req_id, {}) if has_id else None

    if method == "notifications/cancelled":
        return None

    if not has_id:
        return None

    if method == "initialize":
        if params is not None and not isinstance(params, dict):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid params: expected object")
        requested_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        negotiated = (
            requested_ver
            if isinstance(requested_ver, str) and requested_ver in SUPPORTED_PROTOCOL_VERSIONS
            else PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    if method in ("ping", "logging/setLevel"):
        return _jsonrpc_result(req_id, {})

    if method == "resources/list":
        return _jsonrpc_result(req_id, {"resources": []})

    if method == "resources/templates/list":
        return _jsonrpc_result(req_id, {"resourceTemplates": []})

    if method == "prompts/list":
        return _jsonrpc_result(req_id, {"prompts": []})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOL_DEFINITIONS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid params: expected object")
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid params: missing tool name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Invalid params: arguments must be an object")
        if tool_name not in TOOL_HANDLERS:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name}")

        try:
            payload, is_error = dispatch_tool(tool_name, arguments)
        except InvalidToolParamsError as exc:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:  # pragma: no cover - defensive boundary
            return _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")

        return _jsonrpc_result(req_id, format_tool_result(payload, is_error=is_error))

    return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")


def serve_stdio(
    stdin: BinaryIO | TextIO | None = None,
    stdout: BinaryIO | TextIO | None = None,
) -> int:
    """Run the blocking MCP stdio JSON-RPC 2.0 loop until EOF."""
    reader = _as_binary_reader(sys.stdin if stdin is None else stdin)
    writer = _as_binary_writer(sys.stdout if stdout is None else stdout)

    while True:
        try:
            frame = read_frame(reader)
        except FrameParseError as exc:
            write_frame(
                writer,
                _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}"),
                exc.framing,
            )
            break

        if frame is None:
            break

        raw_bytes, framing = frame
        response = handle_message(raw_bytes)
        if response is not None:
            write_frame(writer, response, framing)

    return 0


def _ensure_utf8_stdio() -> None:
    """Reconfigure real stdio wrappers to UTF-8 on non-UTF-8 Windows codepages (e.g. cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if isinstance(stream, io.TextIOWrapper) and callable(reconfig):
            enc = (stream.encoding or "").lower().replace("-", "")
            if enc != "utf8":
                try:
                    reconfig(encoding="utf-8", errors="replace")
                except (OSError, ValueError):
                    pass


def main(argv: Sequence[str] | None = None) -> int:
    """Direct module entry point (`python -B -m harness.mcp_server`)."""
    _ensure_utf8_stdio()
    from .mcp_config import SUPPORTED_CLIENTS, run_mcp_cli_action

    parser = argparse.ArgumentParser(
        prog="python -B -m harness.mcp_server",
        description="纯标准库 MCP stdio 服务器及客户端配置/自检诊断工具",
    )
    parser.add_argument("--doctor", action="store_true", help="运行进程内 MCP 协议握手与安全能力自检")
    parser.add_argument(
        "--print-config",
        choices=(*SUPPORTED_CLIENTS, "all"),
        default=None,
        help="生成指定 Agent 客户端即贴即用 MCP 配置（或 all）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出自检或配置")
    args = parser.parse_args(list(argv) if argv is not None else None)

    rc = run_mcp_cli_action(
        doctor=bool(args.doctor),
        print_config=args.print_config,
        as_json=bool(args.json),
    )
    if rc is not None:
        return rc
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
