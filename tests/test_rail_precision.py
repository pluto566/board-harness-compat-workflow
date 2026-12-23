"""Fractional rail labels must round identically in both supported notations."""

import unittest

from harness.adapters.parsers import _parse_rail_voltage_mv


class RailPrecisionTests(unittest.TestCase):
    def test_exact_decimal_millivolts(self):
        for frac, expected in (("3", 3300), ("3333", 3333), ("3335", 3334), ("3345", 3334), ("9999", 4000)):
            for label in (f"3V{frac}", f"3.{frac}V"):
                with self.subTest(label=label):
                    self.assertEqual(_parse_rail_voltage_mv(label), expected)
