"""Provider adapters, local endpoint checks, and credential redaction tests."""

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

from harness.providers import (
    BudgetPolicy,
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


class ProviderFixture():

    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-providers-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class ProviderAdapterTests(ProviderFixture, unittest.TestCase):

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


if __name__ == "__main__":
    unittest.main()
