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

    uf: _SolverDisjointSet
    components: tuple[MergedNetComponent, ...]
    wired_roots: frozenset[Any]
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]]


def _dedup_identical_board_pins(pins: Sequence[BoardPinV2]) -> tuple[BoardPinV2, ...]:
    """Collapse exact same-(board, net, electrical) fan-out duplicates while preserving all conflicts."""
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
    caps = [cond.rated_current_ma or 0]
    for term in cond.terminals:
        if not term.parked and term.end_id in current_limits:
            cap = current_limits[term.end_id].get(term.cavity_id)
            if cap is not None:
                caps.append(cap)
    return min(caps)


def merge_assembly_nets(
    host_connector: BoardConnectorV2,
    target_connectors: Mapping[str, BoardConnectorV2],
    harness: HarnessTopologyV2,
    host_end_id: str,
) -> MergedAssemblyNets:
    """Merge board-internal non-NC same-name nets with non-parked harness conductors."""
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_connector, **target_connectors}
    uf = _SolverDisjointSet()
    pin_by_node: dict[tuple[str, str, str, str], BoardPinV2] = {}
    cond_by_node: dict[tuple[str, str], ConductorV2] = {}
    net_rep: dict[tuple[str, str], tuple[str, str, str, str]] = {}

    seen_conns: set[tuple[str, str]] = set()
    for bconn in end_to_conn.values():
        ckey = (bconn.board_id, bconn.connector_ref)
        if ckey in seen_conns:
            continue
        seen_conns.add(ckey)
        for pin in bconn.pins:
            pnode = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
            uf.add(pnode)
            pin_by_node[pnode] = pin
            if not _is_nc(pin):
                nkey = (pin.board_id, pin.net_name)
                if nkey in net_rep:
                    uf.union(net_rep[nkey], pnode)
                else:
                    net_rep[nkey] = pnode

    bridging_ids: set[str] = set()
    local_links: set[str] = set()
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)

    for cond in harness.conductors:
        cnode = ("COND", cond.conductor_id)
        uf.add(cnode)
        cond_by_node[cnode] = cond
        mated: list[tuple[str, BoardPinV2]] = []
        for term in cond.terminals:
            if term.parked or term.end_id not in end_to_conn:
                continue
            bconn = end_to_conn[term.end_id]
            pin = bconn.pin_by_cavity(term.cavity_id)
            if pin is not None:
                pnode = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
                uf.union(cnode, pnode)
                mated.append((term.end_id, pin))
        if len(mated) >= 2:
            local_links.add(cond.conductor_id)
        if len({eid for eid, _ in mated}) >= 2:
            bridging_ids.add(cond.conductor_id)
            for _, pin in mated:
                if pin.electrical.diff_pair_id:
                    diff_pair_wires[(pin.board_id, pin.connector_ref, pin.electrical.diff_pair_id)].append(
                        (cond.conductor_id, cond.twisted_pair_group)
                    )

    components: list[MergedNetComponent] = []
    wired_roots: set[Any] = set()
    for root, members in uf.components().items():
        comp_conds = tuple(cond_by_node[m] for m in members if m in cond_by_node)
        if not comp_conds:
            continue
        bridging = tuple(c for c in comp_conds if c.conductor_id in bridging_ids)
        if not any(c.conductor_id in local_links for c in comp_conds):
            continue
        comp_pins = tuple(pin_by_node[m] for m in members if m in pin_by_node)
        if bridging and len({(p.board_id, p.connector_ref) for p in comp_pins}) >= 2:
            wired_roots.add(root)
        components.append(
            MergedNetComponent(
                root=root,
                pins=comp_pins,
                conductors=comp_conds,
                bridging_conductors=bridging,
            )
        )

    return MergedAssemblyNets(
        uf=uf,
        components=tuple(components),
        wired_roots=frozenset(wired_roots),
        diff_pair_wires=dict(diff_pair_wires),
    )
