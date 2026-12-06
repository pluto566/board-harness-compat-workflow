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
2. **对称无防呆封装强制拒判**：对于无防呆对称连接器（如 `HDR-1X4`、`HDR-2X4` 等 `symmetric_ambiguous=true` 器件），`resolve_connector_view` 会确定性返回：
   - `resolved: false`
   - `ambiguous_orientation: true`
   遇到此结果时，Agent **必须停下来要求用户提供 PCB 丝印 1 脚标识或直接指定物理孔号**，严禁猜方向。

---

## 三、 MCP 工具清单与用途

MCP 服务（`harness-compatibility-mcp v2.0.0`）支持 NDJSON 逐行帧与 `Content-Length` 头部帧（按请求帧格式原样回包），支持协议版本 `2024-11-05`、`2025-03-26`、`2025-06-18`（未知版本回退 `2024-11-05`），完整响应 `initialize`、`ping`、`resources/list`、`resources/templates/list`、`prompts/list`、`logging/setLevel`、`notifications/cancelled`、`tools/list` 与 `tools/call`。

共暴露以下 **10 个**工具（全部附带 MCP `annotations`：`readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`）：

| 工具名 | 只读 (`readOnlyHint`) | 必填参数 | 可选参数 | 用途说明 |
| --- | --- | --- | --- | --- |
| `list_scenarios` | `true` | 无 | 无 | 列出 3 个 M1 真实嘉立创工程案例（`eda_verified`）与 5 套合成基准（`synthetic_benchmark`） |
| `review_harness` | `true` | 无（需至少提供 `case_path`/`order_text`/`scenario` 之一） | `case_path`, `order_text`, `scenario`, `workspace`, `v1_snapshot`, `backend` | 运行 `solve_and_recheck` 与 `render_engineering_summary`；不完整返回 `NEEDS_CONFIRMATION` + `checklist` |
| `check_mating` | `true` | `header`, `housing` | `catalog_path` | 调用 `ConnectorCatalog.check_mating` 校验板端座与线端胶壳对插兼容性及告警 |
| `resolve_connector_view` | `true` | `part`, `face`, `key_orientation`, `position` | `reference_edge="left"`, `row=1`, `catalog_path` | 调用 `resolve_visual_position` 换算四视角物理孔号，无防呆对称封装返回 `ambiguous_orientation=true` |
| `compat_matrix` | `true` | 无 | `hosts`, `targets`, `harnesses`, `host_connector_ref`, `target_connector_ref`, `repin` 及审查输入 | 生成 `K×M×N` 多版本板卡兼容矩阵与跨版本 S0/S1/S2 误插危害评估 |
| `fleet_cover` | `true` | 无 | `pairs`, `harnesses`, `avoid_s0_mismating` 及审查输入 | 求解覆盖全部目标配对的最小 SKU 线束族（Exact Set Cover），支持防 S0 误插过滤 |
| `generate_report` | `false` | `out_dir`（及审查输入） | 同 `review_harness` | 先校验 `out_dir` 非冻结/源码目录且 `recheck_v2` 通过，再原子导出 `8+1` 件离线工程审阅包 |
| `dialog_step` | `false` | `action`, `order_id` | `orders_root`, `from_rev`, `text`, `patches`, `branch`, `scenarios`, `persist_branches`, `approve_digest`, `report_dir` 及审查输入 | 有状态多轮工单流（`start`/`resume`/`whatif`/`confirm`），强制校验 `orders_root` 写保护与 `approve_digest` / `recheck_v2` 门禁 |
| `import_continuity` | `false` | `receipt_path` | `candidate_path`, `out_path` 及工作区输入 | 导入 `continuity-receipt/1`，支持传入 `candidate_path`（`candidate-wiring/2`）将 `REPIN` 改后拓扑升级为 `measured` |
| `export_jlceda` | `false` | `project_path`, `out_dir` | `board`, `lceda_exe`, `file_type`, `keep_temp` | 无头调用嘉立创 EDA Pro 导出 `.epro2`/`.eprj*` 为 `export.json` 与 Protel2 网表 |

> **写保护安全边界**：`generate_report`、`dialog_step`（`orders_root` 与 `report_dir`）、`import_continuity`（`out_path` 父目录）、`export_jlceda`（`out_dir`）及 CLI `workspace init`（`--out-dir`）均严禁向仓库根目录或 `fixtures/`、`exports/`、`pintable/`、`eval/`、`cases/`、`harness/`、`tools/`、`tests/`、`docs/`、`.git/`、`.github/` 及其子目录写入。

---

## 四、 MCP 诊断、配置生成与客户端接入

仓库已内置一键诊断与国内外 **10 类常用 Agent 客户端**（国外：`claude-code`、`codex`、`cursor`、`antigravity`、`cline`；国内：`dsh`、`workbuddy`、`kimi`、`zcode`、`minimax`）配置生成器（详见 [多 Agent 接入指南与横向评测卷](docs/agent-integration-guide.md)）：

```powershell
# 一键诊断 3 档协议握手、6 项标准方法/通知、10 工具注解与 5 项安全冒烟（预期 16/16 checks PASS）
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

也可通过根目录 `pyproject.toml`（纯标准库 PEP 621，零第三方依赖）注册 `harness` 与 `harness-mcp` 命令后使用：

```powershell
# 离线可编辑安装（无需联网）
pip install -e . --no-build-isolation

# 启动 MCP stdio 服务（任选一种）
python -B -m harness mcp
python -B -m harness.mcp_server
harness-mcp
```

---

## 五、 常用 CLI 对照命令

```powershell
# 嘉立创 .epro2 / .eprj3 工程一键无头导出（生成 export.json、*.net 与 SHA256SUMS，供 JlcedaV2Adapter 读入）
python -B -m harness export-jlceda <project_path> --out out/eda-export [--board <name>] [--lceda-exe <path>] [--keep-temp] --json

# 从嘉立创 / KiCad 导出工程自动生成自建工作区与初版针表脚手架（未确定电气角色保留 TODO 占位）
python -B -m harness workspace init --out-dir out/my_ws --host main=exports/mainA --target sub=exports/subB0 --harness-id H01 --json

# 列出内置基准场景
python -B -m harness workspace scenarios --json

# 审查 M1 真实工程案例（PASS / REPIN / UNSAT）
python -B -m harness review --case cases/case01_reuse.json --json
python -B -m harness review --case cases/case02_repin.json --json
python -B -m harness review --case cases/case03_unsat.json --json

# 连接器对插校验与四视角物理孔号换算
python -B -m harness catalog check-mating B4B-XH-A XHP-4 --json
python -B -m harness catalog view B4B-XH-A --face wire_side --key boss_left --pos 1 --json

# 一键导出完整离线工程审阅包（输出到仓库外或 out/ 等非受保护目录）
python -B -m harness report --case cases/case02_repin.json --out-dir out/review/case02 --json

# 导入 rework_sop.html 第 6 节导出的台架导通回执（REPIN 案例附带 --candidate candidate.json），升级为 measured / failed
python -B -m harness workspace import-continuity <receipt.json> --case cases/case02_repin.json --candidate out/review/case02/candidate.json --out out/review/case02/workspace_measured.json --json

# 运行全链路基准与架构守卫测试
python -B -m harness benchmark
python -B -m unittest tests.test_architecture_guards -v
```
