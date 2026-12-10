# OptoChess UART A/B 受控 REPIN 案例

## 工单

OptoChess v2 的 3P UART（J1）接树莓派：A 版为 Pin1 F407_TX / Pin3 F407_RX；B 版故意把 Pin1、Pin3 对调。库存线束 H01 是 3P 直连线，只允许动目标端 B。要求用最小改针恢复正确串口交叉。

> 说明：A/B 是嘉立创 EDA CLI 的受控接反测试夹具，不是产品改版。本案例用于演示“真实工程 + 最小改针”，不冒充真实产品迭代。

## 证据

- A/B 均为嘉立创 EDA 专业版 `.eprj3`，`lceda-pro 4.1.126` 导出，1 页 / 5 器件，PCB 为纯原理图占位（0 器件）。
- A：J1 Pin1 `F407_TX`，Pin2 `GND`，Pin3 `F407_RX`。
- B：J1 Pin1 `F407_RX`，Pin2 `GND`，Pin3 `F407_TX`。
- `pi` 是 table-only 树莓派 3P UART 端；`continuity_tier=unmeasured`。

## 结果

```powershell
python -B -m harness diff-boards --workspace evidence/boards/optochess_uart_ab/workspace.json `
  --host pi --old-target a --new-target b `
  --host-conn J1 --old-target-conn J1 --new-target-conn J1 --harness H01 --json
```

实测：`verdict=REPIN`，动 2 针：

- `W1` B 端 1 → 3
- `W3` B 端 3 → 1

成本 200；`recheck_v2` 的 `dual=True`、`moves_verified=2`。改后线序只适配 B，不兼容旧 A，属预期的反插风险。

## 依赖

- `roles_opto_a.csv` 与 `roles_opto_b.csv` 必须按各自腔位的实际网络分别确认。角色表按 **cavity** 应用，不校验 `net_name`；如果 A/B 共用一个角色表，B 的 Pin1 会被错误标成 TX，导致假 PASS。
- UART 总线组统一为 `UART`；Pi 端 RX/TX 与 F407 端 TX/RX 交叉。

## 边界

- A/B 是受控测试夹具，不是产品改版；README 与展示页必须标注。
- `pi` 是 table-only，不是实物树莓派；未做实物通断。
- 只验证 J1 一个连接器。
