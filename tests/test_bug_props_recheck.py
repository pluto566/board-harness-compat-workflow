"""Property-based tests for historical recheck, certificate, UNSAT substantiation, and receipt bugs.

Covers commits:
- e6ef987: recheck certificate consistency, multi-end UNSAT substantiation, proof scope, L3 optimality refuter
- 3defc76: forgery resistance, native boolean permissions, unassigned-end bounds, receipt/delivery integrity
- 8674288 & 5dadda2: empty-lock & dual certificate enforcement
- 1156d2f: custom end/connector matrix recheck parity
- 57c9845: SOP continuity status parity & multi-harness isolation
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from harness.contracts import (
    CompatibilityFinding, ConductorV2, DualCertificate, HarnessEndV2, HarnessTopologyV2,
    LockConstraint, MoveOperation, TargetSpec, TerminalRef, UnsatCertificate, WorkOrderV2,
)
from harness.evidence import apply_candidate_to_workspace, import_continuity_receipt
from harness.io_utils import ConfirmationRequiredV2
from harness.order_flow.order_input import decode_saved_order
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.reporting import build_continuity_receipt_template
from harness.reporting.sop_continuity import resolve_continuity_status
from harness.solver import solve_v2
from tests._proptest import assume, booleans, check_property, integers, sampled_from, tuples
from tests._proptest_gen import (
    attr_nc, make_board, make_board_conn, make_p2p_harness,
    make_rated_pair_specs, make_standard_4pin_boards, make_ws, perm4_strategy,
)


def _solve_repin_case(sub_perm: tuple[int, ...]):
    hdr, hsg = make_rated_pair_specs("RC", 4, rated_ma=5000)
    host, sub = make_standard_4pin_boards((1, 2, 3, 4), sub_perm, hdr_part=hdr.part_number)
    stock = make_p2p_harness("H_RC", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
    ws = make_ws("snap_rc", [host, sub], [hdr, hsg], [stock])
    order = WorkOrderV2(
        "ORD_RC", "MAIN", (TargetSpec("SUB", "J1", "B"),),
        candidate_harnesses=("H_RC",),
        movable_ends=frozenset({"B"}),
        allow_fix_miswired_protected=True,
    )
    res = solve_v2(ws, order)
    return ws, order, res


class RecheckBugPropertyTests(unittest.TestCase):
    """Generalized property tests for independent recheck, certificates, permissions, and receipts."""

    def test_prop_certificate_field_tampering_always_rejected(self) -> None:
        """[e6ef987, 3defc76, 8674288, 1156d2f] Mutating any solution/certificate/matrix/hazard field fails recheck_v2."""

        tamper_modes = (
            "action_tier",
            "cycle_complexity",
            "compatible_boards",
            "solver_level",
            "forge_moves",
            "mutate_awg",
            "mutate_housing",
            "truncate_dual",
            "drop_matrix_cell",
            "relabel_before_hazard",
        )

        def _prop(args: tuple[tuple[int, ...], str]) -> None:
            sub_perm, mode = args
            assume(sub_perm != (1, 2, 3, 4))  # ensure real REPIN with moves and before_hazards
            ws, order, res = _solve_repin_case(sub_perm)
            self.assertEqual(res.verdict, "REPIN")
            assert res.primary_solution is not None
            sol = res.primary_solution
            cand = sol.candidate

            # Baseline untampered result passes cleanly
            base_proof = recheck_v2(ws, order, cand, res)
            self.assertTrue(base_proof.passed, base_proof.detail)

            tampered_res = res
            tampered_cand = cand
            if mode == "action_tier":
                bad_tier = 2 if sol.action_tier != 2 else 0
                tampered_res = replace(res, solutions=(replace(sol, action_tier=bad_tier),))
            elif mode == "cycle_complexity":
                tampered_res = replace(res, solutions=(replace(sol, cycle_complexity=sol.cycle_complexity + 3),))
            elif mode == "compatible_boards":
                tampered_res = replace(res, solutions=(replace(sol, compatible_boards=()),))
            elif mode == "solver_level":
                # Single-end without allow_add_wire cannot declare L2
                tampered_res = replace(res, solver_level="L2")
            elif mode == "forge_moves":
                tampered_cand = replace(cand, moves=())
                tampered_res = replace(res, solutions=(replace(sol, moves=(), candidate=tampered_cand),))
            elif mode == "mutate_awg":
                c0 = cand.topology.conductors[0]
                bad_topo = replace(cand.topology, conductors=(replace(c0, awg=c0.awg + 2), *cand.topology.conductors[1:]))
                tampered_cand = replace(cand, topology=bad_topo)
                tampered_res = replace(res, solutions=(replace(sol, candidate=tampered_cand),))
            elif mode == "mutate_housing":
                e0 = cand.topology.ends[0]
                bad_topo = replace(cand.topology, ends=(replace(e0, housing_part="FAKE-HSG"), *cand.topology.ends[1:]))
                tampered_cand = replace(cand, topology=bad_topo)
                tampered_res = replace(res, solutions=(replace(sol, candidate=tampered_cand),))
            elif mode == "truncate_dual":
                assume(sol.dual_certificate is not None)
                dc = sol.dual_certificate
                assert dc is not None
                bad_dc = DualCertificate(dc.algorithm, dc.left_keys[:-1], dc.right_keys, dc.dual_u[:-1], dc.dual_v, dc.objective_value, dc.slack_verified)
                tampered_res = replace(res, solutions=(replace(sol, dual_certificate=bad_dc),))
            elif mode == "drop_matrix_cell":
                assume(len(res.matrix) >= 1)
                tampered_res = replace(res, matrix=())
            elif mode == "relabel_before_hazard":
                assume(bool(res.before_hazards) and bool(res.before_hazards[0].findings))
                bh0 = res.before_hazards[0]
                f0 = bh0.findings[0]
                bad_f = replace(f0, code="KEYING_MISMATCH", severity="S3")
                bad_bh = replace(bh0, findings=(bad_f, *bh0.findings[1:]))
                tampered_res = replace(res, before_hazards=(bad_bh, *res.before_hazards[1:]))

            with self.assertRaises(RecheckErrorV2, msg=f"mode={mode} perm={sub_perm} bypassed recheck!"):
                recheck_v2(ws, order, tampered_cand, tampered_res)

        check_property(
            _prop,
            tuples(perm4_strategy(), sampled_from(tamper_modes)),
            name="certificate_field_tampering_rejected",
            examples=40,
        )

    def test_prop_unsat_stage_substantiation_and_forgery_blocked(self) -> None:
        """[e6ef987, 3defc76, 5dadda2] All 4 UNSAT stages substantiate genuinely and reject stage/MUS/finding forgeries."""

        def _prop(args: tuple[str, str]) -> None:
            scenario, forgery = args
            hdr, hsg = make_rated_pair_specs("US", 4, rated_ma=5000)
            if scenario == "MECHANICAL":
                hdr_other, hsg_other = make_rated_pair_specs("OTHER", 4, rated_ma=5000)
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
                stock = make_p2p_harness("H_US", hsg_other.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
                ws = make_ws("snap_us", [host, sub], [hdr, hsg, hdr_other, hsg_other], [stock])
                order = WorkOrderV2("ORD_US", "MAIN", (TargetSpec("SUB", "J1", "B"),), candidate_harnesses=("H_US",), movable_ends=frozenset({"B"}))
            elif scenario == "ELECTRICAL_REDLINE":
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number, pwr_snk_ma=4000)
                stock = make_p2p_harness("H_US", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=500)
                ws = make_ws("snap_us", [host, sub], [hdr, hsg], [stock])
                order = WorkOrderV2("ORD_US", "MAIN", (TargetSpec("SUB", "J1", "B"),), candidate_harnesses=("H_US",), movable_ends=frozenset({"B"}))
            elif scenario == "HARD_PHYSICAL":
                # Only 2 wires for 4 required active signals and allow_add_wire=False
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
                stock = make_p2p_harness("H_US", hsg.part_number, [("1", "1"), ("2", "2")], circuits=4, rated_ma=3000)
                ws = make_ws("snap_us", [host, sub], [hdr, hsg], [stock])
                order = WorkOrderV2("ORD_US", "MAIN", (TargetSpec("SUB", "J1", "B"),), candidate_harnesses=("H_US",), movable_ends=frozenset({"B"}))
            else:  # SOFT_POLICY: pin 3 & 4 swapped, but B:3 physically locked
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 4, 3), hdr_part=hdr.part_number)
                stock = make_p2p_harness("H_US", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
                ws = make_ws("snap_us", [host, sub], [hdr, hsg], [stock])
                order = WorkOrderV2(
                    "ORD_US", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                    candidate_harnesses=("H_US",),
                    movable_ends=frozenset({"B"}),
                    locks=(LockConstraint("physical", end_id="B", cavities=("3",)),),
                )

            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "UNSAT")
            assert res.unsat_certificate is not None
            cert = res.unsat_certificate
            proof = recheck_v2(ws, order, None, res)
            self.assertTrue(proof.passed and proof.infeasibility_verified, proof.detail)

            if forgery == "drop_cert":
                bad = replace(res, unsat_certificate=None)
            elif forgery == "wrong_stage":
                other_stage = "SOFT_POLICY" if cert.stage != "SOFT_POLICY" else "MECHANICAL"
                bad = replace(res, unsat_certificate=replace(cert, stage=other_stage))
            elif forgery == "clear_payload":
                if cert.stage == "MECHANICAL":
                    bad = replace(res, unsat_certificate=replace(cert, findings=()))
                elif cert.stage == "SOFT_POLICY":
                    bad = replace(res, unsat_certificate=replace(cert, minimal_unsat_constraints=()))
                elif cert.stage == "ELECTRICAL_REDLINE":
                    bad_f = CompatibilityFinding("S0", "REVERSE_POLARITY", "forged")
                    bad = replace(res, unsat_certificate=replace(cert, findings=(bad_f,)))
                else:
                    bad = replace(res, unsat_certificate=replace(cert, minimal_conflict_boards=("GHOST_BOARD",)))
            else:  # forged_unsat_on_compatible_stock
                ws_ok, order_ok, res_ok = _solve_repin_case((1, 2, 3, 4))
                self.assertEqual(res_ok.verdict, "PASS")
                forged = replace(
                    res_ok,
                    verdict="UNSAT",
                    solutions=(),
                    unsat_certificate=UnsatCertificate("SOFT_POLICY", "forged", minimal_unsat_constraints=("FIXED_END:A",), diagnosed_harness_id="H_RC"),
                )
                with self.assertRaises(RecheckErrorV2):
                    recheck_v2(ws_ok, order_ok, None, forged)
                return

            with self.assertRaises(RecheckErrorV2, msg=f"scenario={scenario} forgery={forgery} bypassed recheck!"):
                recheck_v2(ws, order, None, bad)

        strat = tuples(
            sampled_from(("MECHANICAL", "ELECTRICAL_REDLINE", "HARD_PHYSICAL", "SOFT_POLICY")),
            sampled_from(("drop_cert", "wrong_stage", "clear_payload", "forged_unsat_on_compatible_stock")),
        )
        check_property(_prop, strat, name="unsat_stage_substantiation_and_forgery_blocked", examples=24)

    def test_prop_l3_false_optimality_refuted_by_recheck(self) -> None:
        """[e6ef987, 3defc76] Recheck refutes a suboptimal L3 solution that falsely asserts optimality_proven=True."""

        def _prop(args: tuple[tuple[int, ...], bool]) -> None:
            sub_perm, claim_optimal = args
            # Construct a 4-pin + 2-spare-NC case (6 cavities) where optimal uses 0 or 2 moves,
            # while a deliberately suboptimal solution ALSO gratuitously swaps the 2 NC pins (+2 moves).
            assume(sub_perm in ((1, 2, 4, 3), (2, 1, 3, 4), (2, 1, 4, 3)))
            hdr, hsg = make_rated_pair_specs("L3R", 6, rated_ma=5000)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), sub_perm, hdr_part=hdr.part_number)
            host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins),
                ("5", "NC5", attr_nc()), ("6", "NC6", attr_nc()),
            ])])
            sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins),
                ("5", "NC5", attr_nc()), ("6", "NC6", attr_nc()),
            ])])
            # Mixed AWG forces L3_BNB
            stock = make_p2p_harness(
                "H_L3R", hsg.part_number,
                [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5"), ("6", "6")],
                circuits=6, awgs=[18, 28, 24, 24, 24, 24], rated_mas=[3000, 1000, 1000, 1000, 1000, 1000],
            )
            ws = make_ws("snap_l3r", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_L3R", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_L3R",),
                movable_ends=frozenset({"A", "B"}),
                allow_fix_miswired_protected=True,
            )
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "REPIN")
            assert res.primary_solution is not None
            sol = res.primary_solution
            # Force extra unnecessary swap of NC wires W5(5->6), W6(6->5) on end B -> strictly worse cost/moves!
            conds = list(sol.candidate.topology.conductors)
            new_conds = []
            for c in conds:
                if c.conductor_id == "W5":
                    new_conds.append(replace(c, terminals=tuple(replace(t, cavity_id="6") if t.end_id == "B" else t for t in c.terminals)))
                elif c.conductor_id == "W6":
                    new_conds.append(replace(c, terminals=tuple(replace(t, cavity_id="5") if t.end_id == "B" else t for t in c.terminals)))
                else:
                    new_conds.append(c)
            subopt_topo = replace(sol.candidate.topology, conductors=tuple(new_conds))
            base_n = len(sol.moves)
            extra_moves = (
                MoveOperation("W5", "B", "move", "5", "6", 100, step_order=base_n + 1),
                MoveOperation("W6", "B", "move", "6", "5", 100, step_order=base_n + 2),
            )
            all_moves = sol.moves + extra_moves
            subopt_cand = replace(sol.candidate, topology=subopt_topo, moves=all_moves)
            subopt_sol = replace(
                sol,
                moved_terminals=sol.moved_terminals + 2,
                total_cost=sol.total_cost + 200,
                cycle_complexity=sol.cycle_complexity + 1,
                moves=all_moves,
                candidate=subopt_cand,
                dual_certificate=None,
            )
            subopt_matrix = tuple(
                replace(c, moved_terminals=subopt_sol.moved_terminals, total_cost=subopt_sol.total_cost)
                for c in res.matrix
            )
            subopt_res = replace(
                res,
                solver_level="L3",
                solutions=(subopt_sol,),
                matrix=subopt_matrix,
                optimality_proven=claim_optimal,
                budget_exhausted=not claim_optimal,
            )
            if claim_optimal:
                with self.assertRaises(RecheckErrorV2):
                    recheck_v2(ws, order, subopt_cand, subopt_res)
            else:
                proof = recheck_v2(ws, order, subopt_cand, subopt_res)
                self.assertTrue(proof.passed, proof.detail)
                self.assertFalse(proof.optimality_verified)

        check_property(_prop, tuples(perm4_strategy(), booleans()), name="l3_false_optimality_refuted", examples=12)

    def test_prop_native_boolean_permissions_and_unassigned_end_bounds(self) -> None:
        """[3defc76] Non-boolean permission flags always raise; unassigned-end mechanical/nonexistent cavity always blocked."""

        bad_vals = ("true", "false", "1", "0", 1, 0, None, [])
        flags = ("allow_add_wire", "allow_park_wire", "allow_fix_miswired_protected", "allow_rehouse", "allow_adapter")

        def _prop(args: tuple[str, object, bool]) -> None:
            flag, bad_val, use_saved_decoder = args
            if use_saved_decoder:
                raw = {
                    "order_id": "O1", "host_board_id": "MAIN",
                    "targets": [{"board_id": "SUB", "connector_ref": "J1", "end_id": "B"}],
                    flag: bad_val,
                }
                with self.assertRaises((ValueError, ConfirmationRequiredV2)):
                    decode_saved_order(raw)
            else:
                with self.assertRaises(ValueError):
                    WorkOrderV2("O1", "MAIN", (TargetSpec("SUB", "J1", "B"),), **{flag: bad_val})  # type: ignore[arg-type]

        check_property(
            _prop,
            tuples(sampled_from(flags), sampled_from(bad_vals), booleans()),
            name="native_boolean_permissions_strict",
            examples=40,
        )

        # Unassigned-end mechanical/nonexistent cavity check
        def _prop_unassigned(args: tuple[str, bool]) -> None:
            bad_cav, is_mech = args
            hdr, hsg = make_rated_pair_specs("UEND", 4, mech_pads=("M1",) if is_mech else ())
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
            # 3-end harness with unassigned end C
            stock = HarnessTopologyV2(
                "H_UEND",
                (HarnessEndV2("A", hsg.part_number, circuits=4), HarnessEndV2("B", hsg.part_number, circuits=4), HarnessEndV2("C", hsg.part_number, circuits=4)),
                tuple(ConductorV2(f"W{i}", (TerminalRef("A", str(i)), TerminalRef("B", str(i))), rated_current_ma=3000) for i in range(1, 5)),
            )
            ws = make_ws("snap_ue", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_UE", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_UEND",),
                movable_ends=frozenset({"B", "C"}),
                allow_add_wire=True,
            )
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "PASS")
            assert res.primary_solution is not None
            # Forge an added terminal into a nonexistent or mechanical cavity on unassigned end C
            bad_cond = ConductorV2("W_FORGE", (TerminalRef("C", bad_cav),), rated_current_ma=3000)
            bad_topo = replace(stock, conductors=(*stock.conductors, bad_cond))
            bad_cand = replace(res.primary_solution.candidate, topology=bad_topo)
            with self.assertRaises(RecheckErrorV2):
                recheck_v2(ws, order, bad_cand, res)

        check_property(
            _prop_unassigned,
            tuples(sampled_from(("5", "99", "M1")), booleans()),
            name="unassigned_end_cavity_bounds",
            examples=12,
        )

    def test_prop_continuity_receipt_monotonicity_and_multi_harness_isolation(self) -> None:
        """[3defc76, 57c9845] Continuity receipts never upgrade on faults/qualitative/wrong-digest and isolate per harness."""
        hdr, hsg = make_rated_pair_specs("RCP", 4, rated_ma=5000)
        host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 4, 3), hdr_part=hdr.part_number)
        h1 = make_p2p_harness("H01", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
        h2 = make_p2p_harness("H02", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
        ws = make_ws("snap_rcp", [host, sub], [hdr, hsg], [h1, h2])
        order = WorkOrderV2(
            "ORD_RCP", "MAIN", (TargetSpec("SUB", "J1", "B"),),
            candidate_harnesses=("H01",), movable_ends=frozenset({"B"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        cand = res.primary_solution.candidate
        base_tpl = build_continuity_receipt_template(ws, order, res)

        def _prop(args: tuple[str, int]) -> None:
            mode, resist = args
            doc = dict(base_tpl, operator="OP", instrument="DMM", measured_at="2026-12-14T00:00:00Z", measurement_id="M1", all_passed=True)
            doc["pairs"] = [dict(p, passed=True, resistance_mohm=resist) for p in base_tpl["pairs"]]

            if mode == "full_pass":
                ws2 = import_continuity_receipt(ws, doc, candidate=cand)
                self.assertEqual(ws2.get_harness("H01").continuity_tier, "measured")
                # H02 must stay untouched!
                self.assertEqual(ws2.get_harness("H02").continuity_tier, "unmeasured")
                self.assertEqual(resolve_continuity_status(ws2, "H01", topology=cand.topology), "measured")
                self.assertEqual(resolve_continuity_status(ws2, "H02"), "unmeasured")
            elif mode == "qualitative_none":
                doc["pairs"] = [dict(p, passed=True, resistance_mohm=None) for p in base_tpl["pairs"]]
                ws2 = import_continuity_receipt(ws, doc, candidate=cand)
                self.assertNotEqual(ws2.get_harness("H01").continuity_tier, "measured")
            elif mode == "fault_then_partial_retest":
                doc["pairs"][0] = dict(doc["pairs"][0], passed=False)
                ws_fail = import_continuity_receipt(ws, doc, candidate=cand)
                self.assertEqual(ws_fail.get_harness("H01").continuity_tier, "failed")
                partial_doc = dict(doc, measurement_id="M2", pairs=[dict(p, passed=True, resistance_mohm=resist) for p in base_tpl["pairs"][1:]])
                ws_part = import_continuity_receipt(ws_fail, partial_doc, candidate=cand)
                self.assertEqual(ws_part.get_harness("H01").continuity_tier, "failed")
                self.assertEqual(ws_part.get_harness("H02").continuity_tier, "unmeasured")
            elif mode == "wrong_topology_digest":
                doc["topology_sha256"] = "0" * 64
                ws2 = import_continuity_receipt(ws, doc, candidate=cand)
                self.assertNotEqual(ws2.get_harness("H01").continuity_tier, "measured")
            elif mode == "bad_identity":
                doc["order_id"] = "WRONG_ORDER"
                with self.assertRaises(ConfirmationRequiredV2):
                    import_continuity_receipt(ws, doc, candidate=cand)
            elif mode == "non_bool_parked_candidate":
                cdict = cand.to_dict()
                cdict["topology"]["conductors"][0]["terminals"][0]["parked"] = "false"
                with self.assertRaises(ConfirmationRequiredV2):
                    apply_candidate_to_workspace(ws, cdict)

        check_property(
            _prop,
            tuples(
                sampled_from(("full_pass", "qualitative_none", "fault_then_partial_retest", "wrong_topology_digest", "bad_identity", "non_bool_parked_candidate")),
                integers(10, 500, edge_cases=(10, 100, 500)),
            ),
            name="continuity_receipt_monotonicity_and_isolation",
            examples=24,
        )


if __name__ == "__main__":
    unittest.main()
