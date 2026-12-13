"""Mutable constraint-state transitions and incremental PatchOp application."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from ..io_utils import IssueV2
from .extractor_rule import extract_rules_v2
from .lock_resolver import validate_lock_payload
from .vocabulary import DRAFT_TOP_KEYS, VALID_PATCH_OPS

_PATCH_FIELDS = (DRAFT_TOP_KEYS - {"schema", "operations", "uncertainties"}) | {
    "host_end_id", "max_cavity_span", "repin_mode", "top_k", "allow_repin",
}
if TYPE_CHECKING:
    from ..contracts import WorkspaceEvidenceV2
    from .audit import AuditReport


def remember_blockers(state: dict, report: AuditReport | None, op_issues: list[IssueV2]) -> None:
    """Retain audit-only errors that cannot be rediscovered from normalized state on resume."""
    pending = state.setdefault("uncertainties", [])
    for finding in report.findings if report else ():
        if finding.severity != "ERROR" or any(
            u.get("quote") == finding.quote and u.get("field") == finding.field for u in pending
        ):
            continue
        pending.append({
            "field": finding.field, "quote": finding.quote, "turn": finding.turn,
            "reason_code": "UNSUPPORTED", "requires_restart": True,
            "detail": f"[{finding.code}] {finding.detail} 请从此前可信修订重新提交。",
        })
    for issue in op_issues:
        pending.append({
            "field": "operations", "reason_code": "UNSUPPORTED", "requires_restart": True,
            "detail": f"[{issue.code}] {issue.detail} 请从此前可信修订重新提交。",
        })


def _withdraw_lock(locks: list[dict], selector: Any, quote: Any) -> list[dict] | None:
    """Remove only the named cavities of one lock, preserving all other claims."""
    if not isinstance(selector, dict) or selector.get("kind", "physical") not in ("physical", "empty"):
        return None
    if quote is not None and (not isinstance(quote, str) or not quote.strip()):
        return None
    target, error = validate_lock_payload({"kind": "physical", **selector}, "locks")
    if error or target is None:
        return None
    holes = set(target["cavities"])
    matches = []
    for idx, claim in enumerate(locks):
        if not isinstance(claim, dict) or (quote is not None and claim.get("quote") != quote):
            continue
        value = claim.get("value", claim)
        if not isinstance(value, dict) or value.get("kind") not in ("physical", "empty"):
            continue
        if any(key in selector and value.get(key) != selector[key] for key in ("kind", "connector_ref")):
            continue
        lock, error = validate_lock_payload(value, "locks")
        if not error and lock and lock["end_id"] == target["end_id"] and holes.issubset(lock["cavities"]):
            matches.append(idx)
    if len(matches) != 1:
        return None
    idx = matches[0]
    updated = copy.deepcopy(locks[idx])
    value = updated.get("value", updated)
    value["cavities"] = [c for c in value["cavities"] if str(c).strip() not in holes]
    return locks[:idx] + ([updated] if value["cavities"] else []) + locks[idx + 1:]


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
        if field == "protected_signals" or (field == "protected_signals_add" and op != "add"):
            issues.append(IssueV2("SAFETY_OVERRIDE_FORBIDDEN", f"operations[{idx}]", "禁止通过工单或补丁取消或削弱安全保护信号"))
            continue
        if field not in _PATCH_FIELDS:
            issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]", f"不可直接修改字段 {field!r}"))
            continue
        if field == "locks" and op in ("remove", "relax"):
            kept = _withdraw_lock(state.get("locks") or [], val, op_data.get("target_quote"))
            if kept is None:
                issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]",
                                      "撤锁须按端别和孔号唯一命中现有锁，指定的原句也须匹配该锁"))
            else:
                state["locks"] = kept
        elif op == "set":
            if field == "candidate_harnesses":
                harnesses = [val] if isinstance(val, str) else list(val or [])
                state["candidate_harnesses"] = harnesses
                if len(harnesses) == 1:
                    state["inventory_mode"] = "specific"
                elif len(harnesses) > 1:
                    state["inventory_mode"] = "candidate_pool"
            elif field == "locks":
                if not isinstance(val, list):
                    issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]", "替换锁约束须明确提供列表"))
                    continue
                state["locks"] = copy.deepcopy(val)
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
            if field == "max_moved":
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
            else:
                state[field] = val
        elif op == "resolve_uncertainty":
            pending = list(state.get("uncertainties") or [])
            target_quote = op_data.get("target_quote")
            if target_quote or pending:
                matched = [u for u in pending if target_quote and u.get("quote") == target_quote
                           and u.get("field") == field
                           and not u.get("requires_restart")]
                if len(matched) != 1 or val is None or (field == "locks" and not isinstance(val, dict)):
                    issues.append(IssueV2("INVALID_PATCH", f"operations[{idx}]",
                                          "请用 target_quote 唯一指明待确认原句，并显式提供该约束的答案"))
                    continue
                pending.remove(matched[0])
                state["uncertainties"] = pending
            if field == "locks" and isinstance(val, dict):
                target_end = str(val.get("end_id", "")).strip().upper()
                locks = []
                replaced = False
                for lk in state.get("locks") or []:
                    lval = lk["value"] if isinstance(lk, dict) and "value" in lk else lk
                    if (not replaced and lval.get("kind") == "visual" and lval.get("end_id") == target_end
                            and not lval.get("face") and (not target_quote or lk.get("quote") == target_quote)):
                        replaced = True
                        continue
                    locks.append(lk)
                locks.append({
                    "value": val,
                    "quote": target_quote or raw_op.get("quote"),
                    "turn": raw_op.get("turn") if isinstance(raw_op, dict) else None,
                })
                state["locks"] = locks
            else:
                state[field] = val
    # Keep the entire edit atomic, including any earlier successful withdrawals.
    return (copy.deepcopy(base_state) if issues else state), issues


def lock_revision_valid(record: dict, revs: dict[str, dict], workspace: WorkspaceEvidenceV2) -> bool:
    """Revalidate recorded withdrawals on this ancestry, including pre-fix ledgers."""
    while record:
        parent = revs.get(record.get("parent_revision"), {})
        patches = record.get("turn_ops", [])
        if any(op.get("field") == "locks" and op.get("op") in ("remove", "relax", "set")
               for op in patches):
            initial = parent.get("constraints_state", {})
            before = initial
            # A hybrid turn may introduce a lock in text immediately before withdrawing it.
            if record.get("input_mode") == "hybrid":
                draft = extract_rules_v2([record["turns"][-1]], workspace)
                before, _ = draft_to_state(draft, base_state=initial or None)
            current = record["constraints_state"]["locks"]
            expected, issues = apply_operations_to_state(before, patches)
            if issues:
                if record.get("confirmation_digest") or current != initial.get("locks", []):
                    return False
            elif record.get("input_mode") == "structured_patch" and current != expected.get("locks", []):
                return False
        record = parent
    return True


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
            if (field in ("movable_ends", "max_moved", "cost_preferences")
                    and state.get(field) is not None and state[field] != claim["value"]):
                state.setdefault("uncertainties", []).append({
                    "field": field, "quote": claim.get("quote"), "turn": claim.get("turn"),
                    "reason_code": "CONFLICT", "detail": "与上一轮约束冲突，请明确更正或使用结构化补丁。",
                })
            else:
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
    state.setdefault("uncertainties", []).extend(copy.deepcopy(draft.get("uncertainties") or []))
    ops = draft.get("operations") or []
    if ops:
        state, op_issues = apply_operations_to_state(state, ops)
        return state, op_issues
    return state, []
