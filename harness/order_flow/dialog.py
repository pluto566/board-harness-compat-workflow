"""Stateful, branchable, patch-capable V2 dialog engine with immutable audit chains and What-if."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import (
    directory_lock,
    json_bytes,
    manifest_id,
    sha256_bytes,
    utc_now_iso,
    write_new_bytes,
)
from ..providers import CassetteCache, ExtractionProvider, ReservationLedger, SecretScrubber
from .audit import AuditReport, audit_draft_v2
from .clarify import ClarificationChecklist, build_clarification_checklist
from .dialog_store import (
    BRANCH_RE,
    ORDER_ID_RE,
    SEMANTICS_VERSION,
    STATUS_EXIT_CODES,
    DialogV2Error,
    PatchOp,
    SolveCallback,
    WhatIfComparison,
    WhatIfScenario,
    _build_revision_record,
    _empty_state,
    _inject_op_issue_questions,
    _load_all_revisions,
    _next_linear_rev_id,
    _summarize_solve_outcome,
    _verify_revision_replay,
    compute_build_digest,
    compute_confirmation_digest,
    render_confirmation_table,
)
from .extractor_llm import extract_with_provider
from .extractor_rule import extract_rules_v2
from .order_builder import build_work_order_v2
from .state import apply_operations_to_state, draft_to_state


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
        else:
            op_issues = []

        patch_dicts = [p.to_dict() for p in patches]
        if patch_dicts:
            state, patch_issues = apply_operations_to_state(state, patch_dicts)
            op_issues = [*op_issues, *patch_issues]

        combined_turns = [*prior_turns, text.strip()] if has_text else list(prior_turns)
        order, checklist, final_state = build_clarification_checklist(
            state,
            workspace,
            order_id=order_id,
            audit_report=audit_report,
            raw_text="\n".join(combined_turns),
        )
        order, checklist = _inject_op_issue_questions(order_id, workspace.snapshot_id, order, checklist, op_issues)
        return final_state, order, checklist, audit_report, provider_receipt, input_mode

    def _publish_draft_turn(
        self,
        *,
        order_root: Path,
        order_id: str,
        revision_id: str,
        parent_revision: str | None,
        parent_digest: str | None,
        workspace: WorkspaceEvidenceV2,
        base_state: dict[str, Any],
        prior_turns: list[str] | tuple[str, ...],
        text: str | None,
        patches: tuple[PatchOp, ...] | list[PatchOp],
        extractor: str,
        provider: ExtractionProvider | None,
        draft_override: dict[str, Any] | None,
        ledger: ReservationLedger | None,
        cache: CassetteCache | None,
        live: bool,
    ) -> tuple[Path, dict[str, Any]]:
        state, order, checklist, audit_rep, receipt, input_mode = self._process_turn_inputs(
            order_id=order_id, workspace=workspace, base_state=base_state, prior_turns=prior_turns,
            text=text, patches=patches, extractor=extractor, provider=provider,
            draft_override=draft_override, ledger=ledger, cache=cache, live=live,
        )
        turns = list(prior_turns)
        if isinstance(text, str) and text.strip():
            turns.append(text.strip())
        wo_dict = order.to_dict() if order is not None else None
        conf_digest = (
            compute_confirmation_digest(
                order_id=order_id, snapshot_id=workspace.snapshot_id,
                semantics_version=SEMANTICS_VERSION, work_order_dict=wo_dict,
            )
            if wo_dict is not None
            else None
        )
        record = _build_revision_record(
            order_id=order_id, revision_id=revision_id,
            parent_revision=parent_revision, parent_digest=parent_digest,
            build_digest=compute_build_digest(), snapshot_id=workspace.snapshot_id,
            input_mode=input_mode, extractor=extractor, turns=turns,
            turn_ops=[p.to_dict() for p in patches], constraints_state=state,
            audit_findings=[f.to_dict() for f in audit_rep.findings] if audit_rep else [],
            deduplicated_uncertainties=list(audit_rep.deduplicated_uncertainties) if audit_rep else [],
            checklist=checklist.to_dict(), work_order=wo_dict,
            confirmation_digest=conf_digest, provider_receipt=receipt,
        )
        return self._publish_revision(order_root, record)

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
            if _load_all_revisions(order_root):
                raise DialogV2Error(f"工单 {order_id} 已存在修订，请使用 resume 续写或分叉")
            return self._publish_draft_turn(
                order_root=order_root, order_id=order_id, revision_id="r001",
                parent_revision=None, parent_digest=None, workspace=workspace,
                base_state=_empty_state(), prior_turns=(), text=text, patches=patches,
                extractor=extractor, provider=provider, draft_override=draft_override,
                ledger=ledger, cache=cache, live=live,
            )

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
            return self._publish_draft_turn(
                order_root=order_root, order_id=order_id, revision_id=rev_id,
                parent_revision=from_revision, parent_digest=previous["digest"], workspace=workspace,
                base_state=previous["constraints_state"], prior_turns=previous["turns"],
                text=text, patches=patches, extractor=eff_extractor, provider=provider,
                draft_override=draft_override, ledger=ledger, cache=cache, live=live,
            )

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
                previous["constraints_state"], workspace,
                order_id=order_id, raw_text="\n".join(previous["turns"]),
            )
            if order is None or issues:
                raise DialogV2Error("修订约束在当前快照下不再完备，请先补料")
            wo_dict = order.to_dict()
            recomputed = compute_confirmation_digest(
                order_id=order_id, snapshot_id=workspace.snapshot_id,
                semantics_version=SEMANTICS_VERSION, work_order_dict=wo_dict,
            )
            if recomputed != wanted:
                raise DialogV2Error("规范化约束摘要已漂移，请重新核对确认")

            if approve_digest is not None:
                if approve_digest.strip() != wanted:
                    raise DialogV2Error(f"--approve-digest 不匹配（预期 {wanted}）")
            elif approve_fn is not None:
                if not approve_fn(render_confirmation_table(previous, workspace), wanted):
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

            record = _build_revision_record(
                order_id=order_id, revision_id=rev_id,
                parent_revision=from_revision, parent_digest=previous["digest"],
                build_digest=compute_build_digest(), snapshot_id=workspace.snapshot_id,
                input_mode="confirmation", extractor=previous["extractor"],
                turns=list(previous["turns"]), turn_ops=[],
                constraints_state=copy.deepcopy(previous["constraints_state"]),
                audit_findings=[],
                deduplicated_uncertainties=list(previous.get("deduplicated_uncertainties", ())),
                checklist=previous["checklist"], work_order=wo_dict,
                confirmation_digest=wanted, confirmed_digest=wanted,
                solve_result=solve_res.to_dict() if solve_res is not None else None,
                recheck_proof=proof.to_dict() if proof is not None else None,
                include_candidate_sha=True,
                candidate_sha256=sha256_bytes(candidate_raw) if candidate_raw is not None else None,
                verdict=verdict, exit_code=STATUS_EXIT_CODES.get(verdict, 1),
            )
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
            patch_dicts = [p.to_dict() for p in scen.patches]
            if persist_branches:
                _, branch_rec = self.resume(
                    order_id, from_revision, workspace,
                    patches=scen.patches, extractor="structured", branch_name=scen.name,
                )
                scen_state, branch_rev_id = branch_rec["constraints_state"], branch_rec["revision_id"]
            else:
                scen_state, patch_issues = apply_operations_to_state(base_rec["constraints_state"], patch_dicts)
                branch_rev_id = None
                if patch_issues:
                    rows.append({
                        "name": scen.name, "description": scen.description, "branch_revision": None,
                        "patches": patch_dicts,
                        "outcome": {
                            "verdict": "NEEDS_CONFIRMATION", "question_codes": [i.code for i in patch_issues],
                            "harness_id": None, "moved_terminals": None, "total_cost": None,
                            "s0_hazards": 0, "recheck_passed": None,
                        },
                        "delta_moves": None, "delta_cost": None,
                    })
                    continue

            scen_order, scen_checklist, _ = build_clarification_checklist(
                scen_state, workspace, order_id=f"{order_id}:{scen.name}", raw_text="\n".join(base_rec["turns"]),
            )
            scen_solve, scen_proof = solve_fn(workspace, scen_order, None) if (solve_fn and scen_order) else (None, None)
            outcome = _summarize_solve_outcome(scen_order, scen_checklist, scen_solve, scen_proof)
            dm = outcome["moved_terminals"] - base_outcome["moved_terminals"] if (outcome["moved_terminals"] is not None and base_outcome["moved_terminals"] is not None) else None
            dc = outcome["total_cost"] - base_outcome["total_cost"] if (outcome["total_cost"] is not None and base_outcome["total_cost"] is not None) else None
            rows.append({
                "name": scen.name, "description": scen.description, "branch_revision": branch_rev_id,
                "patches": patch_dicts, "outcome": outcome, "delta_moves": dm, "delta_cost": dc,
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
        return _verify_revision_replay(revision_dir, workspace, solve_fn=solve_fn)


__all__ = [
    "DialogSessionV2",
    "DialogV2Error",
    "PatchOp",
    "SEMANTICS_VERSION",
    "SolveCallback",
    "WhatIfComparison",
    "WhatIfScenario",
    "compute_build_digest",
    "compute_confirmation_digest",
    "render_confirmation_table",
]
