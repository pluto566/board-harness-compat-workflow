"""Connector catalog, workspace, and evidence tracing tests."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness import ConfirmationRequiredV2, json_bytes
from harness.adapters import KiCadNetAdapter
from harness.catalog import (
    ConnectorCatalog,
    mil_to_um,
    resolve_visual_position,
    transform_local_to_board,
    verify_pcb_pad_geometry,
)
from harness.evidence import (
    import_continuity_receipt,
    load_workspace_manifest,
    trace_connector_pin,
    trace_pin_for_artifact,
    verify_board_against_pintable,
    workspace_continuity_status,
)


ROOT = Path(__file__).resolve().parents[1]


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
        kicad_text = """(export (version "E")
          (components
            (comp (ref "J1") (value "XH4") (footprint "JST_XH_B4B-XH-A")
              (property (name "MPN") (value "B4B-XH-A")))
            (comp (ref "U1") (value "MCU") (footprint "QFN32"))
            (comp (ref "U2") (value "DBG") (footprint "SOIC8"))
            (comp (ref "R1") (value "22R") (footprint "R0402"))
            (comp (ref "R_PU") (value "10k") (footprint "R0402"))
            (comp (ref "R_DNP") (value "0R") (footprint "R0402") (dnp))
            (comp (ref "FB1") (value "600R@100MHz") (footprint "L0603"))
            (comp (ref "C1") (value "100nF") (footprint "C0402"))
            (comp (ref "D1") (value "PESD3V3") (footprint "SOD323"))
            (comp (ref "TP1") (value "TP") (footprint "TP1MM"))
          )
          (nets
            (net (code "1") (name "3V3_EXT")
              (node (ref "J1") (pin "1") (pintype "passive"))
              (node (ref "FB1") (pin "1") (pintype "passive")))
            (net (code "2") (name "3V3_SYS")
              (node (ref "FB1") (pin "2") (pintype "passive"))
              (node (ref "U1") (pin "1") (pinfunction "VDD") (pintype "power_in"))
              (node (ref "C1") (pin "1") (pintype "passive"))
              (node (ref "TP1") (pin "1") (pintype "passive"))
              (node (ref "R_PU") (pin "1") (pintype "passive")))
            (net (code "3") (name "CONN_TX")
              (node (ref "J1") (pin "2") (pintype "passive"))
              (node (ref "R1") (pin "1") (pintype "passive"))
              (node (ref "D1") (pin "1") (pintype "passive")))
            (net (code "4") (name "MCU_TX")
              (node (ref "R1") (pin "2") (pintype "passive"))
              (node (ref "U1") (pin "3") (pinfunction "TX") (pintype "output"))
              (node (ref "R_PU") (pin "2") (pintype "passive"))
              (node (ref "R_DNP") (pin "1") (pintype "passive")))
            (net (code "5") (name "DBG_NET")
              (node (ref "R_DNP") (pin "2") (pintype "passive"))
              (node (ref "U2") (pin "9") (pinfunction "RX") (pintype "input")))
            (net (code "6") (name "GND")
              (node (ref "J1") (pin "4") (pintype "passive"))
              (node (ref "U1") (pin "2") (pinfunction "GND") (pintype "power_in"))
              (node (ref "C1") (pin "2") (pintype "passive"))
              (node (ref "D1") (pin "2") (pintype "passive")))
          )
        )
        """
        net_path = self.root / "series.kicad_net"
        net_path.write_text(kicad_text, encoding="utf-8")
        graph = KiCadNetAdapter().parse_graph(net_path, board_id="sboard")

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
        art = KiCadNetAdapter().load_board(net_path, board_id="sboard", catalog=self.catalog, trace_fn=trace_pin_for_artifact)
        verify_board_against_pintable(art, {"by_pin": {"J1.2": {"expected_net": "CONN_TX", "expected_device_pin": "U1.3"}}})
        with self.assertRaises(ConfirmationRequiredV2) as conflict:
            verify_board_against_pintable(art, {"by_pin": {"J1.2": {"expected_net": "CONN_TX", "expected_device_pin": "U1.4"}}})
        self.assertEqual(conflict.exception.issue.code, "TOPOLOGY_CONFLICT")

    def test_incremental_cas_workspace_reuse_tamper_detection_and_continuity_import(self) -> None:
        ws_dir = self.root / "ws"
        ws_dir.mkdir()
        cache_dir = self.root / "cas_cache"
        trust_dir = self.root / "trust_store"

        # Board A (KiCad), Board B (table-only)
        (ws_dir / "boardA.kicad_net").write_text(
            '(export (version "E")\n'
            '  (components\n'
            '    (comp (ref "J1") (value "B4B-XH-A") (footprint "JST_XH_B4B-XH-A"))\n'
            '    (comp (ref "U1") (value "MCU") (footprint "SOP4"))\n'
            '  )\n'
            '  (nets\n'
            '    (net (code "1") (name "3V3") (node (ref "J1") (pin "1")) (node (ref "U1") (pin "1")))\n'
            '    (net (code "2") (name "MAIN_TX") (node (ref "J1") (pin "2")) (node (ref "U1") (pin "3")))\n'
            '    (net (code "3") (name "MAIN_RX") (node (ref "J1") (pin "3")) (node (ref "U1") (pin "4")))\n'
            '    (net (code "4") (name "GND") (node (ref "J1") (pin "4")) (node (ref "U1") (pin "2")))\n'
            '  )\n'
            ')\n',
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
                {"board_id": "mainA", "family": "main", "revision": "A", "role": "host", "adapter": "kicad", "source": "boardA.kicad_net"},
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
        from harness.evidence.continuity import receipt_identity
        partial_receipt = {
            **receipt_identity(ws, ws.get_harness("H01"), "bench-test"),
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
