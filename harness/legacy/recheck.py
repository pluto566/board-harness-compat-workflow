"""Independently reconstruct the unique compatible wiring from the pin table."""

from dataclasses import dataclass

from .evidence import Wire, parse_wires
from .snapshot import BOARDS, ConfirmationRequired, json_object, sha256

COMPLEMENT = {
    ("GND", "gnd"): ("GND", "gnd"),
    ("TX", "out"): ("RX", "in"),
    ("RX", "in"): ("TX", "out"),
    ("PWR", "source", 3300): ("PWR", "sink", 3300),
}


class RecheckError(RuntimeError):
    """Candidate or solver data disagrees with the independent reconstruction."""


@dataclass(frozen=True)
class RecheckedWiring:
    plan: dict | None
    wires: tuple[Wire, ...]
    proof: dict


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


def _candidate_wires(candidate, path, evidence, order, expected):
    if (candidate.keys() != {"schema", "snapshot_id", "harness_id", "wires"}
            or candidate.get("schema") != "candidate-wiring/1"
            or candidate.get("snapshot_id") != evidence.snapshot_id
            or candidate.get("harness_id") != order.stock.harness_id):
        raise RecheckError(f"{path}: 候选线序的快照或库存标识复核失败")
    wires = parse_wires(candidate.get("wires"), f"{path}#wires")
    for wire, original, b_cavity in zip(wires, order.stock.wires, expected):
        if (wire.wire_id, wire.a_cavity, wire.b_cavity) != (original.wire_id, original.a_cavity, b_cavity):
            raise RecheckError(f"{path}: 导线 {original.wire_id} 落位或标识不符")
    return wires


def _load_candidate(path, evidence, order, expected, written_digest):
    if expected is None:
        if path is not None:
            raise RecheckError(f"{path}: 无解工单出现候选线序")
        return None, (), None
    if path is None:
        raise RecheckError("缺少应复核的候选线序文件")
    try:
        raw = path.read_bytes()
        candidate = json_object(raw, str(path))
        wires = _candidate_wires(candidate, path, evidence, order, expected)
    except (ConfirmationRequired, OSError) as exc:
        raise RecheckError(f"候选线序复核失败，{exc}") from exc
    digest = sha256(raw)
    if digest != written_digest:
        raise RecheckError(f"{path}: 候选线序文件字节在写出后变化")
    return candidate, wires, {"size": len(raw), "sha256": digest}


def recheck(evidence, order, result, candidate_path, *, written_digest=None):
    """Reread the final file and compare the solver to the independent pin table."""
    required = _direct_mappings(evidence)
    expected = _expected_result(evidence, order, required)
    actual = (result["verdict"], result["after"], result["moved_terminals"])
    if actual != expected or result["before"] != order.stock.mapping:
        raise RecheckError(f"独立针表复核失败，预期 {expected!r}，求解器返回 {actual!r}")
    candidate, wires, file_proof = _load_candidate(candidate_path, evidence, order, expected[1], written_digest)
    before = order.stock.mapping
    after = tuple(wire.b_cavity for wire in wires) if wires else None
    moved = sum(old != new for old, new in zip(before, after)) if after is not None else None
    if moved != result["moved_terminals"]:
        raise RecheckError("候选线序文件的实际端子变更数与求解结果不一致")
    matrix = {board: {"required": board in order.targets, "before": before == mapping,
                      "after": after == mapping if after is not None else None}
              for board, mapping in required.items()}
    reported_matrix = result.get("matrix")
    if reported_matrix != matrix:
        differing = [b for b in matrix if reported_matrix.get(b) != matrix[b]] if isinstance(reported_matrix, dict) else []
        raise RecheckError(f"{differing or '板卡范围'} 兼容矩阵复核失败")
    proof = {"verdict": expected[0], "candidate": file_proof, "before": before, "after": after,
             "moved_terminals": moved, "matrix": matrix, "pin_table_mappings": required,
             "permissions": {"movable_ends": ["B"] if order.move_b else [],
                             "locked_a": sorted(order.locks_a), "locked_b": sorted(order.locks_b),
                             "protected_signals": sorted(evidence.protected_signals), "max_moved": order.max_moved}}
    return RecheckedWiring(candidate, wires, proof)
