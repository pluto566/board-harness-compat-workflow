"""Bench continuity receipt validation, import, and aggregate status reporting."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..contracts import (
    SCHEMA_CANDIDATE_WIRING_V2,
    SCHEMA_HARNESS_INVENTORY_V2,
    CandidateWiringV2,
    ConductorV2,
    ContinuityMeasurement,
    HarnessEndV2,
    HarnessTopologyV2,
    TerminalRef,
    WorkspaceEvidenceV2,
)
from ..io_utils import ConfirmationRequiredV2, is_exact_int, require, strict_json_object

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
    ends_raw = topo_raw.get("ends")
    conds_raw = topo_raw.get("conductors")
    require(
        isinstance(ends_raw, list) and isinstance(conds_raw, list),
        "CANDIDATE_SCHEMA",
        f"{source}#topology",
        "topology 需要 ends 与 conductors 数组",
    )
    try:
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
            )
            for c in conds_raw
        )
        return HarnessTopologyV2(
            harness_id=expected_harness_id,
            ends=ends,
            conductors=conductors,
            source=str(topo_raw.get("source") or orig.source or source),
            continuity_tier="unmeasured",
            stock_qty=orig.stock_qty,
            unit_cost_cents=orig.unit_cost_cents,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfirmationRequiredV2("CANDIDATE_SCHEMA", f"{source}#topology", str(exc)) from exc


def apply_candidate_to_workspace(
    workspace: WorkspaceEvidenceV2,
    candidate: Mapping[str, Any] | Path | CandidateWiringV2,
    *,
    source: str = "candidate_wiring",
) -> WorkspaceEvidenceV2:
    """Apply a `candidate-wiring/2` topology onto a workspace, resetting continuity_tier to unmeasured."""
    if isinstance(candidate, Path):
        source = str(candidate)
        data = strict_json_object(candidate.read_bytes(), source)
    elif isinstance(candidate, CandidateWiringV2):
        data = candidate.to_dict()
    else:
        data = dict(candidate)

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
    updated_inventory = tuple(rebuilt if h.harness_id == harness_id else h for h in workspace.inventory)
    kept_measurements = tuple(m for m in workspace.continuity_measurements if m.harness_id != harness_id)
    return WorkspaceEvidenceV2(
        snapshot_id=workspace.snapshot_id,
        source=workspace.source,
        boards=workspace.boards,
        connectors=workspace.connectors,
        inventory=updated_inventory,
        protected_signals=workspace.protected_signals,
        scope=workspace.scope,
        continuity_measurements=kept_measurements,
        evidence_tier=workspace.evidence_tier,
        trust_verified=workspace.trust_verified,
    )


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
    candidate: Mapping[str, Any] | Path | CandidateWiringV2 | None = None,
) -> WorkspaceEvidenceV2:
    """Validate and apply a bench continuity receipt, upgrading continuity_tier honestly."""
    if candidate is not None:
        workspace = apply_candidate_to_workspace(workspace, candidate)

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
