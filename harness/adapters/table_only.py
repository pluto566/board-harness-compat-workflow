"""Table-only pinout onboarding adapter (strictly tagged evidence_tier='table_only')."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..catalog.registry import ConnectorCatalog
from ..contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    to_plain_data,
)
from ..io_utils import (
    ReadOnceStore,
    manifest_id,
    require,
    sha256_bytes,
    strict_json_object,
)
from .base import (
    ParsedBoardGraph,
    ParsedComponent,
    ParsedPin,
    infer_electrical_attr,
)
from .inputs import input_bytes


def _read_table_rows(source_path: Path, store: ReadOnceStore | None = None) -> tuple[list[dict[str, Any]], str]:
    raw = input_bytes(source_path, store, "纯针表文件")
    digest = sha256_bytes(raw)
    if source_path.suffix.lower() == ".json":
        obj = strict_json_object(raw, str(source_path))
        rows = obj.get("pins")
        require(isinstance(rows, list) and bool(rows), "TABLE_SCHEMA", str(source_path), "JSON 针表需要非空 pins 数组")
        return [dict(r) for r in rows], digest

    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    require(bool(reader.fieldnames), "TABLE_SCHEMA", str(source_path), "CSV 针表缺少表头")
    rows = []
    for row in reader:
        cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
        if any(cleaned.values()):
            rows.append(cleaned)
    require(bool(rows), "TABLE_SCHEMA", str(source_path), "CSV 针表无有效数据行")
    return rows, digest


class TableOnlyAdapter:
    """Rapid onboarding adapter without EDA files; ALWAYS marks evidence_tier='table_only'."""

    adapter_name = "table-only"

    def parse_graph(
        self,
        source_path: Path,
        *,
        board_id: str,
        **_: Any,
    ) -> ParsedBoardGraph:
        path = Path(source_path)
        require(path.is_file(), "MISSING_EVIDENCE", str(path), "缺少纯针表文件")
        rows, digest = _read_table_rows(path)

        by_conn: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for idx, row in enumerate(rows, 1):
            row_board = str(row.get("board") or row.get("board_id") or board_id)
            if row_board != board_id:
                continue
            conn = str(row.get("connector") or row.get("connector_ref") or "J1")
            by_conn[conn].append(row)

        require(bool(by_conn), "TABLE_SCHEMA", str(path), f"针表中未找到板卡 {board_id!r} 的记录")

        components: dict[str, ParsedComponent] = {}
        net_by_pin: dict[tuple[str, str], str] = {}
        nets_mut: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for conn_ref, conn_rows in sorted(by_conn.items()):
            pins: list[ParsedPin] = []
            part_num = ""
            for row in conn_rows:
                cav = str(row.get("cavity") or row.get("cavity_id") or row.get("pin") or "")
                require(bool(cav), "TABLE_SCHEMA", str(path), f"{conn_ref} 存在空孔号")
                net = str(row.get("net") or row.get("net_name") or "NC")
                no_conn = net.upper() == "NC"
                if not part_num and row.get("part_number"):
                    part_num = str(row["part_number"])
                pins.append(ParsedPin(pin_number=cav, pin_name=str(row.get("signal") or ""), net="" if no_conn else net, no_connected=no_conn))
                if not no_conn:
                    net_by_pin[(conn_ref, cav)] = net
                    nets_mut[net].append((conn_ref, cav))
                    dev_pin = str(row.get("device_pin") or row.get("expected_device_pin") or "")
                    if "." in dev_pin:
                        dev, _, dpin = dev_pin.partition(".")
                        nets_mut[net].append((dev, dpin))
            components[conn_ref] = ParsedComponent(
                designator=conn_ref,
                name=part_num or conn_ref,
                mpn=part_num,
                pins=tuple(pins),
            )

        return ParsedBoardGraph(
            board_id=board_id,
            source_adapter=self.adapter_name,
            evidence_tier="table_only",
            components=components,
            nets={k: tuple(sorted(set(v))) for k, v in sorted(nets_mut.items())},
            net_by_pin=net_by_pin,
            digests={"pin_table": digest},
            editor_version=None,
            project_identity={"source_file": path.name},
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
        store: ReadOnceStore | None = None,
        selected_connectors: set[str] | None = None,
        **_: Any,
    ) -> BoardArtifactV2:
        path = Path(source_path)
        rows, digest = _read_table_rows(path, store)

        by_conn: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            row_board = str(row.get("board") or row.get("board_id") or board_id)
            if row_board != board_id:
                continue
            conn = str(row.get("connector") or row.get("connector_ref") or "J1")
            if selected_connectors is not None and conn not in selected_connectors:
                continue
            by_conn[conn].append(row)

        require(bool(by_conn), "TABLE_SCHEMA", str(path), f"针表中未找到板卡 {board_id!r} 的记录")

        connectors: list[BoardConnectorV2] = []
        nets_mut: dict[str, set[str]] = defaultdict(set)
        for conn_ref, conn_rows in sorted(by_conn.items()):
            part_num = ""
            pins_v2: list[BoardPinV2] = []
            seen_cav: set[str] = set()
            for idx, row in enumerate(conn_rows, 1):
                cav = str(row.get("cavity") or row.get("cavity_id") or row.get("pin") or "")
                require(bool(cav), "TABLE_SCHEMA", str(path), f"{conn_ref}[{idx}] 缺少 cavity")
                require(cav not in seen_cav, "DUPLICATE_ENDPOINT", str(path), f"{board_id}.{conn_ref}.{cav} 重复")
                seen_cav.add(cav)
                if not part_num and row.get("part_number"):
                    part_num = str(row["part_number"])
                net = str(row.get("net") or row.get("net_name") or "NC")
                no_conn = net.upper() == "NC"
                has_explicit_role = any(row.get(k) for k in ("protocol", "bus_group", "role", "voltage_nom_mv"))
                electrical = infer_electrical_attr(
                    net,
                    pin_name=str(row.get("signal") or ""),
                    no_connected=no_conn,
                    override=row if has_explicit_role else None,
                )
                dev_pin = str(row.get("device_pin") or row.get("expected_device_pin") or "")
                dev_pins = (dev_pin,) if dev_pin else ()
                if not no_conn:
                    nets_mut[net].add(f"{conn_ref}.{cav}")
                    if dev_pin:
                        nets_mut[net].add(dev_pin)
                sources = {
                    "adapter": self.adapter_name,
                    "evidence_warning": "table_only_unverified_by_eda",
                    "pin_table": str(row.get("source") or path.name),
                }
                pins_v2.append(
                    BoardPinV2(
                        board_id=board_id,
                        connector_ref=conn_ref,
                        cavity_id=cav,
                        pad_id=str(row.get("pad") or cav),
                        net_name=net,
                        electrical=electrical,
                        device_pins=dev_pins,
                        pin_names=(str(row.get("signal") or ""),) if row.get("signal") else (),
                        sources=tuple(sorted(sources.items())),
                    )
                )

            spec = catalog.lookup(part_num) if part_num else None
            canonical_part = spec.part_number if spec is not None else (part_num or f"UNDECLARED-{conn_ref}")
            connectors.append(
                BoardConnectorV2(
                    board_id=board_id,
                    connector_ref=conn_ref,
                    part_number=canonical_part,
                    footprint_name=spec.footprint_aliases[0] if (spec and spec.footprint_aliases) else canonical_part,
                    pins=tuple(pins_v2),
                    layer="top",
                    rotation_deg=0,
                    geometry_verified=False,
                    evidence_tier="table_only",
                    source=f"table-only:{path.name}#{conn_ref}",
                )
            )

        nets_sorted = tuple((net, tuple(sorted(members))) for net, members in sorted(nets_mut.items()))
        digests_sorted = (("pin_table", digest),)
        artifact_id = manifest_id(
            {
                "board_id": board_id,
                "family": family or board_id,
                "revision": revision,
                "role": role,
                "selected_connectors": sorted(selected_connectors) if selected_connectors is not None else None,
                "source_adapter": self.adapter_name,
                "evidence_tier": "table_only",
                "digests": dict(digests_sorted),
                "connectors": [to_plain_data(c) for c in connectors],
            }
        )
        return BoardArtifactV2(
            artifact_id=artifact_id,
            board_id=board_id,
            family=family or board_id,
            revision=revision,
            role=role,
            source_adapter=self.adapter_name,
            evidence_tier="table_only",
            connectors=tuple(connectors),
            nets=nets_sorted,
            digests=digests_sorted,
            editor_version=None,
            project_identity=(("source_file", path.name),),
        )
