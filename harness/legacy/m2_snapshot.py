"""Verify the recorded CLI session, copied inputs and products of a sealed EDA run."""

import json
import re
from pathlib import PurePosixPath, PureWindowsPath

from .snapshot import (
    BOARDS, EVIDENCE_PATHS, ROOT, ConfirmationRequired, Snapshot, export_paths, file_entry,
    json_bytes, json_object, manifest_id, project_paths, read_bytes, read_manifest_files, require,
)

SCHEMA = "eda-run/1"
BUNDLE = "uart4"
RUN_MANIFEST = "snapshot.json"
TRUST_ROOT = ROOT / "runs/.eda-trust"
EXPORTER = "exporter.js"
INVOCATION_MS = 180000
STEPS = ("before", "open", "invoke", "close", "after")
EXPORTS = frozenset(path for board in BOARDS for path in export_paths(board))
COPY_PATHS = tuple(path for path in EVIDENCE_PATHS if path not in EXPORTS)


def receipt_path(board, step):
    return f"commands/{board}/{step}.json"


RUN_PATHS = tuple(sorted((*EVIDENCE_PATHS, EXPORTER,
                          *(receipt_path(b, s) for b in BOARDS for s in STEPS))))


def open_args(root, board):
    return ["open", "--path", f"{root}/{project_paths(board)[0]}", "--headless", "true"]


def invoke_args(root, board, session, run_id):
    args = {"runId": run_id, "protel2Path": f"{root}/{export_paths(board)[1]}", "netlistName": f"{board}_netlist"}
    return ["invoke", "--session", session, "--code-file", f"{root}/{EXPORTER}",
            "--timeout", str(INVOCATION_MS), "--ext-uuid", "eda", "--args", json.dumps(args, ensure_ascii=False)]


def close_args(session):
    return ["session", "close", "--session", session, "--destroy"]


def cli_envelope(record, path):
    stdout = record.get("stdout")
    require(isinstance(stdout, str) and stdout.strip(), "CLI_OUTPUT", path,
            f"CLI 无响应，退出码 {record.get('exit_code')}，{record.get('error') or record.get('stderr')}")
    return json_object(stdout.strip(), f"{path}#stdout")


def cli_value(record, path, args=None):
    command = record.get("command")
    require(isinstance(command, list) and all(isinstance(item, str) for item in command) and command
            and (args is None or command[1:] == args), "CLI_COMMAND", path, "实际命令与本次会话不符")
    envelope = cli_envelope(record, path)
    code = record.get("exit_code")
    require(type(code) is int and code == 0 and envelope.get("ok") is True,
            "CLI_FAILED", path, f"退出码 {code}，{envelope.get('error') or record.get('error') or record.get('stderr')}")
    value = envelope.get("value")
    require(isinstance(value, dict), "CLI_OUTPUT", path, "CLI 响应缺少 value 对象")
    return value


def project_entries(board, files):
    return [file_entry(path, files[path]) for path in sorted(project_paths(board))]


def check_project_file_set(root, board):
    expected = set(project_paths(board))
    directory = (root / project_paths(board)[0]).parent
    actual = {p.relative_to(root).as_posix() for p in directory.rglob("*") if p.is_file()}
    require(actual == expected, "RUN_PROJECT_FILES", str(directory),
            f"缺少 {sorted(expected - actual)}，额外 {sorted(actual - expected)}")


def _check_project_receipts(files, board, run_id):
    expected = project_entries(board, files)
    for step in ("before", "after"):
        receipt = receipt_path(board, step)
        captured = json_object(files[receipt], receipt)
        require(captured.get("run_id") == run_id, "RUN_PROJECT", receipt, "工程取证记录的运行 ID 不符")
        if step == "before":
            require(captured.get("outputs_absent") == list(export_paths(board)), "RUN_FRESHNESS", receipt,
                    "必须记录导出前 JSON、网表及摘要尚未生成")
        entries = captured.get("project_files")
        require(isinstance(entries, list) and len(entries) == len(expected), "RUN_PROJECT", receipt,
                "工程文件取证记录不完整")
        for recorded, actual in zip(entries, expected):
            require(recorded == actual, "RUN_PROJECT_CHANGED", actual["path"],
                    f"工程字节与 {receipt} 中的实际取证不一致")


def _check_client_identity(data, board, binding, run_id, path):
    project = data.get("project")
    project_uuid = project.get("uuid") if isinstance(project, dict) else None
    require(isinstance(project_uuid, str) and project_uuid and project.get("name") == board,
            "RUN_IDENTITY", f"{path}#project", f"客户端须报告已打开的 {board} 工程 UUID")
    capture = data.get("capture")
    version = capture.get("editorVersion") if isinstance(capture, dict) else None
    require(isinstance(version, str) and version and capture.get("client") is True
            and capture.get("runId") == run_id, "RUN_IDENTITY", f"{path}#capture", "客户端版本或运行 ID 不符")
    require(capture.get("schematicTab") == f"{binding['sheet_uuid']}@{project_uuid}"
            and capture.get("pcbTab") == f"{binding['pcb_uuid']}@{project_uuid}"
            and capture.get("pcbProject") == project,
            "RUN_IDENTITY", f"{path}#capture", "原理图和 PCB 的就绪标签页须属于实际打开的同一工程")
    require(capture.get("boards") == [{"uuid": binding["board_uuid"], "projectUuid": project_uuid,
                                      "schematicUuid": binding["schematic_uuid"], "pcbUuid": binding["pcb_uuid"]}],
            "RUN_IDENTITY", f"{path}#capture.boards", "客户端工程树的板、原理图或 PCB 归属与工程索引不符")
    return {"project_uuid": project_uuid, "editor_version": version, **binding}


def invoked_export(value, net_data, board, source):
    data, returned_bytes = value.get("export"), value.get("netlistBytes")
    require(isinstance(data, dict), "RUN_EXPORT", source, "没有本次调用返回的导出 JSON")
    require(data.get("errors") == [], "EXPORT_ERRORS", f"{source}#export.errors", str(data.get("errors")))
    net_path = export_paths(board)[1]
    require(isinstance(returned_bytes, list) and all(type(byte) is int and 0 <= byte <= 255 for byte in returned_bytes)
            and net_data and bytes(returned_bytes) == net_data, "RUN_NETLIST_BYTES", net_path,
            "保存的原始网表字节与客户端本次生成的 File 不一致")
    return data


def _board_run(files, board, binding, run_id, original_root):
    def call(step, args):
        path = receipt_path(board, step)
        return cli_value(json_object(files[path], path), path, args)

    _check_project_receipts(files, board, run_id)
    args = open_args(original_root, board)
    opened = call("open", args)
    session, path = opened.get("sessionId"), opened.get("path")
    require(isinstance(session, str) and session and isinstance(path, str)
            and path.replace("\\", "/") == args[2] and opened.get("headless") is True,
            "RUN_OPEN_PATH", receipt_path(board, "open"), "实际打开的文件须为本次复制的工程索引")
    invoked = call("invoke", invoke_args(original_root, board, session, run_id))
    closed = call("close", close_args(session))
    require(closed.get("sessionId") == session and closed.get("status") == "closed",
            "RUN_SESSION", receipt_path(board, "close"), "本次打开的会话应已关闭")
    export, net, _ = export_paths(board)
    data = invoked_export(invoked, files[net], board, receipt_path(board, "invoke"))
    require(files[export] == json_bytes(data), "RUN_EXPORT_BYTES", export, "JSON 与本次调用返回的导出不一致")
    return {"session_id": session, **_check_client_identity(data, board, binding, run_id, export)}


def run_summary(files, baseline, run_id, original_root):
    require(isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id), "RUN_SCHEMA", RUN_MANIFEST,
            "运行 ID 需要 32 位小写十六进制字符")
    require(isinstance(original_root, str) and (PureWindowsPath(original_root).is_absolute()
            or PurePosixPath(original_root).is_absolute()), "RUN_SCHEMA", RUN_MANIFEST, "需要原始运行的绝对路径")
    boards = {b: _board_run(files, b, baseline.bindings[b], run_id, original_root) for b in BOARDS}
    for path in COPY_PATHS:
        require(files[path] == baseline.files[path], "RUN_BASELINE_INPUT", path, "运行使用的受控输入与 M1 原字节不一致")
    require(all(len({b[field] for b in boards.values()}) == len(BOARDS) for field in ("project_uuid", "session_id")),
            "RUN_IDENTITY", f"{RUN_MANIFEST}#boards", "三个不同工程需要各自的项目 UUID 和会话")
    versions = {b["editor_version"] for b in boards.values()}
    require(len(versions) == 1, "RUN_IDENTITY", f"{RUN_MANIFEST}#boards", "三板须使用同一编辑器版本")
    return {"boards": boards, "editor_version": versions.pop()}


def approval_path(run_id, trust_root=TRUST_ROOT):
    return trust_root / f"{run_id}.sha256"


def read_eda_snapshot(root, baseline, *, trust_root=TRUST_ROOT):
    manifest = json_object(read_bytes(root, RUN_MANIFEST), RUN_MANIFEST)
    snapshot_id = manifest.pop("snapshot_id", None)
    run_id = manifest.get("run_id")
    source = f"{RUN_MANIFEST}#snapshot_id"
    require(isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id), "RUN_SCHEMA", RUN_MANIFEST,
            "无效的运行 ID")
    try:
        approved = read_bytes(trust_root, approval_path(run_id, trust_root).name)
    except ConfirmationRequired as exc:
        raise ConfirmationRequired("UNAPPROVED_SNAPSHOT", source, f"本机缺少或无法读取运行 {run_id} 的独立登记") from exc
    calculated = manifest_id(manifest)
    require(snapshot_id == calculated and approved == (calculated + "\n").encode("ascii"),
            "UNAPPROVED_SNAPSHOT", source, "清单与本次运行的独立登记不一致")
    require(manifest.get("schema") == SCHEMA and manifest.get("bundle") == BUNDLE
            and manifest.get("development_snapshot_id") == baseline.snapshot_id,
            "RUN_SCHEMA", RUN_MANIFEST, "需要绑定当前 M1 基线的 uart4 正式快照")
    files = read_manifest_files(root, manifest.get("files"), RUN_PATHS, RUN_MANIFEST)
    for board in BOARDS:
        check_project_file_set(root, board)
    summary = run_summary(files, baseline, run_id, manifest.get("original_root"))
    require(all(manifest.get(key) == value for key, value in summary.items()), "RUN_SUMMARY", RUN_MANIFEST,
            "登记的工程身份或客户端版本与取证记录不符")
    return Snapshot(snapshot_id, files, baseline.bindings, SCHEMA)
