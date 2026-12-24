"""Deterministic engineering summary renderer from verified solver and recheck proofs."""

from __future__ import annotations

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..evidence.continuity import topology_continuity_status, workspace_continuity_status


def render_engineering_summary(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
) -> str:
    """Pure deterministic Chinese engineering summary rendered solely from verified proofs."""
    recheck_str = (
        "通过 (PASSED)"
        if (recheck_proof is not None and recheck_proof.passed)
        else ("失败 (FAILED)" if recheck_proof is not None else "未执行")
    )
    verified_unsat = bool(recheck_proof and recheck_proof.passed and recheck_proof.infeasibility_verified)
    if solve_result.verdict == "UNSAT" and not verified_unsat:
        recheck_str = "尚未独立证明无解，请核对约束与求解范围。"
    sol = solve_result.primary_solution
    if sol is not None:
        continuity_str = topology_continuity_status(workspace, sol.candidate.topology)
    elif len(order.candidate_harnesses) == 1 and order.candidate_harnesses[0] in workspace.inventory_map():
        continuity_str = workspace_continuity_status(workspace, order.candidate_harnesses[0])
    else:
        continuity_str = "unmeasured"
    lines = [
        f"# 线束兼容审查工程摘要 — {order.order_id}",
        "",
        f"- **求解器判定**: `{solve_result.verdict}`",
        f"- **独立复核**: {recheck_str}",
        *(
            [
                "- **预算与最优性提示**: L3 节点预算耗尽，已返回经安全验证的可行解，"
                "全局最优性尚未获数学证明 (`optimality_proven=false`)"
                if solve_result.budget_exhausted
                else "- **启发式与最优性提示**: 当前使用 Y 型多分支分端匹配启发式求解，"
                "跨分支全局最优性尚未获数学证明 (`optimality_proven=false`)"
            ]
            if solve_result.verdict in ("PASS", "REPIN") and not solve_result.optimality_proven
            else []
        ),
        f"- **快照与证据等级**: `{workspace.snapshot_id[:16]}...` | `evidence_tier={workspace.evidence_tier}` | `continuity={continuity_str}`",
        f"- **主板/连接器**: `{order.host_board_id}.{order.host_connector_ref}` -> 目标: "
        + ", ".join(f"`{t.board_id}.{t.connector_ref}`({t.requirement})" for t in order.targets),
        f"- **库存策略与改针权限**: `{order.inventory_mode}` {list(order.candidate_harnesses)} | 允许改针端: `{sorted(order.movable_ends)}` | 上限: `{order.max_moved}`",
        f"- **安全保护信号**: `{sorted(order.protected_signals)}`",
    ]
    if order.locks:
        lock_parts = []
        for lk in order.locks:
            if lk.kind == "visual":
                lock_parts.append(f"{lk.end_id}端视觉({lk.part_number}/{lk.face}/{lk.reference_edge}#{lk.position})->物理孔{lk.resolved_cavity}")
            elif lk.kind in ("physical", "empty"):
                tag = "物理锁" if lk.kind == "physical" else "锁空孔"
                lock_parts.append(f"{tag} {lk.end_id}:{list(lk.cavities)}")
            else:
                lock_parts.append(f"信号锁 {list(lk.signals)}{list(lk.nets)}")
        lines.append("- **锁定约束**: " + "；".join(lock_parts))

    if solve_result.verdict in ("PASS", "REPIN") and sol is not None:
        lines.extend([
            "",
            "## 推荐方案",
            f"- **选用库存线束**: `{sol.harness_id}` | **动针数**: `{sol.moved_terminals}` | **总代价**: `{sol.total_cost}`",
        ])
        if sol.moves:
            lines.extend([
                "",
                "| 顺序 | 导线编号 | 端别 | 动作 | 原孔位 | 目标孔位 | 代价 | 说明 |",
                "| ---: | --- | --- | --- | --- | --- | ---: | --- |",
            ])
            for mv in sol.moves:
                lines.append(
                    f"| {mv.step_order} | `{mv.conductor_id}` | `{mv.end_id}` | `{mv.action}` | "
                    f"`{mv.from_cavity or '-'}` | `{mv.to_cavity or '-'}` | {mv.cost} | {mv.note or '-'} |"
                )
        else:
            lines.append("- 无需改针，现有库存线序直接满足要求。")

    if solve_result.verdict == "UNSAT" and solve_result.unsat_certificate is not None:
        cert = solve_result.unsat_certificate
        lines.extend([
            "",
            "## 已独立证明无解 (UNSAT)" if verified_unsat else "## 求解器冲突诊断（未独立证明无解）",
            f"- **冲突阶段**: `{cert.stage}`",
            f"- **根因说明**: {cert.reason}",
        ])
        if cert.minimal_conflict_boards:
            lines.append(f"- **最小冲突版本子集**: `{list(cert.minimal_conflict_boards)}`")
        if cert.minimal_unsat_constraints:
            lines.append(f"- **最小冲突约束集 (MUS)**: `{list(cert.minimal_unsat_constraints)}`")
        for hw in cert.hall_witnesses:
            lines.append(f"- **Hall 不可行见证**: `|S|={len(hw.left_set)}` ({list(hw.left_set)}) > `|N(S)|={len(hw.right_neighbors)}` ({list(hw.right_neighbors)}) — {hw.reason}")
        if cert.relaxations:
            lines.extend(["", "### 最小松弛工程建议 (MCS)"])
            for rel in cert.relaxations:
                extra = f"（建议线束 `{rel.suggested_harness_id}`，预计动针 `{rel.suggested_moves}`，代价 `{rel.estimated_cost}`）" if rel.suggested_harness_id else f"（预计代价 `{rel.estimated_cost}`）"
                lines.append(f"{rel.rank}. **[{rel.kind}]** {rel.description} {extra}")

    hazards = [
        h for h in (*solve_result.before_hazards, *solve_result.after_hazards)
        if h.max_severity in ("S0", "S1")
    ]
    if hazards:
        lines.extend(["", "## 安全红线与误插危害警示"])
        for hz in hazards:
            lines.append(f"- **[{hz.max_severity}]** `{hz.state}` 状态 `{hz.harness_id}` 接入 `{hz.board_id}.{hz.connector_ref}`: `{hz.hazard_class}`")

    if solve_result.verdict == "NEEDS_CONFIRMATION" and solve_result.issues:
        lines.extend(["", "## 待确认阻塞项"])
        for iss in solve_result.issues:
            lines.append(f"- `[{iss.code}]` ({iss.source}): {iss.detail}")

    return "\n".join(lines)


__all__ = ["render_engineering_summary"]
