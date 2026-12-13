"""Shared four-pin and multi-connector order-flow fixtures."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from harness.contracts import (
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    ElectricalAttr,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    MoveOperation,
    RecheckProofV2,
    RelaxationSuggestion,
    SolveResultV2,
    SolveSolutionV2,
    TerminalRef,
    UnsatCertificate,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)

from cases.benchmarks.verified_eda import load_eda_workspace
from harness.io_utils import json_bytes, sha256_bytes


def _mock_m1_solver(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    candidate_path: Path | None = None,
) -> tuple[SolveResultV2, RecheckProofV2]:
    """Tiny deterministic UART4 reference callback for order_flow tests (decoupled from solver pkg)."""
    hid = order.candidate_harnesses[0]
    stock = workspace.get_harness(hid)
    # Initial mapping A1..A4 -> B cavity
    before_map = {
        c.terminals_on_end("A")[0].cavity_id: c.terminals_on_end("B")[0].cavity_id
        for c in stock.conductors
    }
    target_ids = order.required_board_ids
    desired_maps = []
    for bid in target_ids:
        if bid == "subB0":
            desired_maps.append({"1": "1", "2": "2", "3": "3", "4": "4"})
        else:
            desired_maps.append({"1": "1", "2": "3", "3": "2", "4": "4"})
    if len(set(tuple(sorted(d.items())) for d in desired_maps)) > 1:
        cert = UnsatCertificate(
            stage="HARD_PHYSICAL",
            reason="subB0 与 subB1 的 TX/RX 针位交叉冲突，单根线束无法同时满足",
            hall_witnesses=(HallWitness(("A2", "A3"), ("B2",), tuple(target_ids), "A2/A3 同时争抢 B2/B3"),),
            minimal_conflict_boards=tuple(target_ids),
            minimal_unsat_constraints=("targets:subB0+subB1",),
            relaxations=(
                RelaxationSuggestion(1, "split_harness_family", "分别为 subB0 配 H01、subB1 配 H02", ("targets",), 0, "PASS", "H02", 0),
            ),
        )
        res = SolveResultV2(verdict="UNSAT", snapshot_id=workspace.snapshot_id, order_id=order.order_id, unsat_certificate=cert)
        proof = RecheckProofV2(passed=True, snapshot_id=workspace.snapshot_id, verdict="UNSAT", hall_verified=True)
        return res, proof

    want = desired_maps[0]
    locked_b = order.physical_locks_for_end("B")
    moved = [a for a in ("1", "2", "3", "4") if before_map[a] != want[a]]
    if moved and "B" not in order.movable_ends:
        cert = UnsatCertificate(stage="SOFT_POLICY", reason="禁止改针导致无法调整线序", minimal_unsat_constraints=("movable_ends:[]",))
        return (
            SolveResultV2(verdict="UNSAT", snapshot_id=workspace.snapshot_id, order_id=order.order_id, unsat_certificate=cert),
            RecheckProofV2(passed=True, snapshot_id=workspace.snapshot_id, verdict="UNSAT"),
        )
    if any(before_map[a] in locked_b or want[a] in locked_b for a in moved):
        cert = UnsatCertificate(
            stage="SOFT_POLICY",
            reason=f"锁定 B 端孔位 {sorted(locked_b)} 阻塞改针",
            minimal_unsat_constraints=(f"locked_b:{sorted(locked_b)}",),
            relaxations=(RelaxationSuggestion(1, "unlock_cavity", "解除 B 端锁孔", ("locks",), 200, "REPIN", hid, len(moved)),),
        )
        return (
            SolveResultV2(verdict="UNSAT", snapshot_id=workspace.snapshot_id, order_id=order.order_id, unsat_certificate=cert),
            RecheckProofV2(passed=True, snapshot_id=workspace.snapshot_id, verdict="UNSAT"),
        )
    if order.max_moved is not None and len(moved) > order.max_moved:
        cert = UnsatCertificate(stage="SOFT_POLICY", reason=f"需动 {len(moved)} 针超过上限 {order.max_moved}")
        return (
            SolveResultV2(verdict="UNSAT", snapshot_id=workspace.snapshot_id, order_id=order.order_id, unsat_certificate=cert),
            RecheckProofV2(passed=True, snapshot_id=workspace.snapshot_id, verdict="UNSAT"),
        )

    moves = tuple(
        MoveOperation(
            conductor_id=f"{hid}-W{a}",
            end_id="B",
            action="move",
            from_cavity=before_map[a],
            to_cavity=want[a],
            cost=100,
            step_order=idx,
            note="swap UART",
        )
        for idx, a in enumerate(moved, 1)
    )
    new_conds = tuple(
        ConductorV2(
            conductor_id=c.conductor_id,
            terminals=(c.terminals_on_end("A")[0], TerminalRef("B", want[c.terminals_on_end("A")[0].cavity_id])),
        )
        for c in stock.conductors
    )
    cand = CandidateWiringV2(
        snapshot_id=workspace.snapshot_id,
        harness_id=hid,
        topology=HarnessTopologyV2(hid, stock.ends, new_conds),
        moves=moves,
        source_order_id=order.order_id,
    )
    verdict = "PASS" if not moves else "REPIN"
    sol = SolveSolutionV2(
        rank=1,
        harness_id=hid,
        verdict=verdict,
        action_tier=ACTION_TIER_REUSE if not moves else ACTION_TIER_REPIN_SINGLE_END,
        total_cost=len(moves) * 100,
        moved_terminals=len(moves),
        cycle_complexity=1 if moves else 0,
        candidate=cand,
        moves=moves,
        compatible_boards=target_ids,
    )
    res = SolveResultV2(verdict=verdict, snapshot_id=workspace.snapshot_id, order_id=order.order_id, solutions=(sol,))
    raw = json_bytes(cand.to_dict())
    proof = RecheckProofV2(
        passed=True,
        snapshot_id=workspace.snapshot_id,
        verdict=verdict,
        candidate_sha256=sha256_bytes(raw),
        candidate_bytes=len(raw),
        moves_verified=len(moves),
        cost_verified=len(moves) * 100,
        matrix_verified=True,
    )
    return res, proof


def _build_symmetric_multi_connector_workspace() -> WorkspaceEvidenceV2:
    """Synthetic non-4-pin, multi-connector workspace with an unpolarized symmetric header."""
    cavs = tuple(CavitySpec(f"A{i}", f"A{i}", row=1, col=i) for i in range(1, 5)) + tuple(
        CavitySpec(f"B{i}", f"B{i}", row=2, col=i) for i in range(1, 5)
    )
    sym_spec = ConnectorSpec(
        part_number="HDR-2X4-SYM",
        manufacturer="Generic",
        series="HDR",
        gender="header",
        mounting="tht_vertical",
        pitch_um=2540,
        rows=2,
        circuits=8,
        cavities=cavs,
        keying=KeyingSpec("NONE", "symmetric_pin_header", polarized=False, anti_reverse=False, symmetric_ambiguous=True),
        evidence_tier="synthetic_benchmark",
    )

    def _pins(bid: str, cref: str) -> tuple[BoardPinV2, ...]:
        return tuple(
            BoardPinV2(
                board_id=bid,
                connector_ref=cref,
                cavity_id=c.cavity_id,
                pad_id=c.default_pad,
                net_name=f"NET_{c.cavity_id}",
                electrical=ElectricalAttr("CAN0", "CAN", "can_h", voltage_nom_mv=5000, signal_name="CAN_H"),
            )
            for c in cavs
        )

    host = BoardArtifactV2(
        "art-ctrl", "ctrl_v2", "ctrl", "v2", "host", "synthetic", "synthetic_benchmark",
        connectors=(
            BoardConnectorV2("ctrl_v2", "J101", "HDR-2X4-SYM", "HDR_2X4", _pins("ctrl_v2", "J101")),
            BoardConnectorV2("ctrl_v2", "J102", "HDR-2X4-SYM", "HDR_2X4", _pins("ctrl_v2", "J102")),
        ),
    )
    io_a = BoardArtifactV2(
        "art-ioa", "io_card_a", "io", "a", "daughter", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("io_card_a", "J201", "HDR-2X4-SYM", "HDR_2X4", _pins("io_card_a", "J201")),),
    )
    harness = HarnessTopologyV2(
        "H10",
        ends=(HarnessEndV2("A", "HDR-2X4-SYM", connector_ref="J101", circuits=8), HarnessEndV2("B", "HDR-2X4-SYM", connector_ref="J201", circuits=8)),
        conductors=tuple(ConductorV2(f"H10-W{i}", (TerminalRef("A", c.cavity_id), TerminalRef("B", c.cavity_id))) for i, c in enumerate(cavs, 1)),
    )
    return WorkspaceEvidenceV2(
        snapshot_id="sym-workspace-001",
        source="synthetic",
        boards=(host, io_a),
        connectors=(sym_spec,),
        inventory=(harness,),
        protected_signals=frozenset({"PWR", "GND"}),
        evidence_tier="synthetic_benchmark",
    )


class OrderFlowFixture():

    @classmethod
    def setUpClass(cls) -> None:
        cls.eda_ws = load_eda_workspace()
        cls.sym_ws = _build_symmetric_multi_connector_workspace()

    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-order-flow-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
