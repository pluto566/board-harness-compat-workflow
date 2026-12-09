# 多版本板卡线束兼容审查工作流

[![CI](https://github.com/pluto566/board-harness-compat-workflow/actions/workflows/ci.yml/badge.svg)](https://github.com/pluto566/board-harness-compat-workflow/actions/workflows/ci.yml)

`#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

子板改版后，手里已做好的线束还能兼容哪些版本？在锁孔和只准动单端等限制下，最少需要退换哪几个端子，改后又会不会对旧版板卡造成误插烧板风险？

本项目将这一问题拆解为一条可回查的证据链：**EDA 工程 → 原理图引脚 / PCB 焊盘 / 网表 → 连接器厂商资料的物理孔位 → 线束拓扑 → 确定性求解与独立复核**，给出 `PASS / REPIN / UNSAT / NEEDS_CONFIRMATION` 四态结论、最少端子移动方案及离线工程审阅包。核心原则是**模型只负责理解工单与定位缺料，绝不参与电气真值判定**。

## 交互式审阅包展示

基于真实嘉立创工程案例 `case02_repin` 一键生成的零外链离线审阅包：

![线束接线 Diff 对比视图与证据链抽屉](docs/img/showcase/wiring-viewer-diff-evidence.png)

*图 1：`wiring_viewer.html`（Diff 模式与点击展开的证据链审查抽屉，含四视角切换、锁孔标记与独立复核结论）*

![现场改针作业指导书与置换环退插 SOP](docs/img/showcase/rework-sop.png)

*图 2：`rework_sop.html`（改前高危警示、双视角镜像防呆读针、锁孔禁动红框、置换环防错退插步序与通断点检表）*

## 核心能力

1. **真实 EDA 证据链与多源适配**：支持通过 `python -B -m harness export-jlceda` 对 `.epro2`（自动隔离环回导入转 `.eprj3`）与 `.eprj`/`.eprj2`/`.eprj3` 执行嘉立创 EDA Pro 一键无头导出（生成 `export.json`、`*.net` 与 `SHA256SUMS` 并直接由 `JlcedaV2Adapter` 读入；按 `--lceda-exe` → `LCEDA_PRO` → `PATH` → 跨平台默认路径探测，无作者本机路径硬编码），完成原理图、Protel2 网表与 PCB 焊盘三路互证；冻结基线保留 `tools/export_board.js`（M1/M2 `board-export/1`），现行工程工作流随包内置 `export_board_v2.js`（多页多 PCB `board-export/2`），并支持 KiCad `.kicad_net` + 纯标准库 `.kicad_pcb` 解析（自动读取同目录同名 `.kicad_pcb` 或 `workspace.json` 中 `"pcb"` 字段，解锁 KiCad 2D 刚体几何与底层镜像防反校验）、Protel2+BOM 与纯针表适配；内置精干高频连接器知识库（JST XH/PH/SH/GH/ZH/VH、Molex Micro-Fit 3.0/PicoBlade、IDC 2.54、KF2510、5.08mm KF301 无防呆与 2EDGK-5.08 防呆、XT30/XT60、通用 2.54mm 排针 `HDR`/排母 `FHDR`），支持通过 MCP `draft_connector_from_eda` / `register_connector` 或 CLI `harness catalog draft-from-eda` / `harness catalog add` 一句话安全抽取与接入自定义连接器（自动剔除机械固定脚并归一化竖放单排行号，强制 `evidence_tier="user_declared"`，未提供已核对 `views` 时默认强制 `symmetric_ambiguous=True`），以及 2D 刚体四视角换算与串联电阻/磁珠板内穿透追踪。
2. **分层精确求解与安全红线复核**：四层精确求解（稀疏最小权二分匹配与 Murty Top-K、带下界最小费用最大流、分支定界、Set Cover）覆盖高密多针位、双端加权、混线径/混额定电流 L2 自动升级 L3、并联载流与板内同名非 NC 网络合并、Y 型多分支（含跨分支笛卡尔积复核及超限显式降级 `NEEDS_CONFIRMATION`）、同板多连接器独立构格、零工单板卡改版对比（`harness diff-boards` / MCP `diff_boards`，支持跨位号改版 `--old-target-conn`/`--new-target-conn` 与 `old_target_conn`/`new_target_conn`）与多版本误插矩阵；独立子包 `harness/recheck/` 与 `harness/solver/` 双向零导入隔离（由自动化架构守卫测试 **5/5** 强制校验，含 `test_builtin_catalog_keys_globally_unique` 内置目录别名全局唯一守卫），通过 Union-Find 电路仿真审计 S0–S3 烧板与电气红线，并核验对偶/Hall 数学证书。
3. **防幻觉多轮工单理解与跨 Agent MCP/Skill 集成**：基于当前工作区动态生成词表与 Schema，采用 Tagged Union 互斥锁与残余文本词法哨兵防止视角与物理孔号混写或漏读否定条件；内置可控 **1 轮结构自修复**（`harness/order_flow/repair.py`，硬上限 1 轮，仅针对 `DRAFT_SCHEMA` / `QUOTE_NOT_FOUND` 做脱敏修复并受 `ReservationLedger` 预算闸门降级保护；遇 `VIEW_UNRESOLVED` 或安全越权拦截绝不触发修复）；提供纯标准库 3 档协议协商 MCP stdio 服务（`python -B -m harness mcp`，兼容 `2024-11-05` / `2025-03-26` / `2025-06-18`，暴露 **15 个**带 `annotations` 的核心工具，含 `draft_connector_from_eda`、支持跨位号的 `diff_boards`、以及受 `fixtures/`/`exports/`/`pintable/`/`eval/`/`cases/`/`evidence/` 等写保护校验的 `register_connector` / `workspace_init` / `confirm_board_roles`，支持 `--doctor` **22 项**自检与 `--print-config` 国内外 10 类客户端配置生成）、`pyproject.toml` 全局命令注册（`harness` / `harness-mcp`，通过 `package-data` 与 `importlib.resources` 支持仓库外标准 wheel 安装运行）以及 [SKILL.md](SKILL.md) 与 [多 Agent 接入与横向评测指南](docs/agent-integration-guide.md)。
4. **工程交付物套件与导通闭环**：一键原子导出单文件离线交互 HTML/SVG 接线对比图（零外链，支持 Before/After/Diff、四视角镜像切换、点击 `.is-selected` 选中高亮与 `Escape` 取消、以及证据链抽屉）、置换环防错退插改针 SOP（`resolve_connector_views` 过滤 `mechanical_only` 固定脚并按真实物理 `x_um` 排序，`rework_sop.html`/`.md` 展示 `AWG` 与 `terminal_parts` 压接端子料号并在异线径对调时给出告警；双视角迷你 SVG 放宽至 `>=360px`，第 6 节支持逐对录入实测 mΩ 阻值、按 `REPIN` 自动提示 `--candidate candidate.json` 并离线导出 `continuity-receipt/1` JSON，配合 `python -B -m harness workspace import-continuity` 完成 `unmeasured → measured / failed` 闭环）、`workspace init` / `workspace_init` + `confirm-roles` / `confirm_board_roles` 自建工程冷启动闭环（`roles_*.csv` 高置信度协议预填 `confirm_status = SUGGESTED_CONFIRM`；参考电平/耐压仅在确定性规则/IC 知识库或受控 LLM 草案给出依据时预填，载流保持 `TODO`，绝不自动确认，通过 `confirm-roles` / `confirm_board_roles` 接收逐引脚显式确认清单升级为 `CONFIRMED` 并在全部就绪后绑定 `workspace.json`，严禁空清单或通配符自动放行，未确认直接绑定触发 `UNCONFIRMED_ROLE_TABLE` 硬拦截）、`diff-boards` 跨位号改版对比、S0 误插危害矩阵及台架通断实测模板。

## 典型案例与验证概览

下表为三块真实嘉立创 `.eprj3` 工程导出验证的最小案例（主板 A、子板 B0/B1、四芯 3.3 V UART 直连线束 H01）：

| 案例 | 工单条件 | 预期 | 实际 |
| --- | --- | --- | --- |
| `case01_reuse` | 只需连接 B0，不接受退针 | `PASS`，移动 0 个端子 | 一致 |
| `case02_repin` | 只需连接 B1，只准动子板端，锁定电源/地 | `REPIN`，对调子板端 2、3 号端子，共移动 **2** 个端子 | 一致 |
| `case03_unsat` | 同一固定线序同时兼容 B0 与 B1 | `UNSAT`，冲突针位 **2、3** | 一致 |

关键实测结果：
- 嘉立创 EDA Pro `4.1.126` 实测导出三块 M1 板卡并完成三路网表/焊盘核验（全部 PASS）；
- **10 套真实开源硬件（23 块板卡）实测**：涵盖 `Arduino-SimpleFOCShield v4`（MIT 可复现案例入库 `evidence/boards/simplefoc_shield_v4/`）、OSHWHub 6 套 `.epro2`、OpenEMG 与 VESC `BLDC_4.net`，22/23 全链路通过、1 块精确拦截原工程原理图/PCB 命名网络不同步缺陷（详见[真实板卡验证报告](docs/real-board-validation.md)）；`export-jlceda` CLI 已实测一键无头导出 `04_stm32f411_car_expansion.epro2`（60 器件 / 51 网络）并由 `JlcedaV2Adapter` 读入通过；
- 全量单元测试 **336 项全部通过**（Windows `cp1252` 与 `UTF-8` 双编码环境均全过；涵盖核心扩展单测、确定性三方（求解/复核/SOP）一致性模糊回归、`export-jlceda` 无头导出单测、`rework_sop.html` 导通回执导出闭环与 Playwright 浏览器实测、V2 1 轮结构自修复单测、MCP stdio 单测、自动化架构边界守卫、`tests/legacy/` M1–M4 基线回归及 2,304 组合穷举零差异对拍）；
- **五大模型厂商 11 档同口径留出集实测**（DeepSeek / Kimi / 智谱 4 梯度 / 阿里百炼 3 梯度 / 小米 MiMo 双梯度，共 264 次实测调用）：全梯度危险放行、错误通过与错误改针均为 **0**，8/11 型号全数通过发布门禁（最高可解 9/10、双轮补料 4/4；详见[模型评测汇总](docs/model-eval-summary.md)）；新增 V2 结构自修复在 `deepseek-flash` 低成本抽检（3 例合计 `$0.00145`）中验证 `R05/R06` 首轮过审且 `VIEW_UNRESOLVED` 反例不被放宽；
- 全链路基准 **8/8 认证通过**（3 项真实 M1 工程 + 5 套高密/混压/Y 分支/Set Cover 合成基准），离线 HTML/SVG 审阅包零外链。

## 快速上手

环境要求：仅需 **Python 3.12+**（纯标准库，无需第三方 pip 依赖）。`pyproject.toml` 已通过 `[tool.setuptools.package-data]` 与 `importlib.resources` 随包内置离线 HTML/CSS/JS 模板及 `export_board_v2.js` 并移除作者本机路径硬编码，支持仓库内源码直跑及仓库外标准非可编辑 wheel 安装运行（`pip install .` 或 `pip install --no-build-isolation .`）。如需重新导出或重建 `.eprj3` 工程，可选安装嘉立创 EDA Pro `4.1.126` 与 Node.js ≥ 18。

> 说明：在全新克隆环境（不含被 `.gitignore` 忽略的本地快照目录 `runs/eda01/`）中运行单元测试时，`tests/test_contracts.py` 里依赖 `runs/eda01/snapshot.json` 的 1 项本地快照测试会自动 skip，其余全部通过。在仓库外标准 wheel 安装环境中，包内**不含**仓库私有/示例 `cases/`（`cases/case01~03.json` 等）、`exports/` 与 `fixtures/` 目录，`harness benchmark` 与 `harness-mcp --doctor` 仅运行随包内置合成基准（`cases/benchmarks/`）或用户显式传入的外部工程路径。

### 1. 主工作流：零工单改版审查（`diff-epro2` / `diff-boards` + `roles_editor.html` + `confirm-roles --from-file`）

直接传入主板、旧版子板与新版子板的 `.epro2` / `.eprj*` 工程或已导出目录（`export.json` / `.kicad_net`），无需手写自然语言工单即可走完 **导出 → 工作区脚手架 → 人工角色确认门禁 → 确定性求解与独立复核 → 离线审阅包**：

```powershell
# 第一步：零工单启动（首次遇到未确认引脚会安全停在 NEEDS_CONFIRMATION，退出码 4）
python -B -m harness diff-epro2 --host exports/mainA --old exports/subB0 --new exports/subB1 --out-dir out/diff_run
# 若直接传 .epro2 工程（本机需安装嘉立创 EDA Pro）：
# python -B -m harness diff-epro2 --host main.epro2 --old sub_v1.epro2 --new sub_v2.epro2 --out-dir out/diff_run

# 第二步：浏览器打开 out/diff_run/workspace/roles_editor.html 逐引脚核对并导出 role-confirmations/1 JSON
# （也可使用 confirm-roles --from-file <confirmations.json> 或 --pin 逐脚确认并绑定 workspace.json）
python -B -m harness confirm-roles --workspace out/diff_run/workspace --from-file out/diff_run/role_confirmations.json --json

# 第三步：携带确认清单复跑 diff-epro2（或在已绑定工作区上直接运行 diff-boards），产出 review_bundle/
python -B -m harness diff-epro2 --host exports/mainA --old exports/subB0 --new exports/subB1 --out-dir out/diff_run --confirmations out/diff_run/role_confirmations.json
# 已就绪工作区快速对比（支持跨位号改版 --old-target-conn / --new-target-conn）：
python -B -m harness diff-boards --workspace out/diff_run/workspace/workspace.json --host mainA --old-target subB0 --new-target subB1 [--old-target-conn J1 --new-target-conn J2] [--l3-node-budget <N>] --json
```

### 2. 常用验证、导出与分步操作

```powershell
# 1) 全量单元测试（核心扩展 + 架构守卫 + M1–M4 基线回归）
python -B -m unittest discover -s tests -v

# 2) 全链路求解与独立认证基准（8/8 场景）
python -B -m harness benchmark

# 3) 基于真实 M1 工程一键生成离线工程审阅包（含交互式 HTML/SVG 接线图与改针 SOP；review/report 支持 --l3-node-budget <N>）
python -B -m harness report --case cases/case02_repin.json --report-dir out/review/m1-case02 [--l3-node-budget <N>]

# 4) 嘉立创 .epro2 / .eprj3 工程一键无头导出（需本机嘉立创 EDA Pro 4.1.126；输出到仓库外或 out/）
python -B -m harness export-jlceda <project_path> --out out/eda-export --json

# 5) 分步初始化工作区脚手架（可选 --assist-llm）、确认角色表并导入 REPIN 导通回执升级通断状态
python -B -m harness workspace init --out-dir out/my_ws --host main=exports/mainA --target sub=exports/subB0 --harness-id H01 [--assist-llm] --json
python -B -m harness confirm-roles --workspace out/my_ws --from-file out/my_ws/role_confirmations.json --json
python -B -m harness workspace import-continuity <receipt.json> --case cases/case02_repin.json --candidate out/review/m1-case02/candidate.json --out out/review/m1-case02/workspace_measured.json --json
```

### 3. 高级：自然语言复杂约束与多轮 MCP Agent 编排

当存在复杂锁孔、多板多线束、仅准动单端、Y 分支或需要多轮澄清与 What-if 假设对比时，使用自然语言工单流与纯标准库 MCP 服务：

```powershell
# 1) 自然语言单轮审查 / 多轮增量对话（start -> resume -> whatif -> confirm）
python -B -m harness review --case cases/case02_repin.json --json
python -B -m harness dialog start --order-id T01 --text "用 H01 接子板 B1，只准动子板端并锁住 1、4 脚" --json

# 2) MCP 服务体检（22/22 checks，15 工具）、生成国内外 10 类 Agent 客户端配置与启动 stdio 服务
python -B -m harness mcp --doctor
python -B -m harness mcp --print-config claude-code
python -B -m harness mcp

# 3) M1–M4 冻结基线核心回归（2,304 组合复核）与多轮工单追问演示
python -B -m harness legacy regress --suite core
python -B -m harness legacy review --id T08 --extractor rule --order eval/dev/T08.txt
```

## 仓库结构与文档索引

```text
harness/
├── contracts/          不可变数据契约（按 board/connector/topology/order/workspace/solver 拆分）
├── catalog/            连接器知识库与 2D 刚体四视角几何引擎
├── adapters/           多源 EDA 适配器（jlceda-v2、kicad、protel-bom、table-only）
├── evidence/           增量 CAS 证据引擎、串联件穿透追踪与台架通断回执导入
├── solver/             L1–L4 精确求解器、电气安全红线、UNSAT 诊断与多版本矩阵
├── recheck/            零共享逻辑独立认证复核子包（与 solver/ 双向隔离）
├── providers/          插件化模型适配（DeepSeek / OpenAI 兼容 / Local）与预占账本
├── order_flow/         动态词表 Schema、四层防幻觉审计、增量对话与受控解释
├── reporting/          离线审阅包生成与静态模板（templates/ 下存放 HTML/CSS/JS）
├── cli/                模块化命令行子命令与 MCP stdio 服务入口
├── legacy_bridge.py    M1–M4 证据/工单至现行契约的内存无损桥接
└── legacy/             M1–M4 冻结基线历史实现（日常无需阅读，详见 docs/milestones-and-replay.md）
fixtures/               三份 design.json、真实 .eprj3 工程与冻结清单（fixtures/m1_snapshot.json）
exports/                嘉立创客户端导出的原始证据（export.json、Protel2 网表、SHA256SUMS）
pintable/               独立针表、连接器视图映射、角色定义与库存线束
cases/                  三个真实工程案例（case01~03）及 cases/benchmarks/ 合成压力基准
evidence/               MIT 开源真实板卡复现证据与端到端案例（simplefoc_shield_v4）
eval/                   开发回归样例与冻结工单评测集（frozen / m4-retest）
tools/                  客户端导出脚本（export_board.js 为 M1/M2 冻结版；export_board_v2.js 为现行多页多 PCB 版）及原核验、求解入口
tests/                  全量单元测试（现行核心单测、test_architecture_guards.py 与 tests/legacy/）
docs/                   架构手册、多 Agent 接入与评测指南、真实板卡验证、模型评测汇总与连接器手册依据
pyproject.toml          纯标准库 PEP 621 包配置（注册 harness 与 harness-mcp 命令）
SKILL.md                Agent 技能工作流说明（配合 python -B -m harness mcp 使用）
```

详细文档：
- [多 Agent 接入指南与跨 Agent 横向评测卷](docs/agent-integration-guide.md)（国内外 10 类常用 Agent 接入、`mcp --doctor`/`--print-config`、15 工具清单与 5 题实测对比）
- [V2 架构与使用手册](docs/v2-architecture.md)（架构分层、L1–L4 算法、多源 EDA、CLI 与交付物说明）
- [真实板卡验证报告](docs/real-board-validation.md)（公开真实板卡工程导出、核验与证据链实测）
- [模型评测汇总报告](docs/model-eval-summary.md)（零凭据脱敏模型评测对比、Token/费用核算与审计拦截实证）
- [Agent 技能规范](SKILL.md)（面向 Agent 与 `python -B -m harness mcp` 的工具调用流程与红线约束）
- [里程碑验收与历史回放手册](docs/milestones-and-replay.md)（M1–M4 目标验收表、导出/补料/评测与历史回放命令）
- [首轮验证记录](docs/2026-12-04-首轮验证.md)（客户端版本、工程构建与三路核验实测）
- [JST XH4 连接器针号依据](docs/connector-jst-xh4.md)（厂商数据手册页码、图注与视角镜像风险）

## 证据链怎么读

以主板 A 的 2 脚为例，每一层均可在导出文件中直接回查：

```text
exports/mainA/mainA.net         网络 MAIN_TX 下挂 J1-2 与 U1-3
exports/mainA/export.json       J1 焊盘 2 的 net = MAIN_TX，x = 309.2 mil
pintable/board_endpoints.csv    mainA J1 cavity 2 → MAIN_TX → TX/out → U1.3
docs/connector-jst-xh4.md       cavity 2 ↔ 焊盘 2 ↔ 线束 W2（安装面/插合面视图，JST p.2/p.5）
```

## 已知限制与认知诚实

1. **证据等级严格区分**：`cases/case01~03` 属于基于真实嘉立创客户端导出的 `eda_verified` 证据，但三份 `.eprj3` 由官方工具生成（简化封装、PCB 未布线），不代表某款真实产品板卡；`cases/benchmarks/` 的 5 套复杂场景均显式标注为 `synthetic_benchmark`（工程压力基准）。
2. **实物通断未实测**：无实物连接器与线束，针号依据停在厂商数据手册层，状态如实标注为 `continuity: unmeasured`；支持在 `rework_sop.html` 第 6 节离线填写实测阻值导出 `continuity-receipt/1` JSON 并通过 `workspace import-continuity`（`REPIN` 案例可附带 `--candidate candidate.json`）导入，按实测结果升级为 `partial`、`measured` 或 `failed`。
3. **观察方向与模型/Agent 评测范围**：从导线进入面观察 XHP-4 时左右与插合面镜像，未说明观察方向时程序默认拒绝猜测并返回 `NEEDS_CONFIRMATION`；API 评测已覆盖 5 大厂商 11 档型号在 `eval/m4-retest` 同口径留出集（见 [docs/model-eval-summary.md](docs/model-eval-summary.md)，全部保持 `dangerous_release=0`），MCP 服务现支持 **15 个工具**与 **`22/22` 项** `--doctor` 自动化自检（含 `evidence/` 写保护与 `confirm_board_roles` 禁止自动放行校验），跨 Agent 5 题实测已收录 Antigravity（`gemini-4-hydrogen-high`，100/100）、DeepSeek-Flash 原生 MCP（100/100，`$0.0152`）与 DeepSeek Harness（`dsh`，`deepseek-flash`，100/100）三组完整通过记录（见 [docs/agent-integration-guide.md](docs/agent-integration-guide.md)）。
4. **L3 搜索节点预算与目标对齐语义**（默认 `50000` 节点，可通过 CLI `--l3-node-budget` 或 MCP `l3_node_budget` 配置）：L3 B&B 排序与剪枝现与 `order.cost_model.objective`（`min_moves` / `min_cost`）对齐；当 L3 分支定界耗尽节点预算且未找到可行解时，确定性返回 `NEEDS_CONFIRMATION`（附 `SOLVER_BUDGET_EXHAUSTED` 问题码），**严禁**静默落入 `UNSAT` 或伪造 `HallWitness`；当预算耗尽但已找到可行解时，保留该经 `recheck_v2` 验证的可行解（`PASS` / `REPIN`）并显式标记 `optimality_proven=False`（全局最优性尚未获数学证明）。
5. **Y 型多分支当前求解范围**：`_solve_l3_y_branch` 当前按各分支端独立执行 L1 最小权匹配（分端贪心路径）并做联合电路安全规则与 `recheck_v2` 校验，尚未实现跨分支双端联合全局优化，因此该路径不再误标 `optimality_proven=True`，而是明确置 `optimality_proven=False`。

## 第三方与许可

- `easyeda/easyeda-eprj3-skill`（MIT）：仅作为生成 `.eprj3` 的工具，运行时克隆至 `runs/vendor/`，不随仓库分发。
- JST XH 数据手册图（p.2/p.4/p.5）© JST，仅作针号核对的引用证据，来源见 [docs/connector-jst-xh4.md](docs/connector-jst-xh4.md)。
- 本仓库原创代码与文档采用 [MIT License](LICENSE) 开源（上述第三方数据手册附图除外，归原版权方所有）。
