"""Exact integer minimum-cost maximum flow (SPFA potentials + Successive Shortest Path)."""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Sequence
from typing import NamedTuple

from .matching import _require_int


class FlowResult(NamedTuple):
    """Result of exact minimum-cost maximum flow (with optional lower bounds)."""

    feasible: bool
    flow_value: int
    total_cost: int
    edge_flows: tuple[int, ...]
    node_potentials: tuple[int, ...] | None


def _init_potentials_spfa(num_nodes: int, graph: list[list[list[int]]]) -> list[int]:
    """Compute global valid Johnson potentials via multi-source SPFA.

    Returns pi such that cost + pi[u] - pi[v] >= 0 for every edge (u, v) with cap > 0.
    Raises ValueError if a negative-cost cycle exists.
    """
    pi = [0] * num_nodes
    in_queue = [True] * num_nodes
    relax_count = [0] * num_nodes
    queue: deque[int] = deque(range(num_nodes))

    while queue:
        u = queue.popleft()
        in_queue[u] = False
        pu = pi[u]
        for edge in graph[u]:
            if edge[2] <= 0:
                continue
            v = edge[0]
            cand = pu + edge[3]
            if cand < pi[v]:
                pi[v] = cand
                if not in_queue[v]:
                    relax_count[v] += 1
                    if relax_count[v] >= num_nodes:
                        raise ValueError("Negative-cost cycle detected in flow network")
                    queue.append(v)
                    in_queue[v] = True
    return pi


def _run_ssp(
    num_nodes: int,
    graph: list[list[list[int]]],
    source: int,
    sink: int,
    pi: list[int],
) -> int:
    """Push maximum flow from source to sink using Primal-Dual (Dijkstra + tight-graph DFS)."""
    pushed = 0
    dist = [0] * num_nodes
    seen = [0] * num_nodes
    vis = [0] * num_nodes
    gen = 0
    vis_gen = 0
    heappush = heapq.heappush
    heappop = heapq.heappop

    def _dfs_tight(u: int, limit: int, iters: list[int]) -> int:
        if u == sink:
            return limit
        vis[u] = vis_gen
        gu = graph[u]
        pu = pi[u]
        deg = len(gu)
        idx = iters[u]
        while idx < deg:
            edge = gu[idx]
            cap = edge[2]
            if cap > 0:
                v = edge[0]
                if vis[v] != vis_gen and edge[3] + pu - pi[v] == 0:
                    f = _dfs_tight(v, limit if limit < cap else cap, iters)
                    if f > 0:
                        edge[2] -= f
                        graph[v][edge[1]][2] += f
                        iters[u] = idx
                        return f
            idx += 1
        iters[u] = idx
        return 0

    while True:
        gen += 1
        seen[source] = gen
        dist[source] = 0
        settled: list[tuple[int, int]] = []
        heap: list[tuple[int, int]] = [(0, source)]

        reached_sink = False
        delta = 0
        while heap:
            d, u = heappop(heap)
            if d != dist[u]:
                continue
            settled.append((u, d))
            if u == sink:
                reached_sink = True
                delta = d
                break
            pu = pi[u]
            for edge in graph[u]:
                if edge[2] <= 0:
                    continue
                v = edge[0]
                nd = d + edge[3] + pu - pi[v]
                if seen[v] != gen or nd < dist[v]:
                    seen[v] = gen
                    dist[v] = nd
                    heappush(heap, (nd, v))

        if not reached_sink:
            break

        if delta > 0:
            for u, d in settled:
                if d < delta:
                    pi[u] -= delta - d

        # Push ALL augmenting flow along the 0-reduced-cost tight subgraph before next Dijkstra.
        iters = [0] * num_nodes
        while True:
            max_src = sum(e[2] for e in graph[source] if e[2] > 0)
            if max_src <= 0:
                break
            vis_gen += 1
            f = _dfs_tight(source, max_src, iters)
            if f == 0:
                break
            pushed += f

    return pushed


def min_cost_max_flow(
    num_nodes: int,
    edges: Sequence[tuple[int, int, int, int]],
    source: int,
    sink: int,
    lower_bounds: Sequence[int] | None = None,
) -> FlowResult:
    """Exact minimum-cost maximum flow with optional edge lower bounds.

    Each edge is (u, v, capacity, cost) with exact ints and capacity >= 0.
    If lower_bounds is provided, uses the standard two-phase demand-balanced
    circulation reduction (Phase 1 feasibility, Phase 2 max-flow augmentation).
    """
    _require_int(num_nodes, "num_nodes")
    _require_int(source, "source")
    _require_int(sink, "sink")
    if num_nodes < 2:
        raise ValueError("num_nodes must be at least 2")
    if not (0 <= source < num_nodes) or not (0 <= sink < num_nodes) or source == sink:
        raise ValueError(f"Invalid source={source}, sink={sink} for num_nodes={num_nodes}")

    edge_list: list[tuple[int, int, int, int]] = []
    for i, item in enumerate(edges):
        if len(item) != 4:
            raise ValueError(f"Edge {i} must be a 4-tuple (u, v, capacity, cost)")
        u, v, cap, cost = item
        _require_int(u, f"edges[{i}].u")
        _require_int(v, f"edges[{i}].v")
        _require_int(cap, f"edges[{i}].capacity")
        _require_int(cost, f"edges[{i}].cost")
        if not (0 <= u < num_nodes) or not (0 <= v < num_nodes):
            raise ValueError(f"Edge {i} endpoints ({u}, {v}) out of bounds {num_nodes}")
        if cap < 0:
            raise ValueError(f"Edge {i} capacity must be non-negative, got {cap}")
        edge_list.append((u, v, cap, cost))

    if lower_bounds is None:
        lbs = [0] * len(edge_list)
    else:
        if len(lower_bounds) != len(edge_list):
            raise ValueError("lower_bounds length must match edges length")
        lbs = []
        for i, lb in enumerate(lower_bounds):
            _require_int(lb, f"lower_bounds[{i}]")
            if lb < 0:
                raise ValueError(f"lower_bounds[{i}] must be non-negative, got {lb}")
            lbs.append(lb)

    for (_, _, cap, _), lb in zip(edge_list, lbs):
        if lb > cap:
            return FlowResult(False, 0, 0, (), None)

    has_lb = any(lb > 0 for lb in lbs)
    total_nodes = num_nodes + 2 if has_lb else num_nodes
    graph: list[list[list[int]]] = [[] for _ in range(total_nodes)]

    def _add_edge(u: int, v: int, cap: int, cost: int) -> tuple[int, int]:
        fwd_idx = len(graph[u])
        rev_idx = len(graph[v])
        graph[u].append([v, rev_idx, cap, cost])
        graph[v].append([u, fwd_idx, 0, -cost])
        return u, fwd_idx

    orig_handles: list[tuple[int, int]] = []
    balance = [0] * num_nodes
    neg_cost_sum = 0
    total_cap = 0

    for (u, v, cap, cost), lb in zip(edge_list, lbs):
        rem_cap = cap - lb
        orig_handles.append(_add_edge(u, v, rem_cap, cost))
        if lb > 0:
            balance[u] -= lb
            balance[v] += lb
        if rem_cap > 0 and cost < 0:
            neg_cost_sum += -cost
        total_cap += cap

    if has_lb:
        s_star = num_nodes
        t_star = num_nodes + 1
        aux_handles: list[tuple[int, int]] = []
        # Return edge sink -> source with large cost if negative edges exist to avoid negative cycles.
        ret_cost = (neg_cost_sum + 1) if neg_cost_sum > 0 else 0
        aux_handles.append(_add_edge(sink, source, total_cap + 1, ret_cost))
        required_supply = 0
        for node, bal in enumerate(balance):
            if bal > 0:
                aux_handles.append(_add_edge(s_star, node, bal, 0))
                required_supply += bal
            elif bal < 0:
                aux_handles.append(_add_edge(node, t_star, -bal, 0))

        pi = _init_potentials_spfa(total_nodes, graph) if neg_cost_sum > 0 else [0] * total_nodes
        pushed_p1 = _run_ssp(total_nodes, graph, s_star, t_star, pi)
        if pushed_p1 < required_supply:
            return FlowResult(False, 0, 0, (), None)

        # Remove auxiliary edges (zero forward and reverse capacities) before Phase 2.
        for u_aux, idx_aux in aux_handles:
            e_fwd = graph[u_aux][idx_aux]
            e_rev = graph[e_fwd[0]][e_fwd[1]]
            e_fwd[2] = 0
            e_rev[2] = 0
        pi = pi[:num_nodes]
    else:
        pi = _init_potentials_spfa(num_nodes, graph) if neg_cost_sum > 0 else [0] * num_nodes

    _run_ssp(num_nodes, graph, source, sink, pi)

    edge_flows: list[int] = []
    flow_value = 0
    total_cost = 0
    for (u, v, cap, cost), lb, (hu, hidx) in zip(edge_list, lbs, orig_handles):
        rem_cap = graph[hu][hidx][2]
        f = lb + ((cap - lb) - rem_cap)
        edge_flows.append(f)
        total_cost += f * cost
        if u == source:
            flow_value += f
        if v == source:
            flow_value -= f

    return FlowResult(True, flow_value, total_cost, tuple(edge_flows), tuple(pi))
