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
    """Result of minimum-cost left-perfect bipartite matching."""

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
    *,
    locked_l: set[int] | None = None,
    locked_r_init: set[int] | None = None,
    excluded: frozenset[tuple[int, int]] | None = None,
) -> None:
    """Transform an optimal matching into the lexicographically smallest one inside E_0."""
    has_locks = bool(locked_l)
    has_exc = bool(excluded)
    tight_adj: list[list[int]] = []
    needs_work = False
    for u in range(num_left):
        if has_locks and u in locked_l:  # type: ignore[operator]
            tight_adj.append([])
            continue
        du = dual_u[u]
        if has_exc:
            row = [
                v for v, c in adj[u]
                if du + dual_v[v] == c
                and (not locked_r_init or v not in locked_r_init)
                and (u, v) not in excluded  # type: ignore[operator]
            ]
        else:
            row = [v for v, c in adj[u] if du + dual_v[v] == c]
        tight_adj.append(row)
        if row and row[0] < match_l[u]:
            needs_work = True
    if not needs_work:
        return

    t0 = num_left + num_right
    locked_r = [False] * num_right
    if locked_r_init:
        for r in locked_r_init:
            locked_r[r] = True
    zero_dual_r = [r for r in range(num_right) if dual_v[r] == 0 and not locked_r[r]]
    vis = [0] * (t0 + 1)
    parent = [-1] * (t0 + 1)
    gen = 0

    for i in range(num_left):
        if has_locks and i in locked_l:  # type: ignore[operator]
            continue
        j_cur = match_l[i]
        row_i = tight_adj[i]
        if not row_i or row_i[0] >= j_cur:
            locked_r[j_cur] = True
            continue
        for j in row_i:
            if j >= j_cur:
                break
            if locked_r[j]:
                continue
            u1 = match_r[j]
            if u1 != -1 and (u1 <= i or (has_locks and u1 in locked_l)):  # type: ignore[operator]
                continue

            if u1 == -1 and dual_v[j_cur] == 0:
                match_l[i] = j
                match_r[j] = i
                match_r[j_cur] = -1
                j_cur = j
                break

            src = t0 if u1 == -1 else u1
            dst = (num_left + j_cur) if dual_v[j_cur] < 0 else t0
            gen += 1
            vis[src] = gen
            parent[src] = -1
            queue: deque[int] = deque((src,))
            found = False

            while queue and not found:
                node = queue.popleft()
                if node < num_left:
                    cur_m = match_l[node]
                    for r in tight_adj[node]:
                        if r == cur_m or r == j or locked_r[r]:
                            continue
                        rn = num_left + r
                        if vis[rn] != gen:
                            vis[rn] = gen
                            parent[rn] = node
                            if rn == dst:
                                found = True
                                break
                            queue.append(rn)
                elif node < t0:
                    r = node - num_left
                    if r == j_cur or match_r[r] == -1:
                        if dual_v[r] == 0 and vis[t0] != gen:
                            vis[t0] = gen
                            parent[t0] = node
                            if t0 == dst:
                                found = True
                                break
                            queue.append(t0)
                    else:
                        u_back = match_r[r]
                        if u_back > i and not (has_locks and u_back in locked_l) and vis[u_back] != gen:  # type: ignore[operator]
                            vis[u_back] = gen
                            parent[u_back] = node
                            queue.append(u_back)
                else:
                    for r in zero_dual_r:
                        if r == j or r == j_cur or locked_r[r]:
                            continue
                        mr = match_r[r]
                        if mr > i and not (has_locks and mr in locked_l):  # type: ignore[operator]
                            rn = num_left + r
                            if vis[rn] != gen:
                                vis[rn] = gen
                                parent[rn] = t0
                                if rn == dst:
                                    found = True
                                    break
                                queue.append(rn)

            if found:
                path: list[int] = []
                cur = dst
                while cur != -1:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()
                j_cur_entered = False
                for idx_p in range(len(path) - 1):
                    a, b = path[idx_p], path[idx_p + 1]
                    if a < num_left and num_left <= b < t0:
                        r = b - num_left
                        match_l[a] = r
                        match_r[r] = a
                        if r == j_cur:
                            j_cur_entered = True
                    elif a == t0 and num_left <= b < t0:
                        match_r[b - num_left] = -1
                match_l[i] = j
                match_r[j] = i
                if not j_cur_entered:
                    match_r[j_cur] = -1
                j_cur = j
                break

        locked_r[j_cur] = True


def _build_adj(
    num_left: int,
    num_right: int,
    edges: Iterable[tuple[int, int, int]],
) -> tuple[list[dict[int, int]], list[list[tuple[int, int]]]]:
    row_best: list[dict[int, int]] = [{} for _ in range(num_left)]
    for u, v, cost in edges:
        if type(u) is not int or type(v) is not int or type(cost) is not int:
            _require_int(u, "u")
            _require_int(v, "v")
            _require_int(cost, "cost")
        if not (0 <= u < num_left) or not (0 <= v < num_right):
            raise ValueError(f"Edge ({u}, {v}) out of bounds ({num_left}, {num_right})")
        row = row_best[u]
        prev = row.get(v)
        if prev is None or cost < prev:
            row[v] = cost
    adj = [sorted(row.items()) for row in row_best]
    return row_best, adj


def min_cost_bipartite_matching(
    num_left: int,
    num_right: int,
    edges: Iterable[tuple[int, int, int]],
    *,
    canonical_lex: bool = False,
) -> MatchingResult:
    """Exact sparse minimum-cost left-perfect bipartite matching."""
    if type(num_left) is not int or type(num_right) is not int:
        _require_int(num_left, "num_left")
        _require_int(num_right, "num_right")
    if num_left < 0 or num_right < 0:
        raise ValueError("num_left and num_right must be non-negative")

    row_best, adj = _build_adj(num_left, num_right, edges)
    if num_left == 0:
        return MatchingResult(True, (), 0, (), (0,) * num_right, (), ())

    dual_u = [min(row.values()) if row else 0 for row in row_best]
    dual_v = [0] * num_right
    match_l = [-1] * num_left
    match_r = [-1] * num_right

    dist_r = [0] * num_right
    seen_r = [0] * num_right
    parent_u = [0] * num_right
    gen = 0
    heappush = heapq.heappush
    heappop = heapq.heappop

    for start in range(num_left):
        adj_start = adj[start]
        if not adj_start:
            return MatchingResult(False, None, None, None, None, (start,), ())

        u0 = dual_u[start]
        fast_v = -1
        for v, cost in adj_start:
            if match_r[v] == -1 and cost == u0 + dual_v[v]:
                fast_v = v
                break
        if fast_v != -1:
            match_l[start] = fast_v
            match_r[fast_v] = start
            continue

        gen += 1
        settled_l: list[tuple[int, int]] = [(start, 0)]
        settled_r: list[tuple[int, int]] = []
        heap: list[tuple[int, int]] = []

        for v, cost in adj_start:
            rc = cost - u0 - dual_v[v]
            seen_r[v] = gen
            dist_r[v] = rc
            parent_u[v] = start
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
            u_pot = dual_u[u_next]
            for v2, cost in adj[u_next]:
                nd = d + (cost - u_pot - dual_v[v2])
                if seen_r[v2] != gen or nd < dist_r[v2]:
                    seen_r[v2] = gen
                    dist_r[v2] = nd
                    parent_u[v2] = u_next
                    heappush(heap, (nd, v2))

        if target_v == -1:
            return MatchingResult(
                False, None, None, None, None,
                tuple(sorted(u for u, _ in settled_l)),
                tuple(sorted(v for v, _ in settled_r)),
            )

        for u, dl in settled_l:
            if dl < delta:
                dual_u[u] += delta - dl
        for v, dr in settled_r:
            if dr < delta:
                dual_v[v] -= delta - dr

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

    total_cost = sum(row_best[u][match_l[u]] for u in range(num_left))
    return MatchingResult(True, tuple(match_l), total_cost, tuple(dual_u), tuple(dual_v), (), ())


from .murty import murty_top_k_matching  # noqa: E402, F401
