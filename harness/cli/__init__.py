"""Unified command-line interface for the engineering harness compatibility platform.

Entry point: `python -B -m harness <subcommand> ...`

Exit codes:
  0 — PASS / REPIN / verified success
  1 — benchmark certification failure
  2 — CLI argument, I/O, validation, or independent recheck failure
  3 — UNSAT (mathematically certified infeasible)
  4 — NEEDS_CONFIRMATION (missing/ambiguous constraints or unapproved confirmation gate)
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence

from ..io_utils import ConfirmationRequiredV2, LockError
from ..mcp_config import SUPPORTED_CLIENTS
from ..order_flow import DialogV2Error
from ..recheck import RecheckErrorV2
from .cmd_catalog import _cmd_catalog
from .cmd_dialog import _cmd_dialog
from .cmd_export import _cmd_export_jlceda
from .cmd_legacy import _cmd_legacy, run_legacy_cli
from .cmd_matrix import _cmd_fleet, _cmd_matrix
from .cmd_mcp import _cmd_mcp
from .cmd_quickstart import register_quickstart_subparser
from .cmd_review import _cmd_benchmark, _cmd_diff_boards, _cmd_report, _cmd_review
from .cmd_roles import _cmd_confirm_roles
from .cmd_workspace import _cmd_workspace
from .common import (
    EXIT_BENCHMARK_FAIL,
    EXIT_ERROR,
    EXIT_NEEDS_CONFIRMATION,
    EXIT_OK,
    EXIT_UNSAT,
    M1_BENCHMARK_CASES,
    VERDICT_EXIT_CODES,
    _emit_error,
    _emit_json,
    solve_and_recheck,
)


def _add_evidence_args(parser: argparse.ArgumentParser) -> None:
    grp = parser.add_argument_group("证据源（默认加载 M1 真实证据；三选一）")
    grp.add_argument("--v1-snapshot", default=None, help="V1 M1/M2 快照目录路径（经 legacy_bridge 加载）")
    grp.add_argument("--trusted-id", default=None, help="M2 快照信任锚点 SHA-256")
    grp.add_argument("--workspace", default=None, help="V2 harness-workspace/2 清单 JSON 路径")
    grp.add_argument("--cache-dir", default=None, help="增量 CAS 板卡缓存目录")
    grp.add_argument("--trust-root", default=None, help="本地信任锚点目录")
    grp.add_argument("--scenario", default=None, help="内置复杂合成基准场景名称（cases/benchmarks）")


def _add_order_args(parser: argparse.ArgumentParser) -> None:
    grp = parser.add_argument_group("工单输入")
    grp.add_argument("--case", default=None, help="案例/工单 JSON 路径（支持 V1 case*.json 或 V2 order-draft/2）")
    grp.add_argument("--order", default=None, help="自然语言工单文本")
    grp.add_argument("--order-file", default=None, help="自然语言工单文本文件路径")
    grp.add_argument("--order-id", default=None, help="覆盖工单编号")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -B -m harness",
        description="多版本板卡线束兼容审查工作流（纯 Python 确定性求解、独立认证与工程交付套件）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. review
    p_rev = sub.add_parser("review", help="执行确定性求解、独立认证复核与工程摘要输出")
    _add_evidence_args(p_rev)
    _add_order_args(p_rev)
    p_rev.add_argument("--backend", default="stdlib_exact", help="求解后端（默认 stdlib_exact）")
    p_rev.add_argument("--l3-node-budget", type=int, default=None, help="L3 分支定界最大搜索节点预算（默认 50000）")
    p_rev.add_argument("--candidate-out", default=None, help="候选线序 JSON 输出路径")
    p_rev.add_argument("--report-dir", default=None, help="导出完整审阅包目录（含 HTML/SVG/SOP/矩阵）")
    p_rev.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_rev.set_defaults(handler=_cmd_review)

    # 2. matrix
    p_mat = sub.add_parser("matrix", help="生成多版本兼容与跨版本 S0/S1/S2 误插危害矩阵")
    _add_evidence_args(p_mat)
    p_mat.add_argument("--hosts", default=None, help="逗号分隔主板 ID 列表")
    p_mat.add_argument("--targets", default=None, help="逗号分隔目标板 ID 列表")
    p_mat.add_argument("--harnesses", default=None, help="逗号分隔库存线束 ID 列表")
    p_mat.add_argument("--host-conn", default=None, help="主板连接器位号（默认自动推断）")
    p_mat.add_argument("--target-conn", default=None, help="目标板连接器位号（默认自动推断）")
    p_mat.add_argument("--host-end", default=None, help="主板端别（默认自动推断）")
    p_mat.add_argument("--target-end", default=None, help="目标板端别（默认自动推断）")
    p_mat.add_argument("--repin", action="store_true", help="对每组配对额外运行改针前后对比")
    p_mat.add_argument("--out-dir", default=None, help="导出 compat_matrix.md/.csv 目录")
    p_mat.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_mat.set_defaults(handler=_cmd_matrix)

    # 3. fleet
    p_fl = sub.add_parser("fleet", help="求解最小 SKU 线束族覆盖（Set Cover）")
    _add_evidence_args(p_fl)
    p_fl.add_argument("--pairs", default=None, help="逗号分隔 host:target 配对列表（默认全量/场景目标）")
    p_fl.add_argument("--harnesses", default=None, help="逗号分隔候选库存线束 ID 列表")
    p_fl.add_argument("--avoid-s0-mismating", action="store_true", help="剔除会触发跨版本 S0 烧板误插的线束")
    p_fl.add_argument("--host-conn", default=None, help="主板连接器位号")
    p_fl.add_argument("--target-conn", default=None, help="目标板连接器位号")
    p_fl.add_argument("--out", default=None, help="结果输出文件路径（.md 或 .json）")
    p_fl.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_fl.set_defaults(handler=_cmd_fleet)

    # 4. report
    p_rep = sub.add_parser("report", help="一键原子导出完整工程审阅包（HTML/SVG/SOP/矩阵/库存/回执模板）")
    _add_evidence_args(p_rep)
    _add_order_args(p_rep)
    p_rep.add_argument(
        "--out-dir",
        "--report-dir",
        dest="out_dir",
        required=True,
        help="审阅包输出目录（支持 --out-dir / --report-dir）",
    )
    p_rep.add_argument("--backend", default="stdlib_exact", help="求解后端")
    p_rep.add_argument("--l3-node-budget", type=int, default=None, help="L3 分支定界最大搜索节点预算（默认 50000）")
    p_rep.add_argument("--with-fleet", action="store_true", help="同时计算并附加最小 SKU 线束族 Set Cover 方案")
    p_rep.add_argument("--avoid-s0-mismating", action="store_true", help="Set Cover 启用防 S0 误插过滤")
    p_rep.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_rep.set_defaults(handler=_cmd_report)

    # 5. dialog
    p_dlg = sub.add_parser("dialog", help="多轮增量工单对话、结构化 Patch、What-if 假设分析与不可变审计回放")
    dlg_sub = p_dlg.add_subparsers(dest="dialog_cmd", required=True)

    def _add_dialog_common(sp: argparse.ArgumentParser) -> None:
        _add_evidence_args(sp)
        sp.add_argument("--orders-root", default="runs/v2_orders", help="工单修订账本根目录")
        sp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_ds = dlg_sub.add_parser("start", help="创建工单首轮修订 r001")
    _add_dialog_common(p_ds)
    p_ds.add_argument("--order-id", required=True, help="工单编号")
    p_ds.add_argument("--text", default=None, help="首轮自然语言工单文本")
    p_ds.add_argument("--text-file", default=None, help="首轮工单文本文件")
    p_ds.add_argument("--patch", action="append", default=[], help="结构化 PatchOp JSON 或文件路径（可重复）")
    p_ds.add_argument("--extractor", choices=("rule", "structured"), default=None, help="抽取方式")
    p_ds.set_defaults(handler=_cmd_dialog)

    p_dr = dlg_sub.add_parser("resume", help="在既有修订上增量补料或分叉")
    _add_dialog_common(p_dr)
    p_dr.add_argument("--order-id", required=True, help="工单编号")
    p_dr.add_argument("--from", dest="from_rev", required=True, help="起点修订号（如 r001）")
    p_dr.add_argument("--reply", default=None, help="自然语言补充/修改文本")
    p_dr.add_argument("--reply-file", default=None, help="补充文本文件")
    p_dr.add_argument("--patch", action="append", default=[], help="结构化 PatchOp JSON 或文件路径（可重复）")
    p_dr.add_argument("--branch", default=None, help="可选分支名（创建 r001-<branch>）")
    p_dr.add_argument("--extractor", choices=("rule", "structured"), default=None, help="抽取方式")
    p_dr.set_defaults(handler=_cmd_dialog)

    p_dw = dlg_sub.add_parser("whatif", help="基于真实 solve_v2 + recheck_v2 运行多假设对比")
    _add_dialog_common(p_dw)
    p_dw.add_argument("--order-id", required=True, help="工单编号")
    p_dw.add_argument("--from", dest="from_rev", required=True, help="基准修订号")
    p_dw.add_argument("--scenario-patch", action="append", required=True, help="假设场景 name=PatchJSON（可重复）")
    p_dw.add_argument("--persist-branches", action="store_true", help="将假设场景落盘为独立修订分支")
    p_dw.set_defaults(handler=_cmd_dialog)

    p_dc = dlg_sub.add_parser("confirm", help="确认完备修订并运行确定性求解与独立认证")
    _add_dialog_common(p_dc)
    p_dc.add_argument("--order-id", required=True, help="工单编号")
    p_dc.add_argument("--from", dest="from_rev", required=True, help="待确认修订号")
    p_dc.add_argument("--approve-digest", default=None, help="非交互确认摘要 SHA-256")
    p_dc.add_argument("--yes", action="store_true", help="自动确认（用于脚本测试）")
    p_dc.add_argument("--report-dir", default=None, help="确认后同时导出完整工程审阅包目录")
    p_dc.set_defaults(handler=_cmd_dialog)

    p_dp = dlg_sub.add_parser("replay", help="离线回放核验修订链、语义版本与求解结果一致性")
    _add_dialog_common(p_dp)
    p_dp.add_argument("revision_dir", help="待回放修订目录路径")
    p_dp.set_defaults(handler=_cmd_dialog)

    # 6. catalog
    p_cat = sub.add_parser("catalog", help="连接器知识库查询、对插校验与四视角几何换算")
    cat_sub = p_cat.add_subparsers(dest="catalog_cmd", required=True)

    def _add_cat_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--catalog", default=None, help="附加自定义 connector-catalog/1 JSON 文件")
        sp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_cl = cat_sub.add_parser("list", help="列出已登记连接器料号")
    _add_cat_common(p_cl)
    p_cl.add_argument("--series", default=None, help="按系列过滤（如 XH / PH / Micro-Fit 3.0）")
    p_cl.set_defaults(handler=_cmd_catalog)

    p_cs = cat_sub.add_parser("show", help="查看单个连接器详细规格")
    _add_cat_common(p_cs)
    p_cs.add_argument("part", help="料号 / LCSC 编号 / 封装别名")
    p_cs.set_defaults(handler=_cmd_catalog)

    p_cm = cat_sub.add_parser("check-mating", help="检查板端座与线端胶壳机械/键位对插兼容性")
    _add_cat_common(p_cm)
    p_cm.add_argument("header", help="板端座料号")
    p_cm.add_argument("housing", help="线端胶壳料号")
    p_cm.set_defaults(handler=_cmd_catalog)

    p_cv = cat_sub.add_parser("view", help="按 2D 刚体几何换算视觉位置到物理孔号")
    _add_cat_common(p_cv)
    p_cv.add_argument("part", help="连接器料号")
    p_cv.add_argument("--face", required=True, choices=("mounting_surface", "solder_side", "mating_face", "wire_side"))
    p_cv.add_argument("--key", required=True, help="防呆朝向（如 boss_right / latch_top）")
    p_cv.add_argument("--pos", required=True, type=int, help="1-based 视觉位置编号")
    p_cv.add_argument("--edge", default="left", choices=("left", "right", "top", "bottom"), help="起算参考边")
    p_cv.add_argument("--row", default=1, type=int, help="1-based 排号")
    p_cv.set_defaults(handler=_cmd_catalog)

    p_ca = cat_sub.add_parser("add", help="安全登记自定义连接器（强制 user_declared，缺视角强制对称警告）")
    p_ca.add_argument("--out", required=True, help="输出 connector-catalog/1 JSON 路径（受写保护校验）")
    p_ca.add_argument("--part", required=True, help="连接器料号（MPN）")
    p_ca.add_argument("--series", required=True, help="连接器系列名")
    p_ca.add_argument("--gender", required=True, choices=("header", "housing", "plug", "receptacle"), help="公母/形态")
    p_ca.add_argument("--circuits", required=True, type=int, help="电气回路/针数")
    p_ca.add_argument("--rows", default=1, type=int, help="排数（默认 1）")
    p_ca.add_argument("--pitch-um", default=None, type=int, help="节距（微米 um）")
    p_ca.add_argument("--pitch-mm", default=None, type=float, help="节距（毫米 mm）")
    p_ca.add_argument("--manufacturer", default="Generic", help="厂商名称")
    p_ca.add_argument("--mounting", default=None, help="安装方式（默认 tht_vertical / cable_free）")
    p_ca.add_argument("--voltage-mv", default=50000, type=int, help="额定耐压（mV，默认 50000）")
    p_ca.add_argument("--current-ma", default=1000, type=int, help="额定载流（mA，默认 1000）")
    p_ca.add_argument("--key-feature", default="unverified_keying", help="防呆特征（如 latch_top / slot_top）")
    p_ca.add_argument("--keying-code", default=None, help="防呆键位编码")
    p_ca.add_argument("--polarized", action=argparse.BooleanOptionalAction, default=True, help="是否具备极性防呆")
    p_ca.add_argument("--anti-reverse", action=argparse.BooleanOptionalAction, default=None, help="是否具备防反插")
    p_ca.add_argument("--mating-part", action="append", default=[], help="对配料号（可重复）")
    p_ca.add_argument("--terminal-part", action="append", default=[], help="压接端子料号（可重复）")
    p_ca.add_argument("--alias", action="append", default=[], help="封装别名（可重复）")
    p_ca.add_argument("--lcsc", default=None, help="立创商城编号")
    p_ca.add_argument("--citation", action="append", default=[], help="规格书出处（可重复）")
    p_ca.add_argument("--views-json", default=None, help="已核对 ViewTransform JSON 数组或文件路径")
    p_ca.add_argument("--cavities-json", default=None, help="自定义 CavitySpec JSON 数组或文件路径")
    p_ca.add_argument("--workspace", default=None, help="可选绑定的 workspace.json 路径")
    p_ca.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_ca.set_defaults(handler=_cmd_catalog)

    p_cd = cat_sub.add_parser("draft-from-eda", help="从 JLCEDA export.json 或 KiCad .kicad_net 抽取连接器草案")
    p_cd.add_argument("source", help="嘉立创 export.json / 导出目录或 KiCad .kicad_net 路径")
    p_cd.add_argument("--ref", required=True, help="目标连接器位号（如 J1）")
    p_cd.add_argument("--pcb-name", default=None, help="多 PCB 时指定 PCB 名称")
    p_cd.add_argument("--pcb-uuid", default=None, help="多 PCB 时指定 PCB UUID")
    p_cd.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_cd.set_defaults(handler=_cmd_catalog)

    # 7. workspace
    p_ws = sub.add_parser("workspace", help="V2 工作区证据核验、台架通断回执导入与基准场景查询")
    ws_sub = p_ws.add_subparsers(dest="workspace_cmd", required=True)

    p_wv = ws_sub.add_parser("verify", help="验证 harness-workspace/2 清单与增量 CAS 缓存")
    p_wv.add_argument("manifest", help="workspace manifest JSON 路径")
    p_wv.add_argument("--cache-dir", default=None, help="增量 CAS 缓存目录")
    p_wv.add_argument("--trust-root", default=None, help="本地信任锚点目录")
    p_wv.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wv.set_defaults(handler=_cmd_workspace)

    p_wi = ws_sub.add_parser("import-continuity", help="导入台架通断实测回执（continuity-receipt/1）升级通断等级")
    p_wi.add_argument("receipt", help="台架实测回执 JSON 路径")
    _add_evidence_args(p_wi)
    p_wi.add_argument("--candidate", default=None, help="可选：REPIN 改针后的 candidate-wiring/2 JSON 路径")
    p_wi.add_argument("--out", default=None, help="写出更新后工作区 JSON 路径")
    p_wi.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wi.set_defaults(handler=_cmd_workspace)

    p_winit = ws_sub.add_parser("init", help="从嘉立创 / KiCad 导出工程自动生成工作区与针表脚手架")
    p_winit.add_argument("--out-dir", required=True, help="脚手架输出目录（禁止指向受保护或冻结目录）")
    p_winit.add_argument("--host", action="append", required=True, help="主板规格 <board_id>=<path>[:pcb_name]（可重复）")
    p_winit.add_argument("--target", action="append", required=True, help="目标板规格 <board_id>=<path>[:pcb_name]（可重复）")
    p_winit.add_argument("--harness-id", default="H01", help="初始线束编号（默认 H01）")
    p_winit.add_argument("--catalog", default=None, help="附加自定义 connector-catalog/1 JSON 路径")
    p_winit.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的脚手架文件")
    p_winit.add_argument("--assist-llm", action="store_true", help="启用可选 LLM 辅助预填角色建议（仍需人工显式确认）")
    p_winit.add_argument(
        "--inherit-roles", action="append", default=[], metavar="BOARD=CSV",
        help="从上一版已确认角色表安全增量继承（可重复，如 subB0=roles_subB0.csv）",
    )
    p_winit.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_winit.set_defaults(handler=_cmd_workspace)

    p_wsc = ws_sub.add_parser("scenarios", help="列出全部内置复杂工程基准场景及认知诚实标签")
    p_wsc.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_wsc.set_defaults(handler=_cmd_workspace)

    # 8. benchmark
    p_bm = sub.add_parser("benchmark", help="在 M1 真实案例与 5 套 V2 复杂基准上运行全链路求解与独立认证")
    p_bm.add_argument("--out-dir", default=None, help="可选：为全部基准场景导出完整审阅包根目录")
    p_bm.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_bm.set_defaults(handler=_cmd_benchmark)

    # 9. legacy (M1-M4 frozen baseline pass-through)
    p_leg = sub.add_parser(
        "legacy",
        help="调用冻结的 M1-M4 基线命令行（export / regress / review / evaluate / replay）",
        add_help=False,
    )
    p_leg.add_argument("legacy_args", nargs=argparse.REMAINDER, help="转发给 harness.legacy 的子命令与参数")
    p_leg.set_defaults(handler=_cmd_legacy)

    # 10. mcp (pure-stdlib JSON-RPC 2.0 stdio server)
    p_mcp = sub.add_parser("mcp", help="启动纯标准库 MCP stdio 服务器（JSON-RPC 2.0）")
    p_mcp.add_argument("--doctor", action="store_true", help="运行 MCP 协议、工具清单与安全边界自检诊断")
    p_mcp.add_argument(
        "--print-config",
        choices=(*SUPPORTED_CLIENTS, "all"),
        default=None,
        help="输出指定客户端的 MCP 配置片段（含国内外常用 Agent）",
    )
    p_mcp.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_mcp.set_defaults(handler=_cmd_mcp)

    # 11. export-jlceda (headless JLCEDA Pro project export)
    p_exp = sub.add_parser("export-jlceda", help="一键无头导出嘉立创 EDA Pro 工程（.epro2 / .eprj3）为 V2 证据包")
    p_exp.add_argument("project_path", help="源工程路径（.epro2、.eprj/.eprj2/.eprj3 或含单个 .eprj* 的目录）")
    p_exp.add_argument("--out", required=True, help="导出产物输出目录（写出 export.json、<stem>.net 与 SHA256SUMS）")
    p_exp.add_argument("--board", default=None, help="多 PCB 工程时指定导出的 PCB 名称（pcbName）")
    p_exp.add_argument("--lceda-exe", default=None, help="指定 lceda-pro 可执行文件路径")
    p_exp.add_argument(
        "--file-type",
        choices=("auto", "JLCEDA Pro", "EasyEDA Pro"),
        default="auto",
        help=".epro2 导入类型（默认 auto：先尝试 JLCEDA Pro，未产出 .eprj3 自动回退 EasyEDA Pro）",
    )
    p_exp.add_argument("--keep-temp", action="store_true", help="保留临时工作目录便于排查")
    p_exp.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_exp.set_defaults(handler=_cmd_export_jlceda)

    # 12. diff-boards
    p_diff = sub.add_parser("diff-boards", help="对比同一主板下新旧版本子板针脚差异并审查线束改针与反插风险")
    _add_evidence_args(p_diff)
    p_diff.add_argument("--host", default=None, help="主板 ID（默认自动推断唯一主板）")
    p_diff.add_argument("--old-target", required=True, help="旧版目标板卡 ID")
    p_diff.add_argument("--new-target", required=True, help="新版目标板卡 ID")
    p_diff.add_argument("--harness", default=None, help="指定库存线束 ID（默认自动择优）")
    p_diff.add_argument("--host-conn", default=None, help="主板连接器位号（默认自动推断）")
    p_diff.add_argument("--target-conn", default=None, help="目标板连接器位号（默认自动推断）")
    p_diff.add_argument("--old-target-conn", default=None, help="旧版目标板连接器位号（跨位号改版时指定，优先于 --target-conn）")
    p_diff.add_argument("--new-target-conn", default=None, help="新版目标板连接器位号（跨位号改版时指定，优先于 --target-conn）")
    p_diff.add_argument("--host-end", default=None, help="主板端别（默认自动推断）")
    p_diff.add_argument("--target-end", default=None, help="目标板端别（默认自动推断）")
    p_diff.add_argument("--movable-ends", default=None, help="允许改针端别（逗号分隔，默认仅目标端）")
    p_diff.add_argument("--l3-node-budget", type=int, default=None, help="L3 分支定界最大搜索节点预算（默认 50000）")
    p_diff.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_diff.set_defaults(handler=_cmd_diff_boards)

    # 13. confirm-roles
    p_cr = sub.add_parser("confirm-roles", help="逐引脚显式确认脚手架 roles_*.csv 角色表（禁止自动放行，受写保护校验）")
    p_cr.add_argument("--workspace", default=None, help="工作区目录或 workspace.json 路径")
    p_cr.add_argument("--board", default=None, help="目标板卡 board_id（多板批量确认时可省略并在条目内指定）")
    p_cr.add_argument("--roles-file", default=None, help="直接指定待确认的 roles_*.csv 文件路径")
    p_cr.add_argument("--out", default=None, help="可选确认后 CSV 输出路径（默认原地原子更新，受写保护校验）")
    p_cr.add_argument("--no-bind-workspace", action="store_true", help="就绪后不自动回写 workspace.json 的 role_table")
    p_cr.add_argument("--confirm-file", "--from-file", dest="confirm_file", default=None, help="显式确认清单 JSON 文件路径")
    p_cr.add_argument("--confirm-json", default=None, help="显式确认清单内联 JSON 字符串")
    p_cr.add_argument("--pin", action="append", default=[], help="逐引脚显式确认项 [board:]<conn>:<pin>=<role>[,k=v,...]（可重复）")
    p_cr.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_cr.set_defaults(handler=_cmd_confirm_roles)

    # 14. diff-epro2 (zero-order quickstart)
    register_quickstart_subparser(sub)

    return parser


def _ensure_utf8_stdio() -> None:
    """Reconfigure real stdio wrappers to UTF-8 on non-UTF-8 Windows codepages (e.g. cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if isinstance(stream, io.TextIOWrapper) and callable(reconfig):
            enc = (stream.encoding or "").lower().replace("-", "")
            if enc != "utf8":
                try:
                    reconfig(encoding="utf-8", errors="replace")
                except (OSError, ValueError):
                    pass


def main(argv: Sequence[str] | None = None) -> int:
    """CLI main entry point returning POSIX/Windows exit code."""
    _ensure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "legacy":
        return run_legacy_cli(raw_argv[1:])

    parser = build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR

    as_json = bool(getattr(args, "json", False))
    try:
        return int(args.handler(args))
    except ConfirmationRequiredV2 as exc:
        if as_json:
            _emit_json(
                {
                    "verdict": "NEEDS_CONFIRMATION",
                    "issues": [iss.to_dict() for iss in exc.issues],
                }
            )
        else:
            for iss in exc.issues:
                print(f"[NEEDS_CONFIRMATION:{iss.code}] {iss.source}: {iss.detail}", file=sys.stderr)
        return EXIT_NEEDS_CONFIRMATION
    except (DialogV2Error, RecheckErrorV2, LockError, FileNotFoundError, KeyError, ValueError, TypeError) as exc:
        return _emit_error(str(exc), as_json=as_json, code=type(exc).__name__)
    except Exception as exc:  # pragma: no cover - defensive top-level CLI boundary
        return _emit_error(f"未预期异常: {exc}", as_json=as_json, code="UNEXPECTED_ERROR")


__all__ = [
    "EXIT_BENCHMARK_FAIL",
    "EXIT_ERROR",
    "EXIT_NEEDS_CONFIRMATION",
    "EXIT_OK",
    "EXIT_UNSAT",
    "M1_BENCHMARK_CASES",
    "VERDICT_EXIT_CODES",
    "build_parser",
    "main",
    "solve_and_recheck",
]
