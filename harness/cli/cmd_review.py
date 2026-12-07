"""CLI subcommand handlers for `review`, `report`, and `benchmark`."""

from __future__ import annotations

import argparse
import tempfile
import time
from pathlib import Path
from typing import Any

from cases.benchmarks import list_scenarios, load_scenario

from ..contracts import FleetCoverResultV2
from ..evidence import validate_safe_output_dir, workspace_continuity_status
from ..legacy_bridge import load_v1_case_order
from ..order_flow import render_engineering_summary
from ..recheck import recheck_v2, write_candidate_v2
from ..reporting import export_review_bundle
from ..solver import diff_board_revisions, finalize_board_diff_report, solve_fleet_cover, solve_v2
from .common import (
    EXIT_BENCHMARK_FAIL,
    EXIT_ERROR,
    EXIT_NEEDS_CONFIRMATION,
    EXIT_OK,
    M1_BENCHMARK_CASES,
    VERDICT_EXIT_CODES,
    _compute_order_matrix_cells,
    _default_connector_refs,
    _emit_error,
    _emit_json,
    _load_order_for_review,
    _load_workspace_source,
    solve_and_recheck,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _find_m1_root() -> Path | None:
    for cand in (REPO_ROOT, Path.cwd()):
        if (cand / "cases" / "case01_reuse.json").is_file() and (cand / "exports").is_dir() and (cand / "pintable").is_dir():
            return cand
    return None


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

    cand_dir = validate_safe_output_dir(Path(args.candidate_out).parent) if getattr(args, "candidate_out", None) else None
    report_dir = validate_safe_output_dir(args.report_dir) if getattr(args, "report_dir", None) else None
    solve_result, recheck_proof = solve_and_recheck(
        workspace,
        order,
        cand_dir,
        backend=getattr(args, "backend", "stdlib_exact"),
        l3_node_budget=getattr(args, "l3_node_budget", None),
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
    if report_dir is not None:
        matrix_cells = _compute_order_matrix_cells(workspace, order, solve_result)
        bundle_summary = export_review_bundle(
            report_dir,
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


def _cmd_report(args: argparse.Namespace) -> int:
    workspace, default_order = _load_workspace_source(args)
    order, checklist = _load_order_for_review(args, workspace, default_order)
    if order is None:
        if args.json:
            _emit_json({"verdict": "NEEDS_CONFIRMATION", "checklist": checklist.to_dict() if checklist else None})
        else:
            print(checklist.render_markdown() if checklist else "工单不完整，无法导出审阅包。")
        return EXIT_NEEDS_CONFIRMATION

    out_dir = validate_safe_output_dir(args.out_dir)
    solve_result, recheck_proof = solve_and_recheck(
        workspace,
        order,
        out_dir,
        backend=getattr(args, "backend", "stdlib_exact"),
        l3_node_budget=getattr(args, "l3_node_budget", None),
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
        print(
            f"  判定: {summary['verdict']} | 独立复核: {'PASSED' if recheck_proof.passed else 'FAILED'} "
            f"| 证据等级: {summary['evidence_tier']} | 通断: {summary['continuity_status']}"
        )
        print(f"  bundle_id: {summary['bundle_id']}")
        for fname, meta in sorted(summary["files"].items()):
            print(f"  - {fname} ({meta['size']} B, sha256={meta['sha256'][:12]}...)")
    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)


def _cmd_benchmark(args: argparse.Namespace) -> int:
    entries: list[dict[str, Any]] = []
    all_ok = True
    out_root = validate_safe_output_dir(args.out_dir) if args.out_dir else None
    m1_root = _find_m1_root()
    m1_available = m1_root is not None

    # 1. Real M1 JLCEDA cases (evidence_tier = eda_verified)
    if m1_root is not None:
        for case_rel, expected_verdict in M1_BENCHMARK_CASES:
            if not (m1_root / case_rel).is_file():
                continue
            ws, order, _ = load_v1_case_order(case_rel, root=m1_root)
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
        _emit_json({"all_passed": all_ok, "m1_cases_available": m1_available, "count": len(entries), "results": entries})
    else:
        if not m1_available:
            print("[提示] 当前为非源码包环境或工作目录缺少本地 cases/exports/pintable，已跳过 3 个本地 M1 真实案例，仅运行 5 套内置合成基准。")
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


def _cmd_diff_boards(args: argparse.Namespace) -> int:
    workspace, _ = _load_workspace_source(args)
    host_id = args.host
    if not host_id:
        hosts = [b.board_id for b in workspace.boards if b.role == "host"]
        if len(hosts) == 1:
            host_id = hosts[0]
        elif not hosts and workspace.boards:
            host_id = workspace.boards[0].board_id
        else:
            raise ValueError("请通过 --host 指定主板 ID")

    movable_ends: list[str] | None = None
    if getattr(args, "movable_ends", None):
        movable_ends = [p.strip() for p in args.movable_ends.split(",") if p.strip()] or None

    diff_base, order = diff_board_revisions(
        workspace,
        host_id,
        args.old_target,
        args.new_target,
        harness_id=getattr(args, "harness", None),
        host_connector_ref=getattr(args, "host_conn", None),
        target_connector_ref=getattr(args, "target_conn", None),
        old_target_conn=getattr(args, "old_target_conn", None),
        new_target_conn=getattr(args, "new_target_conn", None),
        host_end_id=getattr(args, "host_end", None),
        target_end_id=getattr(args, "target_end", None),
        movable_ends=movable_ends,
    )
    solve_result, recheck_proof = solve_and_recheck(
        workspace,
        order,
        l3_node_budget=getattr(args, "l3_node_budget", None),
    )
    if not recheck_proof.passed:
        return _emit_error(
            f"独立复核失败: {recheck_proof.detail}",
            as_json=args.json,
            code="RECHECK_FAILED",
        )

    report = finalize_board_diff_report(workspace, diff_base, order, solve_result, recheck_proof)
    if args.json:
        _emit_json(report)
    else:
        print(report["summary_markdown"])
    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)
