"""Regression tests for role-table net_name conflicts and non-PWR source/sink rejection."""

from __future__ import annotations

import unittest

from harness.adapters.base import ParsedBoardGraph, ParsedComponent, ParsedPin, build_board_artifact
from harness.adapters.parsers import parse_role_table
from harness.catalog import ConnectorCatalog
from harness.contracts import CavitySpec, ConnectorSpec, KeyingSpec
from harness.io_utils import ConfirmationRequiredV2


def _graph(*, designator: str = "J1", net: str = "NET_A", mpn: str = "") -> ParsedBoardGraph:
    pin = ParsedPin(pin_number="1", pin_name="Pin_1", net=net)
    component = ParsedComponent(
        designator=designator,
        name="CONN",
        value=mpn or "CONN",
        footprint="TEST_FP",
        mpn=mpn,
        pins=(pin,),
    )
    return ParsedBoardGraph(
        board_id="boardA",
        source_adapter="test",
        evidence_tier="eda_verified",
        components={designator: component},
        nets={net: ((designator, "1"),)},
        net_by_pin={(designator, "1"): net},
        digests={},
    )


def _role(net_name: str) -> dict[str, str]:
    return {
        "protocol": "UART",
        "role": "tx",
        "voltage_nom_mv": "3300",
        "max_tolerant_mv": "3600",
        "current_ma": "20",
        "net_name": net_name,
        "confirm_status": "CONFIRMED",
    }


def _single_cavity_spec() -> ConnectorSpec:
    return ConnectorSpec(
        part_number="TEST-CONN-1",
        manufacturer="Test",
        series="TEST",
        gender="header",
        mounting="tht_vertical",
        pitch_um=2540,
        rows=1,
        circuits=1,
        cavities=(CavitySpec(cavity_id="A1", default_pad="1", rated_current_ma=1000),),
        keying=KeyingSpec("TEST-1", "latch_top", True, True, False, ("TEST",)),
    )


class RoleTableNetNameGuardTests(unittest.TestCase):
    def test_mismatched_net_name_raises_endpoint_net(self) -> None:
        roles = {"by_pin": {"J1.1": _role("NET_B")}, "by_net": {}}
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            build_board_artifact(_graph(), catalog=ConnectorCatalog.builtin(), role_table=roles)
        self.assertEqual(ctx.exception.issue.code, "ENDPOINT_NET")
        self.assertIn("NET_B", ctx.exception.issue.detail)
        self.assertIn("NET_A", ctx.exception.issue.detail)

    def test_pad_keyed_role_row_still_checks_net_name(self) -> None:
        # Cavity id A1 maps to pad 1; the role row is keyed by pad number, not cavity id.
        roles = {"by_pin": {"J1.1": _role("NET_B")}, "by_net": {}}
        catalog = ConnectorCatalog.builtin().with_specs([_single_cavity_spec()])
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            build_board_artifact(_graph(mpn="TEST-CONN-1"), catalog=catalog, role_table=roles)
        self.assertEqual(ctx.exception.issue.code, "ENDPOINT_NET")

    def test_matching_or_empty_net_name_is_accepted(self) -> None:
        for net_name in ("NET_A", ""):
            with self.subTest(net_name=net_name):
                roles = {"by_pin": {"J1.1": _role(net_name)}, "by_net": {}}
                art = build_board_artifact(_graph(), catalog=ConnectorCatalog.builtin(), role_table=roles)
                pin = art.get_connector("J1").pin_by_cavity("1")
                self.assertEqual(pin.electrical.role, "tx")

    def test_ground_name_aliases_are_not_false_positives(self) -> None:
        roles = {"by_pin": {"J1.1": _role("GND_SYS")}, "by_net": {}}
        art = build_board_artifact(_graph(net="GND"), catalog=ConnectorCatalog.builtin(), role_table=roles)
        self.assertEqual(art.get_connector("J1").pin_by_cavity("1").net_name, "GND")

    def test_literal_nc_net_accepts_matching_override_only(self) -> None:
        roles = {"by_pin": {"J1.1": _role("NC")}, "by_net": {}}
        art = build_board_artifact(_graph(net="NC"), catalog=ConnectorCatalog.builtin(), role_table=roles)
        pin = art.get_connector("J1").pin_by_cavity("1")
        self.assertEqual(pin.net_name, "NC")
        self.assertEqual(pin.electrical.role, "tx")
        roles["by_pin"]["J1.1"] = _role("NET_B")
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            build_board_artifact(_graph(net="NC"), catalog=ConnectorCatalog.builtin(), role_table=roles)
        self.assertEqual(ctx.exception.issue.code, "ENDPOINT_NET")


class NonPwrSourceSinkGuardTests(unittest.TestCase):
    def _parse(self, protocol: str, role: str) -> None:
        parse_role_table(
            {
                "by_pin": {
                    "J1.1": {
                        "protocol": protocol,
                        "role": role,
                        "voltage_nom_mv": "3300",
                        "max_tolerant_mv": "3600",
                        "current_ma": "20",
                        "confirm_status": "CONFIRMED",
                    }
                }
            }
        )

    def test_non_pwr_source_is_rejected_with_actionable_message(self) -> None:
        for protocol, role in (("UART", "source"), ("gpio", "SINK"), ("CLK", "source")):
            with self.subTest(protocol=protocol, role=role):
                with self.assertRaises(ConfirmationRequiredV2) as ctx:
                    self._parse(protocol, role)
                self.assertEqual(ctx.exception.issue.code, "ROLE_DIRECTION_INVALID")
                detail = ctx.exception.issue.detail
                self.assertIn("out", detail)
                self.assertIn("in", detail)
                self.assertIn("tx", detail)
                self.assertIn("rx", detail)
                self.assertIn("PWR", detail)

    def test_pwr_source_and_sink_are_allowed(self) -> None:
        for role in ("source", "sink"):
            with self.subTest(role=role):
                self._parse("PWR", role)
                self._parse("pwr", role)

    def test_empty_protocol_is_not_guessed(self) -> None:
        self._parse("", "source")
        self._parse("", "sink")

    def test_non_pwr_out_and_in_are_allowed(self) -> None:
        for role in ("out", "in", "tx", "rx"):
            with self.subTest(role=role):
                self._parse("UART", role)


if __name__ == "__main__":
    unittest.main()
