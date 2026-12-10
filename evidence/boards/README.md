# 真实板卡案例索引

本目录只放可公开的来源、导出、许可与可复现工作区。除特别说明外，`mixed` 表示真实板卡端为 `eda_verified`，对端为 `table_only`；`continuity_tier=unmeasured` 表示未做实物通断。

四案例暴露的问题与修复建议见 [四案例问题复盘](../../docs/2026-12-10-四案例问题复盘.md)。

| 目录 | 上游 / 许可 | 能力 | 结论 | 入口 |
| --- | --- | --- | --- | --- |
| `simplefoc_shield_v4/` | Arduino-SimpleFOCShield v4.1 / MIT | 真实 host + table-only Qwiic 目标 | PASS / REPIN / UNSAT | `workspace.json` |
| `s3_px4_fc_v016_r2/` | hx23840/S3-PX4-FC / CERN-OHL-P-2.0 | `.epro2` 无头导出、双 PCB、SH1.0 连接器 | 导出证据 | `export/` |
| `cybertrack_a1_a4/` | miclle/cybertrack / Apache-2.0 | A1–A4 四版矩阵、J8 5V→4S | 16 格：8×S0、1×S1、7×PASS | [CASE.md](cybertrack_a1_a4/CASE.md) |
| `s3_v015_v016_pass/` | hx23840/S3-PX4-FC / CERN-OHL-P-2.0 | V015→V016 布局改版 | `PASS`，0 改针 | [CASE.md](s3_v015_v016_pass/CASE.md) |
| `s3_rc_gnss_ports/` | hx23840/S3-PX4-FC / CERN-OHL-P-2.0 | S3 J5 RC 4P + J6 GNSS 8P 多端口 host | 两个 `PASS` | [CASE.md](s3_rc_gnss_ports/CASE.md) |
| `optochess_uart_ab/` | linbing-wolf/optochess-v2 / MIT | UART A/B 受控接反 | `REPIN`，动 2 针 | [CASE.md](optochess_uart_ab/CASE.md) |

## 复现入口

```powershell
# CyberTrack 四版矩阵
python -B -m harness matrix --workspace evidence/boards/cybertrack_a1_a4/workspace.json `
  --hosts bat5v,bat4s --targets a1,a2,a3,a4 --harnesses H01,H02 --json

# S3 V015→V016 PASS
python -B -m harness diff-boards --workspace evidence/boards/s3_v015_v016_pass/workspace.json `
  --host rc --old-target v015 --new-target v016 `
  --host-conn J1 --old-target-conn J5 --new-target-conn J5 --harness H01 --json

# S3 RC / GNSS
python -B -m harness matrix --workspace evidence/boards/s3_rc_gnss_ports/workspace_j5.json `
  --hosts s3 --targets rc --harnesses H01 --json
python -B -m harness matrix --workspace evidence/boards/s3_rc_gnss_ports/workspace_j6.json `
  --hosts s3 --targets gnss --harnesses H01 --json

# OptoChess UART A/B
python -B -m harness diff-boards --workspace evidence/boards/optochess_uart_ab/workspace.json `
  --host pi --old-target a --new-target b `
  --host-conn J1 --old-target-conn J1 --new-target-conn J1 --harness H01 --json
```

`diff-boards` 退出码 `3` 表示 `UNSAT`；`REPIN`/`PASS` 退出码为 `0`。

## 共同边界

- 每个目录都有 `PROVENANCE.md` 与 `SHA256SUMS`；先核对哈希再复现。
- 四套新增案例均为 `mixed`，电池/外设/树莓派端是 table-only，不是实物。
- `catalog_sh*.json` 与 `KF128`/`B4B-XH-A-G` 等未命中内置 catalog 的条目，属于 `user_declared` 或显式 role table，不能当成已认证 catalog。
- 没有实物通断、载流或过压回执；不要把这些结论写成“实物已验证”。
