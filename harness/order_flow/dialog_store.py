"""Dialog V2 data types, revision-chain storage/verification, digests, and confirmation table rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import (
    IssueV2,
    manifest_id,
    sha256_bytes,
    strict_json_object,
)
from .clarify import ClarificationChecklist, ClarificationQuestion
from .order_builder import build_work_order_v2
from .vocabulary import SCHEMA_DIALOG_REVISION_V2, VALID_PATCH_OPS

SEMANTICS_VERSION = "order-flow-semantics/2.0"
ORDER_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
REV_ID_RE = re.compile(r"r[0-9]{3,}(?:-[A-Za-z0-9_]{1,32})?")
BRANCH_RE = re.compile(r"[A-Za-z0-9_]{1,32}")
STATUS_EXIT_CODES = {"PASS": 0, "REPIN": 0, "UNSAT": 3, "NEEDS_CONFIRMATION": 4}

SolveCallback = Callable[
    [WorkspaceEvidenceV2, WorkOrderV2, Path | None],
    tuple[SolveResultV2, RecheckProofV2 | None],
]


class DialogV2Error(ValueError):
    """Raised when a V2 dialog revision cannot be created, confirmed, or replayed."""


@dataclass(frozen=True)
class PatchOp:
    """Explicit incremental constraint mutation (set|add|remove|relax|resolve_uncertainty)."""

    op: str
    field: str
    value: Any = None
    target_quote: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if self.op not in VALID_PATCH_OPS:
            raise ValueError(f"PatchOp.op 必须属于 {VALID_PATCH_OPS}，收到 {self.op!r}")
        if not isinstance(self.field, str) or not self.field.strip():
            raise ValueError("PatchOp.field 必须为非空字符串")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "field": self.field,
            "value": self.value,
            "target_quote": self.target_quote,
            "note": self.note,
        }


@dataclass(frozen=True)
class WhatIfScenario:
    """Hypothetical constraint adjustment evaluated side-by-side without mutating main chain."""

    name: str
    patches: tuple[PatchOp, ...]
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not BRANCH_RE.fullmatch(self.name):
            raise ValueError("WhatIfScenario.name 须为 1–32 位字母/数字/下划线")


@dataclass(frozen=True)
class WhatIfComparison:
    """Side-by-side comparison of base revision vs hypothetical What-if scenarios."""

    order_id: str
    base_revision: str
    snapshot_id: str
    base_outcome: dict[str, Any]
    scenarios: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "base_revision": self.base_revision,
            "snapshot_id": self.snapshot_id,
            "base_outcome": self.base_outcome,
            "scenarios": list(self.scenarios),
        }


def compute_build_digest() -> str:
    """Audit-only source digest of all order_flow Python modules (does NOT gate replay compatibility)."""
    pkg_dir = Path(__file__).resolve().parent
    files = sorted(pkg_dir.rglob("*.py"), key=lambda p: p.relative_to(pkg_dir).as_posix())
    return manifest_id({
        p.relative_to(pkg_dir).as_posix(): sha256_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
        for p in files
    })


def compute_confirmation_digest(
    *,
    order_id: str,
    snapshot_id: str,
    semantics_version: str,
    work_order_dict: dict[str, Any],
) -> str:
    return manifest_id({
        "order_id": order_id,
        "snapshot_id": snapshot_id,
        "semantics_version": semantics_version,
        "work_order": work_order_dict,
    })


def _load_revision_file(rev_dir: Path) -> dict[str, Any]:
    rev_file = rev_dir / "revision.json"
    if not rev_file.is_file():
        raise DialogV2Error(f"缺少修订文件 {rev_file}")
    rec = strict_json_object(rev_file.read_bytes(), str(rev_file))
    if rec.get("schema") != SCHEMA_DIALOG_REVISION_V2:
        raise DialogV2Error(f"不支持的修订 schema: {rec.get('schema')!r}")
    if rec.get("revision_id") != rev_dir.name or rec.get("order_id") != rev_dir.parent.name:
        raise DialogV2Error(f"修订目录与身份不符: {rev_dir}")
    stated = rec.pop("digest", None)
    if manifest_id(rec) != stated:
        raise DialogV2Error(f"修订摘要校验失败（疑似被篡改）: {rev_dir}")
    rec["digest"] = stated
    return rec


def _load_all_revisions(order_root: Path) -> dict[str, dict[str, Any]]:
    revs: dict[str, dict[str, Any]] = {}
    if not order_root.exists():
        return revs
    for child in sorted(order_root.iterdir(), key=lambda p: p.name):
        if child.is_dir() and REV_ID_RE.fullmatch(child.name):
            revs[child.name] = _load_revision_file(child)
    for rev_id, rec in revs.items():
        parent_id = rec.get("parent_revision")
        parent_digest = rec.get("parent_digest")
        if parent_id is None:
            if parent_digest is not None:
                raise DialogV2Error(f"根修订 {rev_id} 不应含 parent_digest")
        else:
            parent = revs.get(parent_id)
            if parent is None or parent["digest"] != parent_digest:
                raise DialogV2Error(f"修订链断裂: {rev_id} -> {parent_id}")
    return revs


def _next_linear_rev_id(revs: dict[str, dict[str, Any]]) -> str:
    nums = [0]
    for rev_id in revs:
        head = rev_id.split("-", 1)[0]
        if head.startswith("r") and head[1:].isdigit():
            nums.append(int(head[1:]))
    return f"r{max(nums) + 1:03d}"


def render_confirmation_table(record: dict[str, Any], workspace: WorkspaceEvidenceV2) -> str:
    """Render an engineer-readable confirmation table mapping constraints, visual resolutions & safety."""
    wo = record.get("work_order")
    if not wo:
        checklist = record.get("checklist", {})
        return f"工单 {record.get('order_id')} 尚未完备，无法确认。待确认项: {checklist.get('question_codes', [])}"
    lines = [
        f"## 人工确认核对表 — 工单 {record['order_id']} ({record['revision_id']})",
        f"- 快照摘要: `{record['snapshot_id'][:16]}...` | 确认摘要: `{record['confirmation_digest']}`",
        "",
        "| 约束维度 | 规范化值 | 依据/说明 |",
        "| --- | --- | --- |",
        f"| 主板/连接器 | `{wo['host_board_id']}.{wo['host_connector_ref']}` (端 `{wo['host_end_id']}`) | 工作区已核验 |",
        "| 目标子板 | " + ", ".join(f"`{t['board_id']}.{t['connector_ref']}`({t['requirement']})" for t in wo["targets"]) + " | — |",
        f"| 库存策略 | `{wo['inventory_mode']}` -> `{wo['candidate_harnesses']}` | — |",
        f"| 允许改针端别 | `{wo['movable_ends']}` | 空列表表示禁止改针 |",
        f"| 移动端子上限 | `{wo['max_moved']}` (分端: `{wo['max_moved_by_end']}`) | — |",
        f"| 受保护信号(只增不减) | `{wo['protected_signals']}` | 工作区安全红线 |",
    ]
    for idx, lk in enumerate(wo.get("locks", ()), 1):
        if lk["kind"] == "visual":
            lines.append(
                f"| 锁孔 #{idx} (视觉换算) | 端 `{lk['end_id']}` -> 物理孔 **`{lk['resolved_cavity']}`** | "
                f"原话: {lk.get('quote')!r}；证据: `{lk['part_number']}` {lk['face']}/{lk['key_orientation']}/{lk['reference_edge']}#{lk['position']} ({lk['source']}) |"
            )
        elif lk["kind"] in ("physical", "empty"):
            label = "物理锁孔" if lk["kind"] == "physical" else "锁空孔禁插"
            lines.append(
                f"| 锁孔 #{idx} ({label}) | 端 `{lk['end_id']}` 孔 `{lk['cavities']}` | 原话: {lk.get('quote')!r} |"
            )
        else:
            lines.append(
                f"| 锁孔 #{idx} (信号锁) | signals=`{lk['signals']}` nets=`{lk['nets']}` | 原话: {lk.get('quote')!r} |"
            )
    return "\n".join(lines)


def _empty_state() -> dict[str, Any]:
    return {
        "host_board": None,
        "host_connector": None,
        "targets": None,
        "inventory_mode": None,
        "candidate_harnesses": None,
        "movable_ends": None,
        "max_moved": None,
        "max_moved_by_end": [],
        "cost_preferences": None,
        "locks": [],
        "protected_signals_add": [],
        "uncertainties": [],
    }


def _summarize_solve_outcome(
    order: WorkOrderV2 | None,
    checklist: ClarificationChecklist,
    solve_result: SolveResultV2 | None,
    recheck_proof: RecheckProofV2 | None,
) -> dict[str, Any]:
    if order is None or not checklist.is_complete:
        return {
            "verdict": "NEEDS_CONFIRMATION",
            "question_codes": list(checklist.question_codes),
            "harness_id": None,
            "moved_terminals": None,
            "total_cost": None,
            "s0_hazards": 0,
            "recheck_passed": None,
        }
    if solve_result is None:
        return {
            "verdict": "READY_FOR_CONFIRMATION",
            "question_codes": [],
            "harness_id": order.candidate_harnesses[0] if order.candidate_harnesses else None,
            "moved_terminals": None,
            "total_cost": None,
            "s0_hazards": 0,
            "recheck_passed": None,
        }
    sol = solve_result.primary_solution
    s0_count = (
        recheck_proof.s0_findings_count
        if recheck_proof is not None
        else sum(1 for h in (*solve_result.before_hazards, *solve_result.after_hazards) if h.max_severity == "S0")
    )
    return {
        "verdict": solve_result.verdict,
        "question_codes": [],
        "harness_id": sol.harness_id if sol is not None else None,
        "moved_terminals": sol.moved_terminals if sol is not None else None,
        "total_cost": sol.total_cost if sol is not None else None,
        "s0_hazards": s0_count,
        "recheck_passed": recheck_proof.passed if recheck_proof is not None else None,
    }


def _inject_op_issue_questions(
    order_id: str,
    snapshot_id: str,
    order: WorkOrderV2 | None,
    checklist: ClarificationChecklist,
    op_issues: list[IssueV2],
) -> tuple[WorkOrderV2 | None, ClarificationChecklist]:
    if not op_issues:
        return order, checklist
    existing_codes = {(q.code, q.prompt) for q in checklist.questions}
    extra_questions = list(checklist.questions)
    for iss in op_issues:
        if (iss.code, iss.detail) not in existing_codes:
            extra_questions.insert(
                0,
                ClarificationQuestion(
                    question_id=f"Q{len(extra_questions) + 1}",
                    code=iss.code,
                    priority=10 if iss.code == "SAFETY_OVERRIDE_FORBIDDEN" else 25,
                    field="operations",
                    prompt=iss.detail,
                    source=iss.source,
                    allow_free_text=False,
                ),
            )
    if len(extra_questions) == len(checklist.questions):
        return order, checklist
    updated = ClarificationChecklist(
        order_id=order_id,
        snapshot_id=snapshot_id,
        questions=tuple(extra_questions),
        is_complete=False,
        blocking_count=len(extra_questions),
        summary=f"工单 {order_id} 存在 {len(extra_questions)} 项待确认/阻断项。",
    )
    return None, updated


def _build_revision_record(
    *,
    order_id: str,
    revision_id: str,
    parent_revision: str | None,
    parent_digest: str | None,
    build_digest: str,
    snapshot_id: str,
    input_mode: str,
    extractor: str,
    turns: list[str],
    turn_ops: list[dict[str, Any]],
    constraints_state: dict[str, Any],
    audit_findings: list[dict[str, Any]],
    deduplicated_uncertainties: list[dict[str, Any]],
    checklist: dict[str, Any],
    work_order: dict[str, Any] | None,
    confirmation_digest: str | None,
    confirmed_digest: str | None = None,
    provider_receipt: dict[str, Any] | None = None,
    solve_result: dict[str, Any] | None = None,
    recheck_proof: dict[str, Any] | None = None,
    include_candidate_sha: bool = False,
    candidate_sha256: str | None = None,
    verdict: str = "NEEDS_CONFIRMATION",
    exit_code: int | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema": SCHEMA_DIALOG_REVISION_V2,
        "order_id": order_id,
        "revision_id": revision_id,
        "parent_revision": parent_revision,
        "parent_digest": parent_digest,
        "semantics_version": SEMANTICS_VERSION,
        "build_digest": build_digest,
        "snapshot_id": snapshot_id,
        "input_mode": input_mode,
        "extractor": extractor,
        "turns": turns,
        "turn_ops": turn_ops,
        "constraints_state": constraints_state,
        "audit_findings": audit_findings,
        "deduplicated_uncertainties": deduplicated_uncertainties,
        "checklist": checklist,
        "work_order": work_order,
        "confirmation_digest": confirmation_digest,
        "confirmed_digest": confirmed_digest,
        "provider_receipt": provider_receipt,
        "solve_result": solve_result,
        "recheck_proof": recheck_proof,
    }
    if include_candidate_sha:
        record["candidate_sha256"] = candidate_sha256
    record["verdict"] = verdict
    record["exit_code"] = STATUS_EXIT_CODES.get(verdict, 1) if exit_code is None else exit_code
    return record


def _verify_revision_replay(
    revision_dir: Path,
    workspace: WorkspaceEvidenceV2,
    *,
    solve_fn: SolveCallback | None = None,
) -> dict[str, Any]:
    """Deterministically verify revision integrity, semantics_version, constraints, and optional candidate."""
    rev_path = Path(revision_dir)
    record = _load_revision_file(rev_path)
    _load_all_revisions(rev_path.parent)
    if record.get("semantics_version") != SEMANTICS_VERSION:
        raise DialogV2Error(
            f"回放语义版本不兼容: 存档={record.get('semantics_version')!r}, 当前={SEMANTICS_VERSION!r}"
        )
    if record["snapshot_id"] != workspace.snapshot_id:
        raise DialogV2Error("回放工作区快照与原修订不一致")

    order, _ = build_work_order_v2(
        record["constraints_state"],
        workspace,
        order_id=record["order_id"],
        raw_text="\n".join(record.get("turns", ())),
    )
    expected_wo = record.get("work_order")
    if expected_wo is not None:
        if order is None or manifest_id(order.to_dict()) != manifest_id(expected_wo):
            raise DialogV2Error("回放重算的规范化 WorkOrderV2 与原修订不一致")
        recomputed_conf = compute_confirmation_digest(
            order_id=record["order_id"],
            snapshot_id=workspace.snapshot_id,
            semantics_version=SEMANTICS_VERSION,
            work_order_dict=order.to_dict(),
        )
        if recomputed_conf != record.get("confirmation_digest"):
            raise DialogV2Error("回放重算的确认摘要与原修订不一致")
    if record.get("candidate_sha256") is not None:
        cand_file = rev_path / "candidate.json"
        if not cand_file.is_file() or sha256_bytes(cand_file.read_bytes()) != record["candidate_sha256"]:
            raise DialogV2Error("候选线序文件 candidate.json 缺失或摘要不符")
    if record.get("confirmed_digest") is not None and solve_fn is not None and order is not None:
        re_solve, _ = solve_fn(workspace, order, None)
        if record.get("solve_result") is not None and manifest_id(re_solve.to_dict()) != manifest_id(record["solve_result"]):
            raise DialogV2Error("回放求解结果与原确认修订不一致")
    return record
