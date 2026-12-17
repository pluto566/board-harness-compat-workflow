"""Connector mating and per-cavity mechanical compatibility checks (S3)."""

from __future__ import annotations

from ..contracts import (
    BoardConnectorV2,
    CavitySpec,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    HarnessEndV2,
)


def check_mechanical_mating(
    harness_end: HarnessEndV2,
    board_connector: BoardConnectorV2,
    catalog: dict[str, ConnectorSpec],
) -> tuple[CompatibilityFinding, ...]:
    """Verify housing-to-header mechanical compatibility, circuit count and keying."""
    findings: list[CompatibilityFinding] = []
    housing_spec = catalog.get(harness_end.housing_part)
    header_spec = catalog.get(board_connector.part_number)
    if header_spec is None:
        findings.append(CompatibilityFinding(
            "S3", "UNKNOWN_HEADER", f"无法核实板端连接器 {board_connector.part_number} 的配对规格",
            board_id=board_connector.board_id, connector_ref=board_connector.connector_ref,
        ))
    if housing_spec is None:
        findings.append(CompatibilityFinding(
            "S3", "UNKNOWN_HOUSING", f"无法核实胶壳 {harness_end.housing_part} 的配对规格",
            board_id=board_connector.board_id, connector_ref=board_connector.connector_ref,
        ))
    if housing_spec and harness_end.circuits and harness_end.circuits != housing_spec.circuits:
        findings.append(CompatibilityFinding(
            "S3", "CIRCUIT_COUNT_MISMATCH",
            f"线束端 {harness_end.end_id} 声明 {harness_end.circuits} 孔，与胶壳 {housing_spec.circuits} 孔不符",
            board_id=board_connector.board_id, connector_ref=board_connector.connector_ref,
        ))
    for part in (housing_spec, header_spec):
        if part is None:
            continue
        unrated = part._unrated_cavities  # type: ignore[attr-defined]
        rated_v = part.rated_voltage_mv
        if rated_v is None or part.rated_current_ma is None or unrated:
            findings.append(CompatibilityFinding(
                "S3", "CONNECTOR_RATING_UNKNOWN", f"请补齐 {part.part_number} 的额定电压、额定电流及电气孔位载流资料",
                board_id=board_connector.board_id, connector_ref=board_connector.connector_ref,
                cavity_ids=unrated,
            ))
        if rated_v is None:
            continue
        for pin in board_connector.pins:
            e = pin.electrical
            v1 = abs(e.voltage_min_mv) if e.voltage_min_mv else 0
            v2 = abs(e.voltage_nom_mv) if e.voltage_nom_mv else 0
            v3 = abs(e.voltage_max_mv) if e.voltage_max_mv else 0
            peak = v1 if v1 >= v2 else v2
            if v3 > peak:
                peak = v3
            if peak > rated_v:
                findings.append(CompatibilityFinding(
                    "S1", "CONNECTOR_VOLTAGE_EXCEEDED",
                    f"{pin.net_name} 电压幅值 {peak} mV 超过 {part.part_number} 额定值 {rated_v} mV",
                    board_id=board_connector.board_id, connector_ref=board_connector.connector_ref,
                    cavity_ids=(pin.cavity_id,), net_names=(pin.net_name,),
                ))

    if housing_spec is not None and header_spec is not None:
        mated = (
            housing_spec.part_number in header_spec.mating_parts
            or header_spec.part_number in housing_spec.mating_parts
            or (
                housing_spec.series == header_spec.series
                and housing_spec.circuits == header_spec.circuits
                and housing_spec.gender != header_spec.gender
            )
        )
        if not mated:
            findings.append(
                CompatibilityFinding(
                    severity="S3",
                    code="CONNECTOR_SERIES_MISMATCH",
                    message=(
                        f"线束胶壳 {housing_spec.part_number} ({housing_spec.series}/{housing_spec.circuits}P) "
                        f"与板端连接器 {header_spec.part_number} ({header_spec.series}/{header_spec.circuits}P) 不配对"
                    ),
                    board_id=board_connector.board_id,
                    connector_ref=board_connector.connector_ref,
                )
            )
        if housing_spec.circuits != header_spec.circuits:
            findings.append(
                CompatibilityFinding(
                    severity="S3",
                    code="CIRCUIT_COUNT_MISMATCH",
                    message=(
                        f"线束端 {harness_end.end_id} 孔数 {housing_spec.circuits} "
                        f"与板端 {board_connector.board_id}.{board_connector.connector_ref} 孔数 {header_spec.circuits} 不符"
                    ),
                    board_id=board_connector.board_id,
                    connector_ref=board_connector.connector_ref,
                )
            )
        h_key = harness_end.keying_code or housing_spec.keying.keying_code
        b_key = header_spec.keying.keying_code
        if h_key and b_key and h_key != b_key:
            findings.append(
                CompatibilityFinding(
                    severity="S3",
                    code="KEYING_MISMATCH",
                    message=f"防呆键位不匹配: 线束 {h_key} vs 板端 {b_key}",
                    board_id=board_connector.board_id,
                    connector_ref=board_connector.connector_ref,
                )
            )
    else:
        if harness_end.circuits > 0 and board_connector.pins:
            expected_circuits = header_spec.circuits if header_spec is not None else len(board_connector.pins)
            if harness_end.circuits != expected_circuits:
                findings.append(
                    CompatibilityFinding(
                        severity="S3",
                        code="CIRCUIT_COUNT_MISMATCH",
                        message=(
                            f"线束端 {harness_end.end_id} 声明 {harness_end.circuits} 孔，"
                            f"板端 {board_connector.board_id}.{board_connector.connector_ref} 为 {expected_circuits} 孔"
                        ),
                        board_id=board_connector.board_id,
                        connector_ref=board_connector.connector_ref,
                    )
                )
        if header_spec is not None and harness_end.keying_code:
            if header_spec.keying.keying_code and harness_end.keying_code != header_spec.keying.keying_code:
                findings.append(
                    CompatibilityFinding(
                        severity="S3",
                        code="KEYING_MISMATCH",
                        message=f"防呆键位不匹配: 线束 {harness_end.keying_code} vs 板端 {header_spec.keying.keying_code}",
                        board_id=board_connector.board_id,
                        connector_ref=board_connector.connector_ref,
                    )
                )

    return tuple(findings)


def check_cavity_mechanical(
    conductor: ConductorV2,
    cavity_spec: CavitySpec | None,
    crimp_count: int = 1,
    *,
    board_id: str | None = None,
    connector_ref: str | None = None,
    cavity_id: str = "",
) -> tuple[CompatibilityFinding, ...]:
    """Check AWG range, max_crimps and mechanical_only cavity rules."""
    if cavity_spec is None:
        return ()
    bad_crimps = crimp_count > cavity_spec.max_crimps
    bad_awg = cavity_spec.min_awg <= cavity_spec.max_awg and not (
        cavity_spec.min_awg <= conductor.awg <= cavity_spec.max_awg
    )
    if not bad_crimps and not bad_awg:
        return ()
    findings: list[CompatibilityFinding] = []
    cid = cavity_id or cavity_spec.cavity_id
    if bad_crimps:
        findings.append(
            CompatibilityFinding(
                severity="S3",
                code="MAX_CRIMPS_EXCEEDED",
                message=f"孔位 {cid} 压接导线数 {crimp_count} 超过上限 {cavity_spec.max_crimps}",
                board_id=board_id,
                connector_ref=connector_ref,
                cavity_ids=(cid,),
                conductor_ids=(conductor.conductor_id,),
            )
        )
    if bad_awg:
        findings.append(
            CompatibilityFinding(
                severity="S3",
                code="AWG_OUT_OF_RANGE",
                message=(
                    f"导线 {conductor.conductor_id} 线规 AWG{conductor.awg} "
                    f"超出孔位 {cid} 允许范围 AWG{cavity_spec.min_awg}..AWG{cavity_spec.max_awg}"
                ),
                board_id=board_id,
                connector_ref=connector_ref,
                cavity_ids=(cid,),
                conductor_ids=(conductor.conductor_id,),
            )
        )
    return tuple(findings)
