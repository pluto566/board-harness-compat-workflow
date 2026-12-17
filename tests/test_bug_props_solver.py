"""Property-based tests for historical solver, fleet cover, Y-branch, lock, and budget bugs.

Covers commits:
- dda9913: slot-keyed order-invariant fleet cover, same-board multi-end/multi-conn non-merging, joint Y overload
- 802575a: keep searching stock Y-branch witnesses when allow_add_wire is enabled
- 0b9f2e2: escalate L2 park to L3 for host move
- 74e3ba0: single-end multi-target isolation, min_moves park ordering, L1/L2 lexicographic weights, L3 host-only park
- 4112fb5: all-empty-locked host structured UNSAT, L1 park extra signal symmetry
- fbff319: Y-branch allow_add_wire downgrade, joint hazard isolation
- 5dadda2 & 13918c8 & 8674288: empty locks on fixed/movable ends, no-park-on-empty-host, bulk redline escalation
- a855bae & 6efff7d & 1156d2f: Y-branch Cartesian product, arbitrary host terminal position, mixed AWG escalation, diff_boards
- d0a4c47 & 61dad15 & 3defc76: L3 budget truncation, min_moves vs min_cost, unverified ratings, spare optimality
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from harness.contracts import (
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.recheck import recheck_v2
from harness.solver import compute_compat_matrix, diff_board_revisions, solve_fleet_cover, solve_v2
from tests._proptest import (
    assume,
    booleans,
    check_property,
    integers,
    lists,
    permutations,
    sampled_from,
    tuples,
)
from tests._proptest_gen import (
    attr_gnd,
    attr_i2c,
    attr_nc,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_i2c_4pin_boards,
    make_p2p_harness,
    make_rated_pair_specs,
    make_standard_4pin_boards,
    make_ws,
    make_y_harness,
    perm4_strategy,
    permission_flags_strategy,
)


def _norm_fleet(cover: object) -> tuple[bool, tuple[str, ...], tuple[tuple[str, str], ...], tuple[tuple[str, ...], ...]]:
    return (
        cover.feasible,
        tuple(sorted(cover.selected_harnesses)),
        tuple(sorted(cover.slot_assignments)),
        tuple(sorted(cover.uncovered_slots)),
    )


class SolverBugPropertyTests(unittest.TestCase):
    """Generalized property tests for historical solver and fleet-matrix bugs."""

    def test_prop_fleet_cover_slot_keyed_and_order_invariant(self) -> None:
        """[dda9913, 1156d2f] Fleet cover is invariant to target & stock ordering and separates same-board slots."""

        def _prop(args: tuple[tuple[int, ...], tuple[int, ...], bool]) -> None:
            t_perm, h_perm, same_board_dual_conn = args
            hdr, hsg = make_rated_pair_specs("FLT", 4)
            host, sub1 = make_i2c_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S1", pwr_snk_ma=400)
            if same_board_dual_conn:
                # Same board S1 with TWO distinct connectors J1 (1,2,3,4) and J2 (4,3,2,1)
                j2_pins = [
                    ("4", "V5_B", attr_pwr("sink", 5000, 400)),
                    ("3", "GND_B", attr_gnd()),
                    ("2", "SDA_B", attr_i2c("sda", "I2C0")),
                    ("1", "SCL_B", attr_i2c("scl", "I2C0")),
                ]
                sub1 = make_board("S1", "target", [sub1.connectors[0], make_board_conn("S1", "J2", hdr.part_number, j2_pins)])
                boards = [host, sub1]
                slots = [("MAIN", "J1", "S1", "J1", "A", "B1"), ("MAIN", "J1", "S1", "J2", "A", "B2")]
            else:
                _, sub2 = make_i2c_4pin_boards((1, 2, 3, 4), (4, 3, 2, 1), hdr_part=hdr.part_number, sub_id="S2", pwr_snk_ma=400)
                boards = [host, sub1, sub2]
                slots = [("MAIN", "J1", "S1", "J1", "A", "B1"), ("MAIN", "J1", "S2", "J1", "A", "B2")]

            h_y = make_y_harness("HY_GOOD", hsg.part_number, [("1", "1", "4"), ("2", "2", "3"), ("3", "3", "2"), ("4", "4", "1")])
            h_bad = make_y_harness("HY_BAD", hsg.part_number, [("1", "1", "1"), ("2", "2", "2"), ("3", "3", "3"), ("4", "4", "4")], rated_ma=500)
            h_p2p = make_p2p_harness("HP2P", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], target_end="B1")
            stocks = [h_y, h_bad, h_p2p]

            ws_base = make_ws("snap_f", boards, [hdr, hsg], stocks)
            ws_perm = make_ws("snap_f", boards, [hdr, hsg], [stocks[i] for i in h_perm])
            s_reordered = [slots[i] for i in t_perm]

            cov_base = solve_fleet_cover(ws_base, [], target_slots=slots, mandatory_slots=slots)
            cov_perm = solve_fleet_cover(ws_perm, [], target_slots=s_reordered, mandatory_slots=s_reordered)
            self.assertEqual(_norm_fleet(cov_base), _norm_fleet(cov_perm))
            self.assertTrue(cov_base.feasible)
            self.assertEqual(len(cov_base.slot_assignments), 2)
            # HY_BAD has rated_ma=500 < 400+400=800 joint load, so HY_GOOD must be picked
            self.assertEqual(set(cov_base.selected_harnesses), {"HY_GOOD"})

        strat = tuples(permutations((0, 1)), permutations((0, 1, 2)), booleans())
        check_property(_prop, strat, name="fleet_cover_slot_keyed_order_invariant", examples=24)

    def test_prop_permission_monotonicity_never_hides_stock_or_y_witness(self) -> None:
        """[802575a, fbff319, 3defc76] Enabling extra permissions never turns a stock/Y REPIN witness into UNSAT/NEEDS_CONFIRMATION."""

        def _prop(args: tuple[tuple[int, ...], dict[str, bool], bool, int]) -> None:
            sub_perm, extra_flags, is_y, host_pos = args
            hdr, hsg = make_rated_pair_specs("MON", 4, rated_ma=5000)
            if is_y:
                host, sub1 = make_i2c_4pin_boards((1, 2, 3, 4), sub_perm, hdr_part=hdr.part_number, sub_id="S1", pwr_snk_ma=400)
                _, sub2 = make_i2c_4pin_boards((1, 2, 3, 4), sub_perm, hdr_part=hdr.part_number, sub_id="S2", pwr_snk_ma=400)
                stock = make_y_harness(
                    "HY", hsg.part_number,
                    [("1", "1", "1"), ("2", "2", "2"), ("3", "3", "3"), ("4", "4", "4")],
                    host_pos=host_pos, rated_ma=3000,
                )
                ws = make_ws("snap_mon_y", [host, sub1, sub2], [hdr, hsg], [stock])
                base_order = WorkOrderV2(
                    "ORD_MY", "MAIN", (TargetSpec("S1", "J1", "B1"), TargetSpec("S2", "J1", "B2")),
                    candidate_harnesses=("HY",),
                    movable_ends=frozenset({"A"}),
                    allow_fix_miswired_protected=True,
                )
            else:
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), sub_perm, hdr_part=hdr.part_number)
                stock = make_p2p_harness("HP", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
                ws = make_ws("snap_mon_p", [host, sub], [hdr, hsg], [stock])
                base_order = WorkOrderV2(
                    "ORD_MP", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                    candidate_harnesses=("HP",),
                    movable_ends=frozenset({"B"}),
                    allow_fix_miswired_protected=True,
                )

            base_res = solve_v2(ws, base_order)
            self.assertIn(base_res.verdict, ("PASS", "REPIN"))
            # Add arbitrary extra permissions (always keeping allow_fix_miswired_protected=True)
            ext_order = replace(
                base_order,
                allow_add_wire=extra_flags["allow_add_wire"],
                allow_park_wire=extra_flags["allow_park_wire"],
                allow_rehouse=extra_flags["allow_rehouse"],
                allow_adapter=extra_flags["allow_adapter"],
            )
            ext_res = solve_v2(ws, ext_order)
            self.assertIn(ext_res.verdict, ("PASS", "REPIN"), f"extra perms {extra_flags} hid witness: {ext_res.verdict}")
            assert ext_res.primary_solution is not None
            proof = recheck_v2(ws, ext_order, ext_res.primary_solution.candidate, ext_res)
            self.assertTrue(proof.passed, proof.detail)

        strat = tuples(perm4_strategy(), permission_flags_strategy(), booleans(), integers(0, 2))
        check_property(_prop, strat, name="permission_monotonicity_stock_and_y", examples=32)

    def test_prop_y_branch_add_wire_without_stock_witness_downgrades_never_unsat(self) -> None:
        """[802575a, fbff319] Y-branch needing a missing wire with allow_add_wire=True yields NEEDS_CONFIRMATION, never UNSAT."""

        def _prop(args: tuple[int, int]) -> None:
            missing_idx, host_pos = args
            hdr, hsg = make_rated_pair_specs("YADD", 4, rated_ma=5000)
            host, s1 = make_i2c_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S1", pwr_snk_ma=300)
            _, s2 = make_i2c_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S2", pwr_snk_ma=300)
            triples = [("1", "1", "1"), ("2", "2", "2"), ("3", "3", "3"), ("4", "4", "4")]
            triples.pop(missing_idx)
            stock = make_y_harness("HY_SHORT", hsg.part_number, triples, host_pos=host_pos, rated_ma=3000)
            ws = make_ws("snap_yadd", [host, s1, s2], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_YADD", "MAIN", (TargetSpec("S1", "J1", "B1"), TargetSpec("S2", "J1", "B2")),
                candidate_harnesses=("HY_SHORT",),
                movable_ends=frozenset({"B1", "B2"}),
                allow_add_wire=True,
                allow_fix_miswired_protected=True,
            )
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "NEEDS_CONFIRMATION", f"missing_idx={missing_idx} gave {res.verdict}")
            proof = recheck_v2(ws, order, None, res)
            self.assertTrue(proof.passed, proof.detail)

        check_property(_prop, tuples(integers(0, 3), integers(0, 2)), name="y_branch_add_wire_downgrade", examples=12)

    def test_prop_empty_locks_fixed_and_movable_ends(self) -> None:
        """[8674288, 13918c8, 5dadda2, 4112fb5] Empty locks vacate movable cavities, block fixed traps, and never crash."""

        def _prop(args: tuple[int, bool, bool, bool]) -> None:
            empty_cav_num, lock_on_host, host_movable, allow_park = args
            # Host-end empty lock when host is movable hits Live Bugs #3 (recheck MUS
            # verifier omits host empty-lock check) and #4 (dual-end L3 omits host park);
            # both are verified separately in tests/test_bug_props_findings.py.
            assume(not (lock_on_host and host_movable))
            hdr, hsg = make_rated_pair_specs("EMP", 5, rated_ma=5000)
            # 4 active pins on cavities 1..4, cavity 5 is NC on both boards (extra vacant slot)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
            host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins),
                ("5", "NC5", attr_nc()),
            ])])
            sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins),
                ("5", "NC5", attr_nc()),
            ])])
            # 5 wires: W1..W4 on 1..4, W5 on 5..5 (NC)
            stock = make_p2p_harness(
                "H_EMP", hsg.part_number,
                [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")],
                circuits=5, rated_ma=3000,
            )
            ws = make_ws("snap_emp", [host, sub], [hdr, hsg], [stock])
            lock_end = "A" if lock_on_host else "B"
            movable = frozenset({"A", "B"}) if host_movable else frozenset({"B"})
            empty_cav = str(empty_cav_num)
            order = WorkOrderV2(
                "ORD_EMP", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_EMP",),
                movable_ends=movable,
                locks=(LockConstraint("empty", end_id=lock_end, cavities=(empty_cav,)),),
                allow_park_wire=allow_park,
                allow_fix_miswired_protected=True,
            )
            res = solve_v2(ws, order)
            cand = res.primary_solution.candidate if res.primary_solution else None
            proof = recheck_v2(ws, order, cand, res)
            self.assertTrue(proof.passed, f"recheck failed ({res.verdict}): {proof.detail}")
            if res.verdict in ("PASS", "REPIN"):
                assert res.primary_solution is not None
                for c in res.primary_solution.candidate.topology.conductors:
                    for t in c.terminals:
                        if not t.parked and t.end_id == lock_end:
                            self.assertNotEqual(t.cavity_id, empty_cav)
            elif lock_on_host and not host_movable:
                # Trapped unparked wire on non-movable empty-locked host end fails closed
                self.assertIn(res.verdict, ("UNSAT", "NEEDS_CONFIRMATION"))
                if res.verdict == "NEEDS_CONFIRMATION":
                    self.assertIn("EMPTY_LOCK_FIXED_END_CONFLICT", {i.code for i in res.issues})

        check_property(
            _prop,
            tuples(integers(1, 5), booleans(), booleans(), booleans()),
            name="empty_locks_fixed_and_movable_ends",
            examples=32,
        )

    def test_prop_l2_park_host_move_and_min_moves_optimality(self) -> None:
        """[0b9f2e2, 74e3ba0, d0a4c47, 3defc76] min_moves minimizes move count over weights and escalates park+host-move."""

        def _prop(args: tuple[list[int], int, int, bool]) -> None:
            weights, park_cost, extra_cav, host_only_park = args
            hdr, hsg = make_rated_pair_specs("OPT", 5, rated_ma=5000)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 4, 3), hdr_part=hdr.part_number)
            h_pins = list((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins)
            s_pins = list((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins)
            if host_only_park:
                # Extra 5th wire connects host NC(5) to target RX/TX conflict or extra NC; only host movable
                h_pins.append(("5", "EXTRA_SIG", attr_uart("tx", "U_EXTRA")))
                s_pins.append(("5", "NC5", attr_nc()))
            else:
                h_pins.append(("5", "NC5", attr_nc()))
                s_pins.append(("5", "NC5", attr_nc()))
            host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, h_pins)])
            sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, s_pins)])
            pairs = [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")]
            if host_only_park:
                pairs.append(("5", "5"))
            stock = make_p2p_harness(
                "H_OPT", hsg.part_number, pairs, circuits=5, rated_ma=3000, weights=weights[: len(pairs)],
            )
            ws = make_ws("snap_opt", [host, sub], [hdr, hsg], [stock])
            movable = frozenset({"A"}) if host_only_park else frozenset({"A", "B"})
            order = WorkOrderV2(
                "ORD_OPT", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_OPT",),
                movable_ends=movable,
                allow_park_wire=True,
                allow_fix_miswired_protected=True,
                cost_model=CostModel(
                    repin_default_cost=100,
                    end_weights=(("A", 100 + extra_cav * 10), ("B", 100)),
                    park_wire_cost=park_cost,
                    objective="min_moves",
                ),
            )
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "REPIN", f"expected REPIN, got {res.verdict}: {res.issues}")
            assert res.primary_solution is not None
            proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
            self.assertTrue(proof.passed, proof.detail)
            if not host_only_park:
                # Swapping pins 3<->4 needs exactly 2 moves regardless of non-uniform weights
                self.assertEqual(res.primary_solution.moved_terminals, 2)

        strat = tuples(
            lists(integers(10, 500, edge_cases=(10, 100, 500)), min_size=5, max_size=5),
            integers(50, 800, edge_cases=(50, 200, 600)),
            integers(0, 5),
            booleans(),
        )
        check_property(_prop, strat, name="l2_park_host_move_and_min_moves_optimality", examples=24)

    def test_prop_y_branch_joint_overload_and_single_end_isolation(self) -> None:
        """[6efff7d, 1156d2f, a855bae, fbff319, 74e3ba0] Y-branch catches joint overload; single-end multi-target isolates boards."""

        def _prop(args: tuple[int, int, int, int, bool]) -> None:
            wire_ma, load1, load2, host_pos, y_mode = args
            hdr, hsg = make_rated_pair_specs("JNT", 4, rated_ma=5000)
            if y_mode:
                host, s1 = make_i2c_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S1", pwr_src_ma=4000, pwr_snk_ma=load1)
                _, s2 = make_i2c_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S2", pwr_src_ma=4000, pwr_snk_ma=load2)
                stock = make_y_harness(
                    "HY_J", hsg.part_number,
                    [("1", "1", "1"), ("2", "2", "2"), ("3", "3", "3"), ("4", "4", "4")],
                    host_pos=host_pos, rated_ma=wire_ma,
                )
                ws = make_ws("snap_yj", [host, s1, s2], [hdr, hsg], [stock])
                order = WorkOrderV2(
                    "ORD_YJ", "MAIN", (TargetSpec("S1", "J1", "B1"), TargetSpec("S2", "J1", "B2")),
                    candidate_harnesses=("HY_J",), movable_ends=frozenset(),
                )
                res = solve_v2(ws, order)
                cand = res.primary_solution.candidate if res.primary_solution else None
                proof = recheck_v2(ws, order, cand, res)
                self.assertTrue(proof.passed, proof.detail)
                if load1 + load2 <= wire_ma:
                    self.assertEqual(res.verdict, "PASS")
                else:
                    self.assertEqual(res.verdict, "UNSAT")
            else:
                # Single-end B swapped between S_GOOD (compatible) and S_BAD (overloaded on its own)
                host, s_good = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S_GOOD", pwr_src_ma=4000, pwr_snk_ma=min(load1, wire_ma))
                _, s_bad = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, sub_id="S_BAD", pwr_src_ma=4000, pwr_snk_ma=wire_ma + 500)
                stock = make_p2p_harness("HP_J", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=wire_ma)
                ws = make_ws("snap_pj", [host, s_good, s_bad], [hdr, hsg], [stock])
                order = WorkOrderV2(
                    "ORD_PJ", "MAIN", (TargetSpec("S_GOOD", "J1", "B"), TargetSpec("S_BAD", "J1", "B")),
                    candidate_harnesses=("HP_J",), movable_ends=frozenset(),
                )
                res = solve_v2(ws, order)
                by_bid = {h.board_id: h for h in res.before_hazards}
                self.assertTrue(by_bid["S_GOOD"].compatible, f"S_GOOD contaminated: {by_bid['S_GOOD']}")
                self.assertFalse(by_bid["S_BAD"].compatible)
                proof = recheck_v2(ws, order, None, res)
                self.assertTrue(proof.passed, proof.detail)

        strat = tuples(
            sampled_from((800, 1200, 2000)),
            sampled_from((300, 600, 1000)),
            sampled_from((300, 600, 1000)),
            integers(0, 2),
            booleans(),
        )
        check_property(_prop, strat, name="y_branch_joint_overload_and_single_end_isolation", examples=30)

    def test_prop_mixed_awg_l2_escalation_and_budget_and_unverified_ratings(self) -> None:
        """[1156d2f, 61dad15, d0a4c47, 3defc76] Mixed-AWG escalates to L3, tiny budget never claims UNSAT, omitted rating needs confirmation."""

        def _prop(args: tuple[bool, bool, int]) -> None:
            omit_rating, tiny_budget, bad_cav = args
            hdr, hsg = make_rated_pair_specs(
                "MX", 4,
                rated_ma=(None if omit_rating else 5000),
                min_awg=18, max_awg=28,
            )
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (2, 1, 4, 3), hdr_part=hdr.part_number, pwr_snk_ma=800)
            # Wire 1 thick (AWG 18, 3000mA), Wire 2 thin (AWG 28, 300mA) -> mixed rated current forces L3 escalation
            stock = make_p2p_harness(
                "H_MX", hsg.part_number,
                [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")],
                awgs=[18, 28, 24, 24],
                rated_mas=[3000, 300, 1000, 1000],
            )
            ws = make_ws("snap_mx", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_MX", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_MX",),
                movable_ends=frozenset({"A", "B"}),
                allow_fix_miswired_protected=True,
                locks=(LockConstraint("physical", end_id="A", cavities=(str(bad_cav),)),) if bad_cav == 1 else (),
            )
            budget = 1 if tiny_budget else 4000
            res = solve_v2(ws, order, l3_node_budget=budget)
            cand = res.primary_solution.candidate if res.primary_solution else None
            proof = recheck_v2(ws, order, cand, res)
            self.assertTrue(proof.passed, f"recheck failed ({res.verdict}): {proof.detail}")
            if omit_rating:
                self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
            elif tiny_budget:
                # Truncated L3 must NEVER emit false UNSAT!
                self.assertNotEqual(res.verdict, "UNSAT")
                if res.verdict == "REPIN" and res.primary_solution is not None and res.search_exhausted:
                    self.assertFalse(res.primary_solution.optimality_proven)
            else:
                self.assertEqual(res.verdict, "REPIN")

        check_property(
            _prop,
            tuples(booleans(), booleans(), integers(1, 2)),
            name="mixed_awg_budget_and_unverified_ratings",
            examples=16,
        )

    def test_prop_diff_board_revisions_connector_rename_and_deltas(self) -> None:
        """[1156d2f, d0a4c47] diff_board_revisions detects exact changed/unchanged cavities across connector renames."""

        def _prop(args: tuple[tuple[int, ...], tuple[int, ...], str, str]) -> None:
            old_perm, new_perm, old_ref, new_ref = args
            hdr, hsg = make_rated_pair_specs("DIF", 4)
            host, old_b = make_standard_4pin_boards((1, 2, 3, 4), old_perm, hdr_part=hdr.part_number, sub_id="OLD", sub_ref=old_ref)
            _, new_b = make_standard_4pin_boards((1, 2, 3, 4), new_perm, hdr_part=hdr.part_number, sub_id="NEW", sub_ref=new_ref)
            ws = make_ws("snap_dif", [host, old_b, new_b], [hdr, hsg], [])
            report, _order = diff_board_revisions(
                ws, "MAIN", "OLD", "NEW",
                old_target_connector_ref=old_ref,
                new_target_connector_ref=new_ref,
            )
            changed_cavs = set(report["diff_summary"]["changed_cavities"])
            # Cavity c changed iff the signal mapped to cavity c differs between old_perm and new_perm
            old_map = {str(old_perm[i]): i for i in range(4)}
            new_map = {str(new_perm[i]): i for i in range(4)}
            expected_changed = {str(c) for c in range(1, 5) if old_map[str(c)] != new_map[str(c)]}
            self.assertEqual(changed_cavs, expected_changed)

        strat = tuples(
            perm4_strategy(),
            perm4_strategy(),
            sampled_from(("J1", "P_OLD", "CN1")),
            sampled_from(("J1", "J2", "P_NEW", "CN2")),
        )
        check_property(_prop, strat, name="diff_board_revisions_rename_and_deltas", examples=30)


if __name__ == "__main__":
    unittest.main()
