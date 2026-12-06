"""Offline tests for M3 source-grounded drafts and physical-hole correction."""

import unittest

from harness.legacy.draft import check_draft, extract_rules
from harness.legacy.evidence import verify_evidence
from harness.legacy.snapshot import ConfirmationRequired, Issue, json_object
from harness.legacy.workflow import review


T08 = "用 H01 只接子板 B1。只准动 B 端。锁住 B 端最左孔。"
REPLY = "将上一条锁孔按物理孔号更正为 B 端 1 孔。"
EXPLICIT = "用H01只接子板B1。只准动B端，锁B端1和4，最多动2个端子。"


class GroundedDraftTests(unittest.TestCase):
    def assert_rejected(self, code, turns, draft=None):
        if draft is None:
            draft = extract_rules(turns)
        with self.assertRaises(ConfirmationRequired) as caught:
            check_draft(draft, turns)
        self.assertEqual(caught.exception.issue.code, code)
        return caught.exception.issue

    def test_t08_preserves_visual_ambiguity_until_physical_correction(self):
        initial = extract_rules([T08])
        self.assertIsNone(initial["locks"])
        self.assertEqual(initial["uncertainties"], [{"field": "locks", "quote": "锁住 B 端最左孔", "turn": 1}])
        issue = self.assert_rejected("VIEW_UNRESOLVED", [T08], initial)
        self.assertIn("物理孔号", issue.detail)

        turns = [T08, REPLY]
        corrected = extract_rules(turns)
        self.assertEqual(corrected["locks"]["turn"], 2)
        self.assertEqual(corrected["uncertainties"], [])
        order = check_draft(corrected, turns)
        self.assertEqual(order["locks"], [{"end": "B", "cavities": [1]}])
        self.assertEqual(order["visual_refs"], [])
        evidence = verify_evidence()
        self.assertNotIsInstance(evidence, Issue)
        result = review(evidence, order)
        self.assertEqual((result["verdict"], result["after"], result["moved_terminals"]), ("REPIN", (1, 3, 2, 4), 2))

    def test_physical_correction_must_refer_to_the_unresolved_end(self):
        self.assert_rejected("ORDER_CONFLICT", [T08, REPLY.replace("B 端", "A 端")])
        self.assert_rejected("ORDER_CONFLICT", [EXPLICIT, REPLY])
        turns = [T08, "按物理孔号锁 B 端 1 孔。"]
        self.assertEqual(check_draft(extract_rules(turns), turns)["locks"], [{"end": "B", "cavities": [1]}])

    def test_target_alias_still_requires_matching_source_and_unique_board(self):
        turns = [T08, REPLY]
        draft = extract_rules(turns)
        target = draft["required_boards"]
        target["quote"] = "用 H01 只接子板 B1。"
        target["value"] = ["B1"]
        self.assertEqual(check_draft(draft, turns)["required_boards"], ["subB1"])
        self.assertEqual(target["value"], ["B1"])

        for targets, code in (
            (["B0"], "DRAFT_CONFLICT"),
            (["B1", "subB1"], "TARGET_BOARDS"),
            (["B999"], "TARGET_BOARDS"),
        ):
            with self.subTest(targets=targets):
                target["value"] = targets
                issue = self.assert_rejected(code, turns, draft)
                self.assertEqual(issue.source, "draft#required_boards")

    def test_explicit_lock_and_move_limit_examples(self):
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        self.assertEqual(draft["required_boards"]["quote"], "只接子板B1")
        order = check_draft(draft, turns)
        self.assertEqual(order["locks"], [{"end": "B", "cavities": [1, 4]}])
        self.assertEqual(order["max_moved"], 2)

    def test_simultaneous_targets_and_prohibited_repin_are_explicit(self):
        turns = ["用 H02。同一根线束必须同时兼容子板 B0 和 B1。不允许任何改针。"]
        order = check_draft(extract_rules(turns), turns)
        self.assertEqual(order["required_boards"], ["subB0", "subB1"])
        self.assertEqual(order["movable_ends"], [])
        self.assertEqual(order["locks"], [])
        self.assertIsNone(order["max_moved"])
        self.assert_rejected("ORDER_UNRESOLVED", ["用 H02。接 B0 或 B1。禁改。"])

    def test_draft_cannot_override_negative_permission_or_omit_lock(self):
        turns = ["用 H01。只接 B1。禁止改针。"]
        draft = extract_rules(turns)
        draft["movable_ends"]["value"] = ["B"]
        self.assert_rejected("DRAFT_CONFLICT", turns, draft)
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        draft["locks"] = None
        self.assert_rejected("DRAFT_OMISSION", turns, draft)
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        draft["max_moved"] = None
        self.assert_rejected("DRAFT_OMISSION", turns, draft)

    def test_draft_cannot_omit_unrecognized_qualification(self):
        turns = ["用 H01。只接 B1。只准动 B 端，除非现场改用旧版。"]
        supplied = extract_rules(turns)
        supplied["uncertainties"] = []
        self.assert_rejected("ORDER_UNRESOLVED", turns, supplied)
        self.assert_rejected("ORDER_CONFLICT", [EXPLICIT, "禁改。"])

    def test_quote_must_be_unique_in_declared_turn(self):
        turns = ["用 H01。用 H01。只接 B1。禁改。"]
        draft = extract_rules(turns)
        self.assertEqual(check_draft(draft, turns)["harness_id"], "H01")
        draft["harness_id"]["quote"] = "用 H01"
        self.assert_rejected("DRAFT_QUOTE", turns, draft)
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        draft["harness_id"]["turn"] = 2
        self.assert_rejected("DRAFT_QUOTE", turns, draft)
        draft["harness_id"]["turn"] = True
        self.assert_rejected("DRAFT_QUOTE", turns, draft)

    def test_unique_quote_must_ground_the_particular_field(self):
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        draft["locks"]["quote"] = "只准动B端"
        self.assert_rejected("DRAFT_QUOTE", turns, draft)
        draft = extract_rules(turns)
        draft["movable_ends"]["quote"] = "不存在的原文"
        self.assert_rejected("DRAFT_QUOTE", turns, draft)

    def test_schema_and_domain_fail_closed(self):
        turns = [EXPLICIT]
        draft = extract_rules(turns)
        draft["plan"] = {"status": "PASS"}
        self.assert_rejected("DRAFT_SCHEMA", turns, draft)
        draft = extract_rules(turns)
        draft["max_moved"]["value"] = True
        self.assert_rejected("MOVE_LIMIT", turns, draft)
        draft = extract_rules(turns)
        draft["locks"]["value"][0]["cavities"] = [True]
        self.assert_rejected("LOCK_CAVITY", turns, draft)
        self.assert_rejected("LOCK_CAVITY", ["用 H01。接 B1。只准动 B 端。锁 B 端 5 孔。"])
        self.assert_rejected("MOVE_SCOPE", ["用 H01。接 B1。只准动 A 端。"])
        with self.assertRaises(ConfirmationRequired):
            json_object('{"locks": null, "locks": []}', "draft")

    def test_b_end_permission_synonym_and_trailing_spaces_keep_valid_quotes(self):
        turns = ["用 H01。接 B1。仅允许 B 端改针。锁 B 端 1   "]
        order = check_draft(extract_rules(turns), turns)
        self.assertEqual(order["movable_ends"], ["B"])
        self.assertEqual(order["locks"], [{"end": "B", "cavities": [1]}])

    def test_review_resolves_a_supported_visual_position(self):
        turns = ["用 H01。接 B1。只准动 B 端。锁住 B 端从板端安装面看，防呆凸台朝右，左起第 1 孔。"]
        draft = extract_rules(turns)
        self.assertEqual(draft["visual_refs"][0]["value"]["position_from_left"], 1)
        order = check_draft(draft, turns)
        self.assertEqual(order["locks"], [])
        result = review(verify_evidence(), order)
        self.assertEqual(result["constraints"]["resolved_visual_refs"][0]["cavity"], 4)


if __name__ == "__main__":
    unittest.main()
