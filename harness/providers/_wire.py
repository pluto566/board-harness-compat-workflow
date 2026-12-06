"""OpenAI-compatible chat-completion wire-body serialization and response parsing helpers."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable

from .types import (
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    SecretScrubber,
    canonical_json_bytes,
    strict_json_loads,
)


def build_chat_wire_body(
    config: ProviderConfig,
    request: ProviderRequest,
    mode: str,
    extra_params: dict[str, Any],
) -> tuple[bytes, dict[str, Any]]:
    user_content = request.canonical_user_content()
    system_content = request.system_prompt
    if mode == "json_object" and request.json_schema is not None:
        schema_compact = canonical_json_bytes(request.json_schema).decode("utf-8")
        system_content = f"{system_content}\n\nJSON Schema:\n{schema_compact}"
    params: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.budget.max_output_tokens,
        "stream": False,
    }
    if config.temperature is not None:
        params["temperature"] = config.temperature
    if mode == "json_schema":
        params["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": request.schema_name,
                "strict": True,
                "schema": request.json_schema,
            },
        }
    elif mode == "tool_calling":
        params["tools"] = [{
            "type": "function",
            "function": {
                "name": request.schema_name,
                "description": f"Emit structured payload conforming to {request.schema_version}.",
                "parameters": request.json_schema,
            },
        }]
        params["tool_choice"] = {"type": "function", "function": {"name": request.schema_name}}
    else:
        params["response_format"] = {"type": "json_object"}
    params.update(extra_params)
    payload = {
        **params,
        "messages": [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ],
    }
    return canonical_json_bytes(payload), params


def extract_choice_content(
    data: dict[str, Any],
    mode: str,
    request: ProviderRequest,
    record: dict[str, Any],
    scrubber: SecretScrubber,
) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ProviderErrorV2("INVALID_RESPONSE", "Expected exactly one choice in completion", record=record, scrubber=scrubber)
    choice = choices[0]
    finish = choice.get("finish_reason")
    if isinstance(finish, str) and not scrubber.contains_secret(finish):
        record["finish_reason"] = finish
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ProviderErrorV2("INVALID_RESPONSE", "Choice message must have assistant role", record=record, scrubber=scrubber)
    if mode == "tool_calling":
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or len(tool_calls) != 1 or not isinstance(tool_calls[0], dict):
            raise ProviderErrorV2("TOOL_CALL_MISSING", "Expected one structured tool_call in response", record=record, scrubber=scrubber)
        func = tool_calls[0].get("function")
        if not isinstance(func, dict) or func.get("name") != request.schema_name:
            raise ProviderErrorV2("TOOL_CALL_MISMATCH", "Returned tool_call function name does not match schema", record=record, scrubber=scrubber)
        args = func.get("arguments")
        if not isinstance(args, str) or not args.strip():
            raise ProviderErrorV2("INCOMPLETE_RESPONSE", "Tool call arguments are empty", record=record, scrubber=scrubber)
        if finish not in ("tool_calls", "stop"):
            raise ProviderErrorV2("INCOMPLETE_RESPONSE", f"Incomplete tool call finish_reason={finish!r}", record=record, scrubber=scrubber)
        return args
    if message.get("tool_calls") not in (None, []):
        raise ProviderErrorV2("INVALID_RESPONSE", "Unexpected tool_calls in text completion mode", record=record, scrubber=scrubber)
    content = message.get("content")
    if not isinstance(content, str):
        raise ProviderErrorV2("INVALID_RESPONSE", "Assistant content must be a string", record=record, scrubber=scrubber)
    if finish != "stop" or not content.strip():
        record["response_raw"] = scrubber.scrub_text(content)
        raise ProviderErrorV2("INCOMPLETE_RESPONSE", f"Incomplete completion (finish_reason={finish!r})", record=record, scrubber=scrubber)
    return content


def parse_chat_response(
    raw: bytes,
    *,
    config: ProviderConfig,
    mode: str,
    request: ProviderRequest,
    record: dict[str, Any],
    scrubber: SecretScrubber,
    validate_usage_fn: Callable[[dict[str, Any], dict[str, Any]], tuple[dict[str, Any] | None, str, Decimal | None]],
    check_model_fn: Callable[[str | None, dict[str, Any]], None],
    extract_choice_fn: Callable[[dict[str, Any], str, ProviderRequest, dict[str, Any]], str],
) -> tuple[dict[str, Any], str, str | None, dict[str, Any] | None, str, Decimal | None]:
    if len(raw) > config.budget.max_response_bytes:
        raise ProviderErrorV2("RESPONSE_LIMIT", "Provider response exceeds max_response_bytes", record=record, scrubber=scrubber)
    try:
        data = strict_json_loads(raw, config.provider)
    except ValueError as exc:
        raise ProviderErrorV2("INVALID_RESPONSE", f"Invalid provider JSON response: {exc}", record=record, scrubber=scrubber) from None
    usage, usage_status, estimated_usd = validate_usage_fn(data, record)
    for src, dst in (("id", "response_id"), ("model", "model_returned"), ("system_fingerprint", "system_fingerprint")):
        val = data.get(src)
        if isinstance(val, str) and val and not scrubber.contains_secret(val):
            record[dst] = val
    if type(data.get("created")) is int and data["created"] >= 0:
        record["response_created"] = data["created"]
    if data.get("object") not in ("chat.completion", None) or "error" in data:
        raise ProviderErrorV2("INVALID_RESPONSE", "Response is not a valid chat.completion object", record=record, scrubber=scrubber)
    model_returned = record.get("model_returned")
    check_model_fn(model_returned, record)
    content = extract_choice_fn(data, mode, request, record)
    if scrubber.contains_secret(content):
        raise ProviderErrorV2("CREDENTIAL_IN_RESPONSE", "Provider output contained a secret token", record=record, scrubber=scrubber)
    try:
        parsed = strict_json_loads(content, "model-draft")
    except ValueError as exc:
        record["response_raw"] = scrubber.scrub_text(content)
        raise ProviderErrorV2("INVALID_DRAFT", f"Model draft JSON is invalid: {exc}", record=record, scrubber=scrubber) from None
    record["response_raw"] = content
    return parsed, content, model_returned, usage, usage_status, estimated_usd


def build_cached_response(config: ProviderConfig, payload: dict[str, Any], cache_key: str) -> ProviderResponse:
    est = payload.get("estimated_usd")
    return ProviderResponse(
        provider=config.provider,
        model_requested=config.model,
        model_returned=payload.get("model_returned"),
        structured_mode_used=payload["structured_mode_used"],
        parsed_json=payload["parsed_json"],
        raw_content=payload["raw_content"],
        usage=payload.get("usage"),
        usage_status=payload.get("usage_status", "missing"),
        estimated_usd=None if est is None else Decimal(est),
        reserved_usd=Decimal("0"),
        from_cache=True,
        cache_key=cache_key,
        attempts=0,
        receipt={**payload.get("receipt", {}), "from_cache": True, "cache_key": cache_key},
    )
