"""Unknown evidence must not become either a working assembly or a proof of impossibility."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cases.benchmarks.verified_eda import load_eda_case
from cases.benchmarks.y_branch_dual import y_branch_dual_daughter
from harness.catalog import register_connector_spec
from harness.catalog.registry import ConnectorCatalog
from harness.contracts import CavitySpec, ConnectorSpec, TargetSpec, UnsatCertificate
from harness.evidence import parse_harness_topology
from harness.io_utils import json_bytes, sha256_bytes
from harness.recheck import recheck_v2
from harness.recheck.circuit import _rc_simulate_assembly
from harness.reporting import render_rework_sop_html, render_rework_sop_md
from harness.solver import compute_compat_matrix, evaluate_board_pair_hazard, solve_v2


def _pin(ws, board_id, index, **values):
    board = ws.get_board(board_id)
    conn = board.get_connector("J1")
    pins = list(conn.pins)
    pins[index] = replace(pins[index], electrical=replace(pins[index].electrical, **values))
    board = replace(board, connectors=(replace(conn, pins=tuple(pins)),))
    return replace(ws, boards=tuple(board if b.board_id == board_id else b for b in ws.boards))


def _missing_rating(ws, index, explicit_null=False):
    raw = ws.inventory[0].to_dict()
    wire = raw["conductors"][index]
    if explicit_null:
        wire["rated_current_ma"] = None
    else:
        del wire["rated_current_ma"]
    return replace(ws, inventory=(parse_harness_topology(raw, "test"),))


class UnverifiedSpecsTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case01_reuse.json")
        self.loaded = _pin(_pin(self.ws, "mainA", 0, current_ma=1000), "subB0", 0, current_ma=800)

    def pending(self, ws, code, order=None):
        order = order or self.order
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "NEEDS_CONFIRMATION")
        self.assertIn(code, {i.code for i in result.issues})
        self.assertIsNone(result.unsat_certificate)
        self.assertIsNone(result.primary_solution)
        self.assertFalse(result.optimality_proven)
        proof = recheck_v2(ws, order, None, result)
        self.assertTrue(proof.passed)
        self.assertIsNone(proof.infeasibility_verified)
        return result

    def pair(self, ws, code):
        stock = ws.inventory[0]
        hazard = evaluate_board_pair_hazard(ws, "mainA", "subB0", stock)
        conn = ws.get_board("subB0").get_connector("J1")
        _, findings = _rc_simulate_assembly(ws, "mainA", "J1", "A", {"B": conn}, stock)
        for group in (hazard.findings, findings):
            self.assertIn(code, {f.code for f in group})

    def test_unknown_header_housing_and_both(self):
        for bid, index in (("mainA", 0), ("subB0", 1)):
            for header, housing in ((True, False), (True, True), (False, True)):
                with self.subTest(board=bid, header=header, housing=housing):
                    ws, stock = self.ws, self.ws.inventory[0]
                    if header:
                        board = ws.get_board(bid)
                        unknown = replace(board, connectors=(replace(board.connectors[0], part_number="UNLISTED"),))
                        ws = replace(ws, boards=tuple(unknown if b == board else b for b in ws.boards))
                    if housing:
                        ends = list(stock.ends)
                        ends[index] = replace(ends[index], housing_part="UNLISTED", keying_code="")
                        ws = replace(ws, inventory=(replace(stock, ends=tuple(ends)),))
                    for code, missing in (("UNKNOWN_HEADER", header), ("UNKNOWN_HOUSING", housing)):
                        if missing:
                            self.pending(ws, code)
                            self.pair(ws, code)
                    cells = compute_compat_matrix(ws, target_boards=["subB0"], harnesses=["H01"])
                    self.assertEqual(cells[0].verdict, "NEEDS_CONFIRMATION")

    def test_omitted_and_null_ratings_stay_unknown_on_supply_and_return(self):
        for idx in (0, 3):
            for explicit_null in (False, True):
                with self.subTest(idx=idx, null=explicit_null):
                    ws = _missing_rating(self.loaded, idx, explicit_null)
                    self.pending(ws, "WIRE_RATING_UNKNOWN")
                    self.pair(ws, "WIRE_RATING_UNKNOWN")
                    self.assertIsNone(ws.inventory[0].conductors[idx].rated_current_ma)
                    again = parse_harness_topology(ws.inventory[0].to_dict(), "round-trip")
                    self.assertEqual(again, ws.inventory[0])
                    for movable in ({"A", "B"}, {"B"}):
                        self.pending(ws, "WIRE_RATING_UNKNOWN", replace(self.order, movable_ends=frozenset(movable)))

    def test_known_limits_on_both_connectors_and_cavities(self):
        for part in self.ws.connectors:
            for idx, code in ((0, "CURRENT_CAPACITY_EXCEEDED"), (3, "RETURN_CAPACITY_EXCEEDED"),
                              (None, "CURRENT_CAPACITY_EXCEEDED")):
                with self.subTest(part=part.part_number, cavity=idx):
                    if idx is None:
                        changed = replace(part, rated_current_ma=100)
                    else:
                        cavities = list(part.cavities)
                        cavities[idx] = replace(cavities[idx], rated_current_ma=100)
                        changed = replace(part, cavities=tuple(cavities))
                    ws = replace(self.loaded, connectors=tuple(changed if p == part else p for p in self.ws.connectors))
                    self.pair(ws, code)
                    res = solve_v2(ws, self.order)
                    self.assertEqual(res.verdict, "UNSAT")
                    self.assertTrue(recheck_v2(ws, self.order, None, res).passed)

    def test_custom_catalog_cannot_invent_voltage_or_current_limits(self):
        for part in self.loaded.connectors:
            for field in ("rated_voltage_mv", "rated_current_ma", "cavity"):
                with self.subTest(part=part.part_number, field=field):
                    raw = part.to_dict()
                    if field == "cavity":
                        del raw["cavities"][0]["rated_current_ma"]
                    else:
                        del raw[field]
                    catalog = ConnectorCatalog(list(self.loaded.connectors)).merge_json_dict(
                        {"schema": "connector-catalog/1", "connectors": [raw]})
                    parts = tuple(catalog.lookup(p.part_number) for p in self.loaded.connectors)
                    ws = replace(self.loaded, connectors=parts)
                    self.pending(ws, "CONNECTOR_RATING_UNKNOWN")
                    self.pair(ws, "CONNECTOR_RATING_UNKNOWN")

    def test_native_spec_omitted_limits_do_not_become_verified(self):
        part, housing = self.loaded.connectors
        fields = vars(part).copy()
        for field in ("rated_current_ma", "rated_voltage_mv", "cavity"):
            with self.subTest(field=field):
                values = fields.copy()
                if field == "cavity":
                    cavity = vars(part.cavities[0]).copy()
                    del cavity["rated_current_ma"]
                    values["cavities"] = (CavitySpec(**cavity), *part.cavities[1:])
                else:
                    del values[field]
                ws = replace(self.loaded, connectors=(ConnectorSpec(**values), housing))
                self.pending(ws, "CONNECTOR_RATING_UNKNOWN")

    def test_register_connector_does_not_invent_ratings_on_any_entry_point(self):
        from harness.mcp_tools import dispatch_tool
        from tests.test_u2_diff_epro2 import _run_cli_inproc

        header, housing = self.loaded.connectors
        views = [view.to_dict() for view in header.views]
        for entry in ("python", "cli", "mcp"):
            with self.subTest(entry=entry), TemporaryDirectory() as tmp:
                path = Path(tmp) / "test.json"
                for known in (True, False):
                    args = dict(part_number=header.part_number, series=header.series, gender="header",
                                circuits=4, pitch_um=2500, views=views, mating_parts=[housing.part_number],
                                key_feature="boss_right", out_path=str(path))
                    if known:
                        args.update(rated_voltage_mv=50000, rated_current_ma=1000)
                    if entry == "cli":
                        cmd = ["catalog", "add", "--part", header.part_number, "--series", header.series,
                               "--gender", "header", "--circuits", "4", "--pitch-um", "2500",
                               "--views-json", json.dumps(views), "--mating-part", housing.part_number,
                               "--key-feature", "boss_right", "--out", str(path), "--json"]
                        if known:
                            cmd.extend(["--voltage-mv", "50000", "--current-ma", "1000"])
                        rc, out, err = _run_cli_inproc(cmd)
                        self.assertEqual(rc, 0, err)
                        response = json.loads(out)
                    elif entry == "mcp":
                        response, error = dispatch_tool("register_connector", args)
                        self.assertFalse(error, response)
                    else:
                        response = register_connector_spec(**args)
                    spec = ConnectorCatalog.builtin().merge_json_file(path).lookup(header.part_number)
                    ws = replace(self.loaded, connectors=(spec, housing))
                    if known:
                        self.assertEqual(solve_v2(ws, self.order).verdict, "PASS")
                    else:
                        self.pending(ws, "CONNECTOR_RATING_UNKNOWN")
                        self.assertIsNone(spec.rated_current_ma)
                        self.assertIsNone(spec.rated_voltage_mv)
                        self.assertTrue(all(c.rated_current_ma is None for c in spec.cavities))
                        self.assertIn("额定", " ".join(response["warnings"]))

    def test_custom_cavity_needs_its_own_rating_and_schema_has_no_invented_values(self):
        from harness.mcp_tools import TOOL_DEFINITIONS

        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "register_connector")
        props = tool["inputSchema"]["properties"]
        for field in ("rated_current_ma", "rated_voltage_mv"):
            with self.subTest(field=field):
                self.assertNotIn("default", props[field])
        with TemporaryDirectory() as tmp:
            response = register_connector_spec(
                part_number="DEMO", series="CUSTOM", gender="header", circuits=2,
                pitch_um=2500, rated_current_ma=1000, rated_voltage_mv=50000,
                cavities=[{"cavity_id": "1"}, {"cavity_id": "2", "rated_current_ma": 100}],
                out_path=Path(tmp) / "test.json")
            self.assertEqual([c["rated_current_ma"] for c in response["spec"]["cavities"]], [None, 100])

    def test_missing_signal_wire_rating_does_not_invalidate_a_known_supply(self):
        for idx in (1, 2):
            ws = _missing_rating(self.loaded, idx)
            result = solve_v2(ws, self.order)
            self.assertEqual(result.verdict, "PASS")
            candidate = result.primary_solution.candidate
            self.assertIsNone(candidate.topology.conductors[idx].rated_current_ma)
            with TemporaryDirectory() as temp:
                path = Path(temp) / "candidate.json"
                path.write_bytes(json_bytes(candidate.to_dict()))
                self.assertTrue(recheck_v2(ws, self.order, path, result).passed)

    def test_candidate_cannot_recreate_a_deleted_rating_from_default(self):
        result = solve_v2(self.loaded, self.order)
        data = result.primary_solution.candidate.to_dict()
        del data["topology"]["conductors"][0]["rated_current_ma"]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "candidate.json"
            path.write_bytes(json_bytes(data))
            self.assertFalse(recheck_v2(self.loaded, self.order, path, result, raise_on_fail=False).passed)

    def test_unrated_signal_is_labelled_in_job_sheets(self):
        ws = _missing_rating(self.loaded, 1)
        result = solve_v2(ws, self.order)
        html = render_rework_sop_html(ws, self.order, result)
        md = render_rework_sop_md(ws, self.order, result)
        self.assertIn("<td>待确认</td>", html)
        self.assertIn("AWG | 待确认 |", md)
        self.assertNotIn("None mA", html)

    def test_logic_limit_unknown_is_distinct_from_known_violation_and_known_safe(self):
        ws = _pin(self.ws, "mainA", 1, voltage_nom_mv=5000, voltage_max_mv=5000, max_tolerant_mv=5500)
        for park in (False, True):
            with self.subTest(park=park):
                order = replace(self.order, movable_ends=frozenset({"B"}), allow_park_wire=park)
                def set_limit(limit):
                    return _pin(ws, "subB0", 1, voltage_max_mv=None, max_tolerant_mv=limit)
                low = solve_v2(set_limit(3600), order)
                self.assertEqual(low.verdict, "UNSAT")
                self.assertTrue(recheck_v2(set_limit(3600), order, None, low).passed)
                self.assertEqual(solve_v2(set_limit(5500), order).verdict, "PASS")
                unknown = set_limit(None)
                self.pending(unknown, "LOGIC_TOLERANCE_UNKNOWN", order)
                self.assertFalse(recheck_v2(unknown, order, None, low, raise_on_fail=False).passed)

    def test_crossed_before_state_cannot_hide_missing_tolerance(self):
        ws, order, _ = load_eda_case("cases/case02_repin.json")
        ws = _pin(ws, "mainA", 1, voltage_nom_mv=5000, voltage_max_mv=5000, max_tolerant_mv=5500)
        ws = _pin(ws, "subB1", 2, voltage_max_mv=None, max_tolerant_mv=None)
        self.pending(ws, "LOGIC_TOLERANCE_UNKNOWN", order)
        solved = solve_v2(_pin(ws, "subB1", 2, max_tolerant_mv=5500), order)
        self.assertEqual(solved.verdict, "REPIN")

    def test_relabelled_pending_with_matching_digest_and_matrix_cannot_certify_unsat(self):
        w2, o2, _ = load_eda_case("cases/case02_repin.json")
        w2 = _pin(w2, "mainA", 1, voltage_nom_mv=5000, voltage_max_mv=5000, max_tolerant_mv=5500)
        w2 = _pin(w2, "subB1", 2, voltage_max_mv=None, max_tolerant_mv=None)
        for ws, order in ((_missing_rating(self.loaded, 0), self.order),
                          (_missing_rating(self.loaded, 3), self.order), (w2, o2)):
            with self.subTest(order=order.order_id, missing=[c.conductor_id for c in ws.inventory[0].conductors
                                                            if c.rated_current_ma is None]):
                pending = solve_v2(ws, order)
                self.assertEqual(pending.verdict, "NEEDS_CONFIRMATION")
                cert = UnsatCertificate("SOFT_POLICY", "test", diagnosed_harness_id="H01",
                                       order_sha256=sha256_bytes(json_bytes(order.to_dict())))
                forged = replace(pending, verdict="UNSAT", issues=(), reason="test", unsat_certificate=cert,
                                 matrix=tuple(replace(c, verdict="UNSAT") for c in pending.matrix))
                proof = recheck_v2(ws, order, None, forged, raise_on_fail=False)
                self.assertFalse(proof.passed, proof.detail)
                self.assertIsNone(proof.infeasibility_verified)

    def test_optional_and_other_inventory_do_not_taint_verified_solution(self):
        board = self.loaded.get_board("subB1")
        bad = replace(board, connectors=(replace(board.connectors[0], part_number="UNLISTED"),))
        ws = replace(self.loaded, boards=tuple(bad if b == board else b for b in self.loaded.boards))
        order = replace(self.order, targets=(*self.order.targets, TargetSpec("subB1", requirement="optional")))
        safe = solve_v2(ws, order)
        self.assertEqual(safe.verdict, "PASS")
        self.assertTrue(recheck_v2(ws, order, safe.primary_solution.candidate, safe).passed)
        missing = _missing_rating(ws, 0).inventory[0]
        good = replace(ws.inventory[0], harness_id="KNOWN")
        ws = replace(ws, inventory=(missing, good))
        self.pending(ws, "WIRE_RATING_UNKNOWN")
        pooled = replace(self.order, candidate_harnesses=("H01", "KNOWN"), inventory_mode="auto_select")
        result = solve_v2(ws, pooled)
        self.assertEqual(result.primary_solution.harness_id, "KNOWN")
        self.assertFalse(result.optimality_proven)
        self.assertTrue(recheck_v2(ws, pooled, result.primary_solution.candidate, result).passed)

    def test_y_unknown_wire_does_not_prove_unsat(self):
        ws, order = y_branch_dual_daughter()
        for index in (0, 1):
            with self.subTest(index=index):
                self.pending(_missing_rating(ws, index), "WIRE_RATING_UNKNOWN", order)

    def test_permission_to_add_wire_does_not_supply_a_rating(self):
        empty = replace(self.loaded, inventory=(replace(self.loaded.inventory[0], conductors=()),))
        order = replace(self.order, movable_ends=frozenset({"A", "B"}), allow_add_wire=True)
        for stock, label in ((empty, "empty"), (_missing_rating(self.loaded, 0), "unrated")):
            with self.subTest(stock=label):
                self.pending(stock, "WIRE_RATING_UNKNOWN", order)


if __name__ == "__main__":
    unittest.main()
