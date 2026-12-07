"""Tests for extended built-in connectors, safe dynamic onboarding, EDA drafting, CLI, MCP, and doctor fallback."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.adapters import KiCadNetAdapter, ParsedPin
from harness.catalog import (
    ConnectorCatalog,
    draft_connector_from_eda,
    register_connector_spec,
    resolve_visual_position,
)
from harness.catalog.eda_geometry import estimate_connector_geometry
from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, main as cli_main
from harness.evidence import load_workspace_manifest
from harness.io_utils import ConfirmationRequiredV2, json_bytes
from harness.mcp_config import run_mcp_doctor
from harness.mcp_server import serve_stdio

ROOT = Path(__file__).resolve().parents[1]


def _mcp_call(tool_name: str, arguments: dict[str, object]) -> tuple[dict[str, object], bool]:
    import io

    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}}
    stdin = io.BytesIO(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
    stdout = io.BytesIO()
    rc = serve_stdio(stdin=stdin, stdout=stdout)
    assert rc == 0
    resp = json.loads(stdout.getvalue().decode("utf-8").splitlines()[0])
    res = resp["result"]
    return json.loads(res["content"][0]["text"]), bool(res.get("isError", False))


class ExtendedBuiltinCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ConnectorCatalog.builtin()

    def test_eight_extended_families_specs_aliases_mating_and_safety(self) -> None:
        # 1..5: Polarized keyed wire-to-board series
        keyed_pairs = [
            ("BM04B-GHS-TBT", "GHR-04V-S", "GH", 1250, 50000, 1000, "SM04B-GHS-TB", "latch_top"),
            ("B4B-ZR", "ZHR-4", "ZH", 1500, 50000, 1000, "JST_ZH_B4B-ZR", "latch_top"),
            ("B4P-VH", "VHR-4N", "VH", 3960, 250000, 10000, "CONN-TH_4P-P3.96_B4P-VH", "latch_top"),
            ("53047-0410", "51021-0400", "PICOBLADE-1.25", 1250, 125000, 1000, "PicoBlade-1x4", "slot_top"),
            ("KF2510-4A", "KF2510-4Y", "KF2510-2.54", 2540, 250000, 3000, "2510-4A", "latch_top"),
            ("2EDGR-5.08-4P", "2EDGK-5.08-4P", "2EDG-5.08", 5080, 300000, 15000, "2EDGRC-5.08-4P", "slot_top"),
        ]
        for hdr_pn, hsg_pn, series, pitch, volt, curr, alias, key_feat in keyed_pairs:
            with self.subTest(series=series):
                hdr = self.catalog.lookup(hdr_pn)
                hsg = self.catalog.lookup(hsg_pn)
                self.assertIsNotNone(hdr)
                self.assertIsNotNone(hsg)
                assert hdr and hsg
                self.assertEqual(hdr.series, series)
                self.assertEqual(hdr.pitch_um, pitch)
                self.assertEqual(hdr.rated_voltage_mv, volt)
                self.assertEqual(hdr.rated_current_ma, curr)
                self.assertEqual(hdr.evidence_tier, "datasheet_verified")
                self.assertEqual(self.catalog.lookup(alias), hdr)
                self.assertTrue(self.catalog.check_mating(hdr_pn, hsg_pn).compatible)
                vis = resolve_visual_position(hdr, face="mounting_surface", key_orientation=key_feat, position=1)
                self.assertTrue(vis.resolved)

        # 6: KF301 5.08 mm unkeyed screw terminal block (must force symmetric_ambiguous=True)
        kf301 = self.catalog.lookup("KF301-5.08-4P")
        self.assertIsNotNone(kf301)
        assert kf301 is not None
        self.assertFalse(kf301.keying.polarized)
        self.assertFalse(kf301.keying.anti_reverse)
        self.assertTrue(kf301.keying.symmetric_ambiguous)
        self.assertEqual((kf301.rated_voltage_mv, kf301.rated_current_ma), (300000, 10000))
        self.assertTrue(resolve_visual_position(kf301, face="mounting_surface", key_orientation="slot_top", position=1).ambiguous_orientation)

        # 7: XT30 / XT60 DC power connectors
        for series, curr in (("XT30", 15000), ("XT60", 30000)):
            m_spec = self.catalog.lookup(f"{series}-M")
            f_spec = self.catalog.lookup(f"{series}-F")
            self.assertIsNotNone(m_spec)
            self.assertIsNotNone(f_spec)
            assert m_spec and f_spec
            self.assertEqual((m_spec.rated_voltage_mv, m_spec.rated_current_ma), (500000, curr))
            self.assertTrue(self.catalog.check_mating(f"{series}-M", f"{series}-F").compatible)
            self.assertTrue(resolve_visual_position(m_spec, face="mating_face", key_orientation="chamfer_right", position=1).resolved)
        self.assertFalse(self.catalog.check_mating("XT30-M", "XT60-F").compatible)

        # 8: FHDR-1XN / 2XN female headers & migrated female footprint aliases
        fhdr1 = self.catalog.lookup("HDR-TH_4P-P2.54-V-F")
        hdr1 = self.catalog.lookup("HDR-TH_4P-P2.54-V-M")
        fhdr2 = self.catalog.lookup("HDR-TH_10P-P2.54-V-F-R2-C5-S2.54")
        self.assertIsNotNone(fhdr1)
        self.assertIsNotNone(hdr1)
        self.assertIsNotNone(fhdr2)
        assert fhdr1 and hdr1 and fhdr2
        self.assertEqual(fhdr1.part_number, "FHDR-1X4")
        self.assertEqual(fhdr1.gender, "receptacle")
        self.assertTrue(fhdr1.keying.symmetric_ambiguous)
        self.assertEqual(hdr1.part_number, "HDR-1X4")
        self.assertEqual(fhdr2.part_number, "FHDR-2X5")
        mating_hdr = self.catalog.check_mating("HDR-1X4", "FHDR-1X4")
        self.assertTrue(mating_hdr.compatible)
        self.assertTrue(mating_hdr.warnings)
        self.assertTrue(self.catalog.check_mating("HDR-2X5", "FHDR-2X5").compatible)


class OnboardingAndEDADraftTests(unittest.TestCase):
    def test_register_connector_spec_guards_views_and_bare_filename(self) -> None:
        # 1. Protected path must be blocked with ConfirmationRequiredV2("PROTECTED_OUTPUT_DIR")
        with self.assertRaises(ConfirmationRequiredV2) as prot:
            register_connector_spec(
                part_number="MY-CONN-4P", series="MYCONN", gender="header",
                circuits=4, pitch_mm=2.0, out_path="fixtures/bad_catalog.json",
            )
        self.assertEqual(prot.exception.issue.code, "PROTECTED_OUTPUT_DIR")
        self.assertFalse((ROOT / "fixtures" / "bad_catalog.json").exists())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cat_file = tmp_dir / "custom_cat.json"

            # 2. Missing views -> forces user_declared + symmetric_ambiguous=True even when polarized=True
            res1 = register_connector_spec(
                part_number="ACME-4M", series="ACME-2.0", gender="header",
                circuits=4, pitch_mm=2.0, key_feature="latch_top",
                polarized=True, symmetric_ambiguous=False,
                footprint_aliases=["ACME_4M_2.0"], out_path=cat_file,
            )
            self.assertEqual(res1["evidence_tier"], "user_declared")
            self.assertTrue(res1["symmetric_ambiguous"])
            self.assertFalse(res1["has_explicit_views"])

            # 3. Unpolarized -> forces symmetric_ambiguous=True even if views were supplied
            res_unpol = register_connector_spec(
                part_number="ACME-UNKEY-2", series="ACME-2.0", gender="header",
                circuits=2, pitch_um=2000, polarized=False,
                views=[{"face": "mounting_surface", "key_orientation": "latch_top", "cavity_order": ["1", "2"]}],
                out_path=cat_file,
            )
            self.assertTrue(res_unpol["symmetric_ambiguous"])

            # 4. Explicit valid views + polarized=True -> symmetric_ambiguous=False & resolves view
            res2 = register_connector_spec(
                part_number="ACME-4F", series="ACME-2.0", gender="housing",
                circuits=4, pitch_um=2000, key_feature="latch_top",
                polarized=True, mating_parts=["ACME-4M"],
                views=[{
                    "face": "mating_face", "key_orientation": "latch_top",
                    "cavity_order": ["4", "3", "2", "1"], "reference_edge": "left",
                }],
                citations=["Acme Datasheet Rev.B"], out_path=cat_file,
            )
            self.assertEqual(res2["evidence_tier"], "user_declared")
            self.assertFalse(res2["symmetric_ambiguous"])
            self.assertTrue(res2["has_explicit_views"])

            # Verify upsert preserved ACME-4M and ACME-UNKEY-2
            merged = ConnectorCatalog.builtin().merge_json_file(cat_file)
            self.assertIsNotNone(merged.lookup("ACME-4M"))
            self.assertIsNotNone(merged.lookup("ACME-UNKEY-2"))
            spec_4f = merged.lookup("ACME-4F")
            assert spec_4f is not None
            self.assertEqual(resolve_visual_position(spec_4f, face="mating_face", key_orientation="latch_top", position=1).cavity_id, "4")
            self.assertTrue(merged.check_mating("ACME_4M_2.0", "ACME-4F").compatible)

            # 5. Invalid views (mismatched cavity set) must fail
            with self.assertRaises(ValueError):
                register_connector_spec(
                    part_number="BAD-VIEW-4", series="ACME-2.0", gender="header",
                    circuits=4, pitch_um=2000, polarized=True,
                    views=[{"face": "mating_face", "key_orientation": "latch_top", "cavity_order": ["1", "2", "3"]}],
                    out_path=cat_file,
                )

            # 6. Bare filename in external cwd must NOT be falsely blocked
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp_dir)
                bare_res = register_connector_spec(
                    part_number="BARE-2P", series="BARE", gender="header",
                    circuits=2, pitch_um=2540, out_path="bare_catalog.json",
                )
                self.assertTrue((tmp_dir / "bare_catalog.json").is_file())
                self.assertEqual(bare_res["evidence_tier"], "user_declared")
            finally:
                os.chdir(old_cwd)

    def test_draft_connector_from_eda_jlceda_and_kicad(self) -> None:
        # 1. Real repo JLCEDA export (exports/mainA)
        jlc_draft = draft_connector_from_eda(ROOT / "exports" / "mainA", "J1")
        self.assertTrue(jlc_draft["ok"])
        self.assertEqual(jlc_draft["connector_ref"], "J1")
        self.assertEqual(jlc_draft["catalog_match_hint"], "B4B-XH-A")
        d = jlc_draft["draft"]
        self.assertEqual(d["circuits"], 4)
        self.assertEqual(d["rows"], 1)
        self.assertEqual(d["pitch_um"], 2500)
        self.assertEqual(d["evidence_tier"], "user_declared")
        self.assertTrue(d["keying"]["symmetric_ambiguous"])
        self.assertEqual(d["views"], [])
        self.assertIn("JST_XH_B4B-XH-A", d["footprint_aliases"])
        self.assertTrue(jlc_draft["needs_confirmation"])

        # 2. KiCad .kicad_net
        kicad_text = """(export (version "E")
          (components
            (comp (ref "J_EXT") (value "CUSTOM_2X3") (footprint "CustomLib:MY_CONN_2x3_P2.00mm_Vertical")
              (property (name "MPN") (value "MY-2X3-HDR")))
          )
          (nets
            (net (code "1") (name "/VCC") (node (ref "J_EXT") (pin "1") (pintype "passive")))
            (net (code "2") (name "/TX") (node (ref "J_EXT") (pin "2") (pintype "passive")))
            (net (code "3") (name "/RX") (node (ref "J_EXT") (pin "3") (pintype "passive")))
            (net (code "4") (name "/SCL") (node (ref "J_EXT") (pin "4") (pintype "passive")))
            (net (code "5") (name "/SDA") (node (ref "J_EXT") (pin "5") (pintype "passive")))
            (net (code "6") (name "/GND") (node (ref "J_EXT") (pin "6") (pintype "passive")))
          )
        )"""
        with tempfile.TemporaryDirectory() as tmp:
            kpath = Path(tmp) / "sample.kicad_net"
            kpath.write_text(kicad_text, encoding="utf-8")
            kd = draft_connector_from_eda(kpath, "J_EXT")
            self.assertEqual(kd["source_adapter"], "kicad")
            self.assertEqual(kd["draft"]["part_number"], "MY-2X3-HDR")
            self.assertEqual(kd["draft"]["circuits"], 6)
            self.assertEqual(kd["draft"]["rows"], 2)
            self.assertEqual(kd["draft"]["pitch_um"], 2000)
            self.assertEqual(kd["draft"]["evidence_tier"], "user_declared")
            self.assertTrue(kd["draft"]["keying"]["symmetric_ambiguous"])

    def test_vertical_single_row_normalization_and_real_simplefoc_mech_pad_stripping(self) -> None:
        # 1. Vertical single-row (x constant, 4 y values) -> rows=1, row=1, col=1..4
        vert_pins = [
            ParsedPin(pin_number="1", net="SIG1", x_um=10000, y_um=20000),
            ParsedPin(pin_number="2", net="SIG2", x_um=10000, y_um=17460),
            ParsedPin(pin_number="3", net="SIG3", x_um=10000, y_um=14920),
            ParsedPin(pin_number="4", net="GND", x_um=10000, y_um=12380),
        ]
        est = estimate_connector_geometry(vert_pins, layer="top", rotation_deg=0)
        self.assertEqual(est.rows, 1)
        self.assertEqual(est.circuits, 4)
        self.assertEqual(est.pitch_um, 2540)
        self.assertEqual(est.mechanical_pads, [])
        self.assertEqual([(c["row"], c["col"]) for c in est.cavities], [(1, 1), (1, 2), (1, 3), (1, 4)])

        # 2. Real SimpleFOCShield v4 CN1 (6 electrical + 2 mech 7,8) & CN2 (4 electrical + 2 mech 5,6)
        sf_export = ROOT / "evidence" / "boards" / "simplefoc_shield_v4" / "export"
        d_cn1 = draft_connector_from_eda(sf_export, "CN1")
        self.assertEqual(d_cn1["draft"]["circuits"], 6)
        self.assertEqual(d_cn1["draft"]["rows"], 1)
        self.assertEqual(d_cn1["draft"]["pitch_um"], 1000)
        self.assertEqual(d_cn1["mechanical_pads"], ["7", "8"])
        cn1_cavs = {c["cavity_id"]: c for c in d_cn1["draft"]["cavities"]}
        self.assertEqual([(cn1_cavs[str(i)]["row"], cn1_cavs[str(i)]["col"]) for i in range(1, 7)], [(1, i) for i in range(1, 7)])
        for mpad in ("7", "8"):
            self.assertTrue(cn1_cavs[mpad]["mechanical_only"])
            self.assertEqual(cn1_cavs[mpad]["max_crimps"], 0)
            self.assertEqual(cn1_cavs[mpad]["rated_current_ma"], 0)

        d_cn2 = draft_connector_from_eda(sf_export, "CN2")
        self.assertEqual(d_cn2["draft"]["circuits"], 4)
        self.assertEqual(d_cn2["draft"]["rows"], 1)
        self.assertEqual(d_cn2["draft"]["pitch_um"], 1000)
        self.assertEqual(d_cn2["mechanical_pads"], ["5", "6"])

        with tempfile.TemporaryDirectory() as tmp:
            reg = register_connector_spec(
                part_number="SF-CN1-COPY",
                series="SH",
                gender="header",
                circuits=d_cn1["draft"]["circuits"],
                rows=d_cn1["draft"]["rows"],
                pitch_um=d_cn1["draft"]["pitch_um"],
                cavities=d_cn1["draft"]["cavities"],
                out_path=Path(tmp) / "sf_cat.json",
            )
            self.assertEqual(reg["circuits"], 6)

    def test_kicad_pcb_geometry_verification_fcu_bcu_rotations_and_draft(self) -> None:
        cat = ConnectorCatalog.builtin()
        sm04 = cat.lookup("SM04B-SRSS-TB")
        assert sm04 is not None
        net_text = """(export (version "E")
  (components
    (comp (ref "J1") (value "SM04B-SRSS-TB") (footprint "Connector_JST:SM04B-SRSS-TB"))
    (comp (ref "J_VERT") (value "VERT4") (footprint "Custom:VERT4_CONN"))
  )
  (nets
    (net (code "1") (name "GND") (node (ref "J1") (pin "1")) (node (ref "J_VERT") (pin "1")))
    (net (code "2") (name "+3V3") (node (ref "J1") (pin "2")) (node (ref "J_VERT") (pin "2")))
    (net (code "3") (name "SDA") (node (ref "J1") (pin "3")) (node (ref "J_VERT") (pin "3")))
    (net (code "4") (name "SCL") (node (ref "J1") (pin "4")) (node (ref "J_VERT") (pin "4")))
  )
)"""
        # KiCad screen coords (+Y down): SM04B-SRSS-TB local pads on F.Cu are y_scr = -c.y_um / 1000.
        # On B.Cu, KiCad mirrors across local X-axis (y_scr negated -> +c.y_um / 1000) and offsets rotation by +180.
        for layer_name, kicad_layer, frot, use_kicad8 in (
            ("top", "F.Cu", 0, False),
            ("top", "F.Cu", 90, True),
            ("top", "F.Cu", 180, False),
            ("top", "F.Cu", 270, True),
            ("bottom", "B.Cu", 180, False),
            ("bottom", "B.Cu", 270, True),
        ):
            with self.subTest(layer=kicad_layer, frot=frot, kicad8=use_kicad8):
                ref_j1 = '(property "Reference" "J1")' if use_kicad8 else '(fp_text reference "J1")'
                ref_jv = '(property "Reference" "J_VERT")' if use_kicad8 else '(fp_text reference "J_VERT")'
                pad_lines = []
                for c in sm04.cavities:
                    dx = c.x_um / 1000.0
                    dy_scr = (c.y_um / 1000.0) if layer_name == "bottom" else (-c.y_um / 1000.0)
                    pad_lines.append(f'    (pad "{c.default_pad}" smd roundrect (at {dx:.3f} {dy_scr:.3f}) (size 0.6 1.2))')
                pcb_text = "\n".join([
                    "(kicad_pcb (version 20240108)",
                    f'  (footprint "Connector_JST:SM04B-SRSS-TB" (layer "{kicad_layer}") (at 50.0 30.0 {frot})',
                    f"    {ref_j1}",
                    *pad_lines,
                    "  )",
                    '  (footprint "Custom:VERT4_CONN" (layer "F.Cu") (at 80.0 20.0 0)',
                    f"    {ref_jv}",
                    '    (pad "1" thru_hole circle (at 0 0) (size 1.5 1.5))',
                    '    (pad "2" thru_hole circle (at 0 2.54) (size 1.5 1.5))',
                    '    (pad "3" thru_hole circle (at 0 5.08) (size 1.5 1.5))',
                    '    (pad "4" thru_hole circle (at 0 7.62) (size 1.5 1.5))',
                    '    (pad "MH1" np_thru_hole circle (at 3.0 3.81) (size 2.0 2.0))',
                    "  )",
                    ")",
                ])
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_dir = Path(tmp)
                    net_p = tmp_dir / "board.kicad_net"
                    pcb_p = tmp_dir / "board.kicad_pcb"
                    net_p.write_text(net_text, encoding="utf-8")
                    pcb_p.write_text(pcb_text, encoding="utf-8")

                    art = KiCadNetAdapter().load_board(net_p, board_id="ktest", catalog=cat)
                    self.assertIn("kicad_pcb", dict(art.digests))
                    j1_art = art.get_connector("J1")
                    self.assertTrue(j1_art.geometry_verified)
                    self.assertEqual(j1_art.layer, layer_name)

                    draft_j1 = draft_connector_from_eda(net_p, "J1")
                    self.assertEqual(draft_j1["draft"]["circuits"], 4)
                    self.assertEqual(draft_j1["draft"]["pitch_um"], 1000)
                    self.assertEqual(draft_j1["mechanical_pads"], ["5", "6"])

                    draft_jv = draft_connector_from_eda(net_p, "J_VERT")
                    self.assertEqual(draft_jv["draft"]["rows"], 1)
                    self.assertEqual(draft_jv["draft"]["circuits"], 4)
                    self.assertEqual(draft_jv["draft"]["pitch_um"], 2540)
                    self.assertEqual(draft_jv["mechanical_pads"], ["MH1"])

                    if frot == 0 and layer_name == "top":
                        custom_pcb = tmp_dir / "alt_layout.kicad_pcb"
                        custom_pcb.write_text(pcb_text, encoding="utf-8")
                        ws_file = tmp_dir / "ws_pcb.json"
                        ws_file.write_bytes(json_bytes({
                            "schema": "harness-workspace/2",
                            "workspace_id": "kicad-pcb-ws",
                            "boards": [{
                                "board_id": "kb", "family": "kb", "revision": "rev1", "role": "host",
                                "adapter": "kicad", "source": "board.kicad_net", "pcb": "alt_layout.kicad_pcb",
                            }],
                            "harnesses": [],
                        }))
                        cache_dir = tmp_dir / "cas"
                        r1 = load_workspace_manifest(ws_file, cache_dir=cache_dir)
                        self.assertEqual(r1.cache_misses, ("kb",))
                        self.assertTrue(r1.workspace.get_board("kb").get_connector("J1").geometry_verified)
                        r2 = load_workspace_manifest(ws_file, cache_dir=cache_dir)
                        self.assertEqual(r2.cache_hits, ("kb",))
                        custom_pcb.write_text(pcb_text.replace("50.0 30.0", "55.0 30.0"), encoding="utf-8")
                        r3 = load_workspace_manifest(ws_file, cache_dir=cache_dir)
                        self.assertEqual(r3.cache_misses, ("kb",))


class CLIMCPIntegrationAndDoctorFallbackTests(unittest.TestCase):
    def test_cli_catalog_add_draft_and_mcp_end_to_end_workspace(self) -> None:
        import io

        # CLI protected path -> exit code 4
        with patch("sys.stdout", io.StringIO()):
            rc_blk = cli_main([
                "catalog", "add", "--out", "fixtures/bad_catalog.json",
                "--part", "CLI-BLK", "--series", "TEST", "--gender", "header",
                "--circuits", "2", "--pitch-mm", "2.54", "--json",
            ])
        self.assertEqual(rc_blk, EXIT_NEEDS_CONFIRMATION)

        # CLI draft-from-eda
        buf_draft = io.StringIO()
        with patch("sys.stdout", buf_draft):
            rc_dr = cli_main(["catalog", "draft-from-eda", str(ROOT / "exports" / "mainA"), "--ref", "J1", "--json"])
        self.assertEqual(rc_dr, EXIT_OK)
        self.assertEqual(json.loads(buf_draft.getvalue())["draft"]["pitch_um"], 2500)

        # MCP register_connector -> workspace binding -> check_mating / resolve_connector_view / review_harness
        blk_mcp, blk_err = _mcp_call("register_connector", {
            "part_number": "MCP-BLK", "series": "TEST", "gender": "header",
            "circuits": 2, "pitch_um": 2540, "out_path": "fixtures/bad_catalog.json",
        })
        self.assertTrue(blk_err)
        self.assertEqual(blk_mcp["error_code"], "PROTECTED_OUTPUT_DIR")

        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp)
            cat_path = ws_dir / "catalog.json"
            # Minimal valid workspace using custom connector CUSTOM-UART-4M on both boards
            (ws_dir / "host.csv").write_text(
                "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
                "host1,J1,1,3V3,PWR,PWR_3V3,source,3300,CUSTOM-UART-4M,U1.1,user\n"
                "host1,J1,2,TX,UART,UART0,tx,3300,CUSTOM-UART-4M,U1.2,user\n"
                "host1,J1,3,RX,UART,UART0,rx,3300,CUSTOM-UART-4M,U1.3,user\n"
                "host1,J1,4,GND,GND,GND_SYS,gnd,0,CUSTOM-UART-4M,U1.4,user\n",
                encoding="utf-8",
            )
            (ws_dir / "sub.csv").write_text(
                "board,connector,cavity,net,protocol,bus_group,role,voltage_nom_mv,part_number,device_pin,source\n"
                "sub1,J1,1,3V3,PWR,PWR_3V3,sink,3300,CUSTOM-UART-4M,U2.1,user\n"
                "sub1,J1,2,RX,UART,UART0,rx,3300,CUSTOM-UART-4M,U2.2,user\n"
                "sub1,J1,3,TX,UART,UART0,tx,3300,CUSTOM-UART-4M,U2.3,user\n"
                "sub1,J1,4,GND,GND,GND_SYS,gnd,0,CUSTOM-UART-4M,U2.4,user\n",
                encoding="utf-8",
            )
            (ws_dir / "H01.json").write_bytes(json_bytes({
                "schema": "harness-inventory/2", "harness_id": "H01", "source": "bench",
                "ends": [
                    {"end_id": "A", "connector_ref": "J1", "housing_part": "CUSTOM-UART-4F"},
                    {"end_id": "B", "connector_ref": "J1", "housing_part": "CUSTOM-UART-4F"},
                ],
                "conductors": [
                    {"conductor_id": f"W{i}", "terminals": [
                        {"end_id": "A", "cavity_id": str(i), "connector_ref": "J1"},
                        {"end_id": "B", "cavity_id": str(i), "connector_ref": "J1"},
                    ]} for i in (1, 2, 3, 4)
                ],
            }))
            ws_path = ws_dir / "workspace.json"
            ws_path.write_bytes(json_bytes({
                "schema": "harness-workspace/2", "workspace_id": "custom-e2e",
                "protected_signals": ["PWR", "GND"],
                "boards": [
                    {"board_id": "host1", "family": "host", "revision": "A", "role": "host", "adapter": "table-only", "source": "host.csv"},
                    {"board_id": "sub1", "family": "sub", "revision": "A", "role": "daughter", "adapter": "table-only", "source": "sub.csv"},
                ],
                "harnesses": ["H01.json"],
            }))

            reg_h, err_h = _mcp_call("register_connector", {
                "part_number": "CUSTOM-UART-4M", "series": "CUART", "gender": "header",
                "circuits": 4, "pitch_mm": 2.0, "key_feature": "latch_top",
                "mating_parts": ["CUSTOM-UART-4F"],
                "views": [{"face": "mating_face", "key_orientation": "latch_top", "cavity_order": ["1", "2", "3", "4"]}],
                "out_path": str(cat_path), "workspace_path": str(ws_path),
            })
            self.assertFalse(err_h, reg_h)
            self.assertEqual(reg_h["workspace_bound"], "catalog.json")

            # CLI catalog add adds the mating housing to the same catalog.json
            with patch("sys.stdout", io.StringIO()):
                rc_add = cli_main([
                    "catalog", "add", "--out", str(cat_path),
                    "--part", "CUSTOM-UART-4F", "--series", "CUART", "--gender", "housing",
                    "--circuits", "4", "--pitch-um", "2000", "--key-feature", "latch_top",
                    "--mating-part", "CUSTOM-UART-4M", "--json",
                ])
            self.assertEqual(rc_add, EXIT_OK)

            # Immediately usable by MCP check_mating & resolve_connector_view
            mate, m_err = _mcp_call("check_mating", {
                "header": "CUSTOM-UART-4M", "housing": "CUSTOM-UART-4F", "catalog_path": str(cat_path),
            })
            self.assertFalse(m_err)
            self.assertTrue(mate["compatible"])

            view_ok, v_err = _mcp_call("resolve_connector_view", {
                "part": "CUSTOM-UART-4M", "face": "mating_face", "key_orientation": "latch_top",
                "position": 1, "catalog_path": str(cat_path),
            })
            self.assertFalse(v_err)
            self.assertTrue(view_ok["resolved"])

            # Loaded cleanly by workspace loader and reviewed via MCP review_harness
            loaded_ws = load_workspace_manifest(ws_path).workspace
            self.assertEqual(loaded_ws.get_board("host1").get_connector("J1").part_number, "CUSTOM-UART-4M")
            order_path = ws_dir / "order.json"
            order_path.write_bytes(json_bytes({
                "order_id": "ORD-CUART-1",
                "host_board_id": "host1",
                "targets": [{"board_id": "sub1", "connector_ref": "J1", "end_id": "B", "requirement": "required", "compat_group": "default"}],
                "candidate_harnesses": ["H01"],
                "movable_ends": ["B"],
                "allow_repin": True,
            }))
            rev, rev_err = _mcp_call("review_harness", {
                "workspace": str(ws_path),
                "case_path": str(order_path),
            })
            self.assertFalse(rev_err, rev)
            self.assertEqual(rev["verdict"], "PASS", rev)
            self.assertTrue(rev["recheck_proof"]["passed"])

    def test_mcp_doctor_without_local_cases_fallback(self) -> None:
        with (
            patch("harness.mcp_config._has_local_m1_evidence", return_value=False),
            patch("harness.mcp_tools.M1_BENCHMARK_CASES", ()),
        ):
            doc = run_mcp_doctor()
        self.assertTrue(doc["ok"], doc)
        self.assertEqual(doc["tool_count"], 15)
        self.assertEqual(doc["total_checks"], 22)
        self.assertEqual(doc["passed_count"], 22)
        names = {c["name"] for c in doc["checks"]}
        self.assertIn("smoke:industrial_16pin_mixed_repin", names)
        self.assertIn("smoke:mating_incompatible_guard", names)
        self.assertIn("smoke:register_connector_write_protection", names)
        self.assertIn("smoke:workspace_init_write_protection", names)
        self.assertIn("smoke:diff_boards", names)
        self.assertIn("smoke:evidence_write_protection", names)
        self.assertIn("smoke:confirm_board_roles_write_protection", names)
        self.assertIn("smoke:confirm_board_roles_no_auto_approve", names)


if __name__ == "__main__":
    unittest.main()
