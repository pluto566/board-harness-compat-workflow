"""Board net pass-through tracer and external pin-table conflict verifier."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters import ParsedBoardGraph
from ..adapters.parsers import _GND_NET_RE, _RAIL_VOLTAGE_RE, parse_role_table
from ..contracts import BoardArtifactV2, to_plain_data
from ..io_utils import ConfirmationRequiredV2

_BYPASS_PREFIX_RE = re.compile(r"^(?:C|TP|TVS|ESD|ZD|LED|FID|MH|DR|MOV|RV)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_SERIES_PREFIX_RE = re.compile(r"^(?:R|RN|FB|L|F|PTC|RT|SJ|SB|JP)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_DIODE_PREFIX_RE = re.compile(r"^D(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_ESD_KEYWORD_RE = re.compile(
    r"(?:TVS|ESD|PESD|SMBJ|SMAJ|USBLC|ZENER|CLAMP|VARISTOR|CH412|PSM712|NUP2105|\b10D\d+)",
    re.IGNORECASE,
)
_POWER_RAIL_RE = re.compile(
    r"^[+-]?(?:VCC|VDD|VBUS|VIN|VOUT|VBAT|VSYS|VREF|PWR|AVDD|DVDD|IOVDD|AVCC|DVCC)(?:[_-].*)?$",
    re.IGNORECASE,
)
_DNP_VALUE_RE = re.compile(r"^(?:NI|DNP|NM|DO\s*NOT\s*POPULATE|NOT\s*INSTALLED|NC(?:/.*)?)$", re.IGNORECASE)
_NON_INDUCTOR_LED_RE = re.compile(r"\bLED\d*|NCD0603", re.IGNORECASE)
_CONN_JP_HINT_RE = re.compile(r"(?:CON|HDR|USB|KF\d|DC5|IPEX|HEADER)", re.IGNORECASE)
_PULL_RESISTOR_RE = re.compile(r"^PULL_[A-Z0-9_]+$", re.IGNORECASE)
_OHM_VALUE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(m|k|M)?\s*(?:R|Ω|OHM)?(?:\s*/.*)?$",
    re.IGNORECASE,
)
_RESISTOR_DES_RE = re.compile(r"^(?:R(?:N|_|\d)|PULL_)", re.IGNORECASE)
_ZERO_OHM_RE = re.compile(r"0(?:\.0+)?\s*(?:R|Ω|OHM)?", re.IGNORECASE)
_MAX_SERIES_RESISTOR_MOHM = 1_000_000  # <= 1 kOhm (0R, current-limiting, shunt)


@dataclass(frozen=True)
class NetTraceResult:
    """Result of tracing a connector pin across board series passives to terminal ICs."""

    connector_ref: str
    pin_number: str
    start_net: str
    visited_nets: tuple[str, ...]
    device_pins: tuple[str, ...]
    series_components: tuple[str, ...]
    bypassed_components: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


def _is_power_or_ground_net(net_name: str) -> bool:
    return bool(
        _GND_NET_RE.match(net_name)
        or _RAIL_VOLTAGE_RE.match(net_name)
        or _POWER_RAIL_RE.match(net_name)
    )


def _parse_resistor_mohm(value_text: str) -> int | None:
    """Parse resistor value text (e.g. '0R', '22R', '4.7kΩ', '2mΩ') into milliohms."""
    m = _OHM_VALUE_RE.match(value_text.strip())
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2) or ""
    if unit == "m":
        return int(round(num))
    if unit in ("k", "K"):
        return int(round(num * 1_000_000))
    if unit == "M":
        return int(round(num * 1_000_000_000))
    return int(round(num * 1000))


def trace_connector_pin(
    graph: ParsedBoardGraph,
    connector_ref: str,
    pin_number: str,
    *,
    max_hops: int = 8,
) -> NetTraceResult:
    """Trace from a connector pin across series passives (<=1k R/0R/FB/L/F/JP) to terminal device pins.

    - Shunt decoupling capacitors (C*), test points (TP*), ESD/TVS diodes/arrays, LEDs, varistors,
      and pull-up/pull-down/bias resistors (>1k or bridging signal<->rail) are bypassed and NOT crossed.
    - Active semiconductors (opto-couplers, transistors, MOSFETs, relays, ICs) are terminal and NEVER crossed.
    - Unpopulated (DNP/NI/NC) series components are treated as open circuits and NOT crossed.
    """
    start_net = graph.net_by_pin.get((connector_ref, pin_number), "")
    if not start_net:
        return NetTraceResult(
            connector_ref=connector_ref,
            pin_number=pin_number,
            start_net="",
            visited_nets=(),
            device_pins=(),
            series_components=(),
            bypassed_components=(),
        )

    visited_nets: set[str] = {start_net}
    queue: deque[tuple[str, int]] = deque([(start_net, 0)])
    device_pins: set[str] = set()
    series_comps: list[str] = []
    series_seen: set[str] = set()
    bypassed_comps: set[str] = set()

    while queue:
        current_net, depth = queue.popleft()
        current_is_rail = _is_power_or_ground_net(current_net)
        for des, pnum in graph.nets.get(current_net, ()):
            if des == connector_ref and pnum == pin_number:
                continue
            comp = graph.components.get(des)
            is_series_candidate = bool(comp is not None and (_SERIES_PREFIX_RE.match(des) or _PULL_RESISTOR_RE.match(des)))
            raw_val = (comp.value.strip() or (comp.name.strip() if comp and not comp.name.startswith("={") else "")) if comp else ""
            if comp is not None and (comp.dnp or (is_series_candidate and _DNP_VALUE_RE.match(raw_val))):
                bypassed_comps.add(f"{des}(DNP)")
                continue

            desc = f"{comp.name} {comp.value} {comp.mpn} {comp.footprint}" if comp else ""
            if _BYPASS_PREFIX_RE.match(des):
                bypassed_comps.add(des)
                continue

            if _ESD_KEYWORD_RE.search(desc):
                bypassed_comps.add(des)
                continue

            if _DIODE_PREFIX_RE.match(des):
                if comp and len(comp.pins) == 2:
                    other_pins = [p for p in comp.pins if p.pin_number != pnum]
                    other_net = graph.net_by_pin.get((des, other_pins[0].pin_number), "") if other_pins else ""
                    if other_net and not current_is_rail and _is_power_or_ground_net(other_net):
                        bypassed_comps.add(des)
                        continue

            if is_series_candidate and comp is not None:
                if des.upper().startswith("L") and _NON_INDUCTOR_LED_RE.search(desc):
                    bypassed_comps.add(des)
                    continue
                if des.upper().startswith("JP") and _CONN_JP_HINT_RE.search(desc):
                    device_pins.add(f"{des}.{pnum}")
                    continue
                connected_pins = [p for p in comp.pins if graph.net_by_pin.get((des, p.pin_number))]
                if len(connected_pins) == 2:
                    other = next((p for p in connected_pins if p.pin_number != pnum), None)
                    other_net = graph.net_by_pin.get((des, other.pin_number), "") if other else ""
                    other_is_rail = _is_power_or_ground_net(other_net) if other_net else False
                    is_resistor = bool(_RESISTOR_DES_RE.match(des))
                    mohm = _parse_resistor_mohm(raw_val) if is_resistor else None
                    is_zero_ohm = (mohm == 0) if mohm is not None else bool(_ZERO_OHM_RE.fullmatch(raw_val))
                    if is_resistor:
                        if mohm is not None and mohm > _MAX_SERIES_RESISTOR_MOHM:
                            bypassed_comps.add(des)
                            continue
                        if other_net and not is_zero_ohm and (current_is_rail != other_is_rail):
                            bypassed_comps.add(des)
                            continue
                    if other_net and other_net not in visited_nets and depth < max_hops:
                        visited_nets.add(other_net)
                        queue.append((other_net, depth + 1))
                        if des not in series_seen:
                            series_seen.add(des)
                            series_comps.append(des)
                    elif other_net in visited_nets and des not in series_seen:
                        series_seen.add(des)
                        series_comps.append(des)
                    continue

            device_pins.add(f"{des}.{pnum}")

    return NetTraceResult(
        connector_ref=connector_ref,
        pin_number=pin_number,
        start_net=start_net,
        visited_nets=tuple(sorted(visited_nets)),
        device_pins=tuple(sorted(device_pins)),
        series_components=tuple(series_comps),
        bypassed_components=tuple(sorted(bypassed_comps)),
    )


def trace_pin_for_artifact(
    graph: ParsedBoardGraph,
    connector_ref: str,
    pin_number: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Adapter callback returning (device_pins, series_components) for build_board_artifact."""
    traced = trace_connector_pin(graph, connector_ref, pin_number)
    return traced.device_pins, traced.series_components


def verify_board_against_pintable(
    artifact: BoardArtifactV2,
    pin_table: Path | Mapping[str, Any],
) -> None:
    """Perform 3-way conflict verification between a BoardArtifactV2 and an external pin table."""
    roles = parse_role_table(pin_table)
    for conn in artifact.connectors:
        for pin in conn.pins:
            override = roles["by_pin"].get(f"{conn.connector_ref}.{pin.cavity_id}")
            if not override:
                continue
            loc = f"{artifact.board_id}.{conn.connector_ref}.{pin.cavity_id}"
            exp_net = override.get("expected_net") or override.get("net")
            if exp_net and exp_net != pin.net_name:
                raise ConfirmationRequiredV2(
                    "ENDPOINT_NET",
                    loc,
                    f"针表声明网络 {exp_net!r} 与板卡导出网络 {pin.net_name!r} 冲突",
                )
            exp_dev = override.get("expected_device_pin")
            if exp_dev and exp_dev not in pin.device_pins:
                raise ConfirmationRequiredV2(
                    "TOPOLOGY_CONFLICT",
                    loc,
                    f"针表预期终端引脚 {exp_dev!r}，但板内链路追踪结果为 {list(pin.device_pins)}（串联件 {list(pin.series_components)}）",
                )
