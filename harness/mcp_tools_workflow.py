"""Workflow MCP tools: draft_connector_from_eda, workspace_init, and diff_boards."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .catalog.onboarding import draft_connector_from_eda
from .cli.common import _load_workspace_source, solve_and_recheck
from .evidence.scaffold import init_workspace_scaffold, parse_board_spec
from .io_utils import ConfirmationRequiredV2
from .mcp_tools import (
    _REVIEW_PROPS,
    InvalidToolParamsError,
    ToolExecutionError,
    _budget_kw,
    _build_review_namespace,
    _opt_bool,
    _opt_str,
    _req_str,
    _resolve_input_path,
    validate_output_dir,
)
from .solver.board_diff import diff_board_revisions, finalize_board_diff_report


def _ann(read_only: bool, *, idempotent: bool = True) -> dict[str, bool]:
    return {"readOnlyHint": read_only, "destructiveHint": False, "idempotentHint": idempotent, "openWorldHint": False}


def _req_str_list(args: dict[str, Any], key: str) -> list[str]:
    raw = args.get(key)
    if not isinstance(raw, list):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为字符串数组")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise InvalidToolParamsError(f"参数 {key}[{idx}] 必须为非空字符串")
        out.append(item.strip())
    return out


def _opt_str_list(args: dict[str, Any], key: str) -> list[str] | None:
    raw = args.get(key)
    if raw is None:
        return None
    if isinstance(raw, str):
        return [p.strip() for p in raw.split(",") if p.strip()] or None
    if isinstance(raw, list):
        return _req_str_list(args, key) or None
    raise InvalidToolParamsError(f"参数 {key!r} 必须为字符串数组或逗号分隔字符串")


def _resolve_board_specs(raw_specs: list[str]) -> list[str]:
    resolved: list[str] = []
    for spec in raw_specs:
        bid, src_path, pcb_name = parse_board_spec(spec)
        path_str = _resolve_input_path(str(src_path)) or str(src_path)
        resolved.append(f"{bid}={path_str}" + (f":{pcb_name}" if pcb_name else ""))
    return resolved


def tool_draft_connector_from_eda(args: dict[str, Any]) -> dict[str, Any]:
    """Extract a `user_declared` connector draft from JLCEDA export or KiCad `.kicad_net`."""
    src = _resolve_input_path(_req_str(args, "source_path"))
    assert src is not None
    ref = _req_str(args, "connector_ref")
    pcb_name = _opt_str(args, "pcb_name")
    pcb_uuid = _opt_str(args, "pcb_uuid")
    pcb_path = _resolve_input_path(_opt_str(args, "pcb_path"))
    try:
        return draft_connector_from_eda(src, ref, pcb_name=pcb_name, pcb_uuid=pcb_uuid, pcb_path=pcb_path)
    except ConfirmationRequiredV2 as exc:
        code = exc.issues[0].code if exc.issues else "EDA_DRAFT_ERROR"
        raise ToolExecutionError(code, str(exc), extra={"issues": [i.to_dict() for i in exc.issues]}) from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("EDA_DRAFT_ERROR", str(exc)) from exc


def tool_workspace_init(args: dict[str, Any]) -> dict[str, Any]:
    """Initialize a `harness-workspace/2` scaffold from EDA exports with write-protection."""
    target_dir = validate_output_dir(_req_str(args, "out_dir"))
    host_specs_raw = _req_str_list(args, "host_specs")
    target_specs_raw = _req_str_list(args, "target_specs")
    harness_id = _opt_str(args, "harness_id") or "H01"
    catalog_raw = _opt_str(args, "catalog_path")
    catalog_resolved = _resolve_input_path(catalog_raw) if catalog_raw else None
    overwrite = _opt_bool(args, "overwrite", False)
    try:
        return init_workspace_scaffold(
            target_dir,
            host_specs=_resolve_board_specs(host_specs_raw),
            target_specs=_resolve_board_specs(target_specs_raw),
            catalog=catalog_resolved,
            harness_id=harness_id,
            overwrite=overwrite,
        )
    except ConfirmationRequiredV2 as exc:
        code = exc.issues[0].code if exc.issues else "WORKSPACE_INIT_ERROR"
        raise ToolExecutionError(code, str(exc), extra={"issues": [i.to_dict() for i in exc.issues]}) from exc
    except FileExistsError as exc:
        raise ToolExecutionError("WORKSPACE_EXISTS", str(exc)) from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("WORKSPACE_INIT_ERROR", str(exc)) from exc


def tool_diff_boards(args: dict[str, Any]) -> dict[str, Any]:
    """Compare target board revisions, solve minimal repin, and assess cross-plugging risk."""
    host_board_id = _req_str(args, "host_board_id")
    old_target_id = _req_str(args, "old_target_id")
    new_target_id = _req_str(args, "new_target_id")
    ns = _build_review_namespace(args)
    movable_ends = _opt_str_list(args, "movable_ends")
    try:
        workspace, _ = _load_workspace_source(ns)
        diff_base, order = diff_board_revisions(
            workspace,
            host_board_id,
            old_target_id,
            new_target_id,
            harness_id=_opt_str(args, "harness_id"),
            host_connector_ref=_opt_str(args, "host_connector_ref"),
            target_connector_ref=_opt_str(args, "target_connector_ref"),
            host_end_id=_opt_str(args, "host_end_id"),
            target_end_id=_opt_str(args, "target_end_id"),
            movable_ends=movable_ends,
        )
    except ConfirmationRequiredV2 as exc:
        code = exc.issues[0].code if exc.issues else "DIFF_INPUT_ERROR"
        raise ToolExecutionError(code, str(exc), extra={"issues": [i.to_dict() for i in exc.issues]}) from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("DIFF_INPUT_ERROR", str(exc)) from exc

    solve_result, recheck_proof = solve_and_recheck(workspace, order, backend=ns.backend, **_budget_kw(ns))
    if not recheck_proof.passed:
        raise ToolExecutionError(
            "RECHECK_FAILED",
            f"独立复核失败，严禁放行: {recheck_proof.detail}",
            extra={"recheck_proof": recheck_proof.to_dict()},
        )
    return finalize_board_diff_report(workspace, diff_base, order, solve_result, recheck_proof)


def _tool_def(
    name: str, desc: str, ann: dict[str, bool], props: dict[str, Any], *, required: list[str], extra: bool = False
) -> dict[str, Any]:
    return {
        "name": name,
        "description": desc,
        "annotations": ann,
        "inputSchema": {"type": "object", "properties": props, "required": required, "additionalProperties": extra},
    }


_RO_ANN, _RW_STATEFUL_ANN = _ann(True), _ann(False, idempotent=False)

WORKFLOW_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool_def(
        "draft_connector_from_eda",
        "从 JLCEDA export.json 或 KiCad .kicad_net/.kicad_pcb 自动抽取连接器几何草案（过滤机械固定脚并归一化竖放排号，标记 user_declared）。",
        _RO_ANN,
        {
            "source_path": {"type": "string", "description": "JLCEDA 导出目录/export.json 或 KiCad .kicad_net 路径"},
            "connector_ref": {"type": "string", "description": "连接器位号（如 J1）"},
            "pcb_name": {"type": "string", "description": "多 PCB 工程指定 PCB 名称"},
            "pcb_uuid": {"type": "string", "description": "多 PCB 工程指定 PCB UUID"},
            "pcb_path": {"type": "string", "description": "可选 KiCad .kicad_pcb 文件路径"},
        },
        required=["source_path", "connector_ref"],
    ),
    _tool_def(
        "workspace_init",
        "从真实 EDA 导出生成 harness-workspace/2 脚手架（强校验 out_dir 写保护，生成 workspace.json、harness_*.json 与带 SUGGESTED_CONFIRM 预填的 roles_*.csv）。",
        _RW_STATEFUL_ANN,
        {
            "out_dir": {"type": "string", "description": "脚手架输出目录（受写保护校验）"},
            "host_specs": {"type": "array", "items": {"type": "string"}, "description": "主板规格列表，元素为 board_id=path[:pcb_name]"},
            "target_specs": {"type": "array", "items": {"type": "string"}, "description": "目标板规格列表，元素为 board_id=path[:pcb_name]"},
            "harness_id": {"type": "string", "default": "H01", "description": "初版草稿线束 ID"},
            "catalog_path": {"type": "string", "description": "可选自定义 connector-catalog/1 JSON 路径"},
            "overwrite": {"type": "boolean", "default": False, "description": "是否覆盖已有脚手架文件"},
        },
        required=["out_dir", "host_specs", "target_specs"],
    ),
    _tool_def(
        "diff_boards",
        "零工单对比新旧两版目标板引脚变更、旧线束插新板 S0/S1 危害、经 recheck_v2 认证的最小改针方案及改后反插旧板告警。",
        _RO_ANN,
        {
            "host_board_id": {"type": "string", "description": "主板 board_id"},
            "old_target_id": {"type": "string", "description": "旧版目标板 board_id"},
            "new_target_id": {"type": "string", "description": "新版目标板 board_id"},
            "harness_id": {"type": "string", "description": "可选指定线束 ID（省略时自动选型）"},
            "host_connector_ref": {"type": "string", "description": "主板连接器位号"},
            "target_connector_ref": {"type": "string", "description": "目标板连接器位号"},
            "host_end_id": {"type": "string", "description": "主板端 ID"},
            "target_end_id": {"type": "string", "description": "目标板端 ID"},
            "movable_ends": {"type": "array", "items": {"type": "string"}, "description": "允许退针端列表（亦支持逗号分隔字符串）"},
            "trusted_id": {"type": "string", "description": "M1 受信快照摘要"},
            "cache_dir": {"type": "string", "description": "CAS 缓存目录"},
            "trust_root": {"type": "string", "description": "受信任根目录"},
            **_REVIEW_PROPS,
        },
        required=["host_board_id", "old_target_id", "new_target_id"],
        extra=True,
    ),
]

WORKFLOW_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "draft_connector_from_eda": tool_draft_connector_from_eda,
    "workspace_init": tool_workspace_init,
    "diff_boards": tool_diff_boards,
}
