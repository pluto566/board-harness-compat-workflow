"""Regression coverage for M3 work-order clarification and confirmation."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness.legacy.dialog import Dialog, DialogError
from harness.legacy.draft import extract_rules
from harness.legacy.snapshot import ROOT, json_bytes

FIRST = (ROOT / "eval/dev/T08.txt").read_text(encoding="utf-8").strip()
REPLY = (ROOT / "eval/dev/T08-reply.txt").read_text(encoding="utf-8").strip()


class DialogRoundTripTests(unittest.TestCase):
    def setUp(self):
        resource = TemporaryDirectory(prefix="harness-m3-tests-")
        self.addCleanup(resource.cleanup)
        self.work = Path(resource.name)
        self.dialog = Dialog(self.work / "orders")

    def start_and_resume(self, **initial):
        first, initial_record = self.dialog.start("T08", FIRST, **initial)
        self.assertEqual(initial_record["exit_code"], 4)
        self.assertEqual(initial_record["result"]["issues"][0]["code"], "VIEW_UNRESOLVED")
        self.assertIsNone(initial_record["result"]["plan"])
        self.assertFalse((first / "candidate.json").exists())
        if initial:
            updated = self.work / "updated.json"
            draft = extract_rules([FIRST, REPLY])
            draft["required_boards"]["value"] = ["B1"]
            updated.write_bytes(json_bytes(draft))
            second, next_record = self.dialog.resume("T08", 1, REPLY, draft_file=updated)
        else:
            second, next_record = self.dialog.resume("T08", 1, REPLY)
        self.assertEqual(next_record["exit_code"], 4)
        self.assertEqual(next_record["result"]["issues"][0]["code"], "ORDER_CONFIRMATION")
        self.assertEqual(next_record["constraints"]["required_boards"], ["subB1"])
        self.assertEqual(next_record["constraints"]["locked_b"], [1])
        self.assertIsNone(next_record["result"]["plan"])
        self.assertFalse((second / "candidate.json").exists())
        return first, second

    def test_clarification_confirm_and_replay(self):
        first, second = self.start_and_resume()
        original_bytes = [(p / "revision.json").read_bytes() for p in (first, second)]
        approved = []

        def accept(scope, digest):
            approved.append((scope, digest))
            return True

        final, record = self.dialog.confirm("T08", 2, accept)
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["result"]["verdict"], "REPIN")
        self.assertEqual(record["result"]["after"], (1, 3, 2, 4))
        self.assertEqual(record["result"]["moved_terminals"], 2)
        self.assertEqual(record["confirmed_digest"], approved[0][1])
        self.assertTrue((final / "candidate.json").is_file())
        for path, raw in zip((first, second), original_bytes):
            self.assertEqual((path / "revision.json").read_bytes(), raw)
        for path in (first, second, final):
            self.assertEqual(self.dialog.replay(path)["revision"], int(path.name[1:]))

    def test_stale_revision_and_declined_confirmation(self):
        _, second = self.start_and_resume()
        with self.assertRaises(DialogError):
            self.dialog.resume("T08", 1, REPLY)
        with self.assertRaises(DialogError):
            self.dialog.confirm("T08", 2, lambda *_: False)
        self.assertFalse((second.parent / "r003").exists())

    def test_replay_rejects_changed_candidate_or_prior_revision(self):
        first, _ = self.start_and_resume()
        final, _ = self.dialog.confirm("T08", 2, lambda *_: True)
        candidate = final / "candidate.json"
        raw = candidate.read_bytes()
        candidate.write_bytes(raw + b"\n")
        with self.assertRaisesRegex(DialogError, "候选文件"):
            self.dialog.replay(final)
        candidate.write_bytes(raw)
        record = json.loads((first / "revision.json").read_bytes())
        record["texts"] = ["替换原工单"]
        (first / "revision.json").write_bytes(json_bytes(record))
        with self.assertRaisesRegex(DialogError, "修订摘要"):
            self.dialog.replay(final)

    def test_saved_model_draft_uses_same_confirmation(self):
        response = self.work / "draft.json"
        draft = extract_rules([FIRST])
        draft["locks"] = {"value": [{"end": "B", "cavities": [1]}], "quote": "锁住 B 端最左孔", "turn": 1}
        draft["uncertainties"] = []
        response.write_bytes(json_bytes(draft))
        first, second = self.start_and_resume(extractor="model", draft_file=response)
        final, record = self.dialog.confirm("T08", 2, lambda *_: True)
        self.assertEqual(record["result"]["verdict"], "REPIN")
        self.assertEqual(self.dialog.replay(final)["exit_code"], 0)
        for path in (first, second):
            receipt = self.dialog.replay(path)["provider_receipt"]
            self.assertIs(receipt["attempted"], False)

    def test_malformed_saved_model_json_is_technical_failure(self):
        response = self.work / "invalid.json"
        response.write_bytes(b'{"a":1,"a":2}')
        path, record = self.dialog.start("T08", FIRST, extractor="model", draft_file=response)
        self.assertEqual(record["exit_code"], 1)
        self.assertNotIn("verdict", record["result"])
        self.assertIsNone(record["result"]["plan"])
        self.assertFalse((path / "candidate.json").exists())

    def test_duplicate_order_cannot_overwrite_prior_revision(self):
        first, _ = self.dialog.start("T08", FIRST)
        raw = (first / "revision.json").read_bytes()
        with self.assertRaises(DialogError):
            self.dialog.start("T08", "其他文本")
        self.assertEqual((first / "revision.json").read_bytes(), raw)

    def test_order_cannot_persist_current_credential(self):
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "example-test-only-value"}):
            with self.assertRaisesRegex(DialogError, "凭据"):
                self.dialog.start("T08", FIRST + " example-test-only-value")
        self.assertFalse((self.work / "orders/T08/r001").exists())

    def test_reserved_live_attempt_survives_interrupted_revision(self):
        policy = {"model": "fake", "limits": {"calls": 2}}
        seen = []

        def fake(turns, *, call_number, previous_policy, reserve):
            seen.append((call_number, previous_policy))
            reserve(policy)
            return extract_rules(turns), {"attempted": True}

        with patch("harness.legacy.providers.extract_deepseek", side_effect=fake):
            with patch.object(self.dialog, "_publish", side_effect=OSError("revision unavailable")):
                with self.assertRaises(OSError):
                    self.dialog.start("T08", FIRST, extractor="model", live=True, provider="deepseek")
            path, record = self.dialog.start("T08", FIRST, extractor="model", live=True, provider="deepseek")
        self.assertEqual(seen, [(1, None), (2, policy)])
        self.assertEqual(record["exit_code"], 4)
        self.assertTrue((path.parent / "provider-attempts/000000001.json").is_file())


def run_dialog():
    names = ["tests.legacy.test_m3_dialog", "tests.legacy.test_m3_draft", "tests.legacy.test_m3_provider", "tests.legacy.test_m4_remediation"]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1
