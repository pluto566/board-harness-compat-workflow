"""Harness terminal, conductor, end housing, and topology contracts."""

from __future__ import annotations

from dataclasses import dataclass

from .base import (
    SCHEMA_HARNESS_INVENTORY_V2,
    _ContractBase,
    _check_int,
    _check_non_empty_str,
    _check_opt_int,
)


@dataclass(frozen=True)
class TerminalRef(_ContractBase):
    """One terminated end of a conductor inserted into a harness housing cavity."""

    end_id: str
    cavity_id: str
    connector_ref: str = ""
    crimp_part: str = ""
    parked: bool = False

    def __post_init__(self) -> None:
        _check_non_empty_str("end_id", self.end_id)
        _check_non_empty_str("cavity_id", self.cavity_id)
        if type(self.parked) is not bool:
            raise ValueError("parked 必须是布尔值")


@dataclass(frozen=True)
class ConductorV2(_ContractBase):
    """Single electrically continuous conductor branch (1=spare, 2=point-to-point, >=3=splice/Y)."""

    conductor_id: str
    terminals: tuple[TerminalRef, ...]
    awg: int = 22
    rated_current_ma: int | None = None
    length_mm: int = 200
    twisted_pair_group: str | None = None
    shield_of: str | None = None
    repin_cost_weight: int = 100
    wire_color: str = ""
    signal_hint: str = ""
    max_cavity_span: int | None = None

    def __post_init__(self) -> None:
        _check_non_empty_str("conductor_id", self.conductor_id)
        if not self.terminals:
            raise ValueError(f"{self.conductor_id} 至少需要 1 个端头 TerminalRef")
        _check_int("awg", self.awg, min_value=0)
        _check_opt_int("rated_current_ma", self.rated_current_ma, min_value=0)
        _check_int("length_mm", self.length_mm, min_value=0)
        _check_int("repin_cost_weight", self.repin_cost_weight, min_value=0)
        _check_opt_int("max_cavity_span", self.max_cavity_span, min_value=0)

    @property
    def is_floating(self) -> bool:
        return len(self.terminals) == 1

    @property
    def is_point_to_point(self) -> bool:
        return len(self.terminals) == 2

    @property
    def is_branch(self) -> bool:
        return len(self.terminals) >= 3

    def terminals_on_end(self, end_id: str) -> tuple[TerminalRef, ...]:
        return tuple(t for t in self.terminals if t.end_id == end_id)

    def with_terminals(self, terminals: tuple[TerminalRef, ...]) -> ConductorV2:
        return ConductorV2(
            self.conductor_id, terminals, self.awg, self.rated_current_ma, self.length_mm,
            self.twisted_pair_group, self.shield_of, self.repin_cost_weight,
            self.wire_color, self.signal_hint, self.max_cavity_span,
        )


@dataclass(frozen=True)
class HarnessEndV2(_ContractBase):
    """A connector housing end belonging to a harness assembly."""

    end_id: str
    housing_part: str
    keying_code: str = ""
    board_slot: str = ""
    connector_ref: str = "J1"
    circuits: int = 0
    notes: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("end_id", self.end_id)
        _check_non_empty_str("housing_part", self.housing_part)
        _check_int("circuits", self.circuits, min_value=0)


@dataclass(frozen=True)
class HarnessTopologyV2(_ContractBase):
    """Complete multi-end, multi-branch cable harness topology."""

    __slots__ = ("_end_index", "_cond_index")

    harness_id: str
    ends: tuple[HarnessEndV2, ...]
    conductors: tuple[ConductorV2, ...]
    source: str = ""
    continuity_tier: str = "unmeasured"
    stock_qty: int | None = None
    unit_cost_cents: int | None = None
    schema: str = SCHEMA_HARNESS_INVENTORY_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("harness_id", self.harness_id)
        end_index = {e.end_id: e for e in self.ends}
        if len(end_index) != len(self.ends):
            raise ValueError(f"{self.harness_id} 存在重复 end_id")
        cond_index = {c.conductor_id: c for c in self.conductors}
        if len(cond_index) != len(self.conductors):
            raise ValueError(f"{self.harness_id} 存在重复 conductor_id")
        for cond in self.conductors:
            for term in cond.terminals:
                if term.end_id not in end_index:
                    raise ValueError(
                        f"{self.harness_id}.{cond.conductor_id} 引用未声明端别 {term.end_id!r}"
                    )
        _check_opt_int("stock_qty", self.stock_qty, min_value=0)
        _check_opt_int("unit_cost_cents", self.unit_cost_cents, min_value=0)
        object.__setattr__(self, "_end_index", end_index)
        object.__setattr__(self, "_cond_index", cond_index)

    def end_map(self) -> dict[str, HarnessEndV2]:
        return dict(self._end_index)  # type: ignore[attr-defined]

    def conductor_map(self) -> dict[str, ConductorV2]:
        return dict(self._cond_index)  # type: ignore[attr-defined]

    def with_conductors(self, conductors: tuple[ConductorV2, ...]) -> HarnessTopologyV2:
        return HarnessTopologyV2(
            self.harness_id, self.ends, conductors, self.source,
            self.continuity_tier, self.stock_qty, self.unit_cost_cents, self.schema,
        )
