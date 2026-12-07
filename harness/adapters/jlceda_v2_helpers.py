"""Helper utilities and PCB board selection guards for `JlcedaV2Adapter`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from ..io_utils import ConfirmationRequiredV2, require


@dataclass(frozen=True)
class SelectedPcbBoard:
    """Resolved PCB board selection and associated schematic mapping metadata."""

    pcb_obj: dict[str, Any] | None
    pcb_name: str
    sch_uuid: str | None
    has_board_mapping: bool
    is_multi_board: bool
    pcb_comp_list: list[dict[str, Any]]


def _layer_name(raw_layer: Any) -> str:
    if raw_layer in (1, "1", "top", "Top", "TopLayer", "TOP"):
        return "top"
    if raw_layer in (2, "2", "bottom", "Bottom", "BottomLayer", "BOTTOM"):
        return "bottom"
    return "top"


def _norm_rotation(raw_rot: Any, *, layer: str = "top") -> int:
    if isinstance(raw_rot, bool) or raw_rot is None:
        val = 0
    else:
        val = int(round(float(raw_rot))) % 360
    # JLCEDA Pro mirrors bottom-layer footprints across the X axis (equivalent to Y-mirror + 180 deg).
    if layer == "bottom":
        val = (val + 180) % 360
    return val


def _footprint_name(raw_fp: Any) -> str:
    if isinstance(raw_fp, dict):
        return str(raw_fp.get("name") or "")
    return str(raw_fp or "")


def _resolve_export_files(source_path: Path, netlist_path: Path | None) -> tuple[Path, Path | None]:
    path = Path(source_path)
    if path.is_dir():
        export_file = path / "export.json"
        if netlist_path is None:
            nets = sorted(path.glob("*.net"))
            netlist_path = nets[0] if len(nets) == 1 else None
        return export_file, netlist_path
    if netlist_path is None:
        sibling_nets = sorted(path.parent.glob("*.net"))
        if len(sibling_nets) == 1:
            netlist_path = sibling_nets[0]
    return path, netlist_path


def _format_available_pcbs(entries: Sequence[Any], fallback_meta: Any = None) -> list[str]:
    def _collect(raw_items: Any) -> list[str]:
        if not isinstance(raw_items, list):
            return []
        out: list[str] = []
        seen: set[tuple[str, str]] = set()
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            uid = str(entry.get("uuid") or "").strip()
            key = (name, uid)
            if key in seen or not (name or uid):
                continue
            seen.add(key)
            if name and uid:
                out.append(f"{name} (uuid={uid})")
            else:
                out.append(name or f"uuid={uid}")
        return out

    found = _collect(list(entries))
    return found if found else _collect(fallback_meta)


def _raise_unknown_pcb(
    export_file: Path,
    fragment: str,
    *,
    pcb_name: str | None,
    pcb_uuid: str | None,
    available: list[str],
) -> NoReturn:
    req_parts: list[str] = []
    if pcb_name is not None:
        req_parts.append(f"pcb_name={pcb_name!r}")
    if pcb_uuid is not None:
        req_parts.append(f"pcb_uuid={pcb_uuid!r}")
    req_desc = ", ".join(req_parts)
    avail_desc = ", ".join(available) if available else "无"
    raise ConfirmationRequiredV2(
        "UNKNOWN_PCB",
        f"{export_file}#{fragment}",
        f"未找到指定的 PCB（{req_desc}），禁止跳过 PCB 焊盘三路互证；工程内可用 PCB: [{avail_desc}]",
        suggestions=tuple(f"可用 PCB: {item}" for item in available),
    )


def select_pcb_board(
    data: Mapping[str, Any],
    *,
    export_file: Path,
    pages_meta: list[dict[str, Any]],
    capture: Mapping[str, Any],
    pcb_name: str | None,
    pcb_uuid: str | None,
) -> SelectedPcbBoard:
    """Resolve target PCB board; fail closed with AMBIGUOUS_PCB or UNKNOWN_PCB."""
    explicit_pcb = pcb_name is not None or pcb_uuid is not None

    if "pcbBoards" in data:
        boards = data.get("pcbBoards")
        require(isinstance(boards, list), "EXPORT_SCHEMA", f"{export_file}#pcbBoards", "pcbBoards 需为数组")
        assert isinstance(boards, list)
        sch_uuids = {p.get("parentSchematicUuid") for p in pages_meta if p.get("parentSchematicUuid")}
        is_multi_board = len(boards) > 1 or len(sch_uuids) > 1
        filtered = [
            b
            for b in boards
            if isinstance(b, dict)
            and (pcb_uuid is None or b.get("uuid") == pcb_uuid)
            and (pcb_name is None or b.get("name") == pcb_name)
        ]
        if len(filtered) > 1:
            names = [str(b.get("name") or b.get("uuid")) for b in filtered]
            raise ConfirmationRequiredV2(
                "AMBIGUOUS_PCB",
                f"{export_file}#pcbBoards",
                f"工程包含多块 PCB {names}，请通过 pcb_name 或 pcb_uuid 明确指定",
            )
        if explicit_pcb and not filtered:
            _raise_unknown_pcb(
                export_file,
                "pcbBoards",
                pcb_name=pcb_name,
                pcb_uuid=pcb_uuid,
                available=_format_available_pcbs(boards, data.get("pcbs")),
            )
        if filtered:
            selected_pcb_obj = filtered[0]
            selected_pcb_name = str(selected_pcb_obj.get("name") or "")
            pcb_comp_list = list(selected_pcb_obj.get("components") or [])
            selected_sch_uuid: str | None = None
            has_board_mapping = False
            if "schematicUuid" in selected_pcb_obj:
                selected_sch_uuid = selected_pcb_obj.get("schematicUuid")
                has_board_mapping = True
            else:
                pcb_uid = selected_pcb_obj.get("uuid")
                for bi in capture.get("boards") or []:
                    if isinstance(bi, dict) and bi.get("pcbUuid") == pcb_uid:
                        selected_sch_uuid = bi.get("schematicUuid")
                        has_board_mapping = True
                        break
            return SelectedPcbBoard(
                pcb_obj=selected_pcb_obj,
                pcb_name=selected_pcb_name,
                sch_uuid=selected_sch_uuid,
                has_board_mapping=has_board_mapping,
                is_multi_board=is_multi_board,
                pcb_comp_list=pcb_comp_list,
            )
        return SelectedPcbBoard(
            pcb_obj=None,
            pcb_name="",
            sch_uuid=None,
            has_board_mapping=False,
            is_multi_board=is_multi_board,
            pcb_comp_list=[],
        )

    if isinstance(data.get("pcbComponents"), list):
        pcbs_meta = [p for p in (data.get("pcbs") or []) if isinstance(p, dict)]
        if explicit_pcb:
            matched_meta = [
                p
                for p in pcbs_meta
                if (pcb_uuid is None or p.get("uuid") == pcb_uuid)
                and (pcb_name is None or p.get("name") == pcb_name)
            ]
            if not matched_meta:
                _raise_unknown_pcb(
                    export_file,
                    "pcbs",
                    pcb_name=pcb_name,
                    pcb_uuid=pcb_uuid,
                    available=_format_available_pcbs(pcbs_meta),
                )
            selected_name = str(matched_meta[0].get("name") or "")
        else:
            selected_name = str(pcbs_meta[0].get("name") or "") if pcbs_meta else ""
        return SelectedPcbBoard(
            pcb_obj=None,
            pcb_name=selected_name,
            sch_uuid=None,
            has_board_mapping=False,
            is_multi_board=False,
            pcb_comp_list=list(data["pcbComponents"]),
        )

    if explicit_pcb:
        _raise_unknown_pcb(
            export_file,
            "pcbBoards",
            pcb_name=pcb_name,
            pcb_uuid=pcb_uuid,
            available=_format_available_pcbs(data.get("pcbs") or []),
        )
    return SelectedPcbBoard(
        pcb_obj=None,
        pcb_name="",
        sch_uuid=None,
        has_board_mapping=False,
        is_multi_board=False,
        pcb_comp_list=[],
    )


__all__ = [
    "SelectedPcbBoard",
    "_footprint_name",
    "_layer_name",
    "_norm_rotation",
    "_resolve_export_files",
    "select_pcb_board",
]
