# 来源与许可记录：OptoChess UART A/B

- 获取日期：2026-12-10（Asia/Shanghai）
- 上游：<https://github.com/linbing-wolf/optochess-v2>
- 许可：MIT（随附 `LICENSE`）
- 工程目录：`hardware/optochess-v2-uart-cases/case-A`、`case-B`
- 导出：`lceda-pro 4.1.126`
- A `optochess-v2.net` SHA256：`e9cffa70b20641109c66ce0f40ca9aae68332b37ef594b1ec0050b2ef14b62f6`
- B `optochess-v2.net` SHA256：`b6931f64eccc6a3711df096503f033ee863d65987cfd67f7addbb03d51f064b6`

`case-A/`、`case-B/` 保持上游原样（仅移除与 `boards/a/export/optochess-v2.net` 字节相同的副本 `case-A/uart-A-reopened.net`）；`boards/*/export/` 为本仓库无头导出；`docs-uart-cases.md` 是上游案例说明。未被引用的重复角色表 `roles_opto_j1.csv`（与 `roles_opto_a.csv` 字节相同）已移除。完整逐文件 SHA256 见本目录 `SHA256SUMS`。

## 使用边界

- A/B 是故意接反/修复的受控夹具，不是产品版本；展示时必须标注。
- `pi_3p.csv` 是 table-only 树莓派 UART 端，不是实物。
- 未做实物通断；案例证据等级 `mixed`。
