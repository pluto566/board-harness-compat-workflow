"""Decode the public work-order/2 contract separately from editing state and quoted drafts."""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from ..contracts import CostModel, LockConstraint, SCHEMA_WORK_ORDER_V2, TargetSpec, WorkOrderV2
from .vocabulary import DRAFT_TOP_KEYS

PERMISSIONS = ("allow_add_wire", "allow_park_wire", "allow_rehouse", "allow_adapter")
UNCERTAINTY_CODES = {
    "MISSING_VIEW_FRAME": "VIEW_UNRESOLVED",
    "SYMMETRIC_CONNECTOR": "SYMMETRIC_CONNECTOR",
    "CONFLICT": "CONFLICTING_CLAIMS",
}

STATE_FIELDS = (DRAFT_TOP_KEYS - {"schema", "operations"}) | {
    "host_board_id", "host_connector_ref", "host_end_id", "max_cavity_span", "repin_mode",
    "order_id", "title", "raw_text", "top_k", "allow_repin", "protected_signals",
}


def validate_order_input(raw: dict[str, Any]) -> None:
    """Do not silently drop a permission, typo or malformed list while normalizing."""
    allowed = {f.name for f in fields(WorkOrderV2)} if "schema" in raw else STATE_FIELDS
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"工单含无法识别的字段 {sorted(unknown)}")
    for key in ("targets", "locks", "max_moved_by_end", "uncertainties"):
        if raw.get(key) is None and key == "targets":
            continue
        if key in raw and not isinstance(raw[key], (list, tuple)):
            raise ValueError(f"{key} 必须是列表")
    for key in ("movable_ends", "candidate_harnesses", "protected_signals_add", "protected_signals"):
        values = raw.get(key)
        if values is None and key in ("movable_ends", "candidate_harnesses"):
            continue
        if key in raw and (not isinstance(values, (tuple, list, frozenset)) or
                           any(not isinstance(v, str) or not v.strip() for v in values)):
            raise ValueError(f"{key} 必须是字符串列表")
    for short, full in (("host_board", "host_board_id"), ("host_connector", "host_connector_ref")):
        if short in raw and full in raw and raw[short] != raw[full]:
            raise ValueError(f"{short} 和 {full} 指定的内容冲突")
    for target in raw.get("targets") or ():
        if isinstance(target, str):
            continue
        if (not isinstance(target, dict) or "board_id" not in target
                or set(target) - {f.name for f in fields(TargetSpec)}):
            raise ValueError("目标板必须包含 board_id 并且仅能包含 TargetSpec 字段")
    if "schema" not in raw:
        for limit in raw.get("max_moved_by_end", ()):
            if not isinstance(limit, dict) or set(limit) != {"end_id", "limit"}:
                raise ValueError("每端上限须包含 end_id 与 limit")


def _checked_flags(data: dict[str, Any], keys: tuple[str, ...]) -> dict[str, bool]:
    if not isinstance(data, dict):
        raise ValueError("权限设置必须为 JSON 对象")
    flags = {key: data.get(key, False) for key in keys}
    for key, flag in flags.items():
        if type(flag) is not bool:
            raise ValueError(f"{key} 必须为 JSON 布尔值 true 或 false")
    return flags


def _as_pairs(value: Any, label: str) -> tuple[tuple[str, int], ...]:
    if not isinstance(value, list) or not all(isinstance(pair, list) and len(pair) == 2 for pair in value):
        raise ValueError(f"{label} 必须为 [端别, 整数] 二元组列表")
    return tuple((key, number) for key, number in value)


def _decode_lock(item: dict[str, Any]) -> dict[str, Any]:
    """Require a tagged lock, then re-resolve every visual reference against current evidence."""
    lock = LockConstraint(**item)
    if not all(isinstance(v, list) for v in (item.get(k, []) for k in ("cavities", "signals", "nets"))):
        raise ValueError("锁孔、信号与网络均需使用列表")
    keys = ["kind", "end_id", "connector_ref"]
    if lock.kind == "visual":
        keys.extend(("part_number", "face", "key_orientation", "reference_edge", "position", "row"))
    elif lock.kind == "signal":
        keys.extend(("signals", "nets"))
    else:
        keys.append("cavities")
    value = {key: item[key] for key in keys if key in item}
    return {"value": value, "quote": lock.quote, "turn": lock.turn, "source": lock.source}


def decode_saved_order(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert serialized tuples, field names and lock tags to the validated editing representation."""
    if raw.get("schema") != SCHEMA_WORK_ORDER_V2:
        raise ValueError(f"工单 schema 不受支持 {raw.get('schema')!r}")
    if not raw.get("host_board_id") or "movable_ends" not in raw:
        raise ValueError("正式工单须明确提供 host_board_id 与 movable_ends")
    state = dict(raw)
    state["host_board"] = raw["host_board_id"]
    state["host_connector"] = raw.get("host_connector_ref", "J1")
    state["host_end_id"] = raw.get("host_end_id", "A")
    state["protected_signals_add"] = raw.get("protected_signals", ["PWR", "GND"])
    state["locks"] = [_decode_lock(item) for item in raw.get("locks", ())]
    state["max_moved_by_end"] = [
        {"end_id": end, "limit": limit}
        for end, limit in _as_pairs(raw.get("max_moved_by_end", []), "max_moved_by_end")
    ]
    return state


def read_cost_policy(state: dict[str, Any]) -> tuple[CostModel, dict[str, bool]]:
    if state.get("schema") == SCHEMA_WORK_ORDER_V2:
        flags = _checked_flags(state, (*PERMISSIONS, "allow_fix_miswired_protected"))
        costs = dict(state.get("cost_model", {}))
        costs["end_weights"] = _as_pairs(costs.get("end_weights", []), "cost_model.end_weights")
        return CostModel(**costs), flags
    prefs = state.get("cost_preferences")
    if prefs is None:
        prefs = {}
    flags = _checked_flags(prefs, PERMISSIONS)
    if set(prefs) - {*PERMISSIONS, "end_weights", "objective"}:
        raise ValueError("cost_preferences 含无法识别的字段")
    weights = []
    for w in prefs.get("end_weights", ()):
        if not isinstance(w, dict) or not isinstance(w.get("end_id"), str):
            raise ValueError("end_weights 必须提供端别与权重")
        weights.append((w["end_id"].strip().upper(), w["weight"]))
    return CostModel(end_weights=tuple(weights), objective=prefs.get("objective", "min_moves")), flags
