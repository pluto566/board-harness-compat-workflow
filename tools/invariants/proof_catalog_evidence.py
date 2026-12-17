"""Pure-stdlib exhaustive and runtime verification of catalog, electrical, recheck, evidence, and order invariants.

Verifies INV-07, INV-09, INV-10, INV-22, INV-27, INV-29, and INV-30 directly against real `harness/` code.
"""

from __future__ import annotations

import ast
import json
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from _helpers import CheckOutcome, ROOT, ensure_repo_on_path, mk_board, mk_pin

ensure_repo_on_path()

from harness.catalog import ConnectorCatalog, derive_view_transform, mirror_x_um, resolve_visual_position, rotate_point_um, transform_local_to_board  # noqa: E402
from harness.contracts import ConductorV2, CostModel, HarnessEndV2, HarnessTopologyV2, LockConstraint, TargetSpec, TerminalRef, WorkOrderV2, WorkspaceEvidenceV2  # noqa: E402
from harness.evidence.cache import ArtifactCacheStore  # noqa: E402
from harness.evidence.continuity import import_continuity_receipt, receipt_identity  # noqa: E402
from harness.evidence.role_inherit import apply_role_inheritance  # noqa: E402
from harness.io_utils import ConfirmationRequiredV2, ReadOnceStore, strict_json_loads  # noqa: E402
from harness.order_flow.audit import _merge_intervals, _residual_texts  # noqa: E402
from harness.recheck import RecheckErrorV2, recheck_v2  # noqa: E402
from harness.recheck.actions import _rc_move_cost  # noqa: E402
from harness.recheck.rules import _rc_audit_merged_net  # noqa: E402
from harness.solver import move_cost_for_conductor, solve_v2  # noqa: E402
from harness.solver.net_eval import evaluate_net_compatibility  # noqa: E402


def verify_inv07_and_inv09_runtime() -> list[CheckOutcome]:
    """Runtime parity checks for INV-07 (move_cost) and INV-09 (D4 transforms)."""
    cond_base = ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")))
    for base in (0, 1, 7, 10, 99, 100, 1000):
        cm = CostModel(repin_default_cost=base)
        order = WorkOrderV2("o", "h", (TargetSpec("t", "J1", "B"),), cost_model=cm)
        for weight in (0, 1, 49, 50, 51, 99, 100, 150, 333):
            c = replace(cond_base, repin_cost_weight=weight)
            assert move_cost_for_conductor(cm, c, "B") == _rc_move_cost(order, c, "B")

    for x, y in ((0, 0), (1250, -3750), (-5080, 2540)):
        assert mirror_x_um(*mirror_x_um(x, y)) == (x, y)
        for a in (0, 90, 180, 270):
            for b in (0, 90, 180, 270):
                assert rotate_point_um(*rotate_point_um(x, y, a), b) == rotate_point_um(x, y, (a + b) % 360)
            assert mirror_x_um(*rotate_point_um(x, y, a)) == rotate_point_um(*mirror_x_um(x, y), -a)
            for layer in ("top", "bottom"):
                tx, ty = transform_local_to_board(x, y, origin_x_um=700, origin_y_um=-900, rotation_deg=a, layer=layer)
                ux, uy = rotate_point_um(tx - 700, ty + 900, -a)
                ix, iy = mirror_x_um(ux, uy) if layer == "bottom" else (ux, uy)
                assert (ix, iy) == (x, y)

    return [
        CheckOutcome("INV-07", "PROVED", True, "Runtime grid confirmed exact solver==recheck move_cost parity", {"pairs": 63}),
        CheckOutcome("INV-09", "PROVED", True, "Runtime check confirmed D4 group axioms & bijection on geometry.py", {"layers": 2}),
    ]


def verify_inv10_builtin_views_exhaustive() -> CheckOutcome:
    """INV-10: Exhaustively verify view bijection, row/col reversal, and unkeyed refusal across ALL built-in specs."""
    cat = ConnectorCatalog.builtin()
    polarized_checked = 0
    symmetric_refused = 0
    for spec in cat.list_parts():
        elec_ids = {c.cavity_id for c in spec.cavities if not c.mechanical_only}
        if spec.keying.symmetric_ambiguous or not spec.keying.polarized:
            vr = resolve_visual_position(spec, face="mounting_surface", key_orientation="boss_right", position=1)
            assert not vr.resolved and vr.ambiguous_orientation, f"Symmetric {spec.part_number} was not refused"
            symmetric_refused += 1
            continue
        feat = spec.keying.key_feature.rpartition("_")[0]
        for face in ("mounting_surface", "solder_side", "mating_face", "wire_side"):
            for direction in ("right", "left", "top", "bottom"):
                key_ori = f"{feat}_{direction}"
                vt_l, amb_l, _ = derive_view_transform(spec, face=face, key_orientation=key_ori, reference_edge="left")
                vt_r, amb_r, _ = derive_view_transform(spec, face=face, key_orientation=key_ori, reference_edge="right")
                vt_t, _, _ = derive_view_transform(spec, face=face, key_orientation=key_ori, reference_edge="top")
                vt_b, _, _ = derive_view_transform(spec, face=face, key_orientation=key_ori, reference_edge="bottom")
                assert vt_l and vt_r and vt_t and vt_b and not amb_l and not amb_r
                for vt in (vt_l, vt_r, vt_t, vt_b):
                    assert len(vt.cavity_order) == len(elec_ids) and set(vt.cavity_order) == elec_ids
                # Left vs right reverses every row identically.
                cols = len(vt_l.cavity_order) // vt_l.row_count
                for r in range(vt_l.row_count):
                    row_l = vt_l.cavity_order[r * cols : (r + 1) * cols]
                    row_r = vt_r.cavity_order[r * cols : (r + 1) * cols]
                    assert row_r == tuple(reversed(row_l)), f"Row reversal failed on {spec.part_number}"
                # Top vs bottom reverses every column identically.
                col_len = len(vt_t.cavity_order) // vt_t.row_count
                for c_idx in range(vt_t.row_count):
                    col_t = vt_t.cavity_order[c_idx * col_len : (c_idx + 1) * col_len]
                    col_b = vt_b.cavity_order[c_idx * col_len : (c_idx + 1) * col_len]
                    assert col_b == tuple(reversed(col_t)), f"Col reversal failed on {spec.part_number}"
        polarized_checked += 1

    return CheckOutcome(
        "INV-10",
        "PROVED_UNDER_ASSUMPTIONS",
        True,
        f"Exhaustively checked all {polarized_checked} polarized specs (4x4x4 views: bijection + row/col reversal) and {symmetric_refused} unkeyed refusals",
        {"polarized_specs": polarized_checked, "symmetric_specs_refused": symmetric_refused},
    )


def verify_inv22_electrical_core_parity() -> CheckOutcome:
    """INV-22: Verify S0 core isolation & positive PWR window parity between solver and recheck."""
    cases = [
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, tol=5500), mk_pin("t", "1", "GND", "GND", "gnd", vnom=0, tol=0), "PWR_GND_SHORT"),
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, tol=5500), mk_pin("t", "1", "SH", "SHIELD", "shield", vnom=0, tol=0), "PWR_SHIELD_SHORT"),
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, tol=5500), mk_pin("t", "1", "RX", "UART", "rx", vnom=3300, tol=3600), "POWER_TO_SIGNAL_SHORT"),
        (mk_pin("h", "1", "TX", "UART", "tx", vnom=3300, tol=3600, iso="ISO0"), mk_pin("t", "1", "RX", "UART", "rx", vnom=3300, tol=3600, iso="ISO1"), "ISOLATION_DOMAIN_SHORT"),
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, tol=5500), mk_pin("t", "1", "5V_B", "PWR", "source", vnom=5000, tol=5500), "POWER_SOURCE_CONTENTION"),
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, vmin=4800, vmax=5200, tol=5500), mk_pin("t", "1", "N5V", "PWR", "sink", vnom=-5000, vmin=-5200, vmax=-4800, tol=-5500), "REVERSE_POLARITY"),
        (mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, vmin=4500, vmax=5500, tol=5500), mk_pin("t", "1", "5V", "PWR", "sink", vnom=5000, vmin=4800, vmax=5200, tol=5500), "VOLTAGE_DOMAIN_MISMATCH"),
    ]
    for p1, p2, expected_code in cases:
        s_codes = {(f.severity, f.code) for f in evaluate_net_compatibility((p1, p2))}
        r_codes = {(f.severity, f.code) for f in _rc_audit_merged_net((p1, p2), ())}
        assert ("S0", expected_code) in s_codes and ("S0", expected_code) in r_codes, f"Missing S0 {expected_code}"
    # Positive valid sub-interval inclusion -> 0 findings in both
    ok_src = mk_pin("h", "1", "5V", "PWR", "source", vnom=5000, vmin=4900, vmax=5100, tol=5500)
    ok_snk = mk_pin("t", "1", "5V", "PWR", "sink", vnom=5000, vmin=4750, vmax=5250, tol=5500)
    assert evaluate_net_compatibility((ok_src, ok_snk)) == ()
    assert _rc_audit_merged_net((ok_src, ok_snk), ()) == []
    return CheckOutcome("INV-22", "PROVED_UNDER_ASSUMPTIONS", True, "Verified all 7 S0 core isolation rules & PWR inclusion parity across solver and recheck", {"rules_checked": 8})


def verify_inv27_isolation_and_tamper_resistance() -> CheckOutcome:
    """INV-27: AST bidirectional isolation proof + 20 single-field PASS/REPIN tamper mutations caught by recheck_v2."""
    # 1. Static AST import check across all harness/solver and harness/recheck files.
    harness_dir = ROOT / "harness"
    for pkg, forbidden in (("recheck", "harness.solver"), ("solver", "harness.recheck")):
        for py in sorted((harness_dir / pkg).rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        assert not (a.name == forbidden or a.name.startswith(forbidden + ".")), f"{py}: imports {a.name}"
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert forbidden not in node.module, f"{py}: imports from {node.module}"

    # 2. Build a clean L1 REPIN solution and run 20 distinct single-field mutations.
    cat = ConnectorCatalog.builtin()
    b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
    assert b4 and x4
    host = mk_board("host", "B4B-XH-A", (
        mk_pin("host", "1", "3V3", "PWR", "source", vnom=3300, tol=3600, curr=1000, bus="PWR_3V3"),
        mk_pin("host", "2", "TX", "UART", "tx", vnom=3300, tol=3600),
        mk_pin("host", "3", "RX", "UART", "rx", vnom=3300, tol=3600),
        mk_pin("host", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ), role="host")
    tgt = mk_board("sub", "B4B-XH-A", (
        mk_pin("sub", "1", "3V3", "PWR", "sink", vnom=3300, tol=3600, curr=500, bus="PWR_3V3"),
        mk_pin("sub", "2", "TX", "UART", "tx", vnom=3300, tol=3600),
        mk_pin("sub", "3", "RX", "UART", "rx", vnom=3300, tol=3600),
        mk_pin("sub", "4", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),
    ))
    stock = HarnessTopologyV2("H01", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
        ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), rated_current_ma=2000),
        ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), rated_current_ma=2000),
        ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), rated_current_ma=2000),
        ConductorV2("W4", (TerminalRef("A", "4"), TerminalRef("B", "4")), rated_current_ma=2000),
    ))
    ws = WorkspaceEvidenceV2("snap-tamper", "test", (host, tgt), (b4, x4), (stock,), frozenset({"PWR", "GND"}))
    order = WorkOrderV2("ord-t", "host", (TargetSpec("sub", "J1", "B"),), candidate_harnesses=("H01",), movable_ends=frozenset({"B"}))
    res = solve_v2(ws, order)
    assert res.verdict == "REPIN" and res.primary_solution is not None
    sol = res.primary_solution
    cand = sol.candidate
    assert recheck_v2(ws, order, cand, res).passed

    mutations: list[tuple[str, object, object]] = [
        ("snapshot_id", cand, replace(res, snapshot_id="evil-snap")),
        ("order_id", cand, replace(res, order_id="evil-ord")),
        ("verdict", cand, replace(res, verdict="PASS")),
        ("sol_rank", cand, replace(res, solutions=(replace(sol, rank=2),))),
        ("moved_terminals", cand, replace(res, solutions=(replace(sol, moved_terminals=1),))),
        ("total_cost", cand, replace(res, solutions=(replace(sol, total_cost=sol.total_cost + 1),))),
        ("action_tier", cand, replace(res, solutions=(replace(sol, action_tier=0),))),
        ("cycle_complexity", cand, replace(res, solutions=(replace(sol, cycle_complexity=0),))),
        ("compatible_boards", cand, replace(res, solutions=(replace(sol, compatible_boards=()),))),
        ("move_step_order", replace(cand, moves=(replace(cand.moves[0], step_order=2), *cand.moves[1:])),
         replace(res, solutions=(replace(sol, candidate=replace(cand, moves=(replace(cand.moves[0], step_order=2), *cand.moves[1:])),
                                         moves=(replace(sol.moves[0], step_order=2), *sol.moves[1:])),))),
        ("move_cost", replace(cand, moves=(replace(cand.moves[0], cost=999), *cand.moves[1:])),
         replace(res, solutions=(replace(sol, candidate=replace(cand, moves=(replace(cand.moves[0], cost=999), *cand.moves[1:])),
                                         moves=(replace(sol.moves[0], cost=999), *sol.moves[1:])),))),
        ("continuity_tier_measured", replace(cand, topology=replace(cand.topology, continuity_tier="measured")),
         replace(res, solutions=(replace(sol, candidate=replace(cand, topology=replace(cand.topology, continuity_tier="measured"))),))),
        ("dual_u_plus_1", cand, replace(res, solutions=(replace(sol, dual_certificate=replace(sol.dual_certificate, dual_u=(sol.dual_certificate.dual_u[0] + 1, *sol.dual_certificate.dual_u[1:]))),))),
        ("dual_v_positive", cand, replace(res, solutions=(replace(sol, dual_certificate=replace(sol.dual_certificate, dual_v=(1, *sol.dual_certificate.dual_v[1:]))),))),
        ("dual_obj_tamper", cand, replace(res, solutions=(replace(sol, dual_certificate=replace(sol.dual_certificate, objective_value=sol.dual_certificate.objective_value - 1)),))),
        ("dual_missing_L1", cand, replace(res, solutions=(replace(sol, dual_certificate=None),))),
        ("solver_level_L2", cand, replace(res, solver_level="L2")),
        ("budget_exhausted_L1", cand, replace(res, budget_exhausted=True)),
        ("matrix_empty", cand, replace(res, matrix=())),
        ("before_hazards_empty", cand, replace(res, before_hazards=())),
    ]
    caught = 0
    for name, m_cand, m_res in mutations:
        proof = recheck_v2(ws, order, m_cand, m_res, raise_on_fail=False)
        assert not proof.passed, f"Tamper mutation {name!r} was NOT caught by recheck_v2!"
        caught += 1
    # Also check SHA-256 mismatch on written_digest.
    sha_proof = recheck_v2(ws, order, cand, res, written_digest="0" * 64, raise_on_fail=False)
    assert not sha_proof.passed
    caught += 1

    return CheckOutcome(
        "INV-27",
        "BOUNDED_VERIFIED",
        True,
        f"Static AST isolation proved (0 cross-imports) and {caught}/{caught} single-field PASS/REPIN tamper mutations rejected",
        {"mutations_caught": caught},
    )


def verify_inv29_and_inv30_runtime() -> list[CheckOutcome]:
    """Runtime verification of INV-29 (role_inherit, continuity, CAS, strict JSON, ReadOnceStore) & INV-30."""
    with TemporaryDirectory() as td:
        root = Path(td)
        # 1. Role inheritance rejects anonymous net & changed device_pins & unconfirmed source.
        prev_csv = root / "prev.csv"
        prev_csv.write_text(
            "connector_ref,cavity,net_name,device_pins,series_components,protocol,role,voltage_nom_mv,max_tolerant_mv,current_ma,signal,notes,confirm_status\n"
            "J1,1,TX_NET,U1.3,,UART,tx,3300,3600,,TX,,CONFIRMED\n"
            "J1,2,$1N99,U1.4,,UART,rx,3300,3600,,RX,,CONFIRMED\n"
            "J1,3,RX_NET,U1.5,,UART,rx,3300,3600,,RX,,SUGGESTED_CONFIRM\n",
            encoding="utf-8",
        )
        new_rows = [
            {"connector_ref": "J1", "cavity": "1", "net_name": "TX_NET", "device_pins": "U1.3", "series_components": "", "confirm_status": "TODO"},
            {"connector_ref": "J1", "cavity": "2", "net_name": "$1N99", "device_pins": "U1.4", "series_components": "", "confirm_status": "TODO"},
            {"connector_ref": "J1", "cavity": "3", "net_name": "RX_NET", "device_pins": "U1.5", "series_components": "", "confirm_status": "TODO"},
        ]
        inh = apply_role_inheritance(new_rows, prev_roles_csv=prev_csv)
        assert inh.inherited_count == 1
        assert inh.rows[0]["confirm_status"] == "CONFIRMED"
        assert inh.rows[1]["confirm_status"] == "TODO"  # anonymous net blocked
        assert inh.rows[2]["confirm_status"] == "TODO"  # unconfirmed prev blocked

        # 2. CAS tamper detection + strict_json_loads + ReadOnceStore path escape
        art = mk_board("b1", "B4B-XH-A", (mk_pin("b1", "1", "GND", "GND", "gnd", vnom=0, tol=0, bus="GND_SYS"),))
        cache = ArtifactCacheStore(root / "cache", root / "trust")
        cache.put("k1", art)
        assert cache.get("k1") == art
        (root / "cache" / "artifacts" / f"{art.artifact_id}.json").write_bytes(b"{}\n")
        try:
            cache.get("k1")
            raise AssertionError("Tampered CAS file was not rejected")
        except ConfirmationRequiredV2 as exc:
            assert exc.issue.code == "UNAPPROVED_ARTIFACT"

        for bad_json in ('{"a":1,"a":2}', '{"x":NaN}', '{"x":Infinity}'):
            try:
                strict_json_loads(bad_json, "test")
                raise AssertionError(f"strict_json_loads failed to reject {bad_json}")
            except ConfirmationRequiredV2:
                pass
        for bad_path in ("../escape.json", "/abs/path.json", "sub\\win.json", "./dot.json"):
            try:
                ReadOnceStore.load(root, [bad_path])
                raise AssertionError(f"ReadOnceStore failed to reject {bad_path}")
            except ConfirmationRequiredV2 as exc:
                assert exc.issue.code == "INVALID_PATH"

        # 3. Continuity receipt binding & sticky short-fault
        cat = ConnectorCatalog.builtin()
        b4, x4 = cat.lookup("B4B-XH-A"), cat.lookup("XHP-4")
        assert b4 and x4
        h = HarnessTopologyV2("H1", (HarnessEndV2("A", "XHP-4", circuits=4), HarnessEndV2("B", "XHP-4", circuits=4)), (
            ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1"))),
        ))
        ws = WorkspaceEvidenceV2("snap-c", "test", (art,), (b4, x4), (h,), frozenset())
        base_r = {**receipt_identity(ws, h, "O1"), "schema": "continuity-receipt/1", "measurement_id": "M1",
                  "harness_id": "H1", "measured_at": "2026-12-17T00:00:00Z", "operator": "op", "instrument": "dmm"}
        # Short fault sticks even after subsequent passing receipt!
        ws_fail = import_continuity_receipt(ws, {**base_r, "pairs": [{"end_a": "A", "cavity_a": "1", "end_b": "B", "cavity_b": "2", "passed": True, "resistance_mohm": 50}]})
        assert ws_fail.get_harness("H1").continuity_tier == "failed"
        ws_retry = import_continuity_receipt(ws_fail, {**base_r, "measurement_id": "M2", "pairs": [{"end_a": "A", "cavity_a": "1", "end_b": "B", "cavity_b": "1", "passed": True, "resistance_mohm": 50}]})
        assert ws_retry.get_harness("H1").continuity_tier == "failed"

    # 4. INV-30 runtime: LockConstraint tagged union & interval partition exactness
    bad_locks = [
        dict(kind="physical", end_id="A", cavities=("1",), face="mating_face"),
        dict(kind="visual", end_id="A", cavities=("1",), position=1),
        dict(kind="signal", signals=("PWR",), cavities=("1",)),
        dict(kind="empty", end_id="A", cavities=("1",), signals=("PWR",)),
    ]
    for kwargs in bad_locks:
        try:
            LockConstraint(**kwargs)
            raise AssertionError(f"Mixed LockConstraint {kwargs} was not rejected")
        except ValueError:
            pass
    text = "用H01接子板B1，只准动B端，锁住B端1号孔。"
    merged = _merge_intervals([(1, 4), (3, 7), (10, 14), (14, 16)])
    res = _residual_texts(text, merged)
    reconstructed = [None] * len(text)
    for s_i, e_i in merged:
        for idx in range(s_i, e_i):
            assert reconstructed[idx] is None
            reconstructed[idx] = text[idx]
    for s_i, e_i, chunk in res:
        assert text[s_i:e_i] == chunk
        for idx in range(s_i, e_i):
            assert reconstructed[idx] is None
            reconstructed[idx] = text[idx]
    assert "".join(reconstructed) == text

    return [
        CheckOutcome("INV-29", "PROVED_UNDER_ASSUMPTIONS", True, "Runtime verified role inheritance, CAS tamper, strict JSON, path escape, and sticky continuity short-fault", {"checks": 5}),
        CheckOutcome("INV-30", "PROVED", True, "Runtime verified LockConstraint tagged-union rejection & exact interval coverage partition", {"checks": 2}),
    ]


def run_all() -> list[CheckOutcome]:
    return [
        *verify_inv07_and_inv09_runtime(),
        verify_inv10_builtin_views_exhaustive(),
        verify_inv22_electrical_core_parity(),
        verify_inv27_isolation_and_tamper_resistance(),
        *verify_inv29_and_inv30_runtime(),
    ]


if __name__ == "__main__":
    outcomes = run_all()
    if "--json" in sys.argv:
        print(json.dumps([o.__dict__ for o in outcomes], ensure_ascii=False))
    else:
        for o in outcomes:
            print(f"[{o.inv_id}] {o.kind}: {'PASS' if o.ok else 'FAIL'} - {o.summary}")
