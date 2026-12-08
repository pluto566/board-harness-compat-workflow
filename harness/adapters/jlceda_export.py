"""Pure-stdlib headless exporter for JLCEDA Pro (.epro2 / .eprj3) projects."""

from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from importlib import resources
from pathlib import Path
from typing import Any

from ..io_utils import atomic_write_bytes, json_bytes, sha256_bytes
from .jlceda_export_helpers import (
    DEFAULT_MAX_EPRJ_COPY_BYTES,
    DEFAULT_MAX_EPRJ_COPY_FILES,
    CorsStaticHandler as _CorsStaticHandler,
    LcedaExportError,
    ThreadingCorsServer as _ThreadingCorsServer,
    build_missing_lceda_error,
    copy_eprj_dir_to_temp,
    is_allowed_cors_origin,
)

DEFAULT_FILE_TYPES: tuple[str, ...] = ("JLCEDA Pro", "EasyEDA Pro")
SUPPORTED_EPRJ_SUFFIXES: tuple[str, ...] = (".eprj", ".eprj2", ".eprj3")

_IMPORT_EPRO2_JS = """\
const A = (typeof __CLI__ !== 'undefined' && __CLI__.args) || {};
const resp = await eda.sys_ClientUrl.request(A.url, 'GET');
if (!resp || !resp.ok) throw new Error('HTTP fetch failed: ' + (resp && resp.status));
const buf = await resp.arrayBuffer();
const file = new File([buf], A.fileName, { type: 'application/octet-stream' });
const res = await eda.sys_FileManager.importProjectByProjectFile(
  file,
  A.fileType || 'JLCEDA Pro',
  { importOption: 'ImportDocument' },
  {
    operation: 'Offline Client Local Path',
    folderPath: A.eprj3Folder,
    fileFormat: 'eprj3',
  }
);
return res;
"""


def _default_lceda_candidates() -> tuple[Path, ...]:
    if sys.platform == "win32":
        out: list[Path] = []
        for base, sub in ((os.environ.get("ProgramFiles"), ()), (os.environ.get("LOCALAPPDATA"), ("Programs",))):
            if base:
                out.extend(Path(base, *sub, app, "lceda-pro.exe") for app in ("JLCEDA Pro", "EasyEDA Pro"))
        return tuple(out)
    if sys.platform == "darwin":
        return tuple(Path(f"/Applications/{app}.app/Contents/MacOS/lceda-pro") for app in ("JLCEDA Pro", "EasyEDA Pro"))
    return (Path("/opt/lceda-pro/lceda-pro"), Path("/usr/local/bin/lceda-pro"))


def resolve_lceda_exe(lceda_exe: str | Path | None = None) -> str:
    """Resolve lceda-pro executable path in strict precedence order."""
    if lceda_exe is not None and str(lceda_exe).strip():
        candidate = Path(lceda_exe)
        if not candidate.is_file():
            raise build_missing_lceda_error(
                reason="explicit_lceda_exe_not_found",
                checked_sources=("--lceda-exe",),
                probed_paths=(candidate,),
                explicit_path=candidate,
            )
        return str(candidate.resolve())

    env_exe = os.environ.get("LCEDA_PRO")
    if env_exe is not None and env_exe.strip():
        candidate = Path(env_exe)
        if not candidate.is_file():
            raise build_missing_lceda_error(
                reason="env_lceda_pro_not_found",
                checked_sources=("env:LCEDA_PRO",),
                probed_paths=(candidate,),
                explicit_path=candidate,
            )
        return str(candidate.resolve())

    which_exe = shutil.which("lceda-pro")
    if which_exe and Path(which_exe).is_file():
        return str(Path(which_exe).resolve())

    candidates = _default_lceda_candidates()
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())

    raise build_missing_lceda_error(
        reason="missing_lceda_pro_executable",
        checked_sources=("--lceda-exe", "env:LCEDA_PRO", "PATH:lceda-pro", "default_install_paths"),
        probed_paths=candidates,
    )


_SCRIPT_CACHE: dict[str, Path] = {}


def _materialize_packaged_script(pkg_res: Any) -> Path:
    """Return an on-disk script path; zipimport Traversables are copied out of their archive."""
    if isinstance(pkg_res, os.PathLike):
        on_disk = Path(pkg_res)
        if on_disk.is_file():
            return on_disk.resolve()
    key = str(pkg_res)
    if (cached := _SCRIPT_CACHE.get(key)) and cached.is_file(): return cached
    script_dir = Path(tempfile.mkdtemp(prefix="jlceda-export-script-"))
    atexit.register(shutil.rmtree, script_dir, True)
    target = script_dir / Path(str(pkg_res)).name
    with resources.as_file(pkg_res) as extracted:
        shutil.copy2(extracted, target)
    return _SCRIPT_CACHE.setdefault(key, target.resolve())


def locate_export_script(script_path: str | Path | None = None) -> Path:
    """Locate packaged export_board_v2.js or fall back to tools/export_board_v2.js."""
    if script_path is not None:
        target = Path(script_path)
        if not target.is_file():
            raise LcedaExportError(f"找不到导出脚本: {target}")
        return target.resolve()
    pkg_res = resources.files("harness.adapters.assets").joinpath("export_board_v2.js")
    if pkg_res.is_file():
        return _materialize_packaged_script(pkg_res)
    fallback = Path(__file__).resolve().parents[2] / "tools" / "export_board_v2.js"
    if fallback.is_file():
        return fallback.resolve()
    raise LcedaExportError(f"找不到导出脚本: {pkg_res} / {fallback}")


def _capture_command(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _run_lceda_cli(exe: str, args: list[str], *, timeout: int = 180) -> dict[str, Any]:
    """Execute lceda-pro CLI command and parse JSON envelope."""
    cmd = [exe, *args]
    try:
        proc = _capture_command(cmd, timeout)
    except subprocess.TimeoutExpired as exc:
        raise LcedaExportError(f"嘉立创 EDA CLI 超时 ({timeout}s): {' '.join(args)}") from exc
    except OSError as exc:
        raise LcedaExportError(f"无法启动嘉立创 EDA CLI ({exe}): {exc}") from exc

    raw = proc.stdout.strip()
    if not raw:
        raise LcedaExportError(
            f"CLI 无输出 (exit={proc.returncode}): {' '.join(args)}; stderr={proc.stderr[:500]}"
        )
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LcedaExportError(f"CLI 输出不是合法 JSON (exit={proc.returncode}): {raw[:500]}") from exc
    if not isinstance(envelope, dict):
        raise LcedaExportError(f"CLI 信封不是 JSON 对象: {type(envelope).__name__}")
    envelope["_exitCode"] = proc.returncode
    envelope["_command"] = args
    return envelope


def _open_bare(exe: str, *, headless: bool = True, timeout: int = 240) -> str:
    env = _run_lceda_cli(exe, ["open", "--headless", "true" if headless else "false"], timeout=timeout)
    if not env.get("ok"):
        raise LcedaExportError(f"open 空会话失败: {env.get('error')}")
    value = env.get("value")
    if not isinstance(value, dict) or not value.get("sessionId"):
        raise LcedaExportError(f"open 空会话未返回 sessionId: {env}")
    return str(value["sessionId"])


def _open_project(exe: str, path: Path, *, headless: bool = True, timeout: int = 240) -> str:
    posix = path.resolve().as_posix()
    env = _run_lceda_cli(
        exe,
        ["open", "--path", posix, "--headless", "true" if headless else "false"],
        timeout=timeout,
    )
    if not env.get("ok"):
        raise LcedaExportError(f"open 工程失败 ({posix}): {env.get('error')}")
    value = env.get("value")
    if not isinstance(value, dict) or not value.get("sessionId"):
        raise LcedaExportError(f"open 工程未返回 sessionId: {env}")
    return str(value["sessionId"])


def _invoke_script(
    exe: str,
    session_id: str,
    code_file: Path,
    *,
    args: dict[str, Any] | None = None,
    timeout_ms: int = 120000,
    ext_uuid: str = "eda",
) -> dict[str, Any]:
    cmd = [
        "invoke",
        "--session",
        session_id,
        "--code-file",
        str(code_file),
        "--timeout",
        str(timeout_ms),
        "--ext-uuid",
        ext_uuid,
    ]
    if args is not None:
        cmd.extend(["--args", json.dumps(args, ensure_ascii=False)])
    env = _run_lceda_cli(exe, cmd, timeout=max(timeout_ms // 1000 + 60, 120))
    if not env.get("ok"):
        raise LcedaExportError(f"invoke 执行失败: {env.get('error')}")
    value = env.get("value")
    return value if isinstance(value, dict) else {"result": value}


def _close_session(exe: str, session_id: str, *, timeout: int = 120) -> dict[str, Any]:
    return _run_lceda_cli(exe, ["session", "close", "--session", session_id, "--destroy"], timeout=timeout)


def _resolve_input_kind(project_path: Path) -> tuple[str, Path, str]:
    """Classify input path as ('epro2' | 'eprj', project_file, output_stem)."""
    if not project_path.exists():
        raise FileNotFoundError(f"源工程路径不存在: {project_path}")

    if project_path.is_dir():
        matches = sorted(
            p
            for p in project_path.iterdir()
            if p.is_file() and p.suffix.lower() in SUPPORTED_EPRJ_SUFFIXES
        )
        if not matches:
            raise FileNotFoundError(f"目录中未找到 .eprj / .eprj2 / .eprj3 工程文件: {project_path}")
        if len(matches) > 1:
            names = ", ".join(p.name for p in matches)
            raise ValueError(f"目录中包含多个工程文件，请直接指定目标文件: {names}")
        return "eprj", matches[0], matches[0].stem

    suffix = project_path.suffix.lower()
    if suffix == ".epro2":
        return "epro2", project_path, project_path.stem
    if suffix in SUPPORTED_EPRJ_SUFFIXES:
        return "eprj", project_path, project_path.stem
    raise ValueError(f"不支持的工程文件格式 {project_path.suffix!r}（仅支持 .epro2 与 .eprj/.eprj2/.eprj3）")


def _copy_eprj_dir_to_temp(
    project_file: Path,
    work_dir: Path,
    out_dir: Path,
    *,
    max_files: int | None = None,
    max_bytes: int | None = None,
) -> Path:
    return copy_eprj_dir_to_temp(project_file, work_dir, out_dir, max_files=max_files, max_bytes=max_bytes)


def _import_epro2_to_eprj3(
    exe: str,
    epro2_copy: Path,
    work_dir: Path,
    *,
    file_types: tuple[str, ...],
    timeout_ms: int = 240000,
) -> tuple[Path, str]:
    import_js = work_dir / "import_epro2_http.js"
    import_js.write_text(_IMPORT_EPRO2_JS, encoding="utf-8")

    handler = functools.partial(_CorsStaticHandler, directory=str(epro2_copy.parent))
    httpd = _ThreadingCorsServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    last_res: dict[str, Any] | None = None
    try:
        session_id = _open_bare(exe, headless=True)
        primary_exc: BaseException | None = None
        try:
            quoted_name = urllib.parse.quote(epro2_copy.name)
            url = f"http://127.0.0.1:{port}/{quoted_name}"
            for idx, ftype in enumerate(file_types):
                eprj3_folder = work_dir / f"unpacked_{idx}"
                eprj3_folder.mkdir(parents=True, exist_ok=True)
                last_res = _invoke_script(
                    exe,
                    session_id,
                    import_js,
                    args={
                        "url": url,
                        "fileName": epro2_copy.name,
                        "eprj3Folder": eprj3_folder.resolve().as_posix(),
                        "fileType": ftype,
                    },
                    timeout_ms=timeout_ms,
                    ext_uuid="eda",
                )
                produced = sorted(eprj3_folder.rglob("*.eprj3"))
                if produced:
                    return produced[0], ftype
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            try:
                _close_session(exe, session_id)
            except Exception:
                if primary_exc is None:
                    raise
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

    tried = ", ".join(file_types)
    raise LcedaExportError(f".epro2 导入未产出 .eprj3（已尝试 {tried}）: {last_res}")


def export_jlceda_project(
    project_path: str | Path,
    out_dir: str | Path,
    *,
    board: str | None = None,
    lceda_exe: str | Path | None = None,
    file_type: str | None = None,
    keep_temp: bool = False,
    export_script: str | Path | None = None,
    import_timeout_ms: int = 240000,
    export_timeout_ms: int = 300000,
) -> dict[str, Any]:
    """Headlessly export a .epro2 or .eprj* project into V2 evidence bundle files."""
    src_input = Path(project_path)
    kind, project_file, stem = _resolve_input_kind(src_input)

    if file_type in (None, "", "auto"):
        file_types = DEFAULT_FILE_TYPES
    elif file_type in DEFAULT_FILE_TYPES:
        file_types = (file_type,)
    else:
        raise ValueError(f"不支持的 --file-type: {file_type!r}")

    exe = resolve_lceda_exe(lceda_exe)
    script = locate_export_script(export_script)
    out_path = Path(out_dir)

    work_dir = Path(tempfile.mkdtemp(prefix="jlceda-export-")).resolve()
    used_file_type: str | None = None
    try:
        if kind == "epro2":
            epro2_copy = work_dir / project_file.name
            shutil.copy2(project_file, epro2_copy)
            target_eprj, used_file_type = _import_epro2_to_eprj3(
                exe,
                epro2_copy,
                work_dir,
                file_types=file_types,
                timeout_ms=import_timeout_ms,
            )
        else:
            target_eprj = _copy_eprj_dir_to_temp(project_file, work_dir, out_path)

        out_path.mkdir(parents=True, exist_ok=True)
        net_path = out_path / f"{stem}.net"
        invoke_args: dict[str, Any] = {
            "protel2Path": net_path.resolve().as_posix(),
            "netlistName": f"{stem}_netlist",
        }
        if board:
            invoke_args["pcbName"] = board

        session_id = _open_project(exe, target_eprj, headless=True)
        primary_exc: BaseException | None = None
        try:
            export_payload = _invoke_script(
                exe,
                session_id,
                script,
                args=invoke_args,
                timeout_ms=export_timeout_ms,
                ext_uuid="eda",
            )
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            try:
                _close_session(exe, session_id)
            except Exception:
                if primary_exc is None:
                    raise

        if export_payload.get("errors"):
            raise LcedaExportError(f"导出脚本报告错误: {export_payload.get('errors')}")

        export_json_path = out_path / "export.json"
        export_sha = atomic_write_bytes(export_json_path, json_bytes(export_payload))

        if not net_path.is_file():
            raise LcedaExportError(f"未生成 Protel2 网表文件: {net_path}")
        net_sha = sha256_bytes(net_path.read_bytes())

        sums_text = f"{export_sha}  export.json\n{net_sha}  {net_path.name}\n"
        sums_path = out_path / "SHA256SUMS"
        atomic_write_bytes(sums_path, sums_text.encode("utf-8"))

        capture = export_payload.get("capture")
        editor_version = capture.get("editorVersion") if isinstance(capture, dict) else None
        return {
            "ok": True,
            "source_path": str(src_input),
            "project_kind": kind,
            "file_type_used": used_file_type,
            "lceda_exe": exe,
            "board": board,
            "out_dir": str(out_path),
            "export_json": str(export_json_path),
            "netlist": str(net_path),
            "sha256sums": str(sums_path),
            "sha256": {"export.json": export_sha, net_path.name: net_sha},
            "editor_version": editor_version,
            "project": export_payload.get("project"),
            "schematic_pages": len(export_payload.get("schematicPages") or []),
            "pcbs": [p.get("name") for p in (export_payload.get("pcbs") or []) if isinstance(p, dict)],
            "sch_components": len(export_payload.get("schComponents") or []),
            "pcb_boards": [
                {"name": b.get("name"), "components": len(b.get("components") or [])}
                for b in (export_payload.get("pcbBoards") or []) if isinstance(b, dict)
            ],
            "protel2": export_payload.get("protel2"),
            "temp_dir": str(work_dir) if keep_temp else None,
        }
    finally:
        if not keep_temp:
            shutil.rmtree(work_dir, ignore_errors=True)
