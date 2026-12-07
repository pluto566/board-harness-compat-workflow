import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from harness.legacy.evidence import verify_evidence
from harness.legacy.export import export_bundle
from harness.legacy.m2_snapshot import RUN_MANIFEST, approval_path, read_eda_snapshot, receipt_path
from harness.legacy.snapshot import ConfirmationRequired, export_paths, project_paths, read_snapshot
from tests.legacy.m2_core import _with_reapproved_manifest


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        self.requested = self.path / "eda01"
        self.approvals = self.path / "trust"
        self.baseline = read_snapshot()
        self.sessions = {}
        self.closed = []
        self.skip_net = self.fail_close = self.wrong_path = self.old_capture = False
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch("harness.legacy.export.exe_path", return_value="mock-lceda"))
        self.enterContext(patch("harness.legacy.export.capture", side_effect=self.fake_cli))
        self.enterContext(patch("harness.legacy.export.approval_path", side_effect=self.local_approval))

    def local_approval(self, run_id):
        return approval_path(run_id, self.approvals)

    def fake_cli(self, command, timeout):
        verb = command[1]
        code = 0
        if verb == "open":
            path = command[3]
            session = f"session-{Path(path).stem}"
            self.sessions[session] = Path(path)
            value = {"sessionId": session, "path": path + ".old" if self.wrong_path else path, "headless": True}
        elif verb == "invoke":
            args = json.loads(command[-1])
            value = self.mock_export(self.sessions[command[3]].stem, args)
        elif verb == "session" and command[2] == "close":
            session = command[4]
            self.closed.append(session)
            code = int(self.fail_close)
            value = {"sessionId": session, "status": "closed"}
        else:
            self.fail(f"Unexpected mock command: {command}")
        return SimpleNamespace(returncode=code, stdout=json.dumps({"ok": code == 0, "value": value}), stderr="")

    def mock_export(self, board, args):
        output, net_path, _ = export_paths(board)
        data = self.baseline.json(output)
        source = self.baseline.bindings[board]
        project = {"name": board, "uuid": f"mock-project-{board}"}
        data.update(project=project, capture={
            "runId": "stale-run" if self.old_capture else args["runId"], "client": True, "editorVersion": "mock-only",
            "schematicTab": f"{source['sheet_uuid']}@{project['uuid']}",
            "pcbTab": f"{source['pcb_uuid']}@{project['uuid']}", "pcbProject": project,
            "boards": [{"uuid": source["board_uuid"], "projectUuid": project["uuid"],
                        "schematicUuid": source["schematic_uuid"], "pcbUuid": source["pcb_uuid"]}],
        })
        net = self.baseline.files[net_path]
        if not self.skip_net:
            Path(args["protel2Path"]).write_bytes(net)
        return {"export": data, "netlistBytes": list(net)}

    def assert_unsealed(self, code):
        with self.assertRaises(ConfirmationRequired) as caught:
            export_bundle(self.requested)
        self.assertEqual(caught.exception.issue.code, code)
        self.assertFalse((self.requested / RUN_MANIFEST).exists())
        self.assertFalse(self.approvals.exists())

    def test_export_allocates_a_distinct_directory_and_replays_from_independent_approval(self):
        self.requested.mkdir()
        (self.requested / "keep.txt").write_bytes(b"keep")
        root, expected, version = export_bundle(self.requested)
        self.assertEqual(root.name, "eda01-02")
        self.assertEqual((self.requested / "keep.txt").read_bytes(), b"keep")
        self.assertEqual(version, "mock-only")
        self.assertEqual(read_eda_snapshot(root, self.baseline, trust_root=self.approvals).snapshot_id, expected)
        self.assertEqual(verify_evidence(snapshot_path=root).code, "UNAPPROVED_SNAPSHOT")
        self.assertEqual(self.closed, ["session-mainA", "session-subB0", "session-subB1"])

    def test_export_rejects_an_output_parent_that_is_a_file(self):
        self.requested.write_bytes(b"keep")
        with self.assertRaises(OSError):
            export_bundle(self.requested / "run")
        self.assertEqual(self.requested.read_bytes(), b"keep")

    def test_export_closes_even_when_the_client_returns_a_different_path(self):
        self.wrong_path = True
        self.assert_unsealed("RUN_OPEN_PATH")
        self.assertEqual(self.closed, ["session-mainA"])
        self.assertFalse((self.requested / receipt_path("mainA", "invoke")).exists())

    def test_export_does_not_seal_when_client_fails_to_save_a_netlist(self):
        self.skip_net = True
        self.assert_unsealed("MISSING_EVIDENCE")
        self.assertEqual(self.closed, ["session-mainA"])
        self.assertTrue((self.requested / receipt_path("mainA", "invoke")).is_file())

    def test_export_requires_successful_close(self):
        self.fail_close = True
        self.assert_unsealed("CLI_FAILED")
        close = json.loads((self.requested / receipt_path("mainA", "close")).read_bytes())
        self.assertEqual(close["exit_code"], 1)

    def test_export_does_not_seal_a_result_replayed_from_a_previous_run(self):
        self.old_capture = True
        self.assert_unsealed("RUN_IDENTITY")

    def test_rehashed_manifest_cannot_bypass_local_approval(self):
        root, _, _ = export_bundle(self.requested)
        export = root / export_paths("subB0")[0]
        export.write_bytes(export.read_bytes() + b"\n")
        _with_reapproved_manifest(root, self.path / "other-authority")
        with self.assertRaises(ConfirmationRequired) as caught:
            read_eda_snapshot(root, self.baseline, trust_root=self.approvals)
        self.assertEqual(caught.exception.issue.code, "UNAPPROVED_SNAPSHOT")

    def test_replay_rejects_an_extra_unbound_project_document(self):
        root, _, _ = export_bundle(self.requested)
        (root / project_paths("mainA")[3]).with_name("extra.epcb2").write_bytes(b"unexpected")
        with self.assertRaises(ConfirmationRequired) as caught:
            read_eda_snapshot(root, self.baseline, trust_root=self.approvals)
        self.assertEqual(caught.exception.issue.code, "RUN_PROJECT_FILES")


if __name__ == "__main__":
    unittest.main()
