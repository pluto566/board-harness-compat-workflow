"""Built-in deterministic IC knowledge base for peer-pin role and voltage-domain hints."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class IcKbEntry:
    """Known IC family entry with typical I/O or regulated rail voltage hints."""

    family: str
    category: str
    pattern: re.Pattern[str]
    io_nom_mv: int | None
    io_max_mv: int | None
    description: str
    out_mv: int | None = None
    pin_hints: Mapping[str, tuple[str, str]] | None = None


@dataclass(frozen=True)
class IcKbMatch:
    """Matched peer IC pin metadata for provenance display and suggestions."""

    designator: str
    ic_family: str
    category: str
    pin_number: str
    pin_name: str
    io_nom_mv: int | None
    io_max_mv: int | None
    out_mv: int | None
    pin_role_hint: tuple[str, str] | None
    rationale: str


_RS485_PINS: dict[str, tuple[str, str]] = {"A": ("RS485", "a"), "B": ("RS485", "b")}
_CAN_PINS: dict[str, tuple[str, str]] = {"CANH": ("CAN", "can_h"), "CANL": ("CAN", "can_l")}
_USB_UART_PINS: dict[str, tuple[str, str]] = {
    "UD+": ("USB", "dp"),
    "D+": ("USB", "dp"),
    "DP": ("USB", "dp"),
    "USBD+": ("USB", "dp"),
    "UD-": ("USB", "dn"),
    "D-": ("USB", "dn"),
    "DM": ("USB", "dn"),
    "DN": ("USB", "dn"),
    "USBD-": ("USB", "dn"),
    "TXD": ("UART", "tx"),
    "RXD": ("UART", "rx"),
}

_REG_OUT_PINS: frozenset[str] = frozenset({"OUT", "VOUT", "VO"})
_REG_IN_PINS: frozenset[str] = frozenset({"IN", "VIN", "VI"})

IC_KB_ENTRIES: tuple[IcKbEntry, ...] = (
    # MCUs
    IcKbEntry("STM32", "mcu", re.compile(r"STM32[A-Z0-9_-]*", re.I), 3300, 3600, "STM32 典型 3.3V IO（部分 FT 脚耐受 5V，需核对手册）"),
    IcKbEntry("ESP32", "mcu", re.compile(r"ESP32[A-Z0-9_-]*", re.I), 3300, 3600, "ESP32 典型 3.3V IO（严禁直接接 5V）"),
    IcKbEntry("ESP8266", "mcu", re.compile(r"ESP8266[A-Z0-9_-]*", re.I), 3300, 3600, "ESP8266 典型 3.3V IO"),
    IcKbEntry("RP2040", "mcu", re.compile(r"RP2040[A-Z0-9_-]*", re.I), 3300, 3600, "RP2040 典型 3.3V IO"),
    IcKbEntry("GD32", "mcu", re.compile(r"GD32[A-Z0-9_-]*", re.I), 3300, 3600, "GD32 典型 3.3V IO（需核对是否 5V 容忍脚）"),
    IcKbEntry("NRF52", "mcu", re.compile(r"NRF52[A-Z0-9_-]*", re.I), 3300, 3600, "nRF52 典型 3.3V IO（实际随 VDD）"),
    IcKbEntry("ATMEGA", "mcu", re.compile(r"ATMEGA[A-Z0-9_-]*", re.I), 5000, 5500, "ATmega 常见 5V 逻辑（视 VCC 亦可能为 3.3V）"),
    # USB-UART bridges
    IcKbEntry("CH340", "usb_uart", re.compile(r"CH340[A-Z0-9_-]*", re.I), 3300, 3600, "CH340 USB-UART（电平随 VCC/V3，3.3V~5V 需核对）", pin_hints=_USB_UART_PINS),
    IcKbEntry("CH341", "usb_uart", re.compile(r"CH341[A-Z0-9_-]*", re.I), 3300, 3600, "CH341 USB-UART（电平随 VCC，3.3V~5V 需核对）", pin_hints=_USB_UART_PINS),
    IcKbEntry("CP2102", "usb_uart", re.compile(r"CP2102[A-Z0-9_-]*", re.I), 3300, 3600, "CP2102 USB-UART 典型 3.3V IO", pin_hints=_USB_UART_PINS),
    IcKbEntry("FT232", "usb_uart", re.compile(r"FT232[A-Z0-9_-]*", re.I), 3300, 3600, "FT232 USB-UART（电平随 VCCIO，常见 3.3V/5V）", pin_hints=_USB_UART_PINS),
    # CAN transceivers
    IcKbEntry("TJA1050", "can", re.compile(r"TJA1050[A-Z0-9_-]*", re.I), 5000, 5500, "TJA1050 5V CAN 收发器", pin_hints=_CAN_PINS),
    IcKbEntry("TJA1051", "can", re.compile(r"TJA1051[A-Z0-9_-]*", re.I), 5000, 5500, "TJA1051 5V CAN 收发器", pin_hints=_CAN_PINS),
    IcKbEntry("SN65HVD230", "can", re.compile(r"SN65HVD230[A-Z0-9_-]*", re.I), 3300, 3600, "SN65HVD230 3.3V CAN 收发器", pin_hints=_CAN_PINS),
    IcKbEntry("MCP2551", "can", re.compile(r"MCP2551[A-Z0-9_-]*", re.I), 5000, 5500, "MCP2551 5V CAN 收发器", pin_hints=_CAN_PINS),
    # RS485 transceivers
    IcKbEntry("MAX485", "rs485", re.compile(r"MAX485[A-Z0-9_-]*", re.I), 5000, 5500, "MAX485 5V RS-485 收发器", pin_hints=_RS485_PINS),
    IcKbEntry("SP3485", "rs485", re.compile(r"SP3485[A-Z0-9_-]*", re.I), 3300, 3600, "SP3485 3.3V RS-485 收发器", pin_hints=_RS485_PINS),
    IcKbEntry("MAX3485", "rs485", re.compile(r"MAX3485[A-Z0-9_-]*", re.I), 3300, 3600, "MAX3485 3.3V RS-485 收发器", pin_hints=_RS485_PINS),
    # Regulators
    IcKbEntry("AMS1117-3.3", "regulator", re.compile(r"AMS1117[-_\s]*3[._]?3[A-Z0-9_-]*", re.I), None, None, "AMS1117-3.3 固定 3.3V LDO", out_mv=3300),
    IcKbEntry("AMS1117-5.0", "regulator", re.compile(r"AMS1117[-_\s]*5(?:[._]?0)?[A-Z0-9_-]*", re.I), None, None, "AMS1117-5.0 固定 5.0V LDO", out_mv=5000),
    IcKbEntry("LM7805", "regulator", re.compile(r"(?:LM|L)7805[A-Z0-9_-]*", re.I), None, None, "LM7805 固定 5V 稳压器", out_mv=5000),
    IcKbEntry("LM7812", "regulator", re.compile(r"(?:LM|L)7812[A-Z0-9_-]*", re.I), None, None, "LM7812 固定 12V 稳压器", out_mv=12000),
    IcKbEntry("L78M08", "regulator", re.compile(r"L?78M08[A-Z0-9_-]*", re.I), None, None, "L78M08 固定 8V 稳压器", out_mv=8000),
    IcKbEntry("ME6211-3.3", "regulator", re.compile(r"ME6211[A-Z]*33[A-Z0-9_-]*", re.I), None, None, "ME6211-3.3 固定 3.3V LDO", out_mv=3300),
    IcKbEntry("ME6211", "regulator", re.compile(r"ME6211[A-Z0-9_-]*", re.I), None, None, "ME6211 系列 LDO 稳压器"),
    IcKbEntry("XC6206-3.3", "regulator", re.compile(r"XC6206[A-Z]*33\d*[A-Z0-9_-]*", re.I), None, None, "XC6206-3.3 固定 3.3V LDO", out_mv=3300),
    IcKbEntry("XC6206", "regulator", re.compile(r"XC6206[A-Z0-9_-]*", re.I), None, None, "XC6206 系列 LDO 稳压器"),
    IcKbEntry("TPS5430", "regulator", re.compile(r"TPS5430[A-Z0-9_-]*", re.I), None, None, "TPS5430 可调降压 DC-DC 稳压器"),
    IcKbEntry("MP1584", "regulator", re.compile(r"MP1584[A-Z0-9_-]*", re.I), None, None, "MP1584 可调降压 DC-DC 稳压器"),
)


def match_ic_entry(comp_text: str) -> IcKbEntry | None:
    """Match a component name/value/mpn string against the built-in IC knowledge base."""
    text = comp_text.strip()
    if not text:
        return None
    for entry in IC_KB_ENTRIES:
        if entry.pattern.search(text):
            return entry
    return None


def match_peer_ic_pins(
    peer_ic_pins: Sequence[tuple[str, str, str, str, str]],
) -> tuple[IcKbMatch, ...]:
    """Match `(designator, name, value, pin_number, pin_name)` tuples against `IC_KB_ENTRIES`."""
    matches: list[IcKbMatch] = []
    for des, comp_name, comp_value, pin_num, pin_name in peer_ic_pins:
        combined = " ".join(part for part in (comp_name, comp_value) if part and not part.startswith("={"))
        entry = match_ic_entry(combined)
        if entry is None:
            continue
        norm_pin = pin_name.strip().upper()
        pin_role_hint = entry.pin_hints.get(norm_pin) if entry.pin_hints else None
        out_mv: int | None = None
        if entry.category == "regulator":
            if norm_pin in _REG_OUT_PINS or (norm_pin not in _REG_IN_PINS and pin_num == "3" and entry.out_mv):
                out_mv = entry.out_mv
            rationale = f"{des}({entry.family}).{pin_name or pin_num}: {entry.description}"
        else:
            rationale = f"{des}({entry.family}).{pin_name or pin_num}: {entry.description}"
        matches.append(
            IcKbMatch(
                designator=des,
                ic_family=entry.family,
                category=entry.category,
                pin_number=pin_num,
                pin_name=pin_name,
                io_nom_mv=entry.io_nom_mv,
                io_max_mv=entry.io_max_mv,
                out_mv=out_mv,
                pin_role_hint=pin_role_hint,
                rationale=rationale,
            )
        )
    return tuple(matches)


def summarize_ic_voltage_hint(
    matches: Sequence[IcKbMatch],
    *,
    is_power: bool = False,
) -> tuple[int | None, int | None, str, str]:
    """Aggregate conservative suggested `(nom_mv, max_mv, peer_ic_hint, reason)` from matched ICs."""
    if not matches:
        return None, None, "", ""
    hints = [f"{m.designator}({m.ic_family}).{m.pin_name or m.pin_number}" for m in matches]
    reasons = [m.rationale for m in matches]
    hint_str = "; ".join(dict.fromkeys(hints))
    reason_str = "；".join(dict.fromkeys(reasons))

    if is_power:
        out_mvs = sorted({m.out_mv for m in matches if m.out_mv is not None})
        if len(out_mvs) == 1:
            return out_mvs[0], out_mvs[0], hint_str, reason_str
        return None, None, hint_str, reason_str

    io_pairs = sorted({(m.io_nom_mv, m.io_max_mv) for m in matches if m.io_nom_mv is not None})
    if len(io_pairs) == 1:
        return io_pairs[0][0], io_pairs[0][1], hint_str, reason_str
    if len(io_pairs) > 1:
        reason_str = f"多个关联 IC 电平域不一致（{reason_str}），请人工核对"
        return io_pairs[0][0], io_pairs[0][1], hint_str, reason_str
    return None, None, hint_str, reason_str


__all__ = [
    "IC_KB_ENTRIES",
    "IcKbEntry",
    "IcKbMatch",
    "match_ic_entry",
    "match_peer_ic_pins",
    "summarize_ic_voltage_hint",
]
