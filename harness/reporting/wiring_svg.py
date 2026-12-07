"""Deterministic static SVG wiring comparison renderer with zero-overlap label placement."""

from __future__ import annotations

import html
from typing import Any

from .viewer_payload import SIGNAL_PALETTE, classify_signal_style
from .wiring_svg_helpers import (
    collect_overlays as _collect_overlays,
    render_wire_pills as _render_wire_pills,
    resolve_end_board as _resolve_end_board,
    slot_metrics as _slot_metrics,
    trunc as _trunc,
)

_FACE_LABELS: dict[str, str] = {
    "mating_face": "插合面 (Mating Face)",
    "wire_side": "导线进入面 / 线侧 (Wire Side, 镜像)",
    "mounting_surface": "PCB 安装面 (Mounting Surface)",
    "solder_side": "PCB 焊接面 (Solder Side, 镜像)",
}
_MODE_LABELS: dict[str, str] = {
    "diff": "Diff 对比视图（虚线=改前 / 实线=改后）",
    "before": "Before 改前原始线序",
    "after": "After 改后目标线序",
}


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
        left_ends, right_ends = [base_topo["ends"][0]], base_topo["ends"][1:]
    single_target = len(right_ends) == 1

    max_circ = max((max(1, e.get("circuits") or 4) for e in base_topo["ends"]), default=4)
    for e in base_topo["ends"]:
        spec = payload["housing_specs"].get(e["housing_part"])
        if spec:
            max_circ = max(max_circ, spec["circuits"])
    slot_step, box_w, box_h, font_sz = _slot_metrics(max_circ)

    canvas_w, top_margin, bottom_margin, housing_gap = 1240, 104, 64, 92

    def _housing_height(end_obj: dict[str, Any]) -> int:
        spec = payload["housing_specs"].get(end_obj["housing_part"])
        view = spec["views"].get(active_face, spec["views"]["mating_face"]) if spec else None
        count = len(view["order"]) if view else max(1, end_obj.get("circuits") or 4)
        return max(1, count) * slot_step + 56

    left_total_h = sum(_housing_height(e) for e in left_ends) + housing_gap * max(0, len(left_ends) - 1)
    right_total_h = sum(_housing_height(e) for e in right_ends) + housing_gap * max(0, len(right_ends) - 1)
    content_h = max(left_total_h, right_total_h, 200)
    canvas_h = top_margin + content_h + bottom_margin

    s0_cavities, s0_conductors, s1_conductors, conflict_cavities, phys_locks, empty_locks = _collect_overlays(
        payload, sol, left_ends, right_ends, active_mode, active_target, single_target, before_topo, after_topo,
    )

    parts: list[str] = [
        f'<svg id="wiring-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_w} {canvas_h}" '
        f'width="100%" style="max-width:{canvas_w}px;height:auto;display:block;margin:0 auto;">',
        '<defs><marker id="arrow-dir" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" '
        'orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/></marker></defs>',
        f'<rect x="0" y="0" width="{canvas_w}" height="{canvas_h}" rx="8" fill="#ffffff"/>',
        f'<rect x="394" y="{top_margin - 12}" width="452" height="{content_h + 24}" rx="8" fill="#f8fafc" stroke="#d8e0ea" stroke-width="1"/>',
        f'<rect x="400" y="{top_margin - 6}" width="440" height="{content_h + 12}" rx="5" fill="none" stroke="#e6ecf2" stroke-width="1" stroke-dasharray="2 4"/>',
        f'<text x="20" y="28" font-size="13" font-weight="700" fill="#0f172a">'
        f'视角：{esc(_FACE_LABELS.get(active_face, active_face))} ｜ 模式：{esc(_MODE_LABELS.get(active_mode, active_mode))}</text>',
        f'<text x="{canvas_w - 20}" y="28" text-anchor="end" font-size="13" fill="#475569">'
        f'线束 {esc(sol["harness_id"])} ｜ 判定 {esc(sol["verdict"])} ｜ 动针 {sol["moved_terminals"]} ｜ 点击任意针脚/导线查看证据链</text>',
    ]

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
            h_box = max(1, sum(len(r) for r in grid)) * slot_step + 56
            hx = (272 if side == "left" else 852) if rows >= 2 else (292 if side == "left" else 872)
            hw, hy = (116 if rows >= 2 else 76), y_cursor

            bid, cref = _resolve_end_board(payload, eid, active_target, single_target)
            bconn = payload["boards"].get(bid, {}).get("connectors", {}).get(cref) if bid else None
            pins_map = bconn["pins"] if bconn else {}

            title_x = hx + hw / 2.0
            board_label = f"{bid}.{cref}" if bid else (end_obj.get("board_slot") or eid)
            parts.append(
                f'<text data-role="conn-title" data-end="{esc(eid)}" x="{title_x:.1f}" y="{hy - 40:.1f}" '
                f'text-anchor="middle" font-size="13" font-weight="700" fill="#0f172a">端 {esc(eid)} · {esc(board_label)}</text>'
            )
            parts.append(
                f'<text data-role="conn-subtitle" data-end="{esc(eid)}" x="{title_x:.1f}" y="{hy - 22:.1f}" '
                f'text-anchor="middle" font-size="11" fill="#475569">'
                f'{esc(end_obj["housing_part"])} ({esc(spec["pitch_text"] if spec else "-")}){" [镜像]" if mirrored else ""}</text>'
            )
            parts.append(
                f'<rect data-role="housing-body" data-end="{esc(eid)}" x="{hx}" y="{hy:.1f}" width="{hw}" '
                f'height="{h_box:.1f}" rx="10" fill="#ffffff" stroke="#1e293b" stroke-width="2"/>'
            )
            parts.append(
                f'<rect x="{hx + 4}" y="{hy + 4:.1f}" width="{hw - 8}" height="{h_box - 8:.1f}" rx="7" '
                'fill="#f8fafc" stroke="#e6ecf2" stroke-width="1"/>'
            )
            boss_y = (hy + h_box - 2) if mirrored else (hy - 6)
            parts.append(
                f'<rect data-role="key-boss" data-end="{esc(eid)}" x="{hx + hw / 2 - 14:.1f}" y="{boss_y:.1f}" width="28" height="8" rx="3" fill="#dc2626" stroke="#ffffff" stroke-width="1"/>'
            )
            key_lbl_y = (hy + h_box + 22) if mirrored else (hy + 16)
            parts.append(
                f'<text data-role="key-label" data-end="{esc(eid)}" x="{title_x:.1f}" y="{key_lbl_y:.1f}" '
                f'text-anchor="middle" font-size="10" font-weight="600" fill="#b91c1c">KEY: {esc(_trunc(key_feature, 18))}</text>'
            )

            arr_x = (hx - 8) if side == "left" else (hx + hw + 8)
            y_a1, y_a2 = (hy + h_box - 18, hy + 32) if mirrored else (hy + 32, hy + h_box - 18)
            parts.append(
                f'<line x1="{arr_x}" y1="{y_a1:.1f}" x2="{arr_x}" y2="{y_a2:.1f}" stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-dir)"/>'
            )

            cols = max((len(r) for r in grid), default=1)
            for c_idx in range(cols):
                for r_idx in range(rows):
                    if c_idx >= len(grid[r_idx]):
                        continue
                    cav = grid[r_idx][c_idx]
                    cy = hy + 34 + (c_idx * rows + r_idx) * slot_step + slot_step / 2.0
                    cx = (hx + 30 + ((rows - 1 - r_idx) if mirrored else r_idx) * 56) if rows >= 2 else (hx + hw / 2.0)

                    pin = pins_map.get(cav)
                    is_empty_lock, is_phys_lock = (eid, cav) in empty_locks, (eid, cav) in phys_locks
                    is_s0, is_conflict = (eid, cav) in s0_cavities, (eid, cav) in conflict_cavities
                    is_nc = pin is not None and pin["style_key"] == "NC"
                    fill = pin["bg_color"] if pin else "#ffffff"
                    stroke = "#dc2626" if is_s0 else (pin["color"] if pin else "#64748b")
                    dash = ' stroke-dasharray="3 2"' if (is_nc or is_empty_lock or is_conflict) else ""
                    sw = "2.5" if (is_s0 or is_conflict) else "1.5"
                    wire_x = (hx + hw) if side == "left" else hx
                    outer_x = (hx - 14) if side == "left" else (hx + hw + 14)
                    parts.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{wire_x:.1f}" y2="{cy:.1f}" stroke="#cbd5e1" stroke-width="1"/>')
                    parts.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{outer_x:.1f}" y2="{cy:.1f}" stroke="#cbd5e1" stroke-width="1"/>')
                    parts.append(
                        f'<g class="cavity-hit{" s0-pulse" if is_s0 else ""}" data-kind="pin" data-end="{esc(eid)}" '
                        f'data-board="{esc(bid or "")}" data-conn="{esc(cref)}" data-cavity="{esc(cav)}" style="cursor:pointer;">'
                    )
                    if is_s0 or is_conflict:
                        parts.append(
                            f'<rect x="{cx - box_w / 2 - 3:.1f}" y="{cy - box_h / 2 - 3:.1f}" width="{box_w + 6}" '
                            f'height="{box_h + 6}" rx="6" fill="none" stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4 2"/>'
                        )
                    parts.append(
                        f'<rect x="{cx - box_w / 2:.1f}" y="{cy - box_h / 2:.1f}" width="{box_w}" height="{box_h}" '
                        f'rx="4" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{dash}/>'
                    )
                    if cav in ("1", "A1"):
                        px0, py0 = cx - box_w / 2, cy - box_h / 2
                        parts.append(f'<polygon points="{px0:.1f},{py0:.1f} {px0 + 7:.1f},{py0:.1f} {px0:.1f},{py0 + 7:.1f}" fill="#d97706"/>')
                    parts.append(
                        f'<text x="{cx:.1f}" y="{cy + font_sz * 0.35:.1f}" text-anchor="middle" '
                        f'font-size="{font_sz}" font-weight="700" fill="#0f172a">{esc(cav)}</text>'
                    )
                    icon_x = cx + box_w / 2 + 5 if side == "left" else cx - box_w / 2 - 11
                    if is_phys_lock:
                        parts.append(
                            f'<g transform="translate({icon_x:.1f},{cy - 6:.1f})" class="lock-icon">'
                            '<rect x="1" y="5" width="8" height="6" rx="1" fill="#b91c1c"/>'
                            '<path d="M2.5 5 V3 A2.5 2.5 0 0 1 7.5 3 V5" fill="none" stroke="#b91c1c" stroke-width="1.5"/></g>'
                        )
                    elif is_empty_lock:
                        parts.append(
                            f'<g transform="translate({icon_x:.1f},{cy - 6:.1f})" class="empty-lock-icon">'
                            '<circle cx="5" cy="6" r="4.5" fill="#ffffff" stroke="#b91c1c" stroke-width="1.4"/>'
                            '<line x1="2" y1="9" x2="8" y2="3" stroke="#b91c1c" stroke-width="1.4"/></g>'
                        )
                    anchor_align = "end" if side == "left" else "start"
                    if pin is not None:
                        dev_tag = pin["device_pins"][0] if pin["device_pins"] else f"P{pin['pad_id']}"
                        volt_short = ""
                        if pin["protocol"] == "PWR" and pin["voltage_nom_mv"] is not None:
                            mv = pin["voltage_nom_mv"]
                            volt_short = f" {mv // 1000}V" if mv % 1000 == 0 else f" {mv / 1000:.1f}V"
                        lbl = _trunc(f"{pin['net_name']}{volt_short} · {dev_tag}", 28)
                        dot_x = (outer_x - 6) if side == "left" else (outer_x + 6)
                        txt_x = (outer_x - 14) if side == "left" else (outer_x + 14)
                        parts.append(f'<circle cx="{dot_x:.1f}" cy="{cy:.1f}" r="3.5" fill="{pin["color"]}"/>')
                        parts.append(
                            f'<text x="{txt_x:.1f}" y="{cy + font_sz * 0.34:.1f}" text-anchor="{anchor_align}" '
                            f'font-size="{font_sz}" font-weight="600" fill="{pin["text_color"]}">{esc(lbl)}</text>'
                        )
                    else:
                        txt_x = (outer_x - 8) if side == "left" else (outer_x + 8)
                        parts.append(
                            f'<text x="{txt_x:.1f}" y="{cy + font_sz * 0.34:.1f}" text-anchor="{anchor_align}" '
                            f'font-size="{font_sz}" fill="#64748b">空/未连接</text>'
                        )
                    parts.append("</g>")
                    anchors[(eid, cav)] = {"cx": cx, "cy": cy, "wire_x": wire_x, "side": side, "pin": pin}
            y_cursor += h_box + housing_gap

    _draw_side(left_ends, "left", left_total_h)
    _draw_side(right_ends, "right", right_total_h)

    before_conds = {c["conductor_id"]: c for c in (before_topo["conductors"] if before_topo else [])}
    after_conds = {c["conductor_id"]: c for c in (after_topo["conductors"] if after_topo else [])}
    all_cids = sorted(set(before_conds) | set(after_conds))

    def _wire_color(cond: dict[str, Any]) -> str:
        for t in cond["terminals"]:
            info = anchors.get((t["end_id"], t["cavity_id"]))
            if info and info["pin"]:
                return str(info["pin"]["color"])
        return SIGNAL_PALETTE[classify_signal_style(None, cond.get("signal_hint", ""))]["stroke"]

    layer_ghost: list[str] = []
    layer_normal: list[str] = []
    layer_changed: list[str] = []
    layer_s0: list[str] = []
    pill_specs: list[dict[str, Any]] = []

    def _render_wire_geom(
        cond: dict[str, Any], idx: int, *, is_before_ghost: bool = False, is_changed: bool = False, change_tag: str = "",
    ) -> None:
        cid = cond["conductor_id"]
        pts = [(t, anchors[(t["end_id"], t["cavity_id"])]) for t in cond["terminals"]
               if not t.get("parked") and (t["end_id"], t["cavity_id"]) in anchors]
        if not pts:
            return
        is_s0_w, is_s1_w = (cid in s0_conductors) and not is_before_ghost, (cid in s1_conductors) and not is_before_ghost
        stroke = "#dc2626" if is_s0_w else _wire_color(cond)
        if is_before_ghost:
            sw, dash, opacity = 2.0, ' stroke-dasharray="6 4"', "0.38"
            cls, target_layer = "wire-hit wire-before", layer_ghost
        else:
            sw = 3.6 if is_s0_w else (3.4 if is_changed else 2.1)
            dash = ' stroke-dasharray="8 3"' if is_s1_w else (' stroke-dasharray="4 3"' if cond.get("shield_of") else "")
            opacity = "0.95"
            cls = "wire-hit wire-after" + (" s0-pulse" if is_s0_w else "") + (" wire-changed" if is_changed else "")
            target_layer = layer_s0 if is_s0_w else (layer_changed if is_changed else layer_normal)

        spread = ((idx % 7) - 3) * 18
        seg: list[str] = [f'<g class="{cls}" data-kind="wire" data-cid="{esc(cid)}" style="cursor:pointer;">']
        if len(pts) == 1:
            _, a0 = pts[0]
            dx = 60 if a0["side"] == "left" else -60
            x1, y1 = a0["wire_x"], a0["cy"]
            seg.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x1 + dx:.1f}" y2="{y1:.1f}" stroke="{stroke}" stroke-width="{sw}" stroke-dasharray="4 3" opacity="{opacity}"/>')
            seg.append(f'<circle cx="{x1 + dx:.1f}" cy="{y1:.1f}" r="4" fill="#ffffff" stroke="{stroke}" stroke-width="1.8"/>')
        elif len(pts) == 2:
            (_, a0), (_, a1) = pts[0], pts[1]
            x1, y1, x2, y2 = float(a0["wire_x"]), float(a0["cy"]), float(a1["wire_x"]), float(a1["cy"])
            c1x, c2x = x1 + (x2 - x1) * 0.38 + spread, x1 + (x2 - x1) * 0.62 + spread
            d_path = f"M {x1:.1f} {y1:.1f} C {c1x:.1f} {y1:.1f}, {c2x:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
            seg.append(f'<path d="{d_path}" fill="none" stroke="transparent" stroke-width="11"/>')
            seg.append(f'<path d="{d_path}" fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{dash} opacity="{opacity}"/>')
            if (is_changed or is_s0_w) and not is_before_ghost:
                badge_txt = f"S0! {cid}" if is_s0_w else (change_tag or cid)
                pill_specs.append({
                    "cid": cid, "text": badge_txt, "w": max(54.0, len(badge_txt) * 6.8 + 16.0), "h": 18.0,
                    "fill": "#dc2626" if is_s0_w else "#1d4ed8", "is_s0": is_s0_w,
                    "curve": (x1, y1, c1x, y1, c2x, y2, x2, y2),
                })
        else:
            hub_x, hub_y = 610.0 + spread * 0.7, sum(p[1]["cy"] for p in pts) / len(pts)
            for _, a in [p for p in pts if p[1]["side"] == "left"] + [p for p in pts if p[1]["side"] == "right"]:
                x1, y1 = float(a["wire_x"]), float(a["cy"])
                cx_mid = (x1 + hub_x) / 2.0
                d_path = f"M {x1:.1f} {y1:.1f} C {cx_mid:.1f} {y1:.1f}, {cx_mid:.1f} {hub_y:.1f}, {hub_x:.1f} {hub_y:.1f}"
                seg.append(f'<path d="{d_path}" fill="none" stroke="transparent" stroke-width="11"/>')
                seg.append(f'<path d="{d_path}" fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{dash} opacity="{opacity}"/>')
            seg.append(f'<circle cx="{hub_x:.1f}" cy="{hub_y:.1f}" r="5.5" fill="{stroke}" stroke="#ffffff" stroke-width="1.5"/>')
            if not is_before_ghost:
                seg.append(f'<text x="{hub_x:.1f}" y="{hub_y - 9:.1f}" text-anchor="middle" font-size="9" font-weight="700" fill="{stroke}">Y:{esc(cid)}</text>')
        seg.append("</g>")
        target_layer.append("".join(seg))

    def _term_sig(cond: dict[str, Any] | None) -> tuple[tuple[str, str, bool], ...]:
        if cond is None:
            return ()
        return tuple(sorted((t["end_id"], t["cavity_id"], bool(t.get("parked"))) for t in cond["terminals"]))

    for idx, cid in enumerate(all_cids):
        bc, ac = before_conds.get(cid), after_conds.get(cid)
        changed = _term_sig(bc) != _term_sig(ac)
        if active_mode == "before":
            if bc is not None:
                _render_wire_geom(bc, idx, is_before_ghost=False, is_changed=False)
        elif active_mode == "after":
            if ac is not None:
                _render_wire_geom(ac, idx, is_before_ghost=False, is_changed=changed)
        else:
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
    _render_wire_pills(parts, pill_specs, top_margin, bottom_margin, canvas_h)
    parts.append("</svg>")
    return "".join(parts)
