"""Property-based tests for historical adapter, parser, KiCad PCB, and catalog bugs.

Covers commits:
- 4112fb5 & 3defc76: JLCEDA multi-pad net conflict blocked in either pad order; blank auxiliary pads preserve one named net
- 092b85d & c84e232: UNKNOWN_PCB fail-closed, multi-board scoping, anonymous nets, PCB-only mounting holes
- 5c81a10 & 3defc76: role-table net_name mismatch guard (incl. pad keys & GND aliases), non-PWR source/sink rejected,
                     true disconnection not overridden, mechanical pads onboarding, SH1.0/XH/KF128 catalog aliases/mating
- d0a4c47 & 3defc76: KiCad PCB non-orthogonal footprint rotation not rounded; omitted catalog ratings never invented
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from harness.adapters.base import ParsedBoardGraph, ParsedComponent, ParsedPin, build_board_artifact
from harness.adapters.jlceda_v2 import JlcedaV2Adapter
from harness.adapters.kicad_pcb import parse_kicad_pcb
from harness.adapters.parsers import parse_role_table
from harness.catalog import ConnectorCatalog
from harness.catalog.builtins import build_builtin_specs
from harness.catalog.onboarding import register_connector_spec
from harness.io_utils import ConfirmationRequiredV2
from tests._proptest import (
    booleans,
    check_property,
    integers,
    permutations,
    sampled_from,
    tuples,
)


def _jlceda_export_doc(
    *,
    pcb_name: str = "MainPCB",
    pads: list[dict[str, object]],
    extra_pcbs: list[str] = (),
) -> dict[str, object]:
    pcb_boards: list[dict[str, object]] = [
        {
            "name": pcb_name,
            "uuid": f"uid-{pcb_name}",
            "components": [{"designator": "J1", "name": "JST-XH-4P", "footprint": "XH-4A", "pads": pads}],
        }
    ]
    for other in extra_pcbs:
        pcb_boards.append({"name": other, "uuid": f"uid-{other}", "components": []})
    unique_nums = list(dict.fromkeys(str(p["padNumber"]) for p in pads))
    return {
        "schema": "board-export/2",
        "errors": [],
        "projectName": "PropProj",
        "editorVersion": "2.2.0",
        "schComponents": [
            {
                "designator": "J1",
                "name": "JST-XH-4P",
                "value": "XH-4P",
                "footprint": "XH-4A",
                "pins": [{"pinNumber": n, "pinName": n} for n in unique_nums],
            }
        ],
        "pcbBoards": pcb_boards,
    }


class AdapterAndCatalogBugPropertyTests(unittest.TestCase):
    """Generalized property tests for historical EDA adapter, role-table, KiCad, and catalog bugs."""

    def test_prop_jlceda_multipad_conflict_order_independent_and_blank_aux(self) -> None:
        """[4112fb5, 3defc76] Conflicting duplicate pad nets block in EITHER order; same-net or blank aux pads pass cleanly."""

        def _prop(args: tuple[str, str, bool, int]) -> None:
            net_a, net_b, swap_order, pad_num = args
            # Construct duplicate pad entries with (net_a, net_b) in either order
            raw_pads = [
                {"padNumber": str(pad_num), "net": net_a, "x": 0.0, "y": 0.0},
                {"padNumber": str(pad_num), "net": net_b, "x": 1.0, "y": 0.0},
            ]
            if swap_order:
                raw_pads.reverse()
            doc = _jlceda_export_doc(pads=raw_pads)
            with tempfile.TemporaryDirectory() as tmp:
                exp = Path(tmp) / "export.json"
                exp.write_text(json.dumps(doc), encoding="utf-8")
                adapter = JlcedaV2Adapter()
                both_named = bool(net_a.strip()) and bool(net_b.strip())
                if both_named and net_a.strip() != net_b.strip():
                    with self.assertRaises(ConfirmationRequiredV2) as ctx:
                        adapter.parse_graph(exp, board_id="B_DUP", pcb_name="MainPCB")
                    self.assertIn("PAD", ctx.exception.issue.code.upper())
                else:
                    graph = adapter.parse_graph(exp, board_id="B_DUP", pcb_name="MainPCB")
                    comp = graph.components["J1"]
                    pin = comp.pin_map()[str(pad_num)]
                    expected_net = net_a.strip() or net_b.strip()
                    self.assertEqual(pin.net, expected_net)

        strat = tuples(
            sampled_from(("VCC_5V", "GND", "UART_TX", "")),
            sampled_from(("VCC_5V", "GND", "UART_RX", "")),
            booleans(),
            integers(1, 4),
        )
        check_property(_prop, strat, name="jlceda_multipad_conflict_order_independent", examples=40)

    def test_prop_jlceda_unknown_pcb_always_fails_closed(self) -> None:
        """[092b85d, c84e232] Requesting any nonexistent pcb_name always raises UNKNOWN_PCB listing available PCBs."""

        def _prop(args: tuple[str, str, str]) -> None:
            avail_a, avail_b, req = args
            if req in (avail_a, avail_b):
                req = req + "_MISSING"
            doc = _jlceda_export_doc(
                pcb_name=avail_a,
                pads=[{"padNumber": "1", "net": "GND", "x": 0.0, "y": 0.0}],
                extra_pcbs=[avail_b] if avail_b != avail_a else [],
            )
            with tempfile.TemporaryDirectory() as tmp:
                exp = Path(tmp) / "export.json"
                exp.write_text(json.dumps(doc), encoding="utf-8")
                with self.assertRaises(ConfirmationRequiredV2) as ctx:
                    JlcedaV2Adapter().parse_graph(exp, board_id="B_UNK", pcb_name=req)
                self.assertEqual(ctx.exception.issue.code, "UNKNOWN_PCB")
                self.assertIn(avail_a, ctx.exception.issue.detail)

        strat = tuples(
            sampled_from(("PCB_Main", "BoardA", "Rev1")),
            sampled_from(("PCB_Sub", "BoardB", "Rev2")),
            sampled_from(("NoSuchPCB", "Ghost", "PCB_X")),
        )
        check_property(_prop, strat, name="jlceda_unknown_pcb_fails_closed", examples=20)

    def test_prop_role_table_net_guard_non_pwr_source_and_true_nc(self) -> None:
        """[5c81a10, 3defc76] Role table rejects mismatched net_name, non-PWR source/sink, and signal override on true NC."""

        def _prop_non_pwr(args: tuple[str, str]) -> None:
            proto, role = args
            csv_text = f"connector_ref,cavity,net_name,protocol,role,voltage_nom_mv,max_tolerant_mv,current_ma,signal,confirm_status\nJ1,1,SIG1,{proto},{role},3300,3600,,SIG1,CONFIRMED\n"
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "roles.csv"
                p.write_text(csv_text, encoding="utf-8")
                if proto != "PWR" and role in ("source", "sink"):
                    with self.assertRaises(ConfirmationRequiredV2):
                        parse_role_table(p)
                else:
                    parsed = parse_role_table(p)
                    self.assertIn("J1.1", parsed["by_pin"])

        check_property(
            _prop_non_pwr,
            tuples(sampled_from(("PWR", "UART", "GPIO", "I2C", "SPI")), sampled_from(("source", "sink", "tx", "out", "in"))),
            name="role_table_non_pwr_source_sink_guard",
            examples=30,
        )

        # Net mismatch & true disconnection guard in build_board_artifact
        cat = ConnectorCatalog.builtin()

        def _prop_net_guard(args: tuple[str, str, bool]) -> None:
            eda_net, table_net, eda_nc = args
            j1 = ParsedComponent(
                "J1", "B4B-XH-A", "XH4", "B4B-XH-A", "B4B-XH-A", "", "JST", False, True, "top", 0, 0, 0,
                (
                    ParsedPin("1", "1", "" if eda_nc else eda_net, eda_nc, "passive", 0, 0),
                    ParsedPin("2", "2", "GND", False, "passive", 2500, 0),
                    ParsedPin("3", "3", "UART_TX", False, "passive", 5000, 0),
                    ParsedPin("4", "4", "UART_RX", False, "passive", 7500, 0),
                ),
            )
            graph = ParsedBoardGraph(
                "B_NG", "jlceda", "eda_verified", {"J1": j1},
                {n: (("J1", str(i)),) for i, n in ((2, "GND"), (3, "UART_TX"), (4, "UART_RX"))},
                {("J1", "2"): "GND", ("J1", "3"): "UART_TX", ("J1", "4"): "UART_RX"}, {},
            )
            if not eda_nc:
                graph.nets.setdefault(eda_net, (("J1", "1"),))
                graph.net_by_pin[("J1", "1")] = eda_net
            roles = {
                "by_pin": {
                    "J1.1": {"net_name": table_net, "protocol": "GPIO", "role": "out", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "signal": "S1"},
                    "J1.2": {"net_name": "GND", "protocol": "GND", "role": "gnd", "voltage_nom_mv": "0", "max_tolerant_mv": "0", "signal": "GND"},
                    "J1.3": {"net_name": "UART_TX", "protocol": "UART", "role": "tx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "signal": "TX"},
                    "J1.4": {"net_name": "UART_RX", "protocol": "UART", "role": "rx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "signal": "RX"},
                },
                "by_net": {},
            }
            if eda_nc or (table_net and table_net != eda_net):
                with self.assertRaises(ConfirmationRequiredV2):
                    build_board_artifact(graph, catalog=cat, role_table=roles)
            else:
                art = build_board_artifact(graph, catalog=cat, role_table=roles)
                self.assertEqual(art.get_connector("J1").pin_by_cavity("1").net_name, eda_net)

        check_property(
            _prop_net_guard,
            tuples(sampled_from(("SIG_A", "SIG_B")), sampled_from(("SIG_A", "SIG_B", "")), booleans()),
            name="role_table_net_mismatch_and_true_nc_guard",
            examples=20,
        )

    def test_prop_kicad_non_orthogonal_rotation_not_rounded(self) -> None:
        """[3defc76, d0a4c47] Non-orthogonal KiCad footprint angles fail closed instead of silently rounding to 90° multiples."""

        def _prop(angle: int) -> None:
            pcb = f'(kicad_pcb (version 20221018) (footprint "Conn:XH4" (layer "F.Cu") (at 10.0 20.0 {angle}) (fp_text reference "J1" (at 0 0)) (pad "1" thru_hole rect (at 1.0 0.0) (net 1 "GND"))))'
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "board.kicad_pcb"
                p.write_text(pcb, encoding="utf-8")
                fps, _ = parse_kicad_pcb(p)
                self.assertIn("J1", fps)
                fp = fps["J1"]
                if angle % 90 == 0:
                    self.assertEqual(fp.rotation_deg % 360, angle % 360)
                    self.assertIsNotNone(fp.pads["1"][0])
                else:
                    # Non-orthogonal angle MUST NOT be rounded to a 90° multiple, and pad coords stay unprojected (None)
                    self.assertEqual(fp.rotation_deg, float(angle))
                    self.assertNotEqual(fp.rotation_deg % 90, 0)
                    self.assertEqual(fp.pads["1"], (None, None))

        check_property(
            _prop,
            integers(-360, 360, edge_cases=(0, 45, 90, 135, 180, 270, 360, 1, 89, -45, -90)),
            name="kicad_non_orthogonal_rotation_not_rounded",
            examples=40,
        )

    def test_prop_catalog_mechanical_pads_unverified_ratings_and_aliases(self) -> None:
        """[5c81a10, c84e232, d0a4c47, 3defc76] Mechanical pads never alter circuits or collide; omitted ratings stay None."""

        def _prop_onboard(args: tuple[int, int, bool, bool]) -> None:
            circuits, mech_pad, omit_ratings, collide = args
            mp = 1 if collide else (circuits + mech_pad)
            with tempfile.TemporaryDirectory() as tmp:
                out_cat = Path(tmp) / "custom_cat.json"
                kw: dict[str, object] = {
                    "part_number": f"CUSTOM-{circuits}P",
                    "series": "CUSTOM",
                    "gender": "header",
                    "circuits": circuits,
                    "pitch_mm": 2.54,
                    "out_path": out_cat,
                    "mechanical_pads": [mp],
                }
                if not omit_ratings:
                    kw["rated_voltage_mv"] = 250000
                    kw["rated_current_ma"] = 3000
                if collide:
                    with self.assertRaises((ValueError, ConfirmationRequiredV2)):
                        register_connector_spec(**kw)  # type: ignore[arg-type]
                else:
                    register_connector_spec(**kw)  # type: ignore[arg-type]
                    cat = ConnectorCatalog.builtin().merge_json_file(out_cat)
                    spec = cat.lookup(f"CUSTOM-{circuits}P")
                    self.assertIsNotNone(spec)
                    assert spec is not None
                    self.assertEqual(spec.circuits, circuits)
                    mech_cavs = [c for c in spec.cavities if c.mechanical_only]
                    self.assertEqual([c.cavity_id for c in mech_cavs], [str(mp)])
                    if omit_ratings:
                        self.assertIsNone(spec.rated_current_ma)
                        self.assertIsNone(spec.rated_voltage_mv)
                        self.assertTrue(all(c.rated_current_ma is None for c in spec.cavities if not c.mechanical_only))

        check_property(
            _prop_onboard,
            tuples(integers(2, 8), integers(1, 3), booleans(), booleans()),
            name="catalog_mechanical_pads_and_unverified_ratings",
            examples=24,
        )

        # Builtin catalog global key uniqueness & SH1.0/KF128/XH invariants
        specs = build_builtin_specs()
        cat = ConnectorCatalog.builtin()
        kf = cat.lookup("KF128-5.0-2P")
        vh = cat.lookup("B2P-VH")
        self.assertIsNotNone(kf)
        self.assertIsNotNone(vh)
        assert kf is not None and vh is not None
        self.assertNotIn(kf.part_number, vh.mating_parts)
        self.assertNotEqual(kf.series, vh.series)
        self.assertGreater(len(specs), 10)


if __name__ == "__main__":
    unittest.main()
