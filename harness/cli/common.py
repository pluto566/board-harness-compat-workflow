"""Shared CLI exit codes, output emitters, and workspace/order/matrix loaders."""

from __future__ import annotations

import argparse
import tempfile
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
from ..io_utils import ConfirmationRequiredV2, strict_json_object
from .exit_codes import (
    EXIT_BENCHMARK_FAIL,
    EXIT_ERROR,
    EXIT_NEEDS_CONFIRMATION,
    EXIT_OK,
    EXIT_UNSAT,
    VERDICT_EXIT_CODES,
    _emit_error,
    _emit_json,
)

M1_BENCHMARK_CASES = (
    ("cases/case01_reuse.json", "PASS"),
    ("cases/case02_repin.json", "REPIN"),
    ("cases/case03_unsat.json", "UNSAT"),
)


def solve_and_recheck(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    candidate_dir: Path | None = None,
    *,
    backend: str = "stdlib_exact",
    l3_node_budget: int | None = None,
) -> tuple[SolveResultV2, RecheckProofV2]:
    """Run deterministic solve_v2, atomically persist candidate.json, and certify with recheck_v2."""
    from ..recheck import recheck_v2, write_candidate_v2
    from ..solver import solve_v2

    solve_result = solve_v2(workspace, order, backend=backend, l3_node_budget=l3_node_budget)
    primary = solve_result.primary_solution
    if primary is None:
        proof = recheck_v2(workspace, order, None, solve_result, raise_on_fail=False)
        return solve_result, proof

    if candidate_dir is not None:
        cand_dir = Path(candidate_dir)
        cand_dir.mkdir(parents=True, exist_ok=True)
        cand_path = cand_dir / "candidate.json"
        written_sha = write_candidate_v2(cand_path, primary.candidate)
        proof = recheck_v2(
            workspace,
            order,
            cand_path,
            solve_result,
            written_digest=written_sha,
            raise_on_fail=False,
        )
        return solve_result, proof

    with tempfile.TemporaryDirectory(prefix="harness-v2-cand-") as tmp:
        cand_path = Path(tmp) / "candidate.json"
        written_sha = write_candidate_v2(cand_path, primary.candidate)
        proof = recheck_v2(
            workspace,
            order,
            cand_path,
            solve_result,
            written_digest=written_sha,
            raise_on_fail=False,
        )
        return solve_result, proof


def _load_workspace_source(
    args: argparse.Namespace,
) -> tuple[WorkspaceEvidenceV2, WorkOrderV2 | None]:
    """Load a scenario, an explicit V2 workspace, or the default frozen evidence."""
    scenario = getattr(args, "scenario", None)
    ws_manifest = getattr(args, "workspace", None)
    if snapshot := getattr(args, "v1_snapshot", None):
        raise ConfirmationRequiredV2("UNSUPPORTED_SNAPSHOT", snapshot, "请通过 workspace 指定 V2 工作区清单")
    if scenario and ws_manifest:
        raise ValueError("--scenario 与 --workspace 不可同时指定")

    if scenario:
        from cases.benchmarks import load_scenario
        return load_scenario(scenario)
    if ws_manifest:
        from ..evidence.workspace import load_workspace_manifest
        cache_dir = Path(args.cache_dir) if getattr(args, "cache_dir", None) else None
        trust_root = Path(args.trust_root) if getattr(args, "trust_root", None) else None
        loaded = load_workspace_manifest(
            Path(ws_manifest),
            cache_dir=cache_dir,
            trust_root=trust_root,
        )
        return loaded.workspace, None
    from cases.benchmarks.verified_eda import load_eda_workspace
    return load_eda_workspace(trusted_id=getattr(args, "trusted_id", None)), None


def _default_connector_refs(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2 | None = None,
) -> tuple[str, str, str, str]:
    """Infer deterministic, order-invariant (host_conn_ref, target_conn_ref, host_end_id, target_end_id)."""
    if order is not None:
        if order.targets:
            canon = min(order.targets, key=lambda t: (t.end_id, t.connector_ref, t.board_id))
            t_conn, t_end = canon.connector_ref, canon.end_id
        else:
            t_conn, t_end = order.host_connector_ref, "B"
        return order.host_connector_ref, t_conn, order.host_end_id, t_end
    host_boards = [b for b in workspace.boards if b.role == "host"] or list(workspace.boards[:1])
    target_boards = [b for b in workspace.boards if b not in host_boards] or list(workspace.boards[1:])
    h_conn = host_boards[0].connectors[0].connector_ref if host_boards and host_boards[0].connectors else "J1"
    t_conn = target_boards[0].connectors[0].connector_ref if target_boards and target_boards[0].connectors else h_conn
    h_end = workspace.inventory[0].ends[0].end_id if workspace.inventory and workspace.inventory[0].ends else "A"
    t_end = workspace.inventory[0].ends[1].end_id if workspace.inventory and len(workspace.inventory[0].ends) >= 2 else "B"
    return h_conn, t_conn, h_end, t_end


def _load_order_for_review(
    args: argparse.Namespace,
    workspace: WorkspaceEvidenceV2,
    default_order: WorkOrderV2 | None,
) -> tuple[WorkOrderV2 | None, Any | None]:
    """Resolve WorkOrderV2 from --case, --order/--order-file, or scenario default.

    Returns `(order, checklist_if_incomplete)`.
    """
    case_path = getattr(args, "case", None)
    order_text = getattr(args, "order", None)
    order_file = getattr(args, "order_file", None)
    order_id_override = getattr(args, "order_id", None)

    if sum(arg is not None for arg in (case_path, order_text, order_file)) > 1:
        raise ValueError("--case、--order、--order-file 只能选择一个工单来源")
    if order_file:
        order_text = Path(order_file).read_text(encoding="utf-8")

    if case_path:
        p = Path(case_path)
        raw = strict_json_object(p.read_bytes(), str(p))
        schema = raw.get("schema")
        if schema is None and "required_boards" in raw and "harness" in raw:
            from cases.benchmarks.verified_eda import read_eda_order
            wo, _ = read_eda_order(raw, str(p))
            return wo, None
        from ..order_flow.audit import audit_draft_v2
        from ..order_flow.clarify import build_clarification_checklist
        oid = order_id_override or str(raw.get("order_id") or p.stem)
        if schema == "order-draft/2":
            turns = raw.pop("turns", None)
            raw.pop("order_id", None)
            if not isinstance(turns, list) or not turns or not all(isinstance(t, str) and t.strip() for t in turns):
                # Keep the user's unresolved questions even when an unauditable draft is rejected.
                pending = list(raw.get("uncertainties") or ())
                pending.append({
                    "field": "turns", "detail": "草稿须随附 turns 原文列表，以重新核对引文、锁孔和权限。",
                })
                wo, checklist, _ = build_clarification_checklist({"uncertainties": pending}, workspace, order_id=oid)
            else:
                report = audit_draft_v2(raw, turns, workspace, rule_comparison=True)
                wo, checklist, _ = build_clarification_checklist(
                    report.draft, workspace, order_id=oid, audit_report=report, raw_text="\n".join(turns),
                )
        elif schema == "work-order/2" or (schema is None and ("targets" in raw or "candidate_harnesses" in raw)):
            wo, checklist, _ = build_clarification_checklist(raw, workspace, order_id=oid)
        else:
            raise ValueError(f"无法识别的案例/工单文件格式: {p}")
        return (wo, None) if wo is not None and checklist.is_complete else (None, checklist)

    if order_text and order_text.strip():
        from ..order_flow.audit import audit_draft_v2
        from ..order_flow.clarify import build_clarification_checklist
        from ..order_flow.extractor_rule import extract_rules_v2
        clean = order_text.strip()
        oid = order_id_override or "cli-order"
        raw_draft = extract_rules_v2([clean], workspace)
        audit_rep = audit_draft_v2(raw_draft, [clean], workspace, rule_comparison=False)
        wo, checklist, _ = build_clarification_checklist(
            audit_rep.draft,
            workspace,
            order_id=oid,
            audit_report=audit_rep,
            raw_text=clean,
        )
        if wo is None or not checklist.is_complete:
            return None, checklist
        return wo, None

    if default_order is not None:
        return default_order, None

    raise ValueError("请通过 --case、--order、--order-file 或 --scenario 指定待审查工单")


def _compute_order_matrix_cells(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
) -> tuple[MatrixCellV2, ...]:
    """Compute Before -> After compatibility & cross-plugging matrix for a reviewed order."""
    primary = solve_result.primary_solution
    h_conn, t_conn, h_end, t_end = _default_connector_refs(workspace, order)

    # Check if harness is multi-target Y-branch (skip pairwise 1-to-1 matrix mismatch)
    inv_map = workspace.inventory_map()
    active_hid = primary.harness_id if primary is not None else (
        order.candidate_harnesses[0] if order.candidate_harnesses else None
    )
    active_base = inv_map.get(active_hid) if active_hid else None
    multi_slot = len({
        (t.host_connector_ref or order.host_connector_ref, t.connector_ref, t.end_id) for t in order.targets
    }) > 1
    if active_base is not None and (len(active_base.ends) > 2 or multi_slot):
        return solve_result.matrix

    req_pairs = [((t.host_board_id or order.host_board_id), t.board_id) for t in order.targets if t.requirement == "required"]
    if primary is None or active_base is None:
        from ..solver.matrix import compute_compat_matrix
        return compute_compat_matrix(
            workspace,
            host_boards=[order.host_board_id],
            harnesses=list(order.candidate_harnesses) if order.candidate_harnesses else None,
            required_pairs=req_pairs,
            host_connector_ref=h_conn,
            target_connector_ref=t_conn,
            host_end_id=h_end,
            target_end_id=t_end,
        )

    from ..solver.electrical import evaluate_board_pair_hazard
    # Evaluate primary solution candidate across ALL daughter boards (to surface regression & cross-plug S0!)
    daughter_ids = [
        b.board_id
        for b in workspace.boards
        if b.board_id != order.host_board_id and b.role != "host" and t_conn in b.connector_map()
    ]
    req_set = set(req_pairs)
    cells: list[MatrixCellV2] = []
    for target_id in daughter_ids:
        bh = evaluate_board_pair_hazard(
            workspace,
            order.host_board_id,
            target_id,
            active_base,
            host_connector_ref=h_conn,
            target_connector_ref=t_conn,
            host_end_id=h_end,
            target_end_id=t_end,
            state="before",
        )
        ah = evaluate_board_pair_hazard(
            workspace,
            order.host_board_id,
            target_id,
            primary.candidate.topology,
            host_connector_ref=h_conn,
            target_connector_ref=t_conn,
            host_end_id=h_end,
            target_end_id=t_end,
            state="after",
        )
        cells.append(
            MatrixCellV2(
                host_board_id=order.host_board_id,
                target_board_id=target_id,
                harness_id=primary.harness_id,
                required=(order.host_board_id, target_id) in req_set,
                before_compatible=bh.compatible,
                after_compatible=ah.compatible,
                verdict=primary.verdict,
                moved_terminals=primary.moved_terminals,
                total_cost=primary.total_cost,
                before_hazard=bh,
                after_hazard=ah,
                regression_risk=bool(bh.compatible and not ah.compatible),
                host_connector_ref=h_conn,
                target_connector_ref=t_conn,
                target_end_id=t_end,
            )
        )
    # Append other inventory harnesses (before-only baseline) for cross-harness comparison
    other_hids = [h.harness_id for h in workspace.inventory if h.harness_id != primary.harness_id]
    if other_hids:
        from ..solver.matrix import compute_compat_matrix
        other_cells = compute_compat_matrix(
            workspace,
            host_boards=[order.host_board_id],
            target_boards=daughter_ids,
            harnesses=other_hids,
            required_pairs=req_pairs,
            host_connector_ref=h_conn,
            target_connector_ref=t_conn,
            host_end_id=h_end,
            target_end_id=t_end,
        )
        cells.extend(other_cells)
    return tuple(cells)


def generate_review_bundle(
    out_dir: Path,
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2,
    *,
    with_fleet: bool = False,
    avoid_s0_mismating: bool = False,
) -> dict[str, Any]:
    """Compute matrix and optional fleet cover, then atomically export a review bundle."""
    from ..reporting.bundle import export_review_bundle
    from .cmd_matrix import scoped_fleet_cover

    matrix_cells = _compute_order_matrix_cells(workspace, order, solve_result)
    fleet_cover: FleetCoverResultV2 | None = None
    active_hid = solve_result.primary_solution.harness_id if solve_result.primary_solution else (
        order.candidate_harnesses[0] if order.candidate_harnesses else None
    )
    active_h = workspace.inventory_map().get(active_hid) if active_hid else None
    is_y_branch = active_h is not None and len(active_h.ends) > 2
    if with_fleet or (not is_y_branch and (len(order.targets) >= 3 or len(workspace.inventory) >= 3)):
        if order.targets:
            fleet_cover, _, _ = scoped_fleet_cover(
                workspace,
                order,
                raw_pairs=None,
                harnesses=order.candidate_harnesses or None,
                avoid_s0_mismating=avoid_s0_mismating,
            )
    return export_review_bundle(
        out_dir,
        workspace,
        order,
        solve_result,
        recheck_proof,
        matrix_cells=matrix_cells,
        fleet_cover=fleet_cover,
    )
