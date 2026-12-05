"""Pure-integer deterministic graph and combinatorial optimization primitives.

All costs, capacities, potentials, and bitmasks use exact Python integers so
results are bit-for-bit reproducible across platforms with zero third-party
dependencies.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Iterable, Sequence
from typing import NamedTuple


class MatchingResult(NamedTuple):
    """Result of minimum-cost left-perfect bipartite matching.

    When feasible is True:
      - assignment[u] == v is the matched right vertex for each left vertex u.
      - dual_u[u] + dual_v[v] <= cost(u, v) for every input edge (u, v).
      - dual_u[u] + dual_v[assignment[u]] == cost(u, assignment[u]) for all u.
      - dual_v[v] <= 0 for all v, and dual_v[v] == 0 for every unmatched v.
    When feasible is False:
      - (hall_left, hall_right) is an exact Hall witness with
        len(hall_right) < len(hall_left) and N(hall_left) == hall_right.
    """

    feasible: bool
    assignment: tuple[int, ...] | None
    total_cost: int | None
    dual_u: tuple[int, ...] | None
    dual_v: tuple[int, ...] | None
    hall_left: tuple[int, ...]
    hall_right: tuple[int, ...]


class FlowResult(NamedTuple):
    """Result of exact minimum-cost maximum flow (with optional lower bounds)."""

    feasible: bool
    flow_value: int
    total_cost: int
    edge_flows: tuple[int, ...]
    node_potentials: tuple[int, ...] | None


class SetCoverResult(NamedTuple):
    """Result of exact minimum-cost set cover."""

    feasible: bool
    selected_indices: tuple[int, ...] | None
    total_cost: int | None
    uncovered_elements: tuple[int, ...]


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an exact int, got {type(value).__name__}")
    return value


def _lex_canonicalize_matching(
    num_left: int,
    num_right: int,
    adj: list[list[tuple[int, int]]],
    match_l: list[int],
    match_r: list[int],
    dual_u: list[int],
    dual_v: list[int],
) -> None:
    """Transform an optimal matching into the lexicographically smallest one.

    Operates strictly inside the tight subgraph E_0 = {(u, v): dual_u[u] + dual_v[v] == cost}
    using a unified residual BFS over G_0 union {T_0} so optimal cost and dual
    certificates remain unchanged.
    """
    tight_adj: list[list[int]] = [
        [v for v, c in adj[u] if dual_u[u] + dual_v[v] == c]
        for u in range(num_left)
    ]
    # Node encoding in unified BFS:
    #   0 .. num_left - 1                  -> left vertex u
    #   num_left .. num_left + num_right-1 -> right vertex r
    #   t0 = num_left + num_right          -> virtual zero-potential sink T_0
    t0 = num_left + num_right
    locked_r = [False] * num_right

    for i in range(num_left):
        j_cur = match_l[i]
        for j in tight_adj[i]:
            if j >= j_cur:
                break
            if locked_r[j]:
                continue
            u1 = match_r[j]
            if u1 != -1 and u1 <= i:
                continue

            # Fast path: j is unmatched and j_cur has dual_v == 0.
            if u1 == -1 and dual_v[j_cur] == 0:
                match_l[i] = j
                match_r[j] = i
                match_r[j_cur] = -1
                j_cur = j
                break

            src = t0 if u1 == -1 else u1
            dst = (num_left + j_cur) if dual_v[j_cur] < 0 else t0
            parent: dict[int, int] = {src: -1}
            queue: deque[int] = deque([src])
            found = False

            while queue and not found:
                node = queue.popleft()
                if node < num_left:
                    # Unlocked left vertex u > i -> forward tight edges to unlocked right r != j.
                    cur_m = match_l[node]
                    for r in tight_adj[node]:
                        if r == cur_m or r == j or locked_r[r]:
                            continue
                        rn = num_left + r
                        if rn not in parent:
                            parent[rn] = node
                            if rn == dst:
                                found = True
                                break
                            queue.append(rn)
                elif node < t0:
                    r = node - num_left
                    if r == j_cur or match_r[r] == -1:
                        # Unmatched right vertex with dual_v == 0 connects to T_0.
                        if dual_v[r] == 0 and t0 not in parent:
                            parent[t0] = node
                            if t0 == dst:
                                found = True
                                break
                            queue.append(t0)
                    else:
                        u_back = match_r[r]
                        if u_back > i and u_back not in parent:
                            parent[u_back] = node
                            queue.append(u_back)
                else:
                    # T_0 -> every unlocked matched right vertex r != j_cur with dual_v == 0.
                    for r in range(num_right):
                        if r == j or r == j_cur or locked_r[r]:
                            continue
                        if dual_v[r] == 0 and match_r[r] > i:
                            rn = num_left + r
                            if rn not in parent:
                                parent[rn] = t0
                                if rn == dst:
                                    found = True
                                    break
                                queue.append(rn)

            if found:
                # Reconstruct and apply augmenting path from src to dst.
                path: list[int] = []
                cur = dst
                while cur != -1:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()

                j_cur_entered = False
                for a, b in zip(path, path[1:]):
                    if a < num_left and num_left <= b < t0:
                        r = b - num_left
                        match_l[a] = r
                        match_r[r] = a
                        if r == j_cur:
                            j_cur_entered = True
                    elif a == t0 and num_left <= b < t0:
                        r = b - num_left
                        match_r[r] = -1

                match_l[i] = j
                match_r[j] = i
                if not j_cur_entered:
                    match_r[j_cur] = -1
                j_cur = j
                break

        locked_r[j_cur] = True


def min_cost_bipartite_matching(
    num_left: int,
    num_right: int,
    edges: Iterable[tuple[int, int, int]],
    *,
    canonical_lex: bool = False,
) -> MatchingResult:
    """Exact sparse minimum-cost left-perfect bipartite matching.

    Uses Shortest Augmenting Path (Dijkstra + Johnson potentials) in
    O(num_left * E log num_right) with exact integer arithmetic.
    """
    _require_int(num_left, "num_left")
    _require_int(num_right, "num_right")
    if num_left < 0 or num_right < 0:
        raise ValueError("num_left and num_right must be non-negative")

    best_edge: dict[tuple[int, int], int] = {}
    for u, v, cost in edges:
        _require_int(u, "u")
        _require_int(v, "v")
        _require_int(cost, "cost")
        if not (0 <= u < num_left) or not (0 <= v < num_right):
            raise ValueError(f"Edge ({u}, {v}) out of bounds ({num_left}, {num_right})")
        key = (u, v)
        prev = best_edge.get(key)
        if prev is None or cost < prev:
            best_edge[key] = cost

    if num_left == 0:
        return MatchingResult(
            feasible=True,
            assignment=(),
            total_cost=0,
            dual_u=(),
            dual_v=(0,) * num_right,
            hall_left=(),
            hall_right=(),
        )

    adj: list[list[tuple[int, int]]] = [[] for _ in range(num_left)]
    for (u, v), cost in sorted(best_edge.items()):
        adj[u].append((v, cost))

    # Initialize exact dual potentials: dual_v = 0, dual_u[u] = min outgoing cost.
    dual_u = [min(c for _, c in adj[u]) if adj[u] else 0 for u in range(num_left)]
    dual_v = [0] * num_right
    match_l = [-1] * num_left
    match_r = [-1] * num_right

    for start in range(num_left):
        if not adj[start]:
            return MatchingResult(
                feasible=False,
                assignment=None,
                total_cost=None,
                dual_u=None,
                dual_v=None,
                hall_left=(start,),
                hall_right=(),
            )

        dist_r: dict[int, int] = {}
        parent_u: dict[int, int] = {}
        settled_l: dict[int, int] = {start: 0}
        settled_r: dict[int, int] = {}
        heap: list[tuple[int, int]] = []

        u0 = dual_u[start]
        for v, cost in adj[start]:
            rc = cost - u0 - dual_v[v]
            dist_r[v] = rc
            parent_u[v] = start
            heapq.heappush(heap, (rc, v))

        target_v = -1
        delta = 0
        while heap:
            d, v = heapq.heappop(heap)
            if d != dist_r[v]:
                continue
            settled_r[v] = d
            u_next = match_r[v]
            if u_next == -1:
                target_v = v
                delta = d
                break
            settled_l[u_next] = d
            u_pot = dual_u[u_next]
            for v2, cost in adj[u_next]:
                nd = d + (cost - u_pot - dual_v[v2])
                prev_d = dist_r.get(v2)
                if prev_d is None or nd < prev_d:
                    dist_r[v2] = nd
                    parent_u[v2] = u_next
                    heapq.heappush(heap, (nd, v2))

        if target_v == -1:
            return MatchingResult(
                feasible=False,
                assignment=None,
                total_cost=None,
                dual_u=None,
                dual_v=None,
                hall_left=tuple(sorted(settled_l)),
                hall_right=tuple(sorted(settled_r)),
            )

        # Update dual potentials preserving complementary slackness and dual_v <= 0.
        for u, dl in settled_l.items():
            if dl < delta:
                dual_u[u] += delta - dl
        for v, dr in settled_r.items():
            if dr < delta:
                dual_v[v] -= delta - dr

        # Augment matching along shortest path from start to target_v.
        v = target_v
        while True:
            u = parent_u[v]
            prev_v = match_l[u]
            match_l[u] = v
            match_r[v] = u
            if u == start:
                break
            v = prev_v

    if canonical_lex:
        _lex_canonicalize_matching(num_left, num_right, adj, match_l, match_r, dual_u, dual_v)

    total_cost = sum(best_edge[(u, match_l[u])] for u in range(num_left))
    return MatchingResult(
        feasible=True,
        assignment=tuple(match_l),
        total_cost=total_cost,
        dual_u=tuple(dual_u),
        dual_v=tuple(dual_v),
        hall_left=(),
        hall_right=(),
    )


def murty_top_k_matching(
    num_left: int,
    num_right: int,
    edges: Iterable[tuple[int, int, int]],
    k: int,
) -> list[MatchingResult]:
    """Exact Murty partitioning returning up to k distinct minimum-cost matchings.

    Results are strictly ordered by (total_cost, assignment).
    """
    _require_int(num_left, "num_left")
    _require_int(num_right, "num_right")
    _require_int(k, "k")
    if num_left < 0 or num_right < 0:
        raise ValueError("num_left and num_right must be non-negative")
    if k < 0:
        raise ValueError("k must be non-negative")

    best_edge: dict[tuple[int, int], int] = {}
    for u, v, cost in edges:
        _require_int(u, "u")
        _require_int(v, "v")
        _require_int(cost, "cost")
        if not (0 <= u < num_left) or not (0 <= v < num_right):
            raise ValueError(f"Edge ({u}, {v}) out of bounds ({num_left}, {num_right})")
        key = (u, v)
        prev = best_edge.get(key)
        if prev is None or cost < prev:
            best_edge[key] = cost

    if k == 0:
        return []

    dedup_edges = [(u, v, c) for (u, v), c in sorted(best_edge.items())]
    root = min_cost_bipartite_matching(num_left, num_right, dedup_edges, canonical_lex=True)
    if not root.feasible or root.assignment is None or root.total_cost is None:
        return []

    opt_cost = root.total_cost
    opt_duals = (root.dual_u, root.dual_v)

    def _solve_subproblem(
        included: tuple[tuple[int, int], ...],
        excluded: frozenset[tuple[int, int]],
    ) -> tuple[int, tuple[int, ...]] | None:
        used_l = {u for u, _ in included}
        used_r = {v for _, v in included}
        fixed_cost = sum(best_edge[pair] for pair in included)
        rem_l = [u for u in range(num_left) if u not in used_l]
        rem_r = [v for v in range(num_right) if v not in used_r]
        if not rem_l:
            full = [0] * num_left
            for u, v in included:
                full[u] = v
            return fixed_cost, tuple(full)
        if len(rem_l) > len(rem_r):
            return None

        l_idx = {u: idx for idx, u in enumerate(rem_l)}
        r_idx = {v: idx for idx, v in enumerate(rem_r)}
        sub_edges: list[tuple[int, int, int]] = []
        for (u, v), cost in best_edge.items():
            if u in l_idx and v in r_idx and (u, v) not in excluded:
                sub_edges.append((l_idx[u], r_idx[v], cost))
        sub = min_cost_bipartite_matching(len(rem_l), len(rem_r), sub_edges, canonical_lex=True)
        if not sub.feasible or sub.assignment is None or sub.total_cost is None:
            return None
        full = [0] * num_left
        for u, v in included:
            full[u] = v
        for idx, sub_v in enumerate(sub.assignment):
            full[rem_l[idx]] = rem_r[sub_v]
        return fixed_cost + sub.total_cost, tuple(full)

    results: list[MatchingResult] = []
    # Heap item: (total_cost, assignment, included, excluded)
    heap: list[tuple[int, tuple[int, ...], tuple[tuple[int, int], ...], frozenset[tuple[int, int]]]] = [
        (root.total_cost, root.assignment, (), frozenset())
    ]

    while heap and len(results) < k:
        cost, assignment, included, excluded = heapq.heappop(heap)
        du, dv = opt_duals if cost == opt_cost else (None, None)
        results.append(
            MatchingResult(
                feasible=True,
                assignment=assignment,
                total_cost=cost,
                dual_u=du,
                dual_v=dv,
                hall_left=(),
                hall_right=(),
            )
        )
        if len(results) >= k:
            break

        inc_left = {u for u, _ in included}
        free_left = [u for u in range(num_left) if u not in inc_left]
        prefix = list(included)
        for u_t in free_left:
            child_inc = tuple(prefix)
            child_exc = excluded | {(u_t, assignment[u_t])}
            solved = _solve_subproblem(child_inc, child_exc)
            if solved is not None:
                c_cost, c_assign = solved
                heapq.heappush(heap, (c_cost, c_assign, child_inc, child_exc))
            prefix.append((u_t, assignment[u_t]))

    return results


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
    """Push maximum flow from source to sink along minimum-cost paths using Johnson potentials.

    Updates `graph` and `pi` in place, keeping cost + pi[u] - pi[v] >= 0 globally
    invariant across all residual edges after every augmentation.
    """
    pushed = 0
    while True:
        dist: dict[int, int] = {source: 0}
        settled: dict[int, int] = {}
        parent_node: dict[int, int] = {}
        parent_edge: dict[int, int] = {}
        heap: list[tuple[int, int]] = [(0, source)]

        reached_sink = False
        delta = 0
        while heap:
            d, u = heapq.heappop(heap)
            if d != dist[u]:
                continue
            settled[u] = d
            if u == sink:
                reached_sink = True
                delta = d
                break
            pu = pi[u]
            for idx, edge in enumerate(graph[u]):
                if edge[2] <= 0:
                    continue
                v = edge[0]
                rc = edge[3] + pu - pi[v]
                nd = d + rc
                prev = dist.get(v)
                if prev is None or nd < prev:
                    dist[v] = nd
                    parent_node[v] = u
                    parent_edge[v] = idx
                    heapq.heappush(heap, (nd, v))

        if not reached_sink:
            break

        # Shift settled nodes with d < delta by -(delta - d); keeps pi globally valid.
        for u, d in settled.items():
            if d < delta:
                pi[u] -= delta - d

        # Determine bottleneck capacity along augmenting path.
        bottleneck: int | None = None
        cur = sink
        while cur != source:
            prev_u = parent_node[cur]
            e = graph[prev_u][parent_edge[cur]]
            if bottleneck is None or e[2] < bottleneck:
                bottleneck = e[2]
            cur = prev_u

        assert bottleneck is not None and bottleneck > 0
        cur = sink
        while cur != source:
            prev_u = parent_node[cur]
            e = graph[prev_u][parent_edge[cur]]
            e[2] -= bottleneck
            graph[cur][e[1]][2] += bottleneck
            cur = prev_u
        pushed += bottleneck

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


def _reduce_set_cover(
    uncovered: int,
    active: list[tuple[int, int, int]],
) -> tuple[int, list[tuple[int, int, int]], list[tuple[int, int]]] | None:
    """Apply exact fixpoint reductions: masking, forced columns, column & row dominance."""
    forced: list[tuple[int, int]] = []
    cur = active

    while uncovered:
        # 1. Restrict subset masks to remaining uncovered elements.
        masked: list[tuple[int, int, int]] = []
        for orig_idx, mask, cost in cur:
            m = mask & uncovered
            if m:
                masked.append((orig_idx, m, cost))
        cur = masked

        # 2. Essential / forced columns (elements covered by only 1 subset).
        coverers: dict[int, list[int]] = {}
        tmp = uncovered
        while tmp:
            lsb = tmp & -tmp
            e = lsb.bit_length() - 1
            coverers[e] = []
            tmp ^= lsb

        for pos, (_, mask, _) in enumerate(cur):
            m = mask
            while m:
                lsb = m & -m
                coverers[lsb.bit_length() - 1].append(pos)
                m ^= lsb

        forced_pos: set[int] = set()
        for cov in coverers.values():
            if not cov:
                return None
            if len(cov) == 1:
                forced_pos.add(cov[0])

        if forced_pos:
            next_cur: list[tuple[int, int, int]] = []
            for pos, item in enumerate(cur):
                if pos in forced_pos:
                    orig_idx, mask, cost = item
                    forced.append((orig_idx, cost))
                    uncovered &= ~mask
                else:
                    next_cur.append(item)
            cur = next_cur
            continue

        # 3. Column dominance: drop subset a if exists b with a.mask <= b.mask and b.cost <= a.cost.
        cur.sort(key=lambda item: (item[2], -item[1].bit_count(), item[0]))
        kept_cols: list[tuple[int, int, int]] = []
        for item in cur:
            a_mask = item[1]
            dominated = False
            for _, b_mask, _ in kept_cols:
                if (a_mask & b_mask) == a_mask:
                    dominated = True
                    break
            if not dominated:
                kept_cols.append(item)
        if len(kept_cols) < len(cur):
            cur = kept_cols
            continue

        # 4. Row dominance: drop element e2 if cov(e1) <= cov(e2) (every cover of e1 covers e2).
        elem_cov: list[tuple[int, int, int]] = []
        for e, cov in coverers.items():
            cmask = 0
            for pos in cov:
                cmask |= 1 << pos
            elem_cov.append((cmask.bit_count(), e, cmask))
        elem_cov.sort()

        kept_covs: list[int] = []
        dropped_mask = 0
        for _, e, cmask in elem_cov:
            dominated = False
            for prev_c in kept_covs:
                if (prev_c & cmask) == prev_c:
                    dominated = True
                    break
            if dominated:
                dropped_mask |= 1 << e
            else:
                kept_covs.append(cmask)

        if dropped_mask:
            uncovered &= ~dropped_mask
            continue

        break

    return uncovered, cur, forced


def exact_set_cover(
    universe_size: int,
    subsets_with_costs: Sequence[tuple[Iterable[int], int]],
) -> SetCoverResult:
    """Exact minimum-cost set cover via dominance reductions and bitmask Branch-and-Bound."""
    _require_int(universe_size, "universe_size")
    if universe_size < 0:
        raise ValueError("universe_size must be non-negative")

    initial_items: list[tuple[int, int, int]] = []
    union_all = 0
    for idx, pair in enumerate(subsets_with_costs):
        if len(pair) != 2:
            raise ValueError(f"subsets_with_costs[{idx}] must be (subset, cost)")
        subset, cost = pair
        _require_int(cost, f"subsets_with_costs[{idx}].cost")
        if cost < 0:
            raise ValueError(f"subsets_with_costs[{idx}].cost must be non-negative, got {cost}")
        mask = 0
        for elem in subset:
            _require_int(elem, f"subsets_with_costs[{idx}].element")
            if not (0 <= elem < universe_size):
                raise ValueError(f"Element {elem} out of range [0, {universe_size})")
            mask |= 1 << elem
        if mask:
            initial_items.append((idx, mask, cost))
            union_all |= mask

    if universe_size == 0:
        return SetCoverResult(True, (), 0, ())

    full_mask = (1 << universe_size) - 1
    if union_all != full_mask:
        missing = tuple(e for e in range(universe_size) if not (union_all & (1 << e)))
        return SetCoverResult(False, None, None, missing)

    reduced = _reduce_set_cover(full_mask, initial_items)
    if reduced is None:
        return SetCoverResult(False, None, None, ())
    rem_root, root_cands_raw, forced = reduced

    base_cost = sum(cost for _, cost in forced)
    base_indices = tuple(sorted(idx for idx, _ in forced))
    if rem_root == 0:
        return SetCoverResult(True, base_indices, base_cost, ())

    # Composite integer weight: primary = exact cost, secondary = fewer subsets (+1 per subset).
    # Because every subset has composite weight >= 1, Branch-and-Bound can strictly prune on >=.
    mult = len(root_cands_raw) + 1
    root_cands = [(idx, mask, cost * mult + 1) for idx, mask, cost in root_cands_raw]
    cost_by_idx = {idx: cost for idx, _, cost in initial_items}

    # Greedy primal upper bound for tight initial pruning.
    greedy_rem = rem_root
    greedy_w = 0
    greedy_sel = list(base_indices)
    while greedy_rem:
        best_item: tuple[int, int, int] | None = None
        best_gain = 0
        for item in root_cands:
            gain = (item[1] & greedy_rem).bit_count()
            if gain == 0:
                continue
            if best_item is None:
                best_item, best_gain = item, gain
            else:
                lhs = item[2] * best_gain
                rhs = best_item[2] * gain
                if (lhs < rhs
                        or (lhs == rhs and (item[2], -gain, item[0]) < (best_item[2], -best_gain, best_item[0]))):
                    best_item, best_gain = item, gain
        assert best_item is not None
        greedy_sel.append(best_item[0])
        greedy_w += best_item[2]
        greedy_rem &= ~best_item[1]

    best_w = greedy_w
    best_sol = tuple(sorted(greedy_sel))
    scale = universe_size + 1

    def _dfs(
        rem: int,
        cur_w: int,
        cur_sel: tuple[int, ...],
        cands: list[tuple[int, int, int]],
    ) -> None:
        nonlocal best_w, best_sol

        # Unit-propagation loop: restrict masks, prune expensive singletons, force unique coverers.
        active = cands
        while rem:
            filtered: list[tuple[int, int, int]] = []
            for orig_idx, mask, w in active:
                if cur_w + w >= best_w:
                    continue
                m = mask & rem
                if m:
                    filtered.append((orig_idx, m, w))
            active = filtered

            elem_cands: list[tuple[int, list[tuple[int, int, int]]]] = []
            tmp = rem
            forced_items: list[tuple[int, int, int]] = []
            seen_forced: set[int] = set()
            while tmp:
                lsb = tmp & -tmp
                e = lsb.bit_length() - 1
                cov = [item for item in active if item[1] & lsb]
                if not cov:
                    return
                if len(cov) == 1:
                    item = cov[0]
                    if item[0] not in seen_forced:
                        seen_forced.add(item[0])
                        forced_items.append(item)
                else:
                    elem_cands.append((e, cov))
                tmp ^= lsb

            if forced_items:
                for orig_idx, mask, w in forced_items:
                    cur_w += w
                    if cur_w >= best_w:
                        return
                    cur_sel = (*cur_sel, orig_idx)
                    rem &= ~mask
                active = [item for item in active if item[0] not in seen_forced]
                continue

            # Admissible lower bound 1: fractional volume ceiling (exact integers).
            rem_cnt = rem.bit_count()
            min_w = -1
            min_g = 1
            for _, mask, w in active:
                g = mask.bit_count()
                if min_w < 0 or w * min_g < min_w * g:
                    min_w, min_g = w, g
            lb_vol = (rem_cnt * min_w + min_g - 1) // min_g
            if cur_w + lb_vol >= best_w:
                return

            # Admissible lower bound 2: disjoint dual packing over uncovered elements.
            elem_cands.sort(key=lambda pair: (len(pair[1]), pair[0]))
            avail = rem
            lb_pack = 0
            for e, cov in elem_cands:
                if not (avail & (1 << e)):
                    continue
                lb_pack += min(item[2] for item in cov)
                if cur_w + lb_pack >= best_w:
                    return
                union_m = 0
                for item in cov:
                    union_m |= item[1]
                avail &= ~union_m

            # Choose MRV pivot element (fewest coverers, breaking ties by highest min cover weight).
            pivot_cov = min(
                elem_cands,
                key=lambda pair: (len(pair[1]), -min(item[2] for item in pair[1]), pair[0]),
            )[1]
            pivot_cov.sort(key=lambda item: (item[2] * scale // item[1].bit_count(), item[2], item[0]))

            remaining_pool = list(active)
            for item in pivot_cov:
                orig_idx, mask, w = item
                remaining_pool = [cand for cand in remaining_pool if cand[0] != orig_idx]
                if cur_w + w >= best_w:
                    continue
                _dfs(rem & ~mask, cur_w + w, (*cur_sel, orig_idx), remaining_pool)
            return

        if cur_w < best_w:
            best_w = cur_w
            best_sol = tuple(sorted(cur_sel))

    _dfs(rem_root, 0, base_indices, root_cands)
    final_cost = sum(cost_by_idx[i] for i in best_sol)
    return SetCoverResult(True, best_sol, final_cost, ())
