"""Deterministic engineering deliverable generators for V2 harness compatibility reviews."""

from .bundle import SCHEMA_REVIEW_BUNDLE_V2, export_review_bundle
from .continuity_template import build_continuity_receipt_template
from .matrix_report import (
    SEVERITY_LABELS,
    SEVERITY_ORDER,
    collect_matrix_cells,
    render_compat_matrix_csv,
    render_compat_matrix_md,
)
from .roles_editor_html import render_roles_editor_html
from .sop_html import render_rework_sop_html
from .sop_markdown import render_rework_sop_md
from .sop_planner import (
    ReworkStep,
    cavity_sort_key,
    format_mv_as_v,
    format_um_as_mm,
    plan_rework_steps,
    resolve_connector_views,
)
from .stock_report import (
    ACTION_TIER_LABELS,
    build_stock_ranking,
    render_stock_recommendation_md,
)
from .viewer_html import render_wiring_viewer_html
from .viewer_payload import (
    SIGNAL_PALETTE,
    build_viewer_payload,
    classify_signal_style,
    compute_continuity_status,
)
from .wiring_svg import render_wiring_svg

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
    "render_roles_editor_html",
    "render_rework_sop_md",
    "render_stock_recommendation_md",
    "render_wiring_svg",
    "render_wiring_viewer_html",
    "resolve_connector_views",
]
