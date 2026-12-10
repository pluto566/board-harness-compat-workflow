"""Provider retries, budget caps, and cassette caching tests."""

from __future__ import annotations

import json

import unittest
from decimal import Decimal

from urllib.error import URLError

from harness.providers import (
    BudgetPolicy,
    CassetteCache,
    DeepSeekProvider,
    OpenAICompatProvider,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ReservationLedger,
)

from tests.test_providers import (
    ProviderFixture,
    SAMPLE_DRAFT,
    make_chat_response,
    make_http_error,
    make_request,
)


class ProviderBudgetTests(ProviderFixture, unittest.TestCase):

    def test_request_bound_vs_ceiling_budget_reduction_and_non_overspend(self) -> None:
        # Build a realistic ~2 KB prompt comparable to M4 extraction prompts.
        long_prompt = "Extract constraints with strict source grounding. " * 35
        req = ProviderRequest(
            system_prompt=long_prompt,
            user_payload={"turns": [{"turn": 1, "text": "采用线束 H02；只接 subB0；仅 B 端退针；锁 A2、A3；至多动两针。"}]},
        )
        ceiling_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key=None,  # Offline preflight works without key.
            budget=BudgetPolicy(budget_mode="ceiling", max_calls=24, max_output_tokens=1024, max_usd=Decimal("10.00")),
        )
        bound_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-key-local",
            budget=BudgetPolicy(budget_mode="request_bound", max_calls=24, max_output_tokens=1024, max_usd=Decimal("0.10")),
        )
        ceiling_est = DeepSeekProvider(ceiling_cfg).estimate_reservation(req)
        bound_est = DeepSeekProvider(bound_cfg).estimate_reservation(req)
        ceiling_usd = Decimal(ceiling_est["reserved_usd"])
        bound_usd = Decimal(bound_est["reserved_usd"])

        # Ceiling matches exact M3/M4 formula (1,048,576 * 0.30 + 1024 * 1.20) / 1e6 = 0.3158016.
        self.assertEqual(ceiling_usd, Decimal("0.3158016"))
        # request_bound reduces over-reservation by > 150x on realistic requests.
        reduction = ceiling_usd / bound_usd
        self.assertGreater(reduction, Decimal("150"))
        self.assertEqual(bound_est["prompt_token_upper_bound"], bound_est["request_bytes"])

        # Worst-case valid BPE usage (prompt_tokens == request_bytes, completion == max_output_tokens)
        # still never exceeds reserved_usd.
        worst_usage = {
            "prompt_tokens": bound_est["request_bytes"],
            "completion_tokens": 1024,
            "total_tokens": bound_est["request_bytes"] + 1024,
        }
        provider = DeepSeekProvider(
            bound_cfg,
            transport=lambda *_: make_chat_response(model="deepseek-flash", usage=worst_usage),
        )
        resp = provider.extract(req)
        self.assertLessEqual(resp.estimated_usd, resp.reserved_usd)
        self.assertEqual(resp.estimated_usd, resp.reserved_usd)

        # COST_LIMIT blocks before transport when max_usd is below one reservation.
        called = False

        def never_called(*_):
            nonlocal called
            called = True
            return make_chat_response()

        tight_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-key-local",
            budget=BudgetPolicy(budget_mode="request_bound", max_calls=2, max_output_tokens=1024, max_usd=Decimal("0.0001")),
        )
        with self.assertRaises(ProviderErrorV2) as rejected:
            DeepSeekProvider(tight_cfg, transport=never_called).extract(req)
        self.assertEqual(rejected.exception.code, "COST_LIMIT")
        self.assertFalse(called)

    def test_retry_policy_reserves_each_attempt_and_respects_hard_caps(self) -> None:
        # 1. Default max_retries=0 fails immediately on 429 with 1 reservation.
        ledger_zero = ReservationLedger(self.root / "ledger-zero")
        calls_zero = 0

        def always_429(*_):
            nonlocal calls_zero
            calls_zero += 1
            raise make_http_error(429)

        cfg_zero = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-key-local",
            budget=BudgetPolicy(max_calls=5, max_retries=0, max_usd=Decimal("0.10")),
        )
        with self.assertRaises(ProviderErrorV2) as caught:
            DeepSeekProvider(cfg_zero, transport=always_429).extract(make_request(with_schema=False), ledger=ledger_zero)
        self.assertEqual(caught.exception.code, "HTTP_RATE_LIMIT")
        self.assertEqual(calls_zero, 1)
        self.assertEqual(ledger_zero.summary()["attempt_count"], 1)

        # 2. max_retries=2 recovers after 429 -> 500 -> 200 OK, writing 3 sequential reservations.
        ledger_ok = ReservationLedger(self.root / "ledger-ok")
        sleeps: list[float] = []
        seq = 0

        def transient_then_ok(*_):
            nonlocal seq
            seq += 1
            if seq == 1:
                raise make_http_error(429)
            if seq == 2:
                raise make_http_error(500)
            return make_chat_response(model="deepseek-flash")

        cfg_retry = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-key-local",
            budget=BudgetPolicy(max_calls=3, max_retries=2, retry_backoff_seconds=0.1, max_usd=Decimal("0.10")),
        )
        resp = DeepSeekProvider(cfg_retry, transport=transient_then_ok, sleep_fn=sleeps.append).extract(
            make_request(with_schema=False), ledger=ledger_ok
        )
        self.assertEqual(resp.attempts, 3)
        self.assertEqual(sleeps, [0.1, 0.2])
        self.assertEqual(ledger_ok.summary()["attempt_count"], 3)
        for idx in (1, 2, 3):
            self.assertTrue((self.root / f"ledger-ok/{idx:09d}.json").is_file())

        # 3. Timeout retries cleanly.
        timeout_calls = 0

        def timeout_once(*_):
            nonlocal timeout_calls
            timeout_calls += 1
            if timeout_calls == 1:
                raise URLError(TimeoutError("timed out"))
            return make_chat_response(model="deepseek-flash")

        resp_to = DeepSeekProvider(cfg_retry, transport=timeout_once, sleep_fn=lambda _: None).extract(
            make_request(with_schema=False)
        )
        self.assertEqual(timeout_calls, 2)
        self.assertEqual(resp_to.attempts, 2)

        # 4. Hard max_calls=2 halts retries before 3rd attempt even when max_retries=3.
        ledger_cap = ReservationLedger(self.root / "ledger-cap")
        cap_calls = 0

        def always_503(*_):
            nonlocal cap_calls
            cap_calls += 1
            raise make_http_error(503)

        cfg_cap = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-key-local",
            budget=BudgetPolicy(max_calls=2, max_retries=3, retry_backoff_seconds=0.0, max_usd=Decimal("0.10")),
        )
        with self.assertRaises(ProviderErrorV2) as capped:
            DeepSeekProvider(cfg_cap, transport=always_503, sleep_fn=lambda _: None).extract(
                make_request(with_schema=False), ledger=ledger_cap
            )
        self.assertEqual(capped.exception.code, "CALL_LIMIT")
        self.assertEqual(cap_calls, 2)
        self.assertEqual(ledger_cap.summary()["attempt_count"], 2)
        self.assertEqual(len(capped.exception.record["attempt_records"]), 2)

        # 5. Non-retryable 401 never retries even with max_retries=2.
        auth_calls = 0

        def fail_401(*_):
            nonlocal auth_calls
            auth_calls += 1
            raise make_http_error(401)

        with self.assertRaises(ProviderErrorV2) as auth_err:
            DeepSeekProvider(cfg_retry, transport=fail_401, sleep_fn=lambda _: None).extract(
                make_request(with_schema=False)
            )
        self.assertEqual(auth_err.exception.code, "HTTP_AUTH_ERROR")
        self.assertEqual(auth_calls, 1)

    def test_cassette_cache_hit_integrity_and_live_bypass(self) -> None:
        cache = CassetteCache(self.root / "cassettes")
        ledger = ReservationLedger(self.root / "cache-ledger")
        transport_calls = 0

        def transport(*_):
            nonlocal transport_calls
            transport_calls += 1
            return make_chat_response(model="deepseek-flash")

        cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-cache-key",
            budget=BudgetPolicy(max_calls=5, max_usd=Decimal("0.10")),
        )
        req = make_request(with_schema=False)
        provider = DeepSeekProvider(cfg, transport=transport)

        # First non-live call populates cassette.
        r1 = provider.extract(req, ledger=ledger, cache=cache, live=False)
        self.assertFalse(r1.from_cache)
        self.assertEqual(transport_calls, 1)
        self.assertEqual(ledger.summary()["attempt_count"], 1)

        # Second non-live call hits cassette with 0 network calls, 0 reservations, even without api_key.
        keyless = DeepSeekProvider(
            ProviderConfig(provider="deepseek", model="deepseek-flash", api_key=None, budget=cfg.budget),
            transport=transport,
        )
        r2 = keyless.extract(req, ledger=ledger, cache=cache, live=False)
        self.assertTrue(r2.from_cache)
        self.assertEqual(r2.attempts, 0)
        self.assertEqual(r2.reserved_usd, Decimal("0"))
        self.assertEqual(r2.parsed_json, SAMPLE_DRAFT)
        self.assertEqual(transport_calls, 1)
        self.assertEqual(ledger.summary()["attempt_count"], 1)

        # Live mode strictly bypasses cassette cache.
        r3 = provider.extract(req, ledger=ledger, cache=cache, live=True)
        self.assertFalse(r3.from_cache)
        self.assertEqual(r3.attempts, 1)
        self.assertEqual(transport_calls, 2)
        self.assertEqual(ledger.summary()["attempt_count"], 2)

        # Tampering with cassette entry is detected.
        cassette_file = next((self.root / "cassettes").rglob("*.json"))
        corrupted = json.loads(cassette_file.read_text(encoding="utf-8"))
        corrupted["request_sha256"] = "0" * 64
        cassette_file.write_text(json.dumps(corrupted), encoding="utf-8")
        with self.assertRaises(ProviderErrorV2) as tampered:
            keyless.extract(req, cache=cache, live=False)
        self.assertEqual(tampered.exception.code, "CACHE_CORRUPT")

    def test_cost_cap_stops_retry_and_protocol_edge_cases(self) -> None:
        # 1. Cost cap covers exactly 1 reservation; retry attempt 2 must fail COST_LIMIT before transport.
        req = make_request(with_schema=False)
        probe_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-cost-cap",
            budget=BudgetPolicy(budget_mode="request_bound", max_calls=5, max_retries=2, max_output_tokens=256, max_usd=Decimal("1.00")),
        )
        one_call_usd = Decimal(DeepSeekProvider(probe_cfg).estimate_reservation(req)["reserved_usd"])
        tight_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-cost-cap",
            budget=BudgetPolicy(
                budget_mode="request_bound",
                max_calls=5,
                max_retries=2,
                retry_backoff_seconds=0.0,
                max_output_tokens=256,
                max_usd=one_call_usd,
            ),
        )
        calls = 0

        def fail_429(*_):
            nonlocal calls
            calls += 1
            raise make_http_error(429)

        with self.assertRaises(ProviderErrorV2) as cost_stop:
            DeepSeekProvider(tight_cfg, transport=fail_429, sleep_fn=lambda _: None).extract(req)
        self.assertEqual(cost_stop.exception.code, "COST_LIMIT")
        self.assertEqual(calls, 1)

        # 2. tool_calling returning plain text without tool_calls degrades cleanly to json_object.
        modes_seen: list[str] = []

        def missing_tool_then_json(url, body, headers, timeout, max_bytes):
            payload = json.loads(body)
            if "tools" in payload:
                modes_seen.append("tool_calling")
                return make_chat_response(model="compat-m", content="not a tool call")
            modes_seen.append("json_object")
            return make_chat_response(model="compat-m")

        compat_cfg = ProviderConfig(
            provider="openai-compat",
            model="compat-m",
            base_url="https://compat.example.test/v1/chat/completions",
            api_key="compat-key",
            pricing=PricingRate(Decimal("0.20"), Decimal("0.80")),
            structured_output_modes=("tool_calling", "json_object"),
            budget=BudgetPolicy(max_calls=4, max_usd=Decimal("0.10")),
        )
        resp = OpenAICompatProvider(compat_cfg, transport=missing_tool_then_json).extract(make_request(with_schema=True))
        self.assertEqual(modes_seen, ["tool_calling", "json_object"])
        self.assertEqual(resp.structured_mode_used, "json_object")

        # 3. OpenAICompatProvider rejects plain HTTP by default.
        with self.assertRaises(ProviderErrorV2) as insecure:
            OpenAICompatProvider(
                ProviderConfig(
                    provider="openai-compat",
                    model="compat-m",
                    base_url="http://compat.example.test/v1/chat/completions",
                    api_key="compat-key",
                    pricing=PricingRate(Decimal("0.20"), Decimal("0.80")),
                )
            )
        self.assertEqual(insecure.exception.code, "INVALID_ENDPOINT")

        # 4. Inconsistent usage, usage limit, response limit, and request.bypass_cache.
        ds_cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-edge-key",
            budget=BudgetPolicy(max_calls=5, max_output_tokens=100, max_response_bytes=4096, max_usd=Decimal("0.10")),
        )
        for bad_transport, expected_code in (
            (lambda *_: make_chat_response(usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99}), "USAGE_INVALID"),
            (lambda *_: make_chat_response(usage={"prompt_tokens": True, "completion_tokens": 5, "total_tokens": 6}), "USAGE_INVALID"),
            (lambda *_: make_chat_response(usage={"prompt_tokens": 10, "completion_tokens": 101, "total_tokens": 111}), "USAGE_LIMIT"),
            (lambda *_: b"x" * 4097, "RESPONSE_LIMIT"),
        ):
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(ProviderErrorV2) as err:
                    DeepSeekProvider(ds_cfg, transport=bad_transport).extract(req)
                self.assertEqual(err.exception.code, expected_code)

        # 5. request.bypass_cache=True bypasses cassette even when live=False.
        cache = CassetteCache(self.root / "bypass-cassettes")
        hits = 0

        def counting_transport(*_):
            nonlocal hits
            hits += 1
            return make_chat_response(model="deepseek-flash")

        p = DeepSeekProvider(ds_cfg, transport=counting_transport)
        p.extract(make_request(with_schema=False, bypass_cache=False), cache=cache, live=False)
        self.assertEqual(hits, 1)
        p.extract(make_request(with_schema=False, bypass_cache=True), cache=cache, live=False)
        self.assertEqual(hits, 2)


if __name__ == "__main__":
    unittest.main()
