"""Deterministic engineering deliverable generators for V2 harness compatibility reviews."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_MOD: dict[str, str] = {
    "SCHEMA_REVIEW_BUNDLE_V2": ".bundle",
    "export_review_bundle": ".bundle",
    "build_continuity_receipt_template": ".continuity_template",
    "SEVERITY_LABELS": ".matrix_report",
    "SEVERITY_ORDER": ".matrix_report",
    "collect_matrix_cells": ".matrix_report",
    "render_compat_matrix_csv": ".matrix_report",
    "render_compat_matrix_md": ".matrix_report",
    "render_roles_editor_html": ".roles_editor_html",
    "render_rework_sop_html": ".sop_html",
    "render_rework_sop_md": ".sop_markdown",
    "ReworkStep": ".sop_planner",
    "cavity_sort_key": ".sop_planner",
    "format_mv_as_v": ".sop_planner",
    "format_um_as_mm": ".sop_planner",
    "plan_rework_steps": ".sop_planner",
    "resolve_connector_views": ".sop_planner",
    "ACTION_TIER_LABELS": ".stock_report",
    "build_stock_ranking": ".stock_report",
    "render_stock_recommendation_md": ".stock_report",
    "render_wiring_viewer_html": ".viewer_html",
    "SIGNAL_PALETTE": ".viewer_payload",
    "build_viewer_payload": ".viewer_payload",
    "classify_signal_style": ".viewer_payload",
    "compute_continuity_status": ".viewer_payload",
    "render_wiring_svg": ".wiring_svg",
}

__all__ = sorted(_LAZY_MOD)


def __getattr__(name: str) -> Any:
    mod_name = _LAZY_MOD.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(importlib.import_module(mod_name, __name__), name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
