"""Bind normalized order values to what each source quote actually authorizes."""

from __future__ import annotations

import re
from typing import Any, Iterator

from .end_resolver import HOST_END_CN_ALIASES, TARGET_END_CN_ALIASES
from .extractor_rule import _CN_NUMS, _parse_cavities
from .lock_resolver import validate_lock_payload
from .order_input import PERMISSIONS
from .vocabulary import WorkspaceVocabulary


def _contains_token(quote: str, value: str) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return bool(re.search(rf"(?<![A-Za-z0-9_-]){re.escape(value)}(?![A-Za-z0-9_-])", quote, re.I))


def _mentions_board(quote: str, value: str, vocab: WorkspaceVocabulary) -> bool:
    resolved = vocab.resolve_board(value)
    aliases = [alias for alias, name in vocab.board_aliases.items() if name == resolved]
    return any(_contains_token(quote, alias) for alias in aliases or [value])


def _mentions_end(quote: str, end: str, ctx: Any) -> bool:
    if _contains_token(quote, end):
        return True
    if end == ctx.host_end_id:
        return any(alias in quote for alias in HOST_END_CN_ALIASES)
    return (ctx.target_ends == (end,) and any(alias in quote for alias in TARGET_END_CN_ALIASES))


def _mentions_limit(quote: str, number: int) -> bool:
    words = [str(number), *(s for s, value in _CN_NUMS.items() if value == number)]
    return type(number) is int and any(_contains_token(quote, word) for word in words)


def _scalar_supported(field: str, claim: dict, expected: dict | None, vocab: WorkspaceVocabulary, ctx: Any) -> bool:
    value, quote = claim["value"], claim["quote"]
    if expected is not None and value != expected["value"]:
        return False
    if field == "targets":
        return isinstance(value, list) and bool(value) and all(
            isinstance(t, dict) and _mentions_board(quote, t.get("board_id"), vocab)
            and (not t.get("connector_ref") or _contains_token(quote, t["connector_ref"]))
            and (expected is not None or (
                t.get("end_id") in (None, *ctx.target_ends) and
                (t.get("requirement", "required") == "required" or "可选" in quote or "尽力" in quote)
            )) for t in value
        )
    if field == "host_board":
        return _mentions_board(quote, value, vocab)
    if field == "host_connector":
        return _contains_token(quote, value)
    if field == "candidate_harnesses":
        return isinstance(value, list) and bool(value) and all(_contains_token(quote, h) for h in value)
    if field == "inventory_mode":
        return value == "specific" or (expected is not None and expected["quote"] in quote)
    if field == "movable_ends":
        if expected is not None and expected["quote"] in quote:
            return True
        return isinstance(value, list) and all(_mentions_end(quote, end, ctx) for end in value)
    if field == "max_moved":
        return _mentions_limit(quote, value)
    if field == "cost_preferences":
        # Permissions must be explicitly supplied through the structured order.
        return isinstance(value, dict) and not any(value.get(key) for key in PERMISSIONS)
    return False


def _extra_supported(field: str, claim: dict, ctx: Any) -> bool:
    value, quote = claim["value"], claim["quote"]
    if field == "protected_signals_add":
        return _contains_token(quote, value)
    if field == "max_moved_by_end" and isinstance(value, dict):
        return _mentions_end(quote, value.get("end_id"), ctx) and _mentions_limit(quote, value.get("limit"))
    if field == "locks":
        lock, _ = validate_lock_payload(value, "draft")
        if lock and lock["kind"] == "physical":
            cavities = _parse_cavities(quote.replace(lock["end_id"], ""))
            return (_mentions_end(quote, lock["end_id"], ctx)
                    and set(cavities) == set(lock["cavities"])
                    and bool(re.search("锁|固定|不动|保持原位", quote)))
    # Relaxations, visual translations and empty-hole constraints require explicit rule support.
    return False


def mismatched_claims(
    draft: dict[str, Any], reference: dict[str, Any], vocab: WorkspaceVocabulary, ctx: Any,
) -> Iterator[tuple[str, dict]]:
    """Enforce every explicit rule constraint, allowing grounded free phrasing beyond the rules."""
    for pending in reference["uncertainties"]:
        if pending.get("reason_code") == "CONFLICT":
            yield pending["field"], pending
    for field, expected in reference.items():
        if field in ("schema", "uncertainties"):
            continue
        actual = draft[field]
        if actual == expected:
            continue
        if not isinstance(expected, list):
            if not actual or not _scalar_supported(field, actual, expected, vocab, ctx):
                yield field, actual or expected
            continue
        unmatched = list(expected)
        for claim in actual:
            if claim in unmatched:
                unmatched.remove(claim)
            elif not _extra_supported(field, claim, ctx):
                yield field, claim
        for omitted in unmatched:
            yield field, omitted
