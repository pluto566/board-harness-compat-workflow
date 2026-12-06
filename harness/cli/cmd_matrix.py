"""CLI subcommand handlers for `matrix` and `fleet`."""

from __future__ import annotations

import argparse
from pathlib import Path

from ..contracts import SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..evidence import validate_safe_output_dir
from ..io_utils import atomic_write_bytes, atomic_write_json
from ..reporting import (
    render_compat_matrix_csv,
    render_compat_matrix_md,
    render_stock_recommendation_md,
)
from ..solver import compute_compat_matrix, solve_fleet_cover
from .common import (
    EXIT_OK,
    EXIT_UNSAT,
    _default_connector_refs,
    _emit_json,
    _load_workspace_source,
)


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
        req_pairs = [
            (t.host_board_id or default_order.host_board_id, t.board_id)
            for t in default_order.targets
            if t.requirement == "required"
        ]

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


def _parse_pairs(
    raw: str | None,
    workspace: WorkspaceEvidenceV2,
    default_order: WorkOrderV2 | None,
) -> list[tuple[str, str]]:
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
    if args.out:
        validate_safe_output_dir(Path(args.out).parent)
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
