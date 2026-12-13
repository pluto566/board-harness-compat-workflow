"""CLI subcommand handlers for `matrix` and `fleet`."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from ..contracts import (
    FleetCoverResultV2,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..evidence import validate_safe_output_dir
from ..io_utils import atomic_write_bytes, atomic_write_json
from ..order_flow import ClarificationChecklist
from ..reporting import (
    render_compat_matrix_csv,
    render_compat_matrix_md,
    render_stock_recommendation_md,
)
from ..solver import compute_compat_matrix, solve_fleet_cover
from .common import (
    EXIT_NEEDS_CONFIRMATION,
    EXIT_OK,
    EXIT_UNSAT,
    _default_connector_refs,
    _emit_json,
    _load_order_for_review,
    _load_workspace_source,
    solve_and_recheck,
)


def _split_csv_arg(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def prepare_order_scope(
    args: argparse.Namespace, workspace: WorkspaceEvidenceV2, default_order: WorkOrderV2 | None,
    harnesses: list[str] | None,
) -> tuple[WorkOrderV2 | None, SolveResultV2 | None, RecheckProofV2 | None, ClarificationChecklist | None]:
    """Solve the complete order independently of pairwise comparisons or a multi-SKU cover."""
    if default_order is None and all(getattr(args, key, None) is None for key in ("case", "order", "order_file")):
        return None, None, None, None
    order, checklist = _load_order_for_review(args, workspace, default_order)
    if order is None:
        return None, None, None, checklist
    if harnesses:
        if order.candidate_harnesses and not set(harnesses) <= set(order.candidate_harnesses):
            raise ValueError("筛选线束超出工单指定库存，请先明确更改工单")
        order = replace(order, candidate_harnesses=tuple(dict.fromkeys(harnesses)))
    result, proof = solve_and_recheck(
        workspace, order, backend=getattr(args, "backend", "stdlib_exact"),
        l3_node_budget=getattr(args, "l3_node_budget", None),
    )
    if not proof.passed:
        raise ValueError(f"工单独立复核失败，已阻断汇总。{proof.detail}")
    return order, result, proof, None


def check_required_pairs(order: WorkOrderV2 | None, pairs: list[tuple[str, str]]) -> None:
    if order is None:
        return
    missing = {(t.host_board_id or order.host_board_id, t.board_id)
               for t in order.targets if t.requirement == "required"} - set(pairs)
    if missing:
        raise ValueError(f"筛选范围缺少工单必选配对: {sorted(missing)}")


def _is_multi_slot_order(order: WorkOrderV2 | None) -> bool:
    if order is None or not order.targets:
        return False
    return len({
        (t.host_connector_ref or order.host_connector_ref, t.end_id, t.connector_ref)
        for t in order.targets
    }) > 1


def default_repin_template(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2 | None, h_conn: str, h_end: str,
) -> WorkOrderV2:
    """Shared repin template so CLI and MCP `matrix --repin` without an order stay identical."""
    return order or WorkOrderV2(
        order_id="matrix-repin",
        host_board_id=workspace.boards[0].board_id,
        host_connector_ref=h_conn,
        host_end_id=h_end,
        targets=(),
        protected_signals=workspace.protected_signals,
    )


def scoped_matrix(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2 | None, result: SolveResultV2 | None, *,
    host_boards: list[str] | None, target_boards: list[str] | None,
    harnesses: tuple[str, ...] | list[str] | None, required_pairs: list[tuple[str, str]] | None,
    host_connector_ref: str, target_connector_ref: str, host_end_id: str, target_end_id: str,
    repin_order_template: WorkOrderV2 | None,
    explicit_conn_override: bool = False,
) -> tuple[MatrixCellV2, ...]:
    """Never project a joint order onto a single branch or discard required pairs."""
    def selected(host: str, target: str) -> bool:
        return ((host_boards is None or host in host_boards)
                and (target_boards is None or target in target_boards))

    if order:
        check_required_pairs(order, [p for p in required_pairs or () if selected(*p)])
    if order and result and _is_multi_slot_order(order):
        if explicit_conn_override or (
            (host_connector_ref, target_connector_ref, host_end_id, target_end_id)
            != _default_connector_refs(workspace, order)
        ):
            raise ValueError("多分支工单不能用统一的端别或连接器覆盖各目标")
        # Reuse the verified joint assembly, including its real B1/B2/connector slots.
        # Other inventory items need their own joint solve, not one solve per daughter.
        rows = []
        for hid in harnesses or workspace.inventory_map():
            checked = result
            if not result.matrix or result.matrix[0].harness_id != hid:
                checked, proof = solve_and_recheck(workspace, replace(order, candidate_harnesses=(hid,)))
                if not proof.passed:
                    raise ValueError(f"线束 {hid} 的多分支复核失败: {proof.detail}")
            for cell in checked.matrix:
                if not selected(cell.host_board_id, cell.target_board_id):
                    continue
                if repin_order_template is None:
                    ok = cell.before_compatible
                    cell = replace(cell, after_compatible=ok, after_hazard=cell.before_hazard,
                                   verdict=cell.before_hazard.direct_verdict, regression_risk=False,
                                   moved_terminals=0 if ok else None, total_cost=0 if ok else None)
                rows.append(cell)
        rows.sort(
            key=lambda c: (
                not c.required, c.harness_id, c.host_board_id, c.host_connector_ref,
                c.target_board_id, c.target_connector_ref, c.target_end_id,
            )
        )
        return tuple(rows)
    return compute_compat_matrix(
        workspace, host_boards=host_boards, target_boards=target_boards, harnesses=harnesses,
        required_pairs=required_pairs, host_connector_ref=host_connector_ref,
        target_connector_ref=target_connector_ref, host_end_id=host_end_id, target_end_id=target_end_id,
        repin_order_template=repin_order_template,
    )


def scoped_fleet_cover(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2 | None,
    *,
    raw_pairs: list[tuple[str, str]] | None,
    harnesses: tuple[str, ...] | list[str] | None,
    avoid_s0_mismating: bool,
    host_connector_ref: str | None = None,
    target_connector_ref: str | None = None,
    host_end_id: str | None = None,
    target_end_id: str | None = None,
) -> tuple[FleetCoverResultV2, list[tuple[str, str]], str]:
    """Resolve slot-aware fleet cover without collapsing distinct connectors/ends or ignoring mandatory branches."""
    h_def, t_def, he_def, te_def = _default_connector_refs(workspace, order)
    explicit_override = any(v is not None for v in (host_connector_ref, target_connector_ref, host_end_id, target_end_id))
    if explicit_override and _is_multi_slot_order(order):
        raise ValueError("多分支工单不能用统一的端别或连接器覆盖各目标")
    h_conn = host_connector_ref or h_def
    t_conn = target_connector_ref or t_def
    h_end = host_end_id or he_def
    t_end = target_end_id or te_def

    target_slots: list[tuple[str, str, str, str, str, str]] = []
    mandatory_slots: list[tuple[str, str, str, str, str, str]] | None = None
    pairs: list[tuple[str, str]]

    if order is not None and order.targets:
        order_slots = [
            (
                t.host_board_id or order.host_board_id,
                t.host_connector_ref or order.host_connector_ref,
                t.board_id,
                t.connector_ref,
                order.host_end_id,
                t.end_id,
            )
            for t in order.targets
        ]
        mandatory_slots = [slot for slot, t in zip(order_slots, order.targets) if t.requirement == "required"]
        if raw_pairs is None:
            target_slots = order_slots
            pairs = [(s[0], s[2]) for s in order_slots]
        else:
            check_required_pairs(order, raw_pairs)
            pairs = list(raw_pairs)
            by_pair: dict[tuple[str, str], list[tuple[str, str, str, str, str, str]]] = {}
            for slot in order_slots:
                by_pair.setdefault((slot[0], slot[2]), []).append(slot)
            for h, t in raw_pairs:
                matched = by_pair.get((h, t))
                if matched:
                    target_slots.extend(matched)
                else:
                    target_slots.append((h, h_conn, t, t_conn, h_end, t_end))
    else:
        if raw_pairs is not None:
            pairs = list(raw_pairs)
        else:
            hosts = [b.board_id for b in workspace.boards if b.role == "host"] or [workspace.boards[0].board_id]
            daughters = [b.board_id for b in workspace.boards if b.board_id not in hosts]
            pairs = [(h, d) for h in hosts for d in daughters]
        target_slots = [(h, h_conn, t, t_conn, h_end, t_end) for h, t in pairs]

    cover = solve_fleet_cover(
        workspace,
        pairs,
        target_slots=target_slots,
        mandatory_slots=mandatory_slots,
        candidate_harnesses=(order.candidate_harnesses or None) if order else harnesses,
        avoid_s0_mismating=avoid_s0_mismating,
        host_connector_ref=h_conn,
        target_connector_ref=t_conn,
        host_end_id=h_end,
        target_end_id=t_end,
    )
    return cover, pairs, h_conn


def _pending_order(args: argparse.Namespace, checklist: ClarificationChecklist) -> int:
    if args.json:
        _emit_json({"verdict": "NEEDS_CONFIRMATION", "checklist": checklist.to_dict()})
    else:
        print(checklist.render_markdown())
    return EXIT_NEEDS_CONFIRMATION


def _cmd_matrix(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    harnesses = _split_csv_arg(args.harnesses)
    default_order, result, proof, pending = prepare_order_scope(args, workspace, default_order, harnesses)
    if pending:
        return _pending_order(args, pending)
    h_conn_def, t_conn_def, h_end_def, t_end_def = _default_connector_refs(workspace, default_order)
    explicit_override = any(v is not None for v in (args.host_conn, args.target_conn, args.host_end, args.target_end))
    h_conn = args.host_conn or h_conn_def
    t_conn = args.target_conn or t_conn_def
    h_end = args.host_end or h_end_def
    t_end = args.target_end or t_end_def

    req_pairs: list[tuple[str, str]] | None = None
    if default_order is not None:
        req_pairs = [
            (t.host_board_id or default_order.host_board_id, t.board_id)
            for t in default_order.targets
            if t.requirement == "required"
        ]

    cells = scoped_matrix(
        workspace, default_order, result,
        host_boards=_split_csv_arg(args.hosts),
        target_boards=_split_csv_arg(args.targets),
        harnesses=default_order.candidate_harnesses or None if default_order else harnesses,
        required_pairs=req_pairs,
        host_connector_ref=h_conn,
        target_connector_ref=t_conn,
        host_end_id=h_end,
        target_end_id=t_end,
        repin_order_template=default_repin_template(workspace, default_order, h_conn, h_end) if args.repin else None,
        explicit_conn_override=explicit_override,
    )

    placeholder_order = default_order or WorkOrderV2(
        order_id="matrix-audit",
        host_board_id=cells[0].host_board_id if cells else workspace.boards[0].board_id,
        host_connector_ref=h_conn,
        host_end_id=h_end,
        targets=(),
        title="全量板卡兼容与跨版本误插危害矩阵",
    )
    placeholder_res = result or SolveResultV2(
        verdict="NEEDS_CONFIRMATION",
        snapshot_id=workspace.snapshot_id,
        order_id=placeholder_order.order_id,
        matrix=cells,
    )
    md_text = render_compat_matrix_md(
        workspace, placeholder_order, placeholder_res, proof, cells, allow_synthesize=False,
    )
    csv_text = render_compat_matrix_csv(
        workspace, placeholder_order, placeholder_res, proof, cells, allow_synthesize=False,
    )

    written: dict[str, str] = {}
    if args.out_dir:
        out_dir = validate_safe_output_dir(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        written["compat_matrix.md"] = atomic_write_bytes(out_dir / "compat_matrix.md", md_text.encode("utf-8"))
        written["compat_matrix.csv"] = atomic_write_bytes(out_dir / "compat_matrix.csv", csv_text.encode("utf-8"))

    if args.json:
        _emit_json(
            {
                "snapshot_id": workspace.snapshot_id,
                "evidence_tier": workspace.evidence_tier,
                "cell_count": len(cells),
                "verdict": result.verdict if result else None,
                "compatible_cell_count": sum(c.after_compatible is True for c in cells),
                "s0_count": sum(
                    1
                    for c in cells
                    if (c.before_hazard and c.before_hazard.max_severity == "S0")
                    or (c.after_hazard and c.after_hazard.max_severity == "S0")
                ),
                "s1_count": sum(
                    1
                    for c in cells
                    if (c.before_hazard and c.before_hazard.max_severity == "S1")
                    or (c.after_hazard and c.after_hazard.max_severity == "S1")
                ),
                "cells": [c.to_dict() for c in cells],
                "written": written,
            }
        )
    else:
        print(md_text)
        if written:
            print(f"[已落盘] {args.out_dir}: {', '.join(sorted(written))}")
    return EXIT_OK


def _parse_pairs(raw: str | None) -> list[tuple[str, str]] | None:
    if not raw:
        return None
    pairs: list[tuple[str, str]] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if ":" not in tok:
            raise ValueError(f"--pairs 格式应为 host:target，收到 {tok!r}")
        h, t = tok.split(":", 1)
        pairs.append((h.strip(), t.strip()))
    return pairs or None


def _cmd_fleet(args: argparse.Namespace) -> int:
    if args.out:
        validate_safe_output_dir(Path(args.out).parent)
    workspace, default_order = _load_workspace_source(args)
    harnesses = _split_csv_arg(args.harnesses)
    default_order, result, proof, pending = prepare_order_scope(args, workspace, default_order, harnesses)
    if pending:
        return _pending_order(args, pending)
    cover, pairs, h_conn = scoped_fleet_cover(
        workspace,
        default_order,
        raw_pairs=_parse_pairs(args.pairs),
        harnesses=harnesses,
        avoid_s0_mismating=bool(args.avoid_s0_mismating),
        host_connector_ref=args.host_conn,
        target_connector_ref=args.target_conn,
    )

    placeholder_order = default_order or WorkOrderV2(
        order_id="fleet-cover",
        host_board_id=pairs[0][0] if pairs else workspace.boards[0].board_id,
        host_connector_ref=h_conn,
        targets=(),
        title="多版本最小 SKU 线束族 Set Cover",
    )
    placeholder_res = result or SolveResultV2(
        verdict="PASS" if cover.feasible else "UNSAT",
        snapshot_id=workspace.snapshot_id,
        order_id=placeholder_order.order_id,
        reason=cover.reason,
    )
    md_text = render_stock_recommendation_md(
        workspace,
        placeholder_order,
        placeholder_res,
        proof,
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
                "verdict": result.verdict if result else None,
                "fleet_cover": cover.to_dict(),
            }
        )
    else:
        print(md_text)
    return EXIT_OK if cover.feasible else EXIT_UNSAT
