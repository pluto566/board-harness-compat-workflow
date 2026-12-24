# S3-PX4-FC V015→V016 布局改版 PASS 案例

## 工单

同一块 S3-PX4-FC 的 V015 基线与 V016 R2，J5 都是 4P RC UART 口。库存线束 H01 已配 V015；V016 只改了布局、丝印和测试点。要确认：**V016 是否需要退针。**

## 证据

- 两版都来自同一个 `S3-PX4-FC-V016-R2.epro2`：`PCB1` 为早期 V015，`FC_LAYOUT_V016_WIP` 为 V016 R2。
- 16 页 / 162 器件 / 2 块 PCB，`board-export/2`，`errors=[]`。
- J5 两版都是 `WAFER-SH1.0-4PWB`，4 个电气腔：`5V_BEC`、`GND_SYS`、`RC_RX_DEVICE`、`RC_TX_DEVICE`。
- `rc` 是 table-only 的 4P RC 接收机端，`continuity_tier=unmeasured`。

## 结果

```powershell
python -B -m harness diff-boards --workspace evidence/boards/s3_px4_fc_v016_r2/workspace_v015_v016.json `
  --host rc --old-target v015 --new-target v016 `
  --host-conn J1 --old-target-conn J5 --new-target-conn J5 --harness H01 --json
```

实测：`verdict=PASS`，`total_cavities=4`，`unchanged=4`，`modified=0`，两侧 `compatible=True`，`recheck_v2` 通过。

结论：V015→V016 不需要退针，旧线束直接沿用。

## 依赖

- `../rc_gnss_ports/catalog_sh4.json` 是 `WAFER-SH1.0-4PWB` 的 `user_declared` 条目，含 4 个电气腔 + 2 个 `mechanical_only` 固定焊盘。没有这两个机械焊盘，工具会把 6 个焊盘当成 6 腔，误报 `CIRCUIT_COUNT_MISMATCH`。
- `../rc_gnss_ports/roles_s3_j5.csv` 显式确认 5 V 源、GND、RC RX/TX；总线组统一为 `UART`。

## 边界

- 两版 J5 均为未命中内置 catalog 的 JLCEDA 封装，`geometry_verified=False`；PASS 是电气/网络层面的结论。
- 只验证 J5 这一个连接器，不代表 V015/V016 全板所有网络完全一致；全板网络比对见 `out/reports/` 的下载校验记录。
- 未做实物通断。
