"""Workspace manifest loader (`harness-workspace/2`) and harness topology parser."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..adapters import get_adapter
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
    ReadOnceStore,
    manifest_id,
    require,
    strict_json_object,
)
from .cache import ArtifactCacheStore
from .continuity import import_continuity_receipt
from .tracer import trace_pin_for_artifact

_ADAPTER_CACHE_VERSION = "2"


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
    conductors = tuple(
        ConductorV2(
            conductor_id=str(c["conductor_id"]),
            terminals=tuple(
                TerminalRef(
                    end_id=str(t["end_id"]),
                    cavity_id=str(t["cavity_id"]),
                    connector_ref=str(t.get("connector_ref", "")),
                    crimp_part=str(t.get("crimp_part", "")),
                    parked=bool(t.get("parked", False)),
                )
                for t in c["terminals"]
            ),
            awg=c.get("awg", 22),
            rated_current_ma=c.get("rated_current_ma", 3000),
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


def _collect_board_rel_files(root: Path, entry: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("source", "netlist", "bom", "role_table", "pcb"):
        val = entry.get(key)
        if not val:
            continue
        p = root / val
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    paths.append(child.relative_to(root).as_posix())
        else:
            paths.append(Path(val).as_posix())
    if not entry.get("pcb") and entry.get("adapter") == "kicad" and entry.get("source"):
        sibling_pcb = (root / entry["source"]).with_suffix(".kicad_pcb")
        if sibling_pcb.is_file():
            paths.append(sibling_pcb.relative_to(root).as_posix())
    return sorted(set(paths))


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

        rel_files = _collect_board_rel_files(ws_root, bentry)
        store = ReadOnceStore.load(ws_root, rel_files)
        selected = set(bentry["selected_connectors"]) if bentry.get("selected_connectors") else None
        cache_key = manifest_id(
            {
                "board_id": board_id,
                "family": bentry.get("family", board_id),
                "revision": bentry.get("revision", "rev1"),
                "role": bentry.get("role", "daughter"),
                "adapter": adapter_name,
                "adapter_version": _ADAPTER_CACHE_VERSION,
                "catalog_digest": catalog_digest,
                "selected_connectors": sorted(selected) if selected is not None else None,
                "pcb_name": bentry.get("pcb_name"),
                "pcb_uuid": bentry.get("pcb_uuid"),
                "files": store.file_entries(),
            }
        )

        cached = cache.get(cache_key) if cache is not None else None
        if cached is not None:
            artifact = cached
            cache_hits.append(board_id)
        else:
            adapter = get_adapter(adapter_name)
            options: dict[str, Any] = {}
            if bentry.get("netlist"):
                options["netlist_path"] = ws_root / bentry["netlist"]
            if bentry.get("bom"):
                options["bom_path"] = ws_root / bentry["bom"]
            if bentry.get("pcb"):
                options["pcb_path"] = ws_root / bentry["pcb"]
            if bentry.get("pcb_name"):
                options["pcb_name"] = bentry["pcb_name"]
            if bentry.get("pcb_uuid"):
                options["pcb_uuid"] = bentry["pcb_uuid"]
            role_path = ws_root / bentry["role_table"] if bentry.get("role_table") else None
            artifact = adapter.load_board(
                ws_root / source_rel,
                board_id=board_id,
                catalog=catalog,
                role_table=role_path,
                family=str(bentry.get("family") or board_id),
                revision=str(bentry.get("revision") or "rev1"),
                role=str(bentry.get("role") or "daughter"),
                selected_connectors=selected,
                trace_fn=trace_pin_for_artifact,
                **options,
            )
            if cache is not None:
                cache.put(cache_key, artifact)
            cache_misses.append(board_id)

        artifacts.append(artifact)
        artifact_ids[board_id] = artifact.artifact_id

    harnesses: list[HarnessTopologyV2] = []
    for rel_h in manifest.get("harnesses", ()):
        hpath = ws_root / rel_h
        hdata = strict_json_object(hpath.read_bytes(), str(hpath))
        harnesses.append(parse_harness_topology(hdata, str(hpath)))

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
