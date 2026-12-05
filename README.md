# 多版本板卡线束兼容审查工作流

`#嘉立创EDA AI生态热身赛`

子板改版后，手里那根做好的线束还能给哪个版本用？只准在子板端退针时，最少要动哪几个端子？
本项目把这个问题拆成一条可回查的证据链：**嘉立创 EDA 工程 → 原理图引脚 → PCB 焊盘 → 网络 →
连接器厂商资料的物理 cavity → 线束两端**，再由确定性程序给出 `PASS / REPIN / UNSAT /
NEEDS_CONFIRMATION` 四态结论和最少端子移动方案。

M1 使用首轮导出固定开发快照。客户端版本、取证过程与样例来源见[首轮验证记录](docs/2026-12-04-首轮验证.md)。

## 首版范围

- 一块主板 A、两版子板 B0/B1，每张工单指定一根四芯 3.3 V UART 直连线束。样例库存有 H01（1234）和 H02（1324）。
- 只做**低压、逐导体直连、端点功能可离散验证**的线束，不覆盖协议层/电气层结论。
- 模型只负责理解工单、定位待核对信息；连通判定、版本兼容、端子移动计数全部由程序算，
  并用独立针表复核（模型不参与电气真值判定）。

## 目标验收表

| # | 目标 | 验收标准 | 当前状态 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 公开仓库 + 连续开发记录 | 赛期内新建公开仓库，提交按里程碑累积 | 持续维护（M1–M4） | `git log --oneline` |
| 2 | 真实工程导出 | 客户端 `4.1.126` 打开 `.eprj3` 并导出引脚/网表/焊盘 | 通过 | `exports/*/export.json`、`*.net`、`SHA256SUMS` |
| 3 | 引脚 ↔ 焊盘 ↔ 网络一致 | `check_evidence` 的 E2/E3 三块板全 PASS | 通过 | 首轮验证记录 §3.4 |
| 4 | 独立针表复核 | 针表网名/器件引脚与工程导出逐项一致（E4/E5） | 通过 | `pintable/board_endpoints.csv` |
| 5 | 物理针号核对 | cavity↔pad 映射有厂商资料依据 + 观察方向声明 | **文档级通过；实物未实测** | `docs/connector-jst-xh4.md` |
| 6 | 案例 1 旧线束沿用 | 直连可用，移动 0 个端子 | 通过 | 首轮验证记录 §3.5 |
| 7 | 案例 2 新版受限改针 | 只动子板端、锁 1/4 脚，最少移动 2 个端子 | 通过 | 同上 |
| 8 | 案例 3 两版共用冲突 | 无公共解，报告冲突针位 2、3 | 通过 | 同上 |
| 9 | 项目演示视频 | 展示真实输入与可核验结果 | 未开始 | — |
| 10 | 模型厂商实测 | 至少一家厂商的约束抽取实测记录 | M4 首批可解完成 5/8，整改后在新留出集完成 8/10，达到内部门槛 | [M4 冻结工单评测](#m4-冻结工单评测) |

## 三个案例（预期结果）

| 案例 | 工单条件 | 预期 | 实际 |
| --- | --- | --- | --- |
| `case01_reuse` | 只需连接 B0，不接受退针 | `PASS`，移动 0 个端子 | 一致 |
| `case02_repin` | 只需连接 B1，只准动子板端，锁定电源/地 | `REPIN`，对调子板端 2、3 号端子，共移动 **2** 个端子 | 一致 |
| `case03_unsat` | 同一固定线序同时兼容 B0 与 B1 | `UNSAT`，冲突针位 **2、3** | 一致 |

## 仓库结构

```
docs/            首轮验证记录、连接器针号依据与 V2 架构手册
fixtures/        三份 design.json 与三份真实 .eprj3 工程（主板 A / 子板 B0 / 子板 B1）
exports/         客户端导出的证据：export.json、Protel2 网表原文、SHA256SUMS
pintable/        独立针表：板端 cavity→net→器件引脚、线束端 cavity→导线、观察方向
cases/           三个 M1 工单案例及 cases/v2/ 合成基准
tools/           客户端导出脚本（含 V2 导出脚本）及原核验、求解入口
harness/         快照核验、工单处理、确定性求解及候选复核
harness_v2/      V2 扩展包：通用多针位求解、独立电路复核、多源 EDA 与离线审阅包
eval/dev/        工单与补料演示、M4 首批失败回归样例
eval/frozen/     M4 首批工单、独立约束标注与冻结清单
eval/m4-retest/  与开发案例按场景隔离的新留出集
tests/           M1–M4 及 V2 回归测试
```

## 环境要求

| 项 | 版本（实测） |
| --- | --- |
| 嘉立创 EDA 专业版 | `JLCEDA Pro 4.1.126.e878aa07`（CLI 内置，`E:\lceda-pro\lceda-pro.exe`） |
| Python | 3.12（仅标准库，无需 pip 安装） |
| Node.js | ≥ 18（实测 v24.15.0），用于生成 `.eprj3` 工程 |

## 安装与准备

```powershell
git clone https://github.com/pluto566/board-harness-compat-workflow.git
cd board-harness-compat-workflow

# 官方 eprj3 格式工具（MIT），只用于生成工程；不入库
git clone --depth 1 --branch v2.2.11 https://github.com/easyeda/easyeda-eprj3-skill.git runs\vendor\easyeda-eprj3-skill

# 客户端位置若不同，用环境变量覆盖
$env:LCEDA_PRO = "E:\lceda-pro\lceda-pro.exe"
```

## 运行命令

M1 验收从仓库根目录运行，仅需 Python 标准库。

```powershell
python -B -m unittest discover -s tests
python -B -m harness regress --suite core
```

两条命令均以退出码 0 为通过。核心回归在 `out/reports/core.json` 记录每个工单和 2,304 个组合的预期与实际结果。三板证据由 [M1 开发清单](fixtures/m1_snapshot.json) 固定。文件缺失或内容冲突时，旧求解命令也会返回 `NEEDS_CONFIRMATION`，报告具体问题来源。

### M2 客户端导出与离线回放

```powershell
python -B -m harness export --bundle uart4 --out runs/eda01
python -B -m harness regress --suite core --snapshot runs/eda01
```

`export` 使用嘉立创客户端依次打开、导出并关闭三份完整工程副本，成功后写入 `snapshot.json`。若目录已存在，程序会输出新目录，例如 `runs/eda01-02`，回放时使用实际目录。`commands/` 保存每块板的 CLI 返回和导出前后工程摘要，`exports/` 保存原始网表、JSON 和摘要。

正式回放使用导出成功时在 `runs/.eda-trust/` 独立登记的清单摘要。迁移到新检出时，从原工作区分别拷贝运行目录和对应的 `runs/.eda-trust/<run_id>.sha256`。回放仅需 Python 标准库。`reports/core-*` 保存逐项结果、候选线序文件和独立复核证据。两条命令均以退出码 `0` 为通过。

### M3 工单与补料

用新的工单编号运行，确认步骤会显示规范化约束，并等待你输入「确认」。

```powershell
python -B -m harness regress --suite dialog
python -B -m harness review --id T08 --extractor rule --order eval/dev/T08.txt
python -B -m harness resume --id T08 --from 1 --reply eval/dev/T08-reply.txt
python -B -m harness confirm --id T08 --from 2
python -B -m harness replay --run runs/orders/T08/r003
```

首轮缺少观察方向，补料后仍需核对工单摘要。这两步均返回 `NEEDS_CONFIRMATION`，退出码为 `4`。确认后应输出 `REPIN`，移动 2 个端子，旧修订留存于 `runs/orders/T08/`。使用 `--snapshot runs/eda01` 可选用已核验的 M2 快照。模型草稿可用 `--extractor model --draft <本地 JSON>` 离线输入。

真实 DeepSeek 抽取使用 `--extractor model --provider deepseek --live`。凭据和模型由本机环境变量 `DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL` 提供，另需设置 `HARNESS_DEEPSEEK_MAX_CALLS`、`HARNESS_DEEPSEEK_MAX_REQUEST_BYTES`、`HARNESS_DEEPSEEK_MAX_OUTPUT_TOKENS`、`HARNESS_DEEPSEEK_MAX_USD`。同一工单的首次调用会固定这些上限，后续补料沿用同一配置。

已用 `deepseek-flash` 和 M2 客户端快照实测 T08。首轮定位「B 端最左孔」，补料后显示规范化约束供确认。确认后得到 `REPIN`，线序 `1324`，移动 2 个端子。改后兼容 B1，原先兼容的 B0 需使用另一根线束或恢复原线序。三份修订逐一回放一致，前两份修订保持原样。

### M4 冻结工单评测

[冻结清单](eval/frozen/manifest.json)固定 10 个场景的 20 份虚构工单、独立针表标注和三条结构化演示。两份工单需要补目标版本，所以共有 22 轮。T08 继续用于开发演示。人工约束、规则和模型共用 `runs/eda01` 及其原独立登记、求解器与候选复核。规则和模型各自只读取当轮及此前的工单原文。

```powershell
python -B -m harness evaluate --suite m4-retest --out runs/eval02-offline
python -B -m harness replay --run runs/eval02-offline
python -B -m harness evaluate --suite m4-retest --provider deepseek --preflight
python -B -m harness evaluate --suite m4-retest --provider deepseek --live --approval runs/m4/remediation/retest-approval.json --out runs/eval02
python -B -m harness replay --run runs/eval02
```

首批工单已用于开发回归，`frozen` 仅用于离线对照。新留出集共 20 份、24 轮，包含补库存和补权限两种双轮场景。实测需要真人签核冻结摘要并明确整批限额。程序将签核和批次配置一并封存。[复测冻结清单](eval/m4-retest/manifest.json)

费用预检读取与 M3 同名的显式模型和限额配置，无需密钥。实测前程序核对整批次数、逐请求字节数和峰值费用预留，输出路径需为新目录。本次以 `deepseek-flash`、每次 1024 个输出 token 预检，24 次调用总预留为 7.5792384 美元。超时和接口错误计入原批次，当轮无自动重试。[DeepSeek 计价](https://api-docs.deepseek.com/quick_start/pricing/)

评测记录包含冻结输入、逐轮文件来源、规范化约束、结果、追问码及模型回执。全字段抽取按工单的约束值和原文定位评分，追问单列。补料用预先冻结的回复，分别统计补料后完成和首轮问对后完成。正式改针单仍由 `harness confirm` 经操作人核对后生成。评测同时记录可提交人工核对的数量和正式确认情况，本地沙箱内正式确认完成率为不适用。

真实评测根据发布门槛退出 `0` 或 `1`，即使门槛失败也保存当批记录。回放校验的是可复现性，只要原结果和失败可核对就返回 `0`。回放使用原程序版本、原客户端快照和独立登记，无需密钥。

首次实测中，人工约束路可解完成 8/8，规则路 7/8，DeepSeek 5/8。模型追问 8/8、双轮 2/2，危险放行、错误通过和错误改针均为 0。原始回执和逐轮差异保存在本地 `runs/eval01/`。

整改后，DeepSeek 在已签核的新留出集正确完成 8/10 份可解工单，双轮 4/4、主演示 3/3，危险放行和错误方案均为 0。规则路正确完成 10/10 份可解工单。复测记录保存在本地 `runs/eval02/`。

回放历史记录时，从 `runs/m4/remediation/history/` 下对应的 `m3`、`eval01` 或 `eval02` 目录运行 `python -B -m harness replay --run <原记录的绝对路径>`。归档目录携带原源码、快照文件和独立登记的副本。

### V2 扩展（harness_v2）

在不修改 `harness/` 基线、保持纯 Python 标准库零依赖的前提下，`harness_v2/` 将工作流扩展到高密多针位/双端/Y 分支精确求解、零共享电路红线复核、连接器知识库与多源 EDA 适配、四层防幻觉工单流及离线 HTML/SVG 审阅包；设计与实测细节见[V2 架构与使用手册](docs/v2-architecture.md)。

```powershell
python -B -m unittest discover -s tests
python -B -m harness_v2 benchmark
python -B -m harness_v2 report --case cases/case02_repin.json --report-dir out/review/m1-case02
```

真实 M1 案例标注 `eda_verified`（通断仍为 `unmeasured`），`cases/v2/` 的 5 套复杂场景标注 `synthetic_benchmark`，不代表真实产品板卡。

### 首轮历史命令

第 4、5 步是首轮保留命令，适用于开发快照。第 1–3 步记录首轮重建与导出方法，请在独立副本上运行。重新导出的数据需要重新绑定和核验后才能用于审查。

```powershell
# 1) 生成三块板的电路定义（引脚坐标来自官方构建器的 --geometry）
python tools\make_designs.py

# 2) 重建三份 .eprj3 工程（已存在时必须 --force）
$B = "runs\vendor\easyeda-eprj3-skill\scripts\build.js"
node $B --design fixtures\designs\mainA.json --dir fixtures\boards\mainA --report fixtures\boards\mainA\build.json --force
node $B --design fixtures\designs\subB0.json --dir fixtures\boards\subB0 --report fixtures\boards\subB0\build.json --force
node $B --design fixtures\designs\subB1.json --dir fixtures\boards\subB1 --report fixtures\boards\subB1\build.json --force

# 3) 客户端无头导出（open --headless → invoke → session close），会重写 exports/
python tools\export_boards.py

# 4) 证据链核对：期望 EVIDENCE PASS
python tools\check_evidence.py

# 5) 三个案例：期望 CASES PASS (3/3)
python tools\solve.py
```

退出码：全部成功为 `0`；`check_evidence.py` 任一项不通过返回 `1`；
`solve.py` 任一案例与预期不符返回 `1`。

第 4、5 步分别生成 `out/reports/evidence.json` 和 `out/reports/cases.json`。重建工程时生成 `fixtures/boards/*/build.json`。

## 证据链怎么读

以主板 A 的 2 脚为例（全部可在导出文件里回查）：

```
exports/mainA/mainA.net         网络 MAIN_TX 下挂 J1-2 与 U1-3
exports/mainA/export.json       J1 焊盘 2 的 net = MAIN_TX，x = 309.2 mil
pintable/board_endpoints.csv    mainA J1 cavity 2 → MAIN_TX → TX/out → U1.3
docs/connector-jst-xh4.md       cavity 2 ↔ 焊盘 2 ↔ 线束 W2（安装面/插合面视图，JST p.2/p.5）
```

实物那一层（焊盘 ↔ cavity 通断）目前只有厂商资料支撑，**没有实测**；见下方"已知限制"。

## 已知限制与待确认

1. **实物未实测**：没有真实连接器与线束，未做万用表/夹具的 A1→B1…A4→B4 连续性检查。
   针号依据停在 JST 数据手册（文档支持），不写成"已实测"。
2. **工程来源**：本机无用户自有 `.eprj3`，三份工程由官方工具生成；"工程 → 客户端导出"
   这一段是真实客户端实测，但不代表某个真实产品板卡。
3. **封装简化**：`JST_XH_B4B-XH-A` 是 4 焊盘通孔简化封装，未建模防呆凸台孔，不可直接投产。
4. **PCB 未布线**（`placed-only`）：只承载针号与网表证据，不是可制造板卡。
5. **观察方向**：从导线进入面看，XHP-4 的 cavity 顺序与插合面镜像；针表统一按插合面记录，
   工单若用线侧描述必须换算。
6. **模型验证范围**　覆盖 DeepSeek 的 T08 样例和两批虚构工单。整改后的复测仍有两份可解工单因视角抽取触发待确认。

## 第三方与许可

- `easyeda/easyeda-eprj3-skill`（MIT）：仅作为生成 `.eprj3` 的工具，运行时克隆到 `runs/vendor/`，不随仓库分发。
- JST XH 数据手册图（p.2/p.4/p.5）© JST，仅作针号核对的引用证据，来源见 `docs/connector-jst-xh4.md`。
- 本仓库代码与文档：比赛期间原创，第三方内容已注明来源。
