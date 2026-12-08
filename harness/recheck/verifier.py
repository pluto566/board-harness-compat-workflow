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
from .certificates import (
    _rc_verify_dual_certificate,
    _rc_verify_hall_witness,
    _rc_verify_moves_locks_cost,
)
from .circuit import _rc_simulate_assembly
from .matrix_check import (
    DEFAULT_MAX_Y_BRANCH_COMBOS,
    _rc_resolve_matrix_slot,
    _rc_verify_y_branch_combos,
)
from .rules import RecheckErrorV2, _rc_hazard_class, _rc_max_sev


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
                        parked=bool(t.get("parked", False)),
                    )
                    for t in c["terminals"]
                ),
                awg=c.get("awg", 22),
                rated_current_ma=c.get("rated_current_ma", 3000),
                length_mm=c.get("length_mm", 200),
                twisted_pair_group=c.get("twisted_pair_group"),
                shield_of=c.get("shield_of"),
                repin_cost_weight=c.get("repin_cost_weight", 100),
                wire_color=c.get("wire_color", ""),
                signal_hint=c.get("signal_hint", ""),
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


def _rc_joint_y_hazard_findings(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    topology: HarnessTopologyV2,
) -> list[CompatibilityFinding]:
    """Independently simulate all distinct Y-branch ends together instead of one at a time."""
    by_end: dict[str, TargetSpec] = {}
    for t in order.targets:
        by_end.setdefault(t.end_id, t)
    if len(by_end) <= 1:
        return []
    conns = {
        eid: workspace.get_board(t.board_id).get_connector(t.connector_ref)
        for eid, t in by_end.items()
    }
    label = "+".join(f"{eid}:{t.board_id}.{t.connector_ref}" for eid, t in sorted(by_end.items()))
    _, findings = _rc_simulate_assembly(
        workspace,
        order.host_board_id,
        order.host_connector_ref,
        order.host_end_id,
        conns,
        topology,
        report_board_id=label,
    )
    return findings


def _rc_merge_joint_hazards(
    assessments: Sequence[HazardAssessment],
    joint_findings: Sequence[CompatibilityFinding],
) -> list[HazardAssessment]:
    """Attach joint Y-branch findings to every per-target hazard record and recompute severity."""
    if not joint_findings:
        return list(assessments)
    merged: list[HazardAssessment] = []
    for a in assessments:
        findings = tuple(a.findings) + tuple(f for f in joint_findings if f not in a.findings)
        sev = _rc_max_sev(findings)
        merged.append(
            HazardAssessment(
                a.board_id, a.connector_ref, a.harness_id, a.state,
                False, sev, _rc_hazard_class(sev), findings,
            )
        )
    return merged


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
            **kwargs,
        )

    try:
        if solve_result.snapshot_id != workspace.snapshot_id:
            raise RecheckErrorV2("求解结果 snapshot_id 与当前工作区快照不符")

        required_targets = tuple(t for t in order.targets if t.requirement == "required")
        if solve_result.verdict == "NEEDS_CONFIRMATION":
            if candidate_path_or_obj is not None or solve_result.solutions:
                raise RecheckErrorV2("NEEDS_CONFIRMATION 结论不得携带候选线序")
            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="NEEDS_CONFIRMATION",
                detail="待确认工单无候选线序，阻断状态复核通过",
            )

        if solve_result.verdict == "UNSAT":
            if candidate_path_or_obj is not None or solve_result.solutions:
                raise RecheckErrorV2("UNSAT 结论不得输出候选线序或可行解")
            stock_id = order.candidate_harnesses[0] if order.candidate_harnesses else workspace.inventory[0].harness_id
            stock = workspace.get_harness(stock_id)
            before_hazards: list[HazardAssessment] = []
            for t in order.targets:
                host_b = t.host_board_id or order.host_board_id
                host_c = t.host_connector_ref or order.host_connector_ref
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, host_b, host_c, order.host_end_id,
                    {t.end_id: tc}, stock, report_board_id=t.board_id,
                )
                sev = _rc_max_sev(fds)
                before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                       len(fds) == 0, sev, _rc_hazard_class(sev), tuple(fds)))
            before_hazards = _rc_merge_joint_hazards(
                before_hazards, _rc_joint_y_hazard_findings(workspace, order, stock)
            )

            hall_verified: bool | None = None
            cert = solve_result.unsat_certificate
            if cert is not None and cert.hall_witnesses:
                for hw in cert.hall_witnesses:
                    _rc_verify_hall_witness(workspace, order, stock, hw)
                hall_verified = True
            elif cert is not None and cert.stage == "SOFT_POLICY":
                req_keys = {(t.board_id, t.connector_ref) for t in required_targets}
                all_before_ok = all(h.compatible for h in before_hazards if (h.board_id, h.connector_ref) in req_keys)
                stock_empty_lock_bad = any(
                    not term.parked and term.cavity_id in order.empty_locks_for_end(term.end_id)
                    for cond in stock.conductors for term in cond.terminals
                )
                if all_before_ok and not stock_empty_lock_bad:
                    raise RecheckErrorV2("虚假 UNSAT 被拦截: 原库存线束经独立并查集仿真已直接兼容全部必选目标")

            mat_ok = True
            consumed_unsat: set[int] = set()
            for cell in solve_result.matrix:
                h_cell = workspace.get_harness(cell.harness_id)
                h_ref, t_ref, t_end = _rc_resolve_matrix_slot(workspace, order, h_cell, cell, consumed_unsat)
                t_conn = workspace.get_board(cell.target_board_id).get_connector(t_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, cell.host_board_id, h_ref, order.host_end_id,
                    {t_end: t_conn}, h_cell, report_board_id=cell.target_board_id,
                )
                if (len(fds) == 0) != cell.before_compatible:
                    raise RecheckErrorV2(f"矩阵复核失败: {cell.target_board_id}.{t_ref} before_compatible 不一致")

            return RecheckProofV2(
                passed=True,
                snapshot_id=workspace.snapshot_id,
                verdict="UNSAT",
                hall_verified=hall_verified,
                matrix_verified=mat_ok,
                before_hazards=tuple(before_hazards),
                detail="UNSAT 结论与不可行证书独立复核通过",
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
        if candidate.topology != primary.candidate.topology:
            raise RecheckErrorV2("落盘候选线序拓扑与求解器宣称方案不一致")

        stock = workspace.get_harness(primary.harness_id)
        moves_verified, cost_verified = _rc_verify_moves_locks_cost(
            workspace, order, stock, candidate.topology, required_targets,
            primary.moved_terminals, primary.total_cost, primary.verdict,
        )

        # Independent Union-Find circuit simulation on all required targets (supports Y-branch!).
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
                    {t.end_id: tc}, candidate.topology, report_board_id=t.board_id,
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

        dual_verified: bool | None = None
        if primary.dual_certificate is not None:
            dual_verified = _rc_verify_dual_certificate(
                workspace, order, stock, candidate.topology, required_targets, primary.dual_certificate
            )

        before_hazards = []
        after_hazards = []
        for t in order.targets:
            host_b = t.host_board_id or order.host_board_id
            host_c = t.host_connector_ref or order.host_connector_ref
            tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
            _, f_b = _rc_simulate_assembly(
                workspace, host_b, host_c, order.host_end_id,
                {t.end_id: tc}, stock, report_board_id=t.board_id,
            )
            sb = _rc_max_sev(f_b)
            before_hazards.append(HazardAssessment(t.board_id, t.connector_ref, stock.harness_id, "before",
                                                   len(f_b) == 0, sb, _rc_hazard_class(sb), tuple(f_b)))
            _, f_a = _rc_simulate_assembly(
                workspace, host_b, host_c, order.host_end_id,
                {t.end_id: tc}, candidate.topology, report_board_id=t.board_id,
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

        consumed_matrix: set[int] = set()
        for cell in solve_result.matrix:
            h_before = workspace.get_harness(cell.harness_id)
            h_ref, t_ref, t_end = _rc_resolve_matrix_slot(workspace, order, h_before, cell, consumed_matrix)
            tc = workspace.get_board(cell.target_board_id).get_connector(t_ref)
            _, fb = _rc_simulate_assembly(
                workspace, cell.host_board_id, h_ref, order.host_end_id,
                {t_end: tc}, h_before, report_board_id=cell.target_board_id,
            )
            after_topo = candidate.topology if cell.harness_id == primary.harness_id else h_before
            _, fa = _rc_simulate_assembly(
                workspace, cell.host_board_id, h_ref, order.host_end_id,
                {t_end: tc}, after_topo, report_board_id=cell.target_board_id,
            )
            if (len(fb) == 0) != cell.before_compatible or (len(fa) == 0) != cell.after_compatible:
                raise RecheckErrorV2(f"矩阵复核失败: {cell.target_board_id}.{t_ref} 兼容状态与独立仿真不符")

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
            detail="候选线序重读、并查集安全红线仿真、锁孔代价重算与对偶证书独立复核全部通过",
        )
    except RecheckErrorV2 as exc:
        return _fail(str(exc))
