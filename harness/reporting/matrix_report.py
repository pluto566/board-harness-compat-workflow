"""Multi-version compatibility & cross-version mis-mating hazard matrix reporter.

Generates deterministic Markdown (`compat_matrix.md`) and CSV (`compat_matrix.csv`)
reports displaying `harness/plan x all board revisions` Before -> After status,
regression alerts, and S0/S1/S2/S3 cross-plugging hazard severity classifications.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence

from ..contracts import (
    CompatibilityFinding,
    HazardAssessment,
    MatrixCellV2,
    RecheckProofV2,
    SolveResultV2,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)

SEVERITY_ORDER: dict[str, int] = {"S0": 4, "S1": 3, "S2": 2, "S3": 1, "SAFE": 0}

SEVERITY_LABELS: dict[str, str] = {
    "S0": "S0 致命烧板红线（电源反接/短路/超压/跨隔离域）",
    "S1": "S1 电气冲突风险（推挽互顶/超流/缺共地）",
    "S2": "S2 功能失效（无通信/信号错接）",
    "S3": "S3 工程提示（防呆/非致命告警）",
    "SAFE": "SAFE 安全兼容",
}


def _md_escape(text: object) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def _severity_rank(severity: str | None) -> int:
    return SEVERITY_ORDER.get(severity, 0) if severity else 0


def _format_findings(findings: Sequence[CompatibilityFinding]) -> str:
    return "; ".join(f"[{f.severity}:{f.code}] {f.message}" for f in findings) if findings else "-"


def _hazard_badge(hazard: HazardAssessment | None, compatible: bool | None) -> str:
    if hazard is not None:
        if hazard.max_severity == "SAFE":
            return "SAFE"
        return f"{hazard.max_severity}:{hazard.hazard_class}"
    if compatible is True:
        return "SAFE"
    if compatible is False:
        return "FAIL"
    return "N/A"


def _is_regression(cell: MatrixCellV2) -> bool:
    return bool(cell.regression_risk or (cell.before_compatible and cell.after_compatible is False))


def _cell_sort_key(c: MatrixCellV2) -> tuple[bool, str, str, str, str, str, str]:
    return (
        not c.required, c.harness_id, c.host_board_id, c.host_connector_ref,
        c.target_board_id, c.target_connector_ref, c.target_end_id,
    )


def _dedupe_hazards(
    *groups: Sequence[HazardAssessment],
) -> dict[tuple[str, str, str, str], HazardAssessment]:
    indexed: dict[tuple[str, str, str, str], HazardAssessment] = {}
    for group in groups:
        for h in group:
            key = (h.harness_id, h.board_id, h.connector_ref, h.state)
            existing = indexed.get(key)
            if existing is None or _severity_rank(h.max_severity) >= _severity_rank(existing.max_severity):
                indexed[key] = h
    return indexed


def collect_matrix_cells(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    *,
    allow_synthesize: bool = True,
) -> tuple[MatrixCellV2, ...]:
    """Return canonical sorted MatrixCellV2 sequence, synthesizing fallback cells if needed."""
    if not allow_synthesize:
        raw_cells: tuple[MatrixCellV2, ...] = tuple(matrix_cells)
        if not raw_cells:
            return ()
    else:
        raw_cells = tuple(matrix_cells) if matrix_cells else tuple(solve_result.matrix)
    if raw_cells:
        if recheck_proof and recheck_proof.passed and recheck_proof.matrix_verified:
            raw_cells = tuple(c.with_hazard_pair(recheck_proof.before_hazards, recheck_proof.after_hazards)
                              for c in raw_cells)
        return tuple(sorted(raw_cells, key=_cell_sort_key))

    # Synthesize deterministic baseline cells from hazards, solution & workspace boards
    hazards = _dedupe_hazards(
        solve_result.before_hazards,
        solve_result.after_hazards,
        recheck_proof.before_hazards if recheck_proof else (),
        recheck_proof.after_hazards if recheck_proof else (),
    )
    primary = solve_result.primary_solution
    harness_ids: list[str] = []
    if primary is not None:
        harness_ids.append(primary.harness_id)
    for hid in order.candidate_harnesses:
        if hid not in harness_ids:
            harness_ids.append(hid)
    if not harness_ids and workspace.inventory:
        harness_ids.append(workspace.inventory[0].harness_id)

    required_set = set(order.required_board_ids)
    target_slots: list[tuple[str, str, str, str, str, bool]] = []
    seen_targets: set[tuple[str, str, str, str, str]] = set()
    for t in order.targets:
        host_id = t.host_board_id or order.host_board_id
        host_c = t.host_connector_ref or order.host_connector_ref
        slot = (host_id, host_c, t.board_id, t.connector_ref, t.end_id)
        if slot not in seen_targets:
            seen_targets.add(slot)
            target_slots.append((*slot, t.requirement == "required"))
    explicit_boards = {t.board_id for t in order.targets}
    for board in workspace.boards:
        if board.board_id == order.host_board_id or board.role == "host" or board.board_id in explicit_boards:
            continue
        conn_ref = board.connectors[0].connector_ref if board.connectors else ""
        slot = (order.host_board_id, order.host_connector_ref, board.board_id, conn_ref, "")
        if slot not in seen_targets:
            seen_targets.add(slot)
            target_slots.append((*slot, board.board_id in required_set))

    synthesized: list[MatrixCellV2] = []
    for hid in harness_ids:
        sol = next((s for s in solve_result.solutions if s.harness_id == hid), None)
        for host_id, host_c, target_id, target_c, end_id, is_req in target_slots:
            bh = hazards.get((hid, target_id, target_c, "before"))
            ah = hazards.get((hid, target_id, target_c, "after"))
            before_ok = bh.compatible if bh is not None else (
                sol is not None and sol.verdict == "PASS" and target_id in sol.compatible_boards
            )
            if ah is not None:
                after_ok: bool | None = ah.compatible
            elif sol is not None and sol.compatible_boards:
                after_ok = target_id in sol.compatible_boards
            elif sol is not None and target_id in sol.incompatible_boards:
                after_ok = False
            elif sol is not None and is_req:
                after_ok = True
            else:
                after_ok = None
            verdict = sol.verdict if sol is not None else solve_result.verdict
            reg = bool(before_ok and after_ok is False)
            synthesized.append(
                MatrixCellV2(
                    host_board_id=host_id,
                    target_board_id=target_id,
                    harness_id=hid,
                    required=is_req,
                    before_compatible=before_ok,
                    after_compatible=after_ok,
                    verdict=verdict,
                    moved_terminals=sol.moved_terminals if sol is not None else None,
                    total_cost=sol.total_cost if sol is not None else None,
                    before_hazard=bh,
                    after_hazard=ah,
                    regression_risk=reg,
                    host_connector_ref=host_c,
                    target_connector_ref=target_c,
                    target_end_id=end_id,
                )
            )
    return tuple(sorted(synthesized, key=_cell_sort_key))


def _cell_pivot_text(cell: MatrixCellV2) -> str:
    b_stat = "PASS" if cell.before_compatible else f"FAIL({_hazard_badge(cell.before_hazard, False)})"
    if cell.after_compatible is None:
        a_stat = "N/A"
    elif cell.after_compatible:
        a_stat = "PASS"
    else:
        a_stat = f"FAIL({_hazard_badge(cell.after_hazard, False)})"
    tags: list[str] = []
    if _is_regression(cell):
        tags.append("REGRESSION!")
    if cell.after_hazard and cell.after_hazard.max_severity == "S0":
        tags.append("S0-BURN")
    elif cell.before_hazard and cell.before_hazard.max_severity == "S0" and not cell.after_compatible:
        tags.append("S0-RISK")
    if cell.moved_terminals is not None and cell.after_compatible:
        tags.append(f"moves={cell.moved_terminals}")
    suffix = f" [{' '.join(tags)}]" if tags else ""
    return f"{b_stat} -> {a_stat}{suffix}"


def render_compat_matrix_md(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    *,
    allow_synthesize: bool = True,
) -> str:
    """Render Markdown multi-version compatibility & cross-version mis-mating hazard matrix."""
    cells = collect_matrix_cells(
        workspace, order, solve_result, recheck_proof, matrix_cells, allow_synthesize=allow_synthesize,
    )
    regressions = [c for c in cells if _is_regression(c)]
    s0_cells = [
        c
        for c in cells
        if (c.before_hazard and c.before_hazard.max_severity == "S0")
        or (c.after_hazard and c.after_hazard.max_severity == "S0")
    ]
    s1_cells = [
        c
        for c in cells
        if c not in s0_cells
        and (
            (c.before_hazard and c.before_hazard.max_severity == "S1")
            or (c.after_hazard and c.after_hazard.max_severity == "S1")
        )
    ]
    s2_cells = [
        c
        for c in cells
        if c not in s0_cells
        and c not in s1_cells
        and (
            (c.before_hazard and c.before_hazard.max_severity == "S2")
            or (c.after_hazard and c.after_hazard.max_severity == "S2")
        )
    ]

    before_pass = sum(1 for c in cells if c.before_compatible)
    after_pass = sum(1 for c in cells if c.after_compatible is True)
    req_cells = [c for c in cells if c.required]
    opt_cells = [c for c in cells if not c.required]

    lines: list[str] = [
        f"# 多版本兼容与跨版本误插危害矩阵（{order.order_id}）",
        "",
        "## 1. 审计摘要与危害分级说明",
        "",
        f"- **工单**: `{order.order_id}`" + (f" — {order.title}" if order.title else ""),
        *([f"- **主判定**: `{solve_result.verdict}`（按完整工单联合求解，单格结果仅描述对应配对）"]
          if order.targets else ["- 本次仅统计配对兼容性，未指定工单。"]),
        f"- **证据等级**: `{workspace.evidence_tier}` | **快照 ID**: `{workspace.snapshot_id}`",
        f"- **独立复核**: `{'PASSED' if (recheck_proof and recheck_proof.passed) else ('FAILED' if recheck_proof else 'NOT_RUN')}`",
        f"- **矩阵覆盖**: 共 `{len(cells)}` 组（必选目标 `{len(req_cells)}` / 非必选或历史版本 `{len(opt_cells)}`）",
        f"- **兼容变化**: Before 兼容 `{before_pass}/{len(cells)}` → After 兼容 `{after_pass}/{len(cells)}`",
        f"- **风险计数**: 回归破坏 `{len(regressions)}` 项 | S0 烧板红线 `{len(s0_cells)}` 项 | S1 电气冲突 `{len(s1_cells)}` 项 | S2 无通信 `{len(s2_cells)}` 项",
        "",
        "| 分级 | 工程含义 |",
        "| --- | --- |",
    ]
    for code in ("S0", "S1", "S2", "S3", "SAFE"):
        lines.append(f"| `{code}` | {SEVERITY_LABELS[code]} |")
    lines.append("")

    # Section 2: Regression Alerts
    lines.append("## 2. 回归破坏告警（Regression Alerts）")
    lines.append("")
    if regressions:
        lines.append("> **警告**：以下历史/既有板卡版本在改针前原本兼容，改针后出现**回归失效**，现场必须隔离或套印版本标签防止误插！")
        lines.append("")
        lines.append("| 线束 | 主板 → 目标板 | 必选 | Before | After | 改后危害分级 | 详述 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for c in regressions:
            ah_badge = _hazard_badge(c.after_hazard, c.after_compatible)
            detail = _format_findings(c.after_hazard.findings) if c.after_hazard else "改针后不再兼容"
            lines.append(
                f"| `{_md_escape(c.harness_id)}` | `{_md_escape(c.host_board_id)} -> {_md_escape(c.target_board_id)}` "
                f"| {'是' if c.required else '否'} | PASS | **FAIL (REGRESSION)** | `{_md_escape(ah_badge)}` "
                f"| {_md_escape(detail)} |"
            )
    else:
        lines.append("- 无回归破坏项（未发现改针前兼容但改针后失效的板卡版本）。")
    lines.append("")

    # Section 3: Cross-Version Mis-Mating Hazard List
    lines.append("## 3. 跨版本误插危害清单（S0 / S1 / S2）")
    lines.append("")
    hazard_rows: list[tuple[str, MatrixCellV2, str, HazardAssessment]] = []
    for c in cells:
        for state_lbl, haz in (("Before（改前误插）", c.before_hazard), ("After（改后误插）", c.after_hazard)):
            if haz is not None and haz.max_severity in ("S0", "S1", "S2"):
                hazard_rows.append((haz.max_severity, c, state_lbl, haz))
    hazard_rows.sort(
        key=lambda item: (
            -_severity_rank(item[0]),
            item[1].harness_id,
            item[1].host_board_id,
            item[1].target_board_id,
            item[2],
        )
    )
    if hazard_rows:
        lines.append("| 危害等级 | 阶段 | 线束 | 主板 → 目标板 | 目标属性 | 危害分类 | 根因与受影响网络/孔位 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for sev, c, state_lbl, haz in hazard_rows:
            role_tag = "必选目标" if c.required else "非必选/历史板"
            lines.append(
                f"| **{sev}** | {state_lbl} | `{_md_escape(c.harness_id)}` "
                f"| `{_md_escape(c.host_board_id)} -> {_md_escape(c.target_board_id)}` | {role_tag} "
                f"| `{_md_escape(haz.hazard_class)}` | {_md_escape(_format_findings(haz.findings))} |"
            )
    else:
        lines.append("- 未检出 S0/S1/S2 级误插危害。")
    lines.append("")

    # Section 4: Pivot Compatibility Matrix
    lines.append("## 4. 线束/方案 × 全量板卡版本兼容矩阵（Before → After）")
    lines.append("")
    if cells:
        primary_hid = solve_result.primary_solution.harness_id if solve_result.primary_solution else None
        harness_order: list[str] = []
        if primary_hid and any(c.harness_id == primary_hid for c in cells):
            harness_order.append(primary_hid)
        for c in cells:
            if c.harness_id not in harness_order:
                harness_order.append(c.harness_id)

        col_meta: dict[tuple[str, str, str, str, str], bool] = {}
        pair_counts: dict[tuple[str, str], set[tuple[str, str, str]]] = {}
        for c in cells:
            col_key = (c.host_board_id, c.host_connector_ref, c.target_board_id, c.target_connector_ref, c.target_end_id)
            col_meta[col_key] = col_meta.get(col_key, False) or c.required
            pair_counts.setdefault((c.host_board_id, c.target_board_id), set()).add(
                (c.host_connector_ref, c.target_connector_ref, c.target_end_id)
            )
        col_order = sorted(col_meta.keys(), key=lambda col: (not col_meta[col], col))
        lookup = {
            (c.harness_id, c.host_board_id, c.host_connector_ref, c.target_board_id, c.target_connector_ref, c.target_end_id): c
            for c in cells
        }
        header_cols = []
        for h, hc, t, tc, te in col_order:
            tag = " [必选]" if col_meta[(h, hc, t, tc, te)] else " [历史]"
            if len(pair_counts[(h, t)]) > 1:
                slot_lbl = f"{h}.{hc} -> {t}.{tc}[{te}]" if hc else f"{h} -> {t}.{tc}[{te}]"
                header_cols.append(f"`{slot_lbl}`{tag}")
            else:
                header_cols.append(f"`{h} -> {t}`{tag}")
        lines.append("| 线束 / 方案 | " + " | ".join(header_cols) + " |")
        lines.append("| --- | " + " | ".join("---" for _ in col_order) + " |")
        for hid in harness_order:
            row_vals = [
                _md_escape(_cell_pivot_text(cell)) if (cell := lookup.get((hid, *col))) is not None else "-"
                for col in col_order
            ]
            tag = " *(推荐)*" if hid == primary_hid else ""
            lines.append(f"| `{_md_escape(hid)}`{tag} | " + " | ".join(row_vals) + " |")
    else:
        lines.append("- 当前无矩阵评估条目。")
    lines.append("")

    # Section 5: Full Cell Breakdown
    lines.append("## 5. 逐项评估明细")
    lines.append("")
    lines.append(
        "| 线束 | 主板 | 目标板 | 必选 | 判定 | Before | Before 危害 | After | After 危害 | 动针数 | 代价 | 回归风险 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for c in cells:
        b_ok = "PASS" if c.before_compatible else "FAIL"
        a_ok = "N/A" if c.after_compatible is None else ("PASS" if c.after_compatible else "FAIL")
        lines.append(
            f"| `{_md_escape(c.harness_id)}` | `{_md_escape(c.host_board_id)}` | `{_md_escape(c.target_board_id)}` "
            f"| {'是' if c.required else '否'} | `{_md_escape(c.verdict or '-')}` "
            f"| {b_ok} | `{_md_escape(_hazard_badge(c.before_hazard, c.before_compatible))}` "
            f"| {a_ok} | `{_md_escape(_hazard_badge(c.after_hazard, c.after_compatible))}` "
            f"| {c.moved_terminals if c.moved_terminals is not None else '-'} "
            f"| {c.total_cost if c.total_cost is not None else '-'} "
            f"| {'YES' if _is_regression(c) else 'NO'} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_compat_matrix_csv(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2 | None = None,
    matrix_cells: Sequence[MatrixCellV2] = (),
    *,
    allow_synthesize: bool = True,
) -> str:
    """Render deterministic RFC-4180 UTF-8 CSV compatibility and hazard matrix."""
    cells = collect_matrix_cells(
        workspace, order, solve_result, recheck_proof, matrix_cells, allow_synthesize=allow_synthesize,
    )
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([
        "harness_id", "host_board_id", "target_board_id", "required", "verdict",
        "before_compatible", "before_severity", "before_hazard_class",
        "after_compatible", "after_severity", "after_hazard_class",
        "moved_terminals", "total_cost", "regression_risk", "before_findings", "after_findings",
    ])
    for c in cells:
        writer.writerow(
            [
                c.harness_id,
                c.host_board_id,
                c.target_board_id,
                "true" if c.required else "false",
                c.verdict or "",
                "true" if c.before_compatible else "false",
                c.before_hazard.max_severity if c.before_hazard else ("SAFE" if c.before_compatible else "UNKNOWN"),
                c.before_hazard.hazard_class if c.before_hazard else ("COMPATIBLE" if c.before_compatible else ""),
                "" if c.after_compatible is None else ("true" if c.after_compatible else "false"),
                c.after_hazard.max_severity if c.after_hazard else ("SAFE" if c.after_compatible else ""),
                c.after_hazard.hazard_class if c.after_hazard else ("COMPATIBLE" if c.after_compatible else ""),
                "" if c.moved_terminals is None else str(c.moved_terminals),
                "" if c.total_cost is None else str(c.total_cost),
                "true" if _is_regression(c) else "false",
                _format_findings(c.before_hazard.findings) if c.before_hazard else "",
                _format_findings(c.after_hazard.findings) if c.after_hazard else "",
            ]
        )
    return buf.getvalue()
