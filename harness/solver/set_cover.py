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
    universe_size: int,
) -> tuple[int, list[tuple[int, int, int]], list[tuple[int, int]]] | None:
    """Apply exact fixpoint reductions: masking, forced columns, column & row dominance."""
    forced: list[tuple[int, int]] = []
    cur = active

    while uncovered:
        masked: list[tuple[int, int, int]] = []
        union_m = 0
        for orig_idx, mask, cost in cur:
            m = mask & uncovered
            if m:
                masked.append((orig_idx, m, cost))
                union_m |= m
        if union_m != uncovered:
            return None
        cur = masked

        # 2. Essential / forced columns using integer bitmasks of covering column positions.
        cov_bits = [0] * universe_size
        for pos, (_, mask, _) in enumerate(cur):
            bit_pos = 1 << pos
            m = mask
            while m:
                lsb = m & -m
                cov_bits[lsb.bit_length() - 1] |= bit_pos
                m ^= lsb

        forced_mask = 0
        tmp = uncovered
        while tmp:
            lsb = tmp & -tmp
            cm = cov_bits[lsb.bit_length() - 1]
            if cm == 0:
                return None
            if (cm & (cm - 1)) == 0:
                forced_mask |= cm
            tmp ^= lsb

        if forced_mask:
            next_cur: list[tuple[int, int, int]] = []
            for pos, item in enumerate(cur):
                if forced_mask & (1 << pos):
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
        kept_masks: list[int] = []
        for item in cur:
            a_mask = item[1]
            dominated = False
            for b_mask in kept_masks:
                if (a_mask & b_mask) == a_mask:
                    dominated = True
                    break
            if not dominated:
                kept_cols.append(item)
                kept_masks.append(a_mask)
        if len(kept_cols) < len(cur):
            cur = kept_cols
            continue

        # 4. Row dominance: drop element e2 if cov(e1) <= cov(e2).
        elem_cov: list[tuple[int, int, int]] = []
        tmp = uncovered
        while tmp:
            lsb = tmp & -tmp
            e = lsb.bit_length() - 1
            cm = cov_bits[e]
            elem_cov.append((cm.bit_count(), e, cm))
            tmp ^= lsb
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

    reduced = _reduce_set_cover(full_mask, initial_items, universe_size)
    if reduced is None:
        return SetCoverResult(False, None, None, ())
    rem_root, root_cands_raw, forced = reduced

    base_cost = sum(cost for _, cost in forced)
    base_indices = tuple(sorted(idx for idx, _ in forced))
    if rem_root == 0:
        return SetCoverResult(True, base_indices, base_cost, ())

    # Composite integer weight: primary = exact cost, secondary = fewer subsets (+1 per subset).
    mult = len(root_cands_raw) + 1
    root_cands = sorted(
        [(idx, mask, cost * mult + 1) for idx, mask, cost in root_cands_raw],
        key=lambda item: (item[2], -item[1].bit_count(), item[0]),
    )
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

        # Active stays sorted by (w, ...) ascending so lowest-bit coverer always has minimum weight!
        active = cands
        while rem:
            filtered: list[tuple[int, int, int]] = []
            union_m = 0
            limit_w = best_w - cur_w
            for orig_idx, mask, w in active:
                if w >= limit_w:
                    break  # active is sorted by w ascending!
                m = mask & rem
                if m:
                    filtered.append((orig_idx, m, w))
                    union_m |= m
            if union_m != rem:
                return
            active = filtered

            # Build per-element cover bitmask in a single pass over active candidates.
            n_act = len(active)
            cov_bits: dict[int, int] = {}
            for pos in range(n_act):
                bit_pos = 1 << pos
                m = active[pos][1]
                while m:
                    lsb = m & -m
                    e = lsb.bit_length() - 1
                    cov_bits[e] = cov_bits.get(e, 0) | bit_pos
                    m ^= lsb

            forced_mask = 0
            elem_info: list[tuple[int, int, int, int]] = []  # (cov_cnt, -min_w, e, cmask)
            tmp = rem
            while tmp:
                lsb = tmp & -tmp
                e = lsb.bit_length() - 1
                cm = cov_bits[e]
                if (cm & (cm - 1)) == 0:
                    forced_mask |= cm
                else:
                    min_pos = (cm & -cm).bit_length() - 1
                    elem_info.append((cm.bit_count(), -active[min_pos][2], e, cm))
                tmp ^= lsb

            if forced_mask:
                fm = forced_mask
                while fm:
                    lsb = fm & -fm
                    p_idx = lsb.bit_length() - 1
                    orig_idx, mask, w = active[p_idx]
                    cur_w += w
                    if cur_w >= best_w:
                        return
                    cur_sel = (*cur_sel, orig_idx)
                    rem &= ~mask
                    fm ^= lsb
                active = [active[pos] for pos in range(n_act) if not (forced_mask & (1 << pos))]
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

            # Admissible lower bound 2: exact integer dual ascent (strictly dominates disjoint packing).
            elem_info.sort()
            slacks = [item[2] for item in active]
            lb_dual = 0
            for _, _, _, cm in elem_info:
                c_tmp = cm
                ms = best_w
                while c_tmp:
                    c_lsb = c_tmp & -c_tmp
                    s_val = slacks[c_lsb.bit_length() - 1]
                    if s_val < ms:
                        ms = s_val
                        if ms == 0:
                            break
                    c_tmp ^= c_lsb
                if ms > 0:
                    lb_dual += ms
                    if cur_w + lb_dual >= best_w:
                        return
                    c_tmp = cm
                    while c_tmp:
                        c_lsb = c_tmp & -c_tmp
                        slacks[c_lsb.bit_length() - 1] -= ms
                        c_tmp ^= c_lsb

            # MRV pivot is elem_info[0] (already sorted by (cov_cnt, -min_w, e)!).
            pivot_cm = elem_info[0][3]
            pivot_positions: list[int] = []
            c_tmp = pivot_cm
            while c_tmp:
                c_lsb = c_tmp & -c_tmp
                pivot_positions.append(c_lsb.bit_length() - 1)
                c_tmp ^= c_lsb
            pivot_positions.sort(
                key=lambda p: (active[p][2] * scale // active[p][1].bit_count(), active[p][2], active[p][0])
            )

            excluded_mask = 0
            for p_idx in pivot_positions:
                orig_idx, mask, w = active[p_idx]
                excluded_mask |= 1 << p_idx
                if cur_w + w >= best_w:
                    continue
                rem_pool = [active[pos] for pos in range(n_act) if not (excluded_mask & (1 << pos))]
                _dfs(rem & ~mask, cur_w + w, (*cur_sel, orig_idx), rem_pool)
            return

        if cur_w < best_w:
            best_w = cur_w
            best_sol = tuple(sorted(cur_sel))

    _dfs(rem_root, 0, base_indices, root_cands)
    final_cost = sum(cost_by_idx[i] for i in best_sol)
    return SetCoverResult(True, best_sol, final_cost, ())
