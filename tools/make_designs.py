#!/usr/bin/env python3
"""生成三块板（主板 A、子板 B0、子板 B1）的 design.json。

设计意图固定为一处差异：子板 B1 把连接器 2、3 脚的功能与 B0 对调，用于检验
"库存线束 + 受限改针" 的判定。其余部分（连接器料号、封装、供电与地）三块板一致。

用法：python tools/make_designs.py
输出：fixtures/designs/mainA.json / subB0.json / subB1.json

注意：本脚本只写"电路定义"，不写布局。原理图引脚绝对坐标由官方
easyeda-eprj3-skill 的 build.js --geometry 给出，再由本脚本换算成短引线端点，
最后写入 fixtures/designs/*.json。封装 JST_XH_B4B-XH-A 为简化 4 焊盘通孔封装：
焊盘 1 放在安装面视图的右端，与 JST 资料 p.2/p.5 的 No.1 circuit 标注一致；
极性防呆凸台未建模（见 docs/connector-jst-xh4.md）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "runs" / "vendor" / "easyeda-eprj3-skill" / "scripts" / "build.js"
OUT = ROOT / "fixtures" / "designs"

BOARD_W, BOARD_H = 1200, 800
PITCH_MIL = 98.425  # JST XH 2.50 mm
# 焊盘 1 在右端（x 为正），2/3/4 依次向左，对应 JST 安装面视图的 No.1 circuit
PAD_X = [1.5 * PITCH_MIL, 0.5 * PITCH_MIL, -0.5 * PITCH_MIL, -1.5 * PITCH_MIL]
PAD_SIZE = 70  # mil ≈ 1.78 mm
PAD_HOLE = 40  # mil ≈ 1.02 mm，对应 JST φ0.9 +0.1/0 孔


def connector_part(designator: str, nets: dict[str, str]) -> dict:
    return {
        "id": designator,
        "symbol": {
            "name": "CONN_4P_XH",
            "designator": "J",
            "pitch": 30,
            "pins": [f"1:{nets['1']}", f"2:{nets['2']}", f"3:{nets['3']}", f"4:{nets['4']}"],
        },
        "footprint": {
            "name": "JST_XH_B4B-XH-A",
            "designator": "J",
            "pads": [
                [i + 1, round(PAD_X[i], 1), 0, PAD_SIZE, PAD_SIZE, PAD_HOLE] for i in range(4)
            ],
            "outline": [-230, -70, 230, 70],
        },
        "name": "JST_XH_B4B-XH-A",
        "value": "XH-4P",
        "pins": dict(nets),
    }


def mcu_part(designator: str, nets: dict[str, str]) -> dict:
    return {
        "id": designator,
        "symbol": {
            "name": "MCU_UART_4P",
            "designator": "U",
            "pitch": 30,
            "pins": ["1:VDD", "2:GND", "3:TX", "4:RX"],
        },
        "footprint": {
            "name": "SOP_4P",
            "designator": "U",
            "pads": [
                [1, -130, -40, 30, 20],
                [2, -130, 40, 30, 20],
                [3, 130, 40, 30, 20],
                [4, 130, -40, 30, 20],
            ],
            "outline": [-100, -70, 100, 70],
        },
        "name": "UART_MCU",
        "value": "MCU",
        "pins": dict(nets),
    }


def cap_part(designator: str) -> dict:
    return {
        "id": designator,
        "symbol": "CAP",
        "footprint": "C0402",
        "name": "DECOUPLING",
        "value": "100nF",
        "pins": {"1": "3V3", "2": "GND"},
    }


def base_design(name: str, conn_net: dict[str, str], mcu_net: dict[str, str]) -> dict:
    return {
        "name": name,
        "sheet": {"schematic": "Schematic1", "name": "P1"},
        "powers": {"3V3": "up", "GND": "down"},
        "board": {"width": BOARD_W, "height": BOARD_H},
        "parts": [
            connector_part("J1", conn_net),
            mcu_part("U1", mcu_net),
            cap_part("C1"),
        ],
        "sch": {"place": {"J1": [140, 120, 0], "U1": [460, 150, 0], "C1": [460, 70, 0]}},
        "pcb": {
            "place": {"J1": [260, 380, 0], "U1": [700, 380, 0], "C1": [700, 250, 0]},
            "mode": "placed-only",
        },
    }


def geometry(design: dict) -> dict:
    """用官方构建器的 --geometry 解析引脚绝对坐标（不写工程）。"""
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_geometry_probe.json"
    tmp.write_text(json.dumps(design, ensure_ascii=False, indent=2), encoding="utf-8")
    proc = subprocess.run(
        ["node", str(BUILDER), "--design", str(tmp), "--dir", str(OUT / "_probe"), "--geometry"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if proc.returncode != 0:
        raise SystemExit(f"geometry 失败: {proc.stdout[-2000:]}\n{proc.stderr[-1000:]}")
    return json.loads(proc.stdout)


def add_stubs(design: dict, geo: dict, stub_len: int = 10) -> dict:
    """每个引脚引出一段同名网络短引线；方向按引脚旋转（0=左侧朝左，180=右侧朝右）。"""
    wires = []
    for part in geo["parts"]:
        for pin in part["pins"]:
            if pin["net"] == "NC":
                continue
            x, y = pin["sheetAt"]
            dx = -stub_len if pin["rotation"] == 0 else stub_len
            wires.append({"net": pin["net"], "points": [[x, y], [x + dx, y]]})
    design["sch"]["wires"] = wires
    return design


CASES = {
    "mainA": {
        "conn": {"1": "3V3", "2": "MAIN_TX", "3": "MAIN_RX", "4": "GND"},
        "mcu": {"1": "3V3", "2": "GND", "3": "MAIN_TX", "4": "MAIN_RX"},
    },
    "subB0": {
        "conn": {"1": "3V3", "2": "SUB_RX", "3": "SUB_TX", "4": "GND"},
        "mcu": {"1": "3V3", "2": "GND", "3": "SUB_TX", "4": "SUB_RX"},
    },
    "subB1": {
        # 改版：连接器 2、3 脚功能对调（2 脚改输出 TX，3 脚改输入 RX）
        "conn": {"1": "3V3", "2": "SUB_TX", "3": "SUB_RX", "4": "GND"},
        "mcu": {"1": "3V3", "2": "GND", "3": "SUB_TX", "4": "SUB_RX"},
    },
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, spec in CASES.items():
        design = base_design(name, spec["conn"], spec["mcu"])
        geo = geometry(design)
        design = add_stubs(design, geo)
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(design, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {path} ({len(design['sch']['wires'])} stub wires)")
    for stray in ("_geometry_probe.json",):
        (OUT / stray).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
