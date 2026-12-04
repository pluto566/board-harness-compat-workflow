#!/usr/bin/env python3
"""用嘉立创 EDA 客户端导出三块板的证据数据。

对每块板：``lceda-pro open --headless`` → ``invoke export_board.js`` → ``session close``。
导出物：
  exports/<board>/export.json   编辑器返回的器件/引脚/焊盘/网表 JSON
  exports/<board>/<board>.net   客户端导出的 Protel2 网表原文
  exports/<board>/SHA256SUMS    上述文件的 SHA-256

用法：python tools/export_boards.py [board ...]
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import lceda  # noqa: E402

BOARDS = ["mainA", "subB0", "subB1"]
EXPORT_JS = ROOT / "tools" / "export_board.js"


def export_one(board: str) -> dict:
    index = ROOT / "fixtures" / "boards" / board / f"{board}.eprj3"
    if not index.exists():
        raise SystemExit(f"缺少工程索引: {index}")
    outdir = ROOT / "exports" / board
    outdir.mkdir(parents=True, exist_ok=True)
    net_path = outdir / f"{board}.net"

    session = lceda.open_project(index)
    try:
        value = lceda.invoke(
            session,
            str(EXPORT_JS),
            {"protel2Path": net_path.as_posix(), "netlistName": f"{board}_netlist"},
            timeout_ms=180000,
        )
    finally:
        lceda.close_session(session)

    value["_source"] = {
        "project": index.relative_to(ROOT).as_posix(),
        "exporter": "tools/export_board.js",
        "cli": "lceda-pro open --headless / invoke / session close",
    }
    payload = json.dumps(value, ensure_ascii=False, indent=2)
    (outdir / "export.json").write_text(payload, encoding="utf-8")

    lines = []
    for name in ("export.json", net_path.name):
        p = outdir / name
        if p.exists():
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {name}")
    (outdir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return value


def main(argv: list[str]) -> int:
    boards = argv[1:] or BOARDS
    for board in boards:
        value = export_one(board)
        comps = value.get("schComponents", [])
        pads = sum(len(c.get("pads", [])) for c in value.get("pcbComponents", []))
        print(
            f"{board}: sch 器件 {len(comps)}，PCB 焊盘 {pads}，"
            f"Protel2 {value.get('protel2', {}).get('size')} B，"
            f"errors={len(value.get('errors', []))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
