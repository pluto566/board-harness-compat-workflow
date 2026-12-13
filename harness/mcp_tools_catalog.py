"""MCP tool for safe dynamic connector catalog onboarding (`register_connector`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .catalog.onboarding import register_connector_spec
from .io_utils import ConfirmationRequiredV2
from .mcp_tools import (
    InvalidToolParamsError,
    ToolExecutionError,
    _opt_bool,
    _opt_int,
    _opt_str,
    _req_int,
    _req_str,
)


def _opt_bool_or_none(args: dict[str, Any], key: str) -> bool | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, bool):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为布尔值")
    return val


def _opt_str_seq(args: dict[str, Any], key: str) -> list[str]:
    raw = args.get(key)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为字符串数组")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise InvalidToolParamsError(f"参数 {key}[{idx}] 必须为非空字符串")
        out.append(item.strip())
    return out


def _opt_obj_seq(args: dict[str, Any], key: str) -> list[dict[str, Any]] | None:
    raw = args.get(key)
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为对象数组")
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InvalidToolParamsError(f"参数 {key}[{idx}] 必须为 JSON 对象")
    return raw


def _opt_num_or_none(args: dict[str, Any], key: str) -> float | int | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise InvalidToolParamsError(f"参数 {key!r} 必须为数值")
    return val


def tool_register_connector(args: dict[str, Any]) -> dict[str, Any]:
    """Register a `user_declared` connector safely into a catalog JSON with write-protection."""
    pitch_um = _opt_int(args, "pitch_um", -1) if args.get("pitch_um") is not None else None
    pitch_mm = _opt_num_or_none(args, "pitch_mm")
    try:
        return register_connector_spec(
            part_number=_req_str(args, "part_number"),
            series=_req_str(args, "series"),
            gender=_req_str(args, "gender"),
            circuits=_req_int(args, "circuits"),
            out_path=_req_str(args, "out_path"),
            manufacturer=_opt_str(args, "manufacturer") or "Generic",
            mounting=_opt_str(args, "mounting"),
            rows=_opt_int(args, "rows", 1),
            pitch_um=pitch_um,
            pitch_mm=pitch_mm,
            rated_voltage_mv=_req_int(args, "rated_voltage_mv") if args.get("rated_voltage_mv") is not None else None,
            rated_current_ma=_req_int(args, "rated_current_ma") if args.get("rated_current_ma") is not None else None,
            keying_code=_opt_str(args, "keying_code"),
            key_feature=_opt_str(args, "key_feature") or "unverified_keying",
            polarized=_opt_bool(args, "polarized", True),
            anti_reverse=_opt_bool_or_none(args, "anti_reverse"),
            symmetric_ambiguous=_opt_bool_or_none(args, "symmetric_ambiguous"),
            mating_series=_opt_str_seq(args, "mating_series"),
            mating_parts=_opt_str_seq(args, "mating_parts"),
            terminal_parts=_opt_str_seq(args, "terminal_parts"),
            footprint_aliases=_opt_str_seq(args, "footprint_aliases"),
            lcsc_part=_opt_str(args, "lcsc_part"),
            citations=_opt_str_seq(args, "citations"),
            cavities=_opt_obj_seq(args, "cavities"),
            views=_opt_obj_seq(args, "views"),
            workspace_path=_opt_str(args, "workspace_path"),
        )
    except ConfirmationRequiredV2 as exc:
        code = exc.issues[0].code if exc.issues else "CATALOG_ONBOARDING_ERROR"
        raise ToolExecutionError(code, str(exc), extra={"issues": [i.to_dict() for i in exc.issues]}) from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("CATALOG_ONBOARDING_ERROR", str(exc)) from exc


_RW_CATALOG_ANN: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

CATALOG_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "register_connector",
        "description": (
            "安全登记用户/AI 声明的连接器至 connector-catalog/1 JSON（强校验 out_path/workspace_path 写保护；"
            "强制 evidence_tier='user_declared'，未提供已核对 views 或无防呆时强制 symmetric_ambiguous=true）。"
        ),
        "annotations": _RW_CATALOG_ANN,
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_number": {"type": "string", "description": "连接器料号（MPN）"},
                "series": {"type": "string", "description": "连接器系列名"},
                "gender": {"type": "string", "enum": ["header", "housing", "plug", "receptacle"], "description": "公母/形态"},
                "circuits": {"type": "integer", "minimum": 1, "description": "电气回路/针数"},
                "out_path": {"type": "string", "description": "输出 connector-catalog/1 JSON 文件路径（受写保护校验）"},
                "manufacturer": {"type": "string", "default": "Generic"},
                "mounting": {"type": "string", "description": "安装方式（默认 tht_vertical / cable_free）"},
                "rows": {"type": "integer", "minimum": 1, "default": 1},
                "pitch_um": {"type": "integer", "minimum": 0, "description": "节距（微米 um，与 pitch_mm 二选一）"},
                "pitch_mm": {"type": "number", "minimum": 0, "description": "节距（毫米 mm，与 pitch_um 二选一）"},
                "rated_voltage_mv": {"type": "integer", "minimum": 0, "description": "额定耐压（mV，缺失时待确认）"},
                "rated_current_ma": {"type": "integer", "minimum": 0, "description": "额定载流（mA，同时用于自动生成的等额孔位，缺失时待确认）"},
                "keying_code": {"type": "string"},
                "key_feature": {"type": "string", "default": "unverified_keying"},
                "polarized": {"type": "boolean", "default": True},
                "anti_reverse": {"type": "boolean"},
                "symmetric_ambiguous": {"type": "boolean"},
                "mating_series": {"type": "array", "items": {"type": "string"}},
                "mating_parts": {"type": "array", "items": {"type": "string"}},
                "terminal_parts": {"type": "array", "items": {"type": "string"}},
                "footprint_aliases": {"type": "array", "items": {"type": "string"}},
                "lcsc_part": {"type": "string"},
                "citations": {"type": "array", "items": {"type": "string"}},
                "cavities": {"type": "array", "items": {"type": "object"}},
                "views": {"type": "array", "items": {"type": "object"}, "description": "已核对四视角顺序列表"},
                "workspace_path": {"type": "string", "description": "可选绑定的 harness-workspace/2 JSON 路径"},
            },
            "required": ["part_number", "series", "gender", "circuits", "out_path"],
            "additionalProperties": False,
        },
    }
]

CATALOG_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "register_connector": tool_register_connector,
}
