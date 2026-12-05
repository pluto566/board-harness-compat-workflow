"""Connector catalog and 2D rigid-body geometry engine for harness_v2."""

from .geometry import (
    GeometryCheckResult,
    VisualResolution,
    derive_view_transform,
    mil_to_um,
    mirror_x_um,
    mm_to_um,
    resolve_visual_position,
    rotate_point_um,
    transform_local_to_board,
    verify_pcb_pad_geometry,
)
from .registry import ConnectorCatalog, MatingCheckResult

__all__ = [
    "ConnectorCatalog",
    "GeometryCheckResult",
    "MatingCheckResult",
    "VisualResolution",
    "derive_view_transform",
    "mil_to_um",
    "mirror_x_um",
    "mm_to_um",
    "resolve_visual_position",
    "rotate_point_um",
    "transform_local_to_board",
    "verify_pcb_pad_geometry",
]
