#!/usr/bin/env python3
"""确定性的线束兼容判定与最少改针求解。

输入（全部来自磁盘，可复算）
  pintable/board_endpoints.csv   独立针表：每块板连接器每个 cavity 的网名与信号语义
  exports/<board>/*              嘉立创客户端导出的焊盘/引脚/网表（用于交叉核对针表）

求解模型
  线束 H01 有 4 根导线，A 端固定在主板 J1 的第 i 个 cavity；B 端当前插在 j = mapping[i]。
  "改针"只允许重新分配 B 端导线落进哪个 cavity。目标：在给定版本集合上全部兼容，
  并使改动过的导线根数（= 移动端子数）最少。

判定
  PASS      一个端子都不用动
  REPIN     需要动 N 个端子（给出最少方案）
  UNSAT     没有公共解
  NEEDS_CONFIRMATION  证据链或针表不一致，拒绝给结论

用法：
  python tools/solve.py                # 跑 cases/ 下全部案例
  python tools/solve.py --case case02_repin
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES_DIR = ROOT / "cases"
EXPORT_DIR = ROOT / "exports"

SIGNALS = ("PWR", "GND", "TX", "RX")
INITIAL = {1: 1, 2: 2, 3: 3, 4: 4}


def compatible(a: dict, b: dict) -> bool:
    """端点语义是否允许对接：电源对电源、地对地、TX 对 RX。"""
    sa, sb = a["signal"], b["signal"]
    if sa == "PWR" or sb == "PWR":
        return sa == sb == "PWR"
    if sa == "GND" or sb == "GND":
        return sa == sb == "GND"
    return {sa, sb} == {"TX", "RX"}


def load_endpoints() -> dict[str, dict[int, dict]]:
    table: dict[str, dict[int, dict]] = {}
    with (ROOT / "pintable" / "board_endpoints.csv").open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            table.setdefault(row["board"], {})[int(row["cavity"])] = {
                "board": row["board"],
                "cavity": int(row["cavity"]),
                "net": row["net"],
                "signal": row["signal"],
                "direction": row["direction"],
                "device_pin": row["expected_device_pin"],
            }
    return table


def load_export(board: str) -> dict | None:
    path = EXPORT_DIR / board / "export.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def evidence_ok(board: str, endpoints: dict[int, dict]) -> tuple[bool, str]:
    """针表声称的网名必须能在该板导出的焊盘网络里找到。"""
    data = load_export(board)
    if not data:
        return False, f"缺少 {board} 的导出数据"
    pcb = {c["designator"]: c for c in data.get("pcbComponents", [])}
    pads = {p["padNumber"]: p["net"] for p in (pcb.get("J1", {}) or {}).get("pads", [])}
    for cavity, ep in endpoints.items():
        if pads.get(str(cavity)) != ep["net"]:
            return False, f"{board} cavity {cavity}: 针表网={ep['net']} 工程网={pads.get(str(cavity))}"
    return True, f"{board}: 4 个 cavity 的网名与工程导出一致"


def pick_best(mapping: dict[int, int], a_eps: dict[int, dict], b_boards: list[str],
              table: dict[str, dict[int, dict]]) -> tuple[bool, list[str]]:
    bad = []
    for b in b_boards:
        b_eps = table[b]
        for a_cav, b_cav in mapping.items():
            if not compatible(a_eps[a_cav], b_eps[b_cav]):
                bad.append(
                    f"版本 {b}: 主板 J1-{a_cav}({a_eps[a_cav]['net']}/{a_eps[a_cav]['signal']})"
                    f" ↔ 子板 J1-{b_cav}({b_eps[b_cav]['net']}/{b_eps[b_cav]['signal']}) 语义冲突"
                )
    return (not bad), bad


def solve(case: dict, table: dict[str, dict[int, dict]]) -> dict:
    a_board = case["harness"]["a_board"]
    b_boards = case["required_boards"]
    movable = set(case.get("movable_ends", []))
    locked = set(case.get("locked_cavities", []))

    # 证据前置：针表必须与工程导出一致，否则拒绝判定
    for board in [a_board, *b_boards]:
        ok, detail = evidence_ok(board, table[board])
        if not ok:
            return {"verdict": "NEEDS_CONFIRMATION", "reason": detail}

    a_eps = table[a_board]
    initial = case["harness"].get("initial_mapping") or {str(k): v for k, v in INITIAL.items()}
    initial = {int(k): int(v) for k, v in initial.items()}

    allowed = list(itertools.permutations([1, 2, 3, 4])) if "B" in movable else [(1, 2, 3, 4)]
    feasible = []
    for perm in allowed:
        mapping = {i + 1: perm[i] for i in range(4)}
        if any(mapping[c] != initial[c] for c in locked):
            continue
        ok, _ = pick_best(mapping, a_eps, b_boards, table)
        if ok:
            moved = sum(1 for c in mapping if mapping[c] != initial[c])
            feasible.append((moved, perm, mapping))

    if feasible:
        feasible.sort(key=lambda x: (x[0], x[1]))
        moved, perm, mapping = feasible[0]
        same = [m for m in feasible if m[0] == moved]
        lines = []
        for a_cav in sorted(mapping):
            b_cav = mapping[a_cav]
            lines.append(
                {
                    "wire": f"H01-W{a_cav}",
                    "a": f"{a_board}.J1-{a_cav}",
                    "a_net": a_eps[a_cav]["net"],
                    "b": f"{b_boards[0]}.J1-{b_cav}",
                    "b_net": table[b_boards[0]][b_cav]["net"],
                    "changed": mapping[a_cav] != initial[a_cav],
                }
            )
        return {
            "verdict": "PASS" if moved == 0 else "REPIN",
            "moved_terminals": moved,
            "mapping": {str(k): v for k, v in mapping.items()},
            "alternative_optima": len(same),
            "wires": lines,
            "evidence": [
                f"{w['a']} = {w['a_net']}  ← exports/{a_board}/export.json 焊盘网"
                for w in lines
            ],
        }

    # 无解：逐 cavity 找"所有要求版本都无兼容目标"的冲突针位
    conflicts = []
    for a_cav in sorted(a_eps):
        common = [
            j for j in range(1, 5)
            if all(compatible(a_eps[a_cav], table[b][j]) for b in b_boards)
        ]
        if not common:
            detail = "; ".join(
                f"{b} 需要 " + ",".join(
                    str(j) for j in range(1, 5) if compatible(a_eps[a_cav], table[b][j])
                ) for b in b_boards
            )
            conflicts.append(
                {
                    "cavity": a_cav,
                    "a_net": a_eps[a_cav]["net"],
                    "signal": a_eps[a_cav]["signal"],
                    "reason": f"两版要求的目标 cavity 集合无交集（{detail}）",
                }
            )
    return {
        "verdict": "UNSAT",
        "reason": "固定线序下不存在同时满足所有要求版本的映射",
        "conflicts": conflicts,
        "checked_permutations": len(allowed),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", help="只跑某个案例 id")
    args = ap.parse_args()

    table = load_endpoints()
    case_files = sorted(CASES_DIR.glob("case*.json"))
    if args.case:
        case_files = [p for p in case_files if p.stem == args.case]
    if not case_files:
        print("没有找到案例文件", file=sys.stderr)
        return 2

    results, failed = [], 0
    for path in case_files:
        case = json.loads(path.read_text(encoding="utf-8"))
        result = solve(case, table)
        expected = case.get("expected", {})
        verdict_ok = result["verdict"] == expected.get("verdict")
        moved_ok = result.get("moved_terminals") == expected.get("moved_terminals", result.get("moved_terminals"))
        passed = verdict_ok and moved_ok
        failed += 0 if passed else 1
        result.update(
            {
                "id": case["id"],
                "title": case["title"],
                "work_order": case["work_order"],
                "required_boards": case["required_boards"],
                "movable_ends": case.get("movable_ends", []),
                "locked_cavities": case.get("locked_cavities", []),
                "expected": expected,
                "match_expected": passed,
            }
        )
        results.append(result)

        print(f"===== {case['id']}  {case['title']}")
        print(f"  工单: {case['work_order']}")
        print(f"  结果: {result['verdict']}"
              + (f"  移动端子 {result['moved_terminals']} 个" if "moved_terminals" in result else ""))
        if result["verdict"] in ("PASS", "REPIN"):
            for w in result["wires"]:
                mark = "  ← 改" if w["changed"] else ""
                print(f"    {w['a']}({w['a_net']}) → {w['b']}({w['b_net']}){mark}")
        elif result["verdict"] == "UNSAT":
            print(f"  原因: {result['reason']}")
            for c in result["conflicts"]:
                print(f"    冲突针位 {c['cavity']}（{c['a_net']}/{c['signal']}）: {c['reason']}")
        print(f"  预期: {expected}  → {'一致' if passed else '不一致'}")
        print()

    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cases": results,
        "all_match_expected": failed == 0,
    }
    outdir = ROOT / "out" / "reports"
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "cases.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"CASES {'PASS' if failed == 0 else 'FAIL'} ({len(results) - failed}/{len(results)} 与预期一致) -> out/reports/cases.json")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
