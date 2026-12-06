# 真实工程实测与短板修复验证报告

- **验证日期**：2026-12-06（`Asia/Shanghai`）
- **工具链版本**：嘉立创 EDA 专业版 `4.1.126.e878aa07`（CLI）、Python `3.12.9`（纯标准库零第三方依赖）、Node `v24.15.0`
- **证据口径区分**：
  - `eda_verified`：真实工程经嘉立创 EDA Pro 无头导出（`tools/export_board_v2.js` → `board-export/2`）或真实 KiCad 网表（`KiCadNetAdapter`）解析所得；
  - `mixed`：`evidence/boards/simplefoc_shield_v4/` 端到端兼容审查案例（主机板 `simplefoc_v4` 为 `eda_verified`，配对 Qwiic 子板 `qwiic_std_revA` / `qwiic_swapped_revB` 为显式标注的 `table_only` 针表，线束通断态 `continuity=unmeasured`）；
  - `synthetic_benchmark`：`cases/benchmarks/` 合成压力基准，不冒充真实板卡。

---

## 一、 开源协议边界与本地/入库划分

| 项目 | 来源 / 链接 | 开源协议 | 入库状态 |
| --- | --- | --- | --- |
| Arduino-SimpleFOCShield v4.1 | `https://github.com/simplefoc/Arduino-SimpleFOCShield` · `https://oshwlab.com/the.skuric/project_mzcekczw` | **MIT License** | 最小可复现导出证据与案例入库 `evidence/boards/simplefoc_shield_v4/`（含 `LICENSE` 与 `NOTICE.md`） |
| OpenEMG（MAIN V1.0B & DualBoard v0.01） | `https://github.com/makoshan/OpenEMG` | **CERN-OHL-S v2**（强传染） | **仅本地实测**（不入库） |
| VESC `bldc-hardware`（`BLDC_4.net`） | `https://github.com/vedderb/bldc-hardware` | 仓库未附独立 `LICENSE` 文件（README 声明 CC BY-SA 4.0） | **仅本地实测**（不入库） |
| OSHWHub 6 套工程（见下表 01–06） | 立创开源硬件平台（`oshwhub.com`） | CC-BY-NC-SA 4.0 / 平台开源（含非商用条款或未附独立协议文件） | **仅本地实测**（源文件与导出 JSON/网表仅留本地 `runs/real-eval/`，绝不入库） |

---

## 二、 无头导出规程（`.epro2` / `.eprj3`）

实测确认 `lceda-pro open --path` 支持 `.eprj` / `.eprj2` / `.eprj3` / `.elib`，**不直接支持 `.epro2` 归档包**。串行无头导出规程如下（每次仅开单会话，导出后立即 `session close --destroy`）：

1. 复制源工程至隔离工作目录，对 `.epro2` 启动空会话（`open --headless true`），经本机环回 CORS 服务配合 `eda.sys_ClientUrl.request` 读取文件字节，调用 `eda.sys_FileManager.importProjectByProjectFile(..., { operation: "Offline Client Local Path", fileFormat: "eprj3" })` 转换为 `.eprj3` 目录后关闭空会话；
2. 用 `lceda-pro open --path <*.eprj3> --headless true` 打开工程，`invoke --ext-uuid eda --code-file tools/export_board_v2.js` 导出 `export.json` 与 Protel2 `.net`，最后 `session close --session <id> --destroy`。

---

## 三、 10 套真实工程（23 块板卡）实测统计

| 工程 | 格式 / 适配器 | 板卡 / PCB 名称 | 页数 / 器件 / 网络 | 发现连接器 / 匹配 / 几何通过 | 解析结论与说明 |
| --- | --- | --- | --- | --- | --- |
| `Arduino-SimpleFOCShield v4`（MIT） | `.epro2` / `jlceda-v2` | `SimpleFOCShieldV4.PcbDoc` | 1 / 51 / 60 | 2 / 2 / 2 | **OK**：`CN1` (`SM06B-SRSS-TB`)、`CN2` (`SM04B-SRSS-TB`) 均通过几何校验 |
| `04_stm32f411_car_expansion` | `.epro2` / `jlceda-v2` | `PCB1` | 1 / 60 / 51 | 19 / 19 / 13 | **OK**：`UART1..3`/`I2C1.1..3` 用自定义反转封装 `UART_4pin_VCC`，准确报 `geometry_verified=False` |
| `01_moonpilot_h743_fc_esc`（6 板） | `.epro2` / `jlceda-v2` | `ESC-BOT` / `ESC-TOP` | 2 / 56 / 51 | 0 / 0 / 0 | **OK**：无板对线接插件（焊盘/功率端） |
| ↳ 同工程飞控与电源板 | `.epro2` / `jlceda-v2` | `FC-V2.22` / `V2.41` / `V2.42` / `PowerBoard` | 16 / 429 / 408 | 31 / 31 / 31 | **OK**：31 个 SH1.0 (`ZX-SH1.0-*PWT`) 全部匹配且通过 2D 几何校验 |
| `02_f405_fc_v1_v2_v3`（3 代） | `.epro2` / `jlceda-v2` | `PCB_V1` / `V2.0.1` / `V3.0.0` | 8 / 284 / 270 | 18 / 18 / 18 | **OK**：含底层 (`layer=2`) 贴装 SH1.0 全部匹配并通过几何校验 |
| `05_stm32f407_isolated_plc` | `.epro2` / `jlceda-v2` | `STM32F407_PLC_20260104` | 8 / 323 / 298 | 19 / 0 / 0 | **OK**：全隔离（`TLP291-4` 光耦、`TD541*`/`TDH541*`、`G5Q-14`、数字位号测试点 `1..4`） |
| `03_ethercat_pocketservo_foc`（4 板） | `.epro2` / `jlceda-v2` | `PCB1` / `PCB2` / `PCB3` / `PCB4` | 4 / 168 / 137 | 10 / 3 / 3 | **OK**：过滤 `PCB1`/`PCB2` 4 组同名 `J3` PCB 机械安装孔（`M2孔位`） |
| `06_stm32_ec20_vehicle_can`（3 板） | `.epro2` / `jlceda-v2` | `PCB_01` / `PCB_03` | 1 / 89 / 80 | 18 / 2 / 2 | **OK**：`PCB_03` 为无原理图纯 PCB，兼容处理 |
| ↳ 同工程第 2 块板 | `.epro2` / `jlceda-v2` | `PCB_02` | 1 / 40 / - | - | **拦阻 (`NET_MISMATCH`)**：原工程 `C3.1` 在 PCB 为 `VCCIN_BUS1`、原理图为 `VCCIN_BUS`，真实不同步缺陷被严格拦截 |
| `OpenEMG-MAIN-V1.0B` | `.eprj3` / `jlceda-v2` | `OPEN-EMG-MAIN-V1.0` | 5 / 139 / 110 | 3 / 0 / 0 | **OK**：138 处匿名 `$4N*` 编号差异经引脚集合等价校验通过 |
| `OpenEMG_v0.01_DualBoard`（2 板） | `.epro2` / `jlceda-v2` | `PCB` / `PCB_1` | 9 / 278 / 191 | 6 / 0 / 0 | **OK**：双板独立作用域无位号碰撞（含 32 颗 `ESD401DPYR`） |
| `bldc-hardware`（`BLDC_4.net`） | `.kicad_net` / `kicad` | `BLDC_4.net` | - / 122 / 115 | 10 / 2 / - | **OK**：`P101`/`P3` 匹配 `B4B-PH-K-S`/`B7B-PH-K-S`；晶振 `X2` 已过滤 |

合计 **23 块真实板卡中 22 块全链路解析与追踪通过（0 误报），1 块（`06_stm32_ec20/PCB_02`）精确拦截原工程原理图/PCB 命名网络不同步错误**。

---

## 四、 实测暴露的短板与修复清单

1. **多板工程原理图/网表串板污染（`tools/export_board_v2.js` + `harness/adapters/jlceda_v2.py`）**：
   - 现象：原 `export_board_v2.js` 把所有板原理图打平写入 `schComponents`，且仅导出最后打开的一份 `schNetlistJson`/`Protel2`，导致 `01_moonpilot`、`02_f405`、`03_ethercat`、`06_stm32_ec20`、`OpenEMG DualBoard` 触发 `DUPLICATE_PIN` 或网表错配。
   - 修复：按 `dmt_Board` 的 `schematicUuid` 分组采集并标注每块 PCB 的 `schematicUuid` 与独立 `schNetlistJson`；`JlcedaV2Adapter` 按选中 PCB 精确过滤所属原理图器件与网表。
2. **匿名自动网络编号跨源误报（`harness/adapters/parsers.py` + `jlceda_v2.py`）**：
   - 现象：`OpenEMG MAIN`（`$4N249` vs `$4N68`，138 处）与 `05_stm32f407`（`$1N4` vs `NETR35_2`，267 处）在无命名网络上自动编号不同但拓扑完全一致。
   - 修复：新增 `nets_equivalent`，仅当两侧均为自动匿名网络（`^\$\d*N\d+$` 或 `^NET[A-Za-z0-9]+_[A-Za-z0-9]+$`）且成员引脚集合完全相等时放行；命名网络或拓扑差异仍严格抛出 `NET_MISMATCH`。
3. **PCB-only 机械孔重号与纯数字测试点位号（`parsers.py` + `jlceda_v2.py` + `base.py`）**：
   - 现象：`05_stm32f407` 存在纯数字测试点位号 `1..4`，原 `PROTEL_MEMBER_RE` 拒收；`03_ethercat` `PCB1`/`PCB2` 上 4 个非原理图 `M2孔位` 均命名为 `J3` 触发 `DUPLICATE_COMPONENT`。
   - 修复：`PROTEL_MEMBER_RE` 首字符支持数字；仅对无原理图/网表对应且双侧均匹配机械安装孔正则的重复 PCB 记录去重，并在 `discover_connectors` 过滤晶振（`X*`）与机械安装孔。
4. **JST SH 1.0 mm 系列与真实封装别名/固定脚（`harness/catalog/builtins.py` + `registry.py` + `geometry.py` + `base.py`）**：
   - 依据 [JST SH Datasheet (`eSH.pdf`, p.1-2)](https://www.jst-mfg.com/product/pdf/eng/eSH.pdf) 补齐 `SM02B..SM10B-SRSS-TB` 与 `SHR-02V..10V-S-B`（1.00 mm 节距、50 V / 1.0 A、AWG 28–32、2 枚 `mechanical_only` 固定焊盘），并补齐 JLCEDA 常见封装别名、LCSC 料号及 `(LF)(SN)(P)`/尾号归一化；在 `verify_pcb_pad_geometry` 与 `build_board_artifact` 中隔离 `mechanical_only` 固定脚，避免多出假腔位。
5. **JLCEDA 底层元件镜像旋转约定（`harness/adapters/jlceda_v2.py`）**：
   - 现象：`02_f405` `PCB_V3.0.0` 底层（`layer=2`）SH1.0 连接器呈 X 轴镜像，与 `geometry.py` Y 轴镜像差 180°。
   - 修复：在 `jlceda_v2.py` 中对 `layer="bottom"` 统一做 `(rotation + 180) % 360` 适配（不改 `geometry.py` 刚体库既有契约）。
6. **串联件穿透边界与非 `R` 前缀电阻（`harness/evidence/tracer.py` + `parsers.py`）**：
   - 修复：支持 `+5V`/`3.3VA` 电源轨识别；从 `comp.value` 或 `comp.name` 解析阻值并禁止穿透 `> 1 kΩ` 上下拉/偏置电阻（阻断 `04_stm32f411` `R4`/`R5` 4.7 kΩ 孤岛跨线）；阻断 `DR*` TVS、`10D*` 压敏电阻、错命名为 `L1..L6` 的 LED、`NI`/`NC` 未贴装电阻、以及光耦（`TLP291-4`）/MOSFET/三极管/多脚 ESD 阵列（`USBLC6`/`CH412Z`），同时将 `PULL_SDA`/`PULL_SCL` 识别为旁路电阻而非终端 IC。

---

## 五、 可复现 MIT 案例与验证命令

`evidence/boards/simplefoc_shield_v4/` 保存了 `SimpleFOCShield v4` 的真实导出与 3 组端到端 Qwiic 兼容审查案例（`PASS` / `REPIN` / `UNSAT`）：

```powershell
python -B -m harness review --workspace evidence/boards/simplefoc_shield_v4/workspace.json --case evidence/boards/simplefoc_shield_v4/case_qwiic_reuse.json
python -B -m harness review --workspace evidence/boards/simplefoc_shield_v4/workspace.json --case evidence/boards/simplefoc_shield_v4/case_qwiic_repin.json
python -B -m harness review --workspace evidence/boards/simplefoc_shield_v4/workspace.json --case evidence/boards/simplefoc_shield_v4/case_qwiic_unsat.json
python -B -m unittest tests.test_real_eda tests.test_eda_catalog tests.test_architecture_guards -v
python -B -m unittest discover -s tests
```
