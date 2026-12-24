"""CLI subcommand handler for `workspace` (init, scenarios, verify, import-continuity)."""

from __future__ import annotations

import argparse
from pathlib import Path

from cases.benchmarks import list_scenarios, load_scenario

from ..adapters.jlceda_export import LcedaExportError, export_jlceda_project
from ..evidence import (
    import_continuity_receipt,
    init_workspace_scaffold,
    load_workspace_manifest,
    parse_board_spec,
    validate_safe_output_dir,
    workspace_continuity_status,
)
from ..evidence.continuity import receipt_record_fields
from ..io_utils import atomic_write_json, require
from .common import EXIT_ERROR, EXIT_NEEDS_CONFIRMATION, EXIT_OK, EXIT_UNSAT, _emit_error, _emit_json, _load_order_for_review, _load_workspace_source


def _parse_inherit_roles(specs: list[str] | None) -> dict[str, Path]:
    parsed: dict[str, Path] = {}
    for raw in specs or []:
        text = str(raw).strip()
        if "=" not in text:
            raise ValueError(f"--inherit-roles 需要 <board_id>=<confirmed_roles.csv> 格式: {raw!r}")
        board_id, path_text = (part.strip() for part in text.split("=", 1))
        if not board_id or not path_text:
            raise ValueError(f"--inherit-roles 参数不完整: {raw!r}")
        if board_id in parsed:
            raise ValueError(f"--inherit-roles 重复指定板卡 {board_id!r}")
        parsed[board_id] = Path(path_text)
    return parsed


def _cmd_workspace(args: argparse.Namespace) -> int:
    action = args.workspace_cmd

    if action == "scenarios":
        rows = []
        for name in list_scenarios():
            ws, wo = load_scenario(name)
            max_c = max((c.circuits for c in ws.connectors), default=0)
            rows.append(
                {
                    "name": name,
                    "order_id": wo.order_id,
                    "title": wo.title,
                    "evidence_tier": ws.evidence_tier,
                    "trust_verified": ws.trust_verified,
                    "boards": len(ws.boards),
                    "harnesses": len(ws.inventory),
                    "max_circuits": max_c,
                }
            )
        if args.json:
            _emit_json({"scenarios": rows})
        else:
            print("内置复杂工程基准场景（全部严格标注 synthetic_benchmark，非真实 EDA 导出）：")
            for r in rows:
                print(
                    f"  - {r['name']:<30} [{r['evidence_tier']}] boards={r['boards']} "
                    f"harnesses={r['harnesses']} max_pins={r['max_circuits']} | {r['title']}"
                )
        return EXIT_OK

    if action == "verify":
        cache_dir = Path(args.cache_dir) if args.cache_dir else None
        trust_root = Path(args.trust_root) if args.trust_root else None
        loaded = load_workspace_manifest(Path(args.manifest), cache_dir=cache_dir, trust_root=trust_root)
        ws = loaded.workspace
        payload = {
            "verified": True,
            "snapshot_id": ws.snapshot_id,
            "evidence_tier": ws.evidence_tier,
            "trust_verified": ws.trust_verified,
            "continuity_status": workspace_continuity_status(ws),
            "board_count": len(ws.boards),
            "boards": [b.board_id for b in ws.boards],
            "harnesses": [h.harness_id for h in ws.inventory],
            "cache_hits": list(loaded.cache_hits),
            "cache_misses": list(loaded.cache_misses),
        }
        if args.json:
            _emit_json(payload)
        else:
            print(
                f"[WORKSPACE VERIFIED] snapshot={ws.snapshot_id[:16]}... "
                f"tier={ws.evidence_tier} continuity={payload['continuity_status']}"
            )
            print(f"  boards={payload['boards']} harnesses={payload['harnesses']}")
            print(f"  cache_hits={payload['cache_hits']} cache_misses={payload['cache_misses']}")
        return EXIT_OK

    if action == "init":
        inherit_roles = _parse_inherit_roles(getattr(args, "inherit_roles", None))
        known_ids = {parse_board_spec(spec)[0] for spec in [*args.host, *args.target]}
        unknown_ids = sorted(set(inherit_roles) - known_ids)
        if unknown_ids:
            raise ValueError(f"--inherit-roles 指定了不存在的板卡 {unknown_ids}（可用: {sorted(known_ids)}）")
        summary = init_workspace_scaffold(
            Path(args.out_dir),
            host_specs=list(args.host),
            target_specs=list(args.target),
            catalog=Path(args.catalog) if args.catalog else None,
            harness_id=args.harness_id,
            overwrite=bool(args.overwrite),
            assist_llm=bool(getattr(args, "assist_llm", False)),
            inherit_roles=inherit_roles or None,
        )
        if args.json:
            _emit_json(summary)
        else:
            print(f"[WORKSPACE INITIALIZED] {summary['workspace_manifest']}")
            print(f"  boards={[b['board_id'] for b in summary['boards']]} harness={summary['harness_id']}")
            print(f"  可视化角色编辑器: {summary['roles_editor_html']}")
            if summary.get("assist_llm_note"):
                print(f"  [LLM提示] {summary['assist_llm_note']}")
            for fname in summary["generated_files"]:
                print(f"  - {fname}")
            for board in summary["boards"]:
                stats = board.get("role_inheritance")
                if stats:
                    print(
                        f"  角色继承 {board['board_id']}: inherited={stats['inherited_count']} "
                        f"changed={stats['changed_count']} 剩余待确认={stats['pending_count']}"
                    )
            if summary["pending_confirmations"]:
                print(f"  待人工确认项 ({len(summary['pending_confirmations'])}):")
                for item in summary["pending_confirmations"]:
                    print(f"    * {item}")
        return EXIT_OK

    if action == "import-continuity":
        workspace, order = _load_workspace_source(args)
        if args.case:
            order, _ = _load_order_for_review(args, workspace, order)
            require(order, "ORDER_PENDING", args.case, "原工单尚未确认")
        receipt_path = Path(args.receipt)
        candidate_path = Path(args.candidate) if getattr(args, "candidate", None) else None
        updated = import_continuity_receipt(workspace, receipt_path, candidate=candidate_path,
                                            expected_order_id=order.order_id if order else None)
        latest = updated.continuity_measurements[-1]
        new_status = workspace_continuity_status(updated, latest.harness_id)
        out_payload = {
            **receipt_record_fields(latest),
            "imported": True,
            "candidate_applied": candidate_path is not None,
            "harness_id": latest.harness_id,
            "measurement_id": latest.measurement_id,
            "all_passed": latest.all_passed,
            "continuity_status": new_status,
            "workspace_continuity_status": workspace_continuity_status(updated),
            "open_faults": list(latest.open_faults),
            "short_faults": list(latest.short_faults),
            "workspace": updated.to_dict(),
        }
        if args.out:
            safe_parent = validate_safe_output_dir(Path(args.out).parent)
            atomic_write_json(safe_parent / Path(args.out).name, out_payload)
        if args.json:
            _emit_json(out_payload)
        else:
            print(
                f"[CONTINUITY IMPORTED] harness={latest.harness_id} status={new_status} "
                f"all_passed={latest.all_passed} open_faults={len(latest.open_faults)} "
                f"short_faults={len(latest.short_faults)}"
            )
            if args.out:
                print(f"  已写出通断导入报告: {args.out}")
        return EXIT_OK if latest.all_passed else (EXIT_UNSAT if new_status == "failed" else EXIT_NEEDS_CONFIRMATION)

    raise ValueError(f"未知 workspace 子命令: {action!r}")


def _cmd_export_jlceda(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    safe_out = validate_safe_output_dir(args.out)
    try:
        result = export_jlceda_project(
            args.project_path,
            safe_out,
            board=args.board,
            lceda_exe=args.lceda_exe,
            file_type=args.file_type,
            keep_temp=bool(args.keep_temp),
        )
    except LcedaExportError as exc:
        return _emit_error(str(exc), as_json=as_json, code="LCEDA_EXPORT_ERROR")

    if as_json:
        _emit_json(result)
    else:
        print(f"[EXPORT OK] {result['source_path']} -> {result['out_dir']}")
        print(f"  export.json : {result['export_json']} ({result['sha256']['export.json'][:16]}...)")
        net_name = Path(result["netlist"]).name
        print(f"  netlist     : {result['netlist']} ({result['sha256'][net_name][:16]}...)")
        print(f"  SHA256SUMS  : {result['sha256sums']}")
        if result.get("pcbs"):
            pcbs_str = ", ".join(str(x) for x in result["pcbs"])
            print(f"  pcbs        : {pcbs_str} (pages={result['schematic_pages']}, sch_comps={result['sch_components']})")
        if result.get("temp_dir"):
            print(f"  temp_dir    : {result['temp_dir']}")
    return EXIT_OK
