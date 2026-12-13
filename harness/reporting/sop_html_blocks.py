"""Modular HTML5 section block helpers for Rework SOP rendering."""

from __future__ import annotations

import html
from collections.abc import Sequence
from typing import Any


def render_recrimp_bom_block(recrimp_summary: dict[str, Any]) -> str:
    """Render recrimp_new terminal BOM summary table when recrimp_new mode is active."""
    if not recrimp_summary.get("enabled"):
        return ""
    esc = html.escape
    total = int(recrimp_summary.get("total_new_crimps", 0))
    items: Sequence[dict[str, Any]] = recrimp_summary.get("items", ())
    rows = "".join(
        f"<tr><td><code>{esc(str(it['end_id']))}</code></td>"
        f"<td><code>{esc(str(it['terminal_part']))}</code></td>"
        f"<td><strong>{int(it['count'])}</strong> 个</td></tr>"
        for it in items
    )
    table_html = (
        '<div class="table-wrap"><table><thead><tr><th>端别</th><th>压接端子料号</th>'
        f"<th>需新压接数量</th></tr></thead><tbody>{rows}</tbody></table></div>"
        if rows
        else "<p class='muted'>当前方案无需退插/新增端子（0 个新端子）。</p>"
    )
    return (
        '<div class="warn-box recrimp-bom-box">'
        "<h3>【重压新端子模式 (recrimp_new)】新增压接端子备料清单</h3>"
        "<p>本次改针采用 <code>recrimp_new</code> 工艺，原退针端子一律报废剪断，"
        f"严禁回插旧端子。共需新压接端子：<strong>{total}</strong> 个。</p>"
        f"{table_html}</div>"
    )


def render_recrimp_steps_banner(recrimp_summary: dict[str, Any]) -> str:
    """Render recrimp_new warning banner above rework step table."""
    if not recrimp_summary.get("enabled"):
        return ""
    total = int(recrimp_summary.get("total_new_crimps", 0))
    return (
        '<div class="warn-box recrimp-step-banner">'
        "<strong>【重压新端子模式】</strong> 原退针端子报废，严禁回插旧端子，须剪断重压新端子"
        f"（本次共需准备 <strong>{total}</strong> 个新端子）。</div>"
    )


def render_lcsc_bom_copy_block(lcsc_bom_items: Sequence[dict[str, str]]) -> str:
    """Render offline copyable LCSC BOM part list when items exist (zero external URLs)."""
    if not lcsc_bom_items:
        return ""
    esc = html.escape
    lines = [
        f"端{it['end_id']} | {it['role']} | 型号:{it['part_number']} | LCSC:{it['lcsc_part']}"
        for it in lcsc_bom_items
    ]
    rows = min(6, max(2, len(lines)))
    return (
        '<div class="lcsc-bom-box">'
        '<div class="lcsc-bom-head">'
        "<strong>立创商城料号清单（离线可复制）</strong>"
        '<div class="lcsc-bom-actions no-print">'
        '<button type="button" class="btn btn-secondary" id="btn-copy-lcsc-bom">一键复制立创商城料号清单</button>'
        '<span id="lcsc-copy-feedback" class="muted" role="status" aria-live="polite"></span>'
        "</div></div>"
        f'<textarea id="lcsc-bom-text" class="rc-textarea lcsc-bom-text" readonly rows="{rows}">'
        f"{esc(chr(10).join(lines))}</textarea>"
        "</div>"
    )


def render_csv_paste_panel() -> str:
    """Render offline CSV/TSV resistance paste importer panel for Section 6."""
    return (
        '<div class="csv-paste-panel no-print">'
        '<label class="rc-field">'
        "<span>粘贴 CSV 或制表符数据。默认单位为 mΩ，支持 <code>W1,85</code>、<code>1,95mΩ</code> 和 <code>A:1,B:2,2Ω</code>（2000 mΩ）。"
        "分支线须逐对填写两端孔位，同一测点只填一行。</span>"
        '<div class="csv-paste-row">'
        '<textarea id="rc-paste-csv" class="rc-textarea" rows="3" '
        'placeholder="粘贴万用表导出的多行阻值，如：\nW1,85\nA:2&#9;B:3&#9;120"></textarea>'
        '<button type="button" class="btn btn-secondary" id="btn-apply-csv-res">解析填入阻值</button>'
        "</div></label></div>"
    )
