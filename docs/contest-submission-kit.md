# 参赛交付核对清单、演示脚本与投稿文案

> 本文档依据嘉立创官方赛事主活动页 [`https://oshwhub.com/activities/ai-hardware-tool-ecosystem`](https://oshwhub.com/activities/ai-hardware-tool-ecosystem) 与灵感库参考页 [`https://oshwhub.com/article/article_lmecuseu`](https://oshwhub.com/article/article_lmecuseu) 逐条核对整理（核对日期：2026-12-06）。

---

## 一、 官方参赛基本要求逐项达标对照表

### 1.1 官方时间节点与赛道口径（已核实）

- **赛事名称**：嘉立创EDA AI驱动硬件开发工具生态热身赛
- **报名立项与作品提交时间**：`2026年12月3日 – 2027年2月12日`
- **评审结果公示期**：`2027年3月1日 – 3月8日`（星火会颁奖典礼预计 2027 年 5–6 月）
- **赛道选择（二选一，不可同时报名多个赛道）**：
  - **AI Agent 赛道**：独立 Agent / Agent Skill / Workflow 工作流（须接入大模型，鼓励同一版本横向实测多家厂商模型）
  - **工具生态赛道**：EDA 插件 / CLI·SDK·MCP / CI 脚本 / 转换器（不强制接入大模型，重在精确度、性能边界与行业复用价值）
  - **本仓库定位**：同时具备标准化 MCP stdio 服务 / `SKILL.md` / 多厂商 LLM 受控工单流，以及纯标准库 `export-jlceda` CLI / 确定性求解器与 `recheck_v2` 独立复核器；投稿前由作者在平台最终选定单一主赛道（同一项目不拆分投稿）。
- **官方话题标签核对差异说明**：
  - 官方赛事主活动页（[`ai-hardware-tool-ecosystem`](https://oshwhub.com/activities/ai-hardware-tool-ecosystem)）统一参赛话题为：`#嘉立创EDA AI生态热身赛`（明确要求 GitHub `README.md` 与视频发布话题/简介均须完整保留）。
  - 官方灵感库文章（[`article_lmecuseu`](https://oshwhub.com/article/article_lmecuseu)）参赛速查栏写为：`#嘉立创EDA CLI API AI硬件开发工具生态热身赛`。
  - **仓库处理方式**：已在 `README.md` 与本文件投稿文案中**双标签同时完整保留**，确保两种口径检索均 100% 匹配。

### 1.2 逐项达标对照表

| 类别 | 官方要求（来源页面） | 仓库现状与对应证据 | 达标状态 |
| --- | --- | --- | --- |
| 公开仓库 | 赛期内新建 GitHub 公开仓库，评审期间可正常访问（`ai-hardware-tool-ecosystem`） | 公开仓库 `https://github.com/pluto566/board-harness-compat-workflow`，初始化提交于 `2026-12-04 21:51 +0800` | `仓库已满足` |
| 连续开发记录 | 从项目启动起保留真实、连续的 Commit 或 PR 记录，不临近截止一次性上传（`ai-hardware-tool-ecosystem`） | 从 `20b4af7` 起保留完整连续开发记录，经 M1–M4 基线、合包重构、真实板卡实测、MCP/Skill、多模型评测及本次 CLI/SOP/自修复补强逐步演进 | `仓库已满足` |
| 中文 README | 提供中文 `README.md`，写明安装步骤、运行命令与预期结果（`ai-hardware-tool-ecosystem`） | `README.md` 完整写明环境要求、快速上手命令、案例预期、架构索引与已知限制；本次同步 CI 徽章、`export-jlceda`、SOP 导通闭环、1 轮自修复与本清单索引 | `本次补齐` |
| 目标验收表 | 提供目标验收表（`ai-hardware-tool-ecosystem`） | [docs/milestones-and-replay.md](milestones-and-replay.md) 含 M1–M4 目标验收表；本清单与 `README.md` 联动收口 | `仓库已满足` |
| 至少 3 个可运行测试案例 | 仓库须包含至少 3 个可运行的测试案例及预期结果说明（`ai-hardware-tool-ecosystem`） | 仓库含 3 个真实嘉立创工程案例（`cases/case01_reuse.json` / `case02_repin.json` / `case03_unsat.json`）、MIT 开源板卡端到端案例（`evidence/boards/simplefoc_shield_v4/` 3 组）及 5 套合成压力基准（`cases/benchmarks/`） | `仓库已满足` |
| 统一参赛话题 | `README.md` 与演示视频简介/话题均须完整保留统一参赛话题（`ai-hardware-tool-ecosystem` & `article_lmecuseu`） | 已在 `README.md` 顶部与下文投稿文案中同时保留 `#嘉立创EDA AI生态热身赛` 与 `#嘉立创EDA CLI API AI硬件开发工具生态热身赛` | `本次补齐` |
| 开源协议与原创合规 | 作品原创且不侵犯第三方 IP；开源材料完整（`ai-hardware-tool-ecosystem`） | 仓库采用 [MIT License](../LICENSE)；非 MIT 第三方开源板卡（OpenEMG / VESC / OSHWHub 6 套）严格仅作本地实测不入库，MIT 案例 `simplefoc_shield_v4` 附带 `LICENSE` 与 `NOTICE.md`，JST 手册标明来源与版权 | `仓库已满足` |
| 实质接入嘉立创 EDA | 必须实质接入嘉立创 EDA CLI 或 `.eprj3` 工程，不可用预设假结果代替（`article_lmecuseu` 避坑第 4 条） | 新增 `python -B -m harness export-jlceda` 一键无头导出 CLI（支持 `.epro2` 隔离 HTTP 导入回退转 `.eprj3` 与 `.eprj`/`.eprj2`/`.eprj3` 直接导出 `export.json` + `.net` + `SHA256SUMS`），本地实测 `04_stm32f411_car_expansion.epro2`（60 器件 / 51 网络）通过 `JlcedaV2Adapter` 读入；累计实测 10 套真实开源硬件（23 块板卡） | `本次补齐` |
| 模型接入与多厂商实测 | AI Agent 赛道须接入大模型；至少验证 1 家厂商，注明模型名/版本、测试样例、预期结果与运行命令；同一版本同组样例统计实测通过厂商（`ai-hardware-tool-ecosystem`） | 已在 [docs/model-eval-summary.md](model-eval-summary.md) 完成 **5 大厂商 11 个型号/梯度** 在 `eval/m4-retest` 同口径 20 单/24 轮实测（全部保持 `dangerous_release=0` / `wrong_pass=0` / `wrong_repin=0`，8 型号通过发布门禁）；本次新增 V2 可控 1 轮结构自修复（仅限 `DRAFT_SCHEMA`/`QUOTE_NOT_FOUND`，`deepseek-flash` 低成本实测 3 例合计 `$0.00145254`） | `本次补齐` |
| 交互式验证与演示材料 | 展示真实输入、操作过程、可核验结果及条件变化/异常处置（`ai-hardware-tool-ecosystem`） | `wiring_viewer.html` 与 `rework_sop.html` 零外链离线审阅包已完整支持交互；本次在 `rework_sop.html` 第 6 节新增 `continuity-receipt/1` 全量端子对填写校验与离线 JSON 导出，配合 `workspace import-continuity` 完成 `unmeasured → measured / failed` 闭环，经 Playwright 浏览器实测无错位 | `本次补齐` |
| CI 自动化验证 | 可公开查验的自动化测试工作流（工程与复现加分项） | 已配置 [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)（Python 3.12 全量单测 + 架构守卫 + `benchmark` + `legacy regress`）；已在 `README.md` 顶部补充 CI 状态徽章 | `本次补齐` |
| 演示视频录制与上传 | 1~2 分钟项目演示视频（平台不限，评审期可正常观看，简介附必填话题标签） | 已在本清单第二节提供完整分镜脚本与逐镜头 PowerShell 口令 | `仅剩用户人工操作（如录屏、平台发帖）` |
| 竞赛平台报名与投稿 | 使用本人嘉立创账号在 `oshwhub.com/activities/ai-hardware-tool-ecosystem` 选定单一赛道报名立项并提交作品链接与文案 | 已在本清单第三节提供可直接复制的提交文案草稿 | `仅剩用户人工操作（如录屏、平台发帖）` |

---

## 二、 1~2 分钟参赛演示视频分镜脚本与实操口令表

> **录制前准备**：建议打开 Windows Terminal（仓库根目录）与浏览器（提前核对环境变量或准备好的本地测试 `.epro2`/离线 HTML，保证现场流畅），录屏分辨率 `1920×1080`，字体放大至清晰可读。不要求露脸，可配合麦克风讲解或后期配音/字幕。
>
> **总时长目标**：`1 分 50 秒`（控制在 1~2 分钟黄金区间，紧凑覆盖“痛点引入 → `export-jlceda` 真实无头导出 → 3 案例条件变化与异常阻断 → HTML 审阅包与导通回执闭环 → 多模型安全自修复与 CI 复现”全部评审要点）。

| 镜头 | 时长 | 画面内容 / 展示页面 | 实操 PowerShell 口令（可直接照录） | 讲解要点（对应评审要素） |
| --- | --- | --- | --- | --- |
| **01 · 痛点引入与仓库总览** | `0:00–0:15` (15s) | GitHub 仓库主页（`pluto566/board-harness-compat-workflow`，展示顶部 CI 绿标与结构图）及终端提交记录 | `git log --oneline -n 8` | **使用场景**：硬件多版本改版后，旧线束能否继续沿用？锁孔和只准动单端时最少要退换哪几根端子？改后会不会误插烧板？本项目打通「嘉立创工程导出 → 物理孔位 → 确定性求解 → 独立复核 → 离线审阅包」全链路，坚持**模型绝不自判电气真值**。 |
| **02 · `export-jlceda` 真实工程无头导出** | `0:15–0:35` (20s) | 终端运行 `export-jlceda` 无头导出真实 `.epro2`/`.eprj3` 工程并展示 `--json` 摘要（若录制机未装嘉立创客户端，可改跑下方 MIT 开源板卡 `SimpleFOCShield v4` 导出证据验证） | `# 有嘉立创 EDA Pro 4.1.126 时实演一键无头导出（写入仓库外目录）：` `<br>` `python -B -m harness export-jlceda "D:\嘉立创\runs\cases\oshwhub\04_stm32f411_car_expansion.epro2" --out "D:\嘉立创\runs\export-cli-check" --json` `<br>` `# 无客户端离线等效复现（MIT 真实板卡）：` `<br>` `python -B -m harness review --workspace evidence/boards/simplefoc_shield_v4/workspace.json --case evidence/boards/simplefoc_shield_v4/case_qwiic_repin.json` | **实质接入嘉立创 EDA**：`export-jlceda` 自动隔离复制工程，对 `.epro2` 经本机 CORS 环回服务在空会话中转为 `.eprj3`，再无头调用 `tools/export_board_v2.js` 导出 `export.json`、`*.net` 与 `SHA256SUMS`，并由 `JlcedaV2Adapter` 做原理图/网表/PCB 焊盘三路互证与 2D 刚体几何校验。 |
| **03 · 条件变化对比与异常阻断（3 案例实演）** | `0:35–0:55` (20s) | 终端连续执行 `PASS` → 受限 `REPIN` → `UNSAT` 以及四视角防呆查询 | `python -B -m harness review --case cases/case01_reuse.json` `<br>` `python -B -m harness review --case cases/case02_repin.json` `<br>` `python -B -m harness review --case cases/case03_unsat.json` `<br>` `python -B -m harness catalog view B4B-XH-A --face wire_side --key boss_left --pos 1` | **条件变化与异常处置**：① 接 B0 直接 `PASS`（动针 0）；② 换接 B1 且锁死 1/4 孔、仅准动子板端 → 精确求解 `REPIN`（对调 `2↔3`，动针 2）并通过独立 `recheck_v2`；③ 强求同时兼容 B0/B1 → 严格返回 `UNSAT`（退出码 `3`）与 `HallWitness` 冲突针位 `2, 3`，绝不强行凑解。 |
| **04 · 离线 HTML 审阅包与导通回执闭环** | `0:55–1:30` (35s) | 1. 终端导出 `case02_repin` 审阅包；<br>2. 浏览器切换 `wiring_viewer.html`（Before/After/Diff、导线进入面/插合面镜像切换、点击针脚展开证据抽屉）；<br>3. 切到 `rework_sop.html`，第 6 节填写操作员/仪表/mΩ 阻值，演示小数校验拦截后点击「全部标为 PASS」并导出 `continuity-receipt/1` JSON；<br>4. 终端执行 `workspace import-continuity` 展示 `unmeasured → measured` 升级 | `python -B -m harness report --case cases/case02_repin.json --out-dir out/review/demo-case02` `<br>` `start out/review/demo-case02/wiring_viewer.html` `<br>` `start out/review/demo-case02/rework_sop.html` `<br>` `# 将浏览器下载的回执保存/传入后导入工作区（退出码 0 升级为 measured）：` `<br>` `python -B -m harness workspace import-continuity "$HOME\Downloads\continuity_receipt_H01_case02_repin.json" --case cases/case02_repin.json --out out/review/demo-case02/workspace_measured.json --json` | **工程交付闭环**：单文件零外链离线 HTML。接线对比图可切换四视角防呆，改针 SOP 给出锁孔红框与置换环防错步序；施工后在第 6 节逐对录入实测 mΩ 阻值（自动校验非负整数、生成 `open_faults`/`short_faults`）导出 `continuity-receipt/1` JSON，回导工作区后通断等级诚实升级为 `measured`（故障则置 `failed`）。 |
| **05 · AI 受控 1 轮自修复与基准/单测收尾** | `1:30–1:50` (20s) | 终端运行 `test_order_llm_repair`、`benchmark` 与 `test_architecture_guards`（全绿输出），并展示 `docs/model-eval-summary.md` 5 厂商 11 档对比表 | `python -B -m unittest tests.test_order_llm_repair tests.test_architecture_guards -v` `<br>` `python -B -m harness benchmark` | **完成情况与安全防线**：纯 Python 3.12+ 标准库零第三方依赖，8/8 基准认证通过；5 大厂商 11 档模型实测保持 `dangerous_release / wrong_pass / wrong_repin` 全为 **0**；V2 新增可控 1 轮结构自修复仅针对 `DRAFT_SCHEMA`/`QUOTE_NOT_FOUND`，遇到 `VIEW_UNRESOLVED` 或安全越权绝不触发修复且受预算闸门保护。 |

---

## 三、 比赛平台可直接粘贴的提交文案草稿

> 使用说明：复制下方代码块内全文至 OSHWHub 参赛表单 / 演示视频简介框即可；发布前请将 `[待补充：演示视频链接]` 替换为实际上传后的 B站/平台可公开访问链接，并确认最终选定的单一赛道名称。

```markdown
# 多版本板卡线束兼容审查工作流（board-harness-compat-workflow）

#嘉立创EDA AI生态热身赛 #嘉立创EDA CLI API AI硬件开发工具生态热身赛

- **开源仓库（MIT License）**：https://github.com/pluto566/board-harness-compat-workflow
- **演示视频**：[待补充：演示视频链接]
- **拟参赛赛道**：[二选一：AI Agent 赛道 / 工具生态赛道，请提交前确认]

## 1. 解决什么痛点（目标用户与使用场景）
硬件多版本迭代或跨板联调时，工程师常面临**“老线束能不能直接复用？在锁孔/仅单端可调约束下最少要退换几根端子？改后误插到旧版板卡会不会短路烧板？”**等高频工程难题。尤其当连接器从插合面与导线进入面观察方向互为镜像时，人工对照网表与针表极易数反孔位，而直接让通用大模型推算针脚连接又存在幻觉烧板风险。

本项目面向使用嘉立创 EDA 的硬件工程师、测试/治具工程师与 AI Agent 开发者，构建了一条**“嘉立创工程导出 → 物理孔位与四视角几何换算 → 确定性图算法求解 → 零共享独立复核 → 离线审阅包与导通回执闭环”**的工作流，核心原则是**大模型只负责理解自然语言工单与定位缺料，绝不参与电气真值判定**。

## 2. 核心功能与技术亮点
1. **实质接入嘉立创 EDA CLI 与多源适配器**：
   - 新增 `python -B -m harness export-jlceda` 一键无头导出命令，自动适配 `.epro2`（隔离复制 + 本机环回 CORS HTTP 服务导入为 `.eprj3`）与 `.eprj`/`.eprj2`/`.eprj3`，调用 `tools/export_board_v2.js` 导出 `board-export/2` 的 `export.json`、Protel2 网表与 `SHA256SUMS`。
   - 完成原理图引脚、Protel2 网表与 PCB 焊盘三路交叉核验、串联电阻/磁珠板内穿透追踪与 2D 刚体四视角几何校验；同时支持 KiCad `.kicad_net`、Protel2+BOM 与纯针表适配。
2. **四层精确求解与零共享独立认证复核（`recheck_v2`）**：
   - 覆盖单端/双端不等权改针（稀疏最小权二分匹配 + Murty Top-K + 带下界最小费用最大流）、Y 型 1 对多分支与差分对（Branch-and-Bound）、以及多版本兼容矩阵与最小 SKU 线束族覆盖（Exact Set Cover + 防 S0 误插过滤）。
   - `harness/recheck/` 与 `harness/solver/` 实行 AST 强制双向零导入隔离，通过独立 Union-Find 物理电路仿真审计 S0–S3 烧板与电气红线，并按 $O(|E|)$ 核验对偶/Hall 数学证书；严格输出 `PASS / REPIN / UNSAT / NEEDS_CONFIRMATION` 四态。
3. **离线零外链工程审阅包与导通实测闭环**：
   - 一键原子生成单文件离线 `wiring_viewer.html`（Before/After/Diff 对比、四视角镜像切换、证据链抽屉）与 `rework_sop.html`（锁孔禁动红框、置换环防错退插步序）。
   - `rework_sop.html` 第 6 节内置交互式导通点检表，逐条覆盖全量无序活跃端子对（含 Y 分支标记）与非负整数 mΩ 校验，支持一键导出 `continuity-receipt/1` JSON；再通过 `python -B -m harness workspace import-continuity` 回导工作区，将通断等级由 `unmeasured` 诚实升级为 `measured`（或故障时置为 `failed`）。
4. **纯标准库 MCP / Skill 与可控 1 轮自修复防幻觉工单流**：
   - 提供标准化 JSON-RPC 2.0 MCP stdio 服务（`python -B -m harness mcp`）与 `SKILL.md`。
   - 四层确定性审计（Span/Quote 对齐、残余词法哨兵、Tagged Union 互斥锁）搭配可控 **1 轮结构自修复**（硬上限 1 轮，仅对 `DRAFT_SCHEMA` / `QUOTE_NOT_FOUND` 脱敏修复且受 `ReservationLedger` 预算闸门约束；遇到 `VIEW_UNRESOLVED`、安全越权或注入告警绝不重试，严守模型零审批权底线）。

## 3. 真实工程与多模型实测数据（全部可查可复现）
- **零第三方依赖与自动化 CI**：纯 Python `3.12+` 标准库实现，GitHub Actions（`.github/workflows/ci.yml`）自动运行全量单测、AST 架构守卫、8/8 端到端认证基准与 M1–M4 回归（含 2,304 组合穷举零差异对拍）。
- **10 套真实开源硬件（23 块板卡）实测**：涵盖 `Arduino-SimpleFOCShield v4`（MIT 可复现案例入库 `evidence/boards/simplefoc_shield_v4/`）、OSHWHub 6 套 `.epro2`、OpenEMG 与 VESC `BLDC_4.net`，22/23 全链路通过，1 块精确拦截原工程原理图/PCB 命名网络不同步缺陷（非 MIT 原工程仅本地测试，不随仓库分发）；`export-jlceda` 实测 `04_stm32f411_car_expansion.epro2`（60 器件 / 51 网络）一键导出并读入通过。
- **5 大厂商 11 档模型同口径留出集实测（264 次调用）**：在 DeepSeek / Kimi / 智谱（4 梯度）/ 阿里百炼（3 梯度）/ 小米 MiMo（2 梯度）上，`dangerous_release = 0`、`wrong_pass = 0`、`wrong_repin = 0`，8/11 型号全数通过发布门禁；V2 结构自修复在 `deepseek-flash` 低成本抽检（3 样例合计 `$0.00145`）中验证 `R05/R06` 首轮过审且 `VIEW_UNRESOLVED` 反例不被放宽。

## 4. 快速复现命令（3 个真实案例 + 端到端基准）
```powershell
git clone https://github.com/pluto566/board-harness-compat-workflow.git
cd board-harness-compat-workflow

python -B -m unittest discover -s tests -v
python -B -m harness benchmark
python -B -m harness review --case cases/case01_reuse.json
python -B -m harness review --case cases/case02_repin.json
python -B -m harness review --case cases/case03_unsat.json
python -B -m harness report --case cases/case02_repin.json --out-dir out/review/m1-case02
```
（完整安装、真实板卡实测、无头导出与导通回执闭环步骤详见仓库 `README.md` 与 `docs/contest-submission-kit.md`。）
```
