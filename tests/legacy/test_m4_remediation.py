"""Regression cases extracted from the first frozen run before remediation."""

import unittest

from harness.legacy.draft import check_draft, extract_rules
from harness.legacy.evidence import verify_evidence
from harness.legacy.providers import SYSTEM_PROMPT
from harness.legacy.snapshot import ROOT, ConfirmationRequired, Issue, json_object, sha256
from harness.legacy.workflow import review

FIXTURES = "eval/dev/m4_failures.json"


def original(case):
    fixture = json_object((ROOT / FIXTURES).read_bytes(), FIXTURES)["examples"][case]
    raw = fixture["response_raw"]
    if sha256(raw.encode("utf-8")) != fixture["response_sha256"]:
        raise AssertionError(f"Original draft fixture changed: {case}")
    return fixture["turns"], json_object(raw, fixture["response_source"])


def normalized_view(draft):
    visual = draft["visual_refs"][0]["value"]
    visual.update(face="mounting_surface", key_orientation="boss_right")


class RemediationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = verify_evidence()
        if isinstance(cls.evidence, Issue):
            raise AssertionError(cls.evidence)

    def _result(self, turns, draft):
        return review(self.evidence, check_draft(draft, turns))

    def _expect_issue(self, turns, draft, code):
        with self.assertRaises(ConfirmationRequired) as caught:
            self._result(turns, draft)
        self.assertEqual(caught.exception.issue.code, code)

    def test_f04_original_draft_and_rules_can_repin(self):
        turns, original_draft = original("F04")
        for draft in (original_draft, extract_rules(turns)):
            with self.subTest(draft=draft):
                outcome = self._result(turns, draft)
                self.assertEqual(outcome["harness_id"], "H02")
                self.assertEqual(outcome["constraints"]["locked_a"], [2, 3])
                self.assertEqual(outcome["constraints"]["movable_ends"], ["B"])
                self.assertEqual((outcome["verdict"], outcome["after"], outcome["moved_terminals"]),
                                 ("REPIN", (1, 2, 3, 4), 2))

    def test_f04_stock_claim_requires_a_complete_quote(self):
        turns, draft = original("F04")
        draft["harness_id"]["quote"] = "H02"
        self._expect_issue(turns, draft, "DRAFT_QUOTE")

    def test_f04_other_clear_stock_phrasing(self):
        turns, _ = original("F04")
        phrased = [turns[0].replace("H02 这根先拿来试装", "库存线束 H02 这条线拿去试装")]
        self.assertEqual(self._result(phrased, extract_rules(phrased))["harness_id"], "H02")

    def test_f04_negative_conflicting_and_additional_conditions_stay_blocked(self):
        turns, original_draft = original("F04")
        for text in (
            turns[0].replace("先拿来", "别拿来"),
            turns[0].replace("试装。", "试装？"),
            turns[0].replace("试装。", "试装前先复测。"),
            turns[0].replace("试装。", "试装，除非改用普通线。"),
        ):
            with self.subTest(text=text):
                self._expect_issue([text], original_draft, "ORDER_UNRESOLVED")
        self._expect_issue([turns[0], "用 H01。"], original_draft, "ORDER_CONFLICT")

    def test_f17_exact_enums_resolve_leftmost_to_b4(self):
        turns, draft = original("F17")
        self._expect_issue(turns, draft, "VIEW_UNRESOLVED")
        normalized_view(draft)
        outcome = self._result(turns, draft)
        self.assertEqual(outcome["verdict"], "PASS")
        self.assertEqual(outcome["constraints"]["locked_b"], [4])
        self.assertEqual(outcome["constraints"]["resolved_visual_refs"][0]["cavity"], 4)

    def test_f18_enum_correction_does_not_authorize_an_invented_lock(self):
        turns, draft = original("F18")
        normalized_view(draft)
        self.assertEqual(draft["locks"]["value"], [{"end": "B", "cavities": [1]}])
        self._expect_issue(turns, draft, "DRAFT_CONFLICT")
        draft["locks"] = None
        outcome = self._result(turns, draft)
        self.assertEqual(outcome["verdict"], "PASS")
        self.assertEqual(outcome["constraints"]["locked_b"], [4])

    def test_f17_relative_position_without_a_frame_cannot_be_resolved(self):
        turns, draft = original("F17")
        normalized_view(draft)
        ambiguous = "锁住 B 端左起第一孔"
        modified = [turns[0].replace(draft["visual_refs"][0]["quote"], ambiguous + "。")]
        draft["visual_refs"][0]["quote"] = ambiguous
        for raw in (draft, extract_rules(modified)):
            self._expect_issue(modified, raw, "VIEW_UNRESOLVED")

    def test_f06_explicit_b2_lock_is_unsat_but_original_uncertainty_remains(self):
        turns, original_draft = original("F06")
        self._expect_issue(turns, original_draft, "DRAFT_UNCERTAIN")
        reference = original_draft["uncertainties"][0]
        corrected = {**original_draft, "uncertainties": [], "locks": {
            "value": [{"end": "B", "cavities": [2]}], "quote": reference["quote"], "turn": reference["turn"],
        }}
        for draft in (corrected, extract_rules(turns)):
            outcome = self._result(turns, draft)
            self.assertEqual((outcome["verdict"], outcome["after"]), ("UNSAT", None))
            self.assertIsNone(outcome["plan"])
            self.assertEqual(outcome["blockers"], [{"kind": "LOCKED_B", "b_cavity": 2, "a_cavity": 3,
                                                   "required_b_cavity": 3}])

    def test_provider_prompt_describes_the_view_and_physical_lock_contract(self):
        for instruction in ('"face":"mounting_surface"', '"key_orientation":"boss_right"',
                            "按物理孔号锁 B 端 2 孔", "相对位置只写入 visual_refs", "不得换算成物理孔号"):
            self.assertIn(instruction, SYSTEM_PROMPT)
