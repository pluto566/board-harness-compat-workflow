"""Zero-order `diff-epro2` quickstart CLI command: export -> scaffold -> confirm -> diff+solve+recheck+bundle."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shlex
from pathlib import Path, PurePosixPath
from typing import Any

from ..adapters.jlceda_export import LcedaExportError
from ..adapters.parsers import parse_role_table
from ..evidence import init_workspace_scaffold, load_workspace_manifest, parse_board_spec, validate_safe_output_dir
from ..evidence.role_confirm import confirm_board_roles
from ..evidence.role_confirm_io import load_confirmations_file
from ..evidence.role_inherit import ROLE_CSV_COLUMNS, apply_role_inheritance, roles_csv_text
from ..io_utils import (
    ConfirmationRequiredV2, atomic_write_bytes, atomic_write_json, directory_lock, manifest_id, strict_json_loads,
    strict_json_object,
)
from ..reporting import export_review_bundle
from ..reporting.roles_editor_html import render_roles_editor_html
from ..solver import diff_board_revisions, finalize_board_diff_report
from .common import EXIT_ERROR, EXIT_NEEDS_CONFIRMATION, VERDICT_EXIT_CODES, _compute_order_matrix_cells, _emit_error, _emit_json, solve_and_recheck
from .quickstart_sources import prepare_board_source

_UNCONFIRMED_STATUSES: frozenset[str] = frozenset({"TODO", "SUGGESTED_CONFIRM"})
_REQUIRED_ROLE_COLS: tuple[str, ...] = ("protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma")
_WORKSPACE_ID_PREFIX = "diff-epro2-"


def register_quickstart_subparser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `diff-epro2` zero-order quickstart subcommand on the CLI parser."""
    p = sub.add_parser("diff-epro2", help="零工单端到端改版审查（.epro2/导出目录 -> 脚手架 -> 角色确认门禁 -> 求解复核与审阅包）")
    p.add_argument("--host", required=True, help="主板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--old", required=True, help="旧版目标板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--new", required=True, help="新版目标板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--out-dir", required=True, help="输出根目录（受写保护校验，工程变更后在 revisions/ 生成新审查）")
    p.add_argument("--confirmations", default=None, help="角色确认清单 JSON（role-confirmations/1 或确认条目数组）")
    p.add_argument(
        "--inherit-old-roles", default=None, metavar="CSV",
        help="上一版已确认角色表 CSV：先安全继承给 old 板，old 板就绪后按 new_target_conn -> old_target_conn 映射继承给 new 板（统计为本次调用实际继承行数）",
    )
    p.add_argument("--old-target-conn", default=None, help="旧版目标板连接器位号（跨位号改版时指定）")
    p.add_argument("--new-target-conn", default=None, help="新版目标板连接器位号（跨位号改版时指定）")
    p.add_argument("--host-conn", default=None, help="主板连接器位号（默认自动推断）")
    p.add_argument("--harness-id", default="H01", help="初始线束编号（默认 H01）")
    p.add_argument("--catalog", default=None, help="附加自定义 connector-catalog/1 JSON 路径")
    p.add_argument("--lceda-exe", default=None, help="指定 lceda-pro 可执行文件路径")
    p.add_argument("--l3-node-budget", type=int, default=None, help="L3 分支定界最大搜索节点预算（默认 50000）")
    p.add_argument("--overwrite", action="store_true", help="允许重新导出并覆盖既有工作区脚手架")
    p.add_argument(
        "--assist-llm", action="store_true",
        help="可选：启用受控 LLM 整板批量草案推断（未配置模型时自动安全降级为纯规则）",
    )
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(handler=_cmd_diff_epro2)


def _derive_board_id(src_path: Path, role_fallback: str, used_ids: set[str]) -> str:
    norm = PurePosixPath(str(src_path).replace("\\", "/"))
    cand = norm.parent.name if norm.name.lower() == "export.json" else (norm.stem if norm.suffix else norm.name)
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cand.strip()).strip("._-") or role_fallback
    bid = cleaned if cleaned not in used_ids else role_fallback
    idx = 2
    while bid in used_ids:
        bid = f"{role_fallback}_{idx}"
        idx += 1
    used_ids.add(bid)
    return bid


def _resolve_board_input(raw_spec: str, role_fallback: str, used_ids: set[str]) -> tuple[str, Path, str | None]:
    text = raw_spec.strip()
    if not text:
        raise ValueError(f"板卡参数 {role_fallback} 不能为空")
    if "=" in text and not any(ch in text.split("=", 1)[0] for ch in ("/", "\\", ":")):
        bid, src_path, pcb_name = parse_board_spec(text)
        if bid in used_ids:
            raise ValueError(f"重复 board_id: {bid!r}")
        used_ids.add(bid)
        return bid, src_path, pcb_name

    rest, pcb_name = text, None
    colon_idx = rest.rfind(":")
    if colon_idx == 0 or (colon_idx == 1 and not rest[0].isalpha()):
        raise ValueError(f"无效板卡路径规格: {raw_spec!r}")
    if colon_idx >= 2 and not Path(rest).exists():
        cand_path, cand_pcb = rest[:colon_idx].strip(), rest[colon_idx + 1 :].strip()
        if not cand_pcb or "/" in cand_pcb or "\\" in cand_pcb:
            raise ValueError(f"无效 :pcb_name: {raw_spec!r}")
        rest, pcb_name = cand_path, cand_pcb
    src_path = Path(rest)
    return _derive_board_id(src_path, role_fallback, used_ids), src_path, pcb_name


def _is_row_pending(row: dict[str, str]) -> bool:
    status = str(row.get("confirm_status") or "").strip().upper()
    if status in _UNCONFIRMED_STATUSES or status not in ("CONFIRMED", "AUTO_SAFE", ""):
        return True
    if any(str(row.get(col) or "").strip().upper() == "TODO" for col in _REQUIRED_ROLE_COLS):
        return True
    return not str(row.get("role") or "").strip()


def _roles_csv_path(ws_manifest: Path, board_id: str) -> Path:
    ws_doc = strict_json_object(ws_manifest.read_bytes(), str(ws_manifest))
    for entry in ws_doc.get("boards", []):
        if isinstance(entry, dict) and str(entry.get("board_id")) == board_id:
            return ws_manifest.parent / str(entry.get("role_table") or f"roles_{board_id}.csv")
    raise ConfirmationRequiredV2("UNKNOWN_BOARD", str(ws_manifest), f"工作区不存在板卡 {board_id!r}")


def _load_roles_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise ConfirmationRequiredV2("ROLES_FILE_NOT_FOUND", str(path), f"缺少板卡角色表: {path}")
    reader = csv.DictReader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline=""))
    return [{k.strip(): (v.strip() if isinstance(v, str) else "") for k, v in row.items() if k and k.strip()} for row in reader]


def _pending_row_count(rows: list[dict[str, str]]) -> int:
    return sum(1 for row in rows if _is_row_pending(row))


def _inherit_into_roles_csv(
    path: Path, *, prev_csv: Path, prev_board_label: str, conn_ref_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    result = apply_role_inheritance(
        _load_roles_rows(path), prev_roles_csv=prev_csv, prev_board_label=prev_board_label, conn_ref_map=conn_ref_map,
    )
    atomic_write_bytes(path, roles_csv_text(result.rows).encode("utf-8"))
    return result.summary()


def _apply_old_roles_inheritance(
    ws_manifest: Path, *, old_board_id: str, new_board_id: str, confirmed_csv: Path,
    old_conn: str | None, new_conn: str | None,
) -> dict[str, Any]:
    old_csv = _roles_csv_path(ws_manifest, old_board_id)
    old_stats = _inherit_into_roles_csv(old_csv, prev_csv=confirmed_csv, prev_board_label=old_board_id)
    old_pending = _pending_row_count(_load_roles_rows(old_csv))
    report: dict[str, Any] = {
        "confirmed_roles_csv": str(confirmed_csv),
        "old_board": old_stats,
        "new_board": None,
        "new_board_status": "skipped_old_board_not_ready",
        "conn_ref_map": None,
    }
    if old_pending:
        report["inherited_count"] = old_stats["inherited_count"]
        report["changed_count"] = old_stats["changed_count"]
        report["remaining_pending_count"] = old_pending
        return report

    conn_ref_map = {new_conn: old_conn} if old_conn and new_conn else None
    new_csv = _roles_csv_path(ws_manifest, new_board_id)
    new_stats = _inherit_into_roles_csv(
        new_csv, prev_csv=old_csv, prev_board_label=old_board_id, conn_ref_map=conn_ref_map,
    )
    report.update({
        "new_board": new_stats,
        "new_board_status": "applied",
        "conn_ref_map": conn_ref_map,
        "inherited_count": old_stats["inherited_count"] + new_stats["inherited_count"],
        "changed_count": old_stats["changed_count"] + new_stats["changed_count"],
        "remaining_pending_count": new_stats["pending_count"],
    })
    return report


def _format_inheritance_lines(report: dict[str, Any] | None) -> list[str]:
    if not report:
        return []
    lines = []
    for key, label in (("old_board", "old"), ("new_board", "new")):
        stats = report.get(key)
        if stats:
            lines.append(
                f"  角色继承 {label}({stats['prev_board_label']}): inherited={stats['inherited_count']} "
                f"changed={stats['changed_count']} 剩余待确认={stats['pending_count']}"
            )
    if report.get("new_board_status") != "applied":
        lines.append(f"  新板继承未执行: {report['new_board_status']}")
    return lines


_ROLES_EDITOR_DATA_RE = re.compile(
    r'<script type="application/json" id="roles-editor-data">(.*?)</script>', re.S,
)


def _refresh_roles_editor_html(ws_manifest: Path) -> None:
    """Re-render the editor after inheritance while preserving inference/evidence fields."""
    ws_dir = ws_manifest.parent
    html_path = ws_dir / "roles_editor.html"
    payload: dict[str, Any] | None = None
    if html_path.is_file():
        match = _ROLES_EDITOR_DATA_RE.search(html_path.read_text(encoding="utf-8"))
        if match:
            try:
                loaded = json.loads(match.group(1))
                payload = loaded if isinstance(loaded, dict) else None
            except json.JSONDecodeError:
                payload = None
    if payload is not None and isinstance(payload.get("boards"), list):
        for board in payload["boards"]:
            if not isinstance(board, dict) or not board.get("board_id"):
                continue
            try:
                csv_rows = _load_roles_rows(_roles_csv_path(ws_manifest, str(board["board_id"])))
            except ConfirmationRequiredV2:
                continue
            by_pin = {(row.get("connector_ref", ""), row.get("cavity", "")): row for row in csv_rows}
            for row in board.get("rows") or []:
                csv_row = by_pin.get((row.get("connector_ref", ""), row.get("cavity", "")))
                if csv_row is not None:
                    for column in ROLE_CSV_COLUMNS:
                        row[column] = csv_row.get(column, "")
    atomic_write_bytes(html_path, render_roles_editor_html(payload if payload is not None else ws_dir).encode("utf-8"))


def _audit_workspace_roles(ws_manifest: Path) -> tuple[list[dict[str, Any]], int]:
    ws_doc = strict_json_object(ws_manifest.read_bytes(), str(ws_manifest))
    ws_dir = ws_manifest.parent
    board_statuses: list[dict[str, Any]] = []
    total_pending = 0
    unlinked_ready: list[tuple[dict[str, Any], Path]] = []

    for entry in (b for b in ws_doc.get("boards", []) if isinstance(b, dict) and b.get("board_id")):
        bid = str(entry["board_id"])
        roles_csv = ws_dir / str(entry.get("role_table") or f"roles_{bid}.csv")
        if not roles_csv.is_file():
            raise ConfirmationRequiredV2("ROLES_FILE_NOT_FOUND", str(roles_csv), f"缺少板卡 {bid} 角色表: {roles_csv}")
        reader = csv.DictReader(io.StringIO(roles_csv.read_bytes().decode("utf-8-sig"), newline=""))
        rows = [{k.strip(): (v.strip() if isinstance(v, str) else "") for k, v in r.items() if k and k.strip()} for r in reader]
        pending = sum(1 for row in rows if _is_row_pending(row))
        total_pending += pending
        board_statuses.append({
            "board_id": bid, "roles_csv": str(roles_csv), "pending_count": pending,
            "total_rows": len(rows), "ready": pending == 0, "role_table_bound": bool(entry.get("role_table")),
        })
        if pending == 0 and not entry.get("role_table"):
            unlinked_ready.append((entry, roles_csv))

    if total_pending == 0 and unlinked_ready:
        for entry, roles_csv in unlinked_ready:
            parse_role_table(roles_csv)
            entry["role_table"] = Path(os.path.relpath(roles_csv.resolve(), ws_dir.resolve())).as_posix()
        atomic_write_json(ws_manifest, ws_doc)
        for st in board_statuses:
            st["role_table_bound"] = True
    return board_statuses, total_pending


def _build_next_command(args: argparse.Namespace, confirm_hint: Path) -> str:
    parts = [
        "python", "-B", "-m", "harness", "diff-epro2",
        "--host", str(args.host), "--old", str(args.old), "--new", str(args.new),
        "--out-dir", str(args.out_dir), "--confirmations", str(confirm_hint),
    ]
    for flag, attr in (
        ("--host-conn", "host_conn"), ("--old-target-conn", "old_target_conn"),
        ("--new-target-conn", "new_target_conn"), ("--catalog", "catalog"), ("--lceda-exe", "lceda_exe"),
        ("--inherit-old-roles", "inherit_old_roles"),
    ):
        if val := getattr(args, attr, None):
            parts.extend([flag, str(val)])
    if args.harness_id and args.harness_id != "H01":
        parts.extend(["--harness-id", str(args.harness_id)])
    if args.l3_node_budget is not None:
        parts.extend(["--l3-node-budget", str(args.l3_node_budget)])
    return shlex.join(parts)


def _prepare_diff_workspace(
    args: argparse.Namespace, out_root: Path, specs: list[str], workspace_id: str,
) -> tuple[Path, dict[str, Any] | None]:
    ws_dir = out_root / "workspace"
    initial_manifest = ws_dir / "workspace.json"
    manifest = None
    if ws_dir.exists():
        if initial_manifest.is_file():
            manifest = strict_json_object(initial_manifest.read_bytes(), str(initial_manifest))
        if not manifest or manifest.get("workspace_id") != workspace_id:
            ws_dir = out_root / "revisions" / workspace_id / "workspace"

    ws_dir = validate_safe_output_dir(ws_dir)
    ws_manifest = ws_dir / "workspace.json"
    if ws_manifest.is_file() and ws_manifest != initial_manifest:
        manifest = strict_json_object(ws_manifest.read_bytes(), str(ws_manifest))
        if manifest.get("workspace_id") != workspace_id:
            raise ConfirmationRequiredV2("WORKSPACE_REVISION_MISMATCH", str(ws_manifest), "工作区记录的工程版本与当前输入不一致")
    if not ws_manifest.is_file() or args.overwrite:
        return ws_manifest, init_workspace_scaffold(
            ws_dir, host_specs=[specs[0]], target_specs=specs[1:],
            catalog=Path(args.catalog) if args.catalog else None, harness_id=args.harness_id,
            overwrite=bool(args.overwrite or ws_dir.exists()), assist_llm=bool(getattr(args, "assist_llm", False)),
            workspace_id=workspace_id,
        )
    if not (ws_dir / "roles_editor.html").is_file():
        _refresh_roles_editor_html(ws_manifest)
    return ws_manifest, None


def _apply_diff_confirmations(path: Path, ws_manifest: Path, workspace_id: str, *, require_workspace_id: bool) -> None:
    text = path.read_text(encoding="utf-8-sig")
    payload = strict_json_loads(text, str(path))
    confirmed_workspace = payload.get("workspace_id") if isinstance(payload, dict) else None
    versioned = isinstance(confirmed_workspace, str) and re.fullmatch(
        re.escape(_WORKSPACE_ID_PREFIX) + r"[0-9a-f]{64}", confirmed_workspace,
    )
    if (require_workspace_id or versioned) and confirmed_workspace != workspace_id:
        editor = ws_manifest.parent / "roles_editor.html"
        raise ConfirmationRequiredV2(
            "STALE_ROLE_CONFIRMATIONS", str(path), f"角色确认清单与本次工程版本不一致，请打开 {editor} 重新核对并导出清单",
        )
    confirmations, extra_args = load_confirmations_file(text, source=str(path))
    confirm_board_roles(confirmations=confirmations, extra_args=extra_args, workspace_path=ws_manifest, bind_workspace=True)


def _cmd_diff_epro2(args: argparse.Namespace) -> int:
    out_root = validate_safe_output_dir(args.out_dir)
    with directory_lock(out_root, stale_after_seconds=7200, owner="diff-epro2"):
        return _run_diff_epro2(args, out_root)


def _run_diff_epro2(args: argparse.Namespace, out_root: Path) -> int:
    as_json = bool(getattr(args, "json", False))
    used_ids: set[str] = set()
    inputs = [
        _resolve_board_input(value, role, used_ids)
        for value, role in ((args.host, "host"), (args.old, "old_target"), (args.new, "new_target"))
    ]
    host_id, old_id, new_id = (item[0] for item in inputs)

    versions, specs = [], []
    try:
        for board_id, source, pcb in inputs:
            prepared, digest = prepare_board_source(
                board_id, source, pcb, out_root, lceda_exe=args.lceda_exe, overwrite=bool(args.overwrite),
            )
            versions.append((board_id, digest, pcb))
            specs.append(f"{board_id}={prepared}" + (f":{pcb}" if pcb else ""))
    except LcedaExportError as exc:
        return _emit_error(str(exc), as_json=as_json, code="LCEDA_EXPORT_ERROR")

    workspace_id = _WORKSPACE_ID_PREFIX + manifest_id(versions)
    ws_manifest, init_summary = _prepare_diff_workspace(args, out_root, specs, workspace_id)
    ws_dir = ws_manifest.parent
    revision_out = ws_dir.parent
    if args.confirmations:
        _apply_diff_confirmations(
            Path(args.confirmations).expanduser(), ws_manifest, workspace_id, require_workspace_id=revision_out != out_root,
        )

    inheritance_report = None
    if args.inherit_old_roles:
        inheritance_report = _apply_old_roles_inheritance(
            ws_manifest, old_board_id=old_id, new_board_id=new_id,
            confirmed_csv=Path(args.inherit_old_roles),
            old_conn=args.old_target_conn, new_conn=args.new_target_conn,
        )
        _refresh_roles_editor_html(ws_manifest)

    board_statuses, total_pending = _audit_workspace_roles(ws_manifest)
    assist_llm_note = str((init_summary or {}).get("assist_llm_note") or "")
    editor_html = ws_dir / "roles_editor.html"
    if total_pending > 0:
        next_cmd = _build_next_command(args, revision_out / "role_confirmations.json")
        if as_json:
            _emit_json({
                "verdict": "NEEDS_CONFIRMATION", "status": "NEEDS_CONFIRMATION",
                "workspace_manifest": str(ws_manifest), "roles_editor_html": str(editor_html),
                "pending_count": total_pending, "boards": board_statuses, "next_command": next_cmd,
                "role_inheritance": inheritance_report, "assist_llm_note": assist_llm_note or None,
            })
        else:
            print(f"[NEEDS_CONFIRMATION] 存在 {total_pending} 条待人工确认引脚（严禁自动放行）")
            print(f"  工作区清单 : {ws_manifest}\n  角色确认页 : {editor_html}")
            if assist_llm_note:
                print(f"  [LLM提示] {assist_llm_note}")
            for bs in board_statuses:
                print(f"  - {bs['board_id']}: 待确认 {bs['pending_count']}/{bs['total_rows']} ({bs['roles_csv']})")
            for line in _format_inheritance_lines(inheritance_report):
                print(line)
            print(f"  确认后请运行: {next_cmd}")
        return EXIT_NEEDS_CONFIRMATION

    loaded = load_workspace_manifest(ws_manifest)
    diff_base, order = diff_board_revisions(
        loaded.workspace, host_id, old_id, new_id, harness_id=args.harness_id,
        host_connector_ref=args.host_conn, old_target_conn=args.old_target_conn, new_target_conn=args.new_target_conn,
    )
    bundle_dir = revision_out / "review_bundle"
    solve_result, recheck_proof = solve_and_recheck(loaded.workspace, order, candidate_dir=bundle_dir, l3_node_budget=args.l3_node_budget)
    if not recheck_proof.passed:
        return _emit_error(f"独立复核失败: {recheck_proof.detail}", as_json=as_json, code="RECHECK_FAILED")

    diff_report = finalize_board_diff_report(loaded.workspace, diff_base, order, solve_result, recheck_proof)
    matrix_cells = _compute_order_matrix_cells(loaded.workspace, order, solve_result)
    bundle = export_review_bundle(bundle_dir, loaded.workspace, order, solve_result, recheck_proof, matrix_cells=matrix_cells)
    diff_json_path, diff_md_path = bundle_dir / "diff_report.json", bundle_dir / "diff_report.md"
    atomic_write_json(diff_json_path, diff_report)
    atomic_write_bytes(diff_md_path, (diff_report["summary_markdown"] + "\n").encode("utf-8"))

    sol, after_old = solve_result.primary_solution, diff_report.get("after_on_old_target_hazard")
    if as_json:
        _emit_json({
            "verdict": solve_result.verdict, "status": solve_result.verdict,
            "workspace_manifest": str(ws_manifest), "bundle_dir": str(bundle_dir),
            "wiring_viewer_html": str(bundle_dir / "wiring_viewer.html"),
            "rework_sop_html": str(bundle_dir / "rework_sop.html"),
            "diff_report_json": str(diff_json_path), "diff_report_md": str(diff_md_path),
            "audit_summary_json": str(bundle_dir / "audit_summary.json"),
            "moved_terminals": sol.moved_terminals if sol is not None else None,
            "harness_id": sol.harness_id if sol is not None else None,
            "recheck_passed": recheck_proof.passed, "cross_plugging_hazard": after_old,
            "pending_count": 0, "role_inheritance": inheritance_report,
            "assist_llm_note": assist_llm_note or None,
            "diff_report": diff_report, "review_bundle": bundle,
        })
    else:
        moves_lbl = sol.moved_terminals if sol is not None else "-"
        hid_lbl = sol.harness_id if sol is not None else "-"
        haz_lbl = f"{after_old['max_severity']} (compatible={after_old['compatible']})" if isinstance(after_old, dict) else "-"
        print(f"[{solve_result.verdict}] 线束={hid_lbl} | 动针={moves_lbl} | 独立复核={'PASSED' if recheck_proof.passed else 'FAILED'}")
        print(f"  改后反插旧板危害 : {haz_lbl}\n  接线对比视图     : {bundle_dir / 'wiring_viewer.html'}")
        print(f"  改针作业 SOP     : {bundle_dir / 'rework_sop.html'}\n  差异报告         : {diff_md_path}")
        if assist_llm_note:
            print(f"  [LLM提示] {assist_llm_note}")
        for line in _format_inheritance_lines(inheritance_report):
            print(line)
    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)


__all__ = ["_cmd_diff_epro2", "register_quickstart_subparser"]
