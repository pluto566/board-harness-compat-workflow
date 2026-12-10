"""Workspace scaffolding (`workspace init`) from real KiCad / JLCEDA Pro exports."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..adapters import DiscoveredConnector, ParsedBoardGraph, discover_connectors, get_adapter
from ..adapters.parsers import _GND_NET_RE, _NC_NET_RE, _SHIELD_NET_RE
from ..catalog.registry import ConnectorCatalog
from ..contracts import SCHEMA_HARNESS_INVENTORY_V2, SCHEMA_WORKSPACE_V2
from ..io_utils import ConfirmationRequiredV2, atomic_write_bytes, atomic_write_json
from .llm_role_suggester import build_default_llm_suggester, collect_unmatched_pin_contexts, resolve_llm_suggester
from .role_inherit import ROLE_CSV_COLUMNS, RoleInheritanceResult, apply_role_inheritance, roles_csv_text
from .role_inference import (
    InferredSignalRole, collect_peer_ic_pins, collect_peer_pin_names,
    infer_power_rail, infer_signal_role, invoke_llm_suggester, suggested_voltage_csv,
)
from .tracer import trace_connector_pin

REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED_DIR_NAMES: tuple[str, ...] = (
    "fixtures", "exports", "pintable", "eval", "cases", "harness", "tools", "tests", "docs", ".git", ".github",
)


def parse_board_spec(spec: str) -> tuple[str, Path, str | None]:
    """Parse `<board_id>=<path>[:pcb_name]`, preserving Windows drive colons like `D:\\...`."""
    if "=" not in spec:
        raise ValueError(f"板卡参数格式错误，需要 <board_id>=<path>[:pcb_name]: {spec!r}")
    board_id, rest = (part.strip() for part in spec.split("=", 1))
    if not board_id or any(ch in board_id for ch in ("/", "\\", ":")):
        raise ValueError(f"无效 board_id: {board_id!r}")
    if not rest:
        raise ValueError(f"板卡 {board_id!r} 缺少数据源路径")

    pcb_name: str | None = None
    colon_idx = rest.rfind(":")
    # On Windows, index 1 after a single ASCII letter (`D:\...`, `C:rel`) is a drive colon.
    if colon_idx >= 2:
        cand_path, cand_pcb = rest[:colon_idx].strip(), rest[colon_idx + 1 :].strip()
        if not cand_pcb or "/" in cand_pcb or "\\" in cand_pcb:
            raise ValueError(f"板卡 {board_id!r} 的 :pcb_name 为空或非法: {cand_pcb!r}")
        rest, pcb_name = cand_path, cand_pcb
    elif colon_idx == 0 or (colon_idx == 1 and not rest[0].isalpha()):
        raise ValueError(f"无效板卡路径规格: {spec!r}")
    return board_id, Path(rest), pcb_name


def validate_safe_output_dir(out_dir: Path | str) -> Path:
    raw_str = str(out_dir).strip()
    if not raw_str:
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", "out_dir", "out_dir 不能为空")
    raw = Path(raw_str).expanduser()
    candidates = [raw.resolve()] + ([] if raw.is_absolute() else [(REPO_ROOT / raw).resolve()])
    repo_resolved = REPO_ROOT.resolve()
    for target in candidates:
        if target == repo_resolved:
            raise ConfirmationRequiredV2("PROTECTED_OUTPUT_DIR", raw_str, f"写保护拦截：禁止将输出直接写入仓库根目录 ({raw_str})")
        for name in PROTECTED_DIR_NAMES:
            protected = (REPO_ROOT / name).resolve()
            if target == protected or target.is_relative_to(protected):
                raise ConfirmationRequiredV2("PROTECTED_OUTPUT_DIR", raw_str, f"写保护拦截：禁止将输出写入受保护/冻结目录 {name}/ ({raw_str})")
    primary = candidates[0]
    if primary.exists() and not primary.is_dir():
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", raw_str, f"out_dir 已存在且不是目录: {raw_str}")
    return primary


def _detect_adapter(source_path: Path) -> str:
    if source_path.is_dir():
        if (source_path / "export.json").is_file():
            return "jlceda-v2"
        raise FileNotFoundError(f"目录 {source_path} 缺少 export.json，无法识别为 jlceda-v2 导出目录")
    if source_path.is_file():
        if source_path.suffix.lower() == ".kicad_net":
            return "kicad"
        if source_path.name.lower() == "export.json":
            return "jlceda-v2"
        raise ValueError(f"无法从文件 {source_path} 自动识别适配器（支持 .kicad_net、export.json 或导出目录）")
    raise FileNotFoundError(f"找不到板卡数据源: {source_path}")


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

    src_dir = source_path if source_path.is_dir() else source_path.parent
    export_src = (source_path / "export.json") if source_path.is_dir() else source_path
    export_rel = f"boards/{board_id}/export/export.json"
    _copy_if_different(export_src, out_root / export_rel)
    written = [export_rel]

    net_files = sorted(src_dir.glob("*.net"))
    net_rel: str | None = None
    if len(net_files) == 1:
        net_rel = f"boards/{board_id}/export/{net_files[0].name}"
        _copy_if_different(net_files[0], out_root / net_rel)
        written.append(net_rel)

    sums_src = src_dir / "SHA256SUMS"
    if sums_src.is_file():
        sums_rel = f"boards/{board_id}/export/SHA256SUMS"
        _copy_if_different(sums_src, out_root / sums_rel)
        written.append(sums_rel)
    return export_rel, net_rel, None, written


def _electrical_cavities(graph: ParsedBoardGraph, item: DiscoveredConnector) -> list[tuple[str, str]]:
    """Return ordered list of `(pad_number, cavity_id)` excluding mechanical mounting tabs."""
    spec = item.catalog_spec
    pad_to_cav = {c.default_pad: c.cavity_id for c in spec.cavities} if spec else {}
    mech_cavs = {c.cavity_id for c in spec.cavities if c.mechanical_only} if spec else set()
    mech_pads = {c.default_pad for c in spec.cavities if c.mechanical_only} if spec else set()
    result: list[tuple[str, str]] = []
    for pin in graph.components[item.designator].pins:
        cav_id = pad_to_cav.get(pin.pin_number, pin.pin_number)
        if pin.pin_number not in mech_pads and cav_id not in mech_cavs:
            result.append((pin.pin_number, cav_id))
    return result


def _render_roles_csv(
    graph: ParsedBoardGraph,
    discovered: list[DiscoveredConnector],
    *,
    assist_llm: bool = False,
    llm_suggester: Callable[[Mapping[str, Any]], Mapping[str, Any] | InferredSignalRole | None] | None = None,
) -> tuple[str, int, int, list[dict[str, Any]]]:
    """Generate draft `roles_<board_id>.csv` and structured editor rows with confirmation gates."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(ROLE_CSV_COLUMNS)
    todo_rows, suggested_rows = 0, 0
    editor_rows: list[dict[str, Any]] = []
    batch_fn = getattr(llm_suggester, "suggest_board_pins_batch", None) if assist_llm else None
    batch_map: dict[tuple[str, str], InferredSignalRole] = {}
    if callable(batch_fn):
        specs = [(item, pad, cav) for item in discovered for pad, cav in _electrical_cavities(graph, item)]
        try:
            batch_map = batch_fn(collect_unmatched_pin_contexts(graph, specs)) or {}
        except Exception:
            batch_map = {}

    for item in discovered:
        pin_map = graph.components[item.designator].pin_map()
        for pad_num, cav_id in _electrical_cavities(graph, item):
            pin = pin_map[pad_num]
            net_name = pin.net or graph.net_by_pin.get((item.designator, pad_num), "") or "NC"
            if not pin.no_connected and net_name != "NC":
                traced = trace_connector_pin(graph, item.designator, pad_num)
                dev_pins, series_comps = ";".join(traced.device_pins), ";".join(traced.series_components)
                peer_names = collect_peer_pin_names(graph, traced.device_pins)
                peer_ic_pins = collect_peer_ic_pins(graph, traced.device_pins)
            else:
                dev_pins, series_comps, peer_names, peer_ic_pins = "", "", (), ()

            note_parts: list[str] = []
            inferred_obj: InferredSignalRole | None = None
            if pin.no_connected or _NC_NET_RE.match(net_name):
                proto, role_val, v_nom, v_tol, curr, sig, cstatus = "NC", "nc", "", "", "", "NC", "AUTO_SAFE"
            elif _SHIELD_NET_RE.match(net_name) or _SHIELD_NET_RE.match(pin.pin_name):
                proto, role_val, v_nom, v_tol, curr, sig, cstatus = "SHIELD", "chassis_shield", "0", "0", "", "SHIELD", "AUTO_SAFE"
            elif _GND_NET_RE.match(net_name):
                proto, role_val, v_nom, v_tol, curr, sig, cstatus = "GND", "gnd", "0", "0", "", "GND", "AUTO_SAFE"
            elif (pwr := infer_power_rail(net_name, peer_ic_pins=peer_ic_pins)) is not None:
                inferred_obj = pwr
                v_nom, v_tol = suggested_voltage_csv(pwr)
                proto, role_val, curr, sig, cstatus = "PWR", "TODO", "TODO", pwr.signal, "SUGGESTED_CONFIRM"
                note_parts.append(pwr.reason)
            elif (inferred := infer_signal_role(net_name, pin_name=pin.pin_name, peer_pin_names=peer_names, peer_ic_pins=peer_ic_pins)) is not None:
                inferred_obj = inferred
                v_nom, v_tol = suggested_voltage_csv(inferred)
                proto, role_val, curr, sig, cstatus = inferred.protocol, inferred.role, "TODO", inferred.signal, "SUGGESTED_CONFIRM"
                note_parts.append(f"由 {inferred.source} 高置信预填，请核对电平/耐压/电流后改为 CONFIRMED")
                if inferred.suggested_voltage_nom_mv is not None:
                    tol_mv = inferred.suggested_max_tolerant_mv or inferred.suggested_voltage_nom_mv
                    note_parts.append(f"参考电平 {inferred.suggested_voltage_nom_mv}/{tol_mv}mV（{inferred.peer_ic_hint or inferred.reason}）")
            else:
                proto, role_val, v_nom, v_tol, curr, sig, cstatus = "TODO", "TODO", "TODO", "TODO", "TODO", net_name, "TODO"
                san = batch_map.get((item.designator, cav_id))
                if san is None and assist_llm and not callable(batch_fn):
                    san = invoke_llm_suggester(llm_suggester, {
                        "connector_ref": item.designator, "cavity": cav_id, "net_name": net_name,
                        "pin_name": pin.pin_name, "device_pins": dev_pins, "peer_ic_pins": peer_ic_pins,
                    })
                if san is not None:
                    inferred_obj = san
                    v_nom, v_tol = suggested_voltage_csv(san)
                    proto, role_val, sig, cstatus = san.protocol, san.role, san.signal, "SUGGESTED_CONFIRM"
                    note_parts.append(san.reason)

            if item.catalog_spec is None:
                note_parts.append("连接器未命中内置知识库，需人工确认料号与线序")
            todo_rows += int(cstatus == "TODO")
            suggested_rows += int(cstatus == "SUGGESTED_CONFIRM")
            notes_str = "；".join(note_parts)
            writer.writerow((item.designator, cav_id, net_name, dev_pins, series_comps, proto, role_val, v_nom, v_tol, curr, sig, notes_str, cstatus))
            editor_rows.append({
                "connector_ref": item.designator, "cavity": cav_id, "net_name": net_name,
                "device_pins": dev_pins, "series_components": series_comps, "protocol": proto, "role": role_val,
                "voltage_nom_mv": v_nom, "max_tolerant_mv": v_tol, "current_ma": curr, "signal": sig,
                "notes": notes_str, "confirm_status": cstatus,
                "peer_ic_pins": [{"designator": d, "name": n, "value": v, "pin_number": p, "pin_name": pn} for d, n, v, p, pn in peer_ic_pins],
                "inferred": asdict(inferred_obj) if inferred_obj is not None else None,
            })
    return buf.getvalue(), todo_rows, suggested_rows, editor_rows


def _connector_pin_count(graph: ParsedBoardGraph, conn: DiscoveredConnector) -> int:
    return conn.catalog_spec.circuits if conn.catalog_spec else len(_electrical_cavities(graph, conn))


def _pick_connector_pair(
    host_graph: ParsedBoardGraph, host_conns: list[DiscoveredConnector],
    target_graph: ParsedBoardGraph | None, target_conns: list[DiscoveredConnector],
    *,
    host_id: str = "host",
    target_id: str | None = None,
    harness_id: str = "H01",
) -> tuple[DiscoveredConnector | None, DiscoveredConnector | None, list[str]]:
    if not host_conns:
        return None, (target_conns[0] if target_conns else None), []
    if target_graph is None or not target_conns:
        return host_conns[0], None, []

    matched: list[tuple[DiscoveredConnector, DiscoveredConnector, int]] = []
    for hc in host_conns:
        hc_n = _connector_pin_count(host_graph, hc)
        for tc in target_conns:
            tc_n = _connector_pin_count(target_graph, tc)
            if hc_n == tc_n and hc_n > 0:
                matched.append((hc, tc, hc_n))

    t_label = target_id or "target"
    if matched:
        hc, tc, n_pins = matched[0]
        notes: list[str] = []
        if len(matched) > 1:
            cand_desc = ", ".join(f"{h.designator}<->{t.designator}({n}pin)" for h, t, n in matched)
            notes.append(
                f"板卡 {host_id} 与 {t_label} 自动配对存在多个同引脚数连接器候选 [{cand_desc}]，"
                f"已暂选 {hc.designator}<->{tc.designator}({n_pins}pin)，"
                f"请在 harness_{harness_id}.json 中人工核对并确认 connector_ref 与线序"
            )
        return hc, tc, notes

    h0, t0 = host_conns[0], target_conns[0]
    h0_n, t0_n = _connector_pin_count(host_graph, h0), _connector_pin_count(target_graph, t0)
    return h0, t0, [f"板卡 {host_id} 与 {t_label} 未找到同引脚数连接器，已暂选 {h0.designator}({h0_n}pin)<->{t0.designator}({t0_n}pin)，请在 harness_{harness_id}.json 中人工核对 connector_ref 与线序"]


def _build_end_entry(
    end_id: str, board_slot: str, graph: ParsedBoardGraph | None, conn: DiscoveredConnector | None, catalog: ConnectorCatalog,
) -> tuple[dict[str, Any], list[str], list[str]]:
    if graph is None or conn is None:
        return (
            {"end_id": end_id, "housing_part": f"TODO_HOUSING_{board_slot}", "keying_code": "", "board_slot": board_slot, "connector_ref": "J1", "circuits": 0},
            [], [f"端 {end_id} ({board_slot}) 未发现可用连接器，需人工确认 connector_ref 与 housing_part"],
        )
    cavs = [cav_id for _, cav_id in _electrical_cavities(graph, conn)]
    spec, notes = conn.catalog_spec, []
    if spec is not None and spec.mating_parts:
        mating = catalog.lookup(spec.mating_parts[0])
        housing_part = mating.part_number if mating is not None else spec.mating_parts[0]
        keying_code = mating.keying.keying_code if mating is not None else spec.keying.keying_code
        circuits = spec.circuits
    else:
        housing_part, keying_code, circuits = f"TODO_MATING_FOR_{conn.part_number}", "", len(cavs)
        notes.append(f"端 {end_id} ({board_slot}.{conn.designator}) 未找到对插胶壳，需人工确认 housing_part")
    return {"end_id": end_id, "housing_part": housing_part, "keying_code": keying_code, "board_slot": board_slot, "connector_ref": conn.designator, "circuits": circuits}, cavs, notes


def init_workspace_scaffold(
    out_dir: Path | str,
    *,
    host_specs: Sequence[str],
    target_specs: Sequence[str] = (),
    catalog: ConnectorCatalog | Path | str | None = None,
    harness_id: str = "H01",
    overwrite: bool = False,
    assist_llm: bool = False,
    llm_suggester: Callable[[Mapping[str, Any]], Mapping[str, Any] | InferredSignalRole | None] | None = None,
    inherit_roles: Mapping[str, Path] | None = None,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Initialize a self-contained `harness-workspace/2` scaffold from real EDA exports."""
    if not host_specs:
        raise ValueError("至少需要指定一块主板 (--host <board_id>=<path>[:pcb_name])")
    hid = str(harness_id or "").strip()
    if not hid:
        raise ValueError("harness_id 不能为空")
    out_root = validate_safe_output_dir(out_dir)

    cat = ConnectorCatalog.builtin()
    catalog_src_path: Path | None = None
    if isinstance(catalog, ConnectorCatalog):
        cat = catalog
    elif catalog is not None:
        catalog_src_path = Path(catalog)
        cat = cat.merge_json_file(catalog_src_path)

    parsed_specs: list[tuple[str, str, Path, str | None]] = []
    seen_ids: set[str] = set()
    for role_name, raw_list in (("host", host_specs), ("daughter", target_specs)):
        for raw_spec in raw_list:
            bid, src_path, pcb_name = parse_board_spec(raw_spec)
            if bid in seen_ids:
                raise ValueError(f"重复 board_id: {bid!r}")
            seen_ids.add(bid)
            parsed_specs.append((role_name, bid, src_path, pcb_name))

    planned_top = ["workspace.json", f"harness_{hid}.json", "roles_editor.html", *(f"roles_{bid}.csv" for _, bid, _, _ in parsed_specs)]
    if catalog_src_path is not None:
        planned_top.append("catalog.json")
    if not overwrite:
        existing = [name for name in planned_top if (out_root / name).exists()]
        if existing:
            raise FileExistsError(f"目标目录 {out_root} 已存在脚手架文件（可传入 overwrite=True / --overwrite 覆盖）: {existing}")

    out_root.mkdir(parents=True, exist_ok=True)
    generated_files, pending_confirmations, boards_manifest, board_summaries, editor_boards = [], [], [], [], []
    discovered_map: dict[str, list[dict[str, Any]]] = {}
    parsed_graphs: dict[str, tuple[ParsedBoardGraph, list[DiscoveredConnector]]] = {}
    effective_llm, assist_llm_note = resolve_llm_suggester(assist_llm, llm_suggester, factory=build_default_llm_suggester)
    if assist_llm_note:
        pending_confirmations.append(assist_llm_note)

    for role_name, bid, src_path, pcb_name in parsed_specs:
        adapter_name = _detect_adapter(src_path)
        graph = get_adapter(adapter_name).parse_graph(src_path, board_id=bid, **({"pcb_name": pcb_name} if pcb_name else {}))
        discovered = discover_connectors(graph, cat)
        parsed_graphs[bid] = (graph, discovered)
        discovered_map[bid] = [c.to_dict() for c in discovered]

        rel_source, rel_net, rel_pcb, copied = _copy_board_sources(out_root, bid, adapter_name, src_path)
        generated_files.extend(copied)
        csv_text, todo_rows, suggested_rows, editor_rows = _render_roles_csv(
            graph, discovered, assist_llm=bool(effective_llm), llm_suggester=effective_llm,
        )
        prev_roles = (inherit_roles or {}).get(bid)
        if prev_roles is not None:
            inh: RoleInheritanceResult = apply_role_inheritance(editor_rows, prev_roles_csv=prev_roles, prev_board_label=bid)
            editor_rows, csv_text, todo_rows, suggested_rows = inh.rows, roles_csv_text(inh.rows), inh.todo_rows, inh.suggested_rows
        roles_rel = f"roles_{bid}.csv"
        atomic_write_bytes(out_root / roles_rel, csv_text.encode("utf-8"))
        generated_files.append(roles_rel)
        editor_boards.append({"board_id": bid, "role": role_name, "role_table_draft": roles_rel, "rows": editor_rows})

        if not discovered:
            pending_confirmations.append(f"板卡 {bid} 未自动发现任何连接器，请检查数据源或手动指定 selected_connectors")
        elif len(discovered) > 1:
            pending_confirmations.append(f"板卡 {bid} 发现多个连接器 {[c.designator for c in discovered]}，请在 workspace.json 确认 selected_connectors")
        for conn in discovered:
            if conn.catalog_spec is None:
                pending_confirmations.append(f"板卡 {bid}.{conn.designator} ({conn.part_number}) 未命中内置连接器知识库")
        if todo_rows > 0 or suggested_rows > 0:
            pending_confirmations.append(
                f"{roles_rel} 含 {todo_rows} 行 TODO 与 {suggested_rows} 行 SUGGESTED_CONFIRM，"
                "请人工核对电压/电流/方向并将 confirm_status 改为 CONFIRMED 后再在 workspace.json 绑定 role_table"
            )

        bentry: dict[str, Any] = {"board_id": bid, "family": bid, "revision": "rev1", "role": role_name, "adapter": adapter_name, "source": rel_source}
        if prev_roles is not None and todo_rows == 0 and suggested_rows == 0:
            bentry["role_table"] = roles_rel
        if rel_net:
            bentry["netlist"] = rel_net
        if rel_pcb:
            bentry["pcb"] = rel_pcb
        if graph.pcb_name:
            bentry["pcb_name"] = graph.pcb_name
        boards_manifest.append(bentry)
        board_summaries.append({
            "board_id": bid, "role": role_name, "adapter": adapter_name,
            "pcb_name": graph.pcb_name or None, "source": rel_source, "netlist": rel_net, "pcb": rel_pcb,
            "role_table_draft": roles_rel, "component_count": len(graph.components),
            "net_count": len(graph.nets), "connector_count": len(discovered), "todo_rows": todo_rows, "suggested_rows": suggested_rows,
            "role_inheritance": inh.summary() if prev_roles is not None else None,
        })

    host_id = parsed_specs[0][1]
    host_graph, host_conns = parsed_graphs[host_id]
    target_ids = [bid for role_name, bid, _, _ in parsed_specs if role_name == "daughter"]
    target_id = target_ids[0] if target_ids else None
    target_graph, target_conns = parsed_graphs[target_id] if target_id else (None, [])

    host_conn, target_conn, pair_notes = _pick_connector_pair(
        host_graph, host_conns, target_graph, target_conns, host_id=host_id, target_id=target_id, harness_id=hid,
    )
    end_a, cavs_a, notes_a = _build_end_entry("A", host_id, host_graph, host_conn, cat)
    end_b, cavs_b, notes_b = _build_end_entry("B", target_id or "target", target_graph, target_conn, cat)
    pending_confirmations.extend([*pair_notes, *notes_a, *notes_b])

    conductors = [
        {"conductor_id": f"W{idx + 1}", "signal_hint": "TODO", "terminals": [
            {"end_id": "A", "cavity_id": cavs_a[idx], "connector_ref": end_a["connector_ref"]},
            {"end_id": "B", "cavity_id": cavs_b[idx], "connector_ref": end_b["connector_ref"]},
        ]} for idx in range(min(len(cavs_a), len(cavs_b)))
    ]
    harness_rel = f"harness_{hid}.json"
    atomic_write_json(out_root / harness_rel, {
        "schema": SCHEMA_HARNESS_INVENTORY_V2, "harness_id": hid,
        "source": "workspace_init_draft", "continuity_tier": "unmeasured", "ends": [end_a, end_b], "conductors": conductors,
    })
    generated_files.append(harness_rel)
    pending_confirmations.append(f"线束 {hid} 初版为 unmeasured 草稿，需按实物线序核对并在导通实测后导入回执")
    ws_doc: dict[str, Any] = {"schema": SCHEMA_WORKSPACE_V2, "workspace_id": workspace_id or out_root.name or "workspace", "protected_signals": ["PWR", "GND"], "boards": boards_manifest, "harnesses": [harness_rel]}
    if catalog_src_path is not None:
        _copy_if_different(catalog_src_path, out_root / "catalog.json")
        ws_doc["catalogs"] = ["catalog.json"]
        generated_files.append("catalog.json")
    ws_rel = "workspace.json"
    atomic_write_json(out_root / ws_rel, ws_doc)
    generated_files.append(ws_rel)
    from ..reporting.roles_editor_html import render_roles_editor_html
    editor_rel = "roles_editor.html"
    atomic_write_bytes(out_root / editor_rel, render_roles_editor_html({"workspace_id": ws_doc["workspace_id"], "harness_id": hid, "assist_llm_note": assist_llm_note, "boards": editor_boards}).encode("utf-8"))
    generated_files.append(editor_rel)
    return {
        "ok": True, "out_dir": str(out_root), "workspace_manifest": str(out_root / ws_rel), "harness_id": hid,
        "harness_manifest": str(out_root / harness_rel), "roles_editor_html": str(out_root / editor_rel),
        "assist_llm_note": assist_llm_note or None, "boards": board_summaries, "discovered_connectors": discovered_map,
        "generated_files": sorted(set(generated_files)), "pending_confirmations": pending_confirmations,
    }


__all__ = ["PROTECTED_DIR_NAMES", "init_workspace_scaffold", "parse_board_spec", "validate_safe_output_dir"]
