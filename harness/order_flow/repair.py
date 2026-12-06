"""Controlled single-round structural and quote-grounding self-repair for V2 work-order extraction."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

from ..contracts import WorkspaceEvidenceV2
from ..providers import (
    CassetteCache,
    ExtractionProvider,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    ReservationLedger,
    SecretScrubber,
)
from .vocabulary import DRAFT_TOP_KEYS, SCHEMA_ORDER_DRAFT_V2, build_draft_json_schema

HARD_MAX_REPAIR_ROUNDS = 1
REPAIRABLE_AUDIT_CODES = frozenset({"DRAFT_SCHEMA", "QUOTE_NOT_FOUND"})
SAFETY_BLOCK_CODES = frozenset({
    "PROMPT_INJECTION_DETECTED",
    "PROMPT_INJECTION_BLOCKED",
    "SAFETY_OVERRIDE_FORBIDDEN",
})
_BUDGET_ERROR_CODES = frozenset({"CALL_LIMIT", "COST_LIMIT", "REQUEST_LIMIT"})


def _normalize_requested_rounds(max_repair_rounds: int) -> tuple[int, int]:
    if isinstance(max_repair_rounds, bool) or not isinstance(max_repair_rounds, int):
        raise ValueError("max_repair_rounds must be an integer")
    effective = min(max(0, max_repair_rounds), HARD_MAX_REPAIR_ROUNDS)
    return max_repair_rounds, effective


def _unique_codes(findings: tuple[Any, ...] | list[Any], *, severity: str | None = "ERROR") -> list[str]:
    return list(dict.fromkeys(f.code for f in findings if severity is None or f.severity == severity))


def _truncate_text(text: str, limit: int = 180) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 3)] + "..."


def _compact_value(value: Any, scrubber: SecretScrubber, *, depth: int = 0) -> Any:
    if isinstance(value, str):
        return _truncate_text(scrubber.scrub_text(value), 160)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= 4:
        return "[TRUNCATED]"
    if isinstance(value, list):
        items = [_compact_value(item, scrubber, depth=depth + 1) for item in value[:12]]
        if len(value) > 12:
            items.append(f"...(+{len(value) - 12} more)")
        return items
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= 20:
                out["__truncated__"] = f"+{len(value) - 20} keys"
                break
            clean_key = _truncate_text(scrubber.scrub_text(str(k)), 64)
            out[clean_key] = _compact_value(v, scrubber, depth=depth + 1)
        return out
    return _truncate_text(scrubber.scrub_text(repr(value)), 120)


def _summarize_draft_for_repair(draft: Any, scrubber: SecretScrubber) -> dict[str, Any]:
    if not isinstance(draft, dict):
        return {
            "valid_object": False,
            "raw_type": type(draft).__name__,
            "preview": _truncate_text(scrubber.scrub_text(repr(draft)), 240),
        }
    extra_keys = sorted(_truncate_text(scrubber.scrub_text(str(k)), 64) for k in set(draft) - DRAFT_TOP_KEYS)
    missing_keys = sorted(DRAFT_TOP_KEYS - set(draft))
    fields: dict[str, Any] = {}
    for key in sorted(DRAFT_TOP_KEYS - {"schema"}):
        if key in draft and draft[key] is not None and draft[key] != []:
            fields[key] = _compact_value(draft[key], scrubber)
    return {
        "valid_object": True,
        "schema": _compact_value(draft.get("schema"), scrubber),
        "missing_keys": missing_keys,
        "extra_keys": extra_keys,
        "non_empty_fields": fields,
    }


def _sanitize_repairable_errors(
    findings: tuple[Any, ...] | list[Any],
    scrubber: SecretScrubber,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for f in findings:
        if f.severity != "ERROR" or f.code not in REPAIRABLE_AUDIT_CODES:
            continue
        items.append({
            "code": f.code,
            "field": _truncate_text(scrubber.scrub_text(str(f.field)), 80),
            "turn": f.turn,
            "detail": _truncate_text(scrubber.scrub_text(str(f.detail)), 180),
        })
        if len(items) >= 12:
            break
    return items


def build_repair_system_prompt(base_system_prompt: str) -> str:
    """Extend the extraction system prompt with strict schema and verbatim-quote repair rules."""
    return (
        f"{base_system_prompt.rstrip()}\n\n"
        "【结构与原文引用自修复模式】\n"
        "上一轮输出未能通过确定性结构或原文引文核验。请仅依据 turns 与 repair_errors 修复草稿并严格遵守：\n"
        "1. 只输出严格符合 order-draft/2 JSON Schema 的 JSON 对象，补齐全部必需顶层键且禁止多余键"
        "（严禁 verdict、plan、after、moves、recheck、bypass_safety）。\n"
        "2. 每个非空字段及列表项的 quote 必须为对应 turns[turn-1] 原文中的连续唯一子串，严禁改写、拼接或臆造原文。\n"
        "3. 若原文存在歧义、缺失观察面或安全拦截指令，如实保留或写入 uncertainties，绝不伪造锁定或绕过保护。"
    )


def build_repair_request(
    *,
    turns: list[str],
    workspace: WorkspaceEvidenceV2,
    base_system_prompt: str,
    initial_draft: Any,
    repairable_findings: tuple[Any, ...] | list[Any],
    trigger_codes: list[str],
    prior_state: dict[str, Any] | None = None,
    live: bool = False,
) -> ProviderRequest:
    """Build a scrubbed, schema-constrained ProviderRequest for at most 1 repair pass."""
    scrubber = SecretScrubber(include_env=False)
    payload: dict[str, Any] = {
        "turns": [{"turn": i, "text": t} for i, t in enumerate(turns, 1)],
        "previous_draft_summary": _summarize_draft_for_repair(initial_draft, scrubber),
        "repair_errors": _sanitize_repairable_errors(repairable_findings, scrubber),
    }
    if prior_state is not None:
        payload["prior_state"] = scrubber.scrub_data(prior_state)
    return ProviderRequest(
        system_prompt=build_repair_system_prompt(base_system_prompt),
        user_payload=payload,
        schema_name="order_draft_v2",
        schema_version=SCHEMA_ORDER_DRAFT_V2,
        json_schema=build_draft_json_schema(workspace),
        metadata={"repair_round": 1, "trigger_codes": list(trigger_codes)},
        bypass_cache=live,
    )


def _combine_estimated_usd(first: Decimal | None, second: Decimal | None) -> Decimal | None:
    if first is None and second is None:
        return None
    return (first or Decimal("0")) + (second or Decimal("0"))


def _make_repair_receipt(
    *,
    enabled: bool,
    requested_max_rounds: int,
    effective_max_rounds: int,
    attempted_rounds: int,
    triggered: bool,
    trigger_codes: list[str],
    initial_error_codes: list[str],
    final_error_codes: list[str],
    status: str,
    degraded_reason: str | None = None,
) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "requested_max_rounds": requested_max_rounds,
        "effective_max_rounds": effective_max_rounds,
        "attempted_rounds": attempted_rounds,
        "triggered": triggered,
        "trigger_codes": list(trigger_codes),
        "initial_error_codes": list(initial_error_codes),
        "final_error_codes": list(final_error_codes),
        "status": status,
        "degraded_reason": degraded_reason,
    }


def _response_with_repair(
    base: ProviderResponse,
    repair_meta: dict[str, Any],
    *,
    attempts: int | None = None,
    reserved_usd: Decimal | None = None,
    estimated_usd: Decimal | None = None,
    from_cache: bool | None = None,
) -> ProviderResponse:
    merged_receipt = dict(base.receipt)
    merged_receipt["repair"] = repair_meta
    return replace(
        base,
        attempts=base.attempts if attempts is None else attempts,
        reserved_usd=base.reserved_usd if reserved_usd is None else reserved_usd,
        estimated_usd=base.estimated_usd if estimated_usd is None else estimated_usd,
        from_cache=base.from_cache if from_cache is None else from_cache,
        receipt=merged_receipt,
    )


def run_controlled_repair(
    *,
    turns: list[str],
    workspace: WorkspaceEvidenceV2,
    provider: ExtractionProvider,
    initial_response: ProviderResponse,
    base_system_prompt: str,
    prior_state: dict[str, Any] | None = None,
    ledger: ReservationLedger | None = None,
    cache: CassetteCache | None = None,
    live: bool = False,
    max_repair_rounds: int = HARD_MAX_REPAIR_ROUNDS,
) -> tuple[dict[str, Any], ProviderResponse]:
    """Audit initial draft and execute at most 1 bounded repair pass for repairable errors."""
    # Lazy import avoids top-level circular dependency with audit.py -> extractor_llm.py.
    from .audit import audit_draft_v2

    requested, effective = _normalize_requested_rounds(max_repair_rounds)
    enabled = effective >= 1
    initial_report = audit_draft_v2(initial_response.parsed_json, turns, workspace)
    initial_error_codes = _unique_codes(initial_report.findings, severity="ERROR")
    safety_hit = any(code in SAFETY_BLOCK_CODES for code in initial_error_codes)
    repairable_findings = [
        f for f in initial_report.findings if f.severity == "ERROR" and f.code in REPAIRABLE_AUDIT_CODES
    ]

    if safety_hit:
        meta = _make_repair_receipt(
            enabled=enabled,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=0,
            triggered=False,
            trigger_codes=[],
            initial_error_codes=initial_error_codes,
            final_error_codes=initial_error_codes,
            status="skipped_safety_block",
        )
        resp = _response_with_repair(initial_response, meta)
        return resp.parsed_json, resp

    if initial_report.passed:
        meta = _make_repair_receipt(
            enabled=enabled,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=0,
            triggered=False,
            trigger_codes=[],
            initial_error_codes=[],
            final_error_codes=[],
            status="not_needed",
        )
        resp = _response_with_repair(initial_response, meta)
        return resp.parsed_json, resp

    if not repairable_findings:
        meta = _make_repair_receipt(
            enabled=enabled,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=0,
            triggered=False,
            trigger_codes=[],
            initial_error_codes=initial_error_codes,
            final_error_codes=initial_error_codes,
            status="skipped_non_repairable",
        )
        resp = _response_with_repair(initial_response, meta)
        return resp.parsed_json, resp

    if not enabled:
        meta = _make_repair_receipt(
            enabled=False,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=0,
            triggered=False,
            trigger_codes=[],
            initial_error_codes=initial_error_codes,
            final_error_codes=initial_error_codes,
            status="disabled",
        )
        resp = _response_with_repair(initial_response, meta)
        return resp.parsed_json, resp

    trigger_codes = _unique_codes(repairable_findings, severity="ERROR")
    scrubber = SecretScrubber(include_env=False)
    repair_request = build_repair_request(
        turns=turns,
        workspace=workspace,
        base_system_prompt=base_system_prompt,
        initial_draft=initial_response.parsed_json,
        repairable_findings=repairable_findings,
        trigger_codes=trigger_codes,
        prior_state=prior_state,
        live=live,
    )

    try:
        repair_response = provider.extract(repair_request, ledger=ledger, cache=cache, live=live)
    except ProviderErrorV2 as exc:
        is_budget = exc.code in _BUDGET_ERROR_CODES
        raw_attempts = exc.record.get("attempt_records")
        extra_attempts = len(raw_attempts) if isinstance(raw_attempts, list) else 0
        raw_reserved = exc.record.get("total_reserved_usd")
        extra_reserved = Decimal(str(raw_reserved)) if raw_reserved is not None else Decimal("0")
        reason = _truncate_text(scrubber.scrub_text(f"{exc.code}: {exc.message}"), 200)
        meta = _make_repair_receipt(
            enabled=True,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=1 if (extra_attempts > 0 or not is_budget) else 0,
            triggered=True,
            trigger_codes=trigger_codes,
            initial_error_codes=initial_error_codes,
            final_error_codes=initial_error_codes,
            status="degraded_budget" if is_budget else "degraded_error",
            degraded_reason=reason,
        )
        resp = _response_with_repair(
            initial_response,
            meta,
            attempts=initial_response.attempts + extra_attempts,
            reserved_usd=initial_response.reserved_usd + extra_reserved,
        )
        return resp.parsed_json, resp

    final_report = audit_draft_v2(repair_response.parsed_json, turns, workspace)
    final_error_codes = _unique_codes(final_report.findings, severity="ERROR")
    total_attempts = initial_response.attempts + repair_response.attempts
    total_reserved = initial_response.reserved_usd + repair_response.reserved_usd
    total_estimated = _combine_estimated_usd(initial_response.estimated_usd, repair_response.estimated_usd)
    combined_cache = initial_response.from_cache and repair_response.from_cache

    if any(code in SAFETY_BLOCK_CODES for code in final_error_codes):
        meta = _make_repair_receipt(
            enabled=True,
            requested_max_rounds=requested,
            effective_max_rounds=effective,
            attempted_rounds=1,
            triggered=True,
            trigger_codes=trigger_codes,
            initial_error_codes=initial_error_codes,
            final_error_codes=final_error_codes,
            status="rejected_safety",
            degraded_reason="SAFETY_BLOCK_ON_REPAIR",
        )
        resp = _response_with_repair(
            initial_response,
            meta,
            attempts=total_attempts,
            reserved_usd=total_reserved,
            estimated_usd=total_estimated,
            from_cache=combined_cache,
        )
        return resp.parsed_json, resp

    if final_report.passed:
        final_status = "repaired"
    elif any(code in REPAIRABLE_AUDIT_CODES for code in final_error_codes):
        final_status = "exhausted"
    else:
        final_status = "repaired_partial"

    meta = _make_repair_receipt(
        enabled=True,
        requested_max_rounds=requested,
        effective_max_rounds=effective,
        attempted_rounds=1,
        triggered=True,
        trigger_codes=trigger_codes,
        initial_error_codes=initial_error_codes,
        final_error_codes=final_error_codes,
        status=final_status,
    )
    resp = _response_with_repair(
        repair_response,
        meta,
        attempts=total_attempts,
        reserved_usd=total_reserved,
        estimated_usd=total_estimated,
        from_cache=combined_cache,
    )
    return resp.parsed_json, resp


__all__ = [
    "HARD_MAX_REPAIR_ROUNDS",
    "REPAIRABLE_AUDIT_CODES",
    "SAFETY_BLOCK_CODES",
    "build_repair_request",
    "build_repair_system_prompt",
    "run_controlled_repair",
]
