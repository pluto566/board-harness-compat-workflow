"""Incremental CAS evidence engine, board net traversal tracer and continuity receipt importer."""

from .cache import ArtifactCacheStore, board_artifact_from_dict
from .continuity import (
    SCHEMA_CONTINUITY_RECEIPT,
    apply_candidate_to_workspace,
    import_continuity_receipt,
    workspace_continuity_status,
)
from .scaffold import (
    init_workspace_scaffold,
    parse_board_spec,
    validate_safe_output_dir,
)
from .tracer import (
    NetTraceResult,
    trace_connector_pin,
    trace_pin_for_artifact,
    verify_board_against_pintable,
)
from .workspace import (
    WorkspaceLoadResult,
    load_workspace_manifest,
    parse_harness_topology,
)

__all__ = [
    "ArtifactCacheStore",
    "NetTraceResult",
    "SCHEMA_CONTINUITY_RECEIPT",
    "WorkspaceLoadResult",
    "apply_candidate_to_workspace",
    "board_artifact_from_dict",
    "import_continuity_receipt",
    "init_workspace_scaffold",
    "load_workspace_manifest",
    "parse_board_spec",
    "parse_harness_topology",
    "trace_connector_pin",
    "trace_pin_for_artifact",
    "validate_safe_output_dir",
    "verify_board_against_pintable",
    "workspace_continuity_status",
]
