"""Bench continuity receipt validation, import, and aggregate status reporting."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..contracts import (
    ContinuityMeasurement,
    HarnessTopologyV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import is_exact_int, require, strict_json_object

SCHEMA_CONTINUITY_RECEIPT = "continuity-receipt/1"


def _conductor_declared_links(harness: HarnessTopologyV2) -> dict[frozenset[tuple[str, str]], str]:
    """Map every unordered pair of active terminals on the same conductor to its conductor_id."""
    links: dict[frozenset[tuple[str, str]], str] = {}
    for cond in harness.conductors:
        active = [(t.end_id, t.cavity_id) for t in cond.terminals if not t.parked]
        for i in range(len(active)):
            for j in range(i + 1, len(active)):
                links[frozenset((active[i], active[j]))] = cond.conductor_id
    return links


def import_continuity_receipt(
    workspace: WorkspaceEvidenceV2,
    receipt: Mapping[str, Any] | Path,
    *,
    source: str = "continuity_receipt",
) -> WorkspaceEvidenceV2:
    """Validate and apply a bench continuity receipt, upgrading continuity_tier honestly."""
    if isinstance(receipt, Path):
        source = str(receipt)
        data = strict_json_object(receipt.read_bytes(), source)
    else:
        data = dict(receipt)

    require(
        data.get("schema") == SCHEMA_CONTINUITY_RECEIPT,
        "RECEIPT_SCHEMA",
        f"{source}#schema",
        f"需要 {SCHEMA_CONTINUITY_RECEIPT}",
    )
    harness_id = str(data.get("harness_id") or "")
    inv_map = workspace.inventory_map()
    require(harness_id in inv_map, "UNKNOWN_INVENTORY", f"{source}#harness_id", f"工作区不存在线束 {harness_id!r}")
    harness = inv_map[harness_id]

    measurement_id = str(data.get("measurement_id") or "")
    measured_at = str(data.get("measured_at") or "")
    operator = str(data.get("operator") or "")
    instrument = str(data.get("instrument") or "")
    max_res = data.get("max_resistance_mohm", 2000)
    require(bool(measurement_id) and bool(measured_at) and bool(operator) and bool(instrument),
            "RECEIPT_SCHEMA", source, "缺少 measurement_id / measured_at / operator / instrument")
    require(is_exact_int(max_res) and max_res >= 0, "RECEIPT_SCHEMA", f"{source}#max_resistance_mohm", "最大阻值需为非负整数 mOhm")

    raw_pairs = data.get("pairs")
    require(isinstance(raw_pairs, list) and bool(raw_pairs), "RECEIPT_SCHEMA", f"{source}#pairs", "需要非空 pairs 实测列表")

    declared_links = _conductor_declared_links(harness)
    measured_pairs: list[tuple[str, str, str, str, int | None]] = []
    verified_links: set[frozenset[tuple[str, str]]] = set()
    open_faults: list[str] = []
    short_faults: list[str] = []

    for idx, entry in enumerate(raw_pairs):
        loc = f"{source}#pairs[{idx}]"
        require(isinstance(entry, dict), "RECEIPT_SCHEMA", loc, "实测项需为对象")
        end_a = str(entry.get("end_a") or "")
        cav_a = str(entry.get("cavity_a") or "")
        end_b = str(entry.get("end_b") or "")
        cav_b = str(entry.get("cavity_b") or "")
        passed_raw = entry.get("passed")
        res_mohm = entry.get("resistance_mohm")
        require(bool(end_a) and bool(cav_a) and bool(end_b) and bool(cav_b) and isinstance(passed_raw, bool),
                "RECEIPT_SCHEMA", loc, "缺少端别/孔号或布尔 passed 判定")
        if res_mohm is not None:
            require(is_exact_int(res_mohm) and res_mohm >= 0, "RECEIPT_SCHEMA", f"{loc}.resistance_mohm", "阻值需为非负整数 mOhm")

        link_key = frozenset(((end_a, cav_a), (end_b, cav_b)))
        label = f"{end_a}.{cav_a}↔{end_b}.{cav_b}"
        is_declared = link_key in declared_links
        if is_declared:
            if not passed_raw:
                open_faults.append(f"{label}（实测断路）")
            elif res_mohm is not None and res_mohm > max_res:
                open_faults.append(f"{label}（接触电阻 {res_mohm} mΩ > 阈值 {max_res} mΩ）")
            else:
                verified_links.add(link_key)
        else:
            if passed_raw:
                short_faults.append(f"{label}（未声明短路导通）")
        measured_pairs.append((end_a, cav_a, end_b, cav_b, res_mohm))

    all_passed = not open_faults and not short_faults
    if not all_passed:
        new_tier = "failed"
    elif declared_links and verified_links == set(declared_links):
        new_tier = "measured"
    elif verified_links:
        new_tier = "partial"
    else:
        new_tier = harness.continuity_tier

    measurement = ContinuityMeasurement(
        measurement_id=measurement_id,
        harness_id=harness_id,
        measured_at=measured_at,
        operator=operator,
        instrument=instrument,
        pairs=tuple(measured_pairs),
        all_passed=all_passed,
        open_faults=tuple(open_faults),
        short_faults=tuple(short_faults),
        source=source,
    )
    updated_inventory = tuple(
        HarnessTopologyV2(
            harness_id=h.harness_id,
            ends=h.ends,
            conductors=h.conductors,
            source=h.source,
            continuity_tier=new_tier if h.harness_id == harness_id else h.continuity_tier,
            stock_qty=h.stock_qty,
            unit_cost_cents=h.unit_cost_cents,
        )
        for h in workspace.inventory
    )
    return WorkspaceEvidenceV2(
        snapshot_id=workspace.snapshot_id,
        source=workspace.source,
        boards=workspace.boards,
        connectors=workspace.connectors,
        inventory=updated_inventory,
        protected_signals=workspace.protected_signals,
        scope=workspace.scope,
        continuity_measurements=(*workspace.continuity_measurements, measurement),
        evidence_tier=workspace.evidence_tier,
        trust_verified=workspace.trust_verified,
    )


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
