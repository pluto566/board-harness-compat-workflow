"""Independent feasibility witnesses and bounded exhaustive infeasibility checks."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import replace

from ..contracts import HarnessTopologyV2, SolveResultV2, TerminalRef, WorkOrderV2, WorkspaceEvidenceV2
from ..io_utils import json_bytes, sha256_bytes
from .actions import _rc_end_locks
from .certificates import _rc_verify_hall_witness
from .circuit import _rc_simulate_assembly
from .matrix_check import _rc_verify_y_branch_combos
from .rules import RecheckErrorV2, _rc_check_mechanical, _rc_definite_pair_conflict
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
        empty_locks = order.empty_locks_for_end(end)
        for wire in stock.conductors:
            for term in wire.terminals:
                if term.end_id != end or term.parked:
                    continue
                values = [] if term.cavity_id in empty_locks else [term]
                if end in order.movable_ends and wire.conductor_id not in locked:
                    for dest in sorted(choices - {term.cavity_id}):
                        try:
                            _rc_check_move_span(order, wire, end, term.cavity_id, dest, host, connectors, stock, catalog)
                        except RecheckErrorV2:
                            continue
                        values.append(TerminalRef(term.end_id, dest, term.connector_ref, term.crimp_part, False))
                    if order.allow_park_wire:
                        values.append(TerminalRef(term.end_id, term.cavity_id, term.connector_ref, term.crimp_part, True))
                result[wire.conductor_id, end] = values
    return result


def _can_rewire(workspace, order, stock, connectors, by_end, cap):
    host = connectors[order.host_end_id][0]
    domains = _domains(workspace, order, stock, host, connectors)
    large = math.prod(len(opts) for opts in domains.values()) > _MAX_COMBINATIONS
    if large and order.host_end_id not in order.movable_ends:
        return None
    if any(not opts for opts in domains.values()):
        return False

    catalog = workspace.connector_catalog_map()
    host_end = order.host_end_id
    cond_by_id = stock.conductor_map()

    # Precompute cavity crimp limits and AWG acceptance per end (definite non-unverified_spec rules).
    end_specs = {end: [catalog.get(c.part_number) for c in conns] for end, conns in connectors.items()}
    cav_cap: dict[tuple[str, str], int] = {}

    def _get_cap(end: str, cav: str) -> int:
        key = (end, cav)
        v = cav_cap.get(key)
        if v is not None:
            return v
        lim = -1
        for sp in end_specs[end]:
            if sp is not None and sp.cavities:
                cs = sp.cavity_by_id(cav)
                cmax = 0 if cs is None else cs.max_crimps
                if lim < 0 or cmax < lim:
                    lim = cmax
        res = 10**9 if lim < 0 else lim
        cav_cap[key] = res
        return res

    def _awg_ok(end: str, cav: str, awg: int) -> bool:
        for sp in end_specs[end]:
            if sp is not None and sp.cavities:
                cs = sp.cavity_by_id(cav)
                if cs is None:
                    return False
                if cs.min_awg <= cs.max_awg and not (cs.min_awg <= awg <= cs.max_awg):
                    return False
        return True

    # Precompute strictly monotonic definite non-unverified_spec pairwise conflicts (host <-> branch).
    bad_pair: dict[str, set[tuple[str, str]]] = {}
    host_pins = host.pins
    for end, conns in connectors.items():
        if end == host_end:
            continue
        bp: set[tuple[str, str]] = set()
        for hp in host_pins:
            hc = hp.cavity_id
            for tc in conns:
                for tp in tc.pins:
                    if _rc_definite_pair_conflict(hp, tp):
                        bp.add((hc, tp.cavity_id))
        bad_pair[end] = bp

    # Build slot list ordered by MRV, host end first on ties, filtering definitely-illegal AWG options.
    orig_cav_by_key: dict[tuple[str, str], str] = {}
    for c in stock.conductors:
        for t in c.terminals:
            if not t.parked:
                orig_cav_by_key[(c.conductor_id, t.end_id)] = t.cavity_id

    raw_slots: list[tuple[str, str, str, tuple[TerminalRef, ...]]] = []
    wire_branch_ends: dict[str, list[str]] = defaultdict(list)
    for (cid, end), opts in domains.items():
        awg = cond_by_id[cid].awg
        filtered = tuple(t for t in opts if t.parked or (_get_cap(end, t.cavity_id) > 0 and _awg_ok(end, t.cavity_id, awg)))
        if not filtered:
            return False
        raw_slots.append((cid, end, orig_cav_by_key[(cid, end)], filtered))
        if end != host_end:
            wire_branch_ends[cid].append(end)

    raw_slots.sort(key=lambda s: (len(s[3]), 0 if s[1] == host_end else 1, s[0], s[1]))
    num_slots = len(raw_slots)
    max_moved = order.max_moved
    max_by_end = dict(order.max_moved_by_end)

    taken: dict[tuple[str, str], int] = defaultdict(int)
    end_moves: dict[str, int] = defaultdict(int)
    chosen: dict[tuple[str, str], TerminalRef] = {}
    conductors = stock.conductors

    remaining = _MAX_COMBINATIONS

    def _dfs(idx: int, cur_moves: int) -> bool:
        nonlocal remaining
        if large:
            if remaining <= 0:
                return False
            remaining -= 1
        if idx == num_slots:
            new_wires = []
            any_changed = False
            for c in conductors:
                cid = c.conductor_id
                c_changed = False
                new_t = []
                for t in c.terminals:
                    nt = chosen.get((cid, t.end_id), t)
                    if nt != t:
                        c_changed = True
                    new_t.append(nt)
                if c_changed:
                    any_changed = True
                    new_wires.append(c.with_terminals(tuple(new_t)))
                else:
                    new_wires.append(c)
            cand_topo = stock.with_conductors(tuple(new_wires)) if any_changed else stock
            return _compatible(workspace, order, cand_topo, by_end, cap)

        cid, end, orig_cav, opts = raw_slots[idx]
        is_host = end == host_end
        lim_end = max_by_end.get(end)
        cur_em = end_moves[end]
        bp_end = None if is_host else bad_pair[end]
        b_ends = wire_branch_ends.get(cid, ())

        for term in opts:
            dm = 1 if term.cavity_id != orig_cav else 0
            if dm:
                if max_moved is not None and cur_moves + 1 > max_moved:
                    continue
                if lim_end is not None and cur_em + 1 > lim_end:
                    continue
            ckey: tuple[str, str] | None = None
            if not term.parked:
                cav = term.cavity_id
                ckey = (end, cav)
                if taken[ckey] >= _get_cap(end, cav):
                    continue
                if is_host:
                    conflict = False
                    for be in b_ends:
                        bt = chosen.get((cid, be))
                        if bt is not None and not bt.parked and (cav, bt.cavity_id) in bad_pair[be]:
                            conflict = True
                            break
                    if conflict:
                        continue
                else:
                    ht = chosen.get((cid, host_end))
                    if ht is not None and not ht.parked and bp_end is not None and (ht.cavity_id, cav) in bp_end:
                        continue
                taken[ckey] += 1
            chosen[(cid, end)] = term
            if dm:
                end_moves[end] = cur_em + 1
            if _dfs(idx + 1, cur_moves + dm):
                return True
            del chosen[(cid, end)]
            if dm:
                end_moves[end] = cur_em
            if ckey is not None:
                taken[ckey] -= 1
        return False

    found = _dfs(0, 0)
    if large and not found:
        return None
    return found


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


def eligible_unsat_ids(workspace, order):
    """Reconstruct candidate screening independently before selecting the matrix stock."""
    ids = order.candidate_harnesses or tuple(sorted(h.harness_id for h in workspace.inventory))
    required = [t for t in order.targets if t.requirement == "required"]
    end = order.host_end_id
    retained = []
    for hid in ids:
        stock = workspace.get_harness(hid)
        locked = set()
        if order.empty_locks_for_end(end) and end in order.movable_ends and (
            len({t.end_id for t in required}) > 1 or len(stock.ends) > 2 or any(c.is_branch for c in stock.conductors)
        ):
            host = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
            targets = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required]
            locked, _ = _rc_end_locks(workspace, order, stock, host, targets, end,
                                      is_host_end=True, catalog=workspace.connector_catalog_map())
        blocked = any(
            not t.parked and t.cavity_id in order.empty_locks_for_end(t.end_id)
            and (t.end_id not in order.movable_ends or (t.end_id == end and c.conductor_id in locked))
            for c in stock.conductors for t in c.terminals
        )
        if not blocked:
            retained.append(hid)
    if not retained:
        raise RecheckErrorV2("不可行证书没有通过空锁筛选的库存")
    return tuple(retained)


def verify_infeasibility(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2,
    result: SolveResultV2, cap: int,
) -> tuple[bool | None, bool | None]:
    """Return (local Hall witness valid, all inventory independently proven infeasible)."""
    cert = result.unsat_certificate
    if not cert or result.budget_exhausted:
        raise RecheckErrorV2("虚假 UNSAT 被拦截: 缺少不可行证书或搜索预算已耗尽")
    ids = eligible_unsat_ids(workspace, order)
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
