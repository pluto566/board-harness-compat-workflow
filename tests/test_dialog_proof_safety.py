"""D07: confirmation and replay must both bind approval to the verified candidate."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cases.benchmarks.verified_eda import load_eda_workspace
from harness.cli.common import solve_and_recheck
from harness.io_utils import IssueV2, json_bytes, manifest_id, sha256_bytes
from harness.mcp_tools import dispatch_tool
from harness.order_flow import DialogSessionV2, DialogV2Error
from harness.recheck import recheck_v2
from tests.test_u2_diff_epro2 import _run_cli_inproc

PORTS = (("cli", "harness.cli.cmd_dialog.solve_and_recheck"), ("mcp", "harness.mcp_tools_ext.solve_and_recheck"))


class DialogProofSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = load_eda_workspace()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.session = DialogSessionV2(self.root)

    def _start(self, name, text="用 H01 接 B1。只动 B 端。"):
        _, draft = self.session.start(name, self.workspace, text=text)
        self.assertTrue(draft["confirmation_digest"])
        return draft["confirmation_digest"]

    def _confirm(self, name, digest, solver=solve_and_recheck):
        return self.session.confirm(name, "r001", self.workspace, approve_digest=digest, solve_fn=solver)

    def _call(self, port, name, digest):
        report = self.root / (name + "-report")
        if port == "cli":
            rc, out, _ = _run_cli_inproc([
                "dialog", "confirm", "--orders-root", str(self.root), "--order-id", name, "--from", "r001",
                "--approve-digest", digest, "--report-dir", str(report), "--json",
            ])
            return json.loads(out), rc
        data, error = dispatch_tool("dialog_step", {
            "action": "confirm", "orders_root": str(self.root), "order_id": name, "from_rev": "r001",
            "approve_digest": digest, "report_dir": str(report),
        })
        return data, error

    def test_bad_proof_never_publishes_revision_candidate_or_report(self):
        for port, target in PORTS:
            for mode in ("missing", "failed", "digest", "unbound"):
                with self.subTest(port=port, mode=mode):
                    name = port + mode
                    digest = self._start(name)
                    parent = self.root / name / "r001" / "revision.json"
                    original = parent.read_bytes()

                    def fault(*args):
                        result, proof = solve_and_recheck(*args)
                        return result, {
                            "missing": None,
                            "failed": replace(proof, passed=False),
                            "digest": replace(proof, candidate_sha256="0" * 64),
                            "unbound": replace(proof, candidate_sha256=None, candidate_bytes=None),
                        }[mode]

                    with patch(target, side_effect=fault):
                        response, status = self._call(port, name, digest)
                    self.assertEqual(parent.read_bytes(), original)
                    self.assertEqual(list((self.root / name).iterdir()), [parent.parent])
                    self.assertFalse((self.root / (name + "-report") / "candidate.json").exists())
                    self.assertEqual(status, 2 if port == "cli" else True)
                    self.assertNotIn("record", response)
                    if port == "mcp":
                        self.assertEqual(response["error_code"], "RECHECK_FAILED")
                    # A valid retry uses the first available revision and the same approved digest.
                    self.assertEqual(self._confirm(name, digest)[1]["revision_id"], "r002")

    def test_confirm_report_reuses_exact_checked_result(self):
        for name, target in PORTS:
            with self.subTest(port=name):
                digest = self._start(name)
                with patch(target, wraps=solve_and_recheck) as run:
                    response, status = self._call(name, name, digest)
                self.assertFalse(status)
                self.assertEqual(run.call_count, 1)
                revision = response["record"]
                candidate = (self.root / name / "r002" / "candidate.json").read_bytes()
                self.assertEqual((self.root / (name + "-report") / "candidate.json").read_bytes(), candidate)
                self.assertEqual(revision["recheck_proof"]["candidate_sha256"], sha256_bytes(candidate))
                self.assertEqual(revision["confirmed_digest"], digest)

    def test_confirmation_rejects_missing_callback(self):
        with self.assertRaises(DialogV2Error):
            self._confirm("NoSolver", self._start("NoSolver"), None)
        self.assertFalse((self.root / "NoSolver/r002").exists())

    def test_result_proof_and_candidate_are_bound_to_this_confirmation(self):
        for mode in ("snapshot", "verdict", "order", "result_snapshot", "candidate_source", "wrong_actions", "matrix",
                     "wrong_size", "wrong_moves", "wrong_cost", "passed_string", "no_solution"):
            with self.subTest(mode=mode):
                digest = self._start(mode)

                def fault(*args):
                    result, proof = solve_and_recheck(*args)
                    sol = result.primary_solution
                    cand = replace(sol.candidate, source_order_id="other")
                    raw = json_bytes(cand.to_dict())
                    return {
                        "snapshot": (result, replace(proof, snapshot_id="other")),
                        "verdict": (result, replace(proof, verdict="PASS")),
                        "order": (replace(result, order_id="other"), proof),
                        "result_snapshot": (replace(result, snapshot_id="other"), proof),
                        "candidate_source": (
                            replace(result, solutions=(replace(sol, candidate=cand),)),
                            replace(proof, candidate_sha256=sha256_bytes(raw), candidate_bytes=len(raw)),
                        ),
                        "wrong_size": (result, replace(proof, candidate_bytes=1)),
                        "wrong_actions": (replace(result, solutions=(replace(sol, moves=()),)), proof),
                        "matrix": (result, replace(proof, matrix_verified=False)),
                        "wrong_moves": (result, replace(proof, moves_verified=0)),
                        "wrong_cost": (result, replace(proof, cost_verified=0)),
                        "passed_string": (result, replace(proof, passed="false")),
                        "no_solution": (replace(result, solutions=()), proof),
                    }[mode]

                with self.assertRaises(DialogV2Error):
                    self._confirm(mode, digest, fault)
                self.assertFalse((self.root / mode / "r002").exists())

    def test_missing_certificate_or_exhausted_search_cannot_confirm_unsat(self):
        for mode in ("missing", "exhausted"):
            with self.subTest(mode=mode):
                digest = self._start(mode, "用 H01 接 B1。禁止改针。")

                def fault(*args):
                    result, proof = solve_and_recheck(*args)
                    self.assertEqual(result.verdict, "UNSAT")
                    if mode == "missing":
                        return replace(result, unsat_certificate=None), proof
                    return replace(result, budget_exhausted=True, optimality_proven=False, solver_level="L3"), proof

                with self.assertRaises(DialogV2Error):
                    self._confirm(mode, digest, fault)
                self.assertFalse((self.root / mode / "r002").exists())

    def test_limited_search_preserves_candidate_status_and_proof_scope(self):
        for found in (False, True):
            with self.subTest(found=found):
                name = "Limited" + str(found)
                digest = self._start(name)

                def limited(ws, order, candidate_dir):
                    result, _ = solve_and_recheck(ws, order, candidate_dir)
                    result = replace(result, solver_level="L3", budget_exhausted=True, optimality_proven=False)
                    if not found:
                        issue = IssueV2("SOLVER_BUDGET_EXHAUSTED", f"{order.order_id}#solver", "Node limit reached")
                        result = replace(result, verdict="NEEDS_CONFIRMATION", solutions=(), issues=(issue,))
                    candidate = result.primary_solution.candidate if found else None
                    return result, recheck_v2(ws, order, candidate, result)

                folder, record = self._confirm(name, digest, limited)
                self.assertEqual(record["verdict"], "REPIN" if found else "NEEDS_CONFIRMATION")
                self.assertFalse(record["solve_result"]["optimality_proven"])
                self.assertEqual((folder / "candidate.json").exists(), found)
                self.assertIsNone(record["recheck_proof"]["infeasibility_verified"])

    def test_drafts_and_all_three_normal_verdicts_replay(self):
        for verdict, text in (("PASS", "用 H01 接 B0。只动 B 端。"), ("REPIN", "用 H01 接 B1。只动 B 端。"),
                              ("UNSAT", "用 H01 接 B1。禁止改针。")):
            with self.subTest(verdict=verdict):
                digest = self._start(verdict, text)
                self.assertIsNone(self.session.replay(self.root / verdict / "r001", self.workspace)["confirmed_digest"])
                folder, record = self._confirm(verdict, digest)
                self.assertEqual(record["verdict"], verdict)
                self.assertEqual((folder / "candidate.json").exists(), verdict != "UNSAT")
                replayed = self.session.replay(folder, self.workspace, solve_fn=solve_and_recheck)
                self.assertEqual(replayed["digest"], record["digest"])

    def test_bad_archived_proof_with_valid_record_digest_cannot_replay(self):
        folder, record = self._confirm("Archive", self._start("Archive"))
        proof = record["recheck_proof"]
        for edit in ({"recheck_proof": None}, {"recheck_proof": {**proof, "passed": False}},
                     {"recheck_proof": {**proof, "candidate_sha256": "0" * 64}},
                     {"candidate_sha256": None}, {"confirmed_digest": None}, {"confirmed_digest": "0" * 64},
                     {"verdict": "PASS"}, {"exit_code": 3}, {"solve_result": None}, {"work_order": None}):
            with self.subTest(edit=list(edit)):
                altered = {**record, **edit}
                altered.pop("digest")
                altered["digest"] = manifest_id(altered)
                (folder / "revision.json").write_bytes(json_bytes(altered))
                with self.assertRaises(DialogV2Error):
                    self.session.replay(folder, self.workspace, solve_fn=solve_and_recheck)

    def test_replay_must_check_fresh_proof(self):
        folder, _ = self._confirm("Replay", self._start("Replay"))
        for mode in ("no_callback", "missing", "failed", "digest"):
            with self.subTest(mode=mode):
                def fault(*args):
                    result, proof = solve_and_recheck(*args)
                    return result, {"missing": None, "failed": replace(proof, passed=False),
                                    "digest": replace(proof, candidate_sha256="0" * 64)}[mode]

                with self.assertRaises(DialogV2Error):
                    self.session.replay(folder, self.workspace, solve_fn=None if mode == "no_callback" else fault)


if __name__ == "__main__":
    unittest.main()
