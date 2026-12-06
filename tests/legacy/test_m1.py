import json
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness.legacy.evidence import verify_evidence
from harness.legacy.orders import normalize_order
from harness.legacy.recheck import recheck
from harness.legacy.snapshot import EVIDENCE_PATHS, MANIFEST, ROOT, Issue, export_paths, inventory_path, project_paths
from harness.legacy.solver import solve
from harness.legacy.workflow import _write_candidate, review
from tests.legacy.core_suite import combination_results, draft, evidence_scenarios, order_scenarios
from tests.legacy.faults import bundle, change_export, json_bytes


class SolveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = verify_evidence()
        if isinstance(cls.evidence, Issue):
            raise AssertionError(cls.evidence)

    def test_original_and_new_work_orders(self):
        for case in order_scenarios(self.evidence):
            with self.subTest(case=case["name"]):
                self.assertEqual(case["expected"], case["observed"])

    def test_independent_exhaustive_oracle(self):
        rows = list(combination_results(self.evidence))
        self.assertEqual(len(rows), 2304)
        self.assertEqual(len({(r["before"], tuple(r["locked_b"]), r["move_b"], r["targets"]) for r in rows}), 2304)
        self.assertEqual([r for r in rows if not r["ok"]], [])

    def test_physical_lock_protects_current_wire_on_b_end(self):
        # A4 currently occupies B2, while A2 occupies B3 and already matches B1.
        before = (1, 3, 4, 2)
        args = (self.evidence.endpoints, before, ("subB1",))
        blocked = solve(*args, move_b=True, locked_b={2})
        permitted = solve(*args, move_b=True, locked_b={3})
        self.assertEqual(blocked["verdict"], "UNSAT")
        self.assertEqual(blocked["blockers"], [
            {"kind": "LOCKED_B", "b_cavity": 2, "a_cavity": 4, "required_b_cavity": 4},
        ])
        self.assertEqual((permitted["verdict"], permitted["after"], permitted["moved_terminals"]),
                         ("REPIN", (1, 3, 2, 4), 2))

    def test_default_power_and_ground_protection_is_applied_separately(self):
        result = review(self.evidence, draft(ends=("B",)))
        self.assertEqual(result["constraints"]["locked_b"], [])
        self.assertEqual(result["constraints"]["protected_b"], [1, 4])
        self.assertEqual(result["counts"], {"generated": 24, "legal": 2, "feasible": 1})

    def test_a_lock_keeps_a_hole_and_does_not_lock_a_b_hole(self):
        order = dict(draft(ends=("B",)), locks=[{"end": "A", "cavities": [2]}])
        result = review(self.evidence, order)
        self.assertEqual((result["verdict"], result["moved_terminals"]), ("REPIN", 2))
        self.assertEqual(result["constraints"]["locked_a"], [2])
        self.assertEqual(result["constraints"]["locked_b"], [])

    def test_invalid_constraint_types_are_not_interpreted_as_integers(self):
        for order, field in ((draft(locked_b=(True,)), "locks[0].cavities"),
                             (draft(max_moved=False), "max_moved")):
            with self.subTest(field=field):
                result = review(self.evidence, order)
                self.assertEqual(result["verdict"], "NEEDS_CONFIRMATION")
                self.assertEqual(result["issues"][0]["source"], f"order#{field}")
                self.assertIsNone(result["plan"])

    def test_work_order_cannot_replace_inventory_or_guess_a_default(self):
        result = review(self.evidence, draft(initial_mapping=[1, 2, 3, 4]))
        self.assertEqual(result["issues"][0]["code"], "ORDER_SCHEMA")
        file = "cases/case01_reuse.json"
        legacy = json.loads((ROOT / file).read_bytes())
        legacy["harness"]["initial_mapping"] = {"1": 1, "2": 3, "3": 2, "4": 4}
        result = review(self.evidence, legacy, source=file, legacy=True)
        self.assertEqual(result["verdict"], "NEEDS_CONFIRMATION")
        self.assertEqual(result["issues"][0]["source"], f"{file}#harness.initial_mapping")

    def test_repin_matrix_and_move_trace(self):
        result = review(self.evidence, draft(ends=("B",), locked_b=(1, 4)))
        self.assertEqual(result["matrix"], {
            "subB0": {"required": False, "before": True, "after": False},
            "subB1": {"required": True, "before": False, "after": True},
        })
        self.assertEqual(result["moves"], [
            {"wire": "H01-W2", "end": "B", "from": 2, "to": 3},
            {"wire": "H01-W3", "end": "B", "from": 3, "to": 2},
        ])
        tx = result["trace"]["subB1"][1]
        self.assertEqual((tx["wire_id"], tx["a"]["device_pin"], tx["a"]["signal"], tx["b_after"]["cavity"],
                          tx["b_after"]["device_pin"], tx["b_after"]["signal"]),
                         ("H01-W2", "U1.3", "TX", 3, "U1.4", "RX"))

    def test_independent_candidate_review_rejects_a_different_bijection(self):
        order = draft(ends=("B",), locked_b=(1, 4))

        def tamper(path, *args):
            digest = _write_candidate(path, *args)
            tampered = json.loads(path.read_bytes())
            tampered["wires"][1]["b_cavity"], tampered["wires"][2]["b_cavity"] = 2, 3
            path.write_bytes(json_bytes(tampered))
            return digest

        with patch("harness.legacy.workflow._write_candidate", side_effect=tamper):
            with self.assertRaisesRegex(RuntimeError, "H01-W2"):
                review(self.evidence, order)

    def test_independent_candidate_review_rejects_edits_to_candidate_bytes(self):
        def append_whitespace(path, *args):
            digest = _write_candidate(path, *args)
            with path.open("ab") as file:
                file.write(b"\n")
            return digest

        with patch("harness.legacy.workflow._write_candidate", side_effect=append_whitespace):
            with self.assertRaisesRegex(RuntimeError, "字节在写出后变化"):
                review(self.evidence, draft(ends=("B",)))

    def test_independent_review_checks_compatibility_matrix(self):
        order = draft(ends=("B",))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "candidate.json"
            result = review(self.evidence, order, candidate_path=path)
            result["matrix"]["subB0"]["after"] = True
            with self.assertRaisesRegex(RuntimeError, "subB0"):
                recheck(self.evidence, normalize_order(order, self.evidence, "test"), result, path,
                        written_digest=result["recheck_proof"]["candidate"]["sha256"])


class EvidenceTests(unittest.TestCase):
    def assert_blocked(self, changes, code, *, source=None, detail=None, approve=True, alter_manifest=None):
        with bundle(changes, approve=approve, alter_manifest=alter_manifest) as (root, trusted_id):
            result = review(verify_evidence(root, trusted_id=trusted_id), draft())
        self.assertEqual(result["verdict"], "NEEDS_CONFIRMATION", result)
        issue = result["issues"][0]
        self.assertEqual(issue["code"], code, result)
        self.assertIsNone(result["plan"])
        if source is not None:
            self.assertIn(source, issue["source"])
        if detail is not None:
            self.assertIn(detail, issue["detail"])

    def test_faults_through_the_same_workflow(self):
        for case in evidence_scenarios():
            with self.subTest(case=case["name"]):
                self.assertEqual(case["expected"], case["observed"])

    def test_detect_missing_manifest_entry(self):
        missing = EVIDENCE_PATHS[0]
        self.assert_blocked({}, "MANIFEST_FILES", source=f"{MANIFEST}#files", detail=missing,
                            alter_manifest=lambda data: data["files"].pop(0))

    def test_detect_duplicate_manifest_entry(self):
        self.assert_blocked({}, "MANIFEST_FILES", source="#files[1]", detail=EVIDENCE_PATHS[0],
                            alter_manifest=lambda data: data["files"].insert(0, data["files"][0]))

    def test_detect_duplicate_json_key(self):
        path = inventory_path("H01")
        invalid = (ROOT / path).read_bytes().replace(b'"harness_id":', b'"harness_id":"H99","harness_id":', 1)
        self.assert_blocked({path: invalid}, "INVALID_JSON", source=path, detail="harness_id")

    def test_wrong_project_name_and_actual_document_uuid(self):
        index, _, sheet, _, _ = project_paths("subB0")
        project = json.loads((ROOT / index).read_bytes())
        project["name"] = "subB1"
        self.assert_blocked({index: json_bytes(project)}, "BOARD_IDENTITY", source=index)
        wrong_sheet = (ROOT / project_paths("subB1")[2]).read_bytes()
        self.assert_blocked({sheet: wrong_sheet}, "BOARD_IDENTITY", source=sheet)

    def test_export_errors_and_ncs(self):
        export = export_paths("subB0")[0]
        self.assert_blocked(change_export("subB0", lambda data: data.update(errors=["incomplete"])),
                            "EXPORT_ERRORS", source=f"{export}#errors")
        def set_nc(data):
            next(c for c in data["schComponents"] if c["designator"] == "J1")["pins"][0]["noConnected"] = True
        self.assert_blocked(change_export("subB0", set_nc), "PIN_UNCONNECTED", source="schComponents[J1]")

    def test_raw_netlist_rejects_branch_ambiguity(self):
        net = export_paths("subB0")[1]
        for code, mutation in (
            ("DUPLICATE_NET", lambda data: data + b"(\nSUB_RX\nJ1-2 JST_XH_B4B-XH-A-SUB_RX Passive\n)\n"),
            ("DUPLICATE_NET_PIN", lambda data: data + b"(\nUNEXPECTED\nJ1-2 JST_XH_B4B-XH-A-SUB_RX Passive\n)\n"),
            ("EMPTY_NET", lambda data: data + b"(\nEMPTY\n)\n"),
            ("NETLIST_SYNTAX", lambda data: data.replace(b"J1-2 JST", b"INVALID JST", 1)),
            ("NET_MEMBERSHIP", lambda data: data + b"(\nUNEXPECTED\nJ1-5 ANOTHER-PIN Passive\n)\n"),
        ):
            with self.subTest(code=code):
                self.assert_blocked(change_export("subB0", lambda _: None, mutation), code, source=net)

    def test_embedded_schematic_netlist_matches_the_raw_export(self):
        def change_json_net(data):
            sch = json.loads(data["schNetlistJson"])
            j1 = next(c for c in sch["components"].values() if c["props"]["Designator"] == "J1")
            j1["pinInfoMap"]["2"]["net"] = "SUB_TX"
            data["schNetlistJson"] = json.dumps(sch)
        self.assert_blocked(change_export("subB0", change_json_net), "NET_MISMATCH",
                            source="#schNetlistJson.components.")

    def test_connector_rejects_bottom_rotation_and_noncollinear_pads(self):
        for key, value in (("layer", 2), ("rotation", 180), ("rotation", False)):
            with self.subTest(key=key, value=value):
                def reposition(data):
                    next(c for c in data["pcbComponents"] if c["designator"] == "J1")[key] = value
                self.assert_blocked(change_export("subB0", reposition), "CONNECTOR_PLACEMENT", source="#pcbComponents[J1]")
        def change_y(data):
            next(c for c in data["pcbComponents"] if c["designator"] == "J1")["pads"][1]["y"] += 10
        self.assert_blocked(change_export("subB0", change_y), "CONNECTOR_GEOMETRY", source="#pcbComponents[J1].pads")

    def test_repeated_stock_wire_or_b_cavity(self):
        path = inventory_path("H02")
        for field in ("wire_id", "b_cavity"):
            with self.subTest(field=field):
                stock = json.loads((ROOT / path).read_bytes())
                stock["wires"][1][field] = stock["wires"][0][field]
                self.assert_blocked({path: json_bytes(stock)}, "WIRE_MAPPING", source=f"{path}#wires[1]")

    def test_evidence_data_is_read_once_for_the_review(self):
        original_read = Path.read_bytes
        counts = Counter()
        with bundle({}) as (root, _):
            def counted(path):
                if path.is_relative_to(root):
                    counts[path.relative_to(root).as_posix()] += 1
                return original_read(path)
            with patch.object(Path, "read_bytes", counted):
                evidence = verify_evidence(root)
                (root / export_paths("subB1")[0]).write_bytes(b"changed after verification")
                result = review(evidence, draft(ends=("B",)))
            self.assertEqual(result["verdict"], "REPIN")
            self.assertEqual(counts, Counter({p: 1 for p in (MANIFEST, *EVIDENCE_PATHS)}))
            self.assertEqual(verify_evidence(root).code, "SNAPSHOT_DIGEST")


if __name__ == "__main__":
    unittest.main()
