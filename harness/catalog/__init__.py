"""Connector catalog and 2D rigid-body geometry engine for harness."""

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
from .onboarding import draft_connector_from_eda, register_connector_spec
from .registry import ConnectorCatalog, MatingCheckResult

__all__ = [
    "ConnectorCatalog",
    "GeometryCheckResult",
    "MatingCheckResult",
    "VisualResolution",
    "derive_view_transform",
    "draft_connector_from_eda",
    "mil_to_um",
    "mirror_x_um",
    "mm_to_um",
    "register_connector_spec",
    "resolve_visual_position",
    "rotate_point_um",
    "transform_local_to_board",
    "verify_pcb_pad_geometry",
]
