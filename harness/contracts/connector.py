"""Connector geometry, keying, and viewing-frame transformation contracts."""

from __future__ import annotations

from dataclasses import dataclass

from .base import (
    REFERENCE_EDGES,
    VIEW_FACES,
    _ContractBase,
    _check_choice,
    _check_int,
    _check_non_empty_str,
    _check_opt_int,
    is_exact_int,
)


@dataclass(frozen=True)
class CavitySpec(_ContractBase):
    """Physical specification of a single connector cavity / pin position."""

    cavity_id: str
    default_pad: str
    row: int = 1
    col: int = 1
    x_um: int = 0
    y_um: int = 0
    rated_current_ma: int | None = None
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
        _check_opt_int("rated_current_ma", self.rated_current_ma, min_value=0)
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

    __slots__ = ("_cavity_index", "_unrated_cavities", "_non_mech_cavity_ids", "_cavity_current_limits")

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
    rated_voltage_mv: int | None = None
    rated_current_ma: int | None = None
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
        _check_opt_int("rated_voltage_mv", self.rated_voltage_mv, min_value=0)
        _check_opt_int("rated_current_ma", self.rated_current_ma, min_value=0)
        cav_index = {c.cavity_id: c for c in self.cavities}
        if len(cav_index) != len(self.cavities):
            raise ValueError(f"{self.part_number} 的 cavities 存在重复 cavity_id")
        object.__setattr__(self, "_cavity_index", cav_index)
        object.__setattr__(
            self,
            "_unrated_cavities",
            tuple(c.cavity_id for c in self.cavities if not c.mechanical_only and c.rated_current_ma is None),
        )
        object.__setattr__(
            self,
            "_non_mech_cavity_ids",
            tuple(c.cavity_id for c in self.cavities if not c.mechanical_only),
        )
        part_ma = self.rated_current_ma
        if part_ma is not None:
            cav_lims = {
                c.cavity_id: (part_ma if part_ma <= c.rated_current_ma else c.rated_current_ma)
                for c in self.cavities
                if c.rated_current_ma is not None
            }
        else:
            cav_lims = {}
        object.__setattr__(self, "_cavity_current_limits", cav_lims)

    def cavity_map(self) -> dict[str, CavitySpec]:
        return dict(self._cavity_index)  # type: ignore[attr-defined]

    def cavity_by_id(self, cavity_id: str) -> CavitySpec | None:
        return self._cavity_index.get(cavity_id)  # type: ignore[attr-defined]

    def cavity_ids(self) -> tuple[str, ...]:
        return tuple(self._cavity_index)  # type: ignore[attr-defined]

    def find_view(
        self,
        face: str,
        key_orientation: str,
        reference_edge: str = "left",
    ) -> ViewTransform | None:
        if not self.views:
            return None
        for view in self.views:
            if (
                view.face == face
                and view.key_orientation == key_orientation
                and view.reference_edge == reference_edge
            ):
                return view
        return None
