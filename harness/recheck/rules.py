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
from .pair_rules import (
    _RC_DIFF_N,
    _RC_DIFF_P,
    _RC_DIFF_PROTOS,
    _RC_I2C_ROLES,
    _RC_SHIELD,
    _RC_SPI_BASE,
    _RC_UART_PAIRS,
    _rc_classify_elec,
    _rc_definite_pair_conflict,
    _rc_ov_exceeds,
    _rc_pair_compat_bool as _rc_pair_compat_bool_impl,
)


class RecheckErrorV2(RuntimeError):
    """Raised when candidate wiring, solver verdict, or certificate fails independent verification."""


_RC_SEV_ORDER = {"SAFE": 0, "S3": 1, "S2": 2, "S1": 3, "S0": 4}
_RC_HAZARD_MAP = {
    "SAFE": "SAFE_COMPAT",
    "S0": "CRITICAL_POWER_HAZARD",
    "S1": "SIGNAL_CONTENTION",
    "S2": "NO_COMM",
    "S3": "MECHANICAL_INCOMPATIBLE",
}


def _rc_is_nc(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return e._proto_u == "NC" or e._role_l == "nc"  # type: ignore[attr-defined]


def _rc_is_pp_driver(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return _rc_classify_elec(e._proto_u, e._role_l, e._dir_l, e._pull_l)[1]  # type: ignore[attr-defined]


def _rc_is_driver(pin: BoardPinV2) -> bool:
    e = pin.electrical
    return _rc_classify_elec(e._proto_u, e._role_l, e._dir_l, e._pull_l)[2]  # type: ignore[attr-defined]


def _rc_pair_compat_bool(pin_a: BoardPinV2, pin_b: BoardPinV2) -> bool:
    return _rc_pair_compat_bool_impl(pin_a, pin_b, _rc_audit_merged_net_full)


def _rc_audit_merged_net_full(
    pins: Sequence[BoardPinV2],
    conds: Sequence[ConductorV2],
    board_id: str | None,
) -> list[CompatibilityFinding]:
    active: list[BoardPinV2] = []
    ncs: list[BoardPinV2] = []
    for p in pins:
        if _rc_is_nc(p):
            ncs.append(p)
        else:
            active.append(p)
    if not active:
        return []

    cavs: tuple[str, ...] | None = None
    cids: tuple[str, ...] | None = None
    nets: tuple[str, ...] | None = None

    def _meta() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        nonlocal cavs, cids, nets
        if cavs is None:
            cavs = tuple(dict.fromkeys(p.cavity_id for p in pins))
            cids = tuple(dict.fromkeys(c.conductor_id for c in conds))
            nets = tuple(dict.fromkeys(p.net_name for p in pins))
        assert cids is not None and nets is not None
        return cavs, cids, nets

    out: list[CompatibilityFinding] = []

    def _add(sev: str, code: str, msg: str) -> None:
        mc, mci, mn = _meta()
        out.append(CompatibilityFinding(sev, code, msg, board_id=board_id, cavity_ids=mc, conductor_ids=mci, net_names=mn))

    if ncs:
        _, _, mn = _meta()
        _add("S2", "ACTIVE_TO_NC_MISMATCH", f"复核检出有源引脚误接 NC: {list(mn)}")
        return out
    if len(active) < 2:
        return []

    # S0 checks
    first_iso = active[0].electrical.isolation_domain
    if any(p.electrical.isolation_domain != first_iso for p in active[1:]):
        _add("S0", "ISOLATION_DOMAIN_SHORT", "复核检出跨隔离域短接")
    protos = {p.electrical._proto_u for p in active}  # type: ignore[attr-defined]
    if "PWR" in protos and "GND" in protos:
        _, _, mn = _meta()
        _add("S0", "PWR_GND_SHORT", f"复核检出电源-地短路: {list(mn)}")
    if "PWR" in protos and "SHIELD" in protos:
        _add("S0", "PWR_SHIELD_SHORT", "复核检出电源-屏蔽短路")
    if "PWR" in protos and any(p.electrical._proto_u not in ("PWR", "GND", "SHIELD") for p in active):  # type: ignore[attr-defined]
        _, _, mn = _meta()
        _add("S0", "POWER_TO_SIGNAL_SHORT", f"复核检出电源短接信号脚: {list(mn)}")
    noms = [p.electrical.voltage_nom_mv for p in active if p.electrical.voltage_nom_mv is not None]
    if noms and any(v < 0 for v in noms) and any(v > 0 for v in noms):
        _add("S0", "REVERSE_POLARITY", "复核检出正负电压反极性直连")
    if "PWR" in protos:
        sources = [p for p in active if p.electrical._proto_u == "PWR" and p.electrical._role_l == "source"]  # type: ignore[attr-defined]
        if len(sources) > 1 and len({(p.board_id, p.net_name) for p in sources}) > 1:
            _add("S0", "POWER_SOURCE_CONTENTION", "复核检出多供电端直连对抗")

    drv_max_clean = [
        v for p in active if _rc_is_driver(p)
        for v in (p.electrical.voltage_min_mv, p.electrical.voltage_nom_mv, p.electrical.voltage_max_mv)
        if v is not None
    ]
    tols = [p.electrical.max_tolerant_mv for p in active if p.electrical.max_tolerant_mv is not None and p.electrical._proto_u != "GND"]  # type: ignore[attr-defined]
    drv_worst = max(drv_max_clean, key=abs, default=None)
    limits = set(tols)
    violation = min(
        ((t, v) for v in set(drv_max_clean) for t in limits if _rc_ov_exceeds(v, t)),
        key=lambda pair: (abs(pair[0]), -abs(pair[1]), pair),
        default=None,
    )
    overvoltage_hit = violation is not None
    if violation is not None:
        limit, drive = violation
        _add("S0", "OVERVOLTAGE_INJECTION", f"复核检出超耐压注入: {drive} mV 不符合耐压 {limit} mV")

    if protos == {"PWR"}:
        mins_c = [v for p in active if (v := (p.electrical.voltage_min_mv if p.electrical.voltage_min_mv is not None else p.electrical.voltage_nom_mv)) is not None]
        maxs_c = [v for p in active if (v := (p.electrical.voltage_max_mv if p.electrical.voltage_max_mv is not None else p.electrical.voltage_nom_mv)) is not None]
        if mins_c and maxs_c and max(mins_c) > min(maxs_c):
            _add("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出电源电压域错配")
        else:
            snks = [p for p in active if p.electrical._role_l == "sink"]  # type: ignore[attr-defined]
            for sp in active:
                if sp.electrical._role_l not in ("source", "bidir_pwr"):  # type: ignore[attr-defined]
                    continue
                smin = sp.electrical.voltage_min_mv if sp.electrical.voltage_min_mv is not None else sp.electrical.voltage_nom_mv
                smax = sp.electrical.voltage_max_mv if sp.electrical.voltage_max_mv is not None else sp.electrical.voltage_nom_mv
                for kp in snks:
                    kmin = kp.electrical.voltage_min_mv if kp.electrical.voltage_min_mv is not None else kp.electrical.voltage_nom_mv
                    kmax = kp.electrical.voltage_max_mv if kp.electrical.voltage_max_mv is not None else kp.electrical.voltage_nom_mv
                    if (smin is not None and kmin is not None and smin < kmin) or (smax is not None and kmax is not None and smax > kmax):
                        _add("S0", "VOLTAGE_DOMAIN_MISMATCH", "复核检出供电范围超出受电窗口")
                        break

    # S1 checks
    pp = [p for p in active if _rc_is_pp_driver(p)]
    if ("GND" in protos or "SHIELD" in protos) and pp:
        _add("S1", "OUTPUT_TO_GND_SHORT", "复核检出推挽输出接地")
    if len(pp) > 1 and len({(p.board_id, p.net_name) for p in pp}) > 1:
        _add("S1", "PUSH_PULL_CONTENTION", "复核检出推挽输出互顶")
    if len(protos) == 1 and not (protos & {"PWR", "GND", "SHIELD"}):
        dn = [p.electrical.voltage_nom_mv for p in active if _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        rn = [p.electrical.voltage_nom_mv for p in active if not _rc_is_driver(p) and p.electrical.voltage_nom_mv is not None]
        if drv_worst is not None and any(
            p.electrical.max_tolerant_mv is None and p.electrical.voltage_nom_mv is not None
            and abs(p.electrical.voltage_nom_mv) < abs(drv_worst) for p in active if not _rc_is_driver(p)
        ):
            _add("S1", "LOGIC_TOLERANCE_UNKNOWN", "复核检出逻辑电平超过标称值且耐压未知")
        under_voltage_hit = bool(dn and rn and min(map(abs, dn)) < max(map(abs, rn)))
        if under_voltage_hit:
            _add("S1", "LOGIC_LEVEL_MISMATCH", "复核检出逻辑驱动电平不足")
        if (not overvoltage_hit and not under_voltage_hit and noms and min(noms) < max(noms)
                and sum(1 for p in active if _rc_is_driver(p)) >= 2):
            _add("S1", "LOGIC_LEVEL_MISMATCH", "复核检出同协议多驱动电平冲突")

    # S2 protocol checks
    if len(protos) > 1:
        first_pm = active[0].electrical.pinmux_group
        if first_pm is None or any(p.electrical.pinmux_group != first_pm for p in active[1:]):
            _add("S2", "PROTOCOL_MISMATCH", f"复核检出协议错配: {sorted(protos)}")
        return out

    proto = next(iter(protos))
    if proto not in ("PWR", "GND", "SHIELD"):
        first_bg = active[0].electrical.bus_group
        if any(p.electrical.bus_group != first_bg for p in active[1:]):
            first_pm = active[0].electrical.pinmux_group
            if first_pm is None or any(p.electrical.pinmux_group != first_pm for p in active[1:]):
                _add("S2", "BUS_GROUP_MISMATCH", f"复核检出总线分组错位: {sorted({p.electrical.bus_group for p in active})}")

    roles = [p.electrical._role_l for p in active]  # type: ignore[attr-defined]
    if proto == "PWR":
        if not any(r in ("source", "bidir_pwr", "pass_through") for r in roles) and roles.count("sink") >= 2:
            _add("S2", "POWER_NO_SOURCE", "复核检出电源缺少供电端")
    elif proto == "GND":
        if any(r != "gnd" for r in roles):
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 GND 角色不符: {roles}")
    elif proto == "SHIELD":
        if any(r not in _RC_SHIELD for r in roles):
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SHIELD 角色不符: {roles}")
    elif proto == "UART":
        if frozenset(roles) not in _RC_UART_PAIRS:
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 UART 角色不互补: {roles}")
    elif proto == "SPI":
        parsed = [_rc_classify_elec("SPI", p.electrical._role_l, p.electrical._dir_l, p.electrical._pull_l)[3:5] for p in active]  # type: ignore[attr-defined]
        funcs = {fn for fn, _ in parsed}
        dirs = [d for _, d in parsed]
        if len(funcs) != 1 or not funcs.issubset(_RC_SPI_BASE) or (all(d in ("out", "in") for d in dirs) and ("out" not in dirs or "in" not in dirs)):
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 SPI 错配: {parsed}")
    elif proto == "I2C":
        if len(set(roles)) != 1 or any(r not in _RC_I2C_ROLES for r in roles):
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出 I2C 错配: {roles}")
    elif proto in _RC_DIFF_PROTOS:
        normed = ["diff_p" if r in _RC_DIFF_P else ("diff_n" if r in _RC_DIFF_N else r) for r in roles]
        nset = set(normed)
        if nset == {"diff_p", "diff_n"}:
            _add("S2", "DIFF_POLARITY_REVERSED", f"复核检出差分极性反接: {roles}")
        elif len(nset) != 1 or normed[0] not in ("diff_p", "diff_n"):
            _add("S2", "PROTOCOL_ROLE_MISMATCH", f"复核检出差分角色不符: {roles}")
    else:
        al = {p.electrical.active_low for p in active if p.electrical.active_low is not None}
        if len(al) > 1:
            _add("S2", "ACTIVE_POLARITY_MISMATCH", "复核检出有效电平极性冲突")
        if not any(_rc_is_driver(p) for p in active):
            _add("S2", "UNDRIVEN_INPUT_PAIR", f"复核检出无驱动输入对: {roles}")
    return out


def _rc_audit_merged_net(
    pins: Sequence[BoardPinV2],
    conds: Sequence[ConductorV2],
    *,
    board_id: str | None = None,
) -> list[CompatibilityFinding]:
    """Independently audit one Union-Find merged electrical component for S0..S2 violations."""
    n = len(pins)
    if n == 0:
        return []
    if n == 2 and _rc_pair_compat_bool(pins[0], pins[1]):
        return []
    return _rc_audit_merged_net_full(pins, conds, board_id)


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
        rated_v = part.rated_voltage_mv
        if part.rated_current_ma is None or rated_v is None or part._unrated_cavities:  # type: ignore[attr-defined]
            out.append(CompatibilityFinding("S3", "CONNECTOR_RATING_UNKNOWN", f"复核缺少 {part.part_number} 的额定资料",
                                            board_id=board_conn.board_id, connector_ref=board_conn.connector_ref))
        if rated_v is None:
            continue
        for pin in board_conn.pins:
            e = pin.electrical
            if (
                (e.voltage_nom_mv is not None and abs(e.voltage_nom_mv) > rated_v)
                or (e.voltage_min_mv is not None and abs(e.voltage_min_mv) > rated_v)
                or (e.voltage_max_mv is not None and abs(e.voltage_max_mv) > rated_v)
            ):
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
            out.append(CompatibilityFinding("S3", "KEYING_MISMATCH", f"复核检出键位不匹配: {hk} vs {bk}",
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
    return _RC_HAZARD_MAP[sev]


def _rc_pin_matches_signals(pin: BoardPinV2, signals: frozenset[str]) -> bool:
    if not signals:
        return False
    up = {s.upper() for s in signals}
    e = pin.electrical
    return (
        e._proto_u in up  # type: ignore[attr-defined]
        or (bool(e.signal_name) and e.signal_name.upper() in up)
        or e.bus_group.upper() in up
    )


def _rc_pair_ok(
    hp: BoardPinV2,
    target_conns: Sequence[BoardConnectorV2],
    target_cav: str,
    cond: ConductorV2,
    host_spec: ConnectorSpec | None,
    catalog: dict[str, ConnectorSpec],
) -> bool:
    h_cs = host_spec.cavity_by_id(hp.cavity_id) if host_spec is not None else None
    awg = cond.awg
    if h_cs is not None and h_cs.min_awg <= h_cs.max_awg and not (h_cs.min_awg <= awg <= h_cs.max_awg):
        return False
    h_nc = _rc_is_nc(hp)
    for tc in target_conns:
        tp = tc.pin_by_cavity(target_cav)
        if tp is None:
            if not h_nc:
                return False
            continue
        t_spec = catalog.get(tc.part_number)
        t_cs = t_spec.cavity_by_id(target_cav) if t_spec is not None else None
        if t_cs is not None and t_cs.min_awg <= t_cs.max_awg and not (t_cs.min_awg <= awg <= t_cs.max_awg):
            return False
        if not _rc_pair_compat_bool(hp, tp):
            return False
    return True
