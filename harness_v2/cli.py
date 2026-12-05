"""Unified command-line interface for the V2 engineering harness compatibility platform.

Entry point: `python -B -m harness_v2 <subcommand> ...`

Exit codes:
  0 — PASS / REPIN / verified success
  1 — benchmark certification failure
  2 — CLI argument, I/O, validation, or independent recheck failure
  3 — UNSAT (mathematically certified infeasible)
  4 — NEEDS_CONFIRMATION (missing/ambiguous constraints or unapproved confirmation gate)
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from cases.v2.scenarios import list_scenarios, load_scenario

from .catalog import ConnectorCatalog, resolve_visual_position
from .contracts import (
    FleetCoverResultV2,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .evidence import (
    import_continuity_receipt,
    load_workspace_manifest,
    workspace_continuity_status,
)
from .io_utils import (
    ConfirmationRequiredV2,
    LockError,
    atomic_write_bytes,
    atomic_write_json,
    strict_json_loads,
    strict_json_object,
)
from .order_flow import (
    DialogSessionV2,
    DialogV2Error,
    PatchOp,
    WhatIfScenario,
    audit_draft_v2,
    build_clarification_checklist,
    build_work_order_v2,
    draft_to_state,
    extract_rules_v2,
    render_confirmation_table,
    render_engineering_summary,
)
from .reporting import (
    export_review_bundle,
    render_compat_matrix_csv,
    render_compat_matrix_md,
    render_stock_recommendation_md,
)
from .solver import (
    RecheckErrorV2,
    compute_compat_matrix,
    evaluate_board_pair_hazard,
    recheck_v2,
    solve_fleet_cover,
    solve_v2,
    write_candidate_v2,
)
from .v1_bridge import load_v1_case_order, load_v1_workspace, project_v1_draft_order

EXIT_OK = 0
EXIT_BENCHMARK_FAIL = 1
EXIT_ERROR = 2
EXIT_UNSAT = 3
EXIT_NEEDS_CONFIRMATION = 4

VERDICT_EXIT_CODES: dict[str, int] = {
    "PASS": EXIT_OK,
    "REPIN": EXIT_OK,
    "UNSAT": EXIT_UNSAT,
    "NEEDS_CONFIRMATION": EXIT_NEEDS_CONFIRMATION,
}

M1_BENCHMARK_CASES: tuple[tuple[str, str], ...] = (
    ("cases/case01_reuse.json", "PASS"),
    ("cases/case02_repin.json", "REPIN"),
    ("cases/case03_unsat.json", "UNSAT"),
)


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))


def _emit_error(message: str, *, as_json: bool = False, code: str = "CLI_ERROR") -> int:
    if as_json:
        _emit_json({"ok": False, "error_code": code, "error": message})
    else:
        print(f"[ERROR:{code}] {message}", file=sys.stderr)
    return EXIT_ERROR


def solve_and_recheck(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    candidate_dir: Path | None = None,
    *,
    backend: str = "stdlib_exact",
) -> tuple[SolveResultV2, RecheckProofV2]:
    """Run deterministic solve_v2, atomically persist candidate.json, and certify with recheck_v2."""
    solve_result = solve_v2(workspace, order, backend=backend)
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
    """Load WorkspaceEvidenceV2 from --scenario, --workspace, or --v1-snapshot (default M1)."""
    scenario = getattr(args, "scenario", None)
    ws_manifest = getattr(args, "workspace", None)
    v1_snap = getattr(args, "v1_snapshot", None)
    trusted_id = getattr(args, "trusted_id", None)
    chosen = sum(1 for item in (scenario, ws_manifest, v1_snap) if item)
    if chosen > 1:
        raise ValueError("--scenario、--workspace 与 --v1-snapshot 三选一，不可同时指定")

    if scenario:
        return load_scenario(scenario)
    if ws_manifest:
        cache_dir = Path(args.cache_dir) if getattr(args, "cache_dir", None) else None
        trust_root = Path(args.trust_root) if getattr(args, "trust_root", None) else None
        loaded = load_workspace_manifest(
            Path(ws_manifest),
            cache_dir=cache_dir,
            trust_root=trust_root,
        )
        return loaded.workspace, None
    snap_path = Path(v1_snap) if v1_snap else None
    ws = load_v1_workspace(trusted_id=trusted_id, snapshot_path=snap_path)
    return ws, None


def _default_connector_refs(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2 | None = None,
) -> tuple[str, str, str, str]:
    """Infer default (host_conn_ref, target_conn_ref, host_end_id, target_end_id)."""
    if order is not None:
        t_conn = order.targets[0].connector_ref if order.targets else order.host_connector_ref
        t_end = order.targets[0].end_id if order.targets else "B"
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

    if order_file:
        order_text = Path(order_file).read_text(encoding="utf-8")

    if case_path:
        p = Path(case_path)
        raw = strict_json_object(p.read_bytes(), str(p))
        schema = raw.get("schema")
        # 1. Legacy V1 case JSON (e.g. cases/case01_reuse.json) or V1 structured draft
        if ("required_boards" in raw and ("harness" in raw or "harness_id" in raw)) or (
            "work_order" in raw and "constraints" in raw
        ):
            from harness.evidence import verify_evidence
            from harness.snapshot import Issue

            v1_snap = Path(args.v1_snapshot) if getattr(args, "v1_snapshot", None) else None
            verified = verify_evidence(
                trusted_id=getattr(args, "trusted_id", None),
                snapshot_path=v1_snap,
            )
            if isinstance(verified, Issue):
                raise ConfirmationRequiredV2(verified.code, verified.source, verified.detail)
            is_legacy = "harness" in raw or "locked_cavities" in raw or "work_order" in raw
            wo = project_v1_draft_order(
                raw,
                verified,
                order_id=order_id_override or str(raw.get("id") or p.stem),
                source=str(p),
                legacy=is_legacy,
            )
            return wo, None
        # 2. V2 structured draft / constraints state JSON
        if schema == "order-draft/2" or "targets" in raw or "candidate_harnesses" in raw:
            state = raw
            if schema == "order-draft/2":
                state, _ = draft_to_state(raw)
            oid = order_id_override or str(raw.get("order_id") or p.stem)
            wo, checklist, _ = build_clarification_checklist(state, workspace, order_id=oid)
            if wo is None or not checklist.is_complete:
                return None, checklist
            return wo, None
        raise ValueError(f"无法识别的案例/工单文件格式: {p}")

    if order_text and order_text.strip():
        clean = order_text.strip()
        oid = order_id_override or "cli-order"
        raw_draft = extract_rules_v2([clean], workspace)
        audit_rep = audit_draft_v2(raw_draft, [clean], workspace, rule_comparison=False)
        state, _ = draft_to_state(audit_rep.draft)
        wo, checklist, _ = build_clarification_checklist(
            state,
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
    if active_base is not None and len(active_base.ends) > 2:
        return solve_result.matrix

    req_pairs = [((t.host_board_id or order.host_board_id), t.board_id) for t in order.targets if t.requirement == "required"]
    if primary is None or active_base is None:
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

    # Evaluate primary solution candidate across ALL daughter boards (to surface regression & cross-plug S0!)
    board_map = workspace.board_map()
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
            )
        )
    # Append other inventory harnesses (before-only baseline) for cross-harness comparison
    other_hids = [h.harness_id for h in workspace.inventory if h.harness_id != primary.harness_id]
    if other_hids:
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


# ---------------------------------------------------------------------------
# Subcommand Handlers: review, matrix, fleet, report
# ---------------------------------------------------------------------------


def _cmd_review(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    order, checklist = _load_order_for_review(args, workspace, default_order)
    if order is None:
        if args.json:
            _emit_json(
                {
                    "verdict": "NEEDS_CONFIRMATION",
                    "snapshot_id": workspace.snapshot_id,
                    "evidence_tier": workspace.evidence_tier,
                    "checklist": checklist.to_dict() if checklist is not None else None,
                }
            )
        else:
            print(checklist.render_markdown() if checklist is not None else "工单信息不完整，需要人工补充确认。")
        return EXIT_NEEDS_CONFIRMATION

    cand_dir = Path(args.candidate_out).parent if getattr(args, "candidate_out", None) else None
    solve_result, recheck_proof = solve_and_recheck(
        workspace,
        order,
        cand_dir,
        backend=getattr(args, "backend", "stdlib_exact"),
    )
    if getattr(args, "candidate_out", None) and solve_result.primary_solution is not None:
        # Also ensure exact requested filename if different from candidate.json
        req_path = Path(args.candidate_out)
        if req_path.name != "candidate.json":
            write_candidate_v2(req_path, solve_result.primary_solution.candidate)

    if not recheck_proof.passed:
        return _emit_error(
            f"独立复核失败: {recheck_proof.detail}",
            as_json=args.json,
            code="RECHECK_FAILED",
        )

    bundle_summary: dict[str, Any] | None = None
    if getattr(args, "report_dir", None):
        matrix_cells = _compute_order_matrix_cells(workspace, order, solve_result)
        bundle_summary = export_review_bundle(
            args.report_dir,
            workspace,
            order,
            solve_result,
            recheck_proof,
            matrix_cells=matrix_cells,
        )

    summary_md = render_engineering_summary(workspace, order, solve_result, recheck_proof)
    if args.json:
        _emit_json(
            {
                "verdict": solve_result.verdict,
                "snapshot_id": workspace.snapshot_id,
                "evidence_tier": workspace.evidence_tier,
                "continuity_status": workspace_continuity_status(workspace),
                "order": order.to_dict(),
                "solve_result": solve_result.to_dict(),
                "recheck_proof": recheck_proof.to_dict(),
                "summary_markdown": summary_md,
                "report_bundle": bundle_summary,
            }
        )
    else:
        print(summary_md)
        if bundle_summary is not None:
            print(f"\n[审阅包已导出] {bundle_summary['out_dir']} (bundle_id={bundle_summary['bundle_id'][:16]})")

    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)


def _split_csv_arg(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def _cmd_matrix(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    h_conn_def, t_conn_def, h_end_def, t_end_def = _default_connector_refs(workspace, default_order)
    h_conn = args.host_conn or h_conn_def
    t_conn = args.target_conn or t_conn_def
    h_end = args.host_end or h_end_def
    t_end = args.target_end or t_end_def

    req_pairs: list[tuple[str, str]] | None = None
    if default_order is not None:
        req_pairs = [(t.host_board_id or default_order.host_board_id, t.board_id) for t in default_order.targets if t.requirement == "required"]

    cells = compute_compat_matrix(
        workspace,
        host_boards=_split_csv_arg(args.hosts),
        target_boards=_split_csv_arg(args.targets),
        harnesses=_split_csv_arg(args.harnesses),
        required_pairs=req_pairs,
        host_connector_ref=h_conn,
        target_connector_ref=t_conn,
        host_end_id=h_end,
        target_end_id=t_end,
        repin_order_template=default_order if args.repin else None,
    )

    placeholder_order = default_order or WorkOrderV2(
        order_id="matrix-audit",
        host_board_id=cells[0].host_board_id if cells else workspace.boards[0].board_id,
        host_connector_ref=h_conn,
        host_end_id=h_end,
        targets=(),
        title="全量板卡兼容与跨版本误插危害矩阵",
    )
    placeholder_res = SolveResultV2(
        verdict="PASS" if any(c.after_compatible for c in cells) else "UNSAT",
        snapshot_id=workspace.snapshot_id,
        order_id=placeholder_order.order_id,
        matrix=cells,
    )
    md_text = render_compat_matrix_md(workspace, placeholder_order, placeholder_res, None, cells)
    csv_text = render_compat_matrix_csv(workspace, placeholder_order, placeholder_res, None, cells)

    written: dict[str, str] = {}
    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        written["compat_matrix.md"] = atomic_write_bytes(out_dir / "compat_matrix.md", md_text.encode("utf-8"))
        written["compat_matrix.csv"] = atomic_write_bytes(out_dir / "compat_matrix.csv", csv_text.encode("utf-8"))

    if args.json:
        _emit_json(
            {
                "snapshot_id": workspace.snapshot_id,
                "evidence_tier": workspace.evidence_tier,
                "cell_count": len(cells),
                "s0_count": sum(1 for c in cells if (c.before_hazard and c.before_hazard.max_severity == "S0") or (c.after_hazard and c.after_hazard.max_severity == "S0")),
                "s1_count": sum(1 for c in cells if (c.before_hazard and c.before_hazard.max_severity == "S1") or (c.after_hazard and c.after_hazard.max_severity == "S1")),
                "cells": [c.to_dict() for c in cells],
                "written": written,
            }
        )
    else:
        print(md_text)
        if written:
            print(f"[已落盘] {args.out_dir}: {', '.join(sorted(written))}")
    return EXIT_OK


def _parse_pairs(raw: str | None, workspace: WorkspaceEvidenceV2, default_order: WorkOrderV2 | None) -> list[tuple[str, str]]:
    if raw:
        pairs: list[tuple[str, str]] = []
        for tok in raw.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if ":" not in tok:
                raise ValueError(f"--pairs 格式应为 host:target，收到 {tok!r}")
            h, t = tok.split(":", 1)
            pairs.append((h.strip(), t.strip()))
        return pairs
    if default_order is not None and default_order.targets:
        return [(t.host_board_id or default_order.host_board_id, t.board_id) for t in default_order.targets]
    hosts = [b.board_id for b in workspace.boards if b.role == "host"] or [workspace.boards[0].board_id]
    daughters = [b.board_id for b in workspace.boards if b.board_id not in hosts]
    return [(h, d) for h in hosts for d in daughters]


def _cmd_fleet(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    h_conn_def, t_conn_def, h_end_def, t_end_def = _default_connector_refs(workspace, default_order)
    h_conn = args.host_conn or h_conn_def
    t_conn = args.target_conn or t_conn_def
    pairs = _parse_pairs(args.pairs, workspace, default_order)
    cover = solve_fleet_cover(
        workspace,
        pairs,
        candidate_harnesses=_split_csv_arg(args.harnesses),
        avoid_s0_mismating=bool(args.avoid_s0_mismating),
        host_connector_ref=h_conn,
        target_connector_ref=t_conn,
        host_end_id=h_end_def,
        target_end_id=t_end_def,
    )

    placeholder_order = default_order or WorkOrderV2(
        order_id="fleet-cover",
        host_board_id=pairs[0][0] if pairs else workspace.boards[0].board_id,
        host_connector_ref=h_conn,
        targets=(),
        title="多版本最小 SKU 线束族 Set Cover",
    )
    placeholder_res = SolveResultV2(
        verdict="PASS" if cover.feasible else "UNSAT",
        snapshot_id=workspace.snapshot_id,
        order_id=placeholder_order.order_id,
        reason=cover.reason,
    )
    md_text = render_stock_recommendation_md(
        workspace,
        placeholder_order,
        placeholder_res,
        None,
        fleet_cover=cover,
    )

    if args.out:
        out_path = Path(args.out)
        if args.json or out_path.suffix.lower() == ".json":
            atomic_write_json(out_path, cover.to_dict())
        else:
            atomic_write_bytes(out_path, md_text.encode("utf-8"))

    if args.json:
        _emit_json(
            {
                "snapshot_id": workspace.snapshot_id,
                "evidence_tier": workspace.evidence_tier,
                "avoid_s0_mismating": bool(args.avoid_s0_mismating),
                "fleet_cover": cover.to_dict(),
            }
        )
    else:
        print(md_text)
    return EXIT_OK if cover.feasible else EXIT_UNSAT


def _cmd_report(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    order, checklist = _load_order_for_review(args, workspace, default_order)
    if order is None:
        if args.json:
            _emit_json({"verdict": "NEEDS_CONFIRMATION", "checklist": checklist.to_dict() if checklist else None})
        else:
            print(checklist.render_markdown() if checklist else "工单不完整，无法导出审阅包。")
        return EXIT_NEEDS_CONFIRMATION

    out_dir = Path(args.out_dir)
    solve_result, recheck_proof = solve_and_recheck(
        workspace,
        order,
        out_dir,
        backend=getattr(args, "backend", "stdlib_exact"),
    )
    if not recheck_proof.passed:
        return _emit_error(f"独立复核失败: {recheck_proof.detail}", as_json=args.json, code="RECHECK_FAILED")

    matrix_cells = _compute_order_matrix_cells(workspace, order, solve_result)
    fleet_cover: FleetCoverResultV2 | None = None
    h_conn, t_conn, h_end, t_end = _default_connector_refs(workspace, order)
    active_hid = solve_result.primary_solution.harness_id if solve_result.primary_solution else (
        order.candidate_harnesses[0] if order.candidate_harnesses else None
    )
    active_h = workspace.inventory_map().get(active_hid) if active_hid else None
    is_y_branch = active_h is not None and len(active_h.ends) > 2
    if not is_y_branch and (args.with_fleet or len(order.targets) >= 3 or len(workspace.inventory) >= 3):
        pairs = [(t.host_board_id or order.host_board_id, t.board_id) for t in order.targets]
        if pairs:
            fleet_cover = solve_fleet_cover(
                workspace,
                pairs,
                avoid_s0_mismating=bool(args.avoid_s0_mismating),
                host_connector_ref=h_conn,
                target_connector_ref=t_conn,
                host_end_id=h_end,
                target_end_id=t_end,
            )

    summary = export_review_bundle(
        out_dir,
        workspace,
        order,
        solve_result,
        recheck_proof,
        matrix_cells=matrix_cells,
        fleet_cover=fleet_cover,
    )
    if args.json:
        _emit_json(summary)
    else:
        print(f"审阅包已原子导出至: {summary['out_dir']}")
        print(f"  判定: {summary['verdict']} | 独立复核: {'PASSED' if recheck_proof.passed else 'FAILED'} | 证据等级: {summary['evidence_tier']} | 通断: {summary['continuity_status']}")
        print(f"  bundle_id: {summary['bundle_id']}")
        for fname, meta in sorted(summary["files"].items()):
            print(f"  - {fname} ({meta['size']} B, sha256={meta['sha256'][:12]}...)")
    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)


# ---------------------------------------------------------------------------
# Subcommand Handlers: dialog, catalog, workspace, benchmark
# ---------------------------------------------------------------------------


def _parse_patch_args(raw_patches: Sequence[str] | None) -> tuple[PatchOp, ...]:
    if not raw_patches:
        return ()
    ops: list[PatchOp] = []
    for raw in raw_patches:
        text = raw.strip()
        if not text:
            continue
        p = Path(text)
        if not text.startswith(("{", "[")) and p.is_file():
            data = strict_json_loads(p.read_bytes(), str(p))
        else:
            data = strict_json_loads(text, "--patch")
        items = data if isinstance(data, list) else [data]
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"--patch[{idx}] 必须为 JSON 对象")
            ops.append(
                PatchOp(
                    op=str(item["op"]),
                    field=str(item["field"]),
                    value=item.get("value"),
                    target_quote=item.get("target_quote"),
                    note=str(item.get("note") or ""),
                )
            )
    return tuple(ops)


def _cmd_dialog(args: argparse.Namespace) -> int:
    workspace, _ = _load_workspace_source(args)
    session = DialogSessionV2(Path(args.orders_root))
    action = args.dialog_cmd

    if action == "start":
        text = args.text
        if args.text_file:
            text = Path(args.text_file).read_text(encoding="utf-8")
        patches = _parse_patch_args(args.patch)
        extractor = args.extractor or ("structured" if (patches and not text) else "rule")
        rev_dir, rec = session.start(
            args.order_id,
            workspace,
            text=text,
            patches=patches,
            extractor=extractor,
        )
        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec})
        else:
            print(f"[dialog start] order={rec['order_id']} rev={rec['revision_id']} dir={rev_dir}")
            print(render_confirmation_table(rec, workspace))
            if rec.get("confirmation_digest"):
                print(f"confirmation_digest: {rec['confirmation_digest']}")
            else:
                for q in rec["checklist"]["questions"]:
                    print(f"  [{q['question_id']}/{q['code']}] {q['prompt']}")
        return int(rec.get("exit_code", EXIT_NEEDS_CONFIRMATION))

    if action == "resume":
        reply = args.reply
        if args.reply_file:
            reply = Path(args.reply_file).read_text(encoding="utf-8")
        patches = _parse_patch_args(args.patch)
        rev_dir, rec = session.resume(
            args.order_id,
            args.from_rev,
            workspace,
            text=reply,
            patches=patches,
            extractor=args.extractor,
            branch_name=args.branch,
        )
        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec})
        else:
            print(f"[dialog resume] order={rec['order_id']} rev={rec['revision_id']} parent={rec['parent_revision']} dir={rev_dir}")
            print(render_confirmation_table(rec, workspace))
            if rec.get("confirmation_digest"):
                print(f"confirmation_digest: {rec['confirmation_digest']}")
            else:
                for q in rec["checklist"]["questions"]:
                    print(f"  [{q['question_id']}/{q['code']}] {q['prompt']}")
        return int(rec.get("exit_code", EXIT_NEEDS_CONFIRMATION))

    if action == "whatif":
        scenarios: list[WhatIfScenario] = []
        for spec in args.scenario_patch or ():
            if "=" not in spec:
                raise ValueError(f"--scenario-patch 格式须为 name=json，收到 {spec!r}")
            name, json_part = spec.split("=", 1)
            patches = _parse_patch_args([json_part])
            scenarios.append(WhatIfScenario(name=name.strip(), patches=patches, description=f"CLI whatif {name.strip()}"))
        if not scenarios:
            raise ValueError("dialog whatif 至少需要一个 --scenario-patch name=json")
        comp = session.whatif(
            args.order_id,
            args.from_rev,
            workspace,
            scenarios,
            solve_fn=solve_and_recheck,
            persist_branches=bool(args.persist_branches),
        )
        if args.json:
            _emit_json(comp.to_dict())
        else:
            bo = comp.base_outcome
            print(
                f"[dialog whatif] order={comp.order_id} base={comp.base_revision} "
                f"-> verdict={bo['verdict']} harness={bo['harness_id']} moves={bo['moved_terminals']} cost={bo['total_cost']}"
            )
            for row in comp.scenarios:
                out = row["outcome"]
                print(
                    f"  - {row['name']}: verdict={out['verdict']} harness={out['harness_id']} "
                    f"moves={out['moved_terminals']} (delta={row['delta_moves']}) "
                    f"cost={out['total_cost']} (delta={row['delta_cost']}) recheck={out['recheck_passed']}"
                )
        return EXIT_OK

    if action == "confirm":
        approve_fn = None
        if args.approve_digest is None:
            if args.yes:
                approve_fn = lambda _table, _digest: True
            else:
                def _interactive_approve(table: str, digest: str) -> bool:
                    print(table)
                    print(f"confirmation_digest: {digest}")
                    ans = input("确认执行确定性求解与独立复核? [y/N]: ").strip().lower()
                    return ans in ("y", "yes")
                approve_fn = _interactive_approve

        rev_dir, rec = session.confirm(
            args.order_id,
            args.from_rev,
            workspace,
            approve_fn=approve_fn,
            approve_digest=args.approve_digest,
            solve_fn=solve_and_recheck,
        )
        bundle_summary = None
        if args.report_dir and rec.get("work_order") is not None:
            order_obj, _ = build_work_order_v2(rec["constraints_state"], workspace, order_id=args.order_id)
            if order_obj is not None:
                s_res, r_proof = solve_and_recheck(workspace, order_obj, Path(args.report_dir))
                m_cells = _compute_order_matrix_cells(workspace, order_obj, s_res)
                bundle_summary = export_review_bundle(args.report_dir, workspace, order_obj, s_res, r_proof, m_cells)

        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec, "report_bundle": bundle_summary})
        else:
            print(f"[dialog confirm] order={rec['order_id']} rev={rec['revision_id']} verdict={rec['verdict']} dir={rev_dir}")
            rp = rec.get("recheck_proof")
            if rp:
                print(f"  recheck: {'PASSED' if rp['passed'] else 'FAILED'} ({rp.get('detail', '')})")
            if bundle_summary:
                print(f"  审阅包: {bundle_summary['out_dir']}")
        return int(rec.get("exit_code", EXIT_OK))

    if action == "replay":
        rec = session.replay(Path(args.revision_dir), workspace, solve_fn=solve_and_recheck)
        if args.json:
            _emit_json({"verified": True, "record": rec})
        else:
            print(
                f"[dialog replay] VERIFIED order={rec['order_id']} rev={rec['revision_id']} "
                f"verdict={rec['verdict']} semantics={rec['semantics_version']}"
            )
        return EXIT_OK

    raise ValueError(f"未知 dialog 子命令: {action!r}")


def _cmd_catalog(args: argparse.Namespace) -> int:
    catalog = ConnectorCatalog.builtin()
    if getattr(args, "catalog", None):
        catalog = catalog.merge_json_file(Path(args.catalog))
    action = args.catalog_cmd

    if action == "list":
        parts = catalog.list_parts(series=args.series)
        if args.json:
            _emit_json(
                {
                    "count": len(parts),
                    "digest": catalog.digest(),
                    "parts": [
                        {
                            "part_number": s.part_number,
                            "manufacturer": s.manufacturer,
                            "series": s.series,
                            "gender": s.gender,
                            "rows": s.rows,
                            "circuits": s.circuits,
                            "pitch_um": s.pitch_um,
                            "keying_code": s.keying.keying_code,
                            "lcsc_part": s.lcsc_part,
                        }
                        for s in parts
                    ],
                }
            )
        else:
            print(f"ConnectorCatalog ({len(parts)} parts, digest={catalog.digest()[:12]}):")
            for s in parts:
                print(
                    f"  - {s.part_number:<18} {s.manufacturer:<10} {s.series:<14} "
                    f"{s.gender:<8} {s.rows}x{s.circuits // max(1, s.rows):<3} pitch={s.pitch_um}um key={s.keying.keying_code}"
                )
        return EXIT_OK

    if action == "show":
        spec = catalog.lookup(args.part)
        if spec is None:
            return _emit_error(f"知识库未找到料号/封装: {args.part!r}", as_json=args.json, code="PART_NOT_FOUND")
        if args.json:
            _emit_json(spec.to_dict())
        else:
            print(f"料号: {spec.part_number} ({spec.manufacturer} / {spec.series} / {spec.gender})")
            print(f"排×芯: {spec.rows}x{spec.circuits // max(1, spec.rows)} ({spec.circuits}p) | 间距: {spec.pitch_um} um | LCSC: {spec.lcsc_part or '-'}")
            print(f"防呆: keying={spec.keying.keying_code} feature={spec.keying.key_feature} anti_reverse={spec.keying.anti_reverse} symmetric={spec.keying.symmetric_ambiguous}")
            print(f"对配料号: {', '.join(spec.mating_parts) or '-'} | 压接端子: {', '.join(spec.terminal_parts) or '-'}")
            print(f"引用出处: {'; '.join(spec.citations) or '-'}")
        return EXIT_OK

    if action == "check-mating":
        res = catalog.check_mating(args.header, args.housing)
        if args.json:
            _emit_json(res.to_dict())
        else:
            status = "COMPATIBLE" if res.compatible else "INCOMPATIBLE"
            print(f"[{status}] {res.reason}")
            for w in res.warnings:
                print(f"  WARNING: {w}")
        return EXIT_OK if res.compatible else EXIT_UNSAT

    if action == "view":
        spec = catalog.lookup(args.part)
        if spec is None:
            return _emit_error(f"知识库未找到料号/封装: {args.part!r}", as_json=args.json, code="PART_NOT_FOUND")
        res = resolve_visual_position(
            spec,
            face=args.face,
            key_orientation=args.key,
            position=args.pos,
            reference_edge=args.edge,
            row=args.row,
        )
        if args.json:
            _emit_json(res.to_dict())
        else:
            if res.resolved:
                print(f"[RESOLVED] {res.reason} | cavity_order={list(res.cavity_order)} | mirrored={res.mirrored}")
            else:
                print(f"[UNRESOLVED] {res.reason} (ambiguous_orientation={res.ambiguous_orientation})")
        return EXIT_OK if res.resolved else EXIT_NEEDS_CONFIRMATION

    raise ValueError(f"未知 catalog 子命令: {action!r}")


def _cmd_workspace(args: argparse.Namespace) -> int:
    action = args.workspace_cmd

    if action == "scenarios":
        rows = []
        for name in list_scenarios():
            ws, wo = load_scenario(name)
            max_c = max((c.circuits for c in ws.connectors), default=0)
            rows.append(
                {
                    "name": name,
                    "order_id": wo.order_id,
                    "title": wo.title,
                    "evidence_tier": ws.evidence_tier,
                    "trust_verified": ws.trust_verified,
                    "boards": len(ws.boards),
                    "harnesses": len(ws.inventory),
                    "max_circuits": max_c,
                }
            )
        if args.json:
            _emit_json({"scenarios": rows})
        else:
            print("内置复杂工程基准场景（全部严格标注 synthetic_benchmark，非真实 EDA 导出）：")
            for r in rows:
                print(
                    f"  - {r['name']:<30} [{r['evidence_tier']}] boards={r['boards']} "
                    f"harnesses={r['harnesses']} max_pins={r['max_circuits']} | {r['title']}"
                )
        return EXIT_OK

    if action == "verify":
        cache_dir = Path(args.cache_dir) if args.cache_dir else None
        trust_root = Path(args.trust_root) if args.trust_root else None
        loaded = load_workspace_manifest(Path(args.manifest), cache_dir=cache_dir, trust_root=trust_root)
        ws = loaded.workspace
        payload = {
            "verified": True,
            "snapshot_id": ws.snapshot_id,
            "evidence_tier": ws.evidence_tier,
            "trust_verified": ws.trust_verified,
            "continuity_status": workspace_continuity_status(ws),
            "board_count": len(ws.boards),
            "boards": [b.board_id for b in ws.boards],
            "harnesses": [h.harness_id for h in ws.inventory],
            "cache_hits": list(loaded.cache_hits),
            "cache_misses": list(loaded.cache_misses),
        }
        if args.json:
            _emit_json(payload)
        else:
            print(f"[WORKSPACE VERIFIED] snapshot={ws.snapshot_id[:16]}... tier={ws.evidence_tier} continuity={payload['continuity_status']}")
            print(f"  boards={payload['boards']} harnesses={payload['harnesses']}")
            print(f"  cache_hits={payload['cache_hits']} cache_misses={payload['cache_misses']}")
        return EXIT_OK

    if action == "import-continuity":
        workspace, _ = _load_workspace_source(args)
        receipt_path = Path(args.receipt)
        updated = import_continuity_receipt(workspace, receipt_path)
        latest = updated.continuity_measurements[-1]
        new_status = workspace_continuity_status(updated, latest.harness_id)
        out_payload = {
            "imported": True,
            "harness_id": latest.harness_id,
            "measurement_id": latest.measurement_id,
            "all_passed": latest.all_passed,
            "continuity_status": new_status,
            "workspace_continuity_status": workspace_continuity_status(updated),
            "open_faults": list(latest.open_faults),
            "short_faults": list(latest.short_faults),
            "workspace": updated.to_dict(),
        }
        if args.out:
            atomic_write_json(Path(args.out), out_payload)
        if args.json:
            _emit_json(out_payload)
        else:
            print(
                f"[CONTINUITY IMPORTED] harness={latest.harness_id} status={new_status} "
                f"all_passed={latest.all_passed} open_faults={len(latest.open_faults)} short_faults={len(latest.short_faults)}"
            )
            if args.out:
                print(f"  已写出更新后的工作区记录: {args.out}")
        return EXIT_OK if latest.all_passed else EXIT_UNSAT

    raise ValueError(f"未知 workspace 子命令: {action!r}")


def _cmd_benchmark(args: argparse.Namespace) -> int:
    entries: list[dict[str, Any]] = []
    all_ok = True
    out_root = Path(args.out_dir) if args.out_dir else None

    # 1. Real M1 JLCEDA cases (evidence_tier = eda_verified)
    for case_rel, expected_verdict in M1_BENCHMARK_CASES:
        ws, order, _ = load_v1_case_order(case_rel)
        t0 = time.perf_counter()
        res = solve_v2(ws, order)
        t1 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="bench-m1-") as tmp:
            cand_path = None
            written_sha = None
            if res.primary_solution is not None:
                cand_path = Path(tmp) / "candidate.json"
                written_sha = write_candidate_v2(cand_path, res.primary_solution.candidate)
            proof = recheck_v2(ws, order, cand_path, res, written_digest=written_sha, raise_on_fail=False)
        t2 = time.perf_counter()
        if out_root is not None:
            m_cells = _compute_order_matrix_cells(ws, order, res)
            export_review_bundle(out_root / Path(case_rel).stem, ws, order, res, proof, m_cells)

        sol = res.primary_solution
        s0_s1 = sum(
            1
            for h in (*res.before_hazards, *res.after_hazards)
            if h.max_severity in ("S0", "S1")
        )
        ok = proof.passed and (res.verdict == expected_verdict)
        if not ok:
            all_ok = False
        entries.append(
            {
                "name": Path(case_rel).stem,
                "kind": "real_m1_eda",
                "evidence_tier": ws.evidence_tier,
                "verdict": res.verdict,
                "expected_verdict": expected_verdict,
                "solver_level": res.solver_level,
                "harness_id": sol.harness_id if sol else "-",
                "moved_terminals": sol.moved_terminals if sol else None,
                "total_cost": sol.total_cost if sol else None,
                "solve_ms": round((t1 - t0) * 1000.0, 2),
                "recheck_ms": round((t2 - t1) * 1000.0, 2),
                "recheck_passed": proof.passed,
                "dual_verified": proof.dual_verified,
                "hall_verified": proof.hall_verified,
                "s0_s1_hazards": s0_s1,
                "ok": ok,
            }
        )

    # 2. All 5 complex V2 synthetic scenarios (evidence_tier = synthetic_benchmark)
    for scen_name in list_scenarios():
        ws, order = load_scenario(scen_name)
        t0 = time.perf_counter()
        res = solve_v2(ws, order)
        t1 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="bench-v2-") as tmp:
            cand_path = None
            written_sha = None
            if res.primary_solution is not None:
                cand_path = Path(tmp) / "candidate.json"
                written_sha = write_candidate_v2(cand_path, res.primary_solution.candidate)
            proof = recheck_v2(ws, order, cand_path, res, written_digest=written_sha, raise_on_fail=False)
        t2 = time.perf_counter()
        if out_root is not None:
            m_cells = _compute_order_matrix_cells(ws, order, res)
            export_review_bundle(out_root / scen_name, ws, order, res, proof, m_cells)

        sol = res.primary_solution
        s0_s1 = sum(
            1
            for h in (*res.before_hazards, *res.after_hazards)
            if h.max_severity in ("S0", "S1")
        )
        ok = proof.passed and res.verdict in ("PASS", "REPIN")
        if not ok:
            all_ok = False
        entries.append(
            {
                "name": scen_name,
                "kind": "v2_synthetic_benchmark",
                "evidence_tier": ws.evidence_tier,
                "verdict": res.verdict,
                "expected_verdict": "PASS|REPIN",
                "solver_level": res.solver_level,
                "harness_id": sol.harness_id if sol else "-",
                "moved_terminals": sol.moved_terminals if sol else None,
                "total_cost": sol.total_cost if sol else None,
                "solve_ms": round((t1 - t0) * 1000.0, 2),
                "recheck_ms": round((t2 - t1) * 1000.0, 2),
                "recheck_passed": proof.passed,
                "dual_verified": proof.dual_verified,
                "hall_verified": proof.hall_verified,
                "s0_s1_hazards": s0_s1,
                "ok": ok,
            }
        )

    if args.json:
        _emit_json({"all_passed": all_ok, "count": len(entries), "results": entries})
    else:
        header = (
            f"{'场景名称':<28} {'证据等级':<20} {'判定':<7} {'层级':<4} {'线束':<16} "
            f"{'动针':>4} {'求解ms':>8} {'复核ms':>8} {'证书':<10} {'S0/S1':>5} {'认证':<4}"
        )
        print(header)
        print("-" * len(header))
        for e in entries:
            cert_str = (
                "dual=OK"
                if e["dual_verified"] is True
                else ("hall=OK" if e["hall_verified"] is True else ("UF=OK" if e["recheck_passed"] else "FAIL"))
            )
            moves_str = "-" if e["moved_terminals"] is None else str(e["moved_terminals"])
            print(
                f"{e['name']:<28} {e['evidence_tier']:<20} {e['verdict']:<7} {e['solver_level']:<4} "
                f"{e['harness_id']:<16} {moves_str:>4} {e['solve_ms']:>8.2f} {e['recheck_ms']:>8.2f} "
                f"{cert_str:<10} {e['s0_s1_hazards']:>5} {'PASS' if e['ok'] else 'FAIL':<4}"
            )
        print("-" * len(header))
        print(f"总计: {sum(1 for e in entries if e['ok'])}/{len(entries)} 通过独立认证 (all_passed={all_ok})")
    return EXIT_OK if all_ok else EXIT_BENCHMARK_FAIL


# ---------------------------------------------------------------------------
# Argument Parser & Entry Point
# ---------------------------------------------------------------------------


def _add_evidence_args(parser: argparse.ArgumentParser) -> None:
    grp = parser.add_argument_group("证据源（默认加载 M1 真实证据；三选一）")
    grp.add_argument("--v1-snapshot", default=None, help="V1 M1/M2 快照目录路径（经 v1_bridge 加载）")
    grp.add_argument("--trusted-id", default=None, help="M2 快照信任锚点 SHA-256")
    grp.add_argument("--workspace", default=None, help="V2 harness-workspace/2 清单 JSON 路径")
    grp.add_argument("--cache-dir", default=None, help="增量 CAS 板卡缓存目录")
    grp.add_argument("--trust-root", default=None, help="本地信任锚点目录")
    grp.add_argument("--scenario", default=None, help="内置复杂合成基准场景名称（cases/v2/scenarios.py）")


def _add_order_args(parser: argparse.ArgumentParser) -> None:
    grp = parser.add_argument_group("工单输入")
    grp.add_argument("--case", default=None, help="案例/工单 JSON 路径（支持 V1 case*.json 或 V2 order-draft/2）")
    grp.add_argument("--order", default=None, help="自然语言工单文本")
    grp.add_argument("--order-file", default=None, help="自然语言工单文本文件路径")
    grp.add_argument("--order-id", default=None, help="覆盖工单编号")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -B -m harness_v2",
        description="多版本板卡线束兼容审查工作流 V2（纯 Python 确定性求解、独立认证与工程交付套件）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. review
    p_rev = sub.add_parser("review", help="执行确定性求解、独立认证复核与工程摘要输出")
    _add_evidence_args(p_rev)
    _add_order_args(p_rev)
    p_rev.add_argument("--backend", default="stdlib_exact", help="求解后端（默认 stdlib_exact）")
    p_rev.add_argument("--candidate-out", default=None, help="候选线序 JSON 输出路径")
    p_rev.add_argument("--report-dir", default=None, help="导出完整审阅包目录（含 HTML/SVG/SOP/矩阵）")
    p_rev.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_rev.set_defaults(handler=_cmd_review)

    # 2. matrix
    p_mat = sub.add_parser("matrix", help="生成多版本兼容与跨版本 S0/S1/S2 误插危害矩阵")
    _add_evidence_args(p_mat)
    p_mat.add_argument("--hosts", default=None, help="逗号分隔主板 ID 列表")
    p_mat.add_argument("--targets", default=None, help="逗号分隔目标板 ID 列表")
    p_mat.add_argument("--harnesses", default=None, help="逗号分隔库存线束 ID 列表")
    p_mat.add_argument("--host-conn", default=None, help="主板连接器位号（默认自动推断）")
    p_mat.add_argument("--target-conn", default=None, help="目标板连接器位号（默认自动推断）")
    p_mat.add_argument("--host-end", default=None, help="主板端别（默认自动推断）")
    p_mat.add_argument("--target-end", default=None, help="目标板端别（默认自动推断）")
    p_mat.add_argument("--repin", action="store_true", help="对每组配对额外运行改针前后对比")
    p_mat.add_argument("--out-dir", default=None, help="导出 compat_matrix.md/.csv 目录")
    p_mat.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_mat.set_defaults(handler=_cmd_matrix)

    # 3. fleet
    p_fl = sub.add_parser("fleet", help="求解最小 SKU 线束族覆盖（Set Cover）")
    _add_evidence_args(p_fl)
    p_fl.add_argument("--pairs", default=None, help="逗号分隔 host:target 配对列表（默认全量/场景目标）")
    p_fl.add_argument("--harnesses", default=None, help="逗号分隔候选库存线束 ID 列表")
    p_fl.add_argument("--avoid-s0-mismating", action="store_true", help="剔除会触发跨版本 S0 烧板误插的线束")
    p_fl.add_argument("--host-conn", default=None, help="主板连接器位号")
    p_fl.add_argument("--target-conn", default=None, help="目标板连接器位号")
    p_fl.add_argument("--out", default=None, help="结果输出文件路径（.md 或 .json）")
    p_fl.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_fl.set_defaults(handler=_cmd_fleet)

    # 4. report
    p_rep = sub.add_parser("report", help="一键原子导出完整工程审阅包（HTML/SVG/SOP/矩阵/库存/回执模板）")
    _add_evidence_args(p_rep)
    _add_order_args(p_rep)
    p_rep.add_argument(
        "--out-dir",
        "--report-dir",
        dest="out_dir",
        required=True,
        help="审阅包输出目录（支持 --out-dir / --report-dir）",
    )
    p_rep.add_argument("--backend", default="stdlib_exact", help="求解后端")
    p_rep.add_argument("--with-fleet", action="store_true", help="同时计算并附加最小 SKU 线束族 Set Cover 方案")
    p_rep.add_argument("--avoid-s0-mismating", action="store_true", help="Set Cover 启用防 S0 误插过滤")
    p_rep.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_rep.set_defaults(handler=_cmd_report)

    # 5. dialog
    p_dlg = sub.add_parser("dialog", help="多轮增量工单对话、结构化 Patch、What-if 假设分析与不可变审计回放")
    dlg_sub = p_dlg.add_subparsers(dest="dialog_cmd", required=True)

    def _add_dialog_common(sp: argparse.ArgumentParser) -> None:
        _add_evidence_args(sp)
        sp.add_argument("--orders-root", default="runs/v2_orders", help="工单修订账本根目录")
        sp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_ds = dlg_sub.add_parser("start", help="创建工单首轮修订 r001")
    _add_dialog_common(p_ds)
    p_ds.add_argument("--order-id", required=True, help="工单编号")
    p_ds.add_argument("--text", default=None, help="首轮自然语言工单文本")
    p_ds.add_argument("--text-file", default=None, help="首轮工单文本文件")
    p_ds.add_argument("--patch", action="append", default=[], help="结构化 PatchOp JSON 或文件路径（可重复）")
    p_ds.add_argument("--extractor", choices=("rule", "structured"), default=None, help="抽取方式")
    p_ds.set_defaults(handler=_cmd_dialog)

    p_dr = dlg_sub.add_parser("resume", help="在既有修订上增量补料或分叉")
    _add_dialog_common(p_dr)
    p_dr.add_argument("--order-id", required=True, help="工单编号")
    p_dr.add_argument("--from", dest="from_rev", required=True, help="起点修订号（如 r001）")
    p_dr.add_argument("--reply", default=None, help="自然语言补充/修改文本")
    p_dr.add_argument("--reply-file", default=None, help="补充文本文件")
    p_dr.add_argument("--patch", action="append", default=[], help="结构化 PatchOp JSON 或文件路径（可重复）")
    p_dr.add_argument("--branch", default=None, help="可选分支名（创建 r001-<branch>）")
    p_dr.add_argument("--extractor", choices=("rule", "structured"), default=None, help="抽取方式")
    p_dr.set_defaults(handler=_cmd_dialog)

    p_dw = dlg_sub.add_parser("whatif", help="基于真实 solve_v2 + recheck_v2 运行多假设对比")
    _add_dialog_common(p_dw)
    p_dw.add_argument("--order-id", required=True, help="工单编号")
    p_dw.add_argument("--from", dest="from_rev", required=True, help="基准修订号")
    p_dw.add_argument("--scenario-patch", action="append", required=True, help="假设场景 name=PatchJSON（可重复）")
    p_dw.add_argument("--persist-branches", action="store_true", help="将假设场景落盘为独立修订分支")
    p_dw.set_defaults(handler=_cmd_dialog)

    p_dc = dlg_sub.add_parser("confirm", help="确认完备修订并运行确定性求解与独立认证")
    _add_dialog_common(p_dc)
    p_dc.add_argument("--order-id", required=True, help="工单编号")
    p_dc.add_argument("--from", dest="from_rev", required=True, help="待确认修订号")
    p_dc.add_argument("--approve-digest", default=None, help="非交互确认摘要 SHA-256")
    p_dc.add_argument("--yes", action="store_true", help="自动确认（用于脚本测试）")
    p_dc.add_argument("--report-dir", default=None, help="确认后同时导出完整工程审阅包目录")
    p_dc.set_defaults(handler=_cmd_dialog)

    p_dp = dlg_sub.add_parser("replay", help="离线回放核验修订链、语义版本与求解结果一致性")
    _add_dialog_common(p_dp)
    p_dp.add_argument("revision_dir", help="待回放修订目录路径")
    p_dp.set_defaults(handler=_cmd_dialog)

    # 6. catalog
    p_cat = sub.add_parser("catalog", help="连接器知识库查询、对插校验与四视角几何换算")
    cat_sub = p_cat.add_subparsers(dest="catalog_cmd", required=True)

    def _add_cat_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--catalog", default=None, help="附加自定义 connector-catalog/1 JSON 文件")
        sp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_cl = cat_sub.add_parser("list", help="列出已登记连接器料号")
    _add_cat_common(p_cl)
    p_cl.add_argument("--series", default=None, help="按系列过滤（如 XH / PH / Micro-Fit 3.0）")
    p_cl.set_defaults(handler=_cmd_catalog)

    p_cs = cat_sub.add_parser("show", help="查看单个连接器详细规格")
    _add_cat_common(p_cs)
    p_cs.add_argument("part", help="料号 / LCSC 编号 / 封装别名")
    p_cs.set_defaults(handler=_cmd_catalog)

    p_cm = cat_sub.add_parser("check-mating", help="检查板端座与线端胶壳机械/键位对插兼容性")
    _add_cat_common(p_cm)
    p_cm.add_argument("header", help="板端座料号")
    p_cm.add_argument("housing", help="线端胶壳料号")
    p_cm.set_defaults(handler=_cmd_catalog)

    p_cv = cat_sub.add_parser("view", help="按 2D 刚体几何换算视觉位置到物理孔号")
    _add_cat_common(p_cv)
    p_cv.add_argument("part", help="连接器料号")
    p_cv.add_argument("--face", required=True, choices=("mounting_surface", "solder_side", "mating_face", "wire_side"))
    p_cv.add_argument("--key", required=True, help="防呆朝向（如 boss_right / latch_top）")
    p_cv.add_argument("--pos", required=True, type=int, help="1-based 视觉位置编号")
    p_cv.add_argument("--edge", default="left", choices=("left", "right", "top", "bottom"), help="起算参考边")
    p_cv.add_argument("--row", default=1, type=int, help="1-based 排号")
    p_cv.set_defaults(handler=_cmd_catalog)

    # 7. workspace
    p_ws = sub.add_parser("workspace", help="V2 工作区证据核验、台架通断回执导入与基准场景查询")
    ws_sub = p_ws.add_subparsers(dest="workspace_cmd", required=True)

    p_wv = ws_sub.add_parser("verify", help="验证 harness-workspace/2 清单与增量 CAS 缓存")
    p_wv.add_argument("manifest", help="workspace manifest JSON 路径")
    p_wv.add_argument("--cache-dir", default=None, help="增量 CAS 缓存目录")
    p_wv.add_argument("--trust-root", default=None, help="本地信任锚点目录")
    p_wv.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wv.set_defaults(handler=_cmd_workspace)

    p_wi = ws_sub.add_parser("import-continuity", help="导入台架通断实测回执（continuity-receipt/1）升级通断等级")
    p_wi.add_argument("receipt", help="台架实测回执 JSON 路径")
    _add_evidence_args(p_wi)
    p_wi.add_argument("--out", default=None, help="写出更新后工作区 JSON 路径")
    p_wi.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wi.set_defaults(handler=_cmd_workspace)

    p_wsc = ws_sub.add_parser("scenarios", help="列出全部内置复杂工程基准场景及认知诚实标签")
    p_wsc.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wsc.set_defaults(handler=_cmd_workspace)

    # 8. benchmark
    p_bm = sub.add_parser("benchmark", help="在 M1 真实案例与 5 套 V2 复杂基准上运行全链路求解与独立认证")
    p_bm.add_argument("--out-dir", default=None, help="可选：为全部基准场景导出完整审阅包根目录")
    p_bm.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_bm.set_defaults(handler=_cmd_benchmark)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI main entry point returning POSIX/Windows exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    as_json = bool(getattr(args, "json", False))
    try:
        return int(args.handler(args))
    except ConfirmationRequiredV2 as exc:
        if as_json:
            _emit_json(
                {
                    "verdict": "NEEDS_CONFIRMATION",
                    "issues": [iss.to_dict() for iss in exc.issues],
                }
            )
        else:
            for iss in exc.issues:
                print(f"[NEEDS_CONFIRMATION:{iss.code}] {iss.source}: {iss.detail}", file=sys.stderr)
        return EXIT_NEEDS_CONFIRMATION
    except (DialogV2Error, RecheckErrorV2, LockError, FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        return _emit_error(str(exc), as_json=as_json, code=type(exc).__name__)
    except Exception as exc:  # pragma: no cover - defensive top-level CLI boundary
        return _emit_error(f"未预期异常: {exc}", as_json=as_json, code="UNEXPECTED_ERROR")
