"""Multi-pin industrial solver tests and shared topology builders."""

from __future__ import annotations

import time
import unittest
from collections.abc import Sequence
from dataclasses import replace

from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import recheck_v2
from harness.solver import solve_v2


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
        rated_voltage_mv=250000,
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


if __name__ == "__main__":
    unittest.main()
