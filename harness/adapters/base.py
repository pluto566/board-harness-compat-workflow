"""SourceAdapter protocol, connector discovery and board graph builder."""

from __future__ import annotations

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
    to_plain_data,
)
from ..io_utils import ConfirmationRequiredV2, ReadOnceStore, manifest_id, require
from .parsers import (
    PROTEL_MEMBER_RE,
    _GND_NET_RE,
    _NC_NET_RE,
    _RAIL_VOLTAGE_RE,
    _SHIELD_NET_RE,
    infer_electrical_attr,
    is_pcb_mechanical_footprint,
    parse_protel2_netlist,
    parse_role_table,
)

CONNECTOR_DESIGNATOR_RE = re.compile(
    r"^(?:(?:J|CN|CON|P|X|HDR)\d+[A-Z0-9_]*|(?:J|CN|CON|HDR)_[A-Z0-9_]+)$",
    re.IGNORECASE,
)


def input_bytes(path: Path, store: ReadOnceStore | None, description: str) -> bytes:
    """Read adapter inputs from the same bytes used for the workspace snapshot."""
    if store is not None:
        return store.get_bytes(path.relative_to(store.root).as_posix())
    require(path.is_file(), "MISSING_EVIDENCE", str(path), f"缺少 {description}")
    return path.read_bytes()
_XTAL_HINT_RE = re.compile(r"(?:CRYSTAL|XTAL|OSC|RESONATOR|\d+(?:\.\d+)?\s*[KM]HZ)", re.IGNORECASE)
_ALT_CONN_DES_RE = re.compile(r"^(?:JP|FPC|FFC)\d+[A-Z0-9_]*$", re.IGNORECASE)
_ALT_CONN_HINT_RE = re.compile(r"(?:CON|HDR|USB|KF\d|DC5|FPC|FFC|JST|MOLEX|WAFER|IPEX|HEADER)", re.IGNORECASE)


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
    rotation_deg: int | float = 0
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
        else:
            desc = f"{comp.footprint} {comp.name} {comp.value}"
            is_xtal = designator.upper().startswith("X") and bool(_XTAL_HINT_RE.search(desc))
            is_mech = is_pcb_mechanical_footprint({"footprint": comp.footprint, "name": comp.name})
            is_alt_conn = bool(_ALT_CONN_DES_RE.match(designator)) and bool(_ALT_CONN_HINT_RE.search(desc))
            is_std_conn = bool(CONNECTOR_DESIGNATOR_RE.match(designator)) and not is_xtal and not is_mech
            if selected_connectors is not None or is_std_conn or is_alt_conn:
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
        if comp.rotation_deg % 90:
            raise ConfirmationRequiredV2(
                "CONNECTOR_ROTATION", f"{graph.board_id}.{item.designator}",
                f"连接器 {item.designator} 旋转 {comp.rotation_deg}°，暂不能核验非直角焊盘几何，请核对。",
            )
        spec = item.catalog_spec
        pad_to_cavity = {c.default_pad: c.cavity_id for c in spec.cavities} if spec else {}
        mech_cavities = {c.cavity_id for c in spec.cavities if c.mechanical_only} if spec else set()
        mech_pads = {c.default_pad for c in spec.cavities if c.mechanical_only} if spec else set()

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
            if pin.pin_number in mech_pads or cavity_id in mech_cavities:
                continue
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
            if pin.no_connected and (electrical.protocol.upper() != "NC" or electrical.role.lower() != "nc"):
                raise ConfirmationRequiredV2(
                    "ENDPOINT_NET", f"{graph.board_id}.{item.designator}.{cavity_id}",
                    f"引脚实际未连接，不能沿用针表角色 {electrical.protocol}/{electrical.role}",
                )
            if trace_fn is not None and not pin.no_connected:
                device_pins, series_comps = trace_fn(graph, item.designator, pin.pin_number)
            else:
                peers = graph.nets.get(net_name, ())
                device_pins = tuple(
                    sorted(f"{d}.{p}" for d, p in peers if d != item.designator)
                )
                series_comps = ()

            if override:
                exp_net = override.get("expected_net") or override.get("net") or override.get("net_name")
                role_keys = (f"{item.designator}.{cavity_id}", f"{item.designator}.{pin.pin_number}")
                if (
                    exp_net
                    and exp_net != net_name
                    and not (_GND_NET_RE.match(str(exp_net)) and _GND_NET_RE.match(net_name))
                    and any(key in roles["by_pin"] for key in role_keys)
                ):
                    raise ConfirmationRequiredV2(
                        "ENDPOINT_NET",
                        f"{graph.board_id}.{item.designator}.{cavity_id}",
                        f"针表声明网络 {exp_net} 与 EDA 网表 {net_name} 冲突",
                    )
                exp_dev = override.get("expected_device_pin")
                if exp_dev and exp_dev not in device_pins:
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
            "family": family or graph.board_id,
            "role": role,
            "revision": revision,
            "selected_connectors": sorted(selected_connectors) if selected_connectors is not None else None,
            "project_identity": dict(identity_sorted),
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


__all__ = [
    "CONNECTOR_DESIGNATOR_RE",
    "PROTEL_MEMBER_RE",
    "_GND_NET_RE",
    "_NC_NET_RE",
    "_RAIL_VOLTAGE_RE",
    "_SHIELD_NET_RE",
    "DiscoveredConnector",
    "ParsedBoardGraph",
    "ParsedComponent",
    "ParsedPin",
    "SourceAdapter",
    "build_board_artifact",
    "discover_connectors",
    "infer_electrical_attr",
    "input_bytes",
    "parse_protel2_netlist",
    "parse_role_table",
]
