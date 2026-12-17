"""Independent Union-Find physical circuit netlist merger and assembly simulator."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    HarnessTopologyV2,
    WorkspaceEvidenceV2,
)
from .rules import _rc_audit_merged_net, _rc_check_mechanical, _rc_is_nc, _rc_pair_compat_bool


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
    _sim_cache: dict[Any, tuple[int, list[CompatibilityFinding]]] | None = None,
) -> tuple[int, list[CompatibilityFinding]]:
    """Build G = G_host U G_harness U G_targets via Union-Find and audit all S0..S3 rules."""
    cache_key: Any = None
    if _sim_cache is not None:
        if len(target_conns_by_end) == 1:
            eid0, tc0 = next(iter(target_conns_by_end.items()))
            tkey: Any = (eid0, tc0.board_id, tc0.connector_ref)
        else:
            tkey = tuple((eid, tc.board_id, tc.connector_ref) for eid, tc in sorted(target_conns_by_end.items()))
        cache_key = (id(harness), host_board_id, host_connector_ref, host_end_id, tkey, report_board_id)
        cached = _sim_cache.get(cache_key)
        if cached is not None:
            return cached[0], list(cached[1])

    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    ends = harness._end_index  # type: ignore[attr-defined]
    findings: list[CompatibilityFinding] = []

    if host_end_id not in ends:
        findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少主机端 {host_end_id}", board_id=host_board_id))
        if _sim_cache is not None:
            _sim_cache[cache_key] = (0, list(findings))
        return 0, findings
    findings.extend(_rc_check_mechanical(ends[host_end_id], host_conn, catalog))
    for end_id, t_conn in target_conns_by_end.items():
        if end_id not in ends:
            findings.append(CompatibilityFinding("S3", "MISSING_HARNESS_END", f"缺少目标端 {end_id}", board_id=t_conn.board_id))
            if _sim_cache is not None:
                _sim_cache[cache_key] = (0, list(findings))
            return 0, findings
        findings.extend(_rc_check_mechanical(ends[end_id], t_conn, catalog))

    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_conn, **target_conns_by_end}
    spec_by_end: dict[str, ConnectorSpec | None] = {}
    housing_by_end: dict[str, ConnectorSpec | None] = {}
    contact_specs_by_end: dict[str, list[ConnectorSpec]] = {}
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        hspec = catalog.get(ends[eid].housing_part)
        spec_by_end[eid] = spec
        housing_by_end[eid] = hspec
        parts: list[ConnectorSpec] = []
        if spec is not None:
            parts.append(spec)
        if hspec is not None:
            parts.append(hspec)
        contact_specs_by_end[eid] = parts

    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked and term.end_id in end_to_conn:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    # Dense integer-indexed flat-list Union-Find (independent of solver).
    parent: list[int] = []
    pins_list: list[BoardPinV2] = []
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

    for bconn in (host_conn, *target_conns_by_end.values()):
        ckey = (bconn.board_id, bconn.connector_ref)
        if ckey in pin_id_by_conn:
            continue
        pmap: dict[str, int] = {}
        pin_id_by_conn[ckey] = pmap
        for pin in bconn.pins:
            idx = len(parent)
            parent.append(idx)
            pins_list.append(pin)
            pmap[pin.cavity_id] = idx
            if not _rc_is_nc(pin):
                nkey = (pin.board_id, pin.net_name)
                rep = net_rep.get(nkey)
                if rep is not None:
                    ra, rb = _find(rep), _find(idx)
                    if ra != rb:
                        parent[rb] = ra
                else:
                    net_rep[nkey] = idx

    num_pins = len(pins_list)
    end_pin_maps = {eid: pin_id_by_conn[(bc.board_id, bc.connector_ref)] for eid, bc in end_to_conn.items()}
    conds_list: list[ConductorV2] = []
    is_bridging: list[bool] = []
    is_local_link: list[bool] = []
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)
    has_twisted = any(c.twisted_pair_group is not None for c in harness.conductors)

    for cond in harness.conductors:
        c_idx = len(parent)
        parent.append(c_idx)
        conds_list.append(cond)
        mated_count = 0
        first_eid: str | None = None
        multi_end = False
        mated_pins: list[BoardPinV2] = []
        awg = cond.awg
        for term in cond.terminals:
            if term.parked or term.end_id not in end_to_conn:
                continue
            eid = term.end_id
            bconn = end_to_conn[eid]
            if term.crimp_part:
                cp = term.crimp_part
                spec_p, hspec_p = spec_by_end[eid], housing_by_end[eid]
                if spec_p and spec_p.terminal_parts and cp not in spec_p.terminal_parts:
                    findings.append(CompatibilityFinding(
                        "S3", "CRIMP_PART_MISMATCH", f"复核检出 {cp} 与 {bconn.part_number} 端子清单不符",
                        board_id=bconn.board_id, conductor_ids=(cond.conductor_id,),
                    ))
                elif hspec_p and hspec_p.terminal_parts and cp not in hspec_p.terminal_parts:
                    findings.append(CompatibilityFinding(
                        "S3", "CRIMP_PART_MISMATCH", f"复核检出 {cp} 与 {ends[eid].housing_part} 端子清单不符",
                        board_id=bconn.board_id, conductor_ids=(cond.conductor_id,),
                    ))
            spec_e = spec_by_end[eid]
            if spec_e is not None and spec_e.cavities:
                cspec = spec_e.cavity_by_id(term.cavity_id)
                if cspec is not None:
                    if crimp_counts[(eid, term.cavity_id)] > cspec.max_crimps:
                        findings.append(CompatibilityFinding(
                            "S3", "MAX_CRIMPS_EXCEEDED", f"复核检出孔位 {term.cavity_id} 超最大压接数",
                            board_id=bconn.board_id, cavity_ids=(term.cavity_id,), conductor_ids=(cond.conductor_id,),
                        ))
                    if cspec.min_awg <= cspec.max_awg and not (cspec.min_awg <= awg <= cspec.max_awg):
                        findings.append(CompatibilityFinding(
                            "S3", "AWG_OUT_OF_RANGE", f"复核检出导线 {cond.conductor_id} AWG{awg} 超范围",
                            board_id=bconn.board_id, cavity_ids=(term.cavity_id,), conductor_ids=(cond.conductor_id,),
                        ))
                else:
                    findings.append(CompatibilityFinding(
                        "S3", "UNKNOWN_CAVITY", f"复核检出未知物理孔号 {term.cavity_id}",
                        board_id=bconn.board_id, cavity_ids=(term.cavity_id,), conductor_ids=(cond.conductor_id,),
                    ))
            p_idx = end_pin_maps[eid].get(term.cavity_id)
            if p_idx is not None:
                ra, rb = _find(c_idx), _find(p_idx)
                if ra != rb:
                    parent[rb] = ra
                mated_count += 1
                if first_eid is None:
                    first_eid = eid
                elif eid != first_eid:
                    multi_end = True
                mated_pins.append(pins_list[p_idx])
        is_local_link.append(mated_count > 1)
        is_bridging.append(multi_end)
        if multi_end:
            for pin in mated_pins:
                dp_id = pin.electrical.diff_pair_id
                if dp_id:
                    diff_pair_wires[(pin.board_id, pin.connector_ref, dp_id)].append(
                        (cond.conductor_id, cond.twisted_pair_group)
                    )

    comp_wires: dict[int, list[ConductorV2]] = {}
    comp_bridges: dict[int, list[ConductorV2]] = {}
    comp_linked: set[int] = set()
    for ci, cond in enumerate(conds_list):
        root = _find(num_pins + ci)
        lst = comp_wires.get(root)
        if lst is None:
            comp_wires[root] = [cond]
        else:
            lst.append(cond)
        if is_bridging[ci]:
            bl = comp_bridges.get(root)
            if bl is None:
                comp_bridges[root] = [cond]
            else:
                bl.append(cond)
            comp_linked.add(root)
        elif is_local_link[ci]:
            comp_linked.add(root)

    comp_pins: dict[int, list[BoardPinV2]] = {}
    pin_roots: list[int] = [0] * num_pins
    for pi, pin in enumerate(pins_list):
        root = _find(pi)
        pin_roots[pi] = root
        if root in comp_linked:
            pl = comp_pins.get(root)
            if pl is None:
                comp_pins[root] = [pin]
            else:
                pl.append(pin)

    merged_count = len(comp_wires)
    wired_roots: set[int] = set()
    ground_roots: dict[str, set[int]] = defaultdict(set)
    ground_limits: dict[str, int] = defaultdict(int)
    ground_missing: dict[str, list[str]] = defaultdict(list)
    required_ma: dict[str, int] = defaultdict(int)

    for root, wires in comp_wires.items():
        if root not in comp_linked:
            continue
        pins = comp_pins.get(root, ())
        bridges = comp_bridges.get(root, ())
        problems = _rc_audit_merged_net(pins, wires, board_id=report_board_id)
        if problems:
            findings.extend(problems)
        if not bridges or len(pins) < 2:
            continue
        p0 = pins[0]
        b0, r0 = p0.board_id, p0.connector_ref
        if not any(p.board_id != b0 or p.connector_ref != r0 for p in pins[1:]):
            continue
        wired_roots.add(root)
        if problems:
            continue
        act_pins = [p for p in pins if not _rc_is_nc(p)]
        if not act_pins:
            continue
        domain = act_pins[0].electrical.isolation_domain
        protocol: str = act_pins[0].electrical._proto_u  # type: ignore[attr-defined]
        if protocol not in ("PWR", "GND"):
            continue
        capacity = 0
        unrated: list[str] = []
        for c in bridges:
            limit = c.rated_current_ma
            if limit is None:
                unrated.append(c.conductor_id)
                continue
            for t in c.terminals:
                if t.parked:
                    continue
                for part in contact_specs_by_end.get(t.end_id, ()):
                    part_limit = part.rated_current_ma
                    if part_limit is not None:
                        contact = part.cavity_by_id(t.cavity_id)
                        if contact is not None and contact.rated_current_ma is not None:
                            if part_limit < limit:
                                limit = part_limit
                            if contact.rated_current_ma < limit:
                                limit = contact.rated_current_ma
            capacity += limit
        if protocol == "GND":
            if any(p.board_id == host_board_id and p.connector_ref == host_connector_ref for p in act_pins):
                ground_roots[domain].add(root)
                ground_limits[domain] += capacity
                ground_missing[domain].extend(unrated)
            continue
        demand = 0
        source_ma: int | None = None
        for pin in act_pins:
            e = pin.electrical
            role: str = e._role_l  # type: ignore[attr-defined]
            if role == "sink":
                demand += e.current_ma or 0
            elif role in ("source", "bidir_pwr") and e.current_ma is not None:
                source_ma = (source_ma or 0) + e.current_ma
        required_ma[domain] += demand
        if demand and unrated:
            findings.append(CompatibilityFinding(
                "S1", "WIRE_RATING_UNKNOWN", "复核缺少带载供电线的额定电流",
                board_id=report_board_id, conductor_ids=tuple(unrated),
            ))
        elif capacity < demand:
            findings.append(CompatibilityFinding(
                "S1", "CURRENT_CAPACITY_EXCEEDED", f"复核检出供电网络载流不足 {capacity} < {demand} mA",
                board_id=report_board_id,
            ))
        if source_ma is not None and source_ma < demand:
            findings.append(CompatibilityFinding(
                "S1", "POWER_SOURCE_CURRENT_INSUFFICIENT", f"复核检出源端能力不足 {source_ma} < {demand} mA",
                board_id=report_board_id,
            ))

    for domain, capacity in ground_limits.items():
        if required_ma[domain] and ground_missing[domain]:
            findings.append(CompatibilityFinding(
                "S1", "WIRE_RATING_UNKNOWN", "复核缺少带载回流线的额定电流",
                board_id=report_board_id, conductor_ids=tuple(ground_missing[domain]),
            ))
        elif required_ma[domain] > capacity:
            findings.append(CompatibilityFinding(
                "S1", "RETURN_CAPACITY_EXCEEDED",
                f"复核检出 {domain} 地线载流不足 {capacity} < {required_ma[domain]} mA",
                board_id=report_board_id,
            ))

    host_ground = {p.electrical.isolation_domain for p in host_conn.pins if p.electrical._proto_u == "GND"}  # type: ignore[attr-defined]
    for conn in target_conns_by_end.values():
        pmap = pin_id_by_conn[(conn.board_id, conn.connector_ref)]
        live: set[str] = set()
        refs: dict[str, set[int]] = defaultdict(set)
        for pin in conn.pins:
            root = pin_roots[pmap[pin.cavity_id]]
            dom = pin.electrical.isolation_domain
            proto: str = pin.electrical._proto_u  # type: ignore[attr-defined]
            if proto == "GND":
                refs[dom].add(root)
            elif proto != "SHIELD" and not _rc_is_nc(pin) and root in wired_roots:
                live.add(dom)
        for dom in sorted(host_ground & live & refs.keys()):
            if refs[dom].isdisjoint(ground_roots[dom]):
                findings.append(CompatibilityFinding(
                    "S1", "MISSING_COMMON_GROUND",
                    f"复核检出 {conn.board_id}.{conn.connector_ref} 的 {dom} 缺少共地回路",
                    board_id=conn.board_id, connector_ref=conn.connector_ref,
                ))

    for (b_id, c_ref, dp_id), items in sorted(diff_pair_wires.items()):
        if len(items) < 2:
            continue
        grps = {g for _, g in items}
        if (has_twisted or any(g is not None for g in grps)) and (None in grps or len(grps) > 1):
            findings.append(CompatibilityFinding(
                "S2", "DIFF_PAIR_TWISTED_MISMATCH", f"复核检出差分对 {dp_id} 未同组双绞",
                board_id=b_id, connector_ref=c_ref,
            ))

    seen_unwired_ids: set[int] = set()
    for t_conn in target_conns_by_end.values():
        pmap = pin_id_by_conn[(t_conn.board_id, t_conn.connector_ref)]
        for tp in t_conn.pins:
            p_idx = pmap[tp.cavity_id]
            if pin_roots[p_idx] in wired_roots or p_idx in seen_unwired_ids or _rc_is_nc(tp):
                continue
            seen_unwired_ids.add(p_idx)
            proto = tp.electrical._proto_u  # type: ignore[attr-defined]
            if proto in ("GND", "SHIELD"):
                continue
            if proto == "PWR":
                if tp.electrical._role_l == "sink" or any(_rc_pair_compat_bool(hp, tp) for hp in host_conn.pins):  # type: ignore[attr-defined]
                    findings.append(CompatibilityFinding(
                        "S2", "UNWIRED_POWER_RAIL", f"复核检出电源轨 {tp.net_name} 未连通",
                        board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,),
                    ))
                continue
            findings.append(CompatibilityFinding(
                "S2", "UNWIRED_SIGNAL_PIN", f"复核检出有效信号脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                board_id=t_conn.board_id, cavity_ids=(tp.cavity_id,),
            ))

    if _sim_cache is not None:
        _sim_cache[cache_key] = (merged_count, list(findings))
    return merged_count, findings
