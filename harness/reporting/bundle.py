"""Atomic review-bundle exporter producing the complete engineering deliverable suite."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ..contracts import (
    FleetCoverResultV2,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..evidence import validate_safe_output_dir
from ..io_utils import file_entry, json_bytes, manifest_id, sha256_bytes, write_new_bytes
from .continuity_template import build_continuity_receipt_template
from .matrix_report import collect_matrix_cells, render_compat_matrix_csv, render_compat_matrix_md
from .sop_html import render_rework_sop_html
from .sop_markdown import render_rework_sop_md
from .stock_report import build_stock_ranking, render_stock_recommendation_md
from .viewer_html import render_wiring_viewer_html
from .viewer_payload import continuity_summary

SCHEMA_REVIEW_BUNDLE_V2 = "review-bundle/2"


def _publish(target: Path, payloads: dict[str, bytes]) -> None:
    """Stage and reread the whole bundle before renaming. Never merge with existing files."""
    if target.exists() and any(target.iterdir()):
        if set(p.name for p in target.iterdir()) == set(payloads) and all(
            (target / name).is_file() and not (target / name).is_symlink()
            and (target / name).read_bytes() == data for name, data in payloads.items()
        ):
            return
        raise ValueError(f"报告目录已有不同内容，未覆盖任何文件。请指定新的空目录 {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".review-", dir=target.parent) as tmp:
        stage = Path(tmp) / "bundle"
        for name, data in payloads.items():
            write_new_bytes(stage / name, data)
            if (stage / name).read_bytes() != data:
                raise OSError(f"报告暂存文件校验失败 {name}")
        # Windows does not support replacing an existing empty directory by rename.
        existed = target.exists()
        if existed:
            target.rmdir()  # atomic empty-only check, never recursive
        try:
            stage.rename(target)
        except OSError:
            if existed:
                target.mkdir(exist_ok=True)
            raise


def export_review_bundle(
    out_dir: Path | str,
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    fleet_cover: FleetCoverResultV2 | None = None,
    *,
    diff_report: dict[str, Any] | None = None,
    include_extras: bool = False,
) -> dict[str, Any]:
    """Atomically write the V2 engineering review bundle and return audit summary metadata.

    Always writes:
      - `rework_sop.html` (embeds `<script id="continuity-receipt-template">` for offline export)
      - `wiring_viewer.html` (self-contained offline HTML/JS SVG viewer)
      - `audit_summary.json` (written last with SHA-256 manifest of all deliverables)
    Conditionally writes:
      - `candidate.json` when an independently verified primary solution exists
      - `diff_report.json` and `diff_report.md` when `diff_report` is supplied
      - `compat_matrix.md` and `compat_matrix.csv` when `len(cells) > 1 or include_extras`
      - `stock_recommendation.md` when `fleet_cover is not None or include_extras`
      - `rework_sop.md` and standalone `continuity_receipt_template.json` when `include_extras=True`
    """
    target_dir = validate_safe_output_dir(out_dir)
    if solve_result.snapshot_id != workspace.snapshot_id or solve_result.order_id != order.order_id:
        raise ValueError("报告与工单或快照不一致")
    if recheck_proof and (not recheck_proof.passed or recheck_proof.snapshot_id != workspace.snapshot_id
                          or recheck_proof.verdict != solve_result.verdict):
        raise ValueError("复核失败或复核记录不匹配，拒绝导出")

    cells = collect_matrix_cells(workspace, order, solve_result, recheck_proof, matrix_cells)
    primary = solve_result.primary_solution
    # Render all deterministic artifacts in memory before atomic disk commits
    sop_html = render_rework_sop_html(workspace, order, solve_result, recheck_proof)
    viewer_html = render_wiring_viewer_html(workspace, order, solve_result, recheck_proof, cells)

    payloads: dict[str, bytes] = {
        "rework_sop.html": sop_html.encode("utf-8"),
        "wiring_viewer.html": viewer_html.encode("utf-8"),
    }
    if len(cells) > 1 or include_extras:
        compat_md = render_compat_matrix_md(workspace, order, solve_result, recheck_proof, cells)
        compat_csv = render_compat_matrix_csv(workspace, order, solve_result, recheck_proof, cells)
        payloads["compat_matrix.md"] = compat_md.encode("utf-8")
        payloads["compat_matrix.csv"] = compat_csv.encode("utf-8")
    if fleet_cover is not None or include_extras:
        stock_md = render_stock_recommendation_md(workspace, order, solve_result, recheck_proof, cells, fleet_cover)
        payloads["stock_recommendation.md"] = stock_md.encode("utf-8")
    if include_extras:
        sop_md = render_rework_sop_md(workspace, order, solve_result, recheck_proof)
        receipt_template = build_continuity_receipt_template(workspace, order, solve_result)
        payloads["rework_sop.md"] = sop_md.encode("utf-8")
        payloads["continuity_receipt_template.json"] = json_bytes(receipt_template, indent=2, sort_keys=False)
    if primary is not None and recheck_proof is not None:
        raw = json_bytes(primary.candidate.to_dict())
        if sha256_bytes(raw) != recheck_proof.candidate_sha256:
            raise ValueError("候选线序摘要与复核记录不一致")
        payloads["candidate.json"] = raw
    elif primary is not None and solve_result.verdict == "REPIN":
        raise ValueError("缺少有效独立复核，无法交付改针候选")
    if diff_report is not None:
        payloads["diff_report.json"] = json_bytes(diff_report)
        payloads["diff_report.md"] = (diff_report["summary_markdown"] + "\n").encode("utf8")
    files_manifest = {name: file_entry(name, data) for name, data in payloads.items()}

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
        **continuity_summary(workspace, order, solve_result),
        "optimality_proven": solve_result.optimality_proven,
        "budget_exhausted": solve_result.budget_exhausted,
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
                "infeasibility_verified": recheck_proof.infeasibility_verified,
                "feasibility_verified": recheck_proof.feasibility_verified,
                "optimality_verified": recheck_proof.optimality_verified,
                "proof_scope": recheck_proof.proof_scope,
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
                "stock_available": item["stock_available"], "note": item["note"],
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
    payloads["audit_summary.json"] = json_bytes(summary_body)
    audit_sha = sha256_bytes(payloads["audit_summary.json"])
    _publish(target_dir, payloads)

    return {
        **summary_body,
        "out_dir": str(target_dir),
        "audit_summary_sha256": audit_sha,
    }
