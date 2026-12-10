"""Four-pin JLCEDA benchmarks and exhaustive independent pin-table parity."""

from __future__ import annotations

import itertools

import unittest

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from cases.benchmarks.verified_eda import load_eda_case, load_eda_workspace
from harness.contracts import ConductorV2, LockConstraint, TargetSpec, TerminalRef, WorkOrderV2
from harness.recheck import recheck_v2, write_candidate_v2
from harness.solver import solve_v2


UART_WIRING = {"subB0": (1, 2, 3, 4), "subB1": (1, 3, 2, 4)}


UART_TARGETS = (("subB0",), ("subB1",), ("subB0", "subB1"))


def _reference_uart_wiring(before, targets, move_b, locked_b):
    wanted = UART_WIRING[targets[0]]
    if any(UART_WIRING[board] != wanted for board in targets):
        return "UNSAT", None, None
    if wanted == before:
        return "PASS", before, 0
    old_occupants = {hole: a for a, hole in enumerate(before, 1)}
    new_occupants = {hole: a for a, hole in enumerate(wanted, 1)}
    if not move_b or any(old_occupants[hole] != new_occupants[hole] for hole in locked_b):
        return "UNSAT", None, None
    moved = sum(old_occupants[hole] != new_occupants[hole] for hole in (1, 2, 3, 4))
    return "REPIN", wanted, moved


class FrozenEdaSolverParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = load_eda_workspace()

    def test_three_frozen_cases_and_disk_recheck(self):
        with TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name, exp_verdict, exp_moves in (
                ("case01_reuse", "PASS", 0),
                ("case02_repin", "REPIN", 2),
                ("case03_unsat", "UNSAT", None),
            ):
                with self.subTest(case=name):
                    ws, order, _ = load_eda_case(f"cases/{name}.json", self.ws)
                    res = solve_v2(ws, order)
                    self.assertEqual(res.verdict, exp_verdict)
                    if exp_verdict in ("PASS", "REPIN"):
                        assert res.primary_solution is not None
                        self.assertEqual(res.primary_solution.moved_terminals, exp_moves)
                        self.assertIsNotNone(res.primary_solution.dual_certificate)
                        cand_path = tmp_dir / f"{name}.json"
                        digest = write_candidate_v2(cand_path, res.primary_solution.candidate)
                        proof = recheck_v2(ws, order, cand_path, res, written_digest=digest)
                        self.assertTrue(proof.passed)
                        self.assertTrue(proof.dual_verified)
                        self.assertEqual(proof.moves_verified, exp_moves)
                        self.assertTrue(proof.matrix_verified)
                    else:
                        self.assertIsNone(res.primary_solution)
                        assert res.unsat_certificate is not None
                        self.assertEqual(res.unsat_certificate.stage, "HARD_PHYSICAL")
                        self.assertEqual(set(res.unsat_certificate.minimal_conflict_boards), {"subB0", "subB1"})
                        self.assertTrue(res.unsat_certificate.hall_witnesses)
                        self.assertTrue(any(r.kind == "ADAPTER_BOARD" for r in res.unsat_certificate.relaxations))
                        proof = recheck_v2(ws, order, None, res)
                        self.assertTrue(proof.passed)
                        self.assertTrue(proof.hall_verified)

    def test_exhaustive_2304_pin_table_oracle_parity_and_recheck(self):
        """Run ALL 2,304 M1 kernel combinations through solve_v2 + recheck_v2 and verify 100% parity."""
        cavities = (1, 2, 3, 4)
        base_stock = self.ws.get_harness("H01")
        checked = 0
        mismatches: list[str] = []

        for before, mask, move_b, targets in itertools.product(
            itertools.permutations(cavities), range(16), (False, True), UART_TARGETS
        ):
            locked_b = frozenset(i for i in cavities if mask & (1 << (i - 1)))
            exp_verdict, exp_after, exp_moved = _reference_uart_wiring(before, targets, move_b, locked_b)

            # Build custom stock with `before` mapping in a lightweight workspace copy.
            conds = tuple(
                ConductorV2(
                    conductor_id=f"H-W{a}",
                    terminals=(TerminalRef("A", str(a), "J1"), TerminalRef("B", str(b), "J1")),
                )
                for a, b in enumerate(before, 1)
            )
            custom_stock = replace(base_stock, harness_id="H_EXH", conductors=conds)
            ws_here = replace(self.ws, inventory=(custom_stock,))
            locks = (LockConstraint(kind="physical", end_id="B", cavities=tuple(str(c) for c in sorted(locked_b))),) if locked_b else ()
            order = WorkOrderV2(
                order_id=f"exh-{checked}",
                host_board_id="mainA",
                targets=tuple(TargetSpec(board_id=b, connector_ref="J1", end_id="B") for b in targets),
                inventory_mode="specific",
                candidate_harnesses=("H_EXH",),
                movable_ends=frozenset({"B"}) if move_b else frozenset(),
                locks=locks,
                protected_signals=frozenset(),  # Compare the pin-table oracle with no extra signal locks
            )
            res = solve_v2(ws_here, order)
            if res.verdict != exp_verdict:
                mismatches.append(f"{before}/{locked_b}/{move_b}/{targets}: verdict {res.verdict} != {exp_verdict}")
                break
            if exp_verdict in ("PASS", "REPIN"):
                assert res.primary_solution is not None
                obs_after = tuple(
                    int(next(t.cavity_id for t in c.terminals if t.end_id == "B"))
                    for c in res.primary_solution.candidate.topology.conductors
                )
                if obs_after != exp_after or res.primary_solution.moved_terminals != exp_moved:
                    mismatches.append(f"{before}: after {obs_after}/{res.primary_solution.moved_terminals} != {exp_after}/{exp_moved}")
                    break
                proof = recheck_v2(ws_here, order, res.primary_solution.candidate, res)
                self.assertTrue(proof.passed)
                self.assertTrue(proof.dual_verified)
            else:
                proof = recheck_v2(ws_here, order, None, res)
                self.assertTrue(proof.passed)
            checked += 1

        self.assertEqual(mismatches, [])
        self.assertEqual(checked, 2304)


if __name__ == "__main__":
    unittest.main()
