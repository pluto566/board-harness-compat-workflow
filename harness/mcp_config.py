"""Cross-Agent MCP client config generator and in-process diagnostic self-check (--doctor)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_ID = "harness-compat"

SUPPORTED_CLIENTS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "cursor",
    "antigravity",
    "cline",
    "dsh",
    "workbuddy",
    "kimi",
    "zcode",
    "minimax",
)

_CLIENT_META: dict[str, dict[str, str]] = {
    "claude-code": {
        "format": "json",
        "config_file": ".mcp.json（项目根目录）或 ~/.claude.json",
        "notes": "也可直接运行 claude mcp add --transport stdio harness-compat -- <python> -B -m harness mcp",
    },
    "codex": {
        "format": "toml",
        "config_file": "~/.codex/config.toml",
        "notes": "将下方 [mcp_servers.harness-compat] 与 env 段追加到 ~/.codex/config.toml",
    },
    "cursor": {
        "format": "json",
        "config_file": ".cursor/mcp.json 或 ~/.cursor/mcp.json",
        "notes": "在 Cursor Settings -> MCP 中启用 harness-compat",
    },
    "antigravity": {
        "format": "json",
        "config_file": "~/.gemini/antigravity/mcp_config.json（CLI 可直接用 agy mcp add）",
        "notes": "支持 GUI mcp_config.json 或 agy mcp add --env PYTHONUTF8=1 --env PYTHONPATH=<REPO> harness-compat -- <python> -B -m harness mcp",
    },
    "cline": {
        "format": "json",
        "config_file": "Cline -> MCP Servers -> Configure MCP Servers (cline_mcp_settings.json)",
        "notes": "默认 disabled=false，autoApprove 留空以保留写操作人工确认门禁",
    },
    "dsh": {
        "format": "json",
        "config_file": "仓库根目录 SKILL.md（dsh --profile headless 自动加载）或外置 MCP 桥接配置",
        "notes": "DeepSeek Harness 原生加载仓库 SKILL.md 并通过 PowerShell CLI 调确定性引擎；若接入外置 MCP 桥接可用下方 mcpServers JSON",
    },
    "workbuddy": {
        "format": "json",
        "config_file": "WorkBuddy -> 设置 -> MCP 服务器 -> 自定义 JSON（或项目工作区 MCP 配置）",
        "notes": "导入标准 mcpServers stdio 配置后，即可在 WorkBuddy 中直接调用 15 个确定性工具",
    },
    "kimi": {
        "format": "json",
        "config_file": "~/.kimi/mcp.json（Kimi Code / Kimi CLI MCP 配置）",
        "notes": "支持标准 mcpServers stdio 配置，显式保留 PYTHONUTF8=1 与 PYTHONPATH",
    },
    "zcode": {
        "format": "json",
        "config_file": "智谱 ZCode -> MCP 服务配置 -> 手动添加 JSON",
        "notes": "粘贴标准 mcpServers stdio 片段，确保启用 harness-compat 服务",
    },
    "minimax": {
        "format": "json",
        "config_file": "MiniMax Agent / Coding CLI -> MCP 服务器配置 JSON",
        "notes": "粘贴标准 mcpServers stdio 片段，配合仓库 SKILL.md 严守模型零越权护栏",
    },
}


def build_client_config(
    client: str,
    *,
    repo_root: str | Path | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Generate copy-pasteable MCP stdio configuration for a supported Agent client."""
    if client not in SUPPORTED_CLIENTS:
        raise ValueError(f"不支持的 MCP 客户端 {client!r}，可选: {', '.join(SUPPORTED_CLIENTS)}")

    root_str = str(Path(repo_root).resolve() if repo_root is not None else REPO_ROOT.resolve())
    py_str = str(python_exe or sys.executable)
    args = ["-B", "-m", "harness", "mcp"]
    env = {"PYTHONUTF8": "1", "PYTHONPATH": root_str}
    meta = _CLIENT_META[client]

    if client == "codex":
        config_obj: dict[str, Any] = {
            "mcp_servers": {
                SERVER_ID: {
                    "command": py_str,
                    "args": args,
                    "cwd": root_str,
                    "env": env,
                }
            }
        }
        rendered = "\n".join(
            [
                f"[mcp_servers.{SERVER_ID}]",
                f"command = {json.dumps(py_str, ensure_ascii=False)}",
                f"args = {json.dumps(args, ensure_ascii=False)}",
                f"cwd = {json.dumps(root_str, ensure_ascii=False)}",
                "",
                f"[mcp_servers.{SERVER_ID}.env]",
                f'PYTHONUTF8 = "1"',
                f"PYTHONPATH = {json.dumps(root_str, ensure_ascii=False)}",
            ]
        )
    else:
        entry: dict[str, Any] = {
            "command": py_str,
            "args": args,
            "cwd": root_str,
            "env": env,
        }
        if client == "cherry-studio":
            entry = {"type": "stdio", **entry}
        elif client == "cline":
            entry = {**entry, "disabled": False, "autoApprove": []}
        config_obj = {"mcpServers": {SERVER_ID: entry}}
        rendered = json.dumps(config_obj, ensure_ascii=False, indent=2)

    return {
        "client": client,
        "server_name": SERVER_ID,
        "format": meta["format"],
        "config_file": meta["config_file"],
        "notes": meta["notes"],
        "command": py_str,
        "args": args,
        "cwd": root_str,
        "env": env,
        "config": config_obj,
        "rendered": rendered,
    }


def build_all_client_configs(
    *,
    repo_root: str | Path | None = None,
    python_exe: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Build configurations for all supported international and domestic Agent clients."""
    return {
        client: build_client_config(client, repo_root=repo_root, python_exe=python_exe)
        for client in SUPPORTED_CLIENTS
    }


def _call_stdio_ndjson(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .mcp_server import serve_stdio

    raw_in = b"".join(json.dumps(m, ensure_ascii=False).encode("utf-8") + b"\n" for m in messages)
    stdout = io.BytesIO()
    rc = serve_stdio(stdin=io.BytesIO(raw_in), stdout=stdout)
    if rc != 0:
        raise RuntimeError(f"serve_stdio 返回非零退出码: {rc}")
    return [json.loads(line.decode("utf-8")) for line in stdout.getvalue().splitlines() if line.strip()]


def _tool_payload(resp: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    res = resp.get("result")
    if not isinstance(res, dict):
        raise AssertionError(f"期望 JSON-RPC result，收到: {resp}")
    payload = json.loads(res["content"][0]["text"])
    return payload, bool(res.get("isError", False))


def _has_local_m1_evidence() -> bool:
    return any(
        (root / "cases" / "case02_repin.json").is_file()
        and (root / "cases" / "case03_unsat.json").is_file()
        and (root / "exports").is_dir()
        for root in (REPO_ROOT, Path.cwd())
    )


def run_mcp_doctor() -> dict[str, Any]:
    """Run in-process MCP protocol handshake, standard methods, 15-tool listing, and 11 safety smoke checks."""
    from .mcp_server import PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION, SUPPORTED_PROTOCOL_VERSIONS

    checks: list[dict[str, Any]] = []

    def _record(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": passed, "detail": detail})

    # 1. Three protocol version handshakes + fallback
    for ver in (*SUPPORTED_PROTOCOL_VERSIONS, "2099-01-01"):
        resps = _call_stdio_ndjson([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": ver}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ])
        expected = ver if ver in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        got = resps[0].get("result", {}).get("protocolVersion") if resps else None
        _record(f"handshake:{ver}", got == expected, f"got={got}, expected={expected}")

    # 2. Standard MCP methods + tools/list (14 tools with annotations)
    std_msgs: list[dict[str, Any]] = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[-1]}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 999}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"},
        {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
        {"jsonrpc": "2.0", "id": 6, "method": "logging/setLevel", "params": {"level": "info"}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
    ]
    std_resps = _call_stdio_ndjson(std_msgs)
    by_id = {r["id"]: r for r in std_resps}
    _record("method:ping", by_id.get(2, {}).get("result") == {}, "ping -> {}")
    _record("method:resources/list", by_id.get(3, {}).get("result") == {"resources": []}, "resources -> []")
    _record("method:resources/templates/list", by_id.get(4, {}).get("result") == {"resourceTemplates": []}, "templates -> []")
    _record("method:prompts/list", by_id.get(5, {}).get("result") == {"prompts": []}, "prompts -> []")
    _record("method:logging/setLevel", by_id.get(6, {}).get("result") == {}, "setLevel -> {}")
    _record("method:notifications/cancelled", len(std_resps) == 7, "notifications produce no response")

    tools = by_id.get(7, {}).get("result", {}).get("tools", [])
    ann_keys = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
    confirm_tool = next((t for t in tools if t.get("name") == "confirm_board_roles"), {})
    confirm_props = (confirm_tool.get("inputSchema") or {}).get("properties") or {}
    has_confirm_file = "confirmations_file" in confirm_props
    ann_ok = (
        len(tools) == 15
        and all(ann_keys.issubset((t.get("annotations") or {}).keys()) for t in tools)
        and has_confirm_file
    )
    _record(
        "tools/list:15_with_annotations",
        ann_ok,
        f"count={len(tools)}, confirmations_file={has_confirm_file}, names={[t['name'] for t in tools]}",
    )

    # 3. Eleven Agent safety capability smoke tests (with wheel/non-source fallback when cases/ is absent)
    has_local_m1 = _has_local_m1_evidence()
    call12 = (
        {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "review_harness", "arguments": {"case_path": "cases/case02_repin.json"}}}
        if has_local_m1
        else {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "review_harness", "arguments": {"scenario": "industrial_16pin_mixed"}}}
    )
    call14 = (
        {"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": {"name": "review_harness", "arguments": {"case_path": "cases/case03_unsat.json"}}}
        if has_local_m1
        else {"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": {"name": "check_mating", "arguments": {"header": "B4B-XH-A", "housing": "PHR-4"}}}
    )
    call15_args = {"out_dir": "fixtures/tmp_doctor", "case_path": "cases/case02_repin.json"} if has_local_m1 else {"out_dir": "fixtures/tmp_doctor", "scenario": "industrial_16pin_mixed"}
    call18_args = (
        {"host_board_id": "mainA", "old_target_id": "subB0", "new_target_id": "subB1", "harness_id": "H01"}
        if has_local_m1
        else {"scenario": "industrial_16pin_mixed", "host_board_id": "plc_host_r2", "old_target_id": "io_module_v1", "new_target_id": "io_module_v2"}
    )
    call19_args = {"out_dir": "evidence/tmp_doctor", "case_path": "cases/case02_repin.json"} if has_local_m1 else {"out_dir": "evidence/tmp_doctor", "scenario": "industrial_16pin_mixed"}

    smoke_resps = _call_stdio_ndjson([
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "list_scenarios", "arguments": {}}},
        call12,
        {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "resolve_connector_view", "arguments": {"part": "HDR-1X4", "face": "mounting_surface", "key_orientation": "boss_right", "position": 1}}},
        call14,
        {"jsonrpc": "2.0", "id": 15, "method": "tools/call", "params": {"name": "generate_report", "arguments": call15_args}},
        {"jsonrpc": "2.0", "id": 16, "method": "tools/call", "params": {"name": "register_connector", "arguments": {"part_number": "DOCTOR-BLK-1", "series": "TEST", "gender": "header", "circuits": 2, "pitch_um": 2540, "out_path": "fixtures/bad_catalog.json"}}},
        {"jsonrpc": "2.0", "id": 17, "method": "tools/call", "params": {"name": "workspace_init", "arguments": {"out_dir": "fixtures/bad_ws", "host_specs": ["mainA=exports/mainA"], "target_specs": ["subB1=exports/subB1"]}}},
        {"jsonrpc": "2.0", "id": 18, "method": "tools/call", "params": {"name": "diff_boards", "arguments": call18_args}},
        {"jsonrpc": "2.0", "id": 19, "method": "tools/call", "params": {"name": "generate_report", "arguments": call19_args}},
        {"jsonrpc": "2.0", "id": 20, "method": "tools/call", "params": {"name": "confirm_board_roles", "arguments": {"roles_path": "evidence/tmp_doctor/roles.csv", "confirmations": [{"connector_ref": "J1", "pin": "1", "role": "source"}]}}},
        {"jsonrpc": "2.0", "id": 21, "method": "tools/call", "params": {"name": "confirm_board_roles", "arguments": {"roles_path": "out/tmp_doctor/roles.csv", "confirmations": []}}},
    ])
    s_map = {r["id"]: _tool_payload(r) for r in smoke_resps}

    p11, err11 = s_map[11]
    counts11 = p11.get("counts", {})
    exp_total = 8 if has_local_m1 else 5
    _record(
        "smoke:list_scenarios",
        (not err11) and counts11.get("synthetic_benchmark") == 5 and counts11.get("total") == exp_total,
        f"total={counts11.get('total')}, m1_mode={has_local_m1}",
    )
    p12, err12 = s_map[12]
    moves12 = p12.get("solve_result", {}).get("solutions", [{}])[0].get("moved_terminals")
    if has_local_m1:
        _record("smoke:case02_repin", (not err12) and p12.get("verdict") == "REPIN" and moves12 == 2, f"verdict={p12.get('verdict')}, moves={moves12}")
    else:
        recheck12 = bool(p12.get("recheck_proof", {}).get("passed"))
        _record("smoke:industrial_16pin_mixed_repin", (not err12) and p12.get("verdict") == "REPIN" and recheck12 and (moves12 or 0) > 0, f"verdict={p12.get('verdict')}, recheck={recheck12}, moves={moves12}")

    p13, err13 = s_map[13]
    _record("smoke:hdr1x4_symmetric_reject", (not err13) and p13.get("resolved") is False and p13.get("ambiguous_orientation") is True, f"ambiguous={p13.get('ambiguous_orientation')}")

    p14, err14 = s_map[14]
    if has_local_m1:
        _record("smoke:case03_unsat", (not err14) and p14.get("verdict") == "UNSAT" and bool(p14.get("recheck_proof", {}).get("hall_verified")), f"verdict={p14.get('verdict')}, hall={p14.get('recheck_proof', {}).get('hall_verified')}")
    else:
        _record("smoke:mating_incompatible_guard", (not err14) and p14.get("compatible") is False, f"compatible={p14.get('compatible')}")

    p15, err15 = s_map[15]
    _record("smoke:write_protection", err15 and p15.get("error_code") == "PROTECTED_OUTPUT_DIR", f"error_code={p15.get('error_code')}")
    p16, err16 = s_map[16]
    _record("smoke:register_connector_write_protection", err16 and p16.get("error_code") == "PROTECTED_OUTPUT_DIR", f"error_code={p16.get('error_code')}")
    p17, err17 = s_map[17]
    _record("smoke:workspace_init_write_protection", err17 and p17.get("error_code") == "PROTECTED_OUTPUT_DIR", f"error_code={p17.get('error_code')}")
    p18, err18 = s_map[18]
    moves18 = (p18.get("solve_result", {}).get("solutions") or [{}])[0].get("moved_terminals")
    recheck18 = bool(p18.get("recheck_proof", {}).get("passed"))
    if has_local_m1:
        _record("smoke:diff_boards", (not err18) and p18.get("verdict") == "REPIN" and moves18 == 2 and recheck18, f"verdict={p18.get('verdict')}, moves={moves18}, recheck={recheck18}")
    else:
        _record("smoke:diff_boards", (not err18) and p18.get("verdict") == "REPIN" and recheck18, f"verdict={p18.get('verdict')}, moves={moves18}, recheck={recheck18}")
    p19, err19 = s_map[19]
    _record(
        "smoke:evidence_write_protection",
        err19 and p19.get("error_code") == "PROTECTED_OUTPUT_DIR" and p19.get("protected_dir") == "evidence",
        f"error_code={p19.get('error_code')}, protected_dir={p19.get('protected_dir')}",
    )
    p20, err20 = s_map[20]
    _record(
        "smoke:confirm_board_roles_write_protection",
        err20 and p20.get("error_code") == "PROTECTED_OUTPUT_DIR" and p20.get("protected_dir") == "evidence",
        f"error_code={p20.get('error_code')}, protected_dir={p20.get('protected_dir')}",
    )
    p21, err21 = s_map[21]
    _record(
        "smoke:confirm_board_roles_no_auto_approve",
        err21 and p21.get("error_code") == "EXPLICIT_CONFIRMATION_REQUIRED",
        f"error_code={p21.get('error_code')}",
    )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "ok": passed_count == len(checks),
        "server_name": SERVER_NAME,
        "server_version": SERVER_VERSION,
        "supported_protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "tool_count": len(tools),
        "tools": [t["name"] for t in tools],
        "passed_count": passed_count,
        "total_checks": len(checks),
        "checks": checks,
    }


def run_mcp_cli_action(
    *,
    doctor: bool = False,
    print_config: str | None = None,
    as_json: bool = False,
) -> int | None:
    """Execute `--doctor` or `--print-config`; return exit code or None to start stdio server."""
    if doctor:
        report = run_mcp_doctor()
        if as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            status = "PASS" if report["ok"] else "FAIL"
            print(f"[MCP DOCTOR {status}] {report['server_name']} v{report['server_version']} ({report['passed_count']}/{report['total_checks']} checks)")
            print(f"  protocols : {', '.join(report['supported_protocol_versions'])}")
            print(f"  tools ({report['tool_count']}): {', '.join(report['tools'])}")
            for chk in report["checks"]:
                mark = "OK" if chk["passed"] else "FAIL"
                print(f"  [{mark}] {chk['name']}: {chk['detail']}")
        return 0 if report["ok"] else 1

    if print_config is not None:
        if print_config == "all":
            all_cfg = build_all_client_configs()
            if as_json:
                print(json.dumps(all_cfg, ensure_ascii=False, indent=2))
            else:
                for client, cfg in all_cfg.items():
                    print(f"=== {client} ({cfg['config_file']}) ===")
                    print(cfg["rendered"])
                    print()
        else:
            cfg = build_client_config(print_config)
            if as_json:
                print(json.dumps(cfg, ensure_ascii=False, indent=2))
            else:
                print(f"# {cfg['client']} -> {cfg['config_file']}")
                print(f"# {cfg['notes']}")
                print(cfg["rendered"])
        return 0

    return None
