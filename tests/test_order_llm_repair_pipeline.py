"""Provider budget, replay, and dialog repair tests."""

from __future__ import annotations

import copy

import unittest
from decimal import Decimal

from harness.order_flow import (
    DialogSessionV2,
    build_work_order_v2,
    empty_draft_v2,
    extract_with_provider,
)
from harness.providers import CassetteCache, PricingRate, ProviderRequest, ReservationLedger

from tests.test_order_llm_repair import OrderLlmRepairFixture, _make_sequence_provider


class OrderLlmRepairPipelineTests(OrderLlmRepairFixture, unittest.TestCase):

    def test_budget_exhaustion_gracefully_degrades_to_initial_draft(self) -> None:
        text, good_draft = self._valid_order_text_and_draft()
        bad_quote = copy.deepcopy(good_draft)
        bad_quote["movable_ends"] = {"value": ["B"], "quote": "编造引文", "turn": 1}

        # Case 1: max_calls=1 allows initial extraction, blocks repair with CALL_LIMIT -> degraded_budget.
        provider_call_cap, calls1 = _make_sequence_provider([bad_quote, good_draft], max_calls=1)
        ledger1 = ReservationLedger(self.root / "ledger_call_cap")
        out1, resp1 = extract_with_provider([text], self.ws, provider_call_cap, ledger=ledger1)
        self.assertEqual(calls1[0], 1)
        self.assertEqual(out1, bad_quote)
        self.assertEqual(resp1.attempts, 1)
        self.assertEqual(resp1.receipt["repair"]["status"], "degraded_budget")
        self.assertTrue(resp1.receipt["repair"]["triggered"])
        self.assertEqual(resp1.receipt["repair"]["attempted_rounds"], 0)
        self.assertIn("CALL_LIMIT", resp1.receipt["repair"]["degraded_reason"] or "")

        # Case 2: COST_LIMIT allows 1st call, blocks larger 2nd repair call -> degraded_budget.
        tight_pricing = PricingRate(Decimal("1.00"), Decimal("1.00"))
        provider_tmp, _ = _make_sequence_provider([bad_quote], pricing=tight_pricing, max_usd=Decimal("1.00"))
        from harness.providers import ProviderRequest
        from harness.order_flow import build_extraction_system_prompt, build_draft_json_schema, SCHEMA_ORDER_DRAFT_V2
        est_first = provider_tmp.estimate_reservation(
            ProviderRequest(
                system_prompt=build_extraction_system_prompt(self.ws),
                user_payload={"turns": [{"turn": 1, "text": text}]},
                schema_name="order_draft_v2",
                schema_version=SCHEMA_ORDER_DRAFT_V2,
                json_schema=build_draft_json_schema(self.ws),
            )
        )
        first_reserved = Decimal(est_first["reserved_usd"])
        provider_cost_cap, calls2 = _make_sequence_provider(
            [bad_quote, good_draft],
            max_calls=5,
            pricing=tight_pricing,
            max_usd=first_reserved + Decimal("0.0001"),
        )
        ledger2 = ReservationLedger(self.root / "ledger_cost_cap")
        out2, resp2 = extract_with_provider([text], self.ws, provider_cost_cap, ledger=ledger2)
        self.assertEqual(calls2[0], 1)
        self.assertEqual(out2, bad_quote)
        self.assertEqual(resp2.receipt["repair"]["status"], "degraded_budget")
        self.assertIn("COST_LIMIT", resp2.receipt["repair"]["degraded_reason"] or "")

        # Case 3: Transport / HTTP error during repair -> degraded_error with reserved cost accounted for.
        provider_err, calls3 = _make_sequence_provider(
            [bad_quote, TimeoutError("simulated timeout")],
            max_calls=5,
        )
        ledger3 = ReservationLedger(self.root / "ledger_err")
        out3, resp3 = extract_with_provider([text], self.ws, provider_err, ledger=ledger3)
        self.assertEqual(calls3[0], 2)
        self.assertEqual(out3, bad_quote)
        self.assertEqual(resp3.attempts, 2)
        self.assertEqual(ledger3.summary()["attempt_count"], 2)
        self.assertEqual(resp3.receipt["repair"]["status"], "degraded_error")
        self.assertEqual(resp3.receipt["repair"]["attempted_rounds"], 1)
        self.assertTrue(resp3.receipt["repair"]["degraded_reason"])

    def test_max_repair_rounds_zero_and_cassette_replay(self) -> None:
        text, good_draft = self._valid_order_text_and_draft()
        bad_quote = copy.deepcopy(good_draft)
        bad_quote["movable_ends"] = {"value": ["B"], "quote": "假引文", "turn": 1}

        provider_disabled, calls = _make_sequence_provider([bad_quote, good_draft])
        out_disabled, resp_disabled = extract_with_provider(
            [text], self.ws, provider_disabled, max_repair_rounds=0
        )
        self.assertEqual(calls[0], 1)
        self.assertEqual(out_disabled, bad_quote)
        self.assertFalse(resp_disabled.receipt["repair"]["enabled"])
        self.assertEqual(resp_disabled.receipt["repair"]["status"], "disabled")

        # Cassette cache works cleanly across initial + repair calls with distinct request hashes.
        cache = CassetteCache(self.root / "cassette")
        ledger = ReservationLedger(self.root / "ledger_cache")
        provider_live, live_calls = _make_sequence_provider([bad_quote, good_draft])
        d1, r1 = extract_with_provider([text], self.ws, provider_live, ledger=ledger, cache=cache)
        self.assertEqual(live_calls[0], 2)
        self.assertEqual(d1, good_draft)
        self.assertFalse(r1.from_cache)

        provider_replay, replay_calls = _make_sequence_provider([])
        d2, r2 = extract_with_provider([text], self.ws, provider_replay, ledger=ledger, cache=cache)
        self.assertEqual(replay_calls[0], 0, "Both initial and repair requests should replay from cassette")
        self.assertEqual(d2, good_draft)
        self.assertTrue(r2.from_cache)
        self.assertEqual(r2.receipt["repair"]["status"], "repaired")

    def test_dialog_session_v2_pipeline_integration_with_repair(self) -> None:
        session = DialogSessionV2(self.root / "orders")
        text, good_draft = self._valid_order_text_and_draft()
        bad_quote = copy.deepcopy(good_draft)
        bad_quote["targets"] = {
            "value": [{"board_id": "subB0", "connector_ref": None, "end_id": "B", "requirement": "required", "compat_group": "default"}],
            "quote": "只连接subB0子板",
            "turn": 1,
        }

        provider, calls = _make_sequence_provider([bad_quote, good_draft])
        ledger = ReservationLedger(self.root / "ledger_dialog")
        _, rev = session.start(
            "ORD-REPAIR-01",
            self.ws,
            text=text,
            extractor="model",
            provider=provider,
            ledger=ledger,
        )
        self.assertEqual(calls[0], 2)
        self.assertIsNotNone(rev["confirmation_digest"])
        self.assertTrue(rev["checklist"]["is_complete"])
        self.assertEqual(rev["provider_receipt"]["repair"]["status"], "repaired")
        self.assertEqual(rev["provider_receipt"]["repair"]["trigger_codes"], ["QUOTE_NOT_FOUND"])

        # Schema repair on a case with VIEW_UNRESOLVED upgrades DRAFT_SCHEMA -> repaired_partial + VIEW_UNRESOLVED checklist.
        view_text = "用 H02。只接 B0。只准动 B 端。锁住 B 端最左孔。"
        valid_view_draft = empty_draft_v2()
        valid_view_draft["inventory_mode"] = {"value": "specific", "quote": "用 H02", "turn": 1}
        valid_view_draft["candidate_harnesses"] = {"value": ["H02"], "quote": "用 H02", "turn": 1}
        valid_view_draft["targets"] = {
            "value": [{"board_id": "subB0", "connector_ref": None, "end_id": "B", "requirement": "required", "compat_group": "default"}],
            "quote": "只接 B0",
            "turn": 1,
        }
        valid_view_draft["movable_ends"] = {"value": ["B"], "quote": "只准动 B 端", "turn": 1}
        valid_view_draft["uncertainties"] = [
            {
                "field": "locks",
                "reason_code": "MISSING_VIEW_FRAME",
                "quote": "锁住 B 端最左孔",
                "turn": 1,
                "detail": "缺少观察面与防呆朝向",
            }
        ]
        broken_view_draft = copy.deepcopy(valid_view_draft)
        broken_view_draft.pop("uncertainties")

        provider_partial, partial_calls = _make_sequence_provider([broken_view_draft, valid_view_draft])
        _, rev_partial = session.start(
            "ORD-REPAIR-02",
            self.ws,
            text=view_text,
            extractor="model",
            provider=provider_partial,
        )
        self.assertEqual(partial_calls[0], 2)
        self.assertIsNone(rev_partial["confirmation_digest"])
        self.assertEqual(rev_partial["provider_receipt"]["repair"]["status"], "repaired_partial")
        self.assertEqual(rev_partial["checklist"]["question_codes"], ["VIEW_UNRESOLVED"])

        # Verify WorkOrderV2 builds cleanly from the repaired state of ORD-REPAIR-01.
        wo, issues = build_work_order_v2(rev["constraints_state"], self.ws, order_id="ORD-REPAIR-01")
        self.assertEqual(issues, [])
        assert wo is not None
        self.assertEqual(wo.candidate_harnesses, ("H02",))


if __name__ == "__main__":
    unittest.main()
