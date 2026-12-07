"""Connector physical view resolution and formatting helpers for Rework SOP."""

from __future__ import annotations

import html
import re
from typing import Any

from ..contracts import ConnectorSpec, ViewTransform


def cavity_sort_key(cavity_id: str) -> tuple[int, str, int, str]:
    """Natural deterministic ordering for cavity IDs such as '1'..'40', 'A1'..'B20', 'SHIELD'."""
    text = str(cavity_id).strip()
    if text.isdigit():
        return (0, "", int(text), text)
    match = re.fullmatch(r"([A-Za-z]+)(\d+)", text)
    if match:
        return (1, match.group(1).upper(), int(match.group(2)), text)
    return (2, text.upper(), 0, text)


def format_um_as_mm(um: int) -> str:
    """Format exact integer micrometers as clean millimeter text without float drift."""
    whole, rem = divmod(abs(um), 1000)
    sign = "-" if um < 0 else ""
    frac = f"{rem:03d}".rstrip("0")
    if len(frac) < 2:
        frac = f"{rem:03d}"[:2]
    return f"{sign}{whole}.{frac} mm"


def format_mv_as_v(mv: int | None) -> str:
    """Format exact integer millivolts as human-readable volts and mV."""
    if mv is None:
        return "-"
    sign = "-" if mv < 0 else ""
    whole, rem = divmod(abs(mv), 1000)
    frac = f"{rem:03d}".rstrip("0")
    v_str = f"{sign}{whole}.{frac}V" if frac else f"{sign}{whole}V"
    return f"{v_str} ({mv} mV)"


def resolve_connector_views(spec: ConnectorSpec) -> dict[str, dict[str, Any]]:
    """Return deterministic view grids for all 4 faces (mating/wire/mounting/solder)."""
    rows = max(1, spec.rows)
    elec_cavs = [c for c in spec.cavities if not c.mechanical_only] or list(spec.cavities)
    if elec_cavs:
        ordered_cavs = sorted(
            elec_cavs,
            key=lambda c: (c.row, c.x_um, c.col, cavity_sort_key(c.cavity_id)),
        )
        base_order = tuple(c.cavity_id for c in ordered_cavs)
    else:
        base_order = tuple(str(i) for i in range(1, spec.circuits + 1))

    def _to_grid(order: tuple[str, ...], row_count: int) -> list[list[str]]:
        r_cnt = max(1, row_count)
        c_cnt = max(1, (len(order) + r_cnt - 1) // r_cnt)
        return [
            list(order[r * c_cnt : (r + 1) * c_cnt])
            for r in range(r_cnt)
            if order[r * c_cnt : (r + 1) * c_cnt]
        ]

    def _mirror_grid(grid: list[list[str]]) -> list[list[str]]:
        return [list(reversed(row)) for row in grid]

    explicit: dict[str, ViewTransform] = {}
    for view in spec.views:
        if view.face not in explicit:
            explicit[view.face] = view

    def _build_face(
        face: str, label: str, fallback_grid: list[list[str]],
        fallback_mirrored: bool, fallback_key: str, fallback_source: str,
    ) -> dict[str, Any]:
        if face in explicit:
            v = explicit[face]
            grid = _to_grid(v.cavity_order, v.row_count)
            mirrored, key_ori, ref_edge, src, derived = (
                v.mirrored, v.key_orientation, v.reference_edge, v.source or "datasheet_view", False
            )
        else:
            grid, mirrored, key_ori, ref_edge, src, derived = (
                fallback_grid, fallback_mirrored, fallback_key, "left", fallback_source, True
            )
        return {
            "face": face, "label": label, "grid": grid, "order": [c for row in grid for c in row],
            "mirrored": mirrored, "key_orientation": key_ori,
            "reference_edge": ref_edge, "source": src, "derived": derived,
        }

    base_grid = _to_grid(base_order, rows)
    mt_explicit = explicit.get("mounting_surface") if "mating_face" not in explicit else None
    mating_grid = _to_grid(mt_explicit.cavity_order, mt_explicit.row_count) if mt_explicit else base_grid
    mating_key = mt_explicit.key_orientation if mt_explicit else spec.keying.key_feature
    mating_src = (
        f"derived_from_mounting_surface({mt_explicit.source or 'datasheet_view'})"
        if mt_explicit else "derived_from_cavities"
    )
    mating = _build_face("mating_face", "插合面 (Mating Face)", mating_grid, False, mating_key, mating_src)
    wire = _build_face(
        "wire_side", "导线进入面 / 线侧 (Wire Side)", _mirror_grid(mating["grid"]), True,
        f"{mating['key_orientation']} (mirrored)", f"derived_mirror_of({mating['source']})",
    )
    mounting = _build_face(
        "mounting_surface", "PCB 安装面 (Mounting Surface)", mating["grid"], False,
        spec.keying.key_feature, "derived_from_mating_face",
    )
    solder = _build_face(
        "solder_side", "PCB 焊接面 (Solder Side)", _mirror_grid(mounting["grid"]), True,
        f"{mounting['key_orientation']} (mirrored)", f"derived_mirror_of({mounting['source']})",
    )
    return {"mating_face": mating, "wire_side": wire, "mounting_surface": mounting, "solder_side": solder}


def render_mini_view_svg(grid: list[list[str]], title: str, key_feature: str, mirrored: bool) -> str:
    """Render compact inline SVG showing physical cavity grid for SOP printouts."""
    rows = max(1, len(grid))
    cols = max((len(r) for r in grid), default=1)
    cell_w = 34 if cols <= 10 else (28 if cols <= 16 else 24)
    cell_h = 28 if rows == 1 else 24
    pad_x = 18
    pad_y = 38
    width = max(360, cols * cell_w + pad_x * 2)
    height = rows * cell_h + pad_y + 28

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{min(width, 640)}" height="{height}" class="mini-view-svg">',
        f'<rect x="2" y="2" width="{width - 4}" height="{height - 4}" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1"/>',
        f'<text x="10" y="18" font-size="11" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
        f'<text x="{width - 10}" y="18" text-anchor="end" font-size="10" fill="#475569">Key: {html.escape(key_feature)}</text>',
    ]
    grid_w = cols * cell_w
    origin_x = (width - grid_w) / 2.0
    hx = origin_x - 4
    hy = pad_y - 4
    hw = grid_w + 8
    hh = rows * cell_h + 8
    parts.append(
        f'<rect x="{hx:.1f}" y="{hy}" width="{hw}" height="{hh}" rx="4" fill="#ffffff" stroke="#334155" stroke-width="1.5"/>'
    )
    boss_x = hx + 8 if mirrored else hx + hw - 22
    parts.append(f'<rect x="{boss_x:.1f}" y="{hy - 6}" width="14" height="5" rx="1" fill="#dc2626"/>')

    font_sz = 10 if cell_w >= 28 else 8.5
    for r_idx, row in enumerate(grid):
        for c_idx, cav in enumerate(row):
            cx = origin_x + c_idx * cell_w + 2
            cy = pad_y + r_idx * cell_h + 2
            cw = cell_w - 4
            ch = cell_h - 4
            is_pin1 = cav in ("1", "A1")
            fill = "#fef3c7" if is_pin1 else "#f1f5f9"
            stroke = "#d97706" if is_pin1 else "#64748b"
            parts.append(
                f'<rect x="{cx:.1f}" y="{cy}" width="{cw}" height="{ch}" rx="3" fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{cx + cw / 2:.1f}" y="{cy + ch / 2 + 3.5:.1f}" text-anchor="middle" '
                f'font-size="{font_sz}" font-weight="600" fill="#0f172a">{html.escape(cav)}</text>'
            )
    first_row = grid[0] if grid else []
    right_to_left = (
        len(first_row) >= 2 and cavity_sort_key(first_row[0]) > cavity_sort_key(first_row[-1])
    )
    if right_to_left:
        arrow_txt = (
            "← 线侧镜像读针方向 (右→左，1 脚在右侧)"
            if mirrored
            else "← 读针方向 (右→左，1 脚在右侧)"
        )
    else:
        arrow_txt = (
            "→ 线侧镜像读针方向 (左→右，1 脚在左侧)"
            if mirrored
            else "→ 读针方向 (左→右，1 脚在左侧)"
        )
    parts.append(
        f'<text x="{width / 2:.1f}" y="{height - 8}" text-anchor="middle" font-size="9.5" fill="#475569" data-role="reading-direction">{arrow_txt}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)
