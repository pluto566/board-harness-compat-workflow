"""Exact sparse minimum-cost bipartite matching and Murty Top-K partitioning.

All costs and dual potentials use exact Python integers so results are
bit-for-bit reproducible across platforms with zero third-party dependencies.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Iterable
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
