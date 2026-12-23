"""Independent UNSAT root-cause stage substantiation (zero solver imports)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2, CompatibilityFinding, HarnessTopologyV2, LockConstraint,
    TargetSpec, TerminalRef, WorkOrderV2, WorkspaceEvidenceV2,
)
from .actions import _rc_end_locks
from .certificates import _rc_spare_slot
from .circuit import _rc_simulate_assembly
from .matrix_check import _rc_verify_finding_message, _rc_verify_y_branch_combos
from .rules import RecheckErrorV2, _rc_check_mechanical, _rc_pair_ok
from .span_check import _rc_check_move_span, _rc_connector_cavities

_RC_KNOWN_ELECTRICAL_REDLINE_CODES = frozenset(
    {
        "ACTIVE_TO_NC_MISMATCH",
        "ISOLATION_DOMAIN_SHORT",
        "PWR_GND_SHORT",
        "PWR_SHIELD_SHORT",
        "POWER_TO_SIGNAL_SHORT",
        "REVERSE_POLARITY",
        "POWER_SOURCE_CONTENTION",
        "OVERVOLTAGE_INJECTION",
        "VOLTAGE_DOMAIN_MISMATCH",
        "OUTPUT_TO_GND_SHORT",
        "PUSH_PULL_CONTENTION",
        "LOGIC_LEVEL_MISMATCH",
        "CONNECTOR_VOLTAGE_EXCEEDED",
        "PROTOCOL_MISMATCH",
        "BUS_GROUP_MISMATCH",
        "POWER_NO_SOURCE",
        "PROTOCOL_ROLE_MISMATCH",
        "DIFF_POLARITY_REVERSED",
        "ACTIVE_POLARITY_MISMATCH",
        "UNDRIVEN_INPUT_PAIR",
        "CRIMP_PART_MISMATCH",
        "MAX_CRIMPS_EXCEEDED",
        "AWG_OUT_OF_RANGE",
        "UNKNOWN_CAVITY",
        "CURRENT_CAPACITY_EXCEEDED",
        "POWER_SOURCE_CURRENT_INSUFFICIENT",
        "RETURN_CAPACITY_EXCEEDED",
        "MISSING_COMMON_GROUND",
        "DIFF_PAIR_TWISTED_MISMATCH",
        "UNWIRED_POWER_RAIL",
        "UNWIRED_SIGNAL_PIN",
        "Y_BRANCH_COMBO_LIMIT_EXCEEDED",
    }
)


def _rc_mechanical_status(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    by_end: Mapping[str, Sequence[TargetSpec]],
) -> tuple[bool, list[CompatibilityFinding]]:
    """Independently check whether `stock` has missing ends or mechanical mating failures."""
    host = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    connectors = {
        end: [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in group]
        for end, group in by_end.items()
    }
    connectors[order.host_end_id] = [host]
    ends = stock.end_map()
    catalog = workspace.connector_catalog_map()
    missing_end = False
    mech_findings: list[CompatibilityFinding] = []
    for end, conns in connectors.items():
        if end not in ends:
            missing_end = True
            continue
        for conn in conns:
            findings = _rc_check_mechanical(ends[end], conn, catalog)
            if any(f.unverified_spec for f in findings):
                raise RecheckErrorV2("板座或胶壳规格待确认，不能独立证明无解")
            mech_findings.extend(findings)
    return missing_end, mech_findings


def _rc_kuhn_match_end(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    target_end: str,
    target_conns: Sequence[BoardConnectorV2],
    *,
    enforce_soft_policy: bool = False,
) -> HarnessTopologyV2 | None:
    """Independent Kuhn augmenting-path matching on `target_end`."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)
    conductors = [
        c for c in stock.conductors
        if any(t.end_id == target_end and not t.parked for t in c.terminals)
    ]
    if not conductors:
        return stock
    cav_lists = [_rc_connector_cavities(tc, catalog) for tc in target_conns]
    common = set.intersection(*(set(lst) for lst in cav_lists)) if cav_lists else set()
    right_slots: list[tuple[str, str]] = [("CAV", c) for c in cav_lists[0] if c in common]
    end_allowed = (not enforce_soft_policy) or (target_end in order.movable_ends)
    if order.allow_park_wire and end_allowed:
        right_slots.extend(("PARK", c.conductor_id) for c in conductors)

    locked_c: set[str] = set()
    forb_dest: set[str] = set()
    empty_locks: frozenset[str] = frozenset()
    if enforce_soft_policy:
        locked_c, forb_dest = _rc_end_locks(
            workspace, order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
        )
        empty_locks = order.empty_locks_for_end(target_end)

    by_end_conns = {target_end: list(target_conns)}
    adj: list[list[int]] = [[] for _ in conductors]
    pair_cache: dict[tuple[str, str, int], bool] = {}
    order_span = order.max_cavity_span
    for u, cond in enumerate(conductors):
        orig_term = next(t for t in cond.terminals if t.end_id == target_end and not t.parked)
        orig_cav = orig_term.cavity_id
        wire_locked = enforce_soft_policy and ((not end_allowed) or (cond.conductor_id in locked_c))
        h_term = next((t for t in cond.terminals if t.end_id == order.host_end_id and not t.parked), None)
        hp = host_conn.pin_by_cavity(h_term.cavity_id) if h_term is not None else None
        has_span = order_span is not None or cond.max_cavity_span is not None
        awg = cond.awg
        for v, (kind, val) in enumerate(right_slots):
            if kind == "PARK":
                if not wire_locked and val == cond.conductor_id:
                    adj[u].append(v)
                continue
            if enforce_soft_policy:
                if wire_locked and val != orig_cav:
                    continue
                if val in empty_locks:
                    continue
                if val != orig_cav and val in forb_dest:
                    continue
                if has_span and val != orig_cav:
                    try:
                        _rc_check_move_span(order, cond, target_end, orig_cav, val, host_conn, by_end_conns, stock, catalog)
                    except RecheckErrorV2:
                        continue
            if cond.is_floating:
                if _rc_spare_slot(cond, val, target_conns, catalog):
                    adj[u].append(v)
            elif hp is not None:
                assert h_term is not None
                ck = (h_term.cavity_id, val, awg)
                ok = pair_cache.get(ck)
                if ok is None:
                    ok = _rc_pair_ok(hp, target_conns, val, cond, host_spec, catalog)
                    pair_cache[ck] = ok
                if ok:
                    adj[u].append(v)

    match_r: dict[int, int] = {}

    def _dfs(u: int, seen: set[int]) -> bool:
        for v in adj[u]:
            if v in seen:
                continue
            seen.add(v)
            if v not in match_r or _dfs(match_r[v], seen):
                match_r[v] = u
                return True
        return False

    for u in range(len(conductors)):
        if not _dfs(u, set()):
            return None

    assign_u = {u: right_slots[v] for v, u in match_r.items()}
    by_cid = {conductors[u].conductor_id: assign_u[u] for u in range(len(conductors))}
    new_wires = []
    any_changed = False
    for c in stock.conductors:
        if c.conductor_id not in by_cid:
            new_wires.append(c)
            continue
        kind, val = by_cid[c.conductor_id]
        c_changed = False
        new_t = []
        for t in c.terminals:
            if t.end_id != target_end:
                new_t.append(t)
            elif kind == "PARK":
                if t.parked:
                    new_t.append(t)
                else:
                    c_changed = True
                    new_t.append(TerminalRef(t.end_id, t.cavity_id, t.connector_ref, t.crimp_part, True))
            elif not t.parked and t.cavity_id == val:
                new_t.append(t)
            else:
                c_changed = True
                new_t.append(TerminalRef(t.end_id, val, t.connector_ref, t.crimp_part, False))
        if c_changed:
            any_changed = True
            new_wires.append(c.with_terminals(tuple(new_t)))
        else:
            new_wires.append(c)
    return stock.with_conductors(tuple(new_wires)) if any_changed else stock


def _rc_hard_physical_all_ends(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    by_end: Mapping[str, Sequence[TargetSpec]],
) -> HarnessTopologyV2 | None:
    """Verify hard-physical matchability across EVERY required end and return cumulatively matched topology."""
    cur_topo = stock
    for end_id in sorted(by_end):
        t_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in by_end[end_id]]
        matched = _rc_kuhn_match_end(workspace, order, cur_topo, end_id, t_conns, enforce_soft_policy=False)
        if matched is None:
            return None
        cur_topo = matched
    return cur_topo


def _rc_soft_atom_active(order: WorkOrderV2, atom: str, target_ends: set[str]) -> bool:
    """Verify that a claimed MUS soft-policy atom actually exists on `order`."""
    parts = atom.split(":")
    kind = parts[0]
    if kind == "FIXED_END" and len(parts) == 2:
        end_id = parts[1]
        return end_id in (target_ends | {order.host_end_id}) and end_id not in order.movable_ends
    if kind == "LOCK_PHYSICAL" and len(parts) == 3:
        return parts[2] in order.physical_locks_for_end(parts[1])
    if kind == "LOCK_EMPTY" and len(parts) == 3:
        return parts[2] in order.empty_locks_for_end(parts[1])
    if kind == "LOCK_SIGNAL" and len(parts) == 2:
        return any(lk.kind == "signal" and parts[1] in lk.signals for lk in order.locks)
    if kind == "LOCK_NET" and len(parts) == 2:
        return any(lk.kind == "signal" and parts[1] in lk.nets for lk in order.locks)
    if kind == "PROTECTED_SIGNAL" and len(parts) == 2:
        return parts[1] in order.protected_signals
    if kind == "MAX_MOVED" and len(parts) == 2:
        return order.max_moved is not None and str(order.max_moved) == parts[1]
    if kind == "MAX_CAVITY_SPAN" and len(parts) == 2:
        return order.max_cavity_span is not None and str(order.max_cavity_span) == parts[1]
    if kind == "MAX_MOVED_END" and len(parts) == 3:
        return any(eid == parts[1] and str(lim) == parts[2] for eid, lim in order.max_moved_by_end)
    return False


def _rc_order_with_soft_atoms(
    order: WorkOrderV2, active_atoms: set[str], target_ends: set[str],
) -> WorkOrderV2:
    """Keep ONLY the soft constraints named in `active_atoms` to test MUS unsatisfiability."""
    movable = set(order.movable_ends)
    for eid in target_ends:
        if f"FIXED_END:{eid}" not in active_atoms:
            movable.add(eid)
    new_locks: list[LockConstraint] = []
    for eid in sorted(target_ends | {order.host_end_id}):
        phys = tuple(c for c in sorted(order.physical_locks_for_end(eid)) if f"LOCK_PHYSICAL:{eid}:{c}" in active_atoms)
        if phys:
            new_locks.append(LockConstraint(kind="physical", end_id=eid, cavities=phys))
        emp = tuple(c for c in sorted(order.empty_locks_for_end(eid)) if f"LOCK_EMPTY:{eid}:{c}" in active_atoms)
        if emp:
            new_locks.append(LockConstraint(kind="empty", end_id=eid, cavities=emp))
    for lk in order.locks:
        if lk.kind == "signal":
            sigs = tuple(s for s in lk.signals if f"LOCK_SIGNAL:{s}" in active_atoms)
            nets = tuple(n for n in lk.nets if f"LOCK_NET:{n}" in active_atoms)
            if sigs or nets:
                new_locks.append(LockConstraint(kind="signal", signals=sigs, nets=nets))
    prot = frozenset(s for s in order.protected_signals if f"PROTECTED_SIGNAL:{s}" in active_atoms)
    max_moved = order.max_moved if (order.max_moved is not None and f"MAX_MOVED:{order.max_moved}" in active_atoms) else None
    max_span = (
        order.max_cavity_span
        if (order.max_cavity_span is not None and f"MAX_CAVITY_SPAN:{order.max_cavity_span}" in active_atoms)
        else None
    )
    max_by_end = tuple(
        (eid, lim) for eid, lim in order.max_moved_by_end if f"MAX_MOVED_END:{eid}:{lim}" in active_atoms
    )
    return replace(
        order,
        movable_ends=frozenset(movable),
        locks=tuple(new_locks),
        protected_signals=prot,
        max_moved=max_moved,
        max_moved_by_end=max_by_end,
        max_cavity_span=max_span,
    )


def _rc_verify_mus_infeasible(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, diagnosed: HarnessTopologyV2,
    active_atoms: set[str], by_end: Mapping[str, Sequence[TargetSpec]], cap: int,
    *, compatible_fn: Callable, can_rewire_fn: Callable,
) -> None:
    """Reject a SOFT_POLICY MUS if keeping only its claimed constraints still allows a feasible rewiring."""
    target_ends = set(by_end)
    mus_order = _rc_order_with_soft_atoms(order, active_atoms, target_ends)
    def violates_empty_lock(topo):
        return any(
            t.cavity_id in mus_order.empty_locks_for_end(t.end_id)
            for c in topo.conductors for t in c.terminals if not t.parked
        )

    if not violates_empty_lock(diagnosed) and compatible_fn(workspace, mus_order, diagnosed, by_end, cap):
        raise RecheckErrorV2("伪造软策略根因被拦截: 仅保留宣称 MUS 约束时原线束已直接兼容")
    host = workspace.get_board(mus_order.host_board_id).get_connector(mus_order.host_connector_ref)
    connectors = {
        end: [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in group]
        for end, group in by_end.items()
    }
    connectors[mus_order.host_end_id] = [host]
    rewire_ok = can_rewire_fn(workspace, mus_order, diagnosed, connectors, by_end, cap)
    if rewire_ok is True:
        raise RecheckErrorV2("伪造软策略根因被拦截: 仅保留宣称 MUS 约束时独立复核存在可行改针")
    if rewire_ok is None and len(by_end) == 1 and mus_order.max_moved is None and not mus_order.max_moved_by_end:
        target_end = next(iter(by_end))
        cand_topo = _rc_kuhn_match_end(
            workspace, mus_order, diagnosed, target_end, connectors[target_end], enforce_soft_policy=True
        )
        if cand_topo is not None and not violates_empty_lock(cand_topo) and compatible_fn(workspace, mus_order, cand_topo, by_end, cap):
            raise RecheckErrorV2("伪造软策略根因被拦截: 仅保留宣称 MUS 约束时独立匹配存在可行改针")


def _rc_substantiate_unsat_stage(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    ids: tuple[str, ...],
    diagnosed: HarnessTopologyV2,
    cert,
    by_end: Mapping[str, Sequence[TargetSpec]],
    cap: int,
    *,
    compatible_fn: Callable,
    can_rewire_fn: Callable,
) -> None:
    """Independently substantiate the claimed UnsatCertificate stage and root-cause payload."""
    required = [t for group in by_end.values() for t in group]
    if cert.stage == "MECHANICAL":
        all_mech: list[CompatibilityFinding] = []
        for hid in ids:
            missing_end, mech = _rc_mechanical_status(workspace, order, workspace.get_harness(hid), by_end)
            if not missing_end and not mech:
                raise RecheckErrorV2(f"机械不可行证书与独立核验冲突: 候选线束 {hid} 机械配对兼容")
            all_mech.extend(mech)
        if all_mech:
            if not cert.findings:
                raise RecheckErrorV2("机械不可行诊断缺少具体机械冲突")
            claimed = {(f.severity, f.code) for f in cert.findings}
            expected = {(f.severity, f.code) for f in all_mech}
            if not (claimed <= expected):
                raise RecheckErrorV2("机械不可行诊断包含未核实的冲突代码")
            for cf in cert.findings:
                _rc_verify_finding_message(cf, "机械不可行诊断")
        return

    missing_end, diag_mech = _rc_mechanical_status(workspace, order, diagnosed, by_end)
    if missing_end or diag_mech:
        raise RecheckErrorV2(f"非机械阶段证书 {cert.stage} 与诊断线束 {diagnosed.harness_id} 机械不兼容冲突")

    if cert.stage == "HARD_PHYSICAL":
        if cert.minimal_conflict_boards:
            valid_labels = (
                {t.board_id for t in required}
                | {f"{t.board_id}.{t.connector_ref}" for t in required}
                | {f"{t.board_id}.{t.connector_ref}[{t.end_id}]" for t in required}
            )
            for label in cert.minimal_conflict_boards:
                if label not in valid_labels:
                    raise RecheckErrorV2(f"硬物理冲突板卡引用非必选目标 {label!r}")
        return

    hard_topo = _rc_hard_physical_all_ends(workspace, order, diagnosed, by_end)
    if hard_topo is None and cert.stage == "SOFT_POLICY" and order.host_end_id in order.movable_ends:
        relaxed = _rc_order_with_soft_atoms(order, set(), set(by_end))
        conns = {e: [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in ts]
                 for e, ts in by_end.items()}
        conns[order.host_end_id] = [workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)]
        if can_rewire_fn(workspace, relaxed, diagnosed, conns, by_end, cap):
            hard_topo = diagnosed  # Feasibility established independently for policy diagnostics only.
    if hard_topo is None:
        raise RecheckErrorV2(f"不可行阶段 {cert.stage} 与独立核验冲突: 诊断线束存在硬物理拓扑冲突")

    if cert.stage == "ELECTRICAL_REDLINE":
        if not cert.findings:
            raise RecheckErrorV2("电气红线诊断缺少具体冲突")
        if any(f.unverified_spec for f in cert.findings):
            raise RecheckErrorV2("电气红线诊断不得包含待确认规格项")
        unknown = [f.code for f in cert.findings if f.code not in _RC_KNOWN_ELECTRICAL_REDLINE_CODES]
        if unknown:
            raise RecheckErrorV2(f"电气红线诊断包含未识别的冲突代码: {unknown}")
        rc_findings: list[CompatibilityFinding] = []
        for end, group in by_end.items():
            for t in group:
                _, fds = _rc_simulate_assembly(
                    workspace,
                    t.host_board_id or order.host_board_id,
                    t.host_connector_ref or order.host_connector_ref,
                    order.host_end_id,
                    {end: workspace.get_board(t.board_id).get_connector(t.connector_ref)},
                    hard_topo,
                    report_board_id=t.board_id,
                )
                rc_findings.extend(fds)
        if len(by_end) > 1:
            _, y_fds, overflow = _rc_verify_y_branch_combos(workspace, order, by_end, hard_topo, max_combos=cap)
            if not overflow:
                rc_findings.extend(y_fds)
        if not rc_findings:
            raise RecheckErrorV2("电气红线诊断与独立核验冲突: 存在无电气红线冲突的硬物理配线")
        claimed_pairs = {(f.severity, f.code) for f in cert.findings}
        expected_pairs = {(f.severity, f.code) for f in rc_findings}
        if not (claimed_pairs <= expected_pairs):
            raise RecheckErrorV2(
                f"电气红线诊断代码与独立核验不符 "
                f"(claimed={sorted(claimed_pairs)}, expected={sorted(expected_pairs)})"
            )
        for cf in cert.findings:
            _rc_verify_finding_message(cf, "电气红线诊断")
        return

    if cert.stage == "SOFT_POLICY":
        has_cond_span = any(c.max_cavity_span is not None for c in diagnosed.conductors)
        if not cert.minimal_unsat_constraints and not has_cond_span:
            raise RecheckErrorV2("软策略不可行证书缺少最小冲突约束集 (MUS)")
        target_ends = set(by_end)
        for atom in cert.minimal_unsat_constraints:
            if not _rc_soft_atom_active(order, atom, target_ends):
                raise RecheckErrorV2(f"软策略不可行证书包含当前工单不存在的约束 {atom!r}")
        _rc_verify_mus_infeasible(
            workspace, order, diagnosed, set(cert.minimal_unsat_constraints), by_end, cap,
            compatible_fn=compatible_fn, can_rewire_fn=can_rewire_fn,
        )
        return
