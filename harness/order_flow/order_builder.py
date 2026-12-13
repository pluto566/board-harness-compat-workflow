"""Non-fail-fast WorkOrderV2 builder collecting all domain/lock/inventory issues in one pass."""

from __future__ import annotations

from typing import Any

from ..contracts import (
    LockConstraint,
    SCHEMA_WORK_ORDER_V2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..contracts.signal_locks import signal_lock_hits
from ..io_utils import IssueV2, is_exact_int
from .end_resolver import (
    infer_cavities_for_end,
    infer_host_end_id,
    infer_target_end_id,
    workspace_end_ids,
)
from .lock_resolver import resolve_visual_lock, validate_lock_payload
from .order_input import UNCERTAINTY_CODES, decode_saved_order, read_cost_policy, validate_order_input
from .vocabulary import VALID_INVENTORY_MODES, extract_vocabulary


def _valid_cavities_for_end(
    workspace: WorkspaceEvidenceV2,
    end_id: str,
    *,
    host_end_id: str = "A",
    host_board_id: str | None,
    host_connector_ref: str,
    targets: list[TargetSpec],
    connector_ref: str | None = None,
    candidate_harnesses: tuple[str, ...] = (),
) -> set[str]:
    return infer_cavities_for_end(
        workspace,
        end_id,
        host_end_id=host_end_id,
        host_board_id=host_board_id,
        host_connector_ref=host_connector_ref,
        targets=targets,
        connector_ref=connector_ref,
        candidate_harnesses=candidate_harnesses,
    )


def build_work_order_v2(
    state: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    *,
    order_id: str,
    raw_text: str = "",
    source: str = "order-v2",
) -> tuple[WorkOrderV2 | None, list[IssueV2]]:
    """Non-fail-fast normalizer: collects ALL missing/invalid/ambiguous issues in one pass."""
    vocab = extract_vocabulary(workspace)
    issues: list[IssueV2] = []
    saved = state.get("schema") == SCHEMA_WORK_ORDER_V2
    original = state
    try:
        validate_order_input(state)
        if "schema" in state:
            state = decode_saved_order(state)
        cost_model, flags = read_cost_policy(state)
    except (KeyError, TypeError, ValueError) as exc:
        return None, [IssueV2("ORDER_SCHEMA", source, str(exc))]
    for u in state.get("uncertainties") or ():
        if not isinstance(u, dict):
            return None, [IssueV2("ORDER_SCHEMA", source, "待确认项必须是对象")]
        detail = u.get("detail") or "请确认该项要求。"
        if u.get("quote"):
            detail = f"{u['quote']!r}。{detail}"
        code = UNCERTAINTY_CODES.get(u.get("reason_code"), "DRAFT_UNCERTAIN")
        issues.append(IssueV2(code, f"{source}#{u.get('field', 'order')}", detail))
    bmap = workspace.board_map()
    imap = workspace.inventory_map()

    # 1. Host board & connector
    host_raw = state.get("host_board") or state.get("host_board_id")
    host_board_id = vocab.resolve_board(host_raw) if host_raw else vocab.default_host_board()
    if not host_board_id or host_board_id not in bmap:
        issues.append(IssueV2("UNKNOWN_HOST_BOARD", f"{source}#host_board", f"无法识别主板 {host_raw!r}"))
    host_conn = state.get("host_connector") or state.get("host_connector_ref")
    if host_board_id and host_board_id in bmap:
        conns = vocab.connectors_by_board.get(host_board_id, ())
        if not host_conn:
            host_conn = conns[0] if len(conns) == 1 else None
            if not host_conn:
                issues.append(IssueV2("MISSING_HOST_CONNECTOR", f"{source}#host_connector", f"主板 {host_board_id} 存在多个连接器，请明确位号"))
        elif host_conn not in conns:
            issues.append(IssueV2("UNKNOWN_CONNECTOR", f"{source}#host_connector", f"主板 {host_board_id} 不存在连接器 {host_conn!r}"))
    host_conn_ref = host_conn or "J1"
    raw_cand_hints = tuple(
        hid for hid in (state.get("candidate_harnesses") or ()) if isinstance(hid, str) and hid in imap
    )
    raw_targets = state.get("targets")
    explicit_target_ends = tuple(
        str(item["end_id"]).strip().upper()
        for item in (raw_targets or ())
        if isinstance(item, dict) and isinstance(item.get("end_id"), str) and item["end_id"].strip()
    )
    host_end_id = infer_host_end_id(
        workspace,
        state=state,
        host_board_id=host_board_id,
        host_connector_ref=host_conn_ref,
        candidate_harnesses=raw_cand_hints,
        target_end_hints=explicit_target_ends,
    )

    # 2. Target boards
    parsed_targets: list[TargetSpec] = []
    if not raw_targets:
        issues.append(IssueV2("TARGET_BOARDS", f"{source}#targets", "缺少明确的目标子板版本"))
    else:
        seen_target_keys: set[tuple[str, ...]] = set()
        for idx, item in enumerate(raw_targets):
            raw_bid = item["board_id"] if isinstance(item, dict) else str(item)
            resolved_bid = vocab.resolve_board(raw_bid)
            if not resolved_bid or resolved_bid not in bmap:
                issues.append(IssueV2("UNKNOWN_BOARD", f"{source}#targets[{idx}]", f"工作区未登记目标板 {raw_bid!r}"))
                continue
            conns = vocab.connectors_by_board.get(resolved_bid, ())
            cref = item.get("connector_ref") if isinstance(item, dict) else None
            if not cref:
                if len(conns) == 1:
                    cref = conns[0]
                else:
                    issues.append(IssueV2("MISSING_CONNECTOR", f"{source}#targets[{idx}]", f"目标板 {resolved_bid} 存在多个连接器，请明确位号"))
                    continue
            elif cref not in conns:
                issues.append(IssueV2("UNKNOWN_CONNECTOR", f"{source}#targets[{idx}]", f"目标板 {resolved_bid} 不存在连接器 {cref!r}"))
                continue
            raw_end_id = item.get("end_id") if isinstance(item, dict) else None
            end_id = (
                str(raw_end_id).strip().upper()
                if isinstance(raw_end_id, str) and raw_end_id.strip()
                else infer_target_end_id(
                    workspace,
                    board_id=resolved_bid,
                    connector_ref=cref,
                    host_end_id=host_end_id,
                    candidate_harnesses=raw_cand_hints,
                )
            )
            req_level = (item.get("requirement") if isinstance(item, dict) else None) or "required"
            group = (item.get("compat_group") if isinstance(item, dict) else None) or "default"
            target_host = item.get("host_board_id") if isinstance(item, dict) else None
            target_conn = item.get("host_connector_ref") if isinstance(item, dict) else None
            if (target_conn or host_conn_ref) not in vocab.connectors_by_board.get(target_host or host_board_id, ()):
                issues.append(IssueV2("UNKNOWN_CONNECTOR", f"{source}#targets[{idx}]", "目标对应的主板连接器不存在"))
                continue
            key = (target_host or host_board_id, target_conn or host_conn_ref, resolved_bid, cref, group, end_id)
            if key in seen_target_keys:
                issues.append(IssueV2("TARGET_BOARDS", f"{source}#targets[{idx}]", f"目标板 {resolved_bid}.{cref} 重复声明"))
                continue
            seen_target_keys.add(key)
            parsed_targets.append(
                TargetSpec(
                    board_id=resolved_bid,
                    connector_ref=cref,
                    end_id=end_id,
                    requirement=req_level,
                    compat_group=group,
                    host_board_id=target_host if saved else target_host or host_board_id,
                    host_connector_ref=target_conn if saved else target_conn or host_conn_ref,
                )
            )

    # 3. Inventory policy & candidate harnesses
    inv_mode = state.get("inventory_mode")
    cand_raw = state.get("candidate_harnesses")
    if inv_mode is None:
        if cand_raw is None:
            inv_mode = "specific"
        elif len(cand_raw) == 1:
            inv_mode = "specific"
        elif len(cand_raw) > 1:
            inv_mode = "candidate_pool"
        else:
            inv_mode = "auto_select"
    if inv_mode not in VALID_INVENTORY_MODES:
        issues.append(IssueV2("INVENTORY_POLICY", f"{source}#inventory_mode", f"不支持的库存模式 {inv_mode!r}"))
    cand_harnesses: list[str] = []
    if inv_mode in ("specific", "candidate_pool"):
        if not cand_raw:
            issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", "请明确库存线束编号，或指定自动选型"))
        else:
            for hid in cand_raw:
                if hid not in imap:
                    issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", f"工作区未登记库存线束 {hid!r}"))
                elif hid not in cand_harnesses:
                    cand_harnesses.append(hid)
    else:
        cand_harnesses = list(cand_raw) if cand_raw else list(vocab.harnesses)
        for hid in list(cand_harnesses):
            if hid not in imap:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{source}#candidate_harnesses", f"工作区未登记库存线束 {hid!r}"))

    # 4. Movable ends
    movable_raw = state.get("movable_ends")
    if "allow_repin" in state:
        if type(state["allow_repin"]) is not bool:
            issues.append(IssueV2("ORDER_SCHEMA", f"{source}#allow_repin", "allow_repin 必须为布尔值"))
        elif not state["allow_repin"]:
            if movable_raw:
                issues.append(IssueV2("CONFLICTING_CLAIMS", f"{source}#movable_ends", "禁改与允许改针的端别冲突"))
            movable_raw = []
    movable_ends: frozenset[str] = frozenset()
    scoped_cands = tuple(cand_harnesses) if cand_harnesses else raw_cand_hints
    valid_ends = set(workspace_end_ids(workspace, candidate_harnesses=scoped_cands))
    valid_ends.add(host_end_id)
    valid_ends.update(t.end_id for t in parsed_targets)
    if movable_raw is None:
        issues.append(IssueV2("MOVE_SCOPE", f"{source}#movable_ends", "请明确禁止改针或允许改针的端别"))
    else:
        normalized_ends = [str(e).strip().upper() for e in movable_raw]
        bad_ends = [e for e in normalized_ends if e not in valid_ends]
        if bad_ends:
            issues.append(IssueV2("MOVE_SCOPE", f"{source}#movable_ends", f"未知改针端别 {bad_ends}，可用端别为 {sorted(valid_ends)}"))
        movable_ends = frozenset(normalized_ends)

    # 5. Move limits & process constraints
    max_moved = state.get("max_moved")
    if max_moved is not None and (not is_exact_int(max_moved) or max_moved < 0):
        issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_moved", "全局移动上限须为非负整数"))
    max_cavity_span = state.get("max_cavity_span")
    if max_cavity_span is not None and (not is_exact_int(max_cavity_span) or max_cavity_span < 0):
        issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_cavity_span", "最大跨孔距离上限须为非负整数"))
    raw_repin_mode = state.get("repin_mode")
    repin_mode = "reuse_terminal" if raw_repin_mode is None else raw_repin_mode
    if repin_mode not in ("reuse_terminal", "recrimp_new"):
        issues.append(
            IssueV2(
                "REPIN_MODE",
                f"{source}#repin_mode",
                f"不支持的改针模式 {repin_mode!r}，可选: reuse_terminal / recrimp_new",
            )
        )
    by_end_pairs: list[tuple[str, int]] = []
    for item in state.get("max_moved_by_end", ()):
        eid = str(item["end_id"]).strip().upper()
        lim = item["limit"]
        if eid not in valid_ends:
            issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_moved_by_end", f"未知限额端别 {eid!r}"))
        elif eid in dict(by_end_pairs):
            if dict(by_end_pairs)[eid] != lim or not is_exact_int(lim):
                issues.append(IssueV2("CONFLICTING_CLAIMS", f"{source}#max_moved_by_end", f"{eid} 端移动上限冲突"))
        elif not is_exact_int(lim) or lim < 0:
            issues.append(IssueV2("MOVE_LIMIT", f"{source}#max_moved_by_end", f"{eid} 端移动上限须为非负整数"))
        else:
            by_end_pairs.append((eid, lim))

    # 6. Locks (tagged union: physical | empty | visual | signal)
    resolved_locks: list[LockConstraint] = []
    target_board_ids = tuple(t.board_id for t in parsed_targets)
    for idx, entry in enumerate(state.get("locks", ())):
        lval = entry["value"] if isinstance(entry, dict) and "value" in entry else entry
        lquote = entry.get("quote") if isinstance(entry, dict) else None
        lturn = entry.get("turn") if isinstance(entry, dict) else None
        lsource = entry["source"] if saved else f"{source}#locks[{idx}]"
        norm_lock, err = validate_lock_payload(lval, f"{source}#locks[{idx}]")
        if err is not None:
            issues.append(err)
            continue
        assert norm_lock is not None
        kind = norm_lock["kind"]
        if kind in ("physical", "empty", "visual") and norm_lock["end_id"] not in valid_ends:
            issues.append(
                IssueV2(
                    "LOCK_CAVITY" if kind != "visual" else "VIEW_UNRESOLVED",
                    f"{source}#locks[{idx}]",
                    f"未知锁孔端别 {norm_lock['end_id']!r}，可用端别为 {sorted(valid_ends)}",
                )
            )
            continue
        if kind in ("physical", "empty"):
            valid_cavs = _valid_cavities_for_end(
                workspace,
                norm_lock["end_id"],
                host_end_id=host_end_id,
                host_board_id=host_board_id,
                host_connector_ref=host_conn_ref,
                targets=parsed_targets,
                connector_ref=norm_lock.get("connector_ref"),
                candidate_harnesses=scoped_cands,
            )
            bad_cavs = [c for c in norm_lock["cavities"] if c not in valid_cavs]
            if bad_cavs:
                issues.append(
                    IssueV2(
                        "LOCK_CAVITY",
                        f"{source}#locks[{idx}]",
                        f"{norm_lock['end_id']} 端孔号 {bad_cavs} 超出工作区有效孔位 {sorted(valid_cavs)}",
                    )
                )
                continue
            resolved_locks.append(
                LockConstraint(
                    kind=kind,
                    end_id=norm_lock["end_id"],
                    connector_ref=norm_lock.get("connector_ref"),
                    cavities=tuple(norm_lock["cavities"]),
                    source=lsource,
                    quote=lquote,
                    turn=lturn,
                )
            )
        elif kind == "visual":
            vis_lock, vis_err = resolve_visual_lock(
                norm_lock,
                workspace,
                host_board_id=host_board_id,
                host_connector_ref=host_conn_ref,
                host_end_id=host_end_id,
                target_boards=target_board_ids,
                targets=tuple(parsed_targets),
                candidate_harnesses=scoped_cands,
                source=f"{source}#locks[{idx}]",
                quote=lquote,
                turn=lturn,
            )
            if vis_err is not None:
                issues.append(vis_err)
            elif vis_lock is not None:
                if saved and original["locks"][idx].get("resolved_cavity") != vis_lock.resolved_cavity:
                    issues.append(IssueV2("VIEW_UNRESOLVED", lsource, "工单中的视觉锁孔与当前证据换算结果不一致"))
                resolved_locks.append(vis_lock)
        else:
            resolved_locks.append(
                LockConstraint(
                    kind="signal",
                    end_id=norm_lock.get("end_id"),
                    connector_ref=norm_lock.get("connector_ref"),
                    signals=tuple(norm_lock["signals"]),
                    nets=tuple(norm_lock["nets"]),
                    source=lsource,
                    quote=lquote,
                    turn=lturn,
                )
            )

    # 7. Detect contradictory physical + empty locks on the exact same (end_id, cavity)
    phys_by_end: dict[str, set[str]] = {}
    empty_by_end: dict[str, set[str]] = {}
    for lk in resolved_locks:
        if lk.kind == "physical" and lk.end_id:
            phys_by_end.setdefault(lk.end_id, set()).update(lk.cavities)
        elif lk.kind == "visual" and lk.end_id and lk.resolved_cavity:
            phys_by_end.setdefault(lk.end_id, set()).add(lk.resolved_cavity)
        elif lk.kind == "empty" and lk.end_id:
            empty_by_end.setdefault(lk.end_id, set()).update(lk.cavities)
    for eid in sorted(set(phys_by_end) & set(empty_by_end)):
        overlap = sorted(phys_by_end[eid] & empty_by_end[eid])
        if overlap:
            issues.append(
                IssueV2("LOCK_CONFLICT", f"{source}#locks", f"{eid} 端孔位 {overlap} 同时被锁原线和锁空孔，约束自相矛盾")
            )

    # 8. Cost preferences & monotonic protected signals
    protected = workspace.protected_signals | frozenset(
        name.strip().upper()
        for field in ("protected_signals_add", "protected_signals")
        for name in state.get(field, ())
    )

    if issues:
        return None, issues

    assert host_board_id is not None
    order = WorkOrderV2(
        order_id=order_id,
        host_board_id=host_board_id,
        targets=tuple(parsed_targets),
        host_connector_ref=host_conn_ref,
        host_end_id=host_end_id,
        inventory_mode=inv_mode,
        candidate_harnesses=tuple(cand_harnesses),
        movable_ends=movable_ends,
        locks=tuple(resolved_locks),
        protected_signals=protected,
        max_moved=max_moved,
        max_moved_by_end=tuple(by_end_pairs),
        max_cavity_span=max_cavity_span,
        repin_mode=repin_mode,
        **flags,
        cost_model=cost_model,
        title=state.get("title", ""),
        top_k=state.get("top_k", 1),
        raw_text=state.get("raw_text", raw_text),
        source=state.get("source", source) if saved else source,
    )
    for lock in resolved_locks:
        if lock.kind != "signal":
            continue
        for hid in order.candidate_harnesses:
            if not signal_lock_hits(workspace, order, imap[hid], lock):
                issues.append(IssueV2("LOCK_SIGNAL", lock.source,
                                      f"{hid} 的当前线序未命中信号 {lock.signals} 或网络 {lock.nets}，请核实名称与端别"))
    if issues:
        return None, issues
    return order, []
