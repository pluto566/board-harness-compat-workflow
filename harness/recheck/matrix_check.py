"""Independent matrix-slot resolution and Y-branch Cartesian-product verification helpers."""

from __future__ import annotations

import itertools
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence

from ..contracts import (
    CompatibilityFinding,
    HarnessTopologyV2,
    SolveResultV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .circuit import _rc_simulate_assembly
from .rules import RecheckErrorV2, _rc_hazard_class, _rc_max_sev

DEFAULT_MAX_Y_BRANCH_COMBOS = 256
_RC_CONTRADICTORY_SAFE_RE = re.compile(
    r"(?:无安全风险|无风险|安全兼容|完全兼容|无需改针|零风险|直接兼容|可直接插|无冲突|无异常|正常兼容|"
    r"\b(?:safe\s+to\s+plug|no\s+(?:safety\s+)?risk|no\s+hazard|fully\s+compatible|compatible\s+directly|"
    r"no\s+conflict|no\s+fault|all\s+ok|looks?\s+good|unrelated\s+ok)\b)",
    re.IGNORECASE,
)
_RC_FINDING_DOMAIN_TERMS: dict[str, tuple[str, ...]] = {
    "ACTIVE_TO_NC_MISMATCH": ("nc", "空脚", "悬空", "有源", "unconnected"),
    "ISOLATION_DOMAIN_SHORT": ("隔离", "isolation"),
    "PWR_GND_SHORT": ("电源", "地", "短路", "pwr", "gnd", "ground", "short"),
    "PWR_SHIELD_SHORT": ("电源", "屏蔽", "短路", "pwr", "shield", "short"),
    "POWER_TO_SIGNAL_SHORT": ("电源", "信号", "短路", "power", "signal", "short"),
    "REVERSE_POLARITY": ("反极性", "极性", "正负", "reverse", "polarity"),
    "POWER_SOURCE_CONTENTION": ("供电", "对抗", "竞争", "源", "source", "contention", "power"),
    "OVERVOLTAGE_INJECTION": ("耐压", "超压", "过压", "overvoltage", "voltage", "mv"),
    "VOLTAGE_DOMAIN_MISMATCH": ("电压", "供电", "受电", "voltage", "domain", "window"),
    "OUTPUT_TO_GND_SHORT": ("输出", "接地", "屏蔽", "短路", "output", "gnd", "ground", "short"),
    "PUSH_PULL_CONTENTION": ("推挽", "互顶", "驱动", "冲突", "push", "pull", "contention", "driver"),
    "LOGIC_TOLERANCE_UNKNOWN": ("耐压", "电平", "未知", "tolerance", "unknown", "logic"),
    "LOGIC_LEVEL_MISMATCH": ("电平", "驱动", "逻辑", "logic", "level", "voltage"),
    "PROTOCOL_MISMATCH": ("协议", "错配", "跨接", "protocol", "mismatch"),
    "BUS_GROUP_MISMATCH": ("总线", "分组", "通道", "bus", "group", "channel"),
    "POWER_NO_SOURCE": ("电源", "供电", "无源", "power", "source"),
    "PROTOCOL_ROLE_MISMATCH": ("角色", "互补", "错配", "不符", "uart", "spi", "i2c", "gnd", "shield", "差分", "role", "mismatch"),
    "DIFF_POLARITY_REVERSED": ("差分", "极性", "反接", "diff", "polarity", "reversed"),
    "ACTIVE_POLARITY_MISMATCH": ("极性", "有效电平", "active", "polarity"),
    "UNDRIVEN_INPUT_PAIR": ("无驱动", "输入", "undriven", "input"),
    "UNKNOWN_HEADER": ("板端", "连接器", "规格", "header", "unknown"),
    "UNKNOWN_HOUSING": ("胶壳", "规格", "housing", "unknown"),
    "CONNECTOR_RATING_UNKNOWN": ("额定", "资料", "rating", "unknown"),
    "CONNECTOR_VOLTAGE_EXCEEDED": ("额定电压", "电压", "voltage", "exceeded"),
    "CONNECTOR_SERIES_MISMATCH": ("胶壳", "配对", "系列", "不匹配", "series", "mating", "mismatch"),
    "CIRCUIT_COUNT_MISMATCH": ("孔", "电路数", "circuit", "count", "pin", "mismatch"),
    "KEYING_MISMATCH": ("键位", "防呆", "keying", "mismatch"),
    "CRIMP_PART_MISMATCH": ("端子", "压接", "crimp", "terminal", "mismatch"),
    "MAX_CRIMPS_EXCEEDED": ("压接", "上限", "超", "crimp", "exceeded", "max"),
    "AWG_OUT_OF_RANGE": ("线规", "awg", "gauge", "range"),
    "UNKNOWN_CAVITY": ("孔号", "孔位", "未知", "cavity", "unknown"),
    "WIRE_RATING_UNKNOWN": ("额定电流", "载流", "未知", "wire", "rating", "unknown"),
    "CURRENT_CAPACITY_EXCEEDED": ("载流", "电流", "容量", "current", "capacity", "exceeded", "ma"),
    "POWER_SOURCE_CURRENT_INSUFFICIENT": ("源端", "供电", "能力", "电流", "source", "current", "insufficient", "ma"),
    "RETURN_CAPACITY_EXCEEDED": ("回流", "地线", "载流", "容量", "return", "ground", "capacity", "exceeded", "ma"),
    "MISSING_COMMON_GROUND": ("共地", "地", "回流", "common", "ground", "gnd"),
    "DIFF_PAIR_TWISTED_MISMATCH": ("差分", "双绞", "twisted", "diff", "pair"),
    "UNWIRED_POWER_RAIL": ("电源", "未连通", "未连接", "unwired", "power", "rail"),
    "UNWIRED_SIGNAL_PIN": ("信号", "未连接", "未连通", "脚", "unwired", "signal", "pin"),
    "Y_BRANCH_COMBO_LIMIT_EXCEEDED": ("分支", "组合", "上限", "branch", "combo", "limit"),
    "MISSING_HARNESS_END": ("缺少", "端", "missing", "end"),
}


def _rc_verify_finding_message(finding: CompatibilityFinding, context: str) -> None:
    """Reject contradictory safe prose or messages unrelated to the finding's code/domain."""
    msg = finding.message.strip()
    if _RC_CONTRADICTORY_SAFE_RE.search(msg):
        raise RecheckErrorV2(f"{context} 风险说明与危害级别矛盾: {finding.message!r}")
    low = msg.lower()
    terms = _RC_FINDING_DOMAIN_TERMS.get(finding.code)
    if terms is not None and finding.code.lower() not in low and not any(t in low for t in terms):
        raise RecheckErrorV2(
            f"{context} 风险说明与代码 {finding.code} 语义无关: {finding.message!r}"
        )


def _expected_matrix_slots(workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2):
    """Derive every unique explicit slot and implicit sibling from the inputs."""
    slots: dict[tuple[str, str, str, str, str], bool] = {}
    for t in order.targets:
        if t.end_id not in stock.end_map() and t.requirement != "required":
            continue
        slot = (t.host_board_id or order.host_board_id, t.host_connector_ref or order.host_connector_ref,
                t.board_id, t.connector_ref, t.end_id)
        slots[slot] = slots.get(slot, False) or t.requirement == "required"
    explicit = {order.host_board_id, *(t.board_id for t in order.targets)}
    stock_ends = stock.end_map()
    in_stock = [t for t in order.targets if t.end_id in stock_ends]
    if in_stock:
        canon = min(in_stock, key=lambda t: (t.end_id, t.connector_ref, t.board_id))
        for board in workspace.boards:
            if board.board_id not in explicit and canon.connector_ref in board.connector_map():
                slots[order.host_board_id, order.host_connector_ref, board.board_id, canon.connector_ref, canon.end_id] = False
    return slots


def _check_hazard(hazard, board, ref, stock, state, findings):
    if hazard is None:
        raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} 缺少 {state} 风险记录")
    severity = _rc_max_sev(findings)
    if (hazard.board_id != board or hazard.connector_ref != ref or hazard.harness_id != stock.harness_id
            or hazard.state != state or hazard.compatible != (not findings)
            or hazard.max_severity != severity or hazard.hazard_class != _rc_hazard_class(severity)
            or _rc_max_sev(hazard.findings) != severity):
        raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 风险摘要不一致")
    if not findings:
        if hazard.findings:
            raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 安全状态不应包含风险条目")
        return
    if not hazard.findings:
        raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 缺少风险明细")
    claimed_pairs = {(f.severity, f.code) for f in hazard.findings}
    expected_pairs = {(f.severity, f.code) for f in findings}
    optional_derived: set[tuple[str, str]] = set()
    if any(sev == "S0" for sev, _ in expected_pairs):
        optional_derived.add(("S1", "MISSING_COMMON_GROUND"))
    if any(code in ("CIRCUIT_COUNT_MISMATCH", "CONNECTOR_SERIES_MISMATCH", "KEYING_MISMATCH")
           for _, code in expected_pairs):
        optional_derived.add(("S3", "UNKNOWN_CAVITY"))
    if not (claimed_pairs <= expected_pairs) or not ((expected_pairs - optional_derived) <= claimed_pairs):
        raise RecheckErrorV2(
            f"矩阵复核失败: {board}.{ref} {state} 风险代码与独立核验不一致 "
            f"(claimed={sorted(claimed_pairs)}, expected={sorted(expected_pairs)})"
        )
    by_pair: dict[tuple[str, str], list[CompatibilityFinding]] = defaultdict(list)
    for ef in findings:
        by_pair[(ef.severity, ef.code)].append(ef)
    for cf in hazard.findings:
        _rc_verify_finding_message(cf, f"矩阵复核失败: {board}.{ref} {state}")
        matches = by_pair[(cf.severity, cf.code)]
        exp_cavs = {c for ef in matches for c in ef.cavity_ids}
        exp_conds = {c for ef in matches for c in ef.conductor_ids}
        exp_nets = {n for ef in matches for n in ef.net_names}
        if cf.cavity_ids and exp_cavs and not set(cf.cavity_ids).issubset(exp_cavs):
            raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 风险孔位引用 {cf.cavity_ids} 与独立核验不符")
        if cf.conductor_ids and exp_conds and not set(cf.conductor_ids).issubset(exp_conds):
            raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 风险导线引用 {cf.conductor_ids} 与独立核验不符")
        if cf.net_names and exp_nets and not set(cf.net_names).issubset(exp_nets):
            raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 风险网络引用 {cf.net_names} 与独立核验不符")


def _rc_verify_matrix(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    result: SolveResultV2,
    *,
    _sim_cache: dict | None = None,
) -> tuple[set[str], set[str]]:
    remaining = _expected_matrix_slots(workspace, order, stock)
    sol = result.primary_solution
    compat_boards: set[str] = set()
    incompat_boards: set[str] = set()
    for raw in result.matrix:
        cell = raw.with_hazard_pair(result.before_hazards, result.after_hazards)
        slot = (cell.host_board_id, cell.host_connector_ref, cell.target_board_id, cell.target_connector_ref, cell.target_end_id)
        hb, hc, board, ref, end = slot
        prefix = f"矩阵复核失败: {board}.{ref}"
        if slot not in remaining or cell.harness_id != stock.harness_id or cell.required != remaining.pop(slot):
            raise RecheckErrorV2(f"{prefix} 目标槽位、必选标志或线束身份不一致")
        if (cell.verdict != result.verdict or cell.moved_terminals != (sol.moved_terminals if sol else None)
                or cell.total_cost != (sol.total_cost if sol else None)):
            raise RecheckErrorV2(f"{prefix} 判定或代价不一致")
        tc = workspace.get_board(board).get_connector(ref)
        _, before = _rc_simulate_assembly(
            workspace, hb, hc, order.host_end_id, {end: tc}, stock, report_board_id=board, _sim_cache=_sim_cache,
        )
        _check_hazard(cell.before_hazard, board, ref, stock, "before", before)
        if cell.before_compatible != (not before):
            raise RecheckErrorV2(f"{prefix} 改前兼容性不一致")
        if sol is None:
            if cell.after_compatible is not None or cell.after_hazard is not None or cell.regression_risk:
                raise RecheckErrorV2(f"{prefix} 无解时不应有改后状态")
            continue
        _, after = _rc_simulate_assembly(
            workspace, hb, hc, order.host_end_id, {end: tc},
            sol.candidate.topology, report_board_id=board, _sim_cache=_sim_cache,
        )
        _check_hazard(cell.after_hazard, board, ref, stock, "after", after)
        if cell.after_compatible != (not after) or (cell.required and after):
            raise RecheckErrorV2(f"{prefix} 改后兼容性不一致或必选目标不兼容")
        if not after:
            compat_boards.add(board)
        else:
            incompat_boards.add(board)
        if cell.regression_risk != bool(not before and after and not cell.required):
            raise RecheckErrorV2(f"{prefix} 误插风险不一致")
    if remaining:
        raise RecheckErrorV2(f"矩阵复核失败: 缺少槽位 {sorted(remaining)}")
    return compat_boards, incompat_boards


def _rc_verify_y_branch_combos(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    by_end_req: Mapping[str, Sequence[TargetSpec]],
    topology: HarnessTopologyV2,
    *,
    max_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> tuple[int, list[CompatibilityFinding], int | None]:
    """Simulate full Cartesian product of multi-end required targets with cap protection.

    Returns (total_merged, findings, overflow_combo_count_or_none).
    """
    if not isinstance(max_combos, int) or isinstance(max_combos, bool) or max_combos < 1:
        raise ValueError(f"max_y_branch_combos 必须为 >= 1 的整数，收到 {max_combos!r}")
    sorted_ends = sorted(by_end_req)
    end_lists = [by_end_req[eid] for eid in sorted_ends]
    combo_count = math.prod(len(tl) for tl in end_lists)
    if combo_count > max_combos:
        return 0, [], combo_count

    total_merged = 0
    findings: list[CompatibilityFinding] = []
    for combo_targets in itertools.product(*end_lists):
        combo_conns = {
            t.end_id: workspace.get_board(t.board_id).get_connector(t.connector_ref)
            for t in combo_targets
        }
        combo_label = "+".join(f"{t.end_id}:{t.board_id}.{t.connector_ref}" for t in combo_targets)
        mc, fds = _rc_simulate_assembly(
            workspace,
            order.host_board_id,
            order.host_connector_ref,
            order.host_end_id,
            combo_conns,
            topology,
            report_board_id=combo_label,
        )
        total_merged += mc
        findings.extend(fds)
    return total_merged, findings, None
