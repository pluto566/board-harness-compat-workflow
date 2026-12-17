"""Assembly-wide electrical rules, board-pair hazard assessment, and electrical façade."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2,
    CompatibilityFinding,
    ConnectorSpec,
    HarnessTopologyV2,
    HazardAssessment,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .mechanical import check_cavity_mechanical, check_mechanical_mating
from .net_eval import _pins_compatible_bool, evaluate_net_compatibility, pins_compatible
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
    ends = harness._end_index  # type: ignore[attr-defined]
    for eid, bconn in end_to_conn.items():
        spec = catalog.get(bconn.part_number)
        end = ends.get(eid)
        housing = catalog.get(end.housing_part) if end else None
        h_terms = housing.terminal_parts if housing is not None else ()
        s_terms = spec.terminal_parts if spec is not None else ()
        if h_terms or s_terms:
            for cond in harness.conductors:
                for term in cond.terminals:
                    if term.end_id != eid or term.parked or not term.crimp_part:
                        continue
                    cp = term.crimp_part
                    if (h_terms and cp not in h_terms) or (s_terms and cp not in s_terms):
                        findings.append(CompatibilityFinding(
                            "S3", "CRIMP_PART_MISMATCH", f"{eid}:{term.cavity_id} 端子 {cp} 不在允许清单",
                            board_id=bconn.board_id, connector_ref=bconn.connector_ref,
                            cavity_ids=(term.cavity_id,), conductor_ids=(cond.conductor_id,),
                        ))

    current_limits: dict[str, dict[str, int]] | None = None

    def _get_current_limits() -> dict[str, dict[str, int]]:
        nonlocal current_limits
        if current_limits is None:
            current_limits = {}
            for eid, bconn in end_to_conn.items():
                spec = catalog.get(bconn.part_number)
                end = ends.get(eid)
                housing = catalog.get(end.housing_part) if end else None
                s_lim: dict[str, int] = spec._cavity_current_limits if spec is not None else {}  # type: ignore[attr-defined]
                h_lim: dict[str, int] = housing._cavity_current_limits if housing is not None else {}  # type: ignore[attr-defined]
                if not h_lim:
                    current_limits[eid] = s_lim
                elif not s_lim:
                    current_limits[eid] = h_lim
                else:
                    merged_lim = dict(s_lim)
                    for cid, cap in h_lim.items():
                        prev = merged_lim.get(cid)
                        if prev is None or cap < prev:
                            merged_lim[cid] = cap
                    current_limits[eid] = merged_lim
        return current_limits

    merged = merge_assembly_nets(host_connector, target_connectors, harness, host_end_id)
    harness_has_twisted_pairs = any(c.twisted_pair_group is not None for c in harness.conductors)

    # Each supply net is independent, even when another net has the same voltage.
    # Common returns carry the sum of the loads in their isolation domain.
    returns: dict[str, int] = defaultdict(int)
    unverified_returns: dict[str, list[str]] = defaultdict(list)
    loads: dict[str, int] = defaultdict(int)
    grounded: set[tuple[str, str, str]] = set()
    active: set[tuple[str, str, str]] = set()
    owners = {id(pin): (c.board_id, c.connector_ref) for c in end_to_conn.values() for pin in c.pins}
    wired_roots = merged.wired_roots
    for comp in merged.components:
        net_findings = evaluate_net_compatibility(
            _dedup_identical_board_pins(comp.pins), conductors=comp.conductors, board_id=board_id,
        )
        if net_findings:
            findings.extend(net_findings)
            continue
        if comp.root not in wired_roots:
            continue
        pins = [p for p in comp.pins if not _is_nc(p)]
        if not pins:
            continue
        proto, dom = _norm_protocol(pins[0]), pins[0].electrical.isolation_domain
        endpoints = {(*owners[id(p)], dom) for p in pins}
        if proto not in ("GND", "SHIELD"):
            active.update(endpoints)
        if proto not in ("PWR", "GND"):
            continue
        clims = _get_current_limits()
        carry = sum(_conductor_carry_ma(c, clims) for c in comp.bridging_conductors)
        missing = tuple(c.conductor_id for c in comp.bridging_conductors if c.rated_current_ma is None)
        if proto == "GND":
            if (host_connector.board_id, host_connector.connector_ref, dom) in endpoints:
                grounded.update(endpoints)
                returns[dom] += carry
                unverified_returns[dom].extend(missing)
            continue

        demand = sum(p.electrical.current_ma or 0 for p in pins if _norm_role(p) == "sink")
        loads[dom] += demand
        sources = [p.electrical.current_ma for p in pins if _norm_role(p) in ("source", "bidir_pwr")
                   and p.electrical.current_ma is not None]
        cids = tuple(c.conductor_id for c in comp.bridging_conductors)
        if demand and missing:
            findings.append(CompatibilityFinding(
                "S1", "WIRE_RATING_UNKNOWN", f"电源轨 {dom}/{pins[0].net_name} 缺少导线额定电流 {missing}",
                board_id=board_id, conductor_ids=missing,
            ))
        elif demand > carry:
            findings.append(CompatibilityFinding(
                "S1", "CURRENT_CAPACITY_EXCEEDED",
                f"电源轨 {dom}/{pins[0].net_name} 需求 {demand} mA 超过线束及端子载流上限 {carry} mA",
                board_id=board_id, conductor_ids=cids,
            ))
        if sources and demand > sum(sources):
            findings.append(CompatibilityFinding(
                "S1", "POWER_SOURCE_CURRENT_INSUFFICIENT",
                f"电源轨 {dom}/{pins[0].net_name} 需求 {demand} mA 超过供电能力 {sum(sources)} mA",
                board_id=board_id, conductor_ids=cids,
            ))

    host_domains = {p.electrical.isolation_domain for p in host_connector.pins if _norm_protocol(p) == "GND"}
    for conn in target_connectors.values():
        target_domains = {p.electrical.isolation_domain for p in conn.pins if _norm_protocol(p) == "GND"}
        for dom in sorted(host_domains & target_domains):
            endpoint = (conn.board_id, conn.connector_ref, dom)
            if endpoint in active and endpoint not in grounded:
                findings.append(CompatibilityFinding(
                    "S1", "MISSING_COMMON_GROUND",
                    f"{conn.board_id}.{conn.connector_ref} 隔离域 {dom} 的有效信号或供电缺少共地回路",
                    board_id=conn.board_id, connector_ref=conn.connector_ref,
                ))
    for dom, cap in sorted(returns.items()):
        if loads[dom] and unverified_returns[dom]:
            findings.append(CompatibilityFinding(
                "S1", "WIRE_RATING_UNKNOWN", f"隔离域 {dom} 缺少回流线额定电流 {unverified_returns[dom]}",
                board_id=board_id, conductor_ids=tuple(unverified_returns[dom]),
            ))
        elif loads[dom] > cap:
            findings.append(CompatibilityFinding(
                "S1", "RETURN_CAPACITY_EXCEEDED", f"隔离域 {dom} 回流 {loads[dom]} mA 超过地线容量 {cap} mA",
                board_id=board_id,
            ))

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

    # A target signal or supply input remains required even if no compatible
    # host pin exists. Parking is not permission to drop those functions.
    wired_by_conn = merged.wired_cavs_by_conn
    for t_conn in target_connectors.values():
        wired_cavs = wired_by_conn.get((t_conn.board_id, t_conn.connector_ref), ())
        for tp in t_conn.pins:
            if tp.cavity_id in wired_cavs or _is_nc(tp):
                continue
            proto = _norm_protocol(tp)
            if proto in ("GND", "SHIELD"):
                continue
            if proto == "PWR" and _norm_role(tp) != "sink" and not any(
                _pins_compatible_bool(hp, tp) for hp in host_connector.pins
            ):
                continue
            findings.append(CompatibilityFinding(
                "S2", "UNWIRED_POWER_RAIL" if proto == "PWR" else "UNWIRED_SIGNAL_PIN",
                f"板端 {t_conn.board_id}.{t_conn.connector_ref} 有效脚 {tp.cavity_id} ({tp.net_name}) 未连接",
                board_id=t_conn.board_id, connector_ref=t_conn.connector_ref,
                cavity_ids=(tp.cavity_id,), net_names=(tp.net_name,),
            ))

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
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    target_conn = workspace.get_board(target_board_id).get_connector(target_connector_ref)
    ends = harness._end_index  # type: ignore[attr-defined]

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

    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in harness.conductors:
        for term in cond.terminals:
            if not term.parked:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    end_meta = {
        host_end_id: (host_board_id, host_connector_ref, host_spec),
        target_end_id: (target_board_id, target_connector_ref, target_spec),
    }
    for cond in harness.conductors:
        for term in cond.terminals:
            if term.parked or term.end_id not in end_meta:
                continue
            b_id, c_ref, c_spec = end_meta[term.end_id]
            if c_spec is None:
                continue
            cs = c_spec.cavity_by_id(term.cavity_id)
            if cs is not None:
                mf = check_cavity_mechanical(
                    cond,
                    cs,
                    crimp_counts[(term.end_id, term.cavity_id)],
                    board_id=b_id,
                    connector_ref=c_ref,
                    cavity_id=term.cavity_id,
                )
                if mf:
                    findings.extend(mf)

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
    _pair_cache: dict[tuple[int, str, str, str, str, str, str], HazardAssessment] | None = None,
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
    topo_id = id(harness)
    for host_b, host_c, board_id, conn_ref, end_id in slots:
        ckey = (topo_id, host_b, host_c, board_id, conn_ref, end_id, state)
        haz = _pair_cache.get(ckey) if _pair_cache is not None else None
        if haz is None:
            haz = evaluate_board_pair_hazard(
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
            if _pair_cache is not None:
                _pair_cache[ckey] = haz
        assessments.append(haz)

    from .joint_hazards import _joint_y_branch_hazard_findings, _with_joint_hazard_findings

    joint_slots = slots if targets is not None else [
        slot for slot, target in zip(slots, order.targets) if target.requirement == "required"
    ]
    joint_findings = _joint_y_branch_hazard_findings(workspace, order, harness, joint_slots)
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
