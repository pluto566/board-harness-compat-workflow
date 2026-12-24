# 来源与许可记录：CyberTrack A1–A4

- 获取日期：2026-12-10（Asia/Shanghai）
- 上游仓库：<https://github.com/miclle/cybertrack>
- 许可：Apache-2.0（随附 `LICENSE`；仓库无独立 `NOTICE`）
- 分支 / 提交：`v2` / `14d9c64030d17bf0f9ac444ff97b3eb5c7103e9f`（2026-11-26）
- 项目说明：96 × 80 mm 四层 ESP32-S3 双履带机器人主板，A1–A4 四个原生嘉立创 EDA 工程

## 版本与来源

| 版本 | 上游目录 | 主要变化 | 导出规模 |
| --- | --- | --- | --- |
| A1 | `hardware/pcb/CyberTrack-A1` | 基础主板，J8 为 5 V `KF128-5.0-2P` | 6 页 / 119 器件 / 79 网络 |
| A2 | `hardware/pcb/CyberTrack-A2` | 增加 J17 摄像头 FPC，J8 仍为 5 V | 8 页 / 150 器件 / 116 网络 |
| A3 | `hardware/pcb/CyberTrack-A3` | 增加 J18–J21 编码器/IMU，J8 仍为 5 V | 9 页 / 169 器件 / 129 网络 |
| A4 | `hardware/pcb/CyberTrack-A4` | 4S 分域供电，J8 改为 `B2P-VH`；新增 J17 摄像头 FPC、J18–J21 编码器/IMU | 12 页 / 218 器件 / 158 网络 |

只复制 A1–A4 四个完整工程目录及它们的无头导出，未取整个 665 MB 仓库中的视频、FreeCAD、Gerber 和第三方资料。`A1/export/`–`A4/export/` 由本仓库 `export-jlceda` 生成并保留原路径。为消除跨版本重复 `.esch2` 造成的字节级冗余，51 个原始上游 `.eprj3`/`.epcb2`/`.esch2`/`.ecfg`/`.epan2` 文件（原 33,906,217 B）已确定性无损归档为 `upstream_eprj3_a1_a4.tar.xz`（950,928 B，按路径排序、`mtime=0`、`mode=0o644`、`uid=gid=0`、USTAR + XZ preset 9，SHA256 `3b9384a2390a81c1b614300f459cd7daa2b6c64ab78a21402ad4f1433a54a496`），校验全部 51 个成员字节与原始 SHA256 完全一致后移除散落副本。原 `roles_a2_a3_j8.csv` 与 `roles_a1_j8.csv` 字节完全相同（SHA256 `e84f26d69daba872846e2ec2eb8a4486ce28bfb540db4f3e75cfd4ac3e2404d5`），已去重合并至 `roles_a1_j8.csv`。

## 无头导出

- 工具：`lceda-pro 4.1.126`
- A1 `export.json` SHA256：`5d7a08384cfdf72c950f33d1049079ee1326ef5e3d1df282e5d1486ddf52df8b`
- A1 `CyberTrack-A1.net` SHA256：`6196faf4b6aea2c6e67a5d5f20126e4c7c84f8aab3ee3cdf0688187042055d13`
- A2 `export.json` SHA256：`6d14ce1b0d45ca423e69922744bb249e191912bc60ee0b94fcab1858970b80d9`
- A2 `CyberTrack-A2.net` SHA256：`44ab9e9b095b8721babe3a29ec37233c6f589b8572494772273acf69b29f721c`
- A3 `export.json` SHA256：`5c71409a5d576ba6f745488ce0e703d781ec1607e144a1029a889c6ed101cdec`
- A3 `CyberTrack-A3.net` SHA256：`283a2ddbd19b32f5e53d9cea501226cf389367f96d1fa3d31609d36429ba4320`
- A4 `export.json` SHA256：`b2dfa06258ba9889930b3fc415855304184b85f9c7cf780b7b6991bb5d1c29e2`
- A4 `CyberTrack-A4.net` SHA256：`4d8bfe9a3014546145a9b4646aa81e4d6dd9320d7ba15dd21409a2fd373ada4f`

导出规模与上游 `hardware/pcb/README.md`、`camera-revision/README.md`、`motion-feedback/README.md`、`power-revision/README.md` 记录的 119/79、150/116、169/129、218/158 一致。

## 文件清单与哈希

完整逐文件 SHA256 见同目录 `SHA256SUMS`（相对本目录路径）。复现：

```powershell
cd evidence/boards/cybertrack_a1_a4
Get-Content SHA256SUMS | ForEach-Object { $h,$n = $_ -split '\s+',2; (Get-FileHash $n -Algorithm SHA256).Hash -ieq $h }
```

## 使用边界

- `workspace.json` 的 `bat5v` / `bat4s` 是 table-only 电池线束端，不是实物板；案例证据等级为 `mixed`。
- A1–A3 的 J8 `KF128-5.0-2P` 未命中内置 catalog，`geometry_verified=False`；A4 的 `B2P-VH` 已命中并通过几何校验。
- 未做实物通断、过压或电池包测试；`continuity_tier=unmeasured`。
- 上游 A1–A4 是目录版本，不是 Git Tag；本目录以 `v2` 分支的 `14d9c64` 为溯源锚点。
