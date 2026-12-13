"""Regressions for quoted constraints, persisted orders and order-scoped summaries."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from cases.benchmarks.verified_eda import load_eda_case, load_eda_workspace
from harness.cli.common import solve_and_recheck
from harness.contracts import CostModel
from harness.mcp_tools import dispatch_tool
from harness.order_flow import (
    DialogSessionV2, EvalCaseV2, EvalSuiteV2, PatchOp, WhatIfScenario, audit_draft_v2,
    build_work_order_v2, draft_to_state, evaluate_suite_v2, explain_with_llm,
    extract_rules_v2, render_confirmation_table, render_engineering_summary,
)
from tests.test_u2_diff_epro2 import _run_cli_inproc


class OrderIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = load_eda_workspace()
        cls.state = dict(targets=[dict(board_id="subB1")], candidate_harnesses=["H01"], movable_ends=["B"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def read_case(self, raw):
        path = self.root / "input.json"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        code, out, _ = _run_cli_inproc(["review", "--case", str(path), "--json"])
        return code, json.loads(out)

    def test_order_round_trip_does_not_weaken_protections(self):
        code, doc = self.read_case(dict(self.state, protected_signals_add=["TX"]))
        self.assertEqual(code, 3)
        status, again = self.read_case(doc["order"])
        self.assertEqual(status, 3)
        self.assertEqual(again["order"], doc["order"])

    def test_round_trip_preserves_permissions_locks_weights_and_end_limits(self):
        locks = [
            dict(kind="physical", end_id="B", cavities=["1"]),
            dict(kind="visual", end_id="B", part_number="B4B-XH-A", face="mounting_surface",
                 key_orientation="boss_right", reference_edge="left", position=1),
            dict(kind="signal", nets=["SUB_TX"]),
        ]
        order, issues = build_work_order_v2(dict(self.state, locks=locks), self.ws, order_id="save")
        self.assertFalse(issues)
        order = replace(order, max_moved_by_end=(("B", 1),), max_cavity_span=3, top_k=2,
                        allow_add_wire=True, allow_rehouse=True, allow_adapter=True,
                        cost_model=CostModel(end_weights=(("B", 90),), objective="min_cost", add_wire_cost=75))
        raw = order.to_dict()
        code, again = self.read_case(raw)
        reference, proof = solve_and_recheck(self.ws, order)
        self.assertTrue(proof.passed)
        self.assertEqual(again["verdict"], reference.verdict)
        self.assertEqual(code, {"PASS": 0, "REPIN": 0, "UNSAT": 3, "NEEDS_CONFIRMATION": 4}[reference.verdict])
        self.assertEqual(again["order"], raw)
        raw["locks"][1]["resolved_cavity"] = "99"
        self.assertIn(self.read_case(raw)[0], (2, 4))

    def test_schema_and_permissions_are_strict(self):
        for key in ("allow_add_wire", "allow_park_wire", "allow_rehouse", "allow_adapter"):
            for value in ("false", "true", 1, 0, None):
                with self.subTest(key=key, value=value):
                    state = dict(self.state, cost_preferences={key: value})
                    self.assertIsNone(build_work_order_v2(state, self.ws, order_id="strict")[0])
            order = load_eda_case("cases/case02_repin.json")[1].to_dict()
            order[key] = "false"
            self.assertIn(self.read_case(order)[0], (2, 4))
        self.assertIn(self.read_case(dict(self.state, schema="work-order/123"))[0], (2, 4))

    def test_mixed_names_must_not_relax_constraints(self):
        for change in (dict(protected_signals=["TX"]), dict(allow_repin=False),
                       dict(allow_repin="false"), dict(max_moves=1), dict(allow_add_wire="false"),
                       dict(host_board="mainA", host_board_id="subB0"), dict(locks=""),
                       dict(targets=[{"board_id": "subB1", "required": False}])):
            with self.subTest(change=change):
                self.assertIn(self.read_case(dict(self.state, **change))[0], (2, 3, 4))

    def test_draft_requires_source_and_retains_uncertainty(self):
        text = "用 H01 接 B1。只动 B 端。2号孔不要动。"
        draft = extract_rules_v2([text], self.ws)
        code, doc = self.read_case(draft)
        self.assertEqual(code, 4)
        self.assertIn("DRAFT_UNCERTAIN", doc["checklist"]["question_codes"])
        clear = "用 H01 接 B1。只动 B 端。"
        draft = extract_rules_v2([clear], self.ws)
        self.assertIn(self.read_case(draft)[0], (2, 4))
        self.assertEqual(self.read_case(dict(draft, turns=[clear]))[0], 0)
        draft["targets"]["value"][0]["board_id"] = "subB0"
        self.assertEqual(self.read_case(dict(draft, turns=[clear]))[0], 4)

    def test_field_values_must_match_quotes(self):
        text = "用 H01 接 B1。只动 B 端。锁定 B 端 2 号孔。B 端最多移动 1 个端子。"
        base = extract_rules_v2([text], self.ws)
        self.assertTrue(audit_draft_v2(base, [text], self.ws, rule_comparison=True).passed)
        changes = [
            ("targets", lambda d: d["targets"]["value"][0].update(board_id="subB0")),
            ("scope", lambda d: d["movable_ends"].update(value=["A"])),
            ("end", lambda d: d["locks"][0]["value"].update(end_id="A")),
            ("cavity", lambda d: d["locks"][0]["value"].update(cavities=["1"])),
            ("stock", lambda d: d["candidate_harnesses"].update(value=["H02"])),
            ("quantity", lambda d: d["max_moved_by_end"][0]["value"].update(limit=2)),
            ("permissions", lambda d: d.update(cost_preferences=dict(
                quote="只动 B 端", turn=1, value=dict(allow_park_wire=True)))),
            ("remove", lambda d: d["operations"].append(dict(quote="锁定 B 端 2 号孔", turn=1,
                value=dict(op="remove", field="locks", value=None)))),
        ]
        for name, edit in changes:
            draft = copy.deepcopy(base)
            edit(draft)
            with self.subTest(name=name):
                self.assertFalse(audit_draft_v2(draft, [text], self.ws, rule_comparison=True).passed)

    def test_conflicting_constraints_do_not_use_last_value(self):
        for clause in ("不准改针。只动 B 端。", "只动 B 端。只动 A 端。",
                       "只动 B 端。最多移动 1 个端子。最多移动 2 个端子。",
                       "只动 B 端。B 端最多移动 1 个端子。B 端最多移动 2 个端子。"):
            text = "用 H01 接 B1。" + clause
            with self.subTest(text=text):
                code, out, _ = _run_cli_inproc(["review", "--order", text, "--json"])
                self.assertEqual(code, 4)
                self.assertIn("CONFLICTING_CLAIMS", json.loads(out)["checklist"]["question_codes"])

    def test_unresolved_lock_survives_ack_and_hypothetical_branch(self):
        session = DialogSessionV2(self.root)
        text = "用 H01 接 B1。只动 B 端。B 端的 2 号孔保持原位。"
        _, first = session.start("pending", self.ws, text=text)
        self.assertIsNone(first["confirmation_digest"])
        _, second = session.resume("pending", "r001", self.ws, text="收到")
        self.assertIsNone(second["confirmation_digest"])
        scenario = WhatIfScenario("limit", (PatchOp("set", "max_moved", 2),))
        report = session.whatif("pending", "r002", self.ws, [scenario], solve_fn=solve_and_recheck)
        self.assertEqual(report.base_outcome["verdict"], "NEEDS_CONFIRMATION")
        self.assertEqual(report.scenarios[0]["outcome"]["verdict"], "NEEDS_CONFIRMATION")
        explicit = PatchOp("resolve_uncertainty", "locks",
                           dict(kind="physical", end_id="B", cavities=["2"]),
                           target_quote="B 端的 2 号孔保持原位")
        _, resolved = session.resume("pending", "r002", self.ws, patches=[explicit])
        self.assertIsNotNone(resolved["confirmation_digest"])
        self.assertEqual(resolved["work_order"]["locks"][0]["cavities"], ["2"])

    def test_answer_for_unrelated_field_cannot_close_lock(self):
        session = DialogSessionV2(self.root)
        text = "用 H01 接 B1。只动 B 端。B 端的 2 号孔保持原位。"
        session.start("lock", self.ws, text=text)
        unrelated = PatchOp("resolve_uncertainty", "max_moved", 2, target_quote="B 端的 2 号孔保持原位")
        _, record = session.resume("lock", "r001", self.ws, patches=[unrelated])
        self.assertIsNone(record["confirmation_digest"])

    def test_malformed_model_draft_does_not_become_actionable_after_ack(self):
        session = DialogSessionV2(self.root)
        text = "用 H01 接 B1。只动 B 端。"
        draft = extract_rules_v2([text], self.ws)
        draft["targets"]["value"][0]["board_id"] = "subB0"
        _, first = session.start("bad", self.ws, text=text, draft_override=draft)
        self.assertIsNone(first["confirmation_digest"])
        _, second = session.resume("bad", "r001", self.ws, text="收到")
        self.assertIsNone(second["confirmation_digest"])

    def test_zero_hit_signal_lock_and_actual_hits(self):
        state = dict(self.state, locks=[dict(kind="signal", nets=["TYPO"])])
        order, issues = build_work_order_v2(state, self.ws, order_id="typo")
        self.assertIsNone(order)
        self.assertIn("LOCK_SIGNAL", [issue.code for issue in issues])
        session = DialogSessionV2(self.root)
        _, rec = session.start("hits", self.ws, text="用 H01 接 B1。只动 A 端。",
                               patches=[PatchOp("add", "locks", dict(kind="signal", nets=["SUB_TX"]))])
        self.assertIn("H01-W2", render_confirmation_table(rec, self.ws))

    def test_matrix_and_fleet_respect_required_targets_and_stock(self):
        for text in ("用 H01 接 B1。禁止改针。", "用 H01 同时接 B0 和 B1。只动 B 端。"):
            for tool in ("compat_matrix", "fleet_cover"):
                with self.subTest(tool=tool, text=text):
                    result, err = dispatch_tool(tool, dict(order_text=text))
                    self.assertFalse(err, result)
                    self.assertEqual(result["verdict"], "UNSAT")
                    if tool == "fleet_cover":
                        self.assertNotIn("H02", result["fleet_cover"]["selected_harnesses"])
                    else:
                        self.assertEqual({c["harness_id"] for c in result["cells"]}, {"H01"})
        for tool in ("compat_matrix", "fleet_cover"):
            pending, err = dispatch_tool(tool, dict(order_text="用 H01 接 B1。只动 B 端。2号孔不要动。"))
            self.assertFalse(err)
            self.assertEqual(pending["verdict"], "NEEDS_CONFIRMATION")
            self.assertIn("DRAFT_UNCERTAIN", pending["checklist"]["question_codes"])

    def test_mcp_and_cli_distinguish_order_from_matrix_cells(self):
        text = "用 H01 接 B1。只动 B 端。"
        matrix, err = dispatch_tool("compat_matrix", dict(order_text=text))
        self.assertFalse(err)
        self.assertEqual(matrix["verdict"], "REPIN")
        no_order, _ = dispatch_tool("compat_matrix", {})
        self.assertNotIn("主判定", no_order["summary_markdown"])
        code, raw, _ = _run_cli_inproc(["matrix", "--order", text, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["verdict"], "REPIN")

    def test_y_matrix_uses_actual_joint_branch_ends(self):
        payload, err = dispatch_tool("compat_matrix", dict(scenario="y_branch_dual_daughter", repin=True))
        self.assertFalse(err)
        self.assertEqual(payload["verdict"], "REPIN")
        self.assertEqual(len(payload["cells"]), 2)
        self.assertTrue(all(c["required"] and c["after_compatible"] for c in payload["cells"]))

    def test_scope_overrides_cannot_silently_expand_stock_or_drop_required_pair(self):
        for tool in ("compat_matrix", "fleet_cover"):
            reply, err = dispatch_tool(tool, dict(order_text="用 H01 接 B1。禁止改针。", harnesses=["H02"]))
            self.assertTrue(err)
            self.assertIn("库存", reply["error"])
        reply, err = dispatch_tool("fleet_cover", dict(order_text="用 H01 接 B1。禁止改针。", pairs=["mainA:subB0"]))
        self.assertTrue(err)
        self.assertIn("必选", reply["error"])

    def test_omitted_solver_never_scores_pass(self):
        text = "用 H01 接 B1。禁止改针。"
        state = draft_to_state(extract_rules_v2([text], self.ws))[0]
        case = EvalCaseV2("no-solver", "group", (text,), {}, expected_state=state)
        suite = EvalSuiteV2("score", self.ws, (case,))
        report = evaluate_suite_v2(suite)
        self.assertIsNone(report.cases[0].expected_verdict)
        self.assertIsNone(report.cases[0].rule.verdict)
        self.assertIsNone(report.cases[0].rule.result_exact)
        self.assertEqual(report.summary["rule"]["exact_results"]["denominator"], 0)
        solved = evaluate_suite_v2(suite, solve_fn=solve_and_recheck)
        self.assertEqual(solved.cases[0].rule.verdict, "UNSAT")
        self.assertTrue(solved.cases[0].rule.result_exact)

    def test_normalized_comparison_covers_process_limits(self):
        text = "用 H01 接 B1。只动 B 端。B 端最多移动 3 个端子。"
        state = draft_to_state(extract_rules_v2([text], self.ws))[0]
        state["max_moved_by_end"][0]["limit"] = 4
        case = EvalCaseV2("limit", "group", (text,), {}, expected_state=state)
        report = evaluate_suite_v2(EvalSuiteV2("score", self.ws, (case,)), solve_fn=solve_and_recheck)
        self.assertFalse(report.cases[0].rule.normalized_constraints_exact)
        self.assertFalse(report.cases[0].rule.result_exact)

    def test_explanation_prose_cannot_contradict_structured_references(self):
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        result, proof = solve_and_recheck(ws, order)
        payload = dict(summary="原线束直接复用，无需改针。", key_points=[],
                       referenced_verdict="REPIN", referenced_moved_terminals=2,
                       referenced_cavities=[], referenced_conductors=[])
        provider = SimpleNamespace(extract=lambda *args, **kwargs: SimpleNamespace(parsed_json=payload))
        note = explain_with_llm(ws, order, result, provider, recheck_proof=proof)
        self.assertFalse(note.verified)
        self.assertEqual(note.mode, "deterministic_fallback")
        self.assertNotIn("原线束直接复用", note.text)
        self.assertIn("H01-W2", note.text)

    def test_unsat_summary_distinguishes_proof_scope(self):
        ws, order, _ = load_eda_case("cases/case03_unsat.json")
        result, proof = solve_and_recheck(ws, order)
        text = render_engineering_summary(ws, order, result, replace(proof, infeasibility_verified=False))
        self.assertIn("尚未独立证明无解", text)
        self.assertNotIn("已独立证明无解", text)
