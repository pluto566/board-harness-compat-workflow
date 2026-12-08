"""Assembly-wide electrical rules, board-pair hazard assessment, and electrical façade."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2,
    CavitySpec,
    CompatibilityFinding,
    ConnectorSpec,
    HarnessTopologyV2,
    HazardAssessment,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .mechanical import check_cavity_mechanical, check_mechanical_mating
from .net_eval import evaluate_net_compatibility, pins_compatible
from .net_merge import (
    _conductor_carry_ma,
    _dedup_identical_board_pins,
    merge_assembly_nets,
)
from .protocols import (
    _is_nc,
    _norm_protocol,
    _norm_role,
    hazard_class_from_severity,
    max_severity,
)


def evaluate_assembly_rules(
    *,
    host_connector: BoardConnectorV2,
    target_connectors: dict[str, BoardConnectorV2],
    harness: HarnessTopologyV2,
    host_end_id: str,
    catalog: dict[str, ConnectorSpec],
    board_id: str | None = None,
) -> tuple[CompatibilityFinding, ...]:
    """Check merged-net and assembly-wide electrical rules across all conductors and mated connectors.

    Covers:
      - Board-internal non-NC same-name net merging & merged-component S0..S2 compatibility
      - Rail-level parallel power current sharing (sink demand vs source/wire/cavity capacity)
      - Missing common ground per active isolation domain
      - Differential-pair twisted-pair consistency
      - Unwired matched signals & power rails (aware of board-internal same-net pins)
    """
    findings: list[CompatibilityFinding] = []
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_connector, **target_connectors}
    cav_specs_by_end: dict[str, dict[str, CavitySpec]] = {}
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        cav_specs_by_end[eid] = spec.cavity_map() if spec is not None else {}

    merged = merge_assembly_nets(host_connector, target_connectors, harness, host_end_id)
    harness_has_twisted_pairs = any(c.twisted_pair_group is not None for c in harness.conductors)

    # Key: (isolation_domain, voltage_bucket)
    rail_carry_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_source_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_source_known: dict[tuple[str, int], bool] = defaultdict(bool)
    rail_sink_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_conductors: dict[tuple[str, int], list[str]] = defaultdict(list)
    rail_wired: set[tuple[str, int]] = set()
    active_signal_domains: set[str] = set()
    connected_gnd_domains: set[str] = set()

    for comp in merged.components:
        net_findings = evaluate_net_compatibility(
            _dedup_identical_board_pins(comp.pins),
            conductors=comp.bridging_conductors,
            board_id=board_id,
        )
        findings.extend(net_findings)
        if net_findings:
            continue

        active_here = [p for p in comp.pins if not _is_nc(p)]
        if not active_here:
            continue
        proto0 = _norm_protocol(active_here[0])
        dom0 = active_here[0].electrical.isolation_domain
        if proto0 == "GND":
            connected_gnd_domains.add(dom0)
        elif proto0 == "PWR":
            v_nom = next((p.electrical.voltage_nom_mv for p in active_here if p.electrical.voltage_nom_mv is not None), 0)
            rkey = (dom0, v_nom)
            rail_wired.add(rkey)
            for cond in comp.bridging_conductors:
                rail_carry_ma[rkey] += _conductor_carry_ma(cond, cav_specs_by_end)
                rail_conductors[rkey].append(cond.conductor_id)
            for pin in active_here:
                role = _norm_role(pin)
                if role in ("source", "bidir_pwr") and pin.electrical.current_ma is not None:
                    rail_source_ma[rkey] += pin.electrical.current_ma
                    rail_source_known[rkey] = True
                elif role == "sink" and pin.electrical.current_ma is not None:
                    rail_sink_ma[rkey] += pin.electrical.current_ma
        elif proto0 not in ("SHIELD", "NC"):
            active_signal_domains.add(dom0)

    # Accumulate unwired target power sink pins not pulled into any wired component.
    seen_unwired_sinks: set[tuple[str, str, str, str]] = set()
    for t_conn in target_connectors.values():
        for tp in t_conn.pins:
            if _norm_protocol(tp) == "PWR" and _norm_role(tp) == "sink" and tp.electrical.current_ma is not None:
                pnode = ("PIN", tp.board_id, tp.connector_ref, tp.cavity_id)
                if pnode not in seen_unwired_sinks and merged.uf.find(pnode) not in merged.wired_roots:
                    seen_unwired_sinks.add(pnode)
                    rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                    rail_sink_ma[rkey] += tp.electrical.current_ma

    # 1. Parallel power current sharing checks.
    for rkey, sink_ma in sorted(rail_sink_ma.items()):
        if sink_ma <= 0:
            continue
        dom, v_nom = rkey
        carry = rail_carry_ma.get(rkey, 0)
        if carry < sink_ma:
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="CURRENT_CAPACITY_EXCEEDED",
                    message=f"电源轨 {dom}/{v_nom}mV 总需求电流 {sink_ma} mA 超过并联线束/端子载流上限 {carry} mA",
                    board_id=board_id,
                    conductor_ids=tuple(rail_conductors.get(rkey, ())),
                )
            )
        if rail_source_known.get(rkey, False) and rail_source_ma[rkey] < sink_ma:
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="POWER_SOURCE_CURRENT_INSUFFICIENT",
                    message=f"电源轨 {dom}/{v_nom}mV 总需求电流 {sink_ma} mA 超过供电端输出能力 {rail_source_ma[rkey]} mA",
                    board_id=board_id,
                    conductor_ids=tuple(rail_conductors.get(rkey, ())),
                )
            )

    # 2. Missing common ground per active isolation domain (when both sides expose GND in that domain).
    host_gnd_domains = {p.electrical.isolation_domain for p in host_connector.pins if _norm_protocol(p) == "GND"}
    target_gnd_domains = {
        p.electrical.isolation_domain
        for t_conn in target_connectors.values()
        for p in t_conn.pins
        if _norm_protocol(p) == "GND"
    }
    for dom in sorted(active_signal_domains):
        if dom in host_gnd_domains and dom in target_gnd_domains and dom not in connected_gnd_domains:
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="MISSING_COMMON_GROUND",
                    message=f"隔离域 {dom} 存在有效信号连接但缺少共地回路(GND)",
                    board_id=board_id,
                )
            )

    # 3. Differential pair twisted-pair consistency.
    for (b_id, c_ref, dp_id), items in sorted(merged.diff_pair_wires.items()):
        if len(items) < 2:
            continue
        groups = {grp for _, grp in items}
        has_any_group = any(grp is not None for grp in groups)
        if (harness_has_twisted_pairs or has_any_group) and (None in groups or len(groups) > 1):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="DIFF_PAIR_TWISTED_MISMATCH",
                    message=f"差分对 {b_id}.{c_ref}/{dp_id} 未分配至同一双绞线组: {items}",
                    board_id=b_id,
                    connector_ref=c_ref,
                    conductor_ids=tuple(cid for cid, _ in items),
                )
            )

    # 4. Unwired matched signal pins & completely unwired power rails present on both ends.
    seen_unwired_pins: set[tuple[str, str, str, str]] = set()
    for t_conn in target_connectors.values():
        for tp in t_conn.pins:
            pnode = ("PIN", tp.board_id, tp.connector_ref, tp.cavity_id)
            if _is_nc(tp) or pnode in seen_unwired_pins or merged.uf.find(pnode) in merged.wired_roots:
                continue
            seen_unwired_pins.add(pnode)
            t_proto = _norm_protocol(tp)
            if t_proto in ("GND", "SHIELD"):
                continue
            if t_proto == "PWR":
                rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                if rkey not in rail_wired and any(pins_compatible(hp, tp)[0] for hp in host_connector.pins):
                    findings.append(
                        CompatibilityFinding(
                            severity="S2",
                            code="UNWIRED_POWER_RAIL",
                            message=f"板端 {t_conn.board_id}.{t_conn.connector_ref} 电源轨 {tp.net_name} 未连通任何供电导线",
                            board_id=t_conn.board_id,
                            connector_ref=t_conn.connector_ref,
                            cavity_ids=(tp.cavity_id,),
                            net_names=(tp.net_name,),
                        )
                    )
                continue
            if any(pins_compatible(hp, tp)[0] for hp in host_connector.pins):
                findings.append(
                    CompatibilityFinding(
                        severity="S2",
                        code="UNWIRED_SIGNAL_PIN",
                        message=f"板端 {t_conn.board_id}.{t_conn.connector_ref} 有效信号脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                        board_id=t_conn.board_id,
                        connector_ref=t_conn.connector_ref,
                        cavity_ids=(tp.cavity_id,),
                        net_names=(tp.net_name,),
                    )
                )

    return tuple(findings)


def evaluate_board_pair_hazard(
    workspace: WorkspaceEvidenceV2,
    host_board_id: str,
    target_board_id: str,
    harness: HarnessTopologyV2,
    *,
    host_connector_ref: str = "J1",
    target_connector_ref: str = "J1",
    host_end_id: str = "A",
    target_end_id: str = "B",
    state: str = "before",
) -> HazardAssessment:
    """Assess mating compatibility and safety hazards (S0..S3) for one (host, target, harness) pair."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    target_conn = workspace.get_board(target_board_id).get_connector(target_connector_ref)
    ends = harness.end_map()

    findings: list[CompatibilityFinding] = []
    if host_end_id not in ends:
        findings.append(
            CompatibilityFinding(
                severity="S3",
                code="MISSING_HARNESS_END",
                message=f"线束 {harness.harness_id} 缺少主机端 {host_end_id}",
                board_id=host_board_id,
                connector_ref=host_connector_ref,
            )
        )
    if target_end_id not in ends:
        findings.append(
            CompatibilityFinding(
                severity="S3",
                code="MISSING_HARNESS_END",
                message=f"线束 {harness.harness_id} 缺少目标端 {target_end_id}",
                board_id=target_board_id,
                connector_ref=target_connector_ref,
            )
        )
    if findings:
        sev = max_severity(findings)
        return HazardAssessment(
            board_id=target_board_id,
            connector_ref=target_connector_ref,
            harness_id=harness.harness_id,
            state=state,
            compatible=False,
            max_severity=sev,
            hazard_class=hazard_class_from_severity(sev),
            findings=tuple(findings),
        )

    findings.extend(check_mechanical_mating(ends[host_end_id], host_conn, catalog))
    findings.extend(check_mechanical_mating(ends[target_end_id], target_conn, catalog))

    host_spec = catalog.get(host_conn.part_number)
    target_spec = catalog.get(target_conn.part_number)
    host_cav_specs = host_spec.cavity_map() if host_spec is not None else {}
    target_cav_specs = target_spec.cavity_map() if target_spec is not None else {}

    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    end_meta = {
        host_end_id: (host_board_id, host_connector_ref, host_cav_specs),
        target_end_id: (target_board_id, target_connector_ref, target_cav_specs),
    }
    for cond in harness.conductors:
        for term in cond.terminals:
            if term.parked or term.end_id not in end_meta:
                continue
            b_id, c_ref, c_specs = end_meta[term.end_id]
            findings.extend(
                check_cavity_mechanical(
                    cond,
                    c_specs.get(term.cavity_id),
                    crimp_counts[(term.end_id, term.cavity_id)],
                    board_id=b_id,
                    connector_ref=c_ref,
                    cavity_id=term.cavity_id,
                )
            )

    findings.extend(
        evaluate_assembly_rules(
            host_connector=host_conn,
            target_connectors={target_end_id: target_conn},
            harness=harness,
            host_end_id=host_end_id,
            catalog=catalog,
            board_id=target_board_id,
        )
    )

    sev = max_severity(findings)
    return HazardAssessment(
        board_id=target_board_id,
        connector_ref=target_connector_ref,
        harness_id=harness.harness_id,
        state=state,
        compatible=(len(findings) == 0),
        max_severity=sev,
        hazard_class=hazard_class_from_severity(sev),
        findings=tuple(findings),
    )


def _joint_y_branch_hazard_findings(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    slots: Sequence[tuple[str, str, str, str, str]],
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate all multi-end Y branches as ONE simultaneous assembly, not branch-by-branch."""
    by_end: dict[str, tuple[str, str]] = {}
    for _host_b, _host_c, board_id, conn_ref, end_id in slots:
        by_end.setdefault(end_id, (board_id, conn_ref))
    if len(by_end) <= 1:
        return ()
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(slots[0][0]).get_connector(slots[0][1])
    conns = {eid: workspace.get_board(b).get_connector(c) for eid, (b, c) in by_end.items()}
    return evaluate_assembly_rules(
        host_connector=host_conn,
        target_connectors=conns,
        harness=harness,
        host_end_id=order.host_end_id,
        catalog=catalog,
        board_id="+".join(f"{eid}:{b}.{c}" for eid, (b, c) in sorted(by_end.items())),
    )


def _with_joint_hazard_findings(
    assessment: HazardAssessment,
    joint_findings: Sequence[CompatibilityFinding],
) -> HazardAssessment:
    """Merge assembly-wide Y-branch findings into one per-target hazard assessment."""
    extra = tuple(f for f in joint_findings if f not in assessment.findings)
    if not extra:
        return assessment
    findings = assessment.findings + extra
    sev = max_severity(findings)
    return replace(
        assessment,
        compatible=False,
        max_severity=sev,
        hazard_class=hazard_class_from_severity(sev),
        findings=findings,
    )


def evaluate_wiring_hazards(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    *,
    state: str = "before",
    targets: Sequence[tuple[str, str, str]] | None = None,
) -> tuple[HazardAssessment, ...]:
    """Evaluate safety & compatibility hazards across all target slots of an order."""
    slots: list[tuple[str, str, str, str, str]] = []
    if targets is not None:
        for board_id, conn_ref, end_id in targets:
            slots.append((order.host_board_id, order.host_connector_ref, board_id, conn_ref, end_id))
    else:
        for target in order.targets:
            slots.append(
                (
                    target.host_board_id or order.host_board_id,
                    target.host_connector_ref or order.host_connector_ref,
                    target.board_id,
                    target.connector_ref,
                    target.end_id,
                )
            )

    assessments: list[HazardAssessment] = []
    for host_b, host_c, board_id, conn_ref, end_id in slots:
        assessments.append(
            evaluate_board_pair_hazard(
                workspace,
                host_b,
                board_id,
                harness,
                host_connector_ref=host_c,
                target_connector_ref=conn_ref,
                host_end_id=order.host_end_id,
                target_end_id=end_id,
                state=state,
            )
        )

    joint_findings = _joint_y_branch_hazard_findings(workspace, order, harness, slots)
    if joint_findings:
        assessments = [_with_joint_hazard_findings(a, joint_findings) for a in assessments]
    return tuple(assessments)


__all__ = [
    "_is_nc",
    "_norm_protocol",
    "_norm_role",
    "check_cavity_mechanical",
    "check_mechanical_mating",
    "evaluate_assembly_rules",
    "evaluate_board_pair_hazard",
    "evaluate_net_compatibility",
    "evaluate_wiring_hazards",
    "hazard_class_from_severity",
    "max_severity",
    "pins_compatible",
]
