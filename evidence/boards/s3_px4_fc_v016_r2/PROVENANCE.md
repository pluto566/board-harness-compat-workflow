# 来源与许可记录：S3-PX4-FC V016-R2

- 获取日期：2026-12-10（Asia/Shanghai）
- 上游仓库：<https://github.com/hx23840/S3-PX4-FC>
- 发布版本：Release `V016-R2`，发布于 2026-09-11
- 仓库 `main` 下载时 HEAD：`7a1ae588bd3723b1bdcd53625a7a375c6a14fd68`（2026-09-14）
- 项目说明：ESP32-S3 飞控板，含 ESC、接收机、GNSS、摄像头等板对线接口，EasyEDA Pro 工程

## 许可

按上游 [LICENSE.md](LICENSE.md) 的内容分类授权：

| 内容 | 许可 | 随附全文 |
| --- | --- | --- |
| 电路、PCB、硬件几何与制造文件（含 `.epro2`） | CERN-OHL-P-2.0（宽松，非传染） | `LICENSES/CERN-OHL-P-2.0.txt` |
| 程序与工具 | MIT | `LICENSES/MIT.txt` |
| 文档与图片 | CC BY 4.0 | `LICENSES/CC-BY-4.0.txt` |

再分发硬件设计数据时保留本目录的 `LICENSE.md`、`NOTICE.md` 与许可全文，并标注对上游的修改。

## 获取方式与校验

资产经 `gh release download V016-R2 --repo hx23840/S3-PX4-FC` 下载；上游 `SHA256SUMS` 覆盖的 4 个资产全部校验通过。本地去重整理时已移除未使用的 `S3-PX4-FC-V016-R2-Gerber.zip`（原始哈希保留在下表供溯源），并将原 `s3_rc_gnss_ports/` 与 `s3_v015_v016_pass/` 合并进本目录以共享唯一 `export/` 与许可全文；当前目录全量清单见本目录 `SHA256SUMS`。

| 文件 | 字节 | SHA256 |
| --- | ---: | --- |
| `S3-PX4-FC-V016-R2.epro2` | 777568 | `e1e5d51f13a05fec77db13b2955941dd7e5e2ccff9886b0dc5ca342fbf651f9a` |
| `S3-PX4-FC-V016-R2-BOM.csv` | 1711 | `7e9ca1bdfdea5630993a33d40246ba98c570b80e4b51d4c07b69df30bd3e432b` |
| `S3-PX4-FC-V016-R2-CPL.csv` | 2133 | `212489d8719377da3a702d9e38b38efcf01ce47a2de406cf3f909a00014b5187` |
| `S3-PX4-FC-V016-R2-Gerber.zip`（本地已移除，未使用） | 234207 | `42fdbb3a180dc68ba301ac610e757ebdac488f87b8c057f237e8563a835dc387` |
| `SHA256SUMS`（上游） | 369 | `1eb8c00b89be4d214651b0f89c33c8526765cce1a3971a363f931003a113f11d` |
| `LICENSE.md` | 1417 | `8fcdf29c5b12b6464ad0b238f10a3fdd89e657b2b054d457022afbbe0aeca52b` |
| `NOTICE.md` | 1397 | `9e857850a744a001b3ef2cc92538ce4f44a1f50c79c44cbb045319e3c6128fd4` |
| `LICENSES/CERN-OHL-P-2.0.txt` | 8855 | `eeecc593866fa1c3b80189c7e3dc0ceb77740557fa92f81771f891cc54c579cb` |
| `LICENSES/MIT.txt` | 1083 | `2bb1f756a16236aa37052d5d6019e9726d40ad58fb1704571750af5d300f5b15` |
| `LICENSES/CC-BY-4.0.txt` | 17023 | `d557539df68e771cc1eedcc91d13f70fca930e508d11eedcafa4b15db49e3744` |

复现校验（在仓库根目录）：

```powershell
cd evidence/boards/s3_px4_fc_v016_r2
Get-Content SHA256SUMS | ForEach-Object { $h,$n = $_ -split '\s+',2; (Get-FileHash $n -Algorithm SHA256).Hash -ieq $h }
```

## 合并后的工作区布局

本目录现同时承载原 `s3_v015_v016_pass/` 与 `s3_rc_gnss_ports/` 案例，全部共享根目录唯一 `export/`（无 `..` 路径）：

- `workspace_v015_v016.json`：V015（`PCB1`）→ V016（`FC_LAYOUT_V016_WIP`）J5 改版对比，使用 `v015_v016_pass/harness_H01.json` 及共享的 `rc_gnss_ports/{catalog_sh4.json,rc_4p.csv,roles_s3_j5.csv}`；说明见 [v015_v016_pass/CASE.md](v015_v016_pass/CASE.md)。
- `workspace_j5.json`：S3 J5 RC 4P 多端口验证，使用 `rc_gnss_ports/{catalog_sh4.json,rc_4p.csv,roles_s3_j5.csv,harness_j5.json}`；说明见 [rc_gnss_ports/CASE.md](rc_gnss_ports/CASE.md)。
- `workspace_j6.json`：S3 J6 GNSS 8P 多端口验证，使用 `rc_gnss_ports/{catalog_sh8.json,gnss_8p.csv,roles_s3_j6.csv,harness_j6.json}`；说明见 [rc_gnss_ports/CASE.md](rc_gnss_ports/CASE.md)。
- 原重复的 `boards/s3/export/`、`catalog_sh.json`（与 `catalog_sh4.json` 字节一致）、`rc_4p.csv`、`roles_s3_j5.csv`、`LICENSE.md`、`NOTICE.md`、`LICENSES/CERN-OHL-P-2.0.txt` 已去重移除。

## 使用边界

- `rc_gnss_ports/rc_4p.csv`、`rc_gnss_ports/gnss_8p.csv` 是 table-only 模块针表，不是实物；案例证据等级为 `mixed`。
- `rc_gnss_ports/catalog_sh4.json`、`rc_gnss_ports/catalog_sh8.json` 是 `user_declared`，没有已核对视角，`geometry_verified=False`。
- 未做实物通断。

## 包结构与已知限制

- `.epro2` 是 ZIP 归档，内含 `project2.json`（`editorVersion=3.2.166`，标题 `S3-PX4-FC`）和 `S3-PX4-FC.epru`（工程实体）。
- 本目录未取 `S3-PX4-FC-assembly-preview.mp4`（4.5 MB 演示视频），不影响工程导出；上游 `SHA256SUMS` 本身也不含该文件。
- 无头导出需本机 `lceda-pro`：`python -B -m harness export-jlceda <本目录>/S3-PX4-FC-V016-R2.epro2 --out out/eda-export/s3_px4_fc`。

## 无头导出结果（2026-12-10）

`lceda-pro 4.1.126` 导出成功，退出码 0，产物已复制到 `export/`：

| 产物 | 字节 | SHA256 |
| --- | ---: | --- |
| `export/export.json` | 1480594 | `bb5432568880e07477fc110a71272ce2602543f50f2e4ec137f188878c50b9c3` |
| `export/S3-PX4-FC-V016-R2.net`（Protel2） | 94031 | `d3ccfe9433e4b3b71ac0699b324243b7fa9d147e2792ffcfebfc298cb6526a42` |

导出概况：schema `board-export/2`，16 个原理图页，162 个原理图器件，2 块 PCB（`FC_LAYOUT_V016_WIP`、`PCB1`，各 81 器件），`errors=[]`。

已知短板：用内置 catalog 对每块 PCB 发现 8 个候选连接器（J1–J8），但 `catalog_matched=0`。JLCEDA 封装 `WAFER-SH1.0-4P/5P/6P/8PWB` 尚未登记为 SH1.0 别名，需补 catalog 才能做几何校验与角色匹配。

2026-12-10 用临时脚本在内存中补 `WAFER-SH1.0-*PWB` 别名后复测（未改仓库代码）：8 个候选中 6 个命中 SH1.0（J1/J4–J8），`geometry_verified` 全部为 True，针数为 6/5/4/8/4/4；J2 `TYPE-C-31-M-12` 与 J3 `TF-01A` 不是板对线连接器，保持未匹配。`J5` 为 RC UART、`J6` 为 GNSS（UART+I2C+PPS）、`J7` 为摄像头 UART、`J4` 为四路 ESC 输出，均从真实网络名可读。
