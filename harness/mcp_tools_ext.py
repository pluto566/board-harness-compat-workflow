"""Extended MCP tools: compat_matrix, fleet_cover, dialog_step, import_continuity, export_jlceda, catalog & workflow."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from .adapters.jlceda_export import LcedaExportError, export_jlceda_project
from .contracts import SCHEMA_CANDIDATE_WIRING_V2, SCHEMA_HARNESS_INVENTORY_V2, FleetCoverResultV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from .evidence import continuity as _continuity_mod
from .evidence import parse_harness_topology, workspace_continuity_status
from .io_utils import ConfirmationRequiredV2, atomic_write_json, require, strict_json_object
from .order_flow import DialogSessionV2, DialogV2Error, PatchOp, WhatIfScenario, build_work_order_v2, render_confirmation_table
from .recheck import RecheckErrorV2
from .reporting import export_review_bundle, render_compat_matrix_md, render_stock_recommendation_md
from .solver import compute_compat_matrix, solve_fleet_cover
from .cli.common import _compute_order_matrix_cells, _default_connector_refs, _load_order_for_review, _load_workspace_source, solve_and_recheck
from .mcp_tools import (
    _REVIEW_PROPS, InvalidToolParamsError, ToolExecutionError, _build_review_namespace,
    _opt_bool, _opt_str, _req_str, _resolve_input_path, validate_output_dir,
)


def _ann(read_only: bool, *, idempotent: bool = True) -> dict[str, bool]:
    return {
        "readOnlyHint": read_only,
        "destructiveHint": False,
        "idempotentHint": idempotent,
        "openWorldHint": False,
    }


def _opt_str_list(args: dict[str, Any], key: str) -> list[str] | None:
    raw = args.get(key)
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
        return items or None
    if isinstance(raw, list):
        items = []
        for idx, item in enumerate(raw):
            if not isinstance(item, str) or not item.strip():
                raise InvalidToolParamsError(f"参数 {key}[{idx}] 必须为非空字符串")
            items.append(item.strip())
        return items or None
    raise InvalidToolParamsError(f"参数 {key!r} 必须为字符串数组或逗号分隔字符串")


def _parse_pairs_arg(raw: Any, workspace: WorkspaceEvidenceV2, default_order: WorkOrderV2 | None) -> list[tuple[str, str]]:
    if raw is not None:
        tokens: Sequence[Any] = (
            [p.strip() for p in raw.split(",") if p.strip()]
            if isinstance(raw, str)
            else raw if isinstance(raw, list) else ()
        )
        if not isinstance(raw, (str, list)):
            raise InvalidToolParamsError("参数 'pairs' 必须为数组或逗号分隔字符串")
        pairs: list[tuple[str, str]] = []
        for idx, item in enumerate(tokens):
            if isinstance(item, str) and ":" in item:
                h, t = item.split(":", 1)
                pairs.append((h.strip(), t.strip()))
            elif isinstance(item, (list, tuple)) and len(item) == 2 and all(isinstance(x, str) for x in item):
                pairs.append((item[0].strip(), item[1].strip()))
            else:
                raise InvalidToolParamsError(f"pairs[{idx}] 必须为 'host:target' 或 [host, target]")
        if not pairs:
            raise InvalidToolParamsError("参数 'pairs' 不能为空")
        return pairs
    if default_order is not None and default_order.targets:
        return [(t.host_board_id or default_order.host_board_id, t.board_id) for t in default_order.targets]
    hosts = [b.board_id for b in workspace.boards if b.role == "host"] or [workspace.boards[0].board_id]
    daughters = [b.board_id for b in workspace.boards if b.board_id not in hosts]
    return [(h, d) for h in hosts for d in daughters]


def _load_optional_order(args: dict[str, Any], error_code: str) -> tuple[WorkspaceEvidenceV2, WorkOrderV2 | None]:
    ns = _build_review_namespace(args)
    try:
        workspace, default_order = _load_workspace_source(ns)
        order, _ = _load_order_for_review(ns, workspace, default_order) if (ns.case or ns.order or default_order) else (None, None)
    except ConfirmationRequiredV2 as exc:
        raise ToolExecutionError(error_code, f"证据或工单需要人工确认：{exc}") from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError(error_code, str(exc)) from exc
    return workspace, order


def _parse_patch_ops(raw_patches: Any, *, field_name: str = "patches") -> tuple[PatchOp, ...]:
    if raw_patches is None:
        return ()
    if not isinstance(raw_patches, list):
        raise InvalidToolParamsError(f"参数 {field_name!r} 必须为 PatchOp 对象数组")
    ops: list[PatchOp] = []
    for idx, item in enumerate(raw_patches):
        if not isinstance(item, dict) or not isinstance(item.get("op"), str) or not isinstance(item.get("field"), str):
            raise InvalidToolParamsError(f"{field_name}[{idx}] 必须为含字符串 op/field 的对象")
        try:
            ops.append(PatchOp(
                op=item["op"],
                field=item["field"],
                value=item.get("value"),
                target_quote=item.get("target_quote"),
                note=str(item.get("note") or ""),
            ))
        except ValueError as exc:
            raise InvalidToolParamsError(f"{field_name}[{idx}] 无效: {exc}") from exc
    return tuple(ops)


def _apply_candidate_fallback(workspace: WorkspaceEvidenceV2, candidate: dict[str, Any], *, source: str) -> WorkspaceEvidenceV2:
    require(candidate.get("schema") == SCHEMA_CANDIDATE_WIRING_V2, "CANDIDATE_SCHEMA", f"{source}#schema", f"需要 {SCHEMA_CANDIDATE_WIRING_V2}")
    require(candidate.get("snapshot_id") == workspace.snapshot_id, "SNAPSHOT_MISMATCH", f"{source}#snapshot_id", "候选线序快照与工作区不一致")
    hid = str(candidate.get("harness_id") or "")
    inv_map = workspace.inventory_map()
    require(hid in inv_map, "UNKNOWN_INVENTORY", f"{source}#harness_id", f"工作区不存在线束 {hid!r}")
    topo_raw = candidate.get("topology")
    require(isinstance(topo_raw, dict), "CANDIDATE_SCHEMA", f"{source}#topology", "缺少 topology 对象")
    assert isinstance(topo_raw, dict)
    orig = inv_map[hid]
    parsed = parse_harness_topology({"schema": SCHEMA_HARNESS_INVENTORY_V2, **topo_raw, "harness_id": hid}, source)
    rebuilt = replace(parsed, source=source, continuity_tier="unmeasured", stock_qty=orig.stock_qty, unit_cost_cents=orig.unit_cost_cents)
    return replace(workspace, inventory=tuple(rebuilt if h.harness_id == hid else h for h in workspace.inventory))


def _resolve_connector_args(
    args: dict[str, Any], workspace: WorkspaceEvidenceV2, order: WorkOrderV2 | None
) -> tuple[str, str, str, str]:
    h_def, t_def, he_def, te_def = _default_connector_refs(workspace, order)
    return (
        _opt_str(args, "host_connector_ref") or _opt_str(args, "host_conn") or h_def,
        _opt_str(args, "target_connector_ref") or _opt_str(args, "target_conn") or t_def,
        _opt_str(args, "host_end_id") or he_def,
        _opt_str(args, "target_end_id") or te_def,
    )


def tool_compat_matrix(args: dict[str, Any]) -> dict[str, Any]:
    """Compute multi-version board-harness compatibility and S0/S1/S2 mismating hazard matrix."""
    workspace, order = _load_optional_order(args, "MATRIX_INPUT_ERROR")
    h_conn, t_conn, h_end, t_end = _resolve_connector_args(args, workspace, order)
    repin = _opt_bool(args, "repin", False)
    req_pairs = [(t.host_board_id or order.host_board_id, t.board_id) for t in order.targets if t.requirement == "required"] if order else None
    repin_tpl = order or WorkOrderV2(
        order_id="mcp-matrix-repin", host_board_id=workspace.boards[0].board_id,
        host_connector_ref=h_conn, host_end_id=h_end, targets=(), protected_signals=workspace.protected_signals,
    )
    try:
        cells = compute_compat_matrix(
            workspace, host_boards=_opt_str_list(args, "hosts"), target_boards=_opt_str_list(args, "targets"),
            harnesses=_opt_str_list(args, "harnesses"), required_pairs=req_pairs,
            host_connector_ref=h_conn, target_connector_ref=t_conn, host_end_id=h_end, target_end_id=t_end,
            repin_order_template=repin_tpl if repin else None,
        )
    except (KeyError, ValueError) as exc:
        raise ToolExecutionError("MATRIX_INPUT_ERROR", str(exc)) from exc

    ph_order = order or WorkOrderV2(
        order_id="matrix-audit", host_board_id=cells[0].host_board_id if cells else workspace.boards[0].board_id,
        host_connector_ref=h_conn, host_end_id=h_end, targets=(), title="全量板卡兼容与跨版本误插危害矩阵",
    )
    ph_res = SolveResultV2(
        verdict="PASS" if any(c.after_compatible for c in cells) else "UNSAT",
        snapshot_id=workspace.snapshot_id, order_id=ph_order.order_id, matrix=cells,
    )
    md_text = render_compat_matrix_md(workspace, ph_order, ph_res, None, cells)
    has_sev = lambda c, s: (c.before_hazard and c.before_hazard.max_severity == s) or (c.after_hazard and c.after_hazard.max_severity == s)
    return {
        "snapshot_id": workspace.snapshot_id, "evidence_tier": workspace.evidence_tier, "cell_count": len(cells),
        "s0_count": sum(1 for c in cells if has_sev(c, "S0")),
        "s1_count": sum(1 for c in cells if has_sev(c, "S1")),
        "s2_count": sum(1 for c in cells if has_sev(c, "S2")),
        "cells": [c.to_dict() for c in cells], "summary_markdown": md_text,
    }


def tool_fleet_cover(args: dict[str, Any]) -> dict[str, Any]:
    """Solve exact minimum-SKU / minimum-cost harness family Set Cover."""
    workspace, order = _load_optional_order(args, "FLEET_INPUT_ERROR")
    h_conn, t_conn, h_end, t_end = _resolve_connector_args(args, workspace, order)
    avoid_s0 = _opt_bool(args, "avoid_s0_mismating", False)
    pairs = _parse_pairs_arg(args.get("pairs"), workspace, order)
    try:
        cover: FleetCoverResultV2 = solve_fleet_cover(
            workspace, pairs, candidate_harnesses=_opt_str_list(args, "harnesses"), avoid_s0_mismating=avoid_s0,
            host_connector_ref=h_conn, target_connector_ref=t_conn, host_end_id=h_end, target_end_id=t_end,
        )
    except (KeyError, ValueError) as exc:
        raise ToolExecutionError("FLEET_INPUT_ERROR", str(exc)) from exc

    ph_order = order or WorkOrderV2(
        order_id="fleet-cover", host_board_id=pairs[0][0] if pairs else workspace.boards[0].board_id,
        host_connector_ref=h_conn, targets=(), title="多版本最小 SKU 线束族 Set Cover",
    )
    ph_res = SolveResultV2(
        verdict="PASS" if cover.feasible else "UNSAT",
        snapshot_id=workspace.snapshot_id, order_id=ph_order.order_id, reason=cover.reason,
    )
    md_text = render_stock_recommendation_md(workspace, ph_order, ph_res, None, fleet_cover=cover)
    return {
        "snapshot_id": workspace.snapshot_id, "evidence_tier": workspace.evidence_tier,
        "avoid_s0_mismating": avoid_s0, "feasible": cover.feasible,
        "fleet_cover": cover.to_dict(), "summary_markdown": md_text,
    }


def _dialog_draft_payload(action: str, rev_dir: Path, rec: dict[str, Any], workspace: WorkspaceEvidenceV2) -> dict[str, Any]:
    return {
        "action": action, "revision_dir": str(rev_dir), "record": rec,
        "confirmation_digest": rec.get("confirmation_digest"),
        "confirmation_table": render_confirmation_table(rec, workspace),
    }


def tool_dialog_step(args: dict[str, Any]) -> dict[str, Any]:
    """Execute one stateful multi-turn dialog revision step with write-protection and recheck gate."""
    action = _req_str(args, "action")
    if action not in ("start", "resume", "whatif", "confirm"):
        raise InvalidToolParamsError("参数 'action' 必须为 start / resume / whatif / confirm 之一")
    orders_root = validate_output_dir(_opt_str(args, "orders_root") or "runs/v2_orders")
    order_id = _req_str(args, "order_id")
    ns = _build_review_namespace(args)
    try:
        workspace, _ = _load_workspace_source(ns)
    except (ConfirmationRequiredV2, FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("DIALOG_INPUT_ERROR", str(exc)) from exc

    session = DialogSessionV2(orders_root)
    try:
        if action == "start":
            text, patches = _opt_str(args, "text"), _parse_patch_ops(args.get("patches"))
            extractor = _opt_str(args, "extractor") or ("structured" if (patches and not text) else "rule")
            if extractor not in ("rule", "structured"):
                raise InvalidToolParamsError("参数 'extractor' 仅支持 'rule' 或 'structured'")
            rev_dir, rec = session.start(order_id, workspace, text=text, patches=patches, extractor=extractor)
            return _dialog_draft_payload("start", rev_dir, rec, workspace)

        from_rev = _opt_str(args, "from_rev") or _opt_str(args, "from_revision")
        if from_rev is None:
            raise InvalidToolParamsError(f"action={action!r} 需要必填参数 'from_rev'")
        if action == "resume":
            reply = _opt_str(args, "text") or _opt_str(args, "reply")
            patches, extractor = _parse_patch_ops(args.get("patches")), _opt_str(args, "extractor")
            if extractor is not None and extractor not in ("rule", "structured"):
                raise InvalidToolParamsError("参数 'extractor' 仅支持 'rule' 或 'structured'")
            rev_dir, rec = session.resume(
                order_id, from_rev, workspace, text=reply, patches=patches,
                extractor=extractor, branch_name=_opt_str(args, "branch"),
            )
            return _dialog_draft_payload("resume", rev_dir, rec, workspace)

        if action == "whatif":
            raw_scens = args.get("scenarios")
            if not isinstance(raw_scens, list) or not raw_scens:
                raise InvalidToolParamsError("action='whatif' 需要非空 'scenarios' 数组")
            scenarios: list[WhatIfScenario] = []
            for idx, item in enumerate(raw_scens):
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    raise InvalidToolParamsError(f"scenarios[{idx}] 必须包含字符串 'name' 与 'patches'")
                sc_patches = _parse_patch_ops(item.get("patches"), field_name=f"scenarios[{idx}].patches")
                scenarios.append(WhatIfScenario(name=item["name"].strip(), patches=sc_patches, description=str(item.get("description") or "")))
            comp = session.whatif(
                order_id, from_rev, workspace, scenarios,
                solve_fn=solve_and_recheck, persist_branches=_opt_bool(args, "persist_branches", False),
            )
            return {"action": "whatif", "comparison": comp.to_dict()}

        # action == "confirm": strictly require approve_digest + recheck_v2!
        approve_digest = _req_str(args, "approve_digest")
        report_dir_raw = _opt_str(args, "report_dir")
        report_dir = validate_output_dir(report_dir_raw) if report_dir_raw else None
        rev_dir, rec = session.confirm(order_id, from_rev, workspace, approve_digest=approve_digest, solve_fn=solve_and_recheck)
        rp = rec.get("recheck_proof")
        if not isinstance(rp, dict) or not rp.get("passed"):
            raise ToolExecutionError("RECHECK_FAILED", "独立复核未通过，拒绝确认放行", extra={"record": rec})
        bundle_summary = None
        if report_dir is not None and rec.get("work_order") is not None:
            order_obj, _ = build_work_order_v2(rec["constraints_state"], workspace, order_id=order_id)
            if order_obj is not None:
                s_res, r_proof = solve_and_recheck(workspace, order_obj, report_dir)
                if not r_proof.passed:
                    raise ToolExecutionError("RECHECK_FAILED", f"审阅包导出复核失败: {r_proof.detail}")
                bundle_summary = export_review_bundle(report_dir, workspace, order_obj, s_res, r_proof, _compute_order_matrix_cells(workspace, order_obj, s_res))
        return {"action": "confirm", "revision_dir": str(rev_dir), "verdict": rec.get("verdict"), "record": rec, "report_bundle": bundle_summary}
    except (DialogV2Error, RecheckErrorV2, ConfirmationRequiredV2, ValueError, FileNotFoundError) as exc:
        raise ToolExecutionError("DIALOG_ERROR", str(exc)) from exc


def tool_import_continuity(args: dict[str, Any]) -> dict[str, Any]:
    """Import a continuity-receipt/1 file (with optional candidate-wiring/2 for REPIN topologies)."""
    receipt_resolved = _resolve_input_path(_req_str(args, "receipt_path"))
    assert receipt_resolved is not None
    receipt_p = Path(receipt_resolved)
    if not receipt_p.is_file():
        raise ToolExecutionError("RECEIPT_NOT_FOUND", f"未找到通断回执文件: {receipt_resolved}")

    cand_raw = _opt_str(args, "candidate_path")
    cand_resolved = _resolve_input_path(cand_raw) if cand_raw else None
    if cand_resolved is not None and not Path(cand_resolved).is_file():
        raise ToolExecutionError("CANDIDATE_NOT_FOUND", f"未找到候选线序文件: {cand_resolved}")

    out_raw = _opt_str(args, "out_path")
    out_p: Path | None = None
    if out_raw is not None:
        raw_out = Path(out_raw).expanduser()
        if raw_out.is_dir():
            raise InvalidToolParamsError(f"out_path 必须为文件路径而非目录: {out_raw}")
        out_p = validate_output_dir(str(raw_out.parent)) / raw_out.name

    ns = _build_review_namespace(args)
    try:
        workspace, _ = _load_workspace_source(ns)
        if cand_resolved is not None:
            cand_data = strict_json_object(Path(cand_resolved).read_bytes(), str(cand_resolved))
            apply_fn = getattr(_continuity_mod, "apply_candidate_to_workspace", None)
            workspace = (
                apply_fn(workspace, cand_data, source=str(cand_resolved))
                if callable(apply_fn)
                else _apply_candidate_fallback(workspace, cand_data, source=str(cand_resolved))
            )
        updated = _continuity_mod.import_continuity_receipt(workspace, receipt_p)
    except ConfirmationRequiredV2 as exc:
        code = exc.issues[0].code if exc.issues else "CONTINUITY_IMPORT_ERROR"
        raise ToolExecutionError(code, str(exc), extra={"issues": [i.to_dict() for i in exc.issues]}) from exc
    except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        raise ToolExecutionError("CONTINUITY_IMPORT_ERROR", str(exc)) from exc

    latest = updated.continuity_measurements[-1]
    new_status = workspace_continuity_status(updated, latest.harness_id)
    payload: dict[str, Any] = {
        "imported": True, "candidate_applied": cand_resolved is not None, "snapshot_id": updated.snapshot_id,
        "harness_id": latest.harness_id, "measurement_id": latest.measurement_id, "all_passed": latest.all_passed,
        "continuity_status": new_status, "workspace_continuity_status": workspace_continuity_status(updated),
        "open_faults": list(latest.open_faults), "short_faults": list(latest.short_faults), "workspace": updated.to_dict(),
    }
    if out_p is not None:
        atomic_write_json(out_p, payload)
        payload["out_path"] = str(out_p)
    return payload


def tool_export_jlceda(args: dict[str, Any]) -> dict[str, Any]:
    """Headlessly export a JLCEDA Pro (.epro2 / .eprj3) project into a validated output directory."""
    project_resolved = _resolve_input_path(_req_str(args, "project_path"))
    assert project_resolved is not None
    target_dir = validate_output_dir(_req_str(args, "out_dir"))
    try:
        return export_jlceda_project(
            project_resolved, target_dir, board=_opt_str(args, "board"),
            lceda_exe=_opt_str(args, "lceda_exe"), file_type=_opt_str(args, "file_type") or "auto",
            keep_temp=_opt_bool(args, "keep_temp", False),
        )
    except (LcedaExportError, FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("LCEDA_EXPORT_ERROR", str(exc)) from exc


def _tool_def(
    name: str, desc: str, ann: dict[str, bool], props: dict[str, Any], *, required: list[str] | None = None, extra: bool = True
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": extra}
    if required:
        schema["required"] = required
    return {"name": name, "description": desc, "annotations": ann, "inputSchema": schema}


_RO_ANN, _RW_IDEMP_ANN, _RW_STATEFUL_ANN = _ann(True), _ann(False, idempotent=True), _ann(False, idempotent=False)

EXT_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _tool_def("compat_matrix", "生成 K×M×N 多版本板卡兼容矩阵与跨版本 S0/S1/S2 误插危害评估。", _RO_ANN, {
        **_REVIEW_PROPS,
        "hosts": {"type": "array", "items": {"type": "string"}, "description": "过滤主板 ID 列表"},
        "targets": {"type": "array", "items": {"type": "string"}, "description": "过滤目标板 ID 列表"},
        "harnesses": {"type": "array", "items": {"type": "string"}, "description": "过滤库存线束 ID 列表"},
        "host_connector_ref": {"type": "string", "description": "主板连接器位号"},
        "target_connector_ref": {"type": "string", "description": "目标板连接器位号"},
        "repin": {"type": "boolean", "default": False, "description": "是否对各配对计算改针前后对比"},
    }),
    _tool_def("fleet_cover", "求解覆盖全部目标板卡配对的最小 SKU / 最低成本线束族（Exact Set Cover），支持防 S0 误插过滤。", _RO_ANN, {
        **_REVIEW_PROPS,
        "pairs": {"type": "array", "items": {"type": "string"}, "description": "待覆盖 host:target 配对列表"},
        "harnesses": {"type": "array", "items": {"type": "string"}, "description": "候选线束 ID 列表"},
        "avoid_s0_mismating": {"type": "boolean", "default": False, "description": "是否剔除存在跨版本 S0 烧板风险的线束"},
    }),
    _tool_def("dialog_step", "执行有状态多轮工单修订流（start / resume / whatif / confirm），强制校验 orders_root 写保护与 confirm 摘要/recheck 门禁。", _RW_STATEFUL_ANN, {
        "action": {"type": "string", "enum": ["start", "resume", "whatif", "confirm"]},
        "order_id": {"type": "string", "description": "工单编号"},
        "orders_root": {"type": "string", "default": "runs/v2_orders", "description": "修订账本根目录"},
        "from_rev": {"type": "string", "description": "起点修订号（resume/whatif/confirm 必填）"},
        "text": {"type": "string", "description": "自然语言输入或补充文本"},
        "patches": {"type": "array", "items": {"type": "object"}, "description": "结构化 PatchOp 列表"},
        "branch": {"type": "string", "description": "可选分支名"},
        "scenarios": {"type": "array", "items": {"type": "object"}, "description": "whatif 假设场景列表"},
        "persist_branches": {"type": "boolean", "default": False},
        "approve_digest": {"type": "string", "description": "confirm 必填确认摘要 SHA-256"},
        "report_dir": {"type": "string", "description": "confirm 后可选导出审阅包目录"},
        **_REVIEW_PROPS,
    }, required=["action", "order_id"]),
    _tool_def("import_continuity", "导入台架通断实测回执（continuity-receipt/1），支持传入 REPIN candidate-wiring/2 升级改后拓扑为 measured。", _RW_IDEMP_ANN, {
        "receipt_path": {"type": "string", "description": "continuity-receipt/1 JSON 路径"},
        "candidate_path": {"type": "string", "description": "可选 REPIN 候选线序 candidate-wiring/2 JSON 路径"},
        "out_path": {"type": "string", "description": "可选写出更新后工作区 JSON 路径"},
        **_REVIEW_PROPS,
    }, required=["receipt_path"]),
    _tool_def("export_jlceda", "调用无头嘉立创 EDA Pro 导出工程（.epro2/.eprj3）为 export.json 与 Protel2 网表（out_dir 须通过写保护校验）。", _RW_IDEMP_ANN, {
        "project_path": {"type": "string", "description": "源工程路径（.epro2 / .eprj* / 工程目录）"},
        "out_dir": {"type": "string", "description": "导出输出目录"},
        "board": {"type": "string", "description": "多 PCB 时指定 PCB 名称"},
        "lceda_exe": {"type": "string", "description": "可选 lceda-pro 可执行文件路径"},
        "file_type": {"type": "string", "enum": ["auto", "JLCEDA Pro", "EasyEDA Pro"], "default": "auto"},
        "keep_temp": {"type": "boolean", "default": False},
    }, required=["project_path", "out_dir"], extra=False),
]

EXT_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "compat_matrix": tool_compat_matrix,
    "fleet_cover": tool_fleet_cover,
    "dialog_step": tool_dialog_step,
    "import_continuity": tool_import_continuity,
    "export_jlceda": tool_export_jlceda,
}

from .mcp_tools_catalog import CATALOG_TOOL_DEFINITIONS, CATALOG_TOOL_HANDLERS  # noqa: E402
from .mcp_tools_workflow import WORKFLOW_TOOL_DEFINITIONS, WORKFLOW_TOOL_HANDLERS  # noqa: E402

EXT_TOOL_DEFINITIONS.extend([*CATALOG_TOOL_DEFINITIONS, *WORKFLOW_TOOL_DEFINITIONS])
EXT_TOOL_HANDLERS.update({**CATALOG_TOOL_HANDLERS, **WORKFLOW_TOOL_HANDLERS})
