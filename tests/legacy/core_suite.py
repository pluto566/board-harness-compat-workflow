"""Run the core scenarios and a solver-independent exhaustive oracle."""

from collections import Counter
from itertools import permutations, product
from pathlib import Path
from tempfile import mkdtemp

from harness.legacy.evidence import verify_evidence
from harness.legacy import run_case, write_report
from harness.legacy.recheck import RecheckError
from harness.legacy.snapshot import MANIFEST, PIN_TABLE, ROOT, Issue, export_paths, inventory_path
from harness.legacy.solver import solve
from harness.legacy.workflow import review

from .faults import bundle, change_export, duplicate_terminal, swapped_roles, wrong_board_identity

REF = {"subB0": (1, 2, 3, 4), "subB1": (1, 3, 2, 4)}
TARGETS = (("subB0",), ("subB1",), ("subB0", "subB1"))
CONFLICTS = {2: {"subB0": [2], "subB1": [3]}, 3: {"subB0": [3], "subB1": [2]}}


def draft(*, harness_id="H01", targets=("subB1",), ends=(), locked_b=(), **fields):
    return {
        "harness_id": harness_id, "required_boards": list(targets), "movable_ends": list(ends),
        "locks": [{"end": "B", "cavities": list(locked_b)}], **fields,
    }


def _record(name, result, **expected):
    actual = {k: result.get(k) for k in expected}
    return {"name": name, "expected": expected, "observed": actual, "ok": actual == expected,
            "result": result}


def _solution(name, result, verdict, mapping, moved, **extra):
    # A successful result must carry the candidate copy, including PASS with zero moves.
    projected = dict(result, has_plan=result.get("plan") is not None,
                     conflict_requirements={c["cavity"]: c["requirements"] for c in result.get("conflicts", [])})
    return _record(name, projected, verdict=verdict, after=mapping, moved_terminals=moved,
                   has_plan=mapping is not None, recheck="passed", **extra)


def _confirmation(name, result, code, source):
    issues = result.get("issues", [])
    projected = dict(result, issue_code=issues[0]["code"] if issues else None,
                     issue_source=issues[0]["source"] if issues else None)
    return _record(name, projected, verdict="NEEDS_CONFIRMATION", issue_code=code, issue_source=source, plan=None)


def order_scenarios(evidence, candidate_dir=None):
    # Case expectations come from the independent pin table, not result or work order fields.
    for name, version, verdict, count in (
        ("case01_reuse", "subB0", "PASS", 0),
        ("case02_repin", "subB1", "REPIN", 2),
        ("case03_unsat", None, "UNSAT", None),
    ):
        candidate_path = candidate_dir / f"{name}.json" if candidate_dir is not None else None
        result = run_case(ROOT, f"cases/{name}.json", evidence, candidate_path=candidate_path)
        if candidate_path is not None and result.get("plan") is not None:
            result["candidate_file"] = f"{candidate_dir.name}/{candidate_path.name}"
        yield _solution(name, result, verdict, REF.get(version), count, match_expected=True,
                        conflict_requirements=CONFLICTS if version is None else {})

    result = review(evidence, draft(harness_id="H02"))
    yield _solution("1324 禁改接 B1", result, "PASS", REF["subB1"], 0,
                    before=REF["subB1"], counts={"generated": 1, "legal": 1, "feasible": 1})
    result = review(evidence, draft(harness_id="H02", targets=("subB0",)))
    yield _solution("1324 禁改接 B0", result, "UNSAT", None, None, before=REF["subB1"],
                    blockers=[{"kind": "FIXED_MAPPING", "required_mapping": REF["subB0"]}])
    for harness in ("H01", "H02"):
        result = review(evidence, draft(harness_id=harness, targets=TARGETS[-1], ends=("B",), locked_b=(1, 4)))
        yield _solution(f"{harness} 锁 B 端 1/4 孔共用两版", result, "UNSAT", None, None,
                        counts={"generated": 24, "legal": 2, "feasible": 0}, conflict_requirements=CONFLICTS)
    result = review(evidence, draft(ends=("B",), locked_b=(2,)))
    yield _solution("B 端 2 孔锁定", result, "UNSAT", None, None,
                    blockers=[{"kind": "LOCKED_B", "b_cavity": 2, "a_cavity": 2, "required_b_cavity": 3}])
    result = review(evidence, draft(ends=("B",), max_moved=1))
    yield _solution("移动上限 1", result, "UNSAT", None, None,
                    blockers=[{"kind": "MOVE_LIMIT", "limit": 1, "required_moves": 2}])

    for name, order, code, field in (
        ("空目标", draft(targets=()), "TARGET_BOARDS", "required_boards"),
        ("未知版本", draft(targets=("subB9",)), "TARGET_BOARDS", "required_boards"),
        ("未知库存", draft(harness_id="H99"), "UNKNOWN_INVENTORY", "harness_id"),
        ("只准动 A", draft(ends=("A",)), "MOVE_SCOPE", "movable_ends"),
        ("无观察面与朝向", draft(ends=("B",), visual_refs=[{"end": "B", "position_from_left": 1}]),
         "VIEW_UNRESOLVED", "visual_refs[0]"),
        ("线壳观察方向未审核", draft(ends=("B",), visual_refs=[
            {"end": "B", "part_number": "XHP-4", "face": "wire_side",
             "key_orientation": "latch_up", "position_from_left": 1},
        ]), "VIEW_UNRESOLVED", "visual_refs[0]"),
    ):
        yield _confirmation(name, review(evidence, order), code, f"order#{field}")

    ref = {"end": "B", "face": "mounting_surface", "key_orientation": "boss_right", "position_from_left": 1}
    result = review(evidence, draft(ends=("B",), visual_refs=[ref]))
    result["resolved_cavities"] = [ref["cavity"] for ref in result.get("constraints", {}).get("resolved_visual_refs", [])]
    yield _solution("安装面左一孔定位", result, "REPIN", REF["subB1"], 2, resolved_cavities=[4])


def evidence_scenarios():
    export, net, sums = export_paths("subB0")
    original_sums = (ROOT / sums).read_bytes().splitlines(keepends=True)
    stale_export = {export: (ROOT / export).read_bytes() + b"\n"}
    faults = [
        ("快照摘要不符", stale_export, False, "SNAPSHOT_DIGEST", export),
        ("导出摘要不符", stale_export, True, "EXPORT_DIGEST", f"{sums}:1"),
        ("缺 SHA256SUMS", {sums: None}, False, "MISSING_EVIDENCE", sums),
        ("缺网表摘要项", {sums: original_sums[0]}, True, "INVALID_SUMS", sums),
        ("摘要项重复", {sums: b"".join(original_sums + original_sums[:1])}, True, "INVALID_SUMS", f"{sums}:3"),
        ("缺原始网表", {net: None}, False, "MISSING_EVIDENCE", net),
        ("端点角色互换", swapped_roles(), True, "ROLE_MISMATCH", f"{PIN_TABLE}:11"),
        ("B0 导出错绑 B1 UUID", wrong_board_identity(), True, "BOARD_IDENTITY", f"{export}#schematicPages"),
        ("重复原理图脚", duplicate_terminal("schComponents", "pins"), True, "DUPLICATE_PIN",
         f"{export}#schComponents[J1].pins[4].pinNumber"),
        ("重复 PCB 焊盘", duplicate_terminal("pcbComponents", "pads"), True, "DUPLICATE_PIN",
         f"{export}#pcbComponents[J1].pads[4].padNumber"),
        ("缺库存记录", {inventory_path("H02"): None}, False, "MISSING_EVIDENCE", inventory_path("H02")),
    ]
    for name, changes, approve, code, source in faults:
        with bundle(changes, approve=approve) as (root, trusted_id):
            # Ask for B1 even when B0 was tampered with. All three boards are in scope.
            result = review(verify_evidence(root, trusted_id=trusted_id), draft(ends=("B",)))
        yield _confirmation(name, result, code, source)
    with bundle({}, alter_manifest=lambda data: data.update(provenance="unapproved")) as (root, _):
        result = review(verify_evidence(root), draft())
    yield _confirmation("拒绝自行重算的未审核清单", result, "UNAPPROVED_SNAPSHOT", f"{MANIFEST}#snapshot_id")


def _reference(before, targets, move_b, locked_b):
    wanted = REF[targets[0]]
    if any(REF[b] != wanted for b in targets):
        return "UNSAT", None, None
    if wanted == before:
        return "PASS", before, 0
    # Compare which A wire occupies each B hole. This does not generate candidates.
    old_occupants = {hole: a for a, hole in enumerate(before, 1)}
    new_occupants = {hole: a for a, hole in enumerate(wanted, 1)}
    if not move_b or any(old_occupants[hole] != new_occupants[hole] for hole in locked_b):
        return "UNSAT", None, None
    moved = sum(old_occupants[hole] != new_occupants[hole] for hole in (1, 2, 3, 4))
    return "REPIN", wanted, moved


def combination_results(evidence):
    cavities = (1, 2, 3, 4)
    for before, mask, move_b, targets in product(permutations(cavities), range(16), (False, True), TARGETS):
        locked_b = frozenset(i for i in cavities if mask & (1 << (i - 1)))
        expected = _reference(before, targets, move_b, locked_b)
        # This test exercises the pure kernel without the product PWR/GND policy.
        result = solve(evidence.endpoints, before, targets, move_b=move_b, locked_b=locked_b)
        actual = result["verdict"], result["after"], result["moved_terminals"]
        yield {
            "before": before, "locked_b": sorted(locked_b), "move_b": move_b, "targets": targets,
            "expected": expected, "observed": actual, "ok": actual == expected,
        }


def _record_core(path, evidence, scenarios):
    combinations = list(combination_results(evidence))
    states = Counter(c["observed"][0] for c in combinations)
    differences = {
        field: sum(c["expected"][i] != c["observed"][i] for c in combinations)
        for i, field in enumerate(("verdict", "mapping", "moved_terminals"))
    }
    for item in scenarios:
        actual = item["observed"]
        observed = " ".join(str(actual[k]) for k in ("verdict", "after", "moved_terminals", "issue_code", "issue_source", "blocked")
                            if actual.get(k) is not None)
        print(f"  {'ok' if item['ok'] else 'FAIL'} {item['name']} | {observed}")
        if not item["ok"]:
            print(f"    预期 {item['expected']} | 实际 {actual}")
    passed = sum(item["ok"] for item in scenarios)
    combo_ok = len(combinations) == 2304 and not any(differences.values())
    ok = passed == len(scenarios) and combo_ok
    counts = {"total": len(combinations), "states": dict(states), "differences": differences}
    print(f"独立复核 {len(combinations):,} 组合，状态 {states.get('PASS', 0)}/{states.get('REPIN', 0)}/"
          f"{states.get('UNSAT', 0)} (PASS/REPIN/UNSAT)，差异 {differences}")
    write_report(path, {"snapshot_id": evidence.snapshot_id, "snapshot_source": evidence.source, "passed": ok,
                        "scenarios": scenarios, "combination_counts": counts, "combinations": combinations})
    print(f"CORE {'PASS' if ok else 'FAIL'} ({passed}/{len(scenarios)}) -> {path}")
    return 0 if ok else 1


def run_core(snapshot_path=None):
    evidence = verify_evidence(snapshot_path=snapshot_path)
    if isinstance(evidence, Issue):
        print(f"CORE FAIL [NEEDS_CONFIRMATION / {evidence.code}] {evidence.source}: {evidence.detail}")
        return 1
    if snapshot_path is None:
        print(f"开发快照 {evidence.snapshot_id}，三板核验通过")
        return _record_core(ROOT / "out/reports/core.json", evidence,
                            [*order_scenarios(evidence), *evidence_scenarios()])

    from .m2_core import baseline_comparisons, fault_scenarios

    print(f"正式快照 {evidence.snapshot_id}，三板运行证据核验通过")
    report_root = snapshot_path.resolve() / "reports"
    report_root.mkdir(exist_ok=True)
    report_dir = Path(mkdtemp(prefix="core-", dir=report_root))
    report_path = report_dir / "core.json"
    candidate_dir = report_dir / "candidates"
    candidate_dir.mkdir()
    try:
        orders = list(order_scenarios(evidence, candidate_dir))
        scenarios = [*orders, *evidence_scenarios(), *baseline_comparisons(evidence, orders),
                     *fault_scenarios(snapshot_path, evidence, report_dir)]
    except RecheckError as exc:
        write_report(report_path, {"snapshot_id": evidence.snapshot_id, "passed": False,
                                   "error": str(exc), "plan": None})
        print(f"CORE FAIL [RECHECK] {exc} -> {report_path}")
        return 1
    return _record_core(report_path, evidence, scenarios)
