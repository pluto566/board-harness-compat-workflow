"""Shared evidence-gated entry point for manual and legacy case review."""

from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .orders import migrate_case, normalize_order
from .recheck import recheck
from .snapshot import ROLE_TABLE, ConfirmationRequired, Issue, export_paths, inventory_path, json_bytes, sha256
from .solver import solve


def needs_confirmation(issue, snapshot_id=None):
    return {
        "verdict": "NEEDS_CONFIRMATION", "snapshot_id": snapshot_id,
        "reason": f"{issue.source}: {issue.detail}", "issues": [asdict(issue)], "plan": None,
    }


def _protected_holes(evidence, order):
    protected = evidence.protected_signals
    connected = {b for pin, b in zip(evidence.endpoints["mainA"], order.stock.mapping) if pin.signal in protected}
    board_holes = {pin.cavity for b in order.targets for pin in evidence.endpoints[b] if pin.signal in protected}
    return frozenset(connected | board_holes)


def _write_candidate(path, evidence, stock, after):
    candidate = {
        "schema": "candidate-wiring/1",
        "snapshot_id": evidence.snapshot_id,
        "harness_id": stock.harness_id,
        "wires": [{"wire_id": w.wire_id, "a_cavity": w.a_cavity, "b_cavity": b}
                  for w, b in zip(stock.wires, after)],
    }
    payload = json_bytes(candidate)
    with path.open("xb") as file:
        file.write(payload)
    return sha256(payload)


def _check_wiring(evidence, order, result, candidate_path):
    if result["after"] is None:
        return recheck(evidence, order, result, None)
    if candidate_path is not None:
        written_digest = _write_candidate(candidate_path, evidence, order.stock, result["after"])
        return recheck(evidence, order, result, candidate_path, written_digest=written_digest)
    with TemporaryDirectory(prefix="harness-candidate-") as directory:
        return _check_wiring(evidence, order, result, Path(directory) / "candidate.json")


def _endpoint_trace(pin):
    export, netlist, _ = export_paths(pin.board)
    sources = {
        "pin_table": pin.source,
        "connector": pin.connector_source,
        "pad_net": f"{export}#pcbComponents[J1].pads[{pin.pad}]",
        "net_member": f"{netlist}#({pin.net}) J1.{pin.pad} / {pin.device_pin}",
        "role": f"{ROLE_TABLE}#u1_pins.{pin.device_pin.split('.')[1]}",
    }
    if pin.power_role:
        sources["power_role"] = f"{ROLE_TABLE}#power.{pin.board}"
    return {
        "cavity": pin.cavity, "pad": pin.pad, "net": pin.net, "device_pin": pin.device_pin,
        "pin_name": pin.pin_name, "signal": pin.signal, "direction": pin.direction,
        "power_role": pin.power_role, "voltage_mv": pin.voltage_mv,
        "sources": sources,
    }


def _wiring_report(evidence, order, result, candidate, wires):
    trace = {}
    for b in order.targets:
        rows = []
        for old, new in zip(order.stock.wires, wires):
            a = evidence.endpoints["mainA"][new.a_cavity - 1]
            b_before = evidence.endpoints[b][old.b_cavity - 1]
            b_after = evidence.endpoints[b][new.b_cavity - 1]
            rows.append({"wire_id": new.wire_id, "a": _endpoint_trace(a),
                         "b_before": _endpoint_trace(b_before), "b_after": _endpoint_trace(b_after)})
        trace[b] = rows
    moves = [{"wire": new.wire_id, "end": "B", "from": old.b_cavity, "to": new.b_cavity}
             for old, new in zip(order.stock.wires, wires) if old.b_cavity != new.b_cavity]
    if len(moves) != result["moved_terminals"]:
        raise RuntimeError("候选线序重读后的端子变更数与求解结果不一致")
    first = order.targets[0]
    return {
        "plan": candidate, "moves": moves, "trace": trace,
        "mapping": {str(w.a_cavity): w.b_cavity for w in wires},
        "wires": [
            {"wire": new.wire_id, "a": f"mainA.J1-{new.a_cavity}", "a_net": row["a"]["net"],
             "b": f"{first}.J1-{new.b_cavity}", "b_net": row["b_after"]["net"],
             "changed": old.b_cavity != new.b_cavity}
            for old, new, row in zip(order.stock.wires, wires, trace[first])
        ],
    }


def review(evidence, draft, *, source="order", legacy=False, candidate_path=None):
    if isinstance(evidence, Issue):
        return needs_confirmation(evidence)
    try:
        if legacy:
            draft = migrate_case(draft, evidence, source)
        order = normalize_order(draft, evidence, source)
    except ConfirmationRequired as exc:
        return needs_confirmation(exc.issue, evidence.snapshot_id)

    protected = _protected_holes(evidence, order)
    result = solve(evidence.endpoints, order.stock.mapping, order.targets, move_b=order.move_b,
                   locked_b=order.locks_b, protected_b=protected, max_moved=order.max_moved)
    checked = _check_wiring(evidence, order, result, candidate_path)
    result.update(
        snapshot_id=evidence.snapshot_id, scope="design_connectivity", recheck="passed", recheck_proof=checked.proof,
        harness_id=order.stock.harness_id, required_boards=list(order.targets), plan=None,
        evidence={"board": "client_export_sample", "snapshot_source": evidence.source,
                  "connector": "documented", "continuity": "unmeasured",
                  "inventory": inventory_path(order.stock.harness_id), "inventory_source": order.stock.source},
        constraints={"movable_ends": ["B"] if order.move_b else [], "locked_a": sorted(order.locks_a),
                     "locked_b": sorted(order.locks_b), "protected_b": sorted(protected),
                     "max_moved": order.max_moved, "resolved_visual_refs": [asdict(ref) for ref in order.visual_locks]},
    )
    if checked.wires:
        result.update(_wiring_report(evidence, order, result, checked.plan, checked.wires))
    return result
