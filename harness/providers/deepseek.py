"""DeepSeek chat completions provider adapter with thinking=disabled and strict accounting."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Callable, Mapping

from .http_client import TransportFn, _HttpChatProvider
from .types import (
    VALID_STRUCTURED_MODES,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    SecretScrubber,
)

DEEPSEEK_DEFAULT_URL = "https://api.deepseek.com/chat/completions"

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
