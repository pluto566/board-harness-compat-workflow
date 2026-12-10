"""V2 dialog, confirmation, and replay integration tests."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal

from unittest.mock import patch

from harness.order_flow import (
    DialogSessionV2,
    DialogV2Error,
    PatchOp,
    WhatIfScenario,
    audit_draft_v2,
    build_clarification_checklist,
    extract_rules_v2,
    render_confirmation_table,
)
from harness.providers import BudgetPolicy, OpenAICompatProvider, PricingRate, ProviderConfig

from tests._order_flow_fixtures import OrderFlowFixture, _mock_m1_solver


class OrderFlowDialogTests(OrderFlowFixture, unittest.TestCase):

    def test_stateful_dialog_patch_ops_no_reextract_branching_whatif_and_replay(self) -> None:
        session = DialogSessionV2(self.root / "orders")
        # Turn 1 via mock model provider: incomplete (missing inventory + unframed visual lock + locked B2).
        t1_text = "只接子板 B1。只准动 B 端。最多移动 1 个端子。锁住 B 端最左孔。"
        t1_draft = extract_rules_v2([t1_text], self.eda_ws)
        provider_calls = 0

        def counting_transport(url, body, headers, timeout, max_bytes):
            nonlocal provider_calls
            provider_calls += 1
            return json.dumps({
                "id": "resp-t1",
                "object": "chat.completion",
                "created": 1796428800,
                "model": "mock-llm",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(t1_draft, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 180, "completion_tokens": 90, "total_tokens": 270},
            }, ensure_ascii=False).encode("utf-8")

        provider = OpenAICompatProvider(
            ProviderConfig(
                provider="openai-compat",
                model="mock-llm",
                base_url="https://mock.compat.local/v1/chat/completions",
                api_key="mock-key",
                pricing=PricingRate(Decimal("0.20"), Decimal("0.80")),
                budget=BudgetPolicy(max_calls=5, max_usd=Decimal("0.50")),
            ),
            transport=counting_transport,
        )
        p1, r1 = session.start("ORD-V2", self.eda_ws, text=t1_text, extractor="model", provider=provider)
        self.assertEqual(r1["revision_id"], "r001")
        self.assertEqual(provider_calls, 1)
        self.assertEqual(set(r1["checklist"]["question_codes"]), {"UNKNOWN_INVENTORY", "VIEW_UNRESOLVED"})

        # Turn 2: switch to structured PatchOps (set stock, resolve visual lock, relax max_moved) -> NO re-extraction of Turn 1!
        p2, r2 = session.resume(
            "ORD-V2",
            "r001",
            self.eda_ws,
            patches=[
                PatchOp("set", "candidate_harnesses", ["H01"]),
                PatchOp("resolve_uncertainty", "locks", {"kind": "physical", "end_id": "B", "connector_ref": None, "cavities": ["1"]}),
                PatchOp("relax", "max_moved", 2),
            ],
            extractor="structured",
        )
        self.assertEqual(provider_calls, 1, "Structured resume must NOT re-invoke LLM on prior turns")
        self.assertEqual(r2["revision_id"], "r002")
        self.assertIsNotNone(r2["confirmation_digest"])
        table_md = render_confirmation_table(r2, self.eda_ws)
        self.assertIn(r2["confirmation_digest"], table_md)
        self.assertIn("subB1", table_md)

        # Attempting to weaken protected_signals via PatchOp is strictly blocked.
        _, r_bad = session.resume(
            "ORD-V2",
            "r002",
            self.eda_ws,
            patches=[PatchOp("remove", "protected_signals", ["PWR"])],
            branch_name="bad_safety",
        )
        self.assertIn("SAFETY_OVERRIDE_FORBIDDEN", r_bad["checklist"]["question_codes"])
        self.assertIsNone(r_bad["confirmation_digest"])

        # What-if branching from r002: compare H01 (REPIN 2) vs H02 (PASS 0) vs lock B2 (UNSAT).
        comparison = session.whatif(
            "ORD-V2",
            "r002",
            self.eda_ws,
            scenarios=[
                WhatIfScenario("try_h02", (PatchOp("set", "candidate_harnesses", ["H02"]),), "改用库存 H02"),
                WhatIfScenario("lock_b2", (PatchOp("add", "locks", {"kind": "physical", "end_id": "B", "connector_ref": None, "cavities": ["2"]}),), "额外锁定 B2"),
            ],
            solve_fn=_mock_m1_solver,
            persist_branches=True,
        )
        self.assertEqual(comparison.base_outcome["verdict"], "REPIN")
        self.assertEqual(comparison.base_outcome["moved_terminals"], 2)
        by_name = {s["name"]: s for s in comparison.scenarios}
        self.assertEqual(by_name["try_h02"]["outcome"]["verdict"], "PASS")
        self.assertEqual(by_name["try_h02"]["outcome"]["moved_terminals"], 0)
        self.assertEqual(by_name["try_h02"]["delta_moves"], -2)
        self.assertEqual(by_name["try_h02"]["branch_revision"], "r002-try_h02")
        self.assertEqual(by_name["lock_b2"]["outcome"]["verdict"], "UNSAT")

        # Non-interactive --approve-digest confirmation on r002 produces r003 + candidate.json.
        with self.assertRaises(DialogV2Error):
            session.confirm("ORD-V2", "r002", self.eda_ws, approve_digest="0" * 64, solve_fn=_mock_m1_solver)
        p3, r3 = session.confirm(
            "ORD-V2", "r002", self.eda_ws, approve_digest=r2["confirmation_digest"], solve_fn=_mock_m1_solver
        )
        self.assertEqual(r3["verdict"], "REPIN")
        self.assertEqual(r3["exit_code"], 0)
        self.assertTrue((p3 / "candidate.json").is_file())

        # Replay succeeds AND survives build_digest change because replay gates on semantics_version!
        replayed = session.replay(p3, self.eda_ws, solve_fn=_mock_m1_solver)
        self.assertEqual(replayed["digest"], r3["digest"])
        with patch("harness.order_flow.dialog.compute_build_digest", return_value="f" * 64):
            self.assertEqual(session.replay(p3, self.eda_ws, solve_fn=_mock_m1_solver)["verdict"], "REPIN")

        # Tampering with candidate.json is caught by replay.
        cand_file = p3 / "candidate.json"
        orig_cand = cand_file.read_bytes()
        cand_file.write_bytes(orig_cand + b"\n")
        with self.assertRaisesRegex(DialogV2Error, "candidate.json"):
            session.replay(p3, self.eda_ws, solve_fn=_mock_m1_solver)
        cand_file.write_bytes(orig_cand)

    def test_nl_cross_turn_cancel_relax_hybrid_and_r07_fix(self) -> None:
        # 1. M4 R07 phrasing ("只准改 B 端") + pool inventory + empty lock + signal lock + both ends.
        r07_text = "采用库存线束 H01。只接 B1。只准改 B 端。最多移动 4 个端子。"
        r07_draft = extract_rules_v2([r07_text], self.eda_ws)
        r07_audit = audit_draft_v2(r07_draft, [r07_text], self.eda_ws)
        self.assertTrue(r07_audit.passed, r07_audit.findings)
        r07_order, r07_cl, _ = build_clarification_checklist(r07_audit.draft, self.eda_ws, order_id="R07-FIX", audit_report=r07_audit)
        self.assertTrue(r07_cl.is_complete)
        assert r07_order is not None
        self.assertEqual(r07_order.movable_ends, frozenset({"B"}))

        rich_text = "从 H01 和 H02 中择优。只接 B0。双端可改。锁空孔 B 端 4 孔。保护 CAN 和 PWR 信号。"
        rich_draft = extract_rules_v2([rich_text], self.eda_ws)
        rich_audit = audit_draft_v2(rich_draft, [rich_text], self.eda_ws)
        self.assertTrue(rich_audit.passed, rich_audit.findings)
        rich_order, rich_cl, _ = build_clarification_checklist(rich_audit.draft, self.eda_ws, order_id="RICH-1", audit_report=rich_audit)
        self.assertTrue(rich_cl.is_complete)
        assert rich_order is not None
        self.assertEqual(rich_order.inventory_mode, "candidate_pool")
        self.assertEqual(rich_order.candidate_harnesses, ("H01", "H02"))
        self.assertEqual(rich_order.movable_ends, frozenset({"A", "B"}))
        self.assertEqual(rich_order.empty_locks_for_end("B"), frozenset({"4"}))
        self.assertTrue(any(lk.kind == "signal" and "CAN" in lk.signals for lk in rich_order.locks))

        # 2. Cross-turn NL cancellation, relaxation & stock switch without ORDER_CONFLICT dead end.
        session = DialogSessionV2(self.root / "nl-ops-orders")
        _, r1 = session.start("NL-OPS", self.eda_ws, text="使用 H01。只接子板 B1。只准动 B 端。锁住 B 端 2 孔。最多移动 1 个端子。")
        self.assertEqual(r1["work_order"]["max_moved"], 1)
        _, r2 = session.resume(
            "NL-OPS",
            "r001",
            self.eda_ws,
            text="取消锁孔 B 端 2 孔。把最多移动放宽到 2 个端子。改用 H02。",
        )
        self.assertIsNotNone(r2["confirmation_digest"])
        self.assertEqual(r2["work_order"]["candidate_harnesses"], ["H02"])
        self.assertEqual(r2["work_order"]["max_moved"], 2)
        self.assertEqual(r2["work_order"]["locks"], [])

        # 3. Hybrid NL+PatchOp completion -> confirm(--approve-digest) -> replay all revisions (regression for raw_text digest drift).
        h_p1, h_r1 = session.start("HYBRID-CONFIRM", self.eda_ws, text="只需连接子板 subB1，用 H01")
        self.assertIsNone(h_r1["confirmation_digest"])
        h_p2, h_r2 = session.resume(
            "HYBRID-CONFIRM",
            "r001",
            self.eda_ws,
            text="只准动 B 端",
            patches=[PatchOp("set", "max_moved", 2)],
        )
        self.assertIsNotNone(h_r2["confirmation_digest"])
        self.assertEqual(h_r2["work_order"]["raw_text"], "只需连接子板 subB1，用 H01\n只准动 B 端")
        h_p3, h_r3 = session.confirm(
            "HYBRID-CONFIRM",
            "r002",
            self.eda_ws,
            approve_digest=h_r2["confirmation_digest"],
            solve_fn=_mock_m1_solver,
        )
        self.assertEqual(h_r3["verdict"], "REPIN")
        self.assertEqual(h_r3["confirmed_digest"], h_r2["confirmation_digest"])
        for rev_dir in (h_p1, h_p2, h_p3):
            session.replay(rev_dir, self.eda_ws, solve_fn=_mock_m1_solver)

        # 4. Declining interactive approval does not create r003, and secret text is refused.
        with self.assertRaises(DialogV2Error):
            session.confirm("NL-OPS", "r002", self.eda_ws, approve_fn=lambda *_: False)
        self.assertFalse((self.root / "nl-ops-orders/r003").exists())
        with self.assertRaisesRegex(DialogV2Error, "凭据"):
            session.start("SECRET-BLK", self.eda_ws, text="用 H01 sk-proj-secret1234567890")
        self.assertFalse((self.root / "nl-ops-orders/SECRET-BLK").exists())


if __name__ == "__main__":
    unittest.main()
