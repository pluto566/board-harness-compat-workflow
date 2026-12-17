"""Exact diff-pair and required-target-net bitmask precomputation for L3 Branch-and-Bound."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from ..contracts import BoardConnectorV2, HarnessTopologyV2
from .net_eval import _pins_compatible_bool
from .protocols import _is_nc, _norm_protocol, _norm_role


def precompute_l3_pruning_tables(
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    a_cavs: Sequence[str],
    b_cavs: Sequence[str],
) -> tuple[bool, list[int], list[tuple[int, ...]], list[int], list[int], int, tuple[int, ...]]:
    """Build exact diff-pair indices, minimum diff-pair wire counts, and required target-net bitmasks."""
    harness_has_tp = any(c.twisted_pair_group is not None for c in stock.conductors)
    dp_key_to_idx: dict[tuple[str, str, str], int] = {}
    dp_min_wires: list[int] = []

    def _dp_idx(b_id: str, c_ref: str, dp_id: str) -> int:
        key = (b_id, c_ref, dp_id)
        idx = dp_key_to_idx.get(key)
        if idx is None:
            idx = len(dp_min_wires)
            dp_key_to_idx[key] = idx
            dp_min_wires.append(0)
        return idx

    a_dp: list[int] = []
    for a in a_cavs:
        hp = host_conn.pin_by_cavity(a)
        if hp is not None and hp.electrical.diff_pair_id:
            a_dp.append(_dp_idx(hp.board_id, hp.connector_ref, hp.electrical.diff_pair_id))
        else:
            a_dp.append(-1)

    req_bit_by_tc_net: dict[tuple[int, str], int] = {}
    tc_req_masks_list: list[int] = []
    for tc_idx, tc in enumerate(target_conns):
        net_pins: dict[str, list[object]] = defaultdict(list)
        tc_mask = 0
        for tp in tc.pins:
            if _is_nc(tp):
                continue
            net_pins[tp.net_name].append(tp)
            proto = _norm_protocol(tp)
            if proto in ("GND", "SHIELD"):
                continue
            if proto == "PWR" and _norm_role(tp) != "sink" and not any(
                _pins_compatible_bool(hp, tp) for hp in host_conn.pins
            ):
                continue
            rk = (tc_idx, tp.net_name)
            bit = req_bit_by_tc_net.get(rk)
            if bit is None:
                bit = 1 << len(req_bit_by_tc_net)
                req_bit_by_tc_net[rk] = bit
            tc_mask |= bit
        tc_req_masks_list.append(tc_mask)

        # Count distinct required signal nets on tc whose non-NC pins ALL carry the same diff_pair_id.
        dp_net_counts: dict[str, int] = defaultdict(int)
        for net_name, plist in net_pins.items():
            if (tc_idx, net_name) not in req_bit_by_tc_net:
                continue
            dp_ids = {p.electrical.diff_pair_id for p in plist}  # type: ignore[attr-defined]
            if len(dp_ids) == 1:
                only_dp = next(iter(dp_ids))
                if only_dp:
                    dp_net_counts[only_dp] += 1
        for dp_id, cnt in dp_net_counts.items():
            idx = _dp_idx(tc.board_id, tc.connector_ref, dp_id)
            if cnt > dp_min_wires[idx]:
                dp_min_wires[idx] = cnt

    b_dps: list[tuple[int, ...]] = []
    b_req_mask: list[int] = []
    for b in b_cavs:
        dps: list[int] = []
        rmask = 0
        for tc_idx, tc in enumerate(target_conns):
            tp = tc.pin_by_cavity(b)
            if tp is None:
                continue
            if tp.electrical.diff_pair_id:
                dps.append(_dp_idx(tp.board_id, tp.connector_ref, tp.electrical.diff_pair_id))
            if not _is_nc(tp):
                bit = req_bit_by_tc_net.get((tc_idx, tp.net_name))
                if bit is not None:
                    rmask |= bit
        b_dps.append(tuple(dps))
        b_req_mask.append(rmask)

    all_req_mask = (1 << len(req_bit_by_tc_net)) - 1
    return harness_has_tp, a_dp, b_dps, dp_min_wires, b_req_mask, all_req_mask, tuple(tc_req_masks_list)
