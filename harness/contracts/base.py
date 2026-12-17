"""Base constants, validators, and deterministic serialization for V2 contracts.

All electrical potentials use exact millivolts (mV), currents use exact milliamps (mA),
physical coordinates/pitches use exact micrometers (um), lengths use millimeters (mm),
and solver costs use exact integers to guarantee cross-platform determinism.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from typing import Any

from ..io_utils import IssueV2, is_exact_int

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
    if type(value) is not int:
        raise TypeError(f"{name} 必须为精确 int，收到 {type(value).__name__}: {value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} 必须 >= {min_value}，收到 {value}")


def _check_opt_int(name: str, value: Any, *, min_value: int | None = None) -> None:
    if value is not None:
        if type(value) is not int:
            raise TypeError(f"{name} 必须为精确 int，收到 {type(value).__name__}: {value!r}")
        if min_value is not None and value < min_value:
            raise ValueError(f"{name} 必须 >= {min_value}，收到 {value}")


def _check_non_empty_str(name: str, value: Any) -> None:
    if type(value) is not str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须为非空字符串，收到 {value!r}")
    elif not value or (value[0].isspace() and not value.strip()):
        raise ValueError(f"{name} 必须为非空字符串，收到 {value!r}")


def _check_choice(name: str, value: Any, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} 必须属于 {allowed}，收到 {value!r}")


_DC_FIELD_NAMES: dict[type, tuple[str, ...]] = {}
_PRIMITIVE_TYPES = frozenset({str, int, bool})


def to_plain_data(value: Any) -> Any:
    """Convert nested dataclasses/containers to deterministic JSON-serializable data."""
    if value is None:
        return None
    t = type(value)
    if t in _PRIMITIVE_TYPES:
        return value
    if t is tuple or t is list:
        return [to_plain_data(item) for item in value]
    fnames = _DC_FIELD_NAMES.get(t)
    if fnames is not None:
        return {name: to_plain_data(getattr(value, name)) for name in fnames}
    if t is dict:
        return {str(k): to_plain_data(value[k]) for k in sorted(value, key=str)}
    if t is frozenset or t is set:
        return [to_plain_data(item) for item in sorted(value, key=str)]
    if isinstance(value, (bool, int, str)):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        fnames = tuple(f.name for f in fields(t))
        _DC_FIELD_NAMES[t] = fnames
        return {name: to_plain_data(getattr(value, name)) for name in fnames}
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

    def __getstate__(self) -> dict[str, Any]:
        return self.__dict__.copy()

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.__dict__.update(state)
        post_init = getattr(self, "__post_init__", None)
        if post_init is not None:
            post_init()


__all__ = [
    "ACTION_TIER_ADAPTER_BOARD",
    "ACTION_TIER_ADD_OR_PARK_WIRE",
    "ACTION_TIER_NEW_HARNESS",
    "ACTION_TIER_REHOUSE",
    "ACTION_TIER_REPIN_BOTH",
    "ACTION_TIER_REPIN_SINGLE_END",
    "ACTION_TIER_REUSE",
    "ACTION_TIER_SELECT_STOCK",
    "HAZARD_SEVERITIES",
    "IssueV2",
    "LOCK_KINDS",
    "REFERENCE_EDGES",
    "SCHEMA_BOARD_ARTIFACT_V2",
    "SCHEMA_BOARD_EXPORT_V2",
    "SCHEMA_CANDIDATE_WIRING_V2",
    "SCHEMA_CONNECTOR_CATALOG",
    "SCHEMA_HARNESS_INVENTORY_V2",
    "SCHEMA_RECHECK_PROOF_V2",
    "SCHEMA_SOLVE_RESULT_V2",
    "SCHEMA_VERSION",
    "SCHEMA_WORKSPACE_V2",
    "SCHEMA_WORK_ORDER_V2",
    "SEVERITY_LEVELS",
    "VERDICTS",
    "VIEW_FACES",
    "_ContractBase",
    "_check_choice",
    "_check_int",
    "_check_non_empty_str",
    "_check_opt_int",
    "is_exact_int",
    "to_plain_data",
]
