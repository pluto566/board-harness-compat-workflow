# UART A/B/C 可复现案例

本记录对应 2026-12-04 的实际 CLI 操作。客户端和桥接版本均为 `4.1.123.e61f456f`，运行模式为 `HALF_OFFLINE`。

## 接口约定

| 主板连接器 | 针号 | F407 引脚 | 对端 Pi 3P |
|---|---|---|---|
| `J1` | 1 | `PB10 / JP2-26`，经 100 Ω | Pin 1 `RX` |
| `J1` | 2 | `GND` | Pin 2 `GND` |
| `J1` | 3 | `PB11 / JP2-27`，经 100 Ω | Pin 3 `TX` |

Pi 与主板的 3P 座均为 `1 RX / 2 GND / 3 TX` 和 `1 TX / 2 GND / 3 RX` 的交叉语义，使用直通线时物理针号为 `1↔1、2↔2、3↔3`。

## 案例文件

| 案例 | 工程 | 原始网表 | 预期 |
|---|---|---|---|
| A 正常 | `hardware/optochess-v2-uart-cases/case-A/optochess-v2.eprj3` | `case-A/uart-A.net`、`uart-A-reopened.net` | 网络和端点正确；重开前后一致 |
| B 接反 | `hardware/optochess-v2-uart-cases/case-B/optochess-v2.eprj3` | `uart-b.net` | 仅 `J1-1` 与 `J1-3` 对调 |
| C 修复 | `hardware/optochess-v2-uart-cases/optochess-v2.eprj3` | `uart-c.net` | 恢复 A 的全部端点 |

## A 的逐脚结果

| 网络 | 全部端点 |
|---|---|
| `F407_TX` | `J1-1 R1-2 D1-1` |
| `GND` | `J1-2 JP2-2 D1-3` |
| `F407_RX` | `J1-3 R2-2 D1-2` |
| `PB10_USART3_TX` | `JP2-26 R1-1` |
| `PB11_USART3_RX` | `JP2-27 R2-1` |

## B 的语义错误

B 的 `J1-1` 进入 `F407_RX`，`J1-3` 进入 `F407_TX`。原理图 ERC/DRC 仍可能通过，因为交换后仍是合法网络。必须用逐脚网表检查接口方向。

## 复跑方式

1. 关闭同 UUID 的现有工程窗口。
2. 打开案例工程：

```powershell
lceda-pro open --path "$PWD/hardware/optochess-v2-uart-cases/case-A/optochess-v2.eprj3" --headless true
```

3. 使用 `sessionId` 读取工程并导出 Protel2 网表，或在客户端检查 P1 UART 页面。
4. 运行离线回归：

```powershell
python -m unittest discover -s tests -v
```

原始 JavaScript 操作步骤和持久化次序保存在本仓库的历史开发脚本中。`save_drc_100.js` 只针对 PCB；UART 案例的 ERC 证据为仓库中的 `uart-b-schematic-drc.json` 和 `uart-c-schematic-drc.json`。

