"""Generic Protel2 `.net` (Altium/JLCEDA/OrCAD) + CSV BOM adapter."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..catalog.registry import ConnectorCatalog
from ..contracts import BoardArtifactV2
from ..io_utils import require, sha256_bytes
from .base import (
    ParsedBoardGraph,
    ParsedComponent,
    ParsedPin,
    build_board_artifact,
    parse_protel2_netlist,
)


def _parse_bom_csv(bom_path: Path) -> tuple[dict[str, dict[str, Any]], str]:
    raw = bom_path.read_bytes()
    digest = sha256_bytes(raw)
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    bom_by_des: dict[str, dict[str, Any]] = {}
    for row in reader:
        norm = {k.strip().lower(): (v.strip() if isinstance(v, str) else "") for k, v in row.items() if k}
        des_cell = (
            norm.get("designator")
            or norm.get("designators")
            or norm.get("ref")
            or norm.get("reference")
            or ""
        )
        if not des_cell:
            continue
        mpn = norm.get("mpn") or norm.get("manufacturer part") or norm.get("part number") or norm.get("comment") or ""
        lcsc = norm.get("lcsc") or norm.get("lcsc part") or norm.get("supplier part") or ""
        fp = norm.get("footprint") or norm.get("package") or ""
        val = norm.get("value") or norm.get("comment") or ""
        mfr = norm.get("manufacturer") or ""
        dnp_raw = (norm.get("dnp") or norm.get("do not populate") or "").lower()
        pop_raw = (norm.get("populate") or norm.get("add into bom") or "yes").lower()
        dnp = dnp_raw in ("true", "yes", "1", "dnp") or pop_raw in ("false", "no", "0")
        for des in [item.strip() for item in des_cell.replace(";", ",").split(",") if item.strip()]:
            bom_by_des[des] = {
                "mpn": mpn,
                "lcsc": lcsc,
                "footprint": fp,
                "value": val,
                "manufacturer": mfr,
                "dnp": dnp,
            }
    return bom_by_des, digest


class ProtelBomAdapter:
    """Adapter combining a generic Protel2 `.net` file with optional CSV BOM and role table."""

    adapter_name = "protel-bom"

    def parse_graph(
        self,
        source_path: Path,
        *,
        board_id: str,
        bom_path: Path | None = None,
        **_: Any,
    ) -> ParsedBoardGraph:
        net_path = Path(source_path)
        require(net_path.is_file(), "MISSING_EVIDENCE", str(net_path), "缺少 Protel2 网表文件")
        net_bytes = net_path.read_bytes()
        comp_props, net_by_pin, nets = parse_protel2_netlist(net_bytes, str(net_path))
        digests: dict[str, str] = {"netlist": sha256_bytes(net_bytes)}

        bom_meta: dict[str, dict[str, Any]] = {}
        if bom_path is not None:
            bp = Path(bom_path)
            require(bp.is_file(), "MISSING_EVIDENCE", str(bp), "缺少 BOM CSV 文件")
            bom_meta, bom_digest = _parse_bom_csv(bp)
            digests["bom.csv"] = bom_digest

        pins_by_comp: dict[str, list[ParsedPin]] = {des: [] for des in comp_props}
        for (des, pin_num), net_name in sorted(net_by_pin.items()):
            pins_by_comp.setdefault(des, []).append(
                ParsedPin(pin_number=pin_num, pin_name="", net=net_name, no_connected=False)
            )

        components: dict[str, ParsedComponent] = {}
        for des in sorted(set(comp_props) | set(pins_by_comp) | set(bom_meta)):
            props = comp_props.get(des, {})
            bom = bom_meta.get(des, {})
            pins = sorted(
                pins_by_comp.get(des, ()),
                key=lambda p: (0, int(p.pin_number)) if p.pin_number.isdigit() else (1, p.pin_number),
            )
            dnp = bool(bom.get("dnp", False)) or props.get("Add into BOM", "").lower() == "no"
            components[des] = ParsedComponent(
                designator=des,
                name=props.get("PARTTYPE") or props.get("Name") or bom.get("value", ""),
                value=bom.get("value") or props.get("PARTTYPE", ""),
                footprint=bom.get("footprint") or props.get("FOOTPRINT", ""),
                mpn=bom.get("mpn") or props.get("MPN") or props.get("Manufacturer Part", ""),
                lcsc=bom.get("lcsc") or props.get("LCSC") or props.get("Supplier Part", ""),
                manufacturer=bom.get("manufacturer", ""),
                dnp=dnp,
                add_into_bom=not dnp,
                pins=tuple(pins),
            )

        return ParsedBoardGraph(
            board_id=board_id,
            source_adapter=self.adapter_name,
            evidence_tier="eda_verified",
            components=components,
            nets=nets,
            net_by_pin=net_by_pin,
            digests=digests,
            editor_version="Protel2",
            project_identity={"netlist_file": net_path.name},
        )

    def load_board(
        self,
        source_path: Path,
        *,
        board_id: str,
        catalog: ConnectorCatalog,
        role_table: Mapping[str, Any] | None = None,
        family: str = "",
        revision: str = "rev1",
        role: str = "daughter",
        selected_connectors: set[str] | None = None,
        trace_fn: Callable[[ParsedBoardGraph, str, str], tuple[tuple[str, ...], tuple[str, ...]]] | None = None,
        **options: Any,
    ) -> BoardArtifactV2:
        graph = self.parse_graph(source_path, board_id=board_id, **options)
        return build_board_artifact(
            graph,
            catalog=catalog,
            family=family,
            revision=revision,
            role=role,
            role_table=role_table,
            selected_connectors=selected_connectors,
            trace_fn=trace_fn,
        )
