"""Deterministic graph-based move scheduler for single-crimp, multi-crimp, and rho-shaped chains."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable

from ..contracts import HarnessTopologyV2, MoveOperation
from .sop_views import cavity_sort_key

_INF = 10**9
EmitStepFn = Callable[[str, str, str, str, str, str, str, str], None]


def _move_sort_key(op: MoveOperation) -> tuple[int, tuple[int, str, int, str], tuple[int, str, int, str], str]:
    return (
        op.step_order,
        cavity_sort_key(op.from_cavity or ""),
        cavity_sort_key(op.to_cavity or ""),
        op.conductor_id,
    )


def _find_sccs(vertices: list[str], adj: dict[str, list[str]]) -> list[set[str]]:
    """Iterative Kosaraju strongly connected components (deterministic, recursion-free)."""
    visited: set[str] = set()
    finish_order: list[str] = []
    for start in vertices:
        if start in visited:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        visited.add(start)
        while stack:
            node, next_idx = stack[-1]
            nbrs = adj.get(node, ())
            if next_idx < len(nbrs):
                stack[-1] = (node, next_idx + 1)
                nxt = nbrs[next_idx]
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append((nxt, 0))
            else:
                stack.pop()
                finish_order.append(node)

    radj: dict[str, list[str]] = {v: [] for v in vertices}
    for u in vertices:
        for v in adj.get(u, ()):
            if v in radj:
                radj[v].append(u)

    assigned: set[str] = set()
    sccs: list[set[str]] = []
    for start in reversed(finish_order):
        if start in assigned:
            continue
        comp: set[str] = set()
        rstack = [start]
        assigned.add(start)
        while rstack:
            cur = rstack.pop()
            comp.add(cur)
            for prev in radj[cur]:
                if prev not in assigned:
                    assigned.add(prev)
                    rstack.append(prev)
        sccs.append(comp)
    return sccs


def _weakly_connected_components(move_ops: list[MoveOperation]) -> list[list[MoveOperation]]:
    """Partition move operations into deterministic weakly connected components."""
    undir: dict[str, set[str]] = {}
    for op in move_ops:
        assert op.from_cavity is not None and op.to_cavity is not None
        undir.setdefault(op.from_cavity, set()).add(op.to_cavity)
        undir.setdefault(op.to_cavity, set()).add(op.from_cavity)

    comp_of: dict[str, int] = {}
    comp_count = 0
    for start in sorted(undir, key=cavity_sort_key):
        if start in comp_of:
            continue
        queue = deque([start])
        comp_of[start] = comp_count
        while queue:
            cur = queue.popleft()
            for nxt in sorted(undir[cur], key=cavity_sort_key):
                if nxt not in comp_of:
                    comp_of[nxt] = comp_count
                    queue.append(nxt)
        comp_count += 1

    buckets: dict[int, list[MoveOperation]] = {i: [] for i in range(comp_count)}
    for op in move_ops:
        assert op.from_cavity is not None
        buckets[comp_of[op.from_cavity]].append(op)

    comps: list[list[MoveOperation]] = []
    for ops in buckets.values():
        if ops:
            ops.sort(key=_move_sort_key)
            comps.append(ops)
    comps.sort(
        key=lambda ops: (
            min(op.step_order for op in ops),
            min(cavity_sort_key(op.from_cavity or "") for op in ops),
            min(op.conductor_id for op in ops),
        )
    )
    return comps


def _bfs_forward_dist(
    sources: set[str],
    departing: dict[str, list[int]],
    ops: list[MoveOperation],
) -> dict[str, int]:
    """Shortest directed hop distance from `sources` along still-active edges."""
    dist: dict[str, int] = {}
    queue: deque[str] = deque()
    for src in sorted(sources, key=cavity_sort_key):
        dist[src] = 0
        queue.append(src)
    while queue:
        cur = queue.popleft()
        cur_d = dist[cur]
        for idx in departing.get(cur, ()):
            dst = ops[idx].to_cavity
            if dst is not None and dst not in dist:
                dist[dst] = cur_d + 1
                queue.append(dst)
    return dist


def compute_static_cavities(
    before_topology: HarnessTopologyV2 | None,
    end_id: str,
    departing_ops: list[MoveOperation],
) -> set[str]:
    """Return cavities on `end_id` occupied by staying (non-departing) wires in `before_topology`."""
    if before_topology is None:
        return set()
    depart_counts: Counter[tuple[str, str]] = Counter(
        (op.conductor_id, op.from_cavity)
        for op in departing_ops
        if op.from_cavity is not None
    )
    static_cavs: set[str] = set()
    for cond in before_topology.conductors:
        for term in cond.terminals_on_end(end_id):
            if term.parked:
                continue
            key = (cond.conductor_id, term.cavity_id)
            if depart_counts[key] > 0:
                depart_counts[key] -= 1
            else:
                static_cavs.add(term.cavity_id)
    return static_cavs


def _emit_pure_cycle(
    end_id: str,
    comp_ops: list[MoveOperation],
    label: str,
    emit: EmitStepFn,
) -> None:
    """Emit exact 1-temp-slot decomposition for a verified pure disjoint k-cycle."""
    by_from: dict[str, MoveOperation] = {op.from_cavity or "": op for op in comp_ops}
    start_cav = min(by_from, key=lambda c: (cavity_sort_key(c), by_from[c].conductor_id))
    cycle_moves: list[MoveOperation] = []
    cur = start_cav
    visited: set[str] = set()
    while cur in by_from and cur not in visited:
        visited.add(cur)
        op = by_from[cur]
        cycle_moves.append(op)
        cur = op.to_cavity or ""

    first = cycle_moves[0]
    assert first.from_cavity is not None and first.to_cavity is not None
    emit(
        "extract_to_temp",
        end_id,
        first.conductor_id,
        first.from_cavity,
        "TEMP_PARK",
        label,
        f"置换环破环：先将 {first.conductor_id} 退至绝缘暂存位并挂标签，空出 {end_id}:{first.from_cavity}",
        first.note or f"目标孔 {end_id}:{first.to_cavity} 当前被占，先暂存防错插",
    )
    for op in reversed(cycle_moves[1:]):
        assert op.from_cavity is not None and op.to_cavity is not None
        emit(
            "move_to_vacant",
            end_id,
            op.conductor_id,
            op.from_cavity,
            op.to_cavity,
            label,
            f"直接移入刚腾空的 {end_id}:{op.to_cavity}，插到位后轻拉复核自锁",
            op.note,
        )
    emit(
        "insert_from_temp",
        end_id,
        first.conductor_id,
        "TEMP_PARK",
        first.to_cavity,
        label,
        f"核对暂存标签 {first.conductor_id} 后插入刚腾空的 {end_id}:{first.to_cavity}，轻拉复核自锁",
        first.note or "完成置换环闭环回插",
    )


def _schedule_general_component(
    end_id: str,
    comp_ops: list[MoveOperation],
    label: str | None,
    static_cavities: set[str],
    emit: EmitStepFn,
    chain_counter: list[int],
) -> None:
    """Schedule any directed multigraph component while enforcing zero old-resident collisions.

    Priority 1: drain TEMP_PARK wires whose destination has zero departing old residents.
    Priority 2: directly move wires whose destination has zero departing old residents,
                preferring moves that unblock TEMP_PARK targets fastest.
    Priority 3: break a sink SCC by extracting all departing old residents of the
                minimum-out-degree cavity to TEMP_PARK, immediately unblocking >= 1 edge.
    """
    ops = sorted(comp_ops, key=_move_sort_key)
    departing: dict[str, list[int]] = {}
    for idx, op in enumerate(ops):
        assert op.from_cavity is not None
        departing.setdefault(op.from_cavity, []).append(idx)
    active_edges: set[int] = set(range(len(ops)))
    in_temp: list[int] = []
    arrived_count: dict[str, int] = {c: 1 for c in static_cavities}

    def _next_label() -> str:
        if label is not None:
            return label
        chain_counter[0] += 1
        return f"CHAIN-{chain_counter[0]}"

    while active_edges or in_temp:
        # Priority 1: insert any staged wire whose target cavity has zero departing old residents
        ready_temp = [idx for idx in in_temp if not departing.get(ops[idx].to_cavity or "")]
        if ready_temp:
            ready_temp.sort(key=lambda idx: _move_sort_key(ops[idx]))
            chosen_idx = ready_temp[0]
            op = ops[chosen_idx]
            assert op.to_cavity is not None
            in_temp.remove(chosen_idx)
            is_merge = arrived_count.get(op.to_cavity, 0) > 0
            safety = (
                f"核对暂存标签 {op.conductor_id} 后插入目标孔 {end_id}:{op.to_cavity}（旧驻留线已清空，同孔多压接合并），轻拉复核自锁"
                if is_merge
                else f"核对暂存标签 {op.conductor_id} 后插入刚腾空的 {end_id}:{op.to_cavity}，轻拉复核自锁"
            )
            emit("insert_from_temp", end_id, op.conductor_id, "TEMP_PARK", op.to_cavity, _next_label(), safety, op.note)
            arrived_count[op.to_cavity] = arrived_count.get(op.to_cavity, 0) + 1
            continue

        temp_targets = {ops[idx].to_cavity for idx in in_temp if ops[idx].to_cavity is not None}
        dist = _bfs_forward_dist(temp_targets, departing, ops) if temp_targets else {}

        # Priority 2: directly move any active wire whose target cavity has zero departing old residents
        ready_direct = [idx for idx in active_edges if not departing.get(ops[idx].to_cavity or "")]
        if ready_direct:
            ready_direct.sort(
                key=lambda idx: (
                    dist.get(ops[idx].from_cavity or "", _INF),
                    *_move_sort_key(ops[idx]),
                )
            )
            chosen_idx = ready_direct[0]
            op = ops[chosen_idx]
            assert op.from_cavity is not None and op.to_cavity is not None
            active_edges.remove(chosen_idx)
            departing[op.from_cavity].remove(chosen_idx)
            is_merge = arrived_count.get(op.to_cavity, 0) > 0
            safety = (
                f"目标孔 {end_id}:{op.to_cavity} 旧驻留线已清空（同孔多压接合并），核对线规压接上限后插到位并轻拉复核自锁"
                if is_merge
                else "目标孔位已确认空置；插针听到卡扣清脆声后轻拉复核自锁"
            )
            emit("move_to_vacant", end_id, op.conductor_id, op.from_cavity, op.to_cavity, _next_label(), safety, op.note)
            arrived_count[op.to_cavity] = arrived_count.get(op.to_cavity, 0) + 1
            continue

        # Priority 3: break a sink SCC by parking all departing old residents of the min-out-degree cavity
        active_verts = sorted((v for v, lst in departing.items() if lst), key=cavity_sort_key)
        active_set = set(active_verts)
        adj: dict[str, list[str]] = {
            v: sorted({ops[i].to_cavity for i in departing[v] if ops[i].to_cavity in active_set}, key=cavity_sort_key)
            for v in active_verts
        }
        sccs = _find_sccs(active_verts, adj)
        sink_sccs = [scc for scc in sccs if all(dst in scc for u in scc for dst in adj[u])]
        preferred_sccs = [scc for scc in sink_sccs if any(v in dist for v in scc)] if dist else []
        candidate_verts = sorted(
            (v for scc in (preferred_sccs or sink_sccs) for v in scc),
            key=lambda v: (
                len(departing[v]),
                0 if v in temp_targets else 1,
                dist.get(v, _INF),
                cavity_sort_key(v),
                min(ops[i].conductor_id for i in departing[v]),
            ),
        )
        break_cav = candidate_verts[0]
        to_park = sorted(departing[break_cav], key=lambda i: _move_sort_key(ops[i]))
        departing[break_cav] = []
        for idx in to_park:
            op = ops[idx]
            assert op.from_cavity is not None and op.to_cavity is not None
            active_edges.remove(idx)
            in_temp.append(idx)
            emit(
                "extract_to_temp",
                end_id,
                op.conductor_id,
                op.from_cavity,
                "TEMP_PARK",
                _next_label(),
                f"多压接/ρ型移位链破环：先将 {op.conductor_id} 退至绝缘暂存位并挂标签，清空 {end_id}:{op.from_cavity} 的旧驻留线",
                op.note or f"目标孔 {end_id}:{op.to_cavity} 当前被旧驻留线占用，先退至暂存位防冲突",
            )


def schedule_end_moves(
    end_id: str,
    move_ops: list[MoveOperation],
    static_cavities: set[str],
    emit: EmitStepFn,
) -> None:
    """Classify and schedule all `move` operations on a single connector end."""
    if not move_ops:
        return
    acyclic_items: list[tuple[str, list[MoveOperation]]] = []
    cyclic_items: list[tuple[str, list[MoveOperation]]] = []

    for comp_ops in _weakly_connected_components(move_ops):
        verts = sorted(
            {op.from_cavity or "" for op in comp_ops} | {op.to_cavity or "" for op in comp_ops},
            key=cavity_sort_key,
        )
        in_deg: Counter[str] = Counter(op.to_cavity or "" for op in comp_ops)
        out_deg: Counter[str] = Counter(op.from_cavity or "" for op in comp_ops)
        adj: dict[str, list[str]] = {v: [] for v in verts}
        for op in comp_ops:
            assert op.from_cavity is not None and op.to_cavity is not None
            if op.to_cavity not in adj[op.from_cavity]:
                adj[op.from_cavity].append(op.to_cavity)
        for v in verts:
            adj[v].sort(key=cavity_sort_key)

        sccs = _find_sccs(verts, adj)
        cyclic_verts = {v for scc in sccs if len(scc) >= 2 for v in scc}
        has_cycle = bool(cyclic_verts)
        has_multi_crimp = any(in_deg[v] > 1 or out_deg[v] > 1 for v in verts) or any(
            v in static_cavities for v in verts
        )
        if not has_cycle:
            kind = "acyclic_multi" if has_multi_crimp else "acyclic_chain"
            acyclic_items.append((kind, comp_ops))
        elif (
            not has_multi_crimp
            and len(comp_ops) >= 2
            and all(in_deg[v] == 1 and out_deg[v] == 1 for v in verts)
        ):
            cyclic_items.append(("pure_cycle", comp_ops))
        elif len(cyclic_verts) < len(verts):
            cyclic_items.append(("rho_chain", comp_ops))
        else:
            cyclic_items.append(("cyclic_multi", comp_ops))

    chain_counter = [0]
    mc_idx = 0
    cycle_idx = 0
    rho_idx = 0

    for kind, comp_ops in acyclic_items:
        if kind == "acyclic_chain":
            _schedule_general_component(end_id, comp_ops, None, static_cavities, emit, chain_counter)
        else:
            mc_idx += 1
            _schedule_general_component(end_id, comp_ops, f"MULTI-CRIMP-{mc_idx}", static_cavities, emit, chain_counter)

    for kind, comp_ops in cyclic_items:
        if kind == "pure_cycle":
            cycle_idx += 1
            _emit_pure_cycle(end_id, comp_ops, f"CYCLE-{cycle_idx} ({len(comp_ops)}-cycle)", emit)
        elif kind == "rho_chain":
            rho_idx += 1
            _schedule_general_component(
                end_id, comp_ops, f"RHO-{rho_idx} (multi-crimp)", static_cavities, emit, chain_counter
            )
        else:
            mc_idx += 1
            _schedule_general_component(end_id, comp_ops, f"MULTI-CRIMP-{mc_idx}", static_cavities, emit, chain_counter)
