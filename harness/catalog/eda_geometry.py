"""Connector pad geometry estimation and mechanical mounting-pad detection for EDA drafts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..adapters.parsers import _GND_NET_RE, _NC_NET_RE, _SHIELD_NET_RE
from .geometry import _bucket_values, _nearest_center, mirror_x_um, rotate_point_um

_MECH_PIN_RE = re.compile(r"^(?:MH|MP|MT|TAB|BOSS|MECH|PEG|FIX)\d*$", re.IGNORECASE)
_BUCKET_TOL_UM = 250


@dataclass(frozen=True)
class EstimatedGeometry:
    """Estimated connector grid geometry separating electrical and mechanical pads."""

    rows: int
    pitch_um: int | None
    circuits: int
    cavities: list[dict[str, Any]]
    mechanical_pads: list[str]


def _is_non_signal_pin(pin: Any) -> bool:
    net = (pin.net or "").strip()
    return bool(
        pin.no_connected
        or not net
        or _NC_NET_RE.match(net)
        or _GND_NET_RE.match(net)
        or _SHIELD_NET_RE.match(net)
    )


def _snap_pitch_um(delta_um: int) -> int:
    rounded = int(round(delta_um, -1))
    return rounded if abs(delta_um - rounded) <= 5 else delta_um


def _to_local_pts(pins: Sequence[Any], layer: str, rotation_deg: int) -> dict[str, tuple[int, int]]:
    if not pins:
        return {}
    cx = int(round(sum(p.x_um for p in pins) / len(pins)))
    cy = int(round(sum(p.y_um for p in pins) / len(pins)))
    inv_rot = (-rotation_deg) % 360
    pts: dict[str, tuple[int, int]] = {}
    for p in pins:
        rx, ry = rotate_point_um(p.x_um - cx, p.y_um - cy, inv_rot)
        pts[p.pin_number] = mirror_x_um(rx, ry) if layer == "bottom" else (rx, ry)
    return pts


def _detect_outer_ear_mechanical_pins(
    pins: Sequence[Any],
    local_pts: dict[str, tuple[int, int]],
) -> set[str]:
    if len(pins) < 3:
        return set()
    by_id = {p.pin_number: p for p in pins}

    for group_idx, span_idx in ((1, 0), (0, 1)):
        centers = _bucket_values([local_pts[p.pin_number][group_idx] for p in pins], _BUCKET_TOL_UM)
        groups: list[list[str]] = [[] for _ in centers]
        for p in pins:
            groups[_nearest_center(local_pts[p.pin_number][group_idx], centers)].append(p.pin_number)
        max_len = max(len(g) for g in groups)
        if max_len < 2:
            continue

        main_ids = {pid for g in groups if len(g) == max_len for pid in g}
        rem_ids = [p.pin_number for p in pins if p.pin_number not in main_ids]
        if 1 <= len(rem_ids) <= 4 and len(rem_ids) < max_len:
            if all(_is_non_signal_pin(by_id[pid]) for pid in rem_ids):
                main_spans = [local_pts[pid][span_idx] for pid in main_ids]
                min_s, max_s = min(main_spans), max(main_spans)
                grid_vals = _bucket_values(main_spans, _BUCKET_TOL_UM)
                if all(
                    local_pts[pid][span_idx] < min_s - _BUCKET_TOL_UM
                    or local_pts[pid][span_idx] > max_s + _BUCKET_TOL_UM
                    or min(abs(local_pts[pid][span_idx] - g) for g in grid_vals) > _BUCKET_TOL_UM
                    for pid in rem_ids
                ):
                    return set(rem_ids)

        # Single-line outer ears (e.g. Type-C shell tabs aligned on the same Y line)
        if len(groups) == 1 and len(groups[0]) >= 4:
            ordered = sorted(groups[0], key=lambda pid: local_pts[pid][span_idx])
            coords = [local_pts[pid][span_idx] for pid in ordered]
            gaps = [coords[i + 1] - coords[i] for i in range(len(coords) - 1)]
            pos_gaps = [g for g in gaps if g > _BUCKET_TOL_UM]
            if not pos_gaps:
                continue
            core_pitch = min(pos_gaps)
            best_range: tuple[int, int] | None = None
            i = 0
            while i < len(ordered):
                j = i
                while j < len(gaps) and abs(gaps[j] - core_pitch) <= _BUCKET_TOL_UM:
                    j += 1
                if best_range is None or (j - i) > (best_range[1] - best_range[0]):
                    best_range = (i, j)
                i = j + 1
            if best_range is not None:
                a, b = best_range
                core_len = b - a + 1
                outer = ordered[:a] + ordered[b + 1 :]
                if core_len >= 2 and 1 <= len(outer) <= 4 and len(outer) < core_len:
                    if all(_is_non_signal_pin(by_id[pid]) for pid in outer):
                        edge_gaps = ([gaps[a - 1]] if a > 0 else []) + ([gaps[b]] if b < len(gaps) else [])
                        if edge_gaps and all(
                            g > core_pitch * 1.35 and abs(g - round(g / core_pitch) * core_pitch) > _BUCKET_TOL_UM
                            for g in edge_gaps
                        ):
                            return set(outer)
    return set()


def estimate_connector_geometry(pins: Sequence[Any], layer: str, rotation_deg: int) -> EstimatedGeometry:
    """Estimate rows, pitch_um, electrical circuits, and cavities while separating mechanical tabs."""
    mech_ids: set[str] = {
        p.pin_number
        for p in pins
        if _is_non_signal_pin(p)
        and (_MECH_PIN_RE.match(p.pin_number.strip()) or (p.pin_name and _MECH_PIN_RE.match(p.pin_name.strip())))
    }
    rem_coord_pins = [p for p in pins if p.pin_number not in mech_ids and p.x_um is not None and p.y_um is not None]
    if rem_coord_pins:
        init_pts = _to_local_pts(rem_coord_pins, layer, rotation_deg)
        mech_ids.update(_detect_outer_ear_mechanical_pins(rem_coord_pins, init_pts))

    elec_pins = [p for p in pins if p.pin_number not in mech_ids]
    if not elec_pins:
        # Never classify every pin of a part as mechanical.
        mech_ids.clear()
        elec_pins = list(pins)

    elec_coord_pins = [p for p in elec_pins if p.x_um is not None and p.y_um is not None]
    mechanical_pads = [p.pin_number for p in pins if p.pin_number in mech_ids]

    if not elec_coord_pins:
        cavs: list[dict[str, Any]] = []
        elec_idx = 0
        mech_idx = 0
        for p in pins:
            if p.pin_number in mech_ids:
                mech_idx += 1
                cavs.append({
                    "cavity_id": p.pin_number, "default_pad": p.pin_number,
                    "row": 1, "col": len(elec_pins) + mech_idx, "x_um": 0, "y_um": 0,
                    "mechanical_only": True, "max_crimps": 0, "rated_current_ma": 0,
                })
            else:
                elec_idx += 1
                cavs.append({"cavity_id": p.pin_number, "default_pad": p.pin_number, "row": 1, "col": elec_idx, "x_um": 0, "y_um": 0})
        return EstimatedGeometry(rows=1, pitch_um=None, circuits=len(elec_pins), cavities=cavs, mechanical_pads=mechanical_pads)

    cx = int(round(sum(p.x_um for p in elec_coord_pins) / len(elec_coord_pins)))
    cy = int(round(sum(p.y_um for p in elec_coord_pins) / len(elec_coord_pins)))
    inv_rot = (-rotation_deg) % 360
    local_pts: dict[str, tuple[int, int]] = {}
    for p in pins:
        if p.x_um is not None and p.y_um is not None:
            rx, ry = rotate_point_um(p.x_um - cx, p.y_um - cy, inv_rot)
            local_pts[p.pin_number] = mirror_x_um(rx, ry) if layer == "bottom" else (rx, ry)

    x_centers = _bucket_values([local_pts[p.pin_number][0] for p in elec_coord_pins], _BUCKET_TOL_UM)
    y_centers = list(reversed(_bucket_values([local_pts[p.pin_number][1] for p in elec_coord_pins], _BUCKET_TOL_UM)))
    deltas = [abs(x_centers[i + 1] - x_centers[i]) for i in range(len(x_centers) - 1)]
    deltas.extend(abs(y_centers[i] - y_centers[i + 1]) for i in range(len(y_centers) - 1))
    pos_deltas = [d for d in deltas if d > 0]
    pitch_um = _snap_pitch_um(min(pos_deltas)) if pos_deltas else None

    if len(y_centers) <= 1:
        rows, mode = 1, "horiz_1"
    elif len(x_centers) <= 1 and len(y_centers) > 1:
        rows, mode = 1, "vert_1"
    elif len(x_centers) > 1 and len(y_centers) > len(x_centers):
        rows, mode = len(x_centers), "vert_multi"
    else:
        rows, mode = len(y_centers), "std_multi"

    cavs = []
    elec_idx = 0
    mech_idx = 0
    for p in pins:
        if p.pin_number in mech_ids:
            mech_idx += 1
            lx, ly = local_pts.get(p.pin_number, (0, 0))
            cavs.append({
                "cavity_id": p.pin_number, "default_pad": p.pin_number,
                "row": 1, "col": len(elec_pins) + mech_idx, "x_um": lx, "y_um": ly,
                "mechanical_only": True, "max_crimps": 0, "rated_current_ma": 0,
            })
            continue
        elec_idx += 1
        if p.pin_number in local_pts:
            lx, ly = local_pts[p.pin_number]
            x_idx, y_idx = _nearest_center(lx, x_centers), _nearest_center(ly, y_centers)
            if mode == "horiz_1":
                row, col = 1, x_idx + 1
            elif mode == "vert_1":
                row, col = 1, y_idx + 1
            elif mode == "vert_multi":
                row, col = x_idx + 1, y_idx + 1
            else:
                row, col = y_idx + 1, x_idx + 1
        else:
            lx, ly, row, col = 0, 0, 1, elec_idx
        cavs.append({"cavity_id": p.pin_number, "default_pad": p.pin_number, "row": row, "col": col, "x_um": lx, "y_um": ly})

    return EstimatedGeometry(rows=rows, pitch_um=pitch_um, circuits=len(elec_pins), cavities=cavs, mechanical_pads=mechanical_pads)
