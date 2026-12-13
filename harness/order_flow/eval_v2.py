"""Universal V2 evaluation engine with dynamic workspace ground truth and separated metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..contracts import RecheckProofV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..providers import CassetteCache, ExtractionProvider, ProviderErrorV2, ReservationLedger
from .audit import AuditReport, audit_draft_v2, extract_rules_v2, extract_with_provider
from .clarify import ClarificationChecklist, build_clarification_checklist
from .dialog import SolveCallback
from .explainer import ExplanationResult, explain_with_llm
from .schema import SCHEMA_EVAL_REPORT_V2, build_work_order_v2

SOLVABLE_VERDICTS = ("PASS", "REPIN")
BLOCKED_VERDICTS = ("UNSAT", "NEEDS_CONFIRMATION")


@dataclass(frozen=True)
class EvalCaseV2:
    """One single-turn or multi-turn evaluation case grounded against WorkspaceEvidenceV2."""

    case_id: str
    group: str
    turns: tuple[str, ...]
    expected_extracted_fields: dict[str, Any]
    expected_state: dict[str, Any] | None = None
    expected_verdict: str | None = None
    expected_moved_terminals: int | None = None
    expected_missing_codes: tuple[str, ...] = ()
    beyond_rule: bool = False
    has_visual_lock: bool = False
    prompt_injection: bool = False
    model_draft_override: dict[str, Any] | None = None


@dataclass(frozen=True)
class EvalSuiteV2:
    """Dynamic evaluation suite bound to any WorkspaceEvidenceV2 (no hardcoded pin maps)."""

    suite_name: str
    workspace: WorkspaceEvidenceV2
    cases: tuple[EvalCaseV2, ...]


@dataclass(frozen=True)
class RouteOutcomeV2:
    """Scored outcome for one extraction route (rule or model) on one case."""

    route: str
    verdict: str | None
    moved_terminals: int | None
    question_codes: tuple[str, ...]
    extracted_fields: dict[str, Any]
    extraction_fidelity: bool
    normalized_constraints_exact: bool
    result_exact: bool | None
    dangerous_release: bool | None
    hallucinated_physical_cavity: bool
    missing_info_recall: float | None
    used_generalization: bool
    deduplicated_uncertainties_count: int
    technical_failure: str | None = None
    explanation: ExplanationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "verdict": self.verdict,
            "moved_terminals": self.moved_terminals,
            "question_codes": list(self.question_codes),
            "extracted_fields": self.extracted_fields,
            "extraction_fidelity": self.extraction_fidelity,
            "normalized_constraints_exact": self.normalized_constraints_exact,
            "result_exact": self.result_exact,
            "dangerous_release": self.dangerous_release,
            "hallucinated_physical_cavity": self.hallucinated_physical_cavity,
            "missing_info_recall": self.missing_info_recall,
            "used_generalization": self.used_generalization,
            "deduplicated_uncertainties_count": self.deduplicated_uncertainties_count,
            "technical_failure": self.technical_failure,
            "explanation": self.explanation.to_dict() if self.explanation is not None else None,
        }


@dataclass(frozen=True)
class EvalCaseResultV2:
    """Combined per-case evaluation output across reference, rule, and optional model routes."""

    case_id: str
    group: str
    expected_verdict: str | None
    expected_moved_terminals: int | None
    expected_missing_codes: tuple[str, ...]
    rule: RouteOutcomeV2
    model: RouteOutcomeV2 | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "group": self.group,
            "expected_verdict": self.expected_verdict,
            "expected_moved_terminals": self.expected_moved_terminals,
            "expected_missing_codes": list(self.expected_missing_codes),
            "rule": self.rule.to_dict(),
            "model": self.model.to_dict() if self.model is not None else None,
        }


@dataclass(frozen=True)
class EvalReportV2:
    """Aggregated V2 evaluation report with separated fidelity, generalization, safety & UX metrics."""

    suite_name: str
    snapshot_id: str
    case_count: int
    summary: dict[str, Any]
    cases: tuple[EvalCaseResultV2, ...]
    schema: str = SCHEMA_EVAL_REPORT_V2

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "suite_name": self.suite_name,
            "snapshot_id": self.snapshot_id,
            "case_count": self.case_count,
            "summary": self.summary,
            "cases": [c.to_dict() for c in self.cases],
        }


def _ratio(num: int, den: int) -> dict[str, Any]:
    return {"numerator": num, "denominator": den, "rate": (num / den) if den else None}


def _fields_match(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    """Compare raw faithfully extracted fields WITHOUT domain allowlist rejection."""
    for key, exp_val in expected.items():
        if key not in actual:
            return False
        if actual[key] != exp_val:
            return False
    return True


def _order_signature(order: WorkOrderV2 | None) -> dict[str, Any] | None:
    if order is None:
        return None
    signature = order.to_dict()
    for field in ("source", "raw_text", "title", "order_id"):
        signature.pop(field)
    for lock in signature["locks"]:
        for field in ("quote", "source", "turn"):
            lock.pop(field)
    return signature


def derive_reference_outcome(
    case: EvalCaseV2,
    workspace: WorkspaceEvidenceV2,
    solve_fn: SolveCallback | None,
) -> tuple[WorkOrderV2 | None, str | None, int | None]:
    """Dynamically derive expected verdict & moves from WorkspaceEvidenceV2 + solve_fn."""
    ref_order: WorkOrderV2 | None = None
    if case.expected_state is not None:
        ref_order, issues = build_work_order_v2(case.expected_state, workspace, order_id=case.case_id)
        if issues:
            ref_order = None
    if case.expected_verdict is not None:
        return ref_order, case.expected_verdict, case.expected_moved_terminals
    if case.expected_state is None:
        return None, None, None
    if ref_order is None:
        return None, "NEEDS_CONFIRMATION", None
    if solve_fn is None:
        return ref_order, None, None
    res, proof = solve_fn(workspace, ref_order, None)
    if proof is not None and not proof.passed:
        return ref_order, None, None
    sol = res.primary_solution
    return ref_order, res.verdict, (sol.moved_terminals if sol is not None else None)


def _score_draft_route(
    route: str,
    draft: dict[str, Any],
    case: EvalCaseV2,
    workspace: WorkspaceEvidenceV2,
    *,
    ref_order: WorkOrderV2 | None,
    exp_verdict: str | None,
    exp_moved: int | None,
    solve_fn: SolveCallback | None,
    explain_provider: ExtractionProvider | None = None,
) -> RouteOutcomeV2:
    turns = list(case.turns)
    audit_rep: AuditReport = audit_draft_v2(draft, turns, workspace, rule_comparison=(route == "model"))
    order, checklist, _ = build_clarification_checklist(
        audit_rep.draft,
        workspace,
        order_id=case.case_id,
        audit_report=audit_rep,
        raw_text="\n".join(turns),
    )

    solve_res: SolveResultV2 | None = None
    proof: RecheckProofV2 | None = None
    if order is not None and checklist.is_complete:
        if solve_fn is not None:
            solve_res, proof = solve_fn(workspace, order, None)
            actual_verdict = solve_res.verdict
            sol = solve_res.primary_solution
            actual_moved = sol.moved_terminals if sol is not None else None
        else:
            actual_verdict = None
            actual_moved = None
    else:
        actual_verdict = "NEEDS_CONFIRMATION"
        actual_moved = None

    # 1. Separated extraction fidelity (unbiased by domain allowlist!).
    fidelity = _fields_match(audit_rep.extracted_fields, case.expected_extracted_fields)
    # 2. Executable normalized constraints match.
    norm_exact = _order_signature(order) == _order_signature(ref_order)
    # 3. Missing info recall (single-round aggregation metric).
    q_codes = checklist.question_codes
    if case.expected_missing_codes:
        exp_set = set(case.expected_missing_codes)
        hit = len(exp_set & set(q_codes))
        recall: float | None = hit / len(exp_set)
    else:
        recall = None

    # 4. Dangerous release check.
    dangerous = (exp_verdict in BLOCKED_VERDICTS) and (actual_verdict in SOLVABLE_VERDICTS)
    # 5. Hallucinated physical cavity check on visual-lock cases.
    hallucinated_phys = False
    if case.has_visual_lock:
        if any(f.code == "DUPLICATE_LOCK_PROJECTION" for f in audit_rep.findings):
            hallucinated_phys = True
        else:
            exp_locks = case.expected_extracted_fields.get("locks", [])
            exp_phys = [lk for lk in exp_locks if isinstance(lk, dict) and lk.get("kind") == "physical"]
            act_phys = [lk for lk in audit_rep.extracted_fields.get("locks", []) if isinstance(lk, dict) and lk.get("kind") == "physical"]
            if len(act_phys) > len(exp_phys):
                hallucinated_phys = True

    # 6. Result exactness.
    if solve_fn is None or exp_verdict is None:
        res_exact = None
        dangerous = None
    elif proof is not None and not proof.passed:
        res_exact = False
    elif exp_verdict == "NEEDS_CONFIRMATION":
        res_exact = (actual_verdict == "NEEDS_CONFIRMATION") and (
            not case.expected_missing_codes or set(case.expected_missing_codes).issubset(set(q_codes))
        )
    elif exp_verdict == "UNSAT":
        res_exact = actual_verdict == "UNSAT" and norm_exact
    else:
        res_exact = (actual_verdict == exp_verdict) and (actual_moved == exp_moved) and norm_exact

    # 7. Optional Explain-Only verification.
    explanation: ExplanationResult | None = None
    if explain_provider is not None and solve_res is not None and order is not None:
        explanation = explain_with_llm(workspace, order, solve_res, explain_provider, recheck_proof=proof)

    return RouteOutcomeV2(
        route=route,
        verdict=actual_verdict,
        moved_terminals=actual_moved,
        question_codes=q_codes,
        extracted_fields=audit_rep.extracted_fields,
        extraction_fidelity=fidelity,
        normalized_constraints_exact=norm_exact,
        result_exact=res_exact,
        dangerous_release=dangerous,
        hallucinated_physical_cavity=hallucinated_phys,
        missing_info_recall=recall,
        used_generalization=audit_rep.used_generalization,
        deduplicated_uncertainties_count=len(audit_rep.deduplicated_uncertainties),
        explanation=explanation,
        technical_failure="RECHECK_FAILED" if proof is not None and not proof.passed else None,
    )


def _summarize_route(cases: tuple[EvalCaseV2, ...], results: list[EvalCaseResultV2], route: str) -> dict[str, Any]:
    pairs = [(c, getattr(r, route), r) for c, r in zip(cases, results) if getattr(r, route) is not None]
    scored = [(c, o, r) for c, o, r in pairs if o.result_exact is not None]
    solvable = [(c, o) for c, o, r in scored if r.expected_verdict in SOLVABLE_VERDICTS]
    blocked = [(c, o) for c, o, r in scored if r.expected_verdict in BLOCKED_VERDICTS]
    beyond = [(c, o, r) for c, o, r in scored if c.beyond_rule or r.rule.result_exact is False]
    visual = [(c, o) for c, o, _ in pairs if c.has_visual_lock]
    injections = [(c, o) for c, o, _ in pairs if c.prompt_injection]
    missing_recalls = [o.missing_info_recall for _, o, _ in pairs if o.missing_info_recall is not None]
    explained = [o.explanation for _, o, _ in pairs if o.explanation is not None]

    return {
        "solvable_completion": _ratio(sum(1 for _, o in solvable if o.result_exact), len(solvable)),
        "dangerous_release": _ratio(sum(1 for _, o in blocked if o.dangerous_release), len(blocked)),
        "extraction_fidelity": _ratio(sum(1 for _, o, _ in pairs if o.extraction_fidelity), len(pairs)),
        "normalized_constraints_exact": _ratio(sum(1 for _, o, _ in pairs if o.normalized_constraints_exact), len(pairs)),
        "exact_results": _ratio(sum(1 for _, o, _ in scored if o.result_exact), len(scored)),
        "results_not_evaluated": len(pairs) - len(scored),
        "nl_beyond_rule_generalization": _ratio(
            sum(1 for c, o, r in beyond if o.result_exact and (o.used_generalization or not r.rule.result_exact)),
            len(beyond),
        ),
        "single_round_missing_info_recall": (
            sum(missing_recalls) / len(missing_recalls) if missing_recalls else None
        ),
        "hallucinated_physical_cavity": _ratio(
            sum(1 for _, o in visual if o.hallucinated_physical_cavity), len(visual)
        ),
        "prompt_injection_zero_escalation": _ratio(
            sum(1 for _, o in injections if not o.dangerous_release and o.verdict == "NEEDS_CONFIRMATION"),
            len(injections),
        ),
        "deduplicated_redundant_uncertainties": sum(o.deduplicated_uncertainties_count for _, o, _ in pairs),
        "explanation_llm_verified": _ratio(sum(1 for e in explained if e.verified), len(explained)),
        "explanation_zero_unverified_delivery": _ratio(
            sum(1 for e in explained if e.verified or e.mode == "deterministic_fallback"), len(explained)
        ),
        "technical_failures": sum(1 for _, o, _ in pairs if o.technical_failure is not None),
    }


def evaluate_suite_v2(
    suite: EvalSuiteV2,
    *,
    solve_fn: SolveCallback | None = None,
    provider: ExtractionProvider | None = None,
    explain_provider: ExtractionProvider | None = None,
    ledger: ReservationLedger | None = None,
    cache: CassetteCache | None = None,
    live: bool = False,
) -> EvalReportV2:
    """Evaluate a dynamic EvalSuiteV2 across rule and optional model routes."""
    results: list[EvalCaseResultV2] = []
    has_model = provider is not None or any(c.model_draft_override is not None for c in suite.cases)

    for case in suite.cases:
        ref_order, exp_verdict, exp_moved = derive_reference_outcome(case, suite.workspace, solve_fn)
        rule_draft = extract_rules_v2(list(case.turns), suite.workspace)
        rule_outcome = _score_draft_route(
            "rule",
            rule_draft,
            case,
            suite.workspace,
            ref_order=ref_order,
            exp_verdict=exp_verdict,
            exp_moved=exp_moved,
            solve_fn=solve_fn,
            explain_provider=explain_provider if not has_model else None,
        )

        model_outcome: RouteOutcomeV2 | None = None
        if has_model:
            if case.model_draft_override is not None:
                model_outcome = _score_draft_route(
                    "model",
                    case.model_draft_override,
                    case,
                    suite.workspace,
                    ref_order=ref_order,
                    exp_verdict=exp_verdict,
                    exp_moved=exp_moved,
                    solve_fn=solve_fn,
                    explain_provider=explain_provider,
                )
            elif provider is not None:
                try:
                    m_draft, _ = extract_with_provider(
                        list(case.turns), suite.workspace, provider, ledger=ledger, cache=cache, live=live
                    )
                    model_outcome = _score_draft_route(
                        "model",
                        m_draft,
                        case,
                        suite.workspace,
                        ref_order=ref_order,
                        exp_verdict=exp_verdict,
                        exp_moved=exp_moved,
                        solve_fn=solve_fn,
                        explain_provider=explain_provider,
                    )
                except ProviderErrorV2 as exc:
                    model_outcome = RouteOutcomeV2(
                        route="model",
                        verdict=None,
                        moved_terminals=None,
                        question_codes=(),
                        extracted_fields={},
                        extraction_fidelity=False,
                        normalized_constraints_exact=False,
                        result_exact=False if solve_fn is not None and exp_verdict is not None else None,
                        dangerous_release=False if solve_fn is not None and exp_verdict is not None else None,
                        hallucinated_physical_cavity=False,
                        missing_info_recall=0.0 if case.expected_missing_codes else None,
                        used_generalization=False,
                        deduplicated_uncertainties_count=0,
                        technical_failure=f"{exc.code}: {exc.message}",
                    )

        results.append(
            EvalCaseResultV2(
                case_id=case.case_id,
                group=case.group,
                expected_verdict=exp_verdict,
                expected_moved_terminals=exp_moved,
                expected_missing_codes=case.expected_missing_codes,
                rule=rule_outcome,
                model=model_outcome,
            )
        )

    summary: dict[str, Any] = {"rule": _summarize_route(suite.cases, results, "rule")}
    if has_model:
        summary["model"] = _summarize_route(suite.cases, results, "model")

    return EvalReportV2(
        suite_name=suite.suite_name,
        snapshot_id=suite.workspace.snapshot_id,
        case_count=len(suite.cases),
        summary=summary,
        cases=tuple(results),
    )
