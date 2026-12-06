"""Unit tests for harness Stage A: io_utils, immutable contracts, and legacy bridge."""

from __future__ import annotations

import json
import os
import socket
import time
import unittest
from collections import Counter
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness.legacy.evidence import verify_evidence
from harness.legacy.snapshot import DEVELOPMENT_SNAPSHOT_ID, ROOT, Issue

from harness import (
    ACTION_TIER_REPIN_SINGLE_END,
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CavitySpec,
    CompatibilityFinding,
    ConductorV2,
    ConfirmationRequiredV2,
    ConnectorSpec,
    ContinuityMeasurement,
    CostModel,
    DualCertificate,
    ElectricalAttr,
    FleetCoverResultV2,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    HazardAssessment,
    IssueV2,
    KeyingSpec,
    LockConstraint,
    LockError,
    MatrixCellV2,
    MoveOperation,
    ReadOnceStore,
    RecheckProofV2,
    RelaxationSuggestion,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    UnsatCertificate,
    ViewTransform,
    WorkOrderV2,
    WorkspaceEvidenceV2,
    atomic_write_bytes,
    atomic_write_json,
    canonical_json_str,
    directory_lock,
    is_pid_alive,
    json_bytes,
    load_v1_case_order,
    load_v1_workspace,
    manifest_id,
    project_v1_draft_order,
    project_v1_evidence,
    sha256_bytes,
    strict_json_loads,
    strict_json_object,
    write_new_bytes,
)


class IoUtilsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(prefix="harness-v2-io-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_strict_json_rejects_duplicate_keys_nan_infinity_and_surrogates(self) -> None:
        for payload in (
            '{"a": 1, "a": 2}',
            '{"nested": {"k": 1, "k": 2}}',
            '{"x": NaN}',
            '{"x": Infinity}',
            '{"x": -Infinity}',
            '{"bad": "\\ud800"}',
            "[1, 2, 3]",
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ConfirmationRequiredV2) as ctx:
                    strict_json_object(payload, "inline")
                self.assertEqual(ctx.exception.issue.code, "INVALID_JSON")

        self.assertEqual(strict_json_loads("[1, 2]", "arr"), [1, 2])
        with self.assertRaises(ValueError):
            json_bytes({"x": float("nan")})

    def test_manifest_id_is_key_order_independent(self) -> None:
        a = {"z": 1, "a": {"d": 4, "c": 3}}
        b = {"a": {"c": 3, "d": 4}, "z": 1}
        self.assertEqual(manifest_id(a), manifest_id(b))
        self.assertEqual(canonical_json_str(a), '{"a":{"c":3,"d":4},"z":1}')

    def test_atomic_write_and_write_new_bytes(self) -> None:
        target = self.root / "sub" / "report.json"
        digest = atomic_write_json(target, {"ok": True, "count": 2})
        self.assertEqual(digest, sha256_bytes(target.read_bytes()))
        self.assertEqual(strict_json_object(target.read_bytes(), str(target)), {"ok": True, "count": 2})
        self.assertEqual(list(target.parent.glob("*.tmp")), [])

        digest2 = atomic_write_bytes(target, b'{"ok":false}\n')
        self.assertNotEqual(digest, digest2)
        self.assertEqual(target.read_bytes(), b'{"ok":false}\n')

        immutable = self.root / "once.bin"
        write_new_bytes(immutable, b"v1")
        with self.assertRaises(FileExistsError):
            write_new_bytes(immutable, b"v2")
        self.assertEqual(immutable.read_bytes(), b"v1")

    def test_read_once_store_prevents_toctou_and_path_traversal(self) -> None:
        (self.root / "a").mkdir()
        p1 = self.root / "a/one.json"
        p2 = self.root / "a/two.txt"
        p1.write_bytes(b'{"k": 1}\n')
        p2.write_bytes(b"hello")

        expected = {
            "a/one.json": (len(b'{"k": 1}\n'), sha256_bytes(b'{"k": 1}\n')),
            "a/two.txt": (5, sha256_bytes(b"hello")),
        }

        original_read = Path.read_bytes
        counts: Counter[str] = Counter()

        def counted_read(path_obj: Path) -> bytes:
            if path_obj.resolve().is_relative_to(self.root.resolve()):
                counts[path_obj.resolve().relative_to(self.root.resolve()).as_posix()] += 1
            return original_read(path_obj)

        with patch.object(Path, "read_bytes", counted_read):
            store = ReadOnceStore.load(self.root, ("a/one.json", "a/two.txt"), expected_entries=expected)
            p1.write_bytes(b'{"k": 999}\n')
            self.assertEqual(store.get_json_object("a/one.json"), {"k": 1})
            self.assertEqual(store.get_text("a/two.txt"), "hello")

        self.assertEqual(counts, Counter({"a/one.json": 1, "a/two.txt": 1}))

        with self.assertRaises(ConfirmationRequiredV2) as mismatch:
            ReadOnceStore.load(self.root, ("a/one.json",), expected_entries=expected)
        self.assertEqual(mismatch.exception.issue.code, "SNAPSHOT_DIGEST")

        for bad_path in ("../escape.txt", "/abs/path", "a\\two.txt", "a/./two.txt"):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(ConfirmationRequiredV2) as bad:
                    ReadOnceStore.load(self.root, (bad_path,))
                self.assertEqual(bad.exception.issue.code, "INVALID_PATH")

    def test_directory_lock_active_blocking_and_stale_recovery(self) -> None:
        lock_dir = self.root / "order_lock"
        self.assertTrue(is_pid_alive(os.getpid()))

        with directory_lock(lock_dir, owner="holder-1") as meta:
            self.assertEqual(meta["pid"], os.getpid())
            self.assertTrue((lock_dir / ".lock").is_file())
            with self.assertRaises(LockError):
                with directory_lock(lock_dir, timeout_seconds=0.0, owner="holder-2"):
                    pass
        self.assertFalse((lock_dir / ".lock").exists())

        # Stale by expired timestamp
        stale_time = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "owner": "old-run",
            "token": "expired-token",
            "acquired_at": "2020-01-01T00:00:00.000+00:00",
            "acquired_epoch": time.time() - 600.0,
        }
        (lock_dir / ".lock").write_bytes(json_bytes(stale_time))
        with directory_lock(lock_dir, stale_after_seconds=60.0, owner="reclaimer-time") as recovered:
            self.assertEqual(recovered["owner"], "reclaimer-time")
        self.assertFalse((lock_dir / ".lock").exists())

        # Stale by dead local PID
        stale_pid = {
            "pid": 99999999,
            "hostname": socket.gethostname(),
            "owner": "crashed-proc",
            "token": "dead-pid-token",
            "acquired_at": "2026-12-05T12:00:00.000+00:00",
            "acquired_epoch": time.time(),
        }
        (lock_dir / ".lock").write_bytes(json_bytes(stale_pid))
        with patch("harness.io_utils.is_pid_alive", return_value=False):
            with directory_lock(lock_dir, stale_after_seconds=300.0, owner="reclaimer-pid") as recovered:
                self.assertEqual(recovered["owner"], "reclaimer-pid")
        self.assertFalse((lock_dir / ".lock").exists())


class ContractsTests(unittest.TestCase):
    def test_exact_integer_enforcement_rejects_bool_and_float(self) -> None:
        with self.assertRaises(TypeError):
            ElectricalAttr(bus_group="PWR_3V3", protocol="PWR", role="source", voltage_nom_mv=3.3)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ElectricalAttr(bus_group="PWR_3V3", protocol="PWR", role="source", current_ma=True)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            CavitySpec(cavity_id="1", default_pad="1", x_um=2500.0)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            CostModel(repin_default_cost=False)  # type: ignore[arg-type]

        pin_attr = ElectricalAttr(bus_group="PWR_3V3", protocol="PWR", role="source", voltage_nom_mv=3300)
        with self.assertRaises(FrozenInstanceError):
            pin_attr.voltage_nom_mv = 5000  # type: ignore[misc]

    def test_lock_constraint_tagged_union_prevents_mixed_projections(self) -> None:
        phys = LockConstraint(kind="physical", end_id="B", cavities=("1", "4"))
        vis = LockConstraint(
            kind="visual",
            end_id="B",
            part_number="B4B-XH-A",
            face="mounting_surface",
            key_orientation="boss_right",
            reference_edge="left",
            position=1,
            resolved_cavity="4",
        )
        emp = LockConstraint(kind="empty", end_id="B", cavities=("3",))
        sig = LockConstraint(kind="signal", signals=("PWR", "GND"))
        self.assertEqual((phys.kind, vis.kind, emp.kind, sig.kind), ("physical", "visual", "empty", "signal"))

        # Must reject mixing physical cavities and visual fields
        with self.assertRaises(ValueError):
            LockConstraint(kind="visual", end_id="B", cavities=("4",), position=1)
        with self.assertRaises(ValueError):
            LockConstraint(kind="physical", end_id="B", cavities=("1",), position=1)
        with self.assertRaises(ValueError):
            LockConstraint(kind="physical", end_id="B", cavities=())
        with self.assertRaises(ValueError):
            LockConstraint(kind="signal", signals=(), nets=())
        with self.assertRaises(ValueError):
            LockConstraint(kind="unknown", end_id="B")

    def test_view_transform_single_and_multi_row_and_conductors(self) -> None:
        single = ViewTransform(
            part_number="B4B-XH-A",
            face="mounting_surface",
            key_orientation="boss_right",
            cavity_order=("4", "3", "2", "1"),
        )
        self.assertEqual(single.resolve_position(1), "4")
        self.assertEqual(single.resolve_position(4), "1")
        self.assertIsNone(single.resolve_position(5))

        dual_row = ViewTransform(
            part_number="HDR-2X4",
            face="mating_face",
            key_orientation="notch_top",
            cavity_order=("A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"),
            row_count=2,
        )
        self.assertEqual(dual_row.resolve_position(3, row=2), "B3")
        self.assertIsNone(dual_row.resolve_position(1, row=3))

        floating = ConductorV2(conductor_id="W_SPARE", terminals=(TerminalRef("A", "A4"),))
        p2p = ConductorV2(conductor_id="W_TX", terminals=(TerminalRef("A", "A1"), TerminalRef("B", "B1")))
        splice = ConductorV2(
            conductor_id="W_GND_Y",
            terminals=(TerminalRef("A", "SHIELD"), TerminalRef("B", "B4"), TerminalRef("C", "1")),
        )
        self.assertTrue(floating.is_floating)
        self.assertTrue(p2p.is_point_to_point)
        self.assertTrue(splice.is_branch)

    def test_hall_witness_and_full_contract_serialization(self) -> None:
        with self.assertRaises(ValueError):
            HallWitness(left_set=("W1", "W2"), right_neighbors=("B1", "B2"))

        cavity = CavitySpec(cavity_id="A1", default_pad="1", row=1, col=1, x_um=0, y_um=0)
        keying = KeyingSpec(keying_code="K1", key_feature="notch_top", mating_series=("SERIES1",))
        view = ViewTransform(part_number="P1", face="mating_face", key_orientation="notch_top", cavity_order=("A1",))
        conn_spec = ConnectorSpec(
            part_number="P1",
            manufacturer="JST",
            series="SERIES1",
            gender="header",
            mounting="smd_vertical",
            pitch_um=2000,
            rows=1,
            circuits=1,
            cavities=(cavity,),
            keying=keying,
            views=(view,),
        )
        elec = ElectricalAttr(
            bus_group="CAN0",
            protocol="CAN",
            role="diff_p",
            voltage_nom_mv=2500,
            voltage_min_mv=1500,
            voltage_max_mv=3500,
            max_tolerant_mv=12000,
            current_ma=50,
            isolation_domain="ISO_CAN",
            diff_pair_id="CAN0_DIFF",
            active_low=False,
            pull_type="push_pull",
        )
        pin = BoardPinV2(
            board_id="mainA",
            connector_ref="J2",
            cavity_id="A1",
            pad_id="1",
            net_name="CAN_H",
            electrical=elec,
            device_pins=("U2.7",),
            pin_names=("CANH",),
            sources=(("net", "mainA.net"),),
        )
        bconn = BoardConnectorV2(
            board_id="mainA",
            connector_ref="J2",
            part_number="P1",
            footprint_name="FP_P1",
            pins=(pin,),
            geometry_verified=True,
        )
        artifact = BoardArtifactV2(
            artifact_id="abc123",
            board_id="mainA",
            family="main",
            revision="A",
            role="host",
            source_adapter="kicad",
            evidence_tier="eda_verified",
            connectors=(bconn,),
        )
        topo = HarnessTopologyV2(
            harness_id="H10",
            ends=(HarnessEndV2("A", "H_P1"), HarnessEndV2("B", "H_P1")),
            conductors=(ConductorV2("W1", (TerminalRef("A", "A1"), TerminalRef("B", "A1"))),),
        )
        move = MoveOperation(conductor_id="W1", end_id="B", action="move", from_cavity="A1", to_cavity="A2", cost=100, step_order=1)
        cand = CandidateWiringV2(snapshot_id="snap1", harness_id="H10", topology=topo, moves=(move,))
        dual = DualCertificate(
            algorithm="sap_dijkstra_johnson",
            left_keys=("W1",),
            right_keys=("A1",),
            dual_u=(0,),
            dual_v=(100,),
            objective_value=100,
            slack_verified=True,
        )
        sol = SolveSolutionV2(
            rank=1,
            harness_id="H10",
            verdict="REPIN",
            action_tier=ACTION_TIER_REPIN_SINGLE_END,
            total_cost=100,
            moved_terminals=1,
            cycle_complexity=0,
            candidate=cand,
            moves=(move,),
            dual_certificate=dual,
            compatible_boards=("subB1",),
        )
        finding = CompatibilityFinding(severity="S0", code="PWR_GND_SHORT", message="电源对地短路", board_id="subB0")
        hazard = HazardAssessment(
            board_id="subB0",
            connector_ref="J2",
            harness_id="H10",
            state="after",
            compatible=False,
            max_severity="S0",
            hazard_class="CRITICAL_POWER_HAZARD",
            findings=(finding,),
        )
        cell = MatrixCellV2(
            host_board_id="mainA",
            target_board_id="subB0",
            harness_id="H10",
            required=False,
            before_compatible=True,
            after_compatible=False,
            verdict="UNSAT",
            after_hazard=hazard,
            regression_risk=True,
        )
        unsat = UnsatCertificate(
            stage="HARD_PHYSICAL",
            reason="Hall conflict",
            hall_witnesses=(HallWitness(left_set=("W1", "W2"), right_neighbors=("A1",)),),
            minimal_conflict_boards=("subB0", "subB1"),
            relaxations=(RelaxationSuggestion(rank=1, kind="SWITCH_STOCK", description="换用 H02", estimated_cost=0),),
        )
        result = SolveResultV2(
            verdict="REPIN",
            snapshot_id="snap1",
            order_id="ORD-1",
            solutions=(sol,),
            unsat_certificate=unsat,
            after_hazards=(hazard,),
            matrix=(cell,),
            issues=(IssueV2("INFO", "test", "ok", severity="INFO"),),
        )
        recheck = RecheckProofV2(passed=True, snapshot_id="snap1", verdict="REPIN", dual_verified=True, moves_verified=1, cost_verified=100)
        fleet = FleetCoverResultV2(
            covered_pairs=(("mainA", "subB0"),),
            uncovered_pairs=(),
            selected_harnesses=("H10",),
            assignments=(("mainA", "subB0", "H10"),),
            total_sku_count=1,
            total_cost=100,
        )
        meas = ContinuityMeasurement(
            measurement_id="M1",
            harness_id="H10",
            measured_at="2026-12-05T12:00:00Z",
            operator="eng",
            instrument="Fluke",
            pairs=(("A", "A1", "B", "A1", 120),),
            all_passed=True,
        )
        ws = WorkspaceEvidenceV2(
            snapshot_id="snap1",
            source="harness-workspace/2",
            boards=(artifact,),
            connectors=(conn_spec,),
            inventory=(topo,),
            protected_signals=frozenset({"PWR", "GND"}),
            continuity_measurements=(meas,),
        )
        order = WorkOrderV2(
            order_id="ORD-1",
            host_board_id="mainA",
            targets=(TargetSpec(board_id="subB1"),),
            movable_ends=frozenset({"B"}),
            locks=(LockConstraint(kind="physical", end_id="B", cavities=("1", "4")),),
        )

        # Every contract must serialize deterministically with allow_nan=False
        for obj in (ws, order, result, recheck, fleet):
            raw = canonical_json_str(obj.to_dict())
            self.assertEqual(strict_json_object(raw, type(obj).__name__), json.loads(raw))
        self.assertEqual(result.primary_solution, sol)


class V1BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        v1 = verify_evidence()
        if isinstance(v1, Issue):
            raise AssertionError(v1)
        cls.v1_evidence = v1

    def test_m1_workspace_projection_is_lossless_and_zero_disk_io(self) -> None:
        with patch.object(Path, "read_bytes", side_effect=AssertionError("project_v1_evidence must not touch disk")):
            ws = project_v1_evidence(self.v1_evidence)

        self.assertEqual(ws.snapshot_id, DEVELOPMENT_SNAPSHOT_ID)
        self.assertEqual(ws.source, "development-snapshot/1")
        self.assertEqual(ws.protected_signals, frozenset({"PWR", "GND"}))
        self.assertEqual(set(ws.board_map()), {"mainA", "subB0", "subB1"})
        self.assertEqual(set(ws.inventory_map()), {"H01", "H02"})
        self.assertEqual(set(ws.connector_catalog_map()), {"B4B-XH-A", "XHP-4"})

        # Check view projection fidelity
        view = ws.find_view("B4B-XH-A", "mounting_surface", "boss_right", "left")
        self.assertIsNotNone(view)
        assert view is not None
        self.assertEqual(view.cavity_order, ("4", "3", "2", "1"))
        self.assertEqual(view.resolve_position(1), "4")
        self.assertEqual(view.resolve_position(4), "1")
        # Unverified views must NOT be fabricated
        self.assertIsNone(ws.find_view("XHP-4", "wire_side", "boss_right", "left"))

        # Check mainA vs subB0 vs subB1 electrical projection & provenance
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
        self.assertEqual(strict_json_object(canonical_json_str(ws.to_dict()), "ws")["snapshot_id"], DEVELOPMENT_SNAPSHOT_ID)

    def test_m2_snapshot_projection_when_present(self) -> None:
        eda01 = ROOT / "runs/eda01"
        if not (eda01 / "snapshot.json").is_file():
            self.skipTest("runs/eda01 not present in workspace")
        ws = load_v1_workspace(snapshot_path=eda01)
        self.assertEqual(ws.source, "eda-run/1")
        self.assertEqual(ws.get_board("mainA").source_adapter, "jlceda-v1-eda-run")
        self.assertEqual(set(ws.board_map()), {"mainA", "subB0", "subB1"})

    def test_legacy_cases_and_visual_lock_bridge(self) -> None:
        ws1, ord1, exp1 = load_v1_case_order("cases/case01_reuse.json", self.v1_evidence)
        self.assertEqual(ord1.candidate_harnesses, ("H01",))
        self.assertEqual(ord1.required_board_ids, ("subB0",))
        self.assertEqual(ord1.movable_ends, frozenset())
        self.assertEqual(exp1["verdict"], "PASS")
        self.assertEqual(ws1.snapshot_id, DEVELOPMENT_SNAPSHOT_ID)

        _, ord2, exp2 = load_v1_case_order("cases/case02_repin.json", self.v1_evidence)
        self.assertEqual(ord2.required_board_ids, ("subB1",))
        self.assertEqual(ord2.movable_ends, frozenset({"B"}))
        self.assertEqual(ord2.physical_locks_for_end("B"), frozenset({"1", "4"}))
        self.assertEqual(exp2["moved_terminals"], 2)

        _, ord3, exp3 = load_v1_case_order("cases/case03_unsat.json", self.v1_evidence)
        self.assertEqual(ord3.required_board_ids, ("subB0", "subB1"))
        self.assertEqual(exp3["verdict"], "UNSAT")

        # Visual lock draft must remain kind="visual" with resolved_cavity, not duplicated as physical
        visual_draft = {
            "harness_id": "H01",
            "required_boards": ["subB1"],
            "movable_ends": ["B"],
            "locks": [],
            "max_moved": 2,
            "visual_refs": [
                {
                    "end": "B",
                    "part_number": "B4B-XH-A",
                    "face": "mounting_surface",
                    "key_orientation": "boss_right",
                    "position_from_left": 1,
                }
            ],
        }
        v2_order = project_v1_draft_order(visual_draft, self.v1_evidence, order_id="T-VIS")
        self.assertEqual(len(v2_order.locks), 1)
        self.assertEqual(v2_order.locks[0].kind, "visual")
        self.assertEqual(v2_order.locks[0].resolved_cavity, "4")
        self.assertEqual(v2_order.physical_locks_for_end("B"), frozenset({"4"}))
        self.assertEqual(v2_order.max_moved, 2)

    def test_invalid_v1_snapshot_raises_confirmation_required_v2(self) -> None:
        with self.assertRaises(ConfirmationRequiredV2) as ctx:
            load_v1_workspace(trusted_id="0" * 64)
        self.assertEqual(ctx.exception.issue.code, "UNAPPROVED_SNAPSHOT")


if __name__ == "__main__":
    unittest.main()
