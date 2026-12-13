"""Shared four-pin report and rework fixture builders."""

from __future__ import annotations

from harness.io_utils import json_bytes, sha256_bytes
from harness.contracts import (
    ACTION_TIER_REPIN_SINGLE_END,
    CandidateWiringV2,
    CompatibilityFinding,
    ConductorV2,
    DualCertificate,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    MoveOperation,
    RecheckProofV2,
    SolveResultV2,
    SolveSolutionV2,
    TerminalRef,
)

from cases.benchmarks.verified_eda import load_eda_case


def _apply_moves_to_topology(
    topo: HarnessTopologyV2,
    moves: list[MoveOperation],
) -> HarnessTopologyV2:
    """Apply MoveOperations to a HarnessTopologyV2 to produce an after-topology for tests."""
    move_map = {(m.conductor_id, m.end_id): m for m in moves if m.action == "move"}
    new_conds = []
    for cond in topo.conductors:
        new_terms = []
        for t in cond.terminals:
            op = move_map.get((cond.conductor_id, t.end_id))
            if op is not None and op.from_cavity == t.cavity_id and op.to_cavity is not None:
                new_terms.append(
                    TerminalRef(
                        end_id=t.end_id,
                        cavity_id=op.to_cavity,
                        connector_ref=t.connector_ref,
                        crimp_part=t.crimp_part,
                        parked=t.parked,
                    )
                )
            else:
                new_terms.append(t)
        new_conds.append(
            ConductorV2(
                conductor_id=cond.conductor_id,
                terminals=tuple(new_terms),
                awg=cond.awg,
                rated_current_ma=cond.rated_current_ma,
                length_mm=cond.length_mm,
                twisted_pair_group=cond.twisted_pair_group,
                shield_of=cond.shield_of,
                repin_cost_weight=cond.repin_cost_weight,
                wire_color=cond.wire_color,
                signal_hint=cond.signal_hint,
            )
        )
    return HarnessTopologyV2(
        harness_id=topo.harness_id,
        ends=topo.ends,
        conductors=tuple(new_conds),
        source=topo.source,
        continuity_tier=topo.continuity_tier,
        stock_qty=topo.stock_qty,
        unit_cost_cents=topo.unit_cost_cents,
    )


def _make_eda_repin_artifacts():
    ws, order, _ = load_eda_case("cases/case02_repin.json")
    base_h = ws.get_harness("H01")
    moves = (
        MoveOperation("H01-W2", "B", "move", "2", "3", cost=100, step_order=1, note="TX->RX"),
        MoveOperation("H01-W3", "B", "move", "3", "2", cost=100, step_order=2, note="RX->TX"),
    )
    after_h = _apply_moves_to_topology(base_h, list(moves))
    cand = CandidateWiringV2(ws.snapshot_id, "H01", after_h, moves, order.order_id)
    sol = SolveSolutionV2(
        rank=1,
        harness_id="H01",
        verdict="REPIN",
        action_tier=ACTION_TIER_REPIN_SINGLE_END,
        total_cost=200,
        moved_terminals=2,
        cycle_complexity=1,
        candidate=cand,
        moves=moves,
        dual_certificate=DualCertificate("sap", ("H01-W1", "H01-W2", "H01-W3", "H01-W4"), ("1", "2", "3", "4"), (0, 0, 0, 0), (0, 100, 100, 0), 200, True),
        compatible_boards=("subB1",),
        incompatible_boards=("subB0",),
    )
    h_before_b1 = HazardAssessment(
        "subB1", "J1", "H01", "before", False, "S1", "SIGNAL_CONTENTION",
        (CompatibilityFinding("S1", "TX_TX_CONTENTION", "mainA.TX 与 subB1.TX 推挽互顶", "subB1", "J1", ("2",), ("H01-W2",), ("MAIN_TX", "SUB_TX")),),
    )
    h_after_b0 = HazardAssessment(
        "subB0", "J1", "H01", "after", False, "S1", "SIGNAL_CONTENTION",
        (CompatibilityFinding("S1", "TX_TX_CONTENTION", "改后线束误插 subB0 触发 TX-TX 冲突", "subB0", "J1", ("2",), ("H01-W3",), ("MAIN_TX", "SUB_TX")),),
    )
    h_before_b0 = HazardAssessment("subB0", "J1", "H01", "before", True, "SAFE", "COMPATIBLE")
    h_after_b1 = HazardAssessment("subB1", "J1", "H01", "after", True, "SAFE", "COMPATIBLE")
    cells = (
        MatrixCellV2("mainA", "subB1", "H01", True, False, True, "REPIN", 2, 200, h_before_b1, h_after_b1, False),
        MatrixCellV2("mainA", "subB0", "H01", False, True, False, "REPIN", 2, 200, h_before_b0, h_after_b0, True),
    )
    res = SolveResultV2(
        verdict="REPIN",
        snapshot_id=ws.snapshot_id,
        order_id=order.order_id,
        solutions=(sol,),
        before_hazards=(h_before_b1, h_before_b0),
        after_hazards=(h_after_b1, h_after_b0),
        matrix=cells,
    )
    proof = RecheckProofV2(
        passed=True,
        snapshot_id=ws.snapshot_id,
        verdict="REPIN",
        candidate_sha256=sha256_bytes(json_bytes(cand.to_dict())),
        candidate_bytes=len(json_bytes(cand.to_dict())),
        merged_net_count=4,
        s0_findings_count=0,
        s1_findings_count=0,
        dual_verified=True,
        moves_verified=2,
        cost_verified=200,
        matrix_verified=True,
        before_hazards=(h_before_b1,),
        after_hazards=(h_after_b0,),
        detail="独立并查集连通与互补松弛核验通过",
    )
    return ws, order, res, proof, cells
