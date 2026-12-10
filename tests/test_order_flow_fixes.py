"""Focused regression tests for P0-2 (single-end qualifiers & QUOTE_AMBIGUOUS), P1 ('还是'), and P2 (custom end IDs)."""

from __future__ import annotations

import unittest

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
    TerminalRef,
    ViewTransform,
    WorkspaceEvidenceV2,
)
from cases.benchmarks.verified_eda import load_eda_workspace
from harness.order_flow import (
    audit_draft_v2,
    build_clarification_checklist,
    build_work_order_v2,
    empty_draft_v2,
    extract_rules_v2,
)


def _make_pins(bid: str, cref: str, count: int, prefix: str = "SIG") -> tuple[BoardPinV2, ...]:
    return tuple(
        BoardPinV2(
            board_id=bid,
            connector_ref=cref,
            cavity_id=str(i),
            pad_id=str(i),
            net_name=f"{prefix}_{i}",
            electrical=ElectricalAttr("UART0", "UART", "tx" if i % 2 else "rx", voltage_nom_mv=3300, signal_name=f"{prefix}{i}"),
        )
        for i in range(1, count + 1)
    )


def _make_custom_specs() -> tuple[ConnectorSpec, ConnectorSpec]:
    spec_4 = ConnectorSpec(
        "B4B-XH-A", "JST", "XH", "header", "tht_vertical", 2500, 1, 4,
        cavities=tuple(CavitySpec(str(i), str(i), row=1, col=i) for i in range(1, 5)),
        keying=KeyingSpec("XH-4", "boss_right", polarized=True, anti_reverse=True),
        views=(ViewTransform(part_number="B4B-XH-A", face="mounting_surface", key_orientation="boss_right", cavity_order=("4", "3", "2", "1"), reference_edge="left", source="spec4"),),
        evidence_tier="synthetic_benchmark",
    )
    spec_6 = ConnectorSpec(
        "CUST-6P", "Generic", "CUST", "header", "tht_vertical", 2000, 1, 6,
        cavities=tuple(CavitySpec(str(i), str(i), row=1, col=i) for i in range(1, 7)),
        keying=KeyingSpec("CUST-6", "boss_right", polarized=True, anti_reverse=True),
        views=(ViewTransform(part_number="CUST-6P", face="mounting_surface", key_orientation="boss_right", cavity_order=("6", "5", "4", "3", "2", "1"), reference_edge="left", source="spec6"),),
        evidence_tier="synthetic_benchmark",
    )
    return spec_4, spec_6


def _make_custom_end_workspace(*, with_board_slots: bool = True, host_end: str = "MAIN", sub_end: str = "SUB1") -> WorkspaceEvidenceV2:
    """Build a synthetic workspace with 4-pin host (MAIN) and 6-pin daughter (SUB1) connectors."""
    spec_4, spec_6 = _make_custom_specs()
    host_board = BoardArtifactV2(
        "art-main", "ctrl_main", "ctrl", "v1", "host", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("ctrl_main", "J10", "B4B-XH-A", "XH_4", _make_pins("ctrl_main", "J10", 4)),),
    )
    sub_board = BoardArtifactV2(
        "art-sub", "sensor_sub", "sensor", "v1", "daughter", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("sensor_sub", "J20", "CUST-6P", "CUST_6", _make_pins("sensor_sub", "J20", 6)),),
    )
    harness = HarnessTopologyV2(
        "H_CUST",
        ends=(
            HarnessEndV2(host_end, "XHP-4", board_slot=("ctrl_main" if with_board_slots else ""), connector_ref="J10", circuits=4),
            HarnessEndV2(sub_end, "CUST-6-HSG", board_slot=("sensor_sub" if with_board_slots else ""), connector_ref="J20", circuits=6),
        ),
        conductors=tuple(
            ConductorV2(f"H_CUST-W{i}", (TerminalRef(host_end, str(i)), TerminalRef(sub_end, str(i))))
            for i in range(1, 5)
        ),
    )
    return WorkspaceEvidenceV2(
        "custom-ends-001", "synthetic", (host_board, sub_board), (spec_4, spec_6), (harness,),
        frozenset({"PWR", "GND"}), evidence_tier="synthetic_benchmark",
    )


def _make_y_branch_custom_workspace() -> WorkspaceEvidenceV2:
    """Build a 1-to-2 Y-branch workspace with distinct part numbers on D_A (4-pin) and D_B (6-pin)."""
    spec_4, spec_6 = _make_custom_specs()
    host_b = BoardArtifactV2(
        "art-main", "ctrl_main", "ctrl", "v1", "host", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("ctrl_main", "J10", "B4B-XH-A", "XH_4", _make_pins("ctrl_main", "J10", 4)),),
    )
    sub_a = BoardArtifactV2(
        "art-da", "node_a", "node", "a", "daughter", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("node_a", "J1", "B4B-XH-A", "XH_4", _make_pins("node_a", "J1", 4, "A")),),
    )
    sub_b = BoardArtifactV2(
        "art-db", "node_b", "node", "b", "daughter", "synthetic", "synthetic_benchmark",
        connectors=(BoardConnectorV2("node_b", "J2", "CUST-6P", "CUST_6", _make_pins("node_b", "J2", 6, "B")),),
    )
    h_y = HarnessTopologyV2(
        "H_Y",
        ends=(
            HarnessEndV2("M_HOST", "XHP-4", board_slot="ctrl_main", connector_ref="J10", circuits=4),
            HarnessEndV2("D_A", "XHP-4", board_slot="node_a", connector_ref="J1", circuits=4),
            HarnessEndV2("D_B", "CUST-6-HSG", board_slot="node_b", connector_ref="J2", circuits=6),
        ),
        conductors=(
            ConductorV2("HY-W1", (TerminalRef("M_HOST", "1"), TerminalRef("D_A", "1"), TerminalRef("D_B", "1"))),
            ConductorV2("HY-W2", (TerminalRef("M_HOST", "2"), TerminalRef("D_A", "2"))),
        ),
    )
    return WorkspaceEvidenceV2(
        "custom-y-001", "synthetic", (host_b, sub_a, sub_b), (spec_4, spec_6), (h_y,),
        frozenset({"PWR", "GND"}), evidence_tier="synthetic_benchmark",
    )


class OrderFlowFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.v1_ws = load_eda_workspace()
        cls.custom_ws = _make_custom_end_workspace()
        cls.custom_no_slot_ws = _make_custom_end_workspace(with_board_slots=False, host_end="P_HOST", sub_end="P_DEV")
        cls.y_ws = _make_y_branch_custom_workspace()

    def _base_v1_draft(
        self,
        *,
        stock_quote: str = "用 H01",
        target_quote: str = "只接 B1",
        move_quote: str = "只准动 B 端",
        movable: list[str] | None = None,
    ) -> dict:
        d = empty_draft_v2()
        d["inventory_mode"] = {"value": "specific", "quote": stock_quote, "turn": 1}
        d["candidate_harnesses"] = {"value": ["H01"], "quote": stock_quote, "turn": 1}
        d["targets"] = {
            "value": [{"board_id": "subB1", "connector_ref": None, "end_id": "B", "requirement": "required", "compat_group": "default"}],
            "quote": target_quote,
            "turn": 1,
        }
        d["movable_ends"] = {"value": (["B"] if movable is None else movable), "quote": move_quote, "turn": 1}
        return d

    # 1. P0-2: Single-end Chinese qualifiers vs genuine negation/condition
    def test_p0_2_single_end_chinese_qualifiers_pass_rule_and_llm_audit(self) -> None:
        valid_texts = [
            "使用 H01。只接子板 B1。只动子板端，不要动主板端。",
            "使用 H01。只接 B1。只准动 B 端，不要动 A 端。",
            "使用 H01。只接 B1。只准动 B 端，A 端别动。",
            "使用 H01。只接 B1。不要动主板端，只动子板端。",
            "使用 H01。只接 B1。只改子板端，不要在主板端改针。",
            "使用 H01。只接 B1。主板端保持不动，只动子板端。",
        ]
        for text in valid_texts:
            with self.subTest(text=text):
                draft = extract_rules_v2([text], self.v1_ws)
                audit = audit_draft_v2(draft, [text], self.v1_ws)
                self.assertTrue(audit.passed, f"Unexpected audit findings for {text!r}: {audit.findings}")
                order, cl, _ = build_clarification_checklist(audit.draft, self.v1_ws, order_id="P02-OK", audit_report=audit)
                self.assertTrue(cl.is_complete, cl.questions)
                assert order is not None
                self.assertEqual(order.movable_ends, frozenset({"B"}))

        t_except = "用 H01。只接 B1。除了子板端以外其他端都不要动。"
        a_except = audit_draft_v2(self._base_v1_draft(move_quote="除了子板端以外其他端都不要动", movable=["B"]), [t_except], self.v1_ws)
        self.assertTrue(a_except.passed, a_except.findings)

        t_split = "用 H01。只接 B1。只动子板端。不要动主板端。"
        a_split = audit_draft_v2(self._base_v1_draft(move_quote="只动子板端", movable=["B"]), [t_split], self.v1_ws)
        self.assertTrue(a_split.passed, a_split.findings)

        t_host = "使用 H01。只接 B1。只动主板端，不要动子板端。"
        d_host = extract_rules_v2([t_host], self.v1_ws)
        a_host = audit_draft_v2(d_host, [t_host], self.v1_ws)
        self.assertTrue(a_host.passed, a_host.findings)
        o_host, cl_host, _ = build_clarification_checklist(a_host.draft, self.v1_ws, order_id="P02-HOST", audit_report=a_host)
        self.assertTrue(cl_host.is_complete)
        assert o_host is not None
        self.assertEqual(o_host.movable_ends, frozenset({"A"}))

    def test_p0_2_conflicting_negation_condition_and_cavity_leak_still_blocked(self) -> None:
        # 1. Contradiction: says don't move daughter end while claiming movable=["B"]
        t1 = "用 H01。只接 B1。只动主板端，不要动子板端。"
        a1 = audit_draft_v2(self._base_v1_draft(move_quote="只动主板端，不要动子板端", movable=["B"]), [t1], self.v1_ws)
        self.assertFalse(a1.passed)
        self.assertIn("NEGATION_MISMATCH", [f.code for f in a1.findings])

        # 2. Negation only without positive permission for B -> still blocked
        t2 = "用 H01。只接 B1。不要动主板端。"
        a2 = audit_draft_v2(self._base_v1_draft(move_quote="不要动主板端", movable=["B"]), [t2], self.v1_ws)
        self.assertFalse(a2.passed)
        self.assertIn("NEGATION_MISMATCH", [f.code for f in a2.findings])

        # 3. Conditional qualifier ("除非" / "如果" / "暂不") -> still blocked
        for cond_clause in (
            "只动子板端，不要动主板端，除非换线",
            "如果不够再只动子板端，不要动主板端",
            "暂不动主板端，只动子板端",
        ):
            with self.subTest(cond_clause=cond_clause):
                tc = f"用 H01。只接 B1。{cond_clause}。"
                ac = audit_draft_v2(self._base_v1_draft(move_quote=cond_clause, movable=["B"]), [tc], self.v1_ws)
                self.assertFalse(ac.passed)
                self.assertIn("NEGATION_MISMATCH", [f.code for f in ac.findings])

        # 4. Cavity-level negation ("不要动主板端 1 孔") MUST NOT be swallowed as end-level exclusion
        t4 = "用 H01。只接 B1。只动子板端，不要动主板端 1 孔。"
        a4 = audit_draft_v2(self._base_v1_draft(move_quote="只动子板端，不要动主板端 1 孔", movable=["B"]), [t4], self.v1_ws)
        self.assertFalse(a4.passed)
        self.assertIn("NEGATION_MISMATCH", [f.code for f in a4.findings])
        self.assertFalse(audit_draft_v2(extract_rules_v2([t4], self.v1_ws), [t4], self.v1_ws).passed)

        # 5. Contradictory residual ("不要动子板端") when movable=["B"] -> UNCOVERED_QUALIFIER
        t5 = "用 H01。只接 B1。只动子板端。不要动子板端。"
        a5 = audit_draft_v2(self._base_v1_draft(move_quote="只动子板端", movable=["B"]), [t5], self.v1_ws)
        self.assertFalse(a5.passed)
        self.assertIn("UNCOVERED_QUALIFIER", [f.code for f in a5.findings])

    def test_p0_2_quote_ambiguous_narrowed_to_genuine_conflicts(self) -> None:
        # 1. Benign repetition of short entity quote -> PASS
        t_benign = "库存里有 H01，请用 H01 接 subB1，只准动 B 端。"
        a_benign = audit_draft_v2(self._base_v1_draft(stock_quote="H01", target_quote="接 subB1"), [t_benign], self.v1_ws)
        self.assertTrue(a_benign.passed, a_benign.findings)

        # 2. Benign repetition of valid single-end qualifier -> PASS
        t_rep = "用 H01。只接 B1。只动子板端，不要动主板端。再次确认只动子板端，不要动主板端。"
        a_rep = audit_draft_v2(self._base_v1_draft(move_quote="只动子板端，不要动主板端"), [t_rep], self.v1_ws)
        self.assertTrue(a_rep.passed, a_rep.findings)

        # 3. Genuine negation / conditional / question conflicts on repeated quote -> QUOTE_AMBIGUOUS
        for text, sq, tq in (
            ("别用 H01，改用 H02；但是库里 H01 还在。只接 B1。只准动 B 端。", "H01", "只接 B1"),
            ("用 H01 接 B1；如果缺货再用 H01 接 B0。只准动 B 端。", "H01", "接 B1"),
            ("用 H01 还是用 H02？先看看 H01。只接 B1。只准动 B 端。", "H01", "只接 B1"),
        ):
            with self.subTest(text=text):
                a_dup = audit_draft_v2(self._base_v1_draft(stock_quote=sq, target_quote=tq), [text], self.v1_ws)
                self.assertFalse(a_dup.passed)
                self.assertIn("QUOTE_AMBIGUOUS", [f.code for f in a_dup.findings])

        # 4. Cross-end short lock quote ("1 孔") does NOT swallow missing lock on the other end
        t_cross = "用 H01。只接 B1。只准动 B 端。A 端 1 孔锁住，B 端 1 孔也锁住。"
        d_cross = self._base_v1_draft()
        d_cross["locks"] = [{"value": {"kind": "physical", "end_id": "A", "connector_ref": None, "cavities": ["1"]}, "quote": "1 孔", "turn": 1}]
        a_cross = audit_draft_v2(d_cross, [t_cross], self.v1_ws)
        self.assertFalse(a_cross.passed)
        self.assertIn("UNCOVERED_ENTITY", [f.code for f in a_cross.findings])

    # 2. New P1: Declarative '还是' vs alternative/interrogative '还是'
    def test_p1_declarative_haishi_passes_and_alternative_questions_block(self) -> None:
        t_decl = "这次还是用H01。只接子板 B0。主板端还是保持不动，只动子板端。"
        r_decl = extract_rules_v2([t_decl], self.v1_ws)
        a_decl = audit_draft_v2(r_decl, [t_decl], self.v1_ws)
        self.assertTrue(a_decl.passed, a_decl.findings)
        order, cl, _ = build_clarification_checklist(a_decl.draft, self.v1_ws, order_id="P1-DECL", audit_report=a_decl)
        self.assertTrue(cl.is_complete, cl.questions)
        assert order is not None
        self.assertEqual(order.candidate_harnesses, ("H01",))
        self.assertEqual(order.movable_ends, frozenset({"B"}))

        t_llm = "这次还是用H01，只接 B1，主板端还是保持不动，只动子板端。"
        d_llm = self._base_v1_draft(stock_quote="这次还是用H01", target_quote="只接 B1", move_quote="主板端还是保持不动，只动子板端")
        self.assertTrue(audit_draft_v2(d_llm, [t_llm], self.v1_ws).passed)

        t_res = "这次还是用H01。只接 B1。只动子板端。主板端还是保持不动。"
        self.assertTrue(audit_draft_v2(self._base_v1_draft(stock_quote="这次还是用H01", move_quote="只动子板端"), [t_res], self.v1_ws).passed)

        for qm in ("？", "?"):
            t_q = f"这次还是用H01{qm}只接 B1。只准动 B 端。"
            a_q = audit_draft_v2(self._base_v1_draft(stock_quote="这次还是用H01"), [t_q], self.v1_ws)
            self.assertFalse(a_q.passed)
            self.assertIn("NEGATION_MISMATCH", [f.code for f in a_q.findings])

        alt_cases = [
            ("用 H01 还是 H02。只接 B1。只准动 B 端。", "用 H01", "只接 B1", "只准动 B 端"),
            ("用 H01 还是用 H02。只接 B1。只准动 B 端。", "用 H01", "只接 B1", "只准动 B 端"),
            ("用 H01，还是用 H02。只接 B1。只准动 B 端。", "用 H01", "只接 B1", "只准动 B 端"),
            ("到底用 H01 还是 H02。只接 B1。只准动 B 端。", "用 H01", "只接 B1", "只准动 B 端"),
            ("用 H01。只接 B0 还是 B1。只准动 B 端。", "用 H01", "只接 B0", "只准动 B 端"),
            ("用 H01。只接 B1。动 A 端还是 B 端。", "用 H01", "只接 B1", "动 A 端还是 B 端"),
            ("用 H01。只接 B1。改主板端还是子板端。", "用 H01", "只接 B1", "改主板端还是子板端"),
            ("用 H01。只接 B1。原样复用还是改针。", "用 H01", "只接 B1", "原样复用还是改针"),
            ("用 H01。只接 B1。改针还是不改针。", "用 H01", "只接 B1", "改针还是不改针"),
        ]
        for text, sq, tq, mq in alt_cases:
            with self.subTest(text=text):
                a_alt = audit_draft_v2(self._base_v1_draft(stock_quote=sq, target_quote=tq, move_quote=mq), [text], self.v1_ws)
                self.assertFalse(a_alt.passed, f"Alternative question should be blocked: {text!r}")
                self.assertIn("NEGATION_MISMATCH", [f.code for f in a_alt.findings])

        t_comma_alt = "用 H01，还是用 H02。只接 B1。只准动 B 端。"
        a_comma_alt = audit_draft_v2(extract_rules_v2([t_comma_alt], self.v1_ws), [t_comma_alt], self.v1_ws)
        self.assertFalse(a_comma_alt.passed)
        self.assertIn("NEGATION_MISMATCH", [f.code for f in a_comma_alt.findings])

        t_uncov_alt = "用 H01。只接 B1。只准动 B 端。锁 1 孔还是 2 孔。"
        a_uncov_alt = audit_draft_v2(self._base_v1_draft(), [t_uncov_alt], self.v1_ws)
        self.assertFalse(a_uncov_alt.passed)
        self.assertIn("UNCOVERED_QUESTION", [f.code for f in a_uncov_alt.findings])

    # 3. New P2: Custom end IDs (MAIN/SUB1, Y-branch) + A/B compatibility
    def test_p2_custom_end_ids_visual_lock_cavity_validation_and_rules(self) -> None:
        text = (
            "这次还是用 H_CUST。只接 sensor_sub。只动 SUB1 端，不要动 MAIN 端。"
            "锁住 MAIN 端安装面观察，防呆凸台朝右，左起第 1 孔。SUB1 端最多移动 2 个端子。"
        )
        draft = extract_rules_v2([text], self.custom_ws)
        draft["uncertainties"].append({
            "field": "locks", "reason_code": "AMBIGUOUS_REF", "quote": draft["locks"][0]["quote"], "turn": 1, "detail": "冗余不确定项",
        })
        audit = audit_draft_v2(draft, [text], self.custom_ws)
        self.assertTrue(audit.passed, audit.findings)
        self.assertEqual(len(audit.deduplicated_uncertainties), 1)
        self.assertEqual(audit.deduplicated_uncertainties[0]["resolved_cavity"], "4")

        order, cl, _ = build_clarification_checklist(audit.draft, self.custom_ws, order_id="CUST-1", audit_report=audit)
        self.assertTrue(cl.is_complete, cl.questions)
        assert order is not None
        self.assertEqual(order.host_end_id, "MAIN")
        self.assertEqual(order.targets[0].end_id, "SUB1")
        self.assertEqual(order.movable_ends, frozenset({"SUB1"}))
        self.assertEqual(order.physical_locks_for_end("MAIN"), frozenset({"4"}))
        self.assertEqual(order.max_moved_for_end("SUB1"), 2)

        text_cn = "使用 H_CUST。只接 sensor_sub。只动子板端，不要动主板端。锁住子板端安装面观察，防呆凸台朝右，左起第 1 孔。"
        d_cn = extract_rules_v2([text_cn], self.custom_ws)
        a_cn = audit_draft_v2(d_cn, [text_cn], self.custom_ws)
        self.assertTrue(a_cn.passed, a_cn.findings)
        o_cn, cl_cn, _ = build_clarification_checklist(a_cn.draft, self.custom_ws, order_id="CUST-CN", audit_report=a_cn)
        self.assertTrue(cl_cn.is_complete, cl_cn.questions)
        assert o_cn is not None
        self.assertEqual(o_cn.host_end_id, "MAIN")
        self.assertEqual(o_cn.movable_ends, frozenset({"SUB1"}))
        self.assertEqual(o_cn.physical_locks_for_end("SUB1"), frozenset({"6"}))

        text_both = "使用 H_CUST。只接 sensor_sub。双端可改。锁空孔 SUB1 端 6 孔。"
        d_both = extract_rules_v2([text_both], self.custom_ws)
        a_both = audit_draft_v2(d_both, [text_both], self.custom_ws)
        self.assertTrue(a_both.passed, a_both.findings)
        o_both, cl_both, _ = build_clarification_checklist(a_both.draft, self.custom_ws, order_id="CUST-BOTH", audit_report=a_both)
        self.assertTrue(cl_both.is_complete, cl_both.questions)
        assert o_both is not None
        self.assertEqual(o_both.movable_ends, frozenset({"MAIN", "SUB1"}))
        self.assertEqual(o_both.empty_locks_for_end("SUB1"), frozenset({"6"}))

        op_text = "取消锁孔 MAIN 端 1 孔。将上一条锁孔按物理孔号更正为 SUB1 端 5 孔。"
        d_op = extract_rules_v2([op_text], self.custom_ws)
        self.assertEqual(len(d_op["operations"]), 2)
        self.assertEqual(d_op["operations"][0]["value"]["value"]["end_id"], "MAIN")
        self.assertEqual(d_op["operations"][1]["value"]["value"]["end_id"], "SUB1")

    def test_p2_cavity_validation_distinguishes_custom_host_and_target_ends(self) -> None:
        base_state = {
            "targets": [{"board_id": "sensor_sub", "connector_ref": "J20", "requirement": "required", "compat_group": "default"}],
            "inventory_mode": "specific",
            "candidate_harnesses": ["H_CUST"],
            "movable_ends": ["SUB1"],
        }
        ok_order, ok_issues = build_work_order_v2(
            {**base_state, "locks": [
                {"kind": "physical", "end_id": "MAIN", "connector_ref": None, "cavities": ["4"]},
                {"kind": "physical", "end_id": "SUB1", "connector_ref": None, "cavities": ["6"]},
            ]},
            self.custom_ws, order_id="CAV-OK",
        )
        self.assertEqual(ok_issues, [])
        assert ok_order is not None
        self.assertEqual((ok_order.host_end_id, ok_order.targets[0].end_id), ("MAIN", "SUB1"))

        # Cavity 5 is valid on SUB1 (6-pin) but INVALID on MAIN (4-pin) -> LOCK_CAVITY
        bad_main, bad_main_iss = build_work_order_v2(
            {**base_state, "locks": [{"kind": "physical", "end_id": "MAIN", "connector_ref": None, "cavities": ["5"]}]},
            self.custom_ws, order_id="CAV-MAIN-BAD",
        )
        self.assertIsNone(bad_main)
        self.assertEqual([i.code for i in bad_main_iss], ["LOCK_CAVITY"])

        bad_sub, bad_sub_iss = build_work_order_v2(
            {**base_state, "locks": [{"kind": "empty", "end_id": "SUB1", "connector_ref": None, "cavities": ["7"]}]},
            self.custom_ws, order_id="CAV-SUB-BAD",
        )
        self.assertIsNone(bad_sub)
        self.assertEqual([i.code for i in bad_sub_iss], ["LOCK_CAVITY"])

        # Non-existent end "A" in MAIN/SUB1 workspace -> MOVE_SCOPE & LOCK_CAVITY
        bad_end, bad_end_iss = build_work_order_v2(
            {**base_state, "movable_ends": ["A"], "locks": [{"kind": "physical", "end_id": "A", "connector_ref": None, "cavities": ["1"]}]},
            self.custom_ws, order_id="END-BAD",
        )
        self.assertIsNone(bad_end)
        self.assertEqual({i.code for i in bad_end_iss}, {"MOVE_SCOPE", "LOCK_CAVITY"})

    def test_p2_no_board_slot_fallback_y_branch_and_default_ab_compat(self) -> None:
        vis = lambda eid: {"kind": "visual", "end_id": eid, "face": "mounting_surface", "key_orientation": "boss_right", "reference_edge": "left", "position": 1}

        wo_ns, iss_ns = build_work_order_v2(
            {"targets": [{"board_id": "sensor_sub", "connector_ref": "J20"}], "inventory_mode": "specific",
             "candidate_harnesses": ["H_CUST"], "movable_ends": ["P_DEV"], "locks": [vis("P_HOST"), vis("P_DEV")]},
            self.custom_no_slot_ws, order_id="NO-SLOT",
        )
        self.assertEqual(iss_ns, [])
        assert wo_ns is not None
        self.assertEqual((wo_ns.host_end_id, wo_ns.targets[0].end_id), ("P_HOST", "P_DEV"))
        self.assertEqual((wo_ns.physical_locks_for_end("P_HOST"), wo_ns.physical_locks_for_end("P_DEV")), (frozenset({"4"}), frozenset({"6"})))

        wo_y, iss_y = build_work_order_v2(
            {"targets": [{"board_id": "node_a", "connector_ref": "J1"}, {"board_id": "node_b", "connector_ref": "J2"}],
             "inventory_mode": "specific", "candidate_harnesses": ["H_Y"], "movable_ends": ["D_A", "D_B"], "locks": [vis("D_A"), vis("D_B")]},
            self.y_ws, order_id="Y-CUSTOM",
        )
        self.assertEqual(iss_y, [])
        assert wo_y is not None
        self.assertEqual(wo_y.host_end_id, "M_HOST")
        self.assertEqual({t.board_id: t.end_id for t in wo_y.targets}, {"node_a": "D_A", "node_b": "D_B"})
        self.assertEqual((wo_y.physical_locks_for_end("D_A"), wo_y.physical_locks_for_end("D_B")), (frozenset({"4"}), frozenset({"6"})))

        wo_ab, iss_ab = build_work_order_v2(
            {"targets": [{"board_id": "subB0"}], "inventory_mode": "specific", "candidate_harnesses": ["H01"],
             "movable_ends": ["B"], "locks": [vis("A"), {"kind": "physical", "end_id": "B", "cavities": ["2"]}]},
            self.v1_ws, order_id="AB-COMPAT",
        )
        self.assertEqual(iss_ab, [])
        assert wo_ab is not None
        self.assertEqual((wo_ab.host_end_id, wo_ab.targets[0].end_id), ("A", "B"))
        self.assertEqual((wo_ab.physical_locks_for_end("A"), wo_ab.physical_locks_for_end("B")), (frozenset({"4"}), frozenset({"2"})))


if __name__ == "__main__":
    unittest.main()
