"""Work order, lock constraint, target spec, and cost model contracts."""

from __future__ import annotations

from dataclasses import dataclass

from .base import (
    LOCK_KINDS,
    REFERENCE_EDGES,
    SCHEMA_WORK_ORDER_V2,
    VIEW_FACES,
    _ContractBase,
    _check_choice,
    _check_int,
    _check_non_empty_str,
    _check_opt_int,
)


@dataclass(frozen=True)
class LockConstraint(_ContractBase):
    """Tagged union lock constraint preventing mixed physical/visual projection bugs.

    kind:
      - "physical": locks specific cavities on end_id (cavities non-empty, visual fields None)
      - "empty": locks specific empty cavities against wire insertion (cavities non-empty)
      - "visual": describes a visual position only (cavities MUST be empty; resolved_cavity
        is populated exclusively by deterministic geometry/catalog lookup)
      - "signal": locks signals or net names (signals or nets non-empty)
    """

    kind: str
    end_id: str | None = None
    connector_ref: str | None = None
    cavities: tuple[str, ...] = ()
    part_number: str | None = None
    face: str | None = None
    key_orientation: str | None = None
    reference_edge: str | None = None
    position: int | None = None
    row: int | None = None
    resolved_cavity: str | None = None
    signals: tuple[str, ...] = ()
    nets: tuple[str, ...] = ()
    source: str = ""
    quote: str | None = None
    turn: int | None = None

    def __post_init__(self) -> None:
        _check_choice("kind", self.kind, LOCK_KINDS)
        _check_opt_int("position", self.position, min_value=1)
        _check_opt_int("row", self.row, min_value=1)
        _check_opt_int("turn", self.turn, min_value=1)
        if self.reference_edge is not None:
            _check_choice("reference_edge", self.reference_edge, REFERENCE_EDGES)
        if self.face is not None:
            _check_choice("face", self.face, VIEW_FACES)
        has_visual = any(
            v is not None
            for v in (
                self.part_number,
                self.face,
                self.key_orientation,
                self.reference_edge,
                self.position,
                self.row,
                self.resolved_cavity,
            )
        )
        if self.kind in ("physical", "empty"):
            _check_non_empty_str("end_id", self.end_id)
            if not self.cavities:
                raise ValueError(f"{self.kind} 锁必须提供非空 cavities")
            if has_visual or self.signals or self.nets:
                raise ValueError(f"{self.kind} 锁禁止混写 visual 或 signal/net 字段")
        elif self.kind == "visual":
            _check_non_empty_str("end_id", self.end_id)
            if self.cavities or self.signals or self.nets:
                raise ValueError("visual 锁禁止写入 physical cavities 或 signal/net 字段")
            if not has_visual:
                raise ValueError("visual 锁至少需要一个视角/位置字段")
        elif self.kind == "signal":
            if not self.signals and not self.nets:
                raise ValueError("signal 锁必须提供 signals 或 nets")
            if self.cavities or has_visual:
                raise ValueError("signal 锁禁止混写 physical cavities 或 visual 字段")


@dataclass(frozen=True)
class TargetSpec(_ContractBase):
    """One target board/connector slot that a harness must or may mate with."""

    board_id: str
    connector_ref: str = "J1"
    end_id: str = "B"
    requirement: str = "required"
    compat_group: str = "default"
    host_board_id: str | None = None
    host_connector_ref: str | None = None

    def __post_init__(self) -> None:
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("connector_ref", self.connector_ref)
        _check_non_empty_str("end_id", self.end_id)
        _check_choice("requirement", self.requirement, ("required", "optional", "preferred"))
        _check_non_empty_str("compat_group", self.compat_group)


@dataclass(frozen=True)
class CostModel(_ContractBase):
    """Exact integer cost weights for deterministic multi-tier optimization."""

    __slots__ = ("_end_weight_index",)

    repin_default_cost: int = 100
    end_weights: tuple[tuple[str, int], ...] = ()
    add_wire_cost: int = 500
    park_wire_cost: int = 200
    rehouse_cost: int = 2000
    adapter_board_cost: int = 10000
    new_harness_cost: int = 5000
    swap_cycle_penalty: int = 10
    prefer_reuse_bonus: int = 0
    objective: str = "min_moves"

    def __post_init__(self) -> None:
        _check_int("repin_default_cost", self.repin_default_cost, min_value=0)
        _check_int("add_wire_cost", self.add_wire_cost, min_value=0)
        _check_int("park_wire_cost", self.park_wire_cost, min_value=0)
        _check_int("rehouse_cost", self.rehouse_cost, min_value=0)
        _check_int("adapter_board_cost", self.adapter_board_cost, min_value=0)
        _check_int("new_harness_cost", self.new_harness_cost, min_value=0)
        _check_int("swap_cycle_penalty", self.swap_cycle_penalty, min_value=0)
        _check_int("prefer_reuse_bonus", self.prefer_reuse_bonus, min_value=0)
        _check_choice("objective", self.objective, ("min_moves", "min_cost", "prefer_reuse", "min_risk"))
        weight_index: dict[str, int] = {}
        for end_id, weight in self.end_weights:
            _check_non_empty_str("end_weights.end_id", end_id)
            _check_int(f"end_weights[{end_id}]", weight, min_value=0)
            if end_id in weight_index:
                raise ValueError(f"end_weights 存在重复端别 {end_id!r}")
            weight_index[end_id] = weight
        object.__setattr__(self, "_end_weight_index", weight_index)

    def weight_for_end(self, end_id: str) -> int:
        return self._end_weight_index.get(end_id, self.repin_default_cost)  # type: ignore[attr-defined]


@dataclass(frozen=True)
class WorkOrderV2(_ContractBase):
    """Normalized engineering work order supporting multi-board, multi-end and multi-harness review."""

    __slots__ = ("_max_moved_index", "_phys_locks_index", "_empty_locks_index")

    order_id: str
    host_board_id: str
    targets: tuple[TargetSpec, ...]
    host_connector_ref: str = "J1"
    host_end_id: str = "A"
    inventory_mode: str = "specific"
    candidate_harnesses: tuple[str, ...] = ()
    movable_ends: frozenset[str] = frozenset()
    locks: tuple[LockConstraint, ...] = ()
    protected_signals: frozenset[str] = frozenset({"PWR", "GND"})
    allow_fix_miswired_protected: bool = False
    max_moved: int | None = None
    max_moved_by_end: tuple[tuple[str, int], ...] = ()
    max_cavity_span: int | None = None
    repin_mode: str = "reuse_terminal"
    allow_add_wire: bool = False
    allow_park_wire: bool = False
    allow_rehouse: bool = False
    allow_adapter: bool = False
    cost_model: CostModel = CostModel()
    top_k: int = 1
    title: str = ""
    raw_text: str = ""
    source: str = ""
    schema: str = SCHEMA_WORK_ORDER_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("order_id", self.order_id)
        _check_non_empty_str("host_board_id", self.host_board_id)
        _check_non_empty_str("host_connector_ref", self.host_connector_ref)
        _check_non_empty_str("host_end_id", self.host_end_id)
        for flag in (
            "allow_add_wire", "allow_park_wire", "allow_fix_miswired_protected",
            "allow_rehouse", "allow_adapter",
        ):
            if type(getattr(self, flag)) is not bool:
                raise ValueError(f"{flag} 必须是布尔值")
        _check_choice(
            "inventory_mode",
            self.inventory_mode,
            ("specific", "candidate_pool", "auto_select", "new_build_allowed"),
        )
        _check_opt_int("max_moved", self.max_moved, min_value=0)
        _check_opt_int("max_cavity_span", self.max_cavity_span, min_value=0)
        _check_choice("repin_mode", self.repin_mode, ("reuse_terminal", "recrimp_new"))
        _check_int("top_k", self.top_k, min_value=1)
        max_moved_index: dict[str, int] = {}
        for end_id, limit in self.max_moved_by_end:
            _check_non_empty_str("max_moved_by_end.end_id", end_id)
            _check_int(f"max_moved_by_end[{end_id}]", limit, min_value=0)
            if end_id in max_moved_index:
                raise ValueError(f"max_moved_by_end 存在重复端别 {end_id!r}")
            max_moved_index[end_id] = limit
        phys_by_end: dict[str, set[str]] = {}
        empty_by_end: dict[str, set[str]] = {}
        for lock in self.locks:
            if lock.kind == "physical" and lock.end_id:
                phys_by_end.setdefault(lock.end_id, set()).update(lock.cavities)
            elif lock.kind == "visual" and lock.end_id and lock.resolved_cavity:
                phys_by_end.setdefault(lock.end_id, set()).add(lock.resolved_cavity)
            elif lock.kind == "empty" and lock.end_id:
                empty_by_end.setdefault(lock.end_id, set()).update(lock.cavities)
        object.__setattr__(self, "_max_moved_index", max_moved_index)
        object.__setattr__(self, "_phys_locks_index", {k: frozenset(v) for k, v in phys_by_end.items()})
        object.__setattr__(self, "_empty_locks_index", {k: frozenset(v) for k, v in empty_by_end.items()})

    @property
    def required_board_ids(self) -> tuple[str, ...]:
        return tuple(t.board_id for t in self.targets if t.requirement == "required")

    def physical_locks_for_end(self, end_id: str) -> frozenset[str]:
        return self._phys_locks_index.get(end_id, frozenset())  # type: ignore[attr-defined]

    def empty_locks_for_end(self, end_id: str) -> frozenset[str]:
        return self._empty_locks_index.get(end_id, frozenset())  # type: ignore[attr-defined]

    def max_moved_for_end(self, end_id: str) -> int | None:
        return self._max_moved_index.get(end_id)  # type: ignore[attr-defined]
