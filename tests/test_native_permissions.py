"""Native work orders must require the same explicit booleans as saved orders."""

import json
import unittest
from dataclasses import replace

from harness.contracts import WorkOrderV2
from harness.order_flow import build_work_order_v2
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from tests.test_b2_b3_regressions import _b2_order, _b2_workspace


PERMISSIONS = (
    "allow_add_wire", "allow_park_wire", "allow_fix_miswired_protected",
    "allow_rehouse", "allow_adapter",
)


class NativePermissionTests(unittest.TestCase):
    def setUp(self):
        self.workspace, self.stock = _b2_workspace(3)
        self.order = _b2_order("permissions", movable=frozenset({"B"}))

    def test_constructor_and_replace_reject_non_boolean_flags(self):
        for key in PERMISSIONS:
            for value in ("false", "0", "true", "", 0, 1, None, [], {}):
                with self.subTest(key=key, value=value, entry="constructor"):
                    with self.assertRaisesRegex(ValueError, key):
                        WorkOrderV2("native", "b2host", self.order.targets, **{key: value})
                with self.subTest(key=key, value=value, entry="replace"):
                    with self.assertRaisesRegex(ValueError, key):
                        replace(self.order, **{key: value})

    def test_saved_order_preserves_individual_flags_and_rejects_strings(self):
        for key in PERMISSIONS:
            with self.subTest(key=key):
                self.assertIs(getattr(self.order, key), False)
                enabled = replace(self.order, **{key: True})
                raw = json.loads(json.dumps(enabled.to_dict()))
                restored, issues = build_work_order_v2(raw, self.workspace, order_id=enabled.order_id)
                self.assertFalse(issues)
                for flag in PERMISSIONS:
                    self.assertIs(getattr(restored, flag), flag == key)
                raw[key] = "false"
                rejected, issues = build_work_order_v2(raw, self.workspace, order_id=enabled.order_id)
                self.assertIsNone(rejected)
                self.assertEqual([issue.code for issue in issues], ["ORDER_SCHEMA"])

    def test_only_explicit_consent_allows_park_or_add(self):
        missing_tx = replace(self.stock, conductors=(self.stock.conductors[0], self.stock.conductors[2]))
        short = replace(self.workspace, inventory=(missing_tx,))
        for action, workspace, order in (
            ("park", self.workspace, self.order),
            ("add", short, replace(self.order, locks=())),
        ):
            with self.subTest(action=action):
                denied = solve_v2(workspace, order)
                self.assertEqual(denied.verdict, "UNSAT")
                self.assertIsNone(denied.primary_solution)
                allowed = replace(order, **{f"allow_{action}_wire": True})
                result = solve_v2(workspace, allowed)
                self.assertEqual(result.verdict, "REPIN")
                solution = result.primary_solution
                self.assertEqual({m.action for m in solution.moves}, {action})
                self.assertTrue(recheck_v2(workspace, allowed, solution.candidate, result).passed)
                rejected = recheck_v2(workspace, order, solution.candidate, result, raise_on_fail=False)
                self.assertFalse(rejected.passed)
