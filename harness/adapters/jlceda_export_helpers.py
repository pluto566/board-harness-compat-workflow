"""Hardening helpers for JLCEDA Pro headless export (copy guard, CORS, diagnostics)."""

from __future__ import annotations

import http.server
import os
import shutil
import sys
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

DEFAULT_MAX_EPRJ_COPY_FILES = 2000
DEFAULT_MAX_EPRJ_COPY_BYTES = 256 * 1024 * 1024  # 256 MiB
LCEDA_DOWNLOAD_URL = "https://lceda.cn/page/download"

ALLOWED_CORS_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_CORS_OFFICIAL_DOMAINS: tuple[str, ...] = ("lceda.cn", "easyeda.com")

# Unrelated / build / VCS directories excluded at every level during .eprj* copy.
EXCLUDED_COPY_DIR_NAMES: frozenset[str] = frozenset(
    {
        "node_modules",
        "__pycache__",
        "venv",
        "env",
        "build",
        "dist",
        "target",
        "out",
        "output",
        "outputs",
        "runs",
        "exports",
        "fixtures",
        "tests",
        "docs",
        "vendor",
        "third_party",
        "site-packages",
        "coverage",
        "htmlcov",
        "logs",
        "tmp",
        "temp",
        "cache",
        "backup",
        "backups",
    }
)

# Legitimate top-level subdirectories in JLCEDA Pro / EasyEDA Pro project folders.
EPRJ_ALLOWED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "sch",
        "pcb",
        "panel",
        "panels",
        "sheet",
        "sheets",
        "device",
        "devices",
        "symbol",
        "symbols",
        "footprint",
        "footprints",
        "model",
        "models",
        "3dmodel",
        "3dmodels",
        "blob",
        "blobs",
        "instance",
        "instances",
        "pour",
        "pours",
        "font",
        "fonts",
        "image",
        "images",
        "block",
        "blocks",
        "blocksymbol",
        "blocksymbols",
        "sim",
        "simulation",
        "simulations",
    }
)

# Legitimate sibling project document extensions (excluding other .eprj* files).
EPRJ_ALLOWED_TOP_SUFFIXES: frozenset[str] = frozenset(
    {
        ".esch",
        ".esch2",
        ".epcb",
        ".epcb2",
        ".epnl",
        ".epnl2",
        ".esym",
        ".efoo",
        ".edev",
        ".ecfg",
        ".evar",
        ".elib",
        ".eblk",
        ".esim",
    }
)
EPRJ_ALLOWED_TOP_FILENAMES: frozenset[str] = frozenset({"project.json"})


class LcedaExportError(RuntimeError):
    """Raised when JLCEDA Pro headless CLI export fails, with optional structured metadata."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "LCEDA_EXPORT_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": dict(self.details)}


def build_missing_lceda_error(
    *,
    reason: str,
    checked_sources: Sequence[str],
    probed_paths: Sequence[str | Path],
    explicit_path: str | Path | None = None,
) -> LcedaExportError:
    """Build a structured LcedaExportError with reason, probed paths, and install/config guide."""
    probed_list = [str(p) for p in probed_paths]
    probed_text = ", ".join(probed_list) if probed_list else "无平台默认路径"
    guide = [
        f"下载并安装嘉立创 EDA 专业版（JLCEDA Pro / EasyEDA Pro）: {LCEDA_DOWNLOAD_URL}",
        "通过环境变量配置客户端路径，例如 PowerShell: $env:LCEDA_PRO = 'C:\\Program Files\\JLCEDA Pro\\lceda-pro.exe'",
        "或在命令中直接传入 --lceda-exe <lceda-pro 可执行文件路径>，或将其所在目录加入 PATH",
        "若当前环境暂不安装客户端，也可直接使用已导出的 export.json / Protel2 网表或 KiCad .kicad_net 进行离线审查",
    ]
    if reason == "explicit_lceda_exe_not_found":
        headline = f"指定的嘉立创 EDA 可执行文件不存在: {explicit_path}"
        cause_line = f"缺失原因：--lceda-exe 指定路径不存在或不是文件（{explicit_path}）。"
    elif reason == "env_lceda_pro_not_found":
        headline = f"环境变量 LCEDA_PRO 指向的可执行文件不存在: {explicit_path}"
        cause_line = f"缺失原因：环境变量 LCEDA_PRO 指向路径不存在或不是文件（{explicit_path}）。"
    else:
        headline = "未检测到嘉立创 EDA 专业版客户端（lceda-pro），无法执行无头工程导出。"
        cause_line = "缺失原因：未在 --lceda-exe、环境变量 LCEDA_PRO、PATH 及默认安装目录中发现 lceda-pro 可执行文件。"

    guide_lines = "\n".join(f"  {idx}. {step}" for idx, step in enumerate(guide, start=1))
    message = (
        f"{headline}\n"
        f"{cause_line}\n"
        f"已检查来源：{', '.join(checked_sources)}\n"
        f"已探测路径：{probed_text}\n"
        f"安装与配置指引：\n{guide_lines}"
    )
    return LcedaExportError(
        message,
        code="LCEDA_EXE_NOT_FOUND",
        details={
            "reason": reason,
            "platform": sys.platform,
            "checked_sources": list(checked_sources),
            "probed_paths": probed_list,
            "install_url": LCEDA_DOWNLOAD_URL,
            "install_guide": guide,
        },
    )


def is_allowed_cors_origin(origin: str | None) -> bool:
    """Allow only loopback origins (localhost/127.0.0.1/[::1]) and HTTPS JLCEDA/EasyEDA official domains."""
    if not origin or any(ch.isspace() or ord(ch) < 0x20 for ch in origin):
        return False
    try:
        parsed = urllib.parse.urlsplit(origin)
        _ = parsed.port  # Validates numeric port range (0..65535) if present.
    except ValueError:
        return False
    if (
        parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or parsed.netloc.endswith(":")
    ):
        return False

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host or host.startswith(".") or ".." in host:
        return False
    if host in ALLOWED_CORS_LOOPBACK_HOSTS:
        return scheme in ("http", "https")
    if scheme == "https":
        return any(host == dom or host.endswith(f".{dom}") for dom in ALLOWED_CORS_OFFICIAL_DOMAINS)
    return False


class CorsStaticHandler(http.server.SimpleHTTPRequestHandler):
    """Localhost static handler emitting CORS headers only for validated Origin headers."""

    def _validated_origin(self) -> str | None:
        raw_origin = self.headers.get("Origin")
        if raw_origin and is_allowed_cors_origin(raw_origin):
            return raw_origin
        return None

    def end_headers(self) -> None:
        self.send_header("Vary", "Origin")
        allowed_origin = self._validated_origin()
        if allowed_origin is not None:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        super().end_headers()

    def do_OPTIONS(self) -> None:  # noqa: N802
        raw_origin = self.headers.get("Origin")
        if raw_origin and not is_allowed_cors_origin(raw_origin):
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class ThreadingCorsServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _is_excluded_name(name: str, *, is_dir: bool) -> bool:
    if name.startswith("."):
        return True
    return is_dir and name.lower() in EXCLUDED_COPY_DIR_NAMES


def _raise_copy_limit_error(
    *,
    reason: str,
    src_dir: Path,
    project_file: Path,
    trigger_file: Path,
    file_count: int,
    max_files: int,
    total_bytes: int,
    max_bytes: int,
) -> None:
    if reason == "file_count_limit_exceeded":
        detail = f"待拷贝文件数超过安全上限（已累计 {file_count} 个，上限 {max_files} 个）"
    else:
        detail = f"待拷贝总字节数超过安全上限（已累计 {total_bytes} B，上限 {max_bytes} B）"
    msg = (
        f"嘉立创工程临时拷贝被安全上限拦截：{detail}。"
        f"源目录={src_dir}，工程文件={project_file.name}，触发文件={trigger_file.name}。"
        "请确认工程文件位于独立工程目录中，而非桌面或仓库根目录。"
    )
    raise LcedaExportError(
        msg,
        code="EPRJ_COPY_LIMIT_EXCEEDED",
        details={
            "reason": reason,
            "source_dir": str(src_dir),
            "project_file": str(project_file),
            "trigger_file": str(trigger_file),
            "file_count": file_count,
            "max_files": max_files,
            "total_bytes": total_bytes,
            "max_bytes": max_bytes,
        },
    )


def _plan_eprj_copy(
    project_file: Path,
    excluded_dirs: set[Path],
    *,
    max_files: int | None = None,
    max_bytes: int | None = None,
) -> tuple[list[tuple[Path, Path]], list[Path]]:
    limit_files = DEFAULT_MAX_EPRJ_COPY_FILES if max_files is None else max_files
    limit_bytes = DEFAULT_MAX_EPRJ_COPY_BYTES if max_bytes is None else max_bytes
    if limit_files <= 0 or limit_bytes <= 0:
        raise ValueError("max_files 与 max_bytes 必须为正整数")

    src_dir = project_file.parent.resolve()
    resolved_project = project_file.resolve()
    planned_files: list[tuple[Path, Path]] = []
    planned_dirs: list[Path] = []
    file_count = 0
    total_bytes = 0

    def _plan_file(src_path: Path, rel: Path, *, allow_symlink: bool = False) -> None:
        nonlocal file_count, total_bytes
        if (not allow_symlink and src_path.is_symlink()) or not src_path.is_file():
            return
        size = src_path.stat().st_size
        next_files = file_count + 1
        next_bytes = total_bytes + size
        if next_files > limit_files:
            _raise_copy_limit_error(
                reason="file_count_limit_exceeded",
                src_dir=src_dir,
                project_file=project_file,
                trigger_file=src_path,
                file_count=next_files,
                max_files=limit_files,
                total_bytes=next_bytes,
                max_bytes=limit_bytes,
            )
        if next_bytes > limit_bytes:
            _raise_copy_limit_error(
                reason="total_bytes_limit_exceeded",
                src_dir=src_dir,
                project_file=project_file,
                trigger_file=src_path,
                file_count=next_files,
                max_files=limit_files,
                total_bytes=next_bytes,
                max_bytes=limit_bytes,
            )
        file_count = next_files
        total_bytes = next_bytes
        planned_files.append((src_path, rel))

    # Always include the target project file first.
    _plan_file(resolved_project, Path(project_file.name), allow_symlink=True)

    for entry in sorted(src_dir.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_symlink():
            continue
        entry_res = entry.resolve()
        if entry.name == project_file.name or entry_res == resolved_project or entry_res in excluded_dirs:
            continue
        if entry.is_dir():
            if _is_excluded_name(entry.name, is_dir=True):
                continue
            if entry.name.lower() not in EPRJ_ALLOWED_TOP_DIRS:
                continue
            planned_dirs.append(entry.relative_to(src_dir))
            for cur_root, dirnames, filenames in os.walk(entry, followlinks=False):
                cur_path = Path(cur_root)
                kept_dirs: list[str] = []
                for dname in sorted(dirnames, key=str.lower):
                    dpath = cur_path / dname
                    if dpath.is_symlink() or _is_excluded_name(dname, is_dir=True):
                        continue
                    dres = dpath.resolve()
                    if dres in excluded_dirs:
                        continue
                    kept_dirs.append(dname)
                    planned_dirs.append(dpath.relative_to(src_dir))
                dirnames[:] = kept_dirs

                for fname in sorted(filenames, key=str.lower):
                    if _is_excluded_name(fname, is_dir=False):
                        continue
                    fpath = cur_path / fname
                    _plan_file(fpath, fpath.relative_to(src_dir))
        elif entry.is_file():
            if _is_excluded_name(entry.name, is_dir=False):
                continue
            low_name = entry.name.lower()
            if low_name in EPRJ_ALLOWED_TOP_FILENAMES or entry.suffix.lower() in EPRJ_ALLOWED_TOP_SUFFIXES:
                _plan_file(entry, entry.relative_to(src_dir))

    return planned_files, planned_dirs


def eprj_project_files(project_file: Path, out_dir: Path) -> list[tuple[Path, Path]]:
    """List the project file and sidecars included in a headless export."""
    files, _ = _plan_eprj_copy(project_file, {out_dir.resolve()})
    return files


def copy_eprj_dir_to_temp(
    project_file: Path,
    work_dir: Path,
    out_dir: Path,
    *,
    max_files: int | None = None,
    max_bytes: int | None = None,
) -> Path:
    """Safely copy only essential JLCEDA project files/dirs into `work_dir/project_copy`."""
    planned_files, planned_dirs = _plan_eprj_copy(
        project_file, {work_dir.resolve(), out_dir.resolve()}, max_files=max_files, max_bytes=max_bytes,
    )
    dst_dir = work_dir / "project_copy"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for rel_dir in planned_dirs:
        (dst_dir / rel_dir).mkdir(parents=True, exist_ok=True)
    for src_path, rel_path in planned_files:
        target_path = dst_dir / rel_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, target_path)
    return dst_dir / project_file.name


__all__ = [
    "ALLOWED_CORS_LOOPBACK_HOSTS",
    "ALLOWED_CORS_OFFICIAL_DOMAINS",
    "CorsStaticHandler",
    "DEFAULT_MAX_EPRJ_COPY_BYTES",
    "DEFAULT_MAX_EPRJ_COPY_FILES",
    "EPRJ_ALLOWED_TOP_DIRS",
    "EPRJ_ALLOWED_TOP_FILENAMES",
    "EPRJ_ALLOWED_TOP_SUFFIXES",
    "EXCLUDED_COPY_DIR_NAMES",
    "LCEDA_DOWNLOAD_URL",
    "LcedaExportError",
    "ThreadingCorsServer",
    "build_missing_lceda_error",
    "copy_eprj_dir_to_temp",
    "eprj_project_files",
    "is_allowed_cors_origin",
]
