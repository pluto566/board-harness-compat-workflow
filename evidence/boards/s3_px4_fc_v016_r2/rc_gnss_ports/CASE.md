# S3-PX4-FC RC/GNSS 多端口 host 案例

## 工单

S3-PX4-FC 的 J5 是 4P RC UART，J6 是 8P GNSS（UART + I2C + PPS）。要确认两件事：

1. J5 的 5 V / GND / RX / TX 能否与 4P RC 接收机直连？
2. J6 的 5 V / GND / UART / I2C / PPS 能否与 8P GNSS 模块直连？

## 证据

- S3 V016 为嘉立创 EDA 原生 `.eprj3` 导出，16 页 / 162 器件 / 2 块 PCB。
- J5：`5V_BEC`、`GND_SYS`、`RC_RX_DEVICE`、`RC_TX_DEVICE`。
- J6：`5V_BEC`、`GND_SYS`、`GNSS_RX_DEVICE`、`GNSS_TX_DEVICE`、`I2C_SDA`、`I2C_SCL`、`GNSS_PPS`、`GND_SYS`。
- RC/GNSS 端均为 table-only 模块针表，`continuity_tier=unmeasured`。

## 结果

```powershell
python -B -m harness matrix --workspace evidence/boards/s3_px4_fc_v016_r2/workspace_j5.json `
  --hosts s3 --targets rc --harnesses H01 --json
python -B -m harness matrix --workspace evidence/boards/s3_px4_fc_v016_r2/workspace_j6.json `
  --hosts s3 --targets gnss --harnesses H01 --json
```

两条都是 `PASS`，`s0_count=0`、`s1_count=0`；`matrix` 未单独输出双证书，独立复核以 `diff-boards`/`review` 路径为准。

## 依赖

- `catalog_sh4.json` / `catalog_sh8.json` 是 `WAFER-SH1.0-4PWB` / `8PWB` 的 `user_declared` 条目，必须包含 2 个 `mechanical_only` 固定焊盘，否则会把 6/10 个焊盘误当电气腔。
- J5/J6 的 UART 总线组统一为 `UART`，I2C 统一为 `I2C`；J6 的 PPS 用 `tx`（GNSS 输出）/`rx`（S3 输入），否则会报 `UNDRIVEN_INPUT_PAIR`。

## 边界

- 只验证 J5/J6 两个连接器，不代表 S3 全板；电源/地/信号角色来自显式 role table。
- RC/GNSS 端是 table-only，不是实物模块；未做实物通断。
- 连接器 `WAFER-SH1.0-*PWB` 未命中内置 catalog，`geometry_verified=False`。
