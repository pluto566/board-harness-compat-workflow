"""All-issues deterministic clarification checklist generator with dynamic workspace options."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..contracts import WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import IssueV2
from .audit import AuditReport, draft_to_state
from .order_builder import build_work_order_v2
from .vocabulary import extract_vocabulary

_PRIORITY_BY_CODE: dict[str, int] = {
    "PROMPT_INJECTION_DETECTED": 10,
    "PROMPT_INJECTION_BLOCKED": 10,
    "SAFETY_OVERRIDE_FORBIDDEN": 10,
    "DUPLICATE_LOCK_PROJECTION": 20,
    "LOCK_CONFLICT": 20,
    "NEGATION_MISMATCH": 20,
    "CONFLICTING_CLAIMS": 20,
    "QUOTE_NOT_FOUND": 22,
    "QUOTE_AMBIGUOUS": 22,
    "DRAFT_SCHEMA": 25,
    "UNKNOWN_INVENTORY": 30,
    "INVENTORY_POLICY": 30,
    "TARGET_BOARDS": 40,
    "UNKNOWN_BOARD": 40,
    "UNKNOWN_HOST_BOARD": 40,
    "MISSING_HOST_CONNECTOR": 42,
    "MISSING_CONNECTOR": 42,
    "UNKNOWN_CONNECTOR": 42,
    "MOVE_SCOPE": 50,
    "MOVE_LIMIT": 52,
    "SYMMETRIC_CONNECTOR": 60,
    "VIEW_UNRESOLVED": 60,
    "LOCK_CAVITY": 62,
    "LOCK_SIGNAL": 62,
    "UNCOVERED_QUALIFIER": 70,
    "UNCOVERED_QUESTION": 70,
    "UNCOVERED_ENTITY": 72,
    "DRAFT_UNCERTAIN": 75,
}


@dataclass(frozen=True)
class ClarificationOption:
    """One concrete selectable option derived from verified workspace evidence."""

    value: Any
    label: str
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "label": self.label, "hint": self.hint}


@dataclass(frozen=True)
class ClarificationQuestion:
    """One prioritized, actionable clarification question for the hardware engineer."""

    question_id: str
    code: str
    priority: int
    field: str
    prompt: str
    source: str
    options: tuple[ClarificationOption, ...] = ()
    allow_free_text: bool = True
    related_quote: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "code": self.code,
            "priority": self.priority,
            "field": self.field,
            "prompt": self.prompt,
            "source": self.source,
            "options": [opt.to_dict() for opt in self.options],
            "allow_free_text": self.allow_free_text,
            "related_quote": self.related_quote,
        }


@dataclass(frozen=True)
class ClarificationChecklist:
    """Aggregated minimal clarification checklist covering all gaps in a single round."""

    order_id: str
    snapshot_id: str
    questions: tuple[ClarificationQuestion, ...]
    is_complete: bool
    blocking_count: int
    summary: str

    @property
    def question_codes(self) -> tuple[str, ...]:
        return tuple(q.code for q in self.questions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "snapshot_id": self.snapshot_id,
            "is_complete": self.is_complete,
            "blocking_count": self.blocking_count,
            "question_codes": list(self.question_codes),
            "summary": self.summary,
            "questions": [q.to_dict() for q in self.questions],
        }

    def render_markdown(self) -> str:
        if self.is_complete:
            return f"### 工单 {self.order_id} 核对完备\n无阻塞缺料项，可进入人工确认门。"
        lines = [
            f"### 工单 {self.order_id} 待确认问题清单（共 {self.blocking_count} 项，可一轮批量补齐）",
            "",
        ]
        for q in self.questions:
            lines.append(f"- **{q.question_id} [{q.code}]** ({q.field}): {q.prompt}")
            if q.options:
                opt_str = " | ".join(f"`{o.label}`" + (f" ({o.hint})" if o.hint else "") for o in q.options)
                lines.append(f"  - 可选项: {opt_str}")
        return "\n".join(lines)


def _harness_wire_summary(workspace: WorkspaceEvidenceV2, harness_id: str) -> str:
    h = workspace.inventory_map().get(harness_id)
    if h is None:
        return ""
    pairs = []
    for cond in h.conductors[:6]:
        if len(cond.terminals) == 2:
            t0, t1 = cond.terminals
            pairs.append(f"{t0.end_id}{t0.cavity_id}->{t1.end_id}{t1.cavity_id}")
        else:
            pairs.append(f"{cond.conductor_id}({len(cond.terminals)}端)")
    suffix = ", ..." if len(h.conductors) > 6 else ""
    return f"{len(h.conductors)}线: " + ", ".join(pairs) + suffix


def _options_for_issue(issue: IssueV2, workspace: WorkspaceEvidenceV2) -> tuple[ClarificationOption, ...]:
    vocab = extract_vocabulary(workspace)
    code = issue.code
    if code in ("UNKNOWN_INVENTORY", "INVENTORY_POLICY"):
        opts = [
            ClarificationOption(
                value={"op": "set", "field": "candidate_harnesses", "value": [hid]},
                label=hid,
                hint=_harness_wire_summary(workspace, hid),
            )
            for hid in vocab.harnesses
        ]
        opts.append(
            ClarificationOption(
                value={"op": "set", "field": "inventory_mode", "value": "auto_select"},
                label="auto_select",
                hint="从工作区全部库存自动择优",
            )
        )
        return tuple(opts)
    if code in ("TARGET_BOARDS", "UNKNOWN_BOARD"):
        return tuple(
            ClarificationOption(
                value={"op": "set", "field": "targets", "value": [{"board_id": bid, "connector_ref": None, "end_id": "B", "requirement": "required", "compat_group": "default"}]},
                label=bid,
                hint=f"连接器: {', '.join(vocab.connectors_by_board.get(bid, ())) or '默认'}",
            )
            for bid in vocab.target_boards
        )
    if code in ("MISSING_CONNECTOR", "UNKNOWN_CONNECTOR", "MISSING_HOST_CONNECTOR"):
        opts = []
        for bid, conns in sorted(vocab.connectors_by_board.items()):
            for cref in conns:
                opts.append(ClarificationOption(value=cref, label=f"{bid}.{cref}", hint=""))
        return tuple(opts)
    if code == "MOVE_SCOPE":
        return (
            ClarificationOption(value={"op": "set", "field": "movable_ends", "value": []}, label="禁止改针 []", hint="原线复用/零退针"),
            ClarificationOption(value={"op": "set", "field": "movable_ends", "value": ["B"]}, label="仅改 B 端", hint="保持主板端不动"),
            ClarificationOption(value={"op": "set", "field": "movable_ends", "value": ["A"]}, label="仅改 A 端", hint="仅动主机端"),
            ClarificationOption(value={"op": "set", "field": "movable_ends", "value": ["A", "B"]}, label="双端可改 [A,B]", hint="两端均可退针"),
        )
    if code in ("VIEW_UNRESOLVED", "SYMMETRIC_CONNECTOR", "LOCK_CAVITY"):
        opts: list[ClarificationOption] = []
        if vocab.all_cavities:
            preview = ", ".join(vocab.all_cavities[:16])
            opts.append(ClarificationOption(value=list(vocab.all_cavities), label="直接指定物理孔号", hint=f"可选孔号: {preview}"))
        if code == "VIEW_UNRESOLVED":
            for spec in workspace.connectors:
                for view in spec.views:
                    opts.append(
                        ClarificationOption(
                            value={
                                "part_number": spec.part_number,
                                "face": view.face,
                                "key_orientation": view.key_orientation,
                                "reference_edge": view.reference_edge,
                            },
                            label=f"{spec.part_number} {view.face}/{view.key_orientation}",
                            hint=f"顺序({view.reference_edge}): {'-'.join(view.cavity_order)}",
                        )
                    )
        return tuple(opts)
    return ()


def _field_from_source(source: str) -> str:
    if "#" in source:
        tail = source.split("#", 1)[1]
        if "." in tail:
            return tail.split(".")[-1]
        return tail.split("[", 1)[0]
    return "order"


def build_clarification_checklist(
    draft_or_state: dict[str, Any],
    workspace: WorkspaceEvidenceV2,
    *,
    order_id: str,
    audit_report: AuditReport | None = None,
    base_state: dict[str, Any] | None = None,
    raw_text: str = "",
) -> tuple[WorkOrderV2 | None, ClarificationChecklist, dict[str, Any]]:
    """Aggregate ALL audit + domain normalization issues into one prioritized checklist."""
    all_issues: list[IssueV2] = []
    if audit_report is not None:
        all_issues.extend(audit_report.blocking_issues())

    if isinstance(draft_or_state, dict) and draft_or_state.get("schema") == "order-draft/2":
        source_draft = audit_report.draft if audit_report is not None else draft_or_state
        state, op_issues = draft_to_state(source_draft, base_state=base_state)
        all_issues.extend(op_issues)
    else:
        state = dict(draft_or_state)

    order, norm_issues = build_work_order_v2(state, workspace, order_id=order_id, raw_text=raw_text)
    all_issues.extend(norm_issues)

    # Deduplicate by (code, field, detail) and sort deterministically by priority.
    deduped: list[tuple[int, str, IssueV2]] = []
    seen: set[tuple[str, str, str]] = set()
    for iss in all_issues:
        fld = _field_from_source(iss.source)
        key = (iss.code, fld, iss.detail)
        if key in seen:
            continue
        seen.add(key)
        prio = _PRIORITY_BY_CODE.get(iss.code, 80)
        deduped.append((prio, fld, iss))

    deduped.sort(key=lambda item: (item[0], item[2].code, item[1], item[2].detail))

    questions = tuple(
        ClarificationQuestion(
            question_id=f"Q{idx}",
            code=iss.code,
            priority=prio,
            field=fld,
            prompt=iss.detail,
            source=iss.source,
            options=_options_for_issue(iss, workspace),
            allow_free_text=iss.code not in ("PROMPT_INJECTION_DETECTED", "PROMPT_INJECTION_BLOCKED", "SAFETY_OVERRIDE_FORBIDDEN"),
        )
        for idx, (prio, fld, iss) in enumerate(deduped, 1)
    )
    is_complete = len(questions) == 0 and order is not None
    summary = (
        f"工单 {order_id} 约束完备，等待人工确认摘要。"
        if is_complete
        else f"工单 {order_id} 存在 {len(questions)} 项待确认/缺料项: {', '.join(dict.fromkeys(q.code for q in questions))}。"
    )
    checklist = ClarificationChecklist(
        order_id=order_id,
        snapshot_id=workspace.snapshot_id,
        questions=questions,
        is_complete=is_complete,
        blocking_count=len(questions),
        summary=summary,
    )
    return (order if is_complete else None), checklist, state
