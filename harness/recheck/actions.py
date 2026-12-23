"""Reconstruct the permissions and the bill of work from the original inventory."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import replace

from ..contracts import (
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_REHOUSE,
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    ACTION_TIER_SELECT_STOCK,
    BoardConnectorV2, CandidateWiringV2, ConductorV2, ConnectorSpec, HarnessEndV2, HarnessTopologyV2,
    LockConstraint, MoveOperation, SolveSolutionV2, TargetSpec, WorkOrderV2, WorkspaceEvidenceV2,
)
from .rules import RecheckErrorV2, _rc_pair_ok, _rc_pin_matches_signals
from .span_check import _rc_check_move_span


def _rc_signal_wires(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2, lock: LockConstraint,
) -> set[str]:
    connectors = defaultdict(list)
    connectors[order.host_end_id].append(workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref))
    for target in order.targets:
        if target.requirement == "required":
            connectors[target.end_id].append(workspace.get_board(target.board_id).get_connector(target.connector_ref))
            if target.host_board_id or target.host_connector_ref:
                host = workspace.get_board(target.host_board_id or order.host_board_id)
                connectors[order.host_end_id].append(host.get_connector(target.host_connector_ref or order.host_connector_ref))
    matched = set()
    for wire in stock.conductors:
        for t in wire.terminals:
            if t.parked or (lock.end_id and t.end_id != lock.end_id):
                continue
            for conn in connectors[t.end_id]:
                if lock.connector_ref and conn.connector_ref != lock.connector_ref:
                    continue
                p = conn.pin_by_cavity(t.cavity_id)
                if p and (p.net_name in lock.nets or _rc_pin_matches_signals(p, frozenset(lock.signals))):
                    matched.add(wire.conductor_id)
    return matched


def _rc_move_cost(order: WorkOrderV2, cond: ConductorV2, end_id: str) -> int:
    base = order.cost_model.weight_for_end(end_id)
    w = cond.repin_cost_weight
    if base == 0 or w == 0:
        return 0
    return base if w == 100 else max(1, (base * w + 50) // 100)


def _rc_end_locks(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    end_id: str,
    *,
    is_host_end: bool,
    catalog: dict[str, ConnectorSpec],
) -> tuple[set[str], set[str]]:
    locked_c: set[str] = set()
    forb_dest: set[str] = set()
    occ: dict[str, list[ConductorV2]] = defaultdict(list)
    h_cav: dict[str, str] = {}
    e_cav: dict[str, str] = {}
    for cond in stock.conductors:
        for t in cond.terminals:
            if t.parked:
                continue
            if t.end_id == end_id:
                occ[t.cavity_id].append(cond)
                e_cav[cond.conductor_id] = t.cavity_id
            if t.end_id == order.host_end_id:
                h_cav[cond.conductor_id] = t.cavity_id

    for cav in order.physical_locks_for_end(end_id):
        forb_dest.add(cav)
        for c in occ.get(cav, ()):
            locked_c.add(c.conductor_id)
    for cav in order.empty_locks_for_end(end_id):
        forb_dest.add(cav)

    for lk in order.locks:
        if lk.kind != "signal":
            continue
        matches = _rc_signal_wires(workspace, order, stock, lk)
        if not matches:
            raise RecheckErrorV2(f"信号锁未命中任何导线 {lk.signals or lk.nets}")
        locked_c.update(matches)
        forb_dest.update(e_cav[cid] for cid in matches if cid in e_cav)

    if order.protected_signals:
        h_spec = catalog.get(host_conn.part_number)

        def _ok_now(c: ConductorV2) -> bool:
            if c.conductor_id not in h_cav or c.conductor_id not in e_cav:
                return False
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id])
            if hp is None:
                return False
            if is_host_end:
                ts = [t for t in c.terminals if t.end_id != order.host_end_id and not t.parked]
                return bool(ts) and all(_rc_pair_ok(hp, target_conns, t.cavity_id, c, h_spec, catalog) for t in ts)
            return _rc_pair_ok(hp, target_conns, e_cav[c.conductor_id], c, h_spec, catalog)

        for c in stock.conductors:
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id]) if c.conductor_id in h_cav else None
            if hp is not None and _rc_pin_matches_signals(hp, order.protected_signals):
                if not order.allow_fix_miswired_protected or _ok_now(c):
                    locked_c.add(c.conductor_id)
                    if c.conductor_id in e_cav:
                        forb_dest.add(e_cav[c.conductor_id])

        check_conns = (host_conn,) if is_host_end else tuple(target_conns)
        for conn in check_conns:
            for p in conn.pins:
                if not _rc_pin_matches_signals(p, order.protected_signals):
                    continue
                here = occ.get(p.cavity_id, [])
                if not order.allow_fix_miswired_protected or (here and all(_ok_now(c) for c in here)):
                    forb_dest.add(p.cavity_id)
                    for c in here:
                        locked_c.add(c.conductor_id)

    return locked_c, forb_dest


def _rc_check_unmated_end(
    end: HarnessEndV2, stock: HarnessTopologyV2, candidate: HarnessTopologyV2, catalog: dict[str, ConnectorSpec],
) -> None:
    """The circuit simulation sees only mated ends. Check changes on the others against the original housing."""
    eid = end.end_id
    old = {c.conductor_id: t for c in stock.conductors for t in c.terminals_on_end(eid)}
    final = [(c, t) for c in candidate.conductors for t in c.terminals_on_end(eid)]
    occupancy = Counter(t.cavity_id for _, t in final if not t.parked)
    housing = catalog.get(end.housing_part)
    cavities = housing.cavity_map() if housing else {}
    for wire, term in final:
        prev = old.get(wire.conductor_id)
        if prev == term:
            continue
        if housing is None or end.circuits not in (0, housing.circuits):
            raise RecheckErrorV2(f"未接板端 {eid} 的胶壳 {end.housing_part} 规格不详或孔数冲突，无法核实改动")
        for position in (prev, term):
            if position is None or position.parked:
                continue
            cavity = cavities.get(position.cavity_id)
            if cavity is None or cavity.mechanical_only:
                raise RecheckErrorV2(f"未接板端 {eid}:{position.cavity_id} 不是胶壳 {housing.part_number} 的电气孔位")
        if term.parked:
            continue
        dest = cavities[term.cavity_id]
        if occupancy[term.cavity_id] > dest.max_crimps or not dest.min_awg <= wire.awg <= dest.max_awg:
            raise RecheckErrorV2(f"未接板端 {eid}:{term.cavity_id} 压接数或线规超出胶壳规格")
        if term.crimp_part and housing.terminal_parts and term.crimp_part not in housing.terminal_parts:
            raise RecheckErrorV2(f"未接板端 {eid}:{term.cavity_id} 端子 {term.crimp_part} 与胶壳不匹配")


def _rc_verify_moves_locks_cost(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    candidate_topo: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    claimed_moved: int,
    claimed_cost: int,
    claimed_verdict: str,
) -> tuple[int, int]:
    """Independently recompute moved_terminals, locks/permissions compliance, and total_cost."""
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    old_map = stock._cond_index  # type: ignore[attr-defined]
    new_map = candidate_topo._cond_index  # type: ignore[attr-defined]

    if set(old_map) - set(new_map):
        raise RecheckErrorV2(f"候选线序擅自丢失原导线: {sorted(set(old_map) - set(new_map))}")
    added_ids = sorted(set(new_map) - set(old_map))
    if added_ids and not order.allow_add_wire:
        raise RecheckErrorV2(f"工单禁止增补导线，但候选线序新增了 {added_ids}")

    by_end_conns: dict[str, list[BoardConnectorV2]] = defaultdict(list)
    for t in required_targets:
        by_end_conns[t.end_id].append(workspace.get_board(t.board_id).get_connector(t.connector_ref))
    all_target_conns = [c for lst in by_end_conns.values() for c in lst]

    locks_by_end: dict[str, tuple[set[str], set[str]]] = {}
    for eid in {e.end_id for e in stock.ends}:
        is_host = (eid == order.host_end_id)
        tconns = all_target_conns if is_host else by_end_conns.get(eid, [])
        locks_by_end[eid] = _rc_end_locks(
            workspace, order, stock, host_conn, tconns, eid, is_host_end=is_host, catalog=catalog
        )

    moved = 0
    moves_by_end: dict[str, int] = defaultdict(int)
    recomputed_cost = 0
    non_move_actions = 0

    for cid in added_ids:
        non_move_actions += 1
        recomputed_cost += order.cost_model.add_wire_cost
        for term in new_map[cid].terminals:
            if term.parked or term.cavity_id in order.physical_locks_for_end(term.end_id):
                raise RecheckErrorV2(f"新增导线 {cid} 端子位置非法")
            if term.cavity_id in order.empty_locks_for_end(term.end_id):
                raise RecheckErrorV2(f"新增导线 {cid} 违规插入已锁定的空孔 {term.end_id}:{term.cavity_id}")

    for cid, old_c in old_map.items():
        new_c = new_map[cid]
        if old_c is new_c or old_c.terminals == new_c.terminals:
            for t in new_c.terminals:
                if not t.parked and t.cavity_id in order.empty_locks_for_end(t.end_id):
                    raise RecheckErrorV2(f"导线 {cid} 的 {t.end_id}:{t.cavity_id} 端子占用空锁孔（empty 锁要求终态为空）")
            continue
        o_terms = {t.end_id: t for t in old_c.terminals}
        n_terms = {t.end_id: t for t in new_c.terminals}
        if set(o_terms) != set(n_terms):
            raise RecheckErrorV2(f"导线 {cid} 端别集合发生变化")
        for eid, ot in o_terms.items():
            nt = n_terms[eid]
            if not nt.parked and nt.cavity_id in order.empty_locks_for_end(eid):
                raise RecheckErrorV2(f"导线 {cid} 的 {eid}:{nt.cavity_id} 端子占用空锁孔（empty 锁要求终态为空）")
            locked_c, forb_dest = locks_by_end[eid]
            if nt.parked and not ot.parked:
                if not order.allow_park_wire:
                    raise RecheckErrorV2(f"工单禁止停靠备用线，但 {cid} 在 {eid} 端被停靠")
                if eid not in order.movable_ends or cid in locked_c:
                    raise RecheckErrorV2(f"锁定位/不可动端 {eid} 的导线 {cid} 被违规停靠")
                non_move_actions += 1
                recomputed_cost += order.cost_model.park_wire_cost
            elif nt.cavity_id != ot.cavity_id:
                if eid not in order.movable_ends:
                    raise RecheckErrorV2(f"导线 {cid} 在禁止改针端 {eid} 从 {ot.cavity_id} 移至 {nt.cavity_id}")
                if cid in locked_c:
                    raise RecheckErrorV2(f"锁定/受保护导线 {cid} 在 {eid} 端违规移动 ({ot.cavity_id}->{nt.cavity_id})")
                if nt.cavity_id in forb_dest:
                    raise RecheckErrorV2(f"导线 {cid} 违规移入锁定/受保护/空锁孔位 {eid}:{nt.cavity_id}")
                _rc_check_move_span(order, old_c, eid, ot.cavity_id, nt.cavity_id, host_conn, by_end_conns, stock, catalog)
                moved += 1
                moves_by_end[eid] += 1
                recomputed_cost += _rc_move_cost(order, old_c, eid)

    if order.max_moved is not None and moved > order.max_moved:
        raise RecheckErrorV2(f"实际改针数 {moved} 超过上限 {order.max_moved}")
    for eid, lim in order.max_moved_by_end:
        if moves_by_end.get(eid, 0) > lim:
            raise RecheckErrorV2(f"{eid} 端实际改针数 {moves_by_end[eid]} 超过上限 {lim}")

    for end in stock.ends:
        if end.end_id != order.host_end_id and end.end_id not in by_end_conns:
            _rc_check_unmated_end(end, stock, candidate_topo, catalog)

    if moved != claimed_moved:
        raise RecheckErrorV2(f"独立重算端子移动数 {moved} 与求解器宣称 {claimed_moved} 不一致")
    if recomputed_cost != claimed_cost:
        raise RecheckErrorV2(f"独立重算总代价 {recomputed_cost} 与求解器宣称 {claimed_cost} 不一致")
    expected_verdict = "REPIN" if (moved > 0 or non_move_actions > 0) else "PASS"
    if claimed_verdict != expected_verdict:
        raise RecheckErrorV2(f"独立重算结论 {expected_verdict} 与求解器宣称 {claimed_verdict} 不一致")
    return moved, recomputed_cost


def _rc_verify_action_list(
    stock: HarnessTopologyV2, candidate: CandidateWiringV2, sol: SolveSolutionV2, order: WorkOrderV2,
) -> None:
    """Compare every physical operation, including both terminals of each added wire."""
    topo = candidate.topology
    if (
        topo.harness_id != stock.harness_id
        or topo.ends != stock.ends
        or topo.source != stock.source
        or topo.stock_qty != stock.stock_qty
        or topo.unit_cost_cents != stock.unit_cost_cents
        or topo.schema != stock.schema
    ):
        raise RecheckErrorV2("候选线序擅自改变原始线束信息或胶壳")
    if candidate.moves != sol.moves or any(m.step_order != i for i, m in enumerate(sol.moves, 1)):
        raise RecheckErrorV2("候选线序与主方案动作不一致，或步骤编号不连续")
    expected = Counter()
    original = stock._cond_index  # type: ignore[attr-defined]
    for wire in topo.conductors:
        cid = wire.conductor_id
        w_terms = wire.terminals
        if len(w_terms) == 2:
            if w_terms[0].end_id == w_terms[1].end_id:
                raise RecheckErrorV2(f"同端回路 {cid} 无法逐端头复核")
        elif len(w_terms) != len({t.end_id for t in w_terms}):
            raise RecheckErrorV2(f"同端回路 {cid} 无法逐端头复核")
        if cid not in original:
            for idx, t in enumerate(w_terms):
                cost = order.cost_model.add_wire_cost if idx == 0 else 0
                expected[cid, t.end_id, "add", None, t.cavity_id, cost] += 1
            continue
        old = original[cid]
        if old is wire:
            continue
        if (
            len(old.terminals) != len(w_terms)
            or wire.awg != old.awg
            or wire.rated_current_ma != old.rated_current_ma
            or wire.length_mm != old.length_mm
            or wire.twisted_pair_group != old.twisted_pair_group
            or wire.shield_of != old.shield_of
            or wire.repin_cost_weight != old.repin_cost_weight
            or wire.wire_color != old.wire_color
            or wire.signal_hint != old.signal_hint
            or wire.max_cavity_span != old.max_cavity_span
        ):
            raise RecheckErrorV2(f"候选改变导线 {cid} 的规格或端头数量")
        if old.terminals == w_terms:
            continue
        prev = {t.end_id: t for t in old.terminals}
        for t in w_terms:
            before = prev[t.end_id]
            if before == t:
                continue
            if (
                before.parked
                or t.end_id != before.end_id
                or t.connector_ref != before.connector_ref
                or t.crimp_part != before.crimp_part
            ):
                raise RecheckErrorV2(f"候选擅自更换端子或复用停靠线 {cid}")
            if t.parked and before.cavity_id == t.cavity_id:
                expected[cid, t.end_id, "park", before.cavity_id, None, order.cost_model.park_wire_cost] += 1
            elif not t.parked:
                expected[cid, t.end_id, "move", before.cavity_id, t.cavity_id, _rc_move_cost(order, old, t.end_id)] += 1
            else:
                raise RecheckErrorV2(f"导线 {cid} 停靠位置不一致")
    observed = Counter((m.conductor_id, m.end_id, m.action, m.from_cavity, m.to_cavity, m.cost) for m in sol.moves)
    if observed != expected:
        raise RecheckErrorV2("动作清单与拓扑变化不一致")
    if expected and topo.continuity_tier != "unmeasured":
        raise RecheckErrorV2("改动线序不得沿用原库存通断状态")


def _rc_expected_action_tier(order: WorkOrderV2, harness_id: str, moves: Sequence[MoveOperation]) -> int:
    """Independently compute the expected engineering action tier from order and verified moves."""
    primary_req = order.candidate_harnesses[0] if order.candidate_harnesses else None
    is_primary_req = (primary_req is None) or (harness_id == primary_req)
    if any(m.action == "rehouse" for m in moves):
        return ACTION_TIER_REHOUSE
    if any(m.action in ("add", "park", "remove") for m in moves):
        return ACTION_TIER_ADD_OR_PARK_WIRE
    if not moves:
        return ACTION_TIER_REUSE if is_primary_req else ACTION_TIER_SELECT_STOCK
    moved_ends = {m.end_id for m in moves if m.action == "move"}
    return ACTION_TIER_REPIN_SINGLE_END if len(moved_ends) <= 1 else ACTION_TIER_REPIN_BOTH


def _rc_cycle_complexity(stock: HarnessTopologyV2, candidate_topo: HarnessTopologyV2) -> int:
    """Independently count terminal permutation cycles per end from stock -> candidate_topo."""
    old_map = stock._cond_index  # type: ignore[attr-defined]
    new_map = candidate_topo._cond_index  # type: ignore[attr-defined]
    per_end_disp = defaultdict(list)
    for cid in sorted(new_map):
        if cid not in old_map:
            continue
        old_c, new_c = old_map[cid], new_map[cid]
        if old_c is new_c or old_c.terminals == new_c.terminals:
            continue
        old_by_end = {t.end_id: t for t in old_c.terminals}
        new_by_end = {t.end_id: t for t in new_c.terminals}
        for end_id in sorted(set(old_by_end) & set(new_by_end)):
            ot, nt = old_by_end[end_id], new_by_end[end_id]
            if not nt.parked and not ot.parked and ot.cavity_id != nt.cavity_id:
                per_end_disp[end_id].append((cid, ot.cavity_id, nt.cavity_id))
    cycles = 0
    for edges in per_end_disp.values():
        # Reconstruct shortest return paths independently using predecessor links.
        available = {wire for wire, _, _ in edges}
        neighbors = defaultdict(list)
        for wire, src, dst in edges:
            neighbors[src].append((wire, dst))
        for wire, start, end in edges:
            if wire not in available:
                continue
            available.remove(wire)
            parents = {end: None}
            frontier = [end]
            for node in frontier:
                if start in parents:
                    break
                for key, target in neighbors[node]:
                    if key in available and target not in parents:
                        parents[target] = (node, key)
                        frontier.append(target)
            if start in parents:
                cycles += 1
                while start != end:
                    start, key = parents[start]
                    available.remove(key)
    return cycles
