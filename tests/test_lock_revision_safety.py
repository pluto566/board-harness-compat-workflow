"""Safety checks for partial lock withdrawal and replay of earlier dialog revisions."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from cases.benchmarks.verified_eda import load_eda_workspace
from harness.cli.common import solve_and_recheck
from harness.io_utils import json_bytes, manifest_id
from harness.mcp_tools import dispatch_tool
from harness.order_flow import (
    DialogSessionV2, DialogV2Error, PatchOp, WhatIfScenario,
    apply_operations_to_state, draft_to_state, extract_rules_v2,
)
from tests.test_u2_diff_epro2 import _run_cli_inproc


Q2 = "锁定 B 端 2 号孔"
Q4 = "锁定 B 端 4 号孔"
TEXT = f"用 H01 接 B1。只动 B 端。{Q2}。{Q4}。"


def selector(*holes, **kwargs):
    return {"end_id": "B", "cavities": list(holes), **kwargs}


def remove(*holes, quote=None):
    return PatchOp("remove", "locks", selector(*holes), target_quote=quote)


class LockRevisionSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = load_eda_workspace()
        cls.base, issues = draft_to_state(extract_rules_v2([TEXT], cls.ws))
        assert not issues and len(cls.base["locks"]) == 2

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.session = DialogSessionV2(self.root)

    def assert_rejected(self, state, operations):
        before = copy.deepcopy(state)
        after, issues = apply_operations_to_state(state, operations)
        self.assertEqual(state, before)
        self.assertEqual(after, before)
        self.assertIn("INVALID_PATCH", [i.code for i in issues])

    def test_missing_or_invalid_selector_is_never_a_wildcard(self):
        for val in (None, False, {}, {"end_id": "B"}, {"cavities": ["4"]}, selector(),
                    selector(True), selector(""), selector("1"), selector("4", "1"),
                    selector("4", kind="empty"), selector("4", connector_ref="J9"),
                    {"end_id": "B", "cavities": "4"}):
            with self.subTest(value=val):
                self.assert_rejected(self.base, [PatchOp("remove", "locks", val, Q4).to_dict()])

    def test_remove_and_relax_reject_inconsistent_or_stale_quote(self):
        for op in ("remove", "relax"):
            for quote in (Q4, "不存在的原句", "", False):
                with self.subTest(op=op, quote=quote):
                    self.assert_rejected(self.base, [PatchOp(op, "locks", selector("2"), quote).to_dict()])

    def test_missing_replacement_does_not_clear_existing_locks(self):
        for val in (None, False, {}):
            with self.subTest(value=val):
                self.assert_rejected(self.base, [PatchOp("set", "locks", val).to_dict()])

    def test_ambiguous_or_partly_invalid_batch_is_atomic(self):
        repeated = copy.deepcopy(self.base)
        repeated["locks"].append(copy.deepcopy(repeated["locks"][1]))
        self.assert_rejected(repeated, [remove("4", quote=Q4).to_dict()])
        self.assert_rejected(self.base, [remove("2", "4").to_dict()])
        self.assert_rejected(self.base, [remove("2").to_dict(), remove("2").to_dict()])
        self.assert_rejected(self.base, [remove("2").to_dict(), {"op": "set", "field": "bogus"}])

    def test_valid_subset_preserves_unrelated_locks_and_provenance(self):
        group = {"value": selector("2", "4", kind="physical"), "turn": 3, "quote": "B 端锁 2 和 4"}
        other = [{"kind": "signal", "signals": ["TX"]}, {"kind": "empty", **selector("1")}]
        base = {"locks": [group, *other]}
        state, issues = apply_operations_to_state(base, [remove("4", quote=group["quote"]).to_dict()])
        self.assertFalse(issues)
        self.assertEqual(state["locks"], [dict(group, value=selector("2", kind="physical")), *other])
        self.assertEqual(group["value"]["cavities"], ["2", "4"])
        state, issues = apply_operations_to_state(state, [PatchOp("relax", "locks", selector(1)).to_dict()])
        self.assertFalse(issues)
        self.assertEqual(state["locks"][1:], other[:1])

    def test_mixed_turn_rolls_back_cancellation_if_other_patch_fails(self):
        _, start = self.session.start("hybrid", self.ws, text=TEXT)
        _, blocked = self.session.resume(
            "hybrid", "r001", self.ws, text="取消锁孔 B 端 2 孔。",
            patches=[PatchOp("remove", "protected_signals", ["GND"])],
        )
        self.assertIn("SAFETY_OVERRIDE_FORBIDDEN", blocked["checklist"]["question_codes"])
        self.assertIsNone(blocked["confirmation_digest"])
        self.assertEqual(blocked["constraints_state"]["locks"], start["constraints_state"]["locks"])

    def test_mixed_turn_replay_includes_locks_added_before_the_patch(self):
        _, draft = self.session.start("mixed", self.ws, text=TEXT, patches=[remove("4", quote=Q4)])
        self.assertEqual([lock["cavities"] for lock in draft["work_order"]["locks"]], [["2"]])
        path, confirmed = self.session.confirm(
            "mixed", "r001", self.ws, approve_digest=draft["confirmation_digest"], solve_fn=solve_and_recheck,
        )
        self.assertEqual(confirmed["verdict"], "UNSAT")
        self.assertEqual(self.session.replay(path, self.ws, solve_fn=solve_and_recheck)["verdict"], "UNSAT")

    def test_cli_and_mcp_do_not_allow_partial_withdrawal_without_value(self):
        patch = {"op": "remove", "field": "locks", "target_quote": Q4}
        for port in ("cli", "mcp"):
            with self.subTest(port=port):
                parent, first = self.session.start(port, self.ws, text=TEXT)
                before = (parent / "revision.json").read_bytes()
                if port == "cli":
                    code, out, _ = _run_cli_inproc([
                        "dialog", "resume", "--order-id", port, "--orders-root", str(self.root),
                        "--from", "r001", "--patch", json.dumps(patch, ensure_ascii=False), "--json",
                    ])
                    self.assertEqual(code, 4)
                    payload = json.loads(out)
                else:
                    payload, error = dispatch_tool("dialog_step", {
                        "action": "resume", "order_id": port, "orders_root": str(self.root),
                        "from_rev": "r001", "patches": [patch],
                    })
                    self.assertFalse(error, payload)
                self.assertEqual((parent / "revision.json").read_bytes(), before)
                rec = payload["record"]
                self.assertIsNone(rec["confirmation_digest"])
                self.assertEqual(rec["constraints_state"]["locks"], first["constraints_state"]["locks"])
                self.assertIn("INVALID_PATCH", rec["checklist"]["question_codes"])
                _, follow = self.session.resume(port, rec["revision_id"], self.ws, text="收到。", extractor="rule")
                self.assertIsNone(follow["confirmation_digest"])

    def test_preview_is_safe_and_exact_authorization_still_works(self):
        self.session.start("exact", self.ws, text=TEXT)
        comp = self.session.whatif("exact", "r001", self.ws, [
            WhatIfScenario("missing", (PatchOp("remove", "locks", target_quote=Q4),)),
            WhatIfScenario("withdraw4", (remove("4", quote=Q4),)),
            WhatIfScenario("withdraw2", (remove("2"),)),
        ], solve_fn=solve_and_recheck)
        self.assertEqual(comp.base_outcome["verdict"], "UNSAT")
        self.assertEqual([s["outcome"]["verdict"] for s in comp.scenarios],
                         ["NEEDS_CONFIRMATION", "UNSAT", "REPIN"])
        self.assertEqual(comp.scenarios[2]["outcome"]["moved_terminals"], 2)

    def test_legacy_unsafe_ancestor_blocks_confirmation_and_replay_only_on_its_branch(self):
        self.session.start("legacy", self.ws, text=TEXT)
        d2, r2 = self.session.resume("legacy", "r001", self.ws, patches=[remove("2"), remove("4")])
        d3, r3 = self.session.confirm("legacy", "r002", self.ws,
                                      approve_digest=r2["confirmation_digest"], solve_fn=solve_and_recheck)
        self.assertEqual(self.session.replay(d3, self.ws, solve_fn=solve_and_recheck)["verdict"], "REPIN")
        # Model a pre-fix, internally digest-consistent chain: missing value removed both locks.
        r2["turn_ops"] = [PatchOp("remove", "locks", target_quote=Q4).to_dict()]
        for path, record in ((d2, r2), (d3, r3)):
            if path == d3:
                record["parent_digest"] = r2["digest"]
            record.pop("digest")
            record["digest"] = manifest_id(record)
            (path / "revision.json").write_bytes(json_bytes(record))
        for path in (d2, d3):
            with self.subTest(replay=path.name), self.assertRaises(DialogV2Error):
                self.session.replay(path, self.ws, solve_fn=solve_and_recheck)
        with self.assertRaises(DialogV2Error):
            self.session.confirm("legacy", "r002", self.ws,
                                 approve_digest=r2["confirmation_digest"], solve_fn=solve_and_recheck)
        with self.assertRaises(DialogV2Error):
            self.session.resume("legacy", "r003", self.ws, patches=[remove("4")])
        _, restored = self.session.resume("legacy", "r001", self.ws,
                                          branch_name="correct", patches=[remove("4", quote=Q4)])
        self.assertEqual(restored["work_order"]["locks"][0]["cavities"], ["2"])


if __name__ == "__main__":
    unittest.main()
