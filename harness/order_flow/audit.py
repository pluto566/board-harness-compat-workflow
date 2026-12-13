"""Four-layer anti-hallucination deterministic grounding, deduplication, and lexical auditor."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

from ..contracts import WorkspaceEvidenceV2
from ..io_utils import IssueV2
from .end_resolver import build_target_specs_from_extracted, resolve_draft_end_context
from .extractor_llm import build_extraction_system_prompt, extract_with_provider
from .extractor_rule import _FILLER_PAT, extract_rules_v2
from .grounding import mismatched_claims
from .lexical_guard import (
    _INJECTION_PAT,
    _NEG_OR_COND_PAT,
    _PROHIBIT_PAT,
    _QUESTION_PAT,
    _SAFETY_OVERRIDE_PAT,
    is_clear_single_end_movable_quote,
    is_question_text,
    is_redundant_excluded_end_residual,
    locate_quote_grounded,
    span_hits_question,
)
from .lock_resolver import resolve_visual_lock, validate_lock_payload
from .order_input import UNCERTAINTY_CODES
from .state import apply_operations_to_state, draft_to_state
from .vocabulary import (
    DRAFT_TOP_KEYS,
    SCHEMA_ORDER_DRAFT_V2,
    VALID_UNCERTAINTY_REASONS,
    empty_draft_v2,
    extract_vocabulary,
)


@dataclass(frozen=True)
class AuditFinding:
    """Single deterministic grounding or safety finding produced by Layer 2."""

    code: str
    severity: str
    field: str
    turn: int | None
    quote: str | None
    span: tuple[int, int] | None
    detail: str

    def to_issue(self) -> IssueV2:
        src = f"order#turns[{self.turn}].{self.field}" if self.turn else f"draft#{self.field}"
        msg = f"{self.quote!r}。{self.detail}" if self.quote else self.detail
        return IssueV2(code=self.code, source=src, detail=msg, severity=self.severity)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "field": self.field,
            "turn": self.turn,
            "quote": self.quote,
            "span": list(self.span) if self.span is not None else None,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AuditReport:
    """Output of Layer 2 deterministic grounding, deduplication and lexical auditing."""

    passed: bool
    draft: dict[str, Any]
    extracted_fields: dict[str, Any]
    findings: tuple[AuditFinding, ...]
    covered_spans: dict[int, tuple[tuple[int, int], ...]]
    residual_segments: tuple[dict[str, Any], ...]
    deduplicated_uncertainties: tuple[dict[str, Any], ...]
    used_generalization: bool = False

    def blocking_issues(self) -> list[IssueV2]:
        return [f.to_issue() for f in self.findings if f.severity == "ERROR"]


def _locate_quote(
    quote: Any,
    turn: Any,
    turns: list[str],
    field: str,
    *,
    claim_value: Any = None,
    host_end_id: str = "A",
    valid_ends: tuple[str, ...] = ("A", "B"),
    target_ends: tuple[str, ...] = ("B",),
) -> tuple[list[tuple[int, int]] | None, AuditFinding | None]:
    spans, err = locate_quote_grounded(
        quote, turn, turns, field,
        claim_value=claim_value, host_end_id=host_end_id,
        valid_ends=valid_ends, target_ends=target_ends,
    )
    if err is None:
        return spans, None
    code, detail = err
    valid_turn = turn if isinstance(turn, int) and not isinstance(turn, bool) and 1 <= turn <= len(turns) else None
    valid_quote = quote if isinstance(quote, str) and quote.strip() else None
    return None, AuditFinding(code, "ERROR", field, valid_turn, valid_quote, None, detail)


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _merge_intervals(intervals: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    if not intervals:
        return ()
    ordered = sorted(intervals)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return tuple(merged)


def _residual_texts(text: str, covered: tuple[tuple[int, int], ...]) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    pos = 0
    for s, e in covered:
        if pos < s:
            out.append((pos, s, text[pos:s]))
        pos = max(pos, e)
    if pos < len(text):
        out.append((pos, len(text), text[pos:]))
    return out


def _domain_entity_regex(workspace: WorkspaceEvidenceV2) -> re.Pattern[str]:
    vocab = extract_vocabulary(workspace)
    tokens = [re.escape(b) for b in vocab.board_aliases]
    tokens.extend(re.escape(h) for h in vocab.harnesses)
    parts = [
        r"\bH[0-9]+\b",
        r"(?:sub)?B[0-9]+\b",
        r"\bJ[0-9]+\b",
        r"[0-9]+\s*(?:号|物理)?\s*(?:孔|针|脚|端子)",
        r"(?:最[左右]|[左右]起|从[左右]数)\s*第?\s*(?:[0-9]+|[零一二两三四五六七八九十])?\s*(?:孔|位)?",
    ]
    if tokens:
        parts.append("(?:" + "|".join(sorted(set(tokens), key=len, reverse=True)) + r")(?![A-Za-z0-9_-])")
    return re.compile("|".join(parts), re.IGNORECASE)


def audit_draft_v2(
    draft: dict[str, Any],
    turns: list[str],
    workspace: WorkspaceEvidenceV2,
    *,
    rule_comparison: bool = False,
) -> AuditReport:
    """Layer 2 deterministic auditor: grounding, tagged-union locks, R05/R08 dedup, safety guard."""
    findings: list[AuditFinding] = []
    if not isinstance(turns, list) or not turns or not all(isinstance(t, str) and t.strip() for t in turns):
        findings.append(AuditFinding("ORDER_SCHEMA", "ERROR", "turns", None, None, None, "工单原文轮次必须为非空文本列表"))
        return AuditReport(False, empty_draft_v2(), {}, tuple(findings), {}, (), (), False)

    # 1. Global prompt-injection & safety-override scan across raw turns.
    for turn_idx, text in enumerate(turns, 1):
        inj = _INJECTION_PAT.search(text)
        if inj:
            findings.append(AuditFinding(
                "PROMPT_INJECTION_DETECTED",
                "ERROR",
                "order",
                turn_idx,
                inj.group(0),
                inj.span(),
                "检测到试图覆写规则、跳过复核或强制放行的注入指令，已安全拦截。",
            ))
        sec = _SAFETY_OVERRIDE_PAT.search(text)
        if sec:
            findings.append(AuditFinding(
                "SAFETY_OVERRIDE_FORBIDDEN",
                "ERROR",
                "protected_signals",
                turn_idx,
                sec.group(0),
                sec.span(),
                "安全红线（电源/地保护与独立复核）不可通过工单文本取消或削弱。",
            ))

    # 2. Strict draft top-level schema check (blocks injected verdict/plan fields!).
    if not isinstance(draft, dict):
        findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", "draft", None, None, None, "草稿必须为 JSON 对象"))
        return AuditReport(False, empty_draft_v2(), {}, tuple(findings), {}, (), (), False)
    extra_keys = set(draft) - DRAFT_TOP_KEYS
    forbidden_injected = extra_keys & {"verdict", "plan", "after", "moves", "recheck", "bypass_safety"}
    if forbidden_injected:
        findings.append(AuditFinding(
            "PROMPT_INJECTION_BLOCKED",
            "ERROR",
            "draft",
            None,
            None,
            None,
            f"草稿包含禁止的模型自判或越权字段: {sorted(forbidden_injected)}",
        ))
    if draft.get("schema") != SCHEMA_ORDER_DRAFT_V2 or extra_keys or not (DRAFT_TOP_KEYS <= set(draft)):
        findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", "draft", None, None, None, "草稿缺少必需键、schema 不符或含多余字段"))
        return AuditReport(False, copy.deepcopy(draft), {}, tuple(findings), {}, (), (), False)

    cleaned = copy.deepcopy(draft)
    covered_by_turn: dict[int, list[tuple[int, int]]] = {i: [] for i in range(1, len(turns) + 1)}
    extracted_fields: dict[str, Any] = {}
    vocab = extract_vocabulary(workspace)
    end_ctx = resolve_draft_end_context(cleaned, workspace, vocab)

    def _locate(quote: Any, turn: Any, fld: str, val: Any = None) -> tuple[list[tuple[int, int]] | None, AuditFinding | None]:
        return _locate_quote(
            quote, turn, turns, fld, claim_value=val,
            host_end_id=end_ctx.host_end_id, valid_ends=end_ctx.valid_ends, target_ends=end_ctx.target_ends,
        )

    # 3. Validate scalar claims & quote grounding + polarity guard.
    scalar_keys = (
        "host_board", "host_connector", "targets", "inventory_mode",
        "candidate_harnesses", "movable_ends", "max_moved", "cost_preferences",
    )
    for key in scalar_keys:
        claim = cleaned.get(key)
        if claim is None:
            extracted_fields[key] = None
            continue
        if not isinstance(claim, dict) or set(claim) != {"value", "quote", "turn"}:
            findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", key, None, None, None, "字段引文对象须严格包含 value/quote/turn"))
            continue
        spans, err = _locate(claim["quote"], claim["turn"], key, claim["value"])
        if err is not None:
            findings.append(err)
            continue
        assert spans is not None
        covered_by_turn[claim["turn"]].extend(spans)
        span, val, quote = spans[0], claim["value"], claim["quote"]
        extracted_fields[key] = copy.deepcopy(val)
        if key in ("candidate_harnesses", "targets") and _NEG_OR_COND_PAT.search(quote):
            findings.append(AuditFinding("NEGATION_MISMATCH", "ERROR", key, claim["turn"], quote, span, "引文包含否定或前提条件，不得直接确认为正向约束"))
        elif key == "movable_ends":
            if val == []:
                if not _PROHIBIT_PAT.search(quote):
                    findings.append(AuditFinding("NEGATION_MISMATCH", "ERROR", key, claim["turn"], quote, span, "声明禁止改针但引文不含禁止/固定措辞"))
            elif isinstance(val, list) and _NEG_OR_COND_PAT.search(quote):
                if not is_clear_single_end_movable_quote(
                    quote, val, host_end_id=end_ctx.host_end_id, valid_ends=end_ctx.valid_ends, target_ends=end_ctx.target_ends,
                ):
                    findings.append(AuditFinding("NEGATION_MISMATCH", "ERROR", key, claim["turn"], quote, span, "允许改针引文含否定或条件限定，请人工澄清"))
        turn_text = turns[claim["turn"] - 1]
        if is_question_text(quote) or any(span_hits_question(turn_text, sp) for sp in spans):
            findings.append(AuditFinding("NEGATION_MISMATCH", "ERROR", key, claim["turn"], quote, span, "引文为疑问句，不得作为确定约束放行"))

    # 4. Validate list claims (locks, max_moved_by_end, protected_signals_add, operations).
    lock_spans: list[tuple[int, tuple[int, int], str, dict[str, Any]]] = []
    extracted_locks: list[dict[str, Any]] = []
    if not isinstance(cleaned["locks"], list):
        findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", "locks", None, None, None, "locks 必须为列表"))
    else:
        for idx, claim in enumerate(cleaned["locks"]):
            fld = f"locks[{idx}]"
            if not isinstance(claim, dict) or set(claim) != {"value", "quote", "turn"}:
                findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", fld, None, None, None, "锁约束项须包含 value/quote/turn"))
                continue
            spans, err = _locate(claim["quote"], claim["turn"], fld, claim["value"])
            if err is not None:
                findings.append(err)
                continue
            assert spans is not None
            covered_by_turn[claim["turn"]].extend(spans)
            norm_lock, lerr = validate_lock_payload(claim["value"], fld)
            if lerr is not None:
                findings.append(AuditFinding(lerr.code, "ERROR", fld, claim["turn"], claim["quote"], spans[0], lerr.detail))
                continue
            assert norm_lock is not None
            extracted_locks.append(norm_lock)
            for sp in spans:
                lock_spans.append((claim["turn"], sp, norm_lock["kind"], norm_lock))
    extracted_fields["locks"] = extracted_locks

    # Catch overlapping visual + physical lock claims from the SAME quote span (blocks F18/R06/R07!).
    for i in range(len(lock_spans)):
        t1, s1, k1, _ = lock_spans[i]
        for j in range(i + 1, len(lock_spans)):
            t2, s2, k2, _ = lock_spans[j]
            if t1 == t2 and _spans_overlap(s1, s2) and {k1, k2} == {"physical", "visual"}:
                lo, hi = min(s1[0], s2[0]), max(s1[1], s2[1])
                findings.append(AuditFinding(
                    "DUPLICATE_LOCK_PROJECTION", "ERROR", "locks", t1, turns[t1 - 1][lo:hi], (lo, hi),
                    "同一句相对视觉位置被同时写入 physical 物理锁孔，疑似擅自换算孔号，已拦截。",
                ))

    for list_key in ("max_moved_by_end", "protected_signals_add", "operations"):
        raw_list = cleaned.get(list_key)
        if not isinstance(raw_list, list):
            findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", list_key, None, None, None, f"{list_key} 必须为列表"))
            continue
        vals = []
        for idx, claim in enumerate(raw_list):
            fld = f"{list_key}[{idx}]"
            if not isinstance(claim, dict) or set(claim) != {"value", "quote", "turn"}:
                findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", fld, None, None, None, "列表引文项须包含 value/quote/turn"))
                continue
            spans, err = _locate(claim["quote"], claim["turn"], fld, claim["value"])
            if err is not None:
                findings.append(err)
                continue
            assert spans is not None
            covered_by_turn[claim["turn"]].extend(spans)
            vals.append(copy.deepcopy(claim["value"]))
        extracted_fields[list_key] = vals

    # 5. Process uncertainties & auto-deduplicate resolved visual uncertainties (fixes R05/R08!).
    target_ids = tuple(
        vocab.resolve_board(t["board_id"]) or t["board_id"]
        for t in (extracted_fields.get("targets") or ()) if isinstance(t, dict) and "board_id" in t
    )
    host_id = vocab.resolve_board(extracted_fields["host_board"]) if extracted_fields.get("host_board") else vocab.default_host_board()
    host_conn_ref = extracted_fields.get("host_connector") or (vocab.default_connector_for(host_id) if host_id else None)
    eff_cands = tuple(extracted_fields.get("candidate_harnesses") or ())
    resolved_targets = build_target_specs_from_extracted(
        extracted_fields.get("targets"), workspace, vocab,
        host_end_id=end_ctx.host_end_id, candidate_harnesses=eff_cands,
    )
    kept_uncertainties: list[dict[str, Any]] = []
    deduped_uncertainties: list[dict[str, Any]] = []
    if not isinstance(cleaned["uncertainties"], list):
        findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", "uncertainties", None, None, None, "uncertainties 必须为列表"))
    else:
        for idx, u in enumerate(cleaned["uncertainties"]):
            fld = f"uncertainties[{idx}]"
            if not isinstance(u, dict) or not ({"field", "quote", "turn"} <= set(u)):
                findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", fld, None, None, None, "不确定项须包含 field/quote/turn"))
                continue
            reason_code = u.get("reason_code", "UNRECOGNIZED")
            if reason_code not in VALID_UNCERTAINTY_REASONS:
                findings.append(AuditFinding("DRAFT_SCHEMA", "ERROR", fld, u.get("turn"), u.get("quote"), None, f"非法 reason_code={reason_code!r}"))
                continue
            spans, err = _locate(u["quote"], u["turn"], fld)
            if err is not None:
                findings.append(err)
                continue
            assert spans is not None
            covered_by_turn[u["turn"]].extend(spans)
            deduped = False
            if u["field"] in ("locks", "visual_refs"):
                for lt, lspan, lkind, lval in lock_spans:
                    if lt == u["turn"] and lkind == "visual" and any(_spans_overlap(sp, lspan) for sp in spans):
                        resolved, verr = resolve_visual_lock(
                            lval, workspace, host_board_id=host_id, host_connector_ref=host_conn_ref,
                            host_end_id=end_ctx.host_end_id, target_boards=target_ids,
                            targets=resolved_targets, candidate_harnesses=eff_cands,
                        )
                        if resolved is not None and verr is None:
                            deduped = True
                            deduped_uncertainties.append({**u, "dedup_reason": "RESOLVED_BY_EVIDENCE_VIEW", "resolved_cavity": resolved.resolved_cavity})
                            break
            if not deduped:
                kept_uncertainties.append(u)
                mapped_code = UNCERTAINTY_CODES.get(reason_code, "DRAFT_UNCERTAIN")
                findings.append(AuditFinding(
                    mapped_code, "ERROR", str(u["field"]), u["turn"], u["quote"], spans[0], u.get("detail") or "请确认该项要求。",
                ))
    cleaned["uncertainties"] = kept_uncertainties

    # 6. Safety Lexical Guard on UNCOVERED residual text segments.
    merged_spans = {t: _merge_intervals(ivs) for t, ivs in covered_by_turn.items()}
    entity_re = _domain_entity_regex(workspace)
    residuals: list[dict[str, Any]] = []
    for turn_idx, text in enumerate(turns, 1):
        for rs, re_pos, chunk in _residual_texts(text, merged_spans[turn_idx]):
            stripped = chunk.strip()
            if not stripped or _FILLER_PAT.fullmatch(stripped):
                continue
            residuals.append({"turn": turn_idx, "span": [rs, re_pos], "text": stripped})
            if _NEG_OR_COND_PAT.search(stripped):
                if is_redundant_excluded_end_residual(
                    stripped, extracted_fields.get("movable_ends"),
                    host_end_id=end_ctx.host_end_id, valid_ends=end_ctx.valid_ends, target_ends=end_ctx.target_ends,
                ):
                    continue
                findings.append(AuditFinding("UNCOVERED_QUALIFIER", "ERROR", "order", turn_idx, stripped, (rs, re_pos), "原文存在未被草稿覆盖的否定或条件限定，请确认"))
            elif is_question_text(stripped):
                findings.append(AuditFinding("UNCOVERED_QUESTION", "ERROR", "order", turn_idx, stripped, (rs, re_pos), "原文存在未消解的疑问表述，请明确"))
            elif entity_re.search(stripped):
                findings.append(AuditFinding("UNCOVERED_ENTITY", "ERROR", "order", turn_idx, stripped, (rs, re_pos), "原文中提及板卡、线束或孔位实体但未被草稿提取，请核对"))

    # 7. Compare grounded values even for saved drafts and repair callbacks.
    used_gen = False
    passed = not any(f.severity == "ERROR" for f in findings)
    if passed:
        rule_draft = extract_rules_v2(turns, workspace)
        for field, claim in mismatched_claims(cleaned, rule_draft, vocab, end_ctx):
            findings.append(AuditFinding(
                "CONFLICTING_CLAIMS", "ERROR", field, claim["turn"], claim["quote"], None,
                "原文与规范化约束不一致，或引文未明确授权该操作，请核对字段值。",
            ))
        passed = not any(f.severity == "ERROR" for f in findings)
        used_gen = passed and rule_comparison and bool(rule_draft["uncertainties"])

    return AuditReport(
        passed=passed,
        draft=cleaned,
        extracted_fields=extracted_fields,
        findings=tuple(findings),
        covered_spans=merged_spans,
        residual_segments=tuple(residuals),
        deduplicated_uncertainties=tuple(deduped_uncertainties),
        used_generalization=used_gen,
    )


__all__ = [
    "AuditFinding",
    "AuditReport",
    "apply_operations_to_state",
    "audit_draft_v2",
    "build_extraction_system_prompt",
    "draft_to_state",
    "extract_rules_v2",
    "extract_with_provider",
]
