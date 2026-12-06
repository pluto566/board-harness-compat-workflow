"""Helper utilities for deterministic static SVG wiring comparison rendering."""

from __future__ import annotations

import html
from typing import Any


def slot_metrics(max_circuits: int) -> tuple[int, int, int, float]:
    """Return (slot_step, box_w, box_h, font_size) guaranteeing zero text overlap."""
    if max_circuits <= 6:
        return (52, 36, 26, 11.0)
    if max_circuits <= 16:
        return (36, 34, 22, 10.5)
    if max_circuits <= 40:
        return (28, 32, 20, 9.8)
    return (24, 28, 18, 9.0)


def trunc(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def resolve_end_board(
    payload: dict[str, Any], end_id: str, target_board_id: str | None, single_target_end: bool,
) -> tuple[str | None, str]:
    order_info = payload["order"]
    if end_id == order_info["host_end_id"]:
        return order_info["host_board_id"], order_info["host_connector_ref"]
    if single_target_end and target_board_id and target_board_id in payload["boards"]:
        for tb in payload["target_boards"]:
            if tb["board_id"] == target_board_id:
                return tb["board_id"], tb["connector_ref"]
        conns = list(payload["boards"][target_board_id]["connectors"].keys())
        return target_board_id, (conns[0] if conns else "J1")
    bid = order_info.get("target_end_defaults", {}).get(end_id)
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


def bezier_pt(
    x1: float, y1: float, c1x: float, c1y: float, c2x: float, c2y: float, x2: float, y2: float, t: float,
) -> tuple[float, float]:
    u = 1.0 - t
    bx = (u ** 3) * x1 + 3.0 * (u ** 2) * t * c1x + 3.0 * u * (t ** 2) * c2x + (t ** 3) * x2
    by = (u ** 3) * y1 + 3.0 * (u ** 2) * t * c1y + 3.0 * u * (t ** 2) * c2y + (t ** 3) * y2
    return bx, by


def collect_overlays(
    payload: dict[str, Any],
    sol: dict[str, Any],
    left_ends: list[dict[str, Any]],
    right_ends: list[dict[str, Any]],
    active_mode: str,
    active_target: str | None,
    single_target: bool,
    before_topo: dict[str, Any] | None,
    after_topo: dict[str, Any] | None,
) -> tuple[set[tuple[str, str]], set[str], set[str], set[tuple[str, str]], set[tuple[str, str]], set[tuple[str, str]]]:
    haz_state = "before" if active_mode == "before" else "after"
    s0_cavities: set[tuple[str, str]] = set()
    s0_conductors: set[str] = set()
    s1_conductors: set[str] = set()
    conflict_cavities: set[tuple[str, str]] = set()
    s0_net_groups: list[set[str]] = []

    end_pin_maps: dict[str, dict[str, Any]] = {}
    for end_obj in left_ends + right_ends:
        eid = end_obj["end_id"]
        bid, cref = resolve_end_board(payload, eid, active_target, single_target)
        bconn = payload["boards"].get(bid, {}).get("connectors", {}).get(cref) if bid else None
        end_pin_maps[eid] = bconn["pins"] if bconn else {}

    for end_obj in right_ends:
        bid, _ = resolve_end_board(payload, end_obj["end_id"], active_target, single_target)
        if not bid:
            continue
        haz = payload["hazards"].get(f"{sol['harness_id']}|{bid}|{haz_state}")
        if not haz:
            continue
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

    active_topo_for_s0 = before_topo if active_mode == "before" else (after_topo or before_topo)
    if active_topo_for_s0 is not None:
        for cond in active_topo_for_s0["conductors"]:
            cid = cond["conductor_id"]
            active_terms = [t for t in cond["terminals"] if not t.get("parked")]
            matched = cid in s0_conductors or any((t["end_id"], t["cavity_id"]) in s0_cavities for t in active_terms)
            if not matched and s0_net_groups:
                wire_nets = {
                    str(p["net_name"])
                    for t in active_terms
                    for p in (end_pin_maps.get(t["end_id"], {}).get(t["cavity_id"]),)
                    if p and p.get("net_name")
                }
                matched = any(len(ng) >= 2 and ng.issubset(wire_nets) for ng in s0_net_groups)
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

    return s0_cavities, s0_conductors, s1_conductors, conflict_cavities, phys_locks, empty_locks


def render_wire_pills(
    parts: list[str], pill_specs: list[dict[str, Any]], top_margin: int, bottom_margin: int, canvas_h: int,
) -> None:
    esc = html.escape
    pill_specs.sort(
        key=lambda p: (not p["is_s0"], round((p["curve"][1] + p["curve"][7]) / 2.0, 1), round(p["curve"][1], 1), p["cid"])
    )
    placed_pills: list[tuple[float, float, float, float]] = []
    min_py, max_py = float(top_margin + 8), float(canvas_h - bottom_margin - 8)
    dy_cands = (0.0, -13.0, 13.0, -25.0, 25.0, -37.0, 37.0, -50.0, 50.0)
    for p in pill_specs:
        x1, y1, c1x, c1y, c2x, c2y, x2, y2 = p["curve"]
        bw, bh = p["w"], p["h"]
        if y1 < y2 - 1.0:
            t_cands: tuple[float, ...] = (0.34, 0.24, 0.42, 0.66, 0.76, 0.18, 0.82, 0.50)
        elif y1 > y2 + 1.0:
            t_cands = (0.66, 0.76, 0.58, 0.34, 0.24, 0.82, 0.18, 0.50)
        else:
            t_cands = (0.50, 0.36, 0.64, 0.24, 0.76, 0.18, 0.82)
        min_px, max_px = 404.0 + bw / 2.0, 836.0 - bw / 2.0

        def _collides(cx_v: float, cy_v: float) -> bool:
            return any(
                abs(cx_v - px) < (bw + pw) / 2.0 + 8.0 and abs(cy_v - py) < (bh + ph) / 2.0 + 4.0
                for px, py, pw, ph in placed_pills
            )

        chosen: tuple[float, float, float, float] | None = None
        for dy in dy_cands:
            for t in t_cands:
                ax, ay = bezier_pt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t)
                cx_v, cy_v = max(min_px, min(max_px, ax)), max(min_py, min(max_py, ay + dy))
                if not _collides(cx_v, cy_v):
                    chosen = (cx_v, cy_v, ax, ay)
                    break
            if chosen is not None:
                break
        if chosen is None:
            ax, ay = bezier_pt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t_cands[0])
            chosen = (max(min_px, min(max_px, ax)), max(min_py, min(max_py, ay)), ax, ay)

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
            f'font-weight="700" fill="#ffffff">{esc(p["text"])}</text></g>'
        )
