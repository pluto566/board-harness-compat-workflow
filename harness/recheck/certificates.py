"""Independent move/lock/cost recomputation and DualCertificate / HallWitness verifiers."""

from __future__ import annotations

from collections import defaultdict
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
from .rules import RecheckErrorV2, _rc_pair_ok, _rc_pin_matches_signals
from .span_check import _rc_check_move_span, _rc_span_ok


def _rc_move_cost(order: WorkOrderV2, cond: ConductorV2, end_id: str) -> int:
    base = order.cost_model.weight_for_end(end_id)
    w = cond.repin_cost_weight
    if base == 0 or w == 0:
        return 0
    return base if w == 100 else max(1, (base * w + 50) // 100)


def _rc_end_locks(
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
        for c in stock.conductors:
            hp = host_conn.pin_by_cavity(h_cav[c.conductor_id]) if c.conductor_id in h_cav else None
            hit = False
            if hp is not None and (hp.net_name in lk.nets or _rc_pin_matches_signals(hp, frozenset(lk.signals))):
                hit = True
            elif not is_host_end and c.conductor_id in e_cav:
                for tc in target_conns:
                    tp = tc.pin_by_cavity(e_cav[c.conductor_id])
                    if tp is not None and (tp.net_name in lk.nets or _rc_pin_matches_signals(tp, frozenset(lk.signals))):
                        hit = True
                        break
            if hit:
                locked_c.add(c.conductor_id)
                if c.conductor_id in e_cav:
                    forb_dest.add(e_cav[c.conductor_id])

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
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    old_map = stock.conductor_map()
    new_map = candidate_topo.conductor_map()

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
            order, stock, host_conn, tconns, eid, is_host_end=is_host, catalog=catalog
        )

    moved = 0
    moves_by_end: dict[str, int] = defaultdict(int)
    recomputed_cost = 0
    non_move_actions = 0

    for cid in added_ids:
        non_move_actions += 1
        recomputed_cost += order.cost_model.add_wire_cost
        for term in new_map[cid].terminals:
            if term.cavity_id in order.empty_locks_for_end(term.end_id):
                raise RecheckErrorV2(f"新增导线 {cid} 违规插入已锁定的空孔 {term.end_id}:{term.cavity_id}")

    for cid, old_c in old_map.items():
        new_c = new_map[cid]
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

    if moved != claimed_moved:
        raise RecheckErrorV2(f"独立重算端子移动数 {moved} 与求解器宣称 {claimed_moved} 不一致")
    if recomputed_cost != claimed_cost:
        raise RecheckErrorV2(f"独立重算总代价 {recomputed_cost} 与求解器宣称 {claimed_cost} 不一致")
    expected_verdict = "REPIN" if (moved > 0 or non_move_actions > 0) else "PASS"
    if claimed_verdict != expected_verdict:
        raise RecheckErrorV2(f"独立重算结论 {expected_verdict} 与求解器宣称 {claimed_verdict} 不一致")
    return moved, recomputed_cost


def _rc_verify_dual_certificate(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    candidate_topo: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    cert: DualCertificate,
) -> bool:
    """Independently verify O(|E|) complementary slackness of DualCertificate."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    host_spec = catalog.get(host_conn.part_number)

    if not cert.left_keys:
        if cert.objective_value != 0 or any(v != 0 for v in cert.dual_v):
            raise RecheckErrorV2("空匹配对偶证书目标值或势能非法")
        return True

    # Parse end_id from left_keys "<conductor_id>@<end_id>".
    parsed_left: list[tuple[str, str]] = []
    for lk in cert.left_keys:
        if "@" not in lk:
            raise RecheckErrorV2(f"对偶证书 left_key 格式非法: {lk!r}")
        cid, eid = lk.rsplit("@", 1)
        parsed_left.append((cid, eid))
    movable_ends = {eid for _, eid in parsed_left}
    if len(movable_ends) != 1:
        raise RecheckErrorV2(f"L1 对偶证书必须对应单一端别，收到 {movable_ends}")
    movable_end = next(iter(movable_ends))
    is_host_movable = (movable_end == order.host_end_id)

    target_conns = [
        workspace.get_board(t.board_id).get_connector(t.connector_ref)
        for t in required_targets
        if is_host_movable or t.end_id == movable_end
    ]
    end_allowed = movable_end in order.movable_ends
    stock_map = stock.conductor_map()
    park_enabled = order.allow_park_wire and end_allowed
    # Must mirror the solver's lexicographic BIG exactly: cost of a full repin plus one.
    big = 0
    if order.cost_model.objective == "min_moves":
        big = 1 + sum(max(_rc_move_cost(order, stock_map[cid], movable_end),
                          order.cost_model.park_wire_cost if park_enabled else 0)
                      for cid, _ in parsed_left)
    empty_locks = order.empty_locks_for_end(movable_end)
    locked_c, forb_dest = _rc_end_locks(
        order, stock, host_conn, target_conns, movable_end, is_host_end=is_host_movable, catalog=catalog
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
    cand_map = candidate_topo.conductor_map()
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
    for i, (cid, _) in enumerate(parsed_left):
        cond = stock_map[cid]
        orig_term = next(t for t in cond.terminals if t.end_id == movable_end and not t.parked)
        orig_cav = orig_term.cavity_id
        if is_host_movable:
            other_term = next(t for t in cond.terminals if t.end_id != movable_end and not t.parked)
        else:
            other_term = next(t for t in cond.terminals if t.end_id == order.host_end_id and not t.parked)
        other_cav = other_term.cavity_id
        wire_locked = (not end_allowed) or (cid in locked_c)
        unit_cost = _rc_move_cost(order, cond, movable_end)
        du = cert.dual_u[i]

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
                if not _rc_span_ok(cond, order, orig_cav, cand_cav, is_host_movable, host_spec, target_conns, parsed_right, catalog):
                    continue
                if is_host_movable:
                    hp = host_conn.pin_by_cavity(cand_cav)
                    if hp is None or not _rc_pair_ok(hp, target_conns, other_cav, cond, host_spec, catalog):
                        continue
                else:
                    hp = host_conn.pin_by_cavity(other_cav)
                    if hp is None or not _rc_pair_ok(hp, target_conns, cand_cav, cond, host_spec, catalog):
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

    ts_by_slot: dict[str, TargetSpec] = {}
    req_by_board: dict[str, list[TargetSpec]] = defaultdict(list)
    all_by_board: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in order.targets:
        ts_by_slot[f"{t.board_id}.{t.connector_ref}"] = t
        all_by_board[t.board_id].append(t)
        if t.requirement == "required":
            req_by_board[t.board_id].append(t)

    board_map = workspace.board_map()
    ws_by_slot = {
        f"{b.board_id}.{c.connector_ref}": (b.board_id, c.connector_ref)
        for b in workspace.boards
        for c in b.connectors
    }
    t_conns: list[BoardConnectorV2] = []
    seen_tc: set[tuple[str, str]] = set()

    def _add_tc(b_id: str, c_ref: str) -> None:
        key = (b_id, c_ref)
        if key not in seen_tc:
            seen_tc.add(key)
            t_conns.append(workspace.get_board(b_id).get_connector(c_ref))

    for entry in witness.target_boards:
        if entry in ts_by_slot:
            t = ts_by_slot[entry]
            _add_tc(t.board_id, t.connector_ref)
        elif entry in req_by_board:
            for t in req_by_board[entry]:
                _add_tc(t.board_id, t.connector_ref)
        elif entry in all_by_board:
            for t in all_by_board[entry]:
                _add_tc(t.board_id, t.connector_ref)
        elif entry in board_map:
            b = board_map[entry]
            cref = "J1" if "J1" in b.connector_map() else (b.connectors[0].connector_ref if b.connectors else "J1")
            _add_tc(entry, cref)
        elif entry in ws_by_slot:
            _add_tc(*ws_by_slot[entry])
        else:
            raise RecheckErrorV2(f"Hall 见证集引用未知目标板/连接器 {entry!r}")
    if not t_conns:
        raise RecheckErrorV2("Hall 见证集缺少 target_boards")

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
        h_term = next((t for t in cond.terminals if t.end_id == order.host_end_id and not t.parked), None)
        if h_term is None:
            raise RecheckErrorV2(f"Hall 见证集导线 {cid} 缺少主机端头")
        hp = host_conn.pin_by_cavity(h_term.cavity_id)
        if hp is None:
            continue
        for cav in sorted(common_cavs):
            if _rc_pair_ok(hp, t_conns, cav, cond, host_spec, catalog):
                if cav not in claimed_neighbors:
                    raise RecheckErrorV2(
                        f"伪造 Hall 见证集被拦截: 导线 {cid} 存在合法目标孔位 {cav} 未列于 right_neighbors={sorted(claimed_neighbors)}"
                    )
    return True
