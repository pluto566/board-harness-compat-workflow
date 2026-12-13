"""Workspace manifest loader (`harness-workspace/2`) and harness topology parser."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..adapters import get_adapter, parse_role_table
from ..catalog.registry import ConnectorCatalog
from ..contracts import (
    SCHEMA_HARNESS_INVENTORY_V2,
    SCHEMA_WORKSPACE_V2,
    BoardArtifactV2,
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    TerminalRef,
    WorkspaceEvidenceV2,
)
from ..io_utils import (
    manifest_id,
    require,
    strict_json_object,
)
from .board_inputs import read_board_inputs
from .cache import ArtifactCacheStore
from .continuity import import_continuity_receipt
from .tracer import trace_pin_for_artifact

_ADAPTER_CACHE_VERSION = "3"


@dataclass(frozen=True)
class WorkspaceLoadResult:
    """Loaded WorkspaceEvidenceV2 together with CAS incremental cache telemetry."""

    workspace: WorkspaceEvidenceV2
    cache_hits: tuple[str, ...]
    cache_misses: tuple[str, ...]
    artifact_ids: Mapping[str, str]


def parse_harness_topology(data: dict[str, Any], source: str) -> HarnessTopologyV2:
    """Parse either `harness-inventory/2` or legacy `harness-inventory/1` into HarnessTopologyV2."""
    schema = data.get("schema")
    if schema == "harness-inventory/1":
        hid = str(data.get("harness_id") or "")
        housing = str(data.get("housing") or "")
        a_board = str(data.get("a_board") or "mainA")
        wires = data.get("wires")
        require(bool(hid) and bool(housing) and isinstance(wires, list) and bool(wires),
                "INVENTORY_SCHEMA", source, "V1 库存线束字段不完整")
        ends = (
            HarnessEndV2(end_id="A", housing_part=housing, board_slot=a_board, connector_ref="J1", circuits=len(wires)),
            HarnessEndV2(end_id="B", housing_part=housing, board_slot="target", connector_ref="J1", circuits=len(wires)),
        )
        conductors = tuple(
            ConductorV2(
                conductor_id=str(w["wire_id"]),
                rated_current_ma=w.get("rated_current_ma"),
                terminals=(
                    TerminalRef(end_id="A", cavity_id=str(w["a_cavity"]), connector_ref="J1"),
                    TerminalRef(end_id="B", cavity_id=str(w["b_cavity"]), connector_ref="J1"),
                ),
            )
            for w in wires
        )
        return HarnessTopologyV2(
            harness_id=hid,
            ends=ends,
            conductors=conductors,
            source=str(data.get("source") or source),
            continuity_tier="unmeasured",
        )

    require(schema == SCHEMA_HARNESS_INVENTORY_V2, "INVENTORY_SCHEMA", f"{source}#schema", f"不支持的线束格式 {schema!r}")
    hid = str(data.get("harness_id") or "")
    ends_raw = data.get("ends")
    conds_raw = data.get("conductors")
    require(bool(hid) and isinstance(ends_raw, list) and isinstance(conds_raw, list),
            "INVENTORY_SCHEMA", source, "V2 库存线束需要 harness_id、ends 与 conductors")
    ends = tuple(
        HarnessEndV2(
            end_id=str(e["end_id"]),
            housing_part=str(e["housing_part"]),
            keying_code=str(e.get("keying_code", "")),
            board_slot=str(e.get("board_slot", "")),
            connector_ref=str(e.get("connector_ref", "J1")),
            circuits=e.get("circuits", 0),
            notes=str(e.get("notes", "")),
        )
        for e in ends_raw
    )
    for conductor in conds_raw:
        for terminal in conductor["terminals"]:
            require(isinstance(terminal.get("parked", False), bool), "INVENTORY_SCHEMA", source, "parked 必须是布尔值")
    conductors = tuple(
        ConductorV2(
            conductor_id=str(c["conductor_id"]),
            terminals=tuple(
                TerminalRef(
                    end_id=str(t["end_id"]),
                    cavity_id=str(t["cavity_id"]),
                    connector_ref=str(t.get("connector_ref", "")),
                    crimp_part=str(t.get("crimp_part", "")),
                    parked=t.get("parked", False),
                )
                for t in c["terminals"]
            ),
            awg=c.get("awg", 22),
            rated_current_ma=c.get("rated_current_ma"),
            length_mm=c.get("length_mm", 200),
            twisted_pair_group=c.get("twisted_pair_group"),
            shield_of=c.get("shield_of"),
            repin_cost_weight=c.get("repin_cost_weight", 100),
            wire_color=str(c.get("wire_color", "")),
            signal_hint=str(c.get("signal_hint", "")),
            max_cavity_span=c.get("max_cavity_span"),
        )
        for c in conds_raw
    )
    return HarnessTopologyV2(
        harness_id=hid,
        ends=ends,
        conductors=conductors,
        source=str(data.get("source") or source),
        continuity_tier=str(data.get("continuity_tier", "unmeasured")),
        stock_qty=data.get("stock_qty"),
        unit_cost_cents=data.get("unit_cost_cents"),
    )


def load_workspace_manifest(
    manifest_path: Path,
    *,
    cache_dir: Path | None = None,
    trust_root: Path | None = None,
    base_catalog: ConnectorCatalog | None = None,
) -> WorkspaceLoadResult:
    """Load a `harness-workspace/2` manifest with incremental per-board CAS caching."""
    mpath = Path(manifest_path).resolve()
    ws_root = mpath.parent
    manifest = strict_json_object(mpath.read_bytes(), str(mpath))
    require(
        manifest.get("schema") == SCHEMA_WORKSPACE_V2,
        "WORKSPACE_SCHEMA",
        f"{mpath}#schema",
        f"需要 {SCHEMA_WORKSPACE_V2}",
    )

    catalog = base_catalog or ConnectorCatalog.builtin()
    for rel_cat in manifest.get("catalogs", ()):
        catalog = catalog.merge_json_file(ws_root / rel_cat)
    catalog_digest = catalog.digest()

    cache = (
        ArtifactCacheStore(
            cache_dir=Path(cache_dir),
            trust_root=Path(trust_root) if trust_root is not None else Path(cache_dir) / ".trust",
        )
        if cache_dir is not None
        else None
    )

    boards_raw = manifest.get("boards")
    require(isinstance(boards_raw, list) and bool(boards_raw), "WORKSPACE_SCHEMA", f"{mpath}#boards", "需要非空 boards 数组")

    artifacts: list[BoardArtifactV2] = []
    cache_hits: list[str] = []
    cache_misses: list[str] = []
    artifact_ids: dict[str, str] = {}

    for idx, bentry in enumerate(boards_raw):
        loc = f"{mpath}#boards[{idx}]"
        require(isinstance(bentry, dict), "WORKSPACE_SCHEMA", loc, "板卡条目需为对象")
        board_id = str(bentry.get("board_id") or "")
        adapter_name = str(bentry.get("adapter") or "")
        source_rel = str(bentry.get("source") or "")
        require(bool(board_id) and bool(adapter_name) and bool(source_rel),
                "WORKSPACE_SCHEMA", loc, "缺少 board_id / adapter / source")

        require(board_id not in artifact_ids, "WORKSPACE_SCHEMA", loc, f"重复板卡 {board_id}")
        draft = bentry.get("role_table_draft")
        # Older scaffold manifests did not explicitly mark unbound role sheets.
        legacy_draft = (ws_root / f"roles_{board_id}.csv").is_file() or str(manifest.get("workspace_id")).startswith("diff-epro2-")
        require(bentry.get("role_table") or not (draft or legacy_draft), "UNCONFIRMED_ROLE_TABLE", loc,
                f"{board_id} 的角色草稿尚未确认绑定，请从当前工作区导出角色清单并确认。")
        inputs = read_board_inputs(ws_root, bentry)
        selected = set(bentry["selected_connectors"]) if bentry.get("selected_connectors") else None
        cache_key = manifest_id(
            {
                "source_id": inputs.source_id,
                "adapter_version": _ADAPTER_CACHE_VERSION,
                "catalog_digest": catalog_digest,
                "selected_connectors": sorted(selected) if selected is not None else None,
                "role_table": bentry.get("role_table"),
                "scaffold": bool(draft),
                "files": inputs.store.file_entries(),
            }
        )

        cached = cache.get(cache_key) if cache is not None else None
        if cached is not None:
            require(cached.artifact_id == cache_key, "UNAPPROVED_ARTIFACT", loc, "缓存索引指向其它工程版本")
            artifact = cached
            cache_hits.append(board_id)
        else:
            adapter = get_adapter(adapter_name)
            roles = None
            if bentry.get("role_table"):
                role_rel = Path(bentry["role_table"]).as_posix()
                roles = parse_role_table(ws_root / role_rel, raw=inputs.store.get_bytes(role_rel))
            artifact = adapter.load_board(
                inputs.source,
                board_id=board_id,
                catalog=catalog,
                role_table=roles,
                family=str(bentry.get("family") or board_id),
                revision=str(bentry.get("revision") or "rev1"),
                role=str(bentry.get("role") or "daughter"),
                selected_connectors=selected,
                trace_fn=trace_pin_for_artifact,
                store=inputs.store,
                **inputs.options,
            )
            if draft:
                for conn in artifact.connectors:
                    for pin in conn.pins:
                        key = f"{conn.connector_ref}.{pin.cavity_id}"
                        row = roles["by_pin"].get(key)
                        require(row and row.get("confirm_status") in ("AUTO_SAFE", "CONFIRMED"),
                                "UNCONFIRMED_ROLE_TABLE", loc, f"{board_id}.{key} 缺少已确认的角色行")
            artifact = replace(artifact, artifact_id=cache_key)
            if cache is not None:
                cache.put(cache_key, artifact)
            cache_misses.append(board_id)

        artifacts.append(artifact)
        artifact_ids[board_id] = artifact.artifact_id

    harnesses: list[HarnessTopologyV2] = []
    for rel_h in manifest.get("harnesses", ()):
        hpath = ws_root / rel_h
        hdata = strict_json_object(hpath.read_bytes(), str(hpath))
        # Only verified receipts can promote inventory to a measured status.
        harnesses.append(parse_harness_topology({**hdata, "continuity_tier": "unmeasured"}, str(hpath)))

    referenced_parts: set[str] = set()
    for art in artifacts:
        for conn in art.connectors:
            referenced_parts.add(conn.part_number)
    for harness in harnesses:
        for end in harness.ends:
            referenced_parts.add(end.housing_part)
    conn_specs = tuple(
        spec
        for part in sorted(referenced_parts)
        if (spec := catalog.lookup(part)) is not None
    )

    protected = frozenset(str(s) for s in manifest.get("protected_signals", ("PWR", "GND")))
    scope = str(manifest.get("scope") or "design_connectivity")
    tiers = {art.evidence_tier for art in artifacts}
    overall_tier = "table_only" if tiers == {"table_only"} else ("mixed" if len(tiers) > 1 else next(iter(tiers)))

    snapshot_id = manifest_id(
        {
            "schema": SCHEMA_WORKSPACE_V2,
            "workspace_id": manifest.get("workspace_id"),
            "boards": {b: artifact_ids[b] for b in sorted(artifact_ids)},
            "catalog_digest": catalog_digest,
            "harnesses": [h.to_dict() for h in harnesses],
            "protected_signals": sorted(protected),
            "scope": scope,
        }
    )

    workspace = WorkspaceEvidenceV2(
        snapshot_id=snapshot_id,
        source=SCHEMA_WORKSPACE_V2,
        boards=tuple(artifacts),
        connectors=conn_specs,
        inventory=tuple(harnesses),
        protected_signals=protected,
        scope=scope,
        continuity_measurements=(),
        evidence_tier=overall_tier,
        trust_verified=True,
    )

    for rel_receipt in manifest.get("continuity_receipts", ()):
        workspace = import_continuity_receipt(workspace, ws_root / rel_receipt)

    return WorkspaceLoadResult(
        workspace=workspace,
        cache_hits=tuple(cache_hits),
        cache_misses=tuple(cache_misses),
        artifact_ids=artifact_ids,
    )
