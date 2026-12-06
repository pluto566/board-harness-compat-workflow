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

_BYPASS_PREFIX_RE = re.compile(r"^(?:C|TP|TVS|ESD|ZD|LED|FID|MH)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_SERIES_PREFIX_RE = re.compile(r"^(?:R|RN|FB|L|F|PTC|RT|JP|SJ|SB)(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_DIODE_PREFIX_RE = re.compile(r"^D(?:\d+[A-Z0-9_]*|_[A-Z0-9_]+)$", re.IGNORECASE)
_ESD_KEYWORD_RE = re.compile(r"(?:TVS|ESD|PESD|SMBJ|SMAJ|USBLC|ZENER|CLAMP)", re.IGNORECASE)
_POWER_RAIL_RE = re.compile(r"^(?:VCC|VDD|VBUS|VIN|VOUT|VBAT|VSYS|PWR|AVDD|DVDD|IOVDD)(?:[_-].*)?$", re.IGNORECASE)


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


def trace_connector_pin(
    graph: ParsedBoardGraph,
    connector_ref: str,
    pin_number: str,
    *,
    max_hops: int = 8,
) -> NetTraceResult:
    """Trace from a connector pin across series passives (R/FB/L/F/JP) to terminal device pins.

    - Shunt decoupling capacitors (C*), test points (TP*), ESD/TVS diodes, and pull-up/pull-down
      resistors connected to power/ground rails are recorded as bypassed and NOT crossed.
    - Unpopulated (DNP) series components are treated as open circuits and NOT crossed.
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
            if comp is not None and comp.dnp:
                bypassed_comps.add(f"{des}(DNP)")
                continue

            if _BYPASS_PREFIX_RE.match(des):
                bypassed_comps.add(des)
                continue

            if _DIODE_PREFIX_RE.match(des):
                desc = f"{comp.name} {comp.value} {comp.mpn}" if comp else ""
                if _ESD_KEYWORD_RE.search(desc):
                    bypassed_comps.add(des)
                    continue
                if comp and len(comp.pins) == 2:
                    other_pins = [p for p in comp.pins if p.pin_number != pnum]
                    other_net = graph.net_by_pin.get((des, other_pins[0].pin_number), "") if other_pins else ""
                    if other_net and not current_is_rail and _is_power_or_ground_net(other_net):
                        bypassed_comps.add(des)
                        continue

            if _SERIES_PREFIX_RE.match(des) and comp is not None:
                connected_pins = [p for p in comp.pins if graph.net_by_pin.get((des, p.pin_number))]
                if len(connected_pins) == 2:
                    other = next((p for p in connected_pins if p.pin_number != pnum), None)
                    other_net = graph.net_by_pin.get((des, other.pin_number), "") if other else ""
                    other_is_rail = _is_power_or_ground_net(other_net) if other_net else False
                    is_resistor = bool(re.match(r"^R(?:N|_|\d)", des, re.IGNORECASE))
                    is_zero_ohm = bool(re.fullmatch(r"0(?:\.0+)?\s*(?:R|Ω|OHM)?", comp.value.strip(), re.IGNORECASE))
                    if other_net and is_resistor and not is_zero_ohm and (current_is_rail != other_is_rail):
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
