"""Solver-side Union-Find board-internal net merging for assembly electrical checks."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    ConductorV2,
    HarnessTopologyV2,
)
from .protocols import _is_nc


class _SolverDisjointSet:
    """Self-contained disjoint-set structure for solver-side electrical net merging."""

    def __init__(self) -> None:
        self._parent: dict[Any, Any] = {}

    def add(self, item: Any) -> None:
        if item not in self._parent:
            self._parent[item] = item

    def find(self, item: Any) -> Any:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        cur = item
        while self._parent[cur] != root:
            nxt = self._parent[cur]
            self._parent[cur] = root
            cur = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[rb] = ra

    def components(self) -> dict[Any, list[Any]]:
        groups: dict[Any, list[Any]] = defaultdict(list)
        for item in self._parent:
            groups[self.find(item)].append(item)
        return groups


@dataclass(frozen=True)
class MergedNetComponent:
    """An electrical net including any harness connection between physical pins."""

    root: Any
    pins: tuple[BoardPinV2, ...]
    conductors: tuple[ConductorV2, ...]
    bridging_conductors: tuple[ConductorV2, ...]


@dataclass(frozen=True)
class MergedAssemblyNets:
    """Result of merging board-internal non-NC nets with harness conductors."""

    uf: Any
    components: tuple[MergedNetComponent, ...]
    wired_roots: frozenset[Any]
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]]
    wired_cavs_by_conn: dict[tuple[str, str], set[str]]


def _dedup_identical_board_pins(pins: Sequence[BoardPinV2]) -> tuple[BoardPinV2, ...]:
    """Collapse exact same-(board, net, electrical) fan-out duplicates while preserving all conflicts."""
    if len(pins) == 2:
        p0, p1 = pins[0], pins[1]
        if p0.board_id != p1.board_id or p0.net_name != p1.net_name or p0.electrical != p1.electrical:
            return (p0, p1)
        return (p0,)
    seen: set[tuple[str, str, Any]] = set()
    out: list[BoardPinV2] = []
    for p in pins:
        key = (p.board_id, p.net_name, p.electrical)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return tuple(out)


def _conductor_carry_ma(
    cond: ConductorV2,
    current_limits: Mapping[str, Mapping[str, int]],
) -> int:
    # Unknown wire capacity contributes no verified current. The caller
    # distinguishes this from a known zero rating on a loaded circuit.
    best = cond.rated_current_ma or 0
    for term in cond.terminals:
        if not term.parked:
            lim = current_limits.get(term.end_id)
            if lim is not None:
                cap = lim.get(term.cavity_id)
                if cap is not None and cap < best:
                    best = cap
    return best


def merge_assembly_nets(
    host_connector: BoardConnectorV2,
    target_connectors: Mapping[str, BoardConnectorV2],
    harness: HarnessTopologyV2,
    host_end_id: str,
) -> MergedAssemblyNets:
    """Merge board-internal non-NC same-name nets with non-parked harness conductors."""
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_connector, **target_connectors}

    parent: list[int] = []
    pins_list: list[BoardPinV2] = []
    pin_conn_keys: list[tuple[str, str]] = []
    pin_id_by_conn: dict[tuple[str, str], dict[str, int]] = {}
    net_rep: dict[tuple[str, str], int] = {}

    def _find(x: int) -> int:
        r = x
        while parent[r] != r:
            r = parent[r]
        while parent[x] != r:
            nxt = parent[x]
            parent[x] = r
            x = nxt
        return r

    for bconn in end_to_conn.values():
        ckey = (bconn.board_id, bconn.connector_ref)
        if ckey in pin_id_by_conn:
            continue
        cmap: dict[str, int] = {}
        pin_id_by_conn[ckey] = cmap
        for pin in bconn.pins:
            idx = len(parent)
            parent.append(idx)
            pins_list.append(pin)
            pin_conn_keys.append(ckey)
            cmap[pin.cavity_id] = idx
            if not _is_nc(pin):
                nkey = (pin.board_id, pin.net_name)
                rep = net_rep.get(nkey)
                if rep is not None:
                    ra, rb = _find(rep), _find(idx)
                    if ra != rb:
                        parent[rb] = ra
                else:
                    net_rep[nkey] = idx

    num_pins = len(pins_list)
    conds_list: list[ConductorV2] = []
    is_bridging: list[bool] = []
    is_local_link: list[bool] = []
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)

    end_pin_maps: dict[str, dict[str, int]] = {
        eid: pin_id_by_conn[(bconn.board_id, bconn.connector_ref)]
        for eid, bconn in end_to_conn.items()
    }

    for cond in harness.conductors:
        c_idx = len(parent)
        parent.append(c_idx)
        conds_list.append(cond)
        mated_count = 0
        first_eid: str | None = None
        multi_end = False
        mated_pins: list[BoardPinV2] = []
        for term in cond.terminals:
            if term.parked:
                continue
            pmap = end_pin_maps.get(term.end_id)
            if pmap is None:
                continue
            p_idx = pmap.get(term.cavity_id)
            if p_idx is not None:
                ra, rb = _find(c_idx), _find(p_idx)
                if ra != rb:
                    parent[rb] = ra
                mated_count += 1
                if first_eid is None:
                    first_eid = term.end_id
                elif term.end_id != first_eid:
                    multi_end = True
                mated_pins.append(pins_list[p_idx])
        is_local_link.append(mated_count >= 2)
        is_bridging.append(multi_end)
        if multi_end:
            for pin in mated_pins:
                dp_id = pin.electrical.diff_pair_id
                if dp_id:
                    diff_pair_wires[(pin.board_id, pin.connector_ref, dp_id)].append(
                        (cond.conductor_id, cond.twisted_pair_group)
                    )

    comp_conds_map: dict[int, list[ConductorV2]] = {}
    comp_bridge_map: dict[int, list[ConductorV2]] = {}
    comp_has_link: set[int] = set()
    for ci, cond in enumerate(conds_list):
        root = _find(num_pins + ci)
        lst = comp_conds_map.get(root)
        if lst is None:
            comp_conds_map[root] = [cond]
        else:
            lst.append(cond)
        if is_local_link[ci]:
            comp_has_link.add(root)
        if is_bridging[ci]:
            bl = comp_bridge_map.get(root)
            if bl is None:
                comp_bridge_map[root] = [cond]
            else:
                bl.append(cond)

    comp_pins_map: dict[int, list[BoardPinV2]] = {}
    pin_roots: list[int] = [0] * num_pins
    for pi, pin in enumerate(pins_list):
        root = _find(pi)
        pin_roots[pi] = root
        if root in comp_has_link:
            pl = comp_pins_map.get(root)
            if pl is None:
                comp_pins_map[root] = [pin]
            else:
                pl.append(pin)

    components: list[MergedNetComponent] = []
    wired_roots: set[int] = set()
    wired_cavs_by_conn: dict[tuple[str, str], set[str]] = defaultdict(set)

    for root, cc in comp_conds_map.items():
        if root not in comp_has_link:
            continue
        bridging = tuple(comp_bridge_map.get(root, ()))
        cp = comp_pins_map.get(root, ())
        if bridging and len(cp) >= 2:
            p0 = cp[0]
            b0, r0 = p0.board_id, p0.connector_ref
            if any(p.board_id != b0 or p.connector_ref != r0 for p in cp[1:]):
                wired_roots.add(root)
        components.append(
            MergedNetComponent(
                root=root,
                pins=tuple(cp),
                conductors=tuple(cc),
                bridging_conductors=bridging,
            )
        )

    for pi, pin in enumerate(pins_list):
        if pin_roots[pi] in wired_roots:
            wired_cavs_by_conn[pin_conn_keys[pi]].add(pin.cavity_id)

    return MergedAssemblyNets(
        uf=None,
        components=tuple(components),
        wired_roots=frozenset(wired_roots),
        diff_pair_wires=dict(diff_pair_wires),
        wired_cavs_by_conn=dict(wired_cavs_by_conn),
    )
