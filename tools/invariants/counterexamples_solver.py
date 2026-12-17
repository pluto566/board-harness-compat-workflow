"""Minimal runnable counterexample reproducers for Solver & Recheck implicit invariants.

Reproduces 9 real counterexamples against unmodified `harness/` at `15806bc`:
INV-14 (CE-04), INV-15 (CE-05), INV-16 (CE-06), INV-17 (CE-07), INV-18 (CE-08),
INV-19 (CE-09), INV-20 (CE-10), INV-21 (CE-11), and INV-28 (CE-16).
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace

from _helpers import CheckOutcome, build_manual_solve_result, ensure_repo_on_path, mk_board, mk_pin

ensure_repo_on_path()

from harness.catalog import ConnectorCatalog  # noqa: E402
from harness.contracts import (  # noqa: E402
    ConductorV2,
    ConnectorSpec,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.io_utils import json_bytes, sha256_bytes  # noqa: E402
from harness.recheck import recheck_v2  # noqa: E402
from harness.recheck.actions import _rc_cycle_complexity  # noqa: E402
from harness.solver import build_moves_and_cycles, solve_v2  # noqa: E402
from harness.solver.common import _apply_single_end_assignment  # noqa: E402


def ce_inv14_permission_monotonicity_park_wire() -> CheckOutcome:
    """INV-14 (CE-04): Expanding movable_ends {'A'} -> {'A','B'} with allow_park_wire turns SAT into FALSE UNSAT."""
    cat = ConnectorCatalog.builtin()
    b3, x3 = cat.lookup("B3B-XH-A"), cat.lookup("XHP-3")
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b3 and x3 and b4 and x4

    # 3-pin minimal witness: recheck_v2 REFUTES solve_v2's own UNSAT!
    host3 = mk_board("host", "B3B-XH-A", (
        mk_pin("host", "1", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host", "2", "TX", "UART", "tx"),
        mk_pin("host", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt3 = mk_board("tgt", "B3B-XH-A", (
        mk_pin("tgt", "1", "SH", "SHIELD", "shield", vnom=0, tol=0, bus="SHIELD"),
        mk_pin("tgt", "2", "RX", "UART", "rx"),
        mk_pin("tgt", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h3 = HarnessTopologyV2("H3", (HarnessEndV2("A", "XHP-3", circuits=3), HarnessEndV2("B", "XHP-3", circuits=3)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), rated_current_ma=2000),
    ))
    ws3 = WorkspaceEvidenceV2("snap-ce04-3", "test", (host3, tgt3), (b3, x3), (h3,), frozenset())
    o_a = WorkOrderV2(
        "o-a", "host", (TargetSpec("tgt", "J1", "B"),), candidate_harnesses=("H3",),
        movable_ends=frozenset({"A"}), locks=(LockConstraint("physical", end_id="B", cavities=("1",)),),
        protected_signals=frozenset(), allow_park_wire=True,
    )
    o_ab = replace(o_a, order_id="o-ab", movable_ends=frozenset({"A", "B"}))

    r_a = solve_v2(ws3, o_a)
    rc_a = recheck_v2(ws3, o_a, r_a.primary_solution.candidate, r_a, raise_on_fail=False)
    r_ab = solve_v2(ws3, o_ab)
    rc_ab = recheck_v2(ws3, o_ab, None, r_ab, raise_on_fail=False)

    assert r_a.verdict == "REPIN" and rc_a.passed
    assert r_ab.verdict == "UNSAT" and not rc_ab.passed

    # 4-pin variant: search space > 4096 so recheck_v2 even accepts the false UNSAT!
    host4 = mk_board("host4", "B4B-XH-A", (
        mk_pin("host4", "1", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host4", "2", "TX", "UART", "tx"),
        mk_pin("host4", "3", "RX", "UART", "rx"),
        mk_pin("host4", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt4 = mk_board("tgt4", "B4B-XH-A", (
        mk_pin("tgt4", "1", "SH", "SHIELD", "shield", vnom=0, tol=0, bus="SHIELD"),
        mk_pin("tgt4", "2", "RX", "UART", "rx"),
        mk_pin("tgt4", "3", "TX", "UART", "tx"),
        mk_pin("tgt4", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h4 = HarnessTopologyV2("H4", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), tuple(
        ConductorV2(f"W{i}", (TerminalRef("A", str(i)), TerminalRef("B", str(i))), rated_current_ma=2000)
        for i in range(1, 5)
    ))
    ws4 = WorkspaceEvidenceV2("snap-ce04-4", "test", (host4, tgt4), (b4, x4), (h4,), frozenset())
    o4_ab = WorkOrderV2(
        "o4-ab", "host4", (TargetSpec("tgt4", "J1", "B"),), candidate_harnesses=("H4",),
        movable_ends=frozenset({"A", "B"}), locks=(LockConstraint("physical", end_id="B", cavities=("1",)),),
        protected_signals=frozenset(), allow_park_wire=True,
    )
    r4_ab = solve_v2(ws4, o4_ab)
    rc4_ab = recheck_v2(ws4, o4_ab, None, r4_ab, raise_on_fail=False)
    assert r4_ab.verdict == "UNSAT" and rc4_ab.passed

    return CheckOutcome(
        "INV-14",
        "COUNTEREXAMPLE",
        True,
        "movable={'A'} -> REPIN (recheck=PASS), but movable={'A','B'} -> FALSE UNSAT (3-pin refuted by recheck; 4-pin passes recheck)",
        {"3pin_a": r_a.verdict, "3pin_ab": r_ab.verdict, "3pin_recheck": rc_ab.detail, "4pin_ab_recheck_passed": rc4_ab.passed},
    )


def ce_inv15_empty_lock_screen_unsat_recheck_crash() -> CheckOutcome:
    """INV-15 (CE-05): Multi-harness UNSAT after screen_empty_lock_harnesses crashes recheck_v2."""
    cat = ConnectorCatalog.builtin()
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b4 and x4
    host = mk_board("host", "B4B-XH-A", (
        mk_pin("host", "1", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host", "2", "TX", "UART", "tx"),
        mk_pin("host", "3", "RX", "UART", "rx"),
        mk_pin("host", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt = mk_board("tgt", "B4B-XH-A", (
        mk_pin("tgt", "1", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("tgt", "2", "RX", "UART", "rx"),
        mk_pin("tgt", "3", "TX", "UART", "tx"),
        mk_pin("tgt", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h_empty = HarnessTopologyV2("H_EMPTY", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), rated_current_ma=2000),
    ))
    h_unsat = HarnessTopologyV2("H_UNSAT", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), rated_current_ma=2000),
    ))
    ws = WorkspaceEvidenceV2("snap-ce05", "test", (host, tgt), (b4, x4), (h_empty, h_unsat), frozenset())
    order = WorkOrderV2(
        "o-ce05", "host", (TargetSpec("tgt", "J1", "B"),), inventory_mode="candidate_pool",
        candidate_harnesses=("H_EMPTY", "H_UNSAT"), movable_ends=frozenset({"B"}),
        locks=(LockConstraint("empty", end_id="A", cavities=("1",)),), protected_signals=frozenset(),
    )
    res = solve_v2(ws, order)
    proof = recheck_v2(ws, order, None, res, raise_on_fail=False)
    assert res.verdict == "UNSAT" and res.matrix[0].harness_id == "H_UNSAT"
    assert not proof.passed
    return CheckOutcome(
        "INV-15",
        "COUNTEREXAMPLE",
        True,
        f"solve_v2 returned UNSAT (matrix on H_UNSAT), but recheck_v2 checked H_EMPTY and FAILED: {proof.detail}",
        {"solver_matrix_harness": res.matrix[0].harness_id, "recheck_passed": proof.passed, "detail": proof.detail},
    )


def ce_inv16_conductor_permutation_and_l1_escalation() -> CheckOutcome:
    """INV-16 (CE-06): Permuting stock.conductors (or top_k=1->2) flips L1 SAT <-> FALSE UNSAT."""
    cat = ConnectorCatalog.builtin()
    b10, x10 = cat.lookup("B10B-XH-A"), cat.lookup("XHP-10")
    assert b10 and x10
    h_pins = (
        mk_pin("host", "1", "H1", "GPIO", "bidir_od", bus="G0", pull="open_drain", active_low=True),
        mk_pin("host", "2", "H2", "GPIO", "bidir_od", bus="G0", pull="open_drain", active_low=False),
        mk_pin("host", "3", "H3", "GPIO", "bidir_od", bus="G0", pull="open_drain", active_low=None),
        *(mk_pin("host", str(i), f"U{i}", "GPIO", "bidir_od", bus=f"G{i}", pull="open_drain") for i in range(4, 10)),
        mk_pin("host", "10", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    )
    t_pins = (
        mk_pin("tgt", "1", "T_SHARED", "GPIO", "in", bus="G0"),
        mk_pin("tgt", "2", "T_SHARED", "GPIO", "in", bus="G0"),
        mk_pin("tgt", "3", "T_OTHER", "GPIO", "in", bus="G0"),
        *(mk_pin("tgt", str(i), f"TU{i}", "GPIO", "in", bus=f"G{i}") for i in range(4, 10)),
        mk_pin("tgt", "10", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    )
    host = mk_board("host", "B10B-XH-A", h_pins, role="host")
    tgt = mk_board("tgt", "B10B-XH-A", t_pins)
    wires_a = (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "4")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "5")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "6")), rated_current_ma=2000),
        ConductorV2("W4", (TerminalRef("A", "4"), TerminalRef("B", "1")), rated_current_ma=2000),
        ConductorV2("W5", (TerminalRef("A", "5"), TerminalRef("B", "2")), rated_current_ma=2000),
        ConductorV2("W6", (TerminalRef("A", "6"), TerminalRef("B", "3")), rated_current_ma=2000),
        *(ConductorV2(f"W{i}", (TerminalRef("A", str(i)), TerminalRef("B", str(i))), rated_current_ma=2000) for i in range(7, 11)),
    )
    wires_b = (wires_a[0], wires_a[2], wires_a[1], *wires_a[3:])
    ends = (HarnessEndV2("A", "XHP-10", circuits=10), HarnessEndV2("B", "XHP-10", circuits=10))
    ws_a = WorkspaceEvidenceV2("s-a", "test", (host, tgt), (b10, x10), (HarnessTopologyV2("H10", ends, wires_a),), frozenset())
    ws_b = WorkspaceEvidenceV2("s-b", "test", (host, tgt), (b10, x10), (HarnessTopologyV2("H10", ends, wires_b),), frozenset())
    order1 = WorkOrderV2("o1", "host", (TargetSpec("tgt", "J1", "B"),), candidate_harnesses=("H10",), movable_ends=frozenset({"B"}), protected_signals=frozenset(), top_k=1)
    order2 = replace(order1, order_id="o2", top_k=2)

    ra = solve_v2(ws_a, order1)
    rca = recheck_v2(ws_a, order1, None, ra, raise_on_fail=False)
    rb = solve_v2(ws_b, order1)
    rcb = recheck_v2(ws_b, order1, rb.primary_solution.candidate, rb, raise_on_fail=False)
    ra_k2 = solve_v2(ws_a, order2)

    assert ra.verdict == "UNSAT" and not rca.passed
    assert rb.verdict == "REPIN" and rcb.passed
    assert ra_k2.verdict == "REPIN"

    return CheckOutcome(
        "INV-16",
        "COUNTEREXAMPLE",
        True,
        "Order A (top_k=1) -> FALSE UNSAT (refuted by recheck); swapping W2<->W3 OR setting top_k=2 -> REPIN (recheck=PASS)",
        {"order_a_k1": ra.verdict, "order_a_recheck": rca.detail, "order_b_k1": rb.verdict, "order_a_k2": ra_k2.verdict},
    )


def ce_inv17_l2_prefer_reuse_suboptimal() -> CheckOutcome:
    """INV-17 (CE-07): L2 returns tier=4 ADD_WIRE with optimality_proven=True when tier=3 REPIN_BOTH exists."""
    cat = ConnectorCatalog.builtin()
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b4 and x4
    host = mk_board("host", "B4B-XH-A", (
        mk_pin("host", "1", "TX", "UART", "tx"),
        mk_pin("host", "2", "RX", "UART", "rx"),
        mk_pin("host", "3", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt = mk_board("tgt", "B4B-XH-A", (
        mk_pin("tgt", "1", "RX", "UART", "rx"),
        mk_pin("tgt", "2", "TX", "UART", "tx"),
        mk_pin("tgt", "3", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("tgt", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h = HarnessTopologyV2("H", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), rated_current_ma=2000),
        ConductorV2("W4", (TerminalRef("A", "4"), TerminalRef("B", "4")), rated_current_ma=2000),
    ))
    ws = WorkspaceEvidenceV2("snap-ce07", "test", (host, tgt), (b4, x4), (h,), frozenset())
    cm = CostModel(repin_default_cost=100, add_wire_cost=10, objective="prefer_reuse")
    o_add = WorkOrderV2("o-add", "host", (TargetSpec("tgt", "J1", "B"),), candidate_harnesses=("H",),
                        movable_ends=frozenset({"A", "B"}), allow_add_wire=True, protected_signals=frozenset(), cost_model=cm)
    o_noadd = replace(o_add, order_id="o-noadd", allow_add_wire=False)
    r_add = solve_v2(ws, o_add)
    rc_add = recheck_v2(ws, o_add, r_add.primary_solution.candidate, r_add, raise_on_fail=False)
    r_noadd = solve_v2(ws, o_noadd)

    assert r_add.verdict == "REPIN" and r_add.optimality_proven and rc_add.passed
    assert r_add.primary_solution.action_tier == 4 and r_noadd.primary_solution.action_tier == 3
    return CheckOutcome(
        "INV-17",
        "COUNTEREXAMPLE",
        True,
        "L2 prefer_reuse returned tier=4 (ADD_WIRE, cost=10) with optimality_proven=True (recheck=PASS) despite legal tier=3 (REPIN_BOTH)",
        {"returned_tier": r_add.primary_solution.action_tier, "better_legal_tier": r_noadd.primary_solution.action_tier, "opt_proven": r_add.optimality_proven},
    )


def ce_inv18_hall_witness_soundness_and_coexistence() -> CheckOutcome:
    """INV-18 (CE-08): HARD_PHYSICAL HallWitness certified for soft-policy UNSAT AND coexists with SAT on same order."""
    cat = ConnectorCatalog.builtin()
    b6, x6 = cat.lookup("B6B-XH-A"), cat.lookup("XHP-6")
    assert b6 and x6
    host = mk_board("host6", "B6B-XH-A", (
        mk_pin("host6", "1", "N_NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host6", "2", "TX", "UART", "tx"),
        mk_pin("host6", "3", "RX", "UART", "rx"),
        mk_pin("host6", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("host6", "5", "GND2", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("host6", "6", "SH", "SHIELD", "shield", vnom=0, tol=0, bus="SHIELD"),
    ), role="host")
    tgt = mk_board("tgt6", "B6B-XH-A", (
        mk_pin("tgt6", "1", "SH", "SHIELD", "shield", vnom=0, tol=0, bus="SHIELD"),
        mk_pin("tgt6", "2", "RX", "UART", "rx"),
        mk_pin("tgt6", "3", "TX", "UART", "tx"),
        mk_pin("tgt6", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("tgt6", "5", "GND2", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("tgt6", "6", "GND3", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h6 = HarnessTopologyV2("H6", (HarnessEndV2("A", "XHP-6", circuits=6), HarnessEndV2("B", "XHP-6", circuits=6)), tuple(
        ConductorV2(f"W{i}", (TerminalRef("A", str(i)), TerminalRef("B", str(i))), rated_current_ma=2000)
        for i in range(1, 6)
    ))
    ws = WorkspaceEvidenceV2("snap-ce08", "test", (host, tgt), (b6, x6), (h6,), frozenset())
    o_soft = WorkOrderV2("o6-soft", "host6", (TargetSpec("tgt6", "J1", "B"),), candidate_harnesses=("H6",),
                         movable_ends=frozenset({"A", "B"}), max_moved=0, protected_signals=frozenset())
    o_free = replace(o_soft, order_id="o6-free", max_moved=None)

    r_soft = solve_v2(ws, o_soft)
    rc_soft = recheck_v2(ws, o_soft, None, r_soft, raise_on_fail=False)
    r_free = solve_v2(ws, o_free)
    rc_free = recheck_v2(ws, o_free, r_free.primary_solution.candidate, r_free, raise_on_fail=False)
    # Rebind the exact same HARD_PHYSICAL HallWitness to the SAT order o_free:
    coexist_unsat = replace(
        r_soft,
        order_id=o_free.order_id,
        unsat_certificate=replace(r_soft.unsat_certificate, order_sha256=sha256_bytes(json_bytes(o_free.to_dict()))),
    )
    rc_coexist = recheck_v2(ws, o_free, None, coexist_unsat, raise_on_fail=False)

    assert r_soft.verdict == "UNSAT" and r_soft.unsat_certificate.stage == "HARD_PHYSICAL" and rc_soft.passed and rc_soft.hall_verified
    assert r_free.verdict == "REPIN" and rc_free.passed
    assert rc_coexist.passed and rc_coexist.hall_verified

    return CheckOutcome(
        "INV-18",
        "COUNTEREXAMPLE",
        True,
        "Order o6-free is simultaneously REPIN (recheck=PASS) AND accepts HARD_PHYSICAL UNSAT with hall_verified=True in recheck_v2",
        {"soft_stage": r_soft.unsat_certificate.stage, "free_verdict": r_free.verdict, "coexist_recheck_passed": rc_coexist.passed, "coexist_hall_verified": rc_coexist.hall_verified},
    )



def run_all() -> list[CheckOutcome]:
    return [
        ce_inv14_permission_monotonicity_park_wire(),
        ce_inv15_empty_lock_screen_unsat_recheck_crash(),
        ce_inv16_conductor_permutation_and_l1_escalation(),
        ce_inv17_l2_prefer_reuse_suboptimal(),
        ce_inv18_hall_witness_soundness_and_coexistence(),
    ]
