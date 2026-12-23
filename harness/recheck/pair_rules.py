"""Independent fast pairwise electrical/protocol rules for recheck (zero solver imports)."""

from __future__ import annotations

from functools import lru_cache

from ..contracts import BoardPinV2

_RC_DIFF_PROTOS = frozenset({"CAN", "RS485", "USB", "LVDS", "ETHERNET"})
_RC_DIFF_P = frozenset({"diff_p", "can_h", "canh", "d_p", "dp", "rs485_a", "a", "tx_p", "rx_p", "lvds_p"})
_RC_DIFF_N = frozenset({"diff_n", "can_l", "canl", "d_n", "dn", "rs485_b", "b", "tx_n", "rx_n", "lvds_n"})
_RC_PP_ROLES = frozenset({"tx", "push_pull_out", "out", "rts", "dtr", "mosi_out", "miso_out", "sclk_out", "cs_out", "pwm_out", "bidir_pp"})
_RC_PASSIVE_IN = frozenset({"rx", "in", "cts", "dsr", "mosi_in", "miso_in", "sclk_in", "cs_in", "pwm_in", "adc_in"})
_RC_SPI_BASE = frozenset({"mosi", "miso", "sclk", "cs"})
_RC_I2C_ROLES = frozenset({"sda", "scl", "bidir_od"})
_RC_UART_PAIRS = frozenset({frozenset(("tx", "rx")), frozenset(("rts", "cts")), frozenset(("dtr", "dsr"))})
_RC_UART_TUPLES = frozenset({("tx", "rx"), ("rx", "tx"), ("rts", "cts"), ("cts", "rts"), ("dtr", "dsr"), ("dsr", "dtr")})
_RC_SHIELD = frozenset({"shield", "chassis_shield", "drain", "frame_gnd"})


@lru_cache(maxsize=2048)
def _rc_classify_elec(proto: str, role: str, direction: str, pull: str) -> tuple[bool, bool, bool, str, str, str]:
    is_nc = proto == "NC" or role == "nc"
    if proto in ("PWR", "GND", "SHIELD", "NC", "I2C") or proto in _RC_DIFF_PROTOS:
        is_pp = False
    elif pull == "open_drain" or role == "bidir_od":
        is_pp = False
    elif role in _RC_PP_ROLES or (role in _RC_SPI_BASE and direction == "out"):
        is_pp = True
    else:
        is_pp = direction == "out" and role not in _RC_PASSIVE_IN

    if proto == "PWR":
        is_drv = role in ("source", "bidir_pwr")
    elif proto in ("GND", "SHIELD", "NC"):
        is_drv = False
    elif proto == "I2C" or proto in _RC_DIFF_PROTOS or is_pp:
        is_drv = True
    else:
        is_drv = role in ("bidir_od", "bidir_pp") or direction in ("out", "bidir")

    spi_fn, spi_dir = role, direction
    if proto == "SPI":
        for base in _RC_SPI_BASE:
            if role == base:
                spi_fn = base
                break
            if role in (f"{base}_out", f"{base}_master"):
                spi_fn, spi_dir = base, "out"
                break
            if role in (f"{base}_in", f"{base}_slave"):
                spi_fn, spi_dir = base, "in"
                break

    diff_r = "diff_p" if role in _RC_DIFF_P else ("diff_n" if role in _RC_DIFF_N else role)
    return is_nc, is_pp, is_drv, spi_fn, spi_dir, diff_r


def _rc_ov_exceeds(drv_mv: int, tol_mv: int) -> bool:
    """Check signed tolerance independently, including reversed injection."""
    if tol_mv > 0:
        return not 0 <= drv_mv <= tol_mv
    if tol_mv < 0:
        return not tol_mv <= drv_mv < 0
    return drv_mv > 0


def _rc_pin_peak_mv(pin: BoardPinV2) -> int | None:
    e = pin.electrical
    best = e.voltage_min_mv
    v = e.voltage_nom_mv
    if v is not None and (best is None or abs(v) > abs(best)):
        best = v
    v = e.voltage_max_mv
    if v is not None and (best is None or abs(v) > abs(best)):
        best = v
    return best


def _rc_pair_compat_bool(pin_a: BoardPinV2, pin_b: BoardPinV2, full_audit_fn) -> bool:
    """Allocation-free independent boolean check identical to not _rc_audit_merged_net((pin_a, pin_b), ())."""
    e1, e2 = pin_a.electrical, pin_b.electrical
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
        return not full_audit_fn((pin_a, pin_b), (), None)

    v1, v2 = e1.voltage_nom_mv, e2.voltage_nom_mv
    if v1 is not None and v2 is not None and ((v1 < 0 < v2) or (v2 < 0 < v1)):
        return False
    if p1 == "GND":
        return r1 == "gnd" and r2 == "gnd"
    if p1 == "SHIELD":
        return r1 in _RC_SHIELD and r2 in _RC_SHIELD

    _, pp1, drv1, sf1, sd1, df1 = _rc_classify_elec(p1, r1, e1._dir_l, e1._pull_l)  # type: ignore[attr-defined]
    _, pp2, drv2, sf2, sd2, df2 = _rc_classify_elec(p2, r2, e2._dir_l, e2._pull_l)  # type: ignore[attr-defined]

    # A single absolute peak is insufficient for signed or bipolar drivers.
    if (drv1 and ((e1.voltage_min_mv or 0) < 0 or (v1 or 0) < 0 or (e1.voltage_max_mv or 0) < 0)
            or drv2 and ((e2.voltage_min_mv or 0) < 0 or (v2 or 0) < 0 or (e2.voltage_max_mv or 0) < 0)):
        return not full_audit_fn((pin_a, pin_b), (), None)

    dm1 = _rc_pin_peak_mv(pin_a) if drv1 else None
    dm2 = _rc_pin_peak_mv(pin_b) if drv2 else None
    drv_worst = dm1 if dm2 is None else (dm2 if dm1 is None else (dm1 if abs(dm1) >= abs(dm2) else dm2))
    if drv_worst is not None:
        if e1.max_tolerant_mv is not None and _rc_ov_exceeds(drv_worst, e1.max_tolerant_mv):
            return False
        if e2.max_tolerant_mv is not None and _rc_ov_exceeds(drv_worst, e2.max_tolerant_mv):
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
    if drv_worst is not None:
        aw = abs(drv_worst)
        if not drv1 and e1.max_tolerant_mv is None and v1 is not None and abs(v1) < aw:
            return False
        if not drv2 and e2.max_tolerant_mv is None and v2 is not None and abs(v2) < aw:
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
        return (r1, r2) in _RC_UART_TUPLES
    if p1 == "SPI":
        if sf1 != sf2 or sf1 not in _RC_SPI_BASE:
            return False
        return not (sd1 in ("out", "in") and sd2 in ("out", "in") and sd1 == sd2)
    if p1 == "I2C":
        return r1 == r2 and r1 in _RC_I2C_ROLES
    if p1 in _RC_DIFF_PROTOS:
        return df1 == df2 and df1 in ("diff_p", "diff_n")
    if e1.active_low is not None and e2.active_low is not None and e1.active_low != e2.active_low:
        return False
    return drv1 or drv2


def _rc_definite_pair_conflict(pin_a: BoardPinV2, pin_b: BoardPinV2) -> bool:
    """True only if (pin_a, pin_b) triggers a strictly monotonic definite non-unverified_spec finding."""
    e1, e2 = pin_a.electrical, pin_b.electrical
    p1: str = e1._proto_u  # type: ignore[attr-defined]
    r1: str = e1._role_l  # type: ignore[attr-defined]
    p2: str = e2._proto_u  # type: ignore[attr-defined]
    r2: str = e2._role_l  # type: ignore[attr-defined]
    nc1, nc2 = (p1 == "NC" or r1 == "nc"), (p2 == "NC" or r2 == "nc")
    if nc1 or nc2:
        return nc1 != nc2
    if e1.isolation_domain != e2.isolation_domain:
        return True
    if e1.pinmux_group is not None and e1.pinmux_group == e2.pinmux_group:
        return False
    if p1 != p2:
        return True
    v1, v2 = e1.voltage_nom_mv, e2.voltage_nom_mv
    if v1 is not None and v2 is not None and ((v1 < 0 < v2) or (v2 < 0 < v1)):
        return True
    if p1 == "GND":
        return r1 != "gnd" or r2 != "gnd"
    if p1 == "SHIELD":
        return r1 not in _RC_SHIELD or r2 not in _RC_SHIELD
    if p1 == "PWR":
        return r1 == "source" and r2 == "source" and (pin_a.board_id, pin_a.net_name) != (pin_b.board_id, pin_b.net_name)
    _, pp1, _, sf1, _, df1 = _rc_classify_elec(p1, r1, e1._dir_l, e1._pull_l)  # type: ignore[attr-defined]
    _, pp2, _, sf2, _, df2 = _rc_classify_elec(p2, r2, e2._dir_l, e2._pull_l)  # type: ignore[attr-defined]
    if pp1 and pp2 and (pin_a.board_id, pin_a.net_name) != (pin_b.board_id, pin_b.net_name):
        return True
    if e1.bus_group != e2.bus_group:
        return True
    if p1 == "UART":
        return r1 != r2 and (r1, r2) not in _RC_UART_TUPLES
    if p1 == "SPI":
        return sf1 != sf2 or sf1 not in _RC_SPI_BASE
    if p1 == "I2C":
        return r1 != r2 or r1 not in _RC_I2C_ROLES
    if p1 in _RC_DIFF_PROTOS:
        return df1 != df2 or df1 not in ("diff_p", "diff_n")
    return False
