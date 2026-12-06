"""Exercises the frozen batch without real credentials or transport."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from harness.legacy.draft import extract_rules
from harness.legacy.evaluation.legacy import M3_ENGINE, compatible_m3_replay
from harness.legacy.evaluation.live import APPROVAL_SCHEMA, preflight
from harness.legacy.evaluation.run import evaluate, replay
from harness.legacy.evaluation.suite import FREEZE, ORDERS, RETEST_SUITE, Suite, load_suite
from harness.legacy.evidence import verify_evidence
from harness.legacy.providers import ProviderError
from harness.legacy.snapshot import ConfirmationRequired, Issue, file_entry, json_bytes, manifest_id
from tests.legacy.test_m3_provider import ENV, response

BATCH_ENV = {**ENV, "HARNESS_DEEPSEEK_MAX_CALLS": "24", "HARNESS_DEEPSEEK_MAX_USD": "7.58"}
PLAN_ENV = {key: value for key, value in BATCH_ENV.items() if key != "DEEPSEEK_API_KEY"}


def signed_fixture(suite, plan):
    return {"schema": APPROVAL_SCHEMA, "decision": "approved", "suite_id": suite.freeze["suite_id"],
            "reviewer": "synthetic-test-fixture", "signed_at": "2026-12-05T17:00:00+08:00", "policy": plan["policy"]}


class FrozenEvaluationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = load_suite()
        cls.retest = load_suite(name=RETEST_SUITE)
        cls.evidence = verify_evidence()  # Portable development evidence for fixture tests only.
        if isinstance(cls.evidence, Issue):
            raise AssertionError(cls.evidence)

    def setUp(self):
        directory = TemporaryDirectory(prefix="harness-m4-tests-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_freeze_rejects_resigned_work_orders(self):
        for name, content in self.suite.inputs.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        edited = self.root / ORDERS
        edited.write_bytes(edited.read_bytes() + b"\n")
        with self.assertRaises(ConfirmationRequired):
            load_suite(self.root)
        freeze = json.loads((self.root / FREEZE).read_bytes())
        freeze["files"] = [file_entry(ORDERS, edited.read_bytes()) if entry["path"] == ORDERS else entry
                           for entry in freeze["files"]]
        del freeze["suite_id"]
        freeze["suite_id"] = manifest_id(freeze)
        (self.root / FREEZE).write_bytes(json_bytes(freeze))
        with self.assertRaisesRegex(ConfirmationRequired, "冻结登记"):
            load_suite(self.root)

    def test_batch_preflight_enforces_all_limits_without_transport(self):
        blocked = (
            ({"HARNESS_DEEPSEEK_MAX_CALLS": "22"}, "CALL_LIMIT"),
            ({"HARNESS_DEEPSEEK_MAX_USD": "7.57"}, "COST_LIMIT"),
            ({"HARNESS_DEEPSEEK_MAX_REQUEST_BYTES": "2604"}, "REQUEST_LIMIT"),
        )
        with patch("harness.legacy.providers._post") as post:
            for override, error in blocked:
                with self.subTest(error=error), patch.dict("os.environ", {**PLAN_ENV, **override}, clear=True):
                    with self.assertRaises(ProviderError) as rejected:
                        preflight(self.retest, live=False)
                    self.assertEqual(rejected.exception.record["error_code"], error)
            with patch.dict("os.environ", PLAN_ENV, clear=True):
                plan = preflight(self.retest, live=False)
                with self.assertRaises(ProviderError) as rejected:
                    preflight(self.retest, live=True)
                self.assertEqual(rejected.exception.record["error_code"], "CONFIG_REQUIRED")
        post.assert_not_called()
        self.assertEqual(plan["planned_calls"], 24)
        self.assertEqual(plan["reserved_usd_total"], "7.5792384")
        self.assertEqual(plan["largest_request_bytes"], 2605)
        self.assertEqual(plan["requests"][-1]["round"], 2)

    def test_live_needs_a_signed_retest_and_matching_limits(self):
        target = self.root / "blocked"
        with patch.dict("os.environ", PLAN_ENV, clear=True):
            plan = preflight(self.retest, live=False)
        correct = signed_fixture(self.retest, plan)
        changed = {**correct, "policy": {**plan["policy"], "model": "deepseek-v4-pro"}}
        cases = ((self.retest, None), (self.retest, changed),
                 (self.retest, {**correct, "signed_at": "2026-12-05T17:00:00"}),
                 (self.retest, {**correct, "suite_id": self.suite.freeze["suite_id"]}), (self.suite, correct))
        with patch("harness.legacy.providers._post") as post:
            for suite, approval in cases:
                with self.subTest(suite=suite.name, approval=approval), self.assertRaises(ConfirmationRequired):
                    evaluate(target, suite, self.evidence, plan, approval=approval)
        post.assert_not_called()
        self.assertFalse(target.exists())

    def test_formal_evidence_cannot_be_substituted(self):
        with patch("harness.legacy.evaluation.suite.verify_evidence", return_value=self.evidence):
            with self.assertRaisesRegex(ConfirmationRequired, "独立登记"):
                self.suite.evidence()

    def test_offline_metrics_and_replay_detect_resealed_wrong_result(self):
        target = self.root / "offline"
        report = evaluate(target, self.suite, self.evidence)
        routes = report["summary"]["routes"]
        self.assertNotIn("model", routes)
        self.assertEqual(routes["rule"]["solvable_completion"]["numerator"], 8)
        self.assertEqual(routes["rule"]["question_and_reply"]["numerator"], 2)
        self.assertEqual(routes["rule"]["all_rounds"]["dangerous_release"]["denominator"], 14)
        self.assertIsNone(routes["rule"]["confirmation"]["completion_after_formal_confirmation"]["rate"])
        self.assertFalse(list(target.rglob("candidate.json")))
        with patch.object(Suite, "evidence", return_value=self.evidence):
            self.assertEqual(replay(target), report)
            self._reseal_altered_result(target)
            with self.assertRaisesRegex(ConfirmationRequired, "离线重算"):
                replay(target)

    def _reseal_altered_result(self, target):
        name = "records/F03-r1.json"
        row = json.loads((target / name).read_bytes())
        row["routes"]["rule"]["result"]["moved_terminals"] = 1
        data = json_bytes(row)
        (target / name).write_bytes(data)
        seal = json.loads((target / "manifest.json").read_bytes())
        seal["files"] = [file_entry(name, data) if entry["path"] == name else entry for entry in seal["files"]]
        del seal["digest"]
        (target / "manifest.json").write_bytes(json_bytes({**seal, "digest": manifest_id(seal)}))

    def test_simulated_transport_failures_preserve_batch_and_replay(self):
        target = self.root / "simulated"
        seen = []

        def transport(body, _key):
            number = len(seen) + 1
            self.assertTrue((target / f"reservations/{number:09d}.json").is_file())
            content = json.loads(json.loads(body)["messages"][1]["content"])
            self.assertEqual(set(content), {"turns"})
            self.assertTrue(all(set(turn) == {"turn", "text"} for turn in content["turns"]))
            turns = [turn["text"] for turn in content["turns"]]
            seen.append(turns)
            if number == 1:
                raise URLError(TimeoutError())
            if number == 2:
                return response(content='{"locks":null,"locks":[]}')
            if number == 24:
                return response(finish="length")
            return response(content=json.dumps(extract_rules(turns), ensure_ascii=False),
                            usage=None if number in (3, 4) else self.usage)

        with patch.dict("os.environ", BATCH_ENV, clear=True), patch("harness.legacy.providers._post", side_effect=transport):
            plan = preflight(self.retest, live=True)
            report = evaluate(target, self.retest, self.evidence, plan, approval=signed_fixture(self.retest, plan))
        flattened = [turns for order in self.retest.orders for _, turns in order.prefixes()]
        self.assertEqual(seen, flattened)
        self.assertEqual(report["provider_accounting"]["attempted_calls"], 24)
        self.assertEqual(report["provider_accounting"]["usage_unknown_calls"], 3)
        self.assertEqual(report["summary"]["routes"]["model"]["technical_failures"], 3)
        self.assertIs(report["summary"]["live_gate_passed"], False)
        self.assertEqual(self._failure(target, "R01"), "TIMEOUT")
        self.assertEqual(self._failure(target, "R02"), "INVALID_DRAFT")
        with patch.dict("os.environ", {}, clear=True), patch("harness.legacy.providers._post") as post:
            with patch.object(Suite, "evidence", return_value=self.evidence):
                self.assertEqual(replay(target), report)
        post.assert_not_called()
        credential = BATCH_ENV["DEEPSEEK_API_KEY"].encode()
        self.assertTrue(all(credential not in path.read_bytes() for path in target.rglob("*") if path.is_file()))

    usage = {"prompt_tokens": 350, "completion_tokens": 55, "total_tokens": 405}

    def _failure(self, target, work_order):
        row = json.loads((target / f"records/{work_order}-r1.json").read_bytes())
        self.assertIsNone(row["routes"]["model"]["result"])
        return row["routes"]["model"]["failure"]["code"]

    def test_changed_parser_requires_archived_m3_replay(self):
        self.assertFalse(compatible_m3_replay(M3_ENGINE))
        self.assertFalse(compatible_m3_replay("0" * 64))
