"""Comprehensive tests for Stage B: ConnectorCatalog, 2D geometry, multi-EDA adapters, CAS workspace and net tracer."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.snapshot import ROOT

from harness_v2 import (
    ConfirmationRequiredV2,
    json_bytes,
    sha256_bytes,
)
from harness_v2.adapters import (
    JlcedaV2Adapter,
    KiCadNetAdapter,
    ProtelBomAdapter,
    TableOnlyAdapter,
    discover_connectors,
    parse_sexpr,
)
from harness_v2.catalog import (
    ConnectorCatalog,
    mil_to_um,
    resolve_visual_position,
    transform_local_to_board,
    verify_pcb_pad_geometry,
)
from harness_v2.evidence import (
    import_continuity_receipt,
    load_workspace_manifest,
    trace_connector_pin,
    trace_pin_for_artifact,
    verify_board_against_pintable,
    workspace_continuity_status,
)


class CatalogAndGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ConnectorCatalog.builtin()

    def test_builtin_catalog_lookup_aliases_and_mating_checks(self) -> None:
        # Built-in families: JST XH, JST PH, Molex Micro-Fit 3.0, IDC, Generic headers
        b4b = self.catalog.lookup("B4B-XH-A")
        self.assertIsNotNone(b4b)
        self.assertEqual(self.catalog.lookup("C158012"), b4b)
        self.assertEqual(self.catalog.lookup("JST_XH_B4B-XH-A"), b4b)
        self.assertIsNotNone(self.catalog.lookup("B10B-PH-K-S"))
        self.assertIsNotNone(self.catalog.lookup("MicroFit-2x4"))
        self.assertIsNotNone(self.catalog.lookup("DC3-40P"))
        self.assertIsNotNone(self.catalog.lookup("HDR-1X4"))
        self.assertIsNotNone(self.catalog.lookup("HDR-2X10"))

        self.assertTrue(self.catalog.check_mating("B4B-XH-A", "XHP-4").compatible)
        self.assertTrue(self.catalog.check_mating("B6B-PH-K-S", "PHR-6").compatible)
        self.assertTrue(self.catalog.check_mating("43045-0800", "43025-0800").compatible)
        self.assertTrue(self.catalog.check_mating("DC3-20P", "FC-20P").compatible)

        # Incompatible mating pairs
        self.assertFalse(self.catalog.check_mating("B4B-XH-A", "XHP-6").compatible)
        self.assertFalse(self.catalog.check_mating("B4B-XH-A", "PHR-4").compatible)
        self.assertFalse(self.catalog.check_mating("B4B-XH-A", "B4B-XH-A").compatible)

    def test_custom_json_catalog_merge_with_alphanumeric_grid(self) -> None:
        custom = {
            "schema": "connector-catalog/1",
            "connectors": [
                {
                    "part_number": "GRID-2X2-SHD",
                    "manufacturer": "Acme",
                    "series": "HDGRID",
                    "gender": "header",
                    "mounting": "smd_vertical",
                    "pitch_um": 2000,
                    "rows": 2,
                    "circuits": 4,
                    "lcsc_part": "C999001",
                    "footprint_aliases": ["ACME_GRID_2X2"],
                    "keying": {
                        "keying_code": "HD-KEY-A",
                        "key_feature": "latch_top",
                        "polarized": True,
                        "anti_reverse": True,
                        "mating_series": ["HDGRID"],
                    },
                    "cavities": [
                        {"cavity_id": "A1", "default_pad": "A1", "row": 1, "col": 1, "x_um": -1000, "y_um": 1000},
                        {"cavity_id": "A2", "default_pad": "A2", "row": 1, "col": 2, "x_um": 1000, "y_um": 1000},
                        {"cavity_id": "B1", "default_pad": "B1", "row": 2, "col": 1, "x_um": -1000, "y_um": -1000},
                        {"cavity_id": "B2", "default_pad": "B2", "row": 2, "col": 2, "x_um": 1000, "y_um": -1000},
                        {"cavity_id": "SHIELD", "default_pad": "SH", "row": 1, "col": 3, "x_um": 0, "y_um": 0, "mechanical_only": True},
                    ],
                }
            ],
        }
        merged = self.catalog.merge_json_dict(custom, "custom.json")
        spec = merged.lookup("C999001")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.part_number, "GRID-2X2-SHD")

        # Verify mating_face vs wire_side mirror on grid A1..B2
        mating = resolve_visual_position(spec, face="mating_face", key_orientation="latch_top", reference_edge="left", row=1, position=1)
        wire = resolve_visual_position(spec, face="wire_side", key_orientation="latch_top", reference_edge="left", row=1, position=1)
        self.assertTrue(mating.resolved and wire.resolved)
        self.assertEqual(mating.cavity_id, "A1")
        self.assertEqual(wire.cavity_id, "A2")

    def test_2d_rigid_body_pcb_geometry_rotations_bottom_mirror_and_symmetric_warning(self) -> None:
        xh4 = self.catalog.lookup("B4B-XH-A")
        assert xh4 is not None

        # Top + 0°, 90°, 180°, 270° and bottom + 0°, 90° with arbitrary board translation
        for layer in ("top", "bottom"):
            for rot in (0, 90, 180, 270):
                with self.subTest(layer=layer, rot=rot):
                    pads = {
                        c.default_pad: transform_local_to_board(
                            c.x_um, c.y_um, origin_x_um=15000, origin_y_um=-8200, rotation_deg=rot, layer=layer
                        )
                        for c in xh4.cavities
                    }
                    check = verify_pcb_pad_geometry(xh4, pads, layer=layer, rotation_deg=rot, tolerance_um=50)
                    self.assertTrue(check.ok, check.detail)
                    self.assertFalse(check.ambiguous_orientation)
                    self.assertEqual(check.max_error_um, 0)
                    self.assertEqual(check.inferred_origin_um, (15000, -8200))

        # Perturb one pad beyond tolerance -> must fail
        bad_pads = {c.default_pad: (c.x_um, c.y_um) for c in xh4.cavities}
        bad_pads["2"] = (bad_pads["2"][0], bad_pads["2"][1] + 500)
        self.assertFalse(verify_pcb_pad_geometry(xh4, bad_pads, tolerance_um=100).ok)

        # Verify against real repo M1 mainA export coordinates (converted from mil to um)
        main_export = json.loads((ROOT / "exports/mainA/export.json").read_bytes())
        j1_pcb = next(c for c in main_export["pcbComponents"] if c["designator"] == "J1")
        real_pads = {p["padNumber"]: (mil_to_um(p["x"]), mil_to_um(p["y"])) for p in j1_pcb["pads"]}
        real_check = verify_pcb_pad_geometry(xh4, real_pads, layer="top", rotation_deg=0, tolerance_um=50)
        self.assertTrue(real_check.ok, real_check.detail)

        # Unshrouded symmetric pin header MUST flag ambiguous_orientation
        hdr = self.catalog.lookup("HDR-1X4")
        assert hdr is not None
        hdr_pads = {c.default_pad: (c.x_um, c.y_um) for c in hdr.cavities}
        hdr_check = verify_pcb_pad_geometry(hdr, hdr_pads, layer="top", rotation_deg=0)
        self.assertTrue(hdr_check.ok)
        self.assertTrue(hdr_check.ambiguous_orientation)

    def test_four_views_and_four_reference_edges_and_unkeyed_block(self) -> None:
        xh4 = self.catalog.lookup("B4B-XH-A")
        ph4 = self.catalog.lookup("PHR-4")
        mf8 = self.catalog.lookup("43045-0800")
        hdr = self.catalog.lookup("HDR-1X4")
        assert xh4 and ph4 and mf8 and hdr

        # JST XH4: mounting_surface boss_right left -> 4,3,2,1; right -> 1,2,3,4
        r_left = resolve_visual_position(xh4, face="mounting_surface", key_orientation="boss_right", reference_edge="left", position=1)
        r_right = resolve_visual_position(xh4, face="mounting_surface", key_orientation="boss_right", reference_edge="right", position=1)
        r_solder = resolve_visual_position(xh4, face="solder_side", key_orientation="boss_left", reference_edge="left", position=1)
        self.assertEqual((r_left.cavity_id, r_right.cavity_id, r_solder.cavity_id), ("4", "1", "1"))

        # JST PH4: latch_top reverses left-to-right between mating_face and wire_side
        ph_mating = resolve_visual_position(ph4, face="mating_face", key_orientation="latch_top", reference_edge="left", position=1)
        ph_wire = resolve_visual_position(ph4, face="wire_side", key_orientation="latch_top", reference_edge="left", position=1)
        self.assertEqual(ph_mating.cavity_order, ("4", "3", "2", "1"))
        self.assertEqual(ph_wire.cavity_order, ("1", "2", "3", "4"))

        # Molex Micro-Fit 2x4: dual-row top/bottom reference edges
        mf_top_left = resolve_visual_position(mf8, face="mating_face", key_orientation="latch_top", reference_edge="left", row=1, position=1)
        mf_bot_left = resolve_visual_position(mf8, face="mating_face", key_orientation="latch_top", reference_edge="left", row=2, position=1)
        mf_from_top = resolve_visual_position(mf8, face="mating_face", key_orientation="latch_top", reference_edge="top", row=1, position=1)
        self.assertEqual(mf_top_left.cavity_id, "5")
        self.assertEqual(mf_bot_left.cavity_id, "1")
        self.assertEqual(mf_from_top.cavity_id, "5")

        # Symmetric unkeyed header MUST refuse visual resolution and flag ambiguous_orientation
        sym = resolve_visual_position(hdr, face="mounting_surface", key_orientation="boss_right", reference_edge="left", position=1)
        self.assertFalse(sym.resolved)
        self.assertTrue(sym.ambiguous_orientation)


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


class WorkspaceAndTracerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-ws-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = ConnectorCatalog.builtin()

    def test_net_tracer_crosses_series_passives_bypasses_shunts_and_detects_conflicts(self) -> None:
        # Circuit:
        #   J1.1 (3V3_EXT) -- FB1 (ferrite) -- 3V3_SYS -- U1.1, C1 (decouple to GND), TP1, R_PU (10k to MCU_TX)
        #   J1.2 (CONN_TX) -- R1 (22R series) -- MCU_TX -- U1.3, R_PU (10k to 3V3_SYS), R_DNP (DNP to U2.9)
        #   J1.2 (CONN_TX) also has TVS D1 to GND
        net_text = "\n".join([
            "PROTEL NETLIST 2.0",
            "[", "DESIGNATOR", "J1", "FOOTPRINT", "JST_XH_B4B-XH-A", "PARTTYPE", "B4B-XH-A", "*", "]",
            "[", "DESIGNATOR", "U1", "FOOTPRINT", "QFN32", "PARTTYPE", "MCU", "*", "]",
            "[", "DESIGNATOR", "U2", "FOOTPRINT", "SOIC8", "PARTTYPE", "DBG", "*", "]",
            "[", "DESIGNATOR", "R1", "FOOTPRINT", "R0402", "PARTTYPE", "22R", "*", "]",
            "[", "DESIGNATOR", "R_PU", "FOOTPRINT", "R0402", "PARTTYPE", "10k", "*", "]",
            "[", "DESIGNATOR", "R_DNP", "FOOTPRINT", "R0402", "PARTTYPE", "0R", "*", "]",
            "[", "DESIGNATOR", "FB1", "FOOTPRINT", "L0603", "PARTTYPE", "600R@100MHz", "*", "]",
            "[", "DESIGNATOR", "C1", "FOOTPRINT", "C0402", "PARTTYPE", "100nF", "*", "]",
            "[", "DESIGNATOR", "D1", "FOOTPRINT", "SOD323", "PARTTYPE", "PESD3V3", "*", "]",
            "[", "DESIGNATOR", "TP1", "FOOTPRINT", "TP1MM", "PARTTYPE", "TP", "*", "]",
            "(", "3V3_EXT", "J1-1 J1-1 Passive", "FB1-1 FB1-1 Passive", ")",
            "(", "3V3_SYS", "FB1-2 FB1-2 Passive", "U1-1 U1-VDD Power", "C1-1 C1-1 Passive", "TP1-1 TP1-1 Passive", "R_PU-1 R_PU-1 Passive", ")",
            "(", "CONN_TX", "J1-2 J1-2 Passive", "R1-1 R1-1 Passive", "D1-1 D1-1 Passive", ")",
            "(", "MCU_TX", "R1-2 R1-2 Passive", "U1-3 U1-TX Output", "R_PU-2 R_PU-2 Passive", "R_DNP-1 R_DNP-1 Passive", ")",
            "(", "DBG_NET", "R_DNP-2 R_DNP-2 Passive", "U2-9 U2-RX Input", ")",
            "(", "GND", "J1-4 J1-4 Passive", "U1-2 U1-GND Power", "C1-2 C1-2 Passive", "D1-2 D1-2 Passive", ")",
        ]) + "\n"
        net_path = self.root / "series.net"
        net_path.write_text(net_text, encoding="utf-8")
        bom_path = self.root / "series_bom.csv"
        bom_path.write_text(
            "Designator,MPN,Value,DNP\n"
            "J1,B4B-XH-A,XH4,No\n"
            "R1,RC0402-22R,22R,No\n"
            "R_PU,RC0402-10K,10k,No\n"
            "R_DNP,RC0402-0R,0R,Yes\n"
            "FB1,BLM18,600R,No\n"
            "D1,PESD3V3L1BA,TVS,No\n",
            encoding="utf-8",
        )
        graph = ProtelBomAdapter().parse_graph(net_path, board_id="sboard", bom_path=bom_path)

        # Trace J1.2: crosses R1 to reach U1.3; bypasses D1, R_PU and DNP R_DNP (must NOT reach U2.9 or U1.1!)
        t_tx = trace_connector_pin(graph, "J1", "2")
        self.assertEqual(t_tx.device_pins, ("U1.3",))
        self.assertEqual(t_tx.series_components, ("R1",))
        self.assertIn("D1", t_tx.bypassed_components)
        self.assertIn("R_PU", t_tx.bypassed_components)
        self.assertIn("R_DNP(DNP)", t_tx.bypassed_components)

        # Trace J1.1: crosses FB1 to reach U1.1; bypasses C1, TP1 and pull-up R_PU (must NOT leak into MCU_TX!)
        t_pwr = trace_connector_pin(graph, "J1", "1")
        self.assertEqual(t_pwr.device_pins, ("U1.1",))
        self.assertEqual(t_pwr.series_components, ("FB1",))
        self.assertIn("C1", t_pwr.bypassed_components)
        self.assertIn("TP1", t_pwr.bypassed_components)
        self.assertIn("R_PU", t_pwr.bypassed_components)

        # 3-way conflict detection: matching role table passes, conflicting role table raises TOPOLOGY_CONFLICT
        art = ProtelBomAdapter().load_board(net_path, board_id="sboard", catalog=self.catalog, bom_path=bom_path, trace_fn=trace_pin_for_artifact)
        verify_board_against_pintable(art, {"by_pin": {"J1.2": {"expected_net": "CONN_TX", "expected_device_pin": "U1.3"}}})
        with self.assertRaises(ConfirmationRequiredV2) as conflict:
            verify_board_against_pintable(art, {"by_pin": {"J1.2": {"expected_net": "CONN_TX", "expected_device_pin": "U1.4"}}})
        self.assertEqual(conflict.exception.issue.code, "TOPOLOGY_CONFLICT")

    def test_incremental_cas_workspace_reuse_tamper_detection_and_continuity_import(self) -> None:
        ws_dir = self.root / "ws"
        ws_dir.mkdir()
        cache_dir = self.root / "cas_cache"
        trust_dir = self.root / "trust_store"

        # Board A (Protel+BOM), Board B (table-only)
        (ws_dir / "boardA.net").write_text(
            "PROTEL NETLIST 2.0\n"
            "[\nDESIGNATOR\nJ1\nFOOTPRINT\nJST_XH_B4B-XH-A\nPARTTYPE\nB4B-XH-A\n*\n]\n"
            "[\nDESIGNATOR\nU1\nFOOTPRINT\nSOP4\nPARTTYPE\nMCU\n*\n]\n"
            "(\n3V3\nJ1-1 J1-1 Passive\nU1-1 U1-VDD Power\n)\n"
            "(\nMAIN_TX\nJ1-2 J1-2 Passive\nU1-3 U1-TX Output\n)\n"
            "(\nMAIN_RX\nJ1-3 J1-3 Passive\nU1-4 U1-RX Input\n)\n"
            "(\nGND\nJ1-4 J1-4 Passive\nU1-2 U1-GND Power\n)\n",
            encoding="utf-8",
        )
        (ws_dir / "boardB.csv").write_text(
            "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
            "subB0,J1,1,3V3,PWR,PWR_3V3,sink,3300,B4B-XH-A,U1.1,spec-v1\n"
            "subB0,J1,2,SUB_RX,UART,UART0,rx,3300,B4B-XH-A,U1.4,spec-v1\n"
            "subB0,J1,3,SUB_TX,UART,UART0,tx,3300,B4B-XH-A,U1.3,spec-v1\n"
            "subB0,J1,4,GND,GND,GND_SYS,gnd,0,B4B-XH-A,U1.2,spec-v1\n",
            encoding="utf-8",
        )
        (ws_dir / "H01.json").write_bytes(
            json_bytes(
                {
                    "schema": "harness-inventory/1",
                    "harness_id": "H01",
                    "a_board": "mainA",
                    "housing": "XHP-4",
                    "source": "bench-stock",
                    "wires": [
                        {"wire_id": "H01-W1", "a_cavity": 1, "b_cavity": 1},
                        {"wire_id": "H01-W2", "a_cavity": 2, "b_cavity": 2},
                        {"wire_id": "H01-W3", "a_cavity": 3, "b_cavity": 3},
                        {"wire_id": "H01-W4", "a_cavity": 4, "b_cavity": 4},
                    ],
                }
            )
        )
        manifest = {
            "schema": "harness-workspace/2",
            "workspace_id": "inc-demo",
            "protected_signals": ["PWR", "GND"],
            "boards": [
                {"board_id": "mainA", "family": "main", "revision": "A", "role": "host", "adapter": "protel-bom", "source": "boardA.net"},
                {"board_id": "subB0", "family": "subB", "revision": "B0", "role": "daughter", "adapter": "table-only", "source": "boardB.csv"},
            ],
            "harnesses": ["H01.json"],
        }
        mpath = ws_dir / "workspace.json"
        mpath.write_bytes(json_bytes(manifest))

        # 1st load: both cache misses
        res1 = load_workspace_manifest(mpath, cache_dir=cache_dir, trust_root=trust_dir)
        self.assertEqual(res1.cache_hits, ())
        self.assertEqual(res1.cache_misses, ("mainA", "subB0"))
        self.assertEqual(res1.workspace.evidence_tier, "mixed")
        self.assertEqual(workspace_continuity_status(res1.workspace), "unmeasured")

        # 2nd load unchanged: both cache hits!
        res2 = load_workspace_manifest(mpath, cache_dir=cache_dir, trust_root=trust_dir)
        self.assertEqual(res2.cache_hits, ("mainA", "subB0"))
        self.assertEqual(res2.cache_misses, ())
        self.assertEqual(res2.workspace.snapshot_id, res1.workspace.snapshot_id)

        # Modify ONLY boardB.csv -> mainA stays HIT, only subB0 MISSES!
        (ws_dir / "boardB.csv").write_text(
            "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
            "subB0,J1,1,3V3,PWR,PWR_3V3,sink,3300,B4B-XH-A,U1.1,spec-v2\n"
            "subB0,J1,2,SUB_TX,UART,UART0,tx,3300,B4B-XH-A,U1.3,spec-v2\n"
            "subB0,J1,3,SUB_RX,UART,UART0,rx,3300,B4B-XH-A,U1.4,spec-v2\n"
            "subB0,J1,4,GND,GND,GND_SYS,gnd,0,B4B-XH-A,U1.2,spec-v2\n",
            encoding="utf-8",
        )
        res3 = load_workspace_manifest(mpath, cache_dir=cache_dir, trust_root=trust_dir)
        self.assertEqual(res3.cache_hits, ("mainA",))
        self.assertEqual(res3.cache_misses, ("subB0",))
        self.assertNotEqual(res3.workspace.snapshot_id, res1.workspace.snapshot_id)

        # Continuity receipt import: partial -> measured -> faulty
        ws = res3.workspace
        partial_receipt = {
            "schema": "continuity-receipt/1",
            "measurement_id": "M-01",
            "harness_id": "H01",
            "measured_at": "2026-12-05T15:00:00+08:00",
            "operator": "eng1",
            "instrument": "Fluke 17B+",
            "pairs": [
                {"end_a": "A", "cavity_a": "1", "end_b": "B", "cavity_b": "1", "passed": True, "resistance_mohm": 95},
                {"end_a": "A", "cavity_a": "4", "end_b": "B", "cavity_b": "4", "passed": True, "resistance_mohm": 102},
            ],
        }
        ws_partial = import_continuity_receipt(ws, partial_receipt)
        self.assertEqual(ws_partial.get_harness("H01").continuity_tier, "partial")
        self.assertEqual(workspace_continuity_status(ws_partial, "H01"), "partial")

        full_receipt = {
            **partial_receipt,
            "measurement_id": "M-02",
            "pairs": [
                {"end_a": "A", "cavity_a": str(i), "end_b": "B", "cavity_b": str(i), "passed": True, "resistance_mohm": 110}
                for i in (1, 2, 3, 4)
            ],
        }
        ws_measured = import_continuity_receipt(ws_partial, full_receipt)
        self.assertEqual(ws_measured.get_harness("H01").continuity_tier, "measured")
        self.assertEqual(workspace_continuity_status(ws_measured), "measured")

        short_receipt = {
            **partial_receipt,
            "measurement_id": "M-03",
            "pairs": [
                {"end_a": "A", "cavity_a": "1", "end_b": "B", "cavity_b": "1", "passed": True, "resistance_mohm": 110},
                {"end_a": "A", "cavity_a": "2", "end_b": "B", "cavity_b": "3", "passed": True, "resistance_mohm": 80},
            ],
        }
        ws_fault = import_continuity_receipt(ws, short_receipt)
        self.assertEqual(ws_fault.get_harness("H01").continuity_tier, "failed")
        self.assertFalse(ws_fault.continuity_measurements[-1].all_passed)
        self.assertTrue(ws_fault.continuity_measurements[-1].short_faults)

        # Tamper cached artifact file -> trust anchor check MUST fail closed!
        main_art_id = res3.artifact_ids["mainA"]
        art_file = cache_dir / "artifacts" / f"{main_art_id}.json"
        art_file.write_bytes(art_file.read_bytes() + b"\n")
        with self.assertRaises(ConfirmationRequiredV2) as tampered:
            load_workspace_manifest(mpath, cache_dir=cache_dir, trust_root=trust_dir)
        self.assertEqual(tampered.exception.issue.code, "UNAPPROVED_ARTIFACT")


if __name__ == "__main__":
    unittest.main()
