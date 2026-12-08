"""Zero-order `diff-epro2` quickstart CLI command: export -> scaffold -> confirm -> diff+solve+recheck+bundle."""

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import shlex
from pathlib import Path
from typing import Any

from ..adapters.jlceda_export import LcedaExportError, export_jlceda_project
from ..adapters.parsers import parse_role_table
from ..evidence import init_workspace_scaffold, load_workspace_manifest, parse_board_spec, validate_safe_output_dir
from ..evidence.role_confirm import confirm_board_roles
from ..io_utils import ConfirmationRequiredV2, atomic_write_bytes, atomic_write_json, strict_json_loads, strict_json_object
from ..reporting import export_review_bundle
from ..solver import diff_board_revisions, finalize_board_diff_report
from .common import EXIT_ERROR, EXIT_NEEDS_CONFIRMATION, VERDICT_EXIT_CODES, _compute_order_matrix_cells, _emit_error, _emit_json, solve_and_recheck

_JLCEDA_PROJECT_SUFFIXES: frozenset[str] = frozenset({".epro2", ".eprj", ".eprj2", ".eprj3"})
_EPRJ_SUFFIXES: frozenset[str] = frozenset({".eprj", ".eprj2", ".eprj3"})
_BENIGN_CONFIRM_META_KEYS: frozenset[str] = frozenset({"schema", "workspace_id", "exported_at", "generated_by"})
_UNCONFIRMED_STATUSES: frozenset[str] = frozenset({"TODO", "SUGGESTED_CONFIRM"})
_REQUIRED_ROLE_COLS: tuple[str, ...] = ("protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma")


def register_quickstart_subparser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `diff-epro2` zero-order quickstart subcommand on the CLI parser."""
    p = sub.add_parser("diff-epro2", help="零工单端到端改版审查（.epro2/导出目录 -> 脚手架 -> 角色确认门禁 -> 求解复核与审阅包）")
    p.add_argument("--host", required=True, help="主板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--old", required=True, help="旧版目标板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--new", required=True, help="新版目标板输入路径或 <board_id>=<path>[:pcb_name]")
    p.add_argument("--out-dir", required=True, help="输出根目录（受写保护校验）")
    p.add_argument("--confirmations", default=None, help="角色确认清单 JSON（role-confirmations/1 或确认条目数组）")
    p.add_argument("--old-target-conn", default=None, help="旧版目标板连接器位号（跨位号改版时指定）")
    p.add_argument("--new-target-conn", default=None, help="新版目标板连接器位号（跨位号改版时指定）")
    p.add_argument("--host-conn", default=None, help="主板连接器位号（默认自动推断）")
    p.add_argument("--harness-id", default="H01", help="初始线束编号（默认 H01）")
    p.add_argument("--catalog", default=None, help="附加自定义 connector-catalog/1 JSON 路径")
    p.add_argument("--lceda-exe", default=None, help="指定 lceda-pro 可执行文件路径")
    p.add_argument("--l3-node-budget", type=int, default=None, help="L3 分支定界最大搜索节点预算（默认 50000）")
    p.add_argument("--overwrite", action="store_true", help="允许重新导出并覆盖既有工作区脚手架")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.set_defaults(handler=_cmd_diff_epro2)


def _derive_board_id(src_path: Path, role_fallback: str, used_ids: set[str]) -> str:
    cand = src_path.parent.name if src_path.name.lower() == "export.json" else (src_path.stem if src_path.suffix else src_path.name)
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


def _prepare_board_source(
    board_id: str, src_path: Path, pcb_name: str | None, out_root: Path, *, lceda_exe: str | None, overwrite: bool,
) -> Path:
    if not src_path.exists():
        raise FileNotFoundError(f"找不到板卡 {board_id!r} 的数据源: {src_path}")
    if src_path.is_dir() and (src_path / "export.json").is_file():
        return src_path
    if src_path.is_file() and (src_path.name.lower() == "export.json" or src_path.suffix.lower() == ".kicad_net"):
        return src_path

    if src_path.is_file() and src_path.suffix.lower() in _JLCEDA_PROJECT_SUFFIXES:
        pass
    elif src_path.is_dir():
        eprj = [p for p in sorted(src_path.iterdir()) if p.is_file() and p.suffix.lower() in _EPRJ_SUFFIXES]
        if len(eprj) != 1:
            msg = f"包含多个工程文件: {', '.join(p.name for p in eprj)}" if eprj else "既无 export.json 也无 .eprj* 工程文件"
            raise ValueError(f"目录 {src_path} {msg}")
    else:
        raise ValueError(f"不支持的板卡数据源格式: {src_path}")

    export_dir = out_root / "exports" / board_id
    if (export_dir / "export.json").is_file() and not overwrite:
        return export_dir
    kw: dict[str, Any] = {"lceda_exe": lceda_exe}
    if pcb_name:
        kw["board"] = pcb_name
    export_jlceda_project(src_path, export_dir, **kw)
    return export_dir


def _load_confirmations_payload(path: Path) -> tuple[list[Any], dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"未找到确认清单文件: {path}")
    parsed = strict_json_loads(path.read_text(encoding="utf-8-sig"), str(path))
    if isinstance(parsed, list):
        return parsed, {}
    if isinstance(parsed, dict):
        schema = parsed.get("schema")
        if schema is not None and schema != "role-confirmations/1":
            raise ValueError(f"不支持的确认清单 schema: {schema!r}（仅支持 'role-confirmations/1'）")
        extra = {k: v for k, v in parsed.items() if k != "confirmations" and k not in _BENIGN_CONFIRM_META_KEYS}
        items = parsed.get("confirmations")
        return ([] if items is None else (items if isinstance(items, list) else [items])), extra
    raise ValueError(f"{path} 必须为 JSON 数组或 role-confirmations/1 对象")


def _is_row_pending(row: dict[str, str]) -> bool:
    status = str(row.get("confirm_status") or "").strip().upper()
    if status in _UNCONFIRMED_STATUSES or status not in ("CONFIRMED", "AUTO_SAFE", ""):
        return True
    if any(str(row.get(col) or "").strip().upper() == "TODO" for col in _REQUIRED_ROLE_COLS):
        return True
    return not str(row.get("role") or "").strip()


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
    ):
        if val := getattr(args, attr, None):
            parts.extend([flag, str(val)])
    if args.harness_id and args.harness_id != "H01":
        parts.extend(["--harness-id", str(args.harness_id)])
    if args.l3_node_budget is not None:
        parts.extend(["--l3-node-budget", str(args.l3_node_budget)])
    return shlex.join(parts)


def _cmd_diff_epro2(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    out_root = validate_safe_output_dir(args.out_dir)

    used_ids: set[str] = set()
    host_id, host_raw, host_pcb = _resolve_board_input(args.host, "host", used_ids)
    old_id, old_raw, old_pcb = _resolve_board_input(args.old, "old_target", used_ids)
    new_id, new_raw, new_pcb = _resolve_board_input(args.new, "new_target", used_ids)

    try:
        host_src = _prepare_board_source(host_id, host_raw, host_pcb, out_root, lceda_exe=args.lceda_exe, overwrite=bool(args.overwrite))
        old_src = _prepare_board_source(old_id, old_raw, old_pcb, out_root, lceda_exe=args.lceda_exe, overwrite=bool(args.overwrite))
        new_src = _prepare_board_source(new_id, new_raw, new_pcb, out_root, lceda_exe=args.lceda_exe, overwrite=bool(args.overwrite))
    except LcedaExportError as exc:
        return _emit_error(str(exc), as_json=as_json, code="LCEDA_EXPORT_ERROR")

    ws_dir = out_root / "workspace"
    ws_manifest = ws_dir / "workspace.json"
    if not ws_manifest.is_file() or args.overwrite:
        specs = [
            f"{bid}={src}" + (f":{pcb}" if pcb else "")
            for bid, src, pcb in ((host_id, host_src, host_pcb), (old_id, old_src, old_pcb), (new_id, new_src, new_pcb))
        ]
        init_workspace_scaffold(
            ws_dir, host_specs=[specs[0]], target_specs=specs[1:],
            catalog=Path(args.catalog) if args.catalog else None, harness_id=args.harness_id, overwrite=bool(args.overwrite),
        )

    if args.confirmations:
        items, extra = _load_confirmations_payload(Path(args.confirmations))
        confirm_board_roles(confirmations=items, workspace_path=ws_manifest, bind_workspace=True, extra_args=extra or None)

    board_statuses, total_pending = _audit_workspace_roles(ws_manifest)
    editor_html = ws_dir / "roles_editor.html"
    if total_pending > 0:
        next_cmd = _build_next_command(args, out_root / "role_confirmations.json")
        if as_json:
            _emit_json({
                "verdict": "NEEDS_CONFIRMATION", "status": "NEEDS_CONFIRMATION",
                "workspace_manifest": str(ws_manifest), "roles_editor_html": str(editor_html),
                "pending_count": total_pending, "boards": board_statuses, "next_command": next_cmd,
            })
        else:
            print(f"[NEEDS_CONFIRMATION] 存在 {total_pending} 条待人工确认引脚（严禁自动放行）")
            print(f"  工作区清单 : {ws_manifest}\n  角色确认页 : {editor_html}")
            for bs in board_statuses:
                print(f"  - {bs['board_id']}: 待确认 {bs['pending_count']}/{bs['total_rows']} ({bs['roles_csv']})")
            print(f"  确认后请运行: {next_cmd}")
        return EXIT_NEEDS_CONFIRMATION

    loaded = load_workspace_manifest(ws_manifest)
    diff_base, order = diff_board_revisions(
        loaded.workspace, host_id, old_id, new_id, harness_id=args.harness_id,
        host_connector_ref=args.host_conn, old_target_conn=args.old_target_conn, new_target_conn=args.new_target_conn,
    )
    bundle_dir = out_root / "review_bundle"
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
            "diff_report": diff_report, "review_bundle": bundle,
        })
    else:
        moves_lbl = sol.moved_terminals if sol is not None else "-"
        hid_lbl = sol.harness_id if sol is not None else "-"
        haz_lbl = f"{after_old['max_severity']} (compatible={after_old['compatible']})" if isinstance(after_old, dict) else "-"
        print(f"[{solve_result.verdict}] 线束={hid_lbl} | 动针={moves_lbl} | 独立复核={'PASSED' if recheck_proof.passed else 'FAILED'}")
        print(f"  改后反插旧板危害 : {haz_lbl}\n  接线对比视图     : {bundle_dir / 'wiring_viewer.html'}")
        print(f"  改针作业 SOP     : {bundle_dir / 'rework_sop.html'}\n  差异报告         : {diff_md_path}")
    return VERDICT_EXIT_CODES.get(solve_result.verdict, EXIT_ERROR)


__all__ = ["_cmd_diff_epro2", "register_quickstart_subparser"]
