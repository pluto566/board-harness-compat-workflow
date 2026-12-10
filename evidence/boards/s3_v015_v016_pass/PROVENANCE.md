# 来源与许可记录：S3 V015→V016 PASS

- 获取日期：2026-12-10（Asia/Shanghai）
- 上游：<https://github.com/hx23840/S3-PX4-FC>，Release `V016-R2`
- 许可：硬件 CERN-OHL-P-2.0（随附 `LICENSE.md`、`NOTICE.md`、`LICENSES/CERN-OHL-P-2.0.txt`）
- 工程：`S3-PX4-FC-V016-R2.epro2`，SHA256 `e1e5d51f13a05fec77db13b2955941dd7e5e2ccff9886b0dc5ca342fbf651f9a`
- 导出：`lceda-pro 4.1.126`，`export.json` SHA256 `bb5432568880e07477fc110a71272ce2602543f50f2e4ec137f188878c50b9c3`

本目录只复制 S3 导出与本案的 workspace/roles/catalog/harness，不重复上游 `.epro2`；原始 `.epro2` 与许可全文在 `../s3_px4_fc_v016_r2/`。V015 对应 `PCB1`，V016 对应 `FC_LAYOUT_V016_WIP`。

完整逐文件 SHA256 见本目录 `SHA256SUMS`。

## 使用边界

- `rc_4p.csv` 是 table-only 对端，不是实物 RC 接收机；案例证据等级 `mixed`。
- `catalog_sh.json` 是 `user_declared`，没有已核对视角，`geometry_verified=False`。
- 未做实物通断。
