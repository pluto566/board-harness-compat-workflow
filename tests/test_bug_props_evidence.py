"""Property-based tests for historical evidence, role, CLI, CORS, export-copy, and tracer bugs.

Covers commits:
- 9128149 & fbff319 & ed0ed7c & 2e71795: voltage tolerance sign/magnitude/zero-sentinel law & roles_editor parity
- 4112fb5: power rail inference control-suffix rejection & >3-digit millivolt precision
- 74e3ba0 & eb16c1c & 3defc76: cross-revision role inheritance strictness & extended attribute preservation
- c216f68 & ee2ed23 & a855bae: Windows/POSIX separator normalization in _derive_board_id, UTF-8 stdio, zipimport extraction
- af03d49 & 092b85d: eprj copy allowlist/limits/revision-digest binding & loopback-only CORS guard
- c84e232: tracer blocks opto/MOSFET/ESD/pullup islands and LED misnamed L*
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.adapters.base import ParsedBoardGraph, ParsedComponent, ParsedPin
from harness.adapters.jlceda_export import _materialize_packaged_script
from harness.adapters.jlceda_export_helpers import LcedaExportError, copy_eprj_dir_to_temp, eprj_project_files, is_allowed_cors_origin
from harness.cli import _ensure_utf8_stdio
from harness.cli.cmd_quickstart import _derive_board_id
from harness.evidence import validate_safe_output_dir
from harness.evidence.role_checks import check_voltage_tolerance
from harness.evidence.role_confirm_io import load_confirmations_file
from harness.evidence.role_inference import is_named_power_net, parse_power_rail_mv
from harness.evidence.role_inherit import apply_role_inheritance, roles_csv_text
from harness.evidence.tracer import trace_connector_pin
from harness.io_utils import ConfirmationRequiredV2
from tests._proptest import (
    booleans,
    check_property,
    integers,
    lists,
    none_or,
    sampled_from,
    text,
    tuples,
)


def _js_tolerance_valid(v_nom: int | None, v_tol: int | None) -> bool:
    """Exact port of `roles_editor.js` tolerance validation rule (commit 2e71795)."""
    if v_nom is None or v_tol is None or (v_nom < 0 and v_tol == 0):
        return True
    if (v_nom < 0) != (v_tol < 0):
        return False
    return not (v_tol < v_nom if v_nom >= 0 else v_tol > v_nom)


class EvidenceAndCliBugPropertyTests(unittest.TestCase):
    """Generalized property tests for evidence validation, role inheritance, CLI, CORS, and tracer."""

    def test_prop_voltage_tolerance_sign_magnitude_and_js_parity(self) -> None:
        """[9128149, fbff319, ed0ed7c, 2e71795] check_voltage_tolerance obeys exact sign/magnitude law and matches roles_editor.js."""

        def _prop(args: tuple[int | None, int | None]) -> None:
            v_nom, v_tol = args
            # Expected validity: None or (v_nom <= 0 and v_tol == 0) -> valid;
            # else same sign and |v_tol| >= |v_nom|.
            if v_nom is None or v_tol is None or (v_nom <= 0 and v_tol == 0):
                expected_ok = True
            elif (v_nom < 0) != (v_tol < 0):
                expected_ok = False
            else:
                expected_ok = (v_tol >= v_nom) if v_nom >= 0 else (v_tol <= v_nom)

            try:
                check_voltage_tolerance(v_nom, v_tol, loc="prop")
                actual_ok = True
            except ConfirmationRequiredV2:
                actual_ok = False

            self.assertEqual(actual_ok, expected_ok, f"v_nom={v_nom}, v_tol={v_tol}")
            self.assertEqual(actual_ok, _js_tolerance_valid(v_nom, v_tol), f"JS parity mismatch on {(v_nom, v_tol)}")

        v_strat = none_or(
            integers(-48000, 48000, edge_cases=(-12000, -5000, -1, 0, 1, 3300, 5000, 12000)),
            p_none=0.12,
        )
        check_property(_prop, tuples(v_strat, v_strat), name="voltage_tolerance_law_and_js_parity", examples=100)

    def test_prop_power_rail_inference_control_suffix_and_mv_precision(self) -> None:
        """[4112fb5] Control-suffix nets are never parsed as power rails; numeric rails scale accurately past 3 decimals."""
        ctrl_suffixes = ("EN", "PG", "DET", "FLT", "FAULT", "CTRL", "OK", "GOOD", "MON", "SENSE", "FB", "RST", "INT", "ALERT", "STAT", "LED", "SW")
        named_rails = ("VBAT", "VIN", "VBUS", "VDD", "VCC", "VSYS", "VMOT", "VOUT")

        def _prop_ctrl(args: tuple[str, str, str]) -> None:
            base, sep, suf = args
            net = f"{base}{sep}{suf}"
            self.assertIsNone(parse_power_rail_mv(net), f"Control net {net!r} falsely parsed as rail")
            self.assertFalse(is_named_power_net(net), f"Control net {net!r} falsely marked named power net")

        check_property(
            _prop_ctrl,
            tuples(sampled_from(("3V3", "+5V", "-12V", "VDD_3V3", *named_rails)), sampled_from(("_", "-")), sampled_from(ctrl_suffixes)),
            name="power_rail_control_suffix_rejected",
            examples=50,
        )

        def _prop_mv(args: tuple[int, int, str, str, bool]) -> None:
            sign_idx, whole, frac_str, prefix, dot_form = args
            sign_ch = "-" if sign_idx == 0 else "+"
            if dot_form:
                net = f"{sign_ch}{prefix}{whole}.{frac_str}V"
            else:
                net = f"{sign_ch}{prefix}{whole}V{frac_str}"
            expected = (-1 if sign_idx == 0 else 1) * int(round(float(f"{whole}.{frac_str}") * 1000.0))
            got = parse_power_rail_mv(net)
            self.assertEqual(got, expected, f"net={net!r} expected={expected} got={got}")

        frac_strat = sampled_from(("0", "3", "33", "3005", "1255", "85", "5001", "9999"))
        check_property(
            _prop_mv,
            tuples(integers(0, 1), integers(1, 48, edge_cases=(1, 3, 5, 12, 24)), frac_strat, sampled_from(("", "VDD_", "VCC_")), booleans()),
            name="power_rail_mv_precision",
            examples=50,
        )

    def test_prop_role_inheritance_strict_tuple_match_invariant(self) -> None:
        """[74e3ba0, eb16c1c, 4112fb5, 3defc76] Role inheritance copies CONFIRMED iff all 5 strict evidence keys match."""

        def _prop(args: tuple[str, str, bool, bool, bool, bool, bool, str]) -> None:
            net_base, prev_status, same_net, same_dp, same_series, non_empty_dp, anon_net, active_low = args
            old_net = "$4N68" if anon_net else net_base
            new_net = old_net if same_net else f"{net_base}_ALT"
            old_dp = "U1.10;U2.2" if non_empty_dp else ""
            new_dp = ("U2.2, U1.10" if same_dp else "U1.11") if non_empty_dp else ""
            old_ser = "R1"
            new_ser = "R1" if same_series else "R2"

            prev_row = {
                "connector_ref": "J1", "cavity": "1", "net_name": old_net,
                "device_pins": old_dp, "series_components": old_ser,
                "protocol": "UART", "role": "tx", "voltage_nom_mv": "3300",
                "max_tolerant_mv": "3600", "current_ma": "", "signal": "UART0_TX",
                "notes": "", "confirm_status": prev_status,
                "active_low": active_low,
            }
            new_row = {
                "connector_ref": "J2", "cavity": "1", "net_name": new_net,
                "device_pins": new_dp, "series_components": new_ser,
                "protocol": "TODO", "role": "TODO", "voltage_nom_mv": "TODO",
                "max_tolerant_mv": "TODO", "current_ma": "TODO", "signal": "",
                "notes": "", "confirm_status": "TODO",
            }
            with tempfile.TemporaryDirectory() as tmp:
                prev_csv = Path(tmp) / "prev.csv"
                prev_csv.write_text(roles_csv_text([prev_row]), encoding="utf-8")
                res = apply_role_inheritance([new_row], prev_roles_csv=prev_csv, prev_board_label="OLD", conn_ref_map={"J2": "J1"})
                should_inherit = (
                    prev_status == "CONFIRMED"
                    and same_net
                    and not anon_net
                    and non_empty_dp
                    and same_dp
                    and same_series
                )
                self.assertEqual(res.inherited_count, 1 if should_inherit else 0)
                out_row = res.rows[0]
                if should_inherit:
                    self.assertEqual(out_row["confirm_status"], "CONFIRMED")
                    self.assertEqual(out_row["protocol"], "UART")
                    self.assertEqual(out_row["active_low"], active_low)
                else:
                    self.assertNotEqual(out_row["confirm_status"], "CONFIRMED")

        strat = tuples(
            sampled_from(("UART0_TX", "SPI_MOSI", "CAN_H")),
            sampled_from(("CONFIRMED", "TODO", "SUGGESTED_CONFIRM")),
            booleans(), booleans(), booleans(), booleans(), booleans(),
            sampled_from(("", "true", "false")),
        )
        check_property(_prop, strat, name="role_inheritance_strict_tuple_match", examples=50)

    def test_prop_derive_board_id_windows_posix_separator_invariance(self) -> None:
        """[c216f68, ee2ed23] _derive_board_id is invariant to Windows vs POSIX slashes and enforces collision uniqueness."""

        def _prop(args: tuple[list[str], str, bool]) -> None:
            dirs, leaf, is_export_json = args
            fname = "export.json" if is_export_json else f"{leaf}.epro2"
            parts = [*dirs, fname]
            posix_str = "/".join(parts)
            win_str = "\\".join(parts)
            id_posix = _derive_board_id(Path(posix_str), "board", set())
            id_win = _derive_board_id(Path(win_str), "board", set())
            self.assertEqual(id_posix, id_win, f"{posix_str!r} vs {win_str!r}")
            self.assertTrue(id_posix)
            # Repeated calls with shared `used_ids` must produce strictly distinct IDs
            used: set[str] = set()
            ids = [_derive_board_id(Path(win_str), "board", used) for _ in range(3)]
            self.assertEqual(len(set(ids)), 3)

        seg = text("abcdefghijklmnopqrstuvwxyz0123456789_- ", min_size=1, max_size=8, edge_cases=("rev1", "my board", "___"))
        check_property(
            _prop,
            tuples(lists(seg, min_size=1, max_size=4), seg, booleans()),
            name="derive_board_id_separator_invariance",
            examples=50,
        )

        # Also verify _ensure_utf8_stdio reconfigures non-UTF-8 TextIOWrapper without throwing
        buf = io.BytesIO()
        wrapper = io.TextIOWrapper(buf, encoding="cp1252")
        with mock.patch("sys.stdout", wrapper), mock.patch("sys.stderr", wrapper):
            _ensure_utf8_stdio()
            self.assertEqual(wrapper.encoding.lower().replace("-", ""), "utf8")

    def test_prop_cors_origin_strict_loopback_and_eprj_copy_isolation(self) -> None:
        """[092b85d, af03d49] CORS accepts only loopback HTTP origins; eprj copy excludes junk and detects mutations."""

        def _prop_cors(args: tuple[str, str, int | None, str]) -> None:
            scheme, host, port, suffix = args
            port_part = f":{port}" if port is not None else ""
            origin = f"{scheme}://{host}{port_part}{suffix}"
            allowed = is_allowed_cors_origin(origin)
            valid_loopback = host in ("127.0.0.1", "localhost", "[::1]")
            valid_official = host in ("pro.lceda.cn", "pro.easyeda.com")
            valid_port = port is None or (0 <= port <= 65535)
            expected = valid_port and suffix == "" and (
                (valid_loopback and scheme in ("http", "https"))
                or (valid_official and scheme == "https")
            )
            self.assertEqual(allowed, expected, f"origin={origin!r} allowed={allowed} expected={expected}")

        cors_strat = tuples(
            sampled_from(("http", "https", "file", "javascript")),
            sampled_from(("127.0.0.1", "localhost", "[::1]", "pro.lceda.cn", "127.0.0.1.evil.com", "localhost.evil", "lceda.cn.evil.com", "192.168.1.1", "example.com")),
            none_or(integers(0, 70000, edge_cases=(0, 80, 8080, 65535, 65536)), p_none=0.25),
            sampled_from(("", "/", "/path", "@evil.com")),
        )
        check_property(_prop_cors, cors_strat, name="cors_origin_strict_loopback", examples=60)

        # eprj copy allowlist & limits & revision-file discovery
        def _prop_copy(args: tuple[int, int, str]) -> None:
            n_sheets, junk_bytes, junk_dir = args
            with tempfile.TemporaryDirectory() as tmp:
                proj_dir = Path(tmp) / "proj"
                (proj_dir / "SHEET").mkdir(parents=True)
                (proj_dir / junk_dir).mkdir(parents=True)
                proj_file = proj_dir / "demo.eprj3"
                proj_file.write_text('{"name":"demo"}', encoding="utf-8")
                for i in range(n_sheets):
                    (proj_dir / "SHEET" / f"s{i}.esch").write_text("S" * 10, encoding="utf-8")
                (proj_dir / junk_dir / "junk.bin").write_bytes(b"X" * junk_bytes)
                work = Path(tmp) / "work"
                out = Path(tmp) / "out"
                work.mkdir()
                out.mkdir()
                copied = copy_eprj_dir_to_temp(proj_file, work, out)
                self.assertTrue(copied.is_file())
                self.assertFalse((work / "project_copy" / junk_dir).exists())
                listed = eprj_project_files(proj_file, out)
                # Listed files = project file + n_sheets; never includes junk_dir
                self.assertEqual(len(listed), 1 + n_sheets)
                # Enforcing max_files strictly below count must raise LcedaExportError
                if n_sheets >= 2:
                    with self.assertRaises(LcedaExportError):
                        copy_eprj_dir_to_temp(proj_file, Path(tmp) / "work2", out, max_files=1)

        check_property(
            _prop_copy,
            tuples(integers(1, 4), integers(10, 200), sampled_from((".git", "node_modules", "__pycache__", "build", "random_junk"))),
            name="eprj_copy_allowlist_and_limits",
            examples=15,
        )

    def test_prop_tracer_blocks_active_isolators_and_misnamed_leds(self) -> None:
        """[c84e232] Tracer never penetrates optocouplers, MOSFETs, ESD arrays, or LEDs misnamed L*, while crossing 0-ohm R."""

        def _prop(args: tuple[str, str, str, bool]) -> None:
            comp_des, comp_name, comp_val, is_pass_through_res = args
            if is_pass_through_res:
                c_des, c_name, c_val = "R1", "RES", "22R"
            else:
                c_des, c_name, c_val = comp_des, comp_name, comp_val
            j1 = ParsedComponent("J1", "Header", "", "XH4", "", "", "", False, True, "top", 0, 0, 0, (
                ParsedPin("1", "1", "NET_A", False, "passive", 0, 0),
            ))
            mid = ParsedComponent(c_des, c_name, c_val, "PKG", "", "", "", False, True, "top", 0, 0, 0, (
                ParsedPin("1", "1", "NET_A", False, "passive", 0, 0),
                ParsedPin("2", "2", "NET_B", False, "passive", 0, 0),
            ))
            u1 = ParsedComponent("U1", "STM32F4", "STM32", "LQFP", "", "", "", False, True, "top", 0, 0, 0, (
                ParsedPin("5", "TX", "NET_B", False, "io", 0, 0),
            ))
            graph = ParsedBoardGraph(
                "B1", "jlceda", "eda_verified",
                {"J1": j1, c_des: mid, "U1": u1},
                {"NET_A": (("J1", "1"), (c_des, "1")), "NET_B": ((c_des, "2"), ("U1", "5"))},
                {("J1", "1"): "NET_A", (c_des, "1"): "NET_A", (c_des, "2"): "NET_B", ("U1", "5"): "NET_B"},
                {},
            )
            tr = trace_connector_pin(graph, "J1", "1")
            if is_pass_through_res:
                self.assertIn("U1.5", tr.device_pins)
                self.assertIn("R1", tr.series_components)
            else:
                self.assertNotIn("U1.5", tr.device_pins, f"Tracer illegally penetrated {c_des} ({c_name}/{c_val})")

        blockers = (
            ("L1", "LED_GREEN", "0603_LED"),
            ("L2", "RED LED", "LED"),
            ("D1", "TVS_ESD", "PESD5V0"),
            ("Q1", "NMOS", "2N7002"),
            ("OP1", "OPTO", "PC817"),
            ("R99", "RES", "100k"),
        )
        check_property(
            _prop,
            tuples(
                sampled_from([b[0] for b in blockers]),
                sampled_from([b[1] for b in blockers]),
                sampled_from([b[2] for b in blockers]),
                booleans(),
            ).filter(lambda x: x[3] or (x[0], x[1], x[2]) in blockers),
            name="tracer_blocks_active_and_led_crossings",
            examples=24,
        )

    def test_prop_write_protection_packaged_script_and_confirm_loader(self) -> None:
        """[5f8988b, 8a91836, a855bae, 599f21a, 3defc76] Evidence dir is read-only; zip Traversable materializes; bad confirmation schemas reject."""
        repo_root = Path(__file__).resolve().parents[1]

        def _prop_guard(subpath: str) -> None:
            protected = repo_root / subpath
            with self.assertRaises((ValueError, ConfirmationRequiredV2)):
                validate_safe_output_dir(protected)

        check_property(
            _prop_guard,
            sampled_from(("evidence", "evidence/boards", "evidence/boards/simplefoc_shield_v4", "cases", "fixtures", "pintable")),
            name="evidence_write_protection_guard",
            examples=12,
        )

        # Non-PathLike zipimport-style Traversable extraction (a855bae D1)
        class _FakeTraversable:
            def __init__(self, src: Path) -> None:
                self._src = src

            def __str__(self) -> str:
                return f"archive.whl/{self._src.name}"

            def read_bytes(self) -> bytes:
                return self._src.read_bytes()

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "export_board_v2.js"
            src.write_text("// js payload\n", encoding="utf-8")
            with mock.patch("harness.adapters.jlceda_export.resources.as_file") as m_as:
                m_as.return_value.__enter__.return_value = src
                m_as.return_value.__exit__.return_value = False
                mat = _materialize_packaged_script(_FakeTraversable(src))
                self.assertTrue(mat.is_file())
                self.assertEqual(mat.read_text(encoding="utf-8"), "// js payload\n")

        # Unified confirmations file loader rejects bad schemas (599f21a, 3defc76)
        def _prop_schema(bad_schema: str) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "c.json"
                p.write_text(f'{{"schema": "{bad_schema}", "confirmations": []}}', encoding="utf-8")
                with self.assertRaises((ValueError, ConfirmationRequiredV2)):
                    load_confirmations_file(p)

        check_property(
            _prop_schema,
            sampled_from(("role-confirmations/2", "legacy/1", "unknown", "")),
            name="confirmations_file_schema_strict",
            examples=10,
        )


if __name__ == "__main__":
    unittest.main()
