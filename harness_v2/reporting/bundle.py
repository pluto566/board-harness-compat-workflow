"""Atomic review-bundle exporter producing the complete engineering deliverable suite."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..contracts import (
    FleetCoverResultV2,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import atomic_write_bytes, atomic_write_json, file_entry, json_bytes, manifest_id
from .continuity_template import build_continuity_receipt_template
from .matrix_report import collect_matrix_cells, render_compat_matrix_csv, render_compat_matrix_md
from .sop_html import render_rework_sop_html
from .sop_markdown import render_rework_sop_md
from .stock_report import build_stock_ranking, render_stock_recommendation_md
from .viewer_html import render_wiring_viewer_html
from .viewer_payload import compute_continuity_status

SCHEMA_REVIEW_BUNDLE_V2 = "review-bundle/2"


def export_review_bundle(
    out_dir: Path | str,
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    fleet_cover: FleetCoverResultV2 | None = None,
) -> dict[str, Any]:
    """Atomically write the full V2 engineering review bundle and return audit summary metadata.

    Writes:
      - `compat_matrix.md`
      - `compat_matrix.csv`
      - `rework_sop.md`
      - `rework_sop.html`
      - `wiring_viewer.html`
      - `stock_recommendation.md`
      - `continuity_receipt_template.json`
      - `audit_summary.json` (written last with SHA-256 manifest of all deliverables)
    """
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    cells = collect_matrix_cells(workspace, order, solve_result, recheck_proof, matrix_cells)
    primary = solve_result.primary_solution
    active_hid = (
        primary.harness_id
        if primary is not None
        else (
            order.candidate_harnesses[0]
            if order.candidate_harnesses
            else (workspace.inventory[0].harness_id if workspace.inventory else "UNKNOWN")
        )
    )
    active_topo = primary.candidate.topology if primary is not None else workspace.inventory_map().get(active_hid)
    continuity_status, _ = compute_continuity_status(workspace, active_hid, active_topo)

    # Render all deterministic artifacts in memory before atomic disk commits
    compat_md = render_compat_matrix_md(workspace, order, solve_result, recheck_proof, cells)
    compat_csv = render_compat_matrix_csv(workspace, order, solve_result, recheck_proof, cells)
    sop_md = render_rework_sop_md(workspace, order, solve_result, recheck_proof)
    sop_html = render_rework_sop_html(workspace, order, solve_result, recheck_proof)
    viewer_html = render_wiring_viewer_html(workspace, order, solve_result, recheck_proof, cells)
    stock_md = render_stock_recommendation_md(workspace, order, solve_result, recheck_proof, cells, fleet_cover)
    receipt_template = build_continuity_receipt_template(workspace, order, solve_result)

    artifact_payloads: tuple[tuple[str, bytes], ...] = (
        ("compat_matrix.md", compat_md.encode("utf-8")),
        ("compat_matrix.csv", compat_csv.encode("utf-8")),
        ("rework_sop.md", sop_md.encode("utf-8")),
        ("rework_sop.html", sop_html.encode("utf-8")),
        ("wiring_viewer.html", viewer_html.encode("utf-8")),
        ("stock_recommendation.md", stock_md.encode("utf-8")),
        ("continuity_receipt_template.json", json_bytes(receipt_template, indent=2, sort_keys=False)),
    )

    files_manifest: dict[str, dict[str, Any]] = {}
    for filename, raw_bytes in artifact_payloads:
        digest = atomic_write_bytes(target_dir / filename, raw_bytes)
        entry = file_entry(filename, raw_bytes)
        assert entry["sha256"] == digest
        files_manifest[filename] = entry

    regression_count = sum(
        1 for c in cells if c.regression_risk or (c.before_compatible and c.after_compatible is False)
    )
    s0_before = sum(1 for c in cells if c.before_hazard and c.before_hazard.max_severity == "S0")
    s0_after = sum(1 for c in cells if c.after_hazard and c.after_hazard.max_severity == "S0")
    s1_before = sum(1 for c in cells if c.before_hazard and c.before_hazard.max_severity == "S1")
    s1_after = sum(1 for c in cells if c.after_hazard and c.after_hazard.max_severity == "S1")
    s2_before = sum(1 for c in cells if c.before_hazard and c.before_hazard.max_severity == "S2")
    s2_after = sum(1 for c in cells if c.after_hazard and c.after_hazard.max_severity == "S2")

    stock_ranking = build_stock_ranking(workspace, order, solve_result, recheck_proof, cells)

    summary_body: dict[str, Any] = {
        "schema": SCHEMA_REVIEW_BUNDLE_V2,
        "order_id": order.order_id,
        "title": order.title,
        "snapshot_id": workspace.snapshot_id,
        "workspace_source": workspace.source,
        "scope": workspace.scope,
        "evidence_tier": workspace.evidence_tier,
        "trust_verified": workspace.trust_verified,
        "continuity_status": continuity_status,
        "verdict": solve_result.verdict,
        "solver_backend": solve_result.solver_backend,
        "solver_level": solve_result.solver_level,
        "reason": solve_result.reason,
        "host_board_id": order.host_board_id,
        "host_connector_ref": order.host_connector_ref,
        "required_boards": list(order.required_board_ids),
        "primary_solution": (
            {
                "harness_id": primary.harness_id,
                "verdict": primary.verdict,
                "action_tier": primary.action_tier,
                "moved_terminals": primary.moved_terminals,
                "total_cost": primary.total_cost,
                "cycle_complexity": primary.cycle_complexity,
                "compatible_boards": list(primary.compatible_boards),
                "incompatible_boards": list(primary.incompatible_boards),
            }
            if primary is not None
            else None
        ),
        "recheck": (
            {
                "passed": recheck_proof.passed,
                "verdict": recheck_proof.verdict,
                "candidate_sha256": recheck_proof.candidate_sha256,
                "merged_net_count": recheck_proof.merged_net_count,
                "s0_findings_count": recheck_proof.s0_findings_count,
                "s1_findings_count": recheck_proof.s1_findings_count,
                "s2_findings_count": recheck_proof.s2_findings_count,
                "s3_findings_count": recheck_proof.s3_findings_count,
                "dual_verified": recheck_proof.dual_verified,
                "hall_verified": recheck_proof.hall_verified,
                "moves_verified": recheck_proof.moves_verified,
                "cost_verified": recheck_proof.cost_verified,
                "detail": recheck_proof.detail,
            }
            if recheck_proof is not None
            else None
        ),
        "matrix_summary": {
            "total_cells": len(cells),
            "before_compatible_count": sum(1 for c in cells if c.before_compatible),
            "after_compatible_count": sum(1 for c in cells if c.after_compatible is True),
            "regression_count": regression_count,
            "hazards": {
                "s0_before": s0_before,
                "s0_after": s0_after,
                "s1_before": s1_before,
                "s1_after": s1_after,
                "s2_before": s2_before,
                "s2_after": s2_after,
            },
        },
        "top_stock_recommendations": [
            {
                "rank": item["rank"],
                "harness_id": item["harness_id"],
                "verdict": item["verdict"],
                "action_tier": item["action_tier"],
                "moved_terminals": item["moved_terminals"],
                "total_cost": item["total_cost"],
                "cross_plug_severity": item["cross_plug_severity"],
            }
            for item in stock_ranking[:5]
        ],
        "fleet_cover": (
            {
                "feasible": fleet_cover.feasible,
                "total_sku_count": fleet_cover.total_sku_count,
                "total_cost": fleet_cover.total_cost,
                "selected_harnesses": list(fleet_cover.selected_harnesses),
                "covered_pair_count": len(fleet_cover.covered_pairs),
                "uncovered_pair_count": len(fleet_cover.uncovered_pairs),
                "s0_mismating_count": len(fleet_cover.s0_mismating_pairs),
                "reason": fleet_cover.reason,
            }
            if fleet_cover is not None
            else None
        ),
        "files": files_manifest,
    }

    summary_body["bundle_id"] = manifest_id(summary_body)
    audit_sha = atomic_write_json(target_dir / "audit_summary.json", summary_body, indent=2, sort_keys=False)

    return {
        **summary_body,
        "out_dir": str(target_dir),
        "audit_summary_sha256": audit_sha,
    }
