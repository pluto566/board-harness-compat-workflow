"""Single-net and pairwise pin electrical/protocol compatibility evaluation (S0..S2)."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import BoardPinV2, CavitySpec, CompatibilityFinding, ConductorV2
from .mechanical import check_cavity_mechanical
from .protocols import (
    _DIFF_PROTOCOLS,
    _I2C_ROLES,
    _SHIELD_ROLES,
    _SPI_BASE_ROLES,
    _UART_PAIR_TUPLES,
    _check_bus_group_match,
    _classify_elec,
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
    """Opposite polarities are incompatible. Preserve the zero-limit convention."""
    if drv_mv < 0:
        return tol_mv > 0 or (tol_mv < 0 and drv_mv < tol_mv)
    return drv_mv > tol_mv


def _pins_compatible_bool(
    pin_a: BoardPinV2,
    pin_b: BoardPinV2,
    *,
    awg: int | None = None,
    h_cspec: CavitySpec | None = None,
    t_cspec: CavitySpec | None = None,
) -> bool:
    """Allocation-free exact boolean check equivalent to pins_compatible(...)[0]."""
    if awg is not None:
        if h_cspec is not None:
            if h_cspec.max_crimps < 1 or (
                h_cspec.min_awg <= h_cspec.max_awg and not (h_cspec.min_awg <= awg <= h_cspec.max_awg)
            ):
                return False
        if t_cspec is not None:
            if t_cspec.max_crimps < 1 or (
                t_cspec.min_awg <= t_cspec.max_awg and not (t_cspec.min_awg <= awg <= t_cspec.max_awg)
            ):
                return False

    e1 = pin_a.electrical
    e2 = pin_b.electrical
    p1: str = e1._proto_u  # type: ignore[attr-defined]
    r1: str = e1._role_l  # type: ignore[attr-defined]
    p2: str = e2._proto_u  # type: ignore[attr-defined]
    r2: str = e2._role_l  # type: ignore[attr-defined]

    nc1 = p1 == "NC" or r1 == "nc"
    nc2 = p2 == "NC" or r2 == "nc"
    if nc1 or nc2:
        return nc1 and nc2

    if e1.isolation_domain != e2.isolation_domain:
        return False

    if p1 != p2:
        if e1.pinmux_group is None or e1.pinmux_group != e2.pinmux_group:
            return False
        return len(_evaluate_net_full((pin_a, pin_b), (), None)) == 0

    v1 = e1.voltage_nom_mv
    v2 = e2.voltage_nom_mv
    if v1 is not None and v2 is not None and ((v1 < 0 < v2) or (v2 < 0 < v1)):
        return False

    if p1 == "GND":
        return r1 == "gnd" and r2 == "gnd"
    if p1 == "SHIELD":
        return r1 in _SHIELD_ROLES and r2 in _SHIELD_ROLES

    _, pp1, drv1, sf1, sd1, df1 = _classify_elec(p1, r1, e1._dir_l, e1._pull_l)  # type: ignore[attr-defined]
    _, pp2, drv2, sf2, sd2, df2 = _classify_elec(p2, r2, e2._dir_l, e2._pull_l)  # type: ignore[attr-defined]

    # A single absolute peak is insufficient for signed or bipolar drivers.
    if (drv1 and ((e1.voltage_min_mv or 0) < 0 or (v1 or 0) < 0 or (e1.voltage_max_mv or 0) < 0)
            or drv2 and ((e2.voltage_min_mv or 0) < 0 or (v2 or 0) < 0 or (e2.voltage_max_mv or 0) < 0)):
        return not _evaluate_net_full((pin_a, pin_b), (), None)

    dm1 = _pin_max_drive_mv(pin_a) if drv1 else None
    dm2 = _pin_max_drive_mv(pin_b) if drv2 else None
    if dm1 is None:
        max_drv = dm2
    elif dm2 is None:
        max_drv = dm1
    else:
        max_drv = dm1 if abs(dm1) >= abs(dm2) else dm2

    if max_drv is not None:
        t1 = e1.max_tolerant_mv
        t2 = e2.max_tolerant_mv
        if t1 is not None and _ov_exceeds(max_drv, t1):
            return False
        if t2 is not None and _ov_exceeds(max_drv, t2):
            return False

    if p1 == "PWR":
        if r1 == "source" and r2 == "source" and (pin_a.board_id, pin_a.net_name) != (pin_b.board_id, pin_b.net_name):
            return False
        lo1 = v1 if e1.voltage_min_mv is None else e1.voltage_min_mv
        hi1 = v1 if e1.voltage_max_mv is None else e1.voltage_max_mv
        lo2 = v2 if e2.voltage_min_mv is None else e2.voltage_min_mv
        hi2 = v2 if e2.voltage_max_mv is None else e2.voltage_max_mv
        max_lo = lo1 if lo2 is None else (lo2 if lo1 is None else (lo1 if lo1 >= lo2 else lo2))
        min_hi = hi1 if hi2 is None else (hi2 if hi1 is None else (hi1 if hi1 <= hi2 else hi2))
        if max_lo is not None and min_hi is not None and max_lo > min_hi:
            return False
        if r1 in ("source", "bidir_pwr") and r2 == "sink":
            if (lo1 is not None and lo2 is not None and lo1 < lo2) or (hi1 is not None and hi2 is not None and hi1 > hi2):
                return False
        if r2 in ("source", "bidir_pwr") and r1 == "sink":
            if (lo2 is not None and lo1 is not None and lo2 < lo1) or (hi2 is not None and hi1 is not None and hi2 > hi1):
                return False
        return not (r1 == "sink" and r2 == "sink")

    if pp1 and pp2 and (pin_a.board_id, pin_a.net_name) != (pin_b.board_id, pin_b.net_name):
        return False

    if max_drv is not None:
        abs_drv = abs(max_drv)
        if not drv1 and e1.max_tolerant_mv is None and v1 is not None and abs_drv > abs(v1):
            return False
        if not drv2 and e2.max_tolerant_mv is None and v2 is not None and abs_drv > abs(v2):
            return False

    if v1 is not None and v2 is not None:
        if drv1 != drv2:
            if (abs(v1) < abs(v2)) if drv1 else (abs(v2) < abs(v1)):
                return False
        elif drv1 and drv2 and v1 != v2:
            return False

    if e1.bus_group != e2.bus_group and (e1.pinmux_group is None or e1.pinmux_group != e2.pinmux_group):
        return False

    if p1 == "UART":
        return (r1, r2) in _UART_PAIR_TUPLES
    if p1 == "SPI":
        if sf1 != sf2 or sf1 not in _SPI_BASE_ROLES:
            return False
        if sd1 in ("out", "in") and sd2 in ("out", "in") and sd1 == sd2:
            return False
        return True
    if p1 == "I2C":
        return r1 == r2 and r1 in _I2C_ROLES
    if p1 in _DIFF_PROTOCOLS:
        return df1 == df2 and df1 in ("diff_p", "diff_n")

    if e1.active_low is not None and e2.active_low is not None and e1.active_low != e2.active_low:
        return False
    return drv1 or drv2


def _pins_monotonic_conflict(pin_a: BoardPinV2, pin_b: BoardPinV2) -> bool:
    """True only if connecting pin_a & pin_b causes a conflict no extra pin on the net can fix."""
    if _pins_compatible_bool(pin_a, pin_b):
        return False
    e1 = pin_a.electrical
    e2 = pin_b.electrical
    if e1.pinmux_group is not None and e1.pinmux_group == e2.pinmux_group:
        return False
    p1: str = e1._proto_u  # type: ignore[attr-defined]
    r1: str = e1._role_l  # type: ignore[attr-defined]
    p2: str = e2._proto_u  # type: ignore[attr-defined]
    r2: str = e2._role_l  # type: ignore[attr-defined]
    if p1 != p2 or e1.isolation_domain != e2.isolation_domain:
        return True
    if p1 == "PWR" and r1 == "sink" and r2 == "sink":
        return False
    if p1 == "UART" and r1 == r2 and r1 in ("rx", "cts", "dsr"):
        return False
    if p1 == "SPI":
        _, _, _, sf1, sd1, _ = _classify_elec(p1, r1, e1._dir_l, e1._pull_l)  # type: ignore[attr-defined]
        _, _, _, sf2, sd2, _ = _classify_elec(p2, r2, e2._dir_l, e2._pull_l)  # type: ignore[attr-defined]
        if sf1 == sf2 and sf1 in _SPI_BASE_ROLES and sd1 == "in" and sd2 == "in":
            return False
    if p1 not in ("PWR", "GND", "SHIELD", "UART", "SPI", "I2C") and p1 not in _DIFF_PROTOCOLS:
        if not _is_driver(pin_a) and not _is_driver(pin_b):
            return False
    return True


def _evaluate_net_full(
    pins: Sequence[BoardPinV2],
    conductors: Sequence[ConductorV2],
    board_id: str | None,
) -> tuple[CompatibilityFinding, ...]:
    nc_pins: list[BoardPinV2] = []
    active_pins: list[BoardPinV2] = []
    for p in pins:
        if _is_nc(p):
            nc_pins.append(p)
        else:
            active_pins.append(p)

    if not active_pins:
        return ()

    cavs: tuple[str, ...] | None = None
    cids: tuple[str, ...] | None = None
    nets: tuple[str, ...] | None = None

    def _meta() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        nonlocal cavs, cids, nets
        if cavs is None:
            cavs = tuple(dict.fromkeys(p.cavity_id for p in pins))
            cids = tuple(dict.fromkeys(c.conductor_id for c in conductors))
            nets = tuple(dict.fromkeys(p.net_name for p in pins))
        assert cids is not None and nets is not None
        return cavs, cids, nets

    if nc_pins:
        mc, mci, mn = _meta()
        return (
            CompatibilityFinding(
                severity="S2",
                code="ACTIVE_TO_NC_MISMATCH",
                message=f"有源引脚 {[p.net_name for p in active_pins]} 误接空脚 NC {[p.cavity_id for p in nc_pins]}",
                board_id=board_id,
                cavity_ids=mc,
                conductor_ids=mci,
                net_names=mn,
            ),
        )

    if len(active_pins) < 2:
        return ()

    findings: list[CompatibilityFinding] = []

    def _add(severity: str, code: str, message: str) -> None:
        mc, mci, mn = _meta()
        findings.append(
            CompatibilityFinding(
                severity=severity,
                code=code,
                message=message,
                board_id=board_id,
                cavity_ids=mc,
                conductor_ids=mci,
                net_names=mn,
            )
        )

    # --- S0 REDLINES ---
    first_iso = active_pins[0].electrical.isolation_domain
    if any(p.electrical.isolation_domain != first_iso for p in active_pins[1:]):
        iso_domains = sorted({p.electrical.isolation_domain for p in active_pins})
        _add("S0", "ISOLATION_DOMAIN_SHORT", f"跨隔离域短接: {iso_domains}")

    protocols = {_norm_protocol(p) for p in active_pins}
    has_pwr = "PWR" in protocols
    has_gnd = "GND" in protocols
    has_shield = "SHIELD" in protocols

    if has_pwr and has_gnd:
        _, _, mn = _meta()
        _add("S0", "PWR_GND_SHORT", f"电源与地直接短路: 网络 {list(mn)}")
    if has_pwr and has_shield:
        _, _, mn = _meta()
        _add("S0", "PWR_SHIELD_SHORT", f"电源与屏蔽层直接短路: 网络 {list(mn)}")

    if has_pwr and any(_norm_protocol(p) not in ("PWR", "GND", "SHIELD") for p in active_pins):
        _add("S0", "POWER_TO_SIGNAL_SHORT", f"电源轨误接信号脚: {[p.net_name for p in active_pins]}")

    nom_voltages = [p.electrical.voltage_nom_mv for p in active_pins if p.electrical.voltage_nom_mv is not None]
    if nom_voltages and any(v < 0 for v in nom_voltages) and any(v > 0 for v in nom_voltages):
        _add("S0", "REVERSE_POLARITY", f"正负电压反极性直连: {nom_voltages} mV")

    if has_pwr:
        pwr_sources = [p for p in active_pins if _norm_protocol(p) == "PWR" and _norm_role(p) == "source"]
        if len(pwr_sources) > 1 and len({(p.board_id, p.net_name) for p in pwr_sources}) > 1:
            _add(
                "S0",
                "POWER_SOURCE_CONTENTION",
                f"多个电源供电端(source)直连对抗: {[f'{p.board_id}.{p.net_name}' for p in pwr_sources]}",
            )

    drive_values = [
        mv for p in active_pins if _is_driver(p)
        for mv in (p.electrical.voltage_min_mv, p.electrical.voltage_nom_mv, p.electrical.voltage_max_mv)
        if mv is not None
    ]
    tol_limits = [
        p.electrical.max_tolerant_mv for p in active_pins
        if p.electrical.max_tolerant_mv is not None and _norm_protocol(p) != "GND"
    ]
    overvoltage_hit = False
    if drive_values and tol_limits:
        # The two signed extrema suffice for each one-sided tolerance interval.
        extremes = (min(drive_values), max(drive_values))
        violations = [(v, t) for v in extremes for t in tol_limits if _ov_exceeds(v, t)]
        if violations:
            overvoltage_hit = True
            drive, limit = max(violations, key=lambda pair: (abs(pair[0]), -abs(pair[1]), pair))
            _add("S0", "OVERVOLTAGE_INJECTION", f"超耐压注入: 驱动 {drive} mV 不符合引脚耐压 {limit} mV")

    if len(protocols) == 1 and has_pwr:
        bounds = [_pin_voltage_bounds(p) for p in active_pins]
        mins = [b[0] for b in bounds if b[0] is not None]
        maxs = [b[1] for b in bounds if b[1] is not None]
        if mins and maxs and max(mins) > min(maxs):
            _add("S0", "VOLTAGE_DOMAIN_MISMATCH", f"电源电压域无交集: 各端电压范围 {bounds} mV")
        else:
            src_pins = [p for p in active_pins if _norm_role(p) in ("source", "bidir_pwr")]
            snk_pins = [p for p in active_pins if _norm_role(p) == "sink"]
            for sp in src_pins:
                s_min, s_max = _pin_voltage_bounds(sp)
                for kp in snk_pins:
                    k_min, k_max = _pin_voltage_bounds(kp)
                    if s_min is not None and k_min is not None and s_min < k_min:
                        _add("S0", "VOLTAGE_DOMAIN_MISMATCH", f"供电下限 {s_min} mV 低于受电端最低要求 {k_min} mV")
                        break
                    if s_max is not None and k_max is not None and s_max > k_max:
                        _add("S0", "VOLTAGE_DOMAIN_MISMATCH", f"供电上限 {s_max} mV 高于受电端允许上限 {k_max} mV")
                        break

    # --- S1 ELECTRICAL CONFLICTS ---
    pp_drivers = [p for p in active_pins if _is_push_pull_driver(p)]
    if (has_gnd or has_shield) and pp_drivers:
        _add("S1", "OUTPUT_TO_GND_SHORT", f"推挽输出脚 {[p.net_name for p in pp_drivers]} 误接地/屏蔽层")
    if len(pp_drivers) > 1 and len({(p.board_id, p.net_name) for p in pp_drivers}) > 1:
        _add("S1", "PUSH_PULL_CONTENTION", f"多个推挽输出端互顶冲突: {[f'{p.board_id}.{p.net_name}' for p in pp_drivers]}")

    if len(protocols) == 1 and not (has_pwr or has_gnd or has_shield):
        drv_noms = [abs(p.electrical.voltage_nom_mv) for p in active_pins if _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rcv_noms = [abs(p.electrical.voltage_nom_mv) for p in active_pins if not _is_driver(p) and p.electrical.voltage_nom_mv is not None]
        max_abs_drv = max(map(abs, drive_values)) if drive_values else -1
        for pin in active_pins:
            spec = pin.electrical
            if (
                _is_driver(pin)
                or spec.max_tolerant_mv is not None
                or spec.voltage_nom_mv is None
                or not drive_values
                or max_abs_drv <= abs(spec.voltage_nom_mv)
            ):
                continue
            _add("S1", "LOGIC_TOLERANCE_UNKNOWN", f"{pin.net_name} 的驱动电压超过接收端标称值，耐压尚未核实")
            break
        under_voltage_hit = bool(drv_noms and rcv_noms and min(drv_noms) < max(rcv_noms))
        if under_voltage_hit:
            _add(
                "S1",
                "LOGIC_LEVEL_MISMATCH",
                f"逻辑电平不兼容: 驱动端最低幅值 {min(drv_noms)} mV 低于接收端最高标称幅值 {max(rcv_noms)} mV",
            )
        if (
            not overvoltage_hit
            and not under_voltage_hit
            and nom_voltages
            and min(nom_voltages) < max(nom_voltages)
            and sum(1 for p in active_pins if _is_driver(p)) >= 2
        ):
            _add(
                "S1",
                "LOGIC_LEVEL_MISMATCH",
                f"逻辑电平冲突: 同协议多驱动/双向引脚标称电平不一致 {sorted(set(nom_voltages))} mV",
            )

    # --- S2 PROTOCOL & BUS CONFLICTS ---
    if len(protocols) > 1:
        first_pm = active_pins[0].electrical.pinmux_group
        if first_pm is None or any(p.electrical.pinmux_group != first_pm for p in active_pins[1:]):
            _add("S2", "PROTOCOL_MISMATCH", f"不同协议跨接: {sorted(protocols)}")
        return tuple(findings)

    proto = next(iter(protocols))
    if proto not in ("PWR", "GND", "SHIELD") and not _check_bus_group_match(active_pins):
        _add("S2", "BUS_GROUP_MISMATCH", f"总线通道错位: {sorted({p.electrical.bus_group for p in active_pins})}")

    mc, mci, mn = _meta()
    findings.extend(
        _evaluate_protocol_roles(proto, active_pins, board_id=board_id, cavs=mc, cids=mci, nets=mn)
    )
    return tuple(findings)


def evaluate_net_compatibility(
    pins: Sequence[BoardPinV2],
    conductors: Sequence[ConductorV2] = (),
    cavity_specs: Sequence[CavitySpec] = (),
    *,
    board_id: str | None = None,
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate all S0..S3 electrical & protocol rules for one merged electrical net."""
    n = len(pins)
    if n == 0:
        return ()
    if n == 2 and _pins_compatible_bool(pins[0], pins[1]):
        return ()
    return _evaluate_net_full(pins, conductors, board_id)


def pins_compatible(
    pin_a: BoardPinV2,
    pin_b: BoardPinV2,
    *,
    conductor: ConductorV2 | None = None,
    cavity_specs: Sequence[CavitySpec] = (),
    board_id: str | None = None,
) -> tuple[bool, tuple[CompatibilityFinding, ...]]:
    """Fast pairwise electrical/protocol/mechanical check for two mated board pins."""
    if _pins_compatible_bool(pin_a, pin_b):
        if conductor is None or not cavity_specs:
            return True, ()
        mech_findings: list[CompatibilityFinding] = []
        bid = board_id or pin_b.board_id
        for spec in cavity_specs:
            mf = check_cavity_mechanical(conductor, spec, crimp_count=1, board_id=bid, cavity_id=spec.cavity_id)
            if mf:
                mech_findings.extend(mf)
        return (len(mech_findings) == 0), tuple(mech_findings)

    bid = board_id or pin_b.board_id
    findings = list(_evaluate_net_full((pin_a, pin_b), (conductor,) if conductor is not None else (), bid))
    if conductor is not None:
        for spec in cavity_specs:
            mf = check_cavity_mechanical(conductor, spec, crimp_count=1, board_id=bid, cavity_id=spec.cavity_id)
            if mf:
                findings.extend(mf)
    return (len(findings) == 0), tuple(findings)
