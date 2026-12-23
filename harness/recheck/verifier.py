"""Independent certifying verifier entrypoints: write_candidate_v2, recheck_v2, RecheckErrorV2."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..contracts import (
    SCHEMA_CANDIDATE_WIRING_V2,
    CandidateWiringV2,
    CompatibilityFinding,
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    HazardAssessment,
    MoveOperation,
    RecheckProofV2,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    json_bytes,
    sha256_bytes,
    strict_json_object,
    write_new_bytes,
)
from .actions import _rc_verify_action_list, _rc_verify_moves_locks_cost
from .certificates import _rc_verify_dual_certificate
from .infeasibility import eligible_unsat_ids, verify_infeasibility
from .circuit import _rc_simulate_assembly
from .joint_hazards import _rc_joint_y_hazard_findings, _rc_merge_joint_hazards
from .matrix_check import (
    DEFAULT_MAX_Y_BRANCH_COMBOS,
    _check_hazard,
    _rc_verify_matrix,
    _rc_verify_y_branch_combos,
)
from .rules import RecheckErrorV2, _rc_hazard_class, _rc_max_sev
from .solution_check import (
    OptimalityRefutedError,
    _rc_compute_optimality_status,
    _rc_refute_false_optimality,
    _rc_verify_secondary_solutions,
    _rc_verify_solution_fields,
    _rc_verify_solver_level_and_scope,
)


def write_candidate_v2(path: Path, candidate: CandidateWiringV2) -> str:
    """Write a CandidateWiringV2 JSON file exclusively with fsync and return its SHA-256 digest."""
    payload = json_bytes(candidate.to_dict())
    return write_new_bytes(path, payload)


def _parse_candidate_dict(data: dict[str, Any], source: str) -> CandidateWiringV2:
    if data.get("schema") != SCHEMA_CANDIDATE_WIRING_V2:
        raise RecheckErrorV2(f"{source}: 候选线序 schema 不符: {data.get('schema')!r}")
    topo_raw = data.get("topology")
    if not isinstance(topo_raw, dict):
        raise RecheckErrorV2(f"{source}: 缺少 topology 对象")

    try:
        ends = tuple(
            HarnessEndV2(
                end_id=e["end_id"],
                housing_part=e["housing_part"],
                keying_code=e.get("keying_code", ""),
                board_slot=e.get("board_slot", ""),
                connector_ref=e.get("connector_ref", "J1"),
                circuits=e.get("circuits", 0),
                notes=e.get("notes", ""),
            )
            for e in topo_raw["ends"]
        )
        conductors = tuple(
            ConductorV2(
                conductor_id=c["conductor_id"],
                terminals=tuple(
                    TerminalRef(
                        end_id=t["end_id"],
                        cavity_id=t["cavity_id"],
                        connector_ref=t.get("connector_ref", ""),
                        crimp_part=t.get("crimp_part", ""),
                        parked=t.get("parked", False),
                    )
                    for t in c["terminals"]
                ),
                awg=c.get("awg", 22),
                rated_current_ma=c.get("rated_current_ma"),
                length_mm=c.get("length_mm", 200),
                twisted_pair_group=c.get("twisted_pair_group"),
                shield_of=c.get("shield_of"),
                repin_cost_weight=c.get("repin_cost_weight", 100),
                wire_color=c.get("wire_color", ""),
                signal_hint=c.get("signal_hint", ""),
                max_cavity_span=c.get("max_cavity_span"),
            )
            for c in topo_raw["conductors"]
        )
        topo = HarnessTopologyV2(
            harness_id=topo_raw["harness_id"],
            ends=ends,
            conductors=conductors,
            source=topo_raw.get("source", ""),
            continuity_tier=topo_raw.get("continuity_tier", "unmeasured"),
            stock_qty=topo_raw.get("stock_qty"),
            unit_cost_cents=topo_raw.get("unit_cost_cents"),
        )
        moves = tuple(
            MoveOperation(
                conductor_id=m["conductor_id"],
                end_id=m["end_id"],
                action=m["action"],
                from_cavity=m.get("from_cavity"),
                to_cavity=m.get("to_cavity"),
                cost=m.get("cost", 0),
                step_order=m.get("step_order", 0),
                note=m.get("note", ""),
            )
            for m in data.get("moves", ())
        )
        return CandidateWiringV2(
            snapshot_id=data["snapshot_id"],
            harness_id=data["harness_id"],
            topology=topo,
            moves=moves,
            source_order_id=data.get("source_order_id", ""),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RecheckErrorV2(f"{source}: 候选线序字段非法 ({exc})") from exc


def _load_candidate(
    candidate_path_or_obj: Path | str | CandidateWiringV2 | None,
    *,
    written_digest: str | None,
) -> tuple[CandidateWiringV2 | None, str | None, int | None]:
    if candidate_path_or_obj is None:
        return None, None, None
    if isinstance(candidate_path_or_obj, CandidateWiringV2):
        raw = json_bytes(candidate_path_or_obj.to_dict())
        digest = sha256_bytes(raw)
        if written_digest is not None and digest != written_digest:
            raise RecheckErrorV2("候选线序对象摘要与预期 written_digest 不符")
        return candidate_path_or_obj, digest, len(raw)

    path = Path(candidate_path_or_obj)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RecheckErrorV2(f"{path}: 无法重读候选线序文件 ({exc})") from exc
    digest = sha256_bytes(raw)
    if written_digest is not None and digest != written_digest:
        raise RecheckErrorV2(f"{path}: 候选线序文件字节在写出后被篡改")
    try:
        parsed = strict_json_object(raw, str(path))
    except ConfirmationRequiredV2 as exc:
        raise RecheckErrorV2(f"{path}: 候选线序 JSON 解析失败 ({exc})") from exc
    return _parse_candidate_dict(parsed, str(path)), digest, len(raw)


def _verify_hazard_summaries(
    result: SolveResultV2, stock: HarnessTopologyV2,
    before: Sequence[HazardAssessment], after: Sequence[HazardAssessment] = (),
) -> None:
    """Check ordered top-level claims separately from the pairwise matrix (joint hazards matter)."""
    for claimed, computed in ((result.before_hazards, before), (result.after_hazards, after)):
        if len(claimed) != len(computed):
            raise RecheckErrorV2("顶层风险记录未完整覆盖目标和改针阶段")
        for submitted, expected in zip(claimed, computed):
            if submitted is None:
                raise RecheckErrorV2("顶层风险记录缺失")
            _check_hazard(submitted, expected.board_id, expected.connector_ref, stock,
                          expected.state, expected.findings)


def recheck_v2(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    candidate_path_or_obj: Path | str | CandidateWiringV2 | None,
    solve_result: SolveResultV2,
    *,
    written_digest: str | None = None,
    raise_on_fail: bool = True,
    max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> RecheckProofV2:
    """Certifying independent verifier for SolveResultV2 (PASS/REPIN/UNSAT)."""

    def _fail(msg: str, **kwargs: Any) -> RecheckProofV2:
        if raise_on_fail:
            raise RecheckErrorV2(msg)
        return RecheckProofV2(
            passed=False,
            snapshot_id=workspace.snapshot_id,
            verdict=solve_result.verdict,
            detail=msg,
            proof_scope="failed",
            **kwargs,
        )

    try:
        if solve_result.snapshot_id != workspace.snapshot_id:
            raise RecheckErrorV2("求解结果 snapshot_id 与当前工作区快照不符")

        if solve_result.order_id != order.order_id:
            raise RecheckErrorV2("求解结果 order_id 与输入工单不符")
        if solve_result.budget_exhausted and (solve_result.optimality_proven or solve_result.solver_level != "L3"):
            raise RecheckErrorV2("预算耗尽与求解层级或最优性声明冲突")
        required_targets = tuple(t for t in order.targets if t.requirement == "required")
        if solve_result.verdict == "NEEDS_CONFIRMATION":
            if not solve_result.issues:
                raise RecheckErrorV2("NEEDS_CONFIRMATION 缺少待确认事项")
            if candidate_path_or_obj is not None or solve_result.solutions or solve_result.unsat_certificate is not None:
                raise RecheckErrorV2("NEEDS_CONFIRMATION 结论不得携带候选线序或不可行证书")
            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="NEEDS_CONFIRMATION",
                proof_scope="confirmation_required",
                detail="待确认工单无候选线序，阻断状态复核通过",
            )

        if not required_targets:
            raise RecheckErrorV2("缺少必选目标，无法证明求解结果")
        if solve_result.verdict == "UNSAT":
            if candidate_path_or_obj is not None or solve_result.solutions:
                raise RecheckErrorV2("UNSAT 结论不得输出候选线序或可行解")
            stock_id = eligible_unsat_ids(workspace, order)[0]
            stock = workspace.get_harness(stock_id)
            sim_cache: dict[Any, tuple[int, list[CompatibilityFinding]]] = {}
            before_hazards: list[HazardAssessment] = []
            for t in order.targets:
                host_b = t.host_board_id or order.host_board_id
                host_c = t.host_connector_ref or order.host_connector_ref
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, host_b, host_c, order.host_end_id,
                    {t.end_id: tc}, stock, report_board_id=t.board_id, _sim_cache=sim_cache,
                )
                sev = _rc_max_sev(fds)
                before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                       len(fds) == 0, sev, _rc_hazard_class(sev), tuple(fds)))
            before_hazards = _rc_merge_joint_hazards(
                before_hazards, _rc_joint_y_hazard_findings(workspace, order, stock)
            )

            hall_verified, infeasibility = verify_infeasibility(
                workspace, order, stock, solve_result, max_y_branch_combos,
            )
            _rc_verify_matrix(workspace, order, stock, solve_result, _sim_cache=sim_cache)
            _verify_hazard_summaries(solve_result, stock, before_hazards)
            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="UNSAT",
                hall_verified=hall_verified,
                matrix_verified=True,
                before_hazards=tuple(before_hazards),
                infeasibility_verified=infeasibility,
                proof_scope="infeasibility_certified" if infeasibility else "diagnostic_only",
                detail=("已独立核实全部指定库存均不可行。" if infeasibility else
                        "已核对不可行诊断与矩阵，独立复核未覆盖全部合法变更，未独立证明无解。"),
            )

        # --- PASS / REPIN independent certification ---
        primary = solve_result.primary_solution
        if primary is None:
            raise RecheckErrorV2(f"{solve_result.verdict} 结论缺少 primary_solution")
        candidate, cand_sha, cand_bytes = _load_candidate(candidate_path_or_obj, written_digest=written_digest)
        if candidate is None:
            raise RecheckErrorV2(f"{solve_result.verdict} 结论缺少待复核的候选线序文件/对象")
        if candidate.snapshot_id != workspace.snapshot_id or candidate.harness_id != primary.harness_id:
            raise RecheckErrorV2("候选线序 snapshot_id 或 harness_id 与工作区/求解结论不符")
        if candidate != primary.candidate or candidate.source_order_id != order.order_id:
            raise RecheckErrorV2("候选线序、动作或来源工单与求解结论不符")
        if solve_result.verdict != primary.verdict or primary.rank != 1 or solve_result.unsat_certificate:
            raise RecheckErrorV2("顶层判定与主方案冲突")
        if candidate.topology.harness_id != primary.harness_id or (
            order.candidate_harnesses and primary.harness_id not in order.candidate_harnesses
        ):
            raise RecheckErrorV2("主方案线束与候选拓扑或库存范围不符")
        if primary.harness_id not in workspace.inventory_map():
            raise RecheckErrorV2("候选线束不存在于工作区")

        stock = workspace.get_harness(primary.harness_id)
        moves_verified, cost_verified = _rc_verify_moves_locks_cost(
            workspace, order, stock, candidate.topology, required_targets,
            primary.moved_terminals, primary.total_cost, primary.verdict,
        )

        # Independent Union-Find circuit simulation on all required targets (supports Y-branch!).
        sim_cache = {}
        by_end_req: dict[str, list[TargetSpec]] = defaultdict(list)
        for t in required_targets:
            by_end_req[t.end_id].append(t)

        all_findings: list[CompatibilityFinding] = []
        total_merged = 0
        if len(by_end_req) <= 1:
            for t in required_targets:
                host_b = t.host_board_id or order.host_board_id
                host_c = t.host_connector_ref or order.host_connector_ref
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                mc, fds = _rc_simulate_assembly(
                    workspace, host_b, host_c, order.host_end_id,
                    {t.end_id: tc}, candidate.topology, report_board_id=t.board_id, _sim_cache=sim_cache,
                )
                total_merged += mc
                all_findings.extend(fds)
        else:
            mc, fds, overflow = _rc_verify_y_branch_combos(
                workspace, order, by_end_req, candidate.topology, max_combos=max_y_branch_combos
            )
            if overflow is not None:
                return RecheckProofV2(
                    passed=False,
                    snapshot_id=workspace.snapshot_id,
                    verdict="NEEDS_CONFIRMATION",
                    candidate_sha256=cand_sha,
                    candidate_bytes=cand_bytes,
                    moves_verified=moves_verified,
                    cost_verified=cost_verified,
                    proof_scope="failed",
                    detail=(
                        f"Y 分支多端必选目标笛卡尔积组合数 {overflow} 超过独立复核上限 "
                        f"{max_y_branch_combos}，已显式降级为 NEEDS_CONFIRMATION（未静默跳过跨分支验证）"
                    ),
                )
            total_merged += mc
            all_findings.extend(fds)

        s0 = sum(1 for f in all_findings if f.severity == "S0")
        s1 = sum(1 for f in all_findings if f.severity == "S1")
        s2 = sum(1 for f in all_findings if f.severity == "S2")
        s3 = sum(1 for f in all_findings if f.severity == "S3")
        if all_findings:
            raise RecheckErrorV2(
                f"独立并查集安全审计拦截非法放行 (S0={s0}, S1={s1}, S2={s2}, S3={s3}): "
                + "；".join(f"{f.severity}/{f.code}: {f.message}" for f in all_findings[:3])
            )

        _rc_verify_action_list(stock, candidate, primary, order)
        _rc_verify_solver_level_and_scope(order, stock, required_targets, solve_result)
        dual_verified: bool | None = None
        if solve_result.solver_level == "L1" and solve_result.optimality_proven and primary.dual_certificate is None:
            raise OptimalityRefutedError("L1 最优性声明缺少对偶证书")
        if primary.dual_certificate is not None:
            dual_verified = _rc_verify_dual_certificate(
                workspace, order, stock, candidate.topology, required_targets, primary.dual_certificate
            )
        elif solve_result.optimality_proven:
            _rc_refute_false_optimality(workspace, order, stock, required_targets, primary)

        before_hazards = []
        after_hazards = []
        for t in order.targets:
            host_b = t.host_board_id or order.host_board_id
            host_c = t.host_connector_ref or order.host_connector_ref
            tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
            _, f_b = _rc_simulate_assembly(
                workspace, host_b, host_c, order.host_end_id,
                {t.end_id: tc}, stock, report_board_id=t.board_id, _sim_cache=sim_cache,
            )
            sb = _rc_max_sev(f_b)
            before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                   len(f_b) == 0, sb, _rc_hazard_class(sb), tuple(f_b)))
            _, f_a = _rc_simulate_assembly(
                workspace, host_b, host_c, order.host_end_id,
                {t.end_id: tc}, candidate.topology, report_board_id=t.board_id, _sim_cache=sim_cache,
            )
            sa = _rc_max_sev(f_a)
            after_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "after",
                                                  len(f_a) == 0, sa, _rc_hazard_class(sa), tuple(f_a)))

        before_hazards = _rc_merge_joint_hazards(
            before_hazards, _rc_joint_y_hazard_findings(workspace, order, stock)
        )
        after_hazards = _rc_merge_joint_hazards(
            after_hazards, _rc_joint_y_hazard_findings(workspace, order, candidate.topology)
        )

        matrix_boards = _rc_verify_matrix(workspace, order, stock, solve_result, _sim_cache=sim_cache)
        _verify_hazard_summaries(solve_result, stock, before_hazards, after_hazards)
        _rc_verify_solution_fields(order, stock, primary, matrix_boards=matrix_boards)
        _rc_verify_secondary_solutions(
            workspace, order, required_targets, solve_result, max_y_branch_combos=max_y_branch_combos,
        )
        optimality_verified, proof_scope = _rc_compute_optimality_status(workspace, order, primary, dual_verified)

        return RecheckProofV2(
            passed=True,
            snapshot_id=workspace.snapshot_id,
            verdict=primary.verdict,
            candidate_sha256=cand_sha,
            candidate_bytes=cand_bytes,
            merged_net_count=total_merged,
            s0_findings_count=s0,
            s1_findings_count=s1,
            s2_findings_count=s2,
            s3_findings_count=s3,
            findings=(),
            dual_verified=dual_verified,
            hall_verified=None,
            moves_verified=moves_verified,
            cost_verified=cost_verified,
            matrix_verified=True,
            before_hazards=tuple(before_hazards),
            after_hazards=tuple(after_hazards),
            feasibility_verified=True,
            optimality_verified=optimality_verified,
            proof_scope=proof_scope,
            detail="候选身份、动作、锁孔、代价、必选装配和矩阵复核通过。"
                   + ("已独立验证匹配对偶证书。" if dual_verified else "未独立验证全局最优性。"),
        )
    except OptimalityRefutedError as exc:
        return _fail(str(exc), optimality_verified=False)
    except RecheckErrorV2 as exc:
        return _fail(str(exc))
