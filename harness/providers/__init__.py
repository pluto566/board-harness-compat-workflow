"""Pluggable LLM provider adapters, exact budget gating, and replay caching for V2."""

from .deepseek import DEEPSEEK_DEFAULT_URL, DEEPSEEK_PRICING_TABLE, DeepSeekProvider
from .http_client import LOOPBACK_HOSTS
from .ledger import CassetteCache, ReservationLedger
from .openai_compat import LocalLLMProvider, OpenAICompatProvider
from .registry import (
    create_provider,
    list_providers,
    load_pricing_table,
    register_provider,
)
from .types import (
    BudgetPolicy,
    ExtractionProvider,
    PricingRate,
    ProviderConfig,
    ProviderErrorV2,
    ProviderRequest,
    ProviderResponse,
    SecretScrubber,
    canonical_json_bytes,
    pretty_json_bytes,
    sha256_hex,
    strict_json_loads,
    utc_now_iso,
)

__all__ = [
    "BudgetPolicy",
    "CassetteCache",
    "DEEPSEEK_DEFAULT_URL",
    "DEEPSEEK_PRICING_TABLE",
    "DeepSeekProvider",
    "ExtractionProvider",
    "LOOPBACK_HOSTS",
    "LocalLLMProvider",
    "OpenAICompatProvider",
    "PricingRate",
    "ProviderConfig",
    "ProviderErrorV2",
    "ProviderRequest",
    "ProviderResponse",
    "ReservationLedger",
    "SecretScrubber",
    "canonical_json_bytes",
    "create_provider",
    "list_providers",
    "load_pricing_table",
    "pretty_json_bytes",
    "register_provider",
    "sha256_hex",
    "strict_json_loads",
    "utc_now_iso",
]
