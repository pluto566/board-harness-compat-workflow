"""Markdown renderer for shop-floor printable Rework SOP."""

from __future__ import annotations

from typing import Any

from ..contracts import (
    HazardAssessment,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .continuity_template import build_continuity_receipt_template
from .sop_continuity import render_continuity_alert_md, resolve_continuity_status
from .sop_planner import ReworkStep, _build_sop_context


def _md_esc(value: object) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def render_rework_sop_md(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
) -> str:
    """Render shop-floor printable Rework SOP in Markdown."""
    ctx = _build_sop_context(workspace, order, solve_result, recheck_proof)
    steps: tuple[ReworkStep, ...] = ctx["steps"]
    before_hazards: list[HazardAssessment] = ctx["before_hazards"]
    after_hazards: list[HazardAssessment] = ctx["after_hazards"]
    locked_rows: list[dict[str, str]] = ctx["locked_rows"]
    recrimp_summary: dict[str, Any] = ctx["recrimp_summary"]
    lcsc_bom_items: list[dict[str, str]] = ctx["lcsc_bom_items"]
    receipt: dict[str, Any] = build_continuity_receipt_template(workspace, order, solve_result)
    continuity_status = resolve_continuity_status(
        workspace,
        ctx["harness_id"],
        ctx["after_topo"] or ctx["before_topo"],
    )

    lines: list[str] = [
        f"# 现场改针作业指导书（Rework SOP — {order.order_id}）",
        "",
        f"- **工单号**: `{order.order_id}`" + (f" — {order.title}" if order.title else ""),
        f"- **线束编号**: `{ctx['harness_id']}` | **判定结果**: `{solve_result.verdict}`",
        f"- **证据等级**: `{workspace.evidence_tier}` | **通断状态**: `{continuity_status}`",
        f"- **快照 ID**: `{workspace.snapshot_id}` | **独立复核**: `{'PASSED' if (recheck_proof and recheck_proof.passed) else ('FAILED' if recheck_proof else 'NOT_RUN')}`",
        "",
    ]
    lines.extend(render_continuity_alert_md(workspace, ctx["harness_id"], continuity_status))

    if solve_result.verdict in ("UNSAT", "NEEDS_CONFIRMATION"):
        lines.extend(
            [
                "> **【STOP · 禁止改针作业】** 当前工单判定为 `"
                + solve_result.verdict
                + "`，严禁按此单直接改针上电！",
                f"> - 阻断原因: {solve_result.reason or (solve_result.unsat_certificate.reason if solve_result.unsat_certificate else '存在未解决冲突或待确认项')}",
                "",
            ]
        )
        if solve_result.unsat_certificate and solve_result.unsat_certificate.relaxations:
            lines.append("### 可行工程松弛建议（MCS）")
            lines.append("")
            for rel in solve_result.unsat_certificate.relaxations:
                lines.append(
                    f"1. **[Rank {rel.rank} / {rel.kind}]** {rel.description}（预估代价 `{rel.estimated_cost}`"
                    + (f"，建议线束 `{rel.suggested_harness_id}`" if rel.suggested_harness_id else "")
                    + "）"
                )
            lines.append("")

    # Section 1: Pre-rework High-Risk Hazards
    lines.append("## 1. 改前误插高危警示（Pre-Rework Hazards）")
    lines.append("")
    risky_before = [h for h in before_hazards if h.max_severity in ("S0", "S1", "S2")]
    if risky_before:
        lines.append("> **【高危警告】严禁在改针完成并完成断电通断实测前，将原库存线束直接插电测试！**")
        lines.append("")
        lines.append("| 危害等级 | 线束 | 目标板卡 | 连接器 | 危害分类 | 根因说明 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for h in risky_before:
            msg = "; ".join(f"[{f.severity}:{f.code}] {f.message}" for f in h.findings) or h.hazard_class
            lines.append(
                f"| **{h.max_severity}** | `{_md_esc(h.harness_id)}` | `{_md_esc(h.board_id)}` "
                f"| `{_md_esc(h.connector_ref)}` | `{_md_esc(h.hazard_class)}` | {_md_esc(msg)} |"
            )
    else:
        lines.append("- 未检出改前 S0/S1/S2 级误插危害（仍须严格断电作业）。")
    risky_after = [h for h in after_hazards if h.max_severity in ("S0", "S1")]
    if risky_after:
        lines.append("")
        lines.append("> **【改后跨版本误插隔离警示】** 改针后的线束严禁误插以下历史/非目标板卡，请在胶壳明显处贴版本色标：")
        for h in risky_after:
            lines.append(f"> - `{h.board_id}.{h.connector_ref}`: **{h.max_severity} ({h.hazard_class})**")
    lines.append("")

    # Section 2: BOM & Wire Specs
    lines.append("## 2. 料号与线规清单（BOM）")
    lines.append("")
    lines.append("| 端别 | 胶壳料号 | 厂商/系列 | 间距 | 排×芯 | 防呆键位 | 对配板端座 | 压接端子料号 | 额定电流 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in ctx["bom_ends"]:
        lines.append(
            f"| `{_md_esc(item['end_id'])}` | `{_md_esc(item['housing_part'])}` "
            f"| {_md_esc(item['manufacturer'])} / {_md_esc(item['series'])} | {_md_esc(item['pitch'])} "
            f"| {_md_esc(item['rows_circuits'])} | `{_md_esc(item['keying_code'])}` ({_md_esc(item['key_feature'])}) "
            f"| `{_md_esc(item['mating_header'])}` | `{_md_esc(item['terminal_parts'])}` | {item['rated_current_ma']} mA |"
        )
    lines.append("")
    lines.append("| 导线号 | 拓扑 | 线色 | 线规 (AWG) | 载流 (mA) | 线长 (mm) | 双绞/屏蔽 | 目标端头连接 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for w in ctx["wire_specs"]:
        tp = w["twisted_pair_group"] if w["twisted_pair_group"] != "-" else (f"SHIELD:{w['shield_of']}" if w["shield_of"] != "-" else "-")
        lines.append(
            f"| `{_md_esc(w['conductor_id'])}` | {w['topology']} | {_md_esc(w['wire_color'])} "
            f"| {w['awg']} AWG | {w['rated_current_ma'] if w['rated_current_ma'] is not None else '待确认'} "
            f"| {w['length_mm']} | {_md_esc(tp)} | `{_md_esc(w['terminals_after'])}` |"
        )
    lines.append("")
    if recrimp_summary.get("enabled"):
        lines.append("### 【重压新端子模式 (recrimp_new)】新增压接端子备料清单")
        lines.append("")
        lines.append(
            f"> 原退针端子报废，严禁回插旧端子，须剪断重压新端子；共需新压接端子 **{recrimp_summary['total_new_crimps']}** 个。"
        )
        if recrimp_summary.get("items"):
            lines.append("")
            lines.append("| 端别 | 压接端子料号 | 需新压接数量 |")
            lines.append("| --- | --- | --- |")
            for it in recrimp_summary["items"]:
                lines.append(f"| `{_md_esc(it['end_id'])}` | `{_md_esc(it['terminal_part'])}` | {it['count']} |")
        lines.append("")
    if lcsc_bom_items:
        lines.append("### 立创商城采购料号清单")
        lines.append("")
        for it in lcsc_bom_items:
            lines.append(f"- 端 `{it['end_id']}` | {it['role']} | 型号 `{it['part_number']}` | LCSC: `{it['lcsc_part']}`")
        lines.append("")

    # Section 3: Dual-View Physical Pin Reading Reference
    lines.append("## 3. 双视角物理读针基准（插合面 vs 线侧，防镜像插反）")
    lines.append("")
    lines.append("> **防错提示**：现场退针与插针通常面对 **【线侧 / 导线进入面 (Wire Side)】**，孔序与 **【插合面 (Mating Face)】** 左右镜像！作业前必须核对壳体 No.1 标记与防呆凸台朝向。")
    lines.append("")
    for dv in ctx["dual_views"]:
        lines.append(
            f"### 端别 `{dv['end_id']}` — `{dv['part_number']}`（{dv['rows']} 排 / {dv['circuits']} 芯，防呆：`{dv['key_feature']}`）"
        )
        lines.append("")
        m_grid = dv["mating_face"]["grid"]
        w_grid = dv["wire_side"]["grid"]
        lines.append(
            f"- **插合面出处**: `{dv['mating_face']['source']}` | **线侧出处**: `{dv['wire_side']['source']}`"
        )
        lines.append("")
        lines.append("| 排号 | 左→右位置 | 插合面 (Mating Face) 物理孔号 | 线侧 / 退针视角 (Wire Side) 物理孔号 |")
        lines.append("| --- | --- | --- | --- |")
        for r_idx in range(max(len(m_grid), len(w_grid))):
            m_row = m_grid[r_idx] if r_idx < len(m_grid) else []
            w_row = w_grid[r_idx] if r_idx < len(w_grid) else []
            cols = max(len(m_row), len(w_row))
            for c_idx in range(cols):
                mc = m_row[c_idx] if c_idx < len(m_row) else "-"
                wc = w_row[c_idx] if c_idx < len(w_row) else "-"
                lines.append(f"| Row {r_idx + 1} | 左起第 {c_idx + 1} 位 | `{mc}` | **`{wc}`** |")
        lines.append("")

    # Section 4: Locked Cavities & PWR/GND Red Prohibition Box
    lines.append("## 4. 锁定孔与电源/地禁动红框区（DO NOT TOUCH）")
    lines.append("")
    if locked_rows:
        lines.append("> **【红框禁动区】** 以下孔位属于物理/视觉锁定、防错空孔或受保护电源/地网络，作业全过程严禁误拔或误插：")
        lines.append("")
        lines.append("| 端别 | 物理孔号 | 禁动类别 | 依据与说明 |")
        lines.append("| --- | --- | --- | --- |")
        for row in locked_rows:
            lines.append(
                f"| `{_md_esc(row['end_id'])}` | **`{_md_esc(row['cavity'])}`** | {_md_esc(row['reason'])} | {_md_esc(row['detail'])} |"
            )
    else:
        lines.append("- 本次工单未声明额外锁孔或受保护电源/地孔位。")
    lines.append("")

    # Section 5: Error-Proof Extraction & Insertion Sequence
    lines.append("## 5. 防错退插作业步序（自动分解置换环）")
    lines.append("")
    if solve_result.verdict == "PASS" and not steps:
        lines.append("- **无需退插改针**：直接复用现成库存线束（0 动针），直接进入第 6 节台架断电通断复检。")
    elif not steps:
        lines.append("- 当前无可执行改针步序。")
    else:
        lines.append("执行前确认：① 全链路已**断电脱板**；② 准备退针器、绝缘暂存槽与线号标签；③ 严格按步序逐一勾选确认。")
        if recrimp_summary.get("enabled"):
            lines.append("")
            lines.append(
                f"> **【重压新端子模式】** 原退针端子报废，严禁回插旧端子，须剪断重压新端子（共需 **{recrimp_summary['total_new_crimps']}** 个新端子）。"
            )
        if any(st.awg_mismatch_warning for st in steps):
            lines.append("")
            lines.append("> **【异线径对调告警】** 同环存在不同线规导线互换，请核对压接端子规格与退针器，严禁混插错压！")
        lines.append("")
        lines.append("| 步序 | 复核 | 端别 | 环/链分组 | 动作阶段 | 导线 (线色) | 线规 / 压接端子 | 源孔位 | 目标孔位 | 防错要点与自锁检查 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        phase_cn = {
            "extract_to_temp": "1. 退至暂存位",
            "move_to_vacant": "2. 移入空孔",
            "insert_from_temp": "3. 暂存回插",
            "park": "退针绝缘封存",
            "remove": "退针移除",
            "add": "新增端子插入",
            "rehouse": "更换胶壳",
        }
        for st in steps:
            wire_lbl = f"`{st.conductor_id}`" + (f" ({st.wire_color})" if st.wire_color else "")
            spec_parts = [p for p in (f"AWG{st.awg}" if st.awg is not None else "", st.terminal_part) if p]
            spec_lbl = f"`{_md_esc(' / '.join(spec_parts))}`" if spec_parts else "-"
            safety_lbl = (
                f"**[异线径告警]** {_md_esc(st.awg_mismatch_warning)}；{_md_esc(st.safety_check)}"
                if st.awg_mismatch_warning
                else _md_esc(st.safety_check)
            )
            lines.append(
                f"| {st.step_no} | [ ] | `{st.end_id}` | `{st.cycle_group}` | {phase_cn.get(st.phase, st.phase)} "
                f"| {wire_lbl} | {spec_lbl} | `{st.from_cavity}` | **`{st.to_cavity}`** | {safety_lbl} |"
            )
    lines.append("")

    # Section 6: Bench Power-Off Continuity Checklist
    lines.append("## 6. 台架断电通断实测点检表（附可回导入模板 `continuity_receipt_template.json`）")
    lines.append("")
    lines.append("1. **导通测试**（万用表低阻档，判定门槛 ≤ 500 mΩ）：")
    lines.append("")
    lines.append("| 序号 | 导线 | 线色 | A 端孔位 | B/分支端孔位 | 信号提示 | 实测阻值 (mΩ) | 判定 (PASS/FAIL) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    branches = {c["conductor_id"] for c in receipt["expected_checks"] if c["is_branch_splice"]}
    for idx, chk in enumerate(receipt["pairs"], start=1):
        branch_note = " (Y分支)" if chk["conductor_id"] in branches else ""
        lines.append(
            f"| {idx} | `{chk['conductor_id']}`{branch_note} | {_md_esc(chk['wire_color'] or '-')} "
            f"| `{chk['end_a']}:{chk['cavity_a']}` | `{chk['end_b']}:{chk['cavity_b']}` "
            f"| {_md_esc(chk['signal_hint'] or '-')} | ______ mΩ | [ ] PASS / [ ] FAIL |"
        )
    lines.append("")
    lines.append("2. **绝缘/防短路必检项**：")
    lines.append("   - [ ] 所有电源孔（PWR）对所有地孔（GND）实测阻值 > 1 MΩ（严防电源对地短路）")
    lines.append("   - [ ] 所有锁定空孔（EMPTY LOCK）目视确认为空且无金属碎屑")
    lines.append("   - [ ] 相邻孔位间无串铜丝/压接毛刺短路（> 1 MΩ）")
    lines.append("   - [ ] 实测完成后填入 `continuity_receipt_template.json` 回导入系统，将 `continuity` 升级为 `measured`。")
    lines.append("")
    lines.append("---")
    lines.append("操作员签字：__________  质检复核：__________  实测万用表编号：__________  日期：__________")
    lines.append("")
    return "\n".join(lines)
