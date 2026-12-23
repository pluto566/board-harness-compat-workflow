"""Signed voltage regressions for both fast pair checks and full-net audits."""

from dataclasses import replace
import unittest

from harness.recheck.rules import _rc_audit_merged_net, _rc_pair_compat_bool
from harness.solver.net_eval import _pins_compatible_bool, evaluate_net_compatibility
from tests.test_bug_props_findings import _pin


class SignedVoltageTests(unittest.TestCase):
    def test_negative_logic_and_bipolar_driver_bounds(self):
        for drive, low, receive, limit, expected in (
            (-5000, -5000, -3300, -6000, None),
            (-1800, -1800, -5000, -6000, "LOGIC_LEVEL_MISMATCH"),
            (-1000, -1000, None, 3600, "OVERVOLTAGE_INJECTION"),
            (3300, -100, 3300, 3600, "OVERVOLTAGE_INJECTION"),
        ):
            with self.subTest(drive=drive, low=low):
                tx = _pin("M", "1", "TX", proto="UART", role="tx", nom=drive, tol=None, direction="out")
                tx = replace(tx, electrical=replace(tx.electrical, voltage_min_mv=low))
                rx = _pin("S", "1", "RX", proto="UART", role="rx", nom=receive, tol=limit, direction="in")
                for pins in ((tx, rx), (rx, tx)):
                    for check in (_pins_compatible_bool, _rc_pair_compat_bool):
                        self.assertEqual(check(*pins), expected is None)
                    for findings in (evaluate_net_compatibility(pins, board_id="S"),
                                     _rc_audit_merged_net(pins, (), board_id="S")):
                        self.assertEqual([finding.code for finding in findings], [expected] if expected else [])
