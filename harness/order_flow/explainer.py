"""Deterministic engineering summary renderer and grounded Explain-Only LLM wrapper."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..evidence.continuity import topology_continuity_status, workspace_continuity_status
from ..providers import (
    CassetteCache,
    ExtractionProvider,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    ReservationLedger,
)

EXPLANATION_SCHEMA_VERSION = "engineering-explanation/2"

EXPLANATION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "key_points": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "referenced_verdict": {"type": "string", "enum": ["PASS", "REPIN", "UNSAT", "NEEDS_CONFIRMATION"]},
        "referenced_moved_terminals": {"type": ["integer", "null"], "minimum": 0},
        "referenced_cavities": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "referenced_conductors": {"type": "array", "items": {"type": "string", "minLength": 1}},
    },
    "required": [
        "summary",
        "key_points",
        "referenced_verdict",
        "referenced_moved_terminals",
        "referenced_cavities",
        "referenced_conductors",
    ],
    "additionalProperties": False,
}

_PASS_CLAIM_RE = re.compile(r"(?:\bPASS\b|直接复用|无需改针|完全兼容|可以放行|审核通过)")
_REPIN_CLAIM_RE = re.compile(r"(?:\bREPIN\b|改针方案可行|退针后兼容)")
_UNSAT_CLAIM_RE = re.compile(r"(?:\bUNSAT\b|无可行解|无解|不可满足)")
_MOVED_NUM_RE = re.compile(r"(?:移动|动|退|改)\s*([0-9]+)\s*(?:个)?\s*(?:端子|针)")
_WIRE_TOKEN_RE = re.compile(r"\b(H[0-9]+-[A-Za-z0-9_]+)\b")
_NO_HAZARD_RE = re.compile(r"(?:无安全风险|无烧板风险|无隐患|绝对安全|零风险)")


@dataclass(frozen=True)
class ExplanationResult:
    """Only model references are verified. Delivered engineering text is deterministic."""

    text: str
    mode: str  # "deterministic" | "llm_verified" | "deterministic_fallback"
    verified: bool
    fallback_reason: str | None
    checks: dict[str, Any]
    provider_response: ProviderResponse | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "mode": self.mode,
            "verified": self.verified,
            "fallback_reason": self.fallback_reason,
            "checks": self.checks,
        }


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


def _known_workspace_cavities(workspace: WorkspaceEvidenceV2) -> set[str]:
    cavs: set[str] = set()
    for spec in workspace.connectors:
        cavs.update(spec.cavity_ids())
    for board in workspace.boards:
        for conn in board.connectors:
            for pin in conn.pins:
                cavs.add(pin.cavity_id)
                cavs.add(f"A{pin.cavity_id}")
                cavs.add(f"B{pin.cavity_id}")
    return cavs


def _known_conductors(workspace: WorkspaceEvidenceV2, solve_result: SolveResultV2) -> set[str]:
    wires: set[str] = set()
    for h in workspace.inventory:
        for c in h.conductors:
            wires.add(c.conductor_id)
    for sol in solve_result.solutions:
        for c in sol.candidate.topology.conductors:
            wires.add(c.conductor_id)
    return wires


def verify_explanation_grounding(
    llm_payload: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Check structured references and reject obvious contradictions in non-authoritative prose."""
    failures: list[str] = []
    checks: dict[str, Any] = {}

    required_keys = set(EXPLANATION_JSON_SCHEMA["required"])
    if not isinstance(llm_payload, dict) or set(llm_payload) != required_keys:
        return False, ["INVALID_EXPLANATION_SCHEMA"], {"schema_ok": False}
    if not isinstance(llm_payload["summary"], str) or not llm_payload["summary"].strip() or any(
        not isinstance(llm_payload[key], list) or any(not isinstance(s, str) or not s.strip() for s in llm_payload[key])
        for key in ("key_points", "referenced_cavities", "referenced_conductors")
    ):
        return False, ["INVALID_EXPLANATION_SCHEMA"], {"schema_ok": False}
    checks.update(schema_ok=True, verification_scope="structured_references_only", prose_verified=False)
    if (not recheck_proof or not recheck_proof.passed or recheck_proof.verdict != solve_result.verdict
            or recheck_proof.snapshot_id != workspace.snapshot_id or solve_result.snapshot_id != workspace.snapshot_id
            or solve_result.order_id != order.order_id):
        failures.append("MISSING_OR_MISMATCHED_RECHECK")

    actual_verdict = solve_result.verdict
    sol = solve_result.primary_solution
    actual_moved = sol.moved_terminals if (sol is not None and actual_verdict in ("PASS", "REPIN")) else None

    # 1. Verdict consistency (structured + prose contradiction check).
    ref_verdict = llm_payload["referenced_verdict"]
    prose = llm_payload["summary"] + "\n" + "\n".join(llm_payload["key_points"])
    verdict_ok = ref_verdict == actual_verdict
    if actual_verdict != "PASS" and _PASS_CLAIM_RE.search(prose):
        verdict_ok = False
    if actual_verdict != "REPIN" and _REPIN_CLAIM_RE.search(prose):
        verdict_ok = False
    if actual_verdict in ("PASS", "REPIN") and _UNSAT_CLAIM_RE.search(prose):
        verdict_ok = False
    checks["verdict_consistent"] = verdict_ok
    if not verdict_ok:
        failures.append(f"VERDICT_HALLUCINATION: expected {actual_verdict}, got {ref_verdict!r} or contradictory prose")

    # 2. Moved terminals consistency (structured + explicit numbers in prose).
    ref_moved = llm_payload["referenced_moved_terminals"]
    moved_ok = type(ref_moved) is type(actual_moved) and ref_moved == actual_moved
    if actual_moved is not None:
        for m in _MOVED_NUM_RE.finditer(prose):
            mentioned = int(m.group(1))
            if mentioned != actual_moved:
                moved_ok = False
                break
    checks["moved_terminals_consistent"] = moved_ok
    if not moved_ok:
        failures.append(f"MOVED_COUNT_MISMATCH: expected {actual_moved}, got {ref_moved!r} or inconsistent prose count")

    # 3. Cavity references exist in verified workspace.
    known_cavs = _known_workspace_cavities(workspace)
    bad_cavs = [c for c in llm_payload["referenced_cavities"] if str(c).strip() not in known_cavs]
    checks["cavities_valid"] = not bad_cavs
    if bad_cavs:
        failures.append(f"UNKNOWN_CAVITY_REFERENCE: {bad_cavs}")

    # 4. Conductor references exist in workspace / candidate topology.
    known_wires = _known_conductors(workspace, solve_result)
    prose_wires = set(_WIRE_TOKEN_RE.findall(prose))
    all_wires = set(llm_payload["referenced_conductors"]) | prose_wires
    bad_wires = sorted(w for w in all_wires if w not in known_wires)
    checks["conductors_valid"] = not bad_wires
    if bad_wires:
        failures.append(f"UNKNOWN_CONDUCTOR_REFERENCE: {bad_wires}")

    # 5. S0 hazard non-suppression check.
    s0_count = (
        recheck_proof.s0_findings_count
        if recheck_proof is not None
        else sum(1 for h in (*solve_result.before_hazards, *solve_result.after_hazards) if h.max_severity == "S0")
    )
    hazard_ok = not (s0_count > 0 and _NO_HAZARD_RE.search(prose))
    checks["s0_hazards_preserved"] = hazard_ok
    if not hazard_ok:
        failures.append("S0_HAZARD_SUPPRESSED: prose claimed no safety risk despite verified S0 hazards")

    return len(failures) == 0, failures, checks


def explain_with_llm(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    provider: ExtractionProvider,
    *,
    recheck_proof: RecheckProofV2 | None = None,
    ledger: ReservationLedger | None = None,
    cache: CassetteCache | None = None,
    live: bool = False,
) -> ExplanationResult:
    """Generate an Explain-Only summary via LLM, falling back to deterministic template on any drift."""
    fallback_text = render_engineering_summary(workspace, order, solve_result, recheck_proof)
    sol = solve_result.primary_solution
    proof_payload: dict[str, Any] = {
        "order_id": order.order_id,
        "verdict": solve_result.verdict,
        "recheck_passed": recheck_proof.passed if recheck_proof is not None else None,
        "harness_id": sol.harness_id if sol is not None else None,
        "moved_terminals": sol.moved_terminals if sol is not None else None,
        "total_cost": sol.total_cost if sol is not None else None,
        "moves": [m.to_dict() for m in sol.moves] if sol is not None else [],
        "unsat": solve_result.unsat_certificate.to_dict() if solve_result.unsat_certificate else None,
        "before_hazards": [h.to_dict() for h in solve_result.before_hazards if h.max_severity in ("S0", "S1")],
        "after_hazards": [h.to_dict() for h in solve_result.after_hazards if h.max_severity in ("S0", "S1")],
    }
    request = ProviderRequest(
        system_prompt=(
            "你是硬件线束审查结果的只读解释器。仅基于输入的确定性求解证明 JSON 生成简洁中文工程摘要，"
            "严禁修改 verdict、孔号、导线号或动针数，严禁弱化或隐瞒 S0 安全危害。严格按 JSON Schema 输出。"
        ),
        user_payload=proof_payload,
        schema_name="engineering_explanation_v2",
        schema_version=EXPLANATION_SCHEMA_VERSION,
        json_schema=EXPLANATION_JSON_SCHEMA,
        bypass_cache=live,
    )
    try:
        resp = provider.extract(request, ledger=ledger, cache=cache, live=live)
    except ProviderErrorV2 as exc:
        return ExplanationResult(
            text=fallback_text,
            mode="deterministic_fallback",
            verified=False,
            fallback_reason=f"PROVIDER_ERROR:{exc.code}",
            checks={"provider_ok": False},
            provider_response=None,
        )

    ok, failures, checks = verify_explanation_grounding(
        resp.parsed_json, workspace, order, solve_result, recheck_proof
    )
    if not ok:
        return ExplanationResult(
            text=fallback_text,
            mode="deterministic_fallback",
            verified=False,
            fallback_reason="; ".join(failures),
            checks=checks,
            provider_response=resp,
        )
    # Keep the legacy mode as a reference-check result only. Never deliver free prose as proof.
    rendered = fallback_text + "\n\n模型的结构化引用已核对。上面的工程结论和动作由程序按复核结果生成。"
    return ExplanationResult(
        text=rendered,
        mode="llm_verified",
        verified=True,
        fallback_reason=None,
        checks=checks,
        provider_response=resp,
    )
