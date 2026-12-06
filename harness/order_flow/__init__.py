"""V2 work-order flow: dynamic schema, 4-layer anti-hallucination audit, clarification, dialog, explainer & eval."""

from .audit import AuditFinding, AuditReport, audit_draft_v2
from .clarify import (
    ClarificationChecklist,
    ClarificationOption,
    ClarificationQuestion,
    build_clarification_checklist,
)
from .dialog import DialogSessionV2
from .dialog_store import (
    SEMANTICS_VERSION,
    DialogV2Error,
    PatchOp,
    SolveCallback,
    WhatIfComparison,
    WhatIfScenario,
    compute_build_digest,
    compute_confirmation_digest,
    render_confirmation_table,
)
from .eval_v2 import (
    EvalCaseResultV2,
    EvalCaseV2,
    EvalReportV2,
    EvalSuiteV2,
    RouteOutcomeV2,
    derive_reference_outcome,
    evaluate_suite_v2,
)
from .explainer import (
    EXPLANATION_JSON_SCHEMA,
    EXPLANATION_SCHEMA_VERSION,
    ExplanationResult,
    explain_with_llm,
    render_engineering_summary,
    verify_explanation_grounding,
)
from .extractor_llm import build_extraction_system_prompt, extract_with_provider
from .extractor_rule import extract_rules_v2
from .lock_resolver import resolve_visual_lock, validate_lock_payload
from .order_builder import build_work_order_v2
from .state import apply_operations_to_state, draft_to_state
from .vocabulary import (
    DRAFT_TOP_KEYS,
    SCHEMA_DIALOG_REVISION_V2,
    SCHEMA_EVAL_REPORT_V2,
    SCHEMA_ORDER_DRAFT_V2,
    SCHEMA_PATCH_OP_V2,
    VALID_INVENTORY_MODES,
    VALID_OBJECTIVES,
    VALID_PATCH_OPS,
    VALID_TARGET_REQUIREMENTS,
    VALID_UNCERTAINTY_REASONS,
    WorkspaceVocabulary,
    build_draft_json_schema,
    empty_draft_v2,
    extract_vocabulary,
)

__all__ = [
    "AuditFinding",
    "AuditReport",
    "ClarificationChecklist",
    "ClarificationOption",
    "ClarificationQuestion",
    "DRAFT_TOP_KEYS",
    "DialogSessionV2",
    "DialogV2Error",
    "EXPLANATION_JSON_SCHEMA",
    "EXPLANATION_SCHEMA_VERSION",
    "EvalCaseResultV2",
    "EvalCaseV2",
    "EvalReportV2",
    "EvalSuiteV2",
    "ExplanationResult",
    "PatchOp",
    "RouteOutcomeV2",
    "SCHEMA_DIALOG_REVISION_V2",
    "SCHEMA_EVAL_REPORT_V2",
    "SCHEMA_ORDER_DRAFT_V2",
    "SCHEMA_PATCH_OP_V2",
    "SEMANTICS_VERSION",
    "SolveCallback",
    "VALID_INVENTORY_MODES",
    "VALID_OBJECTIVES",
    "VALID_PATCH_OPS",
    "VALID_TARGET_REQUIREMENTS",
    "VALID_UNCERTAINTY_REASONS",
    "WhatIfComparison",
    "WhatIfScenario",
    "WorkspaceVocabulary",
    "apply_operations_to_state",
    "audit_draft_v2",
    "build_clarification_checklist",
    "build_draft_json_schema",
    "build_extraction_system_prompt",
    "build_work_order_v2",
    "compute_build_digest",
    "compute_confirmation_digest",
    "derive_reference_outcome",
    "draft_to_state",
    "empty_draft_v2",
    "evaluate_suite_v2",
    "explain_with_llm",
    "extract_rules_v2",
    "extract_vocabulary",
    "extract_with_provider",
    "render_confirmation_table",
    "render_engineering_summary",
    "resolve_visual_lock",
    "validate_lock_payload",
    "verify_explanation_grounding",
]
