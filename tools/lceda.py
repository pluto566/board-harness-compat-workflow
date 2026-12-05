#!/usr/bin/env python3
"""嘉立创 EDA 专业版 CLI 的最小封装。

只做三件事：
1. 把 ``lceda-pro`` 命令的 JSON 信封（``ok`` / ``value`` / ``error``）解析成 Python 对象；
2. 管理会话（``open --headless`` / ``session close``）；
3. 用 ``invoke --code-file`` 在编辑器命令空间里执行导出脚本。

CLI 可执行文件位置可用环境变量 ``LCEDA_PRO`` 覆盖，默认 ``E:/lceda-pro/lceda-pro.exe``。
所有命令的实际输出都原样保留在返回值里，便于在报告里回查。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_EXE = r"E:\lceda-pro\lceda-pro.exe"


class LcedaError(RuntimeError):
    """CLI 返回 ok:false 或输出不是合法 JSON 时抛出。"""


def exe_path() -> str:
    p = os.environ.get("LCEDA_PRO")
    if p is None:
        p = DEFAULT_EXE if Path(DEFAULT_EXE).is_file() else shutil.which("lceda-pro") or DEFAULT_EXE
    if not Path(p).is_file():
        raise LcedaError(f"找不到嘉立创 EDA 可执行文件: {p}（可用环境变量 LCEDA_PRO 指定）")
    return str(Path(p).resolve())


def capture(command: list[str], timeout: int):
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def run(args: list[str], timeout: int = 180) -> dict:
    """执行一条 CLI 命令并返回解析后的信封；不吞错误。"""
    cmd = [exe_path(), *args]
    proc = capture(cmd, timeout)
    raw = proc.stdout.strip()
    if not raw:
        raise LcedaError(f"CLI 无输出 (exit={proc.returncode}): {' '.join(args)}; stderr={proc.stderr[:500]}")
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:  # 保留原文以便排查
        raise LcedaError(f"CLI 输出不是 JSON (exit={proc.returncode}): {raw[:500]}") from exc
    envelope["_exitCode"] = proc.returncode
    envelope["_command"] = args
    return envelope


def doctor() -> dict:
    return run(["doctor"])


def open_project(path: str, headless: bool = True, timeout: int = 240) -> str:
    """打开工程并返回 sessionId。路径统一用正斜杠，避免 Windows 反斜杠被吞。"""
    posix = Path(path).resolve().as_posix()
    env = run(["open", "--path", posix, "--headless", "true" if headless else "false"], timeout=timeout)
    if not env.get("ok"):
        raise LcedaError(f"open 失败: {env.get('error')}")
    return env["value"]["sessionId"]


def open_bare(headless: bool = True, timeout: int = 240) -> str:
    env = run(["open", "--headless", "true" if headless else "false"], timeout=timeout)
    if not env.get("ok"):
        raise LcedaError(f"open 失败: {env.get('error')}")
    return env["value"]["sessionId"]


def invoke(session: str, code_file: str, args: dict | None = None, timeout_ms: int = 120000,
           ext_uuid: str = "eda") -> dict:
    """在会话里执行 JS 脚本，返回信封里的 value。

    ``--ext-uuid eda`` 显式传入：无头运行内置扩展时，外部交互权限（如写文件）靠它通过校验。
    """
    cmd = [
        "invoke", "--session", session, "--code-file", str(code_file),
        "--timeout", str(timeout_ms), "--ext-uuid", ext_uuid,
    ]
    if args is not None:
        cmd += ["--args", json.dumps(args, ensure_ascii=False)]
    env = run(cmd, timeout=max(timeout_ms // 1000 + 60, 120))
    if not env.get("ok"):
        raise LcedaError(f"invoke 失败: {env.get('error')}")
    return env["value"]


def close_session(session: str) -> dict:
    return run(["session", "close", "--session", session, "--destroy"], timeout=120)


def list_sessions() -> list[dict]:
    env = run(["session", "list"])
    if not env.get("ok"):
        raise LcedaError(f"session list 失败: {env.get('error')}")
    return env["value"]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    action = argv[1]
    if action == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
        return 0
    if action == "sessions":
        print(json.dumps(list_sessions(), ensure_ascii=False, indent=2))
        return 0
    if action == "invoke":
        session, code_file = argv[2], argv[3]
        extra = json.loads(argv[4]) if len(argv) > 4 else None
        print(json.dumps(invoke(session, code_file, extra), ensure_ascii=False, indent=2))
        return 0
    print(f"未知动作: {action}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
