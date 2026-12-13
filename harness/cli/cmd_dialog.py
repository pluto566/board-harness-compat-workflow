"""CLI subcommand handler for `dialog` (start, resume, whatif, confirm, replay)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path

from ..contracts import WorkOrderV2, WorkspaceEvidenceV2
from ..evidence import validate_safe_output_dir
from ..io_utils import strict_json_loads
from ..order_flow import (
    DialogSessionV2,
    PatchOp,
    SolveCallback,
    WhatIfScenario,
    render_confirmation_table,
)
from ..reporting import export_review_bundle
from .common import (
    EXIT_NEEDS_CONFIRMATION,
    EXIT_OK,
    _compute_order_matrix_cells,
    _emit_json,
    _load_workspace_source,
    solve_and_recheck,
)


def _parse_patch_args(raw_patches: Sequence[str] | None) -> tuple[PatchOp, ...]:
    if not raw_patches:
        return ()
    ops: list[PatchOp] = []
    for raw in raw_patches:
        text = raw.strip()
        if not text:
            continue
        p = Path(text)
        if not text.startswith(("{", "[")) and p.is_file():
            data = strict_json_loads(p.read_bytes(), str(p))
        else:
            data = strict_json_loads(text, "--patch")
        items = data if isinstance(data, list) else [data]
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"--patch[{idx}] 必须为 JSON 对象")
            ops.append(
                PatchOp(
                    op=str(item["op"]),
                    field=str(item["field"]),
                    value=item.get("value"),
                    target_quote=item.get("target_quote"),
                    note=str(item.get("note") or ""),
                )
            )
    return tuple(ops)


def _confirm_with_report(
    session: DialogSessionV2, order_id: str, from_rev: str, workspace: WorkspaceEvidenceV2,
    *, report_dir: str | Path | None, solve_fn: SolveCallback,
    approve_digest: str | None, approve_fn: Callable[[str, str], bool] | None = None,
) -> tuple[Path, dict, dict | None]:
    """Export only the exact order, result and proof accepted by the confirmation gate."""
    review = None

    def solve_once(ws: WorkspaceEvidenceV2, order: WorkOrderV2, candidate_dir: Path | None):
        nonlocal review
        result, proof = solve_fn(ws, order, candidate_dir)
        review = (order, result, proof)
        return result, proof

    rev_dir, record = session.confirm(
        order_id, from_rev, workspace, solve_fn=solve_once, approve_digest=approve_digest, approve_fn=approve_fn,
    )
    if not report_dir:
        return rev_dir, record, None
    order, result, proof = review
    cells = _compute_order_matrix_cells(workspace, order, result)
    bundle = export_review_bundle(report_dir, workspace, order, result, proof, cells)
    return rev_dir, record, bundle


def _cmd_dialog(args: argparse.Namespace) -> int:
    workspace, _ = _load_workspace_source(args)
    session = DialogSessionV2(Path(args.orders_root))
    action = args.dialog_cmd

    if action == "start":
        text = args.text
        if args.text_file:
            text = Path(args.text_file).read_text(encoding="utf-8")
        patches = _parse_patch_args(args.patch)
        extractor = args.extractor or ("structured" if (patches and not text) else "rule")
        rev_dir, rec = session.start(
            args.order_id,
            workspace,
            text=text,
            patches=patches,
            extractor=extractor,
        )
        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec})
        else:
            print(f"[dialog start] order={rec['order_id']} rev={rec['revision_id']} dir={rev_dir}")
            print(render_confirmation_table(rec, workspace))
            if rec.get("confirmation_digest"):
                print(f"confirmation_digest: {rec['confirmation_digest']}")
            else:
                for q in rec["checklist"]["questions"]:
                    print(f"  [{q['question_id']}/{q['code']}] {q['prompt']}")
        return int(rec.get("exit_code", EXIT_NEEDS_CONFIRMATION))

    if action == "resume":
        reply = args.reply
        if args.reply_file:
            reply = Path(args.reply_file).read_text(encoding="utf-8")
        patches = _parse_patch_args(args.patch)
        rev_dir, rec = session.resume(
            args.order_id,
            args.from_rev,
            workspace,
            text=reply,
            patches=patches,
            extractor=args.extractor,
            branch_name=args.branch,
        )
        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec})
        else:
            print(
                f"[dialog resume] order={rec['order_id']} rev={rec['revision_id']} "
                f"parent={rec['parent_revision']} dir={rev_dir}"
            )
            print(render_confirmation_table(rec, workspace))
            if rec.get("confirmation_digest"):
                print(f"confirmation_digest: {rec['confirmation_digest']}")
            else:
                for q in rec["checklist"]["questions"]:
                    print(f"  [{q['question_id']}/{q['code']}] {q['prompt']}")
        return int(rec.get("exit_code", EXIT_NEEDS_CONFIRMATION))

    if action == "whatif":
        scenarios: list[WhatIfScenario] = []
        for spec in args.scenario_patch or ():
            if "=" not in spec:
                raise ValueError(f"--scenario-patch 格式须为 name=json，收到 {spec!r}")
            name, json_part = spec.split("=", 1)
            patches = _parse_patch_args([json_part])
            scenarios.append(
                WhatIfScenario(name=name.strip(), patches=patches, description=f"CLI whatif {name.strip()}")
            )
        if not scenarios:
            raise ValueError("dialog whatif 至少需要一个 --scenario-patch name=json")
        comp = session.whatif(
            args.order_id,
            args.from_rev,
            workspace,
            scenarios,
            solve_fn=solve_and_recheck,
            persist_branches=bool(args.persist_branches),
        )
        if args.json:
            _emit_json(comp.to_dict())
        else:
            bo = comp.base_outcome
            print(
                f"[dialog whatif] order={comp.order_id} base={comp.base_revision} "
                f"-> verdict={bo['verdict']} harness={bo['harness_id']} "
                f"moves={bo['moved_terminals']} cost={bo['total_cost']}"
            )
            for row in comp.scenarios:
                out = row["outcome"]
                print(
                    f"  - {row['name']}: verdict={out['verdict']} harness={out['harness_id']} "
                    f"moves={out['moved_terminals']} (delta={row['delta_moves']}) "
                    f"cost={out['total_cost']} (delta={row['delta_cost']}) recheck={out['recheck_passed']}"
                )
        return EXIT_OK

    if action == "confirm":
        approve_fn = None
        if args.approve_digest is None:
            if args.yes:
                approve_fn = lambda _table, _digest: True
            else:
                def _interactive_approve(table: str, digest: str) -> bool:
                    print(table)
                    print(f"confirmation_digest: {digest}")
                    ans = input("确认执行确定性求解与独立复核? [y/N]: ").strip().lower()
                    return ans in ("y", "yes")

                approve_fn = _interactive_approve

        if args.report_dir:
            validate_safe_output_dir(args.report_dir)

        rev_dir, rec, bundle_summary = _confirm_with_report(
            session,
            args.order_id,
            args.from_rev,
            workspace,
            report_dir=args.report_dir,
            approve_fn=approve_fn,
            approve_digest=args.approve_digest,
            solve_fn=solve_and_recheck,
        )

        if args.json:
            _emit_json({"revision_dir": str(rev_dir), "record": rec, "report_bundle": bundle_summary})
        else:
            print(
                f"[dialog confirm] order={rec['order_id']} rev={rec['revision_id']} "
                f"verdict={rec['verdict']} dir={rev_dir}"
            )
            rp = rec.get("recheck_proof")
            if rp:
                print(f"  recheck: {'PASSED' if rp['passed'] else 'FAILED'} ({rp.get('detail', '')})")
            if bundle_summary:
                print(f"  审阅包: {bundle_summary['out_dir']}")
        return int(rec.get("exit_code", EXIT_OK))

    if action == "replay":
        rec = session.replay(Path(args.revision_dir), workspace, solve_fn=solve_and_recheck)
        if args.json:
            _emit_json({"verified": True, "record": rec})
        else:
            print(
                f"[dialog replay] VERIFIED order={rec['order_id']} rev={rec['revision_id']} "
                f"verdict={rec['verdict']} semantics={rec['semantics_version']}"
            )
        return EXIT_OK

    raise ValueError(f"未知 dialog 子命令: {action!r}")
