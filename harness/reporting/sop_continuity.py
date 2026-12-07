"""Continuity status resolution and alert rendering shared by SOP and Viewer."""

from __future__ import annotations

import html
from typing import Any

from ..contracts import ContinuityMeasurement, HarnessTopologyV2, WorkspaceEvidenceV2
from ..evidence.continuity import workspace_continuity_status
from .viewer_payload import compute_continuity_status

_SOP_BADGE_CLASS = {
    "measured": "badge-pass",
    "failed": "badge-unsat",
    "partial": "badge-warn",
    "unmeasured": "badge-warn",
}

_VIEWER_BADGE_CLASS = {
    "measured": "b-pass",
    "failed": "b-unsat",
    "partial": "b-warn",
    "unmeasured": "b-warn",
}


def resolve_continuity_status(
    workspace: WorkspaceEvidenceV2,
    harness_id: str | None,
    topology: HarnessTopologyV2 | None = None,
) -> str:
    """Resolve authoritative continuity status ('failed'|'partial'|'measured'|'unmeasured').

    Uses `workspace_continuity_status(workspace, harness_id)` as the single source of truth;
    only when the inventory tier is still `'unmeasured'` while matching raw measurement records
    exist does it fall back to `compute_continuity_status` so SOP and Viewer never diverge.
    """
    inv_map = workspace.inventory_map()
    target_hid = harness_id if (harness_id and harness_id in inv_map) else None
    ws_status = workspace_continuity_status(workspace, target_hid)
    if ws_status != "unmeasured":
        return ws_status
    if harness_id and any(m.harness_id == harness_id for m in workspace.continuity_measurements):
        computed, _ = compute_continuity_status(workspace, harness_id, topology)
        return computed
    return ws_status


def continuity_badge_class(status: str, *, viewer: bool = False) -> str:
    """Return CSS badge class for continuity status in SOP or Viewer HTML."""
    mapping = _VIEWER_BADGE_CLASS if viewer else _SOP_BADGE_CLASS
    return mapping.get(status, "b-warn" if viewer else "badge-warn")


def _relevant_measurements(workspace: WorkspaceEvidenceV2, harness_id: str | None) -> list[ContinuityMeasurement]:
    if not harness_id:
        return list(workspace.continuity_measurements)
    return [m for m in workspace.continuity_measurements if m.harness_id == harness_id]


def _collect_fault_details(workspace: WorkspaceEvidenceV2, harness_id: str | None) -> dict[str, Any]:
    relevant = _relevant_measurements(workspace, harness_id)
    failed_records = [m for m in relevant if not m.all_passed]
    latest = failed_records[-1] if failed_records else (relevant[-1] if relevant else None)
    open_faults: list[str] = []
    short_faults: list[str] = []
    if latest is not None:
        open_faults.extend(latest.open_faults)
        short_faults.extend(latest.short_faults)
    return {
        "latest": latest,
        "open_faults": open_faults,
        "short_faults": short_faults,
    }


def render_continuity_alert_html(
    workspace: WorkspaceEvidenceV2,
    harness_id: str | None,
    status: str,
) -> str:
    """Render prominent HTML alert banner for failed or partial continuity states."""
    esc = html.escape
    if status == "failed":
        info = _collect_fault_details(workspace, harness_id)
        latest: ContinuityMeasurement | None = info["latest"]
        meta_parts: list[str] = []
        if latest is not None:
            meta_parts.append(f"回执 <code>{esc(latest.measurement_id)}</code>")
            if latest.operator:
                meta_parts.append(f"操作员 {esc(latest.operator)}")
            if latest.instrument:
                meta_parts.append(f"仪表 {esc(latest.instrument)}")
        meta_html = f"<p class='muted'>{' ｜ '.join(meta_parts)}</p>" if meta_parts else ""
        fault_items: list[str] = [
            f"<li><strong>[开路/超阻]</strong> {esc(item)}</li>" for item in info["open_faults"]
        ] + [
            f"<li><strong>[未声明短路]</strong> {esc(item)}</li>" for item in info["short_faults"]
        ]
        fault_list = f"<ul>{''.join(fault_items)}</ul>" if fault_items else ""
        return (
            '<section class="stop-box" data-continuity-alert="failed">'
            "<h2>STOP · 通断实测未通过，严禁上电或放行（failed）</h2>"
            "<p>台架通断回执存在开路、接触电阻超限或未声明短路故障，不可按已实测状态放行，必须返工排查并重新回导全通过回执。</p>"
            f"{meta_html}{fault_list}</section>"
        )
    if status == "partial":
        info = _collect_fault_details(workspace, harness_id)
        latest = info["latest"]
        pair_count = len(latest.pairs) if latest is not None else 0
        detail = (
            f"当前回执 <code>{esc(latest.measurement_id)}</code> 仅完成 {pair_count} 组端子对实测，"
            if latest is not None
            else "当前仅完成部分端子对通断实测，"
        )
        return (
            '<section class="warn-box" data-continuity-alert="partial">'
            "<h2>警告 · 通断实测不完整，严禁按已实测放行（partial）</h2>"
            f"<p>{detail}仍有声明导通对未覆盖。请补全第 6 节全部端子对实测并重新回导 <code>continuity-receipt/1</code> 回执后再放行。</p>"
            "</section>"
        )
    return ""


def render_continuity_alert_md(
    workspace: WorkspaceEvidenceV2,
    harness_id: str | None,
    status: str,
) -> list[str]:
    """Render Markdown warning lines for failed or partial continuity states."""
    if status == "failed":
        info = _collect_fault_details(workspace, harness_id)
        lines = [
            "> **【STOP · 通断实测未通过（failed）】** 台架通断回执检出开路、超阻或未声明短路故障，严禁上电放行！",
        ]
        for item in info["open_faults"]:
            lines.append(f"> - [开路/超阻] {item}")
        for item in info["short_faults"]:
            lines.append(f"> - [未声明短路] {item}")
        lines.append("")
        return lines
    if status == "partial":
        return [
            "> **【警告 · 通断实测不完整（partial）】** 当前仅完成部分端子对实测，严禁按已实测状态放行，请补全全部导通对实测并重新回导回执。",
            "",
        ]
    return []
