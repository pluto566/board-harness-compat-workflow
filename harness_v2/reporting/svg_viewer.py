"""Self-contained interactive HTML/SVG wiring comparison viewer (`wiring_viewer.html`).

Zero external CDN/JS/CSS dependencies; opens offline directly in any browser.
Features:
- Physical connector rendering (multi-row, pitch, key_feature, Pin-1 mark)
- Signal-type professional color palette (PWR/GND/UART/SPI/I2C/CAN-diff/SHIELD/NC)
- Before / After / Diff wire comparison, lock icons, UNSAT conflict & S0 burn alerts
- Real-time 4-face view switcher (mating_face / wire_side / mounting_surface / solder_side)
- Board revision switcher & click-to-inspect full evidence chain drawer
- Top-bar epistemic honesty badges (continuity, evidence_tier, recheck_proof)
"""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from typing import Any

from ..contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ConnectorSpec,
    ContinuityMeasurement,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .matrix_report import collect_matrix_cells
from .rework_sop import (
    cavity_sort_key,
    format_mv_as_v,
    format_um_as_mm,
    resolve_connector_views,
)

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
        proto = e.protocol.upper()
        role = e.role.lower()
        sig = e.signal_name.upper()
        if proto == "PWR" or sig.startswith("PWR") or sig.startswith("VBUS") or sig.startswith("VCC"):
            if e.voltage_nom_mv is not None and e.voltage_nom_mv >= 12000:
                return "PWR_HV"
            return "PWR"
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
        if proto == "SPI":
            return "SPI"
        if proto == "I2C":
            return "I2C"
        if proto == "UART":
            return "UART_TX" if "tx" in role or "TX" in sig else "UART_RX"
        return "OTHER"

    hint = signal_hint.upper()
    if not hint:
        return "OTHER"
    if "24V" in hint or "12V" in hint:
        return "PWR_HV"
    if "PWR" in hint or "VCC" in hint or "3V3" in hint or "5V" in hint:
        return "PWR"
    if "GND" in hint:
        return "GND"
    if "SHIELD" in hint:
        return "SHIELD"
    if "CAN" in hint or "DIFF" in hint or "485" in hint:
        return "CAN_DIFF"
    if "SPI" in hint:
        return "SPI"
    if "I2C" in hint:
        return "I2C"
    if "TX" in hint:
        return "UART_TX"
    if "RX" in hint:
        return "UART_RX"
    if hint == "NC":
        return "NC"
    return "OTHER"


def compute_continuity_status(
    workspace: WorkspaceEvidenceV2,
    harness_id: str,
    topology: HarnessTopologyV2 | None,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Compute epistemic continuity tier ('unmeasured'|'partial'|'measured') and per-pair readings."""
    relevant: list[ContinuityMeasurement] = [
        m for m in workspace.continuity_measurements if m.harness_id == harness_id
    ]
    pair_readings: dict[str, dict[str, Any]] = {}
    for meas in relevant:
        for ea, ca, eb, cb, mohm in meas.pairs:
            k1 = f"{ea}:{ca}->{eb}:{cb}"
            k2 = f"{eb}:{cb}->{ea}:{ca}"
            rec = {
                "measurement_id": meas.measurement_id,
                "measured_at": meas.measured_at,
                "operator": meas.operator,
                "instrument": meas.instrument,
                "resistance_mohm": mohm,
                "all_passed": meas.all_passed,
            }
            pair_readings[k1] = rec
            pair_readings[k2] = rec

    if not relevant:
        if topology is not None and topology.continuity_tier in ("measured", "partial", "failed"):
            return topology.continuity_tier, pair_readings
        return "unmeasured", pair_readings
    if any((not m.all_passed) and (m.open_faults or m.short_faults) for m in relevant):
        return "failed", pair_readings

    expected_pairs: list[str] = []
    if topology is not None:
        for cond in topology.conductors:
            active = [t for t in cond.terminals if not t.parked]
            if len(active) >= 2:
                anchor = active[0]
                for peer in active[1:]:
                    expected_pairs.append(f"{anchor.end_id}:{anchor.cavity_id}->{peer.end_id}:{peer.cavity_id}")

    if not expected_pairs:
        return ("measured" if any(m.all_passed for m in relevant) else "partial"), pair_readings
    measured_count = sum(1 for k in expected_pairs if k in pair_readings and pair_readings[k]["resistance_mohm"] is not None)
    if measured_count == 0:
        return "unmeasured", pair_readings
    if measured_count >= len(expected_pairs) and any(m.all_passed for m in relevant):
        return "measured", pair_readings
    return "partial", pair_readings


def _serialize_pin(pin: BoardPinV2, spec: ConnectorSpec | None) -> dict[str, Any]:
    e = pin.electrical
    cav_spec = spec.cavity_map().get(pin.cavity_id) if spec else None
    style_key = classify_signal_style(pin)
    palette = SIGNAL_PALETTE[style_key]
    return {
        "board_id": pin.board_id,
        "connector_ref": pin.connector_ref,
        "cavity_id": pin.cavity_id,
        "pad_id": pin.pad_id,
        "net_name": pin.net_name,
        "signal_name": e.signal_name or pin.net_name,
        "bus_group": e.bus_group,
        "protocol": e.protocol,
        "role": e.role,
        "direction": e.direction,
        "voltage_nom_mv": e.voltage_nom_mv,
        "voltage_min_mv": e.voltage_min_mv,
        "voltage_max_mv": e.voltage_max_mv,
        "max_tolerant_mv": e.max_tolerant_mv,
        "voltage_text": format_mv_as_v(e.voltage_nom_mv),
        "current_ma": e.current_ma,
        "isolation_domain": e.isolation_domain,
        "diff_pair_id": e.diff_pair_id,
        "active_low": e.active_low,
        "pull_type": e.pull_type,
        "device_pins": list(pin.device_pins),
        "pin_names": list(pin.pin_names),
        "series_components": list(pin.series_components),
        "sources": dict(pin.sources),
        "style_key": style_key,
        "color": palette["stroke"],
        "bg_color": palette["fill"],
        "text_color": palette["text"],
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
            "part_number": fallback_part,
            "manufacturer": "Unknown",
            "series": "-",
            "pitch_text": "-",
            "rows": 1,
            "circuits": circuits,
            "keying_code": "-",
            "key_feature": "unknown",
            "polarized": False,
            "symmetric_ambiguous": False,
            "rated_current_ma": None,
            "rated_voltage_text": "-",
            "terminal_parts": [],
            "lcsc_part": None,
            "citations": [],
            "views": views,
        }
    return {
        "part_number": spec.part_number,
        "manufacturer": spec.manufacturer,
        "series": spec.series,
        "pitch_text": format_um_as_mm(spec.pitch_um),
        "rows": spec.rows,
        "circuits": spec.circuits,
        "keying_code": spec.keying.keying_code,
        "key_feature": spec.keying.key_feature,
        "polarized": spec.keying.polarized,
        "symmetric_ambiguous": spec.keying.symmetric_ambiguous,
        "rated_current_ma": spec.rated_current_ma,
        "rated_voltage_text": format_mv_as_v(spec.rated_voltage_mv),
        "terminal_parts": list(spec.terminal_parts),
        "lcsc_part": spec.lcsc_part,
        "citations": list(spec.citations),
        "views": resolve_connector_views(spec),
    }


def _serialize_topology(topo: HarnessTopologyV2 | None) -> dict[str, Any] | None:
    if topo is None:
        return None
    return {
        "harness_id": topo.harness_id,
        "source": topo.source,
        "continuity_tier": topo.continuity_tier,
        "ends": [
            {
                "end_id": e.end_id,
                "housing_part": e.housing_part,
                "keying_code": e.keying_code,
                "board_slot": e.board_slot,
                "connector_ref": e.connector_ref,
                "circuits": e.circuits,
                "notes": e.notes,
            }
            for e in topo.ends
        ],
        "conductors": [
            {
                "conductor_id": c.conductor_id,
                "awg": c.awg,
                "rated_current_ma": c.rated_current_ma,
                "length_mm": c.length_mm,
                "twisted_pair_group": c.twisted_pair_group,
                "shield_of": c.shield_of,
                "repin_cost_weight": c.repin_cost_weight,
                "wire_color": c.wire_color,
                "signal_hint": c.signal_hint,
                "is_branch": c.is_branch,
                "is_floating": c.is_floating,
                "terminals": [
                    {
                        "end_id": t.end_id,
                        "cavity_id": t.cavity_id,
                        "connector_ref": t.connector_ref,
                        "crimp_part": t.crimp_part,
                        "parked": t.parked,
                    }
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
                "connector_ref": conn.connector_ref,
                "part_number": conn.part_number,
                "footprint_name": conn.footprint_name,
                "layer": conn.layer,
                "rotation_deg": conn.rotation_deg,
                "geometry_verified": conn.geometry_verified,
                "evidence_tier": conn.evidence_tier,
                "source": conn.source,
                "spec": _serialize_connector_spec(spec, conn.part_number, len(conn.pins)),
                "pins": {p.cavity_id: _serialize_pin(p, spec) for p in conn.pins},
            }
        boards_data[board.board_id] = {
            "board_id": board.board_id,
            "family": board.family,
            "revision": board.revision,
            "role": board.role,
            "source_adapter": board.source_adapter,
            "evidence_tier": board.evidence_tier,
            "connectors": conns_data,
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
            bucket["visual"].append(
                {
                    "cavity": lock.resolved_cavity or "",
                    "face": lock.face or "",
                    "key_orientation": lock.key_orientation or "",
                    "position": lock.position,
                    "source": lock.source,
                    "quote": lock.quote or "",
                }
            )
        elif lock.kind == "signal":
            bucket["signal"].append({"signals": list(lock.signals), "nets": list(lock.nets), "quote": lock.quote or ""})

    # Solutions list
    solutions_data: list[dict[str, Any]] = []
    for sol in solve_result.solutions:
        solutions_data.append(
            {
                "rank": sol.rank,
                "harness_id": sol.harness_id,
                "verdict": sol.verdict,
                "action_tier": sol.action_tier,
                "total_cost": sol.total_cost,
                "moved_terminals": sol.moved_terminals,
                "cycle_complexity": sol.cycle_complexity,
                "before_topology": _serialize_topology(inv.get(sol.harness_id)),
                "after_topology": _serialize_topology(sol.candidate.topology),
                "moves": [m.to_dict() for m in sol.moves],
                "compatible_boards": list(sol.compatible_boards),
                "incompatible_boards": list(sol.incompatible_boards),
                "dual_verified": recheck_proof.dual_verified if recheck_proof else None,
            }
        )
    if not solutions_data:
        solutions_data.append(
            {
                "rank": 1,
                "harness_id": active_hid,
                "verdict": solve_result.verdict,
                "action_tier": 0,
                "total_cost": 0,
                "moved_terminals": 0,
                "cycle_complexity": 0,
                "before_topology": _serialize_topology(before_topo),
                "after_topology": _serialize_topology(after_topo),
                "moves": [],
                "compatible_boards": [],
                "incompatible_boards": list(order.required_board_ids),
                "dual_verified": None,
            }
        )

    # Hazards & Matrix indexed by (harness_id, board_id, state)
    cells = collect_matrix_cells(workspace, order, solve_result, recheck_proof, matrix_cells)
    hazards_index: dict[str, dict[str, Any]] = {}

    def _put_hazard(h: HazardAssessment) -> None:
        key = f"{h.harness_id}|{h.board_id}|{h.state}"
        rank_map = {"S0": 4, "S1": 3, "S2": 2, "S3": 1, "SAFE": 0}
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
            target_boards_list.append(
                {
                    "board_id": t.board_id,
                    "connector_ref": t.connector_ref,
                    "end_id": t.end_id,
                    "required": t.requirement == "required",
                    "requirement": t.requirement,
                }
            )
    for b in workspace.boards:
        if b.board_id == order.host_board_id or b.role == "host" or b.board_id in seen_tb:
            continue
        seen_tb.add(b.board_id)
        default_cref = b.connectors[0].connector_ref if b.connectors else "J1"
        target_boards_list.append(
            {
                "board_id": b.board_id,
                "connector_ref": target_conn_map.get(b.board_id, default_cref),
                "end_id": "B",
                "required": b.board_id in required_ids,
                "requirement": "historical",
            }
        )

    unsat_data = solve_result.unsat_certificate.to_dict() if solve_result.unsat_certificate else None
    recheck_data = recheck_proof.to_dict() if recheck_proof else None

    default_mode = "diff" if (primary is not None and primary.moves) else "after"
    default_target_board = target_boards_list[0]["board_id"] if target_boards_list else order.host_board_id

    return {
        "order": {
            "order_id": order.order_id,
            "title": order.title,
            "host_board_id": order.host_board_id,
            "host_connector_ref": order.host_connector_ref,
            "host_end_id": order.host_end_id,
            "movable_ends": sorted(order.movable_ends),
            "protected_signals": sorted(order.protected_signals),
            "target_end_defaults": target_end_map,
        },
        "workspace": {
            "snapshot_id": workspace.snapshot_id,
            "source": workspace.source,
            "scope": workspace.scope,
            "evidence_tier": workspace.evidence_tier,
            "trust_verified": workspace.trust_verified,
            "continuity_status": continuity_status,
            "continuity_pairs": pair_readings,
        },
        "verdict": solve_result.verdict,
        "reason": solve_result.reason,
        "solver_level": solve_result.solver_level,
        "default_mode": default_mode,
        "default_face": "mating_face",
        "default_target_board": default_target_board,
        "boards": boards_data,
        "target_boards": target_boards_list,
        "housing_specs": housing_specs,
        "locks_by_end": locks_by_end,
        "solutions": solutions_data,
        "hazards": hazards_index,
        "unsat": unsat_data,
        "recheck": recheck_data,
        "palette": SIGNAL_PALETTE,
    }


def _slot_metrics(max_circuits: int) -> tuple[int, int, int, float]:
    """Return (slot_step, box_w, box_h, font_size) guaranteeing zero text overlap."""
    if max_circuits <= 6:
        return (52, 36, 26, 11.0)
    if max_circuits <= 16:
        return (36, 34, 22, 10.5)
    if max_circuits <= 40:
        return (28, 32, 20, 9.8)
    return (24, 28, 18, 9.0)


def _trunc(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def _resolve_end_board(
    payload: dict[str, Any],
    end_id: str,
    target_board_id: str | None,
    single_target_end: bool,
) -> tuple[str | None, str]:
    order_info = payload["order"]
    if end_id == order_info["host_end_id"]:
        return order_info["host_board_id"], order_info["host_connector_ref"]
    if single_target_end and target_board_id and target_board_id in payload["boards"]:
        for tb in payload["target_boards"]:
            if tb["board_id"] == target_board_id:
                return tb["board_id"], tb["connector_ref"]
        b = payload["boards"][target_board_id]
        conns = list(b["connectors"].keys())
        return target_board_id, (conns[0] if conns else "J1")
    # Multi-end (e.g. Y-branch B1/B2): use explicit target mapping for this end
    defaults = order_info.get("target_end_defaults", {})
    bid = defaults.get(end_id)
    if bid and bid in payload["boards"]:
        for tb in payload["target_boards"]:
            if tb["board_id"] == bid and tb["end_id"] == end_id:
                return bid, tb["connector_ref"]
        conns = list(payload["boards"][bid]["connectors"].keys())
        return bid, (conns[0] if conns else "J1")
    if target_board_id and target_board_id in payload["boards"]:
        conns = list(payload["boards"][target_board_id]["connectors"].keys())
        return target_board_id, (conns[0] if conns else "J1")
    return None, "J1"


def render_wiring_svg(
    payload: dict[str, Any],
    *,
    mode: str | None = None,
    face: str | None = None,
    target_board_id: str | None = None,
    solution_index: int = 0,
) -> str:
    """Render deterministic static SVG wiring comparison diagram with zero overlapping labels."""
    esc = html.escape
    sols = payload["solutions"]
    sol = sols[min(max(0, solution_index), len(sols) - 1)]
    active_mode = mode or payload["default_mode"]
    active_face = face or payload["default_face"]
    active_target = target_board_id or payload["default_target_board"]

    before_topo = sol["before_topology"]
    after_topo = sol["after_topology"] or before_topo
    base_topo = after_topo or before_topo
    if base_topo is None:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 180"><text x="20" y="90">无线束拓扑数据</text></svg>'

    host_end_id = payload["order"]["host_end_id"]
    left_ends = [e for e in base_topo["ends"] if e["end_id"] == host_end_id]
    right_ends = [e for e in base_topo["ends"] if e["end_id"] != host_end_id]
    if not left_ends and base_topo["ends"]:
        left_ends = [base_topo["ends"][0]]
        right_ends = base_topo["ends"][1:]
    single_target = len(right_ends) == 1

    # Determine slot pitch across all connectors for uniform typography
    max_circ = max((max(1, e.get("circuits") or 4) for e in base_topo["ends"]), default=4)
    for e in base_topo["ends"]:
        spec = payload["housing_specs"].get(e["housing_part"])
        if spec:
            max_circ = max(max_circ, spec["circuits"])
    slot_step, box_w, box_h, font_sz = _slot_metrics(max_circ)

    canvas_w = 1240
    top_margin = 104
    bottom_margin = 64
    housing_gap = 92

    def _housing_height(end_obj: dict[str, Any]) -> int:
        spec = payload["housing_specs"].get(end_obj["housing_part"])
        view = spec["views"].get(active_face, spec["views"]["mating_face"]) if spec else None
        count = len(view["order"]) if view else max(1, end_obj.get("circuits") or 4)
        return max(1, count) * slot_step + 56

    left_total_h = sum(_housing_height(e) for e in left_ends) + housing_gap * max(0, len(left_ends) - 1)
    right_total_h = sum(_housing_height(e) for e in right_ends) + housing_gap * max(0, len(right_ends) - 1)
    content_h = max(left_total_h, right_total_h, 200)
    canvas_h = top_margin + content_h + bottom_margin

    # Collect active hazards & UNSAT conflict cavities/conductors (by conductor_id, cavity_id, AND net_names)
    haz_state = "before" if active_mode == "before" else "after"
    s0_cavities: set[tuple[str, str]] = set()
    s0_conductors: set[str] = set()
    s1_conductors: set[str] = set()
    conflict_cavities: set[tuple[str, str]] = set()
    s0_net_groups: list[set[str]] = []

    end_pin_maps: dict[str, dict[str, Any]] = {}
    for end_obj in left_ends + right_ends:
        eid = end_obj["end_id"]
        bid, cref = _resolve_end_board(payload, eid, active_target, single_target)
        bconn = payload["boards"].get(bid, {}).get("connectors", {}).get(cref) if bid else None
        end_pin_maps[eid] = bconn["pins"] if bconn else {}

    for end_obj in right_ends:
        bid, _ = _resolve_end_board(payload, end_obj["end_id"], active_target, single_target)
        if not bid:
            continue
        haz = payload["hazards"].get(f"{sol['harness_id']}|{bid}|{haz_state}")
        if haz:
            for f in haz.get("findings", []):
                sev = f.get("severity")
                for cid in f.get("conductor_ids", []):
                    if sev == "S0":
                        s0_conductors.add(cid)
                    elif sev == "S1":
                        s1_conductors.add(cid)
                for cav in f.get("cavity_ids", []):
                    if sev == "S0":
                        s0_cavities.add((end_obj["end_id"], str(cav)))
                    elif sev in ("S1", "S2"):
                        conflict_cavities.add((end_obj["end_id"], str(cav)))
                if sev == "S0" and f.get("net_names"):
                    s0_net_groups.append({str(n) for n in f["net_names"]})

    # Expand S0 matching across active conductors so PWR_GND_SHORT / cavity-only / net-only findings never miss a wire
    active_topo_for_s0 = before_topo if active_mode == "before" else (after_topo or before_topo)
    if active_topo_for_s0 is not None:
        for cond in active_topo_for_s0["conductors"]:
            cid = cond["conductor_id"]
            active_terms = [t for t in cond["terminals"] if not t.get("parked")]
            matched = cid in s0_conductors
            if not matched:
                for t in active_terms:
                    if (t["end_id"], t["cavity_id"]) in s0_cavities:
                        matched = True
                        break
            if not matched and s0_net_groups:
                wire_nets: set[str] = set()
                for t in active_terms:
                    p = end_pin_maps.get(t["end_id"], {}).get(t["cavity_id"])
                    if p and p.get("net_name"):
                        wire_nets.add(str(p["net_name"]))
                for ng in s0_net_groups:
                    if len(ng) >= 2 and ng.issubset(wire_nets):
                        matched = True
                        break
            if matched:
                s0_conductors.add(cid)
                for t in active_terms:
                    s0_cavities.add((t["end_id"], t["cavity_id"]))

    unsat = payload.get("unsat")
    if unsat:
        for f in unsat.get("findings", []):
            for cav in f.get("cavity_ids", []):
                for end_obj in right_ends:
                    conflict_cavities.add((end_obj["end_id"], cav))
        for hw in unsat.get("hall_witnesses", []):
            for item in hw.get("right_neighbors", []):
                for end_obj in right_ends:
                    conflict_cavities.add((end_obj["end_id"], str(item)))

    # Map locked cavities
    phys_locks: set[tuple[str, str]] = set()
    empty_locks: set[tuple[str, str]] = set()
    for eid, bucket in payload["locks_by_end"].items():
        for item in bucket.get("physical", []):
            phys_locks.add((eid, item["cavity"]))
        for item in bucket.get("visual", []):
            if item.get("cavity"):
                phys_locks.add((eid, item["cavity"]))
        for item in bucket.get("empty", []):
            empty_locks.add((eid, item["cavity"]))

    parts: list[str] = [
        f'<svg id="wiring-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_w} {canvas_h}" '
        f'width="100%" style="max-width:{canvas_w}px;height:auto;display:block;margin:0 auto;">',
        "<defs>",
        '<marker id="arrow-dir" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{canvas_w}" height="{canvas_h}" rx="8" fill="#ffffff"/>',
        # Subtle routing channel background
        f'<rect x="394" y="{top_margin - 12}" width="452" height="{content_h + 24}" rx="6" fill="#f8fafc" stroke="#e2e8f0" stroke-width="1"/>',
    ]

    # Top orientation strip inside SVG
    face_labels = {
        "mating_face": "插合面 (Mating Face)",
        "wire_side": "导线进入面 / 线侧 (Wire Side — 镜像)",
        "mounting_surface": "PCB 安装面 (Mounting Surface)",
        "solder_side": "PCB 焊接面 (Solder Side — 镜像)",
    }
    mode_labels = {
        "diff": "Diff 对比视图（虚线=改前 / 实线=改后）",
        "before": "Before 改前原始线序",
        "after": "After 改后目标线序",
    }
    parts.append(
        f'<text x="20" y="28" font-size="13" font-weight="700" fill="#0f172a">'
        f'视角：{esc(face_labels.get(active_face, active_face))} ｜ 模式：{esc(mode_labels.get(active_mode, active_mode))}</text>'
    )
    parts.append(
        f'<text x="{canvas_w - 20}" y="28" text-anchor="end" font-size="12" fill="#475569">'
        f'线束 {esc(sol["harness_id"])} ｜ 判定 {esc(sol["verdict"])} ｜ 动针 {sol["moved_terminals"]} ｜ 点击任意针脚/导线查看证据链</text>'
    )

    # Record cavity anchor positions for wire drawing
    # anchors[(end_id, cavity_id)] = {"cx": float, "cy": float, "wire_x": float, "side": "left"|"right", "pin": dict|None}
    anchors: dict[tuple[str, str], dict[str, Any]] = {}

    def _draw_side(ends: list[dict[str, Any]], side: str, total_h: int) -> None:
        y_cursor = top_margin + (content_h - total_h) / 2.0
        for end_obj in ends:
            eid = end_obj["end_id"]
            spec = payload["housing_specs"].get(end_obj["housing_part"])
            view = spec["views"].get(active_face, spec["views"]["mating_face"]) if spec else None
            grid: list[list[str]] = view["grid"] if view else [[str(i) for i in range(1, max(1, end_obj.get("circuits") or 4) + 1)]]
            mirrored = bool(view["mirrored"]) if view else False
            key_feature = spec["key_feature"] if spec else "unknown"
            rows = max(1, len(grid))
            total_slots = sum(len(r) for r in grid)
            h_box = max(1, total_slots) * slot_step + 56

            if rows >= 2:
                hx = 272 if side == "left" else 852
                hw = 116
            else:
                hx = 292 if side == "left" else 872
                hw = 76
            hy = y_cursor

            bid, cref = _resolve_end_board(payload, eid, active_target, single_target)
            bconn = payload["boards"].get(bid, {}).get("connectors", {}).get(cref) if bid else None
            pins_map = bconn["pins"] if bconn else {}

            # Connector title header above housing (>= 13px clear above top red KEY bar / housing border)
            title_x = hx + hw / 2.0
            board_label = f"{bid}.{cref}" if bid else (end_obj.get("board_slot") or eid)
            parts.append(
                f'<text data-role="conn-title" data-end="{esc(eid)}" x="{title_x:.1f}" y="{hy - 40:.1f}" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">'
                f'端 {esc(eid)} · {esc(board_label)}</text>'
            )
            parts.append(
                f'<text data-role="conn-subtitle" data-end="{esc(eid)}" x="{title_x:.1f}" y="{hy - 22:.1f}" text-anchor="middle" font-size="10" fill="#64748b">'
                f'{esc(end_obj["housing_part"])} ({esc(spec["pitch_text"] if spec else "-")})'
                f'{" [镜像]" if mirrored else ""}</text>'
            )

            # Housing outer body + key feature boss/notch
            parts.append(
                f'<rect data-role="housing-body" data-end="{esc(eid)}" x="{hx}" y="{hy:.1f}" width="{hw}" height="{h_box:.1f}" rx="8" '
                f'fill="#f8fafc" stroke="#334155" stroke-width="2"/>'
            )
            # Keyway boss marker: flips top vs bottom when mirrored so visual flip is unmistakable
            boss_y = (hy + h_box - 2) if mirrored else (hy - 6)
            parts.append(
                f'<rect data-role="key-boss" data-end="{esc(eid)}" x="{hx + hw / 2 - 14:.1f}" y="{boss_y:.1f}" width="28" height="8" rx="2" fill="#dc2626"/>'
            )
            key_lbl_y = (hy + h_box + 22) if mirrored else (hy + 16)
            parts.append(
                f'<text data-role="key-label" data-end="{esc(eid)}" x="{title_x:.1f}" y="{key_lbl_y:.1f}" text-anchor="middle" font-size="9" font-weight="600" fill="#b91c1c">'
                f'KEY: {esc(_trunc(key_feature, 18))}</text>'
            )

            # Direction arrow on outer edge of housing
            arr_x = (hx - 8) if side == "left" else (hx + hw + 8)
            y_a1 = hy + 32
            y_a2 = hy + h_box - 18
            if mirrored:
                y_a1, y_a2 = y_a2, y_a1
            parts.append(
                f'<line x1="{arr_x}" y1="{y_a1:.1f}" x2="{arr_x}" y2="{y_a2:.1f}" '
                f'stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-dir)"/>'
            )

            # Render cavities in staggered unique-Y slots
            cols = max((len(r) for r in grid), default=1)
            for c_idx in range(cols):
                for r_idx in range(rows):
                    if c_idx >= len(grid[r_idx]):
                        continue
                    cav = grid[r_idx][c_idx]
                    slot_idx = c_idx * rows + r_idx
                    cy = hy + 34 + slot_idx * slot_step + slot_step / 2.0
                    if rows >= 2:
                        vis_col = (rows - 1 - r_idx) if mirrored else r_idx
                        cx = hx + 30 + vis_col * 56
                    else:
                        cx = hx + hw / 2.0

                    pin = pins_map.get(cav)
                    is_empty_lock = (eid, cav) in empty_locks
                    is_phys_lock = (eid, cav) in phys_locks
                    is_s0 = (eid, cav) in s0_cavities
                    is_conflict = (eid, cav) in conflict_cavities
                    is_nc = pin is not None and pin["style_key"] == "NC"

                    fill = pin["bg_color"] if pin else "#ffffff"
                    stroke = "#dc2626" if is_s0 else (pin["color"] if pin else "#64748b")
                    dash = ' stroke-dasharray="3 2"' if (is_nc or is_empty_lock or is_conflict) else ""
                    sw = "2.5" if (is_s0 or is_conflict) else "1.5"
                    extra_cls = " s0-pulse" if is_s0 else ""

                    # Leader tick outward to PCB label & inward to wire exit edge
                    wire_x = (hx + hw) if side == "left" else hx
                    outer_x = (hx - 14) if side == "left" else (hx + hw + 14)
                    parts.append(
                        f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{wire_x:.1f}" y2="{cy:.1f}" '
                        f'stroke="#cbd5e1" stroke-width="1"/>'
                    )
                    parts.append(
                        f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{outer_x:.1f}" y2="{cy:.1f}" '
                        f'stroke="#cbd5e1" stroke-width="1"/>'
                    )

                    # Clickable cavity group
                    parts.append(
                        f'<g class="cavity-hit{extra_cls}" data-kind="pin" data-end="{esc(eid)}" '
                        f'data-board="{esc(bid or "")}" data-conn="{esc(cref)}" data-cavity="{esc(cav)}" style="cursor:pointer;">'
                    )
                    if is_s0 or is_conflict:
                        parts.append(
                            f'<rect x="{cx - box_w / 2 - 3:.1f}" y="{cy - box_h / 2 - 3:.1f}" '
                            f'width="{box_w + 6}" height="{box_h + 6}" rx="6" fill="none" '
                            f'stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4 2"/>'
                        )
                    parts.append(
                        f'<rect x="{cx - box_w / 2:.1f}" y="{cy - box_h / 2:.1f}" '
                        f'width="{box_w}" height="{box_h}" rx="4" fill="{fill}" stroke="{stroke}" '
                        f'stroke-width="{sw}"{dash}/>'
                    )
                    # Pin-1 corner triangle marker
                    if cav in ("1", "A1"):
                        px0 = cx - box_w / 2
                        py0 = cy - box_h / 2
                        parts.append(
                            f'<polygon points="{px0:.1f},{py0:.1f} {px0 + 7:.1f},{py0:.1f} {px0:.1f},{py0 + 7:.1f}" fill="#d97706"/>'
                        )
                    parts.append(
                        f'<text x="{cx:.1f}" y="{cy + font_sz * 0.35:.1f}" text-anchor="middle" '
                        f'font-size="{font_sz}" font-weight="700" fill="#0f172a">{esc(cav)}</text>'
                    )

                    # Lock / empty-lock / conflict badge icon
                    icon_x = cx + box_w / 2 + 5 if side == "left" else cx - box_w / 2 - 11
                    if is_phys_lock:
                        parts.append(
                            f'<g transform="translate({icon_x:.1f},{cy - 6:.1f})" class="lock-icon">'
                            '<rect x="1" y="5" width="8" height="6" rx="1" fill="#b91c1c"/>'
                            '<path d="M2.5 5 V3 A2.5 2.5 0 0 1 7.5 3 V5" fill="none" stroke="#b91c1c" stroke-width="1.5"/>'
                            "</g>"
                        )
                    elif is_empty_lock:
                        parts.append(
                            f'<g transform="translate({icon_x:.1f},{cy - 6:.1f})" class="empty-lock-icon">'
                            '<circle cx="5" cy="6" r="4.5" fill="#ffffff" stroke="#b91c1c" stroke-width="1.4"/>'
                            '<line x1="2" y1="9" x2="8" y2="3" stroke="#b91c1c" stroke-width="1.4"/>'
                            "</g>"
                        )

                    # Outer PCB pin label (guaranteed unique Y baseline!)
                    if pin is not None:
                        dev_tag = pin["device_pins"][0] if pin["device_pins"] else f"P{pin['pad_id']}"
                        volt_short = ""
                        if pin["protocol"] == "PWR" and pin["voltage_nom_mv"] is not None:
                            mv = pin["voltage_nom_mv"]
                            volt_short = f" {mv // 1000}V" if mv % 1000 == 0 else f" {mv / 1000:.1f}V"
                        lbl = _trunc(f"{pin['net_name']}{volt_short} · {dev_tag}", 28)
                        dot_x = (outer_x - 6) if side == "left" else (outer_x + 6)
                        txt_x = (outer_x - 14) if side == "left" else (outer_x + 14)
                        anchor_align = "end" if side == "left" else "start"
                        parts.append(f'<circle cx="{dot_x:.1f}" cy="{cy:.1f}" r="3.5" fill="{pin["color"]}"/>')
                        parts.append(
                            f'<text x="{txt_x:.1f}" y="{cy + font_sz * 0.34:.1f}" text-anchor="{anchor_align}" '
                            f'font-size="{font_sz}" font-weight="600" fill="{pin["text_color"]}">{esc(lbl)}</text>'
                        )
                    else:
                        txt_x = (outer_x - 8) if side == "left" else (outer_x + 8)
                        anchor_align = "end" if side == "left" else "start"
                        parts.append(
                            f'<text x="{txt_x:.1f}" y="{cy + font_sz * 0.34:.1f}" text-anchor="{anchor_align}" '
                            f'font-size="{font_sz}" fill="#94a3b8">空/未连接</text>'
                        )
                    parts.append("</g>")

                    anchors[(eid, cav)] = {
                        "cx": cx,
                        "cy": cy,
                        "wire_x": wire_x,
                        "side": side,
                        "pin": pin,
                    }

            y_cursor += h_box + housing_gap

    _draw_side(left_ends, "left", left_total_h)
    _draw_side(right_ends, "right", right_total_h)

    # Helper to draw a conductor (P2P, Y-branch, or floating/parked)
    before_conds = {c["conductor_id"]: c for c in (before_topo["conductors"] if before_topo else [])}
    after_conds = {c["conductor_id"]: c for c in (after_topo["conductors"] if after_topo else [])}
    all_cids = sorted(set(before_conds) | set(after_conds))

    def _wire_color(cond: dict[str, Any]) -> str:
        # Derive color from host-side pin electrical class first, else signal hint
        for t in cond["terminals"]:
            info = anchors.get((t["end_id"], t["cavity_id"]))
            if info and info["pin"]:
                return str(info["pin"]["color"])
        style = classify_signal_style(None, cond.get("signal_hint", ""))
        return SIGNAL_PALETTE[style]["stroke"]

    layer_ghost: list[str] = []
    layer_normal: list[str] = []
    layer_changed: list[str] = []
    layer_s0: list[str] = []
    pill_specs: list[dict[str, Any]] = []

    def _bezier_pt(x1: float, y1: float, c1x: float, c1y: float, c2x: float, c2y: float, x2: float, y2: float, t: float) -> tuple[float, float]:
        u = 1.0 - t
        bx = (u ** 3) * x1 + 3.0 * (u ** 2) * t * c1x + 3.0 * u * (t ** 2) * c2x + (t ** 3) * x2
        by = (u ** 3) * y1 + 3.0 * (u ** 2) * t * c1y + 3.0 * u * (t ** 2) * c2y + (t ** 3) * y2
        return bx, by

    def _render_wire_geom(
        cond: dict[str, Any],
        idx: int,
        *,
        is_before_ghost: bool = False,
        is_changed: bool = False,
        change_tag: str = "",
    ) -> None:
        cid = cond["conductor_id"]
        pts: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for t in cond["terminals"]:
            if t.get("parked"):
                continue
            a = anchors.get((t["end_id"], t["cavity_id"]))
            if a is not None:
                pts.append((t, a))
        if not pts:
            return

        is_s0_w = (cid in s0_conductors) and not is_before_ghost
        is_s1_w = (cid in s1_conductors) and not is_before_ghost
        stroke = "#dc2626" if is_s0_w else _wire_color(cond)
        if is_before_ghost:
            sw = 2.0
            dash = ' stroke-dasharray="6 4"'
            opacity = "0.42"
            cls = "wire-hit wire-before"
            target_layer = layer_ghost
        else:
            sw = 3.4 if (is_changed or is_s0_w) else 2.2
            dash = ' stroke-dasharray="8 3"' if is_s1_w else (' stroke-dasharray="4 3"' if cond.get("shield_of") else "")
            opacity = "0.95"
            cls = "wire-hit wire-after" + (" s0-pulse" if is_s0_w else "") + (" wire-changed" if is_changed else "")
            target_layer = layer_s0 if is_s0_w else (layer_changed if is_changed else layer_normal)

        # Deterministic slight horizontal offset for Bezier control handles to separate crossing curves
        spread = ((idx % 7) - 3) * 18
        seg: list[str] = [
            f'<g class="{cls}" data-kind="wire" data-cid="{esc(cid)}" style="cursor:pointer;">'
        ]

        if len(pts) == 1:
            # Spare / floating conductor stub
            _, a0 = pts[0]
            dx = 60 if a0["side"] == "left" else -60
            x1, y1 = a0["wire_x"], a0["cy"]
            seg.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x1 + dx:.1f}" y2="{y1:.1f}" '
                f'stroke="{stroke}" stroke-width="{sw}" stroke-dasharray="4 3" opacity="{opacity}"/>'
            )
            seg.append(
                f'<circle cx="{x1 + dx:.1f}" cy="{y1:.1f}" r="4" fill="#ffffff" stroke="{stroke}" stroke-width="1.8"/>'
            )
        elif len(pts) == 2:
            _, a0 = pts[0]
            _, a1 = pts[1]
            x1, y1 = float(a0["wire_x"]), float(a0["cy"])
            x2, y2 = float(a1["wire_x"]), float(a1["cy"])
            c1x = x1 + (x2 - x1) * 0.38 + spread
            c2x = x1 + (x2 - x1) * 0.62 + spread
            d_path = f"M {x1:.1f} {y1:.1f} C {c1x:.1f} {y1:.1f}, {c2x:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
            seg.append(f'<path d="{d_path}" fill="none" stroke="transparent" stroke-width="11"/>')
            seg.append(
                f'<path d="{d_path}" fill="none" stroke="{stroke}" stroke-width="{sw}" '
                f'stroke-linecap="round"{dash} opacity="{opacity}"/>'
            )
            if (is_changed or is_s0_w) and not is_before_ghost:
                badge_txt = f"S0! {cid}" if is_s0_w else (change_tag or cid)
                bw = max(50.0, len(badge_txt) * 6.5 + 14.0)
                pill_specs.append(
                    {
                        "cid": cid,
                        "text": badge_txt,
                        "w": bw,
                        "h": 17.0,
                        "fill": "#dc2626" if is_s0_w else "#1e40af",
                        "is_s0": is_s0_w,
                        "curve": (x1, y1, c1x, y1, c2x, y2, x2, y2),
                    }
                )
        else:
            # Y-branch / multi-terminal splice node
            left_pts = [p for p in pts if p[1]["side"] == "left"]
            right_pts = [p for p in pts if p[1]["side"] == "right"]
            hub_x = 610.0 + spread * 0.7
            hub_y = sum(p[1]["cy"] for p in pts) / len(pts)
            for _, a in left_pts + right_pts:
                x1, y1 = float(a["wire_x"]), float(a["cy"])
                cx_mid = (x1 + hub_x) / 2.0
                d_path = f"M {x1:.1f} {y1:.1f} C {cx_mid:.1f} {y1:.1f}, {cx_mid:.1f} {hub_y:.1f}, {hub_x:.1f} {hub_y:.1f}"
                seg.append(f'<path d="{d_path}" fill="none" stroke="transparent" stroke-width="11"/>')
                seg.append(
                    f'<path d="{d_path}" fill="none" stroke="{stroke}" stroke-width="{sw}" '
                    f'stroke-linecap="round"{dash} opacity="{opacity}"/>'
                )
            seg.append(f'<circle cx="{hub_x:.1f}" cy="{hub_y:.1f}" r="5.5" fill="{stroke}" stroke="#ffffff" stroke-width="1.5"/>')
            if not is_before_ghost:
                seg.append(
                    f'<text x="{hub_x:.1f}" y="{hub_y - 9:.1f}" text-anchor="middle" font-size="9" '
                    f'font-weight="700" fill="{stroke}">Y:{esc(cid)}</text>'
                )

        seg.append("</g>")
        target_layer.append("".join(seg))

    def _term_sig(cond: dict[str, Any] | None) -> tuple[tuple[str, str, bool], ...]:
        if cond is None:
            return ()
        return tuple(sorted((t["end_id"], t["cavity_id"], bool(t.get("parked"))) for t in cond["terminals"]))

    for idx, cid in enumerate(all_cids):
        bc = before_conds.get(cid)
        ac = after_conds.get(cid)
        changed = _term_sig(bc) != _term_sig(ac)
        if active_mode == "before":
            if bc is not None:
                _render_wire_geom(bc, idx, is_before_ghost=False, is_changed=False)
        elif active_mode == "after":
            if ac is not None:
                _render_wire_geom(ac, idx, is_before_ghost=False, is_changed=changed)
        else:
            # Diff mode: draw ghost Before wire + highlighted After wire when changed
            if changed and bc is not None:
                _render_wire_geom(bc, idx, is_before_ghost=True, is_changed=True)
            if ac is not None:
                tag = cid
                if changed and bc is not None:
                    b_map = {t["end_id"]: t["cavity_id"] for t in bc["terminals"]}
                    a_map = {t["end_id"]: t["cavity_id"] for t in ac["terminals"]}
                    diffs = [f"{e}:{b_map.get(e,'-')}→{a_map.get(e,'-')}" for e in sorted(set(b_map) | set(a_map)) if b_map.get(e) != a_map.get(e)]
                    if diffs:
                        tag = f"{cid} {diffs[0]}"
                _render_wire_geom(ac, idx, is_before_ghost=False, is_changed=changed, change_tag=tag)

    parts.extend(layer_ghost)
    parts.extend(layer_normal)
    parts.extend(layer_changed)
    parts.extend(layer_s0)

    # Deterministic zero-overlap wire pill placement (S0 pills prioritized; 2-cycle diagonals stagger along t=0.34 / 0.66)
    pill_specs.sort(
        key=lambda p: (
            not p["is_s0"],
            round((p["curve"][1] + p["curve"][7]) / 2.0, 1),
            round(p["curve"][1], 1),
            p["cid"],
        )
    )
    placed_pills: list[tuple[float, float, float, float]] = []
    min_py = float(top_margin + 8)
    max_py = float(canvas_h - bottom_margin - 8)
    for p in pill_specs:
        x1, y1, c1x, c1y, c2x, c2y, x2, y2 = p["curve"]
        bw, bh = p["w"], p["h"]
        if y1 < y2 - 1.0:
            t_cands = (0.34, 0.24, 0.42, 0.66, 0.76, 0.18, 0.82, 0.50)
        elif y1 > y2 + 1.0:
            t_cands = (0.66, 0.76, 0.58, 0.34, 0.24, 0.82, 0.18, 0.50)
        else:
            t_cands = (0.50, 0.36, 0.64, 0.24, 0.76, 0.18, 0.82)
        dy_cands = (0.0, -13.0, 13.0, -25.0, 25.0, -37.0, 37.0, -50.0, 50.0)
        min_px = 404.0 + bw / 2.0
        max_px = 836.0 - bw / 2.0

        def _collides(cx_v: float, cy_v: float) -> bool:
            for px, py, pw, ph in placed_pills:
                if abs(cx_v - px) < (bw + pw) / 2.0 + 8.0 and abs(cy_v - py) < (bh + ph) / 2.0 + 4.0:
                    return True
            return False

        chosen: tuple[float, float, float, float] | None = None
        for dy in dy_cands:
            for t in t_cands:
                ax, ay = _bezier_pt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t)
                cx_v = max(min_px, min(max_px, ax))
                cy_v = max(min_py, min(max_py, ay + dy))
                if not _collides(cx_v, cy_v):
                    chosen = (cx_v, cy_v, ax, ay)
                    break
            if chosen is not None:
                break
        if chosen is None:
            ax, ay = _bezier_pt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t_cands[0])
            cx_v = max(min_px, min(max_px, ax))
            cy_v = max(min_py, min(max_py, ay))
            chosen = (cx_v, cy_v, ax, ay)

        cx_v, cy_v, ax, ay = chosen
        placed_pills.append((cx_v, cy_v, bw, bh))
        p_cls = "wire-hit wire-pill" + (" s0-pulse" if p["is_s0"] else "")
        parts.append(
            f'<g class="{p_cls}" data-kind="wire" data-role="wire-pill" data-cid="{esc(p["cid"])}" '
            f'data-cx="{cx_v:.1f}" data-cy="{cy_v:.1f}" data-w="{bw:.1f}" data-h="{bh:.1f}" style="cursor:pointer;">'
        )
        if abs(cx_v - ax) > 8.0 or abs(cy_v - ay) > 8.0:
            parts.append(
                f'<line x1="{ax:.1f}" y1="{ay:.1f}" x2="{cx_v:.1f}" y2="{cy_v:.1f}" '
                f'stroke="{p["fill"]}" stroke-width="1" stroke-dasharray="2 2" opacity="0.65"/>'
            )
        parts.append(
            f'<rect x="{cx_v - bw / 2.0:.1f}" y="{cy_v - bh / 2.0:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'rx="8.5" fill="{p["fill"]}" stroke="#ffffff" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{cx_v:.1f}" y="{cy_v + 3.2:.1f}" text-anchor="middle" font-size="9.5" '
            f'font-weight="700" fill="#ffffff">{esc(p["text"])}</text>'
        )
        parts.append("</g>")

    parts.append("</svg>")
    return "".join(parts)


def _safe_embedded_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_wiring_viewer_html(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
) -> str:
    """Generate single-file self-contained interactive HTML/SVG wiring comparison viewer."""
    payload = build_viewer_payload(workspace, order, solve_result, recheck_proof, matrix_cells)
    initial_svg = render_wiring_svg(payload)
    esc = html.escape

    verdict = payload["verdict"]
    v_cls = {"PASS": "b-pass", "REPIN": "b-repin", "UNSAT": "b-unsat"}.get(verdict, "b-warn")
    cont_status = payload["workspace"]["continuity_status"]
    cont_cls = {"measured": "b-pass", "partial": "b-repin"}.get(cont_status, "b-warn")
    ev_tier = payload["workspace"]["evidence_tier"]
    ev_cls = "b-pass" if ev_tier == "eda_verified" else ("b-synth" if ev_tier == "synthetic_benchmark" else "b-warn")

    rc = payload["recheck"]
    if rc is None:
        rc_label, rc_cls = "recheck: NOT_RUN", "b-warn"
    elif rc["passed"]:
        rc_label, rc_cls = f"recheck: VERIFIED (nets={rc['merged_net_count']}, S0={rc['s0_findings_count']})", "b-pass"
    else:
        rc_label, rc_cls = f"recheck: FAILED (S0={rc['s0_findings_count']})", "b-unsat"

    board_opts = "".join(
        f'<option value="{esc(tb["board_id"])}"{" selected" if tb["board_id"] == payload["default_target_board"] else ""}>'
        f'{esc(tb["board_id"])}.{esc(tb["connector_ref"])} '
        f'[{"必选" if tb["required"] else "历史/对照"}]</option>'
        for tb in payload["target_boards"]
    )
    sol_opts = "".join(
        f'<option value="{idx}">Rank #{s["rank"]} · {esc(s["harness_id"])} ({esc(s["verdict"])}, moves={s["moved_terminals"]}, cost={s["total_cost"]})</option>'
        for idx, s in enumerate(payload["solutions"])
    )
    sol_selector = (
        f'<label class="ctrl"><span>候选方案</span><select id="sel-solution">{sol_opts}</select></label>'
        if len(payload["solutions"]) > 1
        else f'<select id="sel-solution" style="display:none">{sol_opts}</select>'
    )

    legend_items = "".join(
        f'<span class="leg"><i style="background:{v["stroke"]};{"border:1px dashed #94a3b8;background:#fff;" if k == "NC" else ""}"></i>{esc(v["label"])}</span>'
        for k, v in (
            ("PWR", SIGNAL_PALETTE["PWR"]),
            ("GND", SIGNAL_PALETTE["GND"]),
            ("UART_TX", SIGNAL_PALETTE["UART_TX"]),
            ("UART_RX", SIGNAL_PALETTE["UART_RX"]),
            ("SPI", SIGNAL_PALETTE["SPI"]),
            ("I2C", SIGNAL_PALETTE["I2C"]),
            ("CAN_DIFF", SIGNAL_PALETTE["CAN_DIFF"]),
            ("SHIELD", SIGNAL_PALETTE["SHIELD"]),
            ("NC", SIGNAL_PALETTE["NC"]),
        )
    )

    json_blob = _safe_embedded_json(payload)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>线束接线对比审查视图 — {esc(order.order_id)}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; background: #f1f5f9; color: #0f172a; font-size: 13px; }}
  .topbar {{ background: #ffffff; border-bottom: 1px solid #cbd5e1; padding: 12px 20px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; }}
  .title-wrap h1 {{ margin: 0; font-size: 17px; color: #0f172a; }}
  .title-wrap .sub {{ font-size: 12px; color: #64748b; margin-top: 2px; }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .badge {{ display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px; font-weight: 700; font-size: 11.5px; border: 1px solid transparent; }}
  .b-pass {{ background: #dcfce7; color: #166534; border-color: #86efac; }}
  .b-repin {{ background: #dbeafe; color: #1e40af; border-color: #93c5fd; }}
  .b-unsat {{ background: #fee2e2; color: #991b1b; border-color: #fca5a5; }}
  .b-warn {{ background: #fef3c7; color: #92400e; border-color: #fcd34d; }}
  .b-synth {{ background: #f3e8ff; color: #6b21a8; border-color: #d8b4fe; }}
  .b-neutral {{ background: #f1f5f9; color: #334155; border-color: #cbd5e1; }}
  .toolbar {{ background: #f8fafc; border-bottom: 1px solid #cbd5e1; padding: 10px 20px; display: flex; flex-wrap: wrap; gap: 14px; align-items: center; }}
  .ctrl {{ display: inline-flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 600; color: #334155; }}
  .seg {{ display: inline-flex; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; background: #ffffff; }}
  .seg button {{ border: none; background: transparent; padding: 5px 10px; font-size: 12px; font-weight: 600; color: #475569; cursor: pointer; }}
  .seg button.active {{ background: #1e40af; color: #ffffff; }}
  .seg button:hover:not(.active) {{ background: #e2e8f0; }}
  select, .btn {{ border: 1px solid #cbd5e1; border-radius: 6px; background: #ffffff; padding: 5px 9px; font-size: 12px; color: #0f172a; cursor: pointer; }}
  .btn:hover {{ background: #e2e8f0; }}
  .hazard-strip {{ margin: 10px 20px 0 20px; padding: 9px 14px; border-radius: 8px; font-size: 12.5px; display: none; }}
  .hazard-strip.show {{ display: block; }}
  .hazard-s0 {{ background: #fef2f2; border: 2px solid #dc2626; color: #991b1b; font-weight: 700; }}
  .hazard-s1 {{ background: #fff7ed; border: 2px solid #ea580c; color: #9a3412; font-weight: 600; }}
  .hazard-s2 {{ background: #fffbeb; border: 1px solid #d97706; color: #92400e; }}
  .hazard-safe {{ background: #f0fdf4; border: 1px solid #86efac; color: #166534; }}
  .workspace {{ display: flex; gap: 14px; padding: 14px 20px 24px 20px; align-items: flex-start; }}
  .canvas-panel {{ flex: 1; min-width: 0; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 12px; overflow: auto; box-shadow: 0 1px 4px rgba(15,23,42,0.05); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 10px; padding: 8px 4px 10px 4px; border-bottom: 1px solid #e2e8f0; margin-bottom: 10px; font-size: 11.5px; color: #475569; }}
  .leg {{ display: inline-flex; align-items: center; gap: 5px; }}
  .leg i {{ width: 14px; height: 4px; display: inline-block; border-radius: 2px; }}
  .drawer {{ width: 360px; flex-shrink: 0; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 14px 16px; position: sticky; top: 14px; max-height: calc(100vh - 36px); overflow-y: auto; box-shadow: 0 2px 8px rgba(15,23,42,0.06); }}
  .drawer h2 {{ margin: 0 0 8px 0; font-size: 14.5px; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; }}
  .drawer h3 {{ margin: 12px 0 5px 0; font-size: 12.5px; color: #1e40af; }}
  .kv {{ width: 100%; border-collapse: collapse; font-size: 11.5px; }}
  .kv td {{ border-bottom: 1px solid #f1f5f9; padding: 4px 4px; vertical-align: top; }}
  .kv td:first-child {{ color: #64748b; width: 38%; font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; background: #f1f5f9; padding: 1px 4px; border-radius: 3px; font-size: 11px; }}
  .s0-pulse {{ animation: s0pulse 1.1s infinite ease-in-out; }}
  @keyframes s0pulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
  .cavity-hit:hover rect {{ stroke-width: 2.6; }}
  .wire-hit:hover path {{ opacity: 1; stroke-width: 4; }}
  @media (max-width: 1080px) {{ .workspace {{ flex-direction: column; }} .drawer {{ width: 100%; position: static; max-height: none; }} }}
  @media print {{
    body {{ background: #ffffff; }}
    .toolbar, .btn {{ display: none !important; }}
    .workspace {{ display: block; padding: 6px; }}
    .drawer {{ width: 100%; margin-top: 12px; position: static; max-height: none; page-break-inside: avoid; }}
  }}
</style>
</head>
<body>
<header class="topbar">
  <div class="title-wrap">
    <h1>线束接线对比与证据链审查视图 — {esc(order.order_id)}</h1>
    <div class="sub">{esc(order.title or "多版本板卡线束兼容审查工作流")} ｜ 主板 <code>{esc(order.host_board_id)}.{esc(order.host_connector_ref)}</code> ｜ 快照 <code>{esc(workspace.snapshot_id[:16])}</code></div>
  </div>
  <div class="badges" id="epistemic-badges">
    <span class="badge {v_cls}">判定: {esc(verdict)}</span>
    <span class="badge {cont_cls}">continuity: {esc(cont_status)}</span>
    <span class="badge {ev_cls}">evidence_tier: {esc(ev_tier)}</span>
    <span class="badge {rc_cls}">{esc(rc_label)}</span>
  </div>
</header>

<div class="toolbar">
  <div class="ctrl">
    <span>对比模式</span>
    <div class="seg" id="mode-group">
      <button type="button" data-mode="diff" class="{'active' if payload['default_mode']=='diff' else ''}">Diff 对比</button>
      <button type="button" data-mode="before" class="{'active' if payload['default_mode']=='before' else ''}">Before 改前</button>
      <button type="button" data-mode="after" class="{'active' if payload['default_mode']=='after' else ''}">After 改后</button>
    </div>
  </div>
  <div class="ctrl">
    <span>物理读针视角</span>
    <div class="seg" id="face-group">
      <button type="button" data-face="mating_face" class="active">插合面</button>
      <button type="button" data-face="wire_side">线侧 (镜像)</button>
      <button type="button" data-face="mounting_surface">PCB 安装面</button>
      <button type="button" data-face="solder_side">PCB 焊接面</button>
    </div>
  </div>
  <label class="ctrl"><span>目标板卡版本</span><select id="sel-board">{board_opts}</select></label>
  {sol_selector}
  <button type="button" class="btn" id="btn-print">打印视图</button>
</div>

<div id="hazard-banner" class="hazard-strip"></div>

<main class="workspace">
  <section class="canvas-panel">
    <div class="legend">
      {legend_items}
      <span class="leg"><i style="border-top:2px dashed #64748b;height:0;background:none;"></i>Before 虚线</span>
      <span class="leg"><i style="background:#dc2626;height:6px;"></i>S0 烧板红线 / 防呆凸台</span>
    </div>
    <div id="svg-host">{initial_svg}</div>
  </section>

  <aside class="drawer" id="evidence-drawer">
    <h2>证据链审查抽屉</h2>
    <div id="drawer-body">
      <p style="color:#64748b;">点击左侧 SVG 中的任意<strong>连接器孔位</strong>或<strong>导线</strong>，查看完整 PCB 焊盘、网络、串联器件、终端 IC 引脚、电气参数、手册出处、通断实测等级与独立复核证明。</p>
    </div>
  </aside>
</main>

<script type="application/json" id="viewer-data">{json_blob}</script>
<script>
(function() {{
  "use strict";
  const DATA = JSON.parse(document.getElementById("viewer-data").textContent);
  const state = {{
    mode: DATA.default_mode || "diff",
    face: DATA.default_face || "mating_face",
    boardId: DATA.default_target_board,
    solIdx: 0
  }};

  const FACE_LABELS = {{
    mating_face: "插合面 (Mating Face)",
    wire_side: "导线进入面 / 线侧 (Wire Side — 镜像)",
    mounting_surface: "PCB 安装面 (Mounting Surface)",
    solder_side: "PCB 焊接面 (Solder Side — 镜像)"
  }};
  const MODE_LABELS = {{
    diff: "Diff 对比视图（虚线=改前 / 实线=改后）",
    before: "Before 改前原始线序",
    after: "After 改后目标线序"
  }};

  function esc(s) {{
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }}
  function trunc(s, n) {{
    const t = String(s || "");
    return t.length <= n ? t : t.slice(0, Math.max(1, n - 1)) + "…";
  }}
  function slotMetrics(maxC) {{
    if (maxC <= 6) return [52, 36, 26, 11.0];
    if (maxC <= 16) return [36, 34, 22, 10.5];
    if (maxC <= 40) return [28, 32, 20, 9.8];
    return [24, 28, 18, 9.0];
  }}
  function resolveEndBoard(endId, singleTarget) {{
    if (endId === DATA.order.host_end_id) {{
      return [DATA.order.host_board_id, DATA.order.host_connector_ref];
    }}
    if (singleTarget && state.boardId && DATA.boards[state.boardId]) {{
      const tb = DATA.target_boards.find(x => x.board_id === state.boardId);
      if (tb) return [tb.board_id, tb.connector_ref];
      const cs = Object.keys(DATA.boards[state.boardId].connectors);
      return [state.boardId, cs[0] || "J1"];
    }}
    const defBid = (DATA.order.target_end_defaults || {{}})[endId];
    if (defBid && DATA.boards[defBid]) {{
      const tb = DATA.target_boards.find(x => x.board_id === defBid && x.end_id === endId);
      if (tb) return [defBid, tb.connector_ref];
      const cs = Object.keys(DATA.boards[defBid].connectors);
      return [defBid, cs[0] || "J1"];
    }}
    if (state.boardId && DATA.boards[state.boardId]) {{
      const cs = Object.keys(DATA.boards[state.boardId].connectors);
      return [state.boardId, cs[0] || "J1"];
    }}
    return [null, "J1"];
  }}

  function renderBanner(sol, rightEnds, singleTarget) {{
    const el = document.getElementById("hazard-banner");
    const hState = state.mode === "before" ? "before" : "after";
    const msgs = [];
    let worst = "SAFE";
    const rank = {{ SAFE: 0, S3: 1, S2: 2, S1: 3, S0: 4 }};
    rightEnds.forEach(e => {{
      const [bid] = resolveEndBoard(e.end_id, singleTarget);
      if (!bid) return;
      const haz = DATA.hazards[sol.harness_id + "|" + bid + "|" + hState];
      if (haz) {{
        if (rank[haz.max_severity] > rank[worst]) worst = haz.max_severity;
        if (haz.max_severity !== "SAFE") {{
          const detail = (haz.findings || []).map(f => "[" + f.severity + ":" + f.code + "] " + f.message).join("；");
          msgs.push(bid + " (" + haz.max_severity + " " + haz.hazard_class + ")" + (detail ? ": " + detail : ""));
        }}
      }}
    }});
    if (DATA.unsat && state.mode !== "before") {{
      msgs.unshift("UNSAT 冲突: " + DATA.unsat.reason);
      if (worst === "SAFE") worst = "S1";
    }}
    el.className = "hazard-strip show " + (
      worst === "S0" ? "hazard-s0" : worst === "S1" ? "hazard-s1" : worst === "S2" ? "hazard-s2" : "hazard-safe"
    );
    if (msgs.length) {{
      el.innerHTML = "<strong>[" + esc(worst) + " 危害/冲突提示]</strong> " + esc(msgs.join(" ｜ "));
    }} else {{
      el.innerHTML = "当前板卡视图（<code>" + esc(state.boardId) + "</code> · " + esc(hState) + "）未检出 S0/S1/S2 危害。";
    }}
  }}

  function buildSvg() {{
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const beforeTopo = sol.before_topology;
    const afterTopo = sol.after_topology || beforeTopo;
    const baseTopo = afterTopo || beforeTopo;
    if (!baseTopo) return;

    const hostEndId = DATA.order.host_end_id;
    let leftEnds = baseTopo.ends.filter(e => e.end_id === hostEndId);
    let rightEnds = baseTopo.ends.filter(e => e.end_id !== hostEndId);
    if (!leftEnds.length && baseTopo.ends.length) {{
      leftEnds = [baseTopo.ends[0]];
      rightEnds = baseTopo.ends.slice(1);
    }}
    const singleTarget = rightEnds.length === 1;
    renderBanner(sol, rightEnds, singleTarget);

    let maxCirc = 4;
    baseTopo.ends.forEach(e => {{
      maxCirc = Math.max(maxCirc, e.circuits || 4);
      const sp = DATA.housing_specs[e.housing_part];
      if (sp) maxCirc = Math.max(maxCirc, sp.circuits);
    }});
    const [slotStep, boxW, boxH, fontSz] = slotMetrics(maxCirc);
    const canvasW = 1240, topMargin = 104, bottomMargin = 64, gap = 92;

    function housingH(e) {{
      const sp = DATA.housing_specs[e.housing_part];
      const v = sp ? (sp.views[state.face] || sp.views.mating_face) : null;
      const cnt = v ? v.order.length : Math.max(1, e.circuits || 4);
      return Math.max(1, cnt) * slotStep + 56;
    }}
    const leftTotalH = leftEnds.reduce((a, e) => a + housingH(e), 0) + gap * Math.max(0, leftEnds.length - 1);
    const rightTotalH = rightEnds.reduce((a, e) => a + housingH(e), 0) + gap * Math.max(0, rightEnds.length - 1);
    const contentH = Math.max(leftTotalH, rightTotalH, 200);
    const canvasH = topMargin + contentH + bottomMargin;

    const hState = state.mode === "before" ? "before" : "after";
    const s0Cav = new Set(), s0Cond = new Set(), s1Cond = new Set(), confCav = new Set();
    const s0NetGroups = [];
    const endPinMaps = {{}};
    [...leftEnds, ...rightEnds].forEach(e => {{
      const [bid, cref] = resolveEndBoard(e.end_id, singleTarget);
      const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
      endPinMaps[e.end_id] = bconn ? bconn.pins : {{}};
    }});
    rightEnds.forEach(e => {{
      const [bid] = resolveEndBoard(e.end_id, singleTarget);
      if (!bid) return;
      const haz = DATA.hazards[sol.harness_id + "|" + bid + "|" + hState];
      if (haz && haz.findings) {{
        haz.findings.forEach(f => {{
          (f.conductor_ids || []).forEach(c => {{ if (f.severity === "S0") s0Cond.add(c); else if (f.severity === "S1") s1Cond.add(c); }});
          (f.cavity_ids || []).forEach(c => {{ if (f.severity === "S0") s0Cav.add(e.end_id + ":" + c); else if (f.severity === "S1" || f.severity === "S2") confCav.add(e.end_id + ":" + c); }});
          if (f.severity === "S0" && f.net_names && f.net_names.length) s0NetGroups.push(new Set(f.net_names.map(String)));
        }});
      }}
    }});
    const activeTopoS0 = state.mode === "before" ? beforeTopo : (afterTopo || beforeTopo);
    if (activeTopoS0 && activeTopoS0.conductors) {{
      activeTopoS0.conductors.forEach(c => {{
        const cid = c.conductor_id;
        const activeTerms = (c.terminals || []).filter(t => !t.parked);
        let matched = s0Cond.has(cid);
        if (!matched) {{
          for (const t of activeTerms) {{
            if (s0Cav.has(t.end_id + ":" + t.cavity_id)) {{ matched = true; break; }}
          }}
        }}
        if (!matched && s0NetGroups.length) {{
          const wNets = new Set();
          activeTerms.forEach(t => {{
            const p = (endPinMaps[t.end_id] || {{}})[t.cavity_id];
            if (p && p.net_name) wNets.add(String(p.net_name));
          }});
          for (const ng of s0NetGroups) {{
            if (ng.size >= 2 && Array.from(ng).every(n => wNets.has(n))) {{ matched = true; break; }}
          }}
        }}
        if (matched) {{
          s0Cond.add(cid);
          activeTerms.forEach(t => s0Cav.add(t.end_id + ":" + t.cavity_id));
        }}
      }});
    }}
    if (DATA.unsat) {{
      (DATA.unsat.findings || []).forEach(f => (f.cavity_ids || []).forEach(c => rightEnds.forEach(e => confCav.add(e.end_id + ":" + c))));
      (DATA.unsat.hall_witnesses || []).forEach(hw => (hw.right_neighbors || []).forEach(c => rightEnds.forEach(e => confCav.add(e.end_id + ":" + c))));
    }}

    const physLocks = new Set(), emptyLocks = new Set();
    Object.entries(DATA.locks_by_end || {{}}).forEach(([eid, b]) => {{
      (b.physical || []).forEach(x => physLocks.add(eid + ":" + x.cavity));
      (b.visual || []).forEach(x => {{ if (x.cavity) physLocks.add(eid + ":" + x.cavity); }});
      (b.empty || []).forEach(x => emptyLocks.add(eid + ":" + x.cavity));
    }});

    const out = [
      `<svg id="wiring-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${{canvasW}} ${{canvasH}}" width="100%" style="max-width:${{canvasW}}px;height:auto;display:block;margin:0 auto;">`,
      `<defs><marker id="arrow-dir" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/></marker></defs>`,
      `<rect x="0" y="0" width="${{canvasW}}" height="${{canvasH}}" rx="8" fill="#ffffff"/>`,
      `<rect x="394" y="${{topMargin - 12}}" width="452" height="${{contentH + 24}}" rx="6" fill="#f8fafc" stroke="#e2e8f0" stroke-width="1"/>`,
      `<text x="20" y="28" font-size="13" font-weight="700" fill="#0f172a">视角：${{esc(FACE_LABELS[state.face] || state.face)}} ｜ 模式：${{esc(MODE_LABELS[state.mode] || state.mode)}}</text>`,
      `<text x="${{canvasW - 20}}" y="28" text-anchor="end" font-size="12" fill="#475569">线束 ${{esc(sol.harness_id)}} ｜ 判定 ${{esc(sol.verdict)}} ｜ 动针 ${{sol.moved_terminals}} ｜ 点击任意针脚/导线查看证据链</text>`
    ];

    const anchors = {{}};
    function drawSide(ends, side, totalH) {{
      let yCur = topMargin + (contentH - totalH) / 2.0;
      ends.forEach(e => {{
        const eid = e.end_id;
        const sp = DATA.housing_specs[e.housing_part];
        const v = sp ? (sp.views[state.face] || sp.views.mating_face) : null;
        const grid = v ? v.grid : [Array.from({{length: Math.max(1, e.circuits || 4)}}, (_, i) => String(i + 1))];
        const mirrored = v ? !!v.mirrored : false;
        const keyFeat = sp ? sp.key_feature : "unknown";
        const rows = Math.max(1, grid.length);
        const totalSlots = grid.reduce((s, r) => s + r.length, 0);
        const hBox = Math.max(1, totalSlots) * slotStep + 56;
        const hx = rows >= 2 ? (side === "left" ? 272 : 852) : (side === "left" ? 292 : 872);
        const hw = rows >= 2 ? 116 : 76;
        const hy = yCur;
        const [bid, cref] = resolveEndBoard(eid, singleTarget);
        const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
        const pinsMap = bconn ? bconn.pins : {{}};

        const titleX = hx + hw / 2.0;
        const bLbl = bid ? (bid + "." + cref) : (e.board_slot || eid);
        out.push(`<text data-role="conn-title" data-end="${{esc(eid)}}" x="${{titleX.toFixed(1)}}" y="${{(hy - 40).toFixed(1)}}" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">端 ${{esc(eid)}} · ${{esc(bLbl)}}</text>`);
        out.push(`<text data-role="conn-subtitle" data-end="${{esc(eid)}}" x="${{titleX.toFixed(1)}}" y="${{(hy - 22).toFixed(1)}}" text-anchor="middle" font-size="10" fill="#64748b">${{esc(e.housing_part)}} (${{esc(sp ? sp.pitch_text : "-")}})${{mirrored ? " [镜像]" : ""}}</text>`);
        out.push(`<rect data-role="housing-body" data-end="${{esc(eid)}}" x="${{hx}}" y="${{hy.toFixed(1)}}" width="${{hw}}" height="${{hBox.toFixed(1)}}" rx="8" fill="#f8fafc" stroke="#334155" stroke-width="2"/>`);
        const bossY = mirrored ? (hy + hBox - 2) : (hy - 6);
        out.push(`<rect data-role="key-boss" data-end="${{esc(eid)}}" x="${{(hx + hw / 2 - 14).toFixed(1)}}" y="${{bossY.toFixed(1)}}" width="28" height="8" rx="2" fill="#dc2626"/>`);
        const keyLblY = mirrored ? (hy + hBox + 22) : (hy + 16);
        out.push(`<text data-role="key-label" data-end="${{esc(eid)}}" x="${{titleX.toFixed(1)}}" y="${{keyLblY.toFixed(1)}}" text-anchor="middle" font-size="9" font-weight="600" fill="#b91c1c">KEY: ${{esc(trunc(keyFeat, 18))}}</text>`);

        const arrX = side === "left" ? (hx - 8) : (hx + hw + 8);
        let ya1 = hy + 32, ya2 = hy + hBox - 18;
        if (mirrored) {{ const t = ya1; ya1 = ya2; ya2 = t; }}
        out.push(`<line x1="${{arrX}}" y1="${{ya1.toFixed(1)}}" x2="${{arrX}}" y2="${{ya2.toFixed(1)}}" stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-dir)"/>`);

        const cols = Math.max(...grid.map(r => r.length), 1);
        for (let ci = 0; ci < cols; ci++) {{
          for (let ri = 0; ri < rows; ri++) {{
            if (ci >= grid[ri].length) continue;
            const cav = grid[ri][ci];
            const slotIdx = ci * rows + ri;
            const cy = hy + 34 + slotIdx * slotStep + slotStep / 2.0;
            const cx = rows >= 2 ? (hx + 30 + (mirrored ? (rows - 1 - ri) : ri) * 56) : (hx + hw / 2.0);
            const pin = pinsMap[cav] || null;
            const key = eid + ":" + cav;
            const isEL = emptyLocks.has(key), isPL = physLocks.has(key), isS0 = s0Cav.has(key), isConf = confCav.has(key);
            const isNC = pin && pin.style_key === "NC";
            const fill = pin ? pin.bg_color : "#ffffff";
            const stroke = isS0 ? "#dc2626" : (pin ? pin.color : "#64748b");
            const dash = (isNC || isEL || isConf) ? ' stroke-dasharray="3 2"' : "";
            const sw = (isS0 || isConf) ? "2.5" : "1.5";
            const wireX = side === "left" ? (hx + hw) : hx;
            const outerX = side === "left" ? (hx - 14) : (hx + hw + 14);

            out.push(`<line x1="${{cx.toFixed(1)}}" y1="${{cy.toFixed(1)}}" x2="${{wireX.toFixed(1)}}" y2="${{cy.toFixed(1)}}" stroke="#cbd5e1" stroke-width="1"/>`);
            out.push(`<line x1="${{cx.toFixed(1)}}" y1="${{cy.toFixed(1)}}" x2="${{outerX.toFixed(1)}}" y2="${{cy.toFixed(1)}}" stroke="#cbd5e1" stroke-width="1"/>`);
            out.push(`<g class="cavity-hit${{isS0 ? " s0-pulse" : ""}}" data-kind="pin" data-end="${{esc(eid)}}" data-board="${{esc(bid || "")}}" data-conn="${{esc(cref)}}" data-cavity="${{esc(cav)}}" style="cursor:pointer;">`);
            if (isS0 || isConf) {{
              out.push(`<rect x="${{(cx - boxW/2 - 3).toFixed(1)}}" y="${{(cy - boxH/2 - 3).toFixed(1)}}" width="${{boxW + 6}}" height="${{boxH + 6}}" rx="6" fill="none" stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4 2"/>`);
            }}
            out.push(`<rect x="${{(cx - boxW/2).toFixed(1)}}" y="${{(cy - boxH/2).toFixed(1)}}" width="${{boxW}}" height="${{boxH}}" rx="4" fill="${{fill}}" stroke="${{stroke}}" stroke-width="${{sw}}"${{dash}}/>`);
            if (cav === "1" || cav === "A1") {{
              const px0 = cx - boxW/2, py0 = cy - boxH/2;
              out.push(`<polygon points="${{px0.toFixed(1)}},${{py0.toFixed(1)}} ${{(px0+7).toFixed(1)}},${{py0.toFixed(1)}} ${{px0.toFixed(1)}},${{(py0+7).toFixed(1)}}" fill="#d97706"/>`);
            }}
            out.push(`<text x="${{cx.toFixed(1)}}" y="${{(cy + fontSz * 0.35).toFixed(1)}}" text-anchor="middle" font-size="${{fontSz}}" font-weight="700" fill="#0f172a">${{esc(cav)}}</text>`);
            const iconX = side === "left" ? (cx + boxW/2 + 5) : (cx - boxW/2 - 11);
            if (isPL) {{
              out.push(`<g transform="translate(${{iconX.toFixed(1)}},${{(cy - 6).toFixed(1)}})" class="lock-icon"><rect x="1" y="5" width="8" height="6" rx="1" fill="#b91c1c"/><path d="M2.5 5 V3 A2.5 2.5 0 0 1 7.5 3 V5" fill="none" stroke="#b91c1c" stroke-width="1.5"/></g>`);
            }} else if (isEL) {{
              out.push(`<g transform="translate(${{iconX.toFixed(1)}},${{(cy - 6).toFixed(1)}})" class="empty-lock-icon"><circle cx="5" cy="6" r="4.5" fill="#fff" stroke="#b91c1c" stroke-width="1.4"/><line x1="2" y1="9" x2="8" y2="3" stroke="#b91c1c" stroke-width="1.4"/></g>`);
            }}
            const align = side === "left" ? "end" : "start";
            if (pin) {{
              const devTag = pin.device_pins.length ? pin.device_pins[0] : ("P" + pin.pad_id);
              let vShort = "";
              if (pin.protocol === "PWR" && pin.voltage_nom_mv != null) {{
                const mv = pin.voltage_nom_mv;
                vShort = mv % 1000 === 0 ? (" " + (mv / 1000) + "V") : (" " + (mv / 1000).toFixed(1) + "V");
              }}
              const lbl = trunc(pin.net_name + vShort + " · " + devTag, 28);
              const dotX = side === "left" ? (outerX - 6) : (outerX + 6);
              const txtX = side === "left" ? (outerX - 14) : (outerX + 14);
              out.push(`<circle cx="${{dotX.toFixed(1)}}" cy="${{cy.toFixed(1)}}" r="3.5" fill="${{pin.color}}"/>`);
              out.push(`<text x="${{txtX.toFixed(1)}}" y="${{(cy + fontSz * 0.34).toFixed(1)}}" text-anchor="${{align}}" font-size="${{fontSz}}" font-weight="600" fill="${{pin.text_color}}">${{esc(lbl)}}</text>`);
            }} else {{
              const txtX = side === "left" ? (outerX - 8) : (outerX + 8);
              out.push(`<text x="${{txtX.toFixed(1)}}" y="${{(cy + fontSz * 0.34).toFixed(1)}}" text-anchor="${{align}}" font-size="${{fontSz}}" fill="#94a3b8">空/未连接</text>`);
            }}
            out.push(`</g>`);
            anchors[key] = {{ cx, cy, wireX, side, pin }};
          }}
        }}
        yCur += hBox + gap;
      }});
    }}

    drawSide(leftEnds, "left", leftTotalH);
    drawSide(rightEnds, "right", rightTotalH);

    const bConds = Object.fromEntries((beforeTopo ? beforeTopo.conductors : []).map(c => [c.conductor_id, c]));
    const aConds = Object.fromEntries((afterTopo ? afterTopo.conductors : []).map(c => [c.conductor_id, c]));
    const allCids = Array.from(new Set([...Object.keys(bConds), ...Object.keys(aConds)])).sort();

    function wireColor(c) {{
      for (const t of c.terminals) {{
        const a = anchors[t.end_id + ":" + t.cavity_id];
        if (a && a.pin) return a.pin.color;
      }}
      return "#475569";
    }}
    function termSig(c) {{
      if (!c) return "";
      return c.terminals.map(t => t.end_id + ":" + t.cavity_id + ":" + (t.parked ? 1 : 0)).sort().join("|");
    }}
    const layerGhost = [], layerNormal = [], layerChanged = [], layerS0 = [], pillSpecs = [];
    function bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t) {{
      const u = 1.0 - t;
      return [
        u*u*u*x1 + 3*u*u*t*c1x + 3*u*t*t*c2x + t*t*t*x2,
        u*u*u*y1 + 3*u*u*t*c1y + 3*u*t*t*c2y + t*t*t*y2
      ];
    }}
    function drawWire(c, idx, isGhost, isChanged, tag) {{
      const pts = c.terminals.filter(t => !t.parked).map(t => anchors[t.end_id + ":" + t.cavity_id]).filter(Boolean);
      if (!pts.length) return;
      const cid = c.conductor_id;
      const isS0W = s0Cond.has(cid) && !isGhost;
      const isS1W = s1Cond.has(cid) && !isGhost;
      const stroke = isS0W ? "#dc2626" : wireColor(c);
      const sw = isGhost ? 2.0 : ((isChanged || isS0W) ? 3.4 : 2.2);
      const dash = isGhost ? ' stroke-dasharray="6 4"' : (isS1W ? ' stroke-dasharray="8 3"' : (c.shield_of ? ' stroke-dasharray="4 3"' : ""));
      const op = isGhost ? "0.42" : "0.95";
      const cls = "wire-hit " + (isGhost ? "wire-before" : "wire-after") + (isS0W ? " s0-pulse" : "") + (isChanged ? " wire-changed" : "");
      const targetLayer = isGhost ? layerGhost : (isS0W ? layerS0 : (isChanged ? layerChanged : layerNormal));
      const spread = ((idx % 7) - 3) * 18;
      const seg = [`<g class="${{cls}}" data-kind="wire" data-cid="${{esc(cid)}}" style="cursor:pointer;">`];
      if (pts.length === 1) {{
        const a0 = pts[0], dx = a0.side === "left" ? 60 : -60;
        seg.push(`<line x1="${{a0.wireX.toFixed(1)}}" y1="${{a0.cy.toFixed(1)}}" x2="${{(a0.wireX + dx).toFixed(1)}}" y2="${{a0.cy.toFixed(1)}}" stroke="${{stroke}}" stroke-width="${{sw}}" stroke-dasharray="4 3" opacity="${{op}}"/>`);
        seg.push(`<circle cx="${{(a0.wireX + dx).toFixed(1)}}" cy="${{a0.cy.toFixed(1)}}" r="4" fill="#fff" stroke="${{stroke}}" stroke-width="1.8"/>`);
      }} else if (pts.length === 2) {{
        const [a0, a1] = pts;
        const c1x = a0.wireX + (a1.wireX - a0.wireX) * 0.38 + spread;
        const c2x = a0.wireX + (a1.wireX - a0.wireX) * 0.62 + spread;
        const d = `M ${{a0.wireX.toFixed(1)}} ${{a0.cy.toFixed(1)}} C ${{c1x.toFixed(1)}} ${{a0.cy.toFixed(1)}}, ${{c2x.toFixed(1)}} ${{a1.cy.toFixed(1)}}, ${{a1.wireX.toFixed(1)}} ${{a1.cy.toFixed(1)}}`;
        seg.push(`<path d="${{d}}" fill="none" stroke="transparent" stroke-width="11"/>`);
        seg.push(`<path d="${{d}}" fill="none" stroke="${{stroke}}" stroke-width="${{sw}}" stroke-linecap="round"${{dash}} opacity="${{op}}"/>`);
        if ((isChanged || isS0W) && !isGhost) {{
          const btxt = isS0W ? ("S0! " + cid) : (tag || cid);
          const bw = Math.max(50.0, btxt.length * 6.5 + 14.0);
          pillSpecs.push({{
            cid, text: btxt, w: bw, h: 17.0,
            fill: isS0W ? "#dc2626" : "#1e40af",
            isS0: isS0W,
            curve: [a0.wireX, a0.cy, c1x, a0.cy, c2x, a1.cy, a1.wireX, a1.cy]
          }});
        }}
      }} else {{
        const hubX = 610.0 + spread * 0.7;
        const hubY = pts.reduce((s, p) => s + p.cy, 0) / pts.length;
        pts.forEach(a => {{
          const cm = (a.wireX + hubX) / 2.0;
          const d = `M ${{a.wireX.toFixed(1)}} ${{a.cy.toFixed(1)}} C ${{cm.toFixed(1)}} ${{a.cy.toFixed(1)}}, ${{cm.toFixed(1)}} ${{hubY.toFixed(1)}}, ${{hubX.toFixed(1)}} ${{hubY.toFixed(1)}}`;
          seg.push(`<path d="${{d}}" fill="none" stroke="transparent" stroke-width="11"/>`);
          seg.push(`<path d="${{d}}" fill="none" stroke="${{stroke}}" stroke-width="${{sw}}" stroke-linecap="round"${{dash}} opacity="${{op}}"/>`);
        }});
        seg.push(`<circle cx="${{hubX.toFixed(1)}}" cy="${{hubY.toFixed(1)}}" r="5.5" fill="${{stroke}}" stroke="#fff" stroke-width="1.5"/>`);
        if (!isGhost) seg.push(`<text x="${{hubX.toFixed(1)}}" y="${{(hubY - 9).toFixed(1)}}" text-anchor="middle" font-size="9" font-weight="700" fill="${{stroke}}">Y:${{esc(cid)}}</text>`);
      }}
      seg.push(`</g>`);
      targetLayer.push(seg.join(""));
    }}

    allCids.forEach((cid, idx) => {{
      const bc = bConds[cid], ac = aConds[cid];
      const changed = termSig(bc) !== termSig(ac);
      if (state.mode === "before") {{
        if (bc) drawWire(bc, idx, false, false, cid);
      }} else if (state.mode === "after") {{
        if (ac) drawWire(ac, idx, false, changed, cid);
      }} else {{
        if (changed && bc) drawWire(bc, idx, true, true, cid);
        if (ac) {{
          let tag = cid;
          if (changed && bc) {{
            const bm = Object.fromEntries(bc.terminals.map(t => [t.end_id, t.cavity_id]));
            const am = Object.fromEntries(ac.terminals.map(t => [t.end_id, t.cavity_id]));
            const diffs = Array.from(new Set([...Object.keys(bm), ...Object.keys(am)])).sort()
              .filter(e => bm[e] !== am[e]).map(e => e + ":" + (bm[e] || "-") + "→" + (am[e] || "-"));
            if (diffs.length) tag = cid + " " + diffs[0];
          }}
          drawWire(ac, idx, false, changed, tag);
        }}
      }}
    }});

    out.push(...layerGhost, ...layerNormal, ...layerChanged, ...layerS0);

    pillSpecs.sort((a, b) => {{
      if (a.isS0 !== b.isS0) return a.isS0 ? -1 : 1;
      const ma = Math.round(((a.curve[1] + a.curve[7]) / 2.0) * 10) / 10;
      const mb = Math.round(((b.curve[1] + b.curve[7]) / 2.0) * 10) / 10;
      if (ma !== mb) return ma - mb;
      if (a.curve[1] !== b.curve[1]) return a.curve[1] - b.curve[1];
      return a.cid.localeCompare(b.cid);
    }});
    const placedPills = [];
    const minPy = topMargin + 8, maxPy = canvasH - bottomMargin - 8;
    const dyCands = [0, -13, 13, -25, 25, -37, 37, -50, 50];
    pillSpecs.forEach(p => {{
      const [x1, y1, c1x, c1y, c2x, c2y, x2, y2] = p.curve;
      const bw = p.w, bh = p.h;
      const tCands = y1 < y2 - 1
        ? [0.34, 0.24, 0.42, 0.66, 0.76, 0.18, 0.82, 0.50]
        : (y1 > y2 + 1 ? [0.66, 0.76, 0.58, 0.34, 0.24, 0.82, 0.18, 0.50] : [0.50, 0.36, 0.64, 0.24, 0.76, 0.18, 0.82]);
      const minPx = 404.0 + bw / 2.0, maxPx = 836.0 - bw / 2.0;
      const collides = (cx, cy) => placedPills.some(([px, py, pw, ph]) =>
        Math.abs(cx - px) < (bw + pw) / 2.0 + 8.0 && Math.abs(cy - py) < (bh + ph) / 2.0 + 4.0
      );
      let chosen = null;
      for (const dy of dyCands) {{
        for (const t of tCands) {{
          const [ax, ay] = bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t);
          const cx = Math.max(minPx, Math.min(maxPx, ax));
          const cy = Math.max(minPy, Math.min(maxPy, ay + dy));
          if (!collides(cx, cy)) {{ chosen = [cx, cy, ax, ay]; break; }}
        }}
        if (chosen) break;
      }}
      if (!chosen) {{
        const [ax, ay] = bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, tCands[0]);
        chosen = [Math.max(minPx, Math.min(maxPx, ax)), Math.max(minPy, Math.min(maxPy, ay)), ax, ay];
      }}
      const [cx, cy, ax, ay] = chosen;
      placedPills.push([cx, cy, bw, bh]);
      const pCls = "wire-hit wire-pill" + (p.isS0 ? " s0-pulse" : "");
      out.push(`<g class="${{pCls}}" data-kind="wire" data-role="wire-pill" data-cid="${{esc(p.cid)}}" data-cx="${{cx.toFixed(1)}}" data-cy="${{cy.toFixed(1)}}" data-w="${{bw.toFixed(1)}}" data-h="${{bh.toFixed(1)}}" style="cursor:pointer;">`);
      if (Math.abs(cx - ax) > 8.0 || Math.abs(cy - ay) > 8.0) {{
        out.push(`<line x1="${{ax.toFixed(1)}}" y1="${{ay.toFixed(1)}}" x2="${{cx.toFixed(1)}}" y2="${{cy.toFixed(1)}}" stroke="${{p.fill}}" stroke-width="1" stroke-dasharray="2 2" opacity="0.65"/>`);
      }}
      out.push(`<rect x="${{(cx - bw/2).toFixed(1)}}" y="${{(cy - bh/2).toFixed(1)}}" width="${{bw.toFixed(1)}}" height="${{bh.toFixed(1)}}" rx="8.5" fill="${{p.fill}}" stroke="#ffffff" stroke-width="1"/>`);
      out.push(`<text x="${{cx.toFixed(1)}}" y="${{(cy + 3.2).toFixed(1)}}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#ffffff">${{esc(p.text)}}</text>`);
      out.push(`</g>`);
    }});

    out.push("</svg>");
    const host = document.getElementById("svg-host");
    host.innerHTML = out.join("");
    bindInteractions();
  }}

  function kvTable(rows) {{
    return '<table class="kv">' + rows.map(([k, v]) => `<tr><td>${{esc(k)}}</td><td>${{v}}</td></tr>`).join("") + "</table>";
  }}

  function showPinDrawer(el) {{
    const endId = el.dataset.end, bid = el.dataset.board, cref = el.dataset.conn, cav = el.dataset.cavity;
    const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
    const pin = bconn ? bconn.pins[cav] : null;
    const spec = bconn ? bconn.spec : null;
    const drawer = document.getElementById("drawer-body");
    let htmlStr = `<h3>孔位证据链：端 <code>${{esc(endId)}}</code> · 物理孔 <code>${{esc(cav)}}</code></h3>`;
    if (pin) {{
      htmlStr += kvTable([
        ["板卡 / 连接器", `<code>${{esc(bid)}}.${{esc(cref)}}</code>`],
        ["PCB 焊盘 / 网络", `Pad <code>${{esc(pin.pad_id)}}</code> / Net <code>${{esc(pin.net_name)}}</code>`],
        ["信号与协议", `${{esc(pin.signal_name)}} (${{esc(pin.protocol)}} / ${{esc(pin.role)}} / ${{esc(pin.bus_group)}})`],
        ["电气电压/电流", `${{esc(pin.voltage_text)}} ｜ max_tol: ${{pin.max_tolerant_mv != null ? pin.max_tolerant_mv + " mV" : "-"}} ｜ ${{pin.current_ma != null ? pin.current_ma + " mA" : "-"}}`],
        ["隔离域 / 差分对", `${{esc(pin.isolation_domain)}} / ${{esc(pin.diff_pair_id || "-")}}`],
        ["串联器件追踪", pin.series_components.length ? esc(pin.series_components.join(" -> ")) : "直连 (无串联被动件)"],
        ["终端 IC 引脚", pin.device_pins.length ? `<code>${{esc(pin.device_pins.join(", "))}}</code> (${{esc(pin.pin_names.join(", "))}})` : "-"],
        ["连接器载流/线规", `${{pin.cavity_rated_ma != null ? pin.cavity_rated_ma + " mA" : "-"}} ｜ ${{esc(pin.cavity_awg_range || "-")}}`]
      ]);
      const srcRows = Object.entries(pin.sources || {{}}).map(([k, v]) => [k, `<code>${{esc(v)}}</code>`]);
      if (srcRows.length) htmlStr += `<h3>一手证据溯源</h3>` + kvTable(srcRows);
    }} else {{
      htmlStr += `<p style="color:#64748b;">该孔位当前在板卡 <code>${{esc(bid || "-")}}</code> 上为空脚 / 未定义连接。</p>`;
    }}
    if (spec) {{
      htmlStr += `<h3>连接器规格与手册出处</h3>` + kvTable([
        ["型号 / 厂商", `<code>${{esc(spec.part_number)}}</code> (${{esc(spec.manufacturer)}} / ${{esc(spec.series)}})`],
        ["间距 / 排芯 / 键位", `${{esc(spec.pitch_text)}} ｜ ${{spec.rows}} 排 ${{spec.circuits}} 芯 ｜ ${{esc(spec.key_feature)}}`],
        ["手册引用", spec.citations.length ? esc(spec.citations.join(" ; ")) : "未登记引用"]
      ]);
    }}
    htmlStr += renderRecheckCard();
    drawer.innerHTML = htmlStr;
  }}

  function showWireDrawer(el) {{
    const cid = el.dataset.cid;
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const bc = (sol.before_topology ? sol.before_topology.conductors : []).find(c => c.conductor_id === cid);
    const ac = (sol.after_topology ? sol.after_topology.conductors : []).find(c => c.conductor_id === cid);
    const c = ac || bc;
    const mv = (sol.moves || []).filter(m => m.conductor_id === cid);
    const fmtTerms = x => x ? x.terminals.map(t => t.end_id + ":" + t.cavity_id + (t.parked ? "(parked)" : "")).join(" -> ") : "-";
    let contTxt = DATA.workspace.continuity_status + " (未台架实测)";
    if (c && c.terminals.length >= 2) {{
      const k = c.terminals[0].end_id + ":" + c.terminals[0].cavity_id + "->" + c.terminals[1].end_id + ":" + c.terminals[1].cavity_id;
      const rec = (DATA.workspace.continuity_pairs || {{}})[k];
      if (rec) contTxt = `已实测 ${{rec.resistance_mohm != null ? rec.resistance_mohm + " mΩ" : "-"}} (${{rec.instrument}} / ${{rec.operator}})`;
    }}
    let htmlStr = `<h3>导线证据链：<code>${{esc(cid)}}</code></h3>` + kvTable([
      ["线规 / 载流 / 线长", `${{c.awg}} AWG ｜ ${{c.rated_current_ma}} mA ｜ ${{c.length_mm}} mm`],
      ["线色 / 信号提示", `${{esc(c.wire_color || "-")}} / ${{esc(c.signal_hint || "-")}}`],
      ["双绞 / 屏蔽", `${{esc(c.twisted_pair_group || "-")}} / ${{esc(c.shield_of || "-")}}`],
      ["改前连接 (Before)", `<code>${{esc(fmtTerms(bc))}}</code>`],
      ["改后连接 (After)", `<code>${{esc(fmtTerms(ac))}}</code>`],
      ["改针动作", mv.length ? esc(mv.map(m => m.end_id + ": " + m.action + " " + (m.from_cavity||"-") + "->" + (m.to_cavity||"-") + " (cost=" + m.cost + ")").join("; ")) : "无变更 (保留原位)"],
      ["通断实测状态", esc(contTxt)]
    ]);
    htmlStr += renderRecheckCard();
    document.getElementById("drawer-body").innerHTML = htmlStr;
  }}

  function renderRecheckCard() {{
    const rc = DATA.recheck;
    if (!rc) return `<h3>独立复核证明</h3><p style="color:#92400e;">未执行独立复核。</p>`;
    return `<h3>独立复核与认知诚实摘要</h3>` + kvTable([
      ["复核状态", rc.passed ? "PASSED (独立并查集+证书核验通过)" : "FAILED"],
      ["合并网络 / S0-S2", `nets=${{rc.merged_net_count}} ｜ S0=${{rc.s0_findings_count}}, S1=${{rc.s1_findings_count}}, S2=${{rc.s2_findings_count}}`],
      ["对偶 / Hall 证书", `dual=${{rc.dual_verified}} ｜ hall=${{rc.hall_verified}}`],
      ["证据等级 / 通断", `<code>${{esc(DATA.workspace.evidence_tier)}}</code> ｜ <code>${{esc(DATA.workspace.continuity_status)}}</code>`],
      ["摘要说明", esc(rc.detail || "-")]
    ]);
  }}

  function bindInteractions() {{
    document.querySelectorAll("#svg-host .cavity-hit").forEach(el => el.addEventListener("click", () => showPinDrawer(el)));
    document.querySelectorAll("#svg-host .wire-hit").forEach(el => el.addEventListener("click", () => showWireDrawer(el)));
  }}

  document.querySelectorAll("#mode-group button").forEach(btn => {{
    btn.addEventListener("click", () => {{
      state.mode = btn.dataset.mode;
      document.querySelectorAll("#mode-group button").forEach(b => b.classList.toggle("active", b === btn));
      buildSvg();
    }});
  }});
  document.querySelectorAll("#face-group button").forEach(btn => {{
    btn.addEventListener("click", () => {{
      state.face = btn.dataset.face;
      document.querySelectorAll("#face-group button").forEach(b => b.classList.toggle("active", b === btn));
      buildSvg();
    }});
  }});
  document.getElementById("sel-board").addEventListener("change", e => {{
    state.boardId = e.target.value;
    buildSvg();
  }});
  document.getElementById("sel-solution").addEventListener("change", e => {{
    state.solIdx = parseInt(e.target.value, 10) || 0;
    buildSvg();
  }});
  document.getElementById("btn-print").addEventListener("click", () => window.print());

  bindInteractions();
  const initSol = DATA.solutions[0];
  if (initSol && (initSol.after_topology || initSol.before_topology)) {{
    const base = initSol.after_topology || initSol.before_topology;
    const rEnds = base.ends.filter(e => e.end_id !== DATA.order.host_end_id);
    renderBanner(initSol, rEnds, rEnds.length === 1);
  }}
}})();
</script>
</body>
</html>
"""
