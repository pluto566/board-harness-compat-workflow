"""Resolve explicit and implicit board files once before computing the cache key."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters.jlceda_v2_helpers import _resolve_export_files
from ..io_utils import ReadOnceStore, atomic_write_bytes, manifest_id, require


@dataclass(frozen=True)
class BoardInputs:
    source: Path
    options: dict[str, Any]
    store: ReadOnceStore
    source_id: str


def read_board_inputs(root: Path, entry: dict[str, Any]) -> BoardInputs:
    source = root / entry["source"]
    paths = {f"{key}_path": root / entry[key] for key in ("netlist", "bom", "pcb") if entry.get(key)}
    if entry["adapter"] == "jlceda-v2":
        source, netlist = _resolve_export_files(source, paths.get("netlist_path"))
        if netlist is not None and "netlist_path" not in paths:
            paths["discovered_netlist"] = netlist
    elif entry["adapter"] == "kicad" and "pcb_path" not in paths:
        pcb = source.with_suffix(".kicad_pcb")
        if pcb.is_file():
            paths["pcb_path"] = pcb

    files = {}
    for key, path in {"source": source, **paths}.items():
        require(path.is_relative_to(root), "INVALID_PATH", str(path), "板卡文件必须在工作区内")
        files[key] = path.relative_to(root).as_posix()
    names = set(files.values())
    if entry.get("role_table"):
        names.add(Path(entry["role_table"]).as_posix())
    store = ReadOnceStore.load(root, sorted(names))
    selectors = {key: entry[key] for key in ("pcb_name", "pcb_uuid") if entry.get(key)}
    # Role tables may evolve during confirmation. The source they describe may not.
    source_id = manifest_id({
        "board": {key: entry.get(key) for key in ("board_id", "adapter", "family", "revision", "role")},
        "selection": selectors,
        "files": {key: (name, store.digests[name]) for key, name in files.items()},
    })
    require(entry.get("role_source_id", source_id) == source_id, "STALE_ROLE_CONFIRMATIONS", str(source),
            "角色表所依据的板卡版本、选板参数或工程文件已改变，请重新生成工作区并确认。")
    return BoardInputs(source, {**paths, **selectors}, store, source_id)


def _copy_if_different(src: Path, dst: Path) -> None:
    if src.resolve() != dst.resolve():
        atomic_write_bytes(dst, src.read_bytes())


def _copy_board_sources(
    out_root: Path, board_id: str, adapter_name: str, source_path: Path,
) -> tuple[str, str | None, str | None, list[str]]:
    if adapter_name == "kicad":
        dst_rel = f"boards/{board_id}/{source_path.name}"
        _copy_if_different(source_path, out_root / dst_rel)
        written = [dst_rel]
        pcb_rel: str | None = None
        sibling_pcb = source_path.with_suffix(".kicad_pcb")
        if sibling_pcb.is_file():
            pcb_rel = f"boards/{board_id}/{sibling_pcb.name}"
            _copy_if_different(sibling_pcb, out_root / pcb_rel)
            written.append(pcb_rel)
        return dst_rel, None, pcb_rel, written

    export_src, net_src = _resolve_export_files(source_path, None)
    export_rel = f"boards/{board_id}/export/export.json"
    _copy_if_different(export_src, out_root / export_rel)
    written = [export_rel]

    net_rel: str | None = None
    if net_src is not None:
        net_rel = f"boards/{board_id}/export/{net_src.name}"
        _copy_if_different(net_src, out_root / net_rel)
        written.append(net_rel)

    sums_src = export_src.parent / "SHA256SUMS"
    if sums_src.is_file():
        sums_rel = f"boards/{board_id}/export/SHA256SUMS"
        _copy_if_different(sums_src, out_root / sums_rel)
        written.append(sums_rel)
    return export_rel, net_rel, None, written
