"""Crash-safe attempt reservation ledger and content-addressed cassette replay cache."""

from __future__ import annotations

import os
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from ..io_utils import atomic_write_bytes
from .types import (
    BudgetPolicy,
    ProviderErrorV2,
    SecretScrubber,
    canonical_json_bytes,
    pretty_json_bytes,
    sha256_hex,
    strict_json_loads,
    utc_now_iso,
)


class ReservationLedger:
    """Crash-safe, sequential attempt reservation ledger backed by open('xb') + fsync."""

    SCHEMA = "provider-reservation/2"

    def __init__(
        self,
        ledger_dir: Path | None = None,
        *,
        enforce_policy_lock: bool = True,
        scrubber: SecretScrubber | None = None,
    ) -> None:
        self.ledger_dir = Path(ledger_dir) if ledger_dir is not None else None
        self.enforce_policy_lock = enforce_policy_lock
        self._scrubber = scrubber or SecretScrubber(include_env=False)
        self._memory_records: list[dict[str, Any]] = []

    def _load_records(self) -> list[dict[str, Any]]:
        if self.ledger_dir is None:
            return list(self._memory_records)
        if not self.ledger_dir.exists():
            return []
        paths = sorted(self.ledger_dir.glob("*.json"), key=lambda p: p.name)
        records: list[dict[str, Any]] = []
        prior_policy: dict[str, Any] | None = None
        for idx, path in enumerate(paths, 1):
            if path.name != f"{idx:09d}.json":
                raise ProviderErrorV2(
                    "LEDGER_CORRUPT",
                    f"Reservation sequence gap at {path.name}",
                    scrubber=self._scrubber,
                )
            try:
                rec = strict_json_loads(path.read_bytes(), str(path))
            except (OSError, ValueError) as exc:
                raise ProviderErrorV2("LEDGER_CORRUPT", str(exc), scrubber=self._scrubber) from None
            if rec.get("schema") != self.SCHEMA or rec.get("call_number") != idx:
                raise ProviderErrorV2(
                    "LEDGER_CORRUPT", f"Invalid reservation record in {path.name}", scrubber=self._scrubber
                )
            policy = rec.get("policy")
            if not isinstance(policy, dict):
                raise ProviderErrorV2("LEDGER_CORRUPT", f"Missing policy in {path.name}", scrubber=self._scrubber)
            if self.enforce_policy_lock and prior_policy is not None and policy != prior_policy:
                raise ProviderErrorV2(
                    "CONFIG_CHANGED", "Budget or model policy changed mid-ledger", scrubber=self._scrubber
                )
            prior_policy = policy
            records.append(rec)
        return records

    def summary(self) -> dict[str, Any]:
        records = self._load_records()
        total_reserved = sum((Decimal(r["reserved_usd"]) for r in records), Decimal("0"))
        return {
            "attempt_count": len(records),
            "total_reserved_usd": str(total_reserved),
            "records": records,
        }

    def reserve(
        self,
        *,
        policy: BudgetPolicy,
        policy_identity: dict[str, Any],
        reserved_usd: Decimal,
        request_sha256: str,
        mode: str,
    ) -> dict[str, Any]:
        """Verify call and spend caps and atomically commit one attempt before transport."""
        records = self._load_records()
        if self.enforce_policy_lock and records and records[-1]["policy"] != policy_identity:
            raise ProviderErrorV2(
                "CONFIG_CHANGED",
                "Provider model or budget limits differ from earlier reservations in this ledger",
                scrubber=self._scrubber,
            )
        next_call = len(records) + 1
        if next_call > policy.max_calls:
            raise ProviderErrorV2(
                "CALL_LIMIT",
                f"Call limit reached ({len(records)}/{policy.max_calls} attempts reserved)",
                record={"attempted_calls": len(records), "max_calls": policy.max_calls},
                scrubber=self._scrubber,
            )
        prior_usd = sum((Decimal(r["reserved_usd"]) for r in records), Decimal("0"))
        projected_usd = prior_usd + reserved_usd
        if projected_usd > policy.max_usd:
            raise ProviderErrorV2(
                "COST_LIMIT",
                f"Projected reservation {projected_usd} USD exceeds configured max_usd {policy.max_usd}",
                record={
                    "prior_reserved_usd": str(prior_usd),
                    "this_reserved_usd": str(reserved_usd),
                    "projected_reserved_usd": str(projected_usd),
                    "max_usd": str(policy.max_usd),
                },
                scrubber=self._scrubber,
            )
        entry = {
            "schema": self.SCHEMA,
            "call_number": next_call,
            "reserved_at": utc_now_iso(),
            "reserved_usd": str(reserved_usd),
            "cumulative_reserved_usd": str(projected_usd),
            "request_sha256": request_sha256,
            "structured_mode": mode,
            "policy": self._scrubber.scrub_data(policy_identity),
        }
        if self.ledger_dir is None:
            self._memory_records.append(entry)
            return entry
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        target = self.ledger_dir / f"{next_call:09d}.json"
        try:
            with target.open("xb") as stream:
                stream.write(pretty_json_bytes(entry))
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            raise ProviderErrorV2(
                "RESERVATION_FAILED",
                f"Atomic reservation failed: {exc.strerror or type(exc).__name__}",
                scrubber=self._scrubber,
            ) from None
        return entry

    def execute_with_retries(
        self,
        *,
        policy: BudgetPolicy,
        policy_identity: dict[str, Any],
        reserved_usd: Decimal,
        request_sha256: str,
        mode: str,
        attempt_fn: Callable[[int, dict[str, Any]], Any],
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> tuple[Any, list[dict[str, Any]]]:
        """Run attempt_fn with bounded retries on retryable errors, reserving before each call."""
        attempt_logs: list[dict[str, Any]] = []
        delay = policy.retry_backoff_seconds
        max_attempts = 1 + policy.max_retries
        for retry_idx in range(max_attempts):
            try:
                reservation = self.reserve(
                    policy=policy,
                    policy_identity=policy_identity,
                    reserved_usd=reserved_usd,
                    request_sha256=request_sha256,
                    mode=mode,
                )
            except ProviderErrorV2 as exc:
                exc.record["attempt_records"] = list(attempt_logs)
                raise
            call_number = reservation["call_number"]
            started = utc_now_iso()
            try:
                outcome = attempt_fn(call_number, reservation)
                attempt_logs.append({
                    "call_number": call_number,
                    "retry_index": retry_idx,
                    "mode": mode,
                    "reserved_usd": str(reserved_usd),
                    "started_at": started,
                    "finished_at": utc_now_iso(),
                    "status": "ok",
                })
                return outcome, attempt_logs
            except ProviderErrorV2 as exc:
                attempt_logs.append({
                    "call_number": call_number,
                    "retry_index": retry_idx,
                    "mode": mode,
                    "reserved_usd": str(reserved_usd),
                    "started_at": started,
                    "finished_at": utc_now_iso(),
                    "status": "error",
                    "error_code": exc.code,
                    "http_status": exc.http_status,
                    "retryable": exc.retryable,
                })
                exc.record["attempt_records"] = list(attempt_logs)
                if not exc.retryable or retry_idx >= policy.max_retries:
                    raise
                if delay > 0:
                    sleep_fn(delay)
                    delay *= policy.retry_backoff_multiplier
        raise RuntimeError("Unreachable retry state")  # pragma: no cover


class CassetteCache:
    """Content-addressed local replay cache with mandatory live-mode bypass."""

    SCHEMA = "provider-cassette/2"

    def __init__(self, cache_dir: Path, *, scrubber: SecretScrubber | None = None) -> None:
        self.cache_dir = Path(cache_dir)
        self._scrubber = scrubber or SecretScrubber(include_env=False)

    @staticmethod
    def build_key(
        *,
        provider: str,
        model: str,
        schema_version: str,
        request_sha256: str,
    ) -> str:
        return sha256_hex(
            canonical_json_bytes({
                "schema": "cassette-key/2",
                "provider": provider,
                "model": model,
                "schema_version": schema_version,
                "request_sha256": request_sha256,
            })
        )

    def _entry_path(self, key: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Cassette cache key must be a lowercase SHA-256 hex digest")
        return self.cache_dir / key[:2] / f"{key}.json"

    def get(
        self,
        key: str,
        *,
        expected_request_sha256: str,
        live: bool = False,
        bypass: bool = False,
    ) -> dict[str, Any] | None:
        if live or bypass:
            return None
        path = self._entry_path(key)
        if not path.is_file():
            return None
        entry = strict_json_loads(path.read_bytes(), str(path))
        if (
            entry.get("schema") != self.SCHEMA
            or entry.get("cache_key") != key
            or entry.get("request_sha256") != expected_request_sha256
        ):
            raise ProviderErrorV2(
                "CACHE_CORRUPT",
                f"Cassette entry {key[:12]} failed integrity verification",
                scrubber=self._scrubber,
            )
        return entry

    def put(
        self,
        key: str,
        *,
        provider: str,
        model: str,
        schema_version: str,
        request_sha256: str,
        payload: dict[str, Any],
        scrubber: SecretScrubber | None = None,
    ) -> Path:
        active_scrubber = scrubber or self._scrubber
        entry = {
            "schema": self.SCHEMA,
            "cache_key": key,
            "cached_at": utc_now_iso(),
            "provider": provider,
            "model": model,
            "schema_version": schema_version,
            "request_sha256": request_sha256,
            "payload": active_scrubber.scrub_data(payload),
        }
        raw = pretty_json_bytes(entry)
        active_scrubber.assert_no_secrets(raw.decode("utf-8"), context="cassette_cache")
        path = self._entry_path(key)
        atomic_write_bytes(path, raw)
        return path
