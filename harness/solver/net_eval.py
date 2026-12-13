"""Single-net and pairwise pin electrical/protocol compatibility evaluation (S0..S2)."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import BoardPinV2, CavitySpec, CompatibilityFinding, ConductorV2
from .mechanical import check_cavity_mechanical
from .protocols import (
    _check_bus_group_match,
    _evaluate_protocol_roles,
    _is_driver,
    _is_nc,
    _is_push_pull_driver,
    _norm_protocol,
    _norm_role,
    _pin_max_drive_mv,
    _pin_voltage_bounds,
)


def _ov_exceeds(drv_mv: int, tol_mv: int) -> bool:
    """Negative rails compare magnitudes; other rails keep the signed comparison."""
    if drv_mv < 0 and tol_mv < 0:
        return abs(drv_mv) > abs(tol_mv)
    return drv_mv > tol_mv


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
    overvoltage_hit = False
    if driver_maxes and tol_limits:
        max_drv = max(driver_maxes, key=abs)
        violated = [(p, tol) for p, tol in tol_limits if _ov_exceeds(max_drv, tol)]
        if violated:
            overvoltage_hit = True
            min_tol = min((tol for _, tol in violated), key=abs)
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

    # 3. Logic voltage-level mismatch (under-voltage drive or divergent multi-driver bus levels).
    if len(protocols) == 1 and not (has_pwr or has_gnd or has_shield):
        drv_noms = [p.electrical.voltage_nom_mv for p in active_pins if _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rcv_noms = [p.electrical.voltage_nom_mv for p in active_pins if not _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        for pin in active_pins:
            spec = pin.electrical
            if (_is_driver(pin) or spec.max_tolerant_mv is not None or spec.voltage_nom_mv is None
                    or not driver_maxes or max(map(abs, driver_maxes)) <= abs(spec.voltage_nom_mv)):
                continue
            findings.append(CompatibilityFinding(
                "S1", "LOGIC_TOLERANCE_UNKNOWN", f"{pin.net_name} 的驱动电压超过接收端标称值，耐压尚未核实",
                board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets,
            ))
            break
        under_voltage_hit = bool(drv_noms and rcv_noms and min(drv_noms) < max(rcv_noms))
        if under_voltage_hit:
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="LOGIC_LEVEL_MISMATCH",
                    message=f"逻辑电平不兼容: 驱动端最低 {min(drv_noms)} mV 低于接收端最高标称电平 {max(rcv_noms)} mV",
                    board_id=board_id,
                    cavity_ids=cavs,
                    conductor_ids=cids,
                    net_names=nets,
                )
            )
        all_noms = [p.electrical.voltage_nom_mv for p in active_pins if p.electrical.voltage_nom_mv is not None]
        if (
            len([p for p in active_pins if _is_driver(p)]) >= 2
            and all_noms
            and min(all_noms) < max(all_noms)
            and not overvoltage_hit
            and not under_voltage_hit
        ):
            findings.append(
                CompatibilityFinding(
                    severity="S1",
                    code="LOGIC_LEVEL_MISMATCH",
                    message=f"逻辑电平冲突: 同协议多驱动/双向引脚标称电平不一致 {sorted(set(all_noms))} mV",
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
