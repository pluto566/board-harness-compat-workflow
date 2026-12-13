"""Inventory harness recommendation ranking & minimal harness family Set Cover reporter."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..contracts import (
    ACTION_TIER_ADAPTER_BOARD,
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_NEW_HARNESS,
    ACTION_TIER_REHOUSE,
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    ACTION_TIER_SELECT_STOCK,
    FleetCoverResultV2,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..evidence.continuity import topology_continuity_status
from ..io_utils import json_bytes, sha256_bytes
from .matrix_report import SEVERITY_ORDER, collect_matrix_cells

ACTION_TIER_LABELS: dict[int, str] = {
    ACTION_TIER_REUSE: "Tier 0 · 原线束直接复用 (0 改针)",
    ACTION_TIER_SELECT_STOCK: "Tier 1 · 切换库存线束直接复用",
    ACTION_TIER_REPIN_SINGLE_END: "Tier 2 · 单端退插改针",
    ACTION_TIER_REPIN_BOTH: "Tier 3 · 双端加权改针",
    ACTION_TIER_ADD_OR_PARK_WIRE: "Tier 4 · 增补/封存导线",
    ACTION_TIER_REHOUSE: "Tier 5 · 更换匹配胶壳",
    ACTION_TIER_ADAPTER_BOARD: "Tier 6 · 增设转接板/跳线座",
    ACTION_TIER_NEW_HARNESS: "Tier 7 · 新制专用线束",
}


def _md_esc(value: object) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _format_cents(cents: int | None) -> str:
    if cents is None:
        return "-"
    whole, rem = divmod(cents, 100)
    return f"¥{whole}.{rem:02d}"


def _worst_cross_plug_severity(cells: Sequence[MatrixCellV2], harness_id: str) -> str:
    worst = "SAFE"
    for cell in cells:
        if cell.harness_id != harness_id:
            continue
        for haz in (cell.after_hazard, cell.before_hazard):
            if haz is not None and SEVERITY_ORDER.get(haz.max_severity, 0) > SEVERITY_ORDER.get(worst, 0):
                worst = haz.max_severity
    return worst


def _primary_note(result: SolveResultV2, proof: RecheckProofV2 | None) -> str:
    if not result.optimality_proven or result.budget_exhausted:
        return "当前可行方案，未证明最优"
    sol = result.primary_solution
    if (sol and sol.dual_certificate and proof and proof.passed is True and proof.dual_verified is True
            and proof.snapshot_id == result.snapshot_id and proof.verdict == result.verdict
            and proof.candidate_sha256 == sha256_bytes(json_bytes(sol.candidate.to_dict()))):
        return "当前线束的匹配对偶证书已核验"
    return "求解器标记为最优，未独立验证全局最优性"


def build_stock_ranking(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
) -> list[dict[str, Any]]:
    """Build deterministic ranked inventory recommendation entries."""
    cells = collect_matrix_cells(workspace, order, solve_result, recheck_proof, matrix_cells)
    inv_map = workspace.inventory_map()
    ranked: list[dict[str, Any]] = []
    seen_hids: set[str] = set()

    for sol in solve_result.solutions:
        hid = sol.harness_id
        seen_hids.add(hid)
        inv = inv_map.get(hid)
        worst_sev = _worst_cross_plug_severity(cells, hid)
        tier_label = ACTION_TIER_LABELS.get(sol.action_tier, f"Tier {sol.action_tier}")
        ranked.append(
            {
                "rank": sol.rank,
                "harness_id": hid,
                "feasible": True,
                "verdict": sol.verdict,
                "action_tier": sol.action_tier,
                "action_tier_label": tier_label,
                "moved_terminals": sol.moved_terminals,
                "total_cost": sol.total_cost,
                "cycle_complexity": sol.cycle_complexity,
                "stock_qty": inv.stock_qty if inv else None,
                "unit_cost_cents": inv.unit_cost_cents if inv else None,
                "continuity_tier": topology_continuity_status(workspace, sol.candidate.topology),
                "compatible_boards": list(sol.compatible_boards),
                "incompatible_boards": list(sol.incompatible_boards),
                "cross_plug_severity": worst_sev,
                "note": (
                    _primary_note(solve_result, recheck_proof)
                    if sol.rank == 1
                    else f"Top-{sol.rank} 备选方案（代价 +{sol.total_cost - solve_result.solutions[0].total_cost}）"
                ),
            }
        )

    # Append remaining inventory harnesses not covered by solve_result.solutions
    next_rank = len(ranked) + 1
    evaluated_hids = (
        set(order.candidate_harnesses)
        if order.candidate_harnesses
        else ({h.harness_id for h in workspace.inventory} if order.targets else set())
    )
    is_multi_end_order = len({t.end_id for t in order.targets if t.requirement == "required"}) > 1
    extra_items: list[dict[str, Any]] = []
    for inv in workspace.inventory:
        if inv.harness_id in seen_hids:
            continue
        h_cells = [c for c in cells if c.harness_id == inv.harness_id]
        req_cells = [c for c in h_cells if c.required]
        rejected_by_solver = inv.harness_id in evaluated_hids and (
            solve_result.verdict in ("UNSAT", "NEEDS_CONFIRMATION")
            or len(solve_result.solutions) < order.top_k
        )
        all_req_before = (
            not rejected_by_solver
            and not is_multi_end_order
            and bool(req_cells)
            and all(c.before_compatible for c in req_cells)
        )
        all_req_after = (
            not rejected_by_solver
            and not is_multi_end_order
            and bool(req_cells)
            and all(c.after_compatible is True for c in req_cells)
        )
        incompat_set = {c.target_board_id for c in h_cells if not (c.after_compatible or c.before_compatible)}
        compat_boards = sorted({
            c.target_board_id for c in h_cells
            if (c.after_compatible or c.before_compatible) and c.target_board_id not in incompat_set
        })
        incompat_boards = sorted(incompat_set)
        worst_sev = _worst_cross_plug_severity(cells, inv.harness_id)
        if all_req_before:
            tier, verdict, note = ACTION_TIER_SELECT_STOCK, "PASS", "矩阵显示当前库存可直接复用"
        elif all_req_after:
            tier, verdict, note = ACTION_TIER_REPIN_SINGLE_END, "REPIN", "矩阵显示改针后可适配必选目标"
        else:
            tier, verdict, note = ACTION_TIER_NEW_HARNESS, "NOT_SELECTED", "未入选当前工单可行解（存在冲突、约束限制或未参与求解）"
        extra_items.append(
            {
                "rank": 0,
                "harness_id": inv.harness_id,
                "feasible": all_req_before or all_req_after,
                "verdict": verdict,
                "action_tier": tier,
                "action_tier_label": ACTION_TIER_LABELS.get(tier, f"Tier {tier}"),
                "moved_terminals": None,
                "total_cost": None,
                "cycle_complexity": None,
                "stock_qty": inv.stock_qty,
                "unit_cost_cents": inv.unit_cost_cents,
                "continuity_tier": inv.continuity_tier,
                "compatible_boards": compat_boards,
                "incompatible_boards": incompat_boards,
                "cross_plug_severity": worst_sev,
                "note": note,
            }
        )

    extra_items.sort(
        key=lambda item: (
            not item["feasible"],
            item["action_tier"],
            SEVERITY_ORDER.get(item["cross_plug_severity"], 0),
            item["harness_id"],
        )
    )
    for item in extra_items:
        item["rank"] = next_rank
        next_rank += 1
        ranked.append(item)

    for item in ranked:
        quantity = item["stock_qty"]
        item["stock_available"] = None if quantity is None else quantity > 0
        if quantity == 0:
            item["note"] = "缺货，仅供设计评估"
        elif order.candidate_harnesses and item["harness_id"] not in order.candidate_harnesses:
            item["note"] = "工单范围外，需另行确认"
        elif not recheck_proof or not recheck_proof.passed:
            item["note"] = "尚未独立复核"
    return ranked


def render_stock_recommendation_md(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    fleet_cover: FleetCoverResultV2 | None = None,
) -> str:
    """Render Inventory Harness Recommendation Ranking and Fleet Set Cover Markdown report."""
    ranked = build_stock_ranking(workspace, order, solve_result, recheck_proof, matrix_cells)
    inv_map = workspace.inventory_map()

    heading = "主判定" if order.targets else "库存覆盖"
    lines: list[str] = [
        f"# 库存线束推荐排行与最小线束族覆盖报告（{order.order_id}）",
        "",
        f"- **工单**: `{order.order_id}`" + (f" — {order.title}" if order.title else ""),
        f"- **库存模式**: `{order.inventory_mode}` | **优化目标**: `{order.cost_model.objective}` | **{heading}**: `{solve_result.verdict}`",
        f"- **证据等级**: `{workspace.evidence_tier}` | **快照 ID**: `{workspace.snapshot_id}`",
        "",
        f"- 求解器最优性标记 {solve_result.optimality_proven} ｜ 搜索预算耗尽 {solve_result.budget_exhausted} ｜ {_md_esc(solve_result.reason)}",
        "",
        "## 1. 库存线束推荐排行表",
        "",
    ]

    if ranked:
        lines.append(
            "| 排行 | 线束编号 | 处置层级 | 判定 | 动针数 | 综合代价 | 置换环复杂度 | 库存数 | 单价 | 通断状态 | 兼容板卡 | 跨版本误插最高危害 | 推荐结论 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for item in ranked:
            compat = ", ".join(item["compatible_boards"]) if item["compatible_boards"] else "-"
            lines.append(
                f"| #{item['rank']} | `{_md_esc(item['harness_id'])}` | {_md_esc(item['action_tier_label'])} "
                f"| `{item['verdict']}` | {item['moved_terminals'] if item['moved_terminals'] is not None else '-'} "
                f"| {item['total_cost'] if item['total_cost'] is not None else '-'} "
                f"| {item['cycle_complexity'] if item['cycle_complexity'] is not None else '-'} "
                f"| {item['stock_qty'] if item['stock_qty'] is not None else '-'} "
                f"| {_format_cents(item['unit_cost_cents'])} | `{item['continuity_tier']}` "
                f"| {_md_esc(compat)} | `{item['cross_plug_severity']}` | {_md_esc(item['note'])} |"
            )
    else:
        lines.append("- 工作区库存为空，无候选线束可排行。")
    lines.append("")

    if solve_result.verdict == "UNSAT" and solve_result.unsat_certificate is not None:
        cert = solve_result.unsat_certificate
        lines.append("## 2. 无解根因与松弛/替代建议（UNSAT & MCS）")
        lines.append("")
        lines.append(f"- **不可行阶段**: `{cert.stage}`")
        lines.append(f"- **根因摘要**: {cert.reason}")
        if cert.minimal_conflict_boards:
            lines.append("- **最小冲突板卡子集**: " + ", ".join(f"`{b}`" for b in cert.minimal_conflict_boards))
        if cert.minimal_unsat_constraints:
            lines.append("- **最小不可行约束集 (MUS)**: " + "; ".join(f"`{c}`" for c in cert.minimal_unsat_constraints))
        if cert.relaxations:
            lines.append("")
            lines.append("| 优先级 | 建议类别 | 工程松弛方案 | 放宽约束 | 预估代价 | 建议线束 | 预估动针 |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- |")
            for rel in cert.relaxations:
                lines.append(
                    f"| #{rel.rank} | `{_md_esc(rel.kind)}` | {_md_esc(rel.description)} "
                    f"| {_md_esc(', '.join(rel.relaxed_constraints) or '-')} | {rel.estimated_cost} "
                    f"| `{_md_esc(rel.suggested_harness_id or '-')}` "
                    f"| {rel.suggested_moves if rel.suggested_moves is not None else '-'} |"
                )
        lines.append("")

    # Fleet Set Cover section
    sec_no = 3 if (solve_result.verdict == "UNSAT" and solve_result.unsat_certificate is not None) else 2
    lines.append(f"## {sec_no}. 最小线束族覆盖方案（Fleet Set Cover）")
    lines.append("")
    if fleet_cover is None:
        lines.append("- 本次审阅未提供多板卡最小线束族 Set Cover 结果（单工单模式）。")
        lines.append("")
        return "\n".join(lines)

    lines.extend(
        [
            f"- **覆盖可行性**: `{'FEASIBLE' if fleet_cover.feasible else 'INFEASIBLE'}`"
            + (f" — {fleet_cover.reason}" if fleet_cover.reason else ""),
            f"- **本方案 SKU 数量** `{fleet_cover.total_sku_count}` 种（{', '.join(f'`{h}`' for h in fleet_cover.selected_harnesses) or '无'}）",
            f"- **线束族综合代价**: `{fleet_cover.total_cost}`",
            f"- **板卡配对覆盖度**: 已覆盖 `{len(fleet_cover.covered_pairs)}` 组 / 未覆盖 `{len(fleet_cover.uncovered_pairs)}` 组",
            f"- **跨版本 S0 误插风险配对**: `{len(fleet_cover.s0_mismating_pairs)}` 组",
            "",
        ]
    )

    lines.append("覆盖分析按列出的全部配对计算，含可选版本。它不改变当前工单的必选目标和判定。")
    if fleet_cover.selected_harnesses:
        lines.append("### 精选线束族 SKU 清单")
        lines.append("")
        lines.append("| 精选线束 SKU | 承担板卡配对数 | 负责配对 (Host -> Target) | 当前库存 | 参考单价 | 通断状态 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for hid in fleet_cover.selected_harnesses:
            assigned = [f"`{h}->{t}`" for h, t, sh in fleet_cover.assignments if sh == hid]
            inv = inv_map.get(hid)
            lines.append(
                f"| `{_md_esc(hid)}` | {len(assigned)} | {', '.join(assigned) or '-'} "
                f"| {inv.stock_qty if inv and inv.stock_qty is not None else '-'} "
                f"| {_format_cents(inv.unit_cost_cents if inv else None)} "
                f"| `{inv.continuity_tier if inv else 'unmeasured'}` |"
            )
        lines.append("")

    if fleet_cover.assignments:
        lines.append("### 全量板卡配对分派表")
        lines.append("")
        lines.append("| 主板 (Host) | 目标板 (Target) | 分配线束 SKU |")
        lines.append("| --- | --- | --- |")
        for host_id, target_id, hid in sorted(fleet_cover.assignments):
            lines.append(f"| `{_md_esc(host_id)}` | `{_md_esc(target_id)}` | **`{_md_esc(hid)}`** |")
        lines.append("")

    if fleet_cover.uncovered_pairs:
        lines.append("### 未覆盖板卡配对告警（需增补新线束或转接板）")
        lines.append("")
        for host_id, target_id in sorted(fleet_cover.uncovered_pairs):
            lines.append(f"- `{host_id} -> {target_id}`：现有库存族无法安全覆盖")
        lines.append("")

    if fleet_cover.s0_mismating_pairs:
        lines.append("### 线束族跨版本 S0 烧板误插防控清单")
        lines.append("")
        lines.append("> **高危防控**：以下组合在将精选线束族中的另一款线束误插到非对应板卡时会触发 **S0 烧板危害**，必须采用差异化防呆键位（Keying）或醒目色环/防呆塞物理隔离！")
        lines.append("")
        lines.append("| 主板 (Host) | 被误插目标板 (Target) | 误插线束 SKU | 防控措施建议 |")
        lines.append("| --- | --- | --- | --- |")
        for host_id, target_id, wrong_hid in sorted(fleet_cover.s0_mismating_pairs):
            lines.append(
                f"| `{_md_esc(host_id)}` | `{_md_esc(target_id)}` | **`{_md_esc(wrong_hid)}`** "
                f"| 必须加装不同防呆键位或彩色锁孔盲塞，并在胶壳贴板卡版本警示标 |"
            )
        lines.append("")

    return "\n".join(lines)
