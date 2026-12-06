"""Board pinout, electrical attribute, connector, and board artifact contracts."""

from __future__ import annotations

from dataclasses import dataclass

from .base import (
    SCHEMA_BOARD_ARTIFACT_V2,
    _ContractBase,
    _check_choice,
    _check_int,
    _check_non_empty_str,
    _check_opt_int,
)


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
