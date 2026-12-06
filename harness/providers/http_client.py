"""HTTP transport, endpoint/usage validation, and shared OpenAI-compatible chat provider engine."""

from __future__ import annotations

import time
from decimal import Decimal
from http.client import HTTPException
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ._wire import (
    build_cached_response,
    build_chat_wire_body,
    extract_choice_content,
    parse_chat_response,
)
from .ledger import CassetteCache, ReservationLedger
from .types import (
    BudgetPolicy,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    SecretScrubber,
    sha256_hex,
    utc_now_iso,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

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
        return build_chat_wire_body(self.config, request, mode, self._extra_body_params(mode))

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
        return extract_choice_content(data, mode, request, record, self.scrubber)

    def _parse_response(
        self, raw: bytes, mode: str, request: ProviderRequest, record: dict[str, Any]
    ) -> tuple[dict[str, Any], str, str | None, dict[str, Any] | None, str, Decimal | None]:
        return parse_chat_response(
            raw,
            config=self.config,
            mode=mode,
            request=request,
            record=record,
            scrubber=self.scrubber,
            validate_usage_fn=lambda d, r: _validate_usage(d, self.config.budget, self.pricing, r, self.scrubber),
            check_model_fn=self._check_model_returned,
            extract_choice_fn=self._extract_choice_content,
        )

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
                return build_cached_response(self.config, cached["payload"], cache_key)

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
