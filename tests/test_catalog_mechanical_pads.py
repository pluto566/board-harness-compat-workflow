"""Regression tests for catalog mechanical pads and high-frequency JLC connector aliases."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from harness.catalog import ConnectorCatalog, register_connector_spec
from harness.cli import EXIT_OK, main as cli_main


class CatalogMechanicalPadTests(unittest.TestCase):
    def test_register_connector_spec_appends_mechanical_pads_without_changing_circuits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "catalog.json"
            res = register_connector_spec(
                part_number="SH-TEST-4P",
                series="SH1.0",
                gender="header",
                circuits=4,
                pitch_um=1000,
                mechanical_pads=[5, 6],
                out_path=out,
            )
            self.assertEqual(res["circuits"], 4)
            spec = ConnectorCatalog.builtin().merge_json_file(out).lookup("SH-TEST-4P")
            assert spec is not None
            self.assertEqual(spec.circuits, 4)
            by_id = spec.cavity_map()
            self.assertEqual(len(by_id), 6)
            self.assertEqual(
                sorted(cid for cid, cavity in by_id.items() if not cavity.mechanical_only),
                ["1", "2", "3", "4"],
            )
            for cid in ("5", "6"):
                cavity = by_id[cid]
                self.assertTrue(cavity.mechanical_only, cid)
                self.assertEqual(cavity.max_crimps, 0, cid)
                self.assertEqual(cavity.rated_current_ma, 0, cid)

    def test_cli_catalog_add_accepts_repeated_mechanical_pad_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "catalog.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main([
                    "catalog", "add", "--out", str(out),
                    "--part", "CLI-SH-4P", "--series", "SH1.0", "--gender", "header",
                    "--circuits", "4", "--pitch-mm", "1.0",
                    "--mechanical-pad", "5", "--mechanical-pad", "6", "--json",
                ])
            self.assertEqual(rc, EXIT_OK)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["circuits"], 4)
            cavities = payload["spec"]["cavities"]
            mech = [c for c in cavities if c["mechanical_only"]]
            self.assertEqual([c["cavity_id"] for c in mech], ["5", "6"])
            for cavity in mech:
                self.assertEqual(cavity["max_crimps"], 0)
                self.assertEqual(cavity["rated_current_ma"], 0)
            electrical = [c for c in cavities if not c["mechanical_only"]]
            self.assertEqual(len(electrical), 4)

    def test_mechanical_pad_conflicting_with_electrical_id_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "catalog.json"
            with self.assertRaises(ValueError):
                register_connector_spec(
                    part_number="SH-BAD-4P",
                    series="SH1.0",
                    gender="header",
                    circuits=4,
                    pitch_um=1000,
                    mechanical_pads=[4],
                    out_path=out,
                )


class BuiltinJlcAliasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ConnectorCatalog.builtin()

    def test_xh_plating_and_packaging_suffix_aliases(self) -> None:
        for query in ("B4B-XH-A-G", "B4B-XH-A-BK", "B4B-XH-A(LF)(SN)"):
            with self.subTest(query=query):
                spec = self.catalog.lookup(query)
                assert spec is not None
                self.assertEqual(spec.part_number, "B4B-XH-A")
                self.assertEqual(spec.circuits, 4)
                self.assertEqual(spec.series, "XH")

    def test_sh10_wafer_and_jlc_smd_aliases(self) -> None:
        for query in ("WAFER-SH1.0-4PWB", "CONN-SMD_4P-P1.00_SH", "SH1.0-4P"):
            with self.subTest(query=query):
                spec = self.catalog.lookup(query)
                assert spec is not None
                self.assertEqual(spec.part_number, "SM04B-SRSS-TB")
                mech = [c for c in spec.cavities if c.mechanical_only]
                self.assertEqual(len(mech), 2)
                self.assertEqual(spec.circuits, 4)

    def test_kf128_5mm_screw_terminal_is_header_and_not_vh_compatible(self) -> None:
        for query in ("KF128-5.0-2P", "KF128-2P"):
            with self.subTest(query=query):
                spec = self.catalog.lookup(query)
                assert spec is not None
                self.assertEqual(spec.part_number, "KF128-5.0-2P")
                self.assertEqual(spec.gender, "header")
                self.assertEqual(spec.series, "KF128")
                self.assertEqual(spec.pitch_um, 5000)
                self.assertEqual(spec.circuits, 2)
        mate = self.catalog.check_mating("KF128-5.0-2P", "VHR-2N")
        self.assertFalse(mate.compatible)
        self.assertIn("节距", mate.reason)


if __name__ == "__main__":
    unittest.main()
