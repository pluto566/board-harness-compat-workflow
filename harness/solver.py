"""Enumerate B-end wiring for already verified endpoints and constraints."""

from itertools import permutations

from .snapshot import BOARDS, CAVITIES

SIGNAL_PAIRS = {
    (("GND", "gnd"), ("GND", "gnd")),
    (("TX", "out"), ("RX", "in")),
    (("RX", "in"), ("TX", "out")),
}


def compatible(a, b):
    if a.signal == "PWR":
        return (b.signal == "PWR" and a.power_role == "source" and b.power_role == "sink"
                and a.voltage_mv == b.voltage_mv == 3300)
    return ((a.signal, a.direction), (b.signal, b.direction)) in SIGNAL_PAIRS


def _moves(before, after):
    return sum(a != b for a, b in zip(before, after))


def _requirements(endpoints):
    return {
        board: tuple(frozenset(b.cavity for b in endpoints[board] if compatible(a, b))
                     for a in endpoints["mainA"])
        for board in BOARDS[1:]
    }


def _fits(mapping, requirements):
    return all(cavity in choices for cavity, choices in zip(mapping, requirements))


def _unsat_details(endpoints, requirements, targets, before, move_b, locked_b, protected_b, max_moved):
    common = tuple(frozenset.intersection(*(requirements[b][i] for b in targets)) for i in range(len(CAVITIES)))
    conflicts = []
    for a, choices in zip(endpoints["mainA"], common):
        if choices:
            continue
        by_board = {b: sorted(requirements[b][a.cavity - 1]) for b in targets}
        conflicts.append({
            "cavity": a.cavity, "a_net": a.net, "signal": a.signal, "requirements": by_board,
            "reason": "、".join(f"{board} 需要 B 孔 {holes}" for board, holes in by_board.items()),
        })
    if conflicts:
        return "目标版本对同一导线要求的 B 端孔位无交集", conflicts, []

    # Each verified board has exactly one endpoint of each complementary role.
    wanted = tuple(next(iter(choices)) for choices in common)
    blockers = []
    if not move_b:
        blockers.append({"kind": "FIXED_MAPPING", "required_mapping": wanted})
    for kind, holes in (("LOCKED_B", locked_b), ("PROTECTED_B", protected_b)):
        for hole in sorted(holes):
            a_index = before.index(hole)
            if wanted[a_index] != hole:
                blockers.append({"kind": kind, "b_cavity": hole, "a_cavity": a_index + 1,
                                 "required_b_cavity": wanted[a_index]})
    minimum = _moves(before, wanted)
    if max_moved is not None and minimum > max_moved:
        blockers.append({"kind": "MOVE_LIMIT", "limit": max_moved, "required_moves": minimum})
    return "目标线序与当前改针权限、锁孔或移动上限冲突", [], blockers


def solve(endpoints, before, targets, *, move_b, locked_b=frozenset(), protected_b=frozenset(), max_moved=None):
    """Mappings list the B hole occupied by each wire in A1..A4 order."""
    candidates = tuple(permutations(CAVITIES)) if move_b else (before,)
    requirements = _requirements(endpoints)
    # A locked B hole protects the wire currently occupying that hole.
    locks = {before.index(hole): hole for hole in locked_b | protected_b}
    legal = []
    for candidate in candidates:
        moved = _moves(before, candidate)
        if (all(candidate[i] == hole for i, hole in locks.items())
                and (max_moved is None or moved <= max_moved)):
            legal.append((moved, candidate))
    feasible = [(moved, candidate) for moved, candidate in legal
                if all(_fits(candidate, requirements[b]) for b in targets)]
    moved, after = min(feasible) if feasible else (None, None)
    result = {
        "verdict": ("UNSAT" if after is None else "REPIN" if moved else "PASS"),
        "before": before, "after": after, "moved_terminals": moved,
        "counts": {"generated": len(candidates), "legal": len(legal), "feasible": len(feasible)},
        "matrix": {
            b: {"required": b in targets, "before": _fits(before, req),
                "after": _fits(after, req) if after is not None else None}
            for b, req in requirements.items()
        },
    }
    if after is None:
        reason, conflicts, blockers = _unsat_details(
            endpoints, requirements, targets, before, move_b, locked_b, protected_b, max_moved,
        )
        result.update(reason=reason, conflicts=conflicts, blockers=blockers, checked_permutations=len(candidates))
    else:
        result["alternative_optima"] = sum(cost == moved for cost, _ in feasible)
    return result
