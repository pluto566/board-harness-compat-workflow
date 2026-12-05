"""Deterministic engineering deliverable generators for V2 harness compatibility reviews."""

from .bundle import SCHEMA_REVIEW_BUNDLE_V2, export_review_bundle
from .matrix_report import (
    SEVERITY_LABELS,
    SEVERITY_ORDER,
    collect_matrix_cells,
    render_compat_matrix_csv,
    render_compat_matrix_md,
)
from .rework_sop import (
    ReworkStep,
    build_continuity_receipt_template,
    cavity_sort_key,
    format_mv_as_v,
    format_um_as_mm,
    plan_rework_steps,
    render_rework_sop_html,
    render_rework_sop_md,
    resolve_connector_views,
)
from .stock_report import (
    ACTION_TIER_LABELS,
    build_stock_ranking,
    render_stock_recommendation_md,
)
from .svg_viewer import (
    SIGNAL_PALETTE,
    build_viewer_payload,
    classify_signal_style,
    compute_continuity_status,
    render_wiring_svg,
    render_wiring_viewer_html,
)

__all__ = [
    "ACTION_TIER_LABELS",
    "ReworkStep",
    "SCHEMA_REVIEW_BUNDLE_V2",
    "SEVERITY_LABELS",
    "SEVERITY_ORDER",
    "SIGNAL_PALETTE",
    "build_continuity_receipt_template",
    "build_stock_ranking",
    "build_viewer_payload",
    "cavity_sort_key",
    "classify_signal_style",
    "collect_matrix_cells",
    "compute_continuity_status",
    "export_review_bundle",
    "format_mv_as_v",
    "format_um_as_mm",
    "plan_rework_steps",
    "render_compat_matrix_csv",
    "render_compat_matrix_md",
    "render_rework_sop_html",
    "render_rework_sop_md",
    "render_stock_recommendation_md",
    "render_wiring_svg",
    "render_wiring_viewer_html",
    "resolve_connector_views",
]
