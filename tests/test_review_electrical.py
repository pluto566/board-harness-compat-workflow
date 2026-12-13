"""Adversarial checks for the two independent circuit evaluators and Y search."""

import unittest
from dataclasses import replace

from cases.benchmarks.verified_eda import load_eda_case
from cases.benchmarks.y_branch_dual import y_branch_dual_daughter
from harness.contracts import ConductorV2, LockConstraint, TerminalRef
from harness.recheck import recheck_v2
from harness.recheck.circuit import _rc_simulate_assembly
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import evaluate_board_pair_hazard, evaluate_net_compatibility, solve_v2
from tests.test_cross_batch_p0 import _pwr_pin
from tests.test_solver_recheck_consistency import _bc, _board, _gnd, _h2, _pwr, _spec, _ws


def _pair_codes(ws, order, stock):
    t = order.targets[0]
    conn = ws.get_board(t.board_id).get_connector(t.connector_ref)
    first = evaluate_board_pair_hazard(ws, order.host_board_id, t.board_id, stock)
    _, second = _rc_simulate_assembly(ws, order.host_board_id, "J1", "A", {"B": conn}, stock)
    return [{f.code for f in items} for items in (first.findings, second)]


class AssemblyReviewTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case01_reuse.json")
        self.stock = self.ws.inventory[0]

    def test_same_end_short_and_single_spare(self):
        host = self.ws.get_board("mainA")
        conn = host.get_connector("J1")
        extra = tuple(replace(p, net_name="ISO" + p.net_name, cavity_id=str(i), pad_id=str(i),
                              electrical=replace(p.electrical, isolation_domain="ISO1"))
                      for i, p in enumerate((conn.pins[0], conn.pins[-1]), 5))
        board = replace(host, connectors=(replace(conn, pins=conn.pins + extra, part_number="TEST-6"),))
        parts = (_spec("TEST-6", "XH", "header", 6, "TS-6"), _spec("TS-6", "XH", "housing", 6, "TEST-6"))
        a = replace(self.stock.ends[0], housing_part="TS-6", circuits=6, keying_code="XH-6")
        ws = replace(self.ws, connectors=self.ws.connectors + parts,
                     boards=tuple(board if b == host else b for b in self.ws.boards))
        for n in (1, 2):
            loop = ConductorV2("LOOP", (TerminalRef("A", "5"), TerminalRef("A", "6"))[:n])
            stock = replace(self.stock, ends=(a, self.stock.ends[1]), conductors=self.stock.conductors + (loop,))
            for codes in _pair_codes(ws, self.order, stock):
                self.assertEqual("PWR_GND_SHORT" in codes, n == 2)
            result = solve_v2(replace(ws, inventory=(stock,)), self.order)
            self.assertEqual(result.verdict == "PASS", n == 1)

    def test_y_ground_and_power_required_on_every_branch(self):
        ws, order = y_branch_dual_daughter()
        stock = ws.inventory[0]
        for cid in ("W_GND", "W_PWR"):
            for change in ("remove", "limit"):
                with self.subTest(cid=cid, change=change):
                    def modify(c):
                        if c.conductor_id != cid:
                            return c
                        if change == "remove":
                            return replace(c, terminals=c.terminals[:2])
                        return replace(c, rated_current_ma=100)
                    bad = replace(stock, conductors=tuple(map(modify, stock.conductors)))
                    changed = replace(ws, inventory=(bad,))
                    res = solve_v2(changed, order)
                    self.assertIn(res.verdict, {"UNSAT", "NEEDS_CONFIRMATION"})
                    self.assertTrue(recheck_v2(changed, order, None, res).passed)

    def test_ground_capacity_and_disjoint_equal_voltage_rails(self):
        hdr, hsg = (_spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4"))
        def board(bid, host):
            role = "source" if host else "sink"
            return _board(bid, "host" if host else "daughter", [_bc(bid, "J1", "H4", [
                ("1", "5VA", _pwr(role, 5000, 1000 if host else 800)),
                ("2", "5VB", _pwr(role, 5000, 1000 if host else 100)),
                ("3", "GND", _gnd()),
            ])])
        for ma_a, ma_g, code in ((100, 1000, "CURRENT_CAPACITY_EXCEEDED"),
                                 (1000, 800, "RETURN_CAPACITY_EXCEEDED"), (800, 900, None)):
            stock = _h2("H01", "P4", "XH-4", 4, [(str(i), str(i), str(i), 22, rate, False)
                                                   for i, rate in enumerate((ma_a, 2000, ma_g), 1)])
            ws = _ws("snap-cap", (board("mainA", True), board("subB0", False)), (hdr, hsg), (stock,))
            for codes in _pair_codes(ws, self.order, stock):
                self.assertEqual(codes, {code} if code else set())

    def test_negative_power_window_and_unknown_logic_tolerance(self):
        p1 = _pwr_pin("a", "source", -5000, -6000)
        p2 = _pwr_pin("b", "sink", -5000, -5200)
        pair = tuple(replace(p, electrical=replace(p.electrical, voltage_min_mv=-5500, voltage_max_mv=-4500))
                     for p in (p1, p2))
        for issues in (evaluate_net_compatibility(pair), _rc_audit_merged_net(pair, ())):
            self.assertIn("OVERVOLTAGE_INJECTION", {f.code for f in issues})
        tx, rx = (self.ws.get_board(b).get_connector("J1").pins[1] for b in ("mainA", "subB0"))
        pair = (replace(tx, electrical=replace(tx.electrical, voltage_nom_mv=5000, voltage_max_mv=5000,
                                               max_tolerant_mv=5500)),
                replace(rx, electrical=replace(rx.electrical, max_tolerant_mv=None)))
        for issues in (evaluate_net_compatibility(pair), _rc_audit_merged_net(pair, ())):
            self.assertIn("LOGIC_TOLERANCE_UNKNOWN", {f.code for f in issues})

    def test_unroutable_uart_cannot_be_parked_to_pass(self):
        board = self.ws.get_board("subB0")
        c = board.get_connector("J1")
        pins = tuple(replace(p, electrical=replace(p.electrical, bus_group="OTHER"))
                     if p.electrical.protocol == "UART" else p for p in c.pins)
        bad = replace(board, connectors=(replace(c, pins=pins),))
        ws = replace(self.ws, boards=tuple(bad if b == board else b for b in self.ws.boards))
        order = replace(self.order, movable_ends=frozenset({"B"}), allow_park_wire=True)
        self.assertIn(solve_v2(ws, order).verdict, ("UNSAT", "NEEDS_CONFIRMATION"))
        empty = replace(self.stock, conductors=())
        for codes in _pair_codes(ws, order, empty):
            self.assertIn("UNWIRED_SIGNAL_PIN", codes)

    def test_mechanical_and_voltage_checks_cover_both_parts(self):
        for part in self.ws.connectors:
            specs = tuple(replace(p, rated_voltage_mv=2000) if p == part else p for p in self.ws.connectors)
            for codes in _pair_codes(replace(self.ws, connectors=specs), self.order, self.stock):
                self.assertIn("CONNECTOR_VOLTAGE_EXCEEDED", codes)
        c = self.stock.conductors[0]
        t = replace(c.terminals[0], crimp_part="INVALID")
        bad = replace(c, terminals=(t, c.terminals[1]))
        for changed, code in (
            (replace(self.stock, conductors=(bad, *self.stock.conductors[1:])), "CRIMP_PART_MISMATCH"),
            (replace(self.stock, ends=(replace(self.stock.ends[0], circuits=2), self.stock.ends[1])), "CIRCUIT_COUNT_MISMATCH"),
            (replace(self.stock, ends=(replace(self.stock.ends[0], housing_part="UNKNOWN"), self.stock.ends[1])), "UNKNOWN_HOUSING"),
        ):
            for codes in _pair_codes(self.ws, self.order, changed):
                self.assertIn(code, codes)
            self.assertIn(solve_v2(replace(self.ws, inventory=(changed,)), self.order).verdict, ("UNSAT", "NEEDS_CONFIRMATION"))

    def test_signal_lock_is_on_whole_wire_and_zero_match_stops(self):
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        for endpoint in ("A", "B"):
            for net in ("SUB_TX", "MAIN_TX", "TYPO_TX"):
                lock = LockConstraint("signal", nets=(net,))
                o = replace(order, locks=(lock,), movable_ends=frozenset({endpoint}))
                res = solve_v2(ws, o)
                self.assertEqual(res.verdict, "NEEDS_CONFIRMATION" if net == "TYPO_TX" else "UNSAT")
                self.assertTrue(recheck_v2(ws, o, None, res).passed)

    def test_unknown_ratings_require_confirmation_without_claiming_impossibility(self):
        end = replace(self.stock.ends[0], housing_part="NOT_IN_CATALOG")
        stock = replace(self.stock, ends=(end, self.stock.ends[1]))
        res = solve_v2(replace(self.ws, inventory=(stock,)), self.order)
        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
        self.assertFalse(res.optimality_proven)
        self.assertIn("UNKNOWN_HOUSING", [i.code for i in res.issues])

    def test_target_side_spare_is_not_an_unmatchable_wire(self):
        target = self.ws.get_board("subB0")
        conn = target.get_connector("J1")
        partner = _spec("T5", "S5", "header", 5, "H5")
        shell = _spec("H5", "S5", "housing", 5, "T5")
        board = replace(target, connectors=(replace(conn, part_number="T5"),))
        end = replace(self.stock.ends[1], housing_part="H5", circuits=5, keying_code="S5-5")
        spare = ConductorV2("SPARE", (TerminalRef("B", "5"),))
        stock = replace(self.stock, ends=(self.stock.ends[0], end), conductors=self.stock.conductors + (spare,))
        ws = replace(self.ws, connectors=(*self.ws.connectors, partner, shell), inventory=(stock,),
                     boards=tuple(board if b == target else b for b in self.ws.boards))
        res = solve_v2(ws, self.order)
        self.assertEqual(res.verdict, "PASS")
        self.assertTrue(recheck_v2(ws, self.order, res.primary_solution.candidate, res).passed)

    def test_host_only_y_witness_and_bounded_failure(self):
        ws, order = y_branch_dual_daughter()
        order = replace(order, movable_ends=frozenset({"A"}))
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "REPIN")
        sol = result.primary_solution
        self.assertEqual({(m.end_id, m.from_cavity, m.to_cavity) for m in sol.moves}, {("A", "5", "6"), ("A", "6", "5")})
        self.assertTrue(recheck_v2(ws, order, sol.candidate, result).passed)
        limited = solve_v2(ws, order, l3_node_budget=1)
        self.assertEqual(limited.verdict, "NEEDS_CONFIRMATION")
        self.assertTrue(limited.budget_exhausted)


if __name__ == "__main__":
    unittest.main()
