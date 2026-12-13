"""Bench continuity receipt validation, import, and aggregate status reporting."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..contracts import (
    SCHEMA_CANDIDATE_WIRING_V2,
    SCHEMA_HARNESS_INVENTORY_V2,
    CandidateWiringV2,
    ContinuityMeasurement,
    HarnessTopologyV2,
    WorkspaceEvidenceV2,
    SolveResultV2,
)
from ..io_utils import ConfirmationRequiredV2, is_exact_int, manifest_id, require, strict_json_object

SCHEMA_CONTINUITY_RECEIPT = "continuity-receipt/1"


def _build_topology_from_dict(
    topo_raw: Any,
    *,
    expected_harness_id: str,
    orig: HarnessTopologyV2,
    source: str,
) -> HarnessTopologyV2:
    require(isinstance(topo_raw, Mapping), "CANDIDATE_SCHEMA", f"{source}#topology", "缺少 topology 对象")
    if "schema" in topo_raw:
        require(
            topo_raw.get("schema") == SCHEMA_HARNESS_INVENTORY_V2,
            "CANDIDATE_SCHEMA",
            f"{source}#topology.schema",
            f"需要 {SCHEMA_HARNESS_INVENTORY_V2}",
        )
    topo_hid = str(topo_raw.get("harness_id") or "")
    require(
        topo_hid == expected_harness_id,
        "CANDIDATE_SCHEMA",
        f"{source}#topology.harness_id",
        f"拓扑 harness_id {topo_hid!r} 与候选线束 {expected_harness_id!r} 不一致",
    )
    from .workspace import parse_harness_topology

    try:
        parsed = parse_harness_topology({"schema": SCHEMA_HARNESS_INVENTORY_V2, **topo_raw}, source)
        return replace(parsed, continuity_tier="unmeasured", stock_qty=orig.stock_qty, unit_cost_cents=orig.unit_cost_cents)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ConfirmationRequiredV2("CANDIDATE_SCHEMA", f"{source}#topology", str(exc)) from exc


def topology_digest(harness: HarnessTopologyV2) -> str:
    """Bind readings to the actual ends, conductors, cavities and constraints, independent of stock metadata."""
    return manifest_id({"harness_id": harness.harness_id, "ends": [e.to_dict() for e in harness.ends],
                        "conductors": [c.to_dict() for c in harness.conductors]})


def receipt_identity(workspace: WorkspaceEvidenceV2, harness: HarnessTopologyV2, order_id: str) -> dict[str, str]:
    fields = dict(snapshot_id=workspace.snapshot_id, order_id=order_id, harness_id=harness.harness_id,
                  topology_sha256=topology_digest(harness))
    return {**fields, "binding_sha256": manifest_id(fields)}


def _candidate_data(candidate: Mapping[str, Any] | Path | CandidateWiringV2) -> dict[str, Any]:
    if isinstance(candidate, Path):
        return strict_json_object(candidate.read_bytes(), str(candidate))
    return candidate.to_dict() if isinstance(candidate, CandidateWiringV2) else dict(candidate)


def apply_candidate_to_workspace(
    workspace: WorkspaceEvidenceV2,
    candidate: Mapping[str, Any] | Path | CandidateWiringV2,
    *,
    source: str = "candidate_wiring",
) -> WorkspaceEvidenceV2:
    """Apply a `candidate-wiring/2` topology onto a workspace, resetting continuity_tier to unmeasured."""
    data = _candidate_data(candidate)
    if isinstance(candidate, Path):
        source = str(candidate)

    require(
        data.get("schema") == SCHEMA_CANDIDATE_WIRING_V2,
        "CANDIDATE_SCHEMA",
        f"{source}#schema",
        f"需要 {SCHEMA_CANDIDATE_WIRING_V2}",
    )
    cand_snap = str(data.get("snapshot_id") or "")
    require(
        cand_snap == workspace.snapshot_id,
        "SNAPSHOT_MISMATCH",
        f"{source}#snapshot_id",
        f"候选线序快照 {cand_snap!r} 与当前工作区快照 {workspace.snapshot_id!r} 不一致",
    )
    harness_id = str(data.get("harness_id") or "")
    inv_map = workspace.inventory_map()
    require(
        harness_id in inv_map,
        "UNKNOWN_INVENTORY",
        f"{source}#harness_id",
        f"工作区不存在线束 {harness_id!r}",
    )

    rebuilt = _build_topology_from_dict(
        data.get("topology"),
        expected_harness_id=harness_id,
        orig=inv_map[harness_id],
        source=source,
    )
    if topology_digest(rebuilt) == topology_digest(inv_map[harness_id]):
        return workspace
    updated_inventory = tuple(rebuilt if h.harness_id == harness_id else h for h in workspace.inventory)
    kept_measurements = tuple(m for m in workspace.continuity_measurements if m.harness_id != harness_id)
    return replace(workspace, inventory=updated_inventory, continuity_measurements=kept_measurements)


def _conductor_declared_links(harness: HarnessTopologyV2) -> dict[frozenset[tuple[str, str]], str]:
    """Map every unordered pair of active terminals on the same conductor to its conductor_id."""
    links: dict[frozenset[tuple[str, str]], str] = {}
    for cond in harness.conductors:
        active = [(t.end_id, t.cavity_id) for t in cond.terminals if not t.parked]
        for i in range(len(active)):
            for j in range(i + 1, len(active)):
                links[frozenset((active[i], active[j]))] = cond.conductor_id
    return links


def topology_continuity_status(workspace: WorkspaceEvidenceV2, topology: HarnessTopologyV2) -> str:
    digest = topology_digest(topology)
    record = next((m for m in reversed(workspace.continuity_measurements)
                   if m.harness_id == topology.harness_id and m.snapshot_id == workspace.snapshot_id
                   and m.topology_sha256 == digest), None)
    if record:
        if record.open_faults or record.short_faults:
            return "failed"
        if record.all_passed and record.verified_pairs == record.expected_pairs > 0:
            return "measured"
        return "partial"
    original = workspace.inventory_map().get(topology.harness_id)
    if original is None or topology_digest(original) != digest:
        return "unmeasured"
    return workspace_continuity_status(workspace, topology.harness_id)


def _fault_list(data: Mapping[str, Any], name: str, source: str) -> list[str]:
    raw = data.get(name, [])
    require(isinstance(raw, list) and all(isinstance(x, str) and x.strip() for x in raw),
            "RECEIPT_SCHEMA", f"{source}#{name}", "故障清单必须是非空文本组成的数组")
    return list(raw)


def _check_pairs(raw_pairs, declared_links, max_res, source, open_faults, short_faults):
    measured_pairs, verified = [], set()
    seen = set()
    for idx, entry in enumerate(raw_pairs):
        loc = f"{source}#pairs[{idx}]"
        require(isinstance(entry, dict), "RECEIPT_SCHEMA", loc, "实测项需为对象")
        ea, ca, eb, cb = (str(entry.get(k) or "") for k in ("end_a", "cavity_a", "end_b", "cavity_b"))
        passed, res = entry.get("passed"), entry.get("resistance_mohm")
        require(all((ea, ca, eb, cb)) and isinstance(passed, bool),
                "RECEIPT_SCHEMA", loc, "缺少端别/孔号或布尔 passed 判定")
        require(res is None or (is_exact_int(res) and res >= 0),
                "RECEIPT_SCHEMA", loc, "阻值需为非负整数 mΩ")
        key = frozenset(((ea, ca), (eb, cb)))
        label = f"{ea}.{ca}↔{eb}.{cb}"
        require(len(key) == 2 and key not in seen, "RECEIPT_SCHEMA", loc, f"{label} 测点相同或重复")
        seen.add(key)
        if key not in declared_links:
            if passed or (res is not None and res <= max_res):
                short_faults.append(f"{label}（未声明短路导通）")
        elif entry.get("conductor_id", declared_links[key]) != declared_links[key]:
            open_faults.append(f"{label}（导线编号与线序不符）")
        elif res is not None and res > max_res:
            open_faults.append(f"{label}（接触电阻 {res} mΩ > 阈值 {max_res} mΩ）")
        elif not passed:
            open_faults.append(f"{label}（实测断路）")
        elif res is not None:
            verified.add(key)
        measured_pairs.append((ea, ca, eb, cb, res))
    return tuple(measured_pairs), len(verified)


def import_continuity_receipt(
    workspace: WorkspaceEvidenceV2,
    receipt: Mapping[str, Any] | Path,
    *,
    source: str = "continuity_receipt",
    candidate: Mapping[str, Any] | Path | CandidateWiringV2 | None = None,
    expected_order_id: str | None = None,
) -> WorkspaceEvidenceV2:
    """Recompute every declared pair. Incomplete or unbound receipts never establish measured status."""
    if isinstance(receipt, Path):
        source = str(receipt)
        data = strict_json_object(receipt.read_bytes(), source)
    else:
        data = dict(receipt)
    require(data.get("schema") == SCHEMA_CONTINUITY_RECEIPT, "RECEIPT_SCHEMA", source, "回执格式错误")
    hid = data.get("harness_id")
    require(isinstance(hid, str) and hid in workspace.inventory_map(), "UNKNOWN_INVENTORY", source, "线束不存在")
    if candidate is not None:
        cand = _candidate_data(candidate)
        workspace = apply_candidate_to_workspace(workspace, cand)
        require(hid == cand.get("harness_id"), "HARNESS_MISMATCH", source, "候选与回执的线束不同")
        require(not expected_order_id or expected_order_id == cand.get("source_order_id"),
                "ORDER_MISMATCH", source, "候选线序与指定工单不同")
        expected_order_id = cand.get("source_order_id")
        require(bool(expected_order_id), "ORDER_MISMATCH", source, "候选缺少来源工单")
    harness = workspace.get_harness(hid)
    require("snapshot_id" not in data or data["snapshot_id"] == workspace.snapshot_id,
            "SNAPSHOT_MISMATCH", source, "通断回执与当前工作区快照不同")
    order_id = data.get("order_id", "")
    require(isinstance(order_id, str) and (not expected_order_id or not order_id or order_id == expected_order_id),
            "ORDER_MISMATCH", source, "通断回执与工单不同")
    identity = receipt_identity(workspace, harness, order_id)
    bound = bool(order_id.strip()) and all(data.get(k) == v for k, v in identity.items())
    for key in ("measurement_id", "measured_at", "operator", "instrument"):
        require(isinstance(data.get(key), str) and bool(data[key].strip()), "RECEIPT_SCHEMA", source, f"缺少 {key}")
    max_res = data.get("max_resistance_mohm", 500)
    require(is_exact_int(max_res) and max_res >= 0, "RECEIPT_SCHEMA", source, "最大阻值需为非负整数 mΩ")
    raw_pairs = data.get("pairs")
    require(isinstance(raw_pairs, list) and bool(raw_pairs), "RECEIPT_SCHEMA", source, "需要非空 pairs 列表")
    require("all_passed" not in data or isinstance(data["all_passed"], bool),
            "RECEIPT_SCHEMA", source, "all_passed 必须是布尔值")
    opens, shorts = _fault_list(data, "open_faults", source), _fault_list(data, "short_faults", source)
    declared = _conductor_declared_links(harness)
    pairs, count = _check_pairs(raw_pairs, declared, max_res, source, opens, shorts)
    if data.get("all_passed") is False and not (opens or shorts):
        opens.append("回执明确标记为未通过")
    if any(k in data and data[k] != identity[k] for k in ("topology_sha256", "binding_sha256")):
        opens.append("回执绑定的工单或拓扑摘要不一致")
    complete = bound and bool(declared) and count == len(declared)
    if harness.continuity_tier == "failed":
        previous = next((m for m in reversed(workspace.continuity_measurements) if m.harness_id == hid), None)
        if previous and (not complete or previous.short_faults):
            # A repeat of the intended connections alone cannot disprove an unintended short.
            opens.extend(previous.open_faults if not complete else ())
            shorts.extend(previous.short_faults)
        if not complete and not (opens or shorts):
            opens.append("此前实测失败，尚未完成全量复测")
    tier = "failed" if opens or shorts else ("measured" if complete else "partial")
    measurement = ContinuityMeasurement(
        measurement_id=data["measurement_id"], harness_id=hid, measured_at=data["measured_at"],
        operator=data["operator"], instrument=data["instrument"], pairs=pairs,
        all_passed=tier == "measured", open_faults=tuple(dict.fromkeys(opens)), short_faults=tuple(dict.fromkeys(shorts)),
        snapshot_id=workspace.snapshot_id, order_id=order_id, topology_sha256=identity["topology_sha256"],
        max_resistance_mohm=max_res, verified_pairs=count, expected_pairs=len(declared), source=source,
        raw_receipt=json.dumps(data, ensure_ascii=False, allow_nan=False),
    )
    inventory = tuple(replace(h, continuity_tier=tier) if h.harness_id == hid else h for h in workspace.inventory)
    return replace(workspace, inventory=inventory, continuity_measurements=(*workspace.continuity_measurements, measurement))


def receipt_record_fields(measurement: ContinuityMeasurement) -> dict[str, Any]:
    raw = strict_json_object(measurement.raw_receipt, measurement.source)
    return {"schema": "continuity-import/1", "receipt": raw, "receipt_sha256": manifest_id(raw),
            "verified_pairs": measurement.verified_pairs, "expected_pairs": measurement.expected_pairs}


def replay_continuity_record(workspace: WorkspaceEvidenceV2, result: SolveResultV2,
                             path: str | None) -> WorkspaceEvidenceV2:
    """Recalculate from raw readings on this run's candidate. Never trust a saved verdict or inventory."""
    if not path:
        return workspace
    record = strict_json_object(Path(path).read_bytes(), str(path))
    raw = record.get("receipt")
    require(record.get("schema") == "continuity-import/1" and isinstance(raw, dict)
            and manifest_id(raw) == record.get("receipt_sha256"),
            "RECEIPT_RECORD", str(path), "缺少通断原始回执或其摘要不匹配")
    primary = result.primary_solution
    require(primary is not None and raw.get("order_id") == result.order_id,
            "ORDER_MISMATCH", str(path), "当前没有与回执匹配的工单及候选线序")
    updated = import_continuity_receipt(workspace, raw, source=str(path), candidate=primary.candidate,
                                        expected_order_id=result.order_id)
    # Keep the original design inventory for before/after comparisons.
    return replace(workspace, continuity_measurements=(*workspace.continuity_measurements,
                                                        updated.continuity_measurements[-1]))


def workspace_continuity_status(workspace: WorkspaceEvidenceV2, harness_id: str | None = None) -> str:
    """Return aggregate continuity tier: 'failed' | 'measured' | 'partial' | 'unmeasured'."""
    targets = [workspace.get_harness(harness_id)] if harness_id else list(workspace.inventory)
    if not targets:
        return "unmeasured"
    tiers = {h.continuity_tier for h in targets}
    if "failed" in tiers:
        return "failed"
    if tiers == {"measured"} or tiers == {"lab_measured"}:
        return "measured"
    if tiers & {"measured", "lab_measured", "partial"}:
        return "partial"
    return "unmeasured"
