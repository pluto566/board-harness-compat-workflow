"""Layered electrical/protocol compatibility algebra and safety redline engine (S0..S3)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    HarnessEndV2,
    HarnessTopologyV2,
    HazardAssessment,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)

_SEVERITY_RANK = {"SAFE": 0, "S3": 1, "S2": 2, "S1": 3, "S0": 4}

# Canonical role aliases per protocol so heterogeneous EDA/table naming normalizes cleanly.
_DIFF_P_ROLES = frozenset({"diff_p", "can_h", "canh", "d_p", "dp", "rs485_a", "a", "tx_p", "rx_p", "lvds_p"})
_DIFF_N_ROLES = frozenset({"diff_n", "can_l", "canl", "d_n", "dn", "rs485_b", "b", "tx_n", "rx_n", "lvds_n"})
_SHIELD_ROLES = frozenset({"shield", "chassis_shield", "drain", "frame_gnd"})
_UART_PAIRS = frozenset(
    {
        frozenset(("tx", "rx")),
        frozenset(("rts", "cts")),
        frozenset(("dtr", "dsr")),
    }
)
_PUSH_PULL_ROLES = frozenset(
    {
        "tx",
        "out",
        "rts",
        "dtr",
        "mosi_out",
        "miso_out",
        "sclk_out",
        "cs_out",
        "pwm_out",
        "bidir_pp",
    }
)
_PASSIVE_INPUT_ROLES = frozenset(
    {
        "rx",
        "in",
        "cts",
        "dsr",
        "mosi_in",
        "miso_in",
        "sclk_in",
        "cs_in",
        "pwm_in",
        "adc_in",
    }
)
_SPI_BASE_ROLES = frozenset({"mosi", "miso", "sclk", "cs"})
_I2C_ROLES = frozenset({"sda", "scl", "bidir_od"})
_DIFF_PROTOCOLS = frozenset({"CAN", "RS485", "USB", "LVDS", "ETHERNET"})


def max_severity(findings: Sequence[CompatibilityFinding]) -> str:
    best = "SAFE"
    best_rank = 0
    for f in findings:
        rank = _SEVERITY_RANK.get(f.severity, 0)
        if rank > best_rank:
            best = f.severity
            best_rank = rank
    return best


def hazard_class_from_severity(severity: str) -> str:
    if severity == "SAFE":
        return "SAFE_COMPAT"
    if severity == "S0":
        return "CRITICAL_POWER_HAZARD"
    if severity == "S1":
        return "SIGNAL_CONTENTION"
    if severity == "S2":
        return "NO_COMM"
    return "MECHANICAL_INCOMPATIBLE"


def _norm_protocol(pin: BoardPinV2) -> str:
    return pin.electrical.protocol.strip().upper()


def _norm_role(pin: BoardPinV2) -> str:
    return pin.electrical.role.strip().lower()


def _norm_direction(pin: BoardPinV2) -> str:
    return pin.electrical.direction.strip().lower()


def _is_nc(pin: BoardPinV2) -> bool:
    return _norm_protocol(pin) == "NC" or _norm_role(pin) == "nc"


def _is_push_pull_driver(pin: BoardPinV2) -> bool:
    proto = _norm_protocol(pin)
    if proto in ("PWR", "GND", "SHIELD", "NC", "I2C") or proto in _DIFF_PROTOCOLS:
        return False
    role = _norm_role(pin)
    direction = _norm_direction(pin)
    pull = (pin.electrical.pull_type or "").strip().lower()
    if pull == "open_drain" or role == "bidir_od":
        return False
    if role in _PUSH_PULL_ROLES:
        return True
    if role in _SPI_BASE_ROLES and direction == "out":
        return True
    if direction == "out" and role not in _PASSIVE_INPUT_ROLES:
        return True
    return False


def _pin_voltage_bounds(pin: BoardPinV2) -> tuple[int | None, int | None]:
    e = pin.electrical
    vmin = e.voltage_min_mv if e.voltage_min_mv is not None else e.voltage_nom_mv
    vmax = e.voltage_max_mv if e.voltage_max_mv is not None else e.voltage_nom_mv
    return vmin, vmax


def _pin_max_drive_mv(pin: BoardPinV2) -> int | None:
    e = pin.electrical
    if e.voltage_max_mv is not None:
        return e.voltage_max_mv
    return e.voltage_nom_mv


def _is_driver(pin: BoardPinV2) -> bool:
    proto = _norm_protocol(pin)
    role = _norm_role(pin)
    direction = _norm_direction(pin)
    if proto == "PWR":
        return role in ("source", "bidir_pwr")
    if proto in ("GND", "SHIELD", "NC"):
        return False
    if proto == "I2C" or proto in _DIFF_PROTOCOLS:
        return True
    if _is_push_pull_driver(pin):
        return True
    return role in ("bidir_od", "bidir_pp") or direction in ("out", "bidir")


def check_mechanical_mating(
    harness_end: HarnessEndV2,
    board_connector: BoardConnectorV2,
    catalog: dict[str, ConnectorSpec],
) -> tuple[CompatibilityFinding, ...]:
    """Verify housing-to-header mechanical compatibility, circuit count and keying."""
    findings: list[CompatibilityFinding] = []
    housing_spec = catalog.get(harness_end.housing_part)
    header_spec = catalog.get(board_connector.part_number)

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
    findings: list[CompatibilityFinding] = []
    cid = cavity_id or cavity_spec.cavity_id
    if crimp_count > cavity_spec.max_crimps:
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
    if cavity_spec.min_awg <= cavity_spec.max_awg:
        if not (cavity_spec.min_awg <= conductor.awg <= cavity_spec.max_awg):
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


def _normalize_spi_role(pin: BoardPinV2) -> tuple[str, str]:
    """Return (function, direction) for SPI pins: e.g. ('mosi', 'out')."""
    role = _norm_role(pin)
    direction = _norm_direction(pin)
    for base in _SPI_BASE_ROLES:
        if role == base:
            return base, direction
        if role == f"{base}_out" or role == f"{base}_master":
            return base, "out"
        if role == f"{base}_in" or role == f"{base}_slave":
            return base, "in"
    return role, direction


def _normalize_diff_role(pin: BoardPinV2) -> str:
    role = _norm_role(pin)
    if role in _DIFF_P_ROLES:
        return "diff_p"
    if role in _DIFF_N_ROLES:
        return "diff_n"
    return role


def _check_bus_group_match(active_pins: Sequence[BoardPinV2]) -> bool:
    groups = {p.electrical.bus_group for p in active_pins}
    if len(groups) <= 1:
        return True
    pinmux_sets = [p.electrical.pinmux_group for p in active_pins]
    if all(pm is not None for pm in pinmux_sets) and len(set(pinmux_sets)) == 1:
        return True
    return False


def _evaluate_protocol_roles(
    proto: str,
    active_pins: Sequence[BoardPinV2],
    *,
    board_id: str | None,
    cavs: tuple[str, ...],
    cids: tuple[str, ...],
    nets: tuple[str, ...],
) -> list[CompatibilityFinding]:
    findings: list[CompatibilityFinding] = []
    roles = [_norm_role(p) for p in active_pins]

    if proto == "PWR":
        sources = [p for p in active_pins if _norm_role(p) == "source"]
        sinks = [p for p in active_pins if _norm_role(p) == "sink"]
        bidirs = [p for p in active_pins if _norm_role(p) in ("bidir_pwr", "pass_through")]
        if len(sources) == 0 and len(bidirs) == 0 and len(sinks) >= 2:
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="POWER_NO_SOURCE",
                    message="电源网络仅包含受电端(sink)，缺少供电端(source)",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return findings

    if proto == "GND":
        if any(r != "gnd" for r in roles):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_ROLE_MISMATCH",
                    message=f"GND 网络包含非地角色 {roles}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return findings

    if proto == "SHIELD":
        if any(r not in _SHIELD_ROLES for r in roles):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_ROLE_MISMATCH",
                    message=f"SHIELD 网络包含非屏蔽角色 {roles}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return findings

    if proto == "UART":
        role_set = frozenset(roles)
        if len(active_pins) == 2:
            if role_set not in _UART_PAIRS:
                findings.append(
                    CompatibilityFinding(
                        severity="S2",
                        code="PROTOCOL_ROLE_MISMATCH",
                        message=f"UART 端点角色不互补: {roles}",
                        board_id=board_id,
                        cavity_ids=cavs,
                        conductor_ids=cids,
                        net_names=nets,
                    )
                )
        else:
            # Multi-drop UART (e.g. 1 TX broadcasting to N RX): allow 1 driver + >=1 paired receiver.
            if role_set not in _UART_PAIRS:
                findings.append(
                    CompatibilityFinding(
                        severity="S2",
                        code="PROTOCOL_ROLE_MISMATCH",
                        message=f"多分支 UART 端点角色不互补: {roles}",
                        board_id=board_id,
                        cavity_ids=cavs,
                        conductor_ids=cids,
                        net_names=nets,
                    )
                )
            elif roles.count("tx") > 1 or roles.count("rts") > 1 or roles.count("dtr") > 1:
                findings.append(
                    CompatibilityFinding(
                        severity="S1",
                        code="PUSH_PULL_CONTENTION",
                        message=f"多分支 UART 存在多个发送驱动端: {roles}",
                        board_id=board_id,
                        cavity_ids=cavs,
                        conductor_ids=cids,
                        net_names=nets,
                    )
                )
        return findings

    if proto == "SPI":
        parsed = [_normalize_spi_role(p) for p in active_pins]
        funcs = {fn for fn, _ in parsed}
        dirs = [d for _, d in parsed]
        if len(funcs) != 1 or not funcs.issubset(_SPI_BASE_ROLES):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_ROLE_MISMATCH",
                    message=f"SPI 信号线错配: {parsed}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
            return findings
        if all(d in ("out", "in") for d in dirs):
            if "out" not in dirs or "in" not in dirs:
                findings.append(
                    CompatibilityFinding(
                        severity="S2",
                        code="PROTOCOL_ROLE_MISMATCH",
                        message=f"SPI 方向未形成驱动-接收配对: {parsed}",
                        board_id=board_id,
                        cavity_ids=cavs,
                        conductor_ids=cids,
                        net_names=nets,
                    )
                )
        return findings

    if proto == "I2C":
        if len(set(roles)) != 1 or any(r not in _I2C_ROLES for r in roles):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_ROLE_MISMATCH",
                    message=f"I2C 信号错配（需 SDA↔SDA 或 SCL↔SCL）: {roles}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return findings

    if proto in _DIFF_PROTOCOLS:
        normed = [_normalize_diff_role(p) for p in active_pins]
        if set(normed) == {"diff_p", "diff_n"}:
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="DIFF_POLARITY_REVERSED",
                    message=f"差分对 {proto} 极性反接: {roles}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        elif len(set(normed)) != 1 or normed[0] not in ("diff_p", "diff_n"):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_ROLE_MISMATCH",
                    message=f"差分协议 {proto} 角色不匹配: {roles}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return findings

    # GPIO / PWM / ADC / RESET / CUSTOM
    active_lows = {p.electrical.active_low for p in active_pins if p.electrical.active_low is not None}
    if len(active_lows) > 1:
        findings.append(
            CompatibilityFinding(
                severity="S2",
                code="ACTIVE_POLARITY_MISMATCH",
                message=f"信号有效电平极性冲突 (active_low={sorted(active_lows)})",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )
    has_driver = any(_is_driver(p) for p in active_pins)
    if not has_driver and len(active_pins) >= 2:
        findings.append(
            CompatibilityFinding(
                severity="S2",
                code="UNDRIVEN_INPUT_PAIR",
                message=f"仅连接输入端，无驱动源: {roles}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )
    return findings


def evaluate_net_compatibility(
    pins: Sequence[BoardPinV2],
    conductors: Sequence[ConductorV2] = (),
    cavity_specs: Sequence[CavitySpec] = (),
    *,
    board_id: str | None = None,
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate all S0..S3 electrical & protocol rules for one merged electrical net."""
    if not pins:
        return ()

    cavs = tuple(dict.fromkeys(p.cavity_id for p in pins))
    cids = tuple(dict.fromkeys(c.conductor_id for c in conductors))
    nets = tuple(dict.fromkeys(p.net_name for p in pins))
    nc_pins = [p for p in pins if _is_nc(p)]
    active_pins = [p for p in pins if not _is_nc(p)]

    if not active_pins:
        return ()

    findings: list[CompatibilityFinding] = []

    # Active pin connected solely to NC pin(s) or left dangling on another board.
    if nc_pins:
        findings.append(
            CompatibilityFinding(
                severity="S2",
                code="ACTIVE_TO_NC_MISMATCH",
                message=f"有源引脚 {[p.net_name for p in active_pins]} 误接空脚 NC {[p.cavity_id for p in nc_pins]}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )
        return tuple(findings)

    if len(active_pins) < 2:
        return ()

    # --- S0 REDLINES ---
    # 1. Cross-isolation-domain short.
    iso_domains = sorted({p.electrical.isolation_domain for p in active_pins})
    if len(iso_domains) > 1:
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="ISOLATION_DOMAIN_SHORT",
                message=f"跨隔离域短接: {iso_domains}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    protocols = {_norm_protocol(p) for p in active_pins}
    has_pwr = "PWR" in protocols
    has_gnd = "GND" in protocols
    has_shield = "SHIELD" in protocols

    # 2. PWR <-> GND or PWR <-> SHIELD short.
    if has_pwr and has_gnd:
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="PWR_GND_SHORT",
                message=f"电源与地直接短路: 网络 {list(nets)}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )
    if has_pwr and has_shield:
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="PWR_SHIELD_SHORT",
                message=f"电源与屏蔽层直接短路: 网络 {list(nets)}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 3. Power rail connected directly to non-power signal pin.
    non_pwr_signals = [p for p in active_pins if _norm_protocol(p) not in ("PWR", "GND", "SHIELD")]
    if has_pwr and non_pwr_signals:
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="POWER_TO_SIGNAL_SHORT",
                message=f"电源轨误接信号脚: {[p.net_name for p in active_pins]}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 4. Reverse polarity (negative vs positive voltage rail).
    nom_voltages = [p.electrical.voltage_nom_mv for p in active_pins if p.electrical.voltage_nom_mv is not None]
    if any(v < 0 for v in nom_voltages) and any(v > 0 for v in nom_voltages):
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="REVERSE_POLARITY",
                message=f"正负电压反极性直连: {nom_voltages} mV",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 5. Multiple distinct power sources fighting on same net.
    pwr_sources = [p for p in active_pins if _norm_protocol(p) == "PWR" and _norm_role(p) == "source"]
    if len({(p.board_id, p.net_name) for p in pwr_sources}) > 1:
        findings.append(
            CompatibilityFinding(
                severity="S0",
                code="POWER_SOURCE_CONTENTION",
                message=f"多个电源供电端(source)直连对抗: {[f'{p.board_id}.{p.net_name}' for p in pwr_sources]}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 6. Overvoltage injection (max driver voltage > min pin max_tolerant_mv).
    driver_maxes = [mv for p in active_pins if _is_driver(p) and (mv := _pin_max_drive_mv(p)) is not None]
    tol_limits = [
        (p, p.electrical.max_tolerant_mv)
        for p in active_pins
        if p.electrical.max_tolerant_mv is not None and _norm_protocol(p) != "GND"
    ]
    if driver_maxes and tol_limits:
        max_drv = max(driver_maxes)
        violated = [(p, tol) for p, tol in tol_limits if max_drv > tol]
        if violated:
            min_tol = min(tol for _, tol in violated)
            findings.append(
                CompatibilityFinding(
                    severity="S0",
                    code="OVERVOLTAGE_INJECTION",
                    message=f"超耐压注入: 驱动峰值 {max_drv} mV 超过引脚耐压上限 {min_tol} mV",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )

    # 7. Power voltage-domain range mismatch (all-PWR net).
    if protocols == {"PWR"}:
        bounds = [_pin_voltage_bounds(p) for p in active_pins]
        mins = [b[0] for b in bounds if b[0] is not None]
        maxs = [b[1] for b in bounds if b[1] is not None]
        if mins and maxs and max(mins) > min(maxs):
            findings.append(
                CompatibilityFinding(
                    severity="S0",
                    code="VOLTAGE_DOMAIN_MISMATCH",
                    message=f"电源电压域无交集: 各端电压范围 {bounds} mV",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        else:
            # Also require source range to stay within every sink's acceptable range.
            src_pins = [p for p in active_pins if _norm_role(p) in ("source", "bidir_pwr")]
            snk_pins = [p for p in active_pins if _norm_role(p) == "sink"]
            for sp in src_pins:
                s_min, s_max = _pin_voltage_bounds(sp)
                for kp in snk_pins:
                    k_min, k_max = _pin_voltage_bounds(kp)
                    if s_min is not None and k_min is not None and s_min < k_min:
                        findings.append(
                            CompatibilityFinding(
                                severity="S0",
                                code="VOLTAGE_DOMAIN_MISMATCH",
                                message=f"供电下限 {s_min} mV 低于受电端最低要求 {k_min} mV",
                                board_id=board_id,
                                cavity_ids=cavs,
                                conductor_ids=cids,
                                net_names=nets,
                            )
                        )
                        break
                    if s_max is not None and k_max is not None and s_max > k_max:
                        findings.append(
                            CompatibilityFinding(
                                severity="S0",
                                code="VOLTAGE_DOMAIN_MISMATCH",
                                message=f"供电上限 {s_max} mV 高于受电端允许上限 {k_max} mV",
                                board_id=board_id,
                                cavity_ids=cavs,
                                conductor_ids=cids,
                                net_names=nets,
                            )
                        )
                        break

    # --- S1 ELECTRICAL CONFLICTS ---
    # 1. Push-pull output shorted to GND or Shield.
    pp_drivers = [p for p in active_pins if _is_push_pull_driver(p)]
    if (has_gnd or has_shield) and pp_drivers:
        findings.append(
            CompatibilityFinding(
                severity="S1",
                code="OUTPUT_TO_GND_SHORT",
                message=f"推挽输出脚 {[p.net_name for p in pp_drivers]} 误接地/屏蔽层",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 2. Multiple push-pull drivers fighting on same net.
    if len({(p.board_id, p.net_name) for p in pp_drivers}) > 1:
        findings.append(
            CompatibilityFinding(
                severity="S1",
                code="PUSH_PULL_CONTENTION",
                message=f"多个推挽输出端互顶冲突: {[f'{p.board_id}.{p.net_name}' for p in pp_drivers]}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    # 3. Logic voltage-level mismatch (under-voltage drive that fails VIH without overvoltage).
    if len(protocols) == 1 and not (has_pwr or has_gnd or has_shield):
        drv_noms = [p.electrical.voltage_nom_mv for p in active_pins if _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rcv_noms = [p.electrical.voltage_nom_mv for p in active_pins if not _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        if drv_noms and rcv_noms and max(drv_noms) < min(rcv_noms):
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="LOGIC_LEVEL_MISMATCH",
                    message=f"逻辑电平不兼容: 驱动端 {max(drv_noms)} mV 低于接收端标称电平 {min(rcv_noms)} mV",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )

    # --- S2 PROTOCOL & BUS CONFLICTS ---
    if len(protocols) > 1:
        # Allow pinmux_group override ONLY if no S0/S1 hazard occurred.
        pinmux_sets = [p.electrical.pinmux_group for p in active_pins]
        if not (all(pm is not None for pm in pinmux_sets) and len(set(pinmux_sets)) == 1):
            findings.append(
                CompatibilityFinding(
                    severity="S2",
                    code="PROTOCOL_MISMATCH",
                    message=f"不同协议跨接: {sorted(protocols)}",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        return tuple(findings)

    proto = next(iter(protocols))
    if proto not in ("PWR", "GND", "SHIELD") and not _check_bus_group_match(active_pins):
        findings.append(
            CompatibilityFinding(
                severity="S2",
                code="BUS_GROUP_MISMATCH",
                message=f"总线通道错位: {sorted({p.electrical.bus_group for p in active_pins})}",
                board_id=board_id,
                cavity_ids=cavs,
                conductor_ids=cids,
                net_names=nets,
            )
        )

    findings.extend(
        _evaluate_protocol_roles(proto, active_pins, board_id=board_id, cavs=cavs, cids=cids, nets=nets)
    )
    return tuple(findings)


def pins_compatible(
    pin_a: BoardPinV2,
    pin_b: BoardPinV2,
    *,
    conductor: ConductorV2 | None = None,
    cavity_specs: Sequence[CavitySpec] = (),
    board_id: str | None = None,
) -> tuple[bool, tuple[CompatibilityFinding, ...]]:
    """Fast pairwise electrical/protocol/mechanical check for two mated board pins."""
    findings = list(
        evaluate_net_compatibility(
            (pin_a, pin_b),
            conductors=(conductor,) if conductor is not None else (),
            cavity_specs=cavity_specs,
            board_id=board_id or pin_b.board_id,
        )
    )
    if conductor is not None:
        for spec in cavity_specs:
            findings.extend(
                check_cavity_mechanical(
                    conductor,
                    spec,
                    crimp_count=1,
                    board_id=board_id or pin_b.board_id,
                    cavity_id=spec.cavity_id,
                )
            )
    return (len(findings) == 0), tuple(findings)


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
                    # Include total rail demand across unconnected parallel pins of the same rail.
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
                    message=(
                        f"电源轨 {dom}/{v_nom}mV 总需求电流 {sink_ma} mA 超过并联线束/端子载流上限 {carry} mA"
                    ),
                    board_id=board_id,
                    conductor_ids=tuple(rail_conductors.get(rkey, ())),
                )
            )
        if rail_source_known.get(rkey, False) and rail_source_ma[rkey] < sink_ma:
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="POWER_SOURCE_CURRENT_INSUFFICIENT",
                    message=(
                        f"电源轨 {dom}/{v_nom}mV 总需求电流 {sink_ma} mA 超过供电端输出能力 {rail_source_ma[rkey]} mA"
                    ),
                    board_id=board_id,
                    conductor_ids=tuple(rail_conductors.get(rkey, ())),
                )
            )

    # 2. Missing common ground per active isolation domain (when both sides expose GND in that domain).
    host_gnd_domains = {p.electrical.isolation_domain for p in host_connector.pins if _norm_protocol(p) == "GND"}
    target_gnd_domains: set[str] = set()
    for t_conn in target_connectors.values():
        for p in t_conn.pins:
            if _norm_protocol(p) == "GND":
                target_gnd_domains.add(p.electrical.isolation_domain)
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
                if not rail_conductors.get(rkey):
                    if any(pins_compatible(hp, tp)[0] for hp in host_connector.pins):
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
    host_board = workspace.get_board(host_board_id)
    target_board = workspace.get_board(target_board_id)
    host_conn = host_board.get_connector(host_connector_ref)
    target_conn = target_board.get_connector(target_connector_ref)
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

    for cond in harness.conductors:
        pins_in_net: list[BoardPinV2] = []
        cav_specs_here: list[CavitySpec] = []
        for term in cond.terminals:
            if term.parked:
                continue
            if term.end_id == host_end_id:
                cs = host_cav_specs.get(term.cavity_id)
                findings.extend(
                    check_cavity_mechanical(
                        cond,
                        cs,
                        crimp_counts[(term.end_id, term.cavity_id)],
                        board_id=host_board_id,
                        connector_ref=host_connector_ref,
                        cavity_id=term.cavity_id,
                    )
                )
                pin = host_conn.pin_by_cavity(term.cavity_id)
                if pin is not None:
                    pins_in_net.append(pin)
                if cs is not None:
                    cav_specs_here.append(cs)
            elif term.end_id == target_end_id:
                cs = target_cav_specs.get(term.cavity_id)
                findings.extend(
                    check_cavity_mechanical(
                        cond,
                        cs,
                        crimp_counts[(term.end_id, term.cavity_id)],
                        board_id=target_board_id,
                        connector_ref=target_connector_ref,
                        cavity_id=term.cavity_id,
                    )
                )
                pin = target_conn.pin_by_cavity(term.cavity_id)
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
