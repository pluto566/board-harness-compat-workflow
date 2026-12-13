"""Independent Union-Find physical circuit netlist merger and assembly simulator."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    CompatibilityFinding,
    ConductorV2,
    HarnessTopologyV2,
    WorkspaceEvidenceV2,
)
from .rules import _rc_audit_merged_net, _rc_check_mechanical, _rc_is_nc


class _UnionFind:
    """Self-contained disjoint-set structure for physical netlist merging."""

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


def _rc_simulate_assembly(
    workspace: WorkspaceEvidenceV2,
    host_board_id: str,
    host_connector_ref: str,
    host_end_id: str,
    target_conns_by_end: dict[str, BoardConnectorV2],
    harness: HarnessTopologyV2,
    *,
    report_board_id: str | None = None,
) -> tuple[int, list[CompatibilityFinding]]:
    """Build G = G_host U G_harness U G_targets via Union-Find and audit all S0..S3 rules."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    ends = harness.end_map()
    findings: list[CompatibilityFinding] = []

    if host_end_id not in ends:
        findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少主机端 {host_end_id}", board_id=host_board_id))
        return 0, findings
    findings.extend(_rc_check_mechanical(ends[host_end_id], host_conn, catalog))
    for end_id, t_conn in target_conns_by_end.items():
        if end_id not in ends:
            findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少目标端 {end_id}", board_id=t_conn.board_id))
            return 0, findings
        findings.extend(_rc_check_mechanical(ends[end_id], t_conn, catalog))

    # Build cavity specs lookup and crimp counters.
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_conn, **target_conns_by_end}
    cav_specs_by_end: dict[str, dict[str, CavitySpec]] = {}
    contact_limits = {}
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        cav_specs_by_end[eid] = spec.cavity_map() if spec is not None else {}
        contact_limits[eid] = [(p.rated_current_ma, p.cavity_map())
                               for p in (spec, catalog.get(ends[eid].housing_part)) if p is not None]

    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked and term.end_id in end_to_conn:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    uf = _UnionFind()
    pin_by_node: dict[tuple[str, str, str, str], BoardPinV2] = {}
    cond_by_node: dict[tuple[str, str], ConductorV2] = {}
    net_rep: dict[tuple[str, str], tuple[str, str, str, str]] = {}

    # Register board pins and merge board-internal non-NC nets.
    seen_conns: set[tuple[str, str]] = set()
    all_conns: list[BoardConnectorV2] = [host_conn, *target_conns_by_end.values()]
    for bconn in all_conns:
        ckey = (bconn.board_id, bconn.connector_ref)
        if ckey in seen_conns:
            continue
        seen_conns.add(ckey)
        for pin in bconn.pins:
            node = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
            uf.add(node)
            pin_by_node[node] = pin
            if not _rc_is_nc(pin):
                nkey = (pin.board_id, pin.net_name)
                if nkey in net_rep:
                    uf.union(net_rep[nkey], node)
                else:
                    net_rep[nkey] = node

    # Register harness conductors, validate per-cavity mechanical limits, and union terminals.
    bridging_cond_ids: set[str] = set()
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)
    has_twisted = any(c.twisted_pair_group is not None for c in harness.conductors)

    for cond in harness.conductors:
        cnode = ("COND", cond.conductor_id)
        uf.add(cnode)
        cond_by_node[cnode] = cond
        mated_here: list[tuple[str, BoardPinV2]] = []
        for term in cond.terminals:
            if term.parked or term.end_id not in end_to_conn:
                continue
            bconn = end_to_conn[term.end_id]
            if term.crimp_part:
                for name in (bconn.part_number, ends[term.end_id].housing_part):
                    part = catalog.get(name)
                    if part and part.terminal_parts and term.crimp_part not in part.terminal_parts:
                        findings.append(CompatibilityFinding(
                            "S3", "CRIMP_PART_MISMATCH", f"复核检出 {term.crimp_part} 与 {name} 端子清单不符",
                            board_id=bconn.board_id, conductor_ids=(cond.conductor_id,),
                        ))
                        break
            cspec = cav_specs_by_end[term.end_id].get(term.cavity_id)
            if cspec is not None:
                if crimp_counts[(term.end_id, term.cavity_id)] > cspec.max_crimps:
                    findings.append(CompatibilityFinding("S3", "MAX_CRIMPS_EXCEEDED",
                                                         f"复核检出孔位 {term.cavity_id} 超最大压接数",
                                                         board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                         conductor_ids=(cond.conductor_id,)))
                if cspec.min_awg <= cspec.max_awg and not (cspec.min_awg <= cond.awg <= cspec.max_awg):
                    findings.append(CompatibilityFinding("S3", "AWG_OUT_OF_RANGE",
                                                         f"复核检出导线 {cond.conductor_id} AWG{cond.awg} 超范围",
                                                         board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                         conductor_ids=(cond.conductor_id,)))
            elif cav_specs_by_end[term.end_id]:
                findings.append(CompatibilityFinding("S3", "UNKNOWN_CAVITY",
                                                     f"复核检出未知物理孔号 {term.cavity_id}",
                                                     board_id=bconn.board_id, cavity_ids=(term.cavity_id,),
                                                     conductor_ids=(cond.conductor_id,)))
            pin = bconn.pin_by_cavity(term.cavity_id)
            if pin is not None:
                pnode = ("PIN", pin.board_id, pin.connector_ref, pin.cavity_id)
                uf.union(cnode, pnode)
                mated_here.append((term.end_id, pin))
        if len({eid for eid, _ in mated_here}) >= 2:
            bridging_cond_ids.add(cond.conductor_id)
            for _, pin in mated_here:
                if pin.electrical.diff_pair_id:
                    diff_pair_wires[(pin.board_id, pin.connector_ref, pin.electrical.diff_pair_id)].append(
                        (cond.conductor_id, cond.twisted_pair_group)
                    )

    # Check local shorts too. Only true cross-connector links may satisfy
    # a target requirement, contribute current capacity or provide a return.
    merged_count = 0
    wired_roots: set[Any] = set()
    ground_roots: dict[str, set[Any]] = defaultdict(set)
    ground_limits: dict[str, int] = defaultdict(int)
    ground_missing: dict[str, list[str]] = defaultdict(list)
    required_ma: dict[str, int] = defaultdict(int)

    for root, members in uf.components().items():
        wires = [cond_by_node[m] for m in members if m in cond_by_node]
        if not wires:
            continue
        merged_count += 1
        pins = [pin_by_node[m] for m in members if m in pin_by_node]
        bridges = [c for c in wires if c.conductor_id in bridging_cond_ids]
        if not bridges and not any(sum(not t.parked and t.end_id in end_to_conn
                                       and end_to_conn[t.end_id].pin_by_cavity(t.cavity_id) is not None
                                       for t in c.terminals) > 1 for c in wires):
            continue
        problems = _rc_audit_merged_net(pins, wires, board_id=report_board_id)
        findings.extend(problems)
        if not bridges or len({(p.board_id, p.connector_ref) for p in pins}) < 2:
            continue
        wired_roots.add(root)
        pins = [p for p in pins if not _rc_is_nc(p)]
        if problems or not pins:
            continue
        domain = pins[0].electrical.isolation_domain
        protocol = pins[0].electrical.protocol.strip().upper()
        if protocol not in ("PWR", "GND"):
            continue
        capacity = 0
        unrated = []
        for c in bridges:
            limit = c.rated_current_ma
            if limit is None:
                unrated.append(c.conductor_id)
                continue
            for t in c.terminals:
                if t.parked:
                    continue
                for part_limit, contacts in contact_limits.get(t.end_id, ()):
                    contact = contacts.get(t.cavity_id)
                    if contact and contact.rated_current_ma is not None and part_limit is not None:
                        limit = min(limit, part_limit, contact.rated_current_ma)
            capacity += limit
        if protocol == "GND":
            if any(p.board_id == host_board_id and p.connector_ref == host_connector_ref for p in pins):
                ground_roots[domain].add(root)
                ground_limits[domain] += capacity
                ground_missing[domain].extend(unrated)
            continue
        demand = 0
        source_ma = None
        for pin in pins:
            e = pin.electrical
            role = e.role.strip().lower()
            if role == "sink":
                demand += e.current_ma or 0
            elif role in ("source", "bidir_pwr") and e.current_ma is not None:
                source_ma = (source_ma or 0) + e.current_ma
        required_ma[domain] += demand
        if demand and unrated:
            findings.append(CompatibilityFinding("S1", "WIRE_RATING_UNKNOWN", "复核缺少带载供电线的额定电流",
                                                 board_id=report_board_id, conductor_ids=tuple(unrated)))
        elif capacity < demand:
            findings.append(CompatibilityFinding("S1", "CURRENT_CAPACITY_EXCEEDED",
                                                 f"复核检出供电网络载流不足 {capacity} < {demand} mA", board_id=report_board_id))
        if source_ma is not None and source_ma < demand:
            findings.append(CompatibilityFinding("S1", "POWER_SOURCE_CURRENT_INSUFFICIENT",
                                                 f"复核检出源端能力不足 {source_ma} < {demand} mA", board_id=report_board_id))

    for domain, capacity in ground_limits.items():
        if required_ma[domain] and ground_missing[domain]:
            findings.append(CompatibilityFinding("S1", "WIRE_RATING_UNKNOWN", "复核缺少带载回流线的额定电流",
                                                 board_id=report_board_id, conductor_ids=tuple(ground_missing[domain])))
        elif required_ma[domain] > capacity:
            findings.append(CompatibilityFinding("S1", "RETURN_CAPACITY_EXCEEDED",
                                                 f"复核检出 {domain} 地线载流不足 {capacity} < {required_ma[domain]} mA",
                                                 board_id=report_board_id))

    host_ground = {p.electrical.isolation_domain for p in host_conn.pins if p.electrical.protocol.strip().upper() == "GND"}
    for conn in target_conns_by_end.values():
        live: set[str] = set()
        refs: dict[str, set[Any]] = defaultdict(set)
        for pin in conn.pins:
            root = uf.find(("PIN", pin.board_id, pin.connector_ref, pin.cavity_id))
            dom = pin.electrical.isolation_domain
            proto = pin.electrical.protocol.strip().upper()
            if proto == "GND":
                refs[dom].add(root)
            elif proto != "SHIELD" and not _rc_is_nc(pin) and root in wired_roots:
                live.add(dom)
        for dom in sorted(host_ground & live & refs.keys()):
            if refs[dom].isdisjoint(ground_roots[dom]):
                findings.append(CompatibilityFinding("S1", "MISSING_COMMON_GROUND",
                                                     f"复核检出 {conn.board_id}.{conn.connector_ref} 的 {dom} 缺少共地回路",
                                                     board_id=conn.board_id, connector_ref=conn.connector_ref))

    for (b_id, c_ref, dp_id), items in sorted(diff_pair_wires.items()):
        if len(items) < 2:
            continue
        grps = {g for _, g in items}
        if (has_twisted or any(g is not None for g in grps)) and (None in grps or len(grps) > 1):
            findings.append(CompatibilityFinding("S2", "DIFF_PAIR_TWISTED_MISMATCH",
                                                 f"复核检出差分对 {dp_id} 未同组双绞",
                                                 board_id=b_id, connector_ref=c_ref))

    seen_unwired_pins: set[tuple[str, str, str, str]] = set()
    for t_conn in target_conns_by_end.values():
        for tp in t_conn.pins:
            pnode = ("PIN", tp.board_id, tp.connector_ref, tp.cavity_id)
            if _rc_is_nc(tp) or pnode in seen_unwired_pins or uf.find(pnode) in wired_roots:
                continue
            seen_unwired_pins.add(pnode)
            proto = tp.electrical.protocol.strip().upper()
            if proto in ("GND", "SHIELD"):
                continue
            if proto == "PWR":
                if tp.electrical.role.strip().lower() == "sink" or any(
                    not _rc_audit_merged_net((hp, tp), ()) for hp in host_conn.pins
                ):
                    findings.append(CompatibilityFinding("S2", "UNWIRED_POWER_RAIL",
                                                         f"复核检出电源轨 {tp.net_name} 未连通",
                                                         board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))
                continue
            findings.append(CompatibilityFinding("S2", "UNWIRED_SIGNAL_PIN",
                                                 f"复核检出有效信号脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                                                 board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))

    return merged_count, findings
