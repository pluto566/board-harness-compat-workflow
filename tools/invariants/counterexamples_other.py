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


def ce_inv19_y_branch_movable_host_empty_lock() -> CheckOutcome:
    """INV-19 (CE-09): screen_empty_lock_harnesses blocks movable-host Y-branch despite valid recheck-passing witness."""
    cat = ConnectorCatalog.builtin()
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b4 and x4
    host = mk_board("host", "B4B-XH-A", (
        mk_pin("host", "1", "TX", "UART", "tx"),
        mk_pin("host", "2", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("host", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("host", "4", "NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
    ), role="host")
    d1 = mk_board("d1", "B4B-XH-A", (
        mk_pin("d1", "1", "RX", "UART", "rx"),
        mk_pin("d1", "2", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("d1", "3", "NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("d1", "4", "NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
    ))
    d2 = mk_board("d2", "B4B-XH-A", tuple(replace(p, board_id="d2") for p in d1.connectors[0].pins))
    hy = HarnessTopologyV2("HY", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4), HarnessEndV2("C", "XHP-4", circuits=4)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1"), TerminalRef("C", "1")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2"), TerminalRef("C", "2")), rated_current_ma=2000),
    ))
    ws = WorkspaceEvidenceV2("snap-ce09", "test", (host, d1, d2), (b4, x4), (hy,), frozenset())
    order = WorkOrderV2(
        "o-ce09", "host", (TargetSpec("d1", "J1", "B"), TargetSpec("d2", "J1", "C")),
        candidate_harnesses=("HY",), movable_ends=frozenset({"A", "B", "C"}),
        locks=(LockConstraint("empty", end_id="A", cavities=("2",)),), protected_signals=frozenset(),
    )
    res = solve_v2(ws, order)
    witness_topo = _apply_single_end_assignment(hy, "A", {"W2": "3"})
    witness_res = build_manual_solve_result(ws, order, hy, witness_topo, solver_level="L3", optimality_proven=False)
    rc_witness = recheck_v2(ws, order, witness_res.primary_solution.candidate, witness_res, raise_on_fail=False)

    assert res.verdict == "NEEDS_CONFIRMATION" and any(i.code == "EMPTY_LOCK_FIXED_END_CONFLICT" for i in res.issues)
    assert rc_witness.passed
    return CheckOutcome(
        "INV-19",
        "COUNTEREXAMPLE",
        True,
        "solve_v2 blocked with EMPTY_LOCK_FIXED_END_CONFLICT even though moving host W2 (A:2->A:3) passes recheck_v2",
        {"solver_verdict": res.verdict, "issue_codes": [i.code for i in res.issues], "witness_recheck_passed": rc_witness.passed},
    )


def ce_inv20_target_and_inventory_order_dependence() -> CheckOutcome:
    """INV-20 (CE-10): Swapping target order flips cavity_span UNSAT<->REPIN; swapping inventory flips UNSAT stage."""
    # Part A: Target-order sensitivity of cavity_span_distance fallback (`ordered_cavs.index`).
    sp_h = ConnectorSpec("CUST-H", "G", "CS", "header", "tht_vertical", 2500, 1, 3, (), KeyingSpec("CK", "latch_top", True, True, False, ("CS",)), ("CUST-S",), (), (), None, 250000, 3000)
    sp_s = replace(sp_h, part_number="CUST-S", gender="housing", mounting="cable_free", mating_parts=("CUST-H",))
    host = mk_board("host", "CUST-H", (
        mk_pin("host", "SIG_A", "TX", "UART", "tx"),
        mk_pin("host", "SIG_B", "RX", "UART", "rx"),
        mk_pin("host", "REF_G", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    t1 = mk_board("t1", "CUST-H", (
        mk_pin("t1", "SIG_A", "TX", "UART", "tx"),
        mk_pin("t1", "REF_G", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("t1", "SIG_B", "RX", "UART", "rx"),
    ))
    t2 = mk_board("t2", "CUST-H", (
        mk_pin("t2", "SIG_A", "TX", "UART", "tx"),
        mk_pin("t2", "SIG_B", "RX", "UART", "rx"),
        mk_pin("t2", "REF_G", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h16 = HarnessTopologyV2("H16", (HarnessEndV2("A", "CUST-S", circuits=3), HarnessEndV2("B", "CUST-S", circuits=3)), (
        ConductorV2("W1", (TerminalRef("A", "SIG_A"), TerminalRef("B", "SIG_A")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "SIG_B"), TerminalRef("B", "SIG_B")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "REF_G"), TerminalRef("B", "REF_G")), rated_current_ma=2000),
    ))
    ws_t = WorkspaceEvidenceV2("snap-ce10a", "test", (host, t1, t2), (sp_h, sp_s), (h16,), frozenset())
    o12 = WorkOrderV2("o12", "host", (TargetSpec("t1", "J1", "B"), TargetSpec("t2", "J1", "B")),
                      candidate_harnesses=("H16",), movable_ends=frozenset({"B"}), max_cavity_span=1, protected_signals=frozenset())
    o21 = replace(o12, order_id="o21", targets=(TargetSpec("t2", "J1", "B"), TargetSpec("t1", "J1", "B")))
    r12, r21 = solve_v2(ws_t, o12), solve_v2(ws_t, o21)
    assert r12.verdict == "UNSAT" and r21.verdict == "REPIN"

    # Part B: Inventory-order sensitivity of diagnose_unsat stage.
    cat = ConnectorCatalog.builtin()
    b3, x3 = cat.lookup("B3B-XH-A"), cat.lookup("XHP-3")
    assert b3 and x3
    h3b = mk_board("host3", "B3B-XH-A", (
        mk_pin("host3", "1", "NC", "NC", "nc", vnom=None, tol=None, bus="NC"),
        mk_pin("host3", "2", "TX", "UART", "tx"),
        mk_pin("host3", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    t3b = mk_board("tgt3", "B3B-XH-A", (
        mk_pin("tgt3", "1", "SH", "SHIELD", "shield", vnom=0, tol=0, bus="SHIELD"),
        mk_pin("tgt3", "2", "RX", "UART", "rx"),
        mk_pin("tgt3", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    ends3 = (HarnessEndV2("A", "XHP-3", circuits=3), HarnessEndV2("B", "XHP-3", circuits=3))
    h_hard = HarnessTopologyV2("H_HARD", ends3, tuple(ConductorV2(f"W{i}", (TerminalRef("A", str(i)), TerminalRef("B", str(i))), rated_current_ma=2000) for i in range(1, 4)))
    h_soft = HarnessTopologyV2("H_SOFT", ends3, (
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "3")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "2")), rated_current_ma=2000),
    ))
    oi = WorkOrderV2("oi", "host3", (TargetSpec("tgt3", "J1", "B"),), inventory_mode="auto_select", movable_ends=frozenset(), protected_signals=frozenset())
    r_hs = solve_v2(WorkspaceEvidenceV2("shs", "test", (h3b, t3b), (b3, x3), (h_hard, h_soft), frozenset()), oi)
    r_sh = solve_v2(WorkspaceEvidenceV2("ssh", "test", (h3b, t3b), (b3, x3), (h_soft, h_hard), frozenset()), oi)
    assert r_hs.unsat_certificate.stage == "HARD_PHYSICAL" and r_sh.unsat_certificate.stage == "SOFT_POLICY"

    return CheckOutcome(
        "INV-20",
        "COUNTEREXAMPLE",
        True,
        "Swapping targets=(t1,t2)->(t2,t1) flips UNSAT->REPIN; swapping inventory=(H_HARD,H_SOFT)->(H_SOFT,H_HARD) flips HARD_PHYSICAL->SOFT_POLICY",
        {"targets_12": r12.verdict, "targets_21": r21.verdict, "inv_hs_stage": r_hs.unsat_certificate.stage, "inv_sh_stage": r_sh.unsat_certificate.stage},
    )


def ce_inv21_multi_crimp_cycle_erasure() -> CheckOutcome:
    """INV-21 (CE-11): Multi-crimp cavity overwrites displacement map, erasing 2-cycle in solver & recheck."""
    ends = (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4))
    stock = HarnessTopologyV2("H14", ends, (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1"))),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "1"))),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "2"))),
    ))
    new_topo = replace(stock, conductors=(
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "2"))),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "3"))),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "1"))),
    ))
    order = WorkOrderV2("o14", "host", (TargetSpec("tgt", "J1", "B"),), movable_ends=frozenset({"B"}))
    moves, sol_cycles, _ = build_moves_and_cycles(stock, new_topo, order)
    rc_cycles = _rc_cycle_complexity(stock, new_topo)
    assert sol_cycles == 0 and rc_cycles == 0 and all(not m.note for m in moves)
    return CheckOutcome(
        "INV-21",
        "COUNTEREXAMPLE",
        True,
        "2-cycle W1(1->2)+W3(2->1) masked by W2(1->3) from same multi-crimp cavity: solver_cycles=0, recheck_cycles=0",
        {"solver_cycles": sol_cycles, "recheck_cycles": rc_cycles},
    )


def ce_inv28_recheck_tamper_gaps() -> CheckOutcome:
    """INV-28 (CE-16): recheck_v2 accepts empty-issue NEEDS_CONFIRMATION and suboptimal allow_add_wire optimality_proven=True."""
    cat = ConnectorCatalog.builtin()
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b4 and x4
    host = mk_board("host", "B4B-XH-A", (
        mk_pin("host", "1", "TX", "UART", "tx"),
        mk_pin("host", "2", "RX", "UART", "rx"),
        mk_pin("host", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("host", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt = mk_board("tgt", "B4B-XH-A", (
        mk_pin("tgt", "1", "RX", "UART", "rx"),
        mk_pin("tgt", "2", "TX", "UART", "tx"),
        mk_pin("tgt", "3", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
        mk_pin("tgt", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    h_pass = HarnessTopologyV2("HP", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), rated_current_ma=2000),
    ))
    ws = WorkspaceEvidenceV2("snap-ce16", "test", (host, tgt), (b4, x4), (h_pass,), frozenset())
    order = WorkOrderV2("o16", "host", (TargetSpec("tgt", "J1", "B"),), candidate_harnesses=("HP",),
                        movable_ends=frozenset({"B"}), allow_add_wire=True, protected_signals=frozenset())

    # Gap A: fake NEEDS_CONFIRMATION with empty issues=() on a clean PASS workspace passes recheck_v2.
    fake_nc = SolveResultV2("NEEDS_CONFIRMATION", ws.snapshot_id, order.order_id, "tampered", "L1", issues=())
    rc_nc = recheck_v2(ws, order, None, fake_nc, raise_on_fail=False)

    # Gap B: suboptimal cost=500 (unnecessary added wire) claiming optimality_proven=True passes recheck_v2.
    true_opt = solve_v2(ws, order)
    bad_topo = replace(h_pass, conductors=(*h_pass.conductors, ConductorV2("HP-ADD1", (TerminalRef("A", "4", "J1"), TerminalRef("B", "4", "J1")), rated_current_ma=2000)))
    fake_opt = build_manual_solve_result(ws, order, h_pass, bad_topo, solver_level="L2", optimality_proven=True, backend="tampered")
    rc_opt = recheck_v2(ws, order, fake_opt.primary_solution.candidate, fake_opt, raise_on_fail=False)

    assert true_opt.verdict == "PASS" and true_opt.primary_solution.total_cost == 0
    assert rc_nc.passed and rc_opt.passed
    return CheckOutcome(
        "INV-28",
        "COUNTEREXAMPLE",
        True,
        "recheck_v2 passed empty-issue NEEDS_CONFIRMATION on PASS order AND passed cost=500 allow_add_wire claiming optimality_proven=True (true opt=0)",
        {"nc_passed": rc_nc.passed, "subopt_passed": rc_opt.passed, "true_opt_cost": 0, "accepted_cost": fake_opt.primary_solution.total_cost},
    )




def ce_inv24_mixed_sign_overvoltage() -> CheckOutcome:
    """INV-24 / CE-12: Negative-rail driver connected to positive-rail input bypasses S0 OVERVOLTAGE_INJECTION."""
    from harness.recheck.rules import _rc_audit_merged_net, _rc_ov_exceeds
    from harness.solver.net_eval import _ov_exceeds, evaluate_net_compatibility

    drv = mk_pin("B1", "1", "VNEG_DRV", "GPIO", "push_pull_out", vnom=-5000, tol=-5500)
    rcv = mk_pin("B2", "1", "VPOS_IN", "GPIO", "input", vnom=3300, tol=3600)
    solver_findings = evaluate_net_compatibility((drv, rcv))
    recheck_findings = _rc_audit_merged_net((drv, rcv), ())
    solver_ov = [f for f in solver_findings if f.code == "OVERVOLTAGE_INJECTION"]
    recheck_ov = [f for f in recheck_findings if f.code == "OVERVOLTAGE_INJECTION"]
    reproduced = (
        (not _ov_exceeds(-5000, 3600))
        and (not _rc_ov_exceeds(-5000, 3600))
        and (len(solver_ov) == 0)
        and (len(recheck_ov) == 0)
    )
    assert reproduced, f"Expected mixed-sign overvoltage bypass, got solver={solver_ov}, recheck={recheck_ov}"
    return CheckOutcome(
        inv_id="INV-24",
        kind="COUNTEREXAMPLE",
        ok=True,
        summary="Negative driver (-5000mV) into positive input (+3300mV, tol=+3600mV) raises 0 OVERVOLTAGE_INJECTION findings in both solver and recheck",
        details={
            "ce_id": "CE-12",
            "anchors": ["harness/solver/net_eval.py:22-27,161-180", "harness/recheck/rules.py:69-74,126-135"],
            "solver_codes": [f.code for f in solver_findings],
            "recheck_codes": [f.code for f in recheck_findings],
        },
    )


def ce_inv25_rail_voltage_parse_truncation() -> CheckOutcome:
    """INV-25 / CE-17: _parse_rail_voltage_mv truncates fractional digits to 0 when len(frac) >= 4."""
    from harness.adapters.parsers import _parse_rail_voltage_mv

    v3 = _parse_rail_voltage_mv("3V333")
    v4 = _parse_rail_voltage_mv("3V3333")
    reproduced = (v3 == 3333) and (v4 == 3000)
    assert reproduced, f"Expected 3V333->3333 and 3V3333->3000 truncation, got v3={v3}, v4={v4}"
    return CheckOutcome(
        inv_id="INV-25",
        kind="COUNTEREXAMPLE",
        ok=True,
        summary="_parse_rail_voltage_mv('3V333')==3333mV but _parse_rail_voltage_mv('3V3333')==3000mV (1000 // 10**4 == 0)",
        details={
            "ce_id": "CE-17",
            "anchors": ["harness/adapters/parsers.py:272-283"],
            "v_3V333": v3,
            "v_3V3333": v4,
        },
    )


def run_all() -> list[CheckOutcome]:
    return [
        ce_inv19_y_branch_movable_host_empty_lock(),
        ce_inv20_target_and_inventory_order_dependence(),
        ce_inv21_multi_crimp_cycle_erasure(),
        ce_inv24_mixed_sign_overvoltage(),
        ce_inv25_rail_voltage_parse_truncation(),
        ce_inv28_recheck_tamper_gaps(),
    ]
