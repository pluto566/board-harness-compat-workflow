"""Independently reconstruct the unique compatible wiring from the pin table."""

from .evidence import parse_wires
from .snapshot import BOARDS, ConfirmationRequired

COMPLEMENT = {
    ("GND", "gnd"): ("GND", "gnd"),
    ("TX", "out"): ("RX", "in"),
    ("RX", "in"): ("TX", "out"),
    ("PWR", "source", 3300): ("PWR", "sink", 3300),
}


def _pin_key(endpoint):
    if endpoint.signal == "PWR":
        return endpoint.signal, endpoint.power_role, endpoint.voltage_mv
    return endpoint.signal, endpoint.direction


def _direct_mappings(evidence):
    main_roles = tuple(COMPLEMENT[_pin_key(pin)] for pin in evidence.endpoints["mainA"])
    mappings = {}
    for board in BOARDS[1:]:
        lookup = {_pin_key(pin): pin.cavity for pin in evidence.endpoints[board]}
        mappings[board] = tuple(lookup[role] for role in main_roles)
    return mappings


def _expected_result(evidence, order, required):
    before, target = order.stock.mapping, required[order.targets[0]]
    if any(required[b] != target for b in order.targets):
        return "UNSAT", None, None
    if before == target:
        return "PASS", before, 0
    if not order.move_b:
        return "UNSAT", None, None
    for index, (old, new) in enumerate(zip(before, target)):
        if old == new:
            continue
        locked = old in order.locks_b
        wire_protected = evidence.endpoints["mainA"][index].signal in evidence.protected_signals
        hole_protected = any(evidence.endpoints[b][old - 1].signal in evidence.protected_signals
                             for b in order.targets)
        if locked or wire_protected or hole_protected:
            return "UNSAT", None, None
    moved = sum(old != new for old, new in zip(before, target))
    if order.max_moved is not None and moved > order.max_moved:
        return "UNSAT", None, None
    return "REPIN", target, moved


def _candidate_wires(candidate, evidence, order, expected):
    if (not isinstance(candidate, dict) or candidate.get("schema") != "candidate-wiring/1"
            or candidate.get("snapshot_id") != evidence.snapshot_id
            or candidate.get("harness_id") != order.stock.harness_id):
        raise RuntimeError("候选线序的快照或库存标识复核失败")
    try:
        wires = parse_wires(candidate.get("wires"), "candidate.json#wires")
    except ConfirmationRequired as exc:
        raise RuntimeError(f"候选线序复核失败，{exc}") from exc
    for wire, original, b_cavity in zip(wires, order.stock.wires, expected):
        if (wire.wire_id, wire.a_cavity, wire.b_cavity) != (original.wire_id, original.a_cavity, b_cavity):
            raise RuntimeError(f"候选线序复核失败，导线 {original.wire_id} 落位或标识不符")
    return wires


def recheck(evidence, order, result, candidate):
    """Return the separately reconstructed wires or fail the whole run."""
    required = _direct_mappings(evidence)
    expected = _expected_result(evidence, order, required)
    actual = (result["verdict"], result["after"], result["moved_terminals"])
    if actual != expected or result["before"] != order.stock.mapping:
        raise RuntimeError(f"独立针表复核失败，预期 {expected!r}，求解器返回 {actual!r}")
    for board, mapping in required.items():
        check = {"required": board in order.targets, "before": order.stock.mapping == mapping,
                 "after": (expected[1] == mapping) if expected[1] is not None else None}
        if result["matrix"].get(board) != check:
            raise RuntimeError(f"{board} 兼容矩阵复核失败")
    if expected[1] is None:
        if candidate is not None:
            raise RuntimeError("无解工单出现候选线序")
        return ()
    return _candidate_wires(candidate, evidence, order, expected[1])
