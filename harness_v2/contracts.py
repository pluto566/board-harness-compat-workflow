"""Immutable V2 domain contracts with exact integer units and deterministic serialization.

All electrical potentials use exact millivolts (mV), currents use exact milliamps (mA),
physical coordinates/pitches use exact micrometers (um), lengths use millimeters (mm),
and solver costs use exact integers to guarantee cross-platform determinism.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from typing import Any

from .io_utils import IssueV2, is_exact_int

SCHEMA_VERSION = 2
SCHEMA_CONNECTOR_CATALOG = "connector-catalog/1"
SCHEMA_BOARD_EXPORT_V2 = "board-export/2"
SCHEMA_BOARD_ARTIFACT_V2 = "board-artifact/2"
SCHEMA_WORKSPACE_V2 = "harness-workspace/2"
SCHEMA_HARNESS_INVENTORY_V2 = "harness-inventory/2"
SCHEMA_WORK_ORDER_V2 = "work-order/2"
SCHEMA_CANDIDATE_WIRING_V2 = "candidate-wiring/2"
SCHEMA_SOLVE_RESULT_V2 = "solve-result/2"
SCHEMA_RECHECK_PROOF_V2 = "recheck-proof/2"

SEVERITY_LEVELS = ("S0", "S1", "S2", "S3")
HAZARD_SEVERITIES = ("SAFE", "S3", "S2", "S1", "S0")
VERDICTS = ("PASS", "REPIN", "UNSAT", "NEEDS_CONFIRMATION")
LOCK_KINDS = ("physical", "visual", "signal", "empty")
REFERENCE_EDGES = ("left", "right", "top", "bottom")
VIEW_FACES = ("mounting_surface", "solder_side", "mating_face", "wire_side")

ACTION_TIER_REUSE = 0
ACTION_TIER_SELECT_STOCK = 1
ACTION_TIER_REPIN_SINGLE_END = 2
ACTION_TIER_REPIN_BOTH = 3
ACTION_TIER_ADD_OR_PARK_WIRE = 4
ACTION_TIER_REHOUSE = 5
ACTION_TIER_ADAPTER_BOARD = 6
ACTION_TIER_NEW_HARNESS = 7


def _check_int(name: str, value: Any, *, min_value: int | None = None) -> None:
    if not is_exact_int(value):
        raise TypeError(f"{name} 必须为精确 int，收到 {type(value).__name__}: {value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} 必须 >= {min_value}，收到 {value}")


def _check_opt_int(name: str, value: Any, *, min_value: int | None = None) -> None:
    if value is not None:
        _check_int(name, value, min_value=min_value)


def _check_non_empty_str(name: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须为非空字符串，收到 {value!r}")


def _check_choice(name: str, value: Any, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} 必须属于 {allowed}，收到 {value!r}")


def to_plain_data(value: Any) -> Any:
    """Convert nested dataclasses/containers to deterministic JSON-serializable data."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_plain_data(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(k): to_plain_data(value[k]) for k in sorted(value, key=str)}
    if isinstance(value, (set, frozenset)):
        return [to_plain_data(item) for item in sorted(value, key=lambda x: str(x))]
    if isinstance(value, (tuple, list)):
        return [to_plain_data(item) for item in value]
    raise TypeError(f"不支持的序列化类型: {type(value).__name__}")


class _ContractBase:
    """Mixin providing deterministic to_dict() serialization."""

    def to_dict(self) -> dict[str, Any]:
        return to_plain_data(self)


# ---------------------------------------------------------------------------
# 1. Connector & Geometry Contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CavitySpec(_ContractBase):
    """Physical specification of a single connector cavity / pin position."""

    cavity_id: str
    default_pad: str
    row: int = 1
    col: int = 1
    x_um: int = 0
    y_um: int = 0
    rated_current_ma: int = 3000
    min_awg: int = 22
    max_awg: int = 30
    max_crimps: int = 1
    mechanical_only: bool = False

    def __post_init__(self) -> None:
        _check_non_empty_str("cavity_id", self.cavity_id)
        _check_non_empty_str("default_pad", self.default_pad)
        _check_int("row", self.row, min_value=1)
        _check_int("col", self.col, min_value=1)
        _check_int("x_um", self.x_um)
        _check_int("y_um", self.y_um)
        _check_int("rated_current_ma", self.rated_current_ma, min_value=0)
        _check_int("min_awg", self.min_awg, min_value=0)
        _check_int("max_awg", self.max_awg, min_value=0)
        _check_int("max_crimps", self.max_crimps, min_value=0)


@dataclass(frozen=True)
class KeyingSpec(_ContractBase):
    """Mechanical polarization, keying and mating compatibility."""

    keying_code: str
    key_feature: str
    polarized: bool = True
    anti_reverse: bool = True
    symmetric_ambiguous: bool = False
    mating_series: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_non_empty_str("keying_code", self.keying_code)
        _check_non_empty_str("key_feature", self.key_feature)


@dataclass(frozen=True)
class ViewTransform(_ContractBase):
    """Deterministic mapping between an observed viewing frame and physical cavity IDs."""

    part_number: str
    face: str
    key_orientation: str
    cavity_order: tuple[str, ...]
    reference_edge: str = "left"
    row_count: int = 1
    mirrored: bool = False
    rotation_deg: int = 0
    source: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("part_number", self.part_number)
        _check_choice("face", self.face, VIEW_FACES)
        _check_non_empty_str("key_orientation", self.key_orientation)
        _check_choice("reference_edge", self.reference_edge, REFERENCE_EDGES)
        _check_int("row_count", self.row_count, min_value=1)
        _check_int("rotation_deg", self.rotation_deg)
        if self.rotation_deg % 90 != 0:
            raise ValueError(f"rotation_deg 必须为 90° 整数倍，收到 {self.rotation_deg}")
        if not self.cavity_order:
            raise ValueError("cavity_order 不能为空")
        if len(set(self.cavity_order)) != len(self.cavity_order):
            raise ValueError("cavity_order 存在重复孔号")
        if len(self.cavity_order) % self.row_count != 0:
            raise ValueError("cavity_order 长度必须能被 row_count 整除")

    def resolve_position(self, position: int, row: int = 1) -> str | None:
        """Resolve 1-based (position, row) to physical cavity_id, or None if out of bounds."""
        if not is_exact_int(position) or not is_exact_int(row):
            return None
        cols = len(self.cavity_order) // self.row_count
        if row < 1 or row > self.row_count or position < 1 or position > cols:
            return None
        return self.cavity_order[(row - 1) * cols + (position - 1)]


@dataclass(frozen=True)
class ConnectorSpec(_ContractBase):
    """Canonical manufacturer connector specification with geometry, views and provenance."""

    part_number: str
    manufacturer: str
    series: str
    gender: str
    mounting: str
    pitch_um: int
    rows: int
    circuits: int
    cavities: tuple[CavitySpec, ...]
    keying: KeyingSpec
    mating_parts: tuple[str, ...] = ()
    terminal_parts: tuple[str, ...] = ()
    footprint_aliases: tuple[str, ...] = ()
    lcsc_part: str | None = None
    rated_voltage_mv: int = 250000
    rated_current_ma: int = 3000
    views: tuple[ViewTransform, ...] = ()
    evidence_tier: str = "datasheet_verified"
    citations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_non_empty_str("part_number", self.part_number)
        _check_non_empty_str("manufacturer", self.manufacturer)
        _check_non_empty_str("series", self.series)
        _check_int("pitch_um", self.pitch_um, min_value=0)
        _check_int("rows", self.rows, min_value=1)
        _check_int("circuits", self.circuits, min_value=1)
        _check_int("rated_voltage_mv", self.rated_voltage_mv, min_value=0)
        _check_int("rated_current_ma", self.rated_current_ma, min_value=0)
        ids = [c.cavity_id for c in self.cavities]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.part_number} 的 cavities 存在重复 cavity_id")

    def cavity_map(self) -> dict[str, CavitySpec]:
        return {c.cavity_id: c for c in self.cavities}

    def cavity_ids(self) -> tuple[str, ...]:
        return tuple(c.cavity_id for c in self.cavities)

    def find_view(
        self,
        face: str,
        key_orientation: str,
        reference_edge: str = "left",
    ) -> ViewTransform | None:
        for view in self.views:
            if (
                view.face == face
                and view.key_orientation == key_orientation
                and view.reference_edge == reference_edge
            ):
                return view
        return None


# ---------------------------------------------------------------------------
# 2. Board & Electrical Contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ElectricalAttr(_ContractBase):
    """Electrical, protocol, voltage domain, current and isolation properties of a pin."""

    bus_group: str
    protocol: str
    role: str
    voltage_nom_mv: int | None = None
    voltage_min_mv: int | None = None
    voltage_max_mv: int | None = None
    max_tolerant_mv: int | None = None
    current_ma: int | None = None
    isolation_domain: str = "ISO0"
    diff_pair_id: str | None = None
    active_low: bool | None = None
    pull_type: str | None = None
    pinmux_group: str | None = None
    signal_name: str = ""
    direction: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("bus_group", self.bus_group)
        _check_non_empty_str("protocol", self.protocol)
        _check_non_empty_str("role", self.role)
        _check_non_empty_str("isolation_domain", self.isolation_domain)
        _check_opt_int("voltage_nom_mv", self.voltage_nom_mv)
        _check_opt_int("voltage_min_mv", self.voltage_min_mv)
        _check_opt_int("voltage_max_mv", self.voltage_max_mv)
        _check_opt_int("max_tolerant_mv", self.max_tolerant_mv)
        _check_opt_int("current_ma", self.current_ma, min_value=0)
        if self.voltage_min_mv is not None and self.voltage_max_mv is not None:
            if self.voltage_min_mv > self.voltage_max_mv:
                raise ValueError(
                    f"voltage_min_mv ({self.voltage_min_mv}) 不能大于 voltage_max_mv ({self.voltage_max_mv})"
                )


@dataclass(frozen=True)
class BoardPinV2(_ContractBase):
    """Verified endpoint on a specific board connector cavity."""

    board_id: str
    connector_ref: str
    cavity_id: str
    pad_id: str
    net_name: str
    electrical: ElectricalAttr
    device_pins: tuple[str, ...] = ()
    pin_names: tuple[str, ...] = ()
    series_components: tuple[str, ...] = ()
    x_um: int | None = None
    y_um: int | None = None
    sources: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("connector_ref", self.connector_ref)
        _check_non_empty_str("cavity_id", self.cavity_id)
        _check_non_empty_str("pad_id", self.pad_id)
        _check_non_empty_str("net_name", self.net_name)
        _check_opt_int("x_um", self.x_um)
        _check_opt_int("y_um", self.y_um)

    @property
    def sources_dict(self) -> dict[str, str]:
        return dict(self.sources)


@dataclass(frozen=True)
class BoardConnectorV2(_ContractBase):
    """Connector instance mounted on a board with verified placement and pinout."""

    board_id: str
    connector_ref: str
    part_number: str
    footprint_name: str
    pins: tuple[BoardPinV2, ...]
    layer: str = "top"
    rotation_deg: int = 0
    x_um: int = 0
    y_um: int = 0
    geometry_verified: bool = False
    evidence_tier: str = "eda_verified"
    source: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("connector_ref", self.connector_ref)
        _check_non_empty_str("part_number", self.part_number)
        _check_choice("layer", self.layer, ("top", "bottom"))
        _check_int("rotation_deg", self.rotation_deg)
        _check_int("x_um", self.x_um)
        _check_int("y_um", self.y_um)
        cavities = [p.cavity_id for p in self.pins]
        if len(cavities) != len(set(cavities)):
            raise ValueError(f"{self.board_id}.{self.connector_ref} 存在重复 cavity_id")

    def pin_map(self) -> dict[str, BoardPinV2]:
        return {p.cavity_id: p for p in self.pins}

    def pin_by_cavity(self, cavity_id: str) -> BoardPinV2 | None:
        for pin in self.pins:
            if pin.cavity_id == cavity_id:
                return pin
        return None


@dataclass(frozen=True)
class BoardArtifactV2(_ContractBase):
    """Content-addressed verified evidence artifact for a single board revision."""

    artifact_id: str
    board_id: str
    family: str
    revision: str
    role: str
    source_adapter: str
    evidence_tier: str
    connectors: tuple[BoardConnectorV2, ...]
    nets: tuple[tuple[str, tuple[str, ...]], ...] = ()
    digests: tuple[tuple[str, str], ...] = ()
    editor_version: str | None = None
    project_identity: tuple[tuple[str, str], ...] = ()
    schema: str = SCHEMA_BOARD_ARTIFACT_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("artifact_id", self.artifact_id)
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("family", self.family)
        _check_non_empty_str("revision", self.revision)
        refs = [c.connector_ref for c in self.connectors]
        if len(refs) != len(set(refs)):
            raise ValueError(f"{self.board_id} 存在重复 connector_ref")

    def connector_map(self) -> dict[str, BoardConnectorV2]:
        return {c.connector_ref: c for c in self.connectors}

    def get_connector(self, connector_ref: str) -> BoardConnectorV2:
        for conn in self.connectors:
            if conn.connector_ref == connector_ref:
                return conn
        raise KeyError(f"板卡 {self.board_id} 不存在连接器 {connector_ref}")

    def nets_dict(self) -> dict[str, tuple[str, ...]]:
        return dict(self.nets)

    def digests_dict(self) -> dict[str, str]:
        return dict(self.digests)


# ---------------------------------------------------------------------------
# 3. Harness Topology Contracts
# ---------------------------------------------------------------------------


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


@dataclass(frozen=True)
class ConductorV2(_ContractBase):
    """Single electrically continuous conductor branch (1=spare, 2=point-to-point, >=3=splice/Y)."""

    conductor_id: str
    terminals: tuple[TerminalRef, ...]
    awg: int = 22
    rated_current_ma: int = 3000
    length_mm: int = 200
    twisted_pair_group: str | None = None
    shield_of: str | None = None
    repin_cost_weight: int = 100
    wire_color: str = ""
    signal_hint: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("conductor_id", self.conductor_id)
        if not self.terminals:
            raise ValueError(f"{self.conductor_id} 至少需要 1 个端头 TerminalRef")
        _check_int("awg", self.awg, min_value=0)
        _check_int("rated_current_ma", self.rated_current_ma, min_value=0)
        _check_int("length_mm", self.length_mm, min_value=0)
        _check_int("repin_cost_weight", self.repin_cost_weight, min_value=0)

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
        end_ids = [e.end_id for e in self.ends]
        if len(end_ids) != len(set(end_ids)):
            raise ValueError(f"{self.harness_id} 存在重复 end_id")
        cond_ids = [c.conductor_id for c in self.conductors]
        if len(cond_ids) != len(set(cond_ids)):
            raise ValueError(f"{self.harness_id} 存在重复 conductor_id")
        valid_ends = set(end_ids)
        for cond in self.conductors:
            for term in cond.terminals:
                if term.end_id not in valid_ends:
                    raise ValueError(
                        f"{self.harness_id}.{cond.conductor_id} 引用未声明端别 {term.end_id!r}"
                    )
        _check_opt_int("stock_qty", self.stock_qty, min_value=0)
        _check_opt_int("unit_cost_cents", self.unit_cost_cents, min_value=0)

    def end_map(self) -> dict[str, HarnessEndV2]:
        return {e.end_id: e for e in self.ends}

    def conductor_map(self) -> dict[str, ConductorV2]:
        return {c.conductor_id: c for c in self.conductors}


# ---------------------------------------------------------------------------
# 4. Work Order & Constraints Contracts
# ---------------------------------------------------------------------------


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
        seen: set[str] = set()
        for end_id, weight in self.end_weights:
            _check_non_empty_str("end_weights.end_id", end_id)
            _check_int(f"end_weights[{end_id}]", weight, min_value=0)
            if end_id in seen:
                raise ValueError(f"end_weights 存在重复端别 {end_id!r}")
            seen.add(end_id)

    def weight_for_end(self, end_id: str) -> int:
        for key, weight in self.end_weights:
            if key == end_id:
                return weight
        return self.repin_default_cost


@dataclass(frozen=True)
class WorkOrderV2(_ContractBase):
    """Normalized engineering work order supporting multi-board, multi-end and multi-harness review."""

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
        _check_choice(
            "inventory_mode",
            self.inventory_mode,
            ("specific", "candidate_pool", "auto_select", "new_build_allowed"),
        )
        _check_opt_int("max_moved", self.max_moved, min_value=0)
        _check_int("top_k", self.top_k, min_value=1)
        seen: set[str] = set()
        for end_id, limit in self.max_moved_by_end:
            _check_non_empty_str("max_moved_by_end.end_id", end_id)
            _check_int(f"max_moved_by_end[{end_id}]", limit, min_value=0)
            if end_id in seen:
                raise ValueError(f"max_moved_by_end 存在重复端别 {end_id!r}")
            seen.add(end_id)

    @property
    def required_board_ids(self) -> tuple[str, ...]:
        return tuple(t.board_id for t in self.targets if t.requirement == "required")

    def physical_locks_for_end(self, end_id: str) -> frozenset[str]:
        locked: set[str] = set()
        for lock in self.locks:
            if lock.kind == "physical" and lock.end_id == end_id:
                locked.update(lock.cavities)
            elif lock.kind == "visual" and lock.end_id == end_id and lock.resolved_cavity:
                locked.add(lock.resolved_cavity)
        return frozenset(locked)

    def empty_locks_for_end(self, end_id: str) -> frozenset[str]:
        locked: set[str] = set()
        for lock in self.locks:
            if lock.kind == "empty" and lock.end_id == end_id:
                locked.update(lock.cavities)
        return frozenset(locked)

    def max_moved_for_end(self, end_id: str) -> int | None:
        for key, limit in self.max_moved_by_end:
            if key == end_id:
                return limit
        return None


# ---------------------------------------------------------------------------
# 5. Solver, Diagnostics, Recheck, Matrix & Workspace Contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompatibilityFinding(_ContractBase):
    """Single electrical, protocol, mechanical or policy compatibility finding (S0..S3)."""

    severity: str
    code: str
    message: str
    board_id: str | None = None
    connector_ref: str | None = None
    cavity_ids: tuple[str, ...] = ()
    conductor_ids: tuple[str, ...] = ()
    net_names: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_choice("severity", self.severity, SEVERITY_LEVELS)
        _check_non_empty_str("code", self.code)
        _check_non_empty_str("message", self.message)


@dataclass(frozen=True)
class MoveOperation(_ContractBase):
    """Single atomic terminal rework step with bench sequencing order."""

    conductor_id: str
    end_id: str
    action: str
    from_cavity: str | None
    to_cavity: str | None
    cost: int = 0
    step_order: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("conductor_id", self.conductor_id)
        _check_non_empty_str("end_id", self.end_id)
        _check_choice("action", self.action, ("move", "park", "add", "remove", "rehouse"))
        _check_int("cost", self.cost, min_value=0)
        _check_int("step_order", self.step_order, min_value=0)


@dataclass(frozen=True)
class DualCertificate(_ContractBase):
    """Integer dual potentials certifying global optimality via complementary slackness."""

    algorithm: str
    left_keys: tuple[str, ...]
    right_keys: tuple[str, ...]
    dual_u: tuple[int, ...]
    dual_v: tuple[int, ...]
    objective_value: int
    slack_verified: bool = False

    def __post_init__(self) -> None:
        _check_non_empty_str("algorithm", self.algorithm)
        _check_int("objective_value", self.objective_value)
        if len(self.left_keys) != len(self.dual_u):
            raise ValueError("left_keys 与 dual_u 长度不一致")
        if len(self.right_keys) != len(self.dual_v):
            raise ValueError("right_keys 与 dual_v 长度不一致")
        for idx, val in enumerate(self.dual_u):
            _check_int(f"dual_u[{idx}]", val)
        for idx, val in enumerate(self.dual_v):
            _check_int(f"dual_v[{idx}]", val)


@dataclass(frozen=True)
class HallWitness(_ContractBase):
    """Mathematically verifiable Hall's theorem witness proving infeasibility (|N(S)| < |S|)."""

    left_set: tuple[str, ...]
    right_neighbors: tuple[str, ...]
    target_boards: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.left_set:
            raise ValueError("HallWitness.left_set 不能为空")
        if len(set(self.right_neighbors)) >= len(set(self.left_set)):
            raise ValueError(
                f"Hall 见证集要求 |N(S)| < |S|，收到 |N(S)|={len(set(self.right_neighbors))}, |S|={len(set(self.left_set))}"
            )


@dataclass(frozen=True)
class RelaxationSuggestion(_ContractBase):
    """Ranked minimal correction subset (MCS) engineering relaxation advice."""

    rank: int
    kind: str
    description: str
    relaxed_constraints: tuple[str, ...] = ()
    estimated_cost: int = 0
    resulting_verdict: str = ""
    suggested_harness_id: str | None = None
    suggested_moves: int | None = None

    def __post_init__(self) -> None:
        _check_int("rank", self.rank, min_value=1)
        _check_non_empty_str("kind", self.kind)
        _check_non_empty_str("description", self.description)
        _check_int("estimated_cost", self.estimated_cost, min_value=0)
        _check_opt_int("suggested_moves", self.suggested_moves, min_value=0)


@dataclass(frozen=True)
class UnsatCertificate(_ContractBase):
    """Structured infeasibility proof with Hall witnesses, MUS and ranked MCS relaxations."""

    stage: str
    reason: str
    hall_witnesses: tuple[HallWitness, ...] = ()
    minimal_conflict_boards: tuple[str, ...] = ()
    minimal_unsat_constraints: tuple[str, ...] = ()
    findings: tuple[CompatibilityFinding, ...] = ()
    relaxations: tuple[RelaxationSuggestion, ...] = ()

    def __post_init__(self) -> None:
        _check_choice("stage", self.stage, ("HARD_PHYSICAL", "SOFT_POLICY", "MECHANICAL", "ELECTRICAL_REDLINE"))
        _check_non_empty_str("reason", self.reason)


@dataclass(frozen=True)
class CandidateWiringV2(_ContractBase):
    """Serializable candidate harness topology written to disk for independent recheck."""

    snapshot_id: str
    harness_id: str
    topology: HarnessTopologyV2
    moves: tuple[MoveOperation, ...] = ()
    source_order_id: str = ""
    schema: str = SCHEMA_CANDIDATE_WIRING_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("harness_id", self.harness_id)


@dataclass(frozen=True)
class SolveSolutionV2(_ContractBase):
    """One ranked feasible wiring solution with cost breakdown and optional dual certificate."""

    rank: int
    harness_id: str
    verdict: str
    action_tier: int
    total_cost: int
    moved_terminals: int
    cycle_complexity: int
    candidate: CandidateWiringV2
    moves: tuple[MoveOperation, ...]
    dual_certificate: DualCertificate | None = None
    compatible_boards: tuple[str, ...] = ()
    incompatible_boards: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_int("rank", self.rank, min_value=1)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_choice("verdict", self.verdict, ("PASS", "REPIN"))
        _check_int("action_tier", self.action_tier, min_value=0)
        _check_int("total_cost", self.total_cost, min_value=0)
        _check_int("moved_terminals", self.moved_terminals, min_value=0)
        _check_int("cycle_complexity", self.cycle_complexity, min_value=0)


@dataclass(frozen=True)
class HazardAssessment(_ContractBase):
    """Safety and cross-plugging hazard assessment for mating a harness with a board revision."""

    board_id: str
    connector_ref: str
    harness_id: str
    state: str
    compatible: bool
    max_severity: str
    hazard_class: str
    findings: tuple[CompatibilityFinding, ...] = ()

    def __post_init__(self) -> None:
        _check_non_empty_str("board_id", self.board_id)
        _check_non_empty_str("connector_ref", self.connector_ref)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_choice("state", self.state, ("before", "after"))
        _check_choice("max_severity", self.max_severity, HAZARD_SEVERITIES)
        _check_non_empty_str("hazard_class", self.hazard_class)


@dataclass(frozen=True)
class MatrixCellV2(_ContractBase):
    """Single cell in a multi-version compatibility and mis-mating hazard matrix."""

    host_board_id: str
    target_board_id: str
    harness_id: str
    required: bool
    before_compatible: bool
    after_compatible: bool | None = None
    verdict: str = ""
    moved_terminals: int | None = None
    total_cost: int | None = None
    before_hazard: HazardAssessment | None = None
    after_hazard: HazardAssessment | None = None
    regression_risk: bool = False

    def __post_init__(self) -> None:
        _check_non_empty_str("host_board_id", self.host_board_id)
        _check_non_empty_str("target_board_id", self.target_board_id)
        _check_non_empty_str("harness_id", self.harness_id)
        if self.verdict:
            _check_choice("verdict", self.verdict, VERDICTS)
        _check_opt_int("moved_terminals", self.moved_terminals, min_value=0)
        _check_opt_int("total_cost", self.total_cost, min_value=0)


@dataclass(frozen=True)
class SolveResultV2(_ContractBase):
    """Complete deterministic solver result supporting Top-K, hazards, matrix and UNSAT proof."""

    verdict: str
    snapshot_id: str
    order_id: str
    solver_backend: str = "stdlib_exact"
    solver_level: str = "L1"
    solutions: tuple[SolveSolutionV2, ...] = ()
    unsat_certificate: UnsatCertificate | None = None
    before_hazards: tuple[HazardAssessment, ...] = ()
    after_hazards: tuple[HazardAssessment, ...] = ()
    matrix: tuple[MatrixCellV2, ...] = ()
    issues: tuple[IssueV2, ...] = ()
    reason: str = ""
    alternative_optima_count: int = 0
    schema: str = SCHEMA_SOLVE_RESULT_V2

    def __post_init__(self) -> None:
        _check_choice("verdict", self.verdict, VERDICTS)
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("order_id", self.order_id)
        _check_int("alternative_optima_count", self.alternative_optima_count, min_value=0)

    @property
    def primary_solution(self) -> SolveSolutionV2 | None:
        return self.solutions[0] if self.solutions else None


@dataclass(frozen=True)
class RecheckProofV2(_ContractBase):
    """Independent certifying verification proof from Union-Find simulation and certificate checks."""

    passed: bool
    snapshot_id: str
    verdict: str
    candidate_sha256: str | None = None
    candidate_bytes: int | None = None
    merged_net_count: int = 0
    s0_findings_count: int = 0
    s1_findings_count: int = 0
    s2_findings_count: int = 0
    s3_findings_count: int = 0
    findings: tuple[CompatibilityFinding, ...] = ()
    dual_verified: bool | None = None
    hall_verified: bool | None = None
    moves_verified: int | None = None
    cost_verified: int | None = None
    matrix_verified: bool = False
    before_hazards: tuple[HazardAssessment, ...] = ()
    after_hazards: tuple[HazardAssessment, ...] = ()
    detail: str = ""
    schema: str = SCHEMA_RECHECK_PROOF_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_choice("verdict", self.verdict, VERDICTS)
        _check_opt_int("candidate_bytes", self.candidate_bytes, min_value=0)
        _check_int("merged_net_count", self.merged_net_count, min_value=0)
        _check_int("s0_findings_count", self.s0_findings_count, min_value=0)
        _check_int("s1_findings_count", self.s1_findings_count, min_value=0)
        _check_int("s2_findings_count", self.s2_findings_count, min_value=0)
        _check_int("s3_findings_count", self.s3_findings_count, min_value=0)
        _check_opt_int("moves_verified", self.moves_verified, min_value=0)
        _check_opt_int("cost_verified", self.cost_verified, min_value=0)


@dataclass(frozen=True)
class FleetCoverResultV2(_ContractBase):
    """Minimal harness SKU family cover result over an M x N board pairing universe."""

    covered_pairs: tuple[tuple[str, str], ...]
    uncovered_pairs: tuple[tuple[str, str], ...]
    selected_harnesses: tuple[str, ...]
    assignments: tuple[tuple[str, str, str], ...]
    total_sku_count: int
    total_cost: int
    s0_mismating_pairs: tuple[tuple[str, str, str], ...] = ()
    feasible: bool = True
    reason: str = ""

    def __post_init__(self) -> None:
        _check_int("total_sku_count", self.total_sku_count, min_value=0)
        _check_int("total_cost", self.total_cost, min_value=0)


@dataclass(frozen=True)
class ContinuityMeasurement(_ContractBase):
    """Physical bench multimeter / test-jig continuity verification receipt."""

    measurement_id: str
    harness_id: str
    measured_at: str
    operator: str
    instrument: str
    pairs: tuple[tuple[str, str, str, str, int | None], ...]
    all_passed: bool
    open_faults: tuple[str, ...] = ()
    short_faults: tuple[str, ...] = ()
    source: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("measurement_id", self.measurement_id)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_non_empty_str("measured_at", self.measured_at)
        for idx, pair in enumerate(self.pairs):
            if len(pair) != 5:
                raise ValueError(f"pairs[{idx}] 需为 5 元组 (end_a, cav_a, end_b, cav_b, mohm)")
            _check_opt_int(f"pairs[{idx}].resistance_mohm", pair[4], min_value=0)


@dataclass(frozen=True)
class WorkspaceEvidenceV2(_ContractBase):
    """Verified multi-board, multi-connector, multi-harness evidence workspace."""

    snapshot_id: str
    source: str
    boards: tuple[BoardArtifactV2, ...]
    connectors: tuple[ConnectorSpec, ...]
    inventory: tuple[HarnessTopologyV2, ...]
    protected_signals: frozenset[str]
    scope: str = "design_connectivity"
    continuity_measurements: tuple[ContinuityMeasurement, ...] = ()
    evidence_tier: str = "eda_verified"
    trust_verified: bool = True
    schema: str = SCHEMA_WORKSPACE_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("source", self.source)
        board_ids = [b.board_id for b in self.boards]
        if len(board_ids) != len(set(board_ids)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 board_id")
        conn_parts = [c.part_number for c in self.connectors]
        if len(conn_parts) != len(set(conn_parts)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 ConnectorSpec.part_number")
        harness_ids = [h.harness_id for h in self.inventory]
        if len(harness_ids) != len(set(harness_ids)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 harness_id")

    def board_map(self) -> dict[str, BoardArtifactV2]:
        return {b.board_id: b for b in self.boards}

    def get_board(self, board_id: str) -> BoardArtifactV2:
        for board in self.boards:
            if board.board_id == board_id:
                return board
        raise KeyError(f"工作区不存在板卡 {board_id!r}")

    def connector_catalog_map(self) -> dict[str, ConnectorSpec]:
        return {c.part_number: c for c in self.connectors}

    def inventory_map(self) -> dict[str, HarnessTopologyV2]:
        return {h.harness_id: h for h in self.inventory}

    def get_harness(self, harness_id: str) -> HarnessTopologyV2:
        for harness in self.inventory:
            if harness.harness_id == harness_id:
                return harness
        raise KeyError(f"工作区不存在库存线束 {harness_id!r}")

    def find_view(
        self,
        part_number: str,
        face: str,
        key_orientation: str,
        reference_edge: str = "left",
    ) -> ViewTransform | None:
        spec = self.connector_catalog_map().get(part_number)
        if spec is None:
            return None
        return spec.find_view(face, key_orientation, reference_edge=reference_edge)
