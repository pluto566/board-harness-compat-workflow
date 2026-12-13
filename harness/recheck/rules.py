"""Independent S0-S3 electrical, protocol, and mechanical audit rules (zero solver logic)."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    HarnessEndV2,
)


class RecheckErrorV2(RuntimeError):
    """Raised when candidate wiring, solver verdict, or certificate fails independent verification."""


_RC_SEV_ORDER = {"SAFE": 0, "S3": 1, "S2": 2, "S1": 3, "S0": 4}
_RC_DIFF_PROTOS = frozenset({"CAN", "RS485", "USB", "LVDS", "ETHERNET"})
_RC_DIFF_P = frozenset({"diff_p", "can_h", "canh", "d_p", "dp", "rs485_a", "a", "tx_p", "rx_p", "lvds_p"})
_RC_DIFF_N = frozenset({"diff_n", "can_l", "canl", "d_n", "dn", "rs485_b", "b", "tx_n", "rx_n", "lvds_n"})
_RC_PP_ROLES = frozenset({"tx", "out", "rts", "dtr", "mosi_out", "miso_out", "sclk_out", "cs_out", "pwm_out", "bidir_pp"})
_RC_SPI_BASE = frozenset({"mosi", "miso", "sclk", "cs"})
_RC_UART_PAIRS = frozenset({frozenset(("tx", "rx")), frozenset(("rts", "cts")), frozenset(("dtr", "dsr"))})
_RC_SHIELD = frozenset({"shield", "chassis_shield", "drain", "frame_gnd"})


def _rc_is_nc(pin: BoardPinV2) -> bool:
    return pin.electrical.protocol.strip().upper() == "NC" or pin.electrical.role.strip().lower() == "nc"


def _rc_is_pp_driver(pin: BoardPinV2) -> bool:
    proto = pin.electrical.protocol.strip().upper()
    if proto in ("PWR", "GND", "SHIELD", "NC", "I2C") or proto in _RC_DIFF_PROTOS:
        return False
    role = pin.electrical.role.strip().lower()
    direction = pin.electrical.direction.strip().lower()
    pull = (pin.electrical.pull_type or "").strip().lower()
    if pull == "open_drain" or role == "bidir_od":
        return False
    if role in _RC_PP_ROLES:
        return True
    if role in _RC_SPI_BASE and direction == "out":
        return True
    return direction == "out" and role not in (
        "rx", "in", "cts", "dsr", "mosi_in", "miso_in", "sclk_in", "cs_in", "pwm_in", "adc_in",
    )


def _rc_is_driver(pin: BoardPinV2) -> bool:
    proto = pin.electrical.protocol.strip().upper()
    role = pin.electrical.role.strip().lower()
    if proto == "PWR":
        return role in ("source", "bidir_pwr")
    if proto in ("GND", "SHIELD", "NC"):
        return False
    if proto == "I2C" or proto in _RC_DIFF_PROTOS:
        return True
    return (
        _rc_is_pp_driver(pin)
        or role in ("bidir_od", "bidir_pp")
        or pin.electrical.direction.strip().lower() in ("out", "bidir")
    )


def _rc_ov_exceeds(drv_mv: int, tol_mv: int) -> bool:
    """Negative rails compare magnitudes; other rails keep the signed comparison."""
    if drv_mv < 0 and tol_mv < 0:
        return abs(drv_mv) > abs(tol_mv)
    return drv_mv > tol_mv


def _rc_audit_merged_net(
    pins: Sequence[BoardPinV2],
    conds: Sequence[ConductorV2],
    *,
    board_id: str | None = None,
) -> list[CompatibilityFinding]:
    """Independently audit one Union-Find merged electrical component for S0..S2 violations."""
    if not pins:
        return []
    cavs = tuple(dict.fromkeys(p.cavity_id for p in pins))
    cids = tuple(dict.fromkeys(c.conductor_id for c in conds))
    nets = tuple(dict.fromkeys(p.net_name for p in pins))
    active = [p for p in pins if not _rc_is_nc(p)]
    ncs = [p for p in pins if _rc_is_nc(p)]
    if not active:
        return []
    out: list[CompatibilityFinding] = []
    if ncs:
        out.append(CompatibilityFinding("S2", "ACTIVE_TO_NC_MISMATCH", f"复核检出有源引脚误接 NC: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        return out
    if len(active) < 2:
        return []

    # S0 checks
    if len({p.electrical.isolation_domain for p in active}) > 1:
        out.append(CompatibilityFinding("S0", "ISOLATION_DOMAIN_SHORT", "复核检出跨隔离域短接",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    protos = {p.electrical.protocol.strip().upper() for p in active}
    if "PWR" in protos and "GND" in protos:
        out.append(CompatibilityFinding("S0", "PWR_GND_SHORT", f"复核检出电源-地短路: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if "PWR" in protos and "SHIELD" in protos:
        out.append(CompatibilityFinding("S0", "PWR_SHIELD_SHORT", "复核检出电源-屏蔽短路",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if "PWR" in protos and any(p.electrical.protocol.strip().upper() not in ("PWR", "GND", "SHIELD") for p in active):
        out.append(CompatibilityFinding("S0", "POWER_TO_SIGNAL_SHORT", f"复核检出电源短接信号脚: {list(nets)}",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    noms = [p.electrical.voltage_nom_mv for p in active if p.electrical.voltage_nom_mv is not None]
    if any(v < 0 for v in noms) and any(v > 0 for v in noms):
        out.append(CompatibilityFinding("S0", "REVERSE_POLARITY", "复核检出正负电压反极性直连",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    sources = [p for p in active if p.electrical.protocol.strip().upper() == "PWR" and p.electrical.role.strip().lower() == "source"]
    if len({(p.board_id, p.net_name) for p in sources}) > 1:
        out.append(CompatibilityFinding("S0", "POWER_SOURCE_CONTENTION", "复核检出多供电端直连对抗",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    drv_max_clean = [v for p in active if _rc_is_driver(p)
                     for v in (p.electrical.voltage_min_mv, p.electrical.voltage_nom_mv, p.electrical.voltage_max_mv)
                     if v is not None]
    tols = [p.electrical.max_tolerant_mv for p in active if p.electrical.max_tolerant_mv is not None and p.electrical.protocol.strip().upper() != "GND"]
    drv_worst = max(drv_max_clean, key=abs, default=None)
    overvoltage_hit = bool(drv_worst is not None and tols and any(_rc_ov_exceeds(drv_worst, t) for t in tols))
    if overvoltage_hit:
        tight_tol = min((t for t in tols if _rc_ov_exceeds(drv_worst, t)), key=abs)
        out.append(CompatibilityFinding("S0", "OVERVOLTAGE_INJECTION",
                                        f"复核检出超耐压注入: {drv_worst} mV > {tight_tol} mV",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    if protos == {"PWR"}:
        mins = [p.electrical.voltage_min_mv if p.electrical.voltage_min_mv is not None else p.electrical.voltage_nom_mv for p in active]
        maxs = [p.electrical.voltage_max_mv if p.electrical.voltage_max_mv is not None else p.electrical.voltage_nom_mv for p in active]
        mins_c = [v for v in mins if v is not None]
        maxs_c = [v for v in maxs if v is not None]
        if mins_c and maxs_c and max(mins_c) > min(maxs_c):
            out.append(CompatibilityFinding("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出电源电压域错配",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        else:
            for sp in [p for p in active if p.electrical.role.strip().lower() in ("source", "bidir_pwr")]:
                smin = sp.electrical.voltage_min_mv if sp.electrical.voltage_min_mv is not None else sp.electrical.voltage_nom_mv
                smax = sp.electrical.voltage_max_mv if sp.electrical.voltage_max_mv is not None else sp.electrical.voltage_nom_mv
                for kp in [p for p in active if p.electrical.role.strip().lower() == "sink"]:
                    kmin = kp.electrical.voltage_min_mv if kp.electrical.voltage_min_mv is not None else kp.electrical.voltage_nom_mv
                    kmax = kp.electrical.voltage_max_mv if kp.electrical.voltage_max_mv is not None else kp.electrical.voltage_nom_mv
                    if (smin is not None and kmin is not None and smin < kmin) or (smax is not None and kmax is not None and smax > kmax):
                        out.append(CompatibilityFinding("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出供电范围超出受电窗口",
                                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
                        break

    # S1 checks
    pp = [p for p in active if _rc_is_pp_driver(p)]
    if ("GND" in protos or "SHIELD" in protos) and pp:
        out.append(CompatibilityFinding("S1", "OUTPUT_TO_GND_SHORT", "复核检出推挽输出接地",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if len({(p.board_id, p.net_name) for p in pp}) > 1:
        out.append(CompatibilityFinding("S1", "PUSH_PULL_CONTENTION", "复核检出推挽输出互顶",
                                        board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    if len(protos) == 1 and not (protos & {"PWR", "GND", "SHIELD"}):
        dn = [p.electrical.voltage_nom_mv for p in active if _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rn = [p.electrical.voltage_nom_mv for p in active if not _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        if drv_worst is not None and any(
            p.electrical.max_tolerant_mv is None and p.electrical.voltage_nom_mv is not None
            and abs(p.electrical.voltage_nom_mv) < abs(drv_worst) for p in active if not _rc_is_driver(p)
        ):
            out.append(CompatibilityFinding("S1", "LOGIC_TOLERANCE_UNKNOWN", "复核检出逻辑电平超过标称值且耐压未知",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        under_voltage_hit = bool(dn and rn and min(dn) < max(rn))
        if under_voltage_hit:
            out.append(CompatibilityFinding("S1", "LOGIC_LEVEL_MISMATCH", "复核检出逻辑驱动电平不足",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        all_noms = [p.electrical.voltage_nom_mv for p in active if p.electrical.voltage_nom_mv is not None]
        if (len([p for p in active if _rc_is_driver(p)]) >= 2 and all_noms
                and min(all_noms) < max(all_noms) and not overvoltage_hit and not under_voltage_hit):
            out.append(CompatibilityFinding("S1", "LOGIC_LEVEL_MISMATCH", "复核检出同协议多驱动电平冲突",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    # S2 protocol checks
    if len(protos) > 1:
        pms = [p.electrical.pinmux_group for p in active]
        if not (all(pm is not None for pm in pms) and len(set(pms)) == 1):
            out.append(CompatibilityFinding("S2", "PROTOCOL_MISMATCH", f"复核检出协议错配: {sorted(protos)}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        return out

    proto = next(iter(protos))
    if proto not in ("PWR", "GND", "SHIELD"):
        groups = {p.electrical.bus_group for p in active}
        pms = [p.electrical.pinmux_group for p in active]
        if len(groups) > 1 and not (all(pm is not None for pm in pms) and len(set(pms)) == 1):
            out.append(CompatibilityFinding("S2", "BUS_GROUP_MISMATCH", f"复核检出总线分组错位: {sorted(groups)}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))

    roles = [p.electrical.role.strip().lower() for p in active]
    if proto == "PWR":
        if not any(r in ("source", "bidir_pwr", "pass_through") for r in roles) and roles.count("sink") >= 2:
            out.append(CompatibilityFinding("S2", "POWER_NO_SOURCE", "复核检出电源缺少供电端",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "GND":
        if any(r != "gnd" for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 GND 角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "SHIELD":
        if any(r not in _RC_SHIELD for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SHIELD 角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "UART":
        if frozenset(roles) not in _RC_UART_PAIRS:
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 UART 角色不互补: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "SPI":
        parsed: list[tuple[str, str]] = []
        for p in active:
            r, d = p.electrical.role.strip().lower(), p.electrical.direction.strip().lower()
            fn = r
            for base in _RC_SPI_BASE:
                if r == base:
                    fn = base
                    break
                if r in (f"{base}_out", f"{base}_master"):
                    fn, d = base, "out"
                    break
                if r in (f"{base}_in", f"{base}_slave"):
                    fn, d = base, "in"
                    break
            parsed.append((fn, d))
        funcs = {fn for fn, _ in parsed}
        dirs = [d for _, d in parsed]
        if len(funcs) != 1 or not funcs.issubset(_RC_SPI_BASE) or (all(d in ("out", "in") for d in dirs) and ("out" not in dirs or "in" not in dirs)):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SPI 错配: {parsed}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto == "I2C":
        if len(set(roles)) != 1 or any(r not in ("sda", "scl", "bidir_od") for r in roles):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 I2C 错配: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    elif proto in _RC_DIFF_PROTOS:
        normed = ["diff_p" if r in _RC_DIFF_P else ("diff_n" if r in _RC_DIFF_N else r) for r in roles]
        if set(normed) == {"diff_p", "diff_n"}:
            out.append(CompatibilityFinding("S2", "DIFF_POLARITY_REVERSED", f"复核检出差分极性反接: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        elif len(set(normed)) != 1 or normed[0] not in ("diff_p", "diff_n"):
            out.append(CompatibilityFinding("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出差分角色不符: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    else:
        al = {p.electrical.active_low for p in active if p.electrical.active_low is not None}
        if len(al) > 1:
            out.append(CompatibilityFinding("S2", "ACTIVE_POLARITY_MISMATCH", "复核检出有效电平极性冲突",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
        if not any(_rc_is_driver(p) for p in active):
            out.append(CompatibilityFinding("S2", "UNDRIVEN_INPUT_PAIR", f"复核检出无驱动输入对: {roles}",
                                            board_id=board_id, cavity_ids=cavs, conductor_ids=cids, net_names=nets))
    return out


def _rc_check_mechanical(
    harness_end: HarnessEndV2,
    board_conn: BoardConnectorV2,
    catalog: dict[str, ConnectorSpec],
) -> list[CompatibilityFinding]:
    out: list[CompatibilityFinding] = []
    hspec = catalog.get(harness_end.housing_part)
    bspec = catalog.get(board_conn.part_number)
    if bspec is None:
        out.append(CompatibilityFinding("S3", "UNKNOWN_HEADER", "复核无法查到板端连接器规格",
                                        board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    if hspec is None:
        out.append(CompatibilityFinding("S3", "UNKNOWN_HOUSING", "复核无法查到线束胶壳规格",
                                        board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    if hspec and harness_end.circuits not in (0, hspec.circuits):
        out.append(CompatibilityFinding("S3", "CIRCUIT_COUNT_MISMATCH", "复核检出线束声明孔数与胶壳规格冲突",
                                        board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    for part in (bspec, hspec):
        if not part:
            continue
        if (part.rated_current_ma is None or part.rated_voltage_mv is None
                or any(c.rated_current_ma is None and not c.mechanical_only for c in part.cavities)):
            out.append(CompatibilityFinding("S3", "CONNECTOR_RATING_UNKNOWN", f"复核缺少 {part.part_number} 的额定资料",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        if part.rated_voltage_mv is None:
            continue
        for pin in board_conn.pins:
            voltages = (pin.electrical.voltage_nom_mv, pin.electrical.voltage_min_mv, pin.electrical.voltage_max_mv)
            if any(abs(v) > part.rated_voltage_mv for v in voltages if v is not None):
                out.append(CompatibilityFinding("S1", "CONNECTOR_VOLTAGE_EXCEEDED",
                                                f"复核检出 {pin.net_name} 超过 {part.part_number} 额定电压",
                                                board_id=board_conn.board_id, cavity_ids=(pin.cavity_id,)))
    if hspec is not None and bspec is not None:
        mated = (
            hspec.part_number in bspec.mating_parts
            or bspec.part_number in hspec.mating_parts
            or (hspec.series == bspec.series and hspec.circuits == bspec.circuits and hspec.gender != bspec.gender)
        )
        if not mated:
            out.append(CompatibilityFinding("S3", "CONNECTOR_SERIES_MISMATCH",
                                            f"复核检出胶壳 {hspec.part_number} 与板端 {bspec.part_number} 不配对",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        if hspec.circuits != bspec.circuits:
            out.append(CompatibilityFinding("S3", "CIRCUIT_COUNT_MISMATCH",
                                            f"复核检出孔数不匹配: {hspec.circuits} vs {bspec.circuits}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        hk = harness_end.keying_code or hspec.keying.keying_code
        bk = bspec.keying.keying_code
        if hk and bk and hk != bk:
            out.append(CompatibilityFinding("S3", "KEYING_MISMATCH",
                                            f"复核检出键位不匹配: {hk} vs {bk}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    elif harness_end.circuits > 0:
        expected_c = bspec.circuits if bspec is not None else len(board_conn.pins)
        if expected_c and harness_end.circuits != expected_c:
            out.append(CompatibilityFinding("S3", "CIRCUIT_COUNT_MISMATCH",
                                            f"复核检出孔数不匹配: {harness_end.circuits} vs {expected_c}",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
    return out


def _rc_max_sev(findings: Sequence[CompatibilityFinding]) -> str:
    best = "SAFE"
    best_r = 0
    for f in findings:
        r = _RC_SEV_ORDER.get(f.severity, 0)
        if r > best_r:
            best, best_r = f.severity, r
    return best


def _rc_hazard_class(sev: str) -> str:
    return {
        "SAFE": "SAFE_COMPAT",
        "S0": "CRITICAL_POWER_HAZARD",
        "S1": "SIGNAL_CONTENTION",
        "S2": "NO_COMM",
        "S3": "MECHANICAL_INCOMPATIBLE",
    }[sev]


def _rc_pin_matches_signals(pin: BoardPinV2, signals: frozenset[str]) -> bool:
    if not signals:
        return False
    up = {s.upper() for s in signals}
    return (
        pin.electrical.protocol.upper() in up
        or (bool(pin.electrical.signal_name) and pin.electrical.signal_name.upper() in up)
        or pin.electrical.bus_group.upper() in up
    )


def _rc_pair_ok(
    hp: BoardPinV2,
    target_conns: Sequence[BoardConnectorV2],
    target_cav: str,
    cond: ConductorV2,
    host_spec: ConnectorSpec | None,
    catalog: dict[str, ConnectorSpec],
) -> bool:
    h_cs = host_spec.cavity_map().get(hp.cavity_id) if host_spec is not None else None
    if h_cs is not None and h_cs.min_awg <= h_cs.max_awg and not (h_cs.min_awg <= cond.awg <= h_cs.max_awg):
        return False
    he = hp.electrical
    h_proto = he.protocol.strip().upper()
    h_nc = _rc_is_nc(hp)
    for tc in target_conns:
        tp = tc.pin_by_cavity(target_cav)
        if tp is None:
            if not h_nc:
                return False
            continue
        te = tp.electrical
        t_proto = te.protocol.strip().upper()
        t_nc = _rc_is_nc(tp)
        if h_nc != t_nc:
            return False
        if not h_nc:
            if he.isolation_domain != te.isolation_domain:
                return False
            mux = he.pinmux_group is not None and he.pinmux_group == te.pinmux_group
            if h_proto != t_proto and not mux:
                return False
            if h_proto not in ("PWR", "GND", "SHIELD") and he.bus_group != te.bus_group and not mux:
                return False
        t_spec = catalog.get(tc.part_number)
        t_cs = t_spec.cavity_map().get(target_cav) if t_spec is not None else None
        if t_cs is not None and t_cs.min_awg <= t_cs.max_awg and not (t_cs.min_awg <= cond.awg <= t_cs.max_awg):
            return False
        if _rc_audit_merged_net((hp, tp), (cond,), board_id=tc.board_id):
            return False
    return True
