"""Property-based tests for historical order_flow, lock-revision, SOP, and UI/viewer bugs.

Covers commits:
- 6e3df60: Chinese single-end qualifiers, declarative vs interrogative 还是, custom non-A/B end IDs
- 3defc76: order round-trip preservation, lock revision safety & atomic batch rollback, dialog proof safety
- 57c9845: multi-crimp & rho-chain SOP scheduling state-machine invariants
- d0a4c47: SOP views mechanical-pad filtering & physical x_um ordering; heterogeneous AWG warnings
- 5c81a10 & 2e71795: viewer UNSAT before-hazard severity, unverified geometry, roles_editor export & tolerance
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from harness.contracts import (
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    MoveOperation,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.order_flow import (
    DialogSessionV2,
    DialogV2Error,
    apply_operations_to_state,
    audit_draft_v2,
    build_work_order_v2,
    draft_to_state,
    extract_rules_v2,
)
from harness.order_flow.lexical_guard import is_clear_single_end_movable_quote, is_question_text
from harness.order_flow.order_input import decode_saved_order
from harness.recheck import recheck_v2
from harness.reporting import plan_rework_steps
from harness.reporting.roles_editor_html import render_roles_editor_html
from harness.reporting.sop_views import resolve_connector_views
from harness.reporting.viewer_html import render_wiring_viewer_html
from harness.reporting.viewer_payload import build_viewer_payload
from harness.solver import solve_v2
from tests._fuzz_helpers import occ_from_topology, simulate_sop_steps_on_end
from tests._proptest import (
    assume,
    booleans,
    check_property,
    integers,
    lists,
    permutations,
    sampled_from,
    tuples,
)
from tests._proptest_gen import (
    custom_end_id_strategy,
    make_p2p_harness,
    make_rated_pair_specs,
    make_standard_4pin_boards,
    make_ws,
    sop_graph_strategy,
)


class OrderFlowAndReportingBugPropertyTests(unittest.TestCase):
    """Generalized property tests for order_flow lexical/lock safety, SOP scheduler, views, and UI."""

    def test_prop_chinese_single_end_qualifiers_and_custom_end_ids(self) -> None:
        """[6e3df60] Single-end Chinese qualifiers work across arbitrary custom end IDs and block conflicts."""
        positive_templates = (
            "只准动 {t} 端，不要动 {h} 端",
            "只准动 {t} 端，{h} 端别动",
            "不要动 {h} 端，只动 {t} 端",
            "{h} 端保持不动，只动 {t} 端",
        )

        def _prop(args: tuple[str, str, str]) -> None:
            host_end, target_end, tpl = args
            assume(host_end != target_end)
            hdr, hsg = make_rated_pair_specs("ORD", 4)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 4, 3), hdr_part=hdr.part_number)
            stock = make_p2p_harness(
                "H_ORD", hsg.part_number,
                [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")],
                host_end=host_end, target_end=target_end, rated_ma=3000,
            )
            ws = make_ws("snap_ord", [host, sub], [hdr, hsg], [stock])
            quote = tpl.format(h=host_end, t=target_end)
            self.assertTrue(
                is_clear_single_end_movable_quote(
                    quote, [target_end],
                    host_end_id=host_end,
                    valid_ends=(host_end, target_end),
                    target_ends=(target_end,),
                ),
                f"Expected clear single-end exclusion quote to pass: {quote!r}",
            )
            turns = [f"使用 H_ORD。只接 SUB。{quote}。"]
            draft = extract_rules_v2(turns, ws)
            report = audit_draft_v2(draft, turns, ws)
            self.assertTrue(report.passed, f"quote={quote!r} failed audit: {report.findings}")
            state, _ = draft_to_state(report.draft)
            order, issues = build_work_order_v2(state, ws, order_id="ORD_PROP")
            self.assertIsNotNone(order, f"build failed for {quote!r}: {issues}")
            assert order is not None
            self.assertEqual(order.movable_ends, frozenset({target_end}))

        check_property(
            _prop,
            tuples(custom_end_id_strategy(), custom_end_id_strategy(), sampled_from(positive_templates)),
            name="chinese_single_end_qualifiers_custom_ends",
            examples=24,
        )

    def test_prop_declarative_vs_interrogative_haishi(self) -> None:
        """[6e3df60] Declarative 还是 never triggers question-blocking, while alternative-question 还是 always does."""
        decl_parts = (
            "我们还是用库存线束H01",
            "B端还是保持1号孔不动",
            "主板还是MAIN",
            "最终还是只改B端",
            "电源线还是不要动",
        )
        interrog_parts = (
            "是改A端还是改B端",
            "用H01还是用H02？",
            "是锁1号孔还是2号孔",
            "到底改A端还是B端",
            "究竟选方案一还是方案二",
        )

        def _prop(args: tuple[str, str, bool]) -> None:
            decl, q, add_punct = args
            d_txt = decl + ("。" if add_punct else "")
            self.assertFalse(is_question_text(d_txt), f"Declarative falsely flagged as question: {d_txt!r}")
            q_txt = q + ("？" if add_punct and not q.endswith("？") else "")
            self.assertTrue(is_question_text(q_txt), f"Alternative question missed: {q_txt!r}")

        check_property(
            _prop,
            tuples(sampled_from(decl_parts), sampled_from(interrog_parts), booleans()),
            name="declarative_vs_interrogative_haishi",
            examples=30,
        )

    def test_prop_order_roundtrip_and_lock_revision_atomicity(self) -> None:
        """[3defc76] WorkOrderV2 round-trip preserves all constraints; invalid/partial lock patches roll back atomically."""

        def _prop_rt(args: tuple[bool, bool, bool, int | None, int, int]) -> None:
            allow_add, allow_park, allow_fix, max_span, w_a, w_b = args
            order = WorkOrderV2(
                "ORD_RT", "MAIN", (TargetSpec("SUB", "J1", "B"),),
                candidate_harnesses=("H01",),
                movable_ends=frozenset({"A", "B"}),
                locks=(
                    LockConstraint("physical", end_id="A", cavities=("1",)),
                    LockConstraint("empty", end_id="B", cavities=("4",)),
                    LockConstraint("signal", signals=("PWR",), nets=("V5",)),
                ),
                protected_signals=frozenset({"PWR", "GND"}),
                allow_fix_miswired_protected=allow_fix,
                max_moved=3,
                max_moved_by_end=(("A", 1), ("B", 2)),
                max_cavity_span=max_span,
                allow_add_wire=allow_add,
                allow_park_wire=allow_park,
                cost_model=CostModel(end_weights=(("A", w_a), ("B", w_b)), objective="min_cost"),
            )
            hdr, hsg = make_rated_pair_specs("RT", 4)
            host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
            stock = make_p2p_harness("H01", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")])
            ws = make_ws("snap_rt", [host, sub], [hdr, hsg], [stock])
            rebuilt, issues = build_work_order_v2(order.to_dict(), ws, order_id=order.order_id)
            self.assertIsNotNone(rebuilt, f"roundtrip failed: {issues}")
            assert rebuilt is not None
            self.assertEqual(rebuilt.allow_add_wire, order.allow_add_wire)
            self.assertEqual(rebuilt.allow_park_wire, order.allow_park_wire)
            self.assertEqual(rebuilt.allow_fix_miswired_protected, order.allow_fix_miswired_protected)
            self.assertEqual(rebuilt.protected_signals, order.protected_signals)
            self.assertEqual(rebuilt.locks, order.locks)
            self.assertEqual(rebuilt.max_moved_by_end, order.max_moved_by_end)
            self.assertEqual(rebuilt.max_cavity_span, order.max_cavity_span)
            self.assertEqual(rebuilt.cost_model, order.cost_model)

        check_property(
            _prop_rt,
            tuples(booleans(), booleans(), booleans(), sampled_from((None, 0, 1, 3)), integers(50, 300), integers(50, 300)),
            name="order_roundtrip_preserves_constraints",
            examples=30,
        )

        # Atomic rollback & no-wildcard lock removal in apply_operations_to_state
        def _prop_lock_atom(args: tuple[str, int]) -> None:
            bad_selector_mode, n_locks = args
            init_locks = [
                {"kind": "physical", "end_id": "B", "cavities": [str(i)], "quote": f"B{i}不动", "turn": 1}
                for i in range(1, n_locks + 1)
            ]
            base_state = {
                "host_board_id": "MAIN",
                "targets": [{"board_id": "SUB", "connector_ref": "J1", "end_id": "B", "requirement": "required"}],
                "movable_ends": ["B"],
                "locks": init_locks,
                "protected_signals": ["PWR", "GND"],
            }
            if bad_selector_mode == "missing_selector":
                ops = [{"op": "remove_lock", "turn": 2, "quote": "取消锁定"}]
            elif bad_selector_mode == "partial_bad_batch":
                ops = [
                    {"op": "remove_lock", "end_id": "B", "cavities": ["1"], "turn": 2, "quote": "取消B1"},
                    {"op": "remove_lock", "end_id": "B", "cavities": ["99"], "turn": 2, "quote": "取消B99"},
                ]
            else:
                ops = [{"op": "remove_lock", "kind": "physical", "end_id": "B", "turn": 2, "quote": "取消B端"}]
            next_state, issues = apply_operations_to_state(base_state, ops)
            self.assertTrue(issues, f"Expected lock revision issue for {bad_selector_mode}")
            # Existing locks MUST remain completely intact (never wildcard-cleared or partially mutated)
            self.assertEqual(next_state["locks"], init_locks)

        check_property(
            _prop_lock_atom,
            tuples(sampled_from(("missing_selector", "partial_bad_batch", "missing_cavities")), integers(1, 3)),
            name="lock_revision_no_wildcard_and_atomic",
            examples=18,
        )

    def test_prop_sop_planner_multicrimp_rho_and_cycle_state_machine(self) -> None:
        """[57c9845, d0a4c47] SOP planner satisfies strict physical bench invariants on arbitrary multi-crimp/rho graphs."""

        def _prop(graph: tuple[int, list[tuple[str, str, str]], list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]) -> None:
            circuits, moves_ft, staying, parked, added = graph
            ends = (HarnessEndV2("A", "P-HSG", circuits=circuits), HarnessEndV2("B", "P-HSG", circuits=circuits))
            before_conds: list[ConductorV2] = []
            after_conds: list[ConductorV2] = []
            explicit_moves: list[MoveOperation] = []
            step_no = 1
            for idx, (wid, src, dst) in enumerate(moves_ft):
                awg = 20 if idx % 2 == 0 else 24
                before_conds.append(ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", src)), awg=awg))
                after_conds.append(ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", dst)), awg=awg))
                explicit_moves.append(MoveOperation(wid, "B", "move", src, dst, 100, step_order=step_no))
                step_no += 1
            for wid, cav in staying:
                c = ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", cav)), awg=22)
                before_conds.append(c)
                after_conds.append(c)
            for wid, cav in parked:
                before_conds.append(ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", cav)), awg=22))
                after_conds.append(ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", cav, parked=True)), awg=22))
                explicit_moves.append(MoveOperation(wid, "B", "park", cav, None, 200, step_order=step_no))
                step_no += 1
            for wid, dst in added:
                after_conds.append(ConductorV2(wid, (TerminalRef("A", "1"), TerminalRef("B", dst)), awg=22))
                explicit_moves.append(MoveOperation(wid, "B", "add", None, dst, 500, step_order=step_no))
                step_no += 1

            before_topo = HarnessTopologyV2("H_SOP", ends, tuple(before_conds))
            after_topo = HarnessTopologyV2("H_SOP", ends, tuple(after_conds))
            init_occ = occ_from_topology(before_topo, "B")
            exp_occ = occ_from_topology(after_topo, "B")
            for mode, passed_moves in (("explicit", explicit_moves), ("inferred", ())):
                steps = plan_rework_steps(before_topo, after_topo, passed_moves)
                self.assertEqual([s.step_no for s in steps], list(range(1, len(steps) + 1)))
                simulate_sop_steps_on_end(self, init_occ, steps, exp_occ, "B", label=f"prop_sop/{mode}")

        check_property(_prop, sop_graph_strategy(), name="sop_planner_multicrimp_rho_state_machine", examples=50)

    def test_prop_sop_views_strip_mechanical_and_order_by_physical_x(self) -> None:
        """[d0a4c47, 5c81a10] resolve_connector_views strips mechanical pads and sorts cavities monotonically by x_um."""

        def _prop(args: tuple[tuple[int, ...], int]) -> None:
            perm, n_mech = args
            cavs: list[CavitySpec] = []
            # Create cavities in shuffled list order with distinct x_um coordinates
            for list_idx, cid_num in enumerate(perm):
                x_um = (cid_num - 1) * 2500
                cavs.append(CavitySpec(str(cid_num), str(cid_num), 1, cid_num, x_um, 0, 3000, 22, 28, 1, False))
            for m in range(1, n_mech + 1):
                cavs.append(CavitySpec(f"MH{m}", f"MH{m}", 1, 10 + m, -5000 * m, 0, None, 0, 0, 0, True))
            spec = ConnectorSpec(
                "V-HDR-5", "Mfg", "VSER", "header", "tht_vertical", 2500, 1, len(perm),
                tuple(cavs), KeyingSpec("V-5", "slot_top", ("VSER",)),
                rated_voltage_mv=250000, rated_current_ma=3000,
            )
            views = resolve_connector_views(spec)
            self.assertTrue(views)
            for view_name, vdata in views.items():
                grid = vdata["grid"]
                order = [c for row in grid for c in row]
                # Zero mechanical pads may leak into any view
                self.assertTrue(all(not c.startswith("MH") for c in order), f"{view_name} leaked mech pads: {order}")
                self.assertEqual(len(order), len(perm))
                # Monotonic along x_um (ascending for front/mating or descending for mirrored rear view)
                xs = [spec.cavity_map()[c].x_um for c in order]
                self.assertTrue(xs == sorted(xs) or xs == sorted(xs, reverse=True), f"{view_name} non-monotonic x: {xs}")

        check_property(
            _prop,
            tuples(permutations((1, 2, 3, 4, 5)), integers(0, 3)),
            name="sop_views_strip_mechanical_and_sort_x",
            examples=30,
        )

    def test_prop_viewer_unsat_severity_and_roles_editor_export_contract(self) -> None:
        """[5c81a10, 2e71795, 3defc76] Viewer keeps UNSAT before-hazard severity; roles_editor uses role_confirmations.json."""

        def _prop(args: tuple[str, bool]) -> None:
            fault_kind, unverified_geom = args
            hdr, hsg = make_rated_pair_specs("VW", 4, rated_ma=5000)
            if fault_kind == "S0_PWR_GND":
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (2, 1, 3, 4), hdr_part=hdr.part_number)
                stock = make_p2p_harness("H_VW", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
                expected_sev = "S0"
            else:  # S3 mechanical mismatch
                hdr_other, hsg_other = make_rated_pair_specs("VW_OTHER", 4, rated_ma=5000)
                host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 3, 4), hdr_part=hdr.part_number)
                stock = make_p2p_harness("H_VW", hsg_other.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
                expected_sev = "S3"
            specs = [hdr, hsg] if fault_kind == "S0_PWR_GND" else [hdr, hsg, hdr_other, hsg_other]
            ws = make_ws("snap_vw", [host, sub], specs, [stock])
            order = WorkOrderV2("ORD_VW", "MAIN", (TargetSpec("SUB", "J1", "B"),), candidate_harnesses=("H_VW",), movable_ends=frozenset())
            res = solve_v2(ws, order)
            self.assertEqual(res.verdict, "UNSAT")
            proof = recheck_v2(ws, order, None, res)
            payload = build_viewer_payload(ws, order, res, proof)
            self.assertEqual(payload["verdict"], "UNSAT")
            # Before-hazard severity preserved (never falsely degraded to S1)
            before_entries = [v for k, v in payload["hazards"].items() if k.endswith("|before")]
            sevs = {h["max_severity"] for h in before_entries}
            self.assertIn(expected_sev, sevs)
            html = render_wiring_viewer_html(ws, order, res, proof)
            self.assertIn("H_VW", html)
            self.assertIn("板端", html)
            self.assertIn("线束端", html)
            if unverified_geom:
                self.assertIn("geometry_verified", json.dumps(payload))

        check_property(
            _prop,
            tuples(sampled_from(("S0_PWR_GND", "S3_MECH")), booleans()),
            name="viewer_unsat_severity_preserved",
            examples=8,
        )

        # Verify roles_editor HTML/JS export filename and empty PWR tolerance preset
        editor_html = render_roles_editor_html({"workspace_id": "ws_prop", "boards": []})
        self.assertIn("role_confirmations.json", editor_html)
        self.assertNotIn('a.download = "confirmations.json"', editor_html)
        self.assertIn('pwr_5v: { label: "5V', editor_html)
        self.assertIn('v_tol: ""', editor_html)

    def test_prop_dialog_bad_proof_never_publishes_revision(self) -> None:
        """[3defc76] Dialog confirmation with any failed/tampered RecheckProofV2 never publishes a new revision."""
        hdr, hsg = make_rated_pair_specs("DLG", 4, rated_ma=5000)
        host, sub = make_standard_4pin_boards((1, 2, 3, 4), (1, 2, 4, 3), hdr_part=hdr.part_number)
        stock = make_p2p_harness("H01", hsg.part_number, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")], rated_ma=3000)
        ws = make_ws("snap_dlg", [host, sub], [hdr, hsg], [stock])

        def _prop(bad_mode: str) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sess = DialogSessionV2(root)
                _, draft = sess.start("O_DLG", ws, text="使用 H01。只接 SUB。只准动 B 端，不要动 A 端。")
                digest = draft["confirmation_digest"]
                self.assertTrue(digest)
                before_revs = sorted((root / "O_DLG").glob("r*.json"))

                def _bad_solver(w, o):
                    res = solve_v2(w, o)
                    proof = recheck_v2(w, o, res.primary_solution.candidate if res.primary_solution else None, res)
                    if bad_mode == "passed_false":
                        return res, replace(proof, passed=False)
                    if bad_mode == "wrong_snapshot":
                        return res, replace(proof, snapshot_id="wrong_snap")
                    return res, replace(proof, verdict="UNSAT")

                with self.assertRaises((DialogV2Error, Exception)):
                    sess.confirm("O_DLG", "r001", ws, approve_digest=digest, solve_fn=_bad_solver)
                after_revs = sorted((root / "O_DLG").glob("r*.json"))
                self.assertEqual(after_revs, before_revs, f"Bad proof ({bad_mode}) leaked published revision!")

        check_property(
            _prop,
            sampled_from(("passed_false", "wrong_snapshot", "wrong_verdict")),
            name="dialog_bad_proof_never_publishes",
            examples=12,
        )


if __name__ == "__main__":
    unittest.main()
