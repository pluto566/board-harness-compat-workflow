"""Property-based tests for historical electrical, voltage, protocol, and net-merge bugs.

Covers commits:
- 1156d2f: board-internal same-net & parallel power current parity
- 6efff7d: dual-end board-internal same-net multi-pin signal
- ed0ed7c (B1/B6): bidirectional/fan-out logic level & negative rails
- 5dadda2: negative-rail magnitude overvoltage tolerance
- fbff319: duplicate LOGIC_LEVEL_MISMATCH deduplication
- 4112fb5: pure power harness MISSING_COMMON_GROUND parity
- 3defc76: negative power window, unknown logic tolerance, GND capacity, disjoint equal-voltage rails
"""

from __future__ import annotations

import unittest
from collections import Counter

from harness.contracts import BoardPinV2, ConductorV2, ElectricalAttr, HarnessEndV2, HarnessTopologyV2, TargetSpec, TerminalRef, WorkOrderV2
from harness.recheck import recheck_v2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import solve_v2
from harness.solver.net_eval import evaluate_net_compatibility
from tests._proptest import (
    Strategy,
    assume,
    booleans,
    builds,
    check_property,
    integers,
    lists,
    none_or,
    permutations,
    sampled_from,
    tuples,
)
from tests._proptest_gen import (
    attr_gnd,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_p2p_harness,
    make_rated_pair_specs,
    make_ws,
)


def _pin_strategy() -> Strategy[BoardPinV2]:
    protos = sampled_from(("PWR", "GND", "SHIELD", "UART", "I2C", "SPI", "CAN", "GPIO", "NC"))
    roles_by_proto = {
        "PWR": ("source", "sink", "bidir_pwr"),
        "GND": ("gnd",),
        "SHIELD": ("shield",),
        "UART": ("tx", "rx"),
        "I2C": ("sda", "scl"),
        "SPI": ("mosi_out", "mosi_in", "sclk_out", "sclk_in"),
        "CAN": ("can_h", "can_l"),
        "GPIO": ("out", "in", "bidir_od"),
        "NC": ("nc",),
    }

    def _mk(
        idx: int,
        proto: str,
        role_idx: int,
        nom: int | None,
        tol_off: int | None,
        iso: str,
        bus_idx: int,
        active_low: bool | None,
    ) -> BoardPinV2:
        roles = roles_by_proto[proto]
        role = roles[role_idx % len(roles)]
        direction = "out" if role in ("tx", "out", "mosi_out", "sclk_out", "source") else (
            "bidir" if proto in ("I2C", "CAN") or role in ("bidir_od", "bidir_pwr") else "in"
        )
        pull = "open_drain" if (proto == "I2C" or role == "bidir_od") else (
            "push_pull" if direction == "out" and proto not in ("PWR", "GND", "SHIELD", "NC") else None
        )
        v_nom = 0 if proto == "GND" else (None if proto in ("NC", "SHIELD") else nom)
        if v_nom is not None and tol_off is not None and proto not in ("GND", "NC", "SHIELD"):
            v_tol = (v_nom + tol_off) if v_nom >= 0 else (v_nom - tol_off)
        else:
            v_tol = 0 if proto == "GND" else None
        bus = f"{proto}{bus_idx}"
        attr = ElectricalAttr(
            bus_group=bus,
            protocol=proto,
            role=role,
            voltage_nom_mv=v_nom,
            voltage_min_mv=(v_nom - 200) if (proto == "PWR" and v_nom is not None) else None,
            voltage_max_mv=(v_nom + 200) if (proto == "PWR" and v_nom is not None) else None,
            max_tolerant_mv=v_tol,
            current_ma=500 if proto == "PWR" else None,
            isolation_domain=iso,
            pull_type=pull,
            active_low=active_low if proto == "GPIO" else None,
            signal_name=f"{bus}_{role.upper()}",
            direction=direction,
        )
        return BoardPinV2(f"B{idx}", "J1", str(idx + 1), str(idx + 1), f"N{idx}_{proto}_{role}", attr)

    return builds(
        _mk,
        integers(0, 5),
        protos,
        integers(0, 5),
        sampled_from((None, -12000, -5000, 1800, 3300, 5000, 12000)),
        sampled_from((None, -1000, 0, 300, 2000)),
        sampled_from(("ISO0", "ISO1")),
        integers(0, 1),
        none_or(booleans(), p_none=0.5),
    )


class ElectricalBugPropertyTests(unittest.TestCase):
    """Generalized property tests for historical net-level and assembly-level electrical bugs."""

    def test_prop_solver_recheck_net_eval_parity(self) -> None:
        """[ed0ed7c, 5dadda2, fbff319, 3defc76] Solver and recheck agree on (severity, code) on random nets."""

        def _prop(pins: list[BoardPinV2]) -> None:
            s_fds = evaluate_net_compatibility(pins, board_id="SUB")
            r_fds = _rc_audit_merged_net(pins, (), board_id="SUB")
            s_pairs = Counter((f.severity, f.code) for f in s_fds)
            r_pairs = Counter((f.severity, f.code) for f in r_fds)
            self.assertEqual(s_pairs, r_pairs, f"solver={s_pairs} != recheck={r_pairs}")

        check_property(
            _prop,
            lists(_pin_strategy(), min_size=2, max_size=4),
            name="solver_recheck_net_eval_parity",
            examples=80,
        )

    def test_prop_negative_rail_magnitude_overvoltage_and_power_window(self) -> None:
        """[5dadda2, ed0ed7c, 3defc76] Negative/positive PWR pairs obey exact magnitude overvoltage & window inclusion."""

        def _prop(args: tuple[int, int, int, int, int, bool]) -> None:
            sign_idx, src_mag, src_half, snk_mag, snk_half, tol_delta = args
            sign = -1 if sign_idx == 0 else 1
            s_nom = sign * src_mag
            k_nom = sign * snk_mag
            s_lo, s_hi = s_nom - src_half, s_nom + src_half
            k_lo, k_hi = k_nom - snk_half, k_nom + snk_half
            # Tolerance with same sign as rail; magnitude = max(abs(k_lo), abs(k_hi)) + (500 if tol_delta else -500)
            base_tol_mag = max(abs(k_lo), abs(k_hi))
            k_tol_mag = max(100, base_tol_mag + (1000 if tol_delta else -1000))
            k_tol = sign * k_tol_mag
            src = BoardPinV2(
                "MAIN", "J1", "1", "1", "VSRC",
                ElectricalAttr("P0", "PWR", "source", s_nom, s_lo, s_hi, sign * (max(abs(s_lo), abs(s_hi)) + 2000), 1000, "ISO0", signal_name="PWR"),
            )
            snk = BoardPinV2(
                "SUB", "J1", "1", "1", "VSNK",
                ElectricalAttr("P0", "PWR", "sink", k_nom, k_lo, k_hi, k_tol, 500, "ISO0", signal_name="PWR"),
            )
            s_codes = {f.code for f in evaluate_net_compatibility((src, snk), board_id="SUB")}
            r_codes = {f.code for f in _rc_audit_merged_net((src, snk), (), board_id="SUB")}
            self.assertEqual(s_codes, r_codes)

            drv_worst_mag = max(abs(s_lo), abs(s_hi), abs(s_nom))
            expect_ov = drv_worst_mag > abs(k_tol)
            self.assertEqual("OVERVOLTAGE_INJECTION" in s_codes, expect_ov)
            expect_window_bad = (s_lo < k_lo) or (s_hi > k_hi)
            self.assertEqual("VOLTAGE_DOMAIN_MISMATCH" in s_codes, expect_window_bad)

        strat = tuples(
            integers(0, 1),
            integers(3000, 24000, edge_cases=(3300, 5000, 12000)),
            integers(0, 1000, edge_cases=(0, 200, 500)),
            integers(3000, 24000, edge_cases=(3300, 5000, 12000)),
            integers(0, 1500, edge_cases=(0, 300, 600)),
            booleans(),
        )
        check_property(_prop, strat, name="negative_rail_overvoltage_and_power_window", examples=60)

    def test_prop_logic_level_mismatch_dedup_and_unknown_tolerance(self) -> None:
        """[ed0ed7c, fbff319, 3defc76] Logic nets never duplicate LOGIC_LEVEL_MISMATCH and distinguish unknown tol."""

        def _prop(args: tuple[str, list[int], list[int | None]]) -> None:
            proto, noms, tols = args
            pins: list[BoardPinV2] = []
            for i, (nom, tol) in enumerate(zip(noms, tols)):
                if proto == "I2C":
                    role, direction, pull = "sda", "bidir", "open_drain"
                else:
                    role = "tx" if i == 0 else "rx"
                    direction = "out" if i == 0 else "in"
                    pull = "push_pull" if i == 0 else None
                pins.append(
                    BoardPinV2(
                        f"B{i}", "J1", "1", "1", f"SIG_{i}",
                        ElectricalAttr(
                            "BUS0", proto, role, nom, None, None, tol, None, "ISO0",
                            pull_type=pull, signal_name=f"BUS0_{role.upper()}", direction=direction,
                        ),
                    )
                )
            s_fds = evaluate_net_compatibility(pins, board_id="SUB")
            r_fds = _rc_audit_merged_net(pins, (), board_id="SUB")
            s_codes = [f.code for f in s_fds]
            r_codes = [f.code for f in r_fds]
            self.assertEqual(Counter(s_codes), Counter(r_codes))
            self.assertLessEqual(s_codes.count("LOGIC_LEVEL_MISMATCH"), 1)
            if proto == "UART":
                drv_nom = noms[0]
                expect_unknown = any(t is None and drv_nom > rn for rn, t in zip(noms[1:], tols[1:]))
                self.assertEqual("LOGIC_TOLERANCE_UNKNOWN" in s_codes, expect_unknown)
                if "OVERVOLTAGE_INJECTION" in s_codes and not any(drv_nom < rn for rn in noms[1:]):
                    self.assertNotIn("LOGIC_LEVEL_MISMATCH", s_codes)

        strat = tuples(
            sampled_from(("UART", "I2C")),
            lists(sampled_from((1800, 3300, 5000)), min_size=2, max_size=4),
            lists(sampled_from((None, 2000, 3600, 5500)), min_size=4, max_size=4),
        )
        check_property(_prop, strat, name="logic_level_mismatch_dedup_and_unknown_tolerance", examples=60)

    def test_prop_pure_power_requires_common_ground_and_add_wire_fixes(self) -> None:
        """[4112fb5, 3defc76] Power-only wire without GND always flags MISSING_COMMON_GROUND; allow_add_wire resolves it."""

        def _prop(args: tuple[int, int, int, bool]) -> None:
            pwr_mv, load_ma, cav_pwr, allow_add = args
            cav_gnd = (cav_pwr % 2) + 1
            hdr, hsg = make_rated_pair_specs("PG", 2, rated_ma=5000)
            host = make_board(
                "MAIN", "host",
                [make_board_conn("MAIN", "J1", hdr.part_number, [
                    (str(cav_pwr), "V_BUS", attr_pwr("source", pwr_mv, load_ma + 500)),
                    (str(cav_gnd), "GND", attr_gnd()),
                ])],
            )
            sub = make_board(
                "SUB", "target",
                [make_board_conn("SUB", "J1", hdr.part_number, [
                    (str(cav_pwr), "V_BUS", attr_pwr("sink", pwr_mv, load_ma)),
                    (str(cav_gnd), "GND", attr_gnd()),
                ])],
            )
            stock = make_p2p_harness("H_PWR_ONLY", hsg.part_number, [(str(cav_pwr), str(cav_pwr))], circuits=2, rated_ma=3000)
            ws = make_ws("snap_pg", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_PG", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_PWR_ONLY",),
                movable_ends=frozenset({"B"}),
                allow_add_wire=allow_add,
                allow_fix_miswired_protected=True,
            )
            res = solve_v2(ws, order)
            before_codes = {f.code for h in res.before_hazards for f in h.findings}
            self.assertIn("MISSING_COMMON_GROUND", before_codes)
            if allow_add:
                self.assertEqual(res.verdict, "REPIN")
                assert res.primary_solution is not None
                proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
                self.assertTrue(proof.passed, proof.detail)
            else:
                self.assertEqual(res.verdict, "UNSAT")
                proof = recheck_v2(ws, order, None, res)
                self.assertTrue(proof.passed, proof.detail)

        strat = tuples(
            sampled_from((3300, 5000, 12000, 24000)),
            integers(100, 2000, edge_cases=(100, 500, 1500)),
            integers(1, 2),
            booleans(),
        )
        check_property(_prop, strat, name="pure_power_requires_common_ground", examples=24)

    def test_prop_board_internal_same_net_and_parallel_current_parity(self) -> None:
        """[1156d2f, 6efff7d, 3defc76] Same-net multi-pin signals & parallel PWR/GND wires match between solver & recheck."""

        def _prop(args: tuple[int, int, bool]) -> None:
            wire_ma, load_ma, include_second_gnd = args
            hdr, hsg = make_rated_pair_specs("PAR", 5, rated_ma=4000)
            host = make_board(
                "MAIN", "host",
                [make_board_conn("MAIN", "J1", hdr.part_number, [
                    ("1", "V5", attr_pwr("source", 5000, 4000)),
                    ("2", "V5", attr_pwr("source", 5000, 4000)),
                    ("3", "GND", attr_gnd()),
                    ("4", "GND", attr_gnd()),
                    ("5", "UART_TX", attr_uart("tx", "U0")),
                ])],
            )
            sub = make_board(
                "SUB", "target",
                [make_board_conn("SUB", "J1", hdr.part_number, [
                    ("1", "V5", attr_pwr("sink", 5000, load_ma)),
                    ("2", "V5", attr_pwr("sink", 5000, load_ma)),
                    ("3", "GND", attr_gnd()),
                    ("4", "GND", attr_gnd()),
                    ("5", "UART_RX", attr_uart("rx", "U0")),
                ])],
            )
            pairs = [("1", "1"), ("2", "2"), ("3", "3"), ("5", "5")]
            if include_second_gnd:
                pairs.append(("4", "4"))
            stock = make_p2p_harness("H_PAR", hsg.part_number, pairs, circuits=5, rated_ma=wire_ma)
            ws = make_ws("snap_par", [host, sub], [hdr, hsg], [stock])
            order = WorkOrderV2(
                "ORD_PAR", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H_PAR",), movable_ends=frozenset(),
            )
            res = solve_v2(ws, order)
            # Each sink pin's current_ma contributes to rail demand (2 sink pins -> 2 * load_ma)
            # across 2 PWR wires and (1 or 2) GND return wires.
            cand = res.primary_solution.candidate if res.primary_solution else None
            proof = recheck_v2(ws, order, cand, res)
            self.assertTrue(proof.passed, f"solver/recheck mismatch: verdict={res.verdict}, detail={proof.detail}")
            total_demand = load_ma * 2
            gnd_cap = wire_ma * (2 if include_second_gnd else 1)
            pwr_cap = wire_ma * 2
            if total_demand <= min(pwr_cap, gnd_cap):
                self.assertEqual(res.verdict, "PASS")
            else:
                self.assertEqual(res.verdict, "UNSAT")
                codes = {f.code for h in res.before_hazards for f in h.findings}
                if total_demand > pwr_cap:
                    self.assertIn("CURRENT_CAPACITY_EXCEEDED", codes)
                if total_demand > gnd_cap:
                    self.assertIn("RETURN_CAPACITY_EXCEEDED", codes)

        strat = tuples(
            sampled_from((500, 1000, 1500, 2000)),
            sampled_from((400, 800, 1200, 1800, 2500, 3500)),
            booleans(),
        )
        check_property(_prop, strat, name="board_internal_same_net_and_parallel_current_parity", examples=30)

    def test_prop_pin_order_permutation_invariance_same_sign_nets(self) -> None:
        """[ed0ed7c, 5dadda2, fbff319] Net evaluation findings are invariant to pin permutation on same-sign nets."""

        def _prop(args: tuple[list[BoardPinV2], tuple[int, ...]]) -> None:
            pins, perm = args
            reordered = [pins[i] for i in perm]
            c1 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(pins, board_id="SUB"))
            c2 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(reordered, board_id="SUB"))
            r1 = Counter((f.severity, f.code) for f in _rc_audit_merged_net(pins, (), board_id="SUB"))
            r2 = Counter((f.severity, f.code) for f in _rc_audit_merged_net(reordered, (), board_id="SUB"))
            self.assertEqual(c1, c2, f"solver order-dependent: {c1} vs {c2}")
            self.assertEqual(r1, r2, f"recheck order-dependent: {r1} vs {r2}")
            self.assertEqual(c1, r1)

        # Restrict to non-negative voltages here; opposite-sign driver tie bug is tracked separately if present
        nonneg_pin = _pin_strategy().filter(
            lambda p: p.electrical.voltage_nom_mv is None or p.electrical.voltage_nom_mv >= 0
        )
        strat = tuples(lists(nonneg_pin, min_size=3, max_size=3), permutations((0, 1, 2)))
        check_property(_prop, strat, name="pin_order_permutation_invariance_same_sign", examples=50)


if __name__ == "__main__":
    unittest.main()
