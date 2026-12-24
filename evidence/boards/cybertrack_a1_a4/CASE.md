# CyberTrack A1–A4 电池输入改版案例

## 工单

A1–A3 使用 2 针 5 V 电池线束 H01。A4 改为带 BMS 的 4S 电池包（满充 16.8 V），J8 换成有键的 JST VH。要回答两件事：

1. 旧 5 V 线束 H01 能否直接用到 A4？
2. 新的 4S 线束 H02 误插旧 A1–A3，会不会过压？

## 证据

- A1–A4 均为嘉立创 EDA 专业版原生 `.eprj3`，已用 `lceda-pro 4.1.126` 无头导出为 `board-export/2`。
- A1：6 页 / 119 器件 / 79 网络；A2：8 页 / 150 器件 / 116 网络；A3：9 页 / 169 器件 / 129 网络；A4：12 页 / 218 器件 / 158 网络。
- A1–A3 的 J8 均为 `KF128-5.0-2P` / `BAT_5V`（5 V）；A4 为 `B2P-VH` / `PACK_4S`（16.8 V）。
- `bat5v` / `bat4s` 是 table-only 电池线束端，仅用于建模；`continuity_tier=unmeasured`。

## 结果

`matrix` 实测（退出码 0）：

```
cells=16, s0_count=8, s1_count=1, PASS=7, UNSAT=9
```

| 电池端 | 目标板 | H01 | H02 |
| --- | --- | --- | --- |
| bat5v (5 V) | A1 / A2 / A3 | PASS | PASS |
| bat5v (5 V) | A4 (4S) | UNSAT / S0 | UNSAT / S0 |
| bat4s (16.8 V) | A1 / A2 / A3 | UNSAT / S0 | UNSAT / S0 |
| bat4s (16.8 V) | A4 | UNSAT / S1（3000 < 5220 mA） | PASS |

结论：A1–A3 只能配 5 V 线束，A4 只能配 4S 线束；旧 5 V 线束不能上 A4，4S 线束也不能插 A1–A3。`diff-boards` 对 A1→A4 的判定为 `UNSAT`，并由 `recheck_v2` 独立复核通过。

## 复现

```powershell
# 在仓库根目录
python -B -m harness workspace verify evidence/boards/cybertrack_a1_a4/workspace.json --json
python -B -m harness matrix --workspace evidence/boards/cybertrack_a1_a4/workspace.json `
  --hosts bat5v,bat4s --targets a1,a2,a3,a4 --harnesses H01,H02 --json
python -B -m harness diff-boards --workspace evidence/boards/cybertrack_a1_a4/workspace.json `
  --host bat5v --old-target a1 --new-target a4 `
  --host-conn J1 --old-target-conn J8 --new-target-conn J8 --harness H01 --json

python -B -m unittest discover -s tests -q
# 320 tests, OK（2026-12-10，43.9 s）
```

`diff-boards` 退出码 `3` 表示 `UNSAT`，不是执行失败。

## 边界

- A1–A3 的 `KF128-5.0-2P` 未命中内置 catalog，`geometry_verified=False`；A1–A3 共用同一份显式确认的 `roles_a1_j8.csv`（原 `roles_a2_a3_j8.csv` 与之字节相同，已去重）。
- A4 的 `B2P-VH` 命中 catalog，几何校验通过。
- `bat5v + H02 -> A1` 这一格电气判 PASS，但 H02 的 VH 壳体不能直接插 A1 的螺钉端子；由于 `KF128-5.0-2P` 和 table-only 端没有 catalog 规格，机械/键位检查在这条路径上不可用，PASS 只代表电气兼容。
- 未做实物通断与过压测试；`bat5v`/`bat4s` 是 table-only 模型，案例证据等级为 `mixed`。
