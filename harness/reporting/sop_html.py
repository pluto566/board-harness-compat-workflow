"""Self-contained printable HTML5 renderer for shop-floor Rework SOP."""

from __future__ import annotations

import html
import json
from functools import lru_cache
from importlib import resources
from typing import Any

from ..contracts import (
    HazardAssessment,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .continuity_template import build_continuity_receipt_template
from .sop_planner import ReworkStep, _build_sop_context, cavity_sort_key

@lru_cache(maxsize=8)
def _load_template(filename: str) -> str:
    return resources.files("harness.reporting.templates").joinpath(filename).read_text(encoding="utf-8")


def _safe_embedded_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _render_mini_view_svg(grid: list[list[str]], title: str, key_feature: str, mirrored: bool) -> str:
    """Render compact inline SVG showing physical cavity grid for SOP printouts."""
    rows = max(1, len(grid))
    cols = max((len(r) for r in grid), default=1)
    cell_w = 34 if cols <= 10 else (28 if cols <= 16 else 24)
    cell_h = 28 if rows == 1 else 24
    pad_x = 18
    pad_y = 38
    width = max(360, cols * cell_w + pad_x * 2)
    height = rows * cell_h + pad_y + 28

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{min(width, 640)}" height="{height}" class="mini-view-svg">',
        f'<rect x="2" y="2" width="{width - 4}" height="{height - 4}" rx="6" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1"/>',
        f'<text x="10" y="18" font-size="11" font-weight="700" fill="#0f172a">{html.escape(title)}</text>',
        f'<text x="{width - 10}" y="18" text-anchor="end" font-size="10" fill="#475569">Key: {html.escape(key_feature)}</text>',
    ]
    # Center the connector body horizontally inside the card when min-width > grid width
    grid_w = cols * cell_w
    origin_x = (width - grid_w) / 2.0
    hx = origin_x - 4
    hy = pad_y - 4
    hw = grid_w + 8
    hh = rows * cell_h + 8
    parts.append(
        f'<rect x="{hx:.1f}" y="{hy}" width="{hw}" height="{hh}" rx="4" fill="#ffffff" stroke="#334155" stroke-width="1.5"/>'
    )
    boss_x = hx + 8 if mirrored else hx + hw - 22
    parts.append(f'<rect x="{boss_x:.1f}" y="{hy - 6}" width="14" height="5" rx="1" fill="#dc2626"/>')

    font_sz = 10 if cell_w >= 28 else 8.5
    for r_idx, row in enumerate(grid):
        for c_idx, cav in enumerate(row):
            cx = origin_x + c_idx * cell_w + 2
            cy = pad_y + r_idx * cell_h + 2
            cw = cell_w - 4
            ch = cell_h - 4
            is_pin1 = cav in ("1", "A1")
            fill = "#fef3c7" if is_pin1 else "#f1f5f9"
            stroke = "#d97706" if is_pin1 else "#64748b"
            parts.append(
                f'<rect x="{cx:.1f}" y="{cy}" width="{cw}" height="{ch}" rx="3" fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{cx + cw / 2:.1f}" y="{cy + ch / 2 + 3.5:.1f}" text-anchor="middle" '
                f'font-size="{font_sz}" font-weight="600" fill="#0f172a">{html.escape(cav)}</text>'
            )
    first_row = grid[0] if grid else []
    right_to_left = (
        len(first_row) >= 2 and cavity_sort_key(first_row[0]) > cavity_sort_key(first_row[-1])
    )
    if right_to_left:
        arrow_txt = (
            "← 线侧镜像读针方向 (右→左，1 脚在右侧)"
            if mirrored
            else "← 读针方向 (右→左，1 脚在右侧)"
        )
    else:
        arrow_txt = (
            "→ 线侧镜像读针方向 (左→右，1 脚在左侧)"
            if mirrored
            else "→ 读针方向 (左→右，1 脚在左侧)"
        )
    parts.append(
        f'<text x="{width / 2:.1f}" y="{height - 8}" text-anchor="middle" font-size="9.5" fill="#475569" data-role="reading-direction">{arrow_txt}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def render_rework_sop_html(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
) -> str:
    """Render self-contained printable HTML5 Rework SOP (zero external assets)."""
    ctx = _build_sop_context(workspace, order, solve_result, recheck_proof)
    steps: tuple[ReworkStep, ...] = ctx["steps"]
    before_hazards: list[HazardAssessment] = ctx["before_hazards"]
    after_hazards: list[HazardAssessment] = ctx["after_hazards"]
    locked_rows: list[dict[str, str]] = ctx["locked_rows"]
    receipt: dict[str, Any] = build_continuity_receipt_template(workspace, order, solve_result)
    esc = html.escape

    verdict_cls = {
        "PASS": "badge-pass",
        "REPIN": "badge-repin",
        "UNSAT": "badge-unsat",
        "NEEDS_CONFIRMATION": "badge-warn",
    }.get(solve_result.verdict, "badge-warn")

    continuity_status = "measured" if workspace.continuity_measurements else "unmeasured"
    recheck_txt = "PASSED" if (recheck_proof and recheck_proof.passed) else ("FAILED" if recheck_proof else "NOT_RUN")

    stop_banner = ""
    if solve_result.verdict in ("UNSAT", "NEEDS_CONFIRMATION"):
        reason_txt = solve_result.reason or (
            solve_result.unsat_certificate.reason if solve_result.unsat_certificate else "存在未解决冲突或待确认项"
        )
        relax_html = ""
        if solve_result.unsat_certificate and solve_result.unsat_certificate.relaxations:
            items = "".join(
                f"<li><strong>[Rank {r.rank} · {esc(r.kind)}]</strong> {esc(r.description)}（预估代价 {r.estimated_cost}）</li>"
                for r in solve_result.unsat_certificate.relaxations
            )
            relax_html = f"<ol>{items}</ol>"
        stop_banner = (
            f'<section class="stop-box"><h2>STOP · 禁止改针作业（{esc(solve_result.verdict)}）</h2>'
            f"<p>{esc(reason_txt)}</p>{relax_html}</section>"
        )

    # Pre-rework hazard alert box
    risky_before = [h for h in before_hazards if h.max_severity in ("S0", "S1", "S2")]
    if risky_before:
        haz_rows = "".join(
            f"<tr><td><span class='sev sev-{esc(h.max_severity.lower())}'>{esc(h.max_severity)}</span></td>"
            f"<td><code>{esc(h.harness_id)}</code></td><td><code>{esc(h.board_id)}.{esc(h.connector_ref)}</code></td>"
            f"<td><code>{esc(h.hazard_class)}</code></td>"
            f"<td>{esc('; '.join(f'[{f.severity}:{f.code}] {f.message}' for f in h.findings) or h.hazard_class)}</td></tr>"
            for h in risky_before
        )
        hazard_section = (
            '<section class="hazard-box">'
            "<h2>1. 改前误插高危警示（严禁未改针直接上电试插）</h2>"
            f"<table><thead><tr><th>等级</th><th>线束</th><th>目标板卡</th><th>分类</th><th>根因说明</th></tr></thead><tbody>{haz_rows}</tbody></table>"
            "</section>"
        )
    else:
        hazard_section = (
            '<section class="card"><h2>1. 改前误插高危警示</h2>'
            "<p class='muted'>未检出改前 S0/S1/S2 级误插危害，仍须严格断电脱板作业。</p></section>"
        )

    risky_after = [h for h in after_hazards if h.max_severity in ("S0", "S1")]
    if risky_after:
        after_items = "".join(
            f"<li><code>{esc(h.board_id)}.{esc(h.connector_ref)}</code> — "
            f"<span class='sev sev-{esc(h.max_severity.lower())}'>{esc(h.max_severity)}</span> {esc(h.hazard_class)}</li>"
            for h in risky_after
        )
        hazard_section += (
            '<section class="warn-box"><h3>改后跨版本误插隔离警示</h3>'
            f"<p>以下非目标/历史板卡不可插接改后线束，请在胶壳明显处贴版本色标：</p><ul>{after_items}</ul></section>"
        )

    # BOM section
    bom_rows = "".join(
        f"<tr><td><code>{esc(b['end_id'])}</code></td><td><code>{esc(b['housing_part'])}</code></td>"
        f"<td>{esc(b['manufacturer'])} / {esc(b['series'])}</td><td>{esc(b['pitch'])}</td>"
        f"<td>{esc(b['rows_circuits'])}</td><td><code>{esc(b['keying_code'])}</code> ({esc(b['key_feature'])})</td>"
        f"<td><code>{esc(b['mating_header'])}</code></td><td><code>{esc(b['terminal_parts'])}</code></td>"
        f"<td>{esc(str(b['rated_current_ma']))} mA</td></tr>"
        for b in ctx["bom_ends"]
    )
    wire_rows = "".join(
        f"<tr><td><code>{esc(w['conductor_id'])}</code></td><td>{esc(w['topology'])}</td>"
        f"<td>{esc(w['wire_color'])}</td><td>{w['awg']} AWG</td><td>{w['rated_current_ma']} mA</td>"
        f"<td>{w['length_mm']} mm</td><td><code>{esc(w['terminals_after'])}</code></td></tr>"
        for w in ctx["wire_specs"]
    )

    # Dual-view diagrams
    view_blocks: list[str] = []
    for dv in ctx["dual_views"]:
        svg_m = _render_mini_view_svg(
            dv["mating_face"]["grid"],
            f"端 {dv['end_id']} 插合面 (Mating Face)",
            dv["key_feature"],
            bool(dv["mating_face"]["mirrored"]),
        )
        svg_w = _render_mini_view_svg(
            dv["wire_side"]["grid"],
            f"端 {dv['end_id']} 线侧 / 退针视角 (Wire Side)",
            dv["key_feature"],
            True,
        )
        view_blocks.append(
            f"<div class='view-pair'><h3>端别 <code>{esc(dv['end_id'])}</code> — <code>{esc(dv['part_number'])}</code></h3>"
            f"<p class='muted'>插合面出处：{esc(dv['mating_face']['source'])} ｜ 线侧出处：{esc(dv['wire_side']['source'])}</p>"
            f"<div class='svg-row'>{svg_m}{svg_w}</div></div>"
        )
    dual_view_html = "".join(view_blocks) or "<p class='muted'>暂无连接器视图几何定义。</p>"

    # Red prohibition box
    if locked_rows:
        lock_trs = "".join(
            f"<tr><td><code>{esc(r['end_id'])}</code></td><td><strong><code>{esc(r['cavity'])}</code></strong></td>"
            f"<td>{esc(r['reason'])}</td><td>{esc(r['detail'])}</td></tr>"
            for r in locked_rows
        )
        lock_box = (
            '<section class="prohibit-box">'
            "<h2>4. 锁定孔与电源/地禁动红框区（DO NOT TOUCH）</h2>"
            "<p>以下孔位属于工单锁定、防错空孔或受保护 PWR/GND，严禁拔动或误插：</p>"
            f"<table><thead><tr><th>端别</th><th>物理孔号</th><th>禁动类别</th><th>依据与说明</th></tr></thead><tbody>{lock_trs}</tbody></table>"
            "</section>"
        )
    else:
        lock_box = '<section class="card"><h2>4. 锁定孔与电源/地禁动区</h2><p class="muted">无额外锁孔。</p></section>'

    # Rework steps
    phase_cn = {
        "extract_to_temp": "1. 退至暂存位",
        "move_to_vacant": "2. 移入空孔",
        "insert_from_temp": "3. 暂存回插",
        "park": "退针绝缘封存",
        "remove": "退针移除",
        "add": "新增端子插入",
        "rehouse": "更换胶壳",
    }
    if steps:
        def _step_spec_cell(st: ReworkStep) -> str:
            parts = [p for p in (f"AWG{st.awg}" if st.awg is not None else "", st.terminal_part) if p]
            return f"<td><code>{esc(' / '.join(parts) or '-')}</code></td>"

        def _step_safety_cell(st: ReworkStep) -> str:
            if not st.awg_mismatch_warning:
                return f"<td>{esc(st.safety_check)}</td>"
            return (
                f"<td><span class='badge badge-warn'>异线径告警</span> "
                f"<strong>{esc(st.awg_mismatch_warning)}</strong><br>{esc(st.safety_check)}</td>"
            )

        step_trs = "".join(
            f"<tr class='phase-{esc(st.phase)}{' row-fail' if st.awg_mismatch_warning else ''}' data-step-row='{st.step_no}'><td><strong>{st.step_no}</strong></td>"
            f"<td class='chk'><input type='checkbox' class='sop-check step-check' data-step='{st.step_no}' aria-label='完成步序 {st.step_no}'></td>"
            f"<td><code>{esc(st.end_id)}</code></td><td><code>{esc(st.cycle_group)}</code></td>"
            f"<td>{esc(phase_cn.get(st.phase, st.phase))}</td>"
            f"<td><code>{esc(st.conductor_id)}</code>" + (f" ({esc(st.wire_color)})" if st.wire_color else "") + "</td>"
            + _step_spec_cell(st)
            + f"<td><code>{esc(st.from_cavity)}</code></td><td><strong><code>{esc(st.to_cavity)}</code></strong></td>"
            + _step_safety_cell(st)
            + "</tr>"
            for st in steps
        )
        awg_banner = (
            '<div class="warn-box"><strong>【异线径对调告警】</strong> 同环存在不同线规互换，请核对压接端子规格与退针器。</div>'
            if any(st.awg_mismatch_warning for st in steps)
            else ""
        )
        steps_html = (
            f"{awg_banner}"
            "<table><thead><tr><th>步序</th><th>完成</th><th>端别</th><th>环/链分组</th><th>阶段</th>"
            "<th>导线</th><th>线规 / 压接端子</th><th>源孔</th><th>目标孔</th><th>防错检查要点</th></tr></thead>"
            f"<tbody>{step_trs}</tbody></table>"
        )
    elif solve_result.verdict == "PASS":
        steps_html = "<p class='pass-note'>无需改针（0 动针直接复用库存线束），直接进行台架断电通断复检。</p>"
    else:
        steps_html = "<p class='muted'>当前无可执行改针步序。</p>"

    # Continuity checklist (iterate receipt["pairs"] to cover all unordered pairs incl. Y-splices)
    branch_cids = {c["conductor_id"] for c in receipt.get("expected_checks", ()) if c.get("is_branch_splice")}
    cont_trs = "".join(
        f"<tr data-pair-idx='{idx}'><td>{idx + 1}</td><td><code>{esc(p['conductor_id'])}</code>"
        + (" <span class='tag'>Y分支</span>" if p["conductor_id"] in branch_cids else "")
        + f"</td><td>{esc(p['wire_color'] or '-')}</td>"
        f"<td><code>{esc(p['end_a'])}:{esc(p['cavity_a'])}</code></td>"
        f"<td><code>{esc(p['end_b'])}:{esc(p['cavity_b'])}</code></td>"
        f"<td>{esc(p['signal_hint'] or '-')}</td>"
        f"<td class='res-td'><div class='res-wrap'>"
        f"<input type='text' inputmode='numeric' class='pair-res' data-pair-idx='{idx}' placeholder='整数 mΩ' aria-label='实测阻值 {esc(p['conductor_id'])} {esc(p['end_a'])}:{esc(p['cavity_a'])}'>"
        f"<span class='res-unit'>m&Omega;</span></div><div class='field-err no-print' data-pair-err='{idx}'></div></td>"
        f"<td class='chk judge-td'>"
        f"<label class='judge-pill judge-pass'><input type='radio' name='pair-judge-{idx}' value='pass' class='pair-judge' data-pair-idx='{idx}'> PASS</label> "
        f"<label class='judge-pill judge-fail'><input type='radio' name='pair-judge-{idx}' value='fail' class='pair-judge' data-pair-idx='{idx}'> FAIL</label>"
        f"</td></tr>"
        for idx, p in enumerate(receipt["pairs"])
    ) or "<tr><td colspan='8' class='muted'>无可测端子对。</td></tr>"

    css_text = _load_template("rework_sop.css").strip()
    js_text = _load_template("rework_sop.js").strip()
    receipt_json = _safe_embedded_json(receipt)
    import_cmd = "python -B -m harness workspace import-continuity &lt;导出的json路径&gt;"
    if solve_result.verdict == "REPIN":
        import_cmd += " --candidate candidate.json"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>现场改针作业指导书 — {esc(order.order_id)}</title>
<style>
{css_text}
</style>
</head>
<body>
<div class="sheet">
  <header>
    <div>
      <h1>现场改针作业指导书（Rework SOP）</h1>
      <div class="meta">工单：<code>{esc(order.order_id)}</code>{(' — ' + esc(order.title)) if order.title else ''} ｜ 线束：<code>{esc(ctx['harness_id'])}</code> ｜ 快照：<code>{esc(workspace.snapshot_id[:16])}</code></div>
    </div>
    <div class="badges">
      <span class="badge {verdict_cls}">判定: {esc(solve_result.verdict)}</span>
      <span class="badge badge-info">证据: {esc(workspace.evidence_tier)}</span>
      <span class="badge badge-warn">通断: {esc(continuity_status)}</span>
      <span class="badge badge-info">复核: {esc(recheck_txt)}</span>
    </div>
  </header>

  {stop_banner}
  {hazard_section}

  <section class="card">
    <h2>2. 料号与线规清单（BOM）</h2>
    <table>
      <thead><tr><th>端别</th><th>胶壳料号</th><th>厂商/系列</th><th>间距</th><th>排×芯</th><th>防呆键位</th><th>对配板端座</th><th>压接端子料号</th><th>额定电流</th></tr></thead>
      <tbody>{bom_rows}</tbody>
    </table>
    <h3>导线规格</h3>
    <table>
      <thead><tr><th>导线号</th><th>拓扑</th><th>线色</th><th>线规</th><th>载流</th><th>线长</th><th>目标端头连接</th></tr></thead>
      <tbody>{wire_rows}</tbody>
    </table>
  </section>

  <section class="card">
    <h2>3. 双视角物理读针基准（插合面 vs 线侧，防镜像插反）</h2>
    <p class="muted">退插作业面向【线侧 / 导线进入面】，孔序与【插合面】左右镜像；红色矩形标示防呆凸台/缺口方位，黄色底标示 No.1 基准脚。</p>
    {dual_view_html}
  </section>

  {lock_box}

  <section class="card">
    <div class="section-head-row">
      <h2>5. 防错退插作业步序（置换环自动分解为“先退暂存→依次回插”）</h2>
      <span class="step-progress no-print" id="step-progress"></span>
    </div>
    {steps_html}
  </section>

  <section class="card" id="continuity-section">
    <div class="section-head-row">
      <h2>6. 台架断电通断实测点检表（配套回执模板 <code>continuity_receipt_template.json</code>）</h2>
      <span class="badge badge-warn no-print" id="rc-summary-badge">PASS: 0 / {len(receipt['pairs'])}</span>
    </div>
    <div class="receipt-meta-grid">
      <label class="rc-field"><span>实测编号 (measurement_id)</span><input type="text" id="rc-measurement-id" class="rc-input" value="{esc(receipt['measurement_id'])}"></label>
      <label class="rc-field"><span>测量时间 UTC (measured_at)</span><div class="rc-field-inline"><input type="text" id="rc-measured-at" class="rc-input" value="{esc(receipt['measured_at'])}" placeholder="YYYY-MM-DDTHH:MM:SSZ"><button type="button" class="btn-mini no-print" id="btn-utc-now">当前UTC</button></div></label>
      <label class="rc-field"><span>操作员 (operator)</span><input type="text" id="rc-operator" class="rc-input" value="{esc(receipt['operator'])}" placeholder="必填：姓名/工号"></label>
      <label class="rc-field"><span>万用表/夹具 (instrument)</span><input type="text" id="rc-instrument" class="rc-input" value="{esc(receipt['instrument'])}" placeholder="必填：仪表型号/编号"></label>
      <label class="rc-field"><span>最大导通阈值 (m&Omega;)</span><input type="text" inputmode="numeric" id="rc-max-res" class="rc-input" value="{esc(str(receipt['max_resistance_mohm']))}"><span class="field-err no-print" id="rc-max-res-err"></span></label>
    </div>
    <table>
      <thead><tr><th>#</th><th>导线</th><th>线色</th><th>A 端孔位</th><th>B/分支端孔位</th><th>信号提示</th><th>实测阻值</th><th>判定</th></tr></thead>
      <tbody>{cont_trs}</tbody>
    </table>
    <div class="fault-panel">
      <div class="fault-summary-row">
        <div><strong>自动汇总断路/超阻值 (open_faults)：</strong><span id="rc-auto-open-list" class="muted">无</span></div>
      </div>
      <div class="fault-inputs-grid no-print">
        <label class="rc-field"><span>补充开路故障记录 (open_faults，每行一条)</span><textarea id="rc-extra-open-faults" class="rc-textarea" rows="2" placeholder="可选：补充额外开路/接触不良记录"></textarea></label>
        <label class="rc-field"><span>短路故障记录 (short_faults，每行一条)</span><textarea id="rc-short-faults" class="rc-textarea" rows="2" placeholder="可选：记录未声明短路或异常导通"></textarea></label>
      </div>
      <div class="short-adder no-print">
        <span>异常短路端子对：</span>
        <input type="text" id="short-pair-end-a" class="rc-input" placeholder="端A (如A)">
        <input type="text" id="short-pair-cav-a" class="rc-input" placeholder="孔A (如1)">
        <span>&harr;</span>
        <input type="text" id="short-pair-end-b" class="rc-input" placeholder="端B (如B)">
        <input type="text" id="short-pair-cav-b" class="rc-input" placeholder="孔B (如2)">
        <input type="text" inputmode="numeric" id="short-pair-res" class="rc-input" placeholder="阻值mΩ">
        <button type="button" class="btn-mini" id="btn-add-short-pair">+ 添加短路端子对</button>
      </div>
      <ul id="short-pairs-list" class="short-pairs-list"></ul>
    </div>
    <div class="receipt-actions no-print">
      <button type="button" class="btn btn-secondary" id="btn-mark-all-pass">全部标为 PASS</button>
      <button type="button" class="btn btn-primary" id="btn-export-receipt">一键导出导通回执 JSON (continuity-receipt/1)</button>
      <button type="button" class="btn btn-secondary" id="btn-copy-receipt">复制 JSON</button>
    </div>
    <div id="rc-feedback" class="rc-feedback no-print" role="status" aria-live="polite"></div>
    <details id="rc-preview-details" class="rc-preview no-print">
      <summary>查看生成的 continuity-receipt/1 JSON 与回导命令</summary>
      <p class="muted">回导命令：<code>{import_cmd}</code></p>
      <textarea id="rc-json-preview" readonly rows="8"></textarea>
    </details>
    <ul class="post-check-list">
      <li><label class="post-chk-item"><input type="checkbox" class="post-check" data-post-idx="0"> <span>全部 PWR 对 GND 绝缘阻值 &gt; 1 M&Omega;（严防短路）</span></label></li>
      <li><label class="post-chk-item"><input type="checkbox" class="post-check" data-post-idx="1"> <span>全部锁定空孔目视为空且无异物</span></label></li>
      <li><label class="post-chk-item"><input type="checkbox" class="post-check" data-post-idx="2"> <span>相邻孔位间无串丝短路，并将实测结果导出为 <code>continuity-receipt/1</code> 回执 JSON 回导入系统</span></label></li>
    </ul>
  </section>

  <footer class="signoff">
    <div>操作员签字：______________</div>
    <div>质检员复核：______________</div>
    <div>万用表/夹具编号：__________</div>
    <div>日期：____-__-__</div>
  </footer>
</div>
<script type="application/json" id="continuity-receipt-template">{receipt_json}</script>
<script>
{js_text}
</script>
</body>
</html>
"""
