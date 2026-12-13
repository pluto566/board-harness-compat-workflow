"""Protocol, bus-group, direction, driver, and differential-pair role rules (S0..S3 helpers)."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import BoardPinV2, CompatibilityFinding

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
    lo, hi = _pin_voltage_bounds(pin)
    return max((v for v in (lo, hi, pin.electrical.voltage_nom_mv) if v is not None), key=abs, default=None)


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
