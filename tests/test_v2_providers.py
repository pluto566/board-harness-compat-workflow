"""Offline unit tests for harness_v2.providers (adapters, budgets, retries, cache, scrubbing)."""

from __future__ import annotations

import io
import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from harness_v2.providers import (
    BudgetPolicy,
    CassetteCache,
    DEEPSEEK_DEFAULT_URL,
    DeepSeekProvider,
    ExtractionProvider,
    LocalLLMProvider,
    OpenAICompatProvider,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ReservationLedger,
    SecretScrubber,
    create_provider,
    list_providers,
    load_pricing_table,
    register_provider,
)

SAMPLE_SCHEMA = {
    "type": "object",
    "properties": {
        "harness_id": {"type": "string"},
        "required_boards": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["harness_id", "required_boards"],
    "additionalProperties": False,
}

SAMPLE_DRAFT = {"harness_id": "H02", "required_boards": ["subB0"]}

SAMPLE_USAGE = {
    "prompt_tokens": 320,
    "completion_tokens": 60,
    "total_tokens": 380,
    "prompt_cache_hit_tokens": 120,
    "prompt_cache_miss_tokens": 200,
    "prompt_tokens_details": {"cached_tokens": 120},
}


def make_chat_response(
    *,
    content: str | None = None,
    tool_calls: list[dict] | None = None,
    finish_reason: str = "stop",
    model: str = "deepseek-flash",
    usage: dict | None = SAMPLE_USAGE,
) -> bytes:
    message: dict = {"role": "assistant"}
    if tool_calls is not None:
        message["content"] = None
        message["tool_calls"] = tool_calls
    else:
        message["content"] = json.dumps(SAMPLE_DRAFT, ensure_ascii=False) if content is None else content
    body = {
        "id": "resp-fixture-001",
        "object": "chat.completion",
        "created": 1796428800,
        "model": model,
        "system_fingerprint": "fp_v2_test",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
        "usage": usage,
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def make_http_error(code: int, url: str = "https://mock.local/v1/chat/completions") -> HTTPError:
    return HTTPError(url, code, f"HTTP {code}", hdrs=None, fp=io.BytesIO(b'{"error":"mock"}'))


def make_request(*, with_schema: bool = True, bypass_cache: bool = False) -> ProviderRequest:
    return ProviderRequest(
        system_prompt="Extract work-order constraints as strict JSON.",
        user_payload={"turns": [{"turn": 1, "text": "Use H02 for subB0, move B end only."}]},
        schema_name="order_draft_v2",
        schema_version="order-draft/2",
        json_schema=SAMPLE_SCHEMA if with_schema else None,
        bypass_cache=bypass_cache,
    )


class ProviderAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-providers-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_deepseek_provider_wire_contract_and_strict_json(self) -> None:
        seen: list[tuple[str, dict, dict]] = []

        def transport(url, body, headers, timeout, max_bytes):
            seen.append((url, json.loads(body), headers))
            return make_chat_response(model="deepseek-flash")

        cfg = ProviderConfig(
            provider="deepseek",
            model="deepseek-flash",
            api_key="ds-test-key-local",
            budget=BudgetPolicy(budget_mode="request_bound", max_calls=2, max_output_tokens=1024, max_usd=Decimal("0.05")),
        )
        provider = create_provider(cfg, transport=transport)
        self.assertIsInstance(provider, DeepSeekProvider)
        self.assertIsInstance(provider, ExtractionProvider)
        ledger = ReservationLedger(self.root / "ledger")

        resp = provider.extract(make_request(with_schema=False), ledger=ledger)
        self.assertEqual(resp.parsed_json, SAMPLE_DRAFT)
        self.assertEqual(resp.structured_mode_used, "json_object")
        self.assertEqual(resp.attempts, 1)
        self.assertFalse(resp.from_cache)
        self.assertIsNotNone(resp.estimated_usd)
        self.assertLessEqual(resp.estimated_usd, resp.reserved_usd)
        self.assertTrue((self.root / "ledger/000000001.json").is_file())

        url, payload, headers = seen[0]
        self.assertEqual(url, DEEPSEEK_DEFAULT_URL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertFalse(payload["stream"])
        self.assertEqual(headers["Authorization"], "Bearer ds-test-key-local")
        self.assertNotIn("ds-test-key-local", json.dumps(resp.receipt))

        # Reject duplicate keys, NaN/overflow, model mismatch, and HTTP redirect.
        for bad_transport, expected_code in (
            (lambda *_: make_chat_response(content='{"a":1,"a":2}'), "INVALID_DRAFT"),
            (lambda *_: make_chat_response(content='{"a":1e9999}'), "INVALID_DRAFT"),
            (lambda *_: make_chat_response(model="deepseek-v4-pro"), "MODEL_MISMATCH"),
            (lambda *_: (_ for _ in ()).throw(make_http_error(302)), "HTTP_REDIRECT_BLOCKED"),
        ):
            with self.subTest(expected_code=expected_code):
                bad_provider = DeepSeekProvider(cfg, transport=bad_transport)
                with self.assertRaises(ProviderErrorV2) as caught:
                    bad_provider.extract(make_request(with_schema=False))
                self.assertEqual(caught.exception.code, expected_code)

    def test_openai_compat_three_tier_structured_output_negotiation(self) -> None:
        pricing_path = self.root / "pricing.json"
        pricing_path.write_text(
            json.dumps({
                "models": {
                    "gpt-compat-mini": {
                        "input_usd_per_million": "0.40",
                        "output_usd_per_million": "1.60",
                        "review_date": "2026-12-05",
                    }
                }
            }),
            encoding="utf-8",
        )
        seen_payloads: list[dict] = []

        def transport(url, body, headers, timeout, max_bytes):
            payload = json.loads(body)
            seen_payloads.append(payload)
            if payload.get("response_format", {}).get("type") == "json_schema":
                raise make_http_error(400, url)
            if "tools" in payload:
                raise make_http_error(422, url)
            return make_chat_response(model="gpt-compat-mini")

        cfg = ProviderConfig(
            provider="openai-compat",
            model="gpt-compat-mini",
            base_url="https://compat.example.test/v1/chat/completions",
            api_key="compat-key-local",
            budget=BudgetPolicy(budget_mode="request_bound", max_calls=5, max_output_tokens=512, max_usd=Decimal("0.10")),
        )
        provider = create_provider(cfg, pricing_table=pricing_path, transport=transport)
        self.assertIsInstance(provider, OpenAICompatProvider)
        ledger = ReservationLedger(self.root / "negotiation-ledger")

        resp = provider.extract(make_request(with_schema=True), ledger=ledger)
        self.assertEqual(resp.structured_mode_used, "json_object")
        self.assertEqual(resp.attempts, 3)
        self.assertEqual(resp.parsed_json, SAMPLE_DRAFT)
        self.assertEqual(len(seen_payloads), 3)
        # Verify tier 1 (json_schema), tier 2 (tool_calling), tier 3 (json_object) wire shapes.
        self.assertEqual(seen_payloads[0]["response_format"]["type"], "json_schema")
        self.assertTrue(seen_payloads[0]["response_format"]["json_schema"]["strict"])
        self.assertEqual(seen_payloads[0]["temperature"], 0.0)
        self.assertEqual(seen_payloads[1]["tool_choice"]["function"]["name"], "order_draft_v2")
        self.assertEqual(seen_payloads[2]["response_format"], {"type": "json_object"})
        self.assertIn("JSON Schema:", seen_payloads[2]["messages"][0]["content"])
        # Every negotiation attempt was atomically reserved before transport.
        self.assertEqual(ledger.summary()["attempt_count"], 3)
        trace = resp.receipt["negotiation_trace"]
        self.assertEqual([t["mode"] for t in trace], ["json_schema", "tool_calling", "json_object"])
        self.assertEqual([t["status"] for t in trace], ["fallback", "fallback", "ok"])

        # Subsequent call reuses discovered working mode in 1 attempt (no redundant 400 probes).
        resp2 = provider.extract(make_request(with_schema=True), ledger=ledger)
        self.assertEqual(resp2.structured_mode_used, "json_object")
        self.assertEqual(resp2.attempts, 1)
        self.assertEqual(ledger.summary()["attempt_count"], 4)

    def test_openai_compat_tool_calling_tier_succeeds_after_json_schema_400(self) -> None:
        calls = 0

        def transport(url, body, headers, timeout, max_bytes):
            nonlocal calls
            calls += 1
            payload = json.loads(body)
            if payload.get("response_format", {}).get("type") == "json_schema":
                raise make_http_error(400, url)
            return make_chat_response(
                model="gpt-tool-model",
                finish_reason="tool_calls",
                tool_calls=[{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "order_draft_v2", "arguments": json.dumps(SAMPLE_DRAFT)},
                }],
            )

        cfg = ProviderConfig(
            provider="openai-compat",
            model="gpt-tool-model",
            base_url="https://compat.example.test/v1/chat/completions",
            api_key="compat-key-local",
            pricing=PricingRate(Decimal("0.50"), Decimal("1.50")),
            budget=BudgetPolicy(max_calls=3, max_usd=Decimal("0.05")),
        )
        provider = OpenAICompatProvider(cfg, transport=transport)
        resp = provider.extract(make_request(with_schema=True))
        self.assertEqual(calls, 2)
        self.assertEqual(resp.structured_mode_used, "tool_calling")
        self.assertEqual(resp.parsed_json, SAMPLE_DRAFT)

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

    def test_local_llm_provider_loopback_allowlist_and_zero_cost(self) -> None:
        # Allowed loopback hosts work with zero cost and no API key.
        for endpoint in (
            "http://127.0.0.1:11434/v1/chat/completions",
            "http://localhost:8000/v1/chat/completions",
            "http://[::1]:8080/v1/chat/completions",
        ):
            with self.subTest(endpoint=endpoint):
                seen_headers: list[dict] = []

                def local_transport(url, body, headers, timeout, max_bytes):
                    seen_headers.append(headers)
                    return make_chat_response(model="qwen2.5:14b")

                provider = create_provider(
                    "local",
                    model="qwen2.5:14b",
                    base_url=endpoint,
                    budget=BudgetPolicy(max_calls=2, max_usd=Decimal("0")),
                    transport=local_transport,
                )
                self.assertIsInstance(provider, LocalLLMProvider)
                resp = provider.extract(make_request(with_schema=True))
                self.assertEqual(resp.reserved_usd, Decimal("0"))
                self.assertEqual(resp.estimated_usd, Decimal("0"))
                self.assertNotIn("Authorization", seen_headers[0])

        # Non-loopback endpoints, embedded userinfo, and invalid schemes are strictly blocked.
        for bad_url, expected_code in (
            ("http://example.com/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("https://api.openai.com/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("http://192.168.1.50:11434/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("http://0.0.0.0:8000/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("http://127.0.0.1.evil.com/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("http://localhost.evil.com/v1/chat/completions", "NON_LOOPBACK_ENDPOINT"),
            ("http://localhost@evil.com/v1/chat/completions", "INVALID_ENDPOINT"),
            ("ftp://localhost/v1/chat/completions", "INVALID_ENDPOINT"),
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ProviderErrorV2) as blocked:
                    create_provider("local", model="qwen2.5:14b", base_url=bad_url)
                self.assertEqual(blocked.exception.code, expected_code)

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

    def test_secret_scrubber_blocks_and_redacts_credentials_everywhere(self) -> None:
        env_secret = "sk-proj-envsecret998877665544"
        cfg_secret = "custom-provider-token-xyz987654"
        with patch.dict(os.environ, {"OPENAI_API_KEY": env_secret}, clear=False):
            scrubber = SecretScrubber([cfg_secret], include_env=True)
            text = f"Authorization: Bearer abcdef1234567890 key={cfg_secret} env={env_secret}"
            scrubbed = scrubber.scrub_text(text)
            self.assertNotIn(env_secret, scrubbed)
            self.assertNotIn(cfg_secret, scrubbed)
            self.assertNotIn("abcdef1234567890", scrubbed)

            called = False

            def should_not_run(*_):
                nonlocal called
                called = True
                return make_chat_response()

            cfg = ProviderConfig(
                provider="deepseek",
                model="deepseek-flash",
                api_key=cfg_secret,
                budget=BudgetPolicy(max_calls=3, max_usd=Decimal("0.10")),
            )
            provider = DeepSeekProvider(cfg, transport=should_not_run)

            # 1. Credential in user payload blocked before transport.
            leaky_req = ProviderRequest(
                system_prompt="Extract order.",
                user_payload={"turns": [{"turn": 1, "text": f"Use H01 with {env_secret}"}]},
            )
            with self.assertRaises(ProviderErrorV2) as blocked:
                provider.extract(leaky_req)
            self.assertEqual(blocked.exception.code, "CREDENTIAL_DETECTED")
            self.assertFalse(called)
            self.assertNotIn(env_secret, str(blocked.exception))

            # 2. Credential echoed in response rejected and never persisted.
            echo_provider = DeepSeekProvider(
                cfg,
                transport=lambda *_: make_chat_response(content=json.dumps({"leak": cfg_secret})),
            )
            with self.assertRaises(ProviderErrorV2) as echoed:
                echo_provider.extract(make_request(with_schema=False))
            self.assertEqual(echoed.exception.code, "CREDENTIAL_IN_RESPONSE")
            self.assertNotIn(cfg_secret, str(echoed.exception))
            self.assertNotIn(cfg_secret, json.dumps(echoed.exception.record))

            # 3. Secret inside transport exception is scrubbed from error and record.
            err_provider = DeepSeekProvider(
                cfg,
                transport=lambda *_: (_ for _ in ()).throw(URLError(f"Bearer {cfg_secret}")),
            )
            with self.assertRaises(ProviderErrorV2) as transport_err:
                err_provider.extract(make_request(with_schema=False))
            self.assertNotIn(cfg_secret, str(transport_err.exception))
            self.assertNotIn(cfg_secret, json.dumps(transport_err.exception.record))

    def test_factory_registry_and_pricing_table_loader(self) -> None:
        self.assertTrue({"deepseek", "local", "openai-compat"} <= set(list_providers()))
        table = load_pricing_table({
            "custom-model": {
                "input_usd_per_million": "0.25",
                "output_usd_per_million": "1.00",
                "cached_input_usd_per_million": "0.05",
            }
        })
        self.assertEqual(table["custom-model"].input_usd_per_million, Decimal("0.25"))
        with self.assertRaises(ProviderErrorV2) as unknown:
            create_provider("unregistered-vendor", model="m1")
        self.assertEqual(unknown.exception.code, "UNKNOWN_PROVIDER")

        # Ledger policy lock rejects mid-run budget tampering and sequence gaps.
        ledger = ReservationLedger(self.root / "lock-ledger")
        p1 = BudgetPolicy(max_calls=3, max_usd=Decimal("0.10"))
        ledger.reserve(policy=p1, policy_identity={"m": "a"}, reserved_usd=Decimal("0.01"), request_sha256="a" * 64, mode="json_object")
        with self.assertRaises(ProviderErrorV2) as changed:
            ledger.reserve(policy=p1, policy_identity={"m": "b"}, reserved_usd=Decimal("0.01"), request_sha256="b" * 64, mode="json_object")
        self.assertEqual(changed.exception.code, "CONFIG_CHANGED")
        (self.root / "lock-ledger/000000003.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ProviderErrorV2) as gap:
            ledger.summary()
        self.assertEqual(gap.exception.code, "LEDGER_CORRUPT")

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
