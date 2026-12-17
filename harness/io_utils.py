"""Strict I/O, hashing, atomic writes, read-once store and stale-aware directory locking."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import socket
import sys
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import MappingProxyType
from typing import Any

_ORIG_PATH_READ_BYTES = Path.read_bytes


@dataclass(frozen=True)
class IssueV2:
    """Structured blocking or diagnostic issue with provenance."""

    code: str
    source: str
    detail: str
    severity: str = "ERROR"
    suggestions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "source": self.source,
            "detail": self.detail,
            "severity": self.severity,
            "suggestions": list(self.suggestions),
        }


class ConfirmationRequiredV2(ValueError):
    """Fail-closed exception carrying one or more structured IssueV2 items."""

    def __init__(
        self,
        code_or_issues: str | IssueV2 | Iterable[IssueV2],
        source: str = "",
        detail: str = "",
        *,
        severity: str = "ERROR",
        suggestions: tuple[str, ...] = (),
    ) -> None:
        if isinstance(code_or_issues, str):
            issues = (IssueV2(code_or_issues, source, detail, severity, tuple(suggestions)),)
        elif isinstance(code_or_issues, IssueV2):
            issues = (code_or_issues,)
        else:
            issues = tuple(code_or_issues)
            if not issues:
                raise ValueError("ConfirmationRequiredV2 requires at least one IssueV2")
        self.issues: tuple[IssueV2, ...] = issues
        self.issue: IssueV2 = issues[0]
        super().__init__(f"{self.issue.source}: {self.issue.detail}")


class LockError(RuntimeError):
    """Raised when a directory lock cannot be acquired or verified."""


def require(
    condition: Any, code: str, source: str, detail: str, *, severity: str = "ERROR", suggestions: tuple[str, ...] = (),
) -> None:
    if not condition:
        raise ConfirmationRequiredV2(code, source, detail, severity=severity, suggestions=suggestions)


def is_exact_int(value: Any) -> bool:
    """Return True only for exact int instances (excluding bool)."""
    return type(value) is int


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


_ENC_CANON = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
_ENC_INDENT2 = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
_ENC_INDENT2_SORT = json.JSONEncoder(ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)


def canonical_json_str(value: Any) -> str:
    return _ENC_CANON.encode(value)


def json_bytes(value: Any, *, indent: int = 2, sort_keys: bool = False) -> bytes:
    if indent == 2:
        return ((_ENC_INDENT2_SORT if sort_keys else _ENC_INDENT2).encode(value) + "\n").encode("utf-8")
    return (json.dumps(value, ensure_ascii=False, indent=indent, sort_keys=sort_keys, allow_nan=False) + "\n").encode("utf-8")


def manifest_id(body: Any) -> str:
    return sha256_bytes(canonical_json_str(body).encode("utf-8"))


def file_entry(path: str, data: bytes) -> dict[str, Any]:
    return {"path": path, "size": len(data), "sha256": sha256_bytes(data)}


_SURROGATE_ESCAPE_RE = re.compile(r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        seen: set[str] = set()
        for key, _ in pairs:
            if key in seen:
                raise ValueError(f"重复 JSON 键 {key!r}")
            seen.add(key)
    return result


def _invalid_constant(value: str) -> Any:
    raise ValueError(f"非法 JSON 数值 {value}")


def _reject_surrogates(obj: Any) -> None:
    if isinstance(obj, str):
        try:
            obj.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("JSON 包含孤立代理项字符") from exc
    elif isinstance(obj, list):
        for item in obj:
            _reject_surrogates(item)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            _reject_surrogates(key)
            _reject_surrogates(value)


def strict_json_loads(data: bytes | str, source: str) -> Any:
    """Parse JSON strictly, rejecting duplicate keys, NaN/Infinity and lone surrogates."""
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfirmationRequiredV2("INVALID_JSON", source, f"UTF-8 解码失败: {exc}") from exc
    elif isinstance(data, str):
        text = data
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ConfirmationRequiredV2("INVALID_JSON", source, "JSON 包含孤立代理项字符") from exc
    else:
        raise ConfirmationRequiredV2("INVALID_JSON", source, "需要 UTF-8 字节串或文本")
    try:
        parsed = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
        if _SURROGATE_ESCAPE_RE.search(text) is not None:
            _reject_surrogates(parsed)
    except (ValueError, RecursionError) as exc:
        raise ConfirmationRequiredV2("INVALID_JSON", source, str(exc)) from exc
    return parsed


def strict_json_object(data: bytes | str, source: str) -> dict[str, Any]:
    parsed = strict_json_loads(data, source)
    require(isinstance(parsed, dict), "INVALID_JSON", source, "需要 JSON 对象")
    return parsed


def atomic_write_bytes(path: Path, data: bytes) -> str:
    """Atomically write bytes via temp file + fsync + replace; returns SHA-256 digest."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=f".{target.name}-", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return sha256_bytes(data)


def atomic_write_json(path: Path, value: Any, *, indent: int = 2, sort_keys: bool = False) -> str:
    return atomic_write_bytes(path, json_bytes(value, indent=indent, sort_keys=sort_keys))


def write_new_bytes(path: Path, data: bytes) -> str:
    """Create a brand new file with exclusive creation ('xb') + fsync; returns SHA-256."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return sha256_bytes(data)


def _normalize_rel_path(rel_path: str) -> str:
    if not isinstance(rel_path, str) or not rel_path or "\\" in rel_path:
        raise ConfirmationRequiredV2("INVALID_PATH", str(rel_path), "需要规范化的正斜杠相对路径")
    if rel_path[0] == "/" or rel_path[-1] == "/" or "//" in rel_path:
        raise ConfirmationRequiredV2("INVALID_PATH", rel_path, "禁止绝对路径或目录穿越")
    if rel_path in (".", "..") or "/." in rel_path or "./" in rel_path:
        for part in rel_path.split("/"):
            if part == "." or part == "..":
                raise ConfirmationRequiredV2("INVALID_PATH", rel_path, "禁止绝对路径或目录穿越")
    return rel_path


@dataclass(frozen=True)
class ReadOnceStore:
    """Immutable in-memory file bundle loaded once to prevent TOCTOU tampering."""

    root: Path
    files: Mapping[str, bytes]
    digests: Mapping[str, str]
    sizes: Mapping[str, int]

    @classmethod
    def load(
        cls,
        root: Path,
        rel_paths: Iterable[str],
        *,
        expected_entries: Mapping[str, tuple[int, str]] | None = None,
    ) -> "ReadOnceStore":
        resolved_root = Path(root).resolve()
        root_str = str(resolved_root)
        nt_fast = os.name == "nt" and len(root_str) >= 3 and root_str[1:3] == ":\\"
        if nt_fast:
            root_win = os.path.realpath("\\\\?\\" + root_str)
            root_base = root_win if root_win.endswith("\\") else root_win + "\\"
            root_cf, root_win_cf = root_base.casefold(), root_win.casefold()
            raw_open = Path.read_bytes is _ORIG_PATH_READ_BYTES
        files: dict[str, bytes] = {}
        digests: dict[str, str] = {}
        sizes: dict[str, int] = {}
        seen: set[str] = set()
        _realpath = os.path.realpath
        for raw_path in rel_paths:
            rel = _normalize_rel_path(raw_path)
            if rel in seen:
                raise ConfirmationRequiredV2("DUPLICATE_PATH", rel, "重复的文件路径条目")
            seen.add(rel)
            try:
                if nt_fast:
                    rf = _realpath(root_base + rel.replace("/", "\\"), strict=True)
                else:
                    resolved_file = (resolved_root / rel).resolve(strict=True)
            except FileNotFoundError as exc:
                raise ConfirmationRequiredV2("MISSING_EVIDENCE", rel, "缺少文件") from exc
            except OSError as exc:
                raise ConfirmationRequiredV2("UNREADABLE_EVIDENCE", rel, f"读取失败（{exc.strerror}）") from exc
            if nt_fast:
                rf_cf = rf.casefold()
                if not (rf_cf.startswith(root_cf) or rf_cf == root_win_cf):
                    raise ConfirmationRequiredV2("PATH_ESCAPE", rel, "符号链接或路径越出根目录边界")
            elif not resolved_file.is_relative_to(resolved_root):
                raise ConfirmationRequiredV2("PATH_ESCAPE", rel, "符号链接或路径越出根目录边界")
            try:
                if nt_fast and raw_open:
                    with open(rf, "rb") as fh:
                        data = fh.read()
                elif nt_fast:
                    plain = rf[4:] if rf.startswith("\\\\?\\") and not rf.startswith("\\\\?\\UNC\\") else rf
                    data = Path(plain).read_bytes()
                else:
                    data = resolved_file.read_bytes()
            except OSError as exc:
                raise ConfirmationRequiredV2("UNREADABLE_EVIDENCE", rel, f"读取失败（{exc.strerror}）") from exc
            digest, size = hashlib.sha256(data).hexdigest(), len(data)
            if expected_entries is not None and rel in expected_entries:
                exp_size, exp_sha = expected_entries[rel]
                if type(exp_size) is not int or size != exp_size or digest != exp_sha:
                    raise ConfirmationRequiredV2(
                        "SNAPSHOT_DIGEST", rel, f"清单预期 {exp_size} B / {exp_sha}，实际 {size} B / {digest}",
                    )
            files[rel], digests[rel], sizes[rel] = data, digest, size
        return cls(resolved_root, MappingProxyType(files), MappingProxyType(digests), MappingProxyType(sizes))

    def get_bytes(self, rel_path: str) -> bytes:
        if rel_path not in self.files:
            raise ConfirmationRequiredV2("MISSING_EVIDENCE", rel_path, "快照中不存在该文件")
        return self.files[rel_path]

    def get_text(self, rel_path: str) -> str:
        data = self.get_bytes(rel_path)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfirmationRequiredV2("INVALID_ENCODING", rel_path, f"需要 UTF-8 文本: {exc}") from exc

    def get_json_object(self, rel_path: str) -> dict[str, Any]:
        return strict_json_object(self.get_bytes(rel_path), rel_path)

    def file_entries(self) -> list[dict[str, Any]]:
        return [
            {"path": path, "size": self.sizes[path], "sha256": self.digests[path]}
            for path in sorted(self.files)
        ]


def is_pid_alive(pid: int) -> bool:
    """Check whether a local process ID is currently alive (Windows & POSIX)."""
    if not is_exact_int(pid) or pid <= 0:
        return False
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _is_lock_stale(
    lock_path: Path, *, now_epoch: float, stale_after_seconds: float, current_host: str,
) -> tuple[bool, dict[str, Any] | None]:
    try:
        raw = lock_path.read_bytes()
    except FileNotFoundError:
        return True, None
    except OSError:
        return False, None
    try:
        meta = strict_json_object(raw, str(lock_path))
    except ConfirmationRequiredV2:
        try:
            age = now_epoch - lock_path.stat().st_mtime
        except OSError:
            return False, None
        return age >= stale_after_seconds, None
    acquired_epoch = meta.get("acquired_epoch")
    pid = meta.get("pid")
    host = meta.get("hostname")
    if isinstance(acquired_epoch, (int, float)) and not isinstance(acquired_epoch, bool):
        if now_epoch - float(acquired_epoch) >= stale_after_seconds:
            return True, meta
    if host == current_host and is_exact_int(pid) and not is_pid_alive(pid):
        return True, meta
    return False, meta


@contextmanager
def directory_lock(
    lock_dir: Path, *, stale_after_seconds: float = 300.0, timeout_seconds: float = 0.0,
    poll_interval: float = 0.05, owner: str = "",
) -> Iterator[dict[str, Any]]:
    """Acquire an atomic PID/timestamp-tracked lock file (.lock) inside lock_dir."""
    directory = Path(lock_dir)
    directory.mkdir(parents=True, exist_ok=True)
    lock_path, host, token = directory / ".lock", socket.gethostname(), uuid.uuid4().hex
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    payload: dict[str, Any] | None = None

    while True:
        now_epoch = time.time()
        candidate = {
            "pid": os.getpid(), "hostname": host, "owner": owner, "token": token,
            "acquired_at": utc_now_iso(), "acquired_epoch": now_epoch,
        }
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            stale, meta = _is_lock_stale(
                lock_path, now_epoch=now_epoch, stale_after_seconds=stale_after_seconds, current_host=host,
            )
            if stale:
                reclaim = directory / f".lock.stale-{os.getpid()}-{uuid.uuid4().hex[:8]}"
                try:
                    os.replace(lock_path, reclaim)
                except OSError:
                    pass
                else:
                    reclaim.unlink(missing_ok=True)
                continue
            if time.monotonic() < deadline:
                time.sleep(poll_interval)
                continue
            holder = f"pid={meta.get('pid')} host={meta.get('hostname')} owner={meta.get('owner')!r}" if meta else "unknown"
            raise LockError(f"目录锁 {lock_path} 正被活跃进程持有（{holder}）")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(json_bytes(candidate))
                handle.flush()
                os.fsync(handle.fileno())
            payload = candidate
            break
        except BaseException:
            lock_path.unlink(missing_ok=True)
            raise

    try:
        yield payload
    finally:
        try:
            current = strict_json_object(lock_path.read_bytes(), str(lock_path))
        except (OSError, ConfirmationRequiredV2):
            current = None
        if current is not None and current.get("token") == token:
            lock_path.unlink(missing_ok=True)
