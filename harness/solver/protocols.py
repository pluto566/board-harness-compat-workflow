"""Protocol, bus-group, direction, driver, and differential-pair role rules (S0..S3 helpers)."""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache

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
_UART_PAIR_TUPLES = frozenset(
    {
        ("tx", "rx"),
        ("rx", "tx"),
        ("rts", "cts"),
        ("cts", "rts"),
        ("dtr", "dsr"),
        ("dsr", "dtr"),
    }
)
_PUSH_PULL_ROLES = frozenset(
    {
        "tx",
        "push_pull_out",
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


@lru_cache(maxsize=2048)
def _classify_elec(
    proto: str,
    role: str,
    direction: str,
    pull: str,
) -> tuple[bool, bool, bool, str, str, str]:
    """Return cached (is_nc, is_pp_driver, is_driver, spi_fn, spi_dir, diff_role)."""
    is_nc = proto == "NC" or role == "nc"

    if proto in ("PWR", "GND", "SHIELD", "NC", "I2C") or proto in _DIFF_PROTOCOLS:
        is_pp = False
    elif pull == "open_drain" or role == "bidir_od":
        is_pp = False
    elif role in _PUSH_PULL_ROLES:
        is_pp = True
    elif role in _SPI_BASE_ROLES and direction == "out":
        is_pp = True
    elif direction == "out" and role not in _PASSIVE_INPUT_ROLES:
        is_pp = True
    else:
        is_pp = False

    if proto == "PWR":
        is_drv = role in ("source", "bidir_pwr")
    elif proto in ("GND", "SHIELD", "NC"):
        is_drv = False
    elif proto == "I2C" or proto in _DIFF_PROTOCOLS or is_pp:
        is_drv = True
    else:
        is_drv = role in ("bidir_od", "bidir_pp") or direction in ("out", "bidir")

    spi_fn = role
    spi_dir = direction
    if proto == "SPI":
        for base in _SPI_BASE_ROLES:
            if role == base:
                spi_fn, spi_dir = base, direction
                break
            if role == f"{base}_out" or role == f"{base}_master":
                spi_fn, spi_dir = base, "out"
                break
            if role == f"{base}_in" or role == f"{base}_slave":
                spi_fn, spi_dir = base, "in"
                break

    if role in _DIFF_P_ROLES:
        diff_role = "diff_p"
    elif role in _DIFF_N_ROLES:
        diff_role = "diff_n"
    else:
        diff_role = role

    return is_nc, is_pp, is_drv, spi_fn, spi_dir, diff_role


def _norm_protocol(pin: BoardPinV2) -> str:
    return pin.electrical._proto_u  # type: ignore[attr-defined]


def _norm_role(pin: BoardPinV2) -> str:
    return pin.electrical._role_l  # type: ignore[attr-defined]


def _norm_direction(pin: BoardPinV2) -> str:
    return pin.electrical._dir_l  # type: ignore[attr-defined]


def _is_nc(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return e._proto_u == "NC" or e._role_l == "nc"  # type: ignore[attr-defined]


def _is_push_pull_driver(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return _classify_elec(e._proto_u, e._role_l, e._dir_l, e._pull_l)[1]  # type: ignore[attr-defined]


def _pin_voltage_bounds(pin: BoardPinV2) -> tuple[int | None, int | None]:
    e = pin.electrical
    nom = e.voltage_nom_mv
    vmin = e.voltage_min_mv
    vmax = e.voltage_max_mv
    return (nom if vmin is None else vmin), (nom if vmax is None else vmax)


def _pin_max_drive_mv(pin: BoardPinV2) -> int | None:
    e = pin.electrical
    nom = e.voltage_nom_mv
    lo = nom if e.voltage_min_mv is None else e.voltage_min_mv
    hi = nom if e.voltage_max_mv is None else e.voltage_max_mv
    best = lo
    if hi is not None and (best is None or abs(hi) > abs(best)):
        best = hi
    if nom is not None and (best is None or abs(nom) > abs(best)):
        best = nom
    return best


def _is_driver(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return _classify_elec(e._proto_u, e._role_l, e._dir_l, e._pull_l)[2]  # type: ignore[attr-defined]


def _normalize_spi_role(pin: BoardPinV2) -> tuple[str, str]:
    """Return (function, direction) for SPI pins: e.g. ('mosi', 'out')."""
    e = pin.electrical
    c = _classify_elec("SPI", e._role_l, e._dir_l, e._pull_l)  # type: ignore[attr-defined]
    return c[3], c[4]


def _normalize_diff_role(pin: BoardPinV2) -> str:
    e = pin.electrical
    return _classify_elec(e._proto_u, e._role_l, e._dir_l, e._pull_l)[5]  # type: ignore[attr-defined]


def _check_bus_group_match(active_pins: Sequence[BoardPinV2]) -> bool:
    first_bg = active_pins[0].electrical.bus_group
    all_same = True
    for p in active_pins[1:]:
        if p.electrical.bus_group != first_bg:
            all_same = False
            break
    if all_same:
        return True
    first_pm = active_pins[0].electrical.pinmux_group
    if first_pm is None:
        return False
    for p in active_pins[1:]:
        if p.electrical.pinmux_group != first_pm:
            return False
    return True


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
    roles = [p.electrical._role_l for p in active_pins]  # type: ignore[attr-defined]

    if proto == "PWR":
        has_src_or_bidir = False
        sink_count = 0
        for r in roles:
            if r in ("source", "bidir_pwr", "pass_through"):
                has_src_or_bidir = True
                break
            if r == "sink":
                sink_count += 1
        if not has_src_or_bidir and sink_count >= 2:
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
        if len(roles) == 2:
            if (roles[0], roles[1]) not in _UART_PAIR_TUPLES:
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
            role_set = frozenset(roles)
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
        nset = set(normed)
        if nset == {"diff_p", "diff_n"}:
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
        elif len(nset) != 1 or normed[0] not in ("diff_p", "diff_n"):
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
