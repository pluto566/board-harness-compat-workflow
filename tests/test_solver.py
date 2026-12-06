"""Comprehensive tests for harness.solver & harness.recheck: Golden Parity, industrial 16/64-pin, L2/L3/L4."""

from __future__ import annotations

import itertools
import time
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.legacy.evidence import verify_evidence
from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    DualCertificate,
    ElectricalAttr,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    SolveResultV2,
    TargetSpec,
    TerminalRef,
    UnsatCertificate,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2, write_candidate_v2
from harness.solver import (
    compute_compat_matrix,
    evaluate_net_compatibility,
    solve_fleet_cover,
    solve_v2,
)
from harness.legacy_bridge import load_v1_case_order, project_v1_evidence
from tests.legacy.core_suite import TARGETS as V1_TARGETS
from tests.legacy.core_suite import _reference as v1_reference


def _make_connector_spec(
    part: str,
    series: str,
    gender: str,
    circuits: int,
    mating_part: str,
    *,
    keying_code: str | None = None,
    rated_ma: int = 3000,
    rows: int = 1,
) -> ConnectorSpec:
    cols = max(1, (circuits + rows - 1) // rows)
    cavs = tuple(
        CavitySpec(
            cavity_id=str(i),
            default_pad=str(i),
            row=((i - 1) // cols) + 1,
            col=((i - 1) % cols) + 1,
            x_um=(((i - 1) % cols) * 2500),
            y_um=(((i - 1) // cols) * 2500),
            rated_current_ma=rated_ma,
            min_awg=18,
            max_awg=30,
            max_crimps=1,
        )
        for i in range(1, circuits + 1)
    )
    kcode = keying_code or f"{series}-{circuits}"
    return ConnectorSpec(
        part_number=part,
        manufacturer="Generic",
        series=series,
        gender=gender,
        mounting="tht_vertical" if gender == "header" else "cable_free",
        pitch_um=2500,
        rows=rows,
        circuits=circuits,
        cavities=cavs,
        keying=KeyingSpec(keying_code=kcode, key_feature="slot_top", mating_series=(series,)),
        mating_parts=(mating_part,),
        rated_current_ma=rated_ma,
    )


def _pin(board: str, cav: str, net: str, elec: ElectricalAttr, conn: str = "J1") -> BoardPinV2:
    return BoardPinV2(board_id=board, connector_ref=conn, cavity_id=cav, pad_id=cav, net_name=net, electrical=elec)


def _board(board_id: str, role: str, part: str, pins: Sequence[BoardPinV2], conn: str = "J1") -> BoardArtifactV2:
    bc = BoardConnectorV2(board_id=board_id, connector_ref=conn, part_number=part, footprint_name=part, pins=tuple(pins))
    return BoardArtifactV2(
        artifact_id=f"art-{board_id}",
        board_id=board_id,
        family="test",
        revision="r1",
        role=role,
        source_adapter="synthetic_test",
        evidence_tier="synthetic_benchmark",
        connectors=(bc,),
    )


def _p2p_harness(
    hid: str,
    housing: str,
    circuits: int,
    pairs: Sequence[tuple[str, str]],
    *,
    keying_code: str = "",
    rated_ma: int = 3000,
    awg: int = 22,
    twisted_pairs: dict[int, str] | None = None,
    weights: dict[int, int] | None = None,
    unit_cost_cents: int | None = None,
) -> HarnessTopologyV2:
    ends = (
        HarnessEndV2("A", housing, keying_code=keying_code, board_slot="host", connector_ref="J1", circuits=circuits),
        HarnessEndV2("B", housing, keying_code=keying_code, board_slot="target", connector_ref="J1", circuits=circuits),
    )
    conds = tuple(
        ConductorV2(
            conductor_id=f"{hid}-W{i}",
            terminals=(TerminalRef("A", a, "J1"), TerminalRef("B", b, "J1")),
            awg=awg,
            rated_current_ma=rated_ma,
            twisted_pair_group=twisted_pairs.get(i) if twisted_pairs else None,
            repin_cost_weight=weights.get(i, 100) if weights else 100,
        )
        for i, (a, b) in enumerate(pairs, 1)
    )
    return HarnessTopologyV2(harness_id=hid, ends=ends, conductors=conds, unit_cost_cents=unit_cost_cents)


class GoldenParityV1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        v1_ev = verify_evidence()
        if not hasattr(v1_ev, "endpoints"):
            raise AssertionError(f"M1 evidence failed: {v1_ev}")
        cls.v1_ev = v1_ev
        cls.ws = project_v1_evidence(v1_ev)

    def test_m1_three_legacy_cases_and_disk_recheck(self):
        with TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name, exp_verdict, exp_moves in (
                ("case01_reuse", "PASS", 0),
                ("case02_repin", "REPIN", 2),
                ("case03_unsat", "UNSAT", None),
            ):
                with self.subTest(case=name):
                    ws, order, _ = load_v1_case_order(f"cases/{name}.json", self.v1_ev)
                    res = solve_v2(ws, order)
                    self.assertEqual(res.verdict, exp_verdict)
                    if exp_verdict in ("PASS", "REPIN"):
                        assert res.primary_solution is not None
                        self.assertEqual(res.primary_solution.moved_terminals, exp_moves)
                        self.assertIsNotNone(res.primary_solution.dual_certificate)
                        cand_path = tmp_dir / f"{name}.json"
                        digest = write_candidate_v2(cand_path, res.primary_solution.candidate)
                        proof = recheck_v2(ws, order, cand_path, res, written_digest=digest)
                        self.assertTrue(proof.passed)
                        self.assertTrue(proof.dual_verified)
                        self.assertEqual(proof.moves_verified, exp_moves)
                        self.assertTrue(proof.matrix_verified)
                    else:
                        self.assertIsNone(res.primary_solution)
                        assert res.unsat_certificate is not None
                        self.assertEqual(res.unsat_certificate.stage, "HARD_PHYSICAL")
                        self.assertEqual(set(res.unsat_certificate.minimal_conflict_boards), {"subB0", "subB1"})
                        self.assertTrue(res.unsat_certificate.hall_witnesses)
                        self.assertTrue(any(r.kind == "ADAPTER_BOARD" for r in res.unsat_certificate.relaxations))
                        proof = recheck_v2(ws, order, None, res)
                        self.assertTrue(proof.passed)
                        self.assertTrue(proof.hall_verified)

    def test_exhaustive_2304_v1_oracle_parity_and_recheck(self):
        """Run ALL 2,304 M1 kernel combinations through solve_v2 + recheck_v2 and verify 100% parity."""
        cavities = (1, 2, 3, 4)
        base_stock = self.ws.get_harness("H01")
        checked = 0
        mismatches: list[str] = []

        for before, mask, move_b, targets in itertools.product(
            itertools.permutations(cavities), range(16), (False, True), V1_TARGETS
        ):
            locked_b = frozenset(i for i in cavities if mask & (1 << (i - 1)))
            exp_verdict, exp_after, exp_moved = v1_reference(before, targets, move_b, locked_b)

            # Build custom stock with `before` mapping in a lightweight workspace copy.
            conds = tuple(
                ConductorV2(
                    conductor_id=f"H-W{a}",
                    terminals=(TerminalRef("A", str(a), "J1"), TerminalRef("B", str(b), "J1")),
                )
                for a, b in enumerate(before, 1)
            )
            custom_stock = replace(base_stock, harness_id="H_EXH", conductors=conds)
            ws_here = replace(self.ws, inventory=(custom_stock,))
            locks = (LockConstraint(kind="physical", end_id="B", cavities=tuple(str(c) for c in sorted(locked_b))),) if locked_b else ()
            order = WorkOrderV2(
                order_id=f"exh-{checked}",
                host_board_id="mainA",
                targets=tuple(TargetSpec(board_id=b, connector_ref="J1", end_id="B") for b in targets),
                inventory_mode="specific",
                candidate_harnesses=("H_EXH",),
                movable_ends=frozenset({"B"}) if move_b else frozenset(),
                locks=locks,
                protected_signals=frozenset(),  # Pure kernel matches core_suite.py:151
            )
            res = solve_v2(ws_here, order)
            if res.verdict != exp_verdict:
                mismatches.append(f"{before}/{locked_b}/{move_b}/{targets}: verdict {res.verdict} != {exp_verdict}")
                break
            if exp_verdict in ("PASS", "REPIN"):
                assert res.primary_solution is not None
                obs_after = tuple(
                    int(next(t.cavity_id for t in c.terminals if t.end_id == "B"))
                    for c in res.primary_solution.candidate.topology.conductors
                )
                if obs_after != exp_after or res.primary_solution.moved_terminals != exp_moved:
                    mismatches.append(f"{before}: after {obs_after}/{res.primary_solution.moved_terminals} != {exp_after}/{exp_moved}")
                    break
                proof = recheck_v2(ws_here, order, res.primary_solution.candidate, res)
                self.assertTrue(proof.passed)
                self.assertTrue(proof.dual_verified)
            else:
                proof = recheck_v2(ws_here, order, None, res)
                self.assertTrue(proof.passed)
            checked += 1

        self.assertEqual(mismatches, [])
        self.assertEqual(checked, 2304)


class Industrial16PinAnd64PinTests(unittest.TestCase):
    def _build_16pin_workspace(self) -> WorkspaceEvidenceV2:
        hdr = _make_connector_spec("MF3-16H", "MF3", "header", 16, "MF3-16P", rows=2)
        hsg = _make_connector_spec("MF3-16P", "MF3", "housing", 16, "MF3-16H", rows=2)

        def pwr(v: int, role: str, ma: int | None = None, iso: str = "ISO0") -> ElectricalAttr:
            return ElectricalAttr(f"PWR_{v}MV", "PWR", role, v, v - 200, v + 200, v + 300, ma, iso, signal_name="PWR")

        def gnd(iso: str = "ISO0") -> ElectricalAttr:
            return ElectricalAttr(f"GND_{iso}", "GND", "gnd", 0, 0, 0, 0, None, iso, signal_name="GND")

        def spi(fn: str, d: str) -> ElectricalAttr:
            return ElectricalAttr("SPI0", "SPI", fn, 3300, 0, 3300, 3600, None, "ISO0", signal_name=fn.upper(), direction=d)

        def uart(r: str, d: str) -> ElectricalAttr:
            return ElectricalAttr("UART1", "UART", r, 3300, 0, 3300, 3600, None, "ISO0", pull_type="push_pull" if d == "out" else None, signal_name=r.upper(), direction=d)

        def can(r: str) -> ElectricalAttr:
            return ElectricalAttr("CAN0", "CAN", r, 5000, 0, 5000, 12000, None, "ISO_CAN", diff_pair_id="CAN0_DIFF", signal_name=r.upper())

        nc = ElectricalAttr("NC", "NC", "nc", signal_name="NC")

        host_pins = [
            _pin("host16", "1", "24V", pwr(24000, "source", 3000)),
            _pin("host16", "2", "24V", pwr(24000, "source", 3000)),
            _pin("host16", "3", "5V", pwr(5000, "source", 2000)),
            _pin("host16", "4", "3V3", pwr(3300, "source", 1000)),
            _pin("host16", "5", "GND", gnd("ISO0")),
            _pin("host16", "6", "GND", gnd("ISO0")),
            _pin("host16", "7", "GND", gnd("ISO0")),
            _pin("host16", "8", "SPI_MOSI", spi("mosi", "out")),
            _pin("host16", "9", "SPI_MISO", spi("miso", "in")),
            _pin("host16", "10", "SPI_SCLK", spi("sclk", "out")),
            _pin("host16", "11", "SPI_CS", spi("cs", "out")),
            _pin("host16", "12", "UART1_TX", uart("tx", "out")),
            _pin("host16", "13", "UART1_RX", uart("rx", "in")),
            _pin("host16", "14", "CAN_H", can("can_h")),
            _pin("host16", "15", "CAN_L", can("can_l")),
            _pin("host16", "16", "ISO_GND", gnd("ISO_CAN")),
        ]
        # sub_v2: swaps UART1_TX/RX (12/13), permutes GND (5/6/7 still GND!), leaves 14/15 CAN swapped (needs twisted pair swap!).
        sub_v2_pins = [
            _pin("sub16_v2", "1", "24V", pwr(24000, "sink", 2000)),
            _pin("sub16_v2", "2", "24V", pwr(24000, "sink", 2000)),
            _pin("sub16_v2", "3", "5V", pwr(5000, "sink", 1000)),
            _pin("sub16_v2", "4", "3V3", pwr(3300, "sink", 500)),
            _pin("sub16_v2", "5", "GND", gnd("ISO0")),
            _pin("sub16_v2", "6", "GND", gnd("ISO0")),
            _pin("sub16_v2", "7", "GND", gnd("ISO0")),
            _pin("sub16_v2", "8", "SPI_MOSI", spi("mosi", "in")),
            _pin("sub16_v2", "9", "SPI_MISO", spi("miso", "out")),
            _pin("sub16_v2", "10", "SPI_SCLK", spi("sclk", "in")),
            _pin("sub16_v2", "11", "SPI_CS", spi("cs", "in")),
            _pin("sub16_v2", "12", "SUB_TX", uart("tx", "out")),
            _pin("sub16_v2", "13", "SUB_RX", uart("rx", "in")),
            _pin("sub16_v2", "14", "CAN_L", can("can_l")),
            _pin("sub16_v2", "15", "CAN_H", can("can_h")),
            _pin("sub16_v2", "16", "ISO_GND", gnd("ISO_CAN")),
        ]
        # sub_lite: 14/15/16 are NC (partial populated), 1..13 active; 12/13 straight UART.
        sub_lite_pins = [
            *sub_v2_pins[:11],
            _pin("sub16_lite", "12", "SUB_RX", uart("rx", "in")),
            _pin("sub16_lite", "13", "SUB_TX", uart("tx", "out")),
            _pin("sub16_lite", "14", "NC14", nc),
            _pin("sub16_lite", "15", "NC15", nc),
            _pin("sub16_lite", "16", "NC16", nc),
        ]

        h_straight = _p2p_harness(
            "H16_STD", "MF3-16P", 16, [(str(i), str(i)) for i in range(1, 17)],
            twisted_pairs={14: "TP_CAN", 15: "TP_CAN"},
        )
        # Miswired stock: swaps pin 1 (24V PWR) and pin 12 (UART TX) on B-end -> S0 hazard!
        miswired_pairs = [(str(i), str(i)) for i in range(1, 17)]
        miswired_pairs[0] = ("1", "12")
        miswired_pairs[11] = ("12", "1")
        h_miswired = _p2p_harness("H16_MISWIRED", "MF3-16P", 16, miswired_pairs, twisted_pairs={14: "TP_CAN", 15: "TP_CAN"})

        return WorkspaceEvidenceV2(
            snapshot_id="snap-ind16",
            source="synthetic-test",
            boards=(
                _board("host16", "host", "MF3-16H", host_pins),
                _board("sub16_v2", "daughter", "MF3-16H", sub_v2_pins),
                _board("sub16_lite", "daughter", "MF3-16H", sub_lite_pins),
            ),
            connectors=(hdr, hsg),
            inventory=(h_straight, h_miswired),
            protected_signals=frozenset({"PWR", "GND"}),
            evidence_tier="synthetic_benchmark",
        )

    def test_16pin_multi_gnd_twisted_pair_and_miswired_protection(self):
        ws = self._build_16pin_workspace()
        order = WorkOrderV2(
            order_id="ind16-repin",
            host_board_id="host16",
            targets=(TargetSpec("sub16_v2", "J1", "B"),),
            inventory_mode="specific",
            candidate_harnesses=("H16_STD",),
            movable_ends=frozenset({"B"}),
            protected_signals=frozenset({"PWR", "GND"}),
            top_k=3,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        # Only UART (12<->13) and CAN (14<->15) move -> 4 moves total; all 3xGND & 4xPWR untouched!
        self.assertEqual(res.primary_solution.moved_terminals, 4)
        self.assertEqual(res.primary_solution.cycle_complexity, 2)
        self.assertIsNotNone(res.primary_solution.dual_certificate)
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed)
        self.assertTrue(proof.dual_verified)

        # Miswired stock (24V shorted onto UART1_TX): before_hazards MUST flag S0 CRITICAL_POWER_HAZARD!
        order_strict = replace(order, order_id="ind16-mis-strict", candidate_harnesses=("H16_MISWIRED",), allow_fix_miswired_protected=False)
        res_strict = solve_v2(ws, order_strict)
        self.assertEqual(res_strict.verdict, "UNSAT")
        self.assertEqual(res_strict.before_hazards[0].max_severity, "S0")
        self.assertEqual(res_strict.before_hazards[0].hazard_class, "CRITICAL_POWER_HAZARD")
        assert res_strict.unsat_certificate is not None
        self.assertTrue(any(r.kind == "FIX_MISWIRED_PROTECTED" for r in res_strict.unsat_certificate.relaxations))

        # Enabling allow_fix_miswired_protected allows unplugging the miswired wire to resolve the S0 hazard!
        order_fix = replace(order_strict, order_id="ind16-mis-fix", allow_fix_miswired_protected=True)
        res_fix = solve_v2(ws, order_fix)
        self.assertEqual(res_fix.verdict, "REPIN")
        assert res_fix.primary_solution is not None
        proof_fix = recheck_v2(ws, order_fix, res_fix.primary_solution.candidate, res_fix)
        self.assertTrue(proof_fix.passed)
        self.assertTrue(proof_fix.dual_verified)

    def test_empty_cavity_lock_blocks_insertion(self):
        hdr = _make_connector_spec("H6", "S6", "header", 6, "P6")
        hsg = _make_connector_spec("P6", "S6", "housing", 6, "H6")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
        tx = ElectricalAttr("UART0", "UART", "tx", 3300, 0, 3300, 3300, pull_type="push_pull", signal_name="TX", direction="out")
        rx = ElectricalAttr("UART0", "UART", "rx", 3300, 0, 3300, 3300, signal_name="RX", direction="in")
        nc = ElectricalAttr("NC", "NC", "nc", signal_name="NC")

        host = _board("h6", "host", "H6", [_pin("h6", "1", "GND", gnd), _pin("h6", "2", "TX", tx), _pin("h6", "3", "RX", rx),
                                           _pin("h6", "4", "NC", nc), _pin("h6", "5", "NC", nc), _pin("h6", "6", "NC", nc)])
        # Target places RX on cavity 5 (currently empty in 3-wire harness!).
        tgt = _board("t6", "daughter", "H6", [_pin("t6", "1", "GND", gnd), _pin("t6", "2", "NC", nc), _pin("t6", "3", "TX", tx),
                                              _pin("t6", "4", "NC", nc), _pin("t6", "5", "RX", rx), _pin("t6", "6", "NC", nc)])
        stock = _p2p_harness("H3W", "P6", 6, [("1", "1"), ("2", "2"), ("3", "3")])
        ws = WorkspaceEvidenceV2("snap-6", "synth", (host, tgt), (hdr, hsg), (stock,), frozenset({"GND"}))

        # Without empty lock -> moves wire 2 from B:2 to empty B:5 (1 move!).
        o_free = WorkOrderV2("empty-free", "h6", (TargetSpec("t6"),), candidate_harnesses=("H3W",), movable_ends=frozenset({"B"}))
        r_free = solve_v2(ws, o_free)
        self.assertEqual(r_free.verdict, "REPIN")
        assert r_free.primary_solution is not None
        self.assertEqual(r_free.primary_solution.moved_terminals, 1)
        self.assertTrue(recheck_v2(ws, o_free, r_free.primary_solution.candidate, r_free).passed)

        # Locking empty cavity B:5 forbids inserting wire 2 into B:5 -> UNSAT!
        o_locked = replace(o_free, order_id="empty-locked", locks=(LockConstraint(kind="empty", end_id="B", cavities=("5",)),))
        r_locked = solve_v2(ws, o_locked)
        self.assertEqual(r_locked.verdict, "UNSAT")
        self.assertTrue(recheck_v2(ws, o_locked, None, r_locked).passed)

    def test_high_density_64pin_millisecond_solve_and_dual_recheck(self):
        hdr = _make_connector_spec("IDC64-H", "IDC", "header", 64, "IDC64-P", rows=2)
        hsg = _make_connector_spec("IDC64-P", "IDC", "housing", 64, "IDC64-H", rows=2)
        host_pins: list[BoardPinV2] = []
        tgt_pins: list[BoardPinV2] = []
        for i in range(1, 65):
            cid = str(i)
            if i <= 12:
                ea = ElectricalAttr("GND_SYS", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
                host_pins.append(_pin("h64", cid, "GND", ea))
                tgt_pins.append(_pin("t64", cid, "GND", ea))
            elif i <= 20:
                host_pins.append(_pin("h64", cid, "5V", ElectricalAttr("PWR_5V", "PWR", "source", 5000, 4800, 5200, 5500, signal_name="PWR")))
                tgt_pins.append(_pin("t64", cid, "5V", ElectricalAttr("PWR_5V", "PWR", "sink", 5000, 4800, 5200, 5500, signal_name="PWR")))
            else:
                # 44 distinct GPIO/UART channels; swap adjacent pairs (21<->22, 23<->24, 25<->26) on target.
                ch = i
                host_pins.append(_pin("h64", cid, f"SIG_{ch}", ElectricalAttr(f"CH_{ch}", "GPIO", "out", 3300, 0, 3300, 3600, signal_name=f"S{ch}", direction="out")))
                tgt_ch = (i + 1) if i in (21, 23, 25) else ((i - 1) if i in (22, 24, 26) else i)
                tgt_pins.append(_pin("t64", cid, f"SIG_{tgt_ch}", ElectricalAttr(f"CH_{tgt_ch}", "GPIO", "in", 3300, 0, 3300, 3600, signal_name=f"S{tgt_ch}", direction="in")))

        stock = _p2p_harness("H64", "IDC64-P", 64, [(str(i), str(i)) for i in range(1, 65)])
        ws = WorkspaceEvidenceV2("snap-64", "synth", (_board("h64", "host", "IDC64-H", host_pins), _board("t64", "daughter", "IDC64-H", tgt_pins)),
                                 (hdr, hsg), (stock,), frozenset({"PWR", "GND"}))
        order = WorkOrderV2("hd64", "h64", (TargetSpec("t64"),), candidate_harnesses=("H64",), movable_ends=frozenset({"B"}))

        t0 = time.perf_counter()
        res = solve_v2(ws, order)
        solve_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 6)
        self.assertLess(solve_ms, 200.0)
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed)
        self.assertTrue(proof.dual_verified)


class DualEndYBranchAndParallelPowerTests(unittest.TestCase):
    def test_dual_end_weighted_repin_and_multi_harness_selection(self):
        v1_ev = verify_evidence()
        ws = project_v1_evidence(v1_ev)

        # Dual-end movable with A-end cost=300, B-end cost=100 -> solver prefers moving B (cost 200).
        order_both = WorkOrderV2(
            order_id="dual-b-cheap",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            inventory_mode="specific",
            candidate_harnesses=("H01",),
            movable_ends=frozenset({"A", "B"}),
            cost_model=CostModel(end_weights=(("A", 300), ("B", 100)), objective="min_cost"),
        )
        res_b = solve_v2(ws, order_both)
        self.assertEqual(res_b.verdict, "REPIN")
        assert res_b.primary_solution is not None
        self.assertEqual(res_b.primary_solution.total_cost, 200)
        self.assertTrue(all(m.end_id == "B" for m in res_b.primary_solution.moves))
        self.assertTrue(recheck_v2(ws, order_both, res_b.primary_solution.candidate, res_b).passed)

        # Lock B-end cavity 2 -> forces solver to move A-end (cost 600) while leaving B-end untouched!
        order_lock_b2 = replace(
            order_both,
            order_id="dual-lock-b2",
            locks=(LockConstraint(kind="physical", end_id="B", cavities=("2",)),),
        )
        res_a = solve_v2(ws, order_lock_b2)
        self.assertEqual(res_a.verdict, "REPIN")
        assert res_a.primary_solution is not None
        self.assertEqual(res_a.primary_solution.total_cost, 600)
        self.assertTrue(all(m.end_id == "A" for m in res_a.primary_solution.moves))
        self.assertTrue(recheck_v2(ws, order_lock_b2, res_a.primary_solution.candidate, res_a).passed)

        # Auto-select from inventory pool (H01 + H02) targeting subB1 -> selects H02 with 0 moves PASS!
        order_pool = WorkOrderV2(
            order_id="pool-auto",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            inventory_mode="auto_select",
            candidate_harnesses=(),
            movable_ends=frozenset({"B"}),
        )
        res_pool = solve_v2(ws, order_pool)
        self.assertEqual(res_pool.verdict, "PASS")
        assert res_pool.primary_solution is not None
        self.assertEqual(res_pool.primary_solution.harness_id, "H02")
        self.assertEqual(res_pool.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order_pool, res_pool.primary_solution.candidate, res_pool).passed)

    def test_y_branch_one_to_two_daughter_repin_and_recheck(self):
        hdr6 = _make_connector_spec("H6", "XH", "header", 6, "P6")
        hsg6 = _make_connector_spec("P6", "XH", "housing", 6, "H6")
        hdr4 = _make_connector_spec("H4", "XH", "header", 4, "P4")
        hsg4 = _make_connector_spec("P4", "XH", "housing", 4, "H4")

        pwr_s = ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3200, 3400, 3600, 2000, signal_name="PWR")
        pwr_k = ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3100, 3500, 3600, 500, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
        u1_tx = ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", signal_name="TX", direction="out")
        u1_rx = ElectricalAttr("UART1", "UART", "rx", 3300, 0, 3300, 3600, signal_name="RX", direction="in")
        u2_tx = ElectricalAttr("UART2", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", signal_name="TX", direction="out")
        u2_rx = ElectricalAttr("UART2", "UART", "rx", 3300, 0, 3300, 3600, signal_name="RX", direction="in")

        host = _board("hostY", "host", "H6", [
            _pin("hostY", "1", "3V3", pwr_s), _pin("hostY", "2", "U1_TX", u1_tx), _pin("hostY", "3", "U1_RX", u1_rx),
            _pin("hostY", "4", "U2_TX", u2_tx), _pin("hostY", "5", "U2_RX", u2_rx), _pin("hostY", "6", "GND", gnd),
        ])
        d1 = _board("d1", "daughter", "H4", [
            _pin("d1", "1", "3V3", pwr_k), _pin("d1", "2", "U1_RX", u1_rx), _pin("d1", "3", "U1_TX", u1_tx), _pin("d1", "4", "GND", gnd),
        ])
        # d2 has UART2 TX/RX swapped -> needs 2 moves on branch end B2 only!
        d2 = _board("d2", "daughter", "H4", [
            _pin("d2", "1", "3V3", pwr_k), _pin("d2", "2", "U2_TX", u2_tx), _pin("d2", "3", "U2_RX", u2_rx), _pin("d2", "4", "GND", gnd),
        ])

        y_harness = HarnessTopologyV2(
            harness_id="HY1",
            ends=(
                HarnessEndV2("A", "P6", keying_code="XH-6", board_slot="hostY", circuits=6),
                HarnessEndV2("B1", "P4", keying_code="XH-4", board_slot="d1", circuits=4),
                HarnessEndV2("B2", "P4", keying_code="XH-4", board_slot="d2", circuits=4),
            ),
            conductors=(
                # 3-terminal Y-spliced PWR and GND conductors!
                ConductorV2("HY-PWR", (TerminalRef("A", "1"), TerminalRef("B1", "1"), TerminalRef("B2", "1"))),
                ConductorV2("HY-U1A", (TerminalRef("A", "2"), TerminalRef("B1", "2"))),
                ConductorV2("HY-U1B", (TerminalRef("A", "3"), TerminalRef("B1", "3"))),
                ConductorV2("HY-U2A", (TerminalRef("A", "4"), TerminalRef("B2", "2"))),
                ConductorV2("HY-U2B", (TerminalRef("A", "5"), TerminalRef("B2", "3"))),
                ConductorV2("HY-GND", (TerminalRef("A", "6"), TerminalRef("B1", "4"), TerminalRef("B2", "4"))),
            ),
        )
        ws = WorkspaceEvidenceV2("snap-y", "synth", (host, d1, d2), (hdr6, hsg6, hdr4, hsg4), (y_harness,), frozenset({"PWR", "GND"}))
        order = WorkOrderV2(
            order_id="y-repin",
            host_board_id="hostY",
            targets=(TargetSpec("d1", "J1", "B1"), TargetSpec("d2", "J1", "B2")),
            candidate_harnesses=("HY1",),
            movable_ends=frozenset({"B1", "B2"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual(res.solver_level, "L3")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 2)
        self.assertTrue(all(m.end_id == "B2" for m in res.primary_solution.moves))
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed)

    def test_parallel_power_current_lower_bound_and_add_wire(self):
        hdr = _make_connector_spec("HP4", "MF", "header", 4, "PP4", rated_ma=3000)
        hsg = _make_connector_spec("PP4", "MF", "housing", 4, "HP4", rated_ma=3000)
        # 2 parallel 5V source pins (3A each = 6A), 2 parallel 5V sink pins (2.5A each = 5A total > 1 wire 3A!).
        pwr_s = ElectricalAttr("PWR_5V", "PWR", "source", 5000, 4800, 5200, 5500, 3000, signal_name="PWR")
        pwr_k = ElectricalAttr("PWR_5V", "PWR", "sink", 5000, 4700, 5300, 5500, 2500, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")

        host = _board("hp", "host", "HP4", [
            _pin("hp", "1", "5V", pwr_s), _pin("hp", "2", "5V", pwr_s),
            _pin("hp", "3", "GND", gnd), _pin("hp", "4", "GND", gnd),
        ])
        tgt = _board("tp", "daughter", "HP4", [
            _pin("tp", "1", "5V", pwr_k), _pin("tp", "2", "5V", pwr_k),
            _pin("tp", "3", "GND", gnd), _pin("tp", "4", "GND", gnd),
        ])
        # Stock harness only has 1x5V wire + 1xGND wire (3000 mA < 5000 mA needed!).
        stock = _p2p_harness("H_THIN", "PP4", 4, [("1", "1"), ("3", "3")], rated_ma=3000)
        ws = WorkspaceEvidenceV2("snap-pwr", "synth", (host, tgt), (hdr, hsg), (stock,), frozenset({"PWR", "GND"}))

        order_no_add = WorkOrderV2("pwr-no-add", "hp", (TargetSpec("tp"),), candidate_harnesses=("H_THIN",),
                                   movable_ends=frozenset({"B"}), allow_add_wire=False)
        res_unsat = solve_v2(ws, order_no_add)
        self.assertEqual(res_unsat.verdict, "UNSAT")
        assert res_unsat.unsat_certificate is not None
        self.assertEqual(res_unsat.unsat_certificate.stage, "ELECTRICAL_REDLINE")
        self.assertTrue(any(f.code == "CURRENT_CAPACITY_EXCEEDED" for f in res_unsat.unsat_certificate.findings))
        self.assertTrue(any(r.kind == "ADD_WIRE" for r in res_unsat.unsat_certificate.relaxations))

        order_add = replace(order_no_add, order_id="pwr-add", allow_add_wire=True)
        res_ok = solve_v2(ws, order_add)
        self.assertEqual(res_ok.verdict, "REPIN")
        assert res_ok.primary_solution is not None
        self.assertTrue(any(m.action == "add" for m in res_ok.primary_solution.moves))
        self.assertEqual(len(res_ok.primary_solution.candidate.topology.conductors), 3)  # Added 1 parallel 5V wire!
        proof = recheck_v2(ws, order_add, res_ok.primary_solution.candidate, res_ok)
        self.assertTrue(proof.passed)


class SafetyDiagnosticsMatrixAndRecheckTests(unittest.TestCase):
    def test_s0_s1_s2_electrical_redline_algebra(self):
        p_24v = _pin("A", "1", "24V", ElectricalAttr("PWR_24V", "PWR", "source", 24000, 23000, 25000, 26000))
        p_3v3 = _pin("B", "1", "3V3", ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3200, 3400, 3600))
        p_src2 = _pin("B", "2", "24V_B", ElectricalAttr("PWR_24V", "PWR", "source", 24000, 23000, 25000, 26000))
        p_gnd0 = _pin("B", "4", "GND", ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, isolation_domain="ISO0"))
        p_gnd_iso = _pin("A", "4", "ISO_GND", ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, isolation_domain="ISO_CAN"))
        p_neg = _pin("B", "3", "-12V", ElectricalAttr("PWR_N12", "PWR", "sink", -12000, -12500, -11500, 0))
        p_tx1 = _pin("A", "2", "TX1", ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", direction="out"))
        p_tx2 = _pin("B", "2", "TX2", ElectricalAttr("UART1", "UART", "tx", 3300, 0, 3300, 3600, pull_type="push_pull", direction="out"))
        p_can_h = _pin("A", "5", "CANH", ElectricalAttr("CAN0", "CAN", "can_h", 5000))
        p_can_l = _pin("B", "5", "CANL", ElectricalAttr("CAN0", "CAN", "can_l", 5000))
        p_spi0 = _pin("A", "6", "MOSI0", ElectricalAttr("SPI0", "SPI", "mosi", 3300, direction="out"))
        p_spi1 = _pin("B", "6", "MOSI1", ElectricalAttr("SPI1", "SPI", "mosi", 3300, direction="in"))

        self.assertTrue(any(f.severity == "S0" and f.code == "PWR_GND_SHORT" for f in evaluate_net_compatibility((p_24v, p_gnd0))))
        self.assertTrue(any(f.severity == "S0" and f.code == "OVERVOLTAGE_INJECTION" for f in evaluate_net_compatibility((p_24v, p_3v3))))
        self.assertTrue(any(f.severity == "S0" and f.code == "POWER_SOURCE_CONTENTION" for f in evaluate_net_compatibility((p_24v, p_src2))))
        self.assertTrue(any(f.severity == "S0" and f.code == "ISOLATION_DOMAIN_SHORT" for f in evaluate_net_compatibility((p_gnd0, p_gnd_iso))))
        self.assertTrue(any(f.severity == "S0" and f.code == "REVERSE_POLARITY" for f in evaluate_net_compatibility((p_24v, p_neg))))
        self.assertTrue(any(f.severity == "S1" and f.code == "PUSH_PULL_CONTENTION" for f in evaluate_net_compatibility((p_tx1, p_tx2))))
        self.assertTrue(any(f.severity == "S2" and f.code == "DIFF_POLARITY_REVERSED" for f in evaluate_net_compatibility((p_can_h, p_can_l))))
        self.assertTrue(any(f.severity == "S2" and f.code == "BUS_GROUP_MISMATCH" for f in evaluate_net_compatibility((p_spi0, p_spi1))))

    def test_soft_policy_mus_and_elastic_mcs_switch_stock(self):
        v1_ev = verify_evidence()
        ws = project_v1_evidence(v1_ev)
        # H01 -> subB1 with B:2 locked AND max_moved=1 -> SOFT_POLICY UNSAT!
        order = WorkOrderV2(
            order_id="soft-diag",
            host_board_id="mainA",
            targets=(TargetSpec("subB1", "J1", "B"),),
            candidate_harnesses=("H01",),
            movable_ends=frozenset({"B"}),
            locks=(LockConstraint(kind="physical", end_id="B", cavities=("2",)),),
            max_moved=1,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        assert res.unsat_certificate is not None
        self.assertEqual(res.unsat_certificate.stage, "SOFT_POLICY")
        self.assertTrue(len(res.unsat_certificate.minimal_unsat_constraints) >= 1)
        # Top ranked MCS MUST be switching to existing stock H02 (cost 0, 0 moves PASS)!
        self.assertTrue(res.unsat_certificate.relaxations)
        top_mcs = res.unsat_certificate.relaxations[0]
        self.assertEqual(top_mcs.kind, "SWITCH_STOCK")
        self.assertEqual(top_mcs.suggested_harness_id, "H02")
        self.assertEqual(top_mcs.suggested_moves, 0)
        # Elastic unlock suggestion should also be present.
        self.assertTrue(any(r.kind == "UNLOCK_CAVITY" for r in res.unsat_certificate.relaxations))
        self.assertTrue(recheck_v2(ws, order, None, res).passed)

    def test_l4_matrix_and_fleet_cover_with_s0_mismating_filter(self):
        # 2x3 fleet where one unkeyed harness causes S0 PWR-GND short on revC, while keyed harnesses are safe.
        hdr_a = _make_connector_spec("XH4-H", "XH", "header", 4, "XH4-P", keying_code="KEY_STD")
        hsg_a = _make_connector_spec("XH4-P", "XH", "housing", 4, "XH4-H", keying_code="KEY_STD")
        hdr_k = _make_connector_spec("XH4K-H", "XH", "header", 4, "XH4K-P", keying_code="KEY_REV")
        hsg_k = _make_connector_spec("XH4K-P", "XH", "housing", 4, "XH4K-H", keying_code="KEY_REV")

        ps = ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3300, 3300, 3300, signal_name="PWR")
        pk = ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3300, 3300, 3300, signal_name="PWR")
        gnd = ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
        tx = ElectricalAttr("UART0", "UART", "tx", 3300, 0, 3300, 3300, pull_type="push_pull", signal_name="TX", direction="out")
        rx = ElectricalAttr("UART0", "UART", "rx", 3300, 0, 3300, 3300, signal_name="RX", direction="in")

        host = _board("M1", "host", "XH4-H", [_pin("M1", "1", "3V3", ps), _pin("M1", "2", "TX", tx), _pin("M1", "3", "RX", rx), _pin("M1", "4", "GND", gnd)])
        b0 = _board("B0", "daughter", "XH4-H", [_pin("B0", "1", "3V3", pk), _pin("B0", "2", "RX", rx), _pin("B0", "3", "TX", tx), _pin("B0", "4", "GND", gnd)])
        b1 = _board("B1", "daughter", "XH4-H", [_pin("B1", "1", "3V3", pk), _pin("B1", "2", "TX", tx), _pin("B1", "3", "RX", rx), _pin("B1", "4", "GND", gnd)])
        # B2 reverses PWR and GND (1=GND, 4=3V3) on the SAME unkeyed header -> plugging straight H_B0 burns B2 (S0)!
        b2 = _board("B2", "daughter", "XH4-H", [_pin("B2", "1", "GND", gnd), _pin("B2", "2", "RX", rx), _pin("B2", "3", "TX", tx), _pin("B2", "4", "3V3", pk)])

        h_b0 = _p2p_harness("H_B0", "XH4-P", 4, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], keying_code="KEY_STD", unit_cost_cents=100)
        h_b1 = _p2p_harness("H_B1", "XH4-P", 4, [("1", "1"), ("2", "3"), ("3", "2"), ("4", "4")], keying_code="KEY_STD", unit_cost_cents=100)
        h_b2 = _p2p_harness("H_B2", "XH4-P", 4, [("1", "4"), ("2", "2"), ("3", "3"), ("4", "1")], keying_code="KEY_STD", unit_cost_cents=120)

        ws = WorkspaceEvidenceV2("snap-fleet", "synth", (host, b0, b1, b2), (hdr_a, hsg_a, hdr_k, hsg_k), (h_b0, h_b1, h_b2), frozenset({"PWR", "GND"}))

        matrix = compute_compat_matrix(ws, host_boards=("M1",), target_boards=("B0", "B1", "B2"))
        self.assertEqual(len(matrix), 9)
        h_b0_on_b2 = next(c for c in matrix if c.harness_id == "H_B0" and c.target_board_id == "B2")
        self.assertFalse(h_b0_on_b2.before_compatible)
        assert h_b0_on_b2.before_hazard is not None
        self.assertEqual(h_b0_on_b2.before_hazard.max_severity, "S0")
        self.assertEqual(h_b0_on_b2.before_hazard.hazard_class, "CRITICAL_POWER_HAZARD")

        # Fleet cover covering (M1, B0), (M1, B1), (M1, B2) -> exact 3 SKUs, reports S0 mismating pairs!
        cover = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1"), ("M1", "B2")])
        self.assertTrue(cover.feasible)
        self.assertEqual(cover.total_sku_count, 3)
        self.assertEqual(cover.total_cost, 320)
        self.assertTrue(cover.s0_mismating_pairs)

        # With avoid_s0_mismating=True across all boards including B2 -> unkeyed harnesses filtered -> infeasible!
        safe_cover = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1")], avoid_s0_mismating=True, all_boards_for_mismating=("B0", "B1", "B2"))
        self.assertFalse(safe_cover.feasible)
        # If B2 is excluded from the mismating pool (only B0 & B1 share the unkeyed header), H_B0 + H_B1 have 0 S0 hazards!
        safe_b01 = solve_fleet_cover(ws, [("M1", "B0"), ("M1", "B1")], avoid_s0_mismating=True, all_boards_for_mismating=("B0", "B1"))
        self.assertTrue(safe_b01.feasible)
        self.assertEqual(safe_b01.selected_harnesses, ("H_B0", "H_B1"))
        self.assertEqual(safe_b01.s0_mismating_pairs, ())

    def test_recheck_blocks_tampered_file_s0_short_forged_dual_and_forged_hall(self):
        v1_ev = verify_evidence()
        ws, order_repin, _ = load_v1_case_order("cases/case02_repin.json", v1_ev)
        res = solve_v2(ws, order_repin)
        assert res.primary_solution is not None

        # 1. Tamper disk file after write -> RecheckErrorV2 on digest mismatch!
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "cand.json"
            digest = write_candidate_v2(p, res.primary_solution.candidate)
            p.write_bytes(p.read_bytes() + b"\n")
            with self.assertRaisesRegex(RecheckErrorV2, "篡改"):
                recheck_v2(ws, order_repin, p, res, written_digest=digest)

        # 2. Forge DualCertificate (perturb dual_u by +1) -> caught by complementary slackness!
        assert res.primary_solution.dual_certificate is not None
        bad_dual = replace(
            res.primary_solution.dual_certificate,
            dual_u=(res.primary_solution.dual_certificate.dual_u[0] + 1, *res.primary_solution.dual_certificate.dual_u[1:]),
        )
        forged_sol = replace(res.primary_solution, dual_certificate=bad_dual)
        forged_res = replace(res, solutions=(forged_sol,))
        with self.assertRaisesRegex(RecheckErrorV2, "对偶证书"):
            recheck_v2(ws, order_repin, forged_sol.candidate, forged_res)
        proof_fail = recheck_v2(ws, order_repin, forged_sol.candidate, forged_res, raise_on_fail=False)
        self.assertFalse(proof_fail.passed)

        # 3. Forge candidate topology swapping PWR(1) and GND(4) -> caught by Union-Find S0 redline!
        bad_conds = list(res.primary_solution.candidate.topology.conductors)
        # Swap B cavities of wire 1 (PWR) and wire 4 (GND)
        bad_conds[0] = replace(bad_conds[0], terminals=(TerminalRef("A", "1", "J1"), TerminalRef("B", "4", "J1")))
        bad_conds[3] = replace(bad_conds[3], terminals=(TerminalRef("A", "4", "J1"), TerminalRef("B", "1", "J1")))
        bad_topo = replace(res.primary_solution.candidate.topology, conductors=tuple(bad_conds))
        bad_cand = replace(res.primary_solution.candidate, topology=bad_topo)
        open_order = replace(order_repin, locks=(), protected_signals=frozenset())
        bad_sol = replace(res.primary_solution, candidate=bad_cand, moved_terminals=4, total_cost=400, dual_certificate=None)
        bad_res = replace(res, solutions=(bad_sol,))
        with self.assertRaisesRegex(RecheckErrorV2, "PWR_GND_SHORT|安全审计"):
            recheck_v2(ws, open_order, bad_cand, bad_res)

        # 4. Forge HallWitness omitting a valid compatible cavity on UNSAT!
        ws_u, order_u, _ = load_v1_case_order("cases/case03_unsat.json", v1_ev)
        res_u = solve_v2(ws_u, order_u)
        # Forged Hall witness claiming H01-W1 (PWR) has 0 compatible cavities on subB0 & subB1 (actually cavity 1 IS compatible!).
        forged_hw = HallWitness(left_set=("H01-W1",), right_neighbors=(), target_boards=("subB0", "subB1"), reason="forged")
        forged_unsat = replace(res_u, unsat_certificate=UnsatCertificate("HARD_PHYSICAL", "forged", hall_witnesses=(forged_hw,)))
        with self.assertRaisesRegex(RecheckErrorV2, "伪造 Hall 见证集"):
            recheck_v2(ws_u, order_u, None, forged_unsat)

        # 5. False UNSAT when H01 actually passes subB0!
        ws_p, order_p, _ = load_v1_case_order("cases/case01_reuse.json", v1_ev)
        false_unsat = SolveResultV2(
            verdict="UNSAT",
            snapshot_id=ws_p.snapshot_id,
            order_id=order_p.order_id,
            unsat_certificate=UnsatCertificate("SOFT_POLICY", "false unsat"),
        )
        with self.assertRaisesRegex(RecheckErrorV2, "虚假 UNSAT"):
            recheck_v2(ws_p, order_p, None, false_unsat)


if __name__ == "__main__":
    unittest.main()
