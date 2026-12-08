"""CLI subcommand handler for `workspace` (init, scenarios, verify, import-continuity)."""

from __future__ import annotations

import argparse
from pathlib import Path

from cases.benchmarks import list_scenarios, load_scenario

from ..evidence import (
    import_continuity_receipt,
    init_workspace_scaffold,
    load_workspace_manifest,
    validate_safe_output_dir,
    workspace_continuity_status,
)
from ..io_utils import atomic_write_json
from .common import EXIT_OK, EXIT_UNSAT, _emit_json, _load_workspace_source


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
        summary = init_workspace_scaffold(
            Path(args.out_dir),
            host_specs=list(args.host),
            target_specs=list(args.target),
            catalog=Path(args.catalog) if args.catalog else None,
            harness_id=args.harness_id,
            overwrite=bool(args.overwrite),
            assist_llm=bool(getattr(args, "assist_llm", False)),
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
            if summary["pending_confirmations"]:
                print(f"  待人工确认项 ({len(summary['pending_confirmations'])}):")
                for item in summary["pending_confirmations"]:
                    print(f"    * {item}")
        return EXIT_OK

    if action == "import-continuity":
        workspace, _ = _load_workspace_source(args)
        receipt_path = Path(args.receipt)
        candidate_path = Path(args.candidate) if getattr(args, "candidate", None) else None
        updated = import_continuity_receipt(workspace, receipt_path, candidate=candidate_path)
        latest = updated.continuity_measurements[-1]
        new_status = workspace_continuity_status(updated, latest.harness_id)
        out_payload = {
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
                print(f"  已写出更新后的工作区记录: {args.out}")
        return EXIT_OK if latest.all_passed else EXIT_UNSAT

    raise ValueError(f"未知 workspace 子命令: {action!r}")
