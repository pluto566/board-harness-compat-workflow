"""Incremental CAS evidence engine, board net traversal tracer and continuity receipt importer."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_MOD: dict[str, str] = {
    "ArtifactCacheStore": ".cache",
    "board_artifact_from_dict": ".cache",
    "SCHEMA_CONTINUITY_RECEIPT": ".continuity",
    "apply_candidate_to_workspace": ".continuity",
    "import_continuity_receipt": ".continuity",
    "workspace_continuity_status": ".continuity",
    "init_workspace_scaffold": ".scaffold",
    "parse_board_spec": ".path_guard",
    "validate_safe_output_dir": ".path_guard",
    "NetTraceResult": ".tracer",
    "trace_connector_pin": ".tracer",
    "trace_pin_for_artifact": ".tracer",
    "verify_board_against_pintable": ".tracer",
    "WorkspaceLoadResult": ".workspace",
    "load_workspace_manifest": ".workspace",
    "parse_harness_topology": ".workspace",
}

__all__ = sorted(_LAZY_MOD)


def __getattr__(name: str) -> Any:
    mod_name = _LAZY_MOD.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(importlib.import_module(mod_name, __name__), name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
