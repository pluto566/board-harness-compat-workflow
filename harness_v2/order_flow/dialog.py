"""Stateful, branchable, patch-capable V2 dialog engine with immutable audit chains and What-if."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import (
    IssueV2,
    atomic_write_bytes,
    atomic_write_json,
    directory_lock,
    json_bytes,
    manifest_id,
    sha256_bytes,
    strict_json_object,
    utc_now_iso,
    write_new_bytes,
)
from ..providers import CassetteCache, ExtractionProvider, ReservationLedger, SecretScrubber
from .audit import (
    AuditReport,
    apply_operations_to_state,
    audit_draft_v2,
    draft_to_state,
    extract_rules_v2,
    extract_with_provider,
)
from .clarify import ClarificationChecklist, build_clarification_checklist
from .schema import SCHEMA_DIALOG_REVISION_V2, VALID_PATCH_OPS, build_work_order_v2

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
    """Audit-only source digest of order_flow modules (does NOT gate replay compatibility)."""
    pkg_dir = Path(__file__).resolve().parent
    files = sorted(pkg_dir.glob("*.py"))
    return manifest_id({p.name: sha256_bytes(p.read_bytes().replace(b"\r\n", b"\n")) for p in files})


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
    # Verify parent hash integrity for every revision in the tree.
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


class DialogSessionV2:
    """Stateful, branchable immutable revision ledger for V2 work-order review."""

    def __init__(
        self,
        orders_root: Path,
        *,
        stale_lock_seconds: float = 300.0,
        scrubber: SecretScrubber | None = None,
    ) -> None:
        self.orders_root = Path(orders_root)
        self.stale_lock_seconds = stale_lock_seconds
        self.scrubber = scrubber or SecretScrubber(include_env=True)

    def _validate_order_id(self, order_id: str) -> Path:
        if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
            raise DialogV2Error("工单编号须由字母开头，仅含字母/数字/下划线/连字符（<=64位）")
        return self.orders_root / order_id

    def _publish_revision(
        self,
        order_root: Path,
        record: dict[str, Any],
        *,
        candidate_bytes: bytes | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        rev_dir = order_root / record["revision_id"]
        if rev_dir.exists():
            raise DialogV2Error(f"修订目录已存在: {rev_dir}")
        rev_dir.mkdir(parents=True, exist_ok=False)
        if candidate_bytes is not None:
            write_new_bytes(rev_dir / "candidate.json", candidate_bytes)
        final_rec = dict(record)
        final_rec["created_at"] = utc_now_iso()
        final_rec["digest"] = manifest_id(final_rec)
        write_new_bytes(rev_dir / "revision.json", json_bytes(final_rec))
        return rev_dir, final_rec

    def _process_turn_inputs(
        self,
        *,
        order_id: str,
        workspace: WorkspaceEvidenceV2,
        base_state: dict[str, Any],
        prior_turns: list[str] | tuple[str, ...] = (),
        text: str | None,
        patches: tuple[PatchOp, ...] | list[PatchOp],
        extractor: str,
        provider: ExtractionProvider | None,
        draft_override: dict[str, Any] | None,
        ledger: ReservationLedger | None,
        cache: CassetteCache | None,
        live: bool,
    ) -> tuple[dict[str, Any], WorkOrderV2 | None, ClarificationChecklist, AuditReport | None, dict[str, Any] | None, str]:
        has_text = isinstance(text, str) and bool(text.strip())
        has_patches = bool(patches)
        if not has_text and not has_patches:
            raise DialogV2Error("需要提供自然语言文本 text 或结构化补丁 patches（至少其一）")
        input_mode = "hybrid" if (has_text and has_patches) else ("nl" if has_text else "structured_patch")

        state = copy.deepcopy(base_state)
        audit_report: AuditReport | None = None
        provider_receipt: dict[str, Any] | None = None

        if has_text:
            assert text is not None
            if self.scrubber.contains_secret(text):
                raise DialogV2Error("输入文本疑似包含 API 凭据或敏感令牌，请移除后再提交")
            clean_text = text.strip()
            if draft_override is not None:
                raw_draft = draft_override
                provider_receipt = {"source": "saved-draft", "attempted": False}
            elif extractor == "rule":
                raw_draft = extract_rules_v2([clean_text], workspace)
            elif extractor == "model":
                if provider is None:
                    raise DialogV2Error("extractor='model' 需要传入 provider 实例或 draft_override")
                raw_draft, resp = extract_with_provider(
                    [clean_text],
                    workspace,
                    provider,
                    prior_state=base_state if any(v for k, v in base_state.items() if k != "uncertainties") else None,
                    ledger=ledger,
                    cache=cache,
                    live=live,
                )
                provider_receipt = resp.receipt
            elif extractor == "structured":
                raise DialogV2Error("extractor='structured' 不接受自然语言文本，请使用 rule/model 或仅传 patches")
            else:
                raise DialogV2Error(f"不支持的 extractor: {extractor!r}")

            audit_report = audit_draft_v2(raw_draft, [clean_text], workspace, rule_comparison=(extractor == "model"))
            state, op_issues = draft_to_state(audit_report.draft, base_state=state)
            if op_issues:
                # Propagate patch op errors through checklist alongside audit findings.
                pass
        else:
            op_issues = []

        patch_dicts = [p.to_dict() for p in patches]
        if patch_dicts:
            state, patch_issues = apply_operations_to_state(state, patch_dicts)
            op_issues = [*op_issues, *patch_issues]

        # Build unified checklist (combines audit findings, op errors, and domain checks).
        combined_turns = [*prior_turns, text.strip()] if has_text else list(prior_turns)
        order, checklist, final_state = build_clarification_checklist(
            state,
            workspace,
            order_id=order_id,
            audit_report=audit_report,
            raw_text="\n".join(combined_turns),
        )
        if op_issues:
            # Re-check if any patch-level safety/format error occurred; inject directly.
            existing_codes = {(q.code, q.prompt) for q in checklist.questions}
            extra_questions = list(checklist.questions)
            for iss in op_issues:
                if (iss.code, iss.detail) not in existing_codes:
                    from .clarify import ClarificationQuestion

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
            if len(extra_questions) != len(checklist.questions):
                checklist = ClarificationChecklist(
                    order_id=order_id,
                    snapshot_id=workspace.snapshot_id,
                    questions=tuple(extra_questions),
                    is_complete=False,
                    blocking_count=len(extra_questions),
                    summary=f"工单 {order_id} 存在 {len(extra_questions)} 项待确认/阻断项。",
                )
                order = None

        return final_state, order, checklist, audit_report, provider_receipt, input_mode

    def start(
        self,
        order_id: str,
        workspace: WorkspaceEvidenceV2,
        *,
        text: str | None = None,
        patches: tuple[PatchOp, ...] | list[PatchOp] = (),
        extractor: str = "rule",
        provider: ExtractionProvider | None = None,
        draft_override: dict[str, Any] | None = None,
        ledger: ReservationLedger | None = None,
        cache: CassetteCache | None = None,
        live: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        order_root = self._validate_order_id(order_id)
        if isinstance(text, str) and self.scrubber.contains_secret(text):
            raise DialogV2Error("输入文本疑似包含 API 凭据或敏感令牌，请移除后再提交")
        with directory_lock(order_root, stale_after_seconds=self.stale_lock_seconds, owner="dialog-v2:start"):
            revs = _load_all_revisions(order_root)
            if revs:
                raise DialogV2Error(f"工单 {order_id} 已存在修订，请使用 resume 续写或分叉")
            state, order, checklist, audit_rep, receipt, input_mode = self._process_turn_inputs(
                order_id=order_id,
                workspace=workspace,
                base_state=_empty_state(),
                text=text,
                patches=patches,
                extractor=extractor,
                provider=provider,
                draft_override=draft_override,
                ledger=ledger,
                cache=cache,
                live=live,
            )
            wo_dict = order.to_dict() if order is not None else None
            conf_digest = (
                compute_confirmation_digest(
                    order_id=order_id,
                    snapshot_id=workspace.snapshot_id,
                    semantics_version=SEMANTICS_VERSION,
                    work_order_dict=wo_dict,
                )
                if wo_dict is not None
                else None
            )
            record = {
                "schema": SCHEMA_DIALOG_REVISION_V2,
                "order_id": order_id,
                "revision_id": "r001",
                "parent_revision": None,
                "parent_digest": None,
                "semantics_version": SEMANTICS_VERSION,
                "build_digest": compute_build_digest(),
                "snapshot_id": workspace.snapshot_id,
                "input_mode": input_mode,
                "extractor": extractor,
                "turns": [text.strip()] if isinstance(text, str) and text.strip() else [],
                "turn_ops": [p.to_dict() for p in patches],
                "constraints_state": state,
                "audit_findings": [f.to_dict() for f in audit_rep.findings] if audit_rep else [],
                "deduplicated_uncertainties": list(audit_rep.deduplicated_uncertainties) if audit_rep else [],
                "checklist": checklist.to_dict(),
                "work_order": wo_dict,
                "confirmation_digest": conf_digest,
                "confirmed_digest": None,
                "provider_receipt": receipt,
                "solve_result": None,
                "recheck_proof": None,
                "verdict": "NEEDS_CONFIRMATION",
                "exit_code": STATUS_EXIT_CODES["NEEDS_CONFIRMATION"],
            }
            return self._publish_revision(order_root, record)

    def resume(
        self,
        order_id: str,
        from_revision: str,
        workspace: WorkspaceEvidenceV2,
        *,
        text: str | None = None,
        patches: tuple[PatchOp, ...] | list[PatchOp] = (),
        extractor: str | None = None,
        provider: ExtractionProvider | None = None,
        draft_override: dict[str, Any] | None = None,
        branch_name: str | None = None,
        ledger: ReservationLedger | None = None,
        cache: CassetteCache | None = None,
        live: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        """Incrementally apply new turn or structured patches onto from_revision without re-extracting old turns."""
        order_root = self._validate_order_id(order_id)
        if isinstance(text, str) and self.scrubber.contains_secret(text):
            raise DialogV2Error("输入文本疑似包含 API 凭据或敏感令牌，请移除后再提交")
        with directory_lock(order_root, stale_after_seconds=self.stale_lock_seconds, owner="dialog-v2:resume"):
            revs = _load_all_revisions(order_root)
            if from_revision not in revs:
                raise DialogV2Error(f"起点修订 {from_revision!r} 不存在")
            previous = revs[from_revision]
            if branch_name is not None:
                if not BRANCH_RE.fullmatch(branch_name):
                    raise DialogV2Error("branch_name 须为 1–32 位字母/数字/下划线")
                rev_id = f"{from_revision.split('-', 1)[0]}-{branch_name}"
                if rev_id in revs:
                    raise DialogV2Error(f"分支修订 {rev_id} 已存在")
            else:
                rev_id = _next_linear_rev_id(revs)

            eff_extractor = extractor or ("structured" if (patches and not text) else previous["extractor"])
            state, order, checklist, audit_rep, receipt, input_mode = self._process_turn_inputs(
                order_id=order_id,
                workspace=workspace,
                base_state=previous["constraints_state"],
                prior_turns=previous["turns"],
                text=text,
                patches=patches,
                extractor=eff_extractor,
                provider=provider,
                draft_override=draft_override,
                ledger=ledger,
                cache=cache,
                live=live,
            )
            turns = list(previous["turns"])
            if isinstance(text, str) and text.strip():
                turns.append(text.strip())
            wo_dict = order.to_dict() if order is not None else None
            conf_digest = (
                compute_confirmation_digest(
                    order_id=order_id,
                    snapshot_id=workspace.snapshot_id,
                    semantics_version=SEMANTICS_VERSION,
                    work_order_dict=wo_dict,
                )
                if wo_dict is not None
                else None
            )
            record = {
                "schema": SCHEMA_DIALOG_REVISION_V2,
                "order_id": order_id,
                "revision_id": rev_id,
                "parent_revision": from_revision,
                "parent_digest": previous["digest"],
                "semantics_version": SEMANTICS_VERSION,
                "build_digest": compute_build_digest(),
                "snapshot_id": workspace.snapshot_id,
                "input_mode": input_mode,
                "extractor": eff_extractor,
                "turns": turns,
                "turn_ops": [p.to_dict() for p in patches],
                "constraints_state": state,
                "audit_findings": [f.to_dict() for f in audit_rep.findings] if audit_rep else [],
                "deduplicated_uncertainties": list(audit_rep.deduplicated_uncertainties) if audit_rep else [],
                "checklist": checklist.to_dict(),
                "work_order": wo_dict,
                "confirmation_digest": conf_digest,
                "confirmed_digest": None,
                "provider_receipt": receipt,
                "solve_result": None,
                "recheck_proof": None,
                "verdict": "NEEDS_CONFIRMATION",
                "exit_code": STATUS_EXIT_CODES["NEEDS_CONFIRMATION"],
            }
            return self._publish_revision(order_root, record)

    def confirm(
        self,
        order_id: str,
        from_revision: str,
        workspace: WorkspaceEvidenceV2,
        *,
        approve_fn: Callable[[str, str], bool] | None = None,
        approve_digest: str | None = None,
        solve_fn: SolveCallback | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        """Confirm a complete revision interactively or via --approve-digest and run solve_fn."""
        order_root = self._validate_order_id(order_id)
        with directory_lock(order_root, stale_after_seconds=self.stale_lock_seconds, owner="dialog-v2:confirm"):
            revs = _load_all_revisions(order_root)
            if from_revision not in revs:
                raise DialogV2Error(f"起点修订 {from_revision!r} 不存在")
            previous = revs[from_revision]
            wanted = previous.get("confirmation_digest")
            if wanted is None or previous.get("confirmed_digest") is not None:
                raise DialogV2Error("当前修订尚未完备或已确认，无法重复确认")
            if previous["snapshot_id"] != workspace.snapshot_id:
                raise DialogV2Error("当前工作区快照与修订快照不一致，请重新核对")
            order, issues = build_work_order_v2(
                previous["constraints_state"],
                workspace,
                order_id=order_id,
                raw_text="\n".join(previous["turns"]),
            )
            if order is None or issues:
                raise DialogV2Error("修订约束在当前快照下不再完备，请先补料")
            wo_dict = order.to_dict()
            recomputed = compute_confirmation_digest(
                order_id=order_id,
                snapshot_id=workspace.snapshot_id,
                semantics_version=SEMANTICS_VERSION,
                work_order_dict=wo_dict,
            )
            if recomputed != wanted:
                raise DialogV2Error("规范化约束摘要已漂移，请重新核对确认")

            if approve_digest is not None:
                if approve_digest.strip() != wanted:
                    raise DialogV2Error(f"--approve-digest 不匹配（预期 {wanted}）")
            elif approve_fn is not None:
                table = render_confirmation_table(previous, workspace)
                if not approve_fn(table, wanted):
                    raise DialogV2Error("人工确认未通过")
            else:
                raise DialogV2Error("确认需要提供 approve_fn 或 approve_digest")

            rev_id = _next_linear_rev_id(revs)
            solve_res: SolveResultV2 | None = None
            proof: RecheckProofV2 | None = None
            candidate_raw: bytes | None = None
            verdict = "PASS"
            if solve_fn is not None:
                solve_res, proof = solve_fn(workspace, order, None)
                verdict = solve_res.verdict
                if solve_res.primary_solution is not None:
                    candidate_raw = json_bytes(solve_res.primary_solution.candidate.to_dict())

            record = {
                "schema": SCHEMA_DIALOG_REVISION_V2,
                "order_id": order_id,
                "revision_id": rev_id,
                "parent_revision": from_revision,
                "parent_digest": previous["digest"],
                "semantics_version": SEMANTICS_VERSION,
                "build_digest": compute_build_digest(),
                "snapshot_id": workspace.snapshot_id,
                "input_mode": "confirmation",
                "extractor": previous["extractor"],
                "turns": list(previous["turns"]),
                "turn_ops": [],
                "constraints_state": copy.deepcopy(previous["constraints_state"]),
                "audit_findings": [],
                "deduplicated_uncertainties": list(previous.get("deduplicated_uncertainties", ())),
                "checklist": previous["checklist"],
                "work_order": wo_dict,
                "confirmation_digest": wanted,
                "confirmed_digest": wanted,
                "provider_receipt": None,
                "solve_result": solve_res.to_dict() if solve_res is not None else None,
                "recheck_proof": proof.to_dict() if proof is not None else None,
                "candidate_sha256": sha256_bytes(candidate_raw) if candidate_raw is not None else None,
                "verdict": verdict,
                "exit_code": STATUS_EXIT_CODES.get(verdict, 1),
            }
            return self._publish_revision(order_root, record, candidate_bytes=candidate_raw)

    def whatif(
        self,
        order_id: str,
        from_revision: str,
        workspace: WorkspaceEvidenceV2,
        scenarios: list[WhatIfScenario] | tuple[WhatIfScenario, ...],
        *,
        solve_fn: SolveCallback | None = None,
        persist_branches: bool = False,
    ) -> WhatIfComparison:
        """Compare hypothetical patch scenarios against from_revision without polluting the formal chain."""
        order_root = self._validate_order_id(order_id)
        revs = _load_all_revisions(order_root)
        if from_revision not in revs:
            raise DialogV2Error(f"起点修订 {from_revision!r} 不存在")
        base_rec = revs[from_revision]
        base_order, base_checklist, _ = build_clarification_checklist(
            base_rec["constraints_state"],
            workspace,
            order_id=order_id,
            raw_text="\n".join(base_rec["turns"]),
        )
        base_solve, base_proof = (solve_fn(workspace, base_order, None) if (solve_fn and base_order) else (None, None))
        base_outcome = _summarize_solve_outcome(base_order, base_checklist, base_solve, base_proof)

        rows: list[dict[str, Any]] = []
        for scen in scenarios:
            if persist_branches:
                _, branch_rec = self.resume(
                    order_id,
                    from_revision,
                    workspace,
                    patches=scen.patches,
                    extractor="structured",
                    branch_name=scen.name,
                )
                scen_state = branch_rec["constraints_state"]
                branch_rev_id = branch_rec["revision_id"]
            else:
                scen_state, patch_issues = apply_operations_to_state(
                    base_rec["constraints_state"], [p.to_dict() for p in scen.patches]
                )
                branch_rev_id = None
                if patch_issues:
                    rows.append({
                        "name": scen.name,
                        "description": scen.description,
                        "branch_revision": None,
                        "patches": [p.to_dict() for p in scen.patches],
                        "outcome": {
                            "verdict": "NEEDS_CONFIRMATION",
                            "question_codes": [i.code for i in patch_issues],
                            "harness_id": None,
                            "moved_terminals": None,
                            "total_cost": None,
                            "s0_hazards": 0,
                            "recheck_passed": None,
                        },
                        "delta_moves": None,
                        "delta_cost": None,
                    })
                    continue

            scen_order, scen_checklist, _ = build_clarification_checklist(
                scen_state,
                workspace,
                order_id=f"{order_id}:{scen.name}",
                raw_text="\n".join(base_rec["turns"]),
            )
            scen_solve, scen_proof = (
                solve_fn(workspace, scen_order, None) if (solve_fn and scen_order) else (None, None)
            )
            outcome = _summarize_solve_outcome(scen_order, scen_checklist, scen_solve, scen_proof)
            delta_moves = (
                outcome["moved_terminals"] - base_outcome["moved_terminals"]
                if outcome["moved_terminals"] is not None and base_outcome["moved_terminals"] is not None
                else None
            )
            delta_cost = (
                outcome["total_cost"] - base_outcome["total_cost"]
                if outcome["total_cost"] is not None and base_outcome["total_cost"] is not None
                else None
            )
            rows.append({
                "name": scen.name,
                "description": scen.description,
                "branch_revision": branch_rev_id,
                "patches": [p.to_dict() for p in scen.patches],
                "outcome": outcome,
                "delta_moves": delta_moves,
                "delta_cost": delta_cost,
            })

        return WhatIfComparison(
            order_id=order_id,
            base_revision=from_revision,
            snapshot_id=workspace.snapshot_id,
            base_outcome=base_outcome,
            scenarios=tuple(rows),
        )

    def replay(
        self,
        revision_dir: Path,
        workspace: WorkspaceEvidenceV2,
        *,
        solve_fn: SolveCallback | None = None,
    ) -> dict[str, Any]:
        """Deterministically verify revision integrity, semantics_version, constraints, and optional candidate."""
        rev_path = Path(revision_dir)
        record = _load_revision_file(rev_path)
        _load_all_revisions(rev_path.parent)
        # Decoupled versioning: gate on semantics_version, NOT build_digest!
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
