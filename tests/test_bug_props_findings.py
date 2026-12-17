"""Property tests isolating 5 REAL LIVE BUGS discovered in 15806bc by generalizing historical bug fixes.

Each test below is marked `@unittest.expectedFailure` ONLY because `harness/` at `15806bc` is
intentionally kept unmodified on this branch. Every test executes a live shrinking property
against `15806bc`: if any bug were absent, `unittest` would fail with `unexpected success`.

See `docs/bug-property-test-map.md` and `tools/repro_proptest_findings.py` for full root-cause
analyses and minimal shrunk counterexamples.
"""

from __future__ import annotations

import tempfile
import unittest
from collections import Counter
from pathlib import Path

from harness.adapters.parsers import is_anonymous_eda_net
from harness.contracts import BoardPinV2, ElectricalAttr, LockConstraint, TargetSpec, WorkOrderV2
from harness.evidence.role_inherit import apply_role_inheritance, roles_csv_text
from harness.recheck import recheck_v2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import solve_v2
from harness.solver.net_eval import evaluate_net_compatibility
from tests._proptest import booleans, check_property, integers, permutations, sampled_from, tuples
from tests._proptest_gen import (
    attr_nc,
    make_board,
    make_board_conn,
    make_p2p_harness,
    make_rated_pair_specs,
    make_standard_4pin_boards,
    make_ws,
)


def _pin(
    bid: str,
    cav: str,
    net: str,
    *,
    proto: str,
    role: str,
    nom: int | None,
    tol: int | None,
    direction: str,
) -> BoardPinV2:
    attr = ElectricalAttr(
        bus_group=f"{proto}0",
        protocol=proto,
        role=role,
        voltage_nom_mv=nom,
        max_tolerant_mv=tol,
        isolation_domain="ISO0",
        signal_name=f"{proto}0_{role.upper()}",
        direction=direction,
    )
    return BoardPinV2(bid, "J1", cav, cav, net, attr)


class LiveBugFindings15806bcTests(unittest.TestCase):
    """5 real residual bugs in 15806bc caught by generalizing historical bug-fix commits."""

    @unittest.expectedFailure
    def test_finding_1a_negative_driver_into_positive_tolerance_rated_safe(self) -> None:
        """LIVE BUG #1a [5dadda2, 3defc76]: Negative driver -> positive max_tolerant_mv (nom=None) passes as SAFE.

        Root cause: `net_eval.py:22-26` (`_ov_exceeds`) and `recheck/rules.py:69-73` (`_rc_ov_exceeds`)
        compute signed `drv_mv > tol_mv` whenever signs differ (`-12000 > 3600` == False), and
        `REVERSE_POLARITY` does not fire when the receiver omits `voltage_nom_mv`.
        """

        def _prop(args: tuple[int, int]) -> None:
            drv_mv, rcv_tol_mv = args
            p_drv = _pin("MAIN", "1", "NEG_OUT", proto="GPIO", role="out", nom=drv_mv, tol=drv_mv - 1000, direction="out")
            p_rcv = _pin("SUB", "1", "POS_IN", proto="GPIO", role="in", nom=None, tol=rcv_tol_mv, direction="in")
            s_fds = evaluate_net_compatibility((p_drv, p_rcv), board_id="SUB")
            r_fds = _rc_audit_merged_net((p_drv, p_rcv), (), board_id="SUB")
            self.assertTrue(
                any(f.severity == "S0" for f in s_fds) and any(f.severity == "S0" for f in r_fds),
                f"Negative driver {drv_mv}mV into +{rcv_tol_mv}mV pin rated SAFE: solver={s_fds}, recheck={r_fds}",
            )

        check_property(
            _prop,
            tuples(
                integers(-24000, -1000, edge_cases=(-12000, -5000, -1000)),
                integers(1000, 5500, edge_cases=(1800, 3300, 3600)),
            ),
            name="finding_1a_neg_driver_pos_tol_safe",
            examples=30,
        )

    @unittest.expectedFailure
    def test_finding_1b_mixed_sign_drivers_violate_pin_permutation_invariance(self) -> None:
        """LIVE BUG #1b [5dadda2, 3defc76]: `max(driver_maxes, key=abs)` makes OVERVOLTAGE_INJECTION pin-order dependent.

        Root cause: `net_eval.py:170` and `recheck/rules.py:127` pick a single driver with `max(..., key=abs)`.
        On ±V ties, input order decides whether `+V` or `-V` wins; `-V` fails `_ov_exceeds(-V, +tol)` and
        masks overvoltage against positive-tolerance pins.
        """

        def _prop(args: tuple[int, int, tuple[int, ...]]) -> None:
            rail_mag, rcv_tol, perm = args
            p_pos = _pin("B0", "1", "POS_DRV", proto="I2C", role="sda", nom=rail_mag, tol=rail_mag, direction="bidir")
            p_neg = _pin("B1", "2", "NEG_DRV", proto="GPIO", role="out", nom=-rail_mag, tol=-rail_mag, direction="out")
            p_rcv = _pin("B2", "3", "RCV", proto="I2C", role="sda", nom=rcv_tol, tol=rcv_tol, direction="bidir")
            pins = [p_pos, p_rcv, p_neg]
            reordered = [pins[i] for i in perm]
            c1 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(pins, board_id="SUB"))
            c2 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(reordered, board_id="SUB"))
            self.assertEqual(c1, c2, f"Pin-order dependent net_eval: {c1} vs {c2}")

        check_property(
            _prop,
            tuples(
                sampled_from((5000, 12000, 24000)),
                sampled_from((1800, 2300, 3300)),
                permutations((0, 1, 2)),
            ),
            name="finding_1b_mixed_sign_perm_invariance",
            examples=20,
        )

    @unittest.expectedFailure
    def test_finding_2_negative_rail_logic_under_voltage_sign_inversion(self) -> None:
        """LIVE BUG #2 [5dadda2, ed0ed7c]: Signed `<` inferences invert logic under-voltage on negative rails.

        Root cause: `net_eval.py:283` and `recheck/rules.py:172` evaluate `min(drv_noms) < max(rcv_noms)`.
        For negative logic rails (`-3300 mV` driving `-5000 mV`), `-3300 < -5000` is False (misses
        under-voltage!), while `-5000 mV` driving `-3300 mV` (tol `-6000 mV`) falsely flags S1 mismatch.
        """

        def _prop(args: tuple[int, int]) -> None:
            weak_mag, strong_mag = args
            if weak_mag >= strong_mag:
                weak_mag, strong_mag = strong_mag, weak_mag + 500
            # Under-voltage negative driver (-weak_mag) driving higher-magnitude negative receiver (-strong_mag)
            p_drv = _pin("MAIN", "1", "TX", proto="UART", role="tx", nom=-weak_mag, tol=-(strong_mag + 1000), direction="out")
            p_rcv = _pin("SUB", "1", "RX", proto="UART", role="rx", nom=-strong_mag, tol=-(strong_mag + 1000), direction="in")
            s_codes = {f.code for f in evaluate_net_compatibility((p_drv, p_rcv), board_id="SUB")}
            r_codes = {f.code for f in _rc_audit_merged_net((p_drv, p_rcv), (), board_id="SUB")}
            self.assertIn("LOGIC_LEVEL_MISMATCH", s_codes, f"-{weak_mag}mV -> -{strong_mag}mV missed in solver")
            self.assertIn("LOGIC_LEVEL_MISMATCH", r_codes, f"-{weak_mag}mV -> -{strong_mag}mV missed in recheck")

        check_property(
            _prop,
            tuples(sampled_from((1800, 3300)), sampled_from((5000, 12000))),
            name="finding_2_negative_rail_logic_under_voltage",
            examples=12,
        )

    @unittest.expectedFailure
    def test_finding_3_recheck_mus_verifier_falsely_rejects_host_empty_lock_unsat(self) -> None:
        """LIVE BUG #3 [5dadda2, e6ef987]: `_rc_verify_mus_infeasible` omits host empty-lock check on Kuhn match.

        Root cause: `recheck/unsat_stage.py:306-312` runs `_rc_kuhn_match_end(..., target_end, ...)`
        leaving host terminals untouched, then checks electrical `compatible_fn` without checking
        `mus_order.empty_locks_for_end(host_end)`, falsely rejecting valid `LOCK_EMPTY:A:*` UNSAT!
        """

        def _prop(args: tuple[int, bool, bool]) -> None:
            cav_num, both_movable, allow_park = args
            hdr, hsg = make_rated_pair_specs("FB3", 5, rated_ma=5000)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
            host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins), ("5", "NC5", attr_nc()),
            ])])
            sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins), ("5", "NC5", attr_nc()),
            ])])
            stock = make_p2p_harness("H_FB3", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")], circuits=5, rated_ma=3000)
            ws = make_ws("snap_fb3", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_FB3", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_FB3",),
                movable_ends=frozenset({"A", "B"}) if both_movable else frozenset({"A"}),
                locks=(LockConstraint("empty", end_id="A", cavities=(str(cav_num),)),),
                allow_park_wire=allow_park,
                allow_fix_miswired_protected=True,
            )
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "UNSAT")
            proof = recheck_v2(ws, order, None, res)
            self.assertTrue(proof.passed, proof.detail)

        check_property(
            _prop,
            tuples(integers(1, 4), booleans(), booleans()),
            name="finding_3_recheck_mus_host_empty_lock",
            examples=16,
        )

    @unittest.expectedFailure
    def test_finding_4_dual_end_l3_omits_host_park_violating_movable_monotonicity(self) -> None:
        """LIVE BUG #4 [13918c8, 74e3ba0]: Widening `movable_ends` from {A} to {A, B} turns REPIN into false UNSAT.

        Root cause: `solver/l3_bnb.py:237` gates host-terminal parking `(None, b, ...)` on
        `(not move_b or b0 is None)`. When BOTH A and B are movable and `A:5` is empty-locked with
        `allow_park_wire=True`, L3 omits `(None, "5")` and emits false UNSAT (caught by `recheck_v2`).
        """

        def _prop(extra_cav: int) -> None:
            hdr, hsg = make_rated_pair_specs("FB4", 5, rated_ma=5000)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
            host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins), ("5", "NC5", attr_nc()),
            ])])
            sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, [
                *((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins), ("5", "NC5", attr_nc()),
            ])])
            stock = make_p2p_harness("H_FB4", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")], circuits=5, rated_ma=3000)
            ws = make_ws("snap_fb4", [host, sub], [hdr, hsg], [stock])
            order_a = WorkOrderV2(
                "ORD_FB4_A", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_FB4",),
                movable_ends=frozenset({"A"}),
                locks=(LockConstraint("empty", end_id="A", cavities=(str(extra_cav),)),),
                allow_park_wire=True,
                allow_fix_miswired_protected=True,
            )
            order_ab = WorkOrderV2(
                "ORD_FB4_AB", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_FB4",),
                movable_ends=frozenset({"A", "B"}),
                locks=(LockConstraint("empty", end_id="A", cavities=(str(extra_cav),)),),
                allow_park_wire=True,
                allow_fix_miswired_protected=True,
            )
            res_a = solve_v2(ws, order_a)
            self.assertEqual(res_a.verdict, "REPIN")
            res_ab = solve_v2(ws, order_ab)
            # Movable-end monotonicity: {A, B} >= {A} MUST stay REPIN and pass recheck!
            self.assertEqual(res_ab.verdict, "REPIN", f"Widening movable_ends to {{A,B}} caused false {res_ab.verdict}")
            assert res_ab.primary_solution is not None
            proof = recheck_v2(ws, order_ab, res_ab.primary_solution.candidate, res_ab)
            self.assertTrue(proof.passed, proof.detail)

        check_property(_prop, sampled_from((5,)), name="finding_4_dual_end_host_park_monotonicity", examples=10)

    @unittest.expectedFailure
    def test_finding_5_kicad_anonymous_nets_bypass_role_inheritance_guard(self) -> None:
        """LIVE BUG #5 [c84e232, eb16c1c, 74e3ba0]: KiCad unnamed nets (`Net-(...)`) bypass `is_anonymous_eda_net`.

        Root cause: `adapters/parsers.py:28` `_ANON_NET_RE` only matches JLCEDA unnamed nets (`$4N68`,
        `NETU1_1`), not KiCad auto-generated `Net-(J1-Pad1)` / `unconnected-(J1-Pad1)`, allowing
        `apply_role_inheritance` to silently auto-confirm unnamed KiCad nets across board revisions.
        """

        def _prop(args: tuple[str, int]) -> None:
            ref, pad = args
            anon_kicad_net = f"Net-({ref}-Pad{pad})"
            self.assertTrue(
                is_anonymous_eda_net(anon_kicad_net),
                f"KiCad anonymous net {anon_kicad_net!r} misclassified as named net",
            )
            prev_row = {
                "connector_ref": "J1", "cavity": str(pad), "net_name": anon_kicad_net,
                "device_pins": "U1.5", "series_components": "",
                "protocol": "UART", "role": "tx", "voltage_nom_mv": "3300",
                "max_tolerant_mv": "3600", "current_ma": "", "signal": "TX",
                "notes": "", "confirm_status": "CONFIRMED",
            }
            new_row = {
                "connector_ref": "J1", "cavity": str(pad), "net_name": anon_kicad_net,
                "device_pins": "U1.5", "series_components": "",
                "protocol": "TODO", "role": "TODO", "voltage_nom_mv": "TODO",
                "max_tolerant_mv": "TODO", "current_ma": "TODO", "signal": "",
                "notes": "", "confirm_status": "TODO",
            }
            with tempfile.TemporaryDirectory() as tmp:
                prev_csv = Path(tmp) / "prev.csv"
                prev_csv.write_text(roles_csv_text([prev_row]), encoding="utf-8")
                res = apply_role_inheritance([new_row], prev_roles_csv=prev_csv)
                self.assertEqual(res.inherited_count, 0, f"Silently auto-confirmed anonymous KiCad net {anon_kicad_net!r}")

        check_property(
            _prop,
            tuples(sampled_from(("J1", "J2", "R1", "U1")), integers(1, 8)),
            name="finding_5_kicad_anonymous_net_inheritance",
            examples=16,
        )


if __name__ == "__main__":
    unittest.main()
