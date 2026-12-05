"""Concrete provider adapters (DeepSeek, OpenAI-compatible, Local LLM) and registry."""

from __future__ import annotations

import json
import os
import time
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import (
    BudgetPolicy,
    CassetteCache,
    ExtractionProvider,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    ReservationLedger,
    SecretScrubber,
    VALID_STRUCTURED_MODES,
    canonical_json_bytes,
    sha256_hex,
    strict_json_loads,
    utc_now_iso,
)

DEEPSEEK_DEFAULT_URL = "https://api.deepseek.com/chat/completions"
LOCAL_DEFAULT_URL = "http://127.0.0.1:11434/v1/chat/completions"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEEPSEEK_PRICING_TABLE: dict[str, PricingRate] = {
    "deepseek-flash": PricingRate(
        input_usd_per_million=Decimal("0.30"),
        output_usd_per_million=Decimal("1.20"),
        cached_input_usd_per_million=Decimal("0.03"),
        review_date="2026-12-05",
        source_url="https://api-docs.deepseek.com/quick_start/pricing/",
        deployed_model="DeepSeek-V4.1-Flash-1017",
    ),
    "deepseek-v4-pro": PricingRate(
        input_usd_per_million=Decimal("1.32"),
        output_usd_per_million=Decimal("3.96"),
        cached_input_usd_per_million=Decimal("0.132"),
        review_date="2026-12-05",
        source_url="https://api-docs.deepseek.com/quick_start/pricing/",
        deployed_model="DeepSeek-V4-Pro-0813",
    ),
}

TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
CACHE_FIELDS = ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
TOKEN_DETAILS = {
    "prompt_tokens_details": ("cached_tokens",),
    "completion_tokens_details": ("reasoning_tokens", "safety_tokens"),
}

TransportFn = Callable[[str, bytes, dict[str, str], float, int], bytes]


class _NoRedirect(HTTPRedirectHandler):
    """Refuse all HTTP redirects to prevent SSRF and credential forwarding."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _stdlib_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout_seconds: float,
    max_response_bytes: int,
) -> bytes:
    req = Request(url, data=body, method="POST", headers=headers)
    with build_opener(_NoRedirect()).open(req, timeout=timeout_seconds) as resp:
        return resp.read(max_response_bytes + 1)


def _decimal(value: Any, name: str) -> Decimal:
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a valid decimal number") from None
    if not dec.is_finite() or dec < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return dec


def load_pricing_table(source: Path | str | Mapping[str, Any]) -> dict[str, PricingRate]:
    """Load an external model pricing table from a JSON file or mapping."""
    if isinstance(source, (Path, str)):
        raw = strict_json_loads(Path(source).read_bytes(), str(source))
    elif isinstance(source, Mapping):
        raw = dict(source)
    else:
        raise ValueError("pricing_table must be a Path, file path string, or mapping")
    models_section = raw.get("models", raw) if isinstance(raw.get("models"), dict) else raw
    table: dict[str, PricingRate] = {}
    for model_id, item in models_section.items():
        if isinstance(item, PricingRate):
            table[model_id] = item
            continue
        if not isinstance(item, Mapping):
            raise ValueError(f"Pricing entry for {model_id!r} must be a mapping")
        cached = item.get("cached_input_usd_per_million")
        table[str(model_id)] = PricingRate(
            input_usd_per_million=_decimal(item["input_usd_per_million"], f"{model_id}.input"),
            output_usd_per_million=_decimal(item["output_usd_per_million"], f"{model_id}.output"),
            cached_input_usd_per_million=None if cached is None else _decimal(cached, f"{model_id}.cached"),
            review_date=str(item.get("review_date", "")),
            source_url=str(item.get("source_url", "")),
            deployed_model=item.get("deployed_model"),
        )
    return table


def _validate_url(url: str, *, allow_http: bool, loopback_only: bool, scrubber: SecretScrubber) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ProviderErrorV2("INVALID_ENDPOINT", "Provider base_url is required", scrubber=scrubber)
    parsed = urlsplit(url.strip())
    allowed_schemes = ("http", "https") if allow_http else ("https",)
    if parsed.scheme not in allowed_schemes:
        raise ProviderErrorV2(
            "INVALID_ENDPOINT",
            f"Unsupported URL scheme {parsed.scheme!r} (allowed: {', '.join(allowed_schemes)})",
            scrubber=scrubber,
        )
    if parsed.username is not None or parsed.password is not None:
        raise ProviderErrorV2(
            "INVALID_ENDPOINT", "Embedded URL credentials are not permitted", scrubber=scrubber
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise ProviderErrorV2("INVALID_ENDPOINT", "Endpoint URL is missing a hostname", scrubber=scrubber)
    if loopback_only and host not in LOOPBACK_HOSTS:
        raise ProviderErrorV2(
            "NON_LOOPBACK_ENDPOINT",
            f"LocalLLMProvider only permits loopback hosts {sorted(LOOPBACK_HOSTS)}, got {host!r}",
            record={"endpoint_host": host},
            scrubber=scrubber,
        )
    return url.strip()


def _validate_usage(
    data: dict[str, Any],
    budget: BudgetPolicy,
    pricing: PricingRate,
    record: dict[str, Any],
    scrubber: SecretScrubber,
) -> tuple[dict[str, Any] | None, str, Decimal | None]:
    usage = data.get("usage")
    if usage is None:
        return None, "missing", None
    if not isinstance(usage, dict):
        raise ProviderErrorV2("USAGE_INVALID", "Provider usage payload must be an object", record=record, scrubber=scrubber)
    known: dict[str, Any] = {
        name: usage[name]
        for name in TOKEN_FIELDS + CACHE_FIELDS
        if type(usage.get(name)) is int and usage[name] >= 0
    }
    record["usage"], record["usage_status"] = known or None, "invalid"
    if not all(name in known for name in TOKEN_FIELDS):
        raise ProviderErrorV2("USAGE_INVALID", "Provider usage is missing token counts", record=record, scrubber=scrubber)
    if (
        known["prompt_tokens"] + known["completion_tokens"] != known["total_tokens"]
        or any(name in usage and name not in known for name in CACHE_FIELDS)
        or (
            all(name in known for name in CACHE_FIELDS)
            and sum(known[name] for name in CACHE_FIELDS) != known["prompt_tokens"]
        )
    ):
        raise ProviderErrorV2("USAGE_INVALID", "Provider usage token counts are inconsistent", record=record, scrubber=scrubber)
    for group, names in TOKEN_DETAILS.items():
        details = usage.get(group)
        if details is None:
            continue
        if not isinstance(details, dict) or any(
            type(details[n]) is not int or details[n] < 0 for n in names if n in details
        ):
            raise ProviderErrorV2("USAGE_INVALID", f"Invalid {group} structure", record=record, scrubber=scrubber)
        known[group] = {n: details[n] for n in names if n in details}
    cached = known.get("prompt_tokens_details", {}).get("cached_tokens")
    if cached is not None and (
        cached > known["prompt_tokens"] or cached != known.get("prompt_cache_hit_tokens", cached)
    ):
        raise ProviderErrorV2("USAGE_INVALID", "Cached prompt token details are inconsistent", record=record, scrubber=scrubber)
    record["usage_status"] = "reported"
    if known["completion_tokens"] > budget.max_output_tokens or known["prompt_tokens"] > budget.context_token_ceiling:
        raise ProviderErrorV2("USAGE_LIMIT", "Reported token usage exceeds configured limits", record=record, scrubber=scrubber)
    cached_tokens = cached if cached is not None else known.get("prompt_cache_hit_tokens", 0)
    estimated = budget.estimate_actual_usd(
        known["prompt_tokens"], known["completion_tokens"], pricing, cached_prompt_tokens=cached_tokens
    )
    return known, "reported", estimated


class _HttpChatProvider:
    """Shared OpenAI-compatible HTTP chat extraction engine with fallback & caching."""

    _loopback_only: bool = False
    _require_api_key: bool = True

    def __init__(
        self,
        config: ProviderConfig,
        *,
        pricing: PricingRate,
        endpoint_url: str,
        transport: TransportFn | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        scrubber: SecretScrubber | None = None,
        record_cache_on_live: bool = False,
    ) -> None:
        self.config = config
        self.pricing = pricing
        base_scrubber = scrubber or SecretScrubber(include_env=True)
        self.scrubber = base_scrubber.with_secrets(config.api_key)
        self.endpoint_url = _validate_url(
            endpoint_url,
            allow_http=config.allow_insecure_http or self._loopback_only,
            loopback_only=self._loopback_only,
            scrubber=self.scrubber,
        )
        self._transport: TransportFn = transport or _stdlib_post
        self._sleep_fn = sleep_fn
        self._record_cache_on_live = record_cache_on_live
        self._preferred_mode: str | None = None

    def _effective_modes(self, request: ProviderRequest) -> tuple[str, ...]:
        modes = self.config.structured_output_modes
        if request.json_schema is None:
            modes = tuple(m for m in modes if m == "json_object") or ("json_object",)
        if self._preferred_mode in modes:
            idx = modes.index(self._preferred_mode)
            return modes[idx:]
        return modes

    def _extra_body_params(self, mode: str) -> dict[str, Any]:
        return {}

    def _build_wire_body(self, request: ProviderRequest, mode: str) -> tuple[bytes, dict[str, Any]]:
        user_content = request.canonical_user_content()
        system_content = request.system_prompt
        if mode == "json_object" and request.json_schema is not None:
            schema_compact = canonical_json_bytes(request.json_schema).decode("utf-8")
            system_content = f"{system_content}\n\nJSON Schema:\n{schema_compact}"
        params: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.budget.max_output_tokens,
            "stream": False,
        }
        if self.config.temperature is not None:
            params["temperature"] = self.config.temperature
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
        params.update(self._extra_body_params(mode))
        payload = {
            **params,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": user_content},
            ],
        }
        body = canonical_json_bytes(payload)
        return body, params

    def _policy_identity(self) -> dict[str, Any]:
        return {
            "provider": self.config.provider,
            "model": self.config.model,
            "endpoint_url": self.endpoint_url,
            "budget": self.config.budget.to_dict(self.pricing),
        }

    def estimate_reservation(self, request: ProviderRequest) -> dict[str, Any]:
        modes = self._effective_modes(request)
        primary_mode = modes[0]
        body, params = self._build_wire_body(request, primary_mode)
        if len(body) > self.config.budget.max_request_bytes:
            raise ProviderErrorV2(
                "REQUEST_LIMIT",
                f"Request body {len(body)} bytes exceeds max_request_bytes {self.config.budget.max_request_bytes}",
                record={"request_bytes": len(body), "max_request_bytes": self.config.budget.max_request_bytes},
                scrubber=self.scrubber,
            )
        reserved = self.config.budget.reserve_usd_for_request(len(body), self.pricing)
        return {
            "provider": self.config.provider,
            "model": self.config.model,
            "structured_mode": primary_mode,
            "budget_mode": self.config.budget.budget_mode,
            "request_bytes": len(body),
            "prompt_token_upper_bound": self.config.budget.prompt_token_upper_bound(len(body)),
            "max_output_tokens": self.config.budget.max_output_tokens,
            "reserved_usd": str(reserved),
            "request_sha256": sha256_hex(body),
            "request_parameters": params,
            **request.content_fingerprint(),
        }

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        for k, v in self.config.extra_headers:
            headers[k] = v
        return headers

    def _check_model_returned(self, returned: str | None, record: dict[str, Any]) -> None:
        if not returned:
            raise ProviderErrorV2("INVALID_RESPONSE", "Response is missing model identifier", record=record, scrubber=self.scrubber)

    def _extract_choice_content(self, data: dict[str, Any], mode: str, request: ProviderRequest, record: dict[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ProviderErrorV2("INVALID_RESPONSE", "Expected exactly one choice in completion", record=record, scrubber=self.scrubber)
        choice = choices[0]
        finish = choice.get("finish_reason")
        if isinstance(finish, str) and not self.scrubber.contains_secret(finish):
            record["finish_reason"] = finish
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ProviderErrorV2("INVALID_RESPONSE", "Choice message must have assistant role", record=record, scrubber=self.scrubber)
        if mode == "tool_calling":
            tool_calls = message.get("tool_calls")
            if not isinstance(tool_calls, list) or len(tool_calls) != 1 or not isinstance(tool_calls[0], dict):
                raise ProviderErrorV2("TOOL_CALL_MISSING", "Expected one structured tool_call in response", record=record, scrubber=self.scrubber)
            func = tool_calls[0].get("function")
            if not isinstance(func, dict) or func.get("name") != request.schema_name:
                raise ProviderErrorV2("TOOL_CALL_MISMATCH", "Returned tool_call function name does not match schema", record=record, scrubber=self.scrubber)
            args = func.get("arguments")
            if not isinstance(args, str) or not args.strip():
                raise ProviderErrorV2("INCOMPLETE_RESPONSE", "Tool call arguments are empty", record=record, scrubber=self.scrubber)
            if finish not in ("tool_calls", "stop"):
                raise ProviderErrorV2("INCOMPLETE_RESPONSE", f"Incomplete tool call finish_reason={finish!r}", record=record, scrubber=self.scrubber)
            return args
        if message.get("tool_calls") not in (None, []):
            raise ProviderErrorV2("INVALID_RESPONSE", "Unexpected tool_calls in text completion mode", record=record, scrubber=self.scrubber)
        content = message.get("content")
        if not isinstance(content, str):
            raise ProviderErrorV2("INVALID_RESPONSE", "Assistant content must be a string", record=record, scrubber=self.scrubber)
        if finish != "stop" or not content.strip():
            record["response_raw"] = self.scrubber.scrub_text(content)
            raise ProviderErrorV2("INCOMPLETE_RESPONSE", f"Incomplete completion (finish_reason={finish!r})", record=record, scrubber=self.scrubber)
        return content

    def _parse_response(
        self, raw: bytes, mode: str, request: ProviderRequest, record: dict[str, Any]
    ) -> tuple[dict[str, Any], str, str | None, dict[str, Any] | None, str, Decimal | None]:
        if len(raw) > self.config.budget.max_response_bytes:
            raise ProviderErrorV2("RESPONSE_LIMIT", "Provider response exceeds max_response_bytes", record=record, scrubber=self.scrubber)
        try:
            data = strict_json_loads(raw, self.config.provider)
        except ValueError as exc:
            raise ProviderErrorV2("INVALID_RESPONSE", f"Invalid provider JSON response: {exc}", record=record, scrubber=self.scrubber) from None
        usage, usage_status, estimated_usd = _validate_usage(data, self.config.budget, self.pricing, record, self.scrubber)
        for src, dst in (("id", "response_id"), ("model", "model_returned"), ("system_fingerprint", "system_fingerprint")):
            val = data.get(src)
            if isinstance(val, str) and val and not self.scrubber.contains_secret(val):
                record[dst] = val
        if type(data.get("created")) is int and data["created"] >= 0:
            record["response_created"] = data["created"]
        if data.get("object") not in ("chat.completion", None) or "error" in data:
            raise ProviderErrorV2("INVALID_RESPONSE", "Response is not a valid chat.completion object", record=record, scrubber=self.scrubber)
        model_returned = record.get("model_returned")
        self._check_model_returned(model_returned, record)
        content = self._extract_choice_content(data, mode, request, record)
        if self.scrubber.contains_secret(content):
            raise ProviderErrorV2("CREDENTIAL_IN_RESPONSE", "Provider output contained a secret token", record=record, scrubber=self.scrubber)
        try:
            parsed = strict_json_loads(content, "model-draft")
        except ValueError as exc:
            record["response_raw"] = self.scrubber.scrub_text(content)
            raise ProviderErrorV2("INVALID_DRAFT", f"Model draft JSON is invalid: {exc}", record=record, scrubber=self.scrubber) from None
        record["response_raw"] = content
        return parsed, content, model_returned, usage, usage_status, estimated_usd

    def _send_once(self, body: bytes, record: dict[str, Any]) -> bytes:
        try:
            return self._transport(
                self.endpoint_url,
                body,
                self._headers(),
                self.config.budget.timeout_seconds,
                self.config.budget.max_response_bytes,
            )
        except HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            except Exception:
                pass
            if code == 429:
                raise ProviderErrorV2("HTTP_RATE_LIMIT", f"Provider returned HTTP {code}", record=record, retryable=True, http_status=code, scrubber=self.scrubber) from None
            if 500 <= code <= 599:
                raise ProviderErrorV2("HTTP_SERVER_ERROR", f"Provider returned HTTP {code}", record=record, retryable=True, http_status=code, scrubber=self.scrubber) from None
            if 300 <= code < 400:
                raise ProviderErrorV2("HTTP_REDIRECT_BLOCKED", f"Provider redirect HTTP {code} blocked", record=record, retryable=False, http_status=code, scrubber=self.scrubber) from None
            if code in (401, 403):
                raise ProviderErrorV2("HTTP_AUTH_ERROR", f"Provider rejected credentials (HTTP {code})", record=record, retryable=False, http_status=code, scrubber=self.scrubber) from None
            raise ProviderErrorV2("HTTP_BAD_REQUEST", f"Provider rejected request (HTTP {code})", record=record, retryable=False, http_status=code, scrubber=self.scrubber) from None
        except (OSError, HTTPException) as exc:
            if isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
                raise ProviderErrorV2("TIMEOUT", "Provider request timed out", record=record, retryable=True, scrubber=self.scrubber) from None
            raise ProviderErrorV2("TRANSPORT_ERROR", f"Provider transport failed ({type(exc).__name__})", record=record, retryable=True, scrubber=self.scrubber) from None

    def extract(
        self,
        request: ProviderRequest,
        *,
        ledger: ReservationLedger | None = None,
        cache: CassetteCache | None = None,
        live: bool = False,
    ) -> ProviderResponse:
        # Defense in depth: re-verify endpoint policy and scan inputs for secrets before any I/O.
        _validate_url(
            self.endpoint_url,
            allow_http=self.config.allow_insecure_http or self._loopback_only,
            loopback_only=self._loopback_only,
            scrubber=self.scrubber,
        )
        user_content = request.canonical_user_content()
        self.scrubber.assert_no_secrets(request.system_prompt, context="system_prompt")
        self.scrubber.assert_no_secrets(user_content, context="user_payload")

        modes = self._effective_modes(request)
        primary_body, _ = self._build_wire_body(request, modes[0])
        primary_req_sha = sha256_hex(primary_body)
        cache_key = CassetteCache.build_key(
            provider=self.config.provider,
            model=self.config.model,
            schema_version=request.schema_version,
            request_sha256=primary_req_sha,
        )

        if cache is not None:
            cached = cache.get(
                cache_key,
                expected_request_sha256=primary_req_sha,
                live=live,
                bypass=request.bypass_cache,
            )
            if cached is not None:
                payload = cached["payload"]
                est = payload.get("estimated_usd")
                return ProviderResponse(
                    provider=self.config.provider,
                    model_requested=self.config.model,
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

        if self._require_api_key and not self.config.api_key:
            raise ProviderErrorV2("CONFIG_REQUIRED", f"{self.config.provider} requires an api_key for network calls", scrubber=self.scrubber)

        active_ledger = ledger if ledger is not None else ReservationLedger(scrubber=self.scrubber)
        policy_id = self._policy_identity()
        negotiation_trace: list[dict[str, Any]] = []
        all_attempts: list[dict[str, Any]] = []
        total_reserved = Decimal("0")

        for idx, mode in enumerate(modes):
            body, params = self._build_wire_body(request, mode)
            if len(body) > self.config.budget.max_request_bytes:
                raise ProviderErrorV2(
                    "REQUEST_LIMIT",
                    f"Request body ({len(body)} bytes) exceeds max_request_bytes ({self.config.budget.max_request_bytes})",
                    record={"mode": mode, "request_bytes": len(body), "negotiation_trace": negotiation_trace},
                    scrubber=self.scrubber,
                )
            req_sha = sha256_hex(body)
            reserved_usd = self.config.budget.reserve_usd_for_request(len(body), self.pricing)

            def _attempt(call_number: int, reservation: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
                rec: dict[str, Any] = {
                    "provider": self.config.provider,
                    "model_requested": self.config.model,
                    "structured_mode": mode,
                    "call_number": call_number,
                    "attempted": True,
                    "usage": None,
                    "usage_status": "missing",
                    "request_bytes": len(body),
                    "reserved_usd": str(reserved_usd),
                    "request_sha256": req_sha,
                    "request_parameters": params,
                    "limits": self.config.budget.to_dict(self.pricing),
                    **request.content_fingerprint(),
                    "started_at": utc_now_iso(),
                }
                raw = self._send_once(body, rec)
                rec["finished_at"] = utc_now_iso()
                parsed_tuple = self._parse_response(raw, mode, request, rec)
                return parsed_tuple, rec

            has_fallback = idx + 1 < len(modes)
            try:
                (parsed_tuple, rec), mode_attempts = active_ledger.execute_with_retries(
                    policy=self.config.budget,
                    policy_identity=policy_id,
                    reserved_usd=reserved_usd,
                    request_sha256=req_sha,
                    mode=mode,
                    attempt_fn=_attempt,
                    sleep_fn=self._sleep_fn,
                )
                all_attempts.extend(mode_attempts)
                total_reserved += reserved_usd * len(mode_attempts)
                negotiation_trace.append({"mode": mode, "status": "ok", "attempts": len(mode_attempts)})
                self._preferred_mode = mode
                parsed, content, model_returned, usage, usage_status, estimated_usd = parsed_tuple
                rec.update(
                    negotiation_trace=negotiation_trace,
                    attempt_records=all_attempts,
                    total_reserved_usd=str(total_reserved),
                    estimated_usd=None if estimated_usd is None else str(estimated_usd),
                    from_cache=False,
                    cache_key=cache_key,
                )
                clean_receipt = self.scrubber.scrub_data(rec)
                if cache is not None and ((not live and not request.bypass_cache) or self._record_cache_on_live):
                    cache.put(
                        cache_key,
                        provider=self.config.provider,
                        model=self.config.model,
                        schema_version=request.schema_version,
                        request_sha256=primary_req_sha,
                        payload={
                            "model_returned": model_returned,
                            "structured_mode_used": mode,
                            "parsed_json": parsed,
                            "raw_content": content,
                            "usage": usage,
                            "usage_status": usage_status,
                            "estimated_usd": None if estimated_usd is None else str(estimated_usd),
                            "receipt": clean_receipt,
                        },
                        scrubber=self.scrubber,
                    )
                return ProviderResponse(
                    provider=self.config.provider,
                    model_requested=self.config.model,
                    model_returned=model_returned,
                    structured_mode_used=mode,
                    parsed_json=parsed,
                    raw_content=content,
                    usage=usage,
                    usage_status=usage_status,
                    estimated_usd=estimated_usd,
                    reserved_usd=total_reserved,
                    from_cache=False,
                    cache_key=cache_key,
                    attempts=len(all_attempts),
                    receipt=clean_receipt,
                )
            except ProviderErrorV2 as exc:
                mode_attempts = exc.record.get("attempt_records", [])
                all_attempts.extend(mode_attempts)
                total_reserved += reserved_usd * len(mode_attempts)
                can_degrade = has_fallback and (
                    (mode in ("json_schema", "tool_calling") and exc.code == "HTTP_BAD_REQUEST" and exc.http_status in (400, 404, 422))
                    or (mode == "tool_calling" and exc.code in ("TOOL_CALL_MISSING", "TOOL_CALL_MISMATCH"))
                )
                if can_degrade:
                    negotiation_trace.append({
                        "mode": mode,
                        "status": "fallback",
                        "error_code": exc.code,
                        "http_status": exc.http_status,
                    })
                    continue
                negotiation_trace.append({"mode": mode, "status": "failed", "error_code": exc.code})
                exc.record["negotiation_trace"] = negotiation_trace
                exc.record["attempt_records"] = all_attempts
                exc.record["total_reserved_usd"] = str(total_reserved)
                raise
        raise RuntimeError("No structured output modes configured")  # pragma: no cover


class DeepSeekProvider(_HttpChatProvider):
    """DeepSeek chat completions adapter with thinking=disabled and strict accounting."""

    _loopback_only = False
    _require_api_key = True

    def __init__(
        self,
        config: ProviderConfig,
        *,
        pricing_table: Mapping[str, PricingRate] | None = None,
        transport: TransportFn | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        scrubber: SecretScrubber | None = None,
        record_cache_on_live: bool = False,
    ) -> None:
        table = dict(DEEPSEEK_PRICING_TABLE)
        if pricing_table:
            table.update(pricing_table)
        pricing = config.pricing or table.get(config.model)
        if pricing is None:
            raise ProviderErrorV2("UNSUPPORTED_MODEL", f"No verified pricing for DeepSeek model {config.model!r}")
        modes = config.structured_output_modes
        if modes == VALID_STRUCTURED_MODES:
            modes = ("json_object",)
        effective_cfg = ProviderConfig(
            provider="deepseek",
            model=config.model,
            base_url=config.base_url or DEEPSEEK_DEFAULT_URL,
            api_key=config.api_key,
            pricing=pricing,
            budget=config.budget,
            structured_output_modes=modes,
            temperature=config.temperature,
            extra_headers=config.extra_headers,
            allow_insecure_http=config.allow_insecure_http,
        )
        super().__init__(
            effective_cfg,
            pricing=pricing,
            endpoint_url=effective_cfg.base_url or DEEPSEEK_DEFAULT_URL,
            transport=transport,
            sleep_fn=sleep_fn,
            scrubber=scrubber,
            record_cache_on_live=record_cache_on_live,
        )

    def _extra_body_params(self, mode: str) -> dict[str, Any]:
        return {"thinking": {"type": "disabled"}}

    def _check_model_returned(self, returned: str | None, record: dict[str, Any]) -> None:
        super()._check_model_returned(returned, record)
        assert returned is not None
        allowed = {self.config.model.casefold()}
        if self.pricing.deployed_model:
            allowed.add(self.pricing.deployed_model.casefold())
        if returned.casefold() not in allowed:
            raise ProviderErrorV2(
                "MODEL_MISMATCH",
                f"Returned model {returned!r} does not match configured {self.config.model!r}",
                record=record,
                scrubber=self.scrubber,
            )


class OpenAICompatProvider(_HttpChatProvider):
    """Generic OpenAI-compatible chat completions adapter with 3-tier schema negotiation."""

    _loopback_only = False
    _require_api_key = True

    def __init__(
        self,
        config: ProviderConfig,
        *,
        pricing_table: Path | str | Mapping[str, Any] | None = None,
        transport: TransportFn | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        scrubber: SecretScrubber | None = None,
        record_cache_on_live: bool = False,
    ) -> None:
        pricing = config.pricing
        if pricing is None and pricing_table is not None:
            table = load_pricing_table(pricing_table)
            pricing = table.get(config.model)
        if pricing is None:
            raise ProviderErrorV2(
                "PRICING_REQUIRED",
                f"OpenAICompatProvider requires explicit pricing or pricing_table entry for {config.model!r}",
            )
        if not config.base_url:
            raise ProviderErrorV2("INVALID_ENDPOINT", "OpenAICompatProvider requires an explicit base_url")
        super().__init__(
            config,
            pricing=pricing,
            endpoint_url=config.base_url,
            transport=transport,
            sleep_fn=sleep_fn,
            scrubber=scrubber,
            record_cache_on_live=record_cache_on_live,
        )


class LocalLLMProvider(OpenAICompatProvider):
    """Local Ollama / vLLM / llama.cpp adapter: zero cost, strict loopback allowlist."""

    _loopback_only = True
    _require_api_key = False

    def __init__(
        self,
        config: ProviderConfig,
        *,
        transport: TransportFn | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        scrubber: SecretScrubber | None = None,
        record_cache_on_live: bool = False,
    ) -> None:
        endpoint = config.base_url or LOCAL_DEFAULT_URL
        pricing = config.pricing or PricingRate.zero(source="local")
        local_cfg = ProviderConfig(
            provider="local",
            model=config.model,
            base_url=endpoint,
            api_key=config.api_key,
            pricing=pricing,
            budget=config.budget,
            structured_output_modes=config.structured_output_modes,
            temperature=config.temperature,
            extra_headers=config.extra_headers,
            allow_insecure_http=True,
        )
        super().__init__(
            local_cfg,
            transport=transport,
            sleep_fn=sleep_fn,
            scrubber=scrubber,
            record_cache_on_live=record_cache_on_live,
        )


_PROVIDER_REGISTRY: dict[str, Callable[..., ExtractionProvider]] = {
    "deepseek": DeepSeekProvider,
    "openai-compat": OpenAICompatProvider,
    "local": LocalLLMProvider,
}


def register_provider(name: str, factory: Callable[..., ExtractionProvider]) -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Provider name must be a non-empty string")
    _PROVIDER_REGISTRY[name.strip().lower()] = factory


def list_providers() -> tuple[str, ...]:
    return tuple(sorted(_PROVIDER_REGISTRY))


def create_provider(
    config_or_name: ProviderConfig | str,
    **kwargs: Any,
) -> ExtractionProvider:
    """Instantiate a registered provider from a ProviderConfig or provider name."""
    if isinstance(config_or_name, ProviderConfig):
        key = config_or_name.provider.strip().lower()
        factory = _PROVIDER_REGISTRY.get(key)
        if factory is None:
            raise ProviderErrorV2("UNKNOWN_PROVIDER", f"Unregistered provider {config_or_name.provider!r}")
        return factory(config_or_name, **kwargs)
    key = str(config_or_name).strip().lower()
    factory = _PROVIDER_REGISTRY.get(key)
    if factory is None:
        raise ProviderErrorV2("UNKNOWN_PROVIDER", f"Unregistered provider {config_or_name!r}")
    cfg_fields = {
        "model", "base_url", "api_key", "pricing", "budget",
        "structured_output_modes", "temperature", "extra_headers", "allow_insecure_http",
    }
    cfg_kwargs = {k: kwargs.pop(k) for k in list(kwargs) if k in cfg_fields}
    config = ProviderConfig(provider=key, **cfg_kwargs)
    return factory(config, **kwargs)
