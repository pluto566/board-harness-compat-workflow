"""Safe dynamic connector catalog onboarding (`user_declared`) and EDA draft extraction."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..contracts import SCHEMA_CONNECTOR_CATALOG, SCHEMA_WORKSPACE_V2, CavitySpec, ConnectorSpec, KeyingSpec, ViewTransform
from ..io_utils import ConfirmationRequiredV2, atomic_write_json, is_exact_int, require, strict_json_object
from .geometry import _bucket_values, _nearest_center, mirror_x_um, mm_to_um, rotate_point_um
from .registry import ConnectorCatalog

_VALID_GENDERS = ("header", "housing", "plug", "receptacle")
_PITCH_FP_RE = re.compile(r"[_-]P(\d+(?:\.\d+)?)mm", re.IGNORECASE)
_GRID_FP_RE = re.compile(r"(?:^|[_-])(\d+)x(\d+)(?:[_-]|$)", re.IGNORECASE)


def _norm_part(text: str) -> str:
    return text.strip().upper()


def _clean_str_tuple(items: Sequence[str] | None) -> tuple[str, ...]:
    if not items:
        return ()
    out: list[str] = []
    for item in items:
        s = str(item).strip()
        if s and s not in out:
            out.append(s)
    return tuple(out)


def _validate_target_file(path_value: Path | str, *, label: str = "out_path") -> Path:
    from ..evidence.scaffold import validate_safe_output_dir

    raw_str = str(path_value).strip()
    if not raw_str:
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", label, f"{label} 不能为空")
    raw = Path(raw_str).expanduser()
    if raw.exists() and raw.is_dir():
        raise ConfirmationRequiredV2("INVALID_OUT_DIR", raw_str, f"{label} 必须为文件路径而非目录: {raw_str}")
    parent_arg = raw.resolve().parent if raw.parent == Path(".") else raw.parent
    return validate_safe_output_dir(parent_arg) / raw.name


def _resolve_pitch_um(pitch_um: int | None, pitch_mm: float | int | None) -> int:
    if pitch_um is None and pitch_mm is None:
        raise ValueError("必须提供 pitch_um 或 pitch_mm")
    if pitch_um is not None:
        if not is_exact_int(pitch_um) or pitch_um < 0:
            raise ValueError(f"pitch_um 必须为非负整数，收到 {pitch_um!r}")
        if pitch_mm is not None and abs(mm_to_um(pitch_mm) - pitch_um) > 5:
            raise ValueError(f"pitch_um ({pitch_um}) 与 pitch_mm ({pitch_mm}) 不一致")
        return pitch_um
    assert pitch_mm is not None
    val = mm_to_um(pitch_mm)
    if val < 0:
        raise ValueError(f"pitch_mm 必须 >= 0，收到 {pitch_mm!r}")
    return val


def _default_cavities(rows: int, circuits: int, pitch_um: int, rated_current_ma: int) -> tuple[CavitySpec, ...]:
    if circuits % rows != 0:
        raise ValueError(f"未显式提供 cavities 时 circuits={circuits} 必须能被 rows={rows} 整除")
    cols = circuits // rows
    half_x_2, half_y_2 = (cols - 1) * pitch_um, (rows - 1) * pitch_um
    cavs: list[CavitySpec] = []
    idx = 1
    for r in range(rows):
        y_um = (half_y_2 - 2 * r * pitch_um) // 2 if rows > 1 else 0
        for c in range(cols):
            x_um = (-half_x_2 + 2 * c * pitch_um) // 2
            cid = str(idx)
            cavs.append(CavitySpec(
                cavity_id=cid, default_pad=cid, row=r + 1, col=c + 1,
                x_um=x_um, y_um=y_um, rated_current_ma=rated_current_ma,
            ))
            idx += 1
    return tuple(cavs)


def _parse_cavities(raw: Sequence[dict[str, Any] | CavitySpec], rated_current_ma: int) -> tuple[CavitySpec, ...]:
    cavs: list[CavitySpec] = []
    for idx, item in enumerate(raw):
        if isinstance(item, CavitySpec):
            cavs.append(item)
            continue
        if not isinstance(item, dict):
            raise TypeError(f"cavities[{idx}] 必须为对象或 CavitySpec")
        cid = str(item["cavity_id"])
        cavs.append(CavitySpec(
            cavity_id=cid, default_pad=str(item.get("default_pad", cid)),
            row=item.get("row", 1), col=item.get("col", idx + 1),
            x_um=item.get("x_um", 0), y_um=item.get("y_um", 0),
            rated_current_ma=item.get("rated_current_ma", rated_current_ma),
            min_awg=item.get("min_awg", 22), max_awg=item.get("max_awg", 30),
            max_crimps=item.get("max_crimps", 1), mechanical_only=bool(item.get("mechanical_only", False)),
        ))
    return tuple(cavs)


def _parse_views(
    raw_views: Sequence[dict[str, Any] | ViewTransform], part_number: str, electrical_ids: set[str],
) -> tuple[ViewTransform, ...]:
    parsed: list[ViewTransform] = []
    for idx, item in enumerate(raw_views):
        if isinstance(item, ViewTransform):
            vt = item
        elif isinstance(item, dict):
            vt = ViewTransform(
                part_number=str(item.get("part_number") or part_number),
                face=str(item["face"]), key_orientation=str(item["key_orientation"]),
                cavity_order=tuple(str(c) for c in item["cavity_order"]),
                reference_edge=str(item.get("reference_edge", "left")),
                row_count=item.get("row_count", 1), mirrored=bool(item.get("mirrored", False)),
                rotation_deg=item.get("rotation_deg", 0), source=str(item.get("source") or "user_declared"),
            )
        else:
            raise TypeError(f"views[{idx}] 必须为对象或 ViewTransform")
        if _norm_part(vt.part_number) != _norm_part(part_number):
            raise ValueError(f"views[{idx}].part_number ({vt.part_number}) 与料号 {part_number} 不一致")
        if set(vt.cavity_order) != electrical_ids:
            missing = sorted(electrical_ids - set(vt.cavity_order))
            extra = sorted(set(vt.cavity_order) - electrical_ids)
            raise ValueError(f"views[{idx}].cavity_order 与电气孔号集合不匹配（缺少 {missing}，多余 {extra}）")
        parsed.append(vt)
    return tuple(parsed)


def _bind_catalog_to_workspace(ws_target: Path, catalog_target: Path) -> str:
    if not ws_target.is_file():
        raise FileNotFoundError(f"未找到工作区清单文件: {ws_target}")
    ws_doc = strict_json_object(ws_target.read_bytes(), str(ws_target))
    require(ws_doc.get("schema") == SCHEMA_WORKSPACE_V2, "WORKSPACE_SCHEMA", f"{ws_target}#schema", f"需要 {SCHEMA_WORKSPACE_V2}")
    ws_root, cat_resolved = ws_target.parent.resolve(), catalog_target.resolve()
    try:
        rel_str = cat_resolved.relative_to(ws_root).as_posix()
    except ValueError:
        try:
            rel_str = os.path.relpath(cat_resolved, ws_root).replace("\\", "/")
        except ValueError:
            rel_str = str(cat_resolved)
    existing = list(ws_doc.get("catalogs") or [])
    if rel_str not in existing:
        existing.append(rel_str)
        ws_doc["catalogs"] = existing
        atomic_write_json(ws_target, ws_doc)
    return rel_str


def register_connector_spec(
    *, part_number: str, series: str, gender: str, circuits: int, out_path: Path | str,
    manufacturer: str = "Generic", mounting: str | None = None, rows: int = 1,
    pitch_um: int | None = None, pitch_mm: float | int | None = None,
    rated_voltage_mv: int = 50000, rated_current_ma: int = 1000,
    keying_code: str | None = None, key_feature: str = "unverified_keying",
    polarized: bool = True, anti_reverse: bool | None = None, symmetric_ambiguous: bool | None = None,
    mating_series: Sequence[str] = (), mating_parts: Sequence[str] = (), terminal_parts: Sequence[str] = (),
    footprint_aliases: Sequence[str] = (), lcsc_part: str | None = None, citations: Sequence[str] = (),
    cavities: Sequence[dict[str, Any] | CavitySpec] | None = None,
    views: Sequence[dict[str, Any] | ViewTransform] | None = None,
    workspace_path: Path | str | None = None,
) -> dict[str, Any]:
    """Safely register a `user_declared` connector into a `connector-catalog/1` JSON file."""
    target = _validate_target_file(out_path, label="out_path")
    ws_target = _validate_target_file(workspace_path, label="workspace_path") if workspace_path is not None else None

    clean_pn, clean_series, clean_gender = str(part_number).strip(), str(series).strip(), str(gender).strip().lower()
    if not clean_pn or not clean_series:
        raise ValueError("part_number 与 series 不能为空")
    if clean_gender not in _VALID_GENDERS:
        raise ValueError(f"gender 必须属于 {_VALID_GENDERS}，收到 {gender!r}")
    if not is_exact_int(rows) or rows < 1 or not is_exact_int(circuits) or circuits < 1:
        raise ValueError(f"rows 与 circuits 必须为正整数，收到 rows={rows!r}, circuits={circuits!r}")
    resolved_pitch = _resolve_pitch_um(pitch_um, pitch_mm)
    eff_mounting = str(mounting).strip() if mounting else ("cable_free" if clean_gender == "housing" else "tht_vertical")

    parsed_cavities = _parse_cavities(cavities, rated_current_ma) if cavities else _default_cavities(rows, circuits, resolved_pitch, rated_current_ma)
    electrical_ids = {c.cavity_id for c in parsed_cavities if not c.mechanical_only}
    if len(electrical_ids) != circuits:
        raise ValueError(f"电气孔位数 ({len(electrical_ids)}) 与 circuits ({circuits}) 不一致")

    warnings = ["用户/AI 动态接入器件已强制标注 evidence_tier='user_declared'"]
    eff_polarized = bool(polarized)
    eff_anti_reverse = (bool(anti_reverse) if anti_reverse is not None else eff_polarized) if eff_polarized else False
    parsed_views = _parse_views(views, clean_pn, electrical_ids) if views else ()

    if not parsed_views or not eff_polarized or not eff_anti_reverse:
        eff_symmetric = True
        warnings.append("未提供已核对视角顺序 views，已安全降级为 symmetric_ambiguous=True" if not parsed_views else "器件无防呆或无防反接特征，已安全降级为 symmetric_ambiguous=True")
    else:
        eff_symmetric = bool(symmetric_ambiguous) if symmetric_ambiguous is not None else False

    clean_citations = _clean_str_tuple(citations)
    if not clean_citations:
        clean_citations = ("user_declared",)
        warnings.append("未提供规格书出处 citations，已记录为 'user_declared'")

    spec = ConnectorSpec(
        part_number=clean_pn, manufacturer=str(manufacturer).strip() or "Generic",
        series=clean_series, gender=clean_gender, mounting=eff_mounting,
        pitch_um=resolved_pitch, rows=rows, circuits=circuits, cavities=parsed_cavities,
        keying=KeyingSpec(
            keying_code=str(keying_code).strip() if keying_code else f"{clean_series}-{circuits}",
            key_feature=str(key_feature).strip() or "unverified_keying",
            polarized=eff_polarized, anti_reverse=eff_anti_reverse, symmetric_ambiguous=eff_symmetric,
            mating_series=_clean_str_tuple(mating_series) or ((clean_series,) if eff_polarized else ()),
        ),
        mating_parts=_clean_str_tuple(mating_parts), terminal_parts=_clean_str_tuple(terminal_parts),
        footprint_aliases=_clean_str_tuple(footprint_aliases),
        lcsc_part=str(lcsc_part).strip() if lcsc_part and str(lcsc_part).strip() else None,
        rated_voltage_mv=rated_voltage_mv, rated_current_ma=rated_current_ma,
        views=parsed_views, evidence_tier="user_declared", citations=clean_citations,
    )

    entries: list[dict[str, Any]] = []
    if target.exists():
        doc = strict_json_object(target.read_bytes(), str(target))
        require(doc.get("schema") == SCHEMA_CONNECTOR_CATALOG, "CATALOG_SCHEMA", f"{target}#schema", f"需要 {SCHEMA_CONNECTOR_CATALOG}")
        raw_list = doc.get("connectors")
        require(isinstance(raw_list, list), "CATALOG_SCHEMA", f"{target}#connectors", "需要 connectors 数组")
        entries = list(raw_list)

    spec_dict, target_key = spec.to_dict(), _norm_part(spec.part_number)
    replaced = False
    for idx, row in enumerate(entries):
        if isinstance(row, dict) and _norm_part(str(row.get("part_number") or "")) == target_key:
            entries[idx], replaced = spec_dict, True
            break
    if not replaced:
        entries.append(spec_dict)

    atomic_write_json(target, {"schema": SCHEMA_CONNECTOR_CATALOG, "connectors": entries})
    reloaded = ConnectorCatalog.builtin().merge_json_file(target)
    if reloaded.lookup(spec.part_number) is None:
        raise RuntimeError(f"回读自检失败：未在 {target} 中查到 {spec.part_number}")

    ws_bound = _bind_catalog_to_workspace(ws_target, target) if ws_target is not None else None
    return {
        "ok": True, "registered": True, "updated_existing": replaced,
        "part_number": spec.part_number, "series": spec.series, "gender": spec.gender,
        "circuits": spec.circuits, "rows": spec.rows, "pitch_um": spec.pitch_um,
        "evidence_tier": spec.evidence_tier, "symmetric_ambiguous": spec.keying.symmetric_ambiguous,
        "has_explicit_views": bool(spec.views), "out_path": str(target),
        "workspace_bound": ws_bound, "catalog_digest": reloaded.digest(),
        "warnings": warnings, "spec": spec_dict,
    }


def _snap_pitch_um(delta_um: int) -> int:
    rounded = int(round(delta_um, -1))
    return rounded if abs(delta_um - rounded) <= 5 else delta_um


def _estimate_geometry(pins: Sequence[Any], layer: str, rotation_deg: int) -> tuple[int, int | None, list[dict[str, Any]]]:
    coord_pins = [p for p in pins if p.x_um is not None and p.y_um is not None]
    if not coord_pins:
        return 1, None, [
            {"cavity_id": p.pin_number, "default_pad": p.pin_number, "row": 1, "col": i + 1, "x_um": 0, "y_um": 0}
            for i, p in enumerate(pins)
        ]

    cx = int(round(sum(p.x_um for p in coord_pins) / len(coord_pins)))
    cy = int(round(sum(p.y_um for p in coord_pins) / len(coord_pins)))
    inv_rot = (-rotation_deg) % 360
    local_pts: dict[str, tuple[int, int]] = {}
    for p in coord_pins:
        rx, ry = rotate_point_um(p.x_um - cx, p.y_um - cy, inv_rot)
        local_pts[p.pin_number] = mirror_x_um(rx, ry) if layer == "bottom" else (rx, ry)

    x_centers = _bucket_values([pt[0] for pt in local_pts.values()], 250)
    y_centers = list(reversed(_bucket_values([pt[1] for pt in local_pts.values()], 250)))
    deltas = [abs(x_centers[i + 1] - x_centers[i]) for i in range(len(x_centers) - 1)]
    deltas.extend(abs(y_centers[i] - y_centers[i + 1]) for i in range(len(y_centers) - 1))
    pos_deltas = [d for d in deltas if d > 0]
    pitch_um = _snap_pitch_um(min(pos_deltas)) if pos_deltas else None
    rows = len(y_centers) if (len(x_centers) > 1 and len(y_centers) > 1) else 1

    cavs: list[dict[str, Any]] = []
    for idx, p in enumerate(pins):
        if p.pin_number in local_pts:
            lx, ly = local_pts[p.pin_number]
            row, col = _nearest_center(ly, y_centers) + 1, _nearest_center(lx, x_centers) + 1
        else:
            lx, ly, row, col = 0, 0, 1, idx + 1
        cavs.append({"cavity_id": p.pin_number, "default_pad": p.pin_number, "row": row, "col": col, "x_um": lx, "y_um": ly})
    return rows, pitch_um, cavs


def draft_connector_from_eda(
    source_path: Path | str,
    connector_ref: str,
    *,
    pcb_name: str | None = None,
    pcb_uuid: str | None = None,
) -> dict[str, Any]:
    """Extract a `user_declared` connector draft from JLCEDA export.json or KiCad `.kicad_net`."""
    from ..adapters import JlcedaV2Adapter, KiCadNetAdapter

    src = Path(source_path)
    if src.is_dir():
        if not (src / "export.json").is_file():
            raise FileNotFoundError(f"目录 {src} 缺少 export.json")
        graph = JlcedaV2Adapter().parse_graph(src, board_id="eda_draft", pcb_name=pcb_name, pcb_uuid=pcb_uuid)
    elif src.is_file() and src.suffix.lower() == ".kicad_net":
        graph = KiCadNetAdapter().parse_graph(src, board_id="eda_draft")
    elif src.is_file() and src.suffix.lower() == ".json":
        graph = JlcedaV2Adapter().parse_graph(src, board_id="eda_draft", pcb_name=pcb_name, pcb_uuid=pcb_uuid)
    else:
        raise FileNotFoundError(f"不支持或不存在的 EDA 数据源: {src}")

    comp = graph.components.get(connector_ref)
    if comp is None:
        ci_key = next((k for k in graph.components if k.upper() == connector_ref.strip().upper()), None)
        if ci_key is None:
            raise KeyError(f"在 {src} 中未找到位号 {connector_ref!r}（可选: {sorted(graph.components)[:12]}）")
        comp = graph.components[ci_key]

    rows, pitch_um, cavities = _estimate_geometry(comp.pins, comp.layer, comp.rotation_deg)
    circuits = len(comp.pins)
    if pitch_um is None and comp.footprint:
        m_pitch = _PITCH_FP_RE.search(comp.footprint)
        if m_pitch:
            pitch_um = mm_to_um(float(m_pitch.group(1)))
    if rows == 1 and comp.footprint:
        m_grid = _GRID_FP_RE.search(comp.footprint)
        if m_grid and int(m_grid.group(1)) * int(m_grid.group(2)) == circuits:
            rows = int(m_grid.group(1))

    part_num = comp.mpn or comp.value or comp.footprint or comp.name or comp.designator
    series_guess = comp.footprint or part_num
    matched = ConnectorCatalog.builtin().match_component(
        mpn=comp.mpn, lcsc=comp.lcsc, footprint=comp.footprint, name=comp.name,
    )
    needs_confirmation = [
        "evidence_tier 固定为 user_declared，注册前请核对料号、系列、额定电压/电流与对配料号",
        "未抽取到已核对防呆特征与四视角顺序（views=[]），已默认安全降级为 symmetric_ambiguous=True",
        (f"请核对估算间距 pitch_um={pitch_um} 与排数 rows={rows} 是否与器件规格书一致" if pitch_um is not None
         else "EDA 源缺少焊盘坐标或封装节距标识，请手动确认 pitch_um"),
    ]
    if not comp.mpn:
        needs_confirmation.append(f"元件未标注 MPN，暂以 {part_num!r} 作为料号草案，请确认实际厂商料号")

    return {
        "ok": True,
        "source_path": str(src),
        "source_adapter": graph.source_adapter,
        "connector_ref": comp.designator,
        "catalog_match_hint": matched.part_number if matched is not None else None,
        "draft": {
            "part_number": part_num, "manufacturer": comp.manufacturer or "Unknown",
            "series": series_guess, "gender": "header", "mounting": "tht_vertical",
            "pitch_um": pitch_um, "rows": rows, "circuits": circuits,
            "lcsc_part": comp.lcsc or None, "footprint_aliases": list(_clean_str_tuple((comp.footprint,))),
            "cavities": cavities,
            "keying": {
                "keying_code": f"{series_guess}-{circuits}", "key_feature": "unverified_keying",
                "polarized": False, "anti_reverse": False, "symmetric_ambiguous": True, "mating_series": [],
            },
            "views": [], "evidence_tier": "user_declared",
            "citations": [f"eda_draft:{graph.source_adapter}:{comp.designator}"],
        },
        "pins": [
            {"pin_number": p.pin_number, "pin_name": p.pin_name, "net": p.net, "no_connected": p.no_connected}
            for p in comp.pins
        ],
        "needs_confirmation": needs_confirmation,
    }
