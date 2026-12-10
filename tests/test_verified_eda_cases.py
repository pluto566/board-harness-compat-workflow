"""Frozen JLCEDA evidence and native V2 benchmark order regressions."""

from __future__ import annotations

import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cases.benchmarks.verified_eda import ROOT, SNAPSHOT_ID, load_eda_case, load_eda_workspace, read_eda_order
from harness import ConfirmationRequiredV2, canonical_json_str, strict_json_object
from harness.adapters import JlcedaV2Adapter
from harness.catalog import ConnectorCatalog
from harness.order_flow.order_builder import build_work_order_v2


class VerifiedEdaCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ws = load_eda_workspace()

    def test_workspace_preserves_evidence_and_reads_each_source_once(self) -> None:
        manifest_path = ROOT / "fixtures/m1_snapshot.json"
        manifest = strict_json_object(manifest_path.read_bytes(), str(manifest_path))
        reads: Counter[Path] = Counter()
        original_read_bytes = Path.read_bytes

        def record_read(path: Path) -> bytes:
            reads[path.resolve()] += 1
            return original_read_bytes(path)

        with patch.object(Path, "read_bytes", record_read):
            ws = load_eda_workspace()

        self.assertEqual(reads[manifest_path.resolve()], 1)
        for entry in manifest["files"]:
            self.assertEqual(reads[(ROOT / entry["path"]).resolve()], 1, entry["path"])
        self.assertEqual(ws.evidence_tier, "eda_verified")
        self.assertTrue(ws.trust_verified)
        self.assertEqual(ws.snapshot_id, SNAPSHOT_ID)
        self.assertEqual(ws.source, "development-snapshot/1")
        self.assertEqual(ws.protected_signals, frozenset({"PWR", "GND"}))
        self.assertEqual(set(ws.board_map()), {"mainA", "subB0", "subB1"})
        self.assertEqual(set(ws.inventory_map()), {"H01", "H02"})
        self.assertEqual(set(ws.connector_catalog_map()), {"B4B-XH-A", "XHP-4"})

        # Check view fidelity
        view = ws.find_view("B4B-XH-A", "mounting_surface", "boss_right", "left")
        self.assertIsNotNone(view)
        assert view is not None
        self.assertEqual(view.cavity_order, ("4", "3", "2", "1"))
        self.assertEqual(view.resolve_position(1), "4")
        self.assertEqual(view.resolve_position(4), "1")
        # Unverified views must NOT be fabricated
        self.assertIsNone(ws.find_view("XHP-4", "wire_side", "boss_right", "left"))

        # Check mainA vs subB0 vs subB1 electrical attributes & provenance
        main_j1 = ws.get_board("mainA").get_connector("J1")
        sub0_j1 = ws.get_board("subB0").get_connector("J1")
        sub1_j1 = ws.get_board("subB1").get_connector("J1")
        self.assertTrue(main_j1.geometry_verified)
        self.assertEqual(main_j1.pin_by_cavity("1").electrical.role, "source")  # type: ignore[union-attr]
        self.assertEqual(main_j1.pin_by_cavity("1").electrical.voltage_nom_mv, 3300)  # type: ignore[union-attr]
        self.assertEqual(sub0_j1.pin_by_cavity("2").electrical.role, "rx")  # type: ignore[union-attr]
        self.assertEqual(sub1_j1.pin_by_cavity("2").electrical.role, "tx")  # type: ignore[union-attr]
        self.assertEqual(sub1_j1.pin_by_cavity("3").electrical.role, "rx")  # type: ignore[union-attr]
        self.assertIn("net_member", main_j1.pin_by_cavity("2").sources_dict)  # type: ignore[union-attr]
        self.assertIn("power_role", main_j1.pin_by_cavity("1").sources_dict)  # type: ignore[union-attr]

        # Check H01 and H02 conductors
        h01 = ws.get_harness("H01")
        h02 = ws.get_harness("H02")
        self.assertEqual(
            [(c.terminals_on_end("A")[0].cavity_id, c.terminals_on_end("B")[0].cavity_id) for c in h01.conductors],
            [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")],
        )
        self.assertEqual(
            [(c.terminals_on_end("A")[0].cavity_id, c.terminals_on_end("B")[0].cavity_id) for c in h02.conductors],
            [("1", "1"), ("2", "3"), ("3", "2"), ("4", "4")],
        )
        self.assertEqual(h01.continuity_tier, "unmeasured")
        # Full workspace serializes cleanly
        self.assertEqual(strict_json_object(canonical_json_str(ws.to_dict()), "ws")["snapshot_id"], SNAPSHOT_ID)

    def test_archived_jlceda_exports_via_v2_adapter_when_present(self) -> None:
        eda01 = ROOT / "runs/eda01"
        if not (eda01 / "snapshot.json").is_file():
            self.skipTest("runs/eda01 not present in workspace")
        adapter = JlcedaV2Adapter()
        catalog = ConnectorCatalog(self.ws.connectors)
        for expected in self.ws.boards:
            with self.subTest(board=expected.board_id):
                board = adapter.load_board(
                    eda01 / "exports" / expected.board_id, board_id=expected.board_id, catalog=catalog,
                )
                self.assertEqual(board.source_adapter, "jlceda-v2")
                self.assertEqual(board.evidence_tier, "eda_verified")
                self.assertEqual(board.nets, expected.nets)
                self.assertTrue(board.get_connector("J1").geometry_verified)

    def test_frozen_cases_and_visual_lock_resolution(self) -> None:
        ws1, ord1, exp1 = load_eda_case("cases/case01_reuse.json", self.ws)
        self.assertEqual(ord1.candidate_harnesses, ("H01",))
        self.assertEqual(ord1.required_board_ids, ("subB0",))
        self.assertEqual(ord1.movable_ends, frozenset())
        self.assertEqual(exp1["verdict"], "PASS")
        self.assertEqual(ws1.snapshot_id, SNAPSHOT_ID)

        _, ord2, exp2 = load_eda_case("cases/case02_repin.json", self.ws)
        self.assertEqual(ord2.required_board_ids, ("subB1",))
        self.assertEqual(ord2.movable_ends, frozenset({"B"}))
        self.assertEqual(ord2.physical_locks_for_end("B"), frozenset({"1", "4"}))
        self.assertEqual(exp2["moved_terminals"], 2)

        _, ord3, exp3 = load_eda_case("cases/case03_unsat.json", self.ws)
        self.assertEqual(ord3.required_board_ids, ("subB0", "subB1"))
        self.assertEqual(exp3["verdict"], "UNSAT")

        visual_state = {
            "candidate_harnesses": ["H01"],
            "targets": [{"board_id": "subB1"}],
            "movable_ends": ["B"],
            "max_moved": 2,
            "locks": [{
                "kind": "visual",
                "end_id": "B",
                "part_number": "B4B-XH-A",
                "face": "mounting_surface",
                "key_orientation": "boss_right",
                "reference_edge": "left",
                "position": 1,
            }],
        }
        v2_order, issues = build_work_order_v2(visual_state, self.ws, order_id="T-VIS")
        self.assertEqual(issues, [])
        assert v2_order is not None
        self.assertEqual(len(v2_order.locks), 1)
        self.assertEqual(v2_order.locks[0].kind, "visual")
        self.assertEqual(v2_order.locks[0].resolved_cavity, "4")
        self.assertEqual(v2_order.physical_locks_for_end("B"), frozenset({"4"}))
        self.assertEqual(v2_order.max_moved, 2)

    def test_invalid_snapshot_id_raises_confirmation_required_v2(self) -> None:
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            load_eda_workspace(trusted_id="0" * 64)
        self.assertEqual(ctx.exception.issue.code, "UNAPPROVED_SNAPSHOT")


    def test_changed_export_bytes_block_frozen_workspace(self) -> None:
        manifest_path = ROOT / "fixtures/m1_snapshot.json"
        manifest = strict_json_object(manifest_path.read_bytes(), str(manifest_path))
        changed_rel = "exports/mainA/export.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = root / manifest_path.relative_to(ROOT)
            snapshot.parent.mkdir()
            snapshot.write_bytes(manifest_path.read_bytes())
            for entry in manifest["files"]:
                rel = entry["path"]
                destination = root / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                raw = (ROOT / rel).read_bytes()
                destination.write_bytes(raw + b" " if rel == changed_rel else raw)

            with self.assertRaises(ConfirmationRequiredV2) as ctx:
                load_eda_workspace(root)
        self.assertEqual(ctx.exception.issue.code, "SNAPSHOT_DIGEST")
        self.assertEqual(ctx.exception.issue.source, changed_rel)

    def test_changed_frozen_case_does_not_load_recorded_order(self) -> None:
        rel = "cases/case02_repin.json"
        case = strict_json_object((ROOT / rel).read_bytes(), rel)
        case["locked_cavities"] = []
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            read_eda_order(case, rel)
        self.assertEqual(ctx.exception.issue.code, "BENCHMARK_CASE_DIGEST")
