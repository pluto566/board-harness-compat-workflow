"""Solver output, diagnostics, certificates, hazards, matrix, recheck, and fleet cover contracts."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..io_utils import IssueV2
from .base import (
    HAZARD_SEVERITIES,
    SCHEMA_CANDIDATE_WIRING_V2,
    SCHEMA_RECHECK_PROOF_V2,
    SCHEMA_SOLVE_RESULT_V2,
    SEVERITY_LEVELS,
    VERDICTS,
    _ContractBase,
    _check_choice,
    _check_int,
    _check_non_empty_str,
    _check_opt_int,
)
from .topology import HarnessTopologyV2


@dataclass(frozen=True)
class CompatibilityFinding(_ContractBase):
    """Single electrical, protocol, mechanical or policy compatibility finding (S0..S3)."""

    severity: str
    code: str
    message: str
    board_id: str | None = None
    connector_ref: str | None = None
    cavity_ids: tuple[str, ...] = ()
    conductor_ids: tuple[str, ...] = ()
    net_names: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    @property
    def unverified_spec(self) -> bool:
        return self.code in ("UNKNOWN_HEADER", "UNKNOWN_HOUSING", "CONNECTOR_RATING_UNKNOWN",
                             "WIRE_RATING_UNKNOWN", "LOGIC_TOLERANCE_UNKNOWN")

    def __post_init__(self) -> None:
        _check_choice("severity", self.severity, SEVERITY_LEVELS)
        _check_non_empty_str("code", self.code)
        _check_non_empty_str("message", self.message)


@dataclass(frozen=True)
class MoveOperation(_ContractBase):
    """Single atomic terminal rework step with bench sequencing order."""

    conductor_id: str
    end_id: str
    action: str
    from_cavity: str | None
    to_cavity: str | None
    cost: int = 0
    step_order: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("conductor_id", self.conductor_id)
        _check_non_empty_str("end_id", self.end_id)
        _check_choice("action", self.action, ("move", "park", "add", "remove", "rehouse"))
        _check_int("cost", self.cost, min_value=0)
        _check_int("step_order", self.step_order, min_value=0)


@dataclass(frozen=True)
class DualCertificate(_ContractBase):
    """Integer dual potentials certifying global optimality via complementary slackness."""

    algorithm: str
    left_keys: tuple[str, ...]
    right_keys: tuple[str, ...]
    dual_u: tuple[int, ...]
    dual_v: tuple[int, ...]
    objective_value: int
    slack_verified: bool = False

    def __post_init__(self) -> None:
        _check_non_empty_str("algorithm", self.algorithm)
        _check_int("objective_value", self.objective_value)
        if len(self.left_keys) != len(self.dual_u):
            raise ValueError("left_keys 与 dual_u 长度不一致")
        if len(self.right_keys) != len(self.dual_v):
            raise ValueError("right_keys 与 dual_v 长度不一致")
        for idx, val in enumerate(self.dual_u):
            _check_int(f"dual_u[{idx}]", val)
        for idx, val in enumerate(self.dual_v):
            _check_int(f"dual_v[{idx}]", val)


@dataclass(frozen=True)
class HallWitness(_ContractBase):
    """Mathematically verifiable Hall's theorem witness proving infeasibility (|N(S)| < |S|)."""

    left_set: tuple[str, ...]
    right_neighbors: tuple[str, ...]
    target_boards: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.left_set:
            raise ValueError("HallWitness.left_set 不能为空")
        if len(set(self.right_neighbors)) >= len(set(self.left_set)):
            raise ValueError(
                f"Hall 见证集要求 |N(S)| < |S|，收到 |N(S)|={len(set(self.right_neighbors))}, |S|={len(set(self.left_set))}"
            )


@dataclass(frozen=True)
class RelaxationSuggestion(_ContractBase):
    """Ranked minimal correction subset (MCS) engineering relaxation advice."""

    rank: int
    kind: str
    description: str
    relaxed_constraints: tuple[str, ...] = ()
    estimated_cost: int = 0
    resulting_verdict: str = ""
    suggested_harness_id: str | None = None
    suggested_moves: int | None = None

    def __post_init__(self) -> None:
        _check_int("rank", self.rank, min_value=1)
        _check_non_empty_str("kind", self.kind)
        _check_non_empty_str("description", self.description)
        _check_int("estimated_cost", self.estimated_cost, min_value=0)
        _check_opt_int("suggested_moves", self.suggested_moves, min_value=0)


@dataclass(frozen=True)
class UnsatCertificate(_ContractBase):
    """Structured infeasibility proof with Hall witnesses, MUS and ranked MCS relaxations."""

    stage: str
    reason: str
    hall_witnesses: tuple[HallWitness, ...] = ()
    minimal_conflict_boards: tuple[str, ...] = ()
    minimal_unsat_constraints: tuple[str, ...] = ()
    findings: tuple[CompatibilityFinding, ...] = ()
    relaxations: tuple[RelaxationSuggestion, ...] = ()
    diagnosed_harness_id: str = ""
    order_sha256: str = ""

    def __post_init__(self) -> None:
        _check_choice("stage", self.stage, ("HARD_PHYSICAL", "SOFT_POLICY", "MECHANICAL", "ELECTRICAL_REDLINE"))
        _check_non_empty_str("reason", self.reason)


@dataclass(frozen=True)
class CandidateWiringV2(_ContractBase):
    """Serializable candidate harness topology written to disk for independent recheck."""

    snapshot_id: str
    harness_id: str
    topology: HarnessTopologyV2
    moves: tuple[MoveOperation, ...] = ()
    source_order_id: str = ""
    schema: str = SCHEMA_CANDIDATE_WIRING_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("harness_id", self.harness_id)


@dataclass(frozen=True)
class SolveSolutionV2(_ContractBase):
    """One ranked feasible wiring solution with cost breakdown and optional dual certificate."""

    rank: int
    harness_id: str
    verdict: str
    action_tier: int
    total_cost: int
    moved_terminals: int
    cycle_complexity: int
    candidate: CandidateWiringV2
    moves: tuple[MoveOperation, ...]
    dual_certificate: DualCertificate | None = None
    compatible_boards: tuple[str, ...] = ()
    incompatible_boards: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_int("rank", self.rank, min_value=1)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_choice("verdict", self.verdict, ("PASS", "REPIN"))
        _check_int("action_tier", self.action_tier, min_value=0)
        _check_int("total_cost", self.total_cost, min_value=0)
        _check_int("moved_terminals", self.moved_terminals, min_value=0)
        _check_int("cycle_complexity", self.cycle_complexity, min_value=0)


@dataclass(frozen=True)
class HazardAssessment(_ContractBase):
    """Safety and cross-plugging hazard assessment for mating a harness with a board revision."""

    board_id: str
    connector_ref: str
    harness_id: str
    state: str
    compatible: bool
    max_severity: str
    hazard_class: str
    findings: tuple[CompatibilityFinding, ...] = ()

    @property
    def direct_verdict(self) -> str:
        """An unverified rating or part cannot establish direct incompatibility."""
        if any(f.unverified_spec for f in self.findings):
            return "NEEDS_CONFIRMATION"
        return "PASS" if self.compatible else "UNSAT"

    def __post_init__(self) -> None:
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("connector_ref", self.connector_ref)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_choice("state", self.state, ("before", "after"))
        _check_choice("max_severity", self.max_severity, HAZARD_SEVERITIES)
        _check_non_empty_str("hazard_class", self.hazard_class)


@dataclass(frozen=True)
class MatrixCellV2(_ContractBase):
    """Single cell in a multi-version compatibility and mis-mating hazard matrix."""

    host_board_id: str
    target_board_id: str
    harness_id: str
    required: bool
    before_compatible: bool
    after_compatible: bool | None = None
    verdict: str = ""
    moved_terminals: int | None = None
    total_cost: int | None = None
    before_hazard: HazardAssessment | None = None
    after_hazard: HazardAssessment | None = None
    regression_risk: bool = False
    host_connector_ref: str = ""
    target_connector_ref: str = ""
    target_end_id: str = ""

    def with_hazard_pair(
        self, before: tuple[HazardAssessment, ...], after: tuple[HazardAssessment, ...],
    ) -> MatrixCellV2:
        """Resolve compact rows only when both stages identify one exact connector."""
        if self.before_hazard is not None or self.after_hazard is not None or self.after_compatible is None:
            return self
        key = (self.harness_id, self.target_board_id, self.target_connector_ref)
        pair = []
        for stage, group in (("before", before), ("after", after)):
            hits = [h for h in group if h and h.state == stage and (h.harness_id, h.board_id, h.connector_ref) == key]
            if len(hits) != 1:
                return self
            pair.append(hits[0])
        return replace(self, before_hazard=pair[0], after_hazard=pair[1])

    def __post_init__(self) -> None:
        _check_non_empty_str("host_board_id", self.host_board_id)
        _check_non_empty_str("target_board_id", self.target_board_id)
        _check_non_empty_str("harness_id", self.harness_id)
        if self.verdict:
            _check_choice("verdict", self.verdict, VERDICTS)
        _check_opt_int("moved_terminals", self.moved_terminals, min_value=0)
        _check_opt_int("total_cost", self.total_cost, min_value=0)


@dataclass(frozen=True)
class SolveResultV2(_ContractBase):
    """Complete deterministic solver result supporting Top-K, hazards, matrix and UNSAT proof."""

    verdict: str
    snapshot_id: str
    order_id: str
    solver_backend: str = "stdlib_exact"
    solver_level: str = "L1"
    solutions: tuple[SolveSolutionV2, ...] = ()
    unsat_certificate: UnsatCertificate | None = None
    before_hazards: tuple[HazardAssessment, ...] = ()
    after_hazards: tuple[HazardAssessment, ...] = ()
    matrix: tuple[MatrixCellV2, ...] = ()
    issues: tuple[IssueV2, ...] = ()
    reason: str = ""
    alternative_optima_count: int = 0
    budget_exhausted: bool = False
    optimality_proven: bool = True
    schema: str = SCHEMA_SOLVE_RESULT_V2

    def __post_init__(self) -> None:
        _check_choice("verdict", self.verdict, VERDICTS)
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("order_id", self.order_id)
        _check_int("alternative_optima_count", self.alternative_optima_count, min_value=0)

    @property
    def primary_solution(self) -> SolveSolutionV2 | None:
        return self.solutions[0] if self.solutions else None


@dataclass(frozen=True)
class RecheckProofV2(_ContractBase):
    """Independent certifying verification proof from Union-Find simulation and certificate checks."""

    passed: bool
    snapshot_id: str
    verdict: str
    candidate_sha256: str | None = None
    candidate_bytes: int | None = None
    merged_net_count: int = 0
    s0_findings_count: int = 0
    s1_findings_count: int = 0
    s2_findings_count: int = 0
    s3_findings_count: int = 0
    findings: tuple[CompatibilityFinding, ...] = ()
    dual_verified: bool | None = None
    hall_verified: bool | None = None
    moves_verified: int | None = None
    cost_verified: int | None = None
    matrix_verified: bool = False
    before_hazards: tuple[HazardAssessment, ...] = ()
    after_hazards: tuple[HazardAssessment, ...] = ()
    detail: str = ""
    schema: str = SCHEMA_RECHECK_PROOF_V2
    infeasibility_verified: bool | None = None
    feasibility_verified: bool | None = None
    optimality_verified: bool | None = None
    proof_scope: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_choice("verdict", self.verdict, VERDICTS)
        _check_opt_int("candidate_bytes", self.candidate_bytes, min_value=0)
        _check_int("merged_net_count", self.merged_net_count, min_value=0)
        _check_int("s0_findings_count", self.s0_findings_count, min_value=0)
        _check_int("s1_findings_count", self.s1_findings_count, min_value=0)
        _check_int("s2_findings_count", self.s2_findings_count, min_value=0)
        _check_int("s3_findings_count", self.s3_findings_count, min_value=0)
        _check_opt_int("moves_verified", self.moves_verified, min_value=0)
        _check_opt_int("cost_verified", self.cost_verified, min_value=0)
        if self.proof_scope:
            _check_choice(
                "proof_scope",
                self.proof_scope,
                (
                    "optimal_certified",
                    "feasible_only",
                    "infeasibility_certified",
                    "diagnostic_only",
                    "confirmation_required",
                    "failed",
                ),
            )


@dataclass(frozen=True)
class FleetCoverResultV2(_ContractBase):
    """Minimal harness SKU family cover result over an M x N board pairing universe."""

    covered_pairs: tuple[tuple[str, str], ...]
    uncovered_pairs: tuple[tuple[str, str], ...]
    selected_harnesses: tuple[str, ...]
    assignments: tuple[tuple[str, str, str], ...]
    total_sku_count: int
    total_cost: int
    s0_mismating_pairs: tuple[tuple[str, str, str], ...] = ()
    feasible: bool = True
    reason: str = ""
    covered_slots: tuple[tuple[str, str, str, str, str, str], ...] = ()
    uncovered_slots: tuple[tuple[str, str, str, str, str, str], ...] = ()
    slot_assignments: tuple[tuple[str, str, str, str, str, str, str], ...] = ()

    def __post_init__(self) -> None:
        _check_int("total_sku_count", self.total_sku_count, min_value=0)
        _check_int("total_cost", self.total_cost, min_value=0)
