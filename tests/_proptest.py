"""Lightweight pure-stdlib deterministic property-based testing harness with shrinking.

Zero third-party dependencies (Python 3.12 stdlib only). Supports:
- Composable `Strategy[T]` generators with edge-case bias
- Structural shrinking to minimal failing counterexamples
- Deterministic per-property seeds (`HARNESS_PROPTEST_SEED`)
- Configurable fuzzing depth (`HARNESS_PROPTEST_EXAMPLES`)
"""

from __future__ import annotations

import hashlib
import os
import random
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")
U = TypeVar("U")
DEFAULT_BASE_SEED = 20261217


class AssumeFailed(Exception):
    """Raised by `assume(False)` to discard an example that violates a precondition."""


class PropertyFailure(AssertionError):
    """AssertionError enriched with seed, shrink trajectory, and minimal counterexample."""

    def __init__(
        self,
        *,
        name: str,
        seed: int,
        example_index: int,
        shrink_steps: int,
        minimal_example: Any,
        initial_example: Any,
        cause: BaseException,
    ) -> None:
        self.name = name
        self.seed = seed
        self.example_index = example_index
        self.shrink_steps = shrink_steps
        self.minimal_example = minimal_example
        self.initial_example = initial_example
        self.cause = cause
        super().__init__(
            f"Property {name!r} falsified (seed={seed}, example={example_index}, shrink_steps={shrink_steps}):\n"
            f"  Minimal counterexample: {minimal_example!r}\n"
            f"  Error: {type(cause).__name__}: {cause}"
        )


@dataclass(frozen=True)
class Counterexample(Generic[T]):
    """Structured result returned by `find_counterexample` when a property fails."""

    name: str
    seed: int
    example_index: int
    shrink_steps: int
    minimal_example: T
    initial_example: T
    error_type: str
    error_message: str


def assume(condition: bool) -> None:
    """Skip the current generated example if `condition` is False."""
    if not condition:
        raise AssumeFailed()


def proptest_examples(base: int, *, minimum: int = 10) -> int:
    """Resolve example count from `HARNESS_PROPTEST_EXAMPLES` (overriding `base` when set)."""
    raw = os.environ.get("HARNESS_PROPTEST_EXAMPLES", "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return max(minimum, base)


def derive_seed(name: str, base_seed: int | None = None) -> int:
    """Derive a stable, order-independent integer seed for a named property."""
    if base_seed is None:
        raw = os.environ.get("HARNESS_PROPTEST_SEED", "").strip()
        try:
            base_seed = int(raw) if raw else DEFAULT_BASE_SEED
        except ValueError:
            base_seed = DEFAULT_BASE_SEED
    digest = hashlib.sha256(f"{base_seed}:{name}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


class Strategy(Generic[T]):
    """Composable generator + shrinker producing values of type `T`."""

    def __init__(
        self,
        draw_fn: Callable[[random.Random, int], T],
        shrink_fn: Callable[[T], Iterable[T]] | None = None,
    ) -> None:
        self._draw = draw_fn
        self._shrink = shrink_fn or (lambda _v: ())

    def draw(self, rng: random.Random, size: int = 10) -> T:
        return self._draw(rng, size)

    def shrink(self, value: T) -> Iterable[T]:
        return self._shrink(value)

    def map(self, fn: Callable[[T], U]) -> Strategy[U]:
        return _MappedStrategy(self, fn)

    def filter(self, pred: Callable[[T], bool], *, max_tries: int = 100) -> Strategy[T]:
        def _draw(rng: random.Random, size: int) -> T:
            for _ in range(max_tries):
                v = self._draw(rng, size)
                if pred(v):
                    return v
            raise AssumeFailed("Strategy.filter exhausted retries")

        return Strategy(_draw, lambda val: (c for c in self._shrink(val) if pred(c)))


class _MappedStrategy(Strategy[U]):
    """Wrapper preserving structural shrinking of the underlying pre-image."""

    def __init__(self, base: Strategy[Any], fn: Callable[[Any], U]) -> None:
        self.base = base
        self.fn = fn
        super().__init__(lambda rng, size: fn(base.draw(rng, size)), lambda _v: ())


def _shrink_int(val: int, lo: int, hi: int) -> Iterable[int]:
    target = 0 if lo <= 0 <= hi else (lo if abs(lo) <= abs(hi) else hi)
    if val == target:
        return
    seen: set[int] = {val, target}
    yield target
    step = (val - target) // 2
    while step != 0:
        cand = val - step
        if lo <= cand <= hi and cand not in seen:
            seen.add(cand)
            yield cand
        step = int(step / 2)
    near = val - (1 if val > target else -1)
    if lo <= near <= hi and near not in seen:
        yield near


def integers(lo: int, hi: int, *, edge_cases: Sequence[int] = ()) -> Strategy[int]:
    """Generate integers in `[lo, hi]` with edge-case bias and binary-search shrinking."""
    if lo > hi:
        raise ValueError(f"integers requires lo <= hi, got [{lo}, {hi}]")
    edges = tuple(dict.fromkeys(v for v in (lo, hi, 0, 1, -1, lo + 1, hi - 1, *edge_cases) if lo <= v <= hi))
    return Strategy(
        lambda rng, _s: rng.choice(edges) if (edges and rng.random() < 0.22) else rng.randint(lo, hi),
        lambda v: _shrink_int(v, lo, hi),
    )


def booleans(*, p_true: float = 0.5) -> Strategy[bool]:
    return Strategy(lambda rng, _s: rng.random() < p_true, lambda v: (False,) if v else ())


def sampled_from(options: Sequence[T]) -> Strategy[T]:
    opts = tuple(options)
    if not opts:
        raise ValueError("sampled_from requires at least one option")

    def _shrink(val: T) -> Iterable[T]:
        try:
            idx = opts.index(val)
        except ValueError:
            return
        if idx > 0:
            yield opts[0]
            if idx > 1:
                yield opts[idx // 2]
                if idx - 1 != idx // 2:
                    yield opts[idx - 1]

    return Strategy(lambda rng, _s: rng.choice(opts), _shrink)


def none_or(inner: Strategy[T], *, p_none: float = 0.2) -> Strategy[T | None]:
    def _shrink(val: T | None) -> Iterable[T | None]:
        if val is not None:
            yield None
            yield from inner.shrink(val)

    return Strategy(lambda rng, s: None if rng.random() < p_none else inner.draw(rng, s), _shrink)


def tuples(*strategies: Strategy[Any]) -> Strategy[tuple[Any, ...]]:
    def _shrink(val: tuple[Any, ...]) -> Iterable[tuple[Any, ...]]:
        for i, (strat, elem) in enumerate(zip(strategies, val)):
            for cand in strat.shrink(elem):
                yield val[:i] + (cand,) + val[i + 1 :]

    return Strategy(lambda rng, s: tuple(st.draw(rng, s) for st in strategies), _shrink)


def lists(
    elem: Strategy[T],
    *,
    min_size: int = 0,
    max_size: int = 8,
    unique: bool = False,
) -> Strategy[list[T]]:
    def _draw(rng: random.Random, size: int) -> list[T]:
        hi = max(min_size, min(max_size, min_size + size))
        target_len = rng.choice((min_size, hi)) if rng.random() < 0.2 else rng.randint(min_size, hi)
        out: list[T] = []
        tries = 0
        while len(out) < target_len and tries < max(40, target_len * 10):
            tries += 1
            item = elem.draw(rng, size)
            if unique and item in out:
                continue
            out.append(item)
        if len(out) < min_size:
            raise AssumeFailed("lists(unique=True) could not reach min_size")
        return out

    def _shrink(val: list[T]) -> Iterable[list[T]]:
        n = len(val)
        if n > min_size:
            if min_size == 0:
                yield []
            mid = n // 2
            if min_size <= mid < n:
                yield val[:mid]
                if n - mid >= min_size:
                    yield val[mid:]
            for i in range(n - 1, -1, -1):
                if n - 1 >= min_size:
                    yield val[:i] + val[i + 1 :]
        for i, item in enumerate(val):
            for cand in elem.shrink(item):
                if unique and cand in val[:i] + val[i + 1 :]:
                    continue
                yield val[:i] + [cand] + val[i + 1 :]

    return Strategy(_draw, _shrink)


def text(
    alphabet: str = "abcdefghijklmnopqrstuvwxyz0123456789_-",
    *,
    min_size: int = 0,
    max_size: int = 12,
    edge_cases: Sequence[str] = (),
) -> Strategy[str]:
    edges = tuple(e for e in edge_cases if min_size <= len(e) <= max_size)

    def _draw(rng: random.Random, size: int) -> str:
        if edges and rng.random() < 0.2:
            return rng.choice(edges)
        hi = max(min_size, min(max_size, min_size + size))
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(min_size, hi)))

    def _shrink(val: str) -> Iterable[str]:
        n = len(val)
        if n > min_size:
            if min_size == 0:
                yield ""
            mid = n // 2
            if min_size <= mid < n:
                yield val[:mid]
                if n - mid >= min_size:
                    yield val[mid:]
            for i in range(n - 1, -1, -1):
                if n - 1 >= min_size:
                    yield val[:i] + val[i + 1 :]
        if alphabet:
            base_ch = alphabet[0]
            for i, ch in enumerate(val):
                if ch != base_ch:
                    yield val[:i] + base_ch + val[i + 1 :]

    return Strategy(_draw, _shrink)


def permutations(items: Sequence[T]) -> Strategy[tuple[T, ...]]:
    """Generate random permutations of `items` and shrink toward identity order."""
    base = tuple(items)
    idx_map = {item: i for i, item in enumerate(base)}

    def _draw(rng: random.Random, _size: int) -> tuple[T, ...]:
        arr = list(base)
        rng.shuffle(arr)
        return tuple(arr)

    def _shrink(val: tuple[T, ...]) -> Iterable[tuple[T, ...]]:
        if val == base:
            return
        yield base
        arr = list(val)
        for i in range(len(arr) - 1):
            if idx_map.get(arr[i], i) > idx_map.get(arr[i + 1], i + 1):
                swapped = arr[:]
                swapped[i], swapped[i + 1] = swapped[i + 1], swapped[i]
                yield tuple(swapped)

    return Strategy(_draw, _shrink)


def builds(fn: Callable[..., T], *args: Strategy[Any], **kwargs: Strategy[Any]) -> Strategy[T]:
    """Build domain objects from strategies while shrinking the underlying raw arguments."""
    kw_keys = tuple(kwargs.keys())
    raw_strat = tuples(*args, *(kwargs[k] for k in kw_keys))
    n_pos = len(args)
    return _MappedStrategy(raw_strat, lambda raw: fn(*raw[:n_pos], **dict(zip(kw_keys, raw[n_pos:]))))


def _unwrap_mapped(strategy: Strategy[Any]) -> tuple[Strategy[Any], Callable[[Any], Any]]:
    fns: list[Callable[[Any], Any]] = []
    cur = strategy
    while isinstance(cur, _MappedStrategy):
        fns.append(cur.fn)
        cur = cur.base

    def _apply(raw: Any) -> Any:
        val = raw
        for fn in reversed(fns):
            val = fn(val)
        return val

    return cur, _apply


def find_counterexample(
    prop: Callable[[T], None],
    strategy: Strategy[T],
    *,
    name: str = "property",
    examples: int = 35,
    seed: int | None = None,
    max_shrinks: int = 120,
) -> Counterexample[T] | None:
    """Run `prop` on generated inputs; shrink any failure and return `Counterexample` or `None`."""
    resolved_seed = derive_seed(name, seed)
    rng = random.Random(resolved_seed)
    n_examples = proptest_examples(examples)
    raw_strat, materialize = _unwrap_mapped(strategy)

    passed = 0
    discards = 0
    max_discards = max(200, n_examples * 12)
    while passed < n_examples:
        size = 2 + (passed * 12) // max(1, n_examples)
        try:
            raw = raw_strat.draw(rng, size)
            val = materialize(raw)
        except AssumeFailed:
            discards += 1
            if discards > max_discards:
                raise AssertionError(f"Property {name!r} discarded {discards} inputs during generation")
            continue
        try:
            prop(val)
        except AssumeFailed:
            discards += 1
            if discards > max_discards:
                raise AssertionError(f"Property {name!r} discarded {discards} inputs via assume()")
            continue
        except BaseException as exc:
            best_raw, best_val, best_exc = raw, val, exc
            shrink_steps = 0
            while shrink_steps < max_shrinks:
                improved = False
                for cand_raw in raw_strat.shrink(best_raw):
                    shrink_steps += 1
                    try:
                        cand_val = materialize(cand_raw)
                        prop(cand_val)
                    except AssumeFailed:
                        pass
                    except BaseException as cand_exc:
                        best_raw, best_val, best_exc, improved = cand_raw, cand_val, cand_exc, True
                        break
                    if shrink_steps >= max_shrinks:
                        break
                if not improved:
                    break
            return Counterexample(
                name=name, seed=resolved_seed, example_index=passed, shrink_steps=shrink_steps,
                minimal_example=best_val, initial_example=val,
                error_type=type(best_exc).__name__, error_message=str(best_exc),
            )
        passed += 1
    return None


def check_property(
    prop: Callable[[T], None],
    strategy: Strategy[T],
    *,
    name: str = "property",
    examples: int = 35,
    seed: int | None = None,
    max_shrinks: int = 120,
) -> None:
    """Assert `prop(val)` holds for all generated values; raise `PropertyFailure` on refutation."""
    ce = find_counterexample(prop, strategy, name=name, examples=examples, seed=seed, max_shrinks=max_shrinks)
    if ce is not None:
        raise PropertyFailure(
            name=ce.name, seed=ce.seed, example_index=ce.example_index, shrink_steps=ce.shrink_steps,
            minimal_example=ce.minimal_example, initial_example=ce.initial_example,
            cause=AssertionError(f"[{ce.error_type}] {ce.error_message}"),
        )


__all__ = [
    "AssumeFailed", "Counterexample", "DEFAULT_BASE_SEED", "PropertyFailure", "Strategy",
    "assume", "booleans", "builds", "check_property", "derive_seed", "find_counterexample",
    "integers", "lists", "none_or", "permutations", "proptest_examples", "sampled_from", "text", "tuples",
]
