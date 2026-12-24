# 多版本板卡线束兼容审查工作流

[![CI](https://github.com/pluto566/board-harness-compat-workflow/actions/workflows/ci.yml/badge.svg)](https://github.com/pluto566/board-harness-compat-workflow/actions/workflows/ci.yml)

[打开交互展示站](https://pluto566.github.io/board-harness-compat-workflow/) · [对比三种接线方案](https://pluto566.github.io/board-harness-compat-workflow/#demo) · [展示站维护](docs/showcase.md)

`#嘉立创EDA AI生态热身赛`

AI 3 分钟就能改出一版新原理图和 PCB，板内 ERC/DRC 也能全绿，但工作台上的旧线束不会跟着自动变——新板插旧线束会不会烧板？必须退针时最少动哪几根，改完反插旧板安不安全？

本工具卡住**板外最后一厘米（Board-to-Harness）**，为 AI 硬件快速迭代提供确定性接口安全门卫（Hardware CI）：直接无头调用嘉立创 `lceda-pro` 从 `.eprj3`、`.epro2` 导出连接与焊盘几何，**外围建模与摘要交由 AI 客户端提速，短接、过压、载流与退针真值死守确定性求解与独立复核**。

| 图 1 · 改针前后的接线对比 | 图 2 · 现场退针与通断点检 |
| --- | --- |
| [![离线接线图和引脚证据](docs/img/showcase/wiring-viewer-diff-evidence.png)](docs/img/showcase/wiring-viewer-diff-evidence.png) | [![离线改针作业指导书](docs/img/showcase/rework-sop.png)](docs/img/showcase/rework-sop.png) |

## 3 分钟快速体验（零依赖、无需 API Key）

在仓库根目录运行。只需 **Python 3.12+**，两条命令都可以直接使用仓库自带的嘉立创导出结果。

**1. 生成离线审阅包**

```powershell
python -B -m harness report --case cases/case02_repin.json --out-dir out/quickstart
```

打开 `out/quickstart/wiring_viewer.html` 和 `out/quickstart/rework_sop.html`。这就是上图的案例，子板端 2、3 号端子需要对调。

**2. 启动零工单改版审查**

```powershell
python -B -m harness diff-epro2 --host exports/mainA --old exports/subB0 --new exports/subB1 --out-dir out/quickstart-diff
```

首次运行会生成 `out/quickstart-diff/workspace/roles_editor.html`，退出码 `4` 表示引脚角色待确认。逐脚核对后，按终端提示提交确认清单并生成改版审阅包。

同一工程版本续跑会复用已核对的导出。工程变更后会在输出目录的 `revisions/` 下生成新的角色确认页，按终端给出的路径继续。

有上一版已确认的 CSV 时，可加 `--inherit-old-roles 路径.csv` 继承仍适用的引脚角色。配置模型后可加 `--assist-llm` 批量拟定整板草案，未配置时自动使用规则。审查自己的工程时，可将三条输入路径换成 `.epro2` 或 `.eprj3` 文件，由本机嘉立创客户端导出。 [完整改版流程](docs/v2-architecture.md#62-命令统一以-python--b--m-harness-为前缀)

## 核心能力

### 嘉立创 CLI 改版审查与离线 SOP

从新旧板卡工程直接发起审查，支持嘉立创无头导出和 KiCad 导出文件。自动生成引脚角色表，支持跨版增量继承和整板 AI 草案。改版结果包含新旧板误插风险、零外链接线图和可打印的退针步骤。

### 纯标准库 MCP 接入

提供 **15 个工程工具**，覆盖工单审查、改版对比、角色确认和报告生成。支持为 **10 类 AI 客户端**生成配置，MCP 自检 **22/22** 通过。 [客户端接入指南](docs/agent-integration-guide.md) 配合 [SKILL.md](SKILL.md) 编排剧本，可作为上游 AI 画板工具的下游 Hardware CI 护栏，自动串联未知连接器起草反验与改板修复闭环。

### 确定性防烧内核与多厂商工单审计

求解和复核模块双向零导入。复核器独立校验改针后的电路安全、危害条目、处置层级、置换环与各阶段不可行根因，并通过 `proof_scope` 显式区分可行性、最优性与不可行证明边界；多目标矩阵与库存覆盖按主板、目标板、连接器与端别六元组规范化汇总，不受目标声明顺序影响。四层工单审计在 **5 家模型厂商、11 档型号、264 次同口径实测**中记录到 **危险放行 0 次**（`dangerous_release=0`）。 [模型评测汇总](docs/model-eval-summary.md)

## 典型案例与验证概览

三个案例共用库存四芯线束 H01，连接主板 A 和两版子板。表中结论来自嘉立创实际导出与独立认证。 [首轮验证记录](docs/2026-12-04-首轮验证.md)

| 案例 | 场景 | 独立认证结果 |
| --- | --- | --- |
| `case01_reuse` | 接子板 B0，禁止退针 | `PASS`，直接沿用 |
| `case02_repin` | 接子板 B1，只准动子板端，电源和地锁定 | `REPIN`，对调 2、3 号端子，共移动 2 个 |
| `case03_unsat` | 同一固定线序必须兼容 B0 和 B1 | `UNSAT`，2、3 号针位冲突 |

逐例运行以下命令。前两例退出 `0`，第三例返回 `UNSAT` 并退出 `3`。

```powershell
python -B -m harness review --case cases/case01_reuse.json --json
python -B -m harness review --case cases/case02_repin.json --json
python -B -m harness review --case cases/case03_unsat.json --json
```

### 嘉立创 EDA 工程案例

以下案例使用嘉立创 EDA 工程导出作为板卡侧证据，电池或外设对端按针表建模（`table_only`），证据等级为 `mixed`。表中结果用 `af03d49` 复跑核对，案例页与索引保留首轮记录。证据与复现入口见 [案例索引](evidence/boards/README.md)。

| 案例 | 场景 | 结果 |
| --- | --- | --- |
| [CyberTrack A1–A4](evidence/boards/cybertrack_a1_a4/CASE.md) | A1–A3 为 5 V，A4 改 4S 电池输入 | 16 格，8×S0、1×S1、3×S3（连接器系列或键位不匹配）、4×PASS |
| [S3 V015→V016](evidence/boards/s3_px4_fc_v016_r2/v015_v016_pass/CASE.md) | 只改布局/丝印/测试点 | `PASS`，0 改针 |
| [S3 RC/GNSS 多端口](evidence/boards/s3_px4_fc_v016_r2/rc_gnss_ports/CASE.md) | J5 4P RC UART、J6 8P GNSS | 两个 `PASS` |
| [OptoChess UART A/B](evidence/boards/optochess_uart_ab/CASE.md) | 原理图级受控接反测试夹具，PCB 为占位 | `REPIN`，动 2 针 |

| 验证项 | 结果 | 复核入口 |
| --- | --- | --- |
| 开源板卡 | 10 套工程、23 块板卡，22 块通过解析与追踪，1 块因原理图与 PCB 网名不一致被拦截 | [真实板卡验证报告](docs/real-board-validation.md) |
| V2 回归 | **548 项单测**（实测全通过，含不变量证明与属性测试），架构守卫 **5/5** | `python -B -m unittest discover -s tests -q` |
| 全链路基准 | 3 个 EDA 案例与 5 个合成场景，**8/8** 独立认证 | `python -B -m harness benchmark` |
| 针表对照 | **2,304 种组合**的判定、线序与动针数均一致 | [穷举测试](tests/test_solver_eda.py) |
| 模型发布门禁 | 11 档中 **8 档**通过全部门禁，错误通过和错误改针均为 0 | [评测明细](docs/model-eval-summary.md) |

## 已知限制与认知诚实

- **三项冻结案例**来自简化 PCB 示例工程，验证设计连通性。其余五套复杂场景是合成压力基准。
- **实物通断待测**。四组工程案例和三个冻结示例均为设计级验证。可在退针 SOP 填入实测阻值并导回回执。观察方向不明确时，工具会先追问，避免左右数反针脚。
- **搜索预算与最优性证明边界**：预算耗尽且尚无可行方案时返回 `NEEDS_CONFIRMATION`。无匹配对偶证书（`DualCertificate`）的 L2/L3/Y 方案由有界反例复核拦截虚假最优声明，通过后仍诚实标注 `proof_scope="feasible_only"`（`optimality_verified=None`），不宣称已独立证明全局最优。
- **Y 型线束与加线策略**：按分支求解并联合复核整束电路与载流安全；开启 `allow_add_wire` 时仍会先搜索现有库存改针见证，仅在无库存解时保守降级为 `NEEDS_CONFIRMATION`，不自动凭空合成 Y 型加线，跨分支全局最优性尚未证明。
- **独立不可行穷举上限**：`recheck` 的独立穷举核验上限为 **4,096** 组组合；超出上限或工单开启额外变更权限（加线、换壳、转接、新制）时，保留反例拦截与根因核验，但标注 `proof_scope="diagnostic_only"` 而非完全不可行证明。
- **同压独立电源轨**通过 `isolation_domain` 字段显式区分隔离域。

## 仓库结构与文档

| 路径 | 内容 |
| --- | --- |
| `harness/` | V2 证据处理、工单、求解与复核、离线报告和 MCP |
| `fixtures/`、`exports/`、`pintable/` | 样例工程、嘉立创原始导出和独立针表 |
| `cases/`、`evidence/` | 冻结工单、合成基准和可复查的开源板卡 |
| `tests/` | 自动回归与不变量证明测试（原 `eval/` 旧评测集已随架构瘦身清理） |

- [V2 架构与完整命令](docs/v2-architecture.md) · [怎样从导出文件追到线束端子](docs/v2-architecture.md#44-证据链怎么读)
- [Agent 使用说明](SKILL.md) · [历史里程碑与回放](docs/milestones-and-replay.md)

<details>
<summary>仓库外安装与本地快照</summary>

用 `python -m pip install --no-deps .` 安装 `harness` 和 `harness-mcp`，仓库外默认运行内置合成基准。全新克隆会跳过 1 项依赖本地归档导出的测试。

</details>

## 第三方与许可

本仓库原创代码和文档以 MIT 许可开源。示例工程使用 `easyeda/easyeda-eprj3-skill`（MIT）生成。JST 数据手册附图归原版权方所有。 [MIT 许可](LICENSE) · [JST 针号资料](docs/connector-jst-xh4.md)
