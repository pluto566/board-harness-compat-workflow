"""Deterministic 3-way fuzz regression tests: solve_v2 <-> recheck_v2 <-> plan_rework_steps.

Covers all 6 key dimensions and their cross-combinations using fixed seed 20261207:
  1. Board-internal same-net multi-pin (parallel PWR source/sink & multi-pin signals)
  2. Non-"J1" connector refs (J2/P3/CN4/X5/CON2) & same-board multi-connector slots
  3. Custom end names (MAIN/SUB1/AUX2/CTRL/SENS, non-default A/B)
  4. Mixed-gauge harnesses (heterogeneous AWG & rated_current_ma, L2->L3 escalation)
  5. Multi-crimp topologies (solver max_crimps>=2 & SOP rho-chains / merge / split / stay)
  6. Y-branch multi-end multi-required-board combinations (incl. cap downgrade)
"""

from __future__ import annotations

import random
import unittest
from collections import Counter
from dataclasses import replace

from harness.contracts import (
    ConductorV2,
    CostModel,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    MoveOperation,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from tests._fuzz_helpers import (
    FUZZ_SEED,
    PROTECTED_SIGS,
    assert_three_way_consistency,
    attr_can,
    attr_gnd,
    attr_i2c,
    attr_nc,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
    verify_sop_topology_transition,
)

_END_PAIRS = (("MAIN", "SUB1"), ("HOST_A", "DAU_1"), ("CTRL", "SENS"), ("A", "B"))
_REFS = ("J2", "P3", "CN4", "X5", "CON2", "J1")


class ThreeWayFuzzConsistencyTests(unittest.TestCase):
    """Verify 100% solver <-> independent recheck <-> SOP state-machine parity."""

    def test_fuzz_same_net_custom_ends_non_j1_and_mixed_gauge(self) -> None:
        rng = random.Random(FUZZ_SEED)
        counts: Counter[str] = Counter()
        sop_runs = 0
        trials = 100

        for trial in range(trials):
            e_h, e_t = rng.choice(_END_PAIRS)
            h_ref, t_ref = rng.choice(_REFS), rng.choice(_REFS)
            n_cav = rng.randint(4, 6)
            mixed = rng.random() < 0.5
            same_pwr = rng.random() < 0.5 and n_cav >= 5
            same_sig = rng.random() < 0.45
            multi_conn = rng.random() < 0.45
            dual_mov = rng.random() < 0.45
            use_can = rng.random() < 0.25 and not same_pwr and not same_sig and n_cav >= 5
            allow_park, allow_add = rng.random() < 0.25, rng.random() < 0.2

            ov = (
                {str(i): ((5000, 16, 22, 1) if i <= 2 else (1500, 22, 28, 1)) for i in range(1, n_cav + 1)}
                if mixed else None
            )
            series = "HYB" if mixed else "XH"
            hdr = make_spec(f"FH{trial}", series, "header", n_cav, f"FP{trial}", rated_ma=5000, cav_overrides=ov)
            hsg = make_spec(f"FP{trial}", series, "housing", n_cav, f"FH{trial}", rated_ma=5000, cav_overrides=ov)

            h_defs: list[tuple[str, str, ElectricalAttr]] = []
            t_base: list[tuple[str, ElectricalAttr]] = []
            if same_pwr:
                src_ma, snk_ma = rng.choice((2000, 3000)), rng.choice((1000, 1500, 2500))
                h_defs += [("1", "5V", attr_pwr("source", 5000, src_ma)), ("2", "5V", attr_pwr("source", 5000, src_ma)), ("3", "GND", attr_gnd())]
                t_base += [("5V", attr_pwr("sink", 5000, snk_ma)), ("5V", attr_pwr("sink", 5000, snk_ma)), ("GND", attr_gnd())]
                rem = 4
            else:
                h_defs += [("1", "5V", attr_pwr("source", 5000, 4000)), ("2", "GND", attr_gnd())]
                t_base += [("5V", attr_pwr("sink", 5000, rng.choice((1000, 2000)))), ("GND", attr_gnd())]
                rem = 3

            sig_drop: int | None = None
            can_cavs: set[int] = set()
            if use_can:
                h_defs += [(str(rem), "CANH", attr_can("can_h", "CAN0", "DP0")), (str(rem + 1), "CANL", attr_can("can_l", "CAN0", "DP0"))]
                t_base += [("CANH", attr_can("can_h", "CAN0", "DP0")), ("CANL", attr_can("can_l", "CAN0", "DP0"))]
                can_cavs, rem = {rem, rem + 1}, rem + 2
            elif same_sig and n_cav - rem + 1 >= 2:
                h_defs += [(str(rem), "HTX0", attr_uart("tx", "U0")), (str(rem + 1), "HTX0", attr_uart("tx", "U0"))]
                t_base += [("SRX0", attr_uart("rx", "U0")), ("SRX0", attr_uart("rx", "U0"))]
                sig_drop, rem = rem + 1, rem + 2

            u_idx = 1
            empty_nc_cav: str | None = None
            for cav_i in range(rem, n_cav + 1):
                if cav_i == n_cav and rng.random() < 0.4:
                    h_defs.append((str(cav_i), f"NC{cav_i}", attr_nc()))
                    t_base.append((f"NC{cav_i}", attr_nc()))
                    empty_nc_cav = str(cav_i)
                elif cav_i + 1 <= n_cav and rng.random() < 0.25 and u_idx == 1:
                    h_defs.append((str(cav_i), "SDA0", attr_i2c("sda", "I2C0")))
                    t_base.append(("SDA0", attr_i2c("sda", "I2C0")))
                    u_idx += 1
                elif u_idx % 2 == 1:
                    h_defs.append((str(cav_i), f"TX{u_idx}", attr_uart("tx", f"U{u_idx}")))
                    t_base.append((f"RX{u_idx}", attr_uart("rx", f"U{u_idx}")))
                    u_idx += 1
                else:
                    h_defs.append((str(cav_i), f"RX{u_idx - 1}", attr_uart("rx", f"U{u_idx - 1}")))
                    t_base.append((f"TX{u_idx - 1}", attr_uart("tx", f"U{u_idx - 1}")))
                    u_idx += 1

            perm = list(range(n_cav))
            sig_idxs = [i for i, (_, attr) in enumerate(t_base) if attr.protocol not in ("PWR", "GND")]
            if len(sig_idxs) >= 2 and rng.random() < 0.8:
                shuf = list(sig_idxs)
                rng.shuffle(shuf)
                for oi, ni in zip(sig_idxs, shuf):
                    perm[oi] = ni
            t_defs = [(str(i + 1), t_base[perm[i]][0], t_base[perm[i]][1]) for i in range(n_cav)]

            host_b = make_board("HOST", "host", [make_board_conn("HOST", h_ref, hdr.part_number, h_defs)])
            sub_conns = [make_board_conn("SUB_A", t_ref, hdr.part_number, t_defs)]
            targets = [TargetSpec("SUB_A", t_ref, e_t, "required")]
            if multi_conn:
                alt_ref = next(r for r in _REFS if r != t_ref)
                sub_conns.append(make_board_conn("SUB_A", alt_ref, hdr.part_number, [(str(i + 1), t_base[i][0], t_base[i][1]) for i in range(n_cav)]))
                targets.append(TargetSpec("SUB_A", alt_ref, e_t, "optional"))
            boards = [host_b, make_board("SUB_A", "daughter", sub_conns)]
            if rng.random() < 0.4:
                boards.append(make_board("SUB_SIB", "daughter", [make_board_conn("SUB_SIB", t_ref, hdr.part_number, [(str(i + 1), t_base[i][0], t_base[i][1]) for i in range(n_cav)])]))

            drop_nc_wire = empty_nc_cav is not None and rng.random() < 0.5
            wires: list[ConductorV2] = []
            for i in range(1, n_cav + 1):
                if (sig_drop == i and rng.random() < 0.6) or (drop_nc_wire and str(i) == empty_nc_cav):
                    continue
                awg = 18 if (mixed and i <= 2) else (24 if mixed else 22)
                ma = 5000 if (mixed and i <= 2) else (1500 if mixed else 4000)
                wt = rng.choice((80, 100, 140)) if rng.random() < 0.25 else 100
                wires.append(
                    ConductorV2(
                        f"W{i}", (TerminalRef(e_h, str(i), h_ref), TerminalRef(e_t, str(i), t_ref)),
                        awg=awg, rated_current_ma=ma, twisted_pair_group="TP1" if i in can_cavs else None, repin_cost_weight=wt,
                    )
                )
            stock = HarnessTopologyV2(
                f"HAR{trial}",
                (
                    HarnessEndV2(e_h, hsg.part_number, f"{series}-{n_cav}", "HOST", h_ref, n_cav),
                    HarnessEndV2(e_t, hsg.part_number, f"{series}-{n_cav}", "SUB_A", t_ref, n_cav),
                ),
                tuple(wires),
            )
            locks: list[LockConstraint] = []
            if rng.random() < 0.25:
                locks.append(LockConstraint("physical", end_id=e_t, cavities=("1",)))
            if rng.random() < 0.25:
                locks.append(LockConstraint("signal", signals=("GND",)))
            if drop_nc_wire and empty_nc_cav is not None and rng.random() < 0.6:
                locks.append(LockConstraint("empty", end_id=e_t, cavities=(empty_nc_cav,)))
            if rng.random() < 0.2:
                locks.append(LockConstraint("visual", end_id=e_h, face="mating_face", key_orientation="slot_top", reference_edge="left", position=1, resolved_cavity="1"))

            mov = frozenset({e_h, e_t}) if dual_mov else rng.choice((frozenset({e_t}), frozenset({e_h})))
            max_m = rng.choice((None, None, 2, 4))
            ws = make_ws(f"s1-{trial}", boards, (hdr, hsg), (stock,))
            order = WorkOrderV2(
                f"o1-{trial}", "HOST", tuple(targets), host_connector_ref=h_ref, host_end_id=e_h,
                candidate_harnesses=(stock.harness_id,), movable_ends=mov, locks=tuple(locks),
                max_moved=max_m, allow_park_wire=allow_park, allow_add_wire=allow_add,
                cost_model=CostModel(objective=rng.choice(("min_moves", "min_cost", "prefer_reuse")), end_weights=((e_h, 150), (e_t, 100))),
                top_k=rng.choice((1, 2)),
            )
            res, runs = assert_three_way_consistency(
                self, ws, order, stock, label=f"f1[{trial}]", disk_roundtrip=(trial % 15 == 0)
            )
            counts[res.verdict] += 1
            sop_runs += runs

        feasible = counts["PASS"] + counts["REPIN"]
        self.assertGreaterEqual(feasible, 55, f"Too few feasible in f1: {dict(counts)}")
        self.assertGreaterEqual(counts["REPIN"], 25, f"Too few REPIN in f1: {dict(counts)}")
        self.assertGreaterEqual(counts["PASS"], 10, f"Too few PASS in f1: {dict(counts)}")
        self.assertEqual(sop_runs, feasible * 2)

    def test_fuzz_same_board_dual_required_and_multicrimp_solver(self) -> None:
        rng = random.Random(FUZZ_SEED + 1)
        counts: Counter[str] = Counter()
        # Sub-pool A: 30 same-board dual-required connectors on same end (feasible + Hall UNSAT)
        for trial in range(30):
            e_h, e_t = rng.choice(_END_PAIRS)
            h_ref = rng.choice(("CN1", "J2", "P3"))
            r1, r2 = rng.choice((("J2", "P3"), ("CN4", "X5"), ("P10", "P20")))
            hdr = make_spec(f"DH{trial}", "XH", "header", 4, f"DP{trial}", rated_ma=4000)
            hsg = make_spec(f"DP{trial}", "XH", "housing", 4, f"DH{trial}", rated_ma=4000)
            h_defs = [("1", "5V", attr_pwr("source", 5000, 3000)), ("2", "TX0", attr_uart("tx", "U0")), ("3", "RX0", attr_uart("rx", "U0")), ("4", "GND", attr_gnd())]
            c1_defs = [("1", "5V", attr_pwr("sink", 5000, 1000)), ("2", "RX0", attr_uart("rx", "U0")), ("3", "TX0", attr_uart("tx", "U0")), ("4", "GND", attr_gnd())]
            conflict, repin_both = rng.random() < 0.5, rng.random() < 0.5
            if repin_both:
                c1_defs[1], c1_defs[2] = ("2", "TX0", attr_uart("tx", "U0")), ("3", "RX0", attr_uart("rx", "U0"))
            c2_defs = list(c1_defs)
            if conflict:
                c2_defs[1], c2_defs[2] = ("2", c1_defs[2][1], c1_defs[2][2]), ("3", c1_defs[1][1], c1_defs[1][2])
            host_b = make_board("HOST", "host", [make_board_conn("HOST", h_ref, hdr.part_number, h_defs)])
            sub_b = make_board("SUB_DUAL", "daughter", [make_board_conn("SUB_DUAL", r1, hdr.part_number, c1_defs), make_board_conn("SUB_DUAL", r2, hdr.part_number, c2_defs)])
            stock = HarnessTopologyV2(
                f"HD{trial}",
                (HarnessEndV2(e_h, hsg.part_number, "XH-4", "HOST", h_ref, 4), HarnessEndV2(e_t, hsg.part_number, "XH-4", "SUB_DUAL", r1, 4)),
                tuple(ConductorV2(f"W{i}", (TerminalRef(e_h, str(i), h_ref), TerminalRef(e_t, str(i), r1)),
                                  rated_current_ma=3000) for i in range(1, 5)),
            )
            ws = make_ws(f"sd-{trial}", (host_b, sub_b), (hdr, hsg), (stock,))
            order = WorkOrderV2(
                f"od-{trial}", "HOST", (TargetSpec("SUB_DUAL", r1, e_t, "required"), TargetSpec("SUB_DUAL", r2, e_t, "required")),
                host_connector_ref=h_ref, host_end_id=e_h, candidate_harnesses=(stock.harness_id,), movable_ends=frozenset({e_t}),
            )
            res, _ = assert_three_way_consistency(self, ws, order, stock, label=f"dual_req[{trial}]")
            counts[f"a_{res.verdict}"] += 1

        # Sub-pool B: 30 multi-crimp stocks, including 8 with an overloaded single return.
        for trial in range(30):
            e_h, e_t = rng.choice(_END_PAIRS)
            h_ref, t_ref = rng.choice(("P2", "CN4", "J2")), rng.choice(("P3", "CN5", "X5"))
            dual, use_phys, mixed = rng.random() < 0.6, rng.random() < 0.5, rng.random() < 0.5
            triple = trial >= 22
            max_cr = 3 if triple else 2
            n_cav = 6 if triple else 5
            hdr = make_spec(f"MH{trial}", "XH", "header", n_cav, f"MP{trial}", rated_ma=3000, max_crimps=max_cr)
            hsg = make_spec(f"MP{trial}", "XH", "housing", n_cav, f"MH{trial}", rated_ma=3000, max_crimps=max_cr)
            h_defs = [
                ("1", "5V", attr_pwr("source", 5000, 6000)),
                ("2", "5V" if use_phys else "NC2", attr_pwr("source", 5000, 6000) if use_phys else attr_nc()),
            ]
            t_defs = [("1", "5V", attr_pwr("sink", 5000, 1500)), ("2", "5V", attr_pwr("sink", 5000, 1500))]
            if triple:
                h_defs.append(("3", "NC3", attr_nc()))
                t_defs.append(("3", "5V", attr_pwr("sink", 5000, 1500)))
            s_off = 4 if triple else 3
            h_defs += [(str(s_off), "TX0", attr_uart("tx", "U0")), (str(s_off + 1), "RX0", attr_uart("rx", "U0")), (str(s_off + 2), "GND", attr_gnd())]
            swap_sig = rng.random() < 0.5
            t_defs += [
                (str(s_off), "RX0" if swap_sig else "TX0", attr_uart("rx" if swap_sig else "tx", "U0")),
                (str(s_off + 1), "TX0" if swap_sig else "RX0", attr_uart("tx" if swap_sig else "rx", "U0")),
                (str(s_off + 2), "GND", attr_gnd()),
            ]
            s_awg, s_ma = (24, 1500) if mixed else (20, 3000)
            wires = [
                ConductorV2("W1", (TerminalRef(e_h, "1", h_ref), TerminalRef(e_t, "1", t_ref)), awg=20, rated_current_ma=3000),
                ConductorV2("W2", (TerminalRef(e_h, "1", h_ref), TerminalRef(e_t, "2", t_ref)), awg=20, rated_current_ma=3000),
            ]
            if triple:
                wires.append(ConductorV2("W3P", (TerminalRef(e_h, "1", h_ref), TerminalRef(e_t, "3", t_ref)), awg=20, rated_current_ma=3000))
            wires += [
                ConductorV2("WTX", (TerminalRef(e_h, str(s_off), h_ref), TerminalRef(e_t, str(s_off), t_ref)), awg=s_awg, rated_current_ma=s_ma),
                ConductorV2("WRX", (TerminalRef(e_h, str(s_off + 1), h_ref), TerminalRef(e_t, str(s_off + 1), t_ref)), awg=s_awg, rated_current_ma=s_ma),
                ConductorV2("WGND", (TerminalRef(e_h, str(s_off + 2), h_ref), TerminalRef(e_t, str(s_off + 2), t_ref)), awg=20, rated_current_ma=3000),
            ]
            stock = HarnessTopologyV2(
                f"HMC{trial}",
                (HarnessEndV2(e_h, hsg.part_number, f"XH-{n_cav}", "HOST", h_ref, n_cav), HarnessEndV2(e_t, hsg.part_number, f"XH-{n_cav}", "TGT", t_ref, n_cav)),
                tuple(wires),
            )
            prot = frozenset() if use_phys else PROTECTED_SIGS
            locks = (LockConstraint("physical", end_id=e_h, cavities=("1",)),) if use_phys else ()
            ws = make_ws(
                f"sm-{trial}",
                (make_board("HOST", "host", [make_board_conn("HOST", h_ref, hdr.part_number, h_defs)]), make_board("TGT", "daughter", [make_board_conn("TGT", t_ref, hdr.part_number, t_defs)])),
                (hdr, hsg), (stock,), protected=prot,
            )
            order = WorkOrderV2(
                f"om-{trial}", "HOST", (TargetSpec("TGT", t_ref, e_t, "required"),), host_connector_ref=h_ref,
                host_end_id=e_h, candidate_harnesses=(stock.harness_id,),
                movable_ends=frozenset({e_h, e_t}) if dual else frozenset({e_t}), locks=locks, protected_signals=prot,
            )
            if triple:
                unsafe, _ = assert_three_way_consistency(self, ws, order, stock, label=f"mc_overload[{trial}]")
                self.assertIn(unsafe.verdict, ("UNSAT", "NEEDS_CONFIRMATION"))
                target = ws.get_board("TGT")
                conn = target.get_connector(t_ref)
                pins = tuple(replace(p, electrical=replace(p.electrical, current_ma=1000))
                             if p.electrical.role == "sink" else p for p in conn.pins)
                target = replace(target, connectors=(replace(conn, pins=pins),))
                ws = replace(ws, boards=(ws.get_board("HOST"), target))
            res, _ = assert_three_way_consistency(self, ws, order, stock, label=f"mc_solve[{trial}]")
            counts[f"b_{res.verdict}"] += 1

        self.assertGreaterEqual(counts["a_PASS"] + counts["a_REPIN"], 10, f"Sub-pool A: {dict(counts)}")
        self.assertGreaterEqual(counts["a_UNSAT"], 8, f"Sub-pool A needs Hall UNSAT: {dict(counts)}")
        self.assertGreaterEqual(counts["b_PASS"] + counts["b_REPIN"], 25, f"Sub-pool B: {dict(counts)}")
        self.assertGreaterEqual(counts["b_REPIN"], 10, f"Sub-pool B needs REPIN: {dict(counts)}")

    def test_fuzz_y_branch_multi_end_multi_required_combinations(self) -> None:
        rng = random.Random(FUZZ_SEED + 2)
        counts: Counter[str] = Counter()
        end_sets = (("MAIN", "SUB1", "AUX2"), ("CTRL", "S1", "S2"), ("A", "B1", "B2"))
        ref_sets = (("P1", "P2", "P3"), ("J2", "CN3", "CN4"), ("X1", "J3", "CON2"))

        for trial in range(60):
            three_way = trial >= 48
            same_net_y = (not three_way) and (trial % 6 == 0)
            if three_way:
                e_h, br_ends, h_ref, br_refs, n_host = "MAIN", ("SUB1", "AUX2", "AUX3"), "P1", ("P2", "CN3", "X4"), 5
            else:
                e_h, e_1, e_2 = rng.choice(end_sets)
                br_ends = (e_1, e_2)
                h_ref, r1, r2 = rng.choice(ref_sets)
                br_refs = (r1, r2)
                n_host = 5 if same_net_y else 4

            hdr_h = make_spec(f"YH{trial}", "XH", "header", n_host, f"YP{trial}", rated_ma=6000)
            hsg_h = make_spec(f"YP{trial}", "XH", "housing", n_host, f"YH{trial}", rated_ma=6000)
            hdr_b = make_spec(f"YBH{trial}", "XH", "header", 3, f"YBP{trial}", rated_ma=6000)
            hsg_b = make_spec(f"YBP{trial}", "XH", "housing", 3, f"YBH{trial}", rated_ma=6000)

            src_ma, wire_ma = rng.choice((3000, 4000, 5000, 6000)), rng.choice((3000, 4000, 5000, 6000))
            if same_net_y:
                host_pins = [("1", "5V", attr_pwr("source", 5000, src_ma // 2)), ("2", "5V", attr_pwr("source", 5000, src_ma // 2)), ("3", "GND", attr_gnd()), ("4", "U0_TX", attr_uart("tx", "U0")), ("5", "U1_TX", attr_uart("tx", "U1"))]
                gnd_cav, sig_base = "3", 4
            else:
                host_pins = [("1", "5V", attr_pwr("source", 5000, src_ma)), ("2", "GND", attr_gnd())] + [(str(3 + i), f"U{i}_TX", attr_uart("tx", f"U{i}")) for i in range(len(br_ends))]
                gnd_cav, sig_base = "2", 3
            boards = [make_board("Y_HOST", "host", [make_board_conn("Y_HOST", h_ref, hdr_h.part_number, host_pins)])]
            targets: list[TargetSpec] = []

            if (not three_way) and (trial % 7 == 0):
                conns_sb = []
                for bi, (eid, cref) in enumerate(zip(br_ends, br_refs)):
                    swap = rng.random() < 0.6
                    pins = [("1", "5V", attr_pwr("sink", 5000, 1000)), ("2", f"RX{bi}", attr_uart("rx", f"U{bi}")) if swap else ("2", "GND", attr_gnd()), ("3", "GND", attr_gnd()) if swap else ("3", f"RX{bi}", attr_uart("rx", f"U{bi}"))]
                    conns_sb.append(make_board_conn("SB_DUAL", cref, hdr_b.part_number, pins))
                    targets.append(TargetSpec("SB_DUAL", cref, eid, "required"))
                boards.append(make_board("SB_DUAL", "daughter", conns_sb))
            else:
                for bi, (eid, cref) in enumerate(zip(br_ends, br_refs)):
                    n_req = 2 if three_way else rng.choice((1, 2, 3) if bi == 0 else (1, 2))
                    swap = rng.random() < 0.55
                    for idx in range(n_req):
                        bid = f"D{bi}_{idx}"
                        snk_ma = rng.choice((800, 1200, 1800, 2000))
                        pins = [("1", "5V", attr_pwr("sink", 5000, snk_ma)), ("2", f"RX{bi}", attr_uart("rx", f"U{bi}")) if swap else ("2", "GND", attr_gnd()), ("3", "GND", attr_gnd()) if swap else ("3", f"RX{bi}", attr_uart("rx", f"U{bi}"))]
                        boards.append(make_board(bid, "daughter", [make_board_conn(bid, cref, hdr_b.part_number, pins)]))
                        targets.append(TargetSpec(bid, cref, eid, "required"))

            pwr_t = [TerminalRef(e_h, "1", h_ref)] + [TerminalRef(e, "1", r) for e, r in zip(br_ends, br_refs)]
            gnd_t = [TerminalRef(e_h, gnd_cav, h_ref)] + [TerminalRef(e, "2", r) for e, r in zip(br_ends, br_refs)]
            if rng.random() < 0.5:
                rng.shuffle(pwr_t)
                rng.shuffle(gnd_t)
            conds = [ConductorV2("WP", tuple(pwr_t), awg=18, rated_current_ma=wire_ma), ConductorV2("WG", tuple(gnd_t), awg=18, rated_current_ma=wire_ma)]
            for bi, (eid, cref) in enumerate(zip(br_ends, br_refs)):
                st = [TerminalRef(e_h, str(sig_base + bi), h_ref), TerminalRef(eid, "3", cref)]
                if rng.random() < 0.5:
                    st.reverse()
                conds.append(ConductorV2(f"WS{bi}", tuple(st), awg=24, rated_current_ma=1500))

            h_ends = (HarnessEndV2(e_h, hsg_h.part_number, f"XH-{n_host}", "Y_HOST", h_ref, n_host),) + tuple(
                HarnessEndV2(eid, hsg_b.part_number, "XH-3", "BR", cref, 3) for eid, cref in zip(br_ends, br_refs)
            )
            stock = HarnessTopologyV2(f"HY{trial}", h_ends, tuple(conds))
            ws = make_ws(f"sy-{trial}", boards, (hdr_h, hsg_h, hdr_b, hsg_b), (stock,))
            order = WorkOrderV2(
                f"oy-{trial}", "Y_HOST", tuple(targets), host_connector_ref=h_ref, host_end_id=e_h,
                candidate_harnesses=(stock.harness_id,), movable_ends=frozenset(br_ends), allow_fix_miswired_protected=True,
            )
            res, _ = assert_three_way_consistency(
                self, ws, order, stock, label=f"y_branch[{trial}]", max_y_branch_combos=(3 if trial in (10, 52) else None)
            )
            counts[res.verdict] += 1

        self.assertGreaterEqual(counts["PASS"] + counts["REPIN"], 25, f"Y-branch: {dict(counts)}")
        self.assertGreaterEqual(counts["REPIN"], 12, f"Y-branch REPIN: {dict(counts)}")
        self.assertGreaterEqual(counts["UNSAT"], 6, f"Y-branch UNSAT: {dict(counts)}")
        self.assertGreaterEqual(counts["NEEDS_CONFIRMATION"], 1, f"Y-branch cap: {dict(counts)}")

    def test_fuzz_sop_multicrimp_rho_chains_and_multi_end_state_machine(self) -> None:
        rng = random.Random(FUZZ_SEED + 3)
        sop_runs = 0
        trials = 150

        for trial in range(trials):
            end_ids = rng.choice((("MAIN", "SUB1"), ("MAIN", "SUB1", "AUX2"), ("CTRL", "SENS"), ("A", "B")))
            force_rho = trial < 45
            n_wires = rng.randint(5, 10) if force_rho else rng.randint(4, 11)
            wids = [f"W{i}" for i in range(1, n_wires + 1)]
            b_terms: dict[str, list[TerminalRef]] = {w: [] for w in wids}
            a_terms: dict[str, list[TerminalRef]] = {w: [] for w in wids}
            moves: list[MoveOperation] = []
            removed = {w for w in wids[4:] if rng.random() < 0.08} if not force_rho else set()

            for eid in end_ids:
                cavs = [str(i) for i in range(1, rng.randint(4, 7) + 1)]
                for idx, w in enumerate(wids, 1):
                    if force_rho and idx <= 4:
                        src, dst = {1: ("1", "2"), 2: ("2", "3"), 3: ("3", "2"), 4: ("2", "2")}[idx]
                        b_terms[w].append(TerminalRef(eid, src, "P3"))
                        a_terms[w].append(TerminalRef(eid, dst, "P3"))
                        if src != dst:
                            moves.append(MoveOperation(w, eid, "move", src, dst, 100, idx))
                        continue
                    src = rng.choice(cavs)
                    b_terms[w].append(TerminalRef(eid, src, "P3"))
                    if w in removed:
                        moves.append(MoveOperation(w, eid, "remove", src, None, 100, idx))
                        continue
                    roll = rng.random()
                    if roll < 0.12:
                        moves.append(MoveOperation(w, eid, "park", src, None, 100, idx))
                        a_terms[w].append(TerminalRef(eid, src, "P3", parked=True))
                    elif roll < 0.30:
                        a_terms[w].append(TerminalRef(eid, src, "P3"))
                    else:
                        dst = rng.choice([c for c in cavs if c != src])
                        moves.append(MoveOperation(w, eid, "move", src, dst, 100, idx))
                        a_terms[w].append(TerminalRef(eid, dst, "P3"))

            added_conds: list[ConductorV2] = []
            if rng.random() < 0.35:
                add_t = []
                for eid in end_ids:
                    dst = str(rng.randint(1, 3))
                    add_t.append(TerminalRef(eid, dst, "P3"))
                    moves.append(MoveOperation("W_ADD", eid, "add", None, dst, 200, 99))
                added_conds.append(ConductorV2("W_ADD", tuple(add_t), awg=22))

            h_ends = tuple(HarnessEndV2(eid, "P8", "XH-8", "B", "P3", 8) for eid in end_ids)
            awgs = {w: rng.choice((18, 20, 22, 24, 26)) for w in wids}
            before_topo = HarnessTopologyV2(f"SF{trial}", h_ends, tuple(ConductorV2(w, tuple(b_terms[w]), awg=awgs[w]) for w in wids))
            after_topo = HarnessTopologyV2(
                f"SF{trial}", h_ends,
                tuple([ConductorV2(w, tuple(a_terms[w]), awg=awgs[w]) for w in wids if w not in removed] + added_conds),
            )
            sop_runs += verify_sop_topology_transition(self, before_topo, after_topo, moves, label=f"sop_fuzz[{trial}]")

        self.assertEqual(sop_runs, trials * 2)


if __name__ == "__main__":
    unittest.main()
