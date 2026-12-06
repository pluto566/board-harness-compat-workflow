"""Compatibility commands for the first three cases and the evidence report."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from .evidence import verify_evidence
from .snapshot import ConfirmationRequired, Issue, ROOT, json_object, read_bytes
from .workflow import needs_confirmation, review


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=path.stem + "-", suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_case(root, path, evidence, *, candidate_path=None):
    try:
        case = json_object(read_bytes(root, path), path)
    except ConfirmationRequired as exc:
        return dict(needs_confirmation(exc.issue), id=Path(path).stem, match_expected=False)
    result = review(evidence, case, legacy=True, source=path, candidate_path=candidate_path)
    if result.get("wires"):
        result["evidence_scope"] = result["evidence"]
        result["evidence"] = [
            f"{row['a']} = {row['a_net']}  ← exports/mainA/export.json 焊盘网" for row in result["wires"]
        ]
    expected = case.get("expected")
    matched = (isinstance(expected, dict) and result["verdict"] == expected.get("verdict")
               and ("moved_terminals" not in expected or result.get("moved_terminals") == expected["moved_terminals"]))
    result.update(id=case.get("id", Path(path).stem), title=case.get("title"), work_order=case.get("work_order"),
                  required_boards=case.get("required_boards"), movable_ends=case.get("movable_ends", []),
                  locked_cavities=case.get("locked_cavities", []), expected=expected, match_expected=matched)
    return result


def _print_case(result):
    print(f"===== {result['id']}  {result.get('title') or ''}")
    if result.get("work_order"):
        print(f"  工单: {result['work_order']}")
    moved = result.get("moved_terminals")
    suffix = f"  移动端子 {moved} 个" if moved is not None else ""
    print(f"  结果: {result['verdict']}{suffix}")
    if result.get("reason"):
        print(f"  原因: {result['reason']}")
    for row in result.get("wires", []):
        mark = "  ← 改" if row["changed"] else ""
        print(f"    {row['a']}({row['a_net']}) → {row['b']}({row['b_net']}){mark}")
    for conflict in result.get("conflicts", []):
        print(f"    冲突针位 {conflict['cavity']}（{conflict['a_net']}/{conflict['signal']}）: {conflict['reason']}")
    print(f"  预期: {result.get('expected')}  → {'一致' if result['match_expected'] else '不一致'}")
    print()


def solve_main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", help="只跑某个案例 id")
    args = parser.parse_args(argv)
    paths = sorted((ROOT / "cases").glob("case*.json"))
    paths = [p.relative_to(ROOT).as_posix() for p in paths if args.case is None or p.stem == args.case]
    if not paths:
        print("没有找到案例文件", file=sys.stderr)
        return 2
    evidence = verify_evidence(ROOT)
    results = [run_case(ROOT, path, evidence) for path in paths]
    for result in results:
        _print_case(result)
    passed = sum(r["match_expected"] for r in results)
    path = "out/reports/cases.json"
    write_report(ROOT / path, {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cases": results, "all_match_expected": passed == len(results),
    })
    print(f"CASES {'PASS' if passed == len(results) else 'FAIL'} ({passed}/{len(results)} 与预期一致) -> {path}")
    return 0 if passed == len(results) else 1


def evidence_main():
    evidence = verify_evidence(ROOT)
    report = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"), "boards": []}
    if isinstance(evidence, Issue):
        report.update(passed=False, issues=[asdict(evidence)])
        print(f"[FAIL] {evidence.code} {evidence.source}: {evidence.detail}")
    else:
        report.update(passed=True, snapshot_id=evidence.snapshot_id)
        for board, endpoints in evidence.endpoints.items():
            proof = evidence.board_proofs[board]
            checks = (
                ("E1", "冻结清单中的导出与 SHA256SUMS 齐全"),
                ("E1b", "文件字节与冻结清单及 SHA256SUMS 一致"),
                ("IDENTITY", "工程索引、图页、原理图和 PCB UUID 与导出一致"),
                ("E2", "J1/U1/C1 引脚和焊盘逐脚对应"),
                ("E3", "原理图、Protel2 和 PCB 网络一致"),
                ("E4", " / ".join(f"J1.{pin.pad} = {pin.net}" for pin in endpoints)),
                ("E5", " / ".join(f"{pin.net} → {pin.device_pin} {pin.signal}/{pin.direction}" for pin in endpoints)),
                ("E6", "安装面 1 号在右端，四个焊盘共线、节距 2.50 mm、有镀层通孔"),
            )
            print(f"[PASS] {board}")
            for name, detail in checks:
                print(f"   ok   {name}: {detail}")
            report["boards"].append({
                "board": board, "passed": True, "sha256": dict(proof.digests), "nets": dict(proof.nets),
                "checks": [{"check": name, "ok": True, "detail": detail} for name, detail in checks],
            })
    path = "out/reports/evidence.json"
    write_report(ROOT / path, report)
    print(f"EVIDENCE {'PASS' if report['passed'] else 'FAIL'} -> {path}")
    return 0 if report["passed"] else 1
