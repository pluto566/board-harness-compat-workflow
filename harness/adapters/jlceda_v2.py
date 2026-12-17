"""JLCEDA Pro V2 adapter supporting multi-sheet schematics, multi-PCB, BOM attrs and NC pins."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..catalog.geometry import mil_to_um
from ..catalog.registry import ConnectorCatalog
from ..contracts import SCHEMA_BOARD_EXPORT_V2, BoardArtifactV2
from ..io_utils import (
    ConfirmationRequiredV2,
    ReadOnceStore,
    is_exact_int,
    require,
    sha256_bytes,
    strict_json_object,
)
from .base import (
    ParsedBoardGraph,
    ParsedComponent,
    ParsedPin,
    build_board_artifact,
    parse_protel2_netlist,
)
from .inputs import input_bytes
from .jlceda_v2_helpers import (
    _footprint_name,
    _layer_name,
    _norm_rotation,
    _resolve_export_files,
    select_pcb_board,
)
from .parsers import is_pcb_mechanical_footprint, nets_equivalent, parse_sch_netlist_json


class JlcedaV2Adapter:
    """Adapter for JLCEDA Pro `board-export/2` (and backward-compatible `board-export/1`)."""

    adapter_name = "jlceda-v2"

    def parse_graph(
        self,
        source_path: Path,
        *,
        board_id: str,
        netlist_path: Path | None = None,
        pcb_name: str | None = None,
        pcb_uuid: str | None = None,
        store: ReadOnceStore | None = None,
        discovered_netlist: Path | None = None,
        **_: Any,
    ) -> ParsedBoardGraph:
        if store is None:
            export_file, net_file = _resolve_export_files(source_path, netlist_path)
        else:
            export_file, net_file = source_path, netlist_path or discovered_netlist
        export_bytes = input_bytes(export_file, store, "export.json")
        data = strict_json_object(export_bytes, str(export_file))

        schema = data.get("schema")
        require(
            schema in (SCHEMA_BOARD_EXPORT_V2, "board-export/1"),
            "EXPORT_SCHEMA",
            f"{export_file}#schema",
            f"不支持的导出格式 {schema!r}",
        )
        require(data.get("errors") == [], "EXPORT_ERRORS", f"{export_file}#errors", f"导出存在错误: {data.get('errors')}")

        digests: dict[str, str] = {"export.json": sha256_bytes(export_bytes)}
        capture = data.get("capture") if isinstance(data.get("capture"), dict) else {}
        pages_meta = [p for p in (data.get("schematicPages") or []) if isinstance(p, dict)]

        # Select PCB board first (V2 multi-PCB or V1 flat pcbComponents; fail closed on UNKNOWN_PCB)
        selected = select_pcb_board(
            data,
            export_file=export_file,
            pages_meta=pages_meta,
            capture=capture,
            pcb_name=pcb_name,
            pcb_uuid=pcb_uuid,
        )
        selected_pcb_obj = selected.pcb_obj
        selected_pcb_name = selected.pcb_name
        selected_sch_uuid = selected.sch_uuid
        has_board_mapping = selected.has_board_mapping
        is_multi_board = selected.is_multi_board
        pcb_comp_list = selected.pcb_comp_list

        # Optional Protel2 netlist verification & parsing (skip mismatched auto-discovered multi-board .net)
        protel_meta = data.get("protel2")
        protel_components: dict[str, dict[str, str]] = {}
        protel_net_by_pin: dict[tuple[str, str], str] = {}
        protel_nets: dict[str, tuple[tuple[str, str], ...]] = {}
        protel_matches_board = not (
            netlist_path is None
            and is_multi_board
            and isinstance(protel_meta, dict)
            and protel_meta.get("schematicUuid") not in (None, selected_sch_uuid)
        )
        if net_file is not None and protel_matches_board:
            net_bytes = input_bytes(net_file, store, "Protel2 网表")
            net_sha = sha256_bytes(net_bytes)
            digests["netlist"] = net_sha
            if isinstance(protel_meta, dict):
                if "size" in protel_meta:
                    require(
                        is_exact_int(protel_meta["size"]) and protel_meta["size"] == len(net_bytes),
                        "EXPORT_NETLIST",
                        f"{export_file}#protel2.size",
                        f"网表大小不一致：export={protel_meta['size']}，实际={len(net_bytes)}",
                    )
                if protel_meta.get("sha256"):
                    require(
                        str(protel_meta["sha256"]).lower() == net_sha,
                        "EXPORT_DIGEST",
                        f"{export_file}#protel2.sha256",
                        f"网表 SHA-256 不一致：export={protel_meta['sha256']}，实际={net_sha}",
                    )
            protel_components, protel_net_by_pin, protel_nets = parse_protel2_netlist(net_bytes, str(net_file))

        sch_net_raw = selected_pcb_obj.get("schNetlistJson") if selected_pcb_obj else None
        if sch_net_raw is None:
            top_sch_uid = data.get("schNetlistSchematicUuid")
            if not is_multi_board or top_sch_uid == selected_sch_uuid:
                sch_net_raw = data.get("schNetlistJson")
        sch_net_map = parse_sch_netlist_json(sch_net_raw, str(export_file))

        # Merge multi-sheet schematic components scoped to the selected board
        sch_comps_raw = data.get("schComponents")
        require(isinstance(sch_comps_raw, list), "EXPORT_SCHEMA", f"{export_file}#schComponents", "需要 schComponents 数组")
        if is_multi_board and selected_pcb_obj is not None and has_board_mapping:
            if selected_sch_uuid:
                allowed_sheets = {p.get("uuid") for p in pages_meta if p.get("parentSchematicUuid") == selected_sch_uuid}
                sch_comps_raw = [
                    c for c in sch_comps_raw
                    if isinstance(c, dict)
                    and (c.get("schematicUuid") == selected_sch_uuid or c.get("sheetUuid") in allowed_sheets)
                ]
            else:
                sch_comps_raw = []

        merged_meta: dict[str, dict[str, Any]] = {}
        merged_pins: dict[str, dict[str, dict[str, Any]]] = {}
        merged_sheets: dict[str, list[str]] = {}
        for idx, scomp in enumerate(sch_comps_raw):
            loc = f"{export_file}#schComponents[{idx}]"
            require(isinstance(scomp, dict), "EXPORT_SCHEMA", loc, "原理图器件需为对象")
            des = str(scomp.get("designator") or "")
            require(bool(des), "EXPORT_SCHEMA", f"{loc}.designator", "缺少位号")
            sheet_name = str(scomp.get("sheetName") or "P1")
            if des not in merged_meta:
                merged_meta[des] = {
                    "name": str(scomp.get("name") or ""),
                    "value": str(scomp.get("value") or ""),
                    "footprint": _footprint_name(scomp.get("footprint")),
                    "mpn": str(scomp.get("mpn") or ""),
                    "lcsc": str(scomp.get("lcsc") or ""),
                    "manufacturer": str(scomp.get("manufacturer") or ""),
                    "dnp": bool(scomp.get("dnp", False)),
                    "add_into_bom": bool(scomp.get("addIntoBom", True)),
                }
                merged_pins[des] = {}
                merged_sheets[des] = []
            if sheet_name not in merged_sheets[des]:
                merged_sheets[des].append(sheet_name)
            for field_dst, field_src in (("mpn", "mpn"), ("lcsc", "lcsc"), ("value", "value"), ("manufacturer", "manufacturer")):
                if not merged_meta[des][field_dst] and scomp.get(field_src):
                    merged_meta[des][field_dst] = str(scomp[field_src])
            if not merged_meta[des]["footprint"]:
                merged_meta[des]["footprint"] = _footprint_name(scomp.get("footprint"))

            for p in scomp.get("pins") or []:
                if not isinstance(p, dict):
                    continue
                pnum = str(p.get("pinNumber") or "")
                require(bool(pnum), "PIN_SET", f"{loc}.pins", f"{des} 存在空引脚号")
                require(pnum not in merged_pins[des], "DUPLICATE_PIN", f"{loc}.pins[{pnum}]", f"重复引脚 {des}.{pnum}")
                merged_pins[des][pnum] = p

        pcb_by_des: dict[str, dict[str, Any]] = {}
        pcb_pads_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        pcb_pins_by_des: dict[str, set[str]] = {}
        pcb_net_members: dict[str, set[tuple[str, str]]] = {}
        for idx, pcomp in enumerate(pcb_comp_list):
            if not isinstance(pcomp, dict):
                continue
            des = str(pcomp.get("designator") or "")
            if not des:
                continue
            if des in pcb_by_des:
                if (
                    des not in merged_meta
                    and des not in protel_components
                    and is_pcb_mechanical_footprint(pcb_by_des[des])
                    and is_pcb_mechanical_footprint(pcomp)
                ):
                    continue
                require(False, "DUPLICATE_COMPONENT", f"{export_file}#pcb[{idx}]", f"重复 PCB 位号 {des}")
            pcb_by_des[des] = pcomp
            for pad in pcomp.get("pads") or []:
                if not isinstance(pad, dict):
                    continue
                pnum = str(pad.get("padNumber") or "")
                if pnum:
                    previous_pad = pcb_pads_by_key.get((des, pnum))
                    if previous_pad is not None:
                        previous_net = str(previous_pad.get("net") or "")
                        current_net = str(pad.get("net") or "")
                        if previous_net and current_net and previous_net != current_net:
                            raise ConfirmationRequiredV2(
                                "PAD_NET_CONFLICT", f"{export_file}#pcb[{des}].pads[{pnum}]",
                                f"{des}.{pnum} 同号焊盘网络冲突 {sorted([previous_net, current_net])!r}",
                            )
                        # Mounting tabs may repeat a pad number with no net. Keep the
                        # sole known net, but never certify a made-up pad position.
                        pad = {**pad, "net": current_net or previous_net}
                        if any(previous_pad.get(k) != pad.get(k) for k in ("x", "y")):
                            pad.update(x=None, y=None)
                    pcb_pads_by_key[(des, pnum)] = pad
                    pcb_pins_by_des.setdefault(des, set()).add(pnum)
                    pnet = str(pad.get("net") or "")
                    if pnet:
                        pcb_net_members.setdefault(pnet, set()).add((des, pnum))

        sch_json_net_members: dict[str, set[tuple[str, str]]] = {}
        for key, (_, snet) in sch_net_map.items():
            if snet:
                sch_json_net_members.setdefault(snet, set()).add(key)
        protel_net_members = {k: set(v) for k, v in protel_nets.items()}

        protel_pins_by_des: dict[str, set[str]] = {}
        for d, pn in protel_net_by_pin:
            protel_pins_by_des.setdefault(d, set()).add(pn)

        # Build unified ParsedComponents and cross-verify nets across Protel2, schNetlistJson, and PCB pads
        components: dict[str, ParsedComponent] = {}
        net_by_pin: dict[tuple[str, str], str] = {}
        nets_mut: dict[str, list[tuple[str, str]]] = {}

        all_designators = sorted(set(merged_meta) | set(pcb_by_des) | set(protel_components))
        for des in all_designators:
            meta = merged_meta.get(des, {})
            pcomp = pcb_by_des.get(des, {})
            protel_props = protel_components.get(des, {})

            dnp = bool(meta.get("dnp", False)) or (meta.get("add_into_bom") is False)
            footprint = meta.get("footprint") or _footprint_name(pcomp.get("footprint")) or protel_props.get("FOOTPRINT", "")
            mpn = meta.get("mpn") or protel_props.get("Manufacturer Part") or protel_props.get("MPN") or ""
            lcsc = meta.get("lcsc") or protel_props.get("Supplier Part") or protel_props.get("LCSC") or ""
            value = meta.get("value") or protel_props.get("Value") or ""
            name = meta.get("name") or str(pcomp.get("name") or "") or protel_props.get("PARTTYPE", "")

            pin_nums = set(merged_pins.get(des, ()))
            if des in pcb_pins_by_des:
                pin_nums.update(pcb_pins_by_des[des])
            if des in protel_pins_by_des:
                pin_nums.update(protel_pins_by_des[des])

            parsed_pins: list[ParsedPin] = []
            for pnum in sorted(pin_nums, key=lambda s: (0, int(s)) if s.isdigit() else (1, s)):
                sch_pin = merged_pins.get(des, {}).get(pnum, {})
                pcb_pad = pcb_pads_by_key.get((des, pnum), {})
                no_conn = bool(sch_pin.get("noConnected", False))

                protel_net = protel_net_by_pin.get((des, pnum), "")
                sch_json_entry = sch_net_map.get((des, pnum))
                sch_json_net = sch_json_entry[1] if sch_json_entry else ""
                pcb_net = str(pcb_pad.get("net") or "")

                if no_conn and not dnp and any((protel_net, sch_json_net, pcb_net)):
                    raise ConfirmationRequiredV2(
                        "NET_MISMATCH", f"{export_file}#{des}.{pnum}",
                        "原理图标记 noConnected，但网表或 PCB 仍有网络记录，请核对。",
                    )

                # Triple net cross-check for populated connected pins
                if not dnp and not no_conn:
                    if protel_net and pcb_net and not nets_equivalent(
                        protel_net, protel_net_members.get(protel_net, set()),
                        pcb_net, pcb_net_members.get(pcb_net, set()),
                    ):
                        raise ConfirmationRequiredV2(
                            "NET_MISMATCH",
                            f"{export_file}#pcb[{des}].pads[{pnum}]",
                            f"PCB 焊盘网络 {pcb_net!r} 与 Protel2 网表 {protel_net!r} 不一致",
                        )
                    if protel_net and sch_json_net and not nets_equivalent(
                        protel_net, protel_net_members.get(protel_net, set()),
                        sch_json_net, sch_json_net_members.get(sch_json_net, set()),
                    ):
                        raise ConfirmationRequiredV2(
                            "NET_MISMATCH",
                            f"{export_file}#schNetlistJson[{des}.{pnum}]",
                            f"原理图 JSON 网表 {sch_json_net!r} 与 Protel2 网表 {protel_net!r} 不一致",
                        )
                    if sch_json_net and pcb_net and not nets_equivalent(
                        sch_json_net, sch_json_net_members.get(sch_json_net, set()),
                        pcb_net, pcb_net_members.get(pcb_net, set()),
                    ):
                        raise ConfirmationRequiredV2(
                            "NET_MISMATCH",
                            f"{export_file}#pcb[{des}].pads[{pnum}]",
                            f"PCB 焊盘网络 {pcb_net!r} 与原理图 JSON 网表 {sch_json_net!r} 不一致",
                        )

                resolved_net = "" if no_conn else (protel_net or sch_json_net or pcb_net)
                if resolved_net:
                    net_by_pin[(des, pnum)] = resolved_net
                    nets_mut.setdefault(resolved_net, []).append((des, pnum))

                px_um = mil_to_um(pcb_pad["x"]) if "x" in pcb_pad and pcb_pad["x"] is not None else None
                py_um = mil_to_um(pcb_pad["y"]) if "y" in pcb_pad and pcb_pad["y"] is not None else None
                parsed_pins.append(
                    ParsedPin(
                        pin_number=pnum,
                        pin_name=str(sch_pin.get("pinName") or (sch_json_entry[0] if sch_json_entry else "")),
                        net=resolved_net,
                        no_connected=no_conn or not resolved_net,
                        pin_type=str(sch_pin.get("pinType") or ""),
                        x_um=px_um,
                        y_um=py_um,
                    )
                )

            comp_x_um = mil_to_um(pcomp["x"]) if "x" in pcomp and pcomp["x"] is not None else 0
            comp_y_um = mil_to_um(pcomp["y"]) if "y" in pcomp and pcomp["y"] is not None else 0
            components[des] = ParsedComponent(
                designator=des,
                name=name,
                value=value,
                footprint=footprint,
                mpn=mpn,
                lcsc=lcsc,
                manufacturer=str(meta.get("manufacturer") or ""),
                dnp=dnp,
                add_into_bom=bool(meta.get("add_into_bom", True)),
                layer=_layer_name(pcomp.get("layer")),
                rotation_deg=_norm_rotation(pcomp.get("rotation"), layer=_layer_name(pcomp.get("layer"))),
                x_um=comp_x_um,
                y_um=comp_y_um,
                pins=tuple(parsed_pins),
                sheet_names=tuple(merged_sheets.get(des, ())),
            )

        # Ensure any nets exclusively in Protel2 are also represented
        for net_name, members in protel_nets.items():
            if net_name not in nets_mut:
                nets_mut[net_name] = list(members)

        project = data.get("project") if isinstance(data.get("project"), dict) else {}
        identity: dict[str, str] = {}
        if project.get("uuid"):
            identity["project_uuid"] = str(project["uuid"])
        if project.get("name"):
            identity["project_name"] = str(project["name"])
        if selected_pcb_name:
            identity["pcb_name"] = selected_pcb_name
        identity["schema"] = str(schema)
        identity["sheet_count"] = str(len(data.get("schematicPages") or []))

        return ParsedBoardGraph(
            board_id=board_id,
            source_adapter=self.adapter_name,
            evidence_tier="eda_verified",
            components=components,
            nets={k: tuple(sorted(set(v))) for k, v in sorted(nets_mut.items())},
            net_by_pin=net_by_pin,
            digests=digests,
            editor_version=str(capture["editorVersion"]) if capture.get("editorVersion") else None,
            project_identity=identity,
            pcb_name=selected_pcb_name,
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
