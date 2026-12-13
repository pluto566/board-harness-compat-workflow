"""Pure-Python S-expression KiCad `.kicad_pcb` coordinate and layer extractor."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Any

from ..catalog.geometry import mm_to_um, rotate_point_um
from ..io_utils import ConfirmationRequiredV2, ReadOnceStore, require, sha256_bytes
from .inputs import input_bytes


@dataclass(frozen=True)
class KiCadPcbFootprint:
    """Normalized footprint placement and board-space pad coordinates (math +Y up, um)."""

    ref: str
    footprint: str
    layer: str
    x_um: int
    y_um: int
    rotation_deg: int | float
    pads: dict[str, tuple[int | None, int | None]]


def _child_node(expr: list[Any], tag: str) -> list[Any] | None:
    for item in expr[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def _parse_at_mm(at_node: list[Any] | None, source: str) -> tuple[float, float, float]:
    require(
        at_node is not None and len(at_node) >= 3 and isinstance(at_node[1], str) and isinstance(at_node[2], str),
        "KICAD_PCB_SCHEMA",
        source,
        "缺少有效的 (at x y [rot]) 坐标",
    )
    assert at_node is not None
    try:
        x_mm = float(at_node[1])
        y_mm = float(at_node[2])
        rot_deg = float(at_node[3]) if len(at_node) >= 4 and isinstance(at_node[3], str) else 0
    except ValueError as exc:
        raise ConfirmationRequiredV2("KICAD_PCB_SCHEMA", source, f"非法坐标数值: {exc}") from exc
    require(all(map(isfinite, (x_mm, y_mm, rot_deg))), "KICAD_PCB_SCHEMA", source, "坐标和角度必须是有限值")
    return x_mm, y_mm, rot_deg


def _extract_reference(fp_expr: list[Any]) -> str:
    # KiCad 8: (property "Reference" "J1" ...)
    for item in fp_expr[1:]:
        if (
            isinstance(item, list)
            and len(item) >= 3
            and item[0] == "property"
            and item[1] == "Reference"
            and isinstance(item[2], str)
        ):
            return item[2].strip()
    # KiCad 6/7 (and 5): (fp_text reference "J1" ...)
    for item in fp_expr[1:]:
        if (
            isinstance(item, list)
            and len(item) >= 3
            and item[0] == "fp_text"
            and item[1] == "reference"
            and isinstance(item[2], str)
        ):
            return item[2].strip()
    return ""


def parse_kicad_pcb(pcb_path: Path, *, store: ReadOnceStore | None = None) -> tuple[dict[str, KiCadPcbFootprint], str]:
    """Parse `.kicad_pcb` footprints into math-coordinate (+Y up, um) pads and return `(footprints, sha256)`."""
    from .kicad import parse_sexpr

    path = Path(pcb_path)
    raw = input_bytes(path, store, "KiCad PCB 文件")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfirmationRequiredV2("KICAD_PCB_SYNTAX", str(path), f"需要 UTF-8 编码: {exc}") from exc

    trees = parse_sexpr(text, str(path))
    require(
        len(trees) == 1 and isinstance(trees[0], list) and trees[0] and trees[0][0] == "kicad_pcb",
        "KICAD_PCB_SCHEMA",
        str(path),
        "根元素必须为 (kicad_pcb ...)",
    )
    root_expr = trees[0]

    footprints: dict[str, KiCadPcbFootprint] = {}
    for node in root_expr[1:]:
        if not isinstance(node, list) or not node or node[0] not in ("footprint", "module"):
            continue
        ref = _extract_reference(node)
        if not ref or ref in ("REF**", "G***"):
            continue

        fp_raw = node[1] if len(node) >= 2 and isinstance(node[1], str) else ""
        fp_name = fp_raw.split(":", 1)[1] if ":" in fp_raw else fp_raw

        layer_node = _child_node(node, "layer")
        raw_layer = str(layer_node[1]) if layer_node and len(layer_node) >= 2 and isinstance(layer_node[1], str) else "F.Cu"
        layer = "bottom" if raw_layer.strip() == "B.Cu" else "top"

        fx_mm, fy_mm, raw_rot = _parse_at_mm(_child_node(node, "at"), f"{path}#{ref}")
        x_um = mm_to_um(fx_mm)
        y_um = -mm_to_um(fy_mm)
        # KiCad B.Cu flips footprint across local X-axis (+180 deg offset vs geometry.py Y-mirror convention).
        # Keep unsupported placements exact for diagnostics, never round them onto the grid.
        orthogonal = raw_rot % 90 == 0
        eff_rot = (int(raw_rot) + (180 if layer == "bottom" else 0)) % 360 if orthogonal else raw_rot

        pads: dict[str, tuple[int | None, int | None]] = {}
        for child in node[1:]:
            if not isinstance(child, list) or len(child) < 2 or child[0] != "pad":
                continue
            pad_num = child[1].strip() if isinstance(child[1], str) else ""
            if not pad_num or pad_num in pads:
                continue
            if not orthogonal:
                pads[pad_num] = (None, None)
                continue
            dx_mm, dy_mm, _ = _parse_at_mm(_child_node(child, "at"), f"{path}#{ref}.pad[{pad_num}]")
            dx_um, dy_um = mm_to_um(dx_mm), -mm_to_um(dy_mm)
            rx, ry = rotate_point_um(dx_um, dy_um, int(raw_rot) % 360)
            pads[pad_num] = (x_um + rx, y_um + ry)

        footprints[ref] = KiCadPcbFootprint(
            ref=ref,
            footprint=fp_name,
            layer=layer,
            x_um=x_um,
            y_um=y_um,
            rotation_deg=eff_rot,
            pads=pads,
        )

    return footprints, sha256_bytes(raw)
