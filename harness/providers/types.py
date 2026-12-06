"""Provider core types, secret scrubbing, pricing, budget policy, and ExtractionProvider protocol."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Iterable, Literal, Protocol, runtime_checkable

from ..io_utils import (
    ConfirmationRequiredV2,
    canonical_json_str,
    json_bytes,
    sha256_bytes,
    strict_json_object,
    utc_now_iso,
)

if TYPE_CHECKING:
    from .ledger import CassetteCache, ReservationLedger

TOKENS_PER_MILLION = Decimal(1_000_000)
OUTPUT_TOKEN_CEILING = 393_216
DEFAULT_CONTEXT_CEILING = 1_048_576
DEFAULT_ENV_SECRET_NAMES = (
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "HARNESS_LLM_API_KEY",
)
VALID_STRUCTURED_MODES = ("json_schema", "tool_calling", "json_object")

sha256_hex = sha256_bytes


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json_str(value).encode("utf-8")


def pretty_json_bytes(value: Any) -> bytes:
    return json_bytes(value, indent=2, sort_keys=False)


def strict_json_loads(raw: bytes | str, source: str = "json") -> dict[str, Any]:
    """Parse a JSON object strictly: no duplicate keys, no NaN/Infinity/overflow, no lone surrogates."""
    try:
        parsed = strict_json_object(raw, source)
        canonical_json_bytes(parsed)
        return parsed
    except (ConfirmationRequiredV2, ValueError, TypeError, UnicodeError) as exc:
        detail = exc.issue.detail if isinstance(exc, ConfirmationRequiredV2) else str(exc)
        raise ValueError(f"{source}: {detail}") from None


class SecretScrubber:
    """Detect and redact configured API keys and common bearer/secret token formats."""

    _TOKEN_PATTERNS = (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
        re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{12,}\b"),
        re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|secret[_-]?key)\s*([:=])\s*(['\"]?)[A-Za-z0-9._~+/=-]{12,}\3"),
    )

    def __init__(
        self,
        known_secrets: Iterable[str | None] = (),
        *,
        include_env: bool = True,
        env_names: Iterable[str] = DEFAULT_ENV_SECRET_NAMES,
    ) -> None:
        secrets: set[str] = set()
        for item in known_secrets:
            if isinstance(item, str) and item.strip():
                secrets.add(item.strip())
        if include_env:
            for name in env_names:
                val = os.environ.get(name, "").strip()
                if val:
                    secrets.add(val)
        self._secrets: tuple[str, ...] = tuple(sorted(secrets, key=len, reverse=True))

    def with_secrets(self, *extra: str | None) -> "SecretScrubber":
        return SecretScrubber((*self._secrets, *extra), include_env=False)

    def contains_secret(self, text: str) -> bool:
        if not text:
            return False
        for secret in self._secrets:
            if secret in text:
                return True
        return any(pattern.search(text) is not None for pattern in self._TOKEN_PATTERNS)

    def scrub_text(self, text: str, replacement: str = "[REDACTED]") -> str:
        if not text:
            return text
        cleaned = text
        for secret in self._secrets:
            if secret in cleaned:
                cleaned = cleaned.replace(secret, replacement)
        cleaned = self._TOKEN_PATTERNS[0].sub(f"Bearer {replacement}", cleaned)
        cleaned = self._TOKEN_PATTERNS[1].sub(replacement, cleaned)
        cleaned = self._TOKEN_PATTERNS[2].sub(rf"\1\2{replacement}", cleaned)
        return cleaned

    def scrub_data(self, value: Any, replacement: str = "[REDACTED]") -> Any:
        if isinstance(value, str):
            return self.scrub_text(value, replacement)
        if isinstance(value, dict):
            return {
                self.scrub_text(str(k), replacement): self.scrub_data(v, replacement)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.scrub_data(item, replacement) for item in value]
        if isinstance(value, tuple):
            return tuple(self.scrub_data(item, replacement) for item in value)
        return value

    def assert_no_secrets(self, text: str, *, context: str = "input", record: dict[str, Any] | None = None) -> None:
        if self.contains_secret(text):
            raise ProviderErrorV2(
                "CREDENTIAL_DETECTED",
                f"{context} contains an API key or secret token; remove credentials before proceeding",
                record=self.scrub_data(record or {}),
                retryable=False,
            )


class ProviderErrorV2(RuntimeError):
    """Structured provider failure carrying sanitized audit record and retryability."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        record: dict[str, Any] | None = None,
        retryable: bool = False,
        http_status: int | None = None,
        scrubber: SecretScrubber | None = None,
    ) -> None:
        scrub = scrubber or SecretScrubber(include_env=False)
        clean_msg = scrub.scrub_text(message)
        clean_record = scrub.scrub_data(dict(record or {}))
        clean_record["error_code"] = code
        clean_record["error"] = clean_msg
        if http_status is not None:
            clean_record["http_status"] = http_status
        super().__init__(clean_msg)
        self.code = code
        self.message = clean_msg
        self.record: dict[str, Any] = clean_record
        self.retryable = retryable
        self.http_status = http_status


@dataclass(frozen=True)
class PricingRate:
    """Token pricing in USD per million tokens (0 allowed for local inference)."""

    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    cached_input_usd_per_million: Decimal | None = None
    review_date: str = ""
    source_url: str = ""
    deployed_model: str | None = None

    def __post_init__(self) -> None:
        for attr in ("input_usd_per_million", "output_usd_per_million"):
            val = getattr(self, attr)
            if not isinstance(val, Decimal) or not val.is_finite() or val < 0:
                raise ValueError(f"{attr} must be a finite non-negative Decimal")
        if self.cached_input_usd_per_million is not None:
            val = self.cached_input_usd_per_million
            if not isinstance(val, Decimal) or not val.is_finite() or val < 0:
                raise ValueError("cached_input_usd_per_million must be a finite non-negative Decimal")

    @classmethod
    def zero(cls, *, source: str = "local") -> "PricingRate":
        return cls(Decimal("0"), Decimal("0"), Decimal("0"), review_date="local", source_url=source)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_usd_per_million": str(self.input_usd_per_million),
            "output_usd_per_million": str(self.output_usd_per_million),
            "cached_input_usd_per_million": (
                None if self.cached_input_usd_per_million is None else str(self.cached_input_usd_per_million)
            ),
            "review_date": self.review_date,
            "source_url": self.source_url,
            "deployed_model": self.deployed_model,
        }


@dataclass(frozen=True)
class BudgetPolicy:
    """Explicit spending, request size, retry, and reservation limits."""

    budget_mode: Literal["request_bound", "ceiling"] = "request_bound"
    max_calls: int = 10
    max_request_bytes: int = 65_536
    max_output_tokens: int = 2_048
    max_usd: Decimal = Decimal("1.00")
    context_token_ceiling: int = DEFAULT_CONTEXT_CEILING
    max_retries: int = 0
    retry_backoff_seconds: float = 0.25
    retry_backoff_multiplier: float = 2.0
    timeout_seconds: float = 45.0
    max_response_bytes: int = 2_097_152

    def __post_init__(self) -> None:
        if self.budget_mode not in ("request_bound", "ceiling"):
            raise ValueError("budget_mode must be 'request_bound' or 'ceiling'")
        if type(self.max_calls) is not int or self.max_calls < 1:
            raise ValueError("max_calls must be a positive integer")
        if type(self.max_request_bytes) is not int or self.max_request_bytes < 64:
            raise ValueError("max_request_bytes must be an integer >= 64")
        if type(self.max_output_tokens) is not int or not (1 <= self.max_output_tokens <= OUTPUT_TOKEN_CEILING):
            raise ValueError(f"max_output_tokens must be in 1..{OUTPUT_TOKEN_CEILING}")
        if type(self.context_token_ceiling) is not int or self.context_token_ceiling < 1:
            raise ValueError("context_token_ceiling must be a positive integer")
        if type(self.max_retries) is not int or self.max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer")
        if not isinstance(self.max_usd, Decimal) or not self.max_usd.is_finite() or self.max_usd < 0:
            raise ValueError("max_usd must be a finite non-negative Decimal")
        if self.timeout_seconds <= 0 or self.max_response_bytes < 64:
            raise ValueError("timeout_seconds and max_response_bytes must be positive")

    def prompt_token_upper_bound(self, request_bytes: int) -> int:
        if type(request_bytes) is not int or request_bytes < 0:
            raise ValueError("request_bytes must be a non-negative integer")
        if self.budget_mode == "ceiling":
            return self.context_token_ceiling
        return request_bytes

    def reserve_usd_for_request(self, request_bytes: int, pricing: PricingRate) -> Decimal:
        prompt_bound = self.prompt_token_upper_bound(request_bytes)
        return (
            Decimal(prompt_bound) * pricing.input_usd_per_million
            + Decimal(self.max_output_tokens) * pricing.output_usd_per_million
        ) / TOKENS_PER_MILLION

    def estimate_actual_usd(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        pricing: PricingRate,
        *,
        cached_prompt_tokens: int = 0,
    ) -> Decimal:
        uncached = max(0, prompt_tokens - cached_prompt_tokens)
        cached_rate = (
            pricing.cached_input_usd_per_million
            if pricing.cached_input_usd_per_million is not None
            else pricing.input_usd_per_million
        )
        return (
            Decimal(uncached) * pricing.input_usd_per_million
            + Decimal(cached_prompt_tokens) * cached_rate
            + Decimal(completion_tokens) * pricing.output_usd_per_million
        ) / TOKENS_PER_MILLION

    def to_dict(self, pricing: PricingRate | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "budget_mode": self.budget_mode,
            "max_calls": self.max_calls,
            "max_request_bytes": self.max_request_bytes,
            "max_output_tokens": self.max_output_tokens,
            "max_usd": str(self.max_usd),
            "context_token_ceiling": self.context_token_ceiling,
            "max_retries": self.max_retries,
            "timeout_seconds": self.timeout_seconds,
            "max_response_bytes": self.max_response_bytes,
        }
        if pricing is not None:
            payload["pricing"] = pricing.to_dict()
        return payload


@dataclass(frozen=True)
class ProviderConfig:
    """Configuration for a concrete LLM extraction provider."""

    provider: str
    model: str
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    pricing: PricingRate | None = None
    budget: BudgetPolicy = field(default_factory=BudgetPolicy)
    structured_output_modes: tuple[str, ...] = VALID_STRUCTURED_MODES
    temperature: float | None = 0.0
    extra_headers: tuple[tuple[str, str], ...] = ()
    allow_insecure_http: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("provider must be a non-empty string")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        if not self.structured_output_modes or any(
            m not in VALID_STRUCTURED_MODES for m in self.structured_output_modes
        ):
            raise ValueError(f"structured_output_modes must be non-empty subset of {VALID_STRUCTURED_MODES}")
        if self.api_key is not None and (
            not self.api_key.isascii() or not self.api_key.isprintable() or any(c.isspace() for c in self.api_key)
        ):
            raise ValueError("api_key must be printable ASCII without whitespace")


@dataclass(frozen=True)
class ProviderRequest:
    """Normalized extraction request decoupled from provider-specific wire format."""

    system_prompt: str
    user_payload: dict[str, Any] | str
    schema_name: str = "order_draft_v2"
    schema_version: str = "order-draft/2"
    json_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    bypass_cache: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.system_prompt, str) or not self.system_prompt.strip():
            raise ValueError("system_prompt must be a non-empty string")
        if isinstance(self.user_payload, str):
            if not self.user_payload.strip():
                raise ValueError("user_payload string must be non-empty")
        elif not isinstance(self.user_payload, dict) or not self.user_payload:
            raise ValueError("user_payload must be a non-empty dict or string")
        if not isinstance(self.schema_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", self.schema_name):
            raise ValueError("schema_name must be a valid identifier (<= 64 chars)")
        if self.json_schema is not None and not isinstance(self.json_schema, dict):
            raise ValueError("json_schema must be a dict or None")

    def canonical_user_content(self) -> str:
        if isinstance(self.user_payload, str):
            return self.user_payload
        return canonical_json_bytes(self.user_payload).decode("utf-8")

    def content_fingerprint(self) -> dict[str, str]:
        prompt_bytes = self.system_prompt.encode("utf-8")
        user_bytes = self.canonical_user_content().encode("utf-8")
        schema_bytes = canonical_json_bytes(self.json_schema) if self.json_schema is not None else b"null"
        return {
            "prompt_sha256": sha256_hex(prompt_bytes),
            "input_sha256": sha256_hex(user_bytes),
            "json_schema_sha256": sha256_hex(schema_bytes),
        }


@dataclass(frozen=True)
class ProviderResponse:
    """Sanitized, auditable extraction result."""

    provider: str
    model_requested: str
    model_returned: str | None
    structured_mode_used: str
    parsed_json: dict[str, Any]
    raw_content: str
    usage: dict[str, Any] | None
    usage_status: str
    estimated_usd: Decimal | None
    reserved_usd: Decimal
    from_cache: bool
    cache_key: str | None
    attempts: int
    receipt: dict[str, Any]


@runtime_checkable
class ExtractionProvider(Protocol):
    """Unified interface implemented by all V2 extraction providers."""

    config: ProviderConfig

    def estimate_reservation(self, request: ProviderRequest) -> dict[str, Any]:
        """Compute request size and conservative cost reservation without network or key."""
        ...

    def extract(
        self,
        request: ProviderRequest,
        *,
        ledger: ReservationLedger | None = None,
        cache: CassetteCache | None = None,
        live: bool = False,
    ) -> ProviderResponse:
        """Execute a bounded extraction call or serve a verified cassette replay."""
        ...
