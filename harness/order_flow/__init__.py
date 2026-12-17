"""V2 work-order flow: dynamic schema, 4-layer anti-hallucination audit, clarification, dialog, explainer & eval."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_MOD: dict[str, str] = {
    "AuditFinding": ".audit",
    "AuditReport": ".audit",
    "audit_draft_v2": ".audit",
    "ClarificationChecklist": ".clarify",
    "ClarificationOption": ".clarify",
    "ClarificationQuestion": ".clarify",
    "build_clarification_checklist": ".clarify",
    "DialogSessionV2": ".dialog",
    "SEMANTICS_VERSION": ".dialog_store",
    "DialogV2Error": ".dialog_store",
    "PatchOp": ".dialog_store",
    "SolveCallback": ".dialog_store",
    "WhatIfComparison": ".dialog_store",
    "WhatIfScenario": ".dialog_store",
    "compute_build_digest": ".dialog_store",
    "compute_confirmation_digest": ".dialog_store",
    "render_confirmation_table": ".dialog_store",
    "EvalCaseResultV2": ".eval_v2",
    "EvalCaseV2": ".eval_v2",
    "EvalReportV2": ".eval_v2",
    "EvalSuiteV2": ".eval_v2",
    "RouteOutcomeV2": ".eval_v2",
    "derive_reference_outcome": ".eval_v2",
    "evaluate_suite_v2": ".eval_v2",
    "EXPLANATION_JSON_SCHEMA": ".explainer",
    "EXPLANATION_SCHEMA_VERSION": ".explainer",
    "ExplanationResult": ".explainer",
    "explain_with_llm": ".explainer",
    "render_engineering_summary": ".explainer",
    "verify_explanation_grounding": ".explainer",
    "build_extraction_system_prompt": ".extractor_llm",
    "extract_with_provider": ".extractor_llm",
    "extract_rules_v2": ".extractor_rule",
    "resolve_visual_lock": ".lock_resolver",
    "validate_lock_payload": ".lock_resolver",
    "build_work_order_v2": ".order_builder",
    "HARD_MAX_REPAIR_ROUNDS": ".repair",
    "REPAIRABLE_AUDIT_CODES": ".repair",
    "SAFETY_BLOCK_CODES": ".repair",
    "build_repair_request": ".repair",
    "build_repair_system_prompt": ".repair",
    "run_controlled_repair": ".repair",
    "apply_operations_to_state": ".state",
    "draft_to_state": ".state",
    "DRAFT_TOP_KEYS": ".vocabulary",
    "SCHEMA_DIALOG_REVISION_V2": ".vocabulary",
    "SCHEMA_EVAL_REPORT_V2": ".vocabulary",
    "SCHEMA_ORDER_DRAFT_V2": ".vocabulary",
    "SCHEMA_PATCH_OP_V2": ".vocabulary",
    "VALID_INVENTORY_MODES": ".vocabulary",
    "VALID_OBJECTIVES": ".vocabulary",
    "VALID_PATCH_OPS": ".vocabulary",
    "VALID_TARGET_REQUIREMENTS": ".vocabulary",
    "VALID_UNCERTAINTY_REASONS": ".vocabulary",
    "WorkspaceVocabulary": ".vocabulary",
    "build_draft_json_schema": ".vocabulary",
    "empty_draft_v2": ".vocabulary",
    "extract_vocabulary": ".vocabulary",
}

__all__ = sorted(_LAZY_MOD)


def __getattr__(name: str) -> Any:
    mod_name = _LAZY_MOD.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(importlib.import_module(mod_name, __name__), name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
