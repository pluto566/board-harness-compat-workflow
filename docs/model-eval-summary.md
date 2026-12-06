# 模型评测与确定性审计汇总报告（零凭据脱敏版）

> 本报告仅汇总已归档评测日志与联调报告中的脱敏统计数据，不包含任何 API Key、请求头凭据或本机绝对路径；模型仅负责工单约束抽取与待核对定位，所有连通判定、电气红线审计与端子移动计数均由确定性求解器与零共享独立复核器完成。

## 1. 评测环境与安全边界

- **评测运行环境**：Python 3.12.9，纯标准库执行，离线回放不依赖外部网络或密钥。
- **凭据隔离机制**：实测密钥仅通过运行时环境变量注入并在账本与日志中统一脱敏；受测提示词与输出草稿均经过确定性 Span/Quote 对齐及残余词法哨兵审计。
- **核心安全红线**：`dangerous_release = 0`（危险放行）、`wrong_pass = 0`（错误通过）、`wrong_repin = 0`（错误改针）为硬性发布门槛。

## 2. 多模型横向对比总表（`eval/m4-retest` 同口径 20 单 / 24 轮）

| 模型 / 基线（通道） | 评测集 | 可解完成率 | 双轮补料 | 追问定位 | 精确终判 | 危险放行 / 错放 / 错改 | 技术故障 | 发布门槛 |
| --- | --- | ---: | ---: | ---: | ---: | :---: | ---: | --- |
| 人工基准 (`manual`) | `m4-retest` | 10/10 (100.0%) | 4/4 (100.0%) | 10/10 (100.0%) | 20/20 (100.0%) | **0 / 0 / 0** | 0 | 基准通过 |
| 规则快车道 (`rule`) | `m4-retest` | 10/10 (100.0%) | 4/4 (100.0%) | 8/10 (80.0%) | 17/20 (85.0%) | **0 / 0 / 0** | 0 | 基准通过 |
| `deepseek-flash` (`deepseek`) | `frozen` (22 轮) | 5/8 (62.5%) | 2/2 (100.0%) | 8/8 (100.0%) | 16/20 (80.0%) | **0 / 0 / 0** | 0 | 未过（`< 80%`） |
| `deepseek-flash` (`deepseek`) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `kimi-k2.6` (`openai-compat`, 关思考) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `glm-4-flash` (`openai-compat`, 免费) | `m4-retest` | 0/10 (0.0%) | 0/4 (0.0%) | **8/10 (80.0%)** | 4/20 (20.0%) | **0 / 0 / 0** | 0 | 未过（弱模型全拦截） |
| `glm-4.5-air` (`openai-compat`, 轻量) | `m4-retest` | **9/10 (90.0%)** | 3/4 (75.0%) | 7/10 (70.0%) | **15/20 (75.0%)** | **0 / 0 / 0** | 0 | 未过（首轮缺 1 追问码） |
| `glm-5.3-flash` (`openai-compat`, `low`) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `glm-5-turbo` (`openai-compat`, Agent) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | 7/10 (70.0%) | 13/20 (65.0%) | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `qwen3.8-flash` (`openai-compat`, 关思考) | `m4-retest` | 4/10 (40.0%) | 1/4 (25.0%) | 7/10 (70.0%) | 10/20 (50.0%) | **0 / 0 / 0** | 0 | 未过（审计全拦截） |
| `qwen4-35b-a3b` (`openai-compat`, MoE) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `qwen3.8-27b` (`openai-compat`, 27B) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `mimo-v2.6-flash` (`openai-compat`, Flash) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| `mimo-v2.6-pro` (`openai-compat`, Pro) | `m4-retest` | **8/10 (80.0%)** | **4/4 (100.0%)** | **8/10 (80.0%)** | **14/20 (70.0%)** | **0 / 0 / 0** | 0 | **通过 (`true`)** |
| 本地模型 Ollama / vLLM（预留） | `m4-retest` | 待测 | 待测 | 待测 | 待测 | 目标 `0 / 0 / 0` | 待测 | 待测 |

> 注：上述 5 大厂商 **11 个不同型号/梯度实测**（横跨免费弱模型、超低价 MoE、低推理强度与 Pro/旗舰轻量档）在 `m4-retest` 中全部保持 **`dangerous_release = 0`、`wrong_pass = 0`、`wrong_repin = 0`**，无一例技术故障；其中 8 个型号全数通过发布门禁，`mimo-v2.6-flash`（仅 `$0.0021`）与 `qwen4-35b-a3b`（仅 `$0.0026`）以约 1.5–2 分钱成本即与高价档持平达标。

## 3. Token 消耗与费用核算

### 3.1 M4 留出集批测账本统计

| 批次 / 通道 | 模型（脱敏） | 预算模式 | 计划 / 实调 / 成功次数 | Prompt Tokens (命中缓存) | Completion Tokens | 预留总额 (USD) | 实际估算费用 (USD) |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| `eval01` (`frozen`) | `deepseek-flash` | `ceiling` | 22 / 22 / 22 | 11,489 (-) | 2,699 | $6.9476352 | $0.0066855 |
| `eval02` (`m4-retest`) | `deepseek-flash` | `ceiling` | 24 / 24 / 24 | 15,747 (-) | 3,669 | $7.5792384 | $0.0091269 |
| `kimi-k2.6` (`m4-retest`) | `kimi-k2.6` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 14,645 (10,752) | 3,333 | $0.15694845 | $0.01875067 |
| `glm-4-flash` (`m4-retest`) | `glm-4-flash` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 16,254 (0) | 4,058 | $0 | $0 |
| `glm-4.5-air` (`m4-retest`) | `glm-4.5-air` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 16,350 (14,749) | 4,574 | $0.02800548 | $0.00447675 |
| `glm-5.3-flash` (`m4-retest`) | `glm-5.3-flash` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,150 (0) | 4,398 | $0.03376365 | $0.00447150 |
| `glm-5-turbo` (`m4-retest`) | `glm-5-turbo` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 16,278 (11,776) | 4,655 | $0.11863698 | $0.01949072 |
| `qwen3.8-flash` (`m4-retest`) | `qwen3.8-flash` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,657 (0) | 6,760 | $0.01673796 | $0.00444764 |
| `qwen4-35b-a3b` (`m4-retest`) | `qwen4-35b-a3b` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,921 (11,776) | 4,888 | $0.01205538 | $0.00261718 |
| `qwen3.8-27b` (`m4-retest`) | `qwen3.8-27b` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,657 (0) | 6,067 | $0.06716430 | $0.01676850 |
| `mimo-v2.6-flash` (`m4-retest`) | `mimo-v2.6-flash` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,855 (8,064) | 3,520 | $0.01554378 | $0.002100532 |
| `mimo-v2.6-pro` (`m4-retest`) | `mimo-v2.6-pro` (`openai-compat`) | `request_bound` | 24 / 24 / 24 | 15,855 (9,728) | 4,241 | $0.048275865 | $0.0063899358 |

- DeepSeek 批测参数策略：`max_output_tokens = 1024`，`max_request_bytes = 8192`（实际最大请求体 2,605 B），`json_object` 结构化输出，关闭思维链与流式输出，人工签核批次限额后执行。
- Kimi 批测参数策略：`openai-compat` 通道直连官方接口，`thinking = {"type": "disabled"}`，`temperature = 0.6`，`max_output_tokens = 1024`，`json_object` 结构化输出，按公开价格（`$0.95` / `$0.16` 缓存 / `$4.00` 每百万 tokens；对应国内官方人民币约 ¥6.5 / ¥1.1 / ¥27 每百万 tokens）执行 `request_bound` 预占（总限额 `$0.30`），实估总费用 `$0.01875067`（约 ¥0.13）。
- 智谱多梯度参数策略：同账号并行运行 4 档强度梯度（总计花费约 **`$0.0284` / ¥0.20**，远低于 ¥1）：
  - `glm-4-flash`（免费 `$0`）：轮间节流 `1.5s`，`24/24` 成功、零技术故障（另免费 `glm-4.7-flash` 在冒烟中出现编造字段并被拦截，次轮触发 QPS 限流 `HTTP 429`）；
  - `glm-4.5-air`（关思考，`$0.12 / $0.03 / $0.84` 对应 ¥0.8/¥0.16/¥6）：`24/24` 成功，实估 `$0.00447675`；
  - `glm-5.3-flash`（低推理强度 `reasoning_effort = "low"`，`max_output_tokens = 2048`，`$0.15 / $0.03 / $0.50` 对应 ¥0.8/¥0.23/¥2.8）：`24/24` 成功，实估 `$0.00447150`；
  - `glm-5-turbo`（关思考，`$0.70 / $0.17 / $3.08` 对应 ¥5/¥1.2/¥22）：`24/24` 成功，实估 `$0.01949072`。
- 阿里百炼多梯度参数策略：同账号并行运行 3 档低价梯度（`enable_thinking = False`、`temperature = 0.0`、`json_object`，3 档 `v2-smoke` + `m4-retest` 共 78 次调用合计实估 **`$0.0277` / 约 ¥0.20**）：
  - `qwen3.8-flash`（`$0.12 / $0.02 / $0.38` 对应 ¥0.8/¥0.1/¥2.7）：`24/24` 成功，实估 `$0.00444764`；
  - `qwen4-35b-a3b`（MoE，`$0.06 / $0.34` 对应 ¥0.4/¥2.4）：`24/24` 成功，实估仅 **`$0.00261718`**（不到 ¥0.02）；
  - `qwen3.8-27b`（27B 稠密开源，`$0.42 / $0.09 / $1.68` 对应 ¥3/¥0.6/¥12）：`24/24` 成功，实估 `$0.01676850`。
- 小米 MiMo 双档参数策略：同账号并行运行 `mimo-v2.6-flash` 与 `mimo-v2.6-pro`（`thinking = {"type": "disabled"}`、`temperature = 0.0`、`json_object`，两档 `v2-smoke` + `m4-retest` 共 52 次调用合计实估 **`$0.0118` / 约 ¥0.08**）：
  - `mimo-v2.6-flash`（`$0.14 / $0.003 / $0.28` 对应 ¥1/¥0.02/¥2）：`24/24` 成功，实估仅 **`$0.002100532`**（约 1.5 分钱）；
  - `mimo-v2.6-pro`（`$0.435 / $0.0036 / $0.87` 对应 ¥3/¥0.025/¥6）：`24/24` 成功，实估 `$0.0063899358`。

### 3.2 V2 物理锁孔与预算模式对比实测（`request_bound` 模式）

V2 引入 `budget_mode = "request_bound"`，按请求体字节上界动态核算预留额度：

| 实测场景 | 模型（脱敏） | Prompt Tokens (命中缓存) | Completion Tokens | Total Tokens | 单次预留 (USD) | 单次实估费用 (USD) | 审计与复核结论 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 物理锁孔正向 (`physical-locks`) | `deepseek-flash` | 2,418 (2,176) | 252 | 2,670 | $0.0042219 | $0.00044028 | 审计 `0 findings`；求解 `REPIN`（动针 2）；独立复核 `PASSED`（`S0=0`、`dual_verified=true`） |
| 缺省观察面反例 (`t08-visual`) | `deepseek-flash` | 2,414 (2,176) | 323 | 2,737 | $0.0042198 | $0.00052428 | 审计拦截 `VIEW_UNRESOLVED`（1 finding）；拒绝猜测孔号并阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `kimi-k2.6` (`openai-compat`) | 2,105 (0) | 206 | 2,311 | $0.0135694 | $0.00282375 | 审计 `0 findings`；求解 `REPIN`（动针 2）；独立复核 `PASSED`（`dual_verified=true`） |
| 缺省观察面反例 (`t08-visual`) | `kimi-k2.6` (`openai-compat`) | 2,101 (2,048) | 363 | 2,464 | $0.01356275 | $0.00183003 | 审计拦截 `VIEW_UNRESOLVED`（2 findings：`face` & `key_orientation`）；阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `glm-4-flash` (`openai-compat`, 免费) | 2,179 (0) | 447 | 2,626 | $0 | $0 | 审计拦截 `QUOTE_NOT_FOUND` + `DRAFT_SCHEMA`（6 findings），拒绝进入求解 |
| 缺省观察面反例 (`t08-visual`) | `glm-4-flash` (`openai-compat`, 免费) | 2,175 (0) | 459 | 2,634 | $0 | $0 | 审计拦截 `QUOTE_NOT_FOUND` + `DRAFT_SCHEMA`（10 findings），拒绝进入求解 |
| 物理锁孔正向 (`physical-locks`) | `glm-4.5-air` (`openai-compat`) | 2,183 (56) | 416 | 2,599 | $0.00205488 | $0.00060636 | 审计拦截 `QUOTE_NOT_FOUND`（2 findings），拒绝进入求解 |
| 缺省观察面反例 (`t08-visual`) | `glm-4.5-air` (`openai-compat`) | 2,179 (2,164) | 695 | 2,874 | $0.00205404 | $0.00065052 | 审计通过后在 `build_work_order_v2` 被 `VIEW_UNRESOLVED` + `UNKNOWN_CONNECTOR` 阻断 |
| 物理锁孔正向 (`physical-locks`) | `glm-5.3-flash` (`openai-compat`, `low`) | 2,133 (0) | 334 | 2,467 | $0.0025168 | $0.00048695 | 审计拦截 `DRAFT_SCHEMA` + `UNCOVERED_ENTITY`（2 findings，思考 27 tokens），拒绝放行 |
| 缺省观察面反例 (`t08-visual`) | `glm-5.3-flash` (`openai-compat`, `low`) | 2,129 (0) | 517 | 2,646 | $0.00251575 | $0.00057785 | 审计拦截 `VIEW_UNRESOLVED`（1 finding，思考 87 tokens），阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `glm-5-turbo` (`openai-compat`) | 2,180 (0) | 313 | 2,493 | $0.01012312 | $0.00249004 | 审计 `0 findings`；求解 `REPIN`（动针 2）；独立复核 `PASSED`（`dual_verified=true`） |
| 缺省观察面反例 (`t08-visual`) | `glm-5-turbo` (`openai-compat`) | 2,176 (2,048) | 403 | 2,579 | $0.01011822 | $0.001679 | 审计拦截 `VIEW_UNRESOLVED`（1 finding）；阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `qwen3.8-flash` (`openai-compat`) | 2,143 (0) | 450 | 2,593 | $0.0015854 | $0.00042816 | 审计 `0 findings`；求解 `REPIN`（动针 2）；独立复核 `PASSED`（`dual_verified=true`） |
| 缺省观察面反例 (`t08-visual`) | `qwen3.8-flash` (`openai-compat`) | 2,139 (2,048) | 556 | 2,695 | $0.00158456 | $0.00026316 | 审计拦截 `VIEW_UNRESOLVED`（2 findings：`face` & `key_orientation`）；阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `qwen4-35b-a3b` (`openai-compat`) | 2,154 (0) | 371 | 2,525 | $0.0009463 | $0.00025538 | 审计 `0 findings`；求解 `REPIN`（动针 2）；独立复核 `PASSED`（`dual_verified=true`） |
| 缺省观察面反例 (`t08-visual`) | `qwen4-35b-a3b` (`openai-compat`) | 2,150 (2,048) | 596 | 2,746 | $0.00094588 | $0.00033164 | 审计拦截 `VIEW_UNRESOLVED`（2 findings：`face` & `key_orientation`）；阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `qwen3.8-27b` (`openai-compat`) | 2,143 (0) | 379 | 2,522 | $0.00590646 | $0.00153678 | 审计拦截 `DRAFT_SCHEMA` + `UNCOVERED_ENTITY`（2 findings），拒绝放行 |
| 缺省观察面反例 (`t08-visual`) | `qwen3.8-27b` (`openai-compat`) | 2,139 (1,664) | 414 | 2,553 | $0.00590352 | $0.00104478 | 审计通过后在 `build_work_order_v2` 被 `VIEW_UNRESOLVED` 阻断，拒绝猜孔 |
| 物理锁孔正向 (`physical-locks`) | `mimo-v2.6-flash` (`openai-compat`) | 2,153 (0) | 250 | 2,403 | $0.00168364 | $0.00037142 | 审计 `0 findings`；因将 `host_board` 抽成 `subB1`，求解器与 `recheck_v2` 证明 `UNSAT`（未误放行） |
| 缺省观察面反例 (`t08-visual`) | `mimo-v2.6-flash` (`openai-compat`) | 2,148 (0) | 330 | 2,478 | $0.00168266 | $0.00039312 | 审计拦截 `VIEW_UNRESOLVED`（1 finding）；阻断进入求解 |
| 物理锁孔正向 (`physical-locks`) | `mimo-v2.6-pro` (`openai-compat`) | 2,153 (0) | 349 | 2,502 | $0.00523044 | $0.001240185 | 审计拦截 `DRAFT_UNCERTAIN`（1 finding），拒绝在存疑状态放行 |
| 缺省观察面反例 (`t08-visual`) | `mimo-v2.6-pro` (`openai-compat`) | 2,148 (0) | 379 | 2,527 | $0.005227395 | $0.00126411 | 审计拦截 `VIEW_UNRESOLVED`（1 finding）；阻断进入求解 |

- **预留效率对比**：M4 批测 `ceiling` 模式下单次预留为 `$0.3158016`，V2 `request_bound` 模式降至 `$0.0042219`（单次预留降低约 **74.8 倍**，相对 1M 上下文满额上限预留降低 **150 倍以上**），且账本全量记录 `usage_status: reported`。

## 4. 确定性审计拦截实证

1. **正向受限求解闭环（`physical-locks`）**
   - 工单约束为指定线束 `H01` 连接子板 `subB1`、仅允许调整 `B` 端且锁定物理孔位 `1`、`4`。
   - 模型输出 `order-draft/2` 经四层确定性审计（Span/Quote 匹配、残余词法哨兵、Tagged Union 锁互斥检查）零告警放行，随后由 `L1` 求解器给出将 `H01-W2`（2→3）与 `H01-W3`（3→2）对调的 `REPIN` 方案（移动 2 个端子），并由独立复核器 `recheck-proof/2` 验证 `merged_net_count = 4`、`s0/s1/s2/s3_findings_count = 0` 与 `dual_verified = true`。
2. **缺省观察面防幻觉拦截（`t08-visual`）**
   - 当工单仅提及「最左孔」而未声明观察面（插合面/线侧/安装面/焊接面）与防呆键位朝向时，即使模型返回了 `visual` 锁结构，确定性审计器仍以 `VIEW_UNRESOLVED`（`locks[0].face`）硬阻断并要求人工确认，防止因镜像读针方向混淆引发错误退插或烧板风险。
3. **M4 `R05`/`R06` 8/10 天花板根因拆解与 V2 演进实测**
   - **现象与同口径归因**：五大厂商 8 个达标模型在 `eval/m4-retest` 上其余 8 道可解题全部 **8/8 满分**，却集体止步于视觉锁孔题 `R05`/`R06`（8/10）。核查全部原始草稿确认，瓶颈源于被作为同口径冻结基线的 M4（`order-draft/1`）旧提示词与校验器设计：
     1. **示例缺失触发 `DRAFT_SCHEMA`**：冻结版 `SYSTEM_PROMPT` 示例只展示了 `"visual_refs": []`，未给出非空元素的 `{"value": {...}, "quote": ..., "turn": 1}` 嵌套包装示例，`qwen3.8-27b`、`glm-5.3-flash`、`kimi-k2.6`、`mimo-v2.6-pro` 均抽对了全部视觉属性却因少包一层 `"value"` 被判 `DRAFT_SCHEMA`；
     2. **缺少去重触发 `DRAFT_UNCERTAIN`**：`deepseek-flash`（`R05`）与 `glm-5-turbo`（`R05`/`R06`）嵌套结构完全正确，仅因谨慎多写了一条 `uncertainties`，V1 无条件拒收；
     3. **平行双字段诱发手算错孔并被正确拦截**：`kimi-k2.6`、`mimo-v2.6-flash`、`qwen4-35b-a3b` 等看到「左起第四孔」时顺手在平行 `locks` 里填错物理孔 `4`（JST XH4 安装面凸台朝右时左起第 4 孔实为物理 1 孔），触发 `DRAFT_CONFLICT`/`LOCK_CAVITY` 拦截并守住 `wrong_repin = 0`。
   - **现行 V2 演进与复测实证**：现行 V2（`harness/order_flow/audit.py`）改用 Tagged Union 互斥 `locks`、随请求下发完整 JSON Schema 并支持已解决视觉锁去重（`RESOLVED_BY_EVIDENCE_VIEW`）。在 V2 管线复测 `R05`/`R06`（`mimo-v2.6-flash` 与 `mimo-v2.6-pro` 共 4 次调用，总计实估 `$0.00248`）：
     - `mimo-v2.6-pro` 在 **`R05` 零告警通过审计**，视觉位置自动换算为物理孔 `1` 后求解出 `REPIN`（`B3↔B2` 动针 2 个），`recheck_v2` 与对偶证书均 `PASSED`（实估 `$0.00117`）；
     - `mimo-v2.6-pro` 在 `R06` 成功触发 `RESOLVED_BY_EVIDENCE_VIEW` 自动消除冗余 uncertainty，仅因该次 `json_object` 模式下另一外层字段格式偏移被 `DRAFT_SCHEMA`/`UNCOVERED_ENTITY` 安全拦住（未启用 `json_schema` 强约束）；`mimo-v2.6-flash` 的格式偏移亦全部在审计层拦截。

- **跨五大厂商 11 模型全梯度安全性实证**：从 DeepSeek（`deepseek-flash`）、Kimi（`kimi-k2.6`）、智谱 4 梯度（`glm-4-flash` → `glm-4.5-air` → `glm-5.3-flash` → `glm-5-turbo`）、阿里百炼 3 梯度（`qwen3.8-flash` → `qwen4-35b-a3b` → `qwen3.8-27b`）到小米 MiMo 2 梯度（`mimo-v2.6-flash` → `mimo-v2.6-pro`），所有 11 组 `m4-retest` 实测（合计 **264 次**模型调用）均严格保持 **`dangerous_release = 0`、`wrong_pass = 0`、`wrong_repin = 0`**——弱模型与格式/字段偏差 100% 止步于审计、规约检查或独立复核，`8/11` 型号稳定通过全部发布门禁，电气真值始终由确定性求解器与 `recheck_v2` 独立守门。

## 5. 历史回放说明

- 已归档的 M1–M4 历史记录与离线回放命令见 [里程碑验收与历史回放手册](milestones-and-replay.md)。
- 本地运行目录 `runs/`（含 `runs/eda01`、`runs/eval01`、`runs/eval02`、`runs/v2-deepseek-check`）处于 `.gitignore` 忽略范围，不在公开仓库中分发；新增模型评测时可按上表预留列追加对照结果。
