"""Exercise DeepSeek's request and accounting boundary without a real API call."""

import json
import os
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from harness.legacy.providers import ProviderError, extract_deepseek


ENV = {
    "DEEPSEEK_API_KEY": "test-credential-local",
    "DEEPSEEK_MODEL": "deepseek-flash",
    "HARNESS_DEEPSEEK_MAX_CALLS": "2",
    "HARNESS_DEEPSEEK_MAX_REQUEST_BYTES": "8192",
    "HARNESS_DEEPSEEK_MAX_OUTPUT_TOKENS": "1024",
    "HARNESS_DEEPSEEK_MAX_USD": "1.00",
}
TURNS = ["用 H01 只接子板 B1。只准动 B 端。"]
DRAFT = {
    "harness_id": {"value": "H01", "quote": "用 H01", "turn": 1},
    "required_boards": {"value": ["subB1"], "quote": "只接子板 B1", "turn": 1},
    "movable_ends": {"value": ["B"], "quote": "只准动 B 端", "turn": 1},
    "locks": None, "max_moved": None, "visual_refs": [], "uncertainties": [],
}
USAGE = {
    "prompt_tokens": 132, "completion_tokens": 50, "total_tokens": 182,
    "prompt_cache_hit_tokens": 32, "prompt_cache_miss_tokens": 100,
    "prompt_tokens_details": {"cached_tokens": 32},
    "completion_tokens_details": {"reasoning_tokens": 0},
}


def response(*, content=None, finish="stop", model="deepseek-flash", usage=USAGE):
    text = json.dumps(DRAFT, ensure_ascii=False) if content is None else content
    return json.dumps({
        "id": "response-fixture", "object": "chat.completion", "created": 1796428800,
        "model": model, "system_fingerprint": "fp_fixture",
        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": text}}],
        "usage": usage,
    }, ensure_ascii=False).encode("utf-8")


class DeepSeekProviderTests(TestCase):
    def test_no_transport_with_missing_or_exceeded_limits(self):
        missing = {k: v for k, v in ENV.items() if k != "HARNESS_DEEPSEEK_MAX_USD"}
        for settings, number in (
            (missing, 1), (ENV, 3), (ENV, True),
            ({**ENV, "HARNESS_DEEPSEEK_MAX_USD": "0.30"}, 1),
            ({**ENV, "HARNESS_DEEPSEEK_MAX_REQUEST_BYTES": "10"}, 1),
        ):
            with self.subTest(settings=settings.keys(), number=number):
                with patch.dict(os.environ, settings, clear=True), patch("harness.legacy.providers._post") as post:
                    with self.assertRaises(ProviderError) as rejected:
                        extract_deepseek(TURNS, call_number=number)
                self.assertIs(rejected.exception.record["attempted"], False)
                self.assertIsNone(rejected.exception.record["usage"])
                post.assert_not_called()

    def test_request_and_record_are_limited_to_extraction(self):
        with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post", return_value=response()) as post:
            draft, record = extract_deepseek(TURNS, call_number=1)
        self.assertEqual(draft, DRAFT)
        self.assertIs(record["attempted"], True)
        self.assertEqual(record["usage"], USAGE)
        self.assertEqual(record["finish_reason"], "stop")
        self.assertEqual(record["model_returned"], "deepseek-flash")
        self.assertEqual(record["system_fingerprint"], "fp_fixture")
        self.assertEqual(json.loads(record["response_raw"]), DRAFT)
        self.assertNotIn(ENV["DEEPSEEK_API_KEY"], str(record))
        self.assertNotIn(TURNS[0], str(record["request_parameters"]))
        post.assert_called_once()
        body, key = post.call_args.args
        message = json.loads(body)
        self.assertEqual(key, ENV["DEEPSEEK_API_KEY"])
        self.assertEqual(set(message), {"model", "messages", "max_tokens", "thinking", "stream", "response_format"})
        self.assertEqual(message["response_format"], {"type": "json_object"})
        self.assertEqual(message["thinking"], {"type": "disabled"})
        self.assertFalse(message["stream"])
        self.assertEqual(message["max_tokens"], 1024)
        self.assertEqual(json.loads(message["messages"][1]["content"]), {"turns": [{"turn": 1, "text": TURNS[0]}]})

    def test_truncated_and_malformed_drafts_keep_usage_without_retry(self):
        malformed = ('{"locks":null,"locks":[]}', '{"locks":1e9999}', r'{"quote":"\ud800"}', "   ")
        for body in (response(finish="length"), *(response(content=text) for text in malformed)):
            with self.subTest(body=body):
                with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post", return_value=body) as post:
                    with self.assertRaises(ProviderError) as rejected:
                        extract_deepseek(TURNS, call_number=1)
                self.assertIs(rejected.exception.record["attempted"], True)
                self.assertEqual(rejected.exception.record["usage"], USAGE)
                post.assert_called_once()

    def test_missing_usage_is_unknown_and_inconsistent_usage_is_rejected(self):
        with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post", return_value=response(usage=None)):
            draft, record = extract_deepseek(TURNS, call_number=1)
        self.assertEqual(draft, DRAFT)
        self.assertIsNone(record["usage"])
        self.assertEqual(record["usage_status"], "missing")
        with patch.dict(os.environ, ENV, clear=True), patch(
            "harness.legacy.providers._post", return_value=response(usage={**USAGE, "total_tokens": 17}),
        ):
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek(TURNS, call_number=1)
        self.assertEqual(rejected.exception.record["usage_status"], "invalid")
        self.assertEqual(rejected.exception.record["usage"]["total_tokens"], 17)

    def test_transport_failure_counts_once_and_does_not_echo_key(self):
        with patch.dict(os.environ, ENV, clear=True), patch(
            "harness.legacy.providers._post", side_effect=URLError(ENV["DEEPSEEK_API_KEY"]),
        ) as post:
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek(TURNS, call_number=1)
        self.assertIs(rejected.exception.record["attempted"], True)
        self.assertIsNone(rejected.exception.record["usage"])
        self.assertNotIn(ENV["DEEPSEEK_API_KEY"], str(rejected.exception.record))
        post.assert_called_once()

    def test_credential_in_order_or_response_is_not_recorded(self):
        key = ENV["DEEPSEEK_API_KEY"]
        with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post") as post:
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek([key], call_number=1)
        post.assert_not_called()
        self.assertNotIn(key, str(rejected.exception.record))
        with patch.dict(os.environ, ENV, clear=True), patch(
            "harness.legacy.providers._post", return_value=response(content=json.dumps({"text": key})),
        ):
            with self.assertRaises(ProviderError) as echoed:
                extract_deepseek(TURNS, call_number=1)
        self.assertIs(echoed.exception.record["attempted"], True)
        self.assertNotIn(key, str(echoed.exception.record))

    def test_unexpected_model_is_rejected(self):
        with patch.dict(os.environ, ENV, clear=True), patch(
            "harness.legacy.providers._post", return_value=response(model="deepseek-v4-pro"),
        ):
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek(TURNS, call_number=1)
        self.assertEqual(rejected.exception.record["model_returned"], "deepseek-v4-pro")
        self.assertEqual(rejected.exception.record["usage"], USAGE)

    def test_reservation_precedes_transport_and_config_cannot_change(self):
        events = []

        def reserve(policy):
            events.append(("reserve", policy))

        def post(body, key):
            self.assertEqual([e[0] for e in events], ["reserve"])
            events.append(("post", None))
            return response()

        with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post", side_effect=post):
            _, record = extract_deepseek(TURNS, call_number=1, reserve=reserve)
        policy = events[0][1]
        self.assertEqual(policy, {"model": "deepseek-flash", "limits": record["limits"]})
        self.assertEqual([e[0] for e in events], ["reserve", "post"])
        with patch.dict(os.environ, {**ENV, "HARNESS_DEEPSEEK_MAX_CALLS": "1"}, clear=True), patch(
            "harness.legacy.providers._post",
        ) as blocked:
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek(TURNS, call_number=2, previous_policy=policy, reserve=reserve)
        self.assertEqual(rejected.exception.record["error_code"], "CONFIG_CHANGED")
        self.assertIs(rejected.exception.record["attempted"], False)
        blocked.assert_not_called()
        self.assertEqual([e[0] for e in events], ["reserve", "post"])

    def test_local_reservation_failure_prevents_transport(self):
        def reserve(policy):
            raise OSError(ENV["DEEPSEEK_API_KEY"])
        with patch.dict(os.environ, ENV, clear=True), patch("harness.legacy.providers._post") as post:
            with self.assertRaises(ProviderError) as rejected:
                extract_deepseek(TURNS, call_number=1, reserve=reserve)
        self.assertEqual(rejected.exception.record["error_code"], "RESERVATION_FAILED")
        self.assertIs(rejected.exception.record["attempted"], False)
        self.assertNotIn(ENV["DEEPSEEK_API_KEY"], str(rejected.exception.record))
        post.assert_not_called()
