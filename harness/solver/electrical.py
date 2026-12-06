"""Assembly-wide electrical rules, board-pair hazard assessment, and electrical façade."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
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
    """Check assembly-wide electrical rules across all conductors and mated connectors.

    Covers:
      - Rail-level parallel power current sharing (sink demand vs source/wire/cavity capacity)
      - Missing common ground per active isolation domain
      - Differential-pair twisted-pair consistency
      - Unwired matched signals present on both host and target connectors
    """
    findings: list[CompatibilityFinding] = []
    host_pins = host_connector.pin_map()
    host_spec = catalog.get(host_connector.part_number)
    host_cav_specs = host_spec.cavity_map() if host_spec is not None else {}

    # Track per-rail power capacity and connected isolation domains / diff pairs.
    # Key: (isolation_domain, voltage_bucket)
    rail_carry_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_source_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_source_known: dict[tuple[str, int], bool] = defaultdict(bool)
    rail_sink_ma: dict[tuple[str, int], int] = defaultdict(int)
    rail_conductors: dict[tuple[str, int], list[str]] = defaultdict(list)

    active_signal_domains: set[str] = set()
    connected_gnd_domains: set[str] = set()
    connected_host_cavs: set[str] = set()
    connected_target_cavs: dict[str, set[str]] = defaultdict(set)
    # (board_id, connector_ref, diff_pair_id) -> list of (conductor_id, twisted_pair_group)
    diff_pair_wires: dict[tuple[str, str, str], list[tuple[str, str | None]]] = defaultdict(list)
    harness_has_twisted_pairs = any(c.twisted_pair_group is not None for c in harness.conductors)

    for cond in harness.conductors:
        host_terms = [t for t in cond.terminals if t.end_id == host_end_id and not t.parked]
        tgt_terms = [t for t in cond.terminals if t.end_id in target_connectors and not t.parked]
        if not host_terms or not tgt_terms:
            continue

        h_pins_here = [host_pins[t.cavity_id] for t in host_terms if t.cavity_id in host_pins]
        t_pins_here: list[tuple[str, BoardPinV2, CavitySpec | None]] = []
        for t in tgt_terms:
            t_conn = target_connectors[t.end_id]
            tp = t_conn.pin_by_cavity(t.cavity_id)
            if tp is not None:
                t_spec = catalog.get(t_conn.part_number)
                t_cspec = t_spec.cavity_map().get(t.cavity_id) if t_spec is not None else None
                t_pins_here.append((t.end_id, tp, t_cspec))

        if not h_pins_here or not t_pins_here:
            continue

        for hp in h_pins_here:
            connected_host_cavs.add(hp.cavity_id)
            if hp.electrical.diff_pair_id:
                diff_pair_wires[(hp.board_id, hp.connector_ref, hp.electrical.diff_pair_id)].append(
                    (cond.conductor_id, cond.twisted_pair_group)
                )
        for end_id, tp, _ in t_pins_here:
            connected_target_cavs[end_id].add(tp.cavity_id)
            if tp.electrical.diff_pair_id:
                diff_pair_wires[(tp.board_id, tp.connector_ref, tp.electrical.diff_pair_id)].append(
                    (cond.conductor_id, cond.twisted_pair_group)
                )

        # Classify rail/ground/signal connectivity when compatible.
        hp0 = h_pins_here[0]
        h_proto = _norm_protocol(hp0)
        h_dom = hp0.electrical.isolation_domain

        if h_proto == "GND" and all(_norm_protocol(tp) == "GND" and tp.electrical.isolation_domain == h_dom for _, tp, _ in t_pins_here):
            connected_gnd_domains.add(h_dom)
        elif h_proto == "PWR" and all(_norm_protocol(tp) == "PWR" and tp.electrical.isolation_domain == h_dom for _, tp, _ in t_pins_here):
            v_nom = hp0.electrical.voltage_nom_mv or 0
            rkey = (h_dom, v_nom)
            h_cspec = host_cav_specs.get(hp0.cavity_id)
            cap_limits = [cond.rated_current_ma]
            if h_cspec is not None:
                cap_limits.append(h_cspec.rated_current_ma)
            for _, _, t_cspec in t_pins_here:
                if t_cspec is not None:
                    cap_limits.append(t_cspec.rated_current_ma)
            rail_carry_ma[rkey] += min(cap_limits)
            rail_conductors[rkey].append(cond.conductor_id)
            if _norm_role(hp0) in ("source", "bidir_pwr") and hp0.electrical.current_ma is not None:
                rail_source_ma[rkey] += hp0.electrical.current_ma
                rail_source_known[rkey] = True
            for _, tp, _ in t_pins_here:
                if _norm_role(tp) == "sink" and tp.electrical.current_ma is not None:
                    rail_sink_ma[rkey] += tp.electrical.current_ma
                elif _norm_role(tp) in ("source", "bidir_pwr") and tp.electrical.current_ma is not None:
                    rail_source_ma[rkey] += tp.electrical.current_ma
                    rail_source_known[rkey] = True
            if _norm_role(hp0) == "sink" and hp0.electrical.current_ma is not None:
                rail_sink_ma[rkey] += hp0.electrical.current_ma
        elif h_proto not in ("PWR", "GND", "SHIELD", "NC"):
            active_signal_domains.add(h_dom)

    # Also accumulate total target-board sink current for rails that have ANY sink current declared.
    for end_id, t_conn in target_connectors.items():
        for tp in t_conn.pins:
            if _norm_protocol(tp) == "PWR" and _norm_role(tp) == "sink" and tp.electrical.current_ma is not None:
                if tp.cavity_id not in connected_target_cavs[end_id]:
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
    for (b_id, c_ref, dp_id), items in sorted(diff_pair_wires.items()):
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
    for end_id, t_conn in target_connectors.items():
        wired_cavs = connected_target_cavs[end_id]
        for tp in t_conn.pins:
            if _is_nc(tp) or tp.cavity_id in wired_cavs:
                continue
            t_proto = _norm_protocol(tp)
            if t_proto in ("GND", "SHIELD"):
                continue
            if t_proto == "PWR":
                rkey = (tp.electrical.isolation_domain, tp.electrical.voltage_nom_mv or 0)
                if not rail_conductors.get(rkey) and any(pins_compatible(hp, tp)[0] for hp in host_connector.pins):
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

    # Count crimps per cavity on each end.
    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    end_meta = {
        host_end_id: (host_board_id, host_connector_ref, host_conn, host_cav_specs),
        target_end_id: (target_board_id, target_connector_ref, target_conn, target_cav_specs),
    }

    for cond in harness.conductors:
        pins_in_net: list[BoardPinV2] = []
        cav_specs_here: list[CavitySpec] = []
        for term in cond.terminals:
            if term.parked or term.end_id not in end_meta:
                continue
            b_id, c_ref, b_conn, c_specs = end_meta[term.end_id]
            cs = c_specs.get(term.cavity_id)
            findings.extend(
                check_cavity_mechanical(
                    cond,
                    cs,
                    crimp_counts[(term.end_id, term.cavity_id)],
                    board_id=b_id,
                    connector_ref=c_ref,
                    cavity_id=term.cavity_id,
                )
            )
            pin = b_conn.pin_by_cavity(term.cavity_id)
            if pin is not None:
                pins_in_net.append(pin)
            if cs is not None:
                cav_specs_here.append(cs)
        findings.extend(
            evaluate_net_compatibility(
                pins_in_net,
                conductors=(cond,),
                cavity_specs=cav_specs_here,
                board_id=target_board_id,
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


def evaluate_wiring_hazards(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    *,
    state: str = "before",
    targets: Sequence[tuple[str, str, str]] | None = None,
) -> tuple[HazardAssessment, ...]:
    """Evaluate safety & compatibility hazards across all target slots of an order."""
    assessments: list[HazardAssessment] = []
    if targets is not None:
        for board_id, conn_ref, end_id in targets:
            assessments.append(
                evaluate_board_pair_hazard(
                    workspace,
                    order.host_board_id,
                    board_id,
                    harness,
                    host_connector_ref=order.host_connector_ref,
                    target_connector_ref=conn_ref,
                    host_end_id=order.host_end_id,
                    target_end_id=end_id,
                    state=state,
                )
            )
        return tuple(assessments)

    for target in order.targets:
        host_b = target.host_board_id or order.host_board_id
        host_c = target.host_connector_ref or order.host_connector_ref
        assessments.append(
            evaluate_board_pair_hazard(
                workspace,
                host_b,
                target.board_id,
                harness,
                host_connector_ref=host_c,
                target_connector_ref=target.connector_ref,
                host_end_id=order.host_end_id,
                target_end_id=target.end_id,
                state=state,
            )
        )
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
