"""CLI subcommand handler for `confirm-roles` (explicit per-pin role confirmation)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ..evidence.role_confirm import confirm_board_roles
from .common import EXIT_OK, _emit_json


def _parse_pin_shorthand(spec: str) -> dict[str, Any]:
    """Parse `[board_id:]<connector>:<pin>=<role>[,k=v,...]` into a confirmation entry dict."""
    if "=" not in spec:
        raise ValueError(f"--pin 格式错误，需要 [board_id:]<connector>:<pin>=<role>[,k=v,...]: {spec!r}")
    lhs, rhs = spec.split("=", 1)
    lhs_parts = [p.strip() for p in lhs.split(":")]
    if len(lhs_parts) == 2:
        item: dict[str, Any] = {"connector_ref": lhs_parts[0], "pin": lhs_parts[1]}
    elif len(lhs_parts) == 3:
        item = {"board_id": lhs_parts[0], "connector_ref": lhs_parts[1], "pin": lhs_parts[2]}
    else:
        raise ValueError(f"--pin 引脚定位段需要 <connector>:<pin> 或 <board_id>:<connector>:<pin>: {lhs!r}")

    tokens = [t.strip() for t in rhs.split(",") if t.strip()]
    if not tokens:
        raise ValueError(f"--pin 缺少角色定义: {spec!r}")
    if "=" not in tokens[0]:
        item["role"] = tokens[0]
        kv_tokens = tokens[1:]
    else:
        kv_tokens = tokens

    for tok in kv_tokens:
        if "=" not in tok:
            raise ValueError(f"--pin 附加属性需要 key=value 格式: {tok!r}")
        k, v = tok.split("=", 1)
        key, val = k.strip(), v.strip()
        if key == "confirmed":
            low = val.lower()
            item[key] = True if low == "true" else (False if low == "false" else val)
        else:
            item[key] = val
    return item


def _load_json_confirmations(raw_text: str, source: str) -> tuple[list[Any], dict[str, Any]]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source} 不是合法 JSON: {exc}") from exc
    if isinstance(parsed, list):
        return parsed, {}
    if isinstance(parsed, dict):
        extra = {k: v for k, v in parsed.items() if k != "confirmations"}
        items = parsed.get("confirmations")
        if items is None:
            return [], extra
        if isinstance(items, list):
            return items, extra
        return [items], extra
    raise ValueError(f"{source} 必须为 JSON 数组或含 confirmations 字段的对象")


def _cmd_confirm_roles(args: argparse.Namespace) -> int:
    confirmations: list[Any] = []
    extra_args: dict[str, Any] = {}

    if getattr(args, "confirm_file", None):
        cpath = Path(args.confirm_file)
        if not cpath.is_file():
            raise FileNotFoundError(f"未找到确认清单文件: {cpath}")
        items, extra = _load_json_confirmations(cpath.read_text(encoding="utf-8-sig"), str(cpath))
        confirmations.extend(items)
        extra_args.update(extra)

    if getattr(args, "confirm_json", None):
        items, extra = _load_json_confirmations(args.confirm_json, "--confirm-json")
        confirmations.extend(items)
        extra_args.update(extra)

    for pin_spec in getattr(args, "pin", None) or ():
        confirmations.append(_parse_pin_shorthand(pin_spec))

    result = confirm_board_roles(
        confirmations=confirmations,
        workspace_path=getattr(args, "workspace", None),
        board_id=getattr(args, "board", None),
        roles_path=getattr(args, "roles_file", None),
        out_path=getattr(args, "out", None),
        bind_workspace=not bool(getattr(args, "no_bind_workspace", False)),
        extra_args=extra_args or None,
    )
    if args.json:
        _emit_json(result)
    else:
        status = "READY" if result["ready"] else "PENDING"
        print(
            f"[ROLES {status}] confirmed_this_call={result['confirmed_this_call']} "
            f"confirmed={result['confirmed_count']}/{result['total_rows']} "
            f"remaining_pending={result['remaining_pending_count']} "
            f"workspace_bound={result['workspace_bound']}"
        )
        for b in result["boards"]:
            print(
                f"  - board={b['board_id'] or '-'} file={b['roles_path']} "
                f"confirmed={b['confirmed_count']}/{b['total_rows']} "
                f"pending={b['remaining_pending_count']} ready={b['ready']}"
            )
        for warn in result["warnings"]:
            print(f"  [WARN] {warn}")
    return EXIT_OK


__all__ = ["_cmd_confirm_roles"]
