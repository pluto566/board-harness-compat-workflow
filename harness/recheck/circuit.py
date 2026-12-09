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
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        cav_specs_by_end[eid] = spec.cavity_map() if spec is not None else {}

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

    # Audit every merged component containing at least one bridging conductor.
    merged_count = 0
    active_sig_domains: set[str] = set()
    connected_gnd_domains: set[str] = set()
    rail_carry: dict[tuple[str, int], int] = defaultdict(int)
    rail_src: dict[tuple[str, int], int] = defaultdict(int)
    rail_src_known: dict[tuple[str, int], bool] = defaultdict(bool)
    rail_sink: dict[tuple[str, int], int] = defaultdict(int)
    rail_wired: set[tuple[str, int]] = set()
    wired_roots: set[Any] = set()

    comps = uf.components()
    for root, members in comps.items():
        comp_conds = [cond_by_node[m] for m in members if m in cond_by_node]
        if not comp_conds:
            continue
        merged_count += 1
        bridging = [c for c in comp_conds if c.conductor_id in bridging_cond_ids]
        if not bridging:
            continue
        comp_pins = [pin_by_node[m] for m in members if m in pin_by_node]
        # Distinct connector endpoints present in this merged electrical net.
        if len({(p.board_id, p.connector_ref) for p in comp_pins}) >= 2:
            wired_roots.add(root)
            net_findings = _rc_audit_merged_net(comp_pins, bridging, board_id=report_board_id)
            findings.extend(net_findings)
            if not net_findings:
                active_here = [p for p in comp_pins if not _rc_is_nc(p)]
                if active_here:
                    proto0 = active_here[0].electrical.protocol.strip().upper()
                    dom0 = active_here[0].electrical.isolation_domain
                    if proto0 == "GND":
                        connected_gnd_domains.add(dom0)
                    elif proto0 == "PWR":
                        v_nom = next((p.electrical.voltage_nom_mv for p in active_here if p.electrical.voltage_nom_mv is not None), 0)
                        rkey = (dom0, v_nom)
                        rail_wired.add(rkey)
                        active_sig_domains.add(dom0)
                        for cond in bridging:
                            caps = [cond.rated_current_ma]
                            for term in cond.terminals:
                                if not term.parked and term.end_id in cav_specs_by_end:
                                    cs = cav_specs_by_end[term.end_id].get(term.cavity_id)
                                    if cs is not None:
                                        caps.append(cs.rated_current_ma)
                            rail_carry[rkey] += min(caps)
                        for p in active_here:
                            r = p.electrical.role.strip().lower()
                            if r in ("source", "bidir_pwr") and p.electrical.current_ma is not None:
                                rail_src[rkey] += p.electrical.current_ma
                                rail_src_known[rkey] = True
                            elif r == "sink" and p.electrical.current_ma is not None:
                                rail_sink[rkey] += p.electrical.current_ma
                    elif proto0 not in ("SHIELD", "NC"):
                        active_sig_domains.add(dom0)

    # Account for any unconnected target power sink pins not pulled into a wired component.
    seen_unwired_sinks: set[tuple[str, str, str, str]] = set()
    for t_conn in target_conns_by_end.values():
        for tp in t_conn.pins:
            if tp.electrical.protocol.strip().upper() == "PWR" and tp.electrical.role.strip().lower() == "sink":
                if tp.electrical.current_ma is not None:
                    pnode = ("PIN", tp.board_id, tp.connector_ref, tp.cavity_id)
                    if pnode not in seen_unwired_sinks and uf.find(pnode) not in wired_roots:
                        seen_unwired_sinks.add(pnode)
                        rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                        rail_sink[rkey] += tp.electrical.current_ma

    # Assembly-wide current, common-ground, diff-pair, and unwired-signal checks.
    for rkey, sink_ma in sorted(rail_sink.items()):
        if sink_ma <= 0:
            continue
        if rail_carry.get(rkey, 0) < sink_ma:
            findings.append(CompatibilityFinding("S1", "CURRENT_CAPACITY_EXCEEDED",
                                                 f"复核检出电源轨 {rkey} 载流不足: {rail_carry.get(rkey, 0)} < {sink_ma} mA",
                                                 board_id=report_board_id))
        if rail_src_known.get(rkey, False) and rail_src[rkey] < sink_ma:
            findings.append(CompatibilityFinding("S1", "POWER_SOURCE_CURRENT_INSUFFICIENT",
                                                 f"复核检出电源轨 {rkey} 源端能力不足: {rail_src[rkey]} < {sink_ma} mA",
                                                 board_id=report_board_id))

    host_gnd_doms = {p.electrical.isolation_domain for p in host_conn.pins if p.electrical.protocol.strip().upper() == "GND"}
    tgt_gnd_doms = {
        p.electrical.isolation_domain for tc in target_conns_by_end.values()
        for p in tc.pins if p.electrical.protocol.strip().upper() == "GND"
    }
    for dom in sorted(active_sig_domains):
        if dom in host_gnd_doms and dom in tgt_gnd_doms and dom not in connected_gnd_domains:
            findings.append(CompatibilityFinding("S1", "MISSING_COMMON_GROUND",
                                                 f"复核检出隔离域 {dom} 缺少共地回路", board_id=report_board_id))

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
                rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                if rkey not in rail_wired and any(not _rc_audit_merged_net((hp, tp), ()) for hp in host_conn.pins):
                    findings.append(CompatibilityFinding("S2", "UNWIRED_POWER_RAIL",
                                                         f"复核检出电源轨 {tp.net_name} 未连通",
                                                         board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))
                continue
            if any(not _rc_audit_merged_net((hp, tp), ()) for hp in host_conn.pins):
                findings.append(CompatibilityFinding("S2", "UNWIRED_SIGNAL_PIN",
                                                     f"复核检出有效信号脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                                                     board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,)))

    return merged_count, findings
