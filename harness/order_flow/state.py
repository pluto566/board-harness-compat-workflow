"""Mutable constraint-state transitions and incremental PatchOp application."""

from __future__ import annotations

import copy
from typing import Any

from ..io_utils import IssueV2
from .vocabulary import VALID_PATCH_OPS


def apply_operations_to_state(
    base_state: dict[str, Any],
    operations: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[IssueV2]]:
    """Apply deterministic PatchOp mutations (set|add|remove|relax|resolve_uncertainty)."""
    state = copy.deepcopy(base_state)
    issues: list[IssueV2] = []
    for idx, raw_op in enumerate(operations):
        op_data = (
            raw_op["value"]
            if isinstance(raw_op, dict) and "op" not in raw_op and "value" in raw_op
            else raw_op
        )
        if not isinstance(op_data, dict):
            issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]", "操作项必须为对象"))
            continue
        op = op_data.get("op")
        field = op_data.get("field")
        val = op_data.get("value")
        if op not in VALID_PATCH_OPS or not isinstance(field, str) or not field.strip():
            issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]", f"非法增量操作 op={op!r}, field={field!r}"))
            continue
        if field == "protected_signals" and op in ("remove", "relax", "set"):
            issues.append(IssueV2("SAFETY_OVERRIDE_FORBIDDEN", f"operations[{idx}]", "禁止通过工单或补丁取消或削弱安全保护信号"))
            continue
        if op == "set":
            if field == "candidate_harnesses":
                harnesses = [val] if isinstance(val, str) else list(val or [])
                state["candidate_harnesses"] = harnesses
                if len(harnesses) == 1:
                    state["inventory_mode"] = "specific"
                elif len(harnesses) > 1:
                    state["inventory_mode"] = "candidate_pool"
            elif field == "locks":
                state["locks"] = list(val or [])
            else:
                state[field] = val
        elif op == "add":
            if field in ("locks", "targets", "candidate_harnesses", "protected_signals_add", "max_moved_by_end"):
                current = list(state.get(field) or [])
                items = val if isinstance(val, list) else [val]
                for item in items:
                    if item not in current:
                        current.append(item)
                state[field] = current
            elif field == "movable_ends":
                current = list(state.get("movable_ends") or [])
                items = val if isinstance(val, list) else [val]
                for item in items:
                    e = str(item).strip().upper()
                    if e not in current:
                        current.append(e)
                state["movable_ends"] = current
            else:
                state[field] = val
        elif op == "remove":
            if field == "locks":
                locks = list(state.get("locks") or [])
                if isinstance(val, dict) and "end_id" in val:
                    end_target = str(val["end_id"]).strip().upper()
                    cav_remove = {str(c).strip() for c in val.get("cavities", ())}
                    kept = []
                    for lk in locks:
                        lval = lk["value"] if isinstance(lk, dict) and "value" in lk else lk
                        if lval.get("end_id") != end_target:
                            kept.append(lk)
                            continue
                        if lval.get("kind") in ("physical", "empty") and cav_remove:
                            rem = [c for c in lval.get("cavities", ()) if str(c) not in cav_remove]
                            if rem:
                                updated = copy.deepcopy(lk)
                                (updated["value"] if "value" in updated else updated)["cavities"] = rem
                                kept.append(updated)
                        elif not cav_remove:
                            continue
                        else:
                            kept.append(lk)
                    state["locks"] = kept
                else:
                    state["locks"] = []
            elif field == "max_moved":
                state["max_moved"] = None
            elif field == "movable_ends" and isinstance(val, (str, list)):
                rem_set = {str(x).strip().upper() for x in ([val] if isinstance(val, str) else val)}
                state["movable_ends"] = [e for e in (state.get("movable_ends") or []) if str(e).upper() not in rem_set]
            elif field == "targets" and isinstance(val, (str, list)):
                rem_b = set([val] if isinstance(val, str) else val)
                state["targets"] = [t for t in (state.get("targets") or []) if (t["board_id"] if isinstance(t, dict) else t) not in rem_b]
            else:
                state[field] = None
        elif op == "relax":
            if field == "max_moved":
                state["max_moved"] = val
            elif field == "movable_ends":
                current = list(state.get("movable_ends") or [])
                items = val if isinstance(val, list) else [val]
                for item in items:
                    e = str(item).strip().upper()
                    if e not in current:
                        current.append(e)
                state["movable_ends"] = current
            elif field == "locks":
                state, sub_issues = apply_operations_to_state(state, [{"op": "remove", "field": "locks", "value": val}])
                issues.extend(sub_issues)
            else:
                state[field] = val
        elif op == "resolve_uncertainty":
            if field == "locks" and isinstance(val, dict):
                target_end = str(val.get("end_id", "")).strip().upper()
                locks = []
                for lk in state.get("locks") or []:
                    lval = lk["value"] if isinstance(lk, dict) and "value" in lk else lk
                    if lval.get("kind") == "visual" and lval.get("end_id") == target_end and not lval.get("face"):
                        continue
                    locks.append(lk)
                locks.append({
                    "value": val,
                    "quote": raw_op.get("quote") if isinstance(raw_op, dict) else None,
                    "turn": raw_op.get("turn") if isinstance(raw_op, dict) else None,
                })
                state["locks"] = locks
                state["uncertainties"] = [
                    u for u in (state.get("uncertainties") or [])
                    if not (u.get("field") == "locks" and (not target_end or target_end in (u.get("quote") or "")))
                ]
            else:
                state[field] = val
    return state, issues


def draft_to_state(draft: dict[str, Any], *, base_state: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[IssueV2]]:
    """Extract normalized mutable constraint state from a grounded draft and apply its operations."""
    state: dict[str, Any] = copy.deepcopy(base_state) if base_state is not None else {
        "host_board": None,
        "host_connector": None,
        "targets": None,
        "inventory_mode": None,
        "candidate_harnesses": None,
        "movable_ends": None,
        "max_moved": None,
        "max_moved_by_end": [],
        "cost_preferences": None,
        "locks": [],
        "protected_signals_add": [],
        "uncertainties": [],
    }
    scalar_fields = (
        "host_board",
        "host_connector",
        "targets",
        "inventory_mode",
        "candidate_harnesses",
        "movable_ends",
        "max_moved",
        "cost_preferences",
    )
    for field in scalar_fields:
        claim = draft.get(field)
        if isinstance(claim, dict) and "value" in claim:
            state[field] = copy.deepcopy(claim["value"])
    for item in draft.get("max_moved_by_end") or ():
        if isinstance(item, dict) and "value" in item:
            state["max_moved_by_end"].append(copy.deepcopy(item["value"]))
    for lk in draft.get("locks") or ():
        if isinstance(lk, dict) and "value" in lk:
            state["locks"].append(copy.deepcopy(lk))
    for sig in draft.get("protected_signals_add") or ():
        if isinstance(sig, dict) and "value" in sig:
            val = str(sig["value"]).strip().upper()
            if val and val not in state["protected_signals_add"]:
                state["protected_signals_add"].append(val)
    state["uncertainties"] = copy.deepcopy(draft.get("uncertainties") or [])
    ops = draft.get("operations") or []
    if ops:
        state, op_issues = apply_operations_to_state(state, ops)
        return state, op_issues
    return state, []
