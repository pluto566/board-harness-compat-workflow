"""Cross-format adapter, netlist and geometry tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness import (
    ConfirmationRequiredV2,
    json_bytes,
    sha256_bytes,
)
from harness.adapters import (
    JlcedaV2Adapter,
    KiCadNetAdapter,
    ProtelBomAdapter,
    TableOnlyAdapter,
    parse_sexpr,
)
from harness.catalog import ConnectorCatalog
from harness.evidence import trace_pin_for_artifact

from tests.test_eda_catalog import ROOT


class MultiSourceAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-adapters-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = ConnectorCatalog.builtin()

    def test_jlceda_v2_multi_sheet_multi_pcb_nc_dnp_and_real_v1_compat(self) -> None:
        # 1. Verify backward compatibility reading real repo board-export/1
        adapter = JlcedaV2Adapter()
        real_art = adapter.load_board(ROOT / "exports/mainA", board_id="mainA", catalog=self.catalog, trace_fn=trace_pin_for_artifact)
        self.assertEqual(len(real_art.connectors), 1)
        self.assertTrue(real_art.get_connector("J1").geometry_verified)
        self.assertEqual(real_art.get_connector("J1").pin_by_cavity("2").device_pins, ("U1.3",))  # type: ignore[union-attr]

        # 2. Multi-sheet + multi-PCB + alphanumeric pin + NC + DNP + netlist SHA-256 verification
        net_text = "\n".join([
            "PROTEL NETLIST 2.0",
            "[", "DESIGNATOR", "J101", "FOOTPRINT", "JST_XH_B4B-XH-A", "PARTTYPE", "B4B-XH-A", "*", "]",
            "[", "DESIGNATOR", "CON_UART", "FOOTPRINT", "CUSTOM_CON", "PARTTYPE", "CONN", "*", "]",
            "[", "DESIGNATOR", "U_MCU1", "FOOTPRINT", "QFN48", "PARTTYPE", "STM32", "*", "]",
            "(", "3V3", "J101-1 J101-3V3 Passive", "U_MCU1-VDD Power", ")",
            "(", "UART_TX", "J101-2 J101-TX Passive", "U_MCU1-PB12 Output", ")",
            "(", "GND", "J101-4 J101-GND Passive", "CON_UART-SHIELD CON-SH Passive", "U_MCU1-VSS Power", ")",
        ]) + "\n"
        net_bytes = net_text.encode("utf-8")
        net_path = self.root / "ctrl.net"
        net_path.write_bytes(net_bytes)

        export_v2 = {
            "schema": "board-export/2",
            "errors": [],
            "project": {"name": "ctrl", "uuid": "proj-001"},
            "capture": {"editorVersion": "4.2.0", "client": True},
            "schematicPages": [
                {"uuid": "pg1", "name": "Power", "parentSchematicUuid": "sch1"},
                {"uuid": "pg2", "name": "IO", "parentSchematicUuid": "sch1"},
            ],
            "protel2": {"name": "ctrl.net", "size": len(net_bytes), "sha256": sha256_bytes(net_bytes), "saved": True},
            "schComponents": [
                {
                    "sheetName": "Power",
                    "designator": "J101",
                    "name": "XH4",
                    "mpn": "B4B-XH-A",
                    "lcsc": "C158012",
                    "footprint": {"name": "JST_XH_B4B-XH-A"},
                    "pins": [
                        {"pinNumber": "1", "pinName": "3V3", "noConnected": False},
                        {"pinNumber": "2", "pinName": "TX", "noConnected": False},
                        {"pinNumber": "3", "pinName": "SPARE", "noConnected": True},
                        {"pinNumber": "4", "pinName": "GND", "noConnected": False},
                    ],
                },
                {
                    "sheetName": "IO",
                    "designator": "CON_UART",
                    "name": "SHIELD_CONN",
                    "footprint": {"name": "CUSTOM_CON"},
                    "pins": [{"pinNumber": "SHIELD", "pinName": "SHIELD", "noConnected": False}],
                },
                {
                    "sheetName": "Power",
                    "designator": "U_MCU1",
                    "name": "STM32",
                    "pins": [
                        {"pinNumber": "VDD", "pinName": "VDD", "noConnected": False},
                        {"pinNumber": "VSS", "pinName": "VSS", "noConnected": False},
                    ],
                },
                {
                    "sheetName": "IO",
                    "designator": "U_MCU1",
                    "name": "STM32",
                    "pins": [{"pinNumber": "PB12", "pinName": "UART_TX", "noConnected": False}],
                },
                {
                    "sheetName": "IO",
                    "designator": "J_DNP1",
                    "name": "B4B-XH-A",
                    "mpn": "B4B-XH-A",
                    "dnp": True,
                    "addIntoBom": False,
                    "pins": [{"pinNumber": "1", "pinName": "NC", "noConnected": True}],
                },
            ],
            "pcbBoards": [
                {
                    "uuid": "pcb1",
                    "name": "MainPCB",
                    "components": [
                        {
                            "designator": "J101",
                            "footprint": {"name": "JST_XH_B4B-XH-A"},
                            "layer": 1,
                            "rotation": 90,
                            "x": 0,
                            "y": 0,
                            "pads": [
                                {"padNumber": "1", "net": "3V3", "x": 0, "y": 147.638},
                                {"padNumber": "2", "net": "UART_TX", "x": 0, "y": 49.213},
                                {"padNumber": "3", "net": "", "x": 0, "y": -49.213},
                                {"padNumber": "4", "net": "GND", "x": 0, "y": -147.638},
                            ],
                        }
                    ],
                },
                {"uuid": "pcb2", "name": "AuxPCB", "components": []},
            ],
        }
        exp_path = self.root / "export.json"
        exp_path.write_bytes(json_bytes(export_v2))

        # Multiple PCBs without pcb_name -> fail closed with AMBIGUOUS_PCB
        with self.assertRaises(ConfirmationRequiredV2) as amb:
            adapter.parse_graph(exp_path, board_id="ctrl", netlist_path=net_path)
        self.assertEqual(amb.exception.issue.code, "AMBIGUOUS_PCB")

        # Specify pcb_name="MainPCB" -> succeeds, discovers J101 (catalog) + CON_UART (heuristic), skips DNP J_DNP1
        art = adapter.load_board(
            exp_path,
            board_id="ctrl",
            catalog=self.catalog,
            netlist_path=net_path,
            pcb_name="MainPCB",
            trace_fn=trace_pin_for_artifact,
        )
        self.assertEqual(set(art.connector_map()), {"J101", "CON_UART"})
        j101 = art.get_connector("J101")
        self.assertTrue(j101.geometry_verified)
        self.assertEqual(j101.rotation_deg, 90)
        self.assertEqual(j101.pin_by_cavity("3").electrical.protocol, "NC")  # type: ignore[union-attr]
        self.assertEqual(j101.pin_by_cavity("2").device_pins, ("U_MCU1.PB12",))  # type: ignore[union-attr]
        self.assertEqual(art.get_connector("CON_UART").pin_by_cavity("SHIELD").electrical.protocol, "SHIELD")  # type: ignore[union-attr]

    def test_kicad_sexpr_adapter_and_role_table(self) -> None:
        sample = """(export (version "E")
          (components
            (comp (ref "J1") (value "XH4") (footprint "Connector_JST:JST_XH_B4B-XH-A")
              (property (name "MPN") (value "B4B-XH-A")))
            (comp (ref "U1") (value "MCU") (footprint "Package_QFP:LQFP-48"))
            (comp (ref "R_DNP") (value "0R") (footprint "R_0402") (dnp))
          )
          (nets
            (net (code "1") (name "/3V3")
              (node (ref "J1") (pin "1") (pinfunction "Pin_1") (pintype "passive"))
              (node (ref "U1") (pin "1") (pinfunction "VDD") (pintype "power_in")))
            (net (code "2") (name "/SUB_TX")
              (node (ref "J1") (pin "2") (pinfunction "Pin_2") (pintype "passive"))
              (node (ref "U1") (pin "12") (pinfunction "TX") (pintype "output")))
            (net (code "3") (name "unconnected-(J1-Pad3)")
              (node (ref "J1") (pin "3") (pinfunction "Pin_3") (pintype "no_connect")))
            (net (code "4") (name "GND")
              (node (ref "J1") (pin "4") (pinfunction "Pin_4") (pintype "passive"))
              (node (ref "U1") (pin "2") (pinfunction "VSS") (pintype "power_in")))
          )
        )"""
        parsed = parse_sexpr(sample)
        self.assertEqual(parsed[0][0], "export")

        kicad_path = self.root / "board.kicad_net"
        kicad_path.write_text(sample, encoding="utf-8")
        role_csv = self.root / "roles.csv"
        role_csv.write_text(
            "connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,expected_device_pin,source\n"
            "J1,2,SUB_TX,UART,UART0,tx,3300,U1.12,kicad-pinout\n",
            encoding="utf-8",
        )

        art = KiCadNetAdapter().load_board(
            kicad_path,
            board_id="kboard",
            catalog=self.catalog,
            role_table=role_csv,
            trace_fn=trace_pin_for_artifact,
        )
        self.assertEqual(art.source_adapter, "kicad")
        self.assertEqual(art.evidence_tier, "eda_verified")
        j1 = art.get_connector("J1")
        self.assertEqual(j1.part_number, "B4B-XH-A")
        self.assertEqual(j1.pin_by_cavity("2").electrical.role, "tx")  # type: ignore[union-attr]
        self.assertEqual(j1.pin_by_cavity("2").device_pins, ("U1.12",))  # type: ignore[union-attr]
        self.assertEqual(j1.pin_by_cavity("3").electrical.protocol, "NC")  # type: ignore[union-attr]

    def test_protel_bom_and_table_only_adapters(self) -> None:
        protel_text = "\n".join([
            "PROTEL NETLIST 2.0",
            "[", "DESIGNATOR", "J_IO1", "FOOTPRINT", "MF_2X2", "PARTTYPE", "CONN", "*", "]",
            "[", "DESIGNATOR", "U2", "FOOTPRINT", "SOIC8", "PARTTYPE", "CAN_XCVR", "*", "]",
            "(", "24V", "J_IO1-1 J_IO1-1 Passive", "U2-VCC Power", ")",
            "(", "CAN_H", "J_IO1-2 J_IO1-2 Passive", "U2-7 Bidir", ")",
            "(", "CAN_L", "J_IO1-3 J_IO1-3 Passive", "U2-6 Bidir", ")",
            "(", "GND", "J_IO1-4 J_IO1-4 Passive", "U2-GND Power", ")",
        ]) + "\n"
        net_file = self.root / "altium.net"
        net_file.write_text(protel_text, encoding="utf-8")
        bom_file = self.root / "bom.csv"
        bom_file.write_text(
            "Designator,MPN,Footprint,Value,Populate\n"
            "J_IO1,43045-0400,Molex_MicroFit3_2x2,MicroFit 2x2,Yes\n"
            "U2,TJA1051,SOIC8,CAN,Yes\n",
            encoding="utf-8",
        )
        art = ProtelBomAdapter().load_board(
            net_file,
            board_id="alt_board",
            catalog=self.catalog,
            bom_path=bom_file,
            trace_fn=trace_pin_for_artifact,
        )
        self.assertEqual(art.source_adapter, "protel-bom")
        self.assertEqual(art.get_connector("J_IO1").part_number, "43045-0400")
        self.assertEqual(art.get_connector("J_IO1").pin_by_cavity("1").electrical.voltage_nom_mv, 24000)  # type: ignore[union-attr]

        # Table-only adapter MUST enforce evidence_tier='table_only'
        tbl_csv = self.root / "pinout.csv"
        tbl_csv.write_text(
            "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
            "proto1,J1,1,5V,PWR,PWR_5V,source,5000,B4B-XH-A,U1.1,manual-sheet\n"
            "proto1,J1,2,GND,GND,GND_SYS,gnd,0,B4B-XH-A,U1.2,manual-sheet\n",
            encoding="utf-8",
        )
        tbl_art = TableOnlyAdapter().load_board(tbl_csv, board_id="proto1", catalog=self.catalog)
        self.assertEqual(tbl_art.source_adapter, "table-only")
        self.assertEqual(tbl_art.evidence_tier, "table_only")
        self.assertEqual(tbl_art.get_connector("J1").evidence_tier, "table_only")
        self.assertFalse(tbl_art.get_connector("J1").geometry_verified)


if __name__ == "__main__":
    unittest.main()
