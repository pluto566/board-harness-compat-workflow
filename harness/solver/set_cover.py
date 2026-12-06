"""Exact minimum-cost set cover via dominance reductions and bitmask Branch-and-Bound."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import NamedTuple

from .matching import _require_int


class SetCoverResult(NamedTuple):
    """Result of exact minimum-cost set cover."""

    feasible: bool
    selected_indices: tuple[int, ...] | None
    total_cost: int | None
    uncovered_elements: tuple[int, ...]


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
