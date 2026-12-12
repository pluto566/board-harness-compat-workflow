"""Keep the public demo in sync with the frozen JLCEDA cases and pin table."""

import csv
import json
import unittest
from pathlib import Path

from cases.benchmarks.verified_eda import M1_BENCHMARK_CASES, load_eda_case, load_eda_workspace
from harness.recheck import recheck_v2
from harness.solver import solve_v2


ROOT = Path(__file__).resolve().parents[1]


class ShowcaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = json.loads((ROOT / "site/cases.json").read_text(encoding="utf-8"))

    def test_pin_labels_by_cavity(self):
        pins = {}
        with (ROOT / "pintable/board_endpoints.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                label = row["net"] if row["signal"] == "PWR" else row["signal"]
                pins.setdefault(row["board"], {})[int(row["cavity"])] = label
        self.assertEqual(self.demo["pins"], {
            board: [labels[i] for i in sorted(labels)] for board, labels in pins.items()
        })

    def test_displayed_cases_match_rechecked_solutions(self):
        workspace = load_eda_workspace()
        for (path, verdict), shown in zip(M1_BENCHMARK_CASES, self.demo["cases"], strict=True):
            with self.subTest(case=path):
                ws, order, expected = load_eda_case(path, workspace)
                result = solve_v2(ws, order)
                solution = result.primary_solution
                candidate = solution.candidate if solution else None
                proof = recheck_v2(ws, order, candidate, result)
                self.assertTrue(proof.passed)
                self.assertEqual(result.verdict, verdict)
                self.assertEqual(shown["id"], order.order_id)
                self.assertEqual(shown["verdict"], result.verdict)
                self.assertEqual(shown["moved"], proof.moves_verified)
                self.assertEqual(shown["moved"], expected.get("moved_terminals"))
                if candidate is None:
                    self.assertIsNone(shown["mapping"])
                    continue
                wiring = {}
                for conductor in candidate.topology.conductors:
                    ends = {t.end_id: int(t.cavity_id) for t in conductor.terminals}
                    wiring[ends["A"]] = ends["B"]
                self.assertEqual(shown["mapping"], [wiring[i] for i in sorted(wiring)])
