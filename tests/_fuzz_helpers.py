"""Shared deterministic factories and independent state-machine verifiers for fuzz tests."""

from __future__ import annotations

import tempfile
import unittest
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConnectorSpec,
    ElectricalAttr,
    HarnessTopologyV2,
    KeyingSpec,
    MoveOperation,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import recheck_v2, write_candidate_v2
from harness.reporting import plan_rework_steps
from harness.reporting.sop_planner import ReworkStep
from harness.solver import solve_v2

FUZZ_SEED = 20261207
PROTECTED_SIGS = frozenset({"PWR", "GND"})
_KNOWN_PHASES = frozenset(
    {"extract_to_temp", "move_to_vacant", "insert_from_temp", "park", "remove", "add", "rehouse"}
)


def make_spec(
    part: str,
    series: str,
    gender: str,
    circuits: int,
    mating: str,
    *,
    rated_ma: int = 5000,
    min_awg: int = 16,
    max_awg: int = 30,
    max_crimps: int = 1,
    cav_overrides: Mapping[str, tuple[int, int, int, int]] | None = None,
) -> ConnectorSpec:
    cavs = tuple(
        CavitySpec(
            str(i), str(i), 1, i, (i - 1) * 2500, 0,
            *(cav_overrides[str(i)] if cav_overrides and str(i) in cav_overrides else (rated_ma, min_awg, max_awg, max_crimps)),
        )
        for i in range(1, circuits + 1)
    )
    mount = "tht_vertical" if gender == "header" else "cable_free"
    return ConnectorSpec(
        part, "FuzzMfg", series, gender, mount, 2500, 1, circuits, cavs,
        KeyingSpec(f"{series}-{circuits}", "slot_top", (series,)), (mating,), rated_current_ma=rated_ma,
        rated_voltage_mv=250000,
    )


def make_board_conn(
    board_id: str, ref: str, part: str, pin_defs: Sequence[tuple[str, str, ElectricalAttr]]
) -> BoardConnectorV2:
    pins = tuple(BoardPinV2(board_id, ref, cav, cav, net, attr) for cav, net, attr in pin_defs)
    return BoardConnectorV2(board_id, ref, part, part, pins)


def make_board(board_id: str, role: str, conns: Sequence[BoardConnectorV2]) -> BoardArtifactV2:
    return BoardArtifactV2(
        f"art-{board_id}", board_id, "fuzz_fam", "r1", role, "synthetic_fuzz", "synthetic_benchmark", tuple(conns)
    )


def make_ws(
    snap: str,
    boards: Sequence[BoardArtifactV2],
    specs: Sequence[ConnectorSpec],
    inv: Sequence[HarnessTopologyV2],
    protected: frozenset[str] = PROTECTED_SIGS,
) -> WorkspaceEvidenceV2:
    return WorkspaceEvidenceV2(snap, "fuzz", tuple(boards), tuple(specs), tuple(inv), protected)


def attr_pwr(role: str, mv: int, ma: int | None, bus: str = "P5V") -> ElectricalAttr:
    return ElectricalAttr(bus, "PWR", role, mv, mv - 200, mv + 200, mv + 300, ma, "ISO0", signal_name="PWR")


def attr_gnd() -> ElectricalAttr:
    return ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, None, "ISO0", signal_name="GND")


def attr_uart(role: str, bus: str, mv: int = 3300) -> ElectricalAttr:
    return ElectricalAttr(
        bus, "UART", role, mv, 0, mv, mv + 300, None, "ISO0",
        pull_type="push_pull" if role == "tx" else None,
        signal_name=f"{bus}_{role.upper()}", direction="out" if role == "tx" else "in",
    )


def attr_i2c(role: str, bus: str) -> ElectricalAttr:
    return ElectricalAttr(
        bus, "I2C", role, 3300, 0, 3300, 3600, None, "ISO0",
        pull_type="open_drain", signal_name=f"{bus}_{role.upper()}", direction="bidir",
    )


def attr_can(role: str, bus: str, dp_id: str) -> ElectricalAttr:
    return ElectricalAttr(
        bus, "CAN", role, 2500, 0, 5000, 12000, None, "ISO0",
        diff_pair_id=dp_id, signal_name=f"{bus}_{role.upper()}", direction="bidir",
    )


def attr_nc() -> ElectricalAttr:
    return ElectricalAttr("NC", "NC", "nc", signal_name="NC")


def occ_from_topology(topo: HarnessTopologyV2, end_id: str) -> dict[str, Counter[str]]:
    occ: dict[str, Counter[str]] = {}
    for cond in topo.conductors:
        for term in cond.terminals_on_end(end_id):
            if not term.parked:
                occ.setdefault(term.cavity_id, Counter())[cond.conductor_id] += 1
    return occ


def normalize_occ(occ: Mapping[str, Counter[str]]) -> dict[str, Counter[str]]:
    return {cav: Counter({cid: cnt for cid, cnt in bag.items() if cnt > 0}) for cav, bag in occ.items() if +bag}


def simulate_sop_steps_on_end(
    tc: unittest.TestCase,
    initial_occ: Mapping[str, Sequence[str] | Counter[str]],
    steps: Sequence[ReworkStep],
    expected_final_occ: Mapping[str, Sequence[str] | Counter[str]],
    end_id: str,
    *,
    label: str = "",
) -> int:
    """Independently simulate bench SOP steps on one end and assert strict physical invariants."""
    occ: dict[str, Counter[str]] = {cav: Counter(wires) for cav, wires in initial_occ.items()}
    expected: dict[str, Counter[str]] = {cav: Counter(wires) for cav, wires in expected_final_occ.items()}
    temp_park: Counter[str] = Counter()
    max_temp = 0

    def _assert_target_clear(target_cav: str, st: ReworkStep) -> None:
        cur_bag = occ.get(target_cav, Counter())
        exp_bag = expected.get(target_cav, Counter())
        old_residents = cur_bag - exp_bag
        tc.assertEqual(
            dict(old_residents), {},
            f"[{label}] end={end_id} step={st.step_no} ({st.phase} {st.conductor_id}->{target_cav}): "
            f"old resident(s) present: {dict(old_residents)}",
        )
        if sum(exp_bag.values()) <= 1:
            tc.assertEqual(
                sum(cur_bag.values()), 0,
                f"[{label}] end={end_id} step={st.step_no}: single-crimp target not empty: {dict(cur_bag)}",
            )

    for st in steps:
        if st.end_id != end_id:
            continue
        tc.assertIn(st.phase, _KNOWN_PHASES, f"[{label}] unknown SOP phase {st.phase!r}")
        if st.phase == "extract_to_temp":
            tc.assertEqual(st.to_cavity, "TEMP_PARK", f"[{label}] bad temp target {st}")
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1, f"[{label}] missing src {st}")
            occ[st.from_cavity][st.conductor_id] -= 1
            temp_park[st.conductor_id] += 1
            max_temp = max(max_temp, sum(temp_park.values()))
        elif st.phase == "move_to_vacant":
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1, f"[{label}] missing src {st}")
            _assert_target_clear(st.to_cavity, st)
            occ[st.from_cavity][st.conductor_id] -= 1
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1
        elif st.phase == "insert_from_temp":
            tc.assertEqual(st.from_cavity, "TEMP_PARK", f"[{label}] bad temp src {st}")
            tc.assertGreaterEqual(temp_park[st.conductor_id], 1, f"[{label}] missing in TEMP_PARK {st}")
            _assert_target_clear(st.to_cavity, st)
            temp_park[st.conductor_id] -= 1
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1
        elif st.phase in ("park", "remove"):
            tc.assertGreaterEqual(occ.get(st.from_cavity, Counter())[st.conductor_id], 1, f"[{label}] missing src {st}")
            occ[st.from_cavity][st.conductor_id] -= 1
        elif st.phase == "add":
            _assert_target_clear(st.to_cavity, st)
            occ.setdefault(st.to_cavity, Counter())[st.conductor_id] += 1

    tc.assertEqual(sum(temp_park.values()), 0, f"[{label}] end={end_id} stranded TEMP_PARK: {dict(temp_park)}")
    tc.assertEqual(normalize_occ(occ), normalize_occ(expected), f"[{label}] end={end_id} final topology mismatch")
    return max_temp


def verify_sop_topology_transition(
    tc: unittest.TestCase,
    before_topo: HarnessTopologyV2,
    after_topo: HarnessTopologyV2,
    moves: Sequence[MoveOperation],
    *,
    label: str = "",
) -> int:
    """Verify SOP steps in both explicit-moves and inferred-topology modes across all ends."""
    runs = 0
    end_ids = sorted({e.end_id for e in before_topo.ends} | {e.end_id for e in after_topo.ends})
    for mode, passed_moves in (("explicit", moves), ("inferred", ())):
        steps = plan_rework_steps(before_topo, after_topo, passed_moves)
        tc.assertEqual([s.step_no for s in steps], list(range(1, len(steps) + 1)), f"[{label}/{mode}] non-seq step_no")
        for eid in end_ids:
            simulate_sop_steps_on_end(
                tc, occ_from_topology(before_topo, eid), steps, occ_from_topology(after_topo, eid),
                eid, label=f"{label}/{mode}",
            )
        runs += 1
    return runs


def assert_three_way_consistency(
    tc: unittest.TestCase,
    ws: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    *,
    label: str,
    l3_node_budget: int = 4000,
    max_y_branch_combos: int | None = None,
    disk_roundtrip: bool = False,
) -> tuple[SolveResultV2, int]:
    """Assert 100% solver <-> independent recheck <-> SOP state-machine consistency."""
    solve_kw: dict[str, int] = {"l3_node_budget": l3_node_budget}
    rc_kw: dict[str, int] = {}
    if max_y_branch_combos is not None:
        solve_kw["max_y_branch_combos"] = max_y_branch_combos
        rc_kw["max_y_branch_combos"] = max_y_branch_combos

    res = solve_v2(ws, order, **solve_kw)
    sop_runs = 0

    if res.verdict in ("PASS", "REPIN"):
        tc.assertIsNotNone(res.primary_solution, f"[{label}] {res.verdict} lacks primary_solution")
        assert res.primary_solution is not None
        sol = res.primary_solution
        if disk_roundtrip:
            with tempfile.TemporaryDirectory(prefix="fuzz_cand_") as tmpdir:
                cand_path = Path(tmpdir) / f"{order.order_id}.json"
                digest = write_candidate_v2(cand_path, sol.candidate)
                proof = recheck_v2(ws, order, cand_path, res, written_digest=digest, **rc_kw)
        else:
            proof = recheck_v2(ws, order, sol.candidate, res, **rc_kw)
        tc.assertTrue(proof.passed, f"[{label}] recheck failed on {res.verdict}: {proof.detail}")
        tc.assertTrue(proof.matrix_verified, f"[{label}] matrix_verified must be True")
        tc.assertEqual(
            (proof.s0_findings_count, proof.s1_findings_count, proof.s2_findings_count, proof.s3_findings_count),
            (0, 0, 0, 0), f"[{label}] non-zero findings on feasible solution",
        )
        sop_runs += verify_sop_topology_transition(
            tc, stock, sol.candidate.topology, sol.moves, label=f"{label}:{res.verdict}"
        )
    elif res.verdict == "UNSAT":
        tc.assertIsNone(res.primary_solution, f"[{label}] UNSAT must not carry primary_solution")
        proof = recheck_v2(ws, order, None, res, **rc_kw)
        tc.assertTrue(proof.passed and proof.matrix_verified, f"[{label}] recheck rejected UNSAT: {proof.detail}")
    else:
        tc.assertEqual(res.verdict, "NEEDS_CONFIRMATION", f"[{label}] unexpected verdict {res.verdict!r}")
        tc.assertIsNone(res.primary_solution, f"[{label}] NEEDS_CONFIRMATION must not carry primary_solution")
        proof = recheck_v2(ws, order, None, res, **rc_kw)
        tc.assertTrue(proof.passed, f"[{label}] recheck rejected NEEDS_CONFIRMATION: {proof.detail}")

    return res, sop_runs
