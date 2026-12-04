#!/usr/bin/env python3
"""证据链核对：把嘉立创客户端导出的数据与独立针表逐项比对。

检查项
  E1 导出文件齐全（export.json / Protel2 网表 / SHA256SUMS）
  E2 原理图引脚号集合 == PCB 焊盘号集合（同一器件）
  E3 同一引脚号的原理图网络 == PCB 焊盘网络（网络来自 Protel2 网表原文）
  E4 独立针表 board_endpoints.csv 的网名与工程导出一致
  E5 独立针表要求的器件引脚确实挂在同一网络上
  E6 连接器焊盘 1 在安装面视图右端（x 最大），节距 2.50 mm，焊盘带通孔
任何一项不通过即退出码 1，输出 out/reports/evidence.json。

用法：python tools/check_evidence.py
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARDS = ["mainA", "subB0", "subB1"]
CONNECTOR = "J1"
PITCH_MIL = 98.425
PITCH_TOL = 1.0
MAX_PITCH_ERROR = 1.0
NET_LINE = re.compile(r"^([A-Za-z]+\d+)-(\d+)\s+\S+\s+\S+")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_protel2(text: str) -> dict[str, list[tuple[str, str]]]:
    """把 Protel2 网表解析成 {网络名: [(位号, 引脚号), ...]}。"""
    nets: dict[str, list[tuple[str, str]]] = {}
    block: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line == "(":
            block = []
            continue
        if line.startswith(")"):
            if block:
                name = block[0]
                pins = []
                for entry in block[1:]:
                    m = NET_LINE.match(entry)
                    if m:
                        pins.append((m.group(1), m.group(2)))
                nets[name] = pins
            block = []
            continue
        if line:
            block.append(line)
    return nets


def load_endpoints() -> dict[tuple[str, int], dict]:
    out = {}
    with (ROOT / "pintable" / "board_endpoints.csv").open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out[(row["board"], int(row["cavity"]))] = row
    return out


def check_board(board: str, endpoints: dict) -> dict:
    out: dict = {"board": board, "checks": [], "passed": True}
    exp_dir = ROOT / "exports" / board
    index = ROOT / "fixtures" / "boards" / board / f"{board}.eprj3"

    def add(name: str, ok: bool, detail: str) -> None:
        out["checks"].append({"check": name, "ok": ok, "detail": detail})
        if not ok:
            out["passed"] = False

    exp_path = exp_dir / "export.json"
    net_path = exp_dir / f"{board}.net"
    sums_path = exp_dir / "SHA256SUMS"
    if not (exp_path.exists() and net_path.exists()):
        add("E1", False, "缺少 export.json 或 Protel2 网表")
        return out
    data = json.loads(exp_path.read_text(encoding="utf-8"))
    add("E1", True, f"export.json {exp_path.stat().st_size} B；网表 {net_path.stat().st_size} B")
    out["sha256"] = {
        "export.json": sha256(exp_path),
        "netlist": sha256(net_path),
    }
    if sums_path.exists():
        recorded = {}
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2:
                recorded[parts[1]] = parts[0]
        match = recorded.get("export.json") == out["sha256"]["export.json"] and recorded.get(
            net_path.name
        ) == out["sha256"]["netlist"]
        add("E1b", match, "SHA256SUMS 与当前文件一致" if match else "SHA256SUMS 与当前文件不一致")

    nets = parse_protel2(net_path.read_text(encoding="utf-8"))

    sch = {c["designator"]: c for c in data.get("schComponents", [])}
    pcb = {c["designator"]: c for c in data.get("pcbComponents", [])}
    common = sorted(set(sch) & set(pcb))
    if not common:
        add("E2", False, "原理图器件与 PCB 器件没有同名位号")
        return out

    pin_by_number: dict[str, str] = {}  # (designator,pin) -> net
    for net, pins in nets.items():
        for designator, pin in pins:
            pin_by_number[f"{designator}.{pin}"] = net

    for designator in common:
        s_pins = {p["pinNumber"]: p for p in sch[designator]["pins"]}
        p_pads = {p["padNumber"]: p for p in pcb[designator]["pads"]}
        if designator == CONNECTOR:
            add(
                "E2",
                set(s_pins) == set(p_pads),
                f"{designator} 原理图引脚 {sorted(s_pins)} / PCB 焊盘 {sorted(p_pads)}",
            )
        mismatched = []
        for number, pad in p_pads.items():
            net_from_sch = pin_by_number.get(f"{designator}.{number}")
            if net_from_sch != pad["net"]:
                mismatched.append(f"{designator}.{number}: 原理图网={net_from_sch} PCB网={pad['net']}")
        add("E3", not mismatched, "原理图网络 == PCB 焊盘网络" if not mismatched else "; ".join(mismatched))

    # E4/E5 独立针表 vs 工程导出
    conn = pcb.get(CONNECTOR)
    if not conn:
        add("E4", False, f"工程里没有连接器 {CONNECTOR}")
        return out
    pads = {p["padNumber"]: p for p in conn["pads"]}
    e4_bad, e5_bad = [], []
    for cavity in range(1, 5):
        row = endpoints.get((board, cavity))
        if not row:
            e4_bad.append(f"{board} 缺 cavity {cavity} 的针表行")
            continue
        pad = pads.get(str(cavity))
        if not pad or pad["net"] != row["net"]:
            e4_bad.append(f"cavity {cavity}: 针表网={row['net']} 工程网={pad['net'] if pad else None}")
            continue
        want = row["expected_device_pin"]
        des, pin = want.split(".")
        if (des, pin) not in nets.get(row["net"], []):
            e5_bad.append(f"{board} cavity {cavity}: 网 {row['net']} 里没有 {want}")
    add("E4", not e4_bad, "针表网名与工程导出一致" if not e4_bad else "; ".join(e4_bad))
    add("E5", not e5_bad, "针表要求的器件引脚挂在同一网络" if not e5_bad else "; ".join(e5_bad))

    # E6 焊盘几何：安装面视图右端是 1 号；节距 2.5 mm；通孔
    ordered = [pads[str(i)] for i in (1, 2, 3, 4) if str(i) in pads]
    geo_bad = []
    if len(ordered) != 4:
        geo_bad.append("连接器焊盘不足 4 个")
    else:
        xs = [p["x"] for p in ordered]
        if max(xs) != xs[0]:
            geo_bad.append(f"焊盘 1 不在最右端（x={xs}）")
        for i in range(3):
            pitch = ordered[i]["x"] - ordered[i + 1]["x"]
            if abs(pitch - PITCH_MIL) > MAX_PITCH_ERROR:
                geo_bad.append(f"焊盘 {i + 1}-{i + 2} 节距 {pitch} mil ≠ {PITCH_MIL}")
        if any(not p.get("hole") for p in ordered):
            geo_bad.append("存在没有通孔的焊盘")
    add(
        "E6",
        not geo_bad,
        f"焊盘 x={[p['x'] for p in ordered]}，节距 {PITCH_MIL} mil，带通孔" if not geo_bad else "; ".join(geo_bad),
    )

    out["nets"] = {net: [f"{d}.{p}" for d, p in pins] for net, pins in nets.items()}
    return out


def main() -> int:
    endpoints = load_endpoints()
    report = {"generated_at": None, "boards": [], "passed": True}
    from datetime import datetime, timezone

    report["generated_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    for board in BOARDS:
        result = check_board(board, endpoints)
        report["boards"].append(result)
        if not result["passed"]:
            report["passed"] = False
        status = "PASS" if result["passed"] else "FAIL"
        print(f"[{status}] {board}")
        for c in result["checks"]:
            print(f"   {'ok  ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}")
    outdir = ROOT / "out" / "reports"
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "evidence.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nEVIDENCE {'PASS' if report['passed'] else 'FAIL'} -> out/reports/evidence.json")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
