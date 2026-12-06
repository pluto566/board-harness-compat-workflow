"""Write evidence-only evaluation runs and verify them without credentials."""

import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..providers import SYSTEM_PROMPT, ProviderError
from ..snapshot import (
    ROOT, ConfirmationRequired, file_entry, json_bytes, json_object, manifest_id, read_bytes, read_manifest_files,
    require, sha256,
)
from .live import (
    accounting, call_model, preflight, receipt_outcome, replay_plan, require_live_suite, reservation, verify_approval,
)
from .scoring import assess_demos, assess_round, summarize
from .suite import SNAPSHOT, load_suite

START = "evaluation.json"
SEAL = "manifest.json"
REPORT = "report.json"
DEMOS_REPORT = "demos.json"
PROMPT = "prompt.txt"


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _engine():
    paths = sorted(Path(__file__).resolve().parents[1].rglob("*.py"))
    return manifest_id({p.relative_to(ROOT).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")) for p in paths})


def _git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True,
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _write_new(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = value if isinstance(value, bytes) else json_bytes(value)
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _row_path(work, number):
    return f"records/{work.order_id}-r{number}.json"


def _call_paths(request):
    number = request["call_number"]
    return f"reservations/{number:09d}.json", f"receipts/{number:09d}.json"


def _expected_paths(suite, plan):
    paths = [START, REPORT, DEMOS_REPORT, *(f"inputs/{p}" for p in suite.inputs)]
    paths.extend(_row_path(work, number) for work in suite.orders for number, _ in work.prefixes())
    if plan is not None:
        paths.append(PROMPT)
        paths.extend(path for request in plan["requests"] for path in _call_paths(request))
    return tuple(sorted(paths))


def _real_call(root, turns, request, policy):
    hold, receipt = _call_paths(request)
    _write_new(root, hold, reservation(request, policy))
    saved = call_model(turns, request, policy)
    _write_new(root, receipt, saved)
    return saved


def _saved_call(files, _turns, request, policy):
    hold, receipt = _call_paths(request)
    _same(json_object(files[hold], hold), reservation(request, policy), hold)
    return json_object(files[receipt], receipt)


def _rounds(suite, evidence, plan=None, model_call=None):
    requests = iter(plan["requests"]) if plan is not None else None
    for work in suite.orders:
        for number, turns in work.prefixes():
            modeled = saved = None
            if requests is not None:
                request, policy = next(requests), plan["policy"]
                saved = model_call(turns, request, policy)
                modeled = receipt_outcome(saved, request, policy, _call_paths(request)[1])
            yield _row_path(work, number), assess_round(work, number, turns, evidence, model=modeled), saved


def _collect(rounds, visit=None):
    grouped, receipts = {}, []
    for path, row, receipt in rounds:
        if visit is not None:
            visit(path, row)
        grouped.setdefault(row["order_id"], []).append(row)
        if receipt is not None:
            receipts.append(receipt)
    return tuple(grouped.values()), receipts


def _report(series, demos, plan, receipts):
    summary = summarize(series, demos, live=plan is not None)
    usage = accounting(receipts, plan) if plan is not None else None
    if usage is not None:
        summary["live_gate"]["all_planned_calls_attempted"] = usage["attempted_calls"] == usage["planned_calls"]
        summary["live_gate_passed"] = all(summary["live_gate"].values())
    return {"schema": "evaluation-report/1", "scope": "design_connectivity_evaluation",
            "confirmation_source": "no_formal_confirmations_in_evaluation",
            "order_count": len(series), "round_count": sum(map(len, series)),
            "summary": summary, "provider_accounting": usage}


def _start(root, suite, plan, approval):
    root.mkdir(parents=True, exist_ok=False)
    metadata = {
        "schema": "evaluation-run/1", "suite": suite.name, "suite_id": suite.freeze["suite_id"],
        "snapshot_path": SNAPSHOT, "snapshot_id": suite.freeze["snapshot_id"],
        "engine_id": _engine(), "git_head": _git_head(), "python": platform.python_version(),
        "command": sys.orig_argv, "started_at": _utc_now(), "model_plan": plan, "approval": approval,
    }
    _write_new(root, START, metadata)
    for path, raw in suite.inputs.items():
        _write_new(root, f"inputs/{path}", raw)
    if plan is not None:
        _write_new(root, PROMPT, SYSTEM_PROMPT.encode("utf-8"))


def _finish(root, suite, plan, report):
    _write_new(root, REPORT, report)
    files = [file_entry(p, read_bytes(root, p)) for p in _expected_paths(suite, plan)]
    seal = {"schema": "evaluation-seal/1", "finished_at": _utc_now(), "files": files}
    _write_new(root, SEAL, {**seal, "digest": manifest_id(seal)})


def evaluate(root, suite, evidence, plan=None, *, approval=None):
    if plan is not None:
        verify_approval(suite, plan, approval)
    demos = assess_demos(suite, evidence)
    if plan is not None:
        control, _ = _collect(_rounds(suite, evidence))
        require(all(summarize(control, demos, live=False)["offline_checks"].values()), "EVAL_CONTROL", REPORT,
                "人工标注通路或主演示未通过，批次没有发出请求")
    _start(root, suite, plan, approval)
    _write_new(root, DEMOS_REPORT, demos)
    rounds = _rounds(suite, evidence, plan, lambda turns, req, policy: _real_call(root, turns, req, policy))
    series, receipts = _collect(rounds, lambda name, row: _write_new(root, name, row))
    report = _report(series, demos, plan, receipts)
    _finish(root, suite, plan, report)
    return report


def _same(actual, recorded, path):
    require(manifest_id(actual) == manifest_id(recorded), "EVAL_REPLAY", path, "离线重算与原记录不符")


def replay(root):
    start_bytes = read_bytes(root, START)
    start = json_object(start_bytes, START)
    seal = json_object(read_bytes(root, SEAL), SEAL)
    digest = seal.pop("digest", None)
    require(seal.get("schema") == "evaluation-seal/1" and manifest_id(seal) == digest,
            "EVAL_REPLAY", SEAL, "运行封存摘要不符")
    require(start.get("schema") == "evaluation-run/1" and start.get("engine_id") == _engine(),
            "EVAL_REPLAY", START, "回放需要原运行的程序版本")
    suite = load_suite(root / "inputs", name=start["suite"])
    require(start.get("suite_id") == suite.freeze["suite_id"]
            and start.get("snapshot_path") == SNAPSHOT and start.get("snapshot_id") == suite.freeze["snapshot_id"],
            "EVAL_REPLAY", START, "回放需要原运行的工单与快照版本")
    plan = start["model_plan"]
    if plan is not None:
        _same(replay_plan(suite, plan), plan, "model_plan")
        verify_approval(suite, plan, start.get("approval"))
    files = read_manifest_files(root, seal["files"], expected_paths=_expected_paths(suite, plan), manifest_path=SEAL)
    require(files[START] == start_bytes and all(files[f"inputs/{p}"] == raw for p, raw in suite.inputs.items()),
            "EVAL_REPLAY", SEAL, "回放期间输入字节发生变化")
    if plan is not None:
        require(files[PROMPT] == SYSTEM_PROMPT.encode("utf-8"), "EVAL_REPLAY", PROMPT, "提示词与原请求不同")
    evidence = suite.evidence()
    demos = assess_demos(suite, evidence)
    _same(demos, json.loads(files[DEMOS_REPORT]), DEMOS_REPORT)
    rounds = _rounds(suite, evidence, plan, lambda turns, req, policy: _saved_call(files, turns, req, policy))
    series, receipts = _collect(rounds, lambda path, row: _same(row, json_object(files[path], path), path))
    report = _report(series, demos, plan, receipts)
    _same(report, json_object(files[REPORT], REPORT), REPORT)
    return report


def evaluate_main(args):
    try:
        if args.out is not None and args.out.exists():
            print(f"评测目录已存在 {args.out}", file=sys.stderr)
            return 2
        suite = load_suite(name=args.suite)
        approval = None
        if args.live:
            require_live_suite(suite)
            require(args.approval is not None, "EVAL_APPROVAL", "approval", "M4 复测须先取得真人签核")
            approval = json_object(args.approval.read_bytes(), str(args.approval))
        evidence = suite.evidence()
        plan = preflight(suite, live=args.live) if args.live or args.preflight else None
        if args.preflight:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0
        report = evaluate(args.out, suite, evidence, plan, approval=approval)
    except ProviderError as exc:
        print(f"{exc.record['error_code']} {exc}", file=sys.stderr)
        return 1
    except (ConfirmationRequired, OSError, KeyboardInterrupt) as exc:
        print(f"EVALUATE FAILED {exc or '运行中断，已写记录留存'}", file=sys.stderr)
        return 1
    checks = report["summary"]
    passed = checks["live_gate_passed"] if args.live else all(checks["offline_checks"].values())
    result = ("PASS" if passed else "FAIL") if args.live else ("OFFLINE PASS" if passed else "OFFLINE FAIL")
    print(f"EVALUATE {result} {report['order_count']} orders / {report['round_count']} rounds -> {args.out / REPORT}")
    return 0 if passed else 1


def replay_main(root):
    try:
        report = replay(root)
    except (ConfirmationRequired, ProviderError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        print(f"REPLAY FAILED {exc}", file=sys.stderr)
        return 1
    print(f"REPLAY PASS {report['order_count']} orders / {report['round_count']} rounds -> {root}")
    return 0
