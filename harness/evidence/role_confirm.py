"""Explicit per-pin role confirmation engine for scaffolded `roles_*.csv` tables."""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..adapters.parsers import EXTRA_ROLE_FIELDS, infer_electrical_attr, parse_role_table
from ..contracts import SCHEMA_WORKSPACE_V2
from ..io_utils import ConfirmationRequiredV2, atomic_write_bytes, atomic_write_json, is_exact_int, strict_json_object
from .board_inputs import read_board_inputs
from .role_checks import (
    _is_row_pending, _parse_extended_attributes, _parse_opt_int, _row_pending_cols, check_voltage_tolerance,
)
from .role_confirm_io import FORBIDDEN_AUTO_KEYS, load_confirmations_file, validate_confirmation_binding

_WILDCARD_WORDS: frozenset[str] = frozenset(
    {"*", "all", "any", "auto", "auto_confirm", "confirm_all", "approve_all", "accept_all", "suggested", "suggested_confirm", "todo", "keep", "default", "wildcard"}
)
_WILDCARD_SUBSTRS: tuple[str, ...] = ("*", "?", ",", "..")
_SPI_ROLES: frozenset[str] = frozenset(
    {"mosi", "miso", "sclk", "cs", *(f"{b}_{s}" for b in ("mosi", "miso", "sclk", "cs") for s in ("out", "in", "master", "slave"))}
)
PROTOCOL_VALID_ROLES: dict[str, frozenset[str]] = {
    "PWR": frozenset({"source", "sink", "bidir_pwr", "pass_through"}),
    "GND": frozenset({"gnd"}),
    "NC": frozenset({"nc"}),
    "SHIELD": frozenset({"shield", "chassis_shield", "drain", "frame_gnd"}),
    "UART": frozenset({"tx", "rx", "rts", "cts", "dtr", "dsr"}),
    "I2C": frozenset({"sda", "scl", "bidir_od"}),
    "SPI": _SPI_ROLES,
    "CAN": frozenset({"can_h", "can_l", "canh", "canl", "diff_p", "diff_n"}),
    "RS485": frozenset({"a", "b", "rs485_a", "rs485_b", "diff_p", "diff_n"}),
    "USB": frozenset({"dp", "dn", "d_p", "d_n", "diff_p", "diff_n"}),
    "LVDS": frozenset({"lvds_p", "lvds_n", "diff_p", "diff_n"}),
    "ETHERNET": frozenset({"tx_p", "tx_n", "rx_p", "rx_n", "diff_p", "diff_n"}),
    "SWD": frozenset({"swdio", "swclk", "swo", "bidir_pp", "out", "in"}),
    "PWM": frozenset({"pwm", "pwm_out", "pwm_in", "out", "in"}),
    "ADC": frozenset({"adc_in", "in"}),
    "RESET": frozenset({"reset", "out", "in", "bidir_od", "bidir_pp"}),
    "GPIO": frozenset({"out", "in", "bidir_pp", "bidir_od", "pwm", "pwm_out", "pwm_in", "adc_in", "reset"}),
    "CUSTOM": frozenset({"out", "in", "bidir_pp", "bidir_od", "pwm", "pwm_out", "pwm_in", "adc_in", "reset"}),
}
VALID_PROTOCOLS: frozenset[str] = frozenset(PROTOCOL_VALID_ROLES)
VALID_ROLES: frozenset[str] = frozenset().union(*PROTOCOL_VALID_ROLES.values())

_ROLE_DEFAULT_PROTOCOL: dict[str, str] = {
    **{r: "PWR" for r in PROTOCOL_VALID_ROLES["PWR"]},
    "gnd": "GND", "nc": "NC", "sda": "I2C", "scl": "I2C", "adc_in": "ADC", "reset": "RESET",
    **{r: "SHIELD" for r in PROTOCOL_VALID_ROLES["SHIELD"]},
    **{r: "UART" for r in PROTOCOL_VALID_ROLES["UART"]},
    **{r: "SPI" for r in _SPI_ROLES},
    **{r: "CAN" for r in ("can_h", "can_l", "canh", "canl")},
    **{r: "RS485" for r in ("a", "b", "rs485_a", "rs485_b")},
    **{r: "USB" for r in ("dp", "dn", "d_p", "d_n")},
    **{r: "LVDS" for r in ("lvds_p", "lvds_n")},
    **{r: "ETHERNET" for r in ("tx_p", "tx_n", "rx_p", "rx_n")},
    **{r: "SWD" for r in ("swdio", "swclk", "swo")},
    **{r: "PWM" for r in ("pwm", "pwm_out", "pwm_in")},
    **{r: "GPIO" for r in ("out", "in", "bidir_pp", "bidir_od")},
}


def _validate_target_write_path(path_value: Path | str, *, label: str) -> Path:
    """Enforce `harness.mcp_tools.validate_output_dir` (including `evidence/`) on target file parent."""
    from ..mcp_tools import ToolExecutionError, validate_output_dir

    raw_str = str(path_value).strip()
    if not raw_str:
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", label, f"{label} 不能为空")
    raw = Path(raw_str).expanduser()
    if raw.exists() and raw.is_dir():
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", raw_str, f"{label} 必须为文件路径而非目录: {raw_str}")
    parent_arg = raw.resolve().parent if raw.parent == Path(".") else raw.parent
    try:
        safe_parent = validate_output_dir(str(parent_arg))
    except ToolExecutionError as exc:
        raise ConfirmationRequiredV2(exc.error_code, raw_str, exc.message) from exc
    return safe_parent / raw.name


def _check_no_wildcard(val: str, *, field: str, loc: str) -> str:
    clean = val.strip()
    if not clean:
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", loc, f"{field} 不能为空")
    if clean.lower() in _WILDCARD_WORDS or any(tok in clean for tok in _WILDCARD_SUBSTRS):
        raise ConfirmationRequiredV2("AUTO_CONFIRM_FORBIDDEN", loc, f"禁止通配符或自动全选确认：{field}={clean!r}，必须逐引脚提交显式确认项")
    return clean


def _parse_entry(raw: Any, idx: int, *, default_board_id: str | None, require_board_id: bool) -> dict[str, Any]:
    loc = f"confirmations[{idx}]"
    if not isinstance(raw, Mapping):
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", loc, "每条确认项必须为对象")
    for bad_key in FORBIDDEN_AUTO_KEYS:
        if bad_key in raw:
            raise ConfirmationRequiredV2("AUTO_CONFIRM_FORBIDDEN", f"{loc}.{bad_key}", f"禁止批量/自动确认字段 {bad_key!r}，必须逐引脚显式确认")
    if "confirmed" in raw and raw["confirmed"] is not None:
        if not isinstance(raw["confirmed"], bool):
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{loc}.confirmed", "confirmed 必须为布尔值")
        if raw["confirmed"] is False:
            raise ConfirmationRequiredV2("CONFIRMATION_REJECTED_BY_ITEM", f"{loc}.confirmed", "条目显式标记 confirmed=false，拒绝放行")

    item_bid_raw = raw.get("board_id")
    item_bid: str | None = None
    if item_bid_raw is not None and str(item_bid_raw).strip() != "":
        if not isinstance(item_bid_raw, str):
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{loc}.board_id", "board_id 必须为字符串")
        item_bid = _check_no_wildcard(item_bid_raw, field="board_id", loc=f"{loc}.board_id")
    if default_board_id is not None and item_bid is not None and item_bid != default_board_id:
        raise ConfirmationRequiredV2("BOARD_ID_MISMATCH", f"{loc}.board_id", f"条目 board_id={item_bid!r} 与目标 {default_board_id!r} 不一致")
    eff_bid = item_bid or default_board_id
    if require_board_id and not eff_bid:
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", f"{loc}.board_id", "未指定顶层 board_id 时，每条确认项必须显式提供 board_id")

    conn_raw = raw.get("connector_ref") if raw.get("connector_ref") is not None else raw.get("connector")
    if not isinstance(conn_raw, str):
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", f"{loc}.connector_ref", "缺少必填字符串 connector_ref")
    conn_ref = _check_no_wildcard(conn_raw, field="connector_ref", loc=f"{loc}.connector_ref")

    pin_raw = next((raw[k] for k in ("pin", "cavity", "cavity_id") if raw.get(k) is not None), None)
    if is_exact_int(pin_raw) and pin_raw >= 1:
        pin_str = str(pin_raw)
    elif isinstance(pin_raw, str):
        pin_str = _check_no_wildcard(pin_raw, field="pin", loc=f"{loc}.pin")
    else:
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", f"{loc}.pin", "缺少必填引脚/孔号 pin（或 cavity）")

    role_raw = raw.get("role")
    if not isinstance(role_raw, str):
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", f"{loc}.role", "缺少必填显式角色 role")
    role_val = _check_no_wildcard(role_raw, field="role", loc=f"{loc}.role").lower()
    if role_val not in VALID_ROLES:
        raise ConfirmationRequiredV2("INVALID_ROLE", f"{loc}.role", f"非法电气角色 {role_raw!r}；可选: {', '.join(sorted(VALID_ROLES))}")

    proto_val: str | None = None
    if raw.get("protocol") is not None and str(raw.get("protocol")).strip() != "":
        if not isinstance(raw["protocol"], str):
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{loc}.protocol", "protocol 必须为字符串")
        proto_val = _check_no_wildcard(raw["protocol"], field="protocol", loc=f"{loc}.protocol").upper()
        if proto_val not in VALID_PROTOCOLS:
            raise ConfirmationRequiredV2("INVALID_PROTOCOL", f"{loc}.protocol", f"非法协议名 {raw['protocol']!r}")
        if role_val not in PROTOCOL_VALID_ROLES[proto_val]:
            raise ConfirmationRequiredV2("INVALID_ROLE", f"{loc}.role", f"角色 {role_val!r} 与协议 {proto_val!r} 不兼容")

    v_nom = _parse_opt_int(raw.get("voltage_nom_mv"), field="voltage_nom_mv", loc=f"{loc}.voltage_nom_mv", allow_negative=True)
    v_tol = _parse_opt_int(raw.get("max_tolerant_mv"), field="max_tolerant_mv", loc=f"{loc}.max_tolerant_mv", allow_negative=True)
    curr_ma = _parse_opt_int(raw.get("current_ma"), field="current_ma", loc=f"{loc}.current_ma")
    check_voltage_tolerance(v_nom, v_tol, loc=f"{loc}.max_tolerant_mv")

    sig = raw.get("signal") if raw.get("signal") is not None else raw.get("signal_name")
    if sig is not None and not isinstance(sig, str):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{loc}.signal", "signal 必须为字符串")
    notes = raw.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{loc}.notes", "notes 必须为字符串")

    return {
        "board_id": eff_bid, "connector_ref": conn_ref, "cavity": pin_str, "role": role_val, "protocol": proto_val,
        "voltage_nom_mv": v_nom, "max_tolerant_mv": v_tol, "current_ma": curr_ma,
        "signal": sig.strip() if isinstance(sig, str) and sig.strip() else None,
        "notes": notes.strip() if isinstance(notes, str) else None,
        "extended": _parse_extended_attributes(raw, loc),
    }


def _resolve_workspace_file(workspace_path: Path | str) -> Path:
    p = Path(str(workspace_path).strip()).expanduser()
    return (p / "workspace.json") if p.is_dir() else p


def _apply_board_confirmations(
    *, board_id: str | None, src_csv: Path, dst_csv: Path, entries: list[dict[str, Any]],
) -> tuple[str, dict[str, Any], list[str]]:
    if not src_csv.is_file():
        raise ConfirmationRequiredV2("ROLES_FILE_NOT_FOUND", str(src_csv), f"未找到角色表文件: {src_csv}")

    reader = csv.DictReader(io.StringIO(src_csv.read_bytes().decode("utf-8-sig"), newline=""))
    fieldnames = [f.strip() for f in (reader.fieldnames or []) if f and f.strip()]
    if len(fieldnames) != len(set(fieldnames)):
        raise ConfirmationRequiredV2("ROLES_CSV_SCHEMA", str(src_csv), "角色表包含重复列")
    conn_col = "connector_ref" if "connector_ref" in fieldnames else ("connector" if "connector" in fieldnames else None)
    cav_col = next((c for c in ("cavity", "cavity_id", "pin") if c in fieldnames), None)
    if not conn_col or not cav_col:
        raise ConfirmationRequiredV2("ROLES_CSV_SCHEMA", str(src_csv), "角色表缺少 connector_ref/connector 或 cavity/pin 列")
    for req_col in ("protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma"):
        if req_col not in fieldnames:
            fieldnames.append(req_col)
    for col in (*EXTRA_ROLE_FIELDS, "signal", "notes"):
        if col not in fieldnames and any(col in e["extended"] or e.get(col) is not None for e in entries):
            fieldnames.append(col)

    rows: list[dict[str, str]] = []
    index_by_pin: dict[tuple[str, str], int] = {}
    for row in reader:
        cleaned = {k.strip(): (v.strip() if isinstance(v, str) else "") for k, v in row.items() if k and k.strip()}
        for col in fieldnames:
            cleaned.setdefault(col, "")
        key = (cleaned[conn_col], cleaned[cav_col])
        if key in index_by_pin:
            raise ConfirmationRequiredV2("DUPLICATE_ENDPOINT", str(src_csv), f"角色表重复引脚 {key[0]}.{key[1]}")
        index_by_pin[key] = len(rows)
        rows.append(cleaned)

    warnings: list[str] = []
    for entry in entries:
        key = (entry["connector_ref"], entry["cavity"])
        if key not in index_by_pin:
            avail = ", ".join(f"{c}.{p}" for c, p in sorted(index_by_pin))
            raise ConfirmationRequiredV2("UNKNOWN_PIN", f"{src_csv}#{key[0]}.{key[1]}", f"角色表 {src_csv.name} 不存在引脚 {key[0]}.{key[1]}（可选: {avail or '无'}）")
        row = rows[index_by_pin[key]]
        role_val = entry["role"]
        existing_proto = row.get("protocol", "").strip().upper()
        if entry["protocol"] is not None:
            proto = entry["protocol"]
        elif existing_proto and existing_proto != "TODO":
            proto = existing_proto
            if proto in PROTOCOL_VALID_ROLES and role_val not in PROTOCOL_VALID_ROLES[proto]:
                raise ConfirmationRequiredV2("INVALID_ROLE", f"{src_csv}#{key[0]}.{key[1]}", f"角色 {role_val!r} 与现有协议 {proto!r} 不兼容")
        else:
            proto = _ROLE_DEFAULT_PROTOCOL.get(role_val) or ""
            if not proto:
                raise ConfirmationRequiredV2("INVALID_PROTOCOL", f"{src_csv}#{key[0]}.{key[1]}", f"引脚 {key[0]}.{key[1]} 原协议为 TODO 且角色 {role_val!r} 需显式指定 protocol")

        row["protocol"], row["role"] = proto, role_val
        if entry["voltage_nom_mv"] is not None:
            row["voltage_nom_mv"] = str(entry["voltage_nom_mv"])
        elif row.get("voltage_nom_mv", "").upper() == "TODO":
            row["voltage_nom_mv"] = "0" if proto in ("GND", "SHIELD") else ""
            if proto not in ("GND", "SHIELD", "NC"):
                warnings.append(f"{key[0]}.{key[1]} 未显式提供 voltage_nom_mv，已保留为空（不猜测电平）")
        elif proto in ("GND", "SHIELD") and not row.get("voltage_nom_mv"):
            row["voltage_nom_mv"] = "0"

        if entry["max_tolerant_mv"] is not None:
            row["max_tolerant_mv"] = str(entry["max_tolerant_mv"])
        elif row.get("max_tolerant_mv", "").upper() == "TODO":
            row["max_tolerant_mv"] = "0" if proto in ("GND", "SHIELD") else ""
            if proto not in ("GND", "SHIELD", "NC"):
                warnings.append(f"{key[0]}.{key[1]} 未显式提供 max_tolerant_mv，已保留为空（不套用标称电平）")
        elif proto in ("GND", "SHIELD") and not row.get("max_tolerant_mv"):
            row["max_tolerant_mv"] = "0"

        eff_v_nom = _parse_opt_int(row.get("voltage_nom_mv"), field="voltage_nom_mv", loc=f"{key[0]}.{key[1]}", allow_negative=True)
        eff_v_tol = _parse_opt_int(row.get("max_tolerant_mv"), field="max_tolerant_mv", loc=f"{key[0]}.{key[1]}", allow_negative=True)
        if proto == "PWR" and eff_v_nom is None:
            raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", f"{src_csv}#{key[0]}.{key[1]}", f"引脚 {key[0]}.{key[1]} 为 PWR，必须显式提供 voltage_nom_mv，禁止留空自动放行")
        check_voltage_tolerance(eff_v_nom, eff_v_tol, loc=f"{src_csv}#{key[0]}.{key[1]}")

        if entry["current_ma"] is not None:
            row["current_ma"] = str(entry["current_ma"])
        elif row.get("current_ma", "").upper() == "TODO":
            row["current_ma"] = ""

        if entry["signal"] is not None and "signal" in fieldnames:
            row["signal"] = entry["signal"]
        if entry["notes"] is not None and "notes" in fieldnames:
            row["notes"] = entry["notes"]
        elif "notes" in fieldnames and "改为 CONFIRMED" in row.get("notes", ""):
            row["notes"] = row["notes"].replace("请核对电平/耐压/电流后改为 CONFIRMED", "已人工显式确认")
        row.update(entry["extended"])
        try:
            attr = infer_electrical_attr(row.get("net_name", ""), override=row)
        except ValueError as exc:
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{src_csv}#{key[0]}.{key[1]}", str(exc)) from exc
        if eff_v_nom is not None and not attr.voltage_min_mv <= eff_v_nom <= attr.voltage_max_mv:
            raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", f"{src_csv}#{key[0]}.{key[1]}", "标称电压超出声明的电压范围")
        # Legacy hand-written tables without tracking stay untracked. Never label untouched rows as confirmed.
        if "confirm_status" in fieldnames:
            row["confirm_status"] = "CONFIRMED"

    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)

    pending_pins: list[dict[str, Any]] = []
    explicit_confirmed, auto_safe = 0, 0
    for row in rows:
        status = row.get("confirm_status", "").strip().upper()
        if _is_row_pending(row):
            pending_pins.append({"board_id": board_id, "connector_ref": row[conn_col], "cavity": row[cav_col], "net_name": row.get("net_name") or row.get("net") or "", "confirm_status": status or "TODO", "todo_columns": _row_pending_cols(row)})
        elif status == "AUTO_SAFE":
            auto_safe += 1
        else:
            explicit_confirmed += 1

    summary = {
        "board_id": board_id, "roles_path": str(dst_csv), "confirmed_this_call": len(entries),
        "confirmed_count": explicit_confirmed + auto_safe, "explicit_confirmed_count": explicit_confirmed,
        "auto_safe_count": auto_safe, "remaining_pending_count": len(pending_pins), "total_rows": len(rows),
        "ready": len(pending_pins) == 0, "workspace_bound": False, "bound_role_table": None,
        "remaining_pending_pins": pending_pins,
    }
    return buf.getvalue(), summary, warnings


def confirm_board_roles(
    *,
    confirmations: Sequence[Mapping[str, Any]] | None = None,
    workspace_path: Path | str | None = None,
    board_id: str | None = None,
    roles_path: Path | str | None = None,
    out_path: Path | str | None = None,
    bind_workspace: bool = True,
    extra_args: Mapping[str, Any] | None = None,
    confirmations_file: Path | str | None = None,
) -> dict[str, Any]:
    """Explicitly confirm pins in scaffolded `roles_*.csv` tables with write protection and completeness audit."""
    file_items: list[Any] = []
    merged_extra: dict[str, Any] = dict(extra_args or {})
    if confirmations_file is not None:
        file_items, file_extra = load_confirmations_file(confirmations_file)
        file_extra.setdefault("workspace_id", None)
        if "workspace_id" in merged_extra and merged_extra["workspace_id"] != file_extra["workspace_id"]:
            raise ConfirmationRequiredV2("STALE_ROLE_CONFIRMATIONS", "workspace_id", "确认清单声明的工作区版本不一致")
        merged_extra.update(file_extra)

    ws_file = _resolve_workspace_file(workspace_path) if workspace_path else None
    norm_bid = _check_no_wildcard(board_id, field="board_id", loc="board_id") if (board_id and board_id.strip()) else None

    # Enforce write protection up front before touching any file on disk.
    validated_out = _validate_target_write_path(out_path, label="out_path") if out_path else None
    validated_roles = _validate_target_write_path(roles_path, label="roles_path") if (roles_path and validated_out is None) else (Path(str(roles_path).strip()).expanduser() if roles_path else None)
    if ws_file is not None and (bind_workspace or (roles_path is None and validated_out is None)):
        _validate_target_write_path(ws_file, label="workspace_path")

    if isinstance(confirmations, str) and (confirmations.strip().lower() in _WILDCARD_WORDS or any(t in confirmations for t in _WILDCARD_SUBSTRS)):
        raise ConfirmationRequiredV2("AUTO_CONFIRM_FORBIDDEN", "confirmations", "严禁通配符或字符串自动放行，必须逐引脚提交显式 confirmations 列表")
    if confirmations_file is not None:
        eff_confirmations: Any = [*file_items, *confirmations] if isinstance(confirmations, (list, tuple)) else (file_items if confirmations is None else confirmations)
    else:
        eff_confirmations = confirmations
    if eff_confirmations is None or not isinstance(eff_confirmations, (list, tuple)) or len(eff_confirmations) == 0:
        raise ConfirmationRequiredV2("EXPLICIT_CONFIRMATION_REQUIRED", "confirmations", "严禁空确认清单自动放行：请逐引脚提供非空显式 confirmations 列表")
    if roles_path is None and ws_file is None:
        raise ConfirmationRequiredV2("MISSING_ROLES_TARGET", "roles_path", "必须提供 roles_path 或 workspace_path 以定位待确认的角色表")

    require_item_bid = roles_path is None and norm_bid is None
    parsed_entries: list[dict[str, Any]] = []
    seen_keys: set[tuple[str | None, str, str]] = set()
    for idx, item in enumerate(eff_confirmations):
        parsed = _parse_entry(item, idx, default_board_id=norm_bid, require_board_id=require_item_bid)
        dedup_key = (parsed["board_id"], parsed["connector_ref"], parsed["cavity"])
        if dedup_key in seen_keys:
            raise ConfirmationRequiredV2("DUPLICATE_CONFIRMATION_ENTRY", f"confirmations[{idx}]", f"重复确认同一引脚: {parsed['connector_ref']}.{parsed['cavity']}")
        seen_keys.add(dedup_key)
        parsed_entries.append(parsed)

    ws_doc: dict[str, Any] | None = None
    board_entries_by_id: dict[str, dict[str, Any]] = {}
    if ws_file is not None:
        if not ws_file.is_file():
            raise ConfirmationRequiredV2("WORKSPACE_NOT_FOUND", str(ws_file), f"未找到工作区清单: {ws_file}")
        ws_doc = strict_json_object(ws_file.read_bytes(), str(ws_file))
        if ws_doc.get("schema") != SCHEMA_WORKSPACE_V2 or not isinstance(ws_doc.get("boards"), list):
            raise ConfirmationRequiredV2("WORKSPACE_SCHEMA", str(ws_file), f"工作区清单格式无效，需要 {SCHEMA_WORKSPACE_V2}")
        board_entries_by_id = {str(b["board_id"]): b for b in ws_doc["boards"] if isinstance(b, dict) and b.get("board_id")}

    validate_confirmation_binding(merged_extra, ws_doc.get("workspace_id") if ws_doc else None)

    if ws_file is not None:
        for board in board_entries_by_id.values():
            if "role_source_id" in board:
                read_board_inputs(ws_file.resolve().parent, board)

    grouped: dict[str | None, list[dict[str, Any]]] = {}
    for entry in parsed_entries:
        grouped.setdefault(entry["board_id"], []).append(entry)
    if (validated_out is not None or roles_path is not None) and len(grouped) > 1:
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", str(out_path or roles_path), "多板卡批量确认时不能指定单个角色表")

    planned: list[tuple[str | None, Path, str, dict[str, Any]]] = []
    all_warnings: list[str] = []
    for grp_bid, grp_entries in grouped.items():
        if roles_path is not None:
            src_csv = validated_roles if validated_roles is not None else Path(str(roles_path).strip()).expanduser()
            if ws_file is not None and "workspace_id" in merged_extra:
                board = board_entries_by_id.get(grp_bid, {})
                role_name = board.get("role_table") or board.get("role_table_draft") or f"roles_{grp_bid}.csv"
                if not board or (ws_file.parent / role_name).resolve() != src_csv.resolve():
                    raise ConfirmationRequiredV2("STALE_ROLE_CONFIRMATIONS", str(src_csv), "指定角色表与工作区板卡不一致")
            dst_csv = validated_out if validated_out is not None else _validate_target_write_path(src_csv, label="roles_path")
        else:
            assert ws_file is not None and grp_bid is not None
            if grp_bid not in board_entries_by_id:
                raise ConfirmationRequiredV2("UNKNOWN_BOARD", str(ws_file), f"工作区 {ws_file.name} 不存在板卡 {grp_bid!r}（可选: {sorted(board_entries_by_id)}）")
            board = board_entries_by_id[grp_bid]
            rel_roles = str(board.get("role_table") or board.get("role_table_draft") or f"roles_{grp_bid}.csv")
            src_csv = ws_file.parent / rel_roles
            dst_csv = validated_out if validated_out is not None else _validate_target_write_path(src_csv, label=f"roles_{grp_bid}.csv")
        csv_text, bsummary, warns = _apply_board_confirmations(board_id=grp_bid, src_csv=src_csv, dst_csv=dst_csv, entries=grp_entries)
        if bsummary["ready"]:
            parse_role_table(dst_csv, raw=csv_text.encode("utf-8"))
        if any(plan[1].resolve() == dst_csv.resolve() for plan in planned):
            raise ConfirmationRequiredV2("ROLES_CSV_SCHEMA", str(dst_csv), "多块板卡不能同时写入同一角色表")
        planned.append((grp_bid, dst_csv, csv_text, bsummary))
        all_warnings.extend(warns)

    bound_tables: dict[str, str] = {}
    ws_dirty = False
    for grp_bid, dst_csv, csv_text, bsummary in planned:
        atomic_write_bytes(dst_csv, csv_text.encode("utf-8"))
        if bsummary["ready"]:
            if ws_file is not None and ws_doc is not None and bind_workspace and grp_bid in board_entries_by_id:
                rel_posix = Path(os.path.relpath(dst_csv.resolve(), ws_file.resolve().parent)).as_posix()
                board_entries_by_id[grp_bid]["role_table"] = rel_posix
                bsummary["workspace_bound"] = True
                bsummary["bound_role_table"] = rel_posix
                bound_tables[grp_bid] = rel_posix
                ws_dirty = True
    if ws_dirty and ws_file is not None and ws_doc is not None:
        atomic_write_json(ws_file, ws_doc)

    board_results = [item[3] for item in planned]
    single = board_results[0] if len(board_results) == 1 else None
    total_pending = sum(b["remaining_pending_count"] for b in board_results)
    return {
        "ok": True, "board_id": single["board_id"] if single is not None else None,
        "roles_path": single["roles_path"] if single is not None else None, "confirmed_this_call": len(parsed_entries),
        "confirmed_count": sum(b["confirmed_count"] for b in board_results),
        "explicit_confirmed_count": sum(b["explicit_confirmed_count"] for b in board_results),
        "auto_safe_count": sum(b["auto_safe_count"] for b in board_results),
        "remaining_pending_count": total_pending, "total_rows": sum(b["total_rows"] for b in board_results),
        "ready": total_pending == 0, "workspace_bound": bool(bound_tables), "bound_role_tables": bound_tables,
        "remaining_pending_pins": [p for b in board_results for p in b["remaining_pending_pins"]],
        "warnings": all_warnings, "boards": board_results,
    }


__all__ = ["PROTOCOL_VALID_ROLES", "VALID_PROTOCOLS", "VALID_ROLES", "confirm_board_roles"]
