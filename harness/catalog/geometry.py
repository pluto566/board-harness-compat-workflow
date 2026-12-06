"""Deterministic 2D rigid-body geometry, PCB pad validation and 4-view cavity resolution.

All coordinates and tolerances use exact integer micrometers (um) to guarantee
zero floating-point drift across platforms.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..contracts import (
    REFERENCE_EDGES,
    VIEW_FACES,
    CavitySpec,
    ConnectorSpec,
    ViewTransform,
    to_plain_data,
)
from ..io_utils import is_exact_int

_DIR_ANGLES = {
    "right": 0,
    "top": 90,
    "left": 180,
    "bottom": 270,
}
_ANGLE_TO_DIR = {angle: name for name, angle in _DIR_ANGLES.items()}
_OPPOSITE_FACES = frozenset({"solder_side", "wire_side"})
_KEY_FEATURE_DIR_SUFFIXES = ("right", "left", "top", "bottom")


@dataclass(frozen=True)
class GeometryCheckResult:
    """Result of verifying PCB pad coordinates against a ConnectorSpec template."""

    ok: bool
    ambiguous_orientation: bool
    max_error_um: int
    matched_pads: int
    missing_pads: tuple[str, ...]
    extra_pads: tuple[str, ...]
    inferred_origin_um: tuple[int, int]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


@dataclass(frozen=True)
class VisualResolution:
    """Result of resolving a visual position reference into a physical cavity ID."""

    resolved: bool
    cavity_id: str | None
    ambiguous_orientation: bool
    cavity_order: tuple[str, ...]
    mirrored: bool
    rotation_deg: int
    source: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


def mil_to_um(value: int | float) -> int:
    """Convert EDA mil coordinate to exact integer micrometers (1 mil = 25.4 um)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"坐标值必须为数值，收到 {value!r}")
    return int(round(float(value) * 25.4))


def mm_to_um(value: int | float) -> int:
    """Convert millimeters to exact integer micrometers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"毫米值必须为数值，收到 {value!r}")
    return int(round(float(value) * 1000.0))


def rotate_point_um(x_um: int, y_um: int, rotation_deg: int) -> tuple[int, int]:
    """Rotate an integer point counter-clockwise by a multiple of 90 degrees."""
    if not (is_exact_int(x_um) and is_exact_int(y_um) and is_exact_int(rotation_deg)):
        raise TypeError("rotate_point_um 需要精确 int 参数")
    angle = rotation_deg % 360
    if angle == 0:
        return x_um, y_um
    if angle == 90:
        return -y_um, x_um
    if angle == 180:
        return -x_um, -y_um
    if angle == 270:
        return y_um, -x_um
    raise ValueError(f"rotation_deg 必须为 90° 的整数倍，收到 {rotation_deg}")


def mirror_x_um(x_um: int, y_um: int) -> tuple[int, int]:
    """Mirror across the Y axis (horizontal left-right flip for bottom/wire-side views)."""
    if not (is_exact_int(x_um) and is_exact_int(y_um)):
        raise TypeError("mirror_x_um 需要精确 int 参数")
    return -x_um, y_um


def transform_local_to_board(
    x_um: int,
    y_um: int,
    *,
    origin_x_um: int = 0,
    origin_y_um: int = 0,
    rotation_deg: int = 0,
    layer: str = "top",
) -> tuple[int, int]:
    """Transform connector-local coordinates to board coordinates (top/bottom + rotation)."""
    if layer not in ("top", "bottom"):
        raise ValueError(f"layer 必须为 'top' 或 'bottom'，收到 {layer!r}")
    px, py = mirror_x_um(x_um, y_um) if layer == "bottom" else (x_um, y_um)
    rx, ry = rotate_point_um(px, py, rotation_deg)
    return rx + origin_x_um, ry + origin_y_um


def _parse_key_token(token: str) -> tuple[str, str] | None:
    """Split '<feature>_<dir>' (e.g. 'boss_right', 'latch_top') into (feature, dir)."""
    if not isinstance(token, str) or "_" not in token:
        return None
    prefix, _, suffix = token.rpartition("_")
    if not prefix or suffix not in _KEY_FEATURE_DIR_SUFFIXES:
        return None
    return prefix, suffix


def _mirror_dir_x(direction: str) -> str:
    if direction == "right":
        return "left"
    if direction == "left":
        return "right"
    return direction


def _expected_pad_positions(
    cavities: tuple[CavitySpec, ...],
    *,
    layer: str,
    rotation_deg: int,
) -> dict[str, tuple[int, int]]:
    return {
        c.default_pad: transform_local_to_board(
            c.x_um, c.y_um, origin_x_um=0, origin_y_um=0, rotation_deg=rotation_deg, layer=layer
        )
        for c in cavities
        if not c.mechanical_only
    }


def _check_180_point_set_symmetry(points: list[tuple[int, int]], tolerance_um: int) -> bool:
    if len(points) <= 1:
        return True
    cx = sum(p[0] for p in points) * 2 // len(points)
    cy = sum(p[1] for p in points) * 2 // len(points)
    for x, y in points:
        rx, ry = cx - x, cy - y
        if not any(abs(rx - ox) <= tolerance_um and abs(ry - oy) <= tolerance_um for ox, oy in points):
            return False
    return True


def verify_pcb_pad_geometry(
    spec: ConnectorSpec,
    pad_coords_um: Mapping[str, tuple[int, int]],
    *,
    layer: str = "top",
    rotation_deg: int = 0,
    tolerance_um: int = 100,
) -> GeometryCheckResult:
    """Verify actual PCB pad coordinates against ConnectorSpec under layer + rotation transform."""
    if not is_exact_int(tolerance_um) or tolerance_um < 0:
        raise ValueError(f"tolerance_um 必须为非负整数，收到 {tolerance_um!r}")
    if layer not in ("top", "bottom"):
        return GeometryCheckResult(
            ok=False,
            ambiguous_orientation=False,
            max_error_um=0,
            matched_pads=0,
            missing_pads=(),
            extra_pads=(),
            inferred_origin_um=(0, 0),
            detail=f"不支持的 PCB 层别: {layer!r}",
        )
    if not is_exact_int(rotation_deg) or rotation_deg % 90 != 0:
        return GeometryCheckResult(
            ok=False,
            ambiguous_orientation=False,
            max_error_um=0,
            matched_pads=0,
            missing_pads=(),
            extra_pads=(),
            inferred_origin_um=(0, 0),
            detail=f"当前仅支持 90° 步进旋转，实际为 {rotation_deg}°",
        )

    expected = _expected_pad_positions(spec.cavities, layer=layer, rotation_deg=rotation_deg)
    mech_pads = {c.default_pad for c in spec.cavities if c.mechanical_only}
    exp_keys = set(expected)
    act_keys = set(pad_coords_um)
    missing = tuple(sorted(exp_keys - act_keys))
    extra = tuple(sorted(act_keys - exp_keys - mech_pads))
    matched_keys = sorted(exp_keys & act_keys)

    if missing or not matched_keys:
        return GeometryCheckResult(
            ok=False,
            ambiguous_orientation=spec.keying.symmetric_ambiguous or not spec.keying.polarized,
            max_error_um=0,
            matched_pads=len(matched_keys),
            missing_pads=missing,
            extra_pads=extra,
            inferred_origin_um=(0, 0),
            detail=f"焊盘集合不完整，缺少 {list(missing)}，多余 {list(extra)}",
        )

    # Translation-invariant origin estimation using integer rounding of mean delta.
    n = len(matched_keys)
    dx_sum = sum(pad_coords_um[k][0] - expected[k][0] for k in matched_keys)
    dy_sum = sum(pad_coords_um[k][1] - expected[k][1] for k in matched_keys)
    origin_x = int(round(dx_sum / n))
    origin_y = int(round(dy_sum / n))

    max_err = 0
    worst_pad = ""
    for pad_id in matched_keys:
        ax, ay = pad_coords_um[pad_id]
        ex, ey = expected[pad_id][0] + origin_x, expected[pad_id][1] + origin_y
        err = max(abs(ax - ex), abs(ay - ey))
        if err > max_err:
            max_err = err
            worst_pad = pad_id

    ok = max_err <= tolerance_um and not extra
    symmetric = (
        spec.keying.symmetric_ambiguous
        or not spec.keying.polarized
    ) and _check_180_point_set_symmetry(list(expected.values()), tolerance_um)

    if not ok:
        if extra:
            detail = f"存在未定义多余焊盘 {list(extra)}"
        else:
            detail = f"焊盘 {worst_pad} 几何偏差 {max_err} um 超过容差 {tolerance_um} um（layer={layer}, rot={rotation_deg}°）"
    elif symmetric:
        detail = f"焊盘几何匹配（最大偏差 {max_err} um），但为无防呆对称封装，需人工确认 1 脚朝向"
    else:
        detail = f"焊盘几何校验通过（{n} 焊盘，layer={layer}, rot={rotation_deg}°, 最大偏差 {max_err} um）"

    return GeometryCheckResult(
        ok=ok,
        ambiguous_orientation=symmetric,
        max_error_um=max_err,
        matched_pads=n,
        missing_pads=missing,
        extra_pads=extra,
        inferred_origin_um=(origin_x, origin_y),
        detail=detail,
    )


def _bucket_values(values: list[int], bucket_tol_um: int) -> list[int]:
    """Cluster nearby integer coordinates into canonical row/col centers."""
    ordered = sorted(values)
    centers: list[list[int]] = []
    for val in ordered:
        if not centers or abs(val - centers[-1][0]) > bucket_tol_um:
            centers.append([val])
        else:
            centers[-1].append(val)
    return [int(round(sum(group) / len(group))) for group in centers]


def _nearest_center(val: int, centers: list[int]) -> int:
    return min(range(len(centers)), key=lambda idx: abs(val - centers[idx]))


def derive_view_transform(
    spec: ConnectorSpec,
    *,
    face: str,
    key_orientation: str,
    reference_edge: str = "left",
) -> tuple[ViewTransform | None, bool, str]:
    """Derive a deterministic ViewTransform for any of 4 faces x 4 reference edges.

    Returns (ViewTransform | None, ambiguous_orientation, reason).
    """
    if face not in VIEW_FACES:
        return None, False, f"不支持的观察面 {face!r}"
    if reference_edge not in REFERENCE_EDGES:
        return None, False, f"不支持的参考边 {reference_edge!r}"

    if spec.keying.symmetric_ambiguous or not spec.keying.polarized:
        return (
            None,
            True,
            f"连接器 {spec.part_number} 为无防呆对称封装（{spec.keying.key_feature}），无法仅凭视角唯一确定针号，请给出丝印 1 脚或物理孔号",
        )

    # First check explicit registered view transforms on spec.
    explicit = spec.find_view(face, key_orientation, reference_edge=reference_edge)
    if explicit is not None:
        return explicit, False, explicit.source or "catalog explicit view"

    base_parsed = _parse_key_token(spec.keying.key_feature)
    req_parsed = _parse_key_token(key_orientation)
    if base_parsed is None or req_parsed is None:
        return (
            None,
            False,
            f"无法解析防呆方向基准 base={spec.keying.key_feature!r} / requested={key_orientation!r}",
        )
    base_feat, base_dir = base_parsed
    req_feat, req_dir = req_parsed
    if base_feat != req_feat and "key" not in (base_feat, req_feat):
        return (
            None,
            False,
            f"连接器 {spec.part_number} 的防呆特征为 {base_feat!r}，与工单描述 {req_feat!r} 不匹配",
        )

    mirrored = face in _OPPOSITE_FACES
    effective_base_dir = _mirror_dir_x(base_dir) if mirrored else base_dir
    delta_deg = (_DIR_ANGLES[req_dir] - _DIR_ANGLES[effective_base_dir]) % 360

    electrical_cavities = tuple(c for c in spec.cavities if not c.mechanical_only)
    if not electrical_cavities:
        return None, False, f"{spec.part_number} 没有可映射的电气孔位"

    transformed: list[tuple[str, int, int]] = []
    for cav in electrical_cavities:
        px, py = mirror_x_um(cav.x_um, cav.y_um) if mirrored else (cav.x_um, cav.y_um)
        rx, ry = rotate_point_um(px, py, delta_deg)
        transformed.append((cav.cavity_id, rx, ry))

    tol = max(100, spec.pitch_um // 4) if spec.pitch_um > 0 else 100
    if reference_edge in ("left", "right"):
        y_centers = list(reversed(_bucket_values([p[2] for p in transformed], tol)))
        rows: list[list[tuple[str, int, int]]] = [[] for _ in y_centers]
        for item in transformed:
            rows[_nearest_center(item[2], y_centers)].append(item)
        ordered_ids: list[str] = []
        for row_items in rows:
            row_items.sort(key=lambda item: item[1], reverse=(reference_edge == "right"))
            ordered_ids.extend(item[0] for item in row_items)
        row_count = len(y_centers)
    else:
        x_centers = _bucket_values([p[1] for p in transformed], tol)
        cols: list[list[tuple[str, int, int]]] = [[] for _ in x_centers]
        for item in transformed:
            cols[_nearest_center(item[1], x_centers)].append(item)
        ordered_ids = []
        for col_items in cols:
            col_items.sort(key=lambda item: item[2], reverse=(reference_edge == "top"))
            ordered_ids.extend(item[0] for item in col_items)
        row_count = len(x_centers)

    # Guard against irregular staggered rows not divisible cleanly
    if len(ordered_ids) % row_count != 0:
        row_count = 1

    citation = "; ".join(spec.citations) if spec.citations else f"catalog:{spec.part_number}"
    vt = ViewTransform(
        part_number=spec.part_number,
        face=face,
        key_orientation=key_orientation,
        cavity_order=tuple(ordered_ids),
        reference_edge=reference_edge,
        row_count=row_count,
        mirrored=mirrored,
        rotation_deg=delta_deg,
        source=f"rigid_body_2d({citation})",
    )
    return vt, False, vt.source


def resolve_visual_position(
    spec: ConnectorSpec,
    *,
    face: str,
    key_orientation: str,
    position: int,
    reference_edge: str = "left",
    row: int = 1,
) -> VisualResolution:
    """Resolve a 1-based visual position (and optional row) into a physical cavity ID."""
    vt, ambiguous, reason = derive_view_transform(
        spec,
        face=face,
        key_orientation=key_orientation,
        reference_edge=reference_edge,
    )
    if vt is None:
        return VisualResolution(
            resolved=False,
            cavity_id=None,
            ambiguous_orientation=ambiguous,
            cavity_order=(),
            mirrored=face in _OPPOSITE_FACES,
            rotation_deg=0,
            source="",
            reason=reason,
        )
    cavity = vt.resolve_position(position, row=row)
    if cavity is None:
        return VisualResolution(
            resolved=False,
            cavity_id=None,
            ambiguous_orientation=False,
            cavity_order=vt.cavity_order,
            mirrored=vt.mirrored,
            rotation_deg=vt.rotation_deg,
            source=vt.source,
            reason=f"位置 (row={row}, pos={position}) 超出 {spec.part_number} 范围（共 {vt.row_count} 排 × {len(vt.cavity_order) // vt.row_count} 列）",
        )
    return VisualResolution(
        resolved=True,
        cavity_id=cavity,
        ambiguous_orientation=False,
        cavity_order=vt.cavity_order,
        mirrored=vt.mirrored,
        rotation_deg=vt.rotation_deg,
        source=vt.source,
        reason=f"{spec.part_number} {face}/{key_orientation} 从 {reference_edge} 起第 {row} 排第 {position} 孔 → 物理孔 {cavity}",
    )
