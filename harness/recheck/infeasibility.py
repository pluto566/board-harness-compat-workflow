"""Independent feasibility witnesses and bounded exhaustive infeasibility checks."""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from dataclasses import replace

from ..contracts import HarnessTopologyV2, SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import json_bytes, sha256_bytes
from .actions import _rc_end_locks
from .certificates import _rc_verify_hall_witness
from .circuit import _rc_simulate_assembly
from .matrix_check import _rc_verify_y_branch_combos
from .rules import RecheckErrorV2, _rc_check_mechanical
from .span_check import _rc_check_move_span, _rc_connector_cavities
from .unsat_stage import _rc_substantiate_unsat_stage

_MAX_COMBINATIONS = 4096


def _compatible(workspace, order, stock, by_end, cap):
    # An otherwise viable assignment blocked only by absent electrical data
    # is not an impossibility witness. Inspect every required end first.
    uncertain = False
    for end, targets in by_end.items():
        for t in targets:
            _, findings = _rc_simulate_assembly(
                workspace, t.host_board_id or order.host_board_id, t.host_connector_ref or order.host_connector_ref,
                order.host_end_id, {end: workspace.get_board(t.board_id).get_connector(t.connector_ref)}, stock,
            )
            if any(not f.unverified_spec for f in findings):
                return False
            uncertain |= bool(findings)
    if len(by_end) > 1:
        _, findings, overflow = _rc_verify_y_branch_combos(workspace, order, by_end, stock, max_combos=cap)
        if overflow:
            raise RecheckErrorV2("独立复核无法覆盖 Y 分支组合")
        if any(not f.unverified_spec for f in findings):
            return False
        uncertain |= bool(findings)
    if uncertain:
        raise RecheckErrorV2("存在仅因缺少额定电流或耐压证据而未能确认的线序，不能证明无解")
    return True


def _domains(ws, order, stock, host, connectors):
    """Enumerate destinations from the catalog, never from solver-supplied edges."""
    catalog = ws.connector_catalog_map()
    result = {}
    for end, conns in connectors.items():
        is_host = end == order.host_end_id
        targets = [tc for eid, group in connectors.items() if eid != end for tc in group] if is_host else conns
        locked, forbidden = _rc_end_locks(ws, order, stock, host, targets, end, is_host_end=is_host, catalog=catalog)
        choices = set().union(*(_rc_connector_cavities(c, catalog) for c in conns)) - forbidden
        for wire in stock.conductors:
            for term in wire.terminals_on_end(end):
                if term.parked:
                    continue
                values = [] if term.cavity_id in order.empty_locks_for_end(end) else [term]
                if end in order.movable_ends and wire.conductor_id not in locked:
                    for dest in sorted(choices - {term.cavity_id}):
                        try:
                            _rc_check_move_span(order, wire, end, term.cavity_id, dest, host, connectors, stock, catalog)
                        except RecheckErrorV2:
                            continue
                        values.append(replace(term, cavity_id=dest))
                    if order.allow_park_wire:
                        values.append(replace(term, parked=True))
                result[wire.conductor_id, end] = values
    return result


def _can_rewire(workspace, order, stock, connectors, by_end, cap):
    host = connectors[order.host_end_id][0]
    domains = _domains(workspace, order, stock, host, connectors)
    if math.prod(len(opts) for opts in domains.values()) > _MAX_COMBINATIONS:
        return None
    for values in itertools.product(*domains.values()):
        changed = dict(zip(domains, values))
        per_end = defaultdict(int)
        new_wires = []
        for c in stock.conductors:
            terms = tuple(changed.get((c.conductor_id, t.end_id), t) for t in c.terminals)
            for a, b in zip(c.terminals, terms):
                if a.cavity_id != b.cavity_id:
                    per_end[a.end_id] += 1
            new_wires.append(replace(c, terminals=terms))
        if order.max_moved is not None and sum(per_end.values()) > order.max_moved:
            continue
        if any(per_end[eid] > lim for eid, lim in order.max_moved_by_end):
            continue
        if _compatible(workspace, order, replace(stock, conductors=tuple(new_wires)), by_end, cap):
            return True
    return False


def _check_stock(workspace, order, stock, by_end, cap):
    host = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    connectors = {end: [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in group]
                  for end, group in by_end.items()}
    connectors[order.host_end_id] = [host]
    ends = stock.end_map()
    catalog = workspace.connector_catalog_map()
    mechanical_mismatch = False
    for end, conns in connectors.items():
        if end not in ends:
            mechanical_mismatch = True
            continue
        for conn in conns:
            findings = _rc_check_mechanical(ends[end], conn, catalog)
            if any(f.unverified_spec for f in findings):
                raise RecheckErrorV2("板座或胶壳规格待确认，不能独立证明无解")
            if findings:
                mechanical_mismatch = True
    if mechanical_mismatch:
        return True
    empty_bad = any(t.cavity_id in order.empty_locks_for_end(t.end_id)
                    for c in stock.conductors for t in c.terminals if not t.parked)
    if not empty_bad and _compatible(workspace, order, stock, by_end, cap):
        raise RecheckErrorV2(f"虚假 UNSAT 被拦截: {stock.harness_id} 已直接兼容全部必选目标")
    if any(len({t.end_id for t in c.terminals}) != len(c.terminals) for c in stock.conductors):
        raise RecheckErrorV2("同端回路不支持独立复核")
    can_rewire = _can_rewire(workspace, order, stock, connectors, by_end, cap)
    if can_rewire:
        raise RecheckErrorV2(f"虚假 UNSAT 被拦截: 独立枚举找到 {stock.harness_id} 的可行改针")
    return True if can_rewire is False else None


def verify_infeasibility(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2,
    result: SolveResultV2, cap: int,
) -> tuple[bool | None, bool | None]:
    """Return (local Hall witness valid, all inventory independently proven infeasible)."""
    cert = result.unsat_certificate
    if not cert or result.budget_exhausted:
        raise RecheckErrorV2("虚假 UNSAT 被拦截: 缺少不可行证书或搜索预算已耗尽")
    ids = order.candidate_harnesses or tuple(h.harness_id for h in workspace.inventory)
    if cert.diagnosed_harness_id and cert.diagnosed_harness_id not in ids:
        raise RecheckErrorV2("不可行诊断引用范围外的库存")
    diagnosed = workspace.get_harness(cert.diagnosed_harness_id) if cert.diagnosed_harness_id else stock
    hall = None
    if cert.hall_witnesses:
        for witness in cert.hall_witnesses:
            _rc_verify_hall_witness(workspace, order, diagnosed, witness)
        hall = True
    if (cert.stage == "HARD_PHYSICAL") != bool(hall):
        raise RecheckErrorV2("硬物理不可行证书与 Hall 见证覆盖不符")
    if not cert.diagnosed_harness_id or cert.order_sha256 != sha256_bytes(json_bytes(order.to_dict())):
        raise RecheckErrorV2("虚假 UNSAT 被拦截: 不可行证书未绑定当前工单和线束")
    by_end = defaultdict(list)
    for t in order.targets:
        if t.requirement == "required":
            by_end[t.end_id].append(t)
    # Extra options limit what exhausting stock can prove. They never invalidate
    # a counterexample using only existing wires, so still check every stock.
    extra_options = (order.allow_add_wire or order.allow_rehouse or order.allow_adapter
                     or order.inventory_mode == "new_build_allowed")
    verified = None if extra_options else True
    for hid in ids:
        if not _check_stock(workspace, order, workspace.get_harness(hid), by_end, cap):
            verified = None
    _rc_substantiate_unsat_stage(
        workspace, order, ids, diagnosed, cert, by_end, cap,
        compatible_fn=_compatible, can_rewire_fn=_can_rewire,
    )
    return hall, verified
