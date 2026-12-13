"""Solver and recheck safety regressions for topology, matrices, and certificates."""

from __future__ import annotations

import unittest

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from cases.benchmarks.verified_eda import load_eda_case, load_eda_workspace
from harness.contracts import (
    ConductorV2,
    CostModel,
    ElectricalAttr,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    UnsatCertificate,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2, write_candidate_v2
from harness.solver import (
    compute_compat_matrix,
    evaluate_net_compatibility,
    solve_fleet_cover,
    solve_v2,
)

from tests.test_solver import _board, _make_connector_spec, _p2p_harness, _pin


class DualEndYBranchAndParallelPowerTests(unittest.TestCase):
    def test_dual_end_weighted_repin_and_multi_harness_selection(self):
        ws = load_eda_workspace()

        # Dual-end movable with A-end cost=300, B-end cost=100 -> solver prefers moving B (cost 200).
        order_both = WorkOrderV2(
            order_id="dual-b-cheap",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            inventory_mode="specific",
            candidate_harnesses=("H01",),
            movable_ends=frozenset({"A", "B"}),
            cost_model=CostModel(end_weights=(("A", 300), ("B", 100)), objective="min_cost"),
        )
        res_b = solve_v2(ws, order_both)
        self.assertEqual(res_b.verdict, "REPIN")
        assert res_b.primary_solution is not None
        self.assertEqual(res_b.primary_solution.total_cost, 200)
        self.assertTrue(all(m.end_id == "B" for m in res_b.primary_solution.moves))
        self.assertTrue(recheck_v2(ws, order_both, res_b.primary_solution.candidate, res_b).passed)

        # Lock B-end cavity 2 -> forces solver to move A-end (cost 600) while leaving B-end untouched!
        order_lock_b2 = replace(
            order_both,
            order_id="dual-lock-b2",
            locks=(LockConstraint(kind="physical", end_id="B", cavities=("2",)),),
        )
        res_a = solve_v2(ws, order_lock_b2)
        self.assertEqual(res_a.verdict, "REPIN")
        assert res_a.primary_solution is not None
        self.assertEqual(res_a.primary_solution.total_cost, 600)
        self.assertTrue(all(m.end_id == "A" for m in res_a.primary_solution.moves))
        self.assertTrue(recheck_v2(ws, order_lock_b2, res_a.primary_solution.candidate, res_a).passed)

        # Auto-select from inventory pool (H01 + H02) targeting subB1 -> selects H02 with 0 moves PASS!
        order_pool = WorkOrderV2(
            order_id="pool-auto",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            inventory_mode="auto_select",
            candidate_harnesses=(),
            movable_ends=frozenset({"B"}),
        )
        res_pool = solve_v2(ws, order_pool)
        self.assertEqual(res_pool.verdict, "PASS")
        assert res_pool.primary_solution is not None
        self.assertEqual(res_pool.primary_solution.harness_id, "H02")
        self.assertEqual(res_pool.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order_pool, res_pool.primary_solution.candidate, res_pool).passed)

    def test_y_branch_one_to_two_daughter_repin_and_recheck(self):
        hdr6 = _make_connector_spec("H6", "XH", "header", 6, "P6")
        hsg6 = _make_connector_spec("P6", "XH", "housing", 6, "H6")
        hdr4 = _make_connector_spec("H4", "XH", "header", 4, "P4")
        hsg4 = _make_connector_spec("P4", "XH", "housing", 4, "H4")

        pwr_s = ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3200, 3400, 3600, 2000, signal_name="PWR")
        pwr_k = ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3100, 3500, 3600, 500, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
        u1_tx = ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", signal_name="TX", direction="out")
        u1_rx = ElectricalAttr("UART1", "UART", "rx", 3300, 0, 3300, 3600, signal_name="RX", direction="in")
        u2_tx = ElectricalAttr("UART2", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", signal_name="TX", direction="out")
        u2_rx = ElectricalAttr("UART2", "UART", "rx", 3300, 0, 3300, 3600, signal_name="RX", direction="in")

        host = _board("hostY", "host", "H6", [
            _pin("hostY", "1", "3V3", pwr_s), _pin("hostY", "2", "U1_TX", u1_tx), _pin("hostY", "3", "U1_RX", u1_rx),
            _pin("hostY", "4", "U2_TX", u2_tx), _pin("hostY", "5", "U2_RX", u2_rx), _pin("hostY", "6", "GND", gnd),
        ])
        d1 = _board("d1", "daughter", "H4", [
            _pin("d1", "1", "3V3", pwr_k), _pin("d1", "2", "U1_RX", u1_rx), _pin("d1", "3", "U1_TX", u1_tx), _pin("d1", "4", "GND", gnd),
        ])
        # d2 has UART2 TX/RX swapped -> needs 2 moves on branch end B2 only!
        d2 = _board("d2", "daughter", "H4", [
            _pin("d2", "1", "3V3", pwr_k), _pin("d2", "2", "U2_TX", u2_tx), _pin("d2", "3", "U2_RX", u2_rx), _pin("d2", "4", "GND", gnd),
        ])

        y_harness = HarnessTopologyV2(
            harness_id="HY1",
            ends=(
                HarnessEndV2("A", "P6", keying_code="XH-6", board_slot="hostY", circuits=6),
                HarnessEndV2("B1", "P4", keying_code="XH-4", board_slot="d1", circuits=4),
                HarnessEndV2("B2", "P4", keying_code="XH-4", board_slot="d2", circuits=4),
            ),
            conductors=(
                # 3-terminal Y-spliced PWR and GND conductors!
                ConductorV2("HY-PWR", (TerminalRef("A", "1"), TerminalRef("B1", "1"), TerminalRef("B2", "1")),
                            rated_current_ma=3000),
                ConductorV2("HY-U1A", (TerminalRef("A", "2"), TerminalRef("B1", "2"))),
                ConductorV2("HY-U1B", (TerminalRef("A", "3"), TerminalRef("B1", "3"))),
                ConductorV2("HY-U2A", (TerminalRef("A", "4"), TerminalRef("B2", "2"))),
                ConductorV2("HY-U2B", (TerminalRef("A", "5"), TerminalRef("B2", "3"))),
                ConductorV2("HY-GND", (TerminalRef("A", "6"), TerminalRef("B1", "4"), TerminalRef("B2", "4")),
                            rated_current_ma=3000),
            ),
        )
        ws = WorkspaceEvidenceV2("snap-y", "synth", (host, d1, d2), (hdr6, hsg6, hdr4, hsg4), (y_harness,), frozenset({"PWR", "GND"}))
        order = WorkOrderV2(
            order_id="y-repin",
            host_board_id="hostY",
            targets=(TargetSpec("d1", "J1", "B1"), TargetSpec("d2", "J1", "B2")),
            candidate_harnesses=("HY1",),
            movable_ends=frozenset({"B1", "B2"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual(res.solver_level, "L3")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 2)
        self.assertTrue(all(m.end_id == "B2" for m in res.primary_solution.moves))
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed)

    def test_parallel_power_current_lower_bound_and_add_wire(self):
        hdr = _make_connector_spec("HP4", "MF", "header", 4, "PP4", rated_ma=3000)
        hsg = _make_connector_spec("PP4", "MF", "housing", 4, "HP4", rated_ma=3000)
        # 2 parallel 5V source pins (3A each = 6A), 2 parallel 5V sink pins (2.5A each = 5A total > 1 wire 3A!).
        pwr_s = ElectricalAttr("PWR_5V", "PWR", "source", 5000, 4800, 5200, 5500, 3000, signal_name="PWR")
        pwr_k = ElectricalAttr("PWR_5V", "PWR", "sink", 5000, 4700, 5300, 5500, 2500, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")

        host = _board("hp", "host", "HP4", [
            _pin("hp", "1", "5V", pwr_s), _pin("hp", "2", "5V", pwr_s),
            _pin("hp", "3", "GND", gnd), _pin("hp", "4", "GND", gnd),
        ])
        tgt = _board("tp", "daughter", "HP4", [
            _pin("tp", "1", "5V", pwr_k), _pin("tp", "2", "5V", pwr_k),
            _pin("tp", "3", "GND", gnd), _pin("tp", "4", "GND", gnd),
        ])
        # Stock harness only has 1x5V wire + 1xGND wire (3000 mA < 5000 mA needed!).
        stock = _p2p_harness("H_THIN", "PP4", 4, [("1", "1"), ("3", "3")], rated_ma=3000)
        ws = WorkspaceEvidenceV2("snap-pwr", "synth", (host, tgt), (hdr, hsg), (stock,), frozenset({"PWR", "GND"}))

        order_no_add = WorkOrderV2("pwr-no-add", "hp", (TargetSpec("tp"),), candidate_harnesses=("H_THIN",),
                                   movable_ends=frozenset({"B"}), allow_add_wire=False)
        res_unsat = solve_v2(ws, order_no_add)
        self.assertEqual(res_unsat.verdict, "UNSAT")
        assert res_unsat.unsat_certificate is not None
        self.assertEqual(res_unsat.unsat_certificate.stage, "ELECTRICAL_REDLINE")
        self.assertTrue(any(f.code == "CURRENT_CAPACITY_EXCEEDED" for f in res_unsat.unsat_certificate.findings))
        self.assertTrue(any(r.kind == "ADD_WIRE" for r in res_unsat.unsat_certificate.relaxations))

        order_add = replace(order_no_add, order_id="pwr-add", allow_add_wire=True)
        res_ok = solve_v2(ws, order_add)
        self.assertEqual(res_ok.verdict, "REPIN")
        assert res_ok.primary_solution is not None
        self.assertTrue(any(m.action == "add" for m in res_ok.primary_solution.moves))
        # A 5 A load needs two 3 A supply wires AND two 3 A return wires.
        self.assertEqual(len(res_ok.primary_solution.candidate.topology.conductors), 4)
        self.assertEqual({m.to_cavity for m in res_ok.primary_solution.moves if m.action == "add"}, {"2", "4"})
        proof = recheck_v2(ws, order_add, res_ok.primary_solution.candidate, res_ok)
        self.assertTrue(proof.passed)


class SafetyDiagnosticsMatrixAndRecheckTests(unittest.TestCase):
    def test_s0_s1_s2_electrical_redline_algebra(self):
        p_24v = _pin("A", "1", "24V", ElectricalAttr("PWR_24V", "PWR", "source", 24000, 23000, 25000, 26000))
        p_3v3 = _pin("B", "1", "3V3", ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3200, 3400, 3600))
        p_src2 = _pin("B", "2", "24V_B", ElectricalAttr("PWR_24V", "PWR", "source", 24000, 23000, 25000, 26000))
        p_gnd0 = _pin("B", "4", "GND", ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, isolation_domain="ISO0"))
        p_gnd_iso = _pin("A", "4", "ISO_GND", ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, isolation_domain="ISO_CAN"))
        p_neg = _pin("B", "3", "-12V", ElectricalAttr("PWR_N12", "PWR", "sink", -12000, -12500, -11500, 0))
        p_tx1 = _pin("A", "2", "TX1", ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", direction="out"))
        p_tx2 = _pin("B", "2", "TX2", ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", direction="out"))
        p_can_h = _pin("A", "5", "CANH", ElectricalAttr("CAN0", "CAN", "can_h", 5000))
        p_can_l = _pin("B", "5", "CANL", ElectricalAttr("CAN0", "CAN", "can_l", 5000))
        p_spi0 = _pin("A", "6", "MOSI0", ElectricalAttr("SPI0", "SPI", "mosi", 3300, direction="out"))
        p_spi1 = _pin("B", "6", "MOSI1", ElectricalAttr("SPI1", "SPI", "mosi", 3300, direction="in"))

        self.assertTrue(any(f.severity == "S0" and f.code == "PWR_GND_SHORT" for f in evaluate_net_compatibility((p_24v, p_gnd0))))
        self.assertTrue(any(f.severity == "S0" and f.code == "OVERVOLTAGE_INJECTION" for f in evaluate_net_compatibility((p_24v, p_3v3))))
        self.assertTrue(any(f.severity == "S0" and f.code == "POWER_SOURCE_CONTENTION" for f in evaluate_net_compatibility((p_24v, p_src2))))
        self.assertTrue(any(f.severity == "S0" and f.code == "ISOLATION_DOMAIN_SHORT" for f in evaluate_net_compatibility((p_gnd0, p_gnd_iso))))
        self.assertTrue(any(f.severity == "S0" and f.code == "REVERSE_POLARITY" for f in evaluate_net_compatibility((p_24v, p_neg))))
        self.assertTrue(any(f.severity == "S1" and f.code == "PUSH_PULL_CONTENTION" for f in evaluate_net_compatibility((p_tx1, p_tx2))))
        self.assertTrue(any(f.severity == "S2" and f.code == "DIFF_POLARITY_REVERSED" for f in evaluate_net_compatibility((p_can_h, p_can_l))))
        self.assertTrue(any(f.severity == "S2" and f.code == "BUS_GROUP_MISMATCH" for f in evaluate_net_compatibility((p_spi0, p_spi1))))

    def test_soft_policy_mus_and_elastic_mcs_switch_stock(self):
        ws = load_eda_workspace()
        # H01 -> subB1 with B:2 locked AND max_moved=1 -> SOFT_POLICY UNSAT!
        order = WorkOrderV2(
            order_id="soft-diag",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            candidate_harnesses=("H01",),
            movable_ends=frozenset({"B"}),
            locks=(LockConstraint(kind="physical", end_id="B", cavities=("2",)),),
            max_moved=1,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        assert res.unsat_certificate is not None
        self.assertEqual(res.unsat_certificate.stage, "SOFT_POLICY")
        self.assertTrue(len(res.unsat_certificate.minimal_unsat_constraints) >= 1)
        # Top ranked MCS MUST be switching to existing stock H02 (cost 0, 0 moves PASS)!
        self.assertTrue(res.unsat_certificate.relaxations)
        top_mcs = res.unsat_certificate.relaxations[0]
        self.assertEqual(top_mcs.kind, "SWITCH_STOCK")
        self.assertEqual(top_mcs.suggested_harness_id, "H02")
        self.assertEqual(top_mcs.suggested_moves, 0)
        # Elastic unlock suggestion should also be present.
        self.assertTrue(any(r.kind == "UNLOCK_CAVITY" for r in res.unsat_certificate.relaxations))
        self.assertTrue(recheck_v2(ws, order, None, res).passed)

    def test_l4_matrix_and_fleet_cover_with_s0_mismating_filter(self):
        # 2x3 fleet where one unkeyed harness causes S0 PWR-GND short on revC, while keyed harnesses are safe.
        hdr_a = _make_connector_spec("XH4-H", "XH", "header", 4, "XH4-P", keying_code="KEY_STD")
        hsg_a = _make_connector_spec("XH4-P", "XH", "housing", 4, "XH4-H", keying_code="KEY_STD")
        hdr_k = _make_connector_spec("XH4K-H", "XH", "header", 4, "XH4K-P", keying_code="KEY_REV")
        hsg_k = _make_connector_spec("XH4K-P", "XH", "housing", 4, "XH4K-H", keying_code="KEY_REV")

        ps = ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3300, 3300, 3300, signal_name="PWR")
        pk = ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3300, 3300, 3300, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
        tx = ElectricalAttr("UART0", "UART", "tx", 3300, 0, 3300, 3300, pull_type="push_pull", signal_name="TX", direction="out")
        rx = ElectricalAttr("UART0", "UART", "rx", 3300, 0, 3300, 3300, signal_name="RX", direction="in")

        host = _board("M1", "host", "XH4-H", [_pin("M1", "1", "3V3", ps), _pin("M1", "2", "TX", tx), _pin("M1", "3", "RX", rx), _pin("M1", "4", "GND", gnd)])
        b0 = _board("B0", "daughter", "XH4-H", [_pin("B0", "1", "3V3", pk), _pin("B0", "2", "RX", rx), _pin("B0", "3", "TX", tx), _pin("B0", "4", "GND", gnd)])
        b1 = _board("B1", "daughter", "XH4-H", [_pin("B1", "1", "3V3", pk), _pin("B1", "2", "TX", tx), _pin("B1", "3", "RX", rx), _pin("B1", "4", "GND", gnd)])
        # B2 reverses PWR and GND (1=GND, 4=3V3) on the SAME unkeyed header -> plugging straight H_B0 burns B2 (S0)!
        b2 = _board("B2", "daughter", "XH4-H", [_pin("B2", "1", "GND", gnd), _pin("B2", "2", "RX", rx), _pin("B2", "3", "TX", tx), _pin("B2", "4", "3V3", pk)])

        h_b0 = _p2p_harness("H_B0", "XH4-P", 4, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], keying_code="KEY_STD", unit_cost_cents=100)
        h_b1 = _p2p_harness("H_B1", "XH4-P", 4, [("1", "1"), ("2", "3"), ("3", "2"), ("4", "4")], keying_code="KEY_STD", unit_cost_cents=100)
        h_b2 = _p2p_harness("H_B2", "XH4-P", 4, [("1", "4"), ("2", "2"), ("3", "3"), ("4", "1")], keying_code="KEY_STD", unit_cost_cents=120)

        ws = WorkspaceEvidenceV2("snap-fleet", "synth", (host, b0, b1, b2), (hdr_a, hsg_a, hdr_k, hsg_k), (h_b0, h_b1, h_b2), frozenset({"PWR", "GND"}))

        matrix = compute_compat_matrix(ws, host_boards=("M1",), target_boards=("B0", "B1", "B2"))
        self.assertEqual(len(matrix), 9)
        h_b0_on_b2 = next(c for c in matrix if c.harness_id == "H_B0" and c.target_board_id == "B2")
        self.assertFalse(h_b0_on_b2.before_compatible)
        assert h_b0_on_b2.before_hazard is not None
        self.assertEqual(h_b0_on_b2.before_hazard.max_severity, "S0")
        self.assertEqual(h_b0_on_b2.before_hazard.hazard_class, "CRITICAL_POWER_HAZARD")

        # Fleet cover covering (M1, B0), (M1, B1), (M1, B2) -> exact 3 SKUs, reports S0 mismating pairs!
        cover = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1"), ("M1", "B2")])
        self.assertTrue(cover.feasible)
        self.assertEqual(cover.total_sku_count, 3)
        self.assertEqual(cover.total_cost, 320)
        self.assertTrue(cover.s0_mismating_pairs)

        # With avoid_s0_mismating=True across all boards including B2 -> unkeyed harnesses filtered -> infeasible!
        safe_cover = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1")], avoid_s0_mismating=True, all_boards_for_mismating=("B0", "B1", "B2"))
        self.assertFalse(safe_cover.feasible)
        # If B2 is excluded from the mismating pool (only B0 & B1 share the unkeyed header), H_B0 + H_B1 have 0 S0 hazards!
        safe_b01 = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1")], avoid_s0_mismating=True, all_boards_for_mismating=("B0", "B1"))
        self.assertTrue(safe_b01.feasible)
        self.assertEqual(safe_b01.selected_harnesses, ("H_B0", "H_B1"))
        self.assertEqual(safe_b01.s0_mismating_pairs, ())

    def test_recheck_blocks_tampered_file_s0_short_forged_dual_and_forged_hall(self):
        ws, order_repin, _ = load_eda_case("cases/case02_repin.json")
        res = solve_v2(ws, order_repin)
        assert res.primary_solution is not None

        # 1. Tamper disk file after write -> RecheckErrorV2 on digest mismatch!
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "cand.json"
            digest = write_candidate_v2(p, res.primary_solution.candidate)
            p.write_bytes(p.read_bytes() + b"\n")
            with self.assertRaisesRegex(RecheckErrorV2, "篡改"):
                recheck_v2(ws, order_repin, p, res, written_digest=digest)

        # 2. Forge DualCertificate (perturb dual_u by +1) -> caught by complementary slackness!
        assert res.primary_solution.dual_certificate is not None
        bad_dual = replace(
            res.primary_solution.dual_certificate,
            dual_u=(res.primary_solution.dual_certificate.dual_u[0] + 1, *res.primary_solution.dual_certificate.dual_u[1:]),
        )
        forged_sol = replace(res.primary_solution, dual_certificate=bad_dual)
        forged_res = replace(res, solutions=(forged_sol,))
        with self.assertRaisesRegex(RecheckErrorV2, "对偶证书"):
            recheck_v2(ws, order_repin, forged_sol.candidate, forged_res)
        proof_fail = recheck_v2(ws, order_repin, forged_sol.candidate, forged_res, raise_on_fail=False)
        self.assertFalse(proof_fail.passed)

        # 3. Forge candidate topology swapping PWR(1) and GND(4) -> caught by Union-Find S0 redline!
        bad_conds = list(res.primary_solution.candidate.topology.conductors)
        # Swap B cavities of wire 1 (PWR) and wire 4 (GND)
        bad_conds[0] = replace(bad_conds[0], terminals=(TerminalRef("A", "1", "J1"), TerminalRef("B", "4", "J1")))
        bad_conds[3] = replace(bad_conds[3], terminals=(TerminalRef("A", "4", "J1"), TerminalRef("B", "1", "J1")))
        bad_topo = replace(res.primary_solution.candidate.topology, conductors=tuple(bad_conds))
        bad_cand = replace(res.primary_solution.candidate, topology=bad_topo)
        open_order = replace(order_repin, locks=(), protected_signals=frozenset())
        bad_sol = replace(res.primary_solution, candidate=bad_cand, moved_terminals=4, total_cost=400, dual_certificate=None)
        bad_res = replace(res, solutions=(bad_sol,))
        with self.assertRaisesRegex(RecheckErrorV2, "PWR_GND_SHORT|安全审计"):
            recheck_v2(ws, open_order, bad_cand, bad_res)

        # 4. Forge HallWitness omitting a valid compatible cavity on UNSAT!
        ws_u, order_u, _ = load_eda_case("cases/case03_unsat.json", ws)
        res_u = solve_v2(ws_u, order_u)
        # Forged Hall witness claiming H01-W1 (PWR) has 0 compatible cavities on subB0 & subB1 (actually cavity 1 IS compatible!).
        forged_hw = HallWitness(left_set=("H01-W1",), right_neighbors=(), target_boards=("subB0", "subB1"), reason="forged")
        forged_unsat = replace(res_u, unsat_certificate=UnsatCertificate("HARD_PHYSICAL", "forged", hall_witnesses=(forged_hw,)))
        with self.assertRaisesRegex(RecheckErrorV2, "伪造 Hall 见证集"):
            recheck_v2(ws_u, order_u, None, forged_unsat)

        # 5. False UNSAT when H01 actually passes subB0!
        ws_p, order_p, _ = load_eda_case("cases/case01_reuse.json", ws)
        false_unsat = SolveResultV2(
            verdict="UNSAT",
            snapshot_id=ws_p.snapshot_id,
            order_id=order_p.order_id,
            unsat_certificate=UnsatCertificate("SOFT_POLICY", "false unsat"),
        )
        with self.assertRaisesRegex(RecheckErrorV2, "虚假 UNSAT"):
            recheck_v2(ws_p, order_p, None, false_unsat)


if __name__ == "__main__":
    unittest.main()
