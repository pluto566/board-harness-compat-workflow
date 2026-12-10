# 多版本板卡线束兼容审查工作流 V2 — 工程架构与使用手册

- 更新日期：2026-12-10（Asia/Shanghai）
- 异机复验：2026-12-06 在交接后的新机器复跑（Python 3.12.9 / EDA Pro 4.1.126 / Node 24.15.0），记录见 §7
- 适用范围为 `harness/` V2 工程平台，使用 Python 3.12+ 标准库。
- 硬约束声明：
  1. **零模型越权**：大模型仅参与受控工单抽取与基于确定性证明的解释，所有连通判定、电气红线、视角换算、最优改针与独立复核均由纯整数确定性程序完成；
  2. 三个嘉立创基准使用经过核对的 V2 工作区和工单，加载前校验原始证据与基准数据的摘要。
  3. **认知诚实**：所有结果严格区分 `eda_verified`（真实嘉立创/EDA 工程导出）、`synthetic_benchmark`（内置复杂合成基准）与 `table_only`（无 EDA 工程的纯针表），并如实标明 `continuity: unmeasured | partial | measured | failed`。

---

## 1. V1 基线与 V2 工程级能力对比

| 维度 | 首版基线（Git 提交 `74e3ba0`） | V2 工程级平台 |
| --- | --- | --- |
| 板卡与接口规模 | 硬编码 3 板（`mainA/subB0/subB1`）、单连接器 `J1`、4 芯 `1..4` | 任意多板/多连接器、高密 8/16/40/64/256 针、字母数字孔号（`A1..B20`/`SHIELD`）与合法空脚 `NC` |
| 电气与拓扑模型 | 仅 3.3V UART 满配点对点双射 | 多电压域（`mV`）、载流下界（`mA`）、隔离域、差分对/双绞线、多 GND/多电源并联、Y 型 1 对多分支与悬空备用线 |
| 求解算法与复杂度 | 暴力全排列 `O(N!)`，`N > 8` 组合爆炸 | 四层精确求解 L1/L2/L3/L4（稀疏二分匹配/Murty Top-K/带下界 MCMF/B&B/Bitmask Set Cover），64 针 `< 25 ms` |
| 安全红线与复核 | 唯一解等值比对，无电路合并仿真 | 零共享逻辑独立复核器：Union-Find 物理电路仿真 + S0–S3 红线审计 + `O(\|E\|)` 对偶/Hall 数学证书校验（支持多最优解） |
| EDA 与连接器证据 | 单页单 PCB JLCEDA `board-export/1`、仅 `B4B-XH-A` 顶层 0° | `ConnectorCatalog` + 2D 刚体四视角几何 + 多页多 PCB JLCEDA V2 / KiCad / Protel2+BOM / Table-Only + 板内串联件穿透 + 增量 CAS + 台架通断回执 |
| 工单理解与 Provider | 正则背书致 `Model ⊆ Rule`、单点报错、仅 DeepSeek 1M 峰值预留 | 四层防幻觉（Tagged Union 锁 + Safety Lexical Guard）+ 单轮全量澄清 + 增量 Patch/What-if + DeepSeek / OpenAI 兼容 / Local LLM + `request_bound` 降 150× 预留 |
| 工程交付物 | 终端文本与深层 JSON | 8 件原子审阅包：离线交互 HTML/SVG 接线对比图、可打印改针 SOP（含置换环步序）、S0 误插危害矩阵、库存优选与 Set Cover、通断回执模板 |

---

## 2. 分层架构与单一主包边界

### 2.1 V2 主包与冻结案例

- 命令行入口为 `python -B -m harness <subcommand>`。自定义工程通过 `--workspace` 指定 `harness-workspace/2` 清单。
- `cases/benchmarks/verified_eda.json` 记录从 `74e3ba0` 已核验证据导出的 V2 工作区、工单和预期结果。加载时核对该文件的规范 JSON 摘要，并通过 `ReadOnceStore` 核对冻结清单中的原始文件大小和 SHA-256。原 `cases/case01~03.json` 路径仍可直接用于审查。
- 架构测试覆盖求解与复核双向导入隔离、标准库依赖、Python 文件最多 450 行、旧包目录清理以及连接器别名唯一性。
- 历史录制回放按归档引擎指纹选用源码。 [里程碑验收与历史回放手册](milestones-and-replay.md)

### 2.2 模块分层总览
```text
harness/
├── io_utils.py         # 严格 JSON(禁重复键/NaN/孤立代理项)、原子写+fsync、ReadOnceStore、PID/超时目录锁
├── contracts/          # 31 个不可变 @dataclass(frozen=True)，按 base/connector/board/topology/order/workspace/solver 拆分
├── catalog/            # ConnectorCatalog(connector-catalog/1，builtins/builtins_ext/registry/onboarding) + 2D 刚体四视角几何引擎
├── adapters/           # SourceAdapter: jlceda-v2 (+ importlib.resources 内置 assets/export_board_v2.js)、kicad(+ kicad_pcb 纯标准库解析)、protel-bom、table-only、parsers
├── evidence/           # harness-workspace/2 增量 CAS 缓存(cache)、本地信任锚点(workspace)、串联件穿透(tracer)、通断回执(continuity)、工作区脚手架(scaffold)、高置信度协议推断(role_inference)与逐引脚角色确认(role_confirm)
├── solver/             # L1/L2/L3/L4 精确图原语与求解引擎(matching/mcmf/set_cover/l1_bipartite/l2_flow/l3_bnb/engine/matrix/board_diff)、电气红线(electrical/net_eval/protocols/mechanical)与 UNSAT 诊断(diagnostics/relaxation)
├── recheck/            # 独立零共享认证复核子包：circuit(Union-Find)、rules(S0-S3)、certificates(对偶/Hall)、verifier（严禁导入 solver）
├── providers/          # DeepSeek / OpenAI 兼容(json_schema→tool→json_object 协商) / Local(环回白名单) + http_client + ledger
├── order_flow/         # 动态词表(vocabulary)、Schema、规则/LLM 抽取、四层防幻觉审计(audit)、单轮澄清(clarify)、增量对话(dialog/dialog_store)、受控解释(explainer)与评测(eval_v2)
├── reporting/          # 8+1 件确定性审阅包（bundle/matrix_report/sop_views/sop_planner/sop_*/viewer_*/wiring_svg*/stock_report/continuity_template）
│   └── templates/      # 离线静态资源模板（通过 importlib.resources 读取，随包打包，确保生成产物零外链）
├── cli/                # 模块化命令行子命令与 15 工具 MCP stdio 服务
└── __main__.py         # 统一命令行入口 `python -B -m harness <subcommand>`
cases/
├── case01~03_*.json    # 3 个真实嘉立创 M1 工程案例（冻结，evidence_tier="eda_verified"）
└── benchmarks/         # 冻结案例的 V2 数据与 5 套合成工程压力基准
tests/
└── test_*.py           # V2 单元测试、2,304 组合穷举核对与 5 项架构守卫
```

---

## 3. 四层精确求解器、安全红线与零共享认证复核

### 3.1 分层精确求解架构（`harness/solver/`）
- **L1（单端改针 / 多 GND / 空孔 / 锁空孔 / 非等权 / Top-K）**：`flow.min_cost_bipartite_matching`（最短增广路 + Dijkstra + Johnson 精确整数对偶势能）与 `flow.murty_top_k_matching`（Murty 分区 Top-K）；支持 `allow_fix_miswired_protected` 区分“保护正常电源/地线”与“允许拔除错插在电源孔的故障线”。
- **L2（双端 `A+B` 不等权改针 / 并联供电载流下界 / 补线或停靠）**：`flow.min_cost_max_flow`（需求平衡循环流归约 + SSP），按分层整数代价向量 `(action_tier, total_weighted_cost, moved_terminals, cycle_complexity, tie_key)` 全局择优。
- **L3（强耦合约束与复杂拓扑）**：覆盖 Y 型 1 对多分支线束（`len(terminals) >= 3`，`_solve_l3_y_branch` 按各分支端独立执行 L1 最小权匹配并做联合电路规则与 `recheck_v2` 校验；由于属分端贪心路径，不再误标 `optimality_proven=True`，而是明确置 `optimality_proven=False`）、差分对双绞线归属、`max_moved` + 非等权双预算、`max_cavity_span`（跨孔位移动物理跨度约束）与 `repin_mode`（改针模式约束），采用约束传播 + Branch-and-Bound（排序与剪枝现与 `order.cost_model.objective`（`min_moves` / `min_cost`）对齐，以 L1/L2 下界剪枝，默认节点预算 `DEFAULT_L3_NODE_BUDGET = 50000`，支持 CLI `--l3-node-budget` 与 MCP `l3_node_budget` 传入正整数；预算耗尽无可行解返回 `NEEDS_CONFIRMATION` + `SOLVER_BUDGET_EXHAUSTED` 且绝不落入 `UNSAT`，预算耗尽已得可行解则保留可行解并标记 `optimality_proven=False`）。
- **L4（多版本矩阵、最小 SKU 线束族与板卡改版对比）**：`matrix.compute_compat_matrix` 评估全量 `Host × Target × Harness` 兼容与跨版本误插风险；`matrix.solve_fleet_cover` 调用 `flow.exact_set_cover`（固定点支配归约 + Bitmask B&B），支持 `--avoid-s0-mismating` 自动剔除会引发跨板烧板的线束；`board_diff.py`（`diff_board_revisions` + `finalize_board_diff_report`，严禁导入 `harness.recheck`）提供零工单板卡改版对比：比对新旧两版目标板引脚电气变更、旧线束插新板 S0/S1 危害、经 `recheck_v2` 认证的最小改针方案及改后反插旧板告警。
- **精确 UNSAT 诊断（`diagnostics.py`）**：阶段 1 输出紧致 `HallWitness`（`|N(S)| < |S|`）+ QuickXplain 最小冲突板卡子集 + 无源转接板跳线表建议；阶段 2 通过弹性惩罚边输出按工程代价排序的 MCS 松弛建议（换库存 / 提高动针上限 / 开放端别 / 最小解锁孔位）与原子级 MUS。

### 3.2 分层电气安全红线（`electrical.py`）
- **S0 毁伤红线（硬阻断 + 跨版本误插高危告警）**：`PWR↔GND` / `PWR↔SHIELD` / `PWR↔信号` 短路、跨 `isolation_domain` 短接、多 `source` 对抗、电源反极性、超耐压注入（`max(source_max_mv) > min(max_tolerant_mv)`）、电压域错配。
- **S1 电气冲突**：多推挽输出互顶、推挽接地、逻辑欠压、并联载流不足（对比源能力/导线/端子额定电流之和与负载需求）、非隔离信号缺共地回路。
- **S2 协议冲突**：`bus_group`（含可选 `pinmux_group`）错位、`UART/SPI/I2C/CAN/RS485/USB/LVDS/GPIO/PWM/ADC` 方向错配、差分极性反接或未走同双绞线、有源脚误接 `NC`。
- **S3 机械与策略冲突**：胶壳系列/键位/孔数不配对、单孔超 `max_crimps`、线规超出端子 AWG 范围、违反锁孔/禁动端/预算。

### 3.3 零共享逻辑独立认证复核子包（`harness/recheck/`）
`harness/recheck/`（`circuit.py / rules.py / certificates.py / verifier.py`）与 `harness/solver/` 实行**双向零导入隔离**（由 `tests/test_architecture_guards.py` 以 AST 强制守卫），完全独立执行：
1. 重读落盘 `candidate-wiring/2` JSON 并核验 SHA-256 与机械守恒；
2. 内置独立 `_UnionFind` 构建物理合并电路图 `G = G_host ∪ G_harness ∪ G_targets`，独立审计全部 S0–S3 红线并计算 `before_hazards` / `after_hazards`；
3. 独立重算 `moved_terminals`、锁孔（含空孔锁）、端别权限、保护策略与 `total_cost`；
4. **数学证书核验**：对 `PASS/REPIN` 以 `O(|E|)` 验证 `DualCertificate` 互补松弛条件（兼容多等价最优解）；对 `UNSAT` 独立验证 `HallWitness` 与不可行性，拦截任何篡改、假通过或虚假无解。

### 3.4 历史实测性能与回归数据（2026-12-06 合包前，Python 3.13.15 纯标准库）
- **Golden Parity 回归**：M1 全部 3 个案例及 `2,304` 组全量穷举组合（`4! × 16 × 2 × 3`）与 V1 独立 oracle **2,304 / 2,304 零差异**且全过 `recheck_v2`。
- **图原语极限基准**（现 `tests/test_flow.py`）：64-pin 稀疏匹配 **0.52 ms**、256-pin 稀疏匹配 **1.13 ms**、64-target Set Cover **1.65 ms**；64-pin 端到端 `solve_v2 + recheck_v2` 合计 **44.81 ms**（`dual_verified=True`）。
- **统一基准套件实测**（现命令行 `python -B -m harness benchmark`，8/8 认证通过）：

| 场景 | 证据等级 | 判定 | 层级 | 选用线束 | 动针 | 求解 (ms) | 复核 (ms) | 证书 | S0/S1 风险数 |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | --- | ---: |
| `case01_reuse` | `eda_verified` | `PASS` | L1 | `H01` | 0 | 0.98 | 7.20 | `dual=OK` | 0 |
| `case02_repin` | `eda_verified` | `REPIN` | L1 | `H01` | 2 | 1.37 | 49.83 | `dual=OK` | 1 |
| `case03_unsat` | `eda_verified` | `UNSAT` | L1 | `-` | - | 2.77 | 1.29 | `hall=OK` | 1 |
| `industrial_16pin_mixed` | `synthetic_benchmark` | `REPIN` | L1 | `H16_STD` | 6 | 6.33 | 23.73 | `dual=OK` | 4 |
| `y_branch_dual_daughter` | `synthetic_benchmark` | `REPIN` | L3 | `H_Y_DUAL_01` | 2 | 2.87 | 7.47 | `UF=OK` | 1 |
| `both_end_weighted_repin` | `synthetic_benchmark` | `REPIN` | L2 | `H8_STOCK_B` | 2 | 6.63 | 17.86 | `UF=OK` | 1 |
| `high_density_40pin_benchmark` | `synthetic_benchmark` | `REPIN` | L1 | `H40_PARTIAL_37W` | 5 | 14.51 | 25.35 | `dual=OK` | 2 |
| `fleet_set_cover_matrix` | `synthetic_benchmark` | `PASS` | L1 | `HF_01` | 0 | 4.92 | 8.63 | `dual=OK` | 8 |

---

## 4. 连接器知识库、EDA 适配器与证据引擎

### 4.1 Connector Catalog、2D 刚体几何与动态安全接入（`harness/catalog/`）
- **精干高频内置规格**（`builtins.py` + `builtins_ext.py`，均为 `evidence_tier="datasheet_verified"`）：
  - **JST 系列**：`XH`（2.50 mm，2–10P，`B*B-XH-A` ↔ `XHP-*`）、`PH`（2.00 mm，2–10P，`B*B-PH-K-S` ↔ `PHR-*`）、`SH`（1.00 mm，2–10P，`SM*B-SRSS-TB` ↔ `SHR-*V-S-B`）、`GH`（1.25 mm，2–10P，`BM*B-GHS-TBT` ↔ `GHR-*V-S`）、`ZH`（1.50 mm，2–10P，`B*B-ZR` ↔ `ZHR-*`）、`VH`（3.96 mm，2–6P，`B*P-VH` ↔ `VHR-*N`）；
  - **Molex 系列**：`Micro-Fit 3.0`（3.00 mm，2×2–2×8，`43045-*` ↔ `43025-*`）、`PicoBlade`（1.25 mm，2–10P，`53047-*` ↔ `51021-*`）；
  - **IDC & KF2510**：`IDC 2.54`（2×5/2×10/2×20，`DC3-*P` ↔ `FC-*P`）、`KF2510`（2.54 mm，2–8P，`KF2510-*A` ↔ `KF2510-*Y`）；
  - **5.08 mm 接线端子**：`KF301`（2–8P 螺钉端子，无防呆对称 `symmetric_ambiguous=True`）与 `2EDGK-5.08`（2–8P 带防呆插拔，`2EDGR-5.08-*P` ↔ `2EDGK-5.08-*P`）；
  - **XT 电源连接器**：`XT30`（`XT30-M` ↔ `XT30-F`）与 `XT60`（`XT60-M` ↔ `XT60-F`）；
  - **通用 2.54 mm 排针 / 排母**：`HDR`（`HDR-1XN` / `HDR-2XN`，2–20P）与 `FHDR`（`FHDR-1XN` / `FHDR-2XN`，2–20P，`symmetric_ambiguous=True`）。
  - 支持 `connector-catalog/1` 自定义 JSON 合并（含 `A1..B20`、`SHIELD` 等字母数字孔号）；MPN / LCSC 编号 / 封装别名均可检索；`check_mating` 校验公母、孔数、节距与键位配对。
- **一句话 / AI 安全接入自定义连接器（`onboarding.py`）**：
  - 支持通过 MCP `draft_connector_from_eda`（`readOnlyHint=true`）或 CLI `harness catalog draft-from-eda` 从嘉立创 `export.json` 或 KiCad `.kicad_net`/`.kicad_pcb` 自动抽取连接器几何草案，剔除机械固定脚并归一化竖放单排行号（`rows=1`、`row=1`、`col=1..N`），再由 MCP `register_connector`（`readOnlyHint=false`）或 CLI `harness catalog add` 将自定义连接器写入 `connector-catalog/1` JSON（可选绑定 `workspace.json` 的 `catalogs` 列表），随后即可直接被 `check_mating` / `resolve_connector_view` / `review_harness` 使用。
  - **安全红线**：`register_connector` 与 `workspace_init` 写入路径严格受 `PROTECTED_OUTPUT_DIR` 写保护；动态接入规格强制打标 `evidence_tier="user_declared"`；未显式提供已核对 `views`（或 `polarized=False`）时默认强制 `symmetric_ambiguous=True` 并附告警，绝不靠模型猜测视角方向。
- **几何换算与防呆保护**：`verify_pcb_pad_geometry` 以整数 µm 校验顶/底层贴装镜像与 0/90/180/270° 旋转（已用 M1 `exports/mainA/export.json` 真实焊盘坐标核对通过）；`resolve_visual_position` 支持 4 个观察面（`mounting_surface / solder_side / mating_face / wire_side`）× 4 个参考边（`left / right / top / bottom`）。无防呆对称封装（如通用排针/排母、`KF301` 或缺省视角的用户声明连接器）一律返回 `ambiguous_orientation=True` 并拒绝仅凭视角解析，强制要求丝印 1 脚或物理孔号。

### 4.2 多源 EDA 适配器（`harness/adapters/`）
| 适配器 | 输入 | 证据等级 | 要点 |
| --- | --- | --- | --- |
| `jlceda-v2` | 现行多页多 PCB 导出脚本 `tools/export_board_v2.js`（`board-export/2`），兼容读取 M1/M2 冻结脚本 `tools/export_board.js` 产出的 `board-export/1` | `eda_verified` | 多页原理图合并、多 PCB 须显式指定（否则 `AMBIGUOUS_PCB`）、BOM/MPN/LCSC/DNP、网表 SHA-256、原理图 JSON / Protel2 / PCB 三路网络交叉核验 |
| `kicad` | `.kicad_net` + 同目录同名 `.kicad_pcb`（或 `workspace.json` `"pcb"` 字段，纯标准库 S-expression 解析）+ CSV/JSON 角色表 | `eda_verified` | `unconnected-(…)` 识别为 NC，支持 DNP；`.kicad_pcb` 解析器件层别/坐标/旋转与焊盘坐标（屏幕 Y 轴翻转至几何坐标系），解锁 KiCad 2D 刚体几何与底层镜像防反校验 |
| `protel-bom` | 通用 Protel2 `.net`（Altium / JLCEDA / OrCAD）+ CSV BOM | `eda_verified` | 字母数字位号与引脚（如 `J101-A1`、`U_MCU1-PB12`） |
| `table-only` | CSV / JSON 针表 | **`table_only`** | 恒标 `geometry_verified=False`，不冒充 EDA 证据 |

### 4.3 增量 CAS 证据引擎（`harness/evidence/`）
- `harness-workspace/2` 清单按板卡独立生成 `BoardArtifactV2`，缓存键包含源文件摘要、适配器版本与 Catalog 摘要；单板变更仅重验该板，其余命中缓存。缓存文件须有本地信任锚点（`UNAPPROVED_ARTIFACT` 防篡改）。
- **板内链路穿透追踪**：从连接器焊盘穿透串联电阻 / 0 Ω / 磁珠 / 保险丝至终端 IC 引脚；旁路去耦电容、TVS/ESD、测试点；不穿越 DNP 器件，也不会把上拉/下拉电阻误穿入电源/地轨。与针表不一致即 `TOPOLOGY_CONFLICT` / `ENDPOINT_NET`，要求人工确认。
- **工作区初始化与 `roles.csv` 协议预填硬门禁（`scaffold.py` / `role_inference.py` / `roles_editor.html` / `role_confirm.py`）**：`workspace_init`（MCP）/ `workspace init`（CLI，支持 `--assist-llm`）与零工单主入口 `diff-epro2` 从 EDA 导出生成 `workspace.json`、`harness_*.json`、`roles_*.csv` 及离线单文件交互确认页 `roles_editor.html`；`role_inference.py` 基于网络名、引脚名与穿透终端引脚高置信度预填协议与方向并标记 `confirm_status = SUGGESTED_CONFIRM`，参考电平/耐压仅在确定性规则/IC 知识库或受控 LLM 草案给出依据时预填（载流保留 `TODO`，绝不自动确认）；工程师可在 `roles_editor.html` 核对并导出 `role-confirmations/1` JSON 后经 `confirm-roles --from-file`（或 MCP `confirm_board_roles` 传入 `confirmations_file` / `confirmations`）逐引脚显式升级为 `CONFIRMED` 并绑定 `role_table`，严禁空清单或通配符自动放行，否则 `parse_role_table` 确定性抛出 `UNCONFIRMED_ROLE_TABLE` 硬拦截。
- **台架通断回执**：`continuity-receipt/1` 导入后，通断等级按 `unmeasured → partial → measured` 诚实升级；出现断路、超阻或未声明短路则为 `failed`。审阅包附带可直接回导入的 `continuity_receipt_template.json`。

### 4.4 证据链怎么读

以主板 A 的连接器 `J1` 第 2 脚为例，先查板内连接，再按物理孔位核对线束端子。

| 证据 | 可回查的内容 |
| --- | --- |
| [Protel2 网表](../exports/mainA/mainA.net) | `MAIN_TX` 连接 `J1-2` 与 `U1-3`。 |
| [嘉立创 PCB 导出](../exports/mainA/export.json) | `J1` 的 2 号焊盘接到 `MAIN_TX`，横坐标为 `309.2 mil`。 |
| [独立针表](../pintable/board_endpoints.csv) | 主板 A 的 `J1` 第 2 孔接 MCU 的 `U1.3`，是 UART 发送端。 |
| [JST 针号资料](connector-jst-xh4.md)与 [H01 库存线序](../pintable/harnesses/H01.json) | 对照 JST 数据手册第 2、5 页核对安装面和插合面的针号，再确认 H01 的 2 号孔对应导体 W2。 |

---

## 5. 工单流与 Provider

### 5.1 四层防幻觉工单流（`harness/order_flow/`）
1. **受控抽取**：规则快车道 + 结构化 Patch + 模型抽取（Schema 与词表由 `WorkspaceEvidenceV2` 动态生成，无 4 芯 / `H01` / `H02` 硬编码）。
2. **确定性审计**：Span/Quote 唯一定位、残余文本高危词法哨兵（拦截遗漏的否定 / 条件 / 疑问 / 孤立实体与 Prompt Injection），允许口语泛化而不要求被正则全量背书，从而消除 `Model ⊆ Rule` 的天花板。
3. **Tagged Union 锁**：`physical | empty | visual | signal` 互斥，结构上杜绝同一句同时写入相对位置与物理孔号；视角换算只由 Catalog 完成。
4. **人工确认门 + 确定性求解 + 受控解释**：单轮一次聚合全部缺料问题并附候选答案；`dialog` 支持增量 `PatchOp`、分支修订、`whatif` 对比（调用真实 `solve_v2` + `recheck_v2`）与离线回放；`explain_with_llm` 仅作 Explain-Only，逐项回检 verdict / 孔号 / 线号 / 动针数，漂移则回退确定性模板。

### 5.2 插件化 Provider（`harness/providers/`）
`deepseek`、`openai-compat`（`json_schema → tool_calling → json_object` 协商降级）、`local`（Ollama / vLLM / llama.cpp，强制环回地址白名单）。`budget_mode="request_bound"` 以请求体字节数作为 token 上界，相对 1M 上下文峰值预留降低 150 倍以上且仍不超支（保留 `ceiling` 兼容模式）。统一凭据脱敏、`open("xb")+fsync` 预占账本与内容寻址回放缓存。**模型输出从不进入电气判定。**

---

## 6. 工程交付物与 CLI 快速上手

### 6.1 审阅包内容（`export_review_bundle`，原子写出）
`audit_summary.json`（含各文件 SHA-256）、`compat_matrix.md/.csv`（Before→After 矩阵 + 跨版本误插 S0/S1/S2 分级）、`rework_sop.md/.html`（现场工位级交互 SOP：料号、`resolve_connector_views` 过滤 `mechanical_only` 固定脚并按真实物理 `x_um` 排序的插合面 vs 线侧双视角、锁孔与电源/地禁动红框、置换环退插步序、展示 `AWG` 与 `terminal_parts` 压接端子料号并在异线径对调时给出告警、改前高危警示、通断点检与回执导出）、`wiring_viewer.html`（单文件离线工位级交互接线台：Before/After/Diff、四视角切换、板版本切换、点击针脚弹出证据链抽屉）、`stock_recommendation.md`、`continuity_receipt_template.json`（当由 `diff-epro2` 导出时另附 `diff_report.json` 与 `diff_report.md`）。

### 6.2 命令（统一以 `python -B -m harness` 为前缀）
退出码：`0` PASS/REPIN、`1` 基准认证失败、`2` 参数/IO/复核失败、`3` UNSAT、`4` NEEDS_CONFIRMATION。

首次运行 `diff-epro2` 后，在输出目录的 `workspace/roles_editor.html` 核对引脚并导出确认清单。用 `--confirmations` 提交清单并复跑。可用 `--inherit-old-roles` 指定上一版已确认的角色表，用 `--assist-llm` 启用整板草案辅助。

```powershell
# 零工单端到端主入口（.epro2/.eprj* 或已导出目录 -> 脚手架 -> roles_editor.html 确认门禁 -> 求解复核与审阅包）
python -B -m harness diff-epro2 --host <主板> --old <旧版子板> --new <新版子板> --out-dir out/diff_run [--confirmations <role-confirmations.json>] [--old-target-conn J1 --new-target-conn J2] [--l3-node-budget <N>] --json
# 全链路基准：3 个 eda_verified 真实 M1 案例 + 5 套 synthetic_benchmark（期望 8/8 认证通过）
python -B -m harness benchmark

# 真实 M1 工程证据：求解 + 独立复核 + 工程摘要（支持 --l3-node-budget <N>）
python -B -m harness review --case cases/case02_repin.json [--l3-node-budget <N>]

# 零工单板卡改版对比工作流（支持 --l3-node-budget <N>）
python -B -m harness diff-boards --host <h> --old-target <old> --new-target <new> [--l3-node-budget <N>] --json

# 一键审阅包（report 支持 --out-dir 与 --report-dir 别名及 --l3-node-budget；review 与 dialog confirm 使用 --report-dir）
python -B -m harness report --case cases/case02_repin.json --out-dir <输出目录> [--l3-node-budget <N>]
python -B -m harness report --scenario industrial_16pin_mixed --report-dir <输出目录>

# 多版本矩阵与最小线束族
python -B -m harness matrix --scenario fleet_set_cover_matrix
python -B -m harness fleet  --scenario fleet_set_cover_matrix --avoid-s0-mismating

# 连接器知识库、视角换算与自定义连接器接入
python -B -m harness catalog check-mating B4B-XH-A XHP-4
python -B -m harness catalog view B4B-XH-A --face mounting_surface --key boss_right --pos 1
python -B -m harness catalog draft-from-eda exports/mainA/export.json --ref J1 --json
python -B -m harness catalog add --out out/custom_catalog.json --part MY-CONN-4P --series MY-SERIES --gender header --circuits 4 --pitch-mm 2.54 --json

# MCP 自检与服务（15 工具，22/22 checks）
python -B -m harness mcp --doctor
python -B -m harness mcp

# 工作区脚手架、角色确认、增量工单对话与通断回执导入
python -B -m harness workspace init --out-dir out/my_ws --host main=exports/mainA --target sub=exports/subB0 --harness-id H01 [--assist-llm] --json
python -B -m harness confirm-roles --workspace out/my_ws --from-file out/my_ws/role_confirmations.json --json
python -B -m harness dialog start --order-id T01 --text "<工单文本>"
python -B -m harness workspace import-continuity <receipt.json>

# 冻结针表组合的独立复核
python -B -m unittest tests.test_solver_eda -v
```

通过 `pip install --no-build-isolation .` 安装后，可在仓库外使用 `harness` 和 `harness-mcp`。wheel 自带 V2 报告资源、嘉立创导出脚本和基准数据。单独安装时运行五个合成基准或传入工程路径。三个真实 EDA 基准还要求本地冻结证据。

### 6.3 历史独立验收记录（2026-12-06 合包前，Python 3.13.15 纯标准库）
> 下表保留合包重构前双包阶段（`harness/` + `harness_v2/`）的原始验收记录；合包后新机全量复验见 §7.5。
| 验证项 | 命令 | 退出码 | 结果 |
| --- | --- | ---: | --- |
| 零破坏核查 | `git diff --name-only` | 0 | 空（`harness/`、`tools/export_board.js`、`fixtures/`、`exports/`、`pintable/`、`eval/`、`runs/` 零改动） |
| 全量单元测试 | `python -B -m unittest discover -s tests` | 0 | **158/158 PASS**（既有 M1–M4 75 项 + 新增 V2 83 项，耗时 27.841s） |
| M1/M2 核心回归 | `python -B -m harness regress --suite core` | 0 | `CORE PASS (28/28)`，2,304 组合复核零差异 |
| M3 对话回归 | `python -B -m harness regress --suite dialog` | 0 | `38/38 PASS` |
| V2 全链路基准 | `python -B -m harness_v2 benchmark` | 0 | **8/8 认证通过**（3 项 `eda_verified` + 5 项 `synthetic_benchmark`） |
| 边界与离线安全 | AST 与产物核查 | 0 | `recheck.py` 零导入求解器内部模块；`harness_v2/` 0 第三方依赖、0 硬编码凭据；生成 HTML 0 外链 |
| 前端离线 HTML/SVG 视觉与交互复验 | 浏览器实景复验 | 0 | **4/4 页通过**（`m1-case02`、`industrial-16pin`、`hd-40pin` 的 `wiring_viewer.html` 与 `rework_sop.html`，0 console 报错、0 外链、标签零碰撞、S0 高亮与镜像读针方向核验通过） |

### 6.4 认知诚实与已知限制
- `eda_verified` 仅指 EDA 导出层面的连通证据；现有 M1/M2 样例工程为官方工具生成的简化封装，**实物通断仍为 `unmeasured`**，须通过台架回执升级。
- `synthetic_benchmark` 为工程压力基准，不对应任何真实产品，不得作为真实板卡结论引用。
- `fleet --scenario fleet_set_cover_matrix --avoid-s0-mismating` 返回退出码 `3`（INFEASIBLE）属预期：共享胶壳在 5V/12V 反接板间使全部库存线束触发 S0 过滤；不带该开关则 4 个 SKU 覆盖 6 组板卡并标注 S0 误插风险。
- 当时用 M4 引擎回放 M3 的 `runs/orders/T08-m3-accept/r003` 返回 `1`，因为两次运行的 `_engine_id()` 不同。复跑使用 `runs/m4/remediation/history/m3` 中的归档源码。 [里程碑验收与历史回放手册](milestones-and-replay.md)
- **L3 搜索节点预算与目标对齐语义**（默认 `50000` 节点，可通过 CLI `--l3-node-budget` 或 MCP `l3_node_budget` 配置）：L3 B&B 排序与剪枝现与 `order.cost_model.objective`（`min_moves` / `min_cost`）对齐；预算耗尽且未找到可行解时返回 `NEEDS_CONFIRMATION`（附 `SOLVER_BUDGET_EXHAUSTED`），严禁静默落入 `UNSAT` 或伪造 `HallWitness`；预算耗尽但已找到可行解时保留可行解并显式标记 `optimality_proven=False`（全局最优性尚未获数学证明）。
- **Y 型多分支当前求解范围**：`_solve_l3_y_branch` 当前按各分支端独立执行 L1 最小权匹配（分端贪心路径）并做联合电路规则与 `recheck_v2` 校验，尚未实现跨分支双端联合全局优化，因此不再误标 `optimality_proven=True`，而是明确置 `optimality_proven=False`。

## 7. 异机交接复验（2026-12-06，新机器）

目的：确认工作区整体迁移到新机器后，M1–M4 冻结基线与 V2 扩展行为不变，并补做两项真实环境实测。
环境：Python **3.12.9**、Node.js **v24.15.0**、嘉立创 EDA Pro **4.1.126.e878aa07**（V2 仍为零第三方依赖）。

### 7.1 历史冻结基线与 V2 回归（2026-12-06 合包前新机实测）

| 验证项 | 命令 | 退出码 | 结果 |
| --- | --- | ---: | --- |
| 全量单元测试 | `python -B -m unittest discover -s tests` | 0 | **158/158 PASS**（9.06 s） |
| M1/M2 核心回归 | `python -B -m harness regress --suite core` | 0 | `CORE PASS (28/28)`，2,304 组合差异 `0/0/0` |
| M3 对话回归 | `python -B -m harness regress --suite dialog` | 0 | `38/38 PASS` |
| M2 快照离线回放 | `python -B -m harness regress --suite core --snapshot runs/eda01` | 0 | `CORE PASS (41/41)`，`runs/.eda-trust` 本地信任锚点校验通过 |
| V2 全链路基准 | `python -B -m harness_v2 benchmark` | 0 | **8/8 认证通过**（3 `eda_verified` + 5 `synthetic_benchmark`） |
| 审阅包导出 | `report` × 3（case02 / industrial_16pin_mixed / high_density_40pin_benchmark） | 0 | 每包 9 个文件，资源型外链 0 |
| 多版本矩阵 | `fleet` / `fleet --avoid-s0-mismating` | 0 / 3 | 4 SKU 覆盖 6 组 / 过滤后 `INFEASIBLE`（预期） |

### 7.2 真实 EDA 导出复验（`tools/export_board_v2.js`）

对 `fixtures/boards/mainA` 的**副本**（写入 `runs/v2-eda-check/`，冻结资产零修改）执行 `open --headless → invoke tools/export_board_v2.js → session close`：

- 退出码 `0`，耗时 13.1 s；产物 `board-export/2`：`errors: []`、`editorVersion 4.1.126`；
- 图页 `P1`、PCB `PCB1`、原理图器件 3 / PCB 器件 3 / 焊盘 10，Protel2 网表 1394 B 且 SHA-256 与导出元数据一致；
- `JlcedaV2Adapter` 判定为 `eda_verified`、`geometry_verified=True`；J1 四孔：1=`3V3`→U1.1、2=`MAIN_TX`→U1.3、3=`MAIN_RX`→U1.4、4=`GND`→U1.2；
- 与冻结的 `exports/mainA`（`board-export/1`）逐项对比：针号、网络、料号、几何校验与层别全部一致。

### 7.3 真实 DeepSeek Provider 联调（`request_bound`）

- 模型 `deepseek-flash`（返回同名），`json_object` 模式，单次调用；usage 2418 prompt（缓存命中 2176）+ 252 completion，预估费用 **$0.00044**，账本 `usage_status: reported`；
- 工单「用 H01 只接子板 B1。只准动 B 端。锁住 B 端的 1、4 号孔。」经确定性审计 **0 findings**，规范化为 `subB1/J1/B`、physical 锁 1/4、仅动 B 端、仅 `H01`；
- 求解 **`REPIN`**（`H01-W2` 2→3、`H01-W3` 3→2，动针 2），独立复核（并查集 S0–S3 红线仿真 + 对偶证书）通过；
- 反例对照：原文「锁住 B 端最左孔」未给观察面与防呆朝向时，模型输出的 visual 锁被审计以 `VIEW_UNRESOLVED` 拦截，验证"视觉位置只由 Catalog 换算"的防线有效；
- 账本、回放缓存与报告只落 `runs/`；密钥仅从环境变量读取，产物中泄漏扫描 0 命中。

### 7.4 认知诚实边界

- §7.2 的 `eda_verified` 仍只到 EDA 导出层：`docs/2026-12-04-首轮验证.md` 的工程由官方工具生成的简化封装构成，**实物通断恒为 `unmeasured`**，未经台架回执不得升级；
- `cases/benchmarks/` 五套场景仍为 `synthetic_benchmark`，不构成任何真实板卡结论。

### 7.5 架构模块化拆解与合包回归（2026-12-06，Python 3.12.9）

完成单文件拆解、`harness/recheck/` 双向隔离、双包合并至单一 `harness/`（M1–M4 下沉至 `harness/legacy/`）与架构守卫测试后，实测结果如下：

| 验证项 | 命令 | 退出码 | 结果 |
| --- | --- | ---: | --- |
| 全量单元测试 | `python -B -m unittest discover -s tests` | 0 | **162/162 PASS**（`tests/legacy/` 75 项 + 现行单测 83 项 + `test_architecture_guards.py` 4 项） |
| 全链路基准 | `python -B -m harness benchmark` | 0 | **8/8 认证通过**（3 `eda_verified` + 5 `synthetic_benchmark`） |
| M1/M2 基线核心回归 | `python -B -m harness legacy regress --suite core` | 0 | `CORE PASS (28/28)`，2,304 组合差异 `0/0/0` |
| M2 快照离线回放 | `python -B -m harness legacy regress --suite core --snapshot runs/eda01` | 0 | `CORE PASS (41/41)` |
| M3 对话回归 | `python -B -m harness legacy regress --suite dialog` | 0 | `38/38 PASS` |
| 原 M1 兼容脚本 | `python tools/check_evidence.py` / `python tools/solve.py` | 0 / 0 | `EVIDENCE PASS` / `CASES PASS (3/3)`（两脚本零修改） |
| 架构守卫与体量核查 | `python -B -m unittest tests.test_architecture_guards -v` | 0 | 4/4 PASS：`solver/`↔`recheck/` 零互导、零第三方依赖、主包与 `cases/benchmarks/` 最大单文件 **448 行**（`≤ 450`）、零双包残留 |
