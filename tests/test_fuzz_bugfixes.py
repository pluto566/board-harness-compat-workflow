"""Fuzz regressions for branch overload and crimp locks."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from dataclasses import replace

from harness.contracts import (
    ACTION_TIER_REUSE,
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.solver import solve_v2
from harness.solver.l3_bnb import _solve_l3_constrained_bnb


_PROT = frozenset({"PWR", "GND"})


def _spec(
    part: str,
    series: str,
    gender: str,
    circuits: int,
    mating: str,
    *,
    rated_ma: int = 3000,
    min_awg: int = 18,
    max_awg: int = 30,
    max_crimps: int = 1,
    cav_overrides: dict[str, tuple[int, int, int, int]] | None = None,
) -> ConnectorSpec:
    cavs = []
    for i in range(1, circuits + 1):
        cid = str(i)
        c_ma, c_min, c_max, c_cr = (
            cav_overrides[cid] if cav_overrides and cid in cav_overrides else (rated_ma, min_awg, max_awg, max_crimps)
        )
        cavs.append(CavitySpec(cid, cid, 1, i, (i - 1) * 2500, 0, c_ma, c_min, c_max, c_cr))
    return ConnectorSpec(
        part,
        "Generic",
        series,
        gender,
        "tht_vertical" if gender == "header" else "cable_free",
        2500,
        1,
        circuits,
        tuple(cavs),
        KeyingSpec(f"{series}-{circuits}", "slot_top", (series,)),
        (mating,),
        rated_voltage_mv=250000,
        rated_current_ma=rated_ma,
    )


def _bc(bid: str, ref: str, part: str, pin_defs: Sequence[tuple[str, str, ElectricalAttr]]) -> BoardConnectorV2:
    pins = tuple(BoardPinV2(bid, ref, cav, cav, net, attr) for cav, net, attr in pin_defs)
    return BoardConnectorV2(bid, ref, part, part, pins)


def _board(bid: str, role: str, conns: Sequence[BoardConnectorV2]) -> BoardArtifactV2:
    return BoardArtifactV2(f"art-{bid}", bid, "test", "r1", role, "synthetic_test", "synthetic_benchmark", tuple(conns))


def _ws(
    snap: str,
    boards: Sequence[BoardArtifactV2],
    conns: Sequence[ConnectorSpec],
    inv: Sequence[HarnessTopologyV2],
) -> WorkspaceEvidenceV2:
    return WorkspaceEvidenceV2(snap, "synth", tuple(boards), tuple(conns), tuple(inv), _PROT)


def _uart(role: str, *, bus: str = "UART0") -> ElectricalAttr:
    return ElectricalAttr(
        bus,
        "UART",
        role,
        3300,
        0,
        3300,
        3600,
        None,
        "ISO0",
        pull_type="push_pull" if role == "tx" else None,
        signal_name=role.upper(),
        direction="out" if role == "tx" else "in",
    )


def _pwr(role: str, mv: int, ma: int | None, *, bus: str = "PWR_5V") -> ElectricalAttr:
    return ElectricalAttr(bus, "PWR", role, mv, mv - 200, mv + 200, mv + 300, ma, "ISO0", signal_name="PWR")


def _gnd() -> ElectricalAttr:
    return ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, None, "ISO0", signal_name="GND")


def _nc() -> ElectricalAttr:
    return ElectricalAttr("NC", "NC", "nc", signal_name="NC")


def _h2(
    hid: str,
    hsg: str,
    key: str,
    circuits: int,
    wires: Sequence[tuple[str, str, str, int, int, bool]],
    *,
    e_a: str = "A",
    e_b: str = "B",
    ref_a: str = "J1",
    ref_b: str = "J1",
) -> HarnessTopologyV2:
    ends = (
        HarnessEndV2(e_a, hsg, key, "host", ref_a, circuits),
        HarnessEndV2(e_b, hsg, key, "target", ref_b, circuits),
    )
    conds = tuple(
        ConductorV2(
            wid,
            (TerminalRef(e_a, ca, ref_a), TerminalRef(e_b, cb, ref_b, parked=pk)),
            awg=awg,
            rated_current_ma=ma,
        )
        for wid, ca, cb, awg, ma, pk in wires
    )
    return HarnessTopologyV2(hid, ends, conds)


class FuzzBugfixesRegressionTests(unittest.TestCase):

    def test_bug1_y_branch_2x2_cartesian_overload_blocks_false_pass_and_repin(self) -> None:
        """Bug 1: D1=[1000,1500], D2=[1000,2000], src=3000, wire=3000 -> (D1_1,D2_1)=3500 > 3000."""
        hdr4, hsg4 = _spec("H4", "XH", "header", 4, "P4", rated_ma=5000), _spec("P4", "XH", "housing", 4, "H4", rated_ma=5000)
        hdr3, hsg3 = _spec("H3", "XH", "header", 3, "P3", rated_ma=5000), _spec("P3", "XH", "housing", 3, "H3", rated_ma=5000)
        gnd, u1_tx, u1_rx, u2_tx, u2_rx = _gnd(), _uart("tx", bus="U1"), _uart("rx", bus="U1"), _uart("tx", bus="U2"), _uart("rx", bus="U2")

        host = _board(
            "MAIN",
            "host",
            [_bc("MAIN", "J1", "H4", [("1", "5V", _pwr("source", 5000, 3000)), ("2", "GND", gnd), ("3", "U1_TX", u1_tx), ("4", "U2_TX", u2_tx)])],
        )
        d1_0 = _board("D1_0", "daughter", [_bc("D1_0", "J1", "H3", [("1", "5V", _pwr("sink", 5000, 1000)), ("2", "GND", gnd), ("3", "RX", u1_rx)])])
        d1_1 = _board("D1_1", "daughter", [_bc("D1_1", "J1", "H3", [("1", "5V", _pwr("sink", 5000, 1500)), ("2", "GND", gnd), ("3", "RX", u1_rx)])])
        d2_0 = _board("D2_0", "daughter", [_bc("D2_0", "J1", "H3", [("1", "5V", _pwr("sink", 5000, 1000)), ("2", "GND", gnd), ("3", "RX", u2_rx)])])
        d2_1 = _board("D2_1", "daughter", [_bc("D2_1", "J1", "H3", [("1", "5V", _pwr("sink", 5000, 2000)), ("2", "GND", gnd), ("3", "RX", u2_rx)])])

        # Variant A: stock would have been PASS under star-only check.
        hy_pass = HarnessTopologyV2(
            "HY_OVER",
            (
                HarnessEndV2("A", "P4", "XH-4", "MAIN", "J1", 4),
                HarnessEndV2("B1", "P3", "XH-3", "D1_0", "J1", 3),
                HarnessEndV2("B2", "P3", "XH-3", "D2_0", "J1", 3),
            ),
            (
                ConductorV2("W_PWR", (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "1", "J1")), rated_current_ma=3000),
                ConductorV2("W_GND", (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"), TerminalRef("B2", "2", "J1")), rated_current_ma=3000),
                ConductorV2("W_U1", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1"))),
                ConductorV2("W_U2", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "3", "J1"))),
            ),
        )
        # Variant B: stock swapped on B2 so star-only check would have returned erroneous REPIN.
        hy_repin = HarnessTopologyV2(
            "HY_OVER_REPIN",
            hy_pass.ends,
            (
                ConductorV2("W_PWR", (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "2", "J1")), rated_current_ma=3000),
                ConductorV2("W_GND", (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"), TerminalRef("B2", "1", "J1")), rated_current_ma=3000),
                ConductorV2("W_U1", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1"))),
                ConductorV2("W_U2", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "3", "J1"))),
            ),
        )
        ws = _ws("snap-bug1", (host, d1_0, d1_1, d2_0, d2_1), (hdr4, hsg4, hdr3, hsg3), (hy_pass, hy_repin))
        targets = (
            TargetSpec("D1_0", "J1", "B1", "required"),
            TargetSpec("D1_1", "J1", "B1", "required"),
            TargetSpec("D2_0", "J1", "B2", "required"),
            TargetSpec("D2_1", "J1", "B2", "required"),
        )
        for hid in ("HY_OVER", "HY_OVER_REPIN"):
            order = WorkOrderV2(f"bug1-{hid}", "MAIN", targets, candidate_harnesses=(hid,), movable_ends=frozenset({"B1", "B2"}))
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "UNSAT")
            self.assertNotIn(res.verdict, ("PASS", "REPIN"))
            self.assertTrue(recheck_v2(ws, order, None, res).passed)

        # Synthetic forged PASS on HY_OVER must still be rejected by recheck_v2.
        order_p = WorkOrderV2("bug1-forged", "MAIN", targets, candidate_harnesses=("HY_OVER",), movable_ends=frozenset({"B1", "B2"}))
        forged_cand = CandidateWiringV2(ws.snapshot_id, "HY_OVER", hy_pass, (), order_p.order_id)
        forged_res = SolveResultV2(
            verdict="PASS",
            snapshot_id=ws.snapshot_id,
            order_id=order_p.order_id,
            solver_level="L3",
            solutions=(SolveSolutionV2(1, "HY_OVER", "PASS", ACTION_TIER_REUSE, 0, 0, 0, forged_cand, ()),),
        )
        with self.assertRaisesRegex(RecheckErrorV2, "CURRENT_CAPACITY_EXCEEDED|POWER_SOURCE_CURRENT_INSUFFICIENT"):
            recheck_v2(ws, order_p, forged_cand, forged_res)

        # Cap overflow in solve_v2 must downgrade cleanly to NEEDS_CONFIRMATION.
        res_cap = solve_v2(ws, order_p, max_y_branch_combos=2)
        self.assertEqual(res_cap.verdict, "NEEDS_CONFIRMATION")
        self.assertTrue(recheck_v2(ws, order_p, None, res_cap).passed)

    def test_bug2_dual_end_multi_crimp_locked_cavity_no_illegal_move_or_false_unsat(self) -> None:
        """Bug 2A & 2B: max_crimps=2 co-crimped locked A:1 with free A:2 (2A) and PWR-protected A:2 (2B)."""
        hdr = _spec("H4", "XH", "header", 4, "P4", rated_ma=5000, max_crimps=2)
        hsg = _spec("P4", "XH", "housing", 4, "H4", rated_ma=5000, max_crimps=2)
        gnd = _gnd()

        host = _board(
            "HOST",
            "host",
            [
                _bc(
                    "HOST",
                    "J1",
                    "H4",
                    [
                        ("1", "5V", _pwr("source", 5000, 3000)),
                        ("2", "5V", _pwr("source", 5000, 3000)),
                        ("3", "TX", _uart("tx")),
                        ("4", "GND", gnd),
                    ],
                )
            ],
        )
        tgt = _board(
            "SUB",
            "daughter",
            [
                _bc(
                    "SUB",
                    "J1",
                    "H4",
                    [
                        ("1", "5V", _pwr("sink", 5000, 1500)),
                        ("2", "5V", _pwr("sink", 5000, 1500)),
                        ("3", "RX", _uart("rx")),
                        ("4", "GND", gnd),
                    ],
                )
            ],
        )
        # W1(A:1->B:1) and W2(A:1->B:2) co-crimped on A:1; A:2 is empty same-net 5V.
        h_mc = _h2(
            "H_MC",
            "P4",
            "XH-4",
            4,
            [
                ("W1", "1", "1", 20, 3000, False),
                ("W2", "1", "2", 20, 3000, False),
                ("W3", "3", "3", 20, 3000, False),
                ("W4", "4", "4", 20, 3000, False),
            ],
        )
        ws = _ws("snap-bug2", (host, tgt), (hdr, hsg), (h_mc,))
        phys_lock_a1 = (LockConstraint(kind="physical", end_id="A", cavities=("1",)),)

        # Minimal Repro 2A: A:1 physically locked, A:2 empty same-net, no PWR protection, movable_ends={"A","B"}.
        order_a = WorkOrderV2(
            "bug2a",
            "HOST",
            (TargetSpec("SUB", "J1", "B", "required"),),
            candidate_harnesses=("H_MC",),
            movable_ends=frozenset({"A", "B"}),
            locks=phys_lock_a1,
            protected_signals=frozenset(),
        )
        res_a = solve_v2(ws, order_a)
        self.assertEqual(res_a.verdict, "PASS")
        assert res_a.primary_solution is not None
        self.assertEqual(res_a.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order_a, res_a.primary_solution.candidate, res_a).passed)

        # Minimal Repro 2A' (REPIN required on B while W1 & W2 remain locked at A:1).
        h_mc_repin = _h2(
            "H_MC_REPIN",
            "P4",
            "XH-4",
            4,
            [
                ("W1", "1", "1", 20, 3000, False),
                ("W2", "1", "3", 20, 3000, False),
                ("W3", "3", "2", 20, 3000, False),
                ("W4", "4", "4", 20, 3000, False),
            ],
        )
        ws_r = _ws("snap-bug2r", (host, tgt), (hdr, hsg), (h_mc_repin,))
        order_ar = replace(order_a, order_id="bug2a-repin", candidate_harnesses=("H_MC_REPIN",))
        res_ar = solve_v2(ws_r, order_ar)
        self.assertEqual(res_ar.verdict, "REPIN")
        assert res_ar.primary_solution is not None
        self.assertTrue(all(m.end_id == "B" for m in res_ar.primary_solution.moves))
        self.assertTrue(recheck_v2(ws_r, order_ar, res_ar.primary_solution.candidate, res_ar).passed)

        # Minimal Repro 2B: A:1 physically locked AND A:2 protected by PWR, movable_ends={"A","B"}.
        order_b = replace(order_a, order_id="bug2b", protected_signals=frozenset({"PWR"}))
        res_b = solve_v2(ws, order_b)
        self.assertEqual(res_b.verdict, "PASS")
        assert res_b.primary_solution is not None
        self.assertEqual(res_b.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order_b, res_b.primary_solution.candidate, res_b).passed)

        # Direct L3 B&B test on Repro 2B + mixed-AWG L3 escalation test (verifying L3 crimp counters!).
        l3_out = _solve_l3_constrained_bnb(
            ws,
            order_b,
            h_mc,
            host.get_connector("J1"),
            [tgt.get_connector("J1")],
            order_b.targets,
            "B",
            is_primary_requested=True,
        )
        self.assertEqual(len(l3_out.solutions), 1)
        self.assertEqual(l3_out.solutions[0].verdict, "PASS")

        h_mc_mix = _h2(
            "H_MC_MIX",
            "P4",
            "XH-4",
            4,
            [
                ("W1", "1", "1", 18, 3000, False),
                ("W2", "1", "2", 20, 3000, False),
                ("W3", "3", "3", 22, 3000, False),
                ("W4", "4", "4", 20, 3000, False),
            ],
        )
        ws_mix = _ws("snap-bug2-l3", (host, tgt), (hdr, hsg), (h_mc_mix,))
        order_mix = replace(order_b, order_id="bug2b-l3", candidate_harnesses=("H_MC_MIX",))
        res_mix = solve_v2(ws_mix, order_mix)
        self.assertEqual((res_mix.verdict, res_mix.solver_level), ("PASS", "L3"))
        assert res_mix.primary_solution is not None
        self.assertTrue(recheck_v2(ws_mix, order_mix, res_mix.primary_solution.candidate, res_mix).passed)

        # Single-end / fixed-end multi-crimp on B:1 must also escalate to L3 and PASS (never false UNSAT).
        h_mc_b = _h2(
            "H_MC_B",
            "P4",
            "XH-4",
            4,
            [
                ("W1", "1", "1", 20, 3000, False),
                ("W2", "2", "1", 20, 3000, False),
                ("W3", "3", "3", 20, 3000, False),
                ("W4", "4", "4", 20, 3000, False),
            ],
        )
        ws_b = _ws("snap-bug2-single", (host, tgt), (hdr, hsg), (h_mc_b,))
        order_single = WorkOrderV2(
            "bug2-single-b",
            "HOST",
            (TargetSpec("SUB", "J1", "B", "required"),),
            candidate_harnesses=("H_MC_B",),
            movable_ends=frozenset(),
        )
        res_single = solve_v2(ws_b, order_single)
        self.assertEqual(res_single.verdict, "PASS")
        assert res_single.primary_solution is not None
        self.assertTrue(recheck_v2(ws_b, order_single, res_single.primary_solution.candidate, res_single).passed)

        # Stock crimp overflow on fixed host end (max_crimps=1 with 2 wires at A:2) must NOT emit illegal PASS on L1,
        # and under movable_ends={"A","B"} must evacuate one wire to A:1 cleanly.
        hdr1, hsg1 = _spec("H4S", "XH", "header", 4, "P4S", rated_ma=5000, max_crimps=1), _spec("P4S", "XH", "housing", 4, "H4S", rated_ma=5000, max_crimps=1)
        h1_b = _board("HOST1", "host", [_bc("HOST1", "J1", "H4S", [("1", "5V", _pwr("source", 5000, 3000)), ("2", "5V", _pwr("source", 5000, 3000)), ("3", "TX", _uart("tx")), ("4", "GND", gnd)])])
        s1_b = _board("SUB1", "daughter", [_bc("SUB1", "J1", "H4S", [("1", "5V", _pwr("sink", 5000, 1500)), ("2", "5V", _pwr("sink", 5000, 1500)), ("3", "RX", _uart("rx")), ("4", "GND", gnd)])])
        h_ov = _h2("H_OV", "P4S", "XH-4", 4, [("W1", "2", "1", 20, 3000, False), ("W2", "2", "2", 20, 3000, False), ("W3", "3", "3", 20, 3000, False), ("W4", "4", "4", 20, 3000, False)])
        ws_ov = _ws("snap-bug2-ov", (h1_b, s1_b), (hdr1, hsg1), (h_ov,))
        ord_ov_b = WorkOrderV2("bug2-ov-b", "HOST1", (TargetSpec("SUB1", "J1", "B", "required"),), candidate_harnesses=("H_OV",), movable_ends=frozenset({"B"}), protected_signals=frozenset())
        res_ov_b = solve_v2(ws_ov, ord_ov_b)
        self.assertEqual(res_ov_b.verdict, "UNSAT")
        self.assertTrue(recheck_v2(ws_ov, ord_ov_b, None, res_ov_b).passed)

        ord_ov_ab = replace(ord_ov_b, order_id="bug2-ov-ab", movable_ends=frozenset({"A", "B"}))
        res_ov_ab = solve_v2(ws_ov, ord_ov_ab)
        self.assertEqual(res_ov_ab.verdict, "REPIN")
        assert res_ov_ab.primary_solution is not None
        self.assertEqual(res_ov_ab.primary_solution.moved_terminals, 1)
        self.assertTrue(recheck_v2(ws_ov, ord_ov_ab, res_ov_ab.primary_solution.candidate, res_ov_ab).passed)


if __name__ == "__main__":
    unittest.main()
