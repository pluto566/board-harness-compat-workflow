"""Export uart4 project copies using the real editor and seal the checked output."""

import os
import sys
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from subprocess import TimeoutExpired
from uuid import uuid4

from tools.lceda import LcedaError, capture, exe_path

from .evidence import normalized_boards, verify_snapshot
from .legacy import write_report
from .m2_snapshot import (
    BUNDLE, COPY_PATHS, EXPORTER, INVOCATION_MS, RUN_MANIFEST, RUN_PATHS, SCHEMA, TRUST_ROOT,
    approval_path, check_project_file_set, cli_envelope, cli_value, close_args, invoke_args, invoked_export, open_args,
    project_entries, receipt_path, run_summary,
)
from .snapshot import (
    BOARDS, ROOT, ConfirmationRequired, Snapshot, export_paths, file_entry, json_bytes,
    manifest_id, project_paths, read_bytes, read_snapshot, require, sha256,
)


def _new_run_directory(requested):
    requested = Path(os.path.abspath(requested))
    requested = requested.parent.resolve() / requested.name
    require(requested.name and not requested.is_relative_to(TRUST_ROOT.resolve()),
            "RUN_PATH", str(requested), "需要独立的导出目录")
    requested.parent.mkdir(parents=True, exist_ok=True)
    for number in count(1):
        path = requested if number == 1 else requested.with_name(f"{requested.name}-{number:02d}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue


def _write_new(root, path, data):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as file:
        file.write(data)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _cli_record(root, board, step, exe, args, timeout):
    path = receipt_path(board, step)
    command = [exe, *args]
    record = {"command": command, "started_at": _now()}
    try:
        proc = capture(command, timeout)
        record.update(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except TimeoutExpired as exc:
        record.update(exit_code=None, stdout=(exc.stdout or b"").decode("utf-8", "replace"),
                      stderr=(exc.stderr or b"").decode("utf-8", "replace"), error=f"CLI 等待超时 {exc.timeout} s")
    except OSError as exc:
        record.update(exit_code=None, stdout="", stderr="", error=str(exc))
    record["finished_at"] = _now()
    _write_new(root, path, json_bytes(record))
    return record


def _record_project(root, board, step, run_id, **extra):
    check_project_file_set(root, board)
    files = project_entries(board, {path: read_bytes(root, path) for path in project_paths(board)})
    _write_new(root, receipt_path(board, step), json_bytes({
        "run_id": run_id, "captured_at": _now(), "project_files": files, **extra,
    }))
    return files


def _check_absent(root, paths):
    for path in paths:
        require(not (root / path).exists() and not (root / path).is_symlink(),
                "RUN_FRESHNESS", path, "本次导出之前发现同名文件")


def capture_board(root, board, run_id, exe):
    outputs = export_paths(board)
    (root / outputs[0]).parent.mkdir(parents=True, exist_ok=True)
    _check_absent(root, outputs)
    before = _record_project(root, board, "before", run_id, outputs_absent=list(outputs))
    root_text = root.as_posix()
    open_step = receipt_path(board, "open")
    open_command = open_args(root_text, board)
    receipt = _cli_record(root, board, "open", exe, open_command, 240)
    envelope = cli_envelope(receipt, open_step)
    value = envelope.get("value")
    session = value.get("sessionId") if envelope.get("ok") is True and isinstance(value, dict) else None
    require(isinstance(session, str) and session, "CLI_SESSION", open_step,
            f"未取得会话，退出码 {receipt['exit_code']}，{envelope.get('error') or receipt.get('stderr')}")
    try:
        opened = cli_value(receipt, open_step, open_command)
        path = opened.get("path")
        require(isinstance(path, str) and path.replace("\\", "/") == open_command[2]
                and opened.get("headless") is True, "RUN_OPEN_PATH", open_step, "客户端打开的工程路径与副本不一致")
        _check_absent(root, outputs)
        args = invoke_args(root_text, board, session, run_id)
        invoked = _cli_record(root, board, "invoke", exe, args, INVOCATION_MS // 1000 + 60)
    finally:
        closed = _cli_record(root, board, "close", exe, close_args(session), 120)
        after = _record_project(root, board, "after", run_id)
    close_step = receipt_path(board, "close")
    closed_value = cli_value(closed, close_step)
    require(closed_value.get("sessionId") == session and closed_value.get("status") == "closed",
            "RUN_SESSION", close_step, "客户端未确认关闭本次会话")
    for earlier, later in zip(before, after):
        require(earlier == later, "RUN_PROJECT_CHANGED", earlier["path"], "本次导出前后工程字节不一致")
    _save_products(root, board, invoked, args)


def _save_products(root, board, record, args):
    export, net, sums = export_paths(board)
    source = receipt_path(board, "invoke")
    invoked = cli_value(record, source, args)
    net_data = read_bytes(root, net)
    data = invoked_export(invoked, net_data, board, source)
    payload = json_bytes(data)
    _write_new(root, export, payload)
    checksums = f"{sha256(payload)}  export.json\n{sha256(net_data)}  {board}.net\n"
    _write_new(root, sums, checksums.encode("ascii"))


def export_bundle(requested):
    root = _new_run_directory(requested)
    print(f"EDA 运行目录 {root}", flush=True)
    baseline = read_snapshot()
    executable = exe_path()
    run_id = uuid4().hex
    for path in COPY_PATHS:
        _write_new(root, path, baseline.files[path])
    exporter = read_bytes(ROOT, "tools/export_board.js")
    _write_new(root, EXPORTER, exporter)
    for board in BOARDS:
        capture_board(root, board, run_id, executable)
        print(f"  {board} 已打开、导出、关闭", flush=True)

    files = {path: read_bytes(root, path) for path in RUN_PATHS}
    require(files[EXPORTER] == exporter, "RUN_EXPORTER", EXPORTER, "导出脚本字节在运行中变化")
    original_root = root.as_posix()
    summary = run_summary(files, baseline, run_id, original_root)
    manifest = {"schema": SCHEMA, "bundle": BUNDLE, "run_id": run_id, "original_root": original_root,
                "development_snapshot_id": baseline.snapshot_id, **summary,
                "files": [file_entry(path, files[path]) for path in RUN_PATHS]}
    snapshot_id = manifest_id(manifest)
    evidence = verify_snapshot(Snapshot(snapshot_id, files, baseline.bindings, SCHEMA))
    require(normalized_boards(evidence) == normalized_boards(verify_snapshot(baseline)),
            "RUN_BASELINE_TOPOLOGY", RUN_MANIFEST, "规范化端点或拓扑与 M1 不一致")
    approval = approval_path(run_id)
    _write_new(approval.parent, approval.name, (snapshot_id + "\n").encode("ascii"))
    write_report(root / RUN_MANIFEST, {**manifest, "snapshot_id": snapshot_id})
    return root, snapshot_id, summary["editor_version"]


def export_main(out: Path):
    try:
        root, snapshot_id, version = export_bundle(out)
    except (ConfirmationRequired, LcedaError, OSError) as exc:
        print(f"EDA 导出失败，{exc}", file=sys.stderr)
        return 1
    print(f"EXPORT PASS 嘉立创 {version}，快照 {snapshot_id}\n{root / RUN_MANIFEST}")
    return 0
