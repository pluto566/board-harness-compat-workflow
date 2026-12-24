"""Offline regression tests for real EDA board validation, SimpleFOCShield v4 (MIT), SH1.0 catalog, and tracer boundaries."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness import ConfirmationRequiredV2, json_bytes, sha256_bytes
from harness.adapters import JlcedaV2Adapter, KiCadNetAdapter, discover_connectors
from harness.catalog import ConnectorCatalog, resolve_visual_position
from harness.evidence import load_workspace_manifest, trace_connector_pin, trace_pin_for_artifact
from harness.order_flow import build_clarification_checklist
from harness.recheck import recheck_v2, write_candidate_v2
from harness.solver import solve_v2

ROOT = Path(__file__).resolve().parents[1]
SIMPLEFOC_DIR = ROOT / "evidence" / "boards" / "simplefoc_shield_v4"


class SimpleFocRealEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ConnectorCatalog.builtin()
        cls.adapter = JlcedaV2Adapter()

    def test_simplefoc_v4_export_parsing_catalog_geometry_and_tracer(self) -> None:
        export_dir = SIMPLEFOC_DIR / "export"
        graph = self.adapter.parse_graph(export_dir, board_id="simplefoc_v4")
        self.assertEqual(len(graph.components), 51)
        self.assertEqual(len(graph.nets), 60)

        conns = discover_connectors(graph, self.catalog)
        by_ref = {c.designator: c for c in conns}
        self.assertEqual(set(by_ref), {"CN1", "CN2"})
        self.assertEqual(by_ref["CN1"].part_number, "SM06B-SRSS-TB")
        self.assertEqual(by_ref["CN2"].part_number, "SM04B-SRSS-TB")

        artifact = self.adapter.load_board(
            export_dir,
            board_id="simplefoc_v4",
            catalog=self.catalog,
            role_table=SIMPLEFOC_DIR / "roles.csv",
            selected_connectors={"CN1", "CN2"},
            trace_fn=trace_pin_for_artifact,
        )
        cn1 = artifact.get_connector("CN1")
        cn2 = artifact.get_connector("CN2")
        self.assertTrue(cn1.geometry_verified)
        self.assertTrue(cn2.geometry_verified)
        # Mechanical mounting tabs (pads 5-6 on CN2, 7-8 on CN1) are excluded from electrical cavities.
        self.assertEqual(len(cn1.pins), 6)
        self.assertEqual(len(cn2.pins), 4)
        self.assertEqual(cn2.pin_by_cavity("3").electrical.protocol, "I2C")  # type: ignore[union-attr]
        self.assertEqual(cn2.pin_by_cavity("3").electrical.role, "sda")  # type: ignore[union-attr]

        # PULL_SDA (4.7kOhm, R0603) must be bypassed rather than reported as a terminal IC pin.
        tr_sda = trace_connector_pin(graph, "CN2", "3")
        self.assertIn("PULL_SDA", tr_sda.bypassed_components)
        self.assertNotIn("PULL_SDA.1", tr_sda.device_pins)

    def test_simplefoc_v4_qwiic_end_to_end_pass_repin_and_unsat(self) -> None:
        ws = load_workspace_manifest(SIMPLEFOC_DIR / "workspace.json").workspace
        self.assertEqual(ws.evidence_tier, "mixed")
        self.assertEqual(ws.get_board("simplefoc_v4").evidence_tier, "eda_verified")

        with TemporaryDirectory(prefix="simplefoc-e2e-") as tmp:
            tmp_dir = Path(tmp)
            for case_file, expected_verdict, expected_moves in (
                ("case_qwiic_reuse.json", "PASS", 0),
                ("case_qwiic_repin.json", "REPIN", 2),
                ("case_qwiic_unsat.json", "UNSAT", None),
            ):
                with self.subTest(case_file=case_file):
                    state = json.loads((SIMPLEFOC_DIR / case_file).read_bytes())
                    order, checklist, _ = build_clarification_checklist(state, ws, order_id=state["order_id"])
                    self.assertTrue(checklist.is_complete)
                    assert order is not None
                    result = solve_v2(ws, order)
                    self.assertEqual(result.verdict, expected_verdict)
                    cand_path = None
                    written_sha = None
                    if result.primary_solution is not None:
                        self.assertEqual(result.primary_solution.moved_terminals, expected_moves)
                        cand_path = tmp_dir / f"{state['order_id']}.json"
                        written_sha = write_candidate_v2(cand_path, result.primary_solution.candidate)
                    proof = recheck_v2(ws, order, cand_path, result, written_digest=written_sha, raise_on_fail=False)
                    self.assertTrue(proof.passed, proof.detail)


class RealBoardRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="real-eda-reg-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = ConnectorCatalog.builtin()
        self.adapter = JlcedaV2Adapter()

    def test_sh10_catalog_series_aliases_mating_and_views(self) -> None:
        for n in range(2, 11):
            hdr = self.catalog.lookup(f"SM{n:02d}B-SRSS-TB")
            hsg = self.catalog.lookup(f"SHR-{n:02d}V-S-B")
            self.assertIsNotNone(hdr)
            self.assertIsNotNone(hsg)
            assert hdr and hsg
            self.assertEqual(hdr.pitch_um, 1000)
            self.assertEqual(hdr.circuits, n)
            self.assertTrue(self.catalog.check_mating(hdr.part_number, hsg.part_number).compatible)

        # Real JLCEDA / LCSC / RoHS suffix aliases observed across SimpleFOC / Moonpilot / F405
        sm4 = self.catalog.lookup("SM04B-SRSS-TB(LF)(SN)(P)")
        self.assertIsNotNone(sm4)
        assert sm4 is not None
        self.assertEqual(self.catalog.lookup("C28867426"), sm4)
        self.assertEqual(self.catalog.lookup("C7430446"), sm4)
        self.assertEqual(self.catalog.lookup("CONN-SMD_4P-P1.00_MEGASTAR_ZX-SH1.0-4PWT"), sm4)
        self.assertEqual(self.catalog.lookup("CONN-SMD_SM06B-SRSS-TB-LF-SN"), self.catalog.lookup("SM06B-SRSS-TB"))

        # View orientation check (pin 1 on left at mounting_surface/latch_top)
        v_mount = resolve_visual_position(sm4, face="mounting_surface", key_orientation="latch_top", reference_edge="left", position=1)
        v_solder = resolve_visual_position(sm4, face="solder_side", key_orientation="latch_top", reference_edge="left", position=1)
        self.assertEqual(v_mount.cavity_id, "1")
        self.assertEqual(v_solder.cavity_id, "4")

    def test_multiboard_scoping_anonymous_nets_and_pcb_only_mounting_holes(self) -> None:
        # Simulates 2-board export with duplicate designators (U12, C1) across boards,
        # anonymous $4N249 vs NETC1_1 net renaming, PCB-only duplicate M2 mounting holes (J3),
        # and bottom-layer JLCEDA rotation convention.
        net_b1 = "\n".join([
            "PROTEL NETLIST 2.0",
            "[", "DESIGNATOR", "U12", "FOOTPRINT", "CONN-SMD_4P-P1.00_MEGASTAR_ZX-SH1.0-4PWT", "PARTTYPE", "ZX-SH1.0-4PWT", "*", "]",
            "[", "DESIGNATOR", "1", "FOOTPRINT", "TP", "PARTTYPE", "Test-Point", "*", "]",
            "(", "+5V", "U12-1 U12-1 Passive", "1-1 1-1 Passive", ")",
            "(", "$3N111", "U12-2 U12-2 Passive", "1-2 1-2 Passive", ")",
        ]) + "\n"
        net_path = self.root / "b1.net"
        net_bytes = net_b1.encode("utf-8")
        net_path.write_bytes(net_bytes)

        sch_b1 = json.dumps({
            "components": {
                "k1": {"props": {"Designator": "U12"}, "pinInfoMap": {"1": {"number": "1", "net": "+5V"}, "2": {"number": "2", "net": "$3N111"}}},
                "k2": {"props": {"Designator": "1"}, "pinInfoMap": {"1": {"number": "1", "net": "+5V"}, "2": {"number": "2", "net": "$3N111"}}},
            }
        })
        sch_b2 = json.dumps({
            "components": {
                "k1": {"props": {"Designator": "U12"}, "pinInfoMap": {"1": {"number": "1", "net": "GND"}}},
            }
        })
        export_doc = {
            "schema": "board-export/2",
            "errors": [],
            "schematicPages": [
                {"uuid": "pg_b1", "name": "B1", "parentSchematicUuid": "sch_b1"},
                {"uuid": "pg_b2", "name": "B2", "parentSchematicUuid": "sch_b2"},
            ],
            "capture": {
                "editorVersion": "4.1.126",
                "boards": [
                    {"uuid": "brd1", "schematicUuid": "sch_b1", "pcbUuid": "pcb_b1"},
                    {"uuid": "brd2", "schematicUuid": "sch_b2", "pcbUuid": "pcb_b2"},
                ],
            },
            "protel2": {"name": "b1.net", "size": len(net_bytes), "sha256": sha256_bytes(net_bytes), "schematicUuid": "sch_b1"},
            "schComponents": [
                {
                    "schematicUuid": "sch_b1", "sheetUuid": "pg_b1", "sheetName": "B1",
                    "designator": "U12", "mpn": "ZX-SH1.0-4PWT", "lcsc": "C7430446",
                    "footprint": {"name": "CONN-SMD_4P-P1.00_MEGASTAR_ZX-SH1.0-4PWT"},
                    "pins": [{"pinNumber": "1"}, {"pinNumber": "2"}, {"pinNumber": "3"}, {"pinNumber": "4"}, {"pinNumber": "5"}, {"pinNumber": "6"}],
                },
                {
                    "schematicUuid": "sch_b1", "sheetUuid": "pg_b1", "sheetName": "B1",
                    "designator": "1", "name": "Test-Point", "footprint": {"name": "TP"},
                    "pins": [{"pinNumber": "1"}, {"pinNumber": "2"}],
                },
                {
                    "schematicUuid": "sch_b2", "sheetUuid": "pg_b2", "sheetName": "B2",
                    "designator": "U12", "name": "OtherIC", "footprint": {"name": "SOIC8"},
                    "pins": [{"pinNumber": "1"}, {"pinNumber": "2"}],
                },
            ],
            "pcbBoards": [
                {
                    "uuid": "pcb_b1", "name": "PCB_B1", "schematicUuid": "sch_b1", "schNetlistJson": sch_b1,
                    "components": [
                        {
                            "designator": "U12", "footprint": {"name": "CONN-SMD_4P-P1.00_MEGASTAR_ZX-SH1.0-4PWT"},
                            "layer": 2, "rotation": 0, "x": 0, "y": 0,
                            "pads": [
                                {"padNumber": "1", "net": "+5V", "x": -59.055, "y": 0},
                                {"padNumber": "2", "net": "NETC1_1", "x": -19.685, "y": 0},
                                {"padNumber": "3", "net": "", "x": 19.685, "y": 0},
                                {"padNumber": "4", "net": "", "x": 59.055, "y": 0},
                                {"padNumber": "5", "net": "", "x": -102.362, "y": 133.858},
                                {"padNumber": "6", "net": "", "x": 102.362, "y": 133.858},
                            ],
                        },
                        {"designator": "1", "footprint": {"name": "TP"}, "layer": 1, "rotation": 0, "x": 0, "y": 0,
                         "pads": [{"padNumber": "1", "net": "+5V"}, {"padNumber": "2", "net": "NETC1_1"}]},
                        {"designator": "J3", "footprint": {"name": "M2孔位"}, "layer": 1, "rotation": 0, "x": 0, "y": 0,
                         "pads": [{"padNumber": "1", "net": "GND"}]},
                        {"designator": "J3", "footprint": {"name": "M2孔位"}, "layer": 1, "rotation": 0, "x": 100, "y": 0,
                         "pads": [{"padNumber": "1", "net": "GND"}]},
                    ],
                },
                {
                    "uuid": "pcb_b2", "name": "PCB_B2", "schematicUuid": "sch_b2", "schNetlistJson": sch_b2,
                    "components": [{"designator": "U12", "footprint": {"name": "SOIC8"}, "layer": 1, "rotation": 0, "x": 0, "y": 0, "pads": [{"padNumber": "1", "net": "GND"}]}],
                },
            ],
        }
        exp_path = self.root / "export.json"
        exp_path.write_bytes(json_bytes(export_doc))

        art = self.adapter.load_board(exp_path, board_id="b1", catalog=self.catalog, pcb_name="PCB_B1", netlist_path=net_path)
        self.assertEqual(set(art.connector_map()), {"U12"})
        u12 = art.get_connector("U12")
        self.assertTrue(u12.geometry_verified)
        self.assertEqual(u12.rotation_deg, 180)
        self.assertEqual(u12.pin_by_cavity("1").electrical.voltage_nom_mv, 5000)  # type: ignore[union-attr]

        # Real named net mismatch MUST still fail closed with NET_MISMATCH!
        bad_doc = json.loads(json_bytes(export_doc))
        bad_doc["pcbBoards"][0]["components"][0]["pads"][0]["net"] = "VCC_WRONG"
        bad_path = self.root / "bad_export.json"
        bad_path.write_bytes(json_bytes(bad_doc))
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            self.adapter.parse_graph(bad_path, board_id="b1", pcb_name="PCB_B1", netlist_path=net_path)
        self.assertEqual(ctx.exception.issue.code, "NET_MISMATCH")

    def test_tracer_blocks_opto_mosfet_esd_pullup_islands_and_led_misnamed_l(self) -> None:
        kicad_text = """(export (version "E")
          (components
            (comp (ref "J1") (value "CONN") (footprint "B4B-PH-K-S"))
            (comp (ref "R1") (value "22R") (footprint "R0603"))
            (comp (ref "R4") (value "4.7K/0805") (footprint "R0603"))
            (comp (ref "R5") (value "4.7K/0805") (footprint "R0603"))
            (comp (ref "R_NI") (value "NI") (footprint "R0603"))
            (comp (ref "F1") (value "PTC") (footprint "F1812"))
            (comp (ref "L1") (value "NCD0603G1") (footprint "LED0603_S"))
            (comp (ref "DR1") (value "SMBJ18CA") (footprint "SMB"))
            (comp (ref "U7") (value "TLP291-4") (footprint "SOP16"))
            (comp (ref "Q1") (value "AO3401") (footprint "SOT23"))
          )
          (nets
            (net (code "1") (name "SIG_IN")
              (node (ref "J1") (pin "1")) (node (ref "R1") (pin "1"))
              (node (ref "DR1") (pin "1")) (node (ref "L1") (pin "1")))
            (net (code "2") (name "OPTO_IN")
              (node (ref "R1") (pin "2")) (node (ref "U7") (pin "1")))
            (net (code "3") (name "OPTO_OUT")
              (node (ref "U7") (pin "16")) (node (ref "Q1") (pin "1")))
            (net (code "4") (name "I2C_SCL")
              (node (ref "J1") (pin "2")) (node (ref "R4") (pin "1")) (node (ref "U7") (pin "2")))
            (net (code "5") (name "$1N176")
              (node (ref "R4") (pin "2")) (node (ref "R5") (pin "2")))
            (net (code "6") (name "I2C_SDA")
              (node (ref "J1") (pin "3")) (node (ref "R5") (pin "1")) (node (ref "U7") (pin "3")))
            (net (code "7") (name "PWR_24V")
              (node (ref "J1") (pin "4")) (node (ref "F1") (pin "1")) (node (ref "R_NI") (pin "1")))
            (net (code "8") (name "PWR_24V_FUSED")
              (node (ref "F1") (pin "2")) (node (ref "Q1") (pin "2")))
            (net (code "9") (name "DEAD_NET")
              (node (ref "R_NI") (pin "2")) (node (ref "U7") (pin "9")))
            (net (code "10") (name "LED_RET")
              (node (ref "L1") (pin "2")) (node (ref "U7") (pin "10")))
            (net (code "11") (name "GND")
              (node (ref "DR1") (pin "2")))
          )
        )
        """
        net_path = self.root / "boundary.kicad_net"
        net_path.write_text(kicad_text, encoding="utf-8")
        graph = KiCadNetAdapter().parse_graph(net_path, board_id="bnd")

        # J1.1 crosses 22R R1 to U7.1 (opto-coupler), does NOT cross U7, bypasses DR1 & LED L1!
        t1 = trace_connector_pin(graph, "J1", "1")
        self.assertEqual(t1.device_pins, ("U7.1",))
        self.assertEqual(t1.series_components, ("R1",))
        self.assertIn("DR1", t1.bypassed_components)
        self.assertIn("L1", t1.bypassed_components)

        # J1.2 (I2C_SCL) must NOT cross 4.7k pull-up island $1N176 into I2C_SDA / U7.3!
        t2 = trace_connector_pin(graph, "J1", "2")
        self.assertEqual(t2.device_pins, ("U7.2",))
        self.assertEqual(t2.series_components, ())
        self.assertIn("R4", t2.bypassed_components)

        # J1.4 crosses fuse F1 to MOSFET Q1.2, does NOT cross Q1 or NI resistor R_NI!
        t4 = trace_connector_pin(graph, "J1", "4")
        self.assertEqual(t4.device_pins, ("Q1.2",))
        self.assertEqual(t4.series_components, ("F1",))
        self.assertIn("R_NI(DNP)", t4.bypassed_components)


if __name__ == "__main__":
    unittest.main()
