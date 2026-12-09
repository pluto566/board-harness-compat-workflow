"""Deterministic signal/power protocol & role inference with IC KB and sanitized LLM hook."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..adapters.base import ParsedBoardGraph
from ..adapters.parsers import _GND_NET_RE, _NC_NET_RE, _SHIELD_NET_RE, is_anonymous_eda_net
from ..io_utils import is_exact_int
from .role_ic_kb import match_peer_ic_pins, summarize_ic_voltage_hint

LLM_DRAFT_TAG = "[LLM草案-待人工核对]"

_SEP = r"(?:^|[^A-Z0-9])"
_END = r"(?:$|[^A-Z0-9])"

_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("CAN", "can_h", re.compile(rf"{_SEP}(?:CAN\d*[_-]?(?:H|HIGH)|CANH\d*){_END}", re.IGNORECASE)),
    ("CAN", "can_l", re.compile(rf"{_SEP}(?:CAN\d*[_-]?(?:L|LOW)|CANL\d*){_END}", re.IGNORECASE)),
    ("RS485", "a", re.compile(rf"{_SEP}(?:RS)?485[_-]?A{_END}", re.IGNORECASE)),
    ("RS485", "b", re.compile(rf"{_SEP}(?:RS)?485[_-]?B{_END}", re.IGNORECASE)),
    ("USB", "dp", re.compile(rf"{_SEP}(?:USB\d*[_-]?)?(?:DP|D_P|D\+)(?:$|[^A-Z0-9+])", re.IGNORECASE)),
    ("USB", "dn", re.compile(rf"{_SEP}(?:USB\d*[_-]?)?(?:DM|DN|D_M|D_N|D-)(?:$|[^A-Z0-9-])", re.IGNORECASE)),
    ("SWD", "swdio", re.compile(rf"{_SEP}SWDIO{_END}", re.IGNORECASE)),
    ("SWD", "swclk", re.compile(rf"{_SEP}SWCLK{_END}", re.IGNORECASE)),
    ("SWD", "swo", re.compile(rf"{_SEP}SWO{_END}", re.IGNORECASE)),
    ("I2C", "sda", re.compile(rf"{_SEP}(?:I2C\d*[_-]?)?SDA\d*{_END}", re.IGNORECASE)),
    ("I2C", "scl", re.compile(rf"{_SEP}(?:I2C\d*[_-]?)?SCL\d*{_END}", re.IGNORECASE)),
    ("SPI", "mosi", re.compile(rf"{_SEP}(?:SPI\d*[_-]?)?(?:MOSI|SPI\d*[_-]?SDI){_END}", re.IGNORECASE)),
    ("SPI", "miso", re.compile(rf"{_SEP}(?:SPI\d*[_-]?)?(?:MISO|SPI\d*[_-]?SDO){_END}", re.IGNORECASE)),
    ("SPI", "sclk", re.compile(rf"{_SEP}(?:SPI\d*[_-]?)?(?:SCLK|SCK)\d*{_END}", re.IGNORECASE)),
    ("SPI", "cs", re.compile(rf"{_SEP}(?:SPI\d*[_-]+(?:CS|NSS|SS)\d*|(?:CS|NSS)(?:_N)?\d*){_END}", re.IGNORECASE)),
    ("PWM", "pwm", re.compile(rf"{_SEP}(?:PWM\d*|TIM\d+_CH\d+){_END}", re.IGNORECASE)),
    ("ADC", "adc_in", re.compile(rf"{_SEP}(?:ADC\d*(?:_IN\d+|_CH\d+)?|AIN\d*){_END}", re.IGNORECASE)),
    ("RESET", "reset", re.compile(rf"{_SEP}(?:NRST|N?RESET|RST_N|SYS_RST){_END}", re.IGNORECASE)),
)

_UART_TX_RE = re.compile(rf"{_SEP}(?:(?:U(?:S)?ART|SER|COM|DBG|TTL)\d*[_-]?)?TXD?\d*{_END}", re.IGNORECASE)
_UART_RX_RE = re.compile(rf"{_SEP}(?:(?:U(?:S)?ART|SER|COM|DBG|TTL)\d*[_-]?)?RXD?\d*{_END}", re.IGNORECASE)
_NON_UART_BUS_RE = re.compile(rf"{_SEP}(?:CAN|ETH|RMII|MII|RGMII|RF|IR|I2S)\d*{_END}", re.IGNORECASE)

_PWR_PREFIX = r"(?:VDD|VCC|VEE|VIN|VBUS|VOUT|PWR|SYS|MAIN|SUB|AVDD|DVDD|IOVDD|AVCC|DVCC|VMOT|VBAT)"
_SIGNED_RAIL_RE = re.compile(
    rf"^(?:(?P<lead>[+-])?(?:{_PWR_PREFIX}[_-]?)?|{_PWR_PREFIX}[_](?P<inner>[+-]))"
    r"(?:(?P<whole>\d+)V(?P<frac>\d+)|(?P<dec>\d+(?:\.\d+)?)V)(?:[A-Z]|[_-].*)?$",
    re.IGNORECASE,
)
_NAMED_POWER_NET_RE = re.compile(
    r"^[+-]?(?:VBAT|VIN|VBUS|VDD|VCC|VSYS|VMOT|VOUT|VEE|AVDD|DVDD|IOVDD|AVCC|DVCC|PWR)(?:[_-][A-Z0-9_-]+)?$",
    re.IGNORECASE,
)
_NON_POWER_SUFFIX_RE = re.compile(
    r"[_-](?:EN|PG|DET|FLT|FAULT|CTRL|OK|GOOD|MON|SENSE|FB|RST|INT|ALERT|STAT|LED|SW)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class InferredSignalRole:
    """Inferred protocol/role suggestion (always gated at `SUGGESTED_CONFIRM`)."""

    protocol: str
    role: str
    signal: str
    source: str
    confidence: str = "high"
    reason: str = ""
    suggested_voltage_nom_mv: int | None = None
    suggested_max_tolerant_mv: int | None = None
    peer_ic_hint: str = ""
    confirm_status: str = "SUGGESTED_CONFIRM"

    def __post_init__(self) -> None:
        if self.confirm_status != "SUGGESTED_CONFIRM":
            raise ValueError(f"InferredSignalRole confirm_status 必须为 SUGGESTED_CONFIRM，收到 {self.confirm_status!r}")


def _match_text(text: str) -> tuple[str, str] | None:
    clean = text.strip()
    if not clean or is_anonymous_eda_net(clean):
        return None
    for proto, role, pattern in _RULES:
        if pattern.search(clean):
            return proto, role
    if not _NON_UART_BUS_RE.search(clean):
        if _UART_TX_RE.search(clean):
            return "UART", "tx"
        if _UART_RX_RE.search(clean):
            return "UART", "rx"
    return None


def parse_power_rail_mv(net_name: str) -> int | None:
    """Parse signed rail voltage in mV (e.g. `3V3`->3300, `+5V`->5000, `-12V`->-12000)."""
    clean = net_name.strip()
    if not clean or _GND_NET_RE.match(clean) or _SHIELD_NET_RE.match(clean) or _NC_NET_RE.match(clean):
        return None
    if _NON_POWER_SUFFIX_RE.search(clean):
        return None
    match = _SIGNED_RAIL_RE.match(clean)
    if not match:
        return None
    sign = -1 if (match.group("lead") == "-" or match.group("inner") == "-") else 1
    whole, frac, dec = match.group("whole"), match.group("frac"), match.group("dec")
    if whole is not None and frac is not None:
        return sign * int(round(float(f"{whole}.{frac}") * 1000.0))
    if dec is not None:
        return sign * int(round(float(dec) * 1000.0))
    return None


def is_named_power_net(net_name: str) -> bool:
    """Return True for non-numeric named power nets (`VBAT`, `VIN`, `VBUS`, `VDD`, `VCC`, `VSYS`, `VMOT`, etc.)."""
    clean = net_name.strip()
    if not clean or _GND_NET_RE.match(clean) or _SHIELD_NET_RE.match(clean) or _NC_NET_RE.match(clean):
        return False
    if _NON_POWER_SUFFIX_RE.search(clean):
        return False
    return bool(_NAMED_POWER_NET_RE.match(clean))


def collect_peer_pin_names(graph: ParsedBoardGraph, device_pins: Sequence[str]) -> tuple[str, ...]:
    """Read peer IC pin names from `graph.components` for traced `device_pins`."""
    names: list[str] = []
    for dp in device_pins:
        if "." not in dp:
            continue
        des, pnum = dp.split(".", 1)
        comp = graph.components.get(des)
        if comp is None:
            continue
        pin = comp.pin_map().get(pnum)
        if pin is None:
            continue
        pname = pin.pin_name.strip()
        if pname and pname != pnum and not pname.isdigit() and pname not in names:
            names.append(pname)
    return tuple(names)


def collect_peer_ic_pins(
    graph: ParsedBoardGraph,
    device_pins: Sequence[str],
) -> tuple[tuple[str, str, str, str, str], ...]:
    """Extract `(designator, comp.name, comp.value, pin_number, pin_name)` for traced `device_pins`."""
    out: list[tuple[str, str, str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for dp in device_pins:
        if "." not in dp:
            continue
        des, pnum = dp.split(".", 1)
        if (des, pnum) in seen:
            continue
        comp = graph.components.get(des)
        if comp is None:
            continue
        seen.add((des, pnum))
        pin = comp.pin_map().get(pnum)
        pname = pin.pin_name.strip() if pin is not None else ""
        cname = comp.name.strip()
        if (not cname or cname.startswith("={")) and comp.mpn.strip():
            cname = comp.mpn.strip()
        out.append((des, cname, comp.value.strip(), pnum, pname))
    return tuple(out)


def infer_power_rail(
    net_name: str,
    *,
    peer_ic_pins: Sequence[tuple[str, str, str, str, str]] = (),
) -> InferredSignalRole | None:
    """Infer PWR rail suggestion from numeric voltage rails or named power nets + peer regulators."""
    clean = net_name.strip()
    if not clean or is_anonymous_eda_net(clean):
        return None
    matches = match_peer_ic_pins(peer_ic_pins)
    reg_nom, reg_tol, ic_hint, ic_reason = summarize_ic_voltage_hint(matches, is_power=True)

    rail_mv = parse_power_rail_mv(clean)
    if rail_mv is not None:
        reason = f"由网络名 {clean!r} 解析为 {rail_mv} mV 电源轨；请核对 source/sink 与额定电流"
        if ic_reason:
            reason = f"{reason}（关联器件：{ic_reason}）"
        return InferredSignalRole(
            protocol="PWR", role="TODO", signal=clean, source="power_rail", confidence="high",
            reason=reason, suggested_voltage_nom_mv=rail_mv, suggested_max_tolerant_mv=rail_mv, peer_ic_hint=ic_hint,
        )

    if is_named_power_net(clean):
        reason = f"由命名电源网络 {clean!r} 识别为 PWR（未含明确数字电压，需人工核对电平与方向）"
        if ic_reason:
            reason = f"{reason}；关联器件：{ic_reason}"
        return InferredSignalRole(
            protocol="PWR", role="TODO", signal=clean, source="power_net", confidence="medium",
            reason=reason, suggested_voltage_nom_mv=reg_nom, suggested_max_tolerant_mv=reg_tol, peer_ic_hint=ic_hint,
        )
    return None


def _build_sig_role(
    proto: str, role: str, sig_base: str, source: str, reason: str,
    ic_nom: int | None, ic_tol: int | None, ic_hint: str, ic_reason: str,
) -> InferredSignalRole:
    sig = sig_base if sig_base and not is_anonymous_eda_net(sig_base) else f"{proto}_{role.upper()}"
    full_reason = f"{reason}；关联 IC：{ic_reason}" if ic_reason else reason
    return InferredSignalRole(
        protocol=proto, role=role, signal=sig, source=source, confidence="high",
        reason=full_reason, suggested_voltage_nom_mv=ic_nom, suggested_max_tolerant_mv=ic_tol, peer_ic_hint=ic_hint,
    )


def infer_signal_role(
    net_name: str,
    *,
    pin_name: str = "",
    peer_pin_names: Sequence[str] = (),
    peer_ic_pins: Sequence[tuple[str, str, str, str, str]] = (),
) -> InferredSignalRole | None:
    """Infer high-confidence `(protocol, role)` from net name, pin name, or traced peer IC pins."""
    sig_base = net_name.strip()
    matches = match_peer_ic_pins(peer_ic_pins)
    ic_nom, ic_tol, ic_hint, ic_reason = summarize_ic_voltage_hint(matches, is_power=False)

    for src_label, candidate in (("net_name", net_name), ("pin_name", pin_name)):
        hit = _match_text(candidate)
        if hit is not None:
            proto, role = hit
            return _build_sig_role(
                proto, role, sig_base, src_label, f"由 {src_label} ({candidate.strip()!r}) 识别为 {proto}.{role}",
                ic_nom, ic_tol, ic_hint, ic_reason,
            )

    all_peer_names = list(peer_pin_names)
    for _, _, _, _, pname in peer_ic_pins:
        if pname and pname not in all_peer_names:
            all_peer_names.append(pname)
    peer_hits = {hit for peer in all_peer_names if (hit := _match_text(peer)) is not None}
    for m in matches:
        if m.pin_role_hint is not None:
            peer_hits.add(m.pin_role_hint)

    if len(peer_hits) == 1:
        proto, role = next(iter(peer_hits))
        return _build_sig_role(
            proto, role, sig_base, "peer_pin_name", f"由追踪对端引脚 {all_peer_names or [ic_hint]} 识别为 {proto}.{role}",
            ic_nom, ic_tol, ic_hint, ic_reason,
        )
    return None


def _coerce_opt_int(val: Any) -> int | None:
    if is_exact_int(val):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return int(val.strip())
        except ValueError:
            return None
    return None


def sanitize_llm_suggestion(
    raw: Mapping[str, Any] | InferredSignalRole | None,
    *,
    net_name: str,
) -> InferredSignalRole | None:
    """Force any LLM suggestion into `SUGGESTED_CONFIRM` and tag `[LLM草案-待人工核对]`."""
    if raw is None:
        return None
    if isinstance(raw, InferredSignalRole):
        reason = raw.reason.strip()
        tagged = reason if LLM_DRAFT_TAG in reason else (f"{LLM_DRAFT_TAG} {reason}".strip())
        return InferredSignalRole(
            protocol=raw.protocol or "TODO", role=raw.role or "TODO", signal=raw.signal or net_name,
            source="llm_draft", confidence=raw.confidence or "low", reason=tagged,
            suggested_voltage_nom_mv=raw.suggested_voltage_nom_mv,
            suggested_max_tolerant_mv=raw.suggested_max_tolerant_mv,
            peer_ic_hint=raw.peer_ic_hint, confirm_status="SUGGESTED_CONFIRM",
        )
    if not isinstance(raw, Mapping):
        return None
    proto = str(raw.get("protocol") or "TODO").strip().upper() or "TODO"
    role_raw = str(raw.get("role") or "TODO").strip()
    role = "TODO" if role_raw.upper() == "TODO" else role_raw.lower()
    sig = str(raw.get("signal") or net_name or "TODO").strip() or "TODO"
    conf = str(raw.get("confidence") or "low").strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "low"
    reason_raw = str(raw.get("reason") or raw.get("notes") or "LLM 辅助建议").strip()
    tagged = reason_raw if LLM_DRAFT_TAG in reason_raw else f"{LLM_DRAFT_TAG} {reason_raw}"
    raw_v_nom = raw["suggested_voltage_nom_mv"] if raw.get("suggested_voltage_nom_mv") is not None else raw.get("voltage_nom_mv")
    raw_v_tol = raw["suggested_max_tolerant_mv"] if raw.get("suggested_max_tolerant_mv") is not None else raw.get("max_tolerant_mv")
    return InferredSignalRole(
        protocol=proto, role=role, signal=sig, source="llm_draft", confidence=conf, reason=tagged,
        suggested_voltage_nom_mv=_coerce_opt_int(raw_v_nom),
        suggested_max_tolerant_mv=_coerce_opt_int(raw_v_tol),
        peer_ic_hint=str(raw.get("peer_ic_hint") or "").strip(), confirm_status="SUGGESTED_CONFIRM",
    )


def suggested_voltage_csv(obj: InferredSignalRole) -> tuple[str, str]:
    """Return CSV `(voltage_nom_mv, max_tolerant_mv)` prefills, or `TODO` when no reference exists."""
    if obj.suggested_voltage_nom_mv is None:
        return "TODO", "TODO"
    return str(obj.suggested_voltage_nom_mv), str(obj.suggested_max_tolerant_mv or obj.suggested_voltage_nom_mv)


def has_configured_llm(llm_suggester: Callable[..., Any] | None = None) -> bool:
    """Return True when an explicit `llm_suggester` callback is provided (no unrequested network calls)."""
    return callable(llm_suggester) and not bool(os.environ.get("HARNESS_DISABLE_LLM"))


def invoke_llm_suggester(
    llm_suggester: Callable[[Mapping[str, Any]], Mapping[str, Any] | InferredSignalRole | None] | None,
    pin_context: Mapping[str, Any],
) -> InferredSignalRole | None:
    """Safely invoke `llm_suggester` and sanitize any suggestion to `SUGGESTED_CONFIRM`."""
    if not has_configured_llm(llm_suggester) or llm_suggester is None:
        return None
    try:
        raw = llm_suggester(pin_context)
    except Exception:
        return None
    return sanitize_llm_suggestion(raw, net_name=str(pin_context.get("net_name") or ""))


__all__ = [
    "InferredSignalRole",
    "LLM_DRAFT_TAG",
    "collect_peer_ic_pins",
    "collect_peer_pin_names",
    "has_configured_llm",
    "infer_power_rail",
    "infer_signal_role",
    "invoke_llm_suggester",
    "is_named_power_net",
    "parse_power_rail_mv",
    "sanitize_llm_suggestion",
    "suggested_voltage_csv",
]
