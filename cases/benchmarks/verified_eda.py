"""Load the V2 artifacts for the three frozen JLCEDA benchmarks."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path
from typing import Any

from harness.catalog import ConnectorCatalog
from harness.contracts import (
    SCHEMA_CONNECTOR_CATALOG,
    LockConstraint,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.evidence import board_artifact_from_dict, parse_harness_topology
from harness.io_utils import ReadOnceStore, manifest_id, require, strict_json_object

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_ID = "33ae0025eebf19aa9d28f5ba29377215409f2b29e692ab085542e78626f2baa2"
_SOURCE_MANIFEST = "fixtures/m1_snapshot.json"
_BUNDLE = "verified_eda.json"
# The artifacts were captured after verifying the frozen source evidence at 74e3ba0.
_BUNDLE_ID = "a71720a17f6340a89719270c8f9ed4083c4a48cf173c8bc250ef7afdd11c9a2e"

M1_BENCHMARK_CASES = (
    ("cases/case01_reuse.json", "PASS"),
    ("cases/case02_repin.json", "REPIN"),
    ("cases/case03_unsat.json", "UNSAT"),
)


def _read_bundle() -> dict[str, Any]:
    bundle = strict_json_object(files(__package__).joinpath(_BUNDLE).read_bytes(), _BUNDLE)
    require(manifest_id(bundle) == _BUNDLE_ID, "BENCHMARK_DIGEST", _BUNDLE, "V2 基准数据摘要不匹配")
    return bundle


def load_eda_workspace(
    root: Path = ROOT, *, trusted_id: str | None = None,
) -> WorkspaceEvidenceV2:
    """Bind the recorded V2 workspace to the original verified evidence bytes."""
    manifest = ReadOnceStore.load(root, (_SOURCE_MANIFEST,)).get_json_object(_SOURCE_MANIFEST)
    recorded_id = manifest.pop("snapshot_id", None)
    require(
        recorded_id == SNAPSHOT_ID == manifest_id(manifest)
        and (trusted_id is None or trusted_id == SNAPSHOT_ID),
        "UNAPPROVED_SNAPSHOT",
        f"{_SOURCE_MANIFEST}#snapshot_id",
        f"需要已审核的冻结清单 {SNAPSHOT_ID}",
    )
    entries = {row["path"]: (row["size"], row["sha256"]) for row in manifest["files"]}
    ReadOnceStore.load(root, entries, expected_entries=entries)
    data = _read_bundle()["workspace"]
    catalog = ConnectorCatalog(()).merge_json_dict(
        {"schema": SCHEMA_CONNECTOR_CATALOG, "connectors": data["connectors"]}, _BUNDLE,
    )
    return WorkspaceEvidenceV2(
        snapshot_id=SNAPSHOT_ID,
        source=data["source"],
        boards=tuple(board_artifact_from_dict(board, _BUNDLE) for board in data["boards"]),
        connectors=catalog.list_parts(),
        inventory=tuple(parse_harness_topology(stock, _BUNDLE) for stock in data["inventory"]),
        protected_signals=frozenset(data["protected_signals"]),
        scope=data["scope"],
        evidence_tier=data["evidence_tier"],
        trust_verified=data["trust_verified"],
    )


def read_eda_order(raw: dict[str, Any], source: str) -> tuple[WorkOrderV2, dict[str, Any]]:
    """Load the recorded work order for an exact copy of a frozen case."""
    data = _read_bundle()["cases"].get(str(raw.get("id", "")))
    if data is None:
        raise ValueError(f"无法识别的案例/工单文件格式: {source}，请提供 V2 工单")
    require(
        manifest_id(raw) == data["source_digest"],
        "BENCHMARK_CASE_DIGEST",
        source,
        "工单与冻结案例不一致，请提供 V2 工单",
    )
    order = data["order"]
    locks = tuple(
        LockConstraint(
            kind=lock["kind"],
            end_id=lock["end_id"],
            connector_ref=lock["connector_ref"],
            cavities=tuple(lock["cavities"]),
            source=source,
        )
        for lock in order["locks"]
    )
    work_order = WorkOrderV2(
        schema=order["schema"],
        order_id=order["order_id"],
        host_board_id=order["host_board_id"],
        targets=tuple(TargetSpec(**target) for target in order["targets"]),
        candidate_harnesses=tuple(order["candidate_harnesses"]),
        movable_ends=frozenset(order["movable_ends"]),
        locks=locks,
        protected_signals=frozenset(order["protected_signals"]),
        max_moved=order.get("max_moved"),
        title=order["title"],
        raw_text=order["raw_text"],
        source=source,
    )
    return work_order, data["expected"]


def load_eda_case(
    case_path: Path | str,
    workspace: WorkspaceEvidenceV2 | None = None,
    *,
    root: Path = ROOT,
) -> tuple[WorkspaceEvidenceV2, WorkOrderV2, dict[str, Any]]:
    rel = Path(case_path).as_posix()
    ws = workspace if workspace is not None else load_eda_workspace(root)
    raw = ReadOnceStore.load(root, (rel,)).get_json_object(rel)
    order, expected = read_eda_order(raw, rel)
    return ws, order, expected
