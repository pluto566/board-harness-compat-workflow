"""Warm-started exact Murty Top-K bipartite matching partitioning."""

from __future__ import annotations

import heapq
from collections.abc import Iterable

from .matching import (
    MatchingResult,
    _build_adj,
    _lex_canonicalize_matching,
    _require_int,
    min_cost_bipartite_matching,
)


def _murty_warm_solve(
    num_left: int,
    num_right: int,
    adj: list[list[tuple[int, int]]],
    rev_adj: list[list[tuple[int, int]]],
    row_best: list[dict[int, int]],
    parent_assign: tuple[int, ...],
    parent_du: tuple[int, ...],
    parent_dv: tuple[int, ...],
    included: tuple[tuple[int, int], ...],
    excluded: frozenset[tuple[int, int]],
    u_t: int,
) -> tuple[int, tuple[int, ...], tuple[int, ...], tuple[int, ...]] | None:
    """Warm-started O(E log N) Murty child solve via dual-preserving single augmentation."""
    v_t = parent_assign[u_t]
    inc_l = {u for u, _ in included}
    inc_r = {v for _, v in included}

    has_edge = False
    for v, _ in adj[u_t]:
        if v not in inc_r and (u_t, v) not in excluded:
            has_edge = True
            break
    if not has_edge:
        return None

    match_l = list(parent_assign)
    match_r = [-1] * num_right
    for u, v in enumerate(match_l):
        match_r[v] = u
    match_l[u_t] = -1
    match_r[v_t] = -1

    du = list(parent_du)
    dv = list(parent_dv)
    heappush = heapq.heappush
    heappop = heapq.heappop

    # If dv[v_t] < 0, restore dv[unmatched] == 0 via one backward Dijkstra from v_t.
    if dv[v_t] < 0:
        deficit = -dv[v_t]
        dist_r_b: dict[int, int] = {v_t: 0}
        dist_l_b: dict[int, int] = {}
        parent_r_of_u: dict[int, int] = {}
        settled_r_b: list[tuple[int, int]] = []
        heap_b: list[tuple[int, int]] = [(0, v_t)]
        best_t_dist = deficit
        best_t_r = v_t

        while heap_b:
            d, r = heappop(heap_b)
            if d >= best_t_dist:
                break
            if d != dist_r_b[r]:
                continue
            settled_r_b.append((r, d))
            if r != v_t and match_r[r] != -1:
                cand_t = d - dv[r]
                if cand_t < best_t_dist:
                    best_t_dist = cand_t
                    best_t_r = r
            dvr = dv[r]
            for u, cost in rev_adj[r]:
                if u in inc_l or (u, r) in excluded:
                    continue
                nd = d + (cost - du[u] - dvr)
                if nd >= best_t_dist:
                    continue
                prev_u = dist_l_b.get(u)
                if prev_u is None or nd < prev_u:
                    dist_l_b[u] = nd
                    parent_r_of_u[u] = r
                    if u != u_t:
                        r2 = match_l[u]
                        prev_r2 = dist_r_b.get(r2)
                        if prev_r2 is None or nd < prev_r2:
                            dist_r_b[r2] = nd
                            heappush(heap_b, (nd, r2))

        delta_b = best_t_dist
        for r, dr in settled_r_b:
            if dr < delta_b:
                dv[r] += delta_b - dr
        for u, dl in dist_l_b.items():
            if dl < delta_b:
                du[u] -= delta_b - dl

        if best_t_r != v_t:
            cur_r = best_t_r
            while cur_r != v_t:
                u_step = match_r[cur_r]
                nxt_r = parent_r_of_u[u_step]
                match_r[cur_r] = -1
                match_l[u_step] = nxt_r
                cur_r = nxt_r
            match_r = [-1] * num_right
            for u, v in enumerate(match_l):
                if v != -1:
                    match_r[v] = u

    # Single forward Dijkstra augmentation from u_t.
    dist_r: dict[int, int] = {}
    parent_u: dict[int, int] = {}
    settled_l: list[tuple[int, int]] = [(u_t, 0)]
    settled_r: list[tuple[int, int]] = []
    heap: list[tuple[int, int]] = []

    du0 = du[u_t]
    for v, cost in adj[u_t]:
        if v in inc_r or (u_t, v) in excluded:
            continue
        rc = cost - du0 - dv[v]
        dist_r[v] = rc
        parent_u[v] = u_t
        heappush(heap, (rc, v))

    target_v = -1
    delta = 0
    while heap:
        d, v = heappop(heap)
        if d != dist_r[v]:
            continue
        settled_r.append((v, d))
        u_next = match_r[v]
        if u_next == -1:
            target_v = v
            delta = d
            break
        settled_l.append((u_next, d))
        u_pot = du[u_next]
        for v2, cost in adj[u_next]:
            if v2 in inc_r or (u_next, v2) in excluded:
                continue
            nd = d + (cost - u_pot - dv[v2])
            prev_d = dist_r.get(v2)
            if prev_d is None or nd < prev_d:
                dist_r[v2] = nd
                parent_u[v2] = u_next
                heappush(heap, (nd, v2))

    if target_v == -1:
        return None

    for u, dl in settled_l:
        if dl < delta:
            du[u] += delta - dl
    for v, dr in settled_r:
        if dr < delta:
            dv[v] -= delta - dr

    v = target_v
    while True:
        u = parent_u[v]
        prev_v = match_l[u]
        match_l[u] = v
        match_r[v] = u
        if u == u_t:
            break
        v = prev_v

    _lex_canonicalize_matching(
        num_left, num_right, adj, match_l, match_r, du, dv,
        locked_l=inc_l, locked_r_init=inc_r, excluded=excluded,
    )
    total_cost = sum(row_best[u][match_l[u]] for u in range(num_left))
    return total_cost, tuple(match_l), tuple(du), tuple(dv)


def murty_top_k_matching(
    num_left: int,
    num_right: int,
    edges: Iterable[tuple[int, int, int]],
    k: int,
) -> list[MatchingResult]:
    """Exact Murty partitioning returning up to k distinct minimum-cost matchings."""
    _require_int(num_left, "num_left")
    _require_int(num_right, "num_right")
    _require_int(k, "k")
    if num_left < 0 or num_right < 0:
        raise ValueError("num_left and num_right must be non-negative")
    if k < 0:
        raise ValueError("k must be non-negative")

    row_best, adj = _build_adj(num_left, num_right, edges)
    if k == 0:
        return []

    dedup_edges = [(u, v, c) for u in range(num_left) for v, c in adj[u]]
    root = min_cost_bipartite_matching(num_left, num_right, dedup_edges, canonical_lex=True)
    if not root.feasible or root.assignment is None or root.total_cost is None:
        return []
    assert root.dual_u is not None and root.dual_v is not None

    opt_cost = root.total_cost
    opt_duals = (root.dual_u, root.dual_v)

    rev_adj: list[list[tuple[int, int]]] = [[] for _ in range(num_right)]
    for u in range(num_left):
        for v, c in adj[u]:
            rev_adj[v].append((u, c))

    results: list[MatchingResult] = []
    heap: list[tuple[int, tuple[int, ...], tuple[int, ...], tuple[int, ...], tuple[tuple[int, int], ...], frozenset[tuple[int, int]]]] = [
        (root.total_cost, root.assignment, root.dual_u, root.dual_v, (), frozenset())
    ]

    while heap and len(results) < k:
        cost, assignment, du, dv, included, excluded = heapq.heappop(heap)
        r_du, r_dv = opt_duals if cost == opt_cost else (None, None)
        results.append(MatchingResult(True, assignment, cost, r_du, r_dv, (), ()))
        if len(results) >= k:
            break

        inc_left = {u for u, _ in included}
        prefix = list(included)
        for u_t in range(num_left):
            if u_t in inc_left:
                continue
            child_inc = tuple(prefix)
            child_exc = excluded | {(u_t, assignment[u_t])}
            solved = _murty_warm_solve(
                num_left, num_right, adj, rev_adj, row_best,
                assignment, du, dv, child_inc, child_exc, u_t,
            )
            if solved is not None:
                c_cost, c_assign, c_du, c_dv = solved
                heapq.heappush(heap, (c_cost, c_assign, c_du, c_dv, child_inc, child_exc))
            prefix.append((u_t, assignment[u_t]))

    return results
