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

同时须保持**认知诚实**：严格区分真实 EDA 导出证据（`eda_verified`）与内置合成基准（`synthetic_benchmark`），并如实标明实物通断状态（`continuity_status`: `unmeasured` / `partial` / `measured` / `failed`）。审阅包中的 `rework_sop.html` 第 6 节支持离线填写全量活跃端子对（含 Y 分支）实测阻值并导出 `continuity-receipt/1` JSON，再经 `python -B -m harness workspace import-continuity` 回导工作区升级通断状态。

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

MCP 服务支持 NDJSON 逐行帧与 `Content-Length` 头部帧（按请求帧格式原样回包），协议版本 `2024-11-05`，暴露以下 5 个工具：

| 工具名 | 必填参数 | 可选参数 | 用途说明 |
| --- | --- | --- | --- |
| `list_scenarios` | 无 | 无 | 列出 3 个 M1 真实嘉立创工程案例（`eda_verified`）与 5 套合成基准（`synthetic_benchmark`） |
| `review_harness` | 无（需至少提供 `case_path`/`order_text`/`scenario` 之一） | `case_path`, `order_text`, `scenario`, `workspace`, `v1_snapshot`, `backend` | 运行 `solve_and_recheck` 与 `render_engineering_summary`；不完整返回 `NEEDS_CONFIRMATION` + `checklist` |
| `check_mating` | `header`, `housing` | `catalog_path` | 调用 `ConnectorCatalog.check_mating` 校验板端座与线端胶壳对插兼容性及告警 |
| `resolve_connector_view` | `part`, `face`, `key_orientation`, `position` | `reference_edge="left"`, `row=1`, `catalog_path` | 调用 `resolve_visual_position` 换算四视角物理孔号，无防呆对称封装返回 `ambiguous_orientation=true` |
| `generate_report` | `out_dir`（及审查输入） | 同 `review_harness` | 先校验 `out_dir` 不得指向或覆盖冻结/源码目录，再原子导出 `8+1` 件离线工程审阅包与 SHA-256 清单 |

> **写保护安全边界**：`generate_report` 严禁向仓库根目录或 `fixtures/`、`exports/`、`pintable/`、`eval/`、`cases/`、`harness/`、`tools/`、`tests/`、`docs/`、`.git/`、`.github/` 及其子目录写入。

---

## 四、 MCP 客户端配置示例（可直接复制）

将以下配置添加到支持 stdio MCP 的客户端配置文件中（将 `cwd` 替换为本仓库根目录绝对路径）：

```json
{
  "mcpServers": {
    "harness-compatibility": {
      "command": "python",
      "args": ["-B", "-m", "harness", "mcp"],
      "cwd": "/path/to/harness-repo"
    }
  }
}
```

Windows PowerShell 环境下也可直接以模块方式启动验证：

```powershell
# 方式 1（推荐统一 CLI 入口）
python -B -m harness mcp

# 方式 2（直接启动 MCP 服务模块）
python -B -m harness.mcp_server
```

---

## 五、 常用 CLI 对照命令

```powershell
# 嘉立创 .epro2 / .eprj3 工程一键无头导出（生成 export.json、*.net 与 SHA256SUMS，供 JlcedaV2Adapter 读入）
python -B -m harness export-jlceda <project_path> --out out/eda-export [--board <name>] [--lceda-exe <path>] [--keep-temp] --json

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

# 导入 rework_sop.html 第 6 节导出的台架导通回执（continuity-receipt/1），升级为 measured / failed
python -B -m harness workspace import-continuity <receipt.json> --case cases/case02_repin.json --out out/review/case02/workspace_measured.json --json

# 运行全链路基准与架构守卫测试
python -B -m harness benchmark
python -B -m unittest tests.test_architecture_guards -v
```
