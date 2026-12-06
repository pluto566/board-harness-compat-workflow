"""Generic OpenAI-compatible and loopback-only Local LLM provider adapters."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Mapping

from .http_client import TransportFn, _HttpChatProvider
from .types import (
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    SecretScrubber,
)

LOCAL_DEFAULT_URL = "http://127.0.0.1:11434/v1/chat/completions"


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
            from .registry import load_pricing_table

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
