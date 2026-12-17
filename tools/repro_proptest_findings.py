"""Standalone deterministic reproducer for all 5 live bugs found in 15806bc via property testing.

Usage:
    E:\\Python312\\python.exe tools/repro_proptest_findings.py

Runs each failing property via `tests._proptest.find_counterexample` (with automatic shrinking),
prints the minimal counterexample and root-cause anchor for every live bug, and exits 0 iff all
5 live bugs reproduce cleanly against the current `harness/` checkout.
"""

from __future__ import annotations

import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.adapters.parsers import is_anonymous_eda_net
from harness.contracts import BoardPinV2, ElectricalAttr, LockConstraint, TargetSpec, WorkOrderV2
from harness.evidence.role_inherit import apply_role_inheritance, roles_csv_text
from harness.recheck import recheck_v2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import solve_v2
from harness.solver.net_eval import evaluate_net_compatibility
from tests._proptest import booleans, find_counterexample, integers, permutations, sampled_from, tuples
from tests._proptest_gen import (
    attr_nc,
    make_board,
    make_board_conn,
    make_p2p_harness,
    make_rated_pair_specs,
    make_standard_4pin_boards,
    make_ws,
)


def _pin(bid: str, cav: str, net: str, *, proto: str, role: str, nom: int | None, tol: int | None, direction: str) -> BoardPinV2:
    attr = ElectricalAttr(
        bus_group=f"{proto}0", protocol=proto, role=role,
        voltage_nom_mv=nom, max_tolerant_mv=tol,
        isolation_domain="ISO0", signal_name=f"{proto}0_{role.upper()}", direction=direction,
    )
    return BoardPinV2(bid, "J1", cav, cav, net, attr)


def repro_finding_1a():
    def _prop(args: tuple[int, int]) -> None:
        drv_mv, rcv_tol = args
        p_drv = _pin("MAIN", "1", "NEG_OUT", proto="GPIO", role="out", nom=drv_mv, tol=drv_mv - 1000, direction="out")
        p_rcv = _pin("SUB", "1", "POS_IN", proto="GPIO", role="in", nom=None, tol=rcv_tol, direction="in")
        s_fds = evaluate_net_compatibility((p_drv, p_rcv), board_id="SUB")
        r_fds = _rc_audit_merged_net((p_drv, p_rcv), (), board_id="SUB")
        assert any(f.severity == "S0" for f in s_fds) and any(f.severity == "S0" for f in r_fds), (
            f"Negative {drv_mv}mV -> +{rcv_tol}mV (nom=None) returned solver={s_fds}, recheck={r_fds}"
        )

    return find_counterexample(
        _prop,
        tuples(integers(-24000, -1000, edge_cases=(-12000, -5000, -1000)), integers(1000, 5500, edge_cases=(1800, 3300, 3600))),
        name="repro_1a", examples=30,
    )


def repro_finding_1b():
    def _prop(args: tuple[int, int, tuple[int, ...]]) -> None:
        rail_mag, rcv_tol, perm = args
        p_pos = _pin("B0", "1", "POS_DRV", proto="I2C", role="sda", nom=rail_mag, tol=rail_mag, direction="bidir")
        p_neg = _pin("B1", "2", "NEG_DRV", proto="GPIO", role="out", nom=-rail_mag, tol=-rail_mag, direction="out")
        p_rcv = _pin("B2", "3", "RCV", proto="I2C", role="sda", nom=rcv_tol, tol=rcv_tol, direction="bidir")
        pins = [p_pos, p_rcv, p_neg]
        reordered = [pins[i] for i in perm]
        c1 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(pins, board_id="SUB"))
        c2 = Counter((f.severity, f.code) for f in evaluate_net_compatibility(reordered, board_id="SUB"))
        assert c1 == c2, f"order1={dict(c1)} != order2={dict(c2)}"

    return find_counterexample(
        _prop,
        tuples(sampled_from((5000, 12000, 24000)), sampled_from((1800, 2300, 3300)), permutations((0, 1, 2))),
        name="repro_1b", examples=20,
    )


def repro_finding_2():
    def _prop(args: tuple[int, int]) -> None:
        weak_mag, strong_mag = args
        p_drv = _pin("MAIN", "1", "TX", proto="UART", role="tx", nom=-weak_mag, tol=-(strong_mag + 1000), direction="out")
        p_rcv = _pin("SUB", "1", "RX", proto="UART", role="rx", nom=-strong_mag, tol=-(strong_mag + 1000), direction="in")
        s_codes = {f.code for f in evaluate_net_compatibility((p_drv, p_rcv), board_id="SUB")}
        r_codes = {f.code for f in _rc_audit_merged_net((p_drv, p_rcv), (), board_id="SUB")}
        assert "LOGIC_LEVEL_MISMATCH" in s_codes and "LOGIC_LEVEL_MISMATCH" in r_codes, (
            f"Under-voltage -{weak_mag}mV -> -{strong_mag}mV got solver={s_codes}, recheck={r_codes}"
        )

    return find_counterexample(
        _prop,
        tuples(sampled_from((1800, 3300)), sampled_from((5000, 12000))),
        name="repro_2", examples=12,
    )


def _make_5pin_empty_ws():
    hdr, hsg = make_rated_pair_specs("REPRO", 5, rated_ma=5000)
    host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
    host = make_board("MAIN", "host", [make_board_conn("MAIN", "J1", hdr.part_number, [
        *((p.cavity_id, p.net_name, p.electrical) for p in host.connectors[0].pins), ("5", "NC5", attr_nc()),
    ])])
    sub = make_board("SUB", "target", [make_board_conn("SUB", "J1", hdr.part_number, [
        *((p.cavity_id, p.net_name, p.electrical) for p in sub.connectors[0].pins), ("5", "NC5", attr_nc()),
    ])])
    stock = make_p2p_harness("H_REP", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")], circuits=5, rated_ma=3000)
    return make_ws("snap_rep", [host, sub], [hdr, hsg], [stock])


def repro_finding_3():
    ws = _make_5pin_empty_ws()

    def _prop(args: tuple[int, bool, bool]) -> None:
        cav_num, both_mov, allow_park = args
        order = WorkOrderV2(
            "ORD_R3", "MAIN", (TargetSpec("SUB", "J1", "B"),),
            candidate_harnesses=("H_REP",),
            movable_ends=frozenset({"A", "B"}) if both_mov else frozenset({"A"}),
            locks=(LockConstraint("empty", end_id="A", cavities=(str(cav_num),)),),
            allow_park_wire=allow_park,
            allow_fix_miswired_protected=True,
        )
        res = solve_v2(ws, order)
        assert res.verdict == "UNSAT"
        proof = recheck_v2(ws, order, None, res)
        assert proof.passed

    return find_counterexample(_prop, tuples(integers(1, 4), booleans(), booleans()), name="repro_3", examples=16)


def repro_finding_4():
    ws = _make_5pin_empty_ws()

    def _prop(cav: int) -> None:
        order_a = WorkOrderV2(
            "ORD_R4A", "MAIN", (TargetSpec("SUB", "J1", "B"),),
            candidate_harnesses=("H_REP",),
            movable_ends=frozenset({"A"}),
            locks=(LockConstraint("empty", end_id="A", cavities=(str(cav),)),),
            allow_park_wire=True, allow_fix_miswired_protected=True,
        )
        order_ab = WorkOrderV2(
            "ORD_R4AB", "MAIN", (TargetSpec("SUB", "J1", "B"),),
            candidate_harnesses=("H_REP",),
            movable_ends=frozenset({"A", "B"}),
            locks=(LockConstraint("empty", end_id="A", cavities=(str(cav),)),),
            allow_park_wire=True, allow_fix_miswired_protected=True,
        )
        res_a = solve_v2(ws, order_a)
        res_ab = solve_v2(ws, order_ab)
        assert res_a.verdict == "REPIN"
        assert res_ab.verdict == "REPIN", f"movable={{A}} -> REPIN, but movable={{A,B}} -> {res_ab.verdict}"

    return find_counterexample(_prop, sampled_from((5,)), name="repro_4", examples=10)


def repro_finding_5():
    def _prop(args: tuple[str, int]) -> None:
        ref, pad = args
        net = f"Net-({ref}-Pad{pad})"
        assert is_anonymous_eda_net(net), f"is_anonymous_eda_net({net!r}) == False"
        prev_row = {
            "connector_ref": "J1", "cavity": str(pad), "net_name": net,
            "device_pins": "U1.5", "series_components": "",
            "protocol": "UART", "role": "tx", "voltage_nom_mv": "3300",
            "max_tolerant_mv": "3600", "current_ma": "", "signal": "TX",
            "notes": "", "confirm_status": "CONFIRMED",
        }
        new_row = {
            "connector_ref": "J1", "cavity": str(pad), "net_name": net,
            "device_pins": "U1.5", "series_components": "",
            "protocol": "TODO", "role": "TODO", "voltage_nom_mv": "TODO",
            "max_tolerant_mv": "TODO", "current_ma": "TODO", "signal": "",
            "notes": "", "confirm_status": "TODO",
        }
        with tempfile.TemporaryDirectory() as tmp:
            prev_csv = Path(tmp) / "prev.csv"
            prev_csv.write_text(roles_csv_text([prev_row]), encoding="utf-8")
            res = apply_role_inheritance([new_row], prev_roles_csv=prev_csv)
            assert res.inherited_count == 0

    return find_counterexample(_prop, tuples(sampled_from(("J1", "J2", "R1")), integers(1, 8)), name="repro_5", examples=12)


def main() -> int:
    checks = [
        ("LIVE-1a", "net_eval.py:22-26 & recheck/rules.py:69-73 (negative drv -> positive tol rated SAFE)", repro_finding_1a),
        ("LIVE-1b", "net_eval.py:170 & recheck/rules.py:127 (mixed-sign drivers violate pin-order invariance)", repro_finding_1b),
        ("LIVE-2", "net_eval.py:283 & recheck/rules.py:172 (negative-rail logic under-voltage sign inversion)", repro_finding_2),
        ("LIVE-3", "recheck/unsat_stage.py:306-312 (_rc_verify_mus_infeasible omits host empty-lock check)", repro_finding_3),
        ("LIVE-4", "solver/l3_bnb.py:237 (dual-end L3 omits host park, violating movable-end monotonicity)", repro_finding_4),
        ("LIVE-5", "adapters/parsers.py:28 (KiCad Net-(...) anonymous nets bypass role inheritance guard)", repro_finding_5),
    ]
    missing = 0
    for fid, desc, fn in checks:
        ce = fn()
        if ce is None:
            print(f"[NOT REPRODUCED] {fid}: {desc}")
            missing += 1
        else:
            print(f"[REPRODUCED] {fid}: {desc}")
            print(f"  minimal_example = {ce.minimal_example!r} (shrink_steps={ce.shrink_steps})")
            print(f"  error           = {ce.error_type}: {ce.error_message}")
    print(f"\nSummary: {len(checks) - missing}/{len(checks)} live bugs reproduced against current harness/.")
    return 0 if missing == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
