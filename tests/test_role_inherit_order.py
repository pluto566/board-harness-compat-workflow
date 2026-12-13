"""diff-epro2 integration test split from test_role_inherit to keep modules under the line cap."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK
from tests.test_u2_diff_epro2 import _rate_test_inventory
from tests.test_role_inherit import (
    MAIN_A_EXPORT,
    ROOT,
    SUB_B0_EXPORT,
    SUB_B1_EXPORT,
    _confirm_generated_csv,
    _m1_main_a_updates,
    _read_roles_csv,
    _subb0_confirmed_updates,
    _write_rows_preserving_header,
)


class DiffEpro2InheritanceOrderTests(unittest.TestCase):
    def test_diff_epro2_inherit_old_roles_requires_only_swapped_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "diff_inherit"
            base_argv = [
                sys.executable, "-B", "-m", "harness", "diff-epro2",
                "--host", str(MAIN_A_EXPORT), "--old", str(SUB_B0_EXPORT),
                "--new", str(SUB_B1_EXPORT), "--out-dir", str(out_dir), "--json",
            ]
            p1 = subprocess.run(base_argv, cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", timeout=60, check=False)
            self.assertEqual(p1.returncode, EXIT_NEEDS_CONFIRMATION, p1.stderr)
            ws_dir = out_dir / "workspace"
            _rate_test_inventory(ws_dir)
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
                "workspace_id": json.loads((ws_dir / "workspace.json").read_bytes())["workspace_id"],
                "confirmations": [
                    {"board_id": "subB1", "connector_ref": "J1", "pin": "2", "role": "tx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20},
                    {"board_id": "subB1", "connector_ref": "J1", "pin": "3", "role": "rx",
                     "voltage_nom_mv": 3300, "max_tolerant_mv": 3600, "current_ma": 20},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            p2 = subprocess.run([
                *base_argv, "--inherit-old-roles", str(confirmed_csv),
                "--confirmations", str(conf_file),
            ], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
            self.assertEqual(p2.returncode, EXIT_OK, p2.stderr)
            payload = json.loads(p2.stdout)
            self.assertEqual(payload["verdict"], "REPIN")
            self.assertEqual(payload["pending_count"], 0)
            inheritance = payload["role_inheritance"]
            self.assertEqual(inheritance["inherited_count"], 4)
            self.assertEqual(inheritance["old_board"]["inherited_count"], 3)
            self.assertEqual(inheritance["new_board"]["inherited_count"], 1)
            # Confirmations now land before inheritance, so the two swapped pins are already
            # CONFIRMED when the new board is audited instead of remaining pending in the report.
            self.assertEqual(
                inheritance["new_board"]["todo_rows"] + inheritance["new_board"]["suggested_rows"], 0,
            )


if __name__ == "__main__":
    unittest.main()
