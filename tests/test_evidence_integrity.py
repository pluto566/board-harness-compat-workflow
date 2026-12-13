"""Independent evidence / role confirmations must agree across all entry points."""

import csv
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.adapters import JlcedaV2Adapter, KiCadNetAdapter, infer_electrical_attr
from harness.catalog import ConnectorCatalog
from harness.evidence import init_workspace_scaffold, load_workspace_manifest, parse_harness_topology
from harness.evidence.role_confirm import confirm_board_roles
from harness.evidence.role_inherit import apply_role_inheritance, roles_csv_text
from harness.io_utils import ConfirmationRequiredV2, ReadOnceStore
from harness.mcp_tools import dispatch_tool
from tests.test_eda_adapters_guards import _make_kicad_net
from tests.test_u2_diff_epro2 import _m1_confirmations_payload, _run_cli_inproc


EXPORTS = Path(__file__).resolve().parents[1] / "exports"


class EvidenceIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = self.root / "workspace.json"
        self.cache = self.root / "cache"

    def write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def cli(self, *args):
        code, out, err = _run_cli_inproc([*map(str, args), "--json"])
        self.assertTrue(out, err)
        return code, json.loads(out)

    def begin_diff(self):
        args = ["diff-epro2", "--host", EXPORTS / "mainA", "--old", EXPORTS / "subB0",
                "--new", EXPORTS / "subB1", "--out-dir", self.root / "diff"]
        code, pending = self.cli(*args)
        self.assertEqual((code, pending["pending_count"]), (4, 9))
        self.ws = Path(pending["workspace_manifest"])
        return args

    def test_unbound_draft_is_not_a_verified_workspace(self):
        self.begin_diff()
        for args in (["workspace", "verify", self.ws],
                     ["review", "--workspace", self.ws, "--case", EXPORTS.parent / "cases/case02_repin.json"]):
            code, doc = self.cli(*args)
            self.assertEqual((code, doc["issues"][0]["code"]), (4, "UNCONFIRMED_ROLE_TABLE"))

    def test_stale_and_unversioned_files_never_write(self):
        args = self.begin_diff()
        files = [self.ws, *self.ws.parent.glob("roles_*.csv")]
        original = [p.read_bytes() for p in files]
        wrong = _m1_confirmations_payload()
        correct = dict(wrong, workspace_id=json.loads(original[0])["workspace_id"])
        for payload in (dict(wrong, workspace_id="diff-epro2-" + "0"*64), wrong,
                        wrong["confirmations"], dict(wrong, workspace_id=None)):
            f = self.write(self.root / "input.json", payload)
            for call in (args + ["--confirmations", f],
                         ["confirm-roles", "--workspace", self.ws, "--from-file", f]):
                code, doc = self.cli(*call)
                self.assertEqual((code, doc["issues"][0]["code"]), (4, "STALE_ROLE_CONFIRMATIONS"))
            result, failed = dispatch_tool("confirm_board_roles", {
                "workspace_path": str(self.ws), "confirmations_file": str(f),
            })
            self.assertTrue(failed)
            self.assertEqual(result["error_code"], "STALE_ROLE_CONFIRMATIONS")
            self.assertEqual([p.read_bytes() for p in files], original)
        code, done = self.cli("confirm-roles", "--workspace", self.ws, "--from-file",
                              self.write(self.root / "valid.json", correct))
        self.assertEqual((code, done["ready"]), (0, True))
        self.assertEqual(self.cli("workspace", "verify", self.ws)[0], 0)
        confirmed = [p.read_bytes() for p in files]
        code, doc = self.cli(*args, "--confirmations", f, "--overwrite")
        self.assertEqual((code, doc["issues"][0]["code"]), (4, "STALE_ROLE_CONFIRMATIONS"))
        self.assertEqual([p.read_bytes() for p in files], confirmed)

    def test_stale_copied_source_never_writes_and_incomplete_sheet_never_verifies(self):
        self.begin_diff()
        manifest = json.loads(self.ws.read_bytes())
        payload = self.write(self.root / "valid.json", _m1_confirmations_payload(self.ws))
        copied = self.ws.parent / manifest["boards"][0]["source"]
        original = copied.read_bytes()
        roles = self.ws.parent / "roles_mainA.csv"
        pending = roles.read_bytes()
        copied.write_bytes(original + b" ")
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            confirm_board_roles(workspace_path=self.ws, confirmations_file=payload)
        self.assertEqual(ctx.exception.issue.code, "STALE_ROLE_CONFIRMATIONS")
        self.assertEqual(roles.read_bytes(), pending)
        copied.write_bytes(original)
        confirm_board_roles(workspace_path=self.ws, confirmations_file=payload)
        lines = roles.read_bytes().splitlines(keepends=True)
        roles.write_bytes(b"".join(lines[:2] + lines[3:]))
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            load_workspace_manifest(self.ws)
        self.assertEqual(ctx.exception.issue.code, "UNCONFIRMED_ROLE_TABLE")

    def test_multiple_available_netlists_require_explicit_selection(self):
        data = self.make_manifest()
        shutil.copyfile(self.root / "subB0.net", self.root / "other.net")
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            load_workspace_manifest(self.ws)
        self.assertEqual(ctx.exception.issue.code, "AMBIGUOUS_NETLIST")
        data["boards"][0]["netlist"] = "subB0.net"
        self.write(self.ws, data)
        self.assertIn("netlist", load_workspace_manifest(self.ws).workspace.get_board("A").digests_dict())

    def test_same_directory_different_source_has_new_identity(self):
        old, new = (EXPORTS / d for d in ("subB0", "subB1"))
        init_workspace_scaffold(self.root, host_specs=[f"host={old}"])
        old_id = json.loads(self.ws.read_bytes())["workspace_id"]
        init_workspace_scaffold(self.root, host_specs=[f"host={new}"], overwrite=True)
        self.assertNotEqual(old_id, json.loads(self.ws.read_bytes())["workspace_id"])

    def test_extended_electrical_values_survive_confirmation_and_inheritance(self):
        init_workspace_scaffold(self.root, host_specs=[f"mainA={EXPORTS / 'mainA'}"])
        entries = _m1_confirmations_payload()["confirmations"][:3]
        attrs = dict(bus_group="UART_A", isolation_domain="ISO_SENSOR", voltage_min_mv=3200,
                     voltage_max_mv=3400, diff_pair_id="A", active_low=False,
                     pinmux_group="M", direction="out", pull_type="up")
        entries[1].update(attrs)
        confirm_board_roles(workspace_path=self.ws, confirmations=entries)
        roles = self.root / "roles_mainA.csv"
        with roles.open(encoding="utf-8") as stream:
            confirmed = list(csv.DictReader(stream))
        previous = confirmed[1]
        pending = {key: value for key, value in previous.items() if key not in attrs}
        pending.update(confirm_status="TODO", role="TODO")
        inherited = apply_role_inheritance([pending], prev_roles_csv=roles)
        self.assertEqual(inherited.inherited_count, 1)
        saved = next(csv.DictReader(io.StringIO(roles_csv_text(inherited.rows))))
        expected = infer_electrical_attr(previous["net_name"], override={**previous, **attrs})
        self.assertEqual(infer_electrical_attr(previous["net_name"], override=previous), expected)
        self.assertEqual(infer_electrical_attr(previous["net_name"], override=saved), expected)

    def test_invalid_new_voltage_window_does_not_partially_write(self):
        self.begin_diff()
        table = self.ws.parent / "roles_mainA.csv"
        before = table.read_bytes()
        entries = _m1_confirmations_payload()["confirmations"]
        entries[-1].update(voltage_min_mv=3400, voltage_max_mv=3200)
        with self.assertRaises(ConfirmationRequiredV2):
            confirm_board_roles(workspace_path=self.ws, confirmations=entries)
        self.assertEqual(table.read_bytes(), before)

    def make_manifest(self):
        for name in ("export.json", "subB0.net"):
            shutil.copyfile(EXPORTS / "subB0" / name, self.root / name)
        board = dict(board_id="A", role="host", revision="A1", adapter="jlceda-v2", source="export.json")
        manifest = dict(schema="harness-workspace/2", workspace_id="test", boards=[board])
        self.write(self.ws, manifest)
        return manifest

    def test_cache_identity_covers_revision_and_role_even_with_identical_files(self):
        data = self.make_manifest()
        first = load_workspace_manifest(self.ws, cache_dir=self.cache)
        self.assertEqual(first.workspace.get_board("A").role, "host")
        changed = dict(data["boards"][0], role="daughter", revision="A2")
        self.write(self.ws, dict(data, boards=[changed]))
        second = load_workspace_manifest(self.ws, cache_dir=self.cache)
        self.assertNotEqual(first.workspace.snapshot_id, second.workspace.snapshot_id)
        self.write(self.ws, data)
        self.assertEqual(first.workspace, load_workspace_manifest(self.ws, cache_dir=self.cache).workspace)
        self.assertEqual(first.workspace, load_workspace_manifest(self.ws).workspace)

    def test_detects_implicit_netlist_change_and_parses_only_hashed_bytes(self):
        self.make_manifest()
        net = self.root / "subB0.net"
        stale = net.read_bytes().replace(b"SUB_RX ", b"ALT_RX ", 1)
        load = ReadOnceStore.load

        def change_file_after_snapshot(*args, **kwargs):
            store = load(*args, **kwargs)
            net.write_bytes(stale)
            return store

        with patch.object(ReadOnceStore, "load", side_effect=change_file_after_snapshot):
            loaded = load_workspace_manifest(self.ws, cache_dir=self.cache)
            self.assertEqual(loaded.workspace.get_board("A").get_connector("J1").pin_map()["2"].net_name, "SUB_RX")
        for cache in (self.cache, None):
            with self.assertRaises(ConfirmationRequiredV2) as exc:
                load_workspace_manifest(self.ws, cache_dir=cache)
            self.assertEqual(exc.exception.issue.code, "NET_MISMATCH")

    def test_conflicting_pad_is_blocked_in_either_order(self):
        self.make_manifest()
        path = self.root / "export.json"
        original = path.read_bytes()
        for index in (0, 4):
            data = json.loads(original)
            pads = data["pcbComponents"][0]["pads"]
            pads.insert(index, dict(pads[1], net="GND"))
            self.write(path, data)
            with self.assertRaises(ConfirmationRequiredV2) as ctx:
                load_workspace_manifest(self.ws)
            self.assertEqual(ctx.exception.issue.code, "PAD_NET_CONFLICT")

    def test_blank_auxiliary_pads_preserve_one_named_net_without_inventing_a_position(self):
        self.make_manifest()
        path = self.root / "export.json"
        original = path.read_bytes()
        for index in (0, 4):
            data = json.loads(original)
            pads = data["pcbComponents"][0]["pads"]
            pads.insert(index, dict(pads[1], net="", x=220))
            self.write(path, data)
            pin = load_workspace_manifest(self.ws).workspace.get_board("A").get_connector("J1").pin_map()["2"]
            self.assertEqual(pin.net_name, "SUB_RX")
            self.assertIsNone(pin.x_um)

    def test_true_disconnection_cannot_be_overridden_by_a_signal_role(self):
        path = self.root / "export.json"
        data = dict(schema="board-export/1", errors=[], schComponents=[
            dict(designator="J1", pins=[dict(pinNumber="1", noConnected=True)])],
            pcbComponents=[dict(designator="J1", pads=[dict(padNumber="1", net="")])])
        self.write(path, data)
        roles = {"by_pin": {"J1.1": dict(protocol="UART", role="rx", net_name="RX")}}
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            JlcedaV2Adapter().load_board(path, board_id="B", catalog=ConnectorCatalog.builtin(), role_table=roles)
        self.assertEqual(ctx.exception.issue.code, "ENDPOINT_NET")
        data["pcbComponents"][0]["pads"][0].update(net="RX")
        self.write(path, data)
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            JlcedaV2Adapter().parse_graph(path, board_id="B")
        self.assertEqual(ctx.exception.issue.code, "NET_MISMATCH")

    def test_non_orthogonal_kicad_footprints_are_not_rounded(self):
        path = self.root / "board.kicad_net"
        path.write_text(_make_kicad_net([("J1", 4)]), encoding="utf-8")
        for deg in (45, 89.6):
            for ref in ("U1", "J1"):
                path.with_suffix(".kicad_pcb").write_text(
                    f'(kicad_pcb (footprint "Test" (layer "F.Cu") (at 10 20 {deg}) '
                    f'(property "Reference" "{ref}") (pad "1" smd rect (at 1 0))))', encoding="utf-8")
                graph = KiCadNetAdapter().parse_graph(path, board_id="A")
                self.assertEqual(graph.components[ref].rotation_deg, deg)
                self.assertIsNone(graph.components[ref].pins[0].x_um)
                if ref == "U1":
                    art = KiCadNetAdapter().load_board(path, board_id="A", catalog=ConnectorCatalog.builtin())
                    self.assertEqual(art.get_connector("J1").pin_map()["1"].net_name, "GND")
                else:
                    with self.assertRaises(ConfirmationRequiredV2) as ctx:
                        KiCadNetAdapter().load_board(path, board_id="A", catalog=ConnectorCatalog.builtin())
                    self.assertIn("J1", str(ctx.exception))
                    self.assertIn(str(deg), str(ctx.exception))

    def test_inventory_parked_is_boolean(self):
        init_workspace_scaffold(self.root, host_specs=[f"mainA={EXPORTS / 'mainA'}"],
                                target_specs=[f"subB0={EXPORTS / 'subB0'}"])
        data = json.loads((self.root / "harness_H01.json").read_bytes())
        terminal = data["conductors"][0]["terminals"][0]
        terminal["parked"] = False
        self.assertFalse(parse_harness_topology(data, "test").conductors[0].terminals[0].parked)
        terminal["parked"] = "false"
        with self.assertRaises(ConfirmationRequiredV2):
            parse_harness_topology(data, "test")

    def test_inventory_cannot_self_assert_measurement(self):
        data = self.make_manifest()
        inventory = dict(schema="harness-inventory/2", harness_id="H01", continuity_tier="measured",
                         ends=[dict(end_id=end, housing_part="XHP-4") for end in ("A", "B")], conductors=[])
        self.write(self.root / "H01.json", inventory)
        self.write(self.ws, dict(data, harnesses=["H01.json"]))
        ws = load_workspace_manifest(self.ws).workspace
        self.assertEqual(ws.get_harness("H01").continuity_tier, "unmeasured")
