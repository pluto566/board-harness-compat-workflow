"""Deterministic MCP tool definitions, path safety guards, and execution handlers."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cases.benchmarks import list_scenarios, load_scenario

from .catalog import ConnectorCatalog, resolve_visual_position
from .cli.common import (
    M1_BENCHMARK_CASES, _compute_order_matrix_cells, _default_connector_refs,
    _load_order_for_review, _load_workspace_source, solve_and_recheck,
)
from .contracts import FleetCoverResultV2
from .evidence import workspace_continuity_status
from .io_utils import ConfirmationRequiredV2, strict_json_object
from .order_flow import render_engineering_summary
from .recheck import write_candidate_v2
from .reporting import export_review_bundle
from .solver import solve_fleet_cover

REPO_ROOT = Path(__file__).resolve().parents[1]
PROTECTED_DIR_NAMES: tuple[str, ...] = (
    "fixtures", "exports", "pintable", "eval", "cases", "evidence", "harness", "tools", "tests", "docs", ".git", ".github",
)

def _budget_kw(ns: argparse.Namespace) -> dict[str, int]:
    return {"l3_node_budget": ns.l3_node_budget} if ns.l3_node_budget is not None else {}


class InvalidToolParamsError(ValueError):
    """Raised when MCP tool arguments fail schema/type validation (-32602)."""


class ToolExecutionError(RuntimeError):
    """Raised when tool execution is blocked by safety, missing data, or recheck failure."""

    def __init__(self, error_code: str, message: str, *, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.extra = extra or {}

    def to_payload(self) -> dict[str, Any]:
        return {"ok": False, "error_code": self.error_code, "error": self.message, **self.extra}


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为字符串")
    return val.strip() or None


def _req_str(args: dict[str, Any], key: str) -> str:
    val = _opt_str(args, key)
    if val is None:
        raise InvalidToolParamsError(f"缺少必填字符串参数 {key!r}")
    return val


def _req_int(args: dict[str, Any], key: str) -> int:
    val = args.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为整数")
    return val


def _opt_int(args: dict[str, Any], key: str, default: int) -> int:
    return default if (key not in args or args[key] is None) else _req_int(args, key)


def _opt_pos_int(args: dict[str, Any], key: str) -> int | None:
    if (val := args.get(key)) is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise InvalidToolParamsError(f"参数 {key!r} 必须为 >= 1 的整数")
    return val


def _opt_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, bool):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为布尔值")
    return val


def _resolve_input_path(path_str: str | None) -> str | None:
    if path_str is None:
        return None
    candidate = Path(path_str).expanduser()
    if candidate.exists() or candidate.is_absolute():
        return str(candidate)
    repo_candidate = REPO_ROOT / candidate
    return str(repo_candidate) if repo_candidate.exists() else str(candidate)


def validate_output_dir(out_dir: str) -> Path:
    """Ensure `out_dir` cannot overwrite repository root, frozen assets, or source dirs."""
    if not isinstance(out_dir, str) or not out_dir.strip():
        raise ToolExecutionError("INVALID_OUT_DIR", "out_dir 必须为非空目录路径")
    raw = Path(out_dir.strip()).expanduser()
    resolved_paths = [raw.resolve()] + ([] if raw.is_absolute() else [(REPO_ROOT / raw).resolve()])
    repo_resolved = REPO_ROOT.resolve()
    for target in resolved_paths:
        if target == repo_resolved:
            raise ToolExecutionError("PROTECTED_OUTPUT_DIR", f"禁止将审阅包直接导出到仓库根目录: {out_dir}")
        for name in PROTECTED_DIR_NAMES:
            protected = (REPO_ROOT / name).resolve()
            if target == protected or target.is_relative_to(protected):
                raise ToolExecutionError(
                    "PROTECTED_OUTPUT_DIR",
                    f"写保护拦截：禁止将 out_dir 指向受保护/冻结目录 {name}/ ({out_dir})",
                    extra={"protected_dir": name},
                )
    primary = resolved_paths[0]
    if primary.exists() and not primary.is_dir():
        raise ToolExecutionError("INVALID_OUT_DIR", f"out_dir 已存在且不是目录: {out_dir}")
    return primary


def _build_review_namespace(args: dict[str, Any]) -> argparse.Namespace:
    return argparse.Namespace(
        case=_resolve_input_path(_opt_str(args, "case_path")),
        order=_opt_str(args, "order_text"),
        order_file=None,
        order_id=_opt_str(args, "order_id"),
        scenario=_opt_str(args, "scenario"),
        workspace=_resolve_input_path(_opt_str(args, "workspace")),
        v1_snapshot=_resolve_input_path(_opt_str(args, "v1_snapshot")),
        trusted_id=_opt_str(args, "trusted_id"),
        cache_dir=_resolve_input_path(_opt_str(args, "cache_dir")),
        trust_root=_resolve_input_path(_opt_str(args, "trust_root")),
        backend=_opt_str(args, "backend") or "stdlib_exact",
        with_fleet=_opt_bool(args, "with_fleet", False),
        avoid_s0_mismating=_opt_bool(args, "avoid_s0_mismating", False),
        l3_node_budget=_opt_pos_int(args, "l3_node_budget"),
    )


def _load_catalog(catalog_path: str | None) -> ConnectorCatalog:
    catalog = ConnectorCatalog.builtin()
    resolved = _resolve_input_path(catalog_path)
    if resolved is not None:
        p = Path(resolved)
        if not p.is_file():
            raise ToolExecutionError("CATALOG_NOT_FOUND", f"未找到自定义连接器目录文件: {catalog_path}")
        try:
            catalog = catalog.merge_json_file(p)
        except ConfirmationRequiredV2 as exc:
            raise ToolExecutionError("CATALOG_SCHEMA_ERROR", str(exc)) from exc
    return catalog


def _prepare_review(
    args: dict[str, Any],
    *,
    error_code: str,
) -> tuple[argparse.Namespace, Any, Any, Any | None, dict[str, Any] | None]:
    """Load workspace and order; return confirmation payload if incomplete."""
    ns = _build_review_namespace(args)
    try:
        workspace, default_order = _load_workspace_source(ns)
        order, checklist = _load_order_for_review(ns, workspace, default_order)
    except ConfirmationRequiredV2 as exc:
        return ns, None, None, None, {
            "verdict": "NEEDS_CONFIRMATION",
            "checklist": None,
            "issues": [iss.to_dict() for iss in exc.issues],
            "summary_markdown": f"需要人工确认：{exc}",
        }
    except FileNotFoundError as exc:
        raw_case = _opt_str(args, "case_path")
        msg = str(exc)
        if raw_case and not Path(raw_case).is_absolute():
            msg = (
                f"未找到本地相对路径文件 {raw_case!r}（非源码包环境不含本地 cases/，"
                "请传入绝对路径或改用 list_scenarios 中的内置 scenario）"
            )
        raise ToolExecutionError(error_code, msg) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError(error_code, str(exc)) from exc

    if order is None:
        return ns, workspace, None, checklist, {
            "verdict": "NEEDS_CONFIRMATION",
            "snapshot_id": workspace.snapshot_id,
            "evidence_tier": workspace.evidence_tier,
            "continuity_status": workspace_continuity_status(workspace),
            "checklist": checklist.to_dict() if checklist is not None else None,
            "summary_markdown": checklist.render_markdown() if checklist is not None else "工单信息不完整，需要人工补充确认。",
        }
    return ns, workspace, order, checklist, None


def tool_list_scenarios(args: dict[str, Any]) -> dict[str, Any]:
    """List the 3 M1 real JLCEDA cases and 5 synthetic benchmark scenarios."""
    if not isinstance(args, dict):
        raise InvalidToolParamsError("arguments 必须为 JSON 对象")
    m1_cases: list[dict[str, Any]] = []
    for case_rel, expected_verdict in M1_BENCHMARK_CASES:
        case_file = REPO_ROOT / case_rel
        if not case_file.is_file():
            case_file = Path.cwd() / case_rel
        if not case_file.is_file():
            continue
        raw = strict_json_object(case_file.read_bytes(), str(case_file))
        m1_cases.append({
            "name": case_file.stem,
            "kind": "real_m1_eda",
            "case_path": case_rel,
            "title": str(raw.get("title") or case_file.stem),
            "description": str(raw.get("work_order") or ""),
            "expected_verdict": expected_verdict,
            "evidence_tier": "eda_verified",
        })
    synthetic: list[dict[str, Any]] = []
    for scen_name in list_scenarios():
        ws, wo = load_scenario(scen_name)
        max_circuits = max((c.circuits for c in ws.connectors), default=0)
        synthetic.append({
            "name": scen_name,
            "kind": "v2_synthetic_benchmark",
            "order_id": wo.order_id,
            "title": wo.title,
            "description": f"{wo.title}（{len(ws.boards)} 块板卡，{len(ws.inventory)} 条库存线束，最高 {max_circuits} 芯）",
            "evidence_tier": ws.evidence_tier,
            "boards": len(ws.boards),
            "harnesses": len(ws.inventory),
            "max_circuits": max_circuits,
        })
    m1_avail = bool(m1_cases)
    notice = (
        f"已加载 {len(m1_cases)} 个本地 M1 真实案例。"
        if m1_avail
        else "非源码包环境或当前目录不含本地 cases/case01~03.json，已跳过 M1 案例；请改用以下 5 套内置 synthetic_benchmark 场景。"
    )
    return {
        "m1_cases": m1_cases,
        "m1_cases_available": m1_avail,
        "m1_cases_notice": notice,
        "synthetic_benchmarks": synthetic,
        "scenarios": m1_cases + synthetic,
        "counts": {"m1_real_eda": len(m1_cases), "synthetic_benchmark": len(synthetic), "total": len(m1_cases) + len(synthetic)},
    }


def tool_review_harness(args: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic solve_v2 + recheck_v2 and return verdict + engineering summary."""
    ns, workspace, order, _, pending = _prepare_review(args, error_code="REVIEW_INPUT_ERROR")
    if pending is not None:
        return pending
    solve_result, recheck_proof = solve_and_recheck(workspace, order, backend=ns.backend, **_budget_kw(ns))
    if not recheck_proof.passed:
        raise ToolExecutionError("RECHECK_FAILED", f"独立复核失败，严禁放行: {recheck_proof.detail}", extra={"recheck_proof": recheck_proof.to_dict()})
    return {
        "verdict": solve_result.verdict,
        "snapshot_id": workspace.snapshot_id,
        "evidence_tier": workspace.evidence_tier,
        "continuity_status": workspace_continuity_status(workspace),
        "order": order.to_dict(),
        "solve_result": solve_result.to_dict(),
        "recheck_proof": recheck_proof.to_dict(),
        "summary_markdown": render_engineering_summary(workspace, order, solve_result, recheck_proof),
    }


def tool_check_mating(args: dict[str, Any]) -> dict[str, Any]:
    """Check mechanical and keying mating compatibility via ConnectorCatalog."""
    header = _req_str(args, "header")
    housing = _req_str(args, "housing")
    catalog = _load_catalog(_opt_str(args, "catalog_path"))
    payload = catalog.check_mating(header, housing).to_dict()
    payload["catalog_digest"] = catalog.digest()
    return payload


def tool_resolve_connector_view(args: dict[str, Any]) -> dict[str, Any]:
    """Resolve 4-view visual position to physical cavity ID, rejecting symmetric connectors."""
    part = _req_str(args, "part")
    face = _req_str(args, "face")
    key_orientation = _req_str(args, "key_orientation")
    position = _req_int(args, "position")
    reference_edge = _opt_str(args, "reference_edge") or "left"
    row = _opt_int(args, "row", 1)
    catalog = _load_catalog(_opt_str(args, "catalog_path"))
    spec = catalog.lookup(part)
    if spec is None:
        raise ToolExecutionError("PART_NOT_FOUND", f"知识库未找到料号/封装: {part!r}")
    res = resolve_visual_position(spec, face=face, key_orientation=key_orientation, position=position, reference_edge=reference_edge, row=row)
    payload = res.to_dict()
    payload["part_number"] = spec.part_number
    return payload


def tool_generate_report(args: dict[str, Any]) -> dict[str, Any]:
    """Validate out_dir safety, solve+recheck, and atomically export review bundle."""
    target_dir = validate_output_dir(_req_str(args, "out_dir"))
    ns, workspace, order, _, pending = _prepare_review(args, error_code="REPORT_INPUT_ERROR")
    if pending is not None:
        pending["exported"] = False
        return pending

    solve_result, recheck_proof = solve_and_recheck(workspace, order, None, backend=ns.backend, **_budget_kw(ns))
    if not recheck_proof.passed:
        raise ToolExecutionError("RECHECK_FAILED", f"独立复核失败，拒绝导出审阅包: {recheck_proof.detail}", extra={"recheck_proof": recheck_proof.to_dict()})

    target_dir.mkdir(parents=True, exist_ok=True)
    if solve_result.primary_solution is not None:
        written_sha = write_candidate_v2(target_dir / "candidate.json", solve_result.primary_solution.candidate)
        if written_sha != recheck_proof.candidate_sha256:
            raise ToolExecutionError("RECHECK_FAILED", "candidate.json 写入后摘要与独立复核证明不一致")

    matrix_cells = _compute_order_matrix_cells(workspace, order, solve_result)
    fleet_cover: FleetCoverResultV2 | None = None
    h_conn, t_conn, h_end, t_end = _default_connector_refs(workspace, order)
    active_hid = solve_result.primary_solution.harness_id if solve_result.primary_solution else (order.candidate_harnesses[0] if order.candidate_harnesses else None)
    active_h = workspace.inventory_map().get(active_hid) if active_hid else None
    is_y_branch = active_h is not None and len(active_h.ends) > 2
    if not is_y_branch and (ns.with_fleet or len(order.targets) >= 3 or len(workspace.inventory) >= 3):
        pairs = [(t.host_board_id or order.host_board_id, t.board_id) for t in order.targets]
        if pairs:
            fleet_cover = solve_fleet_cover(
                workspace, pairs, avoid_s0_mismating=bool(ns.avoid_s0_mismating),
                host_connector_ref=h_conn, target_connector_ref=t_conn, host_end_id=h_end, target_end_id=t_end,
            )
    summary = export_review_bundle(target_dir, workspace, order, solve_result, recheck_proof, matrix_cells=matrix_cells, fleet_cover=fleet_cover)
    summary["exported"] = True
    return summary


_REVIEW_PROPS: dict[str, Any] = {
    "case_path": {"type": "string", "description": "案例或工单 JSON 路径"},
    "order_text": {"type": "string", "description": "自然语言工单文本"},
    "scenario": {"type": "string", "description": "内置复杂基准场景名称"},
    "workspace": {"type": "string", "description": "V2 harness-workspace/2 清单 JSON 路径"},
    "v1_snapshot": {"type": "string", "description": "M1/M2 快照目录路径"},
    "backend": {"type": "string", "default": "stdlib_exact", "description": "求解后端"},
    "l3_node_budget": {"type": "integer", "minimum": 1, "description": "L3 B&B 最大搜索节点预算"},
}

_RO_ANN: dict[str, bool] = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_RW_ANN: dict[str, bool] = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

_BASE_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_scenarios",
        "description": "列出 3 个 M1 真实嘉立创工程案例（eda_verified）与 5 套复杂合成基准场景（synthetic_benchmark）及其说明。",
        "annotations": _RO_ANN,
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "review_harness",
        "description": "执行确定性线束兼容求解与独立认证复核（recheck_v2），返回 PASS/REPIN/UNSAT/NEEDS_CONFIRMATION 判定与工程摘要。",
        "annotations": _RO_ANN,
        "inputSchema": {"type": "object", "properties": _REVIEW_PROPS, "additionalProperties": True},
    },
    {
        "name": "check_mating",
        "description": "查询 ConnectorCatalog 校验板端座（header）与线端胶壳（housing）机械、节距、排数与防呆键位对插兼容性。",
        "annotations": _RO_ANN,
        "inputSchema": {
            "type": "object",
            "properties": {
                "header": {"type": "string", "description": "板端座料号 / LCSC / 封装别名"},
                "housing": {"type": "string", "description": "线端胶壳料号 / LCSC / 封装别名"},
                "catalog_path": {"type": "string", "description": "可选自定义 connector-catalog/1 JSON 路径"},
            },
            "required": ["header", "housing"],
            "additionalProperties": False,
        },
    },
    {
        "name": "resolve_connector_view",
        "description": "按 2D 刚体四视角几何将视觉位置编号换算为物理孔号；对无防呆对称连接器强制拒判（ambiguous_orientation=true）。",
        "annotations": _RO_ANN,
        "inputSchema": {
            "type": "object",
            "properties": {
                "part": {"type": "string", "description": "连接器料号 / LCSC / 封装别名"},
                "face": {"type": "string", "enum": ["mounting_surface", "solder_side", "mating_face", "wire_side"]},
                "key_orientation": {"type": "string", "description": "防呆朝向（如 boss_right / latch_top）"},
                "position": {"type": "integer", "minimum": 1, "description": "1-based 视觉位置编号"},
                "reference_edge": {"type": "string", "enum": ["left", "right", "top", "bottom"], "default": "left"},
                "row": {"type": "integer", "minimum": 1, "default": 1},
                "catalog_path": {"type": "string", "description": "可选自定义 connector-catalog/1 JSON 路径"},
            },
            "required": ["part", "face", "key_orientation", "position"],
            "additionalProperties": False,
        },
    },
    {
        "name": "generate_report",
        "description": "校验 out_dir 非冻结/源码目录后，运行确定性求解与独立复核并原子导出 8+1 件离线工程审阅包。",
        "annotations": _RW_ANN,
        "inputSchema": {
            "type": "object",
            "properties": {"out_dir": {"type": "string", "description": "审阅包输出目录"}, **_REVIEW_PROPS},
            "required": ["out_dir"],
            "additionalProperties": True,
        },
    },
]

_BASE_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "list_scenarios": tool_list_scenarios,
    "review_harness": tool_review_harness,
    "check_mating": tool_check_mating,
    "resolve_connector_view": tool_resolve_connector_view,
    "generate_report": tool_generate_report,
}

from .mcp_tools_ext import EXT_TOOL_DEFINITIONS, EXT_TOOL_HANDLERS  # noqa: E402

TOOL_DEFINITIONS: list[dict[str, Any]] = [*_BASE_TOOL_DEFINITIONS, *EXT_TOOL_DEFINITIONS]
TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {**_BASE_TOOL_HANDLERS, **EXT_TOOL_HANDLERS}


def dispatch_tool(name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Execute a registered MCP tool and return `(payload, is_error)`."""
    handler = TOOL_HANDLERS[name]
    try:
        return handler(arguments), False
    except ToolExecutionError as exc:
        return exc.to_payload(), True
    except InvalidToolParamsError:
        raise
    except Exception as exc:  # pragma: no cover - defensive boundary
        return {"ok": False, "error_code": type(exc).__name__, "error": str(exc)}, True


def format_tool_result(payload: dict[str, Any], *, is_error: bool) -> dict[str, Any]:
    """Wrap tool JSON payload into MCP CallToolResult structure."""
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, allow_nan=False)}],
        "structuredContent": payload,
        "isError": is_error,
    }
