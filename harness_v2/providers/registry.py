"""Pricing table loader and concrete LLM provider registry."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping

from .deepseek import DEEPSEEK_DEFAULT_URL, DEEPSEEK_PRICING_TABLE, DeepSeekProvider
from .http_client import LOOPBACK_HOSTS
from .openai_compat import LOCAL_DEFAULT_URL, LocalLLMProvider, OpenAICompatProvider
from .types import (
    ExtractionProvider,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    strict_json_loads,
)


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


__all__ = [
    "DEEPSEEK_DEFAULT_URL",
    "DEEPSEEK_PRICING_TABLE",
    "DeepSeekProvider",
    "LOCAL_DEFAULT_URL",
    "LOOPBACK_HOSTS",
    "LocalLLMProvider",
    "OpenAICompatProvider",
    "create_provider",
    "list_providers",
    "load_pricing_table",
    "register_provider",
]
