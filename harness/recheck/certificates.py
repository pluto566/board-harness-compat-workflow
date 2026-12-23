"""Independent DualCertificate and HallWitness verifiers."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    ConductorV2,
    ConnectorSpec,
    DualCertificate,
    HallWitness,
    HarnessTopologyV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .actions import _rc_end_locks, _rc_move_cost
from .rules import RecheckErrorV2, _rc_pair_ok
from .span_check import _rc_connector_cavities, _rc_span_ok


def _rc_spare_slot(
    cond: ConductorV2, dest: str, conns: Sequence[BoardConnectorV2], catalog: dict[str, ConnectorSpec],
) -> bool:
    """Rebuild spare placement edges from cavity data independently of the assignment."""
    for conn in conns:
        spec = catalog.get(conn.part_number)
        if not spec or not spec.cavities:
            continue
        slot = spec.cavity_by_id(dest)
        if not slot or slot.mechanical_only or slot.max_crimps < 1:
            return False
        if slot.min_awg <= slot.max_awg and not (slot.min_awg <= cond.awg <= slot.max_awg):
            return False
    return True


def _rc_verify_dual_certificate(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    candidate_topo: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    cert: DualCertificate,
) -> bool:
    """Independently verify O(|E|) complementary slackness of DualCertificate."""
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)

    ends = {t.end_id for t in required_targets}
    if cert.algorithm != "sap_dijkstra_johnson" or len(ends) != 1 or order.allow_add_wire:
        raise RecheckErrorV2("对偶证书算法或适用范围与工单不符")
    target_end = next(iter(ends))
    if {order.host_end_id, target_end}.issubset(order.movable_ends):
        raise RecheckErrorV2("单端匹配对偶证书不能证明双端改针")
    is_host_movable = order.host_end_id in order.movable_ends
    movable_end = order.host_end_id if is_host_movable else target_end
    target_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required_targets]
    end_allowed = movable_end in order.movable_ends
    stock_map = stock._cond_index  # type: ignore[attr-defined]
    park_enabled = order.allow_park_wire and end_allowed

    # The submitted certificate must not define its own optimization problem.
    parsed_left = [(c.conductor_id, movable_end) for c in stock.conductors
                   if any(t.end_id == movable_end and not t.parked for t in c.terminals)]
    left_keys = tuple(f"{cid}@{e}" for cid, e in parsed_left)
    if cert.left_keys != left_keys:
        raise RecheckErrorV2("对偶证书导线覆盖范围与原始库存不符")
    conns = [host_conn] if is_host_movable else target_conns
    cavity_lists = [_rc_connector_cavities(c, catalog) for c in conns]
    common = set.intersection(*(set(lst) for lst in cavity_lists))
    expected = [f"{movable_end}:{c}" for c in cavity_lists[0] if c in common]
    if park_enabled:
        expected.extend(f"{movable_end}:PARK:{cid}" for cid, _ in parsed_left)
    if cert.right_keys != tuple(expected) or len(expected) != len(set(expected)):
        raise RecheckErrorV2("对偶证书孔位覆盖范围与工单不符")
    if not parsed_left:
        if cert.objective_value or any(cert.dual_v):
            raise RecheckErrorV2("空匹配对偶证书目标值或势能非法")
        return True

    # Must mirror the solver's lexicographic BIG exactly: cost of a full repin plus one.
    big = 0
    if order.cost_model.objective == "min_moves":
        big = 1 + sum(max(_rc_move_cost(order, stock_map[cid], movable_end),
                          order.cost_model.park_wire_cost if park_enabled else 0)
                      for cid, _ in parsed_left)
    empty_locks = order.empty_locks_for_end(movable_end)
    locked_c, forb_dest = _rc_end_locks(
        workspace, order, stock, host_conn, target_conns, movable_end, is_host_end=is_host_movable, catalog=catalog
    )

    # Parse right_keys "<end_id>:<cav>" or "<end_id>:PARK:<cid>".
    parsed_right: list[tuple[str, str]] = []
    right_index_by_key: dict[tuple[str, str], int] = {}
    for j, rk in enumerate(cert.right_keys):
        prefix = f"{movable_end}:"
        if not rk.startswith(prefix):
            raise RecheckErrorV2(f"对偶证书 right_key 端别不匹配: {rk!r}")
        rest = rk[len(prefix):]
        item = ("PARK", rest[5:]) if rest.startswith("PARK:") else ("CAV", rest)
        parsed_right.append(item)
        right_index_by_key[item] = j

    # Check dual_v <= 0 and unmatched right keys have dual_v == 0.
    cand_map = candidate_topo._cond_index  # type: ignore[attr-defined]
    matched_right_indices: set[int] = set()
    assigned_j_for_i: dict[int, int] = {}

    for i, (cid, _) in enumerate(parsed_left):
        c_new = cand_map.get(cid)
        if c_new is None:
            raise RecheckErrorV2(f"对偶证书导线 {cid} 不存在于候选线序")
        term = next((t for t in c_new.terminals if t.end_id == movable_end), None)
        if term is None:
            raise RecheckErrorV2(f"导线 {cid} 缺少 {movable_end} 端头")
        rkey = ("PARK", cid) if term.parked else ("CAV", term.cavity_id)
        if rkey not in right_index_by_key:
            raise RecheckErrorV2(f"候选线序落位 {rkey} 未包含在对偶证书 right_keys 中")
        j = right_index_by_key[rkey]
        if j in matched_right_indices:
            raise RecheckErrorV2(f"候选线序在 {movable_end} 端出现孔位冲突 {rkey}")
        matched_right_indices.add(j)
        assigned_j_for_i[i] = j

    for j, dv in enumerate(cert.dual_v):
        if dv > 0:
            raise RecheckErrorV2(f"对偶证书非法: dual_v[{j}]={dv} > 0")
        if j not in matched_right_indices and dv != 0:
            raise RecheckErrorV2(f"对偶证书违反互补松弛: 未匹配孔位 {cert.right_keys[j]} 的 dual_v={dv} != 0")

    # Verify dual_u[i] + dual_v[j] <= cost(i, j) on ALL legal edges, and == on assigned edges!
    primal_sum = 0
    matched_edges = 0
    pair_cache: dict[tuple[str, str, int], bool] = {}
    order_span = order.max_cavity_span
    host_pin_by_cav = host_conn.pin_by_cavity

    for i, (cid, _) in enumerate(parsed_left):
        cond = stock_map[cid]
        orig_term = next(t for t in cond.terminals if t.end_id == movable_end and not t.parked)
        orig_cav = orig_term.cavity_id
        fixed_end = target_end if is_host_movable else order.host_end_id
        other_term = next((t for t in cond.terminals if t.end_id == fixed_end and not t.parked), None)
        if other_term is None and not cond.is_floating:
            raise RecheckErrorV2(f"对偶证书导线 {cid} 缺少固定端头")
        other_cav = other_term.cavity_id if other_term else None
        wire_locked = (not end_allowed) or (cid in locked_c)
        unit_cost = _rc_move_cost(order, cond, movable_end)
        du = cert.dual_u[i]
        has_span = order_span is not None or cond.max_cavity_span is not None
        fixed_hp = host_pin_by_cav(other_cav) if (other_cav is not None and not is_host_movable) else None
        awg = cond.awg

        for j, (rkind, rval) in enumerate(parsed_right):
            if rkind == "PARK":
                if not (order.allow_park_wire and not wire_locked and rval == cid):
                    continue
                edge_cost = big + order.cost_model.park_wire_cost
            else:
                cand_cav = rval
                if wire_locked and cand_cav != orig_cav:
                    continue
                if cand_cav in empty_locks:  # mirror L1: no edge, including the original cavity
                    continue
                if cand_cav != orig_cav and cand_cav in forb_dest:
                    continue
                if has_span and cand_cav != orig_cav and not _rc_span_ok(
                    cond, order, orig_cav, cand_cav, is_host_movable, host_spec, target_conns, parsed_right, catalog
                ):
                    continue
                if cond.is_floating:
                    if not _rc_spare_slot(cond, cand_cav, conns, catalog):
                        continue
                elif is_host_movable:
                    assert other_cav is not None
                    ck = (cand_cav, other_cav, awg)
                    ok = pair_cache.get(ck)
                    if ok is None:
                        hp = host_pin_by_cav(cand_cav)
                        ok = hp is not None and _rc_pair_ok(hp, target_conns, other_cav, cond, host_spec, catalog)
                        pair_cache[ck] = ok
                    if not ok:
                        continue
                else:
                    if fixed_hp is None:
                        continue
                    assert other_cav is not None
                    ck = (other_cav, cand_cav, awg)
                    ok = pair_cache.get(ck)
                    if ok is None:
                        ok = _rc_pair_ok(fixed_hp, target_conns, cand_cav, cond, host_spec, catalog)
                        pair_cache[ck] = ok
                    if not ok:
                        continue
                edge_cost = 0 if cand_cav == orig_cav else big + unit_cost

            dv = cert.dual_v[j]
            if du + dv > edge_cost:
                raise RecheckErrorV2(
                    f"对偶证书违反对偶可行性: ({cert.left_keys[i]}, {cert.right_keys[j]}) "
                    f"dual_u+dual_v={du + dv} > cost={edge_cost}"
                )
            if assigned_j_for_i[i] == j:
                if du + dv != edge_cost:
                    raise RecheckErrorV2(
                        f"对偶证书违反互补松弛: 选中边 ({cert.left_keys[i]}, {cert.right_keys[j]}) "
                        f"dual_u+dual_v={du + dv} != cost={edge_cost}"
                    )
                primal_sum += edge_cost
                matched_edges += 1

    if matched_edges != len(parsed_left):
        raise RecheckErrorV2("对偶证书存在未覆盖的选中边")
    dual_sum = sum(cert.dual_u) + sum(cert.dual_v)
    if primal_sum != cert.objective_value or dual_sum != cert.objective_value:
        raise RecheckErrorV2(
            f"对偶证书强对偶失败: primal={primal_sum}, dual={dual_sum}, claimed={cert.objective_value}"
        )
    return True


def _rc_verify_hall_witness(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    witness: HallWitness,
) -> bool:
    """Independently verify that |N(left_set)| < |left_set| under true physical rules."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)
    cond_map = stock.conductor_map()

    if len(set(witness.right_neighbors)) >= len(set(witness.left_set)):
        raise RecheckErrorV2("Hall 见证集不满足 |N(S)| < |S|")

    required = [t for t in order.targets if t.requirement == "required"]
    matches: set[TargetSpec] = set()
    for label in witness.target_boards:
        relevant = {
            t for t in required
            if label in (t.board_id, f"{t.board_id}.{t.connector_ref}", f"{t.board_id}.{t.connector_ref}[{t.end_id}]")
        }
        if not relevant:
            raise RecheckErrorV2(f"Hall 见证集引用非必选目标 {label!r}")
        matches.update(relevant)
    if not matches or len({t.end_id for t in matches}) != 1:
        raise RecheckErrorV2("Hall 见证集的目标端别缺失或不唯一")
    end = next(iter(matches)).end_id
    t_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in matches]
    all_cav_sets = []
    for tc in t_conns:
        spec = catalog.get(tc.part_number)
        if spec is not None and spec.cavities:
            all_cav_sets.append({c.cavity_id for c in spec.cavities if not c.mechanical_only} | {p.cavity_id for p in tc.pins})
        else:
            all_cav_sets.append({p.cavity_id for p in tc.pins})
    common_cavs = set.intersection(*all_cav_sets) if all_cav_sets else set()
    claimed_neighbors = set(witness.right_neighbors)

    for cid in witness.left_set:
        if cid not in cond_map:
            raise RecheckErrorV2(f"Hall 见证集引用未知导线 {cid}")
        cond = cond_map[cid]
        if not any(t.end_id == end and not t.parked for t in cond.terminals):
            raise RecheckErrorV2(f"Hall 见证集导线 {cid} 未连接见证端")
        h_term = next((t for t in cond.terminals if t.end_id == order.host_end_id and not t.parked), None)
        if cond.is_floating:
            for cavity in sorted(common_cavs - claimed_neighbors):
                if _rc_spare_slot(cond, cavity, t_conns, catalog):
                    raise RecheckErrorV2(f"Hall 见证集遗漏备用线 {cid} 的可用孔位 {cavity}")
            continue
        if h_term is None:
            raise RecheckErrorV2(f"Hall 见证集导线 {cid} 缺少主机端头")
        hp = host_conn.pin_by_cavity(h_term.cavity_id)
        pins = host_conn.pins if order.host_end_id in order.movable_ends else (hp,)
        for cav in sorted(common_cavs):
            if any(p is not None and _rc_pair_ok(p, t_conns, cav, cond, host_spec, catalog) for p in pins):
                if cav not in claimed_neighbors:
                    raise RecheckErrorV2(
                        f"伪造 Hall 见证集被拦截: 导线 {cid} 存在合法目标孔位 {cav} 未列于 right_neighbors={sorted(claimed_neighbors)}"
                    )
    return True
