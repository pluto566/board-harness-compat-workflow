"""TDD tests for safe cross-revision role-table inheritance (`role_inherit` + CLI wiring)."""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, main as cli_main
from harness.evidence import init_workspace_scaffold
from harness.evidence.role_inherit import apply_role_inheritance, roles_csv_text

ROOT = Path(__file__).resolve().parents[1]
MAIN_A_EXPORT = ROOT / "exports" / "mainA"
SUB_B0_EXPORT = ROOT / "exports" / "subB0"
SUB_B1_EXPORT = ROOT / "exports" / "subB1"

ROLE_COLUMNS = (
    "connector_ref", "cavity", "net_name", "device_pins", "series_components",
    "protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma",
    "signal", "notes", "confirm_status",
)


def _role_row(
    connector: str, cavity: str, net: str, device_pins: str, *,
    status: str = "SUGGESTED_CONFIRM", **overrides: str,
) -> dict[str, str]:
    row = {
        "connector_ref": connector, "cavity": cavity, "net_name": net, "device_pins": device_pins,
        "series_components": "", "protocol": "UART", "role": "tx",
        "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "20",
        "signal": "TX", "notes": "", "confirm_status": status,
    }
    row.update(overrides)
    return row


def _write_roles_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(ROLE_COLUMNS), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def _read_roles_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [{k: (v or "") for k, v in row.items()} for row in csv.DictReader(fh)]


def _write_rows_preserving_header(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _confirm_generated_csv(path: Path, updates: dict[str, dict[str, str]]) -> None:
    rows = _read_roles_csv(path)
    for row in rows:
        if row["cavity"] in updates:
            row.update(updates[row["cavity"]])
            row["confirm_status"] = "CONFIRMED"
    _write_rows_preserving_header(path, rows)


def _m1_main_a_updates() -> dict[str, dict[str, str]]:
    return {
        "1": {"protocol": "PWR", "role": "source", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "500"},
        "2": {"protocol": "UART", "role": "tx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "20"},
        "3": {"protocol": "UART", "role": "rx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "20"},
    }


def _subb0_confirmed_updates() -> dict[str, dict[str, str]]:
    return {
        "1": {"protocol": "PWR", "role": "sink", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "200"},
        "2": {"protocol": "UART", "role": "rx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "20"},
        "3": {"protocol": "UART", "role": "tx", "voltage_nom_mv": "3300", "max_tolerant_mv": "3600", "current_ma": "20"},
    }


def _run_cli_inproc(argv: list[str]) -> tuple[int, str, str]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out_buf), patch("sys.stderr", err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


class RoleInheritanceUnitTests(unittest.TestCase):
    def test_strict_quadruple_match_inherits_as_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row(
                    "J1", "2", "UART_TX", "U2.2;U1.1", status="CONFIRMED",
                    protocol="UART", role="tx", voltage_nom_mv="3300",
                    max_tolerant_mv="3600", current_ma="25", signal="TX", notes="旧版人工确认",
                ),
            ])
            current = [
                _role_row("J1", "2", "UART_TX", "U1.1;U2.2", status="SUGGESTED_CONFIRM",
                          voltage_nom_mv="TODO", max_tolerant_mv="TODO", current_ma="TODO",
                          notes="当前草稿备注"),
            ]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

            self.assertEqual((result.inherited_count, result.changed_count), (1, 0))
            inherited = result.rows[0]
            self.assertEqual(inherited["confirm_status"], "CONFIRMED")
            self.assertEqual(
                (inherited["protocol"], inherited["role"], inherited["signal"]),
                ("UART", "tx", "TX"),
            )
            self.assertEqual(
                (inherited["voltage_nom_mv"], inherited["max_tolerant_mv"], inherited["current_ma"]),
                ("3300", "3600", "25"),
            )
            self.assertIn("inherited_from=revA:J1.2", inherited["notes"])
            self.assertIn("当前草稿备注", inherited["notes"])
            # Input rows are not mutated; the caller decides when to persist.
            self.assertEqual(current[0]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertEqual(result.summary()["inherited_count"], 1)
            self.assertIn("connector_ref,cavity,net_name", roles_csv_text(result.rows))

    def test_cross_connector_mapping_inherits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row("J1", "3", "SENSOR_SDA", "U1.5", status="CONFIRMED", protocol="I2C", role="sda"),
            ])
            current = [_role_row("J2", "3", "SENSOR_SDA", "U1.5", status="TODO", protocol="TODO", role="TODO")]
            result = apply_role_inheritance(
                current, prev_roles_csv=prev_csv, prev_board_label="oldB", conn_ref_map={"J2": "J1"},
            )

            self.assertEqual(result.inherited_count, 1)
            self.assertEqual(result.rows[0]["confirm_status"], "CONFIRMED")
            self.assertIn("inherited_from=oldB:J1.3", result.rows[0]["notes"])
            self.assertEqual(result.rows[0]["protocol"], "I2C")

    def test_anonymous_eda_nets_are_never_auto_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for net in ("$1N12", "NETU1_2"):
                with self.subTest(net=net):
                    prev_csv = _write_roles_csv(Path(tmp) / f"prev_{net[1:]}.csv", [
                        _role_row("J1", "2", net, "U1.1", status="CONFIRMED"),
                    ])
                    current = [_role_row("J1", "2", net, "U1.1", status="TODO", protocol="TODO", role="TODO")]
                    result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

                    self.assertEqual(result.inherited_count, 0)
                    self.assertEqual(result.rows[0]["confirm_status"], "TODO")
                    self.assertNotIn("inherited_from=", result.rows[0]["notes"])

    def test_device_pins_change_blocks_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row("J1", "2", "VCC_3V3", "U1.1", status="CONFIRMED", protocol="PWR", role="source",
                          voltage_nom_mv="3300", max_tolerant_mv="3600"),
            ])
            current = [_role_row("J1", "2", "VCC_3V3", "U2.5", status="SUGGESTED_CONFIRM", protocol="PWR",
                                 role="source", voltage_nom_mv="TODO", max_tolerant_mv="TODO")]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

            self.assertEqual(result.inherited_count, 0)
            self.assertEqual(result.changed_count, 1)
            self.assertEqual(result.rows[0]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertEqual(result.rows[0]["voltage_nom_mv"], "TODO")
            self.assertNotIn("inherited_from=", result.rows[0]["notes"])

    def test_cavity_swap_keeps_stable_pins_and_blocks_swapped_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "subB0_roles.csv", [
                _role_row("J1", "1", "3V3", "U1.1", status="CONFIRMED", protocol="PWR", role="sink",
                          voltage_nom_mv="3300", max_tolerant_mv="3600", current_ma="200", signal="3V3"),
                _role_row("J1", "2", "SUB_RX", "U1.4", status="CONFIRMED", protocol="UART", role="rx"),
                _role_row("J1", "3", "SUB_TX", "U1.3", status="CONFIRMED", protocol="UART", role="tx"),
                _role_row("J1", "4", "GND", "U1.2", status="CONFIRMED", protocol="GND", role="gnd",
                          voltage_nom_mv="0", max_tolerant_mv="0", current_ma="", signal="GND"),
            ])
            current = [
                _role_row("J1", "1", "3V3", "U1.1", status="SUGGESTED_CONFIRM", protocol="PWR", role="TODO",
                          voltage_nom_mv="TODO", max_tolerant_mv="TODO", current_ma="TODO", signal="3V3"),
                _role_row("J1", "2", "SUB_TX", "U1.3", status="SUGGESTED_CONFIRM", protocol="UART", role="tx"),
                _role_row("J1", "3", "SUB_RX", "U1.4", status="SUGGESTED_CONFIRM", protocol="UART", role="rx"),
                _role_row("J1", "4", "GND", "U1.2", status="TODO", protocol="TODO", role="TODO",
                          voltage_nom_mv="TODO", max_tolerant_mv="TODO", current_ma="TODO", signal="GND"),
            ]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="subB0")

            self.assertEqual(result.inherited_count, 2)
            self.assertEqual(result.changed_count, 2)
            self.assertEqual([r["confirm_status"] for r in result.rows], ["CONFIRMED", "SUGGESTED_CONFIRM", "SUGGESTED_CONFIRM", "CONFIRMED"])
            self.assertIn("inherited_from=subB0:J1.1", result.rows[0]["notes"])
            self.assertIn("inherited_from=subB0:J1.4", result.rows[3]["notes"])
            for idx in (1, 2):
                self.assertNotIn("inherited_from=", result.rows[idx]["notes"])
                self.assertIn("网络自旧版孔位迁移，请人工核对", result.rows[idx]["notes"])
            self.assertEqual(result.rows[2]["protocol"], "UART")

    def test_unconfirmed_or_todo_rows_are_not_adopted_and_new_holes_stay_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row("J1", "2", "SIG_A", "U1.1", status="SUGGESTED_CONFIRM"),
                _role_row("J1", "3", "SIG_B", "U1.2", status="CONFIRMED", current_ma="TODO"),
            ])
            current = [
                _role_row("J1", "2", "SIG_A", "U1.1", status="TODO", protocol="TODO", role="TODO"),
                _role_row("J1", "3", "SIG_B", "U1.2", status="SUGGESTED_CONFIRM"),
                _role_row("J1", "9", "BRAND_NEW_NET", "U9.1", status="TODO", protocol="TODO", role="TODO"),
            ]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

            self.assertEqual((result.inherited_count, result.changed_count), (0, 0))
            self.assertEqual([r["confirm_status"] for r in result.rows], ["TODO", "SUGGESTED_CONFIRM", "TODO"])
            for row in result.rows:
                self.assertNotIn("inherited_from=", row["notes"])

    def test_moved_note_not_added_when_same_pin_still_has_that_net(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row("J1", "2", "SIG_A", "U1.1", status="CONFIRMED"),
                _role_row("J1", "3", "SIG_A", "U1.2", status="CONFIRMED"),
            ])
            current = [_role_row("J1", "2", "SIG_A", "U9.9", status="SUGGESTED_CONFIRM")]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

            self.assertEqual(result.inherited_count, 0)
            self.assertEqual(result.changed_count, 1)
            self.assertNotIn("网络自旧版孔位迁移，请人工核对", result.rows[0]["notes"])

    def test_previous_table_missing_electrical_columns_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = Path(tmp) / "minimal_prev.csv"
            with prev_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh, lineterminator="\n")
                writer.writerow(("connector_ref", "cavity", "net_name", "device_pins", "confirm_status"))
                writer.writerow(("J1", "2", "SIG_A", "U1.1", "CONFIRMED"))
            current = [_role_row("J1", "2", "SIG_A", "U1.1", status="SUGGESTED_CONFIRM")]
            with self.assertRaises(ValueError):
                apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")

    def test_confirmed_previous_row_with_empty_electrical_role_is_not_inherited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = _write_roles_csv(Path(tmp) / "prev.csv", [
                _role_row("J1", "2", "SIG_A", "U1.1", status="CONFIRMED", protocol="", role=""),
            ])
            current = [_role_row("J1", "2", "SIG_A", "U1.1", status="TODO", protocol="TODO", role="TODO")]
            result = apply_role_inheritance(current, prev_roles_csv=prev_csv, prev_board_label="revA")
            self.assertEqual(result.inherited_count, 0)
            self.assertEqual(result.rows[0]["confirm_status"], "TODO")


class RoleInheritanceIntegrationTests(unittest.TestCase):
    def _confirmed_subb0_csv(self, tmp_dir: Path) -> Path:
        draft_dir = tmp_dir / "draft_ws"
        init_workspace_scaffold(
            draft_dir,
            host_specs=[f"mainA={MAIN_A_EXPORT}"],
            target_specs=[f"subB0={SUB_B0_EXPORT}"],
        )
        draft_csv = draft_dir / "roles_subB0.csv"
        _confirm_generated_csv(draft_csv, _subb0_confirmed_updates())
        confirmed_csv = tmp_dir / "confirmed_roles_subB0.csv"
        confirmed_csv.write_bytes(draft_csv.read_bytes())
        return confirmed_csv

    def test_workspace_init_inherit_roles_binds_ready_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            confirmed_csv = self._confirmed_subb0_csv(tmp_dir)
            out_dir = tmp_dir / "ws_inherit"
            summary = init_workspace_scaffold(
                out_dir,
                host_specs=[f"mainA={MAIN_A_EXPORT}"],
                target_specs=[f"subB0={SUB_B0_EXPORT}"],
                inherit_roles={"subB0": confirmed_csv},
            )

            by_board = {b["board_id"]: b for b in summary["boards"]}
            self.assertEqual(by_board["subB0"]["role_inheritance"]["inherited_count"], 3)
            self.assertEqual(by_board["subB0"]["todo_rows"], 0)
            subb0_rows = {r["cavity"]: r for r in _read_roles_csv(out_dir / "roles_subB0.csv")}
            self.assertEqual(subb0_rows["1"]["confirm_status"], "CONFIRMED")
            self.assertIn("inherited_from=subB0:J1.1", subb0_rows["1"]["notes"])
            self.assertEqual(subb0_rows["4"]["confirm_status"], "AUTO_SAFE")

            ws_doc = json.loads((out_dir / "workspace.json").read_text(encoding="utf-8"))
            boards = {b["board_id"]: b for b in ws_doc["boards"]}
            self.assertEqual(boards["subB0"].get("role_table"), "roles_subB0.csv")
            self.assertNotIn("role_table", boards["mainA"])

            html_text = (out_dir / "roles_editor.html").read_text(encoding="utf-8")
            self.assertIn("已继承确认", html_text)
            self.assertIn("badge-inherited", html_text)
            match = re.search(r'<script type="application/json" id="roles-editor-data">(.*?)</script>', html_text, re.S)
            self.assertIsNotNone(match)
            embedded = json.loads(match.group(1))
            subb0_board = next(b for b in embedded["boards"] if b["board_id"] == "subB0")
            subb0_rows = {r["cavity"]: r for r in subb0_board["rows"]}
            self.assertEqual(subb0_rows["1"]["confirm_status"], "CONFIRMED")
            self.assertIn("inherited_from=subB0:J1.1", subb0_rows["1"]["notes"])

    def test_workspace_init_cli_accepts_repeated_inherit_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            confirmed_csv = self._confirmed_subb0_csv(tmp_dir)
            out_dir = tmp_dir / "ws_cli_inherit"
            rc, out, err = _run_cli_inproc([
                "workspace", "init",
                "--out-dir", str(out_dir),
                "--host", f"mainA={MAIN_A_EXPORT}",
                "--target", f"subB0={SUB_B0_EXPORT}",
                "--inherit-roles", f"subB0={confirmed_csv}",
                "--json",
            ])
            self.assertEqual(rc, EXIT_OK, err)
            payload = json.loads(out)
            by_board = {b["board_id"]: b for b in payload["boards"]}
            self.assertEqual(by_board["subB0"]["role_inheritance"]["inherited_count"], 3)

    def test_diff_epro2_inherit_old_roles_requires_only_swapped_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "diff_inherit"

            p1 = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            )
            self.assertEqual(p1.returncode, EXIT_NEEDS_CONFIRMATION, p1.stderr)
            ws_dir = out_dir / "workspace"
            _confirm_generated_csv(ws_dir / "roles_mainA.csv", _m1_main_a_updates())

            confirmed_csv = tmp_dir / "confirmed_roles_subB0.csv"
            old_rows = _read_roles_csv(ws_dir / "roles_subB0.csv")
            for row in old_rows:
                if row["cavity"] in _subb0_confirmed_updates():
                    row.update(_subb0_confirmed_updates()[row["cavity"]])
                    row["confirm_status"] = "CONFIRMED"
            _write_rows_preserving_header(confirmed_csv, old_rows)

            conf_file = tmp_dir / "changed_pins.json"
            conf_file.write_text(json.dumps({
                "schema": "role-confirmations/1",
                "workspace_id": "diff_inherit",
                "confirmations": [
                    {"board_id": "subB1", "connector_ref": "J1", "pin": "2", "role": "tx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20},
                    {"board_id": "subB1", "connector_ref": "J1", "pin": "3", "role": "rx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            p2 = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--inherit-old-roles", str(confirmed_csv),
                    "--confirmations", str(conf_file),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            )
            self.assertEqual(p2.returncode, EXIT_OK, p2.stderr)
            payload = json.loads(p2.stdout)
            self.assertEqual(payload["verdict"], "REPIN")
            self.assertEqual(payload["pending_count"], 0)
            inheritance = payload["role_inheritance"]
            self.assertEqual(inheritance["inherited_count"], 4)
            self.assertEqual(inheritance["old_board"]["inherited_count"], 3)
            self.assertEqual(inheritance["new_board"]["inherited_count"], 1)
            self.assertEqual(
                inheritance["new_board"]["todo_rows"] + inheritance["new_board"]["suggested_rows"], 2,
            )

    def test_fresh_diff_epro2_reports_old_and_new_inherited_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            draft_dir = tmp_dir / "draft_ws"
            init_workspace_scaffold(
                draft_dir,
                host_specs=[f"mainA={MAIN_A_EXPORT}"],
                target_specs=[f"subB0={SUB_B0_EXPORT}"],
            )
            confirmed_csv = tmp_dir / "confirmed_roles_subB0.csv"
            _confirm_generated_csv(draft_dir / "roles_subB0.csv", _subb0_confirmed_updates())
            confirmed_csv.write_bytes((draft_dir / "roles_subB0.csv").read_bytes())

            out_dir = tmp_dir / "fresh_run"
            proc = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--inherit-old-roles", str(confirmed_csv),
                    "--old-target-conn", "J1",
                    "--new-target-conn", "J1",
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            )
            self.assertEqual(proc.returncode, EXIT_NEEDS_CONFIRMATION, proc.stderr)
            report = json.loads(proc.stdout)["role_inheritance"]
            self.assertEqual(report["old_board"]["inherited_count"], 3)
            self.assertEqual(report["new_board"]["inherited_count"], 1)
            self.assertEqual(report["inherited_count"], 4)
            self.assertEqual(report["remaining_pending_count"], 2)
            self.assertEqual(report["new_board_status"], "applied")
            new_rows = {r["cavity"]: r for r in _read_roles_csv(out_dir / "workspace" / "roles_subB1.csv")}
            self.assertEqual(new_rows["1"]["confirm_status"], "CONFIRMED")
            self.assertIn("inherited_from=subB0:J1.1", new_rows["1"]["notes"])

            html_text = (out_dir / "workspace" / "roles_editor.html").read_text(encoding="utf-8")
            match = re.search(r'<script type="application/json" id="roles-editor-data">(.*?)</script>', html_text, re.S)
            self.assertIsNotNone(match)
            embedded = json.loads(match.group(1))
            subb1_board = next(b for b in embedded["boards"] if b["board_id"] == "subB1")
            subb1_rows = {r["cavity"]: r for r in subb1_board["rows"]}
            self.assertEqual(subb1_rows["1"]["confirm_status"], "CONFIRMED")
            self.assertTrue(any(r.get("inferred") for r in subb1_board["rows"]))
            self.assertTrue(any(r.get("peer_ic_pins") for r in subb1_board["rows"]))

    def test_diff_epro2_skips_new_board_when_old_board_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "skip_run"
            subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            )
            ws_dir = out_dir / "workspace"
            prev_rows = _read_roles_csv(ws_dir / "roles_subB0.csv")
            for row in prev_rows:
                if row["cavity"] in _subb0_confirmed_updates():
                    row.update(_subb0_confirmed_updates()[row["cavity"]])
                    row["confirm_status"] = "CONFIRMED"
            prev_rows[1]["net_name"] = "RENAMED_SUB_RX"
            partial_csv = tmp_dir / "partial_subB0.csv"
            _write_rows_preserving_header(partial_csv, prev_rows)
            new_before = (ws_dir / "roles_subB1.csv").read_bytes()

            proc = subprocess.run(
                [
                    sys.executable, "-B", "-m", "harness", "diff-epro2",
                    "--host", str(MAIN_A_EXPORT),
                    "--old", str(SUB_B0_EXPORT),
                    "--new", str(SUB_B1_EXPORT),
                    "--out-dir", str(out_dir),
                    "--inherit-old-roles", str(partial_csv),
                    "--json",
                ],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            )
            self.assertEqual(proc.returncode, EXIT_NEEDS_CONFIRMATION, proc.stderr)
            report = json.loads(proc.stdout)["role_inheritance"]
            self.assertEqual(report["new_board_status"], "skipped_old_board_not_ready")
            self.assertIsNone(report["new_board"])
            self.assertEqual(report["old_board"]["inherited_count"], 2)
            self.assertEqual(report["remaining_pending_count"], 1)
            self.assertEqual((ws_dir / "roles_subB1.csv").read_bytes(), new_before)


class RolesEditorInheritedBadgeTests(unittest.TestCase):
    def test_editor_js_marks_confirmed_inherited_rows_and_excludes_them_from_pending(self) -> None:
        js_text = (ROOT / "harness" / "reporting" / "templates" / "roles_editor.js").read_text(encoding="utf-8")
        self.assertIn("已继承确认", js_text)
        self.assertIn("inherited_from=", js_text)
        self.assertIn("badge-inherited", js_text)
        self.assertIn('st === "CONFIRMED"', js_text)


if __name__ == "__main__":
    unittest.main()
