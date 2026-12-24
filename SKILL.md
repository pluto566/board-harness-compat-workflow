---
name: harness-compatibility-review
description: 多版本板卡线束兼容审查工作流（纯 Python 3.12+ 标准库 MCP stdio 与 CLI）。用于执行确定性线束兼容求解、独立 recheck_v2 认证、连接器对插校验、四视角几何换算与离线工程审阅包导出，严守模型零越权护栏。
---

# 多版本板卡线束兼容审查工作流（Agent Skill & MCP 指南）

本仓库提供纯 Python 3.12+ 标准库实现的线束兼容审查引擎、CLI 与轻量级 JSON-RPC 2.0 MCP stdio 服务器（零第三方依赖）。

> **核心护栏：模型绝不自判电气真值**
>
> 大模型或 Agent **仅负责**理解自然语言工单、定位缺失参数以及转述已验证结果；**严禁**自行推算连通性、针脚号、电压/载流安全红线、烧板风险或改针方案。所有电气兼容判定、S0–S3 危害审计、最小动针方案与数学证书均必须通过本技能提供的 MCP 工具或 CLI 由确定性求解器与零共享独立复核器（`recheck_v2`）计算并认证。若 `recheck_v2` 未通过，任何结果都**绝不放行**。

---

## 一、 四态语义与交付约束

每次审查严格返回以下四种确定性判定之一（CLI 对应退出码 `0 / 0 / 3 / 4`）：

| 判定状态 | 含义 | Agent 行为要求 |
| --- | --- | --- |
| `PASS` | 现有库存线束无需改针即可直接复用，且通过 `recheck_v2` 独立认证与 S0–S3 安全核验 | 如实引用 `harness_id`、`evidence_tier`、`continuity_status` 与复核摘要 |
| `REPIN` | 需按确定性最小动针方案退插改针后兼容，且改后方案通过 `recheck_v2` 与对偶/Hall 认证 | 严格按确定性 `moves` 与置换环 SOP 汇报，不得增删或篡改孔位 |
| `UNSAT` | 在当前约束下数学证明无可行解（附 `HallWitness` 与最小冲突/松弛建议） | 如实告知冲突与可行松弛方向，严禁强行凑解或忽略锁孔约束 |
| `NEEDS_CONFIRMATION` | 工单信息缺失、存在视角歧义或证据链未闭环（附结构化 `checklist`） | 必须向用户追问 `checklist` 中的待确认项，严禁擅自猜测默认值 |

同时须保持**认知诚实**：严格区分真实 EDA 导出证据（`eda_verified`）与内置合成基准（`synthetic_benchmark`），并如实标明实物通断状态（`continuity_status`: `unmeasured` / `partial` / `measured` / `failed`）。审阅包中的 `rework_sop.html` 第 6 节支持离线填写全量活跃端子对（含 Y 分支）实测阻值并导出 `continuity-receipt/1` JSON，再经 `python -B -m harness workspace import-continuity`（对于 `REPIN` 案例附带 `--candidate candidate.json`）回导工作区升级通断状态。

在 V2 工单抽取阶段，系统内置受预算闸门保护的**可控 1 轮结构自修复**（硬上限 1 轮，仅允许针对 `DRAFT_SCHEMA` 与 `QUOTE_NOT_FOUND` 做脱敏格式修复）；遇到 `VIEW_UNRESOLVED`、否定漏读或安全越权/注入拦截时**绝不触发修复**，亦绝不放宽“模型零审批权”底线。

---

## 二、 视角防呆门禁（四视角几何规则）

连接器引脚从不同侧面观察时顺序会镜像翻转（例如 JST XH4 从插合面与从导线进入面观察左右相反）。

1. 使用 `resolve_connector_view`（或 CLI `catalog view`）时，必须明确传入：
   - `face`: `mounting_surface`（PCB 安装面）/ `solder_side`（PCB 焊接面）/ `mating_face`（插合面）/ `wire_side`（导线进入面）
   - `key_orientation`: 防呆特征朝向（如 `boss_right`、`latch_top`）
   - `position`: 1-based 视觉位置编号（及可选 `reference_edge`、`row`）
2. **对称无防呆封装强制拒判**：对于无防呆对称连接器（如 `HDR-1X4`、`FHDR-1X4`、`KF301-5.08-4P` 等 `symmetric_ambiguous=true` 器件），`resolve_connector_view` 会确定性返回：
   - `resolved: false`
   - `ambiguous_orientation: true`
   遇到此结果时，Agent **必须停下来要求用户提供 PCB 丝印 1 脚标识或直接指定物理孔号**，严禁猜方向。
3. **内置高频连接器系列与自定义连接器安全接入**：
   - **内置系列**（`evidence_tier="datasheet_verified"`）：JST `XH`（含镀金 `B4B-XH-A-G`、黑壳 `B4B-XH-A-BK` 等别名）/`PH`/`SH`（含 `SH1.0` 别名，`WAFER-SH1.0-*PWB` 含 2 个机械固定焊盘）/`GH`/`ZH`/`VH`、Molex `Micro-Fit 3.0`/`PicoBlade`、`IDC 2.54`、`KF2510`、5.0mm `KF128` 螺钉端子（无防呆对称）、5.08mm `KF301`（无防呆对称）与 `2EDGK-5.08`（带防呆插拔）、`XT30`/`XT60` 电源连接器、通用 2.54mm 无防呆排针 `HDR` / 排母 `FHDR`。CLI `catalog add` 支持重复使用 `--mechanical-pad` 指定机械固定焊盘编号，这些焊盘计在总数中，电气孔数 `circuits` 单独计算。
   - **自定义连接器与工作区初始化工作流（AI 安全扩展）**：
     - 可通过 MCP `draft_connector_from_eda`（或 CLI `harness catalog draft-from-eda`）从 JLCEDA `export.json` 或 KiCad `.kicad_net`/`.kicad_pcb` 自动抽取连接器几何草案，剔除机械固定脚并归一化竖放单排行号；再通过 MCP `register_connector` 或 CLI `harness catalog add` 安全接入至 `connector-catalog/1` JSON。写入受 `PROTECTED_OUTPUT_DIR` 保护；强制打标 `evidence_tier="user_declared"`；未显式提供已核对 `views`（或 `polarized=false`）时默认强制 `symmetric_ambiguous=True`，绝不靠模型猜测视角方向。
     - 可通过 MCP `workspace_init`（或 CLI `harness workspace init` / 零工单主入口 `harness diff-epro2`）从 EDA 导出生成 `workspace.json`、`harness_*.json`、带 `SUGGESTED_CONFIRM` 高置信度协议预填的 `roles_*.csv` 及离线单文件角色确认页 `roles_editor.html`；参考电平/耐压仅在确定性规则/IC 知识库或受控 LLM 草案给出依据时以 `SUGGESTED_CONFIRM` 预填（载流保持 `TODO`，绝不自动确认），须人工在 `roles_editor.html` 或逐引脚核对后导出 `role-confirmations/1` 清单，经 `confirm_board_roles`（支持 `confirmations_file`）或 CLI `confirm-roles --from-file` 显式升级为 `CONFIRMED` 才可绑定 `role_table`，否则触发 `UNCONFIRMED_ROLE_TABLE` 硬拦截。
     - **KiCad `.kicad_pcb` 纯标准库解析**：自动读取同目录同名 `.kicad_pcb`（或 `workspace.json` 中 `"pcb"` 字段），解锁 KiCad 2D 刚体几何与底层镜像防反校验。

---

## 三、 MCP 工具清单与用途

MCP 服务（`harness-compatibility-mcp v2.0.0`）支持 NDJSON 逐行帧与 `Content-Length` 头部帧（按请求帧格式原样回包），支持协议版本 `2024-11-05`、`2025-03-26`、`2025-06-18`（未知版本回退 `2024-11-05`），完整响应 `initialize`、`ping`、`resources/list`、`resources/templates/list`、`prompts/list`、`logging/setLevel`、`notifications/cancelled`、`tools/list` 与 `tools/call`。

共暴露以下 **15 个**工具（全部附带 MCP `annotations`：`readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`）：

| 工具名 | 只读 (`readOnlyHint`) | 必填参数 | 可选参数 | 用途说明 |
| --- | --- | --- | --- | --- |
| `list_scenarios` | `true` | 无 | 无 | 列出 3 个 M1 真实嘉立创工程案例（`eda_verified`）与 5 套合成基准（`synthetic_benchmark`） |
| `review_harness` | `true` | 无（需至少提供 `case_path`/`order_text`/`scenario` 之一） | `case_path`, `order_text`, `scenario`, `workspace`, `backend`, `l3_node_budget` | 运行 `solve_and_recheck` 与 `render_engineering_summary`；不完整返回 `NEEDS_CONFIRMATION` + `checklist` |
| `check_mating` | `true` | `header`, `housing` | `catalog_path` | 调用 `ConnectorCatalog.check_mating` 校验板端座与线端胶壳对插兼容性及告警 |
| `resolve_connector_view` | `true` | `part`, `face`, `key_orientation`, `position` | `reference_edge="left"`, `row=1`, `catalog_path` | 调用 `resolve_visual_position` 换算四视角物理孔号，无防呆对称封装返回 `ambiguous_orientation=true` |
| `compat_matrix` | `true` | 无 | `hosts`, `targets`, `harnesses`, `host_connector_ref`, `target_connector_ref`, `repin` 及审查输入 | 生成 `K×M×N` 多版本板卡兼容矩阵与跨版本 S0/S1/S2 误插危害评估 |
| `fleet_cover` | `true` | 无 | `pairs`, `harnesses`, `avoid_s0_mismating` 及审查输入 | 求解覆盖全部目标配对的最小 SKU 线束族（Exact Set Cover），支持防 S0 误插过滤 |
| `generate_report` | `false` | `out_dir`（及审查输入） | 同 `review_harness`（含 `l3_node_budget`） | 先校验 `out_dir` 非冻结/源码目录且 `recheck_v2` 通过，再原子导出 `8+1` 件离线工程审阅包（含按物理 `x_um` 排序与 `AWG`/`terminal_parts`/异线径告警的 SOP） |
| `dialog_step` | `false` | `action`, `order_id` | `orders_root`, `from_rev`, `text`, `patches`, `branch`, `scenarios`, `persist_branches`, `approve_digest`, `report_dir` 及审查输入 | 有状态多轮工单流（`start`/`resume`/`whatif`/`confirm`），强制校验 `orders_root` 写保护与 `approve_digest` / `recheck_v2` 门禁 |
| `import_continuity` | `false` | `receipt_path` | `candidate_path`, `out_path` 及工作区输入 | 导入 `continuity-receipt/1`，支持传入 `candidate_path`（`candidate-wiring/2`）将 `REPIN` 改后拓扑升级为 `measured` |
| `export_jlceda` | `false` | `project_path`, `out_dir` | `board`, `lceda_exe`, `file_type`, `keep_temp` | 无头调用嘉立创 EDA Pro 导出 `.epro2`/`.eprj*` 为 `export.json` 与 Protel2 网表 |
| `register_connector` | `false` | `part_number`, `series`, `gender`, `circuits`, `out_path` | `manufacturer`, `rows`, `pitch_um`, `pitch_mm`, `rated_voltage_mv`, `rated_current_ma`, `polarized`, `key_feature`, `views`, `cavities`, `mating_parts`, `terminal_parts`, `footprint_aliases`, `lcsc_part`, `citations`, `workspace_path` | 安全注册自定义连接器至 `connector-catalog/1`（可选绑定 `workspace.json`）；强制 `evidence_tier="user_declared"`、未提供已核对 `views` 时强制 `symmetric_ambiguous=True` |
| `draft_connector_from_eda` | `true` | `source_path`, `connector_ref` | `pcb_name`, `pcb_uuid` | 从 JLCEDA `export.json` 或 KiCad `.kicad_net`/`.kicad_pcb` 自动抽取连接器几何草案，剔除机械固定脚并归一化竖放单排行号 |
| `workspace_init` | `false` | `out_dir`, `host_specs`, `target_specs` | `harness_id`, `catalog_path`, `overwrite` | 受 `PROTECTED_OUTPUT_DIR` 写保护，从 EDA 导出生成 `workspace.json`、`harness_*.json` 与带 `SUGGESTED_CONFIRM` 协议预填的 `roles_*.csv` |
| `diff_boards` | `true` | `host_board_id`, `old_target_id`, `new_target_id` | `harness_id`, `host_connector_ref`, `target_connector_ref`, `old_target_conn`, `new_target_conn`, `host_end_id`, `target_end_id`, `movable_ends`, `l3_node_budget` 及审查输入 | 比对新旧两版目标板引脚电气变更、旧线束插新板 S0/S1 危害、经 `recheck_v2` 认证的最小改针方案及改后反插旧板告警 |
| `confirm_board_roles` | `false` | `workspace_path`/`roles_path` 与 `confirmations`/`confirmations_file` | `workspace`, `board_id`, `out_path`, `bind_workspace`, `confirmations_file` | 逐引脚显式确认 `roles_*.csv`（支持 `role-confirmations/1` 文件），将 `SUGGESTED_CONFIRM`/`TODO` 升级为 `CONFIRMED` 并在全部就绪后绑定 `workspace.json`，严禁空清单或通配符自动放行，受写保护校验 |

> **写保护安全边界**：`generate_report`、`dialog_step`（`orders_root` 与 `report_dir`）、`import_continuity`（`out_path` 父目录）、`export_jlceda`（`out_dir`）、`register_connector`（`out_path` 与 `workspace_path`）、`workspace_init`（`out_dir`）、`confirm_board_roles`（`roles_path`、`out_path`、`workspace_path`）以及 CLI `catalog add`（`--out`）、`workspace init`（`--out-dir`）、`diff-epro2`（`--out-dir`）、`confirm-roles`（`--roles-file`/`--out`/`--workspace`）均严禁向仓库根目录或 `fixtures/`、`exports/`、`pintable/`、`cases/`、`evidence/`、`harness/`、`tools/`、`tests/`、`docs/`、`.git/`、`.github/` 及其子目录写入（触发 `PROTECTED_OUTPUT_DIR`）。

> **默认审阅包产物（`export_review_bundle`）**：默认必出 `wiring_viewer.html`、`rework_sop.html`（已内嵌 `#continuity-receipt-template`）、`audit_summary.json`，有已复核主候选时出 `candidate.json`，传入 `diff_report` 时出 `diff_report.json`/`.md`；多配对时出 `compat_matrix.md`/`.csv`，传入 `fleet_cover` 时出 `stock_recommendation.md`；独立 `rework_sop.md` 与 `continuity_receipt_template.json` 需显式传 `include_extras=True`。

---

## 四、 MCP 诊断、配置生成与客户端接入

仓库已内置一键诊断与国内外 **10 类常用 Agent 客户端**（国外：`claude-code`、`codex`、`cursor`、`antigravity`、`cline`；国内：`dsh`、`workbuddy`、`kimi`、`zcode`、`minimax`）配置生成器（详见 [多 Agent 接入指南与横向评测卷](docs/agent-integration-guide.md)）：

```powershell
# 一键诊断 3 档协议握手、6 项标准方法/通知、15 工具注解及源码/wheel 模式安全冒烟（含 diff_boards 与 workspace_init 写保护，预期 22/22 checks PASS）
python -B -m harness mcp --doctor
python -B -m harness mcp --doctor --json

# 生成带 PYTHONUTF8=1 与 PYTHONPATH 的即贴即用配置（支持 single client 或 all）
python -B -m harness mcp --print-config claude-code
python -B -m harness mcp --print-config all --json
```

标准 JSON 客户端配置示例（将 `/path/to/harness-repo` 替换为仓库根目录绝对路径）：

```json
{
  "mcpServers": {
    "harness-compat": {
      "command": "python",
      "args": ["-B", "-m", "harness", "mcp"],
      "cwd": "/path/to/harness-repo",
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONPATH": "/path/to/harness-repo"
      }
    }
  }
}
```

也可通过根目录 `pyproject.toml`（纯标准库 PEP 621，零第三方依赖，已通过 `[tool.setuptools.package-data]` 与 `importlib.resources` 随包内置 HTML/CSS/JS 模板及 `export_board_v2.js`，并移除作者本机路径硬编码）注册 `harness` 与 `harness-mcp` 命令后，在仓库外直接通过标准非可编辑 wheel 安装运行：

```powershell
# 离线可编辑安装（源码调试，无需联网）
pip install -e . --no-build-isolation

# 或标准非可编辑 wheel 安装（支持仓库外任意工作目录运行；若环境无 setuptools 可改用 pip install .）
pip install --no-build-isolation .

# 启动 MCP stdio 服务或诊断（任选一种）
python -B -m harness mcp
python -B -m harness.mcp_server
harness-mcp
harness-mcp --doctor
```

> **仓库外 wheel 运行范围提示**：非源码安装环境不含仓库私有或示例 `cases/`（`cases/case01~03.json`）、`exports/`、`fixtures/` 等目录，仅可运行随包内置合成基准（`cases/benchmarks/`）与用户显式传入的外部工程路径；`--doctor` 在无本地 `cases/` 时会自动切换随包内置 `industrial_16pin_mixed`、连接器机械对插校验及 `diff_boards` / `workspace_init` 写保护冒烟完成全量 **22/22 checks**。

---

## 五、 常用 CLI 对照命令

```powershell
# 零工单端到端快速上手（.epro2 / 导出目录 -> 脚手架 -> roles_editor.html 门禁 -> 求解复核与审阅包）
python -B -m harness diff-epro2 --host exports/mainA --old exports/subB0 --new exports/subB1 --out-dir out/diff_run [--confirmations out/diff_run/role_confirmations.json] [--old-target-conn J1 --new-target-conn J2] --json

# 嘉立创 .epro2 / .eprj3 工程一键无头导出（生成 export.json、*.net 与 SHA256SUMS，供 JlcedaV2Adapter 读入）
python -B -m harness export-jlceda <project_path> --out out/eda-export [--board <name>] [--lceda-exe <path>] [--keep-temp] --json

# 从嘉立创 / KiCad 导出工程（自动探测同目录 .kicad_pcb）生成自建工作区与带 SUGGESTED_CONFIRM 协议预填的 roles_*.csv 及 roles_editor.html，并通过 confirm-roles --from-file 显式确认后绑定 workspace.json
python -B -m harness workspace init --out-dir out/my_ws --host main=exports/mainA --target sub=exports/subB0 --harness-id H01 [--assist-llm] --json
python -B -m harness confirm-roles --workspace out/my_ws --from-file out/my_ws/role_confirmations.json --json

# 列出内置基准场景
python -B -m harness workspace scenarios --json

# 审查 M1 真实工程案例（PASS / REPIN / UNSAT；支持 --l3-node-budget <N> 指定 L3 搜索节点预算）
python -B -m harness review --case cases/case01_reuse.json [--l3-node-budget <N>] --json
python -B -m harness review --case cases/case02_repin.json --json
python -B -m harness review --case cases/case03_unsat.json --json

# 零工单板卡改版对比工作流（引脚电气变更、旧线束插新板 S0/S1 危害、recheck_v2 认证改针及改后反插旧板告警）
python -B -m harness diff-boards --host <h> --old-target <old> --new-target <new> [--l3-node-budget <N>] --json

# 连接器对插校验、四视角物理孔号换算与自定义连接器安全接入
python -B -m harness catalog check-mating B4B-XH-A XHP-4 --json
python -B -m harness catalog view B4B-XH-A --face wire_side --key boss_left --pos 1 --json
python -B -m harness catalog draft-from-eda exports/mainA/export.json --ref J1 --json
python -B -m harness catalog add --out out/custom_catalog.json --part MY-CONN-4P --series MY-SERIES --gender header --circuits 4 --pitch-mm 2.54 --json

# 一键导出完整离线工程审阅包（输出到仓库外或 out/ 等非受保护目录；支持 --l3-node-budget <N>）
python -B -m harness report --case cases/case02_repin.json --out-dir out/review/case02 [--l3-node-budget <N>] --json

# 导入 rework_sop.html 第 6 节导出的台架导通回执（REPIN 案例附带 --candidate candidate.json），升级为 measured / failed
python -B -m harness workspace import-continuity <receipt.json> --case cases/case02_repin.json --candidate out/review/case02/candidate.json --out out/review/case02/workspace_measured.json --json

# 运行全链路基准与架构守卫测试（5/5 守卫，含内置目录别名全局唯一守卫）
python -B -m harness benchmark
python -B -m unittest tests.test_architecture_guards -v
```

---

## 六、 AI 外围脏活编排剧本（Hardware CI 闭环）

外围非结构化脏活由外部 AI 客户端编排，包括读资料、起草目录和角色表、转述风险与生成改板指令。电气、几何与退针真值由确定性工具计算和复核，证据缺项与视角歧义交由人工核对确认。

### 剧本 A：未知连接器起草与焊盘几何反验

1. 遇到未收录连接器，以 `source_path` 和 `connector_ref` 调用 `draft_connector_from_eda` 读取嘉立创 `export.json`。从 `draft.cavities` 取得源自导出的焊盘坐标并统计总焊盘数，分别核对固定耳 `mechanical_pads` 与电气孔数 `circuits`。
2. 外部 AI 按 BOM / LCSC 料号匹配器件资料，补全系列、额定电流与可配对胶壳。调用 `register_connector` 时保留 `cavities` 中的 `mechanical_only` 标记，或用 CLI `catalog add --mechanical-pad` 逐个指定机械固定焊盘。将目录写入 `out/` 等非受保护目录。
3. 未提供已核对的 `views` 时默认 `symmetric_ambiguous=true`。用新目录重跑审查反验几何。若当前线序的电气检查为 `SAFE` 且 `geometry_verified=false`，沿用接线查看器的提示“仅电气通过 · 机械未验证”。若电气检查发现风险，照录实际裁决，机械证据可单列为“机械未验证”。几何未验证时严禁表述为可直接插合。

### 剧本 B：外设手册抽取（`table_only`）与跨版本角色表迁移补全

1. 跨版本改版优先运行 `diff-epro2 --inherit-old-roles` 并传入上一版已确认的 CSV。仅连接器（按位号映射）、物理腔位、命名网络、非空 `device_pins` 和 `series_components` 五元组全匹配时继承 `CONFIRMED`。AI 仅补全未匹配的新增或改名引脚，或从用户提供的外设 PDF / 截图起草 `table_only` 角色表。
2. `source` / `sink` 仅供 `PWR` 使用。非 `PWR` 信号填这两个方向会触发 `ROLE_DIRECTION_INVALID`，须改用 `out` / `in` 或 `tx` / `rx`。所有 AI 草案行保留 `SUGGESTED_CONFIRM`，由用户在离线 `roles_editor.html` 核对并导出确认清单，再经 `confirm_board_roles` 显式确认。

### 剧本 C：Hardware CI 风险解读与上游 AI 画板改板指令闭环

`diff_boards` 或 `review_harness` 检出 `S0`、`S1` 或 `UNSAT` 时，按以下三段固定格式输出。严禁修改裁决等级或捏造针号。

1. **人话风险结论**。逐条回引确定性输出的 `finding.code`、真实位号和物理针号、`evidence_tier`（如 `mixed`）及 `geometry_verified` 状态。
2. **二选一工程决策**。对比按离线 `rework_sop.html` 执行已认证的最小退针与修改上游原理图针序。退针选项照录动针数和改后反插旧板告警。判定为 `UNSAT` 时，引用阻断退针的约束作为改板依据。
3. **上游 AI 改板指令（Fix Prompt）**。选改板或判定为 `UNSAT` 时，生成可直接贴给上游 AI 画板工具的逐针指令，写明已核对的连接器位号、物理针号和目标网络名。指令末尾附带实际参数的回归验收命令，CLI 按下例填入本案路径并保留原审查的位号等参数，或附更新工作区后重调 MCP `diff_boards` 的实参。角色待确认时按剧本 B 核对后复跑。

   ```powershell
   python -B -m harness diff-epro2 --host "<主板路径>" --old "<旧版子板路径>" --new "<改后子板路径>" --out-dir out/fix-recheck --json
   ```
