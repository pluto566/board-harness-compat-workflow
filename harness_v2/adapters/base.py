"""SourceAdapter protocol, generalized Protel2 parser, connector discovery and board graph builder."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..catalog.geometry import GeometryCheckResult, verify_pcb_pad_geometry
from ..catalog.registry import ConnectorCatalog
from ..contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ConnectorSpec,
    ElectricalAttr,
    to_plain_data,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    is_exact_int,
    manifest_id,
    require,
    strict_json_object,
)

CONNECTOR_DESIGNATOR_RE = re.compile(
    r"^(?:(?:J|CN|CON|P|X|HDR)\d+[A-Z0-9_]*|(?:J|CN|CON|HDR)_[A-Z0-9_]+)$",
    re.IGNORECASE,
)
PROTEL_MEMBER_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_$.]*)-([A-Za-z0-9_+#]+)(?:\s+(.*))?$")
_RAIL_VOLTAGE_RE = re.compile(
    r"^(?:(?:VDD|VCC|VIN|VBUS|VOUT|PWR|SYS|MAIN|SUB)[_-]?)?(?:(\d+)V(\d+)|(\d+(?:\.\d+)?)V)(?:[_-].*)?$",
    re.IGNORECASE,
)
_GND_NET_RE = re.compile(r"^(?:[APDC]?GND|VSS|COM|REF_GND)(?:[_-][A-Z0-9]+)?$", re.IGNORECASE)
_SHIELD_NET_RE = re.compile(r"^(?:SHIELD|SHLD|CHASSIS|FG|PE|EARTH)(?:[_-][A-Z0-9]+)?$", re.IGNORECASE)
_NC_NET_RE = re.compile(r"^(?:NC|N\.C\.|NO_CONNECT|UNCONNECTED.*)$", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedPin:
    """Normalized component pin extracted from an EDA source."""

    pin_number: str
    pin_name: str = ""
    net: str = ""
    no_connected: bool = False
    pin_type: str = ""
    x_um: int | None = None
    y_um: int | None = None


@dataclass(frozen=True)
class ParsedComponent:
    """Normalized schematic/PCB component extracted from an EDA source."""

    designator: str
    name: str = ""
    value: str = ""
    footprint: str = ""
    mpn: str = ""
    lcsc: str = ""
    manufacturer: str = ""
    dnp: bool = False
    add_into_bom: bool = True
    layer: str = "top"
    rotation_deg: int = 0
    x_um: int = 0
    y_um: int = 0
    pins: tuple[ParsedPin, ...] = ()
    sheet_names: tuple[str, ...] = ()

    def pin_map(self) -> dict[str, ParsedPin]:
        return {p.pin_number: p for p in self.pins}


@dataclass(frozen=True)
class DiscoveredConnector:
    """Candidate board-to-wire connector discovered from a board component list."""

    designator: str
    part_number: str
    footprint: str
    catalog_spec: ConnectorSpec | None
    matched_by: str
    dnp: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "designator": self.designator,
            "part_number": self.part_number,
            "footprint": self.footprint,
            "catalog_matched": self.catalog_spec is not None,
            "matched_by": self.matched_by,
            "dnp": self.dnp,
        }


@dataclass(frozen=True)
class ParsedBoardGraph:
    """Adapter-neutral board connectivity graph used by net tracing and verification."""

    board_id: str
    source_adapter: str
    evidence_tier: str
    components: Mapping[str, ParsedComponent]
    nets: Mapping[str, tuple[tuple[str, str], ...]]
    net_by_pin: Mapping[tuple[str, str], str]
    digests: Mapping[str, str]
    editor_version: str | None = None
    project_identity: Mapping[str, str] = ()  # type: ignore[assignment]
    pcb_name: str = ""


class SourceAdapter(Protocol):
    """Pluggable EDA / tabular board data source protocol."""

    adapter_name: str

    def parse_graph(self, source_path: Path, *, board_id: str, **options: Any) -> ParsedBoardGraph: ...

    def load_board(
        self,
        source_path: Path,
        *,
        board_id: str,
        catalog: ConnectorCatalog,
        role_table: Mapping[str, Any] | None = None,
        **options: Any,
    ) -> BoardArtifactV2: ...


def parse_protel2_netlist(
    data: bytes,
    source: str,
) -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], str], dict[str, tuple[tuple[str, str], ...]]]:
    """Parse general Protel2 netlists supporting alphanumeric designators and pin IDs."""
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ConfirmationRequiredV2("NETLIST_SYNTAX", source, f"网表需要 UTF-8 文本: {exc}") from exc
    require(bool(lines) and lines[0].strip() == "PROTEL NETLIST 2.0", "NETLIST_SYNTAX", f"{source}:1", "缺少 Protel2 网表头")

    opener: str | None = None
    block: list[tuple[str, str]] = []
    blocks: list[tuple[str, list[tuple[str, str]]]] = []
    for lineno, raw in enumerate(lines[1:], 2):
        line = raw.strip()
        if not line:
            continue
        loc = f"{source}:{lineno}"
        if opener is None:
            require(line in ("[", "("), "NETLIST_SYNTAX", loc, f"未知网表块起始符号 {line!r}")
            opener = line
        elif (opener, line) in (("[", "]"), ("(", ")")):
            blocks.append((opener, block))
            opener, block = None, []
        else:
            require(line not in ("[", "]", "(", ")"), "NETLIST_SYNTAX", loc, "网表块界限冲突")
            block.append((loc, line))
    require(opener is None, "NETLIST_SYNTAX", source, "网表块未闭合")

    components: dict[str, dict[str, str]] = {}
    net_by_pin: dict[tuple[str, str], str] = {}
    nets_mut: dict[str, list[tuple[str, str]]] = {}

    for kind, rows in blocks:
        require(bool(rows), "NETLIST_SYNTAX", source, "空网表块")
        first_loc, first = rows[0]
        if kind == "[":
            props: dict[str, str] = {}
            idx = 0
            while idx < len(rows):
                key_loc, key = rows[idx]
                if key == "*":
                    break
                val = rows[idx + 1][1] if idx + 1 < len(rows) and rows[idx + 1][1] != "*" else ""
                props[key] = val
                idx += 2
            designator = props.get("DESIGNATOR") or props.get("Designator") or ""
            require(bool(designator), "NETLIST_SYNTAX", first_loc, "器件块缺少 DESIGNATOR")
            require(designator not in components, "DUPLICATE_COMPONENT", first_loc, f"重复器件 {designator}")
            components[designator] = props
            continue

        net_name = first
        require(net_name not in nets_mut, "DUPLICATE_NET", first_loc, f"重复网络 {net_name}")
        require(len(rows) >= 2, "EMPTY_NET", first_loc, f"网络 {net_name} 无成员")
        members: list[tuple[str, str]] = []
        for mem_loc, line in rows[1:]:
            match = PROTEL_MEMBER_RE.match(line)
            require(match is not None, "NETLIST_SYNTAX", mem_loc, f"无法解析网表成员 {line!r}")
            des, pin_num = match.group(1), match.group(2)
            key = (des, pin_num)
            require(
                key not in net_by_pin,
                "DUPLICATE_NET_PIN",
                mem_loc,
                f"{des}.{pin_num} 已出现在网络 {net_by_pin.get(key)}，又出现在 {net_name}",
            )
            net_by_pin[key] = net_name
            members.append(key)
        nets_mut[net_name] = members

    nets = {name: tuple(members) for name, members in sorted(nets_mut.items())}
    return components, net_by_pin, nets


def discover_connectors(
    graph: ParsedBoardGraph,
    catalog: ConnectorCatalog,
    *,
    include_dnp: bool = False,
    selected_connectors: set[str] | None = None,
) -> list[DiscoveredConnector]:
    """Auto-discover board connectors via ConnectorCatalog match or designator prefix."""
    found: list[DiscoveredConnector] = []
    for designator in sorted(graph.components):
        if selected_connectors is not None and designator not in selected_connectors:
            continue
        comp = graph.components[designator]
        if comp.dnp and not include_dnp:
            continue

        spec: ConnectorSpec | None = None
        matched_by = ""
        for field_name, query in (
            ("catalog_mpn", comp.mpn),
            ("catalog_lcsc", comp.lcsc),
            ("catalog_footprint", comp.footprint),
            ("catalog_name", comp.name),
            ("catalog_value", comp.value),
        ):
            if query:
                hit = catalog.lookup(query)
                if hit is not None:
                    spec = hit
                    matched_by = field_name
                    break

        if spec is not None:
            found.append(
                DiscoveredConnector(
                    designator=designator,
                    part_number=spec.part_number,
                    footprint=comp.footprint or (spec.footprint_aliases[0] if spec.footprint_aliases else spec.part_number),
                    catalog_spec=spec,
                    matched_by=matched_by,
                    dnp=comp.dnp,
                )
            )
        elif selected_connectors is not None or CONNECTOR_DESIGNATOR_RE.match(designator):
            found.append(
                DiscoveredConnector(
                    designator=designator,
                    part_number=comp.mpn or comp.value or comp.name or comp.footprint or designator,
                    footprint=comp.footprint or comp.name or designator,
                    catalog_spec=None,
                    matched_by="designator_heuristic",
                    dnp=comp.dnp,
                )
            )
    return found


def _opt_int_from_text(val: Any) -> int | None:
    if val is None or val == "":
        return None
    if is_exact_int(val):
        return val
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        return int(text)
    raise ValueError(f"期望整数，收到 {val!r}")


def parse_role_table(role_source: Path | Mapping[str, Any] | None) -> dict[str, Any]:
    """Load optional pin/net electrical role overrides from JSON or CSV."""
    if role_source is None:
        return {"by_pin": {}, "by_net": {}}
    if isinstance(role_source, Mapping):
        if "by_pin" in role_source or "by_net" in role_source:
            return {
                "by_pin": dict(role_source.get("by_pin", {})),
                "by_net": dict(role_source.get("by_net", {})),
            }
        return {"by_pin": {}, "by_net": dict(role_source)}

    path = Path(role_source)
    raw = path.read_bytes()
    if path.suffix.lower() == ".json":
        obj = strict_json_object(raw, str(path))
        return {
            "by_pin": dict(obj.get("by_pin", {})),
            "by_net": dict(obj.get("by_net", {})),
        }

    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    by_pin: dict[str, dict[str, Any]] = {}
    by_net: dict[str, dict[str, Any]] = {}
    for row in reader:
        cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
        conn = cleaned.get("connector") or cleaned.get("connector_ref") or ""
        cav = cleaned.get("cavity") or cleaned.get("cavity_id") or cleaned.get("pin") or ""
        net = cleaned.get("net") or cleaned.get("net_name") or ""
        if conn and cav:
            by_pin[f"{conn}.{cav}"] = cleaned
        elif net:
            by_net[net] = cleaned
    return {"by_pin": by_pin, "by_net": by_net}


def _parse_rail_voltage_mv(net_name: str) -> int | None:
    match = _RAIL_VOLTAGE_RE.match(net_name.strip())
    if not match:
        return None
    if match.group(1) is not None and match.group(2) is not None:
        whole = int(match.group(1))
        frac = match.group(2)
        scale = 1000 // (10 ** len(frac))
        return whole * 1000 + int(frac) * scale
    if match.group(3) is not None:
        return int(round(float(match.group(3)) * 1000.0))
    return None


def _attr_from_override(override: Mapping[str, Any], default_net: str) -> ElectricalAttr:
    protocol = str(override.get("protocol") or "CUSTOM")
    bus_group = str(override.get("bus_group") or protocol)
    role = str(override.get("role") or override.get("direction") or "bidir_pp")
    v_nom = _opt_int_from_text(override.get("voltage_nom_mv"))
    v_min = _opt_int_from_text(override.get("voltage_min_mv"))
    v_max = _opt_int_from_text(override.get("voltage_max_mv"))
    v_tol = _opt_int_from_text(override.get("max_tolerant_mv"))
    curr = _opt_int_from_text(override.get("current_ma"))
    active_low_raw = override.get("active_low")
    if isinstance(active_low_raw, str):
        active_low = active_low_raw.lower() == "true" if active_low_raw.lower() in ("true", "false") else None
    elif isinstance(active_low_raw, bool):
        active_low = active_low_raw
    else:
        active_low = None
    return ElectricalAttr(
        bus_group=bus_group,
        protocol=protocol,
        role=role,
        voltage_nom_mv=v_nom,
        voltage_min_mv=v_min if v_min is not None else v_nom,
        voltage_max_mv=v_max if v_max is not None else v_nom,
        max_tolerant_mv=v_tol if v_tol is not None else v_max,
        current_ma=curr,
        isolation_domain=str(override.get("isolation_domain") or "ISO0"),
        diff_pair_id=str(override["diff_pair_id"]) if override.get("diff_pair_id") else None,
        active_low=active_low,
        pull_type=str(override["pull_type"]) if override.get("pull_type") else None,
        pinmux_group=str(override["pinmux_group"]) if override.get("pinmux_group") else None,
        signal_name=str(override.get("signal") or override.get("signal_name") or default_net),
        direction=str(override.get("direction") or role),
    )


def infer_electrical_attr(
    net_name: str,
    *,
    pin_name: str = "",
    no_connected: bool = False,
    override: Mapping[str, Any] | None = None,
) -> ElectricalAttr:
    """Resolve electrical attributes deterministically from override or safe rail/NC rules."""
    if override:
        return _attr_from_override(override, net_name or "NC")
    if no_connected or not net_name or _NC_NET_RE.match(net_name):
        return ElectricalAttr(
            bus_group="NC",
            protocol="NC",
            role="nc",
            signal_name="NC",
            direction="nc",
        )
    if _SHIELD_NET_RE.match(net_name) or _SHIELD_NET_RE.match(pin_name):
        return ElectricalAttr(
            bus_group="SHIELD",
            protocol="SHIELD",
            role="chassis_shield",
            voltage_nom_mv=0,
            signal_name="SHIELD",
            direction="gnd",
        )
    if _GND_NET_RE.match(net_name):
        return ElectricalAttr(
            bus_group="GND_SYS",
            protocol="GND",
            role="gnd",
            voltage_nom_mv=0,
            voltage_min_mv=0,
            voltage_max_mv=0,
            max_tolerant_mv=0,
            signal_name="GND",
            direction="gnd",
        )
    rail_mv = _parse_rail_voltage_mv(net_name)
    if rail_mv is not None:
        return ElectricalAttr(
            bus_group=f"PWR_{rail_mv}MV",
            protocol="PWR",
            role="bidir_pwr",
            voltage_nom_mv=rail_mv,
            voltage_min_mv=rail_mv,
            voltage_max_mv=rail_mv,
            max_tolerant_mv=rail_mv,
            signal_name="PWR",
            direction="pwr",
        )
    return ElectricalAttr(
        bus_group=net_name,
        protocol="CUSTOM",
        role="bidir_pp",
        signal_name=net_name,
        direction="bidir",
    )


def build_board_artifact(
    graph: ParsedBoardGraph,
    *,
    catalog: ConnectorCatalog,
    family: str = "",
    revision: str = "rev1",
    role: str = "daughter",
    role_table: Mapping[str, Any] | None = None,
    selected_connectors: set[str] | None = None,
    tolerance_um: int = 100,
    trace_fn: Callable[[ParsedBoardGraph, str, str], tuple[tuple[str, ...], tuple[str, ...]]] | None = None,
) -> BoardArtifactV2:
    """Build a verified BoardArtifactV2 from any adapter's ParsedBoardGraph."""
    roles = parse_role_table(role_table)
    discovered = discover_connectors(graph, catalog, selected_connectors=selected_connectors)

    board_connectors: list[BoardConnectorV2] = []
    for item in discovered:
        comp = graph.components[item.designator]
        spec = item.catalog_spec
        pad_to_cavity = {c.default_pad: c.cavity_id for c in spec.cavities} if spec else {}

        # Optional PCB pad geometry check when coordinates exist and catalog matched
        pad_coords = {
            p.pin_number: (p.x_um, p.y_um)
            for p in comp.pins
            if p.x_um is not None and p.y_um is not None
        }
        geo_check: GeometryCheckResult | None = None
        if spec is not None and pad_coords:
            geo_check = verify_pcb_pad_geometry(
                spec,
                pad_coords,
                layer=comp.layer,
                rotation_deg=comp.rotation_deg,
                tolerance_um=tolerance_um,
            )

        pins_v2: list[BoardPinV2] = []
        for pin in comp.pins:
            cavity_id = pad_to_cavity.get(pin.pin_number, pin.pin_number)
            net_name = pin.net or graph.net_by_pin.get((item.designator, pin.pin_number), "")
            if not net_name:
                net_name = "NC"
            override = (
                roles["by_pin"].get(f"{item.designator}.{cavity_id}")
                or roles["by_pin"].get(f"{item.designator}.{pin.pin_number}")
                or roles["by_net"].get(net_name)
            )
            electrical = infer_electrical_attr(
                net_name,
                pin_name=pin.pin_name,
                no_connected=pin.no_connected,
                override=override,
            )
            if trace_fn is not None and not pin.no_connected and net_name != "NC":
                device_pins, series_comps = trace_fn(graph, item.designator, pin.pin_number)
            else:
                # Direct net peer IC pins when no multi-hop tracer injected
                peers = graph.nets.get(net_name, ())
                device_pins = tuple(
                    sorted(f"{d}.{p}" for d, p in peers if d != item.designator)
                )
                series_comps = ()

            # Optional 3-way conflict check when override declares expected_net or expected_device_pin
            if override:
                exp_net = override.get("expected_net") or override.get("net")
                if exp_net and net_name != "NC" and exp_net != net_name and f"{item.designator}.{cavity_id}" in roles["by_pin"]:
                    raise ConfirmationRequiredV2(
                        "ENDPOINT_NET",
                        f"{graph.board_id}.{item.designator}.{cavity_id}",
                        f"针表声明网络 {exp_net} 与 EDA 网表 {net_name} 冲突",
                    )
                exp_dev = override.get("expected_device_pin")
                if exp_dev and device_pins and exp_dev not in device_pins:
                    raise ConfirmationRequiredV2(
                        "TOPOLOGY_CONFLICT",
                        f"{graph.board_id}.{item.designator}.{cavity_id}",
                        f"针表预期连接器件引脚 {exp_dev}，但 EDA 网表实际追踪到 {list(device_pins)}（串联件 {list(series_comps)}）",
                    )

            sources: dict[str, str] = {
                "adapter": graph.source_adapter,
                "net": f"{graph.board_id}:{net_name}",
            }
            if spec is not None:
                sources["catalog"] = f"{spec.part_number} ({item.matched_by})"
            if geo_check is not None:
                sources["geometry"] = geo_check.detail
            if override and override.get("source"):
                sources["role_table"] = str(override["source"])

            pins_v2.append(
                BoardPinV2(
                    board_id=graph.board_id,
                    connector_ref=item.designator,
                    cavity_id=cavity_id,
                    pad_id=pin.pin_number,
                    net_name=net_name,
                    electrical=electrical,
                    device_pins=device_pins,
                    pin_names=(pin.pin_name,) if pin.pin_name else (),
                    series_components=series_comps,
                    x_um=pin.x_um,
                    y_um=pin.y_um,
                    sources=tuple(sorted(sources.items())),
                )
            )

        board_connectors.append(
            BoardConnectorV2(
                board_id=graph.board_id,
                connector_ref=item.designator,
                part_number=item.part_number,
                footprint_name=item.footprint,
                pins=tuple(pins_v2),
                layer=comp.layer,
                rotation_deg=comp.rotation_deg,
                x_um=comp.x_um,
                y_um=comp.y_um,
                geometry_verified=bool(geo_check.ok) if geo_check is not None else False,
                evidence_tier=graph.evidence_tier,
                source=f"{graph.source_adapter}:{item.designator}({item.matched_by})",
            )
        )

    nets_sorted = tuple(
        (net, tuple(sorted(f"{d}.{p}" for d, p in members)))
        for net, members in sorted(graph.nets.items())
    )
    digests_sorted = tuple(sorted(graph.digests.items()))
    identity_sorted = tuple(sorted(dict(graph.project_identity).items()))
    artifact_id = manifest_id(
        {
            "board_id": graph.board_id,
            "source_adapter": graph.source_adapter,
            "evidence_tier": graph.evidence_tier,
            "digests": dict(digests_sorted),
            "connectors": [to_plain_data(c) for c in board_connectors],
            "nets": {net: list(members) for net, members in nets_sorted},
        }
    )
    return BoardArtifactV2(
        artifact_id=artifact_id,
        board_id=graph.board_id,
        family=family or graph.board_id,
        revision=revision,
        role=role,
        source_adapter=graph.source_adapter,
        evidence_tier=graph.evidence_tier,
        connectors=tuple(board_connectors),
        nets=nets_sorted,
        digests=digests_sorted,
        editor_version=graph.editor_version,
        project_identity=identity_sorted,
    )
