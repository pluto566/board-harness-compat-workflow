"""Offline acceptance checks on a sealed real-client run."""

import json
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness.legacy.evidence import normalized_boards, verify_evidence, verify_snapshot
from harness.legacy import run_case
from harness.legacy.m2_snapshot import RUN_MANIFEST, approval_path, read_eda_snapshot
from harness.legacy.recheck import RecheckError
from harness.legacy.snapshot import (
    BOARDS, ROOT, ConfirmationRequired, Issue, export_paths, file_entry, json_bytes, manifest_id, read_snapshot,
)
from harness.legacy.workflow import _write_candidate, review

from .core_suite import _confirmation, _record, draft
from .faults import changed_pcb_pad

CASE_FIELDS = ("verdict", "before", "after", "moved_terminals", "matrix", "moves", "conflicts", "blockers",
               "counts", "constraints", "wires")


def baseline_comparisons(evidence, scenarios):
    baseline = verify_evidence()
    if isinstance(baseline, Issue):
        yield _record("M1 对照可用", {"verified": False, "issue": baseline.__dict__}, verified=True)
        return
    before, after = normalized_boards(baseline), normalized_boards(evidence)
    for board in BOARDS:
        yield _record(f"{board} 规范化端点与拓扑", after[board], **before[board])
    for scenario in scenarios:
        name = scenario["name"]
        if not name.startswith("case"):
            continue
        expected = run_case(ROOT, f"cases/{name}.json", baseline)
        actual = scenario["result"]
        yield _record(f"{name} 与 M1 一致", {k: actual.get(k) for k in CASE_FIELDS},
                      **{k: expected.get(k) for k in CASE_FIELDS})


def _with_reapproved_manifest(root, trust):
    """Change only the temporary test authority and outer file entries."""
    path = root / RUN_MANIFEST
    manifest = json.loads(path.read_bytes())
    manifest.pop("snapshot_id")
    manifest["files"] = [file_entry(e["path"], (root / e["path"]).read_bytes()) for e in manifest["files"]]
    snapshot_id = manifest_id(manifest)
    path.write_bytes(json_bytes(dict(manifest, snapshot_id=snapshot_id)))
    authority = approval_path(manifest["run_id"], trust)
    authority.parent.mkdir()
    authority.write_bytes((snapshot_id + "\n").encode("ascii"))


def _verify_test_copy(root, trust):
    try:
        return verify_snapshot(read_eda_snapshot(root, read_snapshot(), trust_root=trust))
    except ConfirmationRequired as exc:
        return exc.issue


def _swap_products(root):
    for a, b in zip(export_paths("subB0"), export_paths("subB1")):
        first, second = (root / a).read_bytes(), (root / b).read_bytes()
        (root / a).write_bytes(second)
        (root / b).write_bytes(first)


def _fault_copy(snapshot_root, name, mutate, expected_code, expected_path, *, reapprove=False):
    with TemporaryDirectory(prefix="m2-fault-") as directory:
        sandbox = Path(directory)
        root = copytree(snapshot_root, sandbox / "snapshot", ignore=ignore_patterns("reports"))
        mutate(root)
        if reapprove:
            authority = sandbox / "test-approval"
            _with_reapproved_manifest(root, authority)
            evidence = _verify_test_copy(root, authority)
        else:
            evidence = verify_evidence(snapshot_path=root)
        result = review(evidence, draft(targets=("subB0",), ends=("B",)))
    return _confirmation(name, result, expected_code, expected_path)


def _check_tampered_candidate(evidence, path):
    def tamper(target, *args):
        digest = _write_candidate(target, *args)
        candidate = json.loads(target.read_bytes())
        candidate["wires"][1]["b_cavity"], candidate["wires"][2]["b_cavity"] = 2, 3
        target.write_bytes(json_bytes(candidate))
        return digest

    path.parent.mkdir()
    result = {}
    with patch("harness.legacy.workflow._write_candidate", side_effect=tamper):
        try:
            result = review(evidence, draft(ends=("B",), locked_b=(1, 4)), candidate_path=path)
        except RecheckError as exc:
            result = {"blocked": "H01-W2" in str(exc), "error": str(exc), "plan": None}
    return _record("重读并拦截篡改后的改针文件", result, blocked=True, plan=None)


def fault_scenarios(snapshot_root, evidence, report_dir):
    b0_export, b0_net, b0_sums = export_paths("subB0")
    pcb_path, changed = changed_pcb_pad()

    def stale_b0(root):
        (root / pcb_path).write_bytes(changed)
        for path in export_paths("subB0"):
            (root / path).write_bytes((ROOT / path).read_bytes())

    yield _fault_copy(snapshot_root, "删除本次新网表", lambda root: (root / b0_net).unlink(),
                      "MISSING_EVIDENCE", b0_net)
    yield _fault_copy(snapshot_root, "交换 B0/B1 实际导出", _swap_products, "SNAPSHOT_DIGEST", b0_sums)
    yield _fault_copy(snapshot_root, "交换 B0/B1 后重批外层清单", _swap_products,
                      "RUN_NETLIST_BYTES", b0_net, reapprove=True)
    yield _fault_copy(snapshot_root, "同 UUID 改 PCB 并搭配 M1 旧导出", stale_b0,
                      "SNAPSHOT_DIGEST", b0_sums)
    yield _fault_copy(snapshot_root, "同 UUID 改 PCB 搭配旧导出并重批外层清单", stale_b0,
                      "RUN_PROJECT_CHANGED", pcb_path, reapprove=True)
    yield _fault_copy(snapshot_root, "替换为 M1 旧 JSON 并重批外层清单",
                      lambda root: (root / b0_export).write_bytes((ROOT / b0_export).read_bytes()),
                      "RUN_EXPORT_BYTES", b0_export, reapprove=True)
    yield _check_tampered_candidate(evidence, report_dir / "faults/tampered-candidate.json")
