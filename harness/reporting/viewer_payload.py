"""Viewer payload assembly, signal classification, and continuity status computation."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..contracts import (
    BoardPinV2, ConnectorSpec, ContinuityMeasurement, HarnessTopologyV2,
    HazardAssessment, MatrixCellV2, RecheckProofV2, SolveResultV2,
    WorkOrderV2, WorkspaceEvidenceV2,
)
from ..evidence.continuity import _conductor_declared_links, topology_continuity_status, topology_digest
from .matrix_report import collect_matrix_cells
from .sop_planner import format_mv_as_v, format_um_as_mm, resolve_connector_views

SIGNAL_PALETTE: dict[str, dict[str, str]] = {
    "PWR_HV": {"stroke": "#b91c1c", "fill": "#fee2e2", "text": "#991b1b", "label": "PWR (HV)"},
    "PWR": {"stroke": "#dc2626", "fill": "#fee2e2", "text": "#991b1b", "label": "PWR"},
    "GND": {"stroke": "#1e293b", "fill": "#e2e8f0", "text": "#0f172a", "label": "GND"},
    "UART_TX": {"stroke": "#2563eb", "fill": "#dbeafe", "text": "#1d4ed8", "label": "UART TX"},
    "UART_RX": {"stroke": "#0d9488", "fill": "#ccfbf1", "text": "#0f766e", "label": "UART RX"},
    "SPI": {"stroke": "#059669", "fill": "#d1fae5", "text": "#047857", "label": "SPI"},
    "I2C": {"stroke": "#0284c7", "fill": "#e0f2fe", "text": "#0369a1", "label": "I2C"},
    "CAN_DIFF": {"stroke": "#ea580c", "fill": "#ffedd5", "text": "#c2410c", "label": "CAN / DIFF"},
    "DIFF_ALT": {"stroke": "#7c3aed", "fill": "#ede9fe", "text": "#6d28d9", "label": "DIFF"},
    "SHIELD": {"stroke": "#64748b", "fill": "#f1f5f9", "text": "#475569", "label": "SHIELD"},
    "NC": {"stroke": "#94a3b8", "fill": "#ffffff", "text": "#94a3b8", "label": "NC"},
    "OTHER": {"stroke": "#475569", "fill": "#f1f5f9", "text": "#334155", "label": "SIGNAL"},
}


def classify_signal_style(pin: BoardPinV2 | None, signal_hint: str = "") -> str:
    """Map electrical attributes or wire signal hint to deterministic visual style key."""
    if pin is not None:
        e = pin.electrical
        proto, role, sig = e.protocol.upper(), e.role.lower(), e.signal_name.upper()
        if proto == "PWR" or sig.startswith(("PWR", "VBUS", "VCC")):
            return "PWR_HV" if (e.voltage_nom_mv is not None and e.voltage_nom_mv >= 12000) else "PWR"
        if proto == "GND" or role == "gnd" or sig.startswith("GND"):
            return "GND"
        if proto == "NC" or role == "nc" or sig == "NC":
            return "NC"
        if proto == "SHIELD" or role == "shield" or "SHIELD" in sig:
            return "SHIELD"
        if proto in ("CAN", "RS485") or e.diff_pair_id:
            if proto == "RS485" or (e.diff_pair_id and "USB" in e.diff_pair_id.upper()):
                return "DIFF_ALT"
            return "CAN_DIFF"
        if proto in ("SPI", "I2C"):
            return proto
        if proto == "UART":
            return "UART_TX" if ("tx" in role or "TX" in sig) else "UART_RX"
        return "OTHER"

    hint = signal_hint.upper()
    if not hint:
        return "OTHER"
    if "24V" in hint or "12V" in hint:
        return "PWR_HV"
    if any(tok in hint for tok in ("PWR", "VCC", "3V3", "5V")):
        return "PWR"
    if "GND" in hint:
        return "GND"
    if "SHIELD" in hint:
        return "SHIELD"
    if any(tok in hint for tok in ("CAN", "DIFF", "485")):
        return "CAN_DIFF"
    if "SPI" in hint:
        return "SPI"
    if "I2C" in hint:
        return "I2C"
    if "TX" in hint:
        return "UART_TX"
    if "RX" in hint:
        return "UART_RX"
    return "NC" if hint == "NC" else "OTHER"


def compute_continuity_status(
    workspace: WorkspaceEvidenceV2,
    harness_id: str,
    topology: HarnessTopologyV2 | None,
    *,
    _digest: str | None = None,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Use only the last receipt for this exact wiring, never merge unrelated readings."""
    if topology is None:
        return "unmeasured", {}
    if not workspace.continuity_measurements:
        return topology_continuity_status(workspace, topology), {}
    digest = _digest if _digest is not None else topology_digest(topology)
    tier = topology_continuity_status(workspace, topology)
    last = next((m for m in reversed(workspace.continuity_measurements)
                 if m.harness_id == harness_id and m.snapshot_id == workspace.snapshot_id
                 and m.topology_sha256 == digest), None)
    if not last:
        return tier, {}
    readings = {}
    declared = _conductor_declared_links(topology)
    verified = set()
    for ea, ca, eb, cb, mohm in last.pairs:
        key = frozenset(((ea, ca), (eb, cb)))
        if key not in declared:
            continue
        if mohm is not None and last.max_resistance_mohm is not None and mohm <= last.max_resistance_mohm:
            verified.add(key)
        rec = {
            "measurement_id": last.measurement_id, "measured_at": last.measured_at,
            "operator": last.operator, "instrument": last.instrument,
            "resistance_mohm": mohm, "all_passed": last.all_passed,
        }
        readings[f"{ea}:{ca}->{eb}:{cb}"] = readings[f"{eb}:{cb}->{ea}:{ca}"] = rec
    if tier == "failed" or last.open_faults or last.short_faults:
        return "failed", readings
    if declared and verified == set(declared) and last.all_passed:
        return "measured", readings
    return "partial", readings


def continuity_summary(workspace, order, result) -> dict[str, Any]:
    primary = result.primary_solution
    hid = primary.harness_id if primary else next(iter(order.candidate_harnesses), None)
    if not hid and workspace.inventory:
        hid = workspace.inventory[0].harness_id
    before = workspace.inventory_map().get(hid)
    after = primary.candidate.topology if primary else before
    out = {}
    digest_cache: dict[int, str] = {}
    for label, topo in (("before", before), ("after", after)):
        if topo is not None:
            tid = id(topo)
            digest = digest_cache.get(tid)
            if digest is None:
                digest = topology_digest(topo)
                digest_cache[tid] = digest
        else:
            digest = None
        status, _ = compute_continuity_status(workspace, hid, topo, _digest=digest)
        m = next((x for x in reversed(workspace.continuity_measurements)
                  if x.harness_id == hid and x.snapshot_id == workspace.snapshot_id
                  and x.topology_sha256 == digest), None) if workspace.continuity_measurements else None
        out[f"{label}_continuity_status"] = status
        out[f"{label}_continuity_coverage"] = {
            "verified": m.verified_pairs if m else 0,
            "expected": len(_conductor_declared_links(topo)) if topo else 0,
            "topology_sha256": digest,
        }
    return {**out, "continuity_status": out["after_continuity_status"]}


def _serialize_pin(pin: BoardPinV2, spec: ConnectorSpec | None) -> dict[str, Any]:
    e = pin.electrical
    cav_spec = spec.cavity_by_id(pin.cavity_id) if spec else None
    style_key = classify_signal_style(pin)
    palette = SIGNAL_PALETTE[style_key]
    return {
        "board_id": pin.board_id, "connector_ref": pin.connector_ref,
        "cavity_id": pin.cavity_id, "pad_id": pin.pad_id,
        "net_name": pin.net_name, "signal_name": e.signal_name or pin.net_name,
        "bus_group": e.bus_group, "protocol": e.protocol, "role": e.role, "direction": e.direction,
        "voltage_nom_mv": e.voltage_nom_mv, "voltage_min_mv": e.voltage_min_mv,
        "voltage_max_mv": e.voltage_max_mv, "max_tolerant_mv": e.max_tolerant_mv,
        "voltage_text": format_mv_as_v(e.voltage_nom_mv), "current_ma": e.current_ma,
        "isolation_domain": e.isolation_domain, "diff_pair_id": e.diff_pair_id,
        "active_low": e.active_low, "pull_type": e.pull_type,
        "device_pins": list(pin.device_pins), "pin_names": list(pin.pin_names),
        "series_components": list(pin.series_components), "sources": dict(pin.sources),
        "style_key": style_key, "color": palette["stroke"],
        "bg_color": palette["fill"], "text_color": palette["text"],
        "cavity_rated_ma": cav_spec.rated_current_ma if cav_spec else None,
        "cavity_awg_range": f"{cav_spec.min_awg}..{cav_spec.max_awg} AWG" if cav_spec else None,
        "max_crimps": cav_spec.max_crimps if cav_spec else None,
    }


def _serialize_connector_spec(spec: ConnectorSpec | None, fallback_part: str, fallback_circuits: int) -> dict[str, Any]:
    if spec is None:
        circuits = max(1, fallback_circuits)
        order = [str(i) for i in range(1, circuits + 1)]
        rev = list(reversed(order))
        views = {
            "mating_face": {"face": "mating_face", "label": "插合面 (Mating Face)", "grid": [order], "order": order, "mirrored": False, "key_orientation": "unknown", "reference_edge": "left", "source": "fallback", "derived": True},
            "wire_side": {"face": "wire_side", "label": "导线进入面 / 线侧 (Wire Side)", "grid": [rev], "order": rev, "mirrored": True, "key_orientation": "unknown (mirrored)", "reference_edge": "left", "source": "fallback_mirror", "derived": True},
            "mounting_surface": {"face": "mounting_surface", "label": "PCB 安装面 (Mounting Surface)", "grid": [order], "order": order, "mirrored": False, "key_orientation": "unknown", "reference_edge": "left", "source": "fallback", "derived": True},
            "solder_side": {"face": "solder_side", "label": "PCB 焊接面 (Solder Side)", "grid": [rev], "order": rev, "mirrored": True, "key_orientation": "unknown (mirrored)", "reference_edge": "left", "source": "fallback_mirror", "derived": True},
        }
        return {
            "part_number": fallback_part, "manufacturer": "Unknown", "series": "-",
            "pitch_text": "-", "rows": 1, "circuits": circuits,
            "keying_code": "-", "key_feature": "unknown", "polarized": False,
            "symmetric_ambiguous": False, "rated_current_ma": None, "rated_voltage_text": "-",
            "terminal_parts": [], "lcsc_part": None, "citations": [], "views": views,
        }
    return {
        "part_number": spec.part_number, "manufacturer": spec.manufacturer, "series": spec.series,
        "pitch_text": format_um_as_mm(spec.pitch_um), "rows": spec.rows, "circuits": spec.circuits,
        "keying_code": spec.keying.keying_code, "key_feature": spec.keying.key_feature,
        "polarized": spec.keying.polarized, "symmetric_ambiguous": spec.keying.symmetric_ambiguous,
        "rated_current_ma": spec.rated_current_ma, "rated_voltage_text": format_mv_as_v(spec.rated_voltage_mv),
        "terminal_parts": list(spec.terminal_parts), "lcsc_part": spec.lcsc_part,
        "citations": list(spec.citations), "views": resolve_connector_views(spec),
    }


def _serialize_topology(topo: HarnessTopologyV2 | None) -> dict[str, Any] | None:
    if topo is None:
        return None
    return {
        "harness_id": topo.harness_id, "source": topo.source, "continuity_tier": topo.continuity_tier,
        "ends": [
            {
                "end_id": e.end_id, "housing_part": e.housing_part, "keying_code": e.keying_code,
                "board_slot": e.board_slot, "connector_ref": e.connector_ref, "circuits": e.circuits, "notes": e.notes,
            }
            for e in topo.ends
        ],
        "conductors": [
            {
                "conductor_id": c.conductor_id, "awg": c.awg, "rated_current_ma": c.rated_current_ma,
                "length_mm": c.length_mm, "twisted_pair_group": c.twisted_pair_group,
                "shield_of": c.shield_of, "repin_cost_weight": c.repin_cost_weight,
                "wire_color": c.wire_color, "signal_hint": c.signal_hint,
                "is_branch": c.is_branch, "is_floating": c.is_floating,
                "terminals": [
                    {"end_id": t.end_id, "cavity_id": t.cavity_id, "connector_ref": t.connector_ref,
                     "crimp_part": t.crimp_part, "parked": t.parked}
                    for t in c.terminals
                ],
            }
            for c in sorted(topo.conductors, key=lambda item: item.conductor_id)
        ],
    }


def build_viewer_payload(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
) -> dict[str, Any]:
    """Assemble deterministic JSON payload consumed by both static SVG renderer and browser JS."""
    catalog = workspace.connector_catalog_map()
    inv = workspace.inventory_map()
    primary = solve_result.primary_solution

    active_hid = (
        primary.harness_id
        if primary is not None
        else (
            order.candidate_harnesses[0]
            if order.candidate_harnesses
            else (workspace.inventory[0].harness_id if workspace.inventory else "UNKNOWN")
        )
    )
    before_topo = inv.get(active_hid)
    after_topo = primary.candidate.topology if primary is not None else before_topo
    continuity_status, pair_readings = compute_continuity_status(workspace, active_hid, after_topo or before_topo)

    # Boards & connectors
    boards_data: dict[str, Any] = {}
    for board in workspace.boards:
        conns_data: dict[str, Any] = {}
        for conn in board.connectors:
            spec = catalog.get(conn.part_number)
            conns_data[conn.connector_ref] = {
                "connector_ref": conn.connector_ref, "part_number": conn.part_number,
                "footprint_name": conn.footprint_name, "layer": conn.layer,
                "rotation_deg": conn.rotation_deg, "geometry_verified": conn.geometry_verified,
                "evidence_tier": conn.evidence_tier, "source": conn.source,
                "spec": _serialize_connector_spec(spec, conn.part_number, len(conn.pins)),
                "pins": {p.cavity_id: _serialize_pin(p, spec) for p in conn.pins},
            }
        boards_data[board.board_id] = {
            "board_id": board.board_id, "family": board.family, "revision": board.revision,
            "role": board.role, "source_adapter": board.source_adapter,
            "evidence_tier": board.evidence_tier, "connectors": conns_data,
        }

    # Connector specs for harness housings
    housing_specs: dict[str, Any] = {}
    ref_topo = after_topo or before_topo
    if ref_topo is not None:
        for end in ref_topo.ends:
            if end.housing_part not in housing_specs:
                spec = catalog.get(end.housing_part)
                housing_specs[end.housing_part] = _serialize_connector_spec(spec, end.housing_part, end.circuits or 4)
    for part_no, spec in catalog.items():
        if part_no not in housing_specs:
            housing_specs[part_no] = _serialize_connector_spec(spec, part_no, spec.circuits)

    # Locks per end
    locks_by_end: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for lock in order.locks:
        eid = lock.end_id or "*"
        bucket = locks_by_end.setdefault(eid, {"physical": [], "empty": [], "visual": [], "signal": []})
        if lock.kind == "physical":
            for cav in lock.cavities:
                bucket["physical"].append({"cavity": cav, "source": lock.source, "quote": lock.quote or ""})
        elif lock.kind == "empty":
            for cav in lock.cavities:
                bucket["empty"].append({"cavity": cav, "source": lock.source, "quote": lock.quote or ""})
        elif lock.kind == "visual":
            bucket["visual"].append({
                "cavity": lock.resolved_cavity or "", "face": lock.face or "",
                "key_orientation": lock.key_orientation or "", "position": lock.position,
                "source": lock.source, "quote": lock.quote or "",
            })
        elif lock.kind == "signal":
            bucket["signal"].append({"signals": list(lock.signals), "nets": list(lock.nets), "quote": lock.quote or ""})

    # Solutions list
    solutions_data: list[dict[str, Any]] = [
        {
            "rank": sol.rank, "harness_id": sol.harness_id, "verdict": sol.verdict,
            "action_tier": sol.action_tier, "total_cost": sol.total_cost,
            "moved_terminals": sol.moved_terminals, "cycle_complexity": sol.cycle_complexity,
            "before_topology": _serialize_topology(inv.get(sol.harness_id)),
            "after_topology": _serialize_topology(sol.candidate.topology),
            "moves": [m.to_dict() for m in sol.moves],
            "compatible_boards": list(sol.compatible_boards),
            "incompatible_boards": list(sol.incompatible_boards),
            "dual_verified": recheck_proof.dual_verified if recheck_proof and sol is primary else None,
            "continuity_status": topology_continuity_status(workspace, sol.candidate.topology),
        }
        for sol in solve_result.solutions
    ]
    if not solutions_data:
        solutions_data.append({
            "rank": 1, "harness_id": active_hid, "verdict": solve_result.verdict,
            "action_tier": 0, "total_cost": 0, "moved_terminals": 0, "cycle_complexity": 0,
            "before_topology": _serialize_topology(before_topo),
            "after_topology": _serialize_topology(after_topo),
            "moves": [], "compatible_boards": [],
            "incompatible_boards": list(order.required_board_ids), "dual_verified": None,
        })

    # Hazards & Matrix indexed by (harness_id, board_id, state)
    cells = collect_matrix_cells(workspace, order, solve_result, recheck_proof, matrix_cells)
    hazards_index: dict[str, dict[str, Any]] = {}
    rank_map = {"S0": 4, "S1": 3, "S2": 2, "S3": 1, "SAFE": 0}

    def _put_hazard(h: HazardAssessment) -> None:
        key = f"{h.harness_id}|{h.board_id}|{h.state}"
        prev = hazards_index.get(key)
        if prev is None or rank_map.get(h.max_severity, 0) >= rank_map.get(prev["max_severity"], 0):
            hazards_index[key] = h.to_dict()

    for h in (*solve_result.before_hazards, *solve_result.after_hazards):
        _put_hazard(h)
    if recheck_proof is not None:
        for h in (*recheck_proof.before_hazards, *recheck_proof.after_hazards):
            _put_hazard(h)
    for cell in cells:
        if cell.before_hazard:
            _put_hazard(cell.before_hazard)
        if cell.after_hazard:
            _put_hazard(cell.after_hazard)

    # Target board options for dropdown switcher
    required_ids = set(order.required_board_ids)
    target_end_map: dict[str, str] = {}
    target_conn_map: dict[str, str] = {}
    for t in order.targets:
        target_end_map.setdefault(t.end_id, t.board_id)
        target_conn_map[t.board_id] = t.connector_ref

    target_boards_list: list[dict[str, Any]] = []
    seen_tb: set[str] = set()
    for t in order.targets:
        if t.board_id not in seen_tb and t.board_id in boards_data:
            seen_tb.add(t.board_id)
            target_boards_list.append({
                "board_id": t.board_id, "connector_ref": t.connector_ref, "end_id": t.end_id,
                "required": t.requirement == "required", "requirement": t.requirement,
            })
    for b in workspace.boards:
        if b.board_id == order.host_board_id or b.role == "host" or b.board_id in seen_tb:
            continue
        seen_tb.add(b.board_id)
        default_cref = b.connectors[0].connector_ref if b.connectors else "J1"
        target_boards_list.append({
            "board_id": b.board_id, "connector_ref": target_conn_map.get(b.board_id, default_cref),
            "end_id": "B", "required": b.board_id in required_ids, "requirement": "historical",
        })

    default_mode = "diff" if (primary is not None and primary.moves) else "after"
    default_target_board = target_boards_list[0]["board_id"] if target_boards_list else order.host_board_id

    return {
        "order": {
            "order_id": order.order_id, "title": order.title,
            "host_board_id": order.host_board_id, "host_connector_ref": order.host_connector_ref,
            "host_end_id": order.host_end_id, "movable_ends": sorted(order.movable_ends),
            "protected_signals": sorted(order.protected_signals), "target_end_defaults": target_end_map,
        },
        "workspace": {
            "snapshot_id": workspace.snapshot_id, "source": workspace.source,
            "scope": workspace.scope, "evidence_tier": workspace.evidence_tier,
            "trust_verified": workspace.trust_verified,
            **continuity_summary(workspace, order, solve_result), "continuity_pairs": pair_readings,
        },
        "verdict": solve_result.verdict, "reason": solve_result.reason,
        "solver_level": solve_result.solver_level, "default_mode": default_mode,
        "optimality_proven": solve_result.optimality_proven, "budget_exhausted": solve_result.budget_exhausted,
        "default_face": "mating_face", "default_target_board": default_target_board,
        "boards": boards_data, "target_boards": target_boards_list,
        "housing_specs": housing_specs, "locks_by_end": locks_by_end,
        "solutions": solutions_data, "hazards": hazards_index,
        "unsat": solve_result.unsat_certificate.to_dict() if solve_result.unsat_certificate else None,
        "recheck": recheck_proof.to_dict() if recheck_proof else None,
        "palette": SIGNAL_PALETTE,
    }
