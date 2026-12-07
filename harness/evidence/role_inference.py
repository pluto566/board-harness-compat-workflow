"""Deterministic high-confidence signal protocol and role inference for `roles.csv` drafts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..adapters.base import ParsedBoardGraph
from ..adapters.parsers import is_anonymous_eda_net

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


@dataclass(frozen=True)
class InferredSignalRole:
    """High-confidence inferred protocol and role (never infers voltage or current)."""

    protocol: str
    role: str
    signal: str
    source: str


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


def infer_signal_role(
    net_name: str,
    *,
    pin_name: str = "",
    peer_pin_names: Sequence[str] = (),
) -> InferredSignalRole | None:
    """Infer high-confidence `(protocol, role)` from net name, connector pin name, or traced peer IC pins."""
    sig_base = net_name.strip()
    for src_label, candidate in (("net_name", net_name), ("pin_name", pin_name)):
        hit = _match_text(candidate)
        if hit is not None:
            proto, role = hit
            sig = sig_base if sig_base and not is_anonymous_eda_net(sig_base) else f"{proto}_{role.upper()}"
            return InferredSignalRole(protocol=proto, role=role, signal=sig, source=src_label)

    peer_hits = {hit for peer in peer_pin_names if (hit := _match_text(peer)) is not None}
    if len(peer_hits) == 1:
        proto, role = next(iter(peer_hits))
        sig = sig_base if sig_base and not is_anonymous_eda_net(sig_base) else f"{proto}_{role.upper()}"
        return InferredSignalRole(protocol=proto, role=role, signal=sig, source="peer_pin_name")
    return None
