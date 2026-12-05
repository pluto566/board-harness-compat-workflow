"""Pluggable EDA and tabular board adapters for harness_v2."""

from .base import (
    CONNECTOR_DESIGNATOR_RE,
    PROTEL_MEMBER_RE,
    DiscoveredConnector,
    ParsedBoardGraph,
    ParsedComponent,
    ParsedPin,
    SourceAdapter,
    build_board_artifact,
    discover_connectors,
    infer_electrical_attr,
    parse_protel2_netlist,
    parse_role_table,
)
from .jlceda_v2 import JlcedaV2Adapter
from .kicad import KiCadNetAdapter, parse_sexpr
from .protel_bom import ProtelBomAdapter
from .table_only import TableOnlyAdapter

ADAPTER_REGISTRY: dict[str, SourceAdapter] = {
    "jlceda-v2": JlcedaV2Adapter(),
    "kicad": KiCadNetAdapter(),
    "protel-bom": ProtelBomAdapter(),
    "table-only": TableOnlyAdapter(),
}


def get_adapter(name: str) -> SourceAdapter:
    if name not in ADAPTER_REGISTRY:
        raise KeyError(f"未知数据源适配器 {name!r}，支持 {sorted(ADAPTER_REGISTRY)}")
    return ADAPTER_REGISTRY[name]


__all__ = [
    "ADAPTER_REGISTRY",
    "CONNECTOR_DESIGNATOR_RE",
    "PROTEL_MEMBER_RE",
    "DiscoveredConnector",
    "JlcedaV2Adapter",
    "KiCadNetAdapter",
    "ParsedBoardGraph",
    "ParsedComponent",
    "ParsedPin",
    "ProtelBomAdapter",
    "SourceAdapter",
    "TableOnlyAdapter",
    "build_board_artifact",
    "discover_connectors",
    "get_adapter",
    "infer_electrical_attr",
    "parse_protel2_netlist",
    "parse_role_table",
    "parse_sexpr",
]
