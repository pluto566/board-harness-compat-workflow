"""Reproducible A/B performance benchmark with semantic digest verification.

Usage:
  python -B tools/bench_perf.py --repo D:\\嘉立创-exp-20261217-base --json base.json
  python -B tools/bench_perf.py --repo D:\\嘉立创-exp-20261217-perf --json perf.json
  python -B tools/bench_perf.py --compare base.json perf.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable


def _digest(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _measure(fn: Callable[[], Any], *, warmup: int = 1, iters: int = 5) -> dict[str, Any]:
    out = None
    for _ in range(warmup):
        out = fn()
    times_ms: list[float] = []
    for _ in range(iters):
        t0 = time.perf_counter()
        out = fn()
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    return {
        "median_ms": round(statistics.median(times_ms), 4),
        "min_ms": round(min(times_ms), 4),
        "max_ms": round(max(times_ms), 4),
        "iters": iters,
        "digest": out if isinstance(out, str) else _digest(out),
    }


def _build_matching_edges(n: int) -> list[tuple[int, int, int]]:
    rng = random.Random(1000 + n)
    perm = list(range(n))
    rng.shuffle(perm)
    edges: list[tuple[int, int, int]] = []
    gnd_r, pwr_r = [perm[i] for i in range(16)], [perm[i] for i in range(16, 24)]
    for u in range(n):
        if u < 16:
            edges.extend((u, v, 0 if u == v else 10) for v in gnd_r)
        elif u < 24:
            edges.extend((u, v, 0 if u == v else 25) for v in pwr_r)
        else:
            target = perm[u]
            edges.append((u, target, 0 if u == target else 1))
            for extra in (perm[(u + 1) % n], perm[(u + 2) % n]):
                edges.append((u, extra, 0 if u == extra else 3))
    return edges


def _build_murty_edges_64() -> list[tuple[int, int, int]]:
    edges: list[tuple[int, int, int]] = []
    for u in range(64):
        if u < 6:
            edges.extend((u, v, 0 if u == v else 1) for v in range(6))
        else:
            edges.append((u, u, 0))
            if u < 14:
                edges.append((u, 6 + ((u - 5) % 8), 2))
    return edges


def _build_mcmf_64() -> tuple[int, list[tuple[int, int, int, int]], list[int], int, int]:
    num_w, num_g = 64, 16
    src, w_off = 0, 1
    g_off = w_off + num_w
    snk = g_off + num_g
    edges: list[tuple[int, int, int, int]] = []
    lbs: list[int] = []
    for i in range(num_w):
        edges.append((src, w_off + i, 1, 0))
        lbs.append(1)
        g0 = i % num_g
        edges.append((w_off + i, g_off + g0, 1, 0))
        lbs.append(0)
        for dg in (1, 2, 3):
            edges.append((w_off + i, g_off + ((g0 + dg) % num_g), 1, 100 * dg + (i % 7)))
            lbs.append(0)
    for g in range(num_g):
        edges.append((g_off + g, snk, 6, 0))
        lbs.append(3)
    return snk + 1, edges, lbs, src, snk


def _build_set_cover_hard() -> tuple[int, list[tuple[tuple[int, ...], int]]]:
    rng = random.Random(20261217)
    u = 32
    return u, [(tuple(sorted(rng.sample(range(u), rng.randint(4, 9)))), rng.randint(80, 220)) for _ in range(48)]


def _build_hd64_case(C: Any) -> tuple[Any, Any]:
    cavs = tuple(C.CavitySpec(str(i), str(i), 1, i, (i - 1) * 2540, 0, 3000, 18, 30, 1) for i in range(1, 65))
    key = C.KeyingSpec("IDC-64", "notch_top", True, True, False, ("IDC",))
    hdr = C.ConnectorSpec("H64-HDR", "Gen", "IDC", "header", "tht_vertical", 2540, 1, 64, cavs, key, ("H64-HSG",), rated_voltage_mv=250000, rated_current_ma=3000)
    hsg = C.ConnectorSpec("H64-HSG", "Gen", "IDC", "housing", "cable_free", 2540, 1, 64, cavs, key, ("H64-HDR",), rated_voltage_mv=250000, rated_current_ma=3000)
    pwr_s = C.ElectricalAttr("PWR_5V", "PWR", "source", 5000, 4800, 5200, 5500, 6000, signal_name="5V")
    pwr_k = C.ElectricalAttr("PWR_5V", "PWR", "sink", 5000, 4700, 5300, 5500, 2000, signal_name="5V")
    gnd = C.ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
    hpins, tpins, conds = [], [], []
    for i in range(1, 65):
        c = str(i)
        if i <= 4:
            hpins.append(C.BoardPinV2("H64", "J1", c, c, "5V", pwr_s))
            tpins.append(C.BoardPinV2("T64", "J1", c, c, "5V", pwr_k))
        elif i <= 12:
            hpins.append(C.BoardPinV2("H64", "J1", c, c, "GND", gnd))
            tpins.append(C.BoardPinV2("T64", "J1", c, c, "GND", gnd))
        else:
            ti = i + 1 if (i % 2 == 1 and 45 <= i < 64) else (i - 1 if (i % 2 == 0 and i >= 45) else i)
            eo = C.ElectricalAttr(f"G{i}", "GPIO", "out", 3300, 0, 3300, 3600, signal_name=f"S{i}", direction="out")
            ei = C.ElectricalAttr(f"G{ti}", "GPIO", "in", 3300, 0, 3300, 3600, signal_name=f"S{ti}", direction="in")
            hpins.append(C.BoardPinV2("H64", "J1", c, c, f"S{i}", eo))
            tpins.append(C.BoardPinV2("T64", "J1", c, c, f"S{ti}", ei))
        conds.append(C.ConductorV2(f"W{i:02d}", (C.TerminalRef("A", c, "J1"), C.TerminalRef("B", c, "J1")), rated_current_ma=3000))
    hb = C.BoardArtifactV2("art-h64", "H64", "f", "r1", "host", "synth", "synthetic_benchmark",
                           (C.BoardConnectorV2("H64", "J1", "H64-HDR", "H64-HDR", tuple(hpins)),))
    tb = C.BoardArtifactV2("art-t64", "T64", "f", "r1", "daughter", "synth", "synthetic_benchmark",
                           (C.BoardConnectorV2("T64", "J1", "H64-HDR", "H64-HDR", tuple(tpins)),))
    st = C.HarnessTopologyV2("HAR64", (C.HarnessEndV2("A", "H64-HSG", "IDC-64", "H64", "J1", 64),
                                       C.HarnessEndV2("B", "H64-HSG", "IDC-64", "T64", "J1", 64)), tuple(conds))
    ws = C.WorkspaceEvidenceV2("snap-hd64", "synth", (hb, tb), (hdr, hsg), (st,), frozenset({"PWR", "GND"}), evidence_tier="synthetic_benchmark")
    order = C.WorkOrderV2("ord-hd64", "H64", (C.TargetSpec("T64", "J1", "B"),),
                          candidate_harnesses=("HAR64",), movable_ends=frozenset({"B"}), protected_signals=frozenset({"PWR", "GND"}))
    return ws, order


def _build_l3_twisted_case(C: Any, n_pins: int = 8) -> tuple[Any, Any]:
    cavs = tuple(C.CavitySpec(str(i), str(i), 1, i, (i - 1) * 2500, 0, 3000, 18, 30, 1) for i in range(1, n_pins + 1))
    key = C.KeyingSpec(f"XH-{n_pins}", "slot_top", True, True, False, ("XH",))
    hdr = C.ConnectorSpec(f"XH{n_pins}-H", "Gen", "XH", "header", "tht_vertical", 2500, 1, n_pins, cavs, key, (f"XH{n_pins}-P",), rated_voltage_mv=250000, rated_current_ma=3000)
    hsg = C.ConnectorSpec(f"XH{n_pins}-P", "Gen", "XH", "housing", "cable_free", 2500, 1, n_pins, cavs, key, (f"XH{n_pins}-H",), rated_voltage_mv=250000, rated_current_ma=3000)
    pwr_s = C.ElectricalAttr("PWR_3V3", "PWR", "source", 3300, 3200, 3400, 3600, 2000, signal_name="PWR")
    pwr_k = C.ElectricalAttr("PWR_3V3", "PWR", "sink", 3300, 3100, 3500, 3600, 500, signal_name="PWR")
    gnd = C.ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, signal_name="GND")
    can_h = C.ElectricalAttr("CAN0", "CAN", "can_h", 5000, 0, 5000, 12000, isolation_domain="ISO_CAN", diff_pair_id="CAN0_DIFF", signal_name="CAN_H")
    can_l = C.ElectricalAttr("CAN0", "CAN", "can_l", 5000, 0, 5000, 12000, isolation_domain="ISO_CAN", diff_pair_id="CAN0_DIFF", signal_name="CAN_L")
    hpins = [C.BoardPinV2("H", "J1", "1", "1", "3V3", pwr_s), C.BoardPinV2("H", "J1", "2", "2", "GND", gnd)]
    tpins = [C.BoardPinV2("T", "J1", "1", "1", "3V3", pwr_k), C.BoardPinV2("T", "J1", "2", "2", "GND", gnd)]
    for i in range(3, n_pins + 1):
        c = str(i)
        if i == 5:
            hpins.append(C.BoardPinV2("H", "J1", c, c, "CAN_H", can_h))
            tpins.append(C.BoardPinV2("T", "J1", c, c, "CAN_H", can_h))
        elif i == 6:
            hpins.append(C.BoardPinV2("H", "J1", c, c, "CAN_L", can_l))
            tpins.append(C.BoardPinV2("T", "J1", c, c, "CAN_L", can_l))
        else:
            eo = C.ElectricalAttr(f"G{i}", "GPIO", "out", 3300, 0, 3300, 3600, signal_name=f"G{i}", direction="out")
            ei = C.ElectricalAttr(f"G{i}", "GPIO", "in", 3300, 0, 3300, 3600, signal_name=f"G{i}", direction="in")
            hpins.append(C.BoardPinV2("H", "J1", c, c, f"G{i}", eo))
            tpins.append(C.BoardPinV2("T", "J1", c, c, f"G{i}", ei))
    tp_map, wts = {3: "TP_CHEAP", 4: "TP_CHEAP", 7: "TP_EXP", 8: "TP_EXP"}, {3: 50, 4: 50, 7: 300, 8: 300}
    conds = tuple(
        C.ConductorV2(f"W{i:02d}", (C.TerminalRef("A", str(i), "J1"), C.TerminalRef("B", str(i), "J1")),
                      rated_current_ma=3000, twisted_pair_group=tp_map.get(i), repin_cost_weight=wts.get(i, 100))
        for i in range(1, n_pins + 1)
    )
    st = C.HarnessTopologyV2("HM", (C.HarnessEndV2("A", f"XH{n_pins}-P", f"XH-{n_pins}", "H", "J1", n_pins),
                                    C.HarnessEndV2("B", f"XH{n_pins}-P", f"XH-{n_pins}", "T", "J1", n_pins)), conds)
    ws = C.WorkspaceEvidenceV2(
        f"snap-l3-{n_pins}", "synth",
        (C.BoardArtifactV2("ah", "H", "f", "r1", "host", "s", "synthetic_benchmark", (C.BoardConnectorV2("H", "J1", f"XH{n_pins}-H", f"XH{n_pins}-H", tuple(hpins)),)),
         C.BoardArtifactV2("at", "T", "f", "r1", "daughter", "s", "synthetic_benchmark", (C.BoardConnectorV2("T", "J1", f"XH{n_pins}-H", f"XH{n_pins}-H", tuple(tpins)),))),
        (hdr, hsg), (st,), frozenset({"PWR", "GND"}), evidence_tier="synthetic_benchmark",
    )
    order = C.WorkOrderV2(f"ord-l3-{n_pins}", "H", (C.TargetSpec("T", "J1", "B"),),
                          candidate_harnesses=("HM",), movable_ends=frozenset({"A", "B"}),
                          protected_signals=frozenset({"PWR", "GND"}), cost_model=C.CostModel(objective="min_cost"))
    return ws, order


def _build_large_kicad_sexpr(n_comps: int = 200) -> str:
    parts = ['(export (version "E") (components']
    for i in range(n_comps):
        parts.append(f' (comp (ref "U{i}") (value "IC_{i}") (footprint "Pkg:SOIC-8") (property (name "MPN") (value "MPN_{i}")))')
    parts.append(") (nets")
    for i in range(n_comps):
        parts.append(f' (net (code "{i + 1}") (name "/NET_{i}") (node (ref "U{i}") (pin "1") (pinfunction "IN") (pintype "input")) (node (ref "U{(i + 1) % n_comps}") (pin "2") (pinfunction "OUT") (pintype "output")))')
    parts.append("))")
    return "\n".join(parts)


def _solve_summary(res: Any) -> dict[str, Any]:
    prim = res.primary_solution
    return {
        "verdict": res.verdict, "level": res.solver_level, "opt": res.optimality_proven,
        "budget": res.budget_exhausted, "hid": prim.harness_id if prim else None,
        "moves": prim.moved_terminals if prim else None, "cost": prim.total_cost if prim else None,
        "stage": res.unsat_certificate.stage if res.unsat_certificate else None, "matrix_len": len(res.matrix),
    }


def _recheck_summary(proof: Any) -> dict[str, Any]:
    return {
        "passed": proof.passed, "verdict": proof.verdict, "dual": proof.dual_verified,
        "hall": proof.hall_verified, "infeas": proof.infeasibility_verified,
        "scope": proof.proof_scope, "moves": proof.moves_verified, "cost": proof.cost_verified,
    }


def run_benchmarks(repo_root: Path, iters: int, cli_iters: int) -> dict[str, Any]:
    repo = repo_root.resolve()
    os.chdir(repo)
    sys.path.insert(0, str(repo))

    import harness.contracts as contracts
    from cases.benchmarks import load_scenario
    from cases.benchmarks.verified_eda import load_eda_case, load_eda_workspace
    from harness.adapters.kicad import parse_sexpr
    from harness.catalog.registry import ConnectorCatalog
    from harness.evidence.workspace import load_workspace_manifest
    from harness.io_utils import strict_json_object
    from harness.recheck import recheck_v2
    from harness.reporting import export_review_bundle
    from harness.solver import exact_set_cover, min_cost_bipartite_matching, min_cost_max_flow, murty_top_k_matching, solve_v2
    from harness.solver.matrix import compute_compat_matrix, solve_fleet_cover

    results: dict[str, dict[str, Any]] = {}

    # 1. Graph primitives
    e64, e256, em64 = _build_matching_edges(64), _build_matching_edges(256), _build_murty_edges_64()
    mn, me, mlb, ms, mt = _build_mcmf_64()
    sc_u, sc_sub = _build_set_cover_hard()
    results["graph_matching_64pin"] = _measure(lambda: (r := min_cost_bipartite_matching(64, 64, e64, canonical_lex=True)) and (r.total_cost, r.assignment), iters=iters)
    results["graph_matching_256pin"] = _measure(lambda: (r := min_cost_bipartite_matching(256, 256, e256, canonical_lex=True)) and (r.total_cost, r.assignment), iters=iters)
    results["graph_murty_top10_64pin"] = _measure(lambda: [(r.total_cost, r.assignment) for r in murty_top_k_matching(64, 64, em64, 10)], iters=iters)
    results["graph_mcmf_dual_64pin"] = _measure(lambda: (r := min_cost_max_flow(mn, me, ms, mt, lower_bounds=mlb)) and (r.feasible, r.flow_value, r.total_cost), iters=iters)
    results["graph_set_cover_32x48"] = _measure(lambda: (r := exact_set_cover(sc_u, sc_sub)) and (r.feasible, r.total_cost, r.selected_indices), iters=iters)

    # 2. Loaders, Catalog, JSON, KiCad
    results["catalog_builtin_digest"] = _measure(lambda: ConnectorCatalog.builtin().digest(), iters=iters)
    ct_export = (repo / "evidence/boards/cybertrack_a1_a4/A4/export/export.json").read_bytes()
    results["strict_json_cybertrack"] = _measure(lambda: len(strict_json_object(ct_export, "export.json").get("schComponents", [])), iters=iters)
    results["load_eda_workspace"] = _measure(lambda: load_eda_workspace().snapshot_id, iters=iters)
    ct_ws_path = repo / "evidence/boards/cybertrack_a1_a4/workspace.json"
    results["load_cybertrack_real"] = _measure(lambda: load_workspace_manifest(ct_ws_path).workspace.snapshot_id, iters=max(3, iters // 2))
    kicad_text = _build_large_kicad_sexpr(200)
    results["kicad_sexpr_200comp"] = _measure(lambda: len(parse_sexpr(kicad_text, "bench.kicad_net")[0]), iters=iters)

    # 3. Solver & Recheck benchmarks
    eda_ws = load_eda_workspace()
    cases_map: dict[str, tuple[Any, Any]] = {}
    for cname in ("case01_reuse", "case02_repin", "case03_unsat"):
        w, o, _ = load_eda_case(f"cases/{cname}.json", eda_ws)
        cases_map[cname] = (w, o)
    for sname in ("industrial_16pin_mixed", "y_branch_dual_daughter", "both_end_weighted_repin", "high_density_40pin_benchmark", "fleet_set_cover_matrix"):
        cases_map[sname] = load_scenario(sname)
    cases_map["hd_64pin"] = _build_hd64_case(contracts)
    cases_map["l3_twisted_8pin"] = _build_l3_twisted_case(contracts, 8)
    cases_map["l3_twisted_10pin"] = _build_l3_twisted_case(contracts, 10)
    ws_y, ord_y = cases_map["y_branch_dual_daughter"]
    cases_map["y_branch_unsat_fixed"] = (ws_y, replace(ord_y, movable_ends=frozenset(), allow_park_wire=True))
    cases_map["y_branch_witness_search"] = (
        ws_y,
        replace(ord_y, movable_ends=frozenset({"A", "B", "C"}), max_moved=1),
    )

    solved_map: dict[str, Any] = {}
    for key, (w, o) in cases_map.items():
        results[f"solve_{key}"] = _measure(lambda w=w, o=o: _solve_summary(solve_v2(w, o)), iters=iters)
        solved_map[key] = solve_v2(w, o)

    for key in ("case02_repin", "case03_unsat", "industrial_16pin_mixed", "y_branch_dual_daughter", "high_density_40pin_benchmark", "hd_64pin"):
        w, o = cases_map[key]
        res = solved_map[key]
        cand = res.primary_solution.candidate if res.primary_solution else None
        results[f"recheck_{key}"] = _measure(lambda w=w, o=o, c=cand, r=res: _recheck_summary(recheck_v2(w, o, c, r)), iters=iters)

    ws_c2, ord_c2 = cases_map["case02_repin"]
    ord_soft_unsat = replace(ord_c2, max_moved=1)
    res_soft = solve_v2(ws_c2, ord_soft_unsat)
    results["recheck_unsat_soft_4pin"] = _measure(lambda: _recheck_summary(recheck_v2(ws_c2, ord_soft_unsat, None, res_soft)), iters=iters)

    # 4. Matrix & Fleet Cover
    ws_fl, ord_fl = cases_map["fleet_set_cover_matrix"]
    fl_pairs = [(ord_fl.host_board_id, t.board_id) for t in ord_fl.targets]
    results["solve_fleet_cover"] = _measure(lambda: (r := solve_fleet_cover(ws_fl, fl_pairs)) and (r.feasible, r.total_cost, r.selected_harnesses), iters=iters)
    ct_ws = load_workspace_manifest(ct_ws_path).workspace
    results["matrix_cybertrack_16cell"] = _measure(
        lambda: [(c.host_board_id, c.target_board_id, c.verdict) for c in compute_compat_matrix(ct_ws, host_connector_ref="J1", target_connector_ref="J8")],
        iters=iters,
    )

    # 5. End-to-End: 256 exhaustive EDA combos + report bundle
    base_stock = eda_ws.get_harness("H01")

    def _run_256_eda() -> str:
        verdicts: list[str] = []
        n = 0
        for before, mask, move_b, targets in itertools.product(
            itertools.permutations((1, 2, 3, 4)), range(16), (False, True), (("subB0",), ("subB1",), ("subB0", "subB1"))
        ):
            locked_b = frozenset(i for i in (1, 2, 3, 4) if mask & (1 << (i - 1)))
            conds = tuple(contracts.ConductorV2(f"H-W{a}", (contracts.TerminalRef("A", str(a), "J1"), contracts.TerminalRef("B", str(b), "J1"))) for a, b in enumerate(before, 1))
            ws_h = replace(eda_ws, inventory=(replace(base_stock, harness_id="H_EXH", conductors=conds),))
            locks = (contracts.LockConstraint("physical", end_id="B", cavities=tuple(str(c) for c in sorted(locked_b))),) if locked_b else ()
            ord_h = contracts.WorkOrderV2(f"exh-{n}", "mainA", tuple(contracts.TargetSpec(b, "J1", "B") for b in targets),
                                          inventory_mode="specific", candidate_harnesses=("H_EXH",),
                                          movable_ends=frozenset({"B"}) if move_b else frozenset(), locks=locks, protected_signals=frozenset())
            r = solve_v2(ws_h, ord_h)
            p = recheck_v2(ws_h, ord_h, r.primary_solution.candidate if r.primary_solution else None, r)
            assert p.passed
            verdicts.append(f"{r.verdict}:{p.proof_scope}")
            n += 1
            if n >= 256:
                break
        return _digest(verdicts)

    results["e2e_exhaustive_256_eda"] = _measure(_run_256_eda, warmup=0, iters=max(2, iters // 2))

    ws40, ord40 = cases_map["high_density_40pin_benchmark"]

    def _run_report_hd40() -> str:
        r = solve_v2(ws40, ord40)
        p = recheck_v2(ws40, ord40, r.primary_solution.candidate if r.primary_solution else None, r)
        with tempfile.TemporaryDirectory() as tmp:
            return str(export_review_bundle(Path(tmp) / "bundle", ws40, ord40, r, p)["bundle_id"])

    results["e2e_report_bundle_hd40"] = _measure(_run_report_hd40, warmup=1, iters=max(3, iters // 2))

    # 6. CLI subprocess timings (isolated temp PYTHONPYCACHEPREFIX: warm-pyc, zero writes to repo)
    py = sys.executable
    with tempfile.TemporaryDirectory(prefix="bench-pycache-") as pyc_dir:
        cli_env = {**os.environ, "PYTHONPYCACHEPREFIX": pyc_dir}
        for label, cmd in (
            ("cli_help_subproc", [py, "-m", "harness", "--help"]),
            ("cli_review_case02_subproc", [py, "-m", "harness", "review", "--case", "cases/case02_repin.json", "--json"]),
            ("cli_benchmark_subproc", [py, "-m", "harness", "benchmark", "--json"]),
            ("cli_mcp_doctor_subproc", [py, "-m", "harness", "mcp-doctor", "--json"]),
        ):
            def _run_cli(c: list[str] = cmd, env: dict[str, str] = cli_env) -> str:
                cp = subprocess.run(c, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
                if "--json" in c:
                    doc = json.loads(cp.stdout)
                    if "elapsed_ms" in doc:
                        doc = {k: v for k, v in doc.items() if k != "elapsed_ms"}
                    if "results" in doc:
                        doc = {
                            "all_passed": doc.get("all_passed"),
                            "results": [(e["name"], e["verdict"], e["recheck_passed"], e["moved_terminals"], e["total_cost"]) for e in doc["results"]],
                        }
                    return _digest(doc)
                return str(cp.returncode)

            results[label] = _measure(_run_cli, warmup=1, iters=cli_iters)

    return {"repo": str(repo), "python": sys.version.split()[0], "benchmarks": results}


def _compare(base_path: Path, cand_path: Path) -> int:
    base, cand = json.loads(base_path.read_text(encoding="utf-8")), json.loads(cand_path.read_text(encoding="utf-8"))
    b_map, c_map = base["benchmarks"], cand["benchmarks"]
    print(f"{'Benchmark':<32} {'Base ms':>10} {'Perf ms':>10} {'Speedup':>9} {'Equiv':>7}")
    print("-" * 74)
    mismatches = 0
    for name in b_map:
        if name not in c_map:
            continue
        bm, cm = b_map[name]["median_ms"], c_map[name]["median_ms"]
        sp = bm / cm if cm > 0 else float("inf")
        eq = b_map[name]["digest"] == c_map[name]["digest"]
        mismatches += int(not eq)
        print(f"{name:<32} {bm:10.3f} {cm:10.3f} {sp:8.2f}x {'OK' if eq else 'DIFF!':>7}")
    print("-" * 74)
    print(f"Digest mismatches: {mismatches}")
    return 1 if mismatches else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproducible A/B performance benchmark for harness V2")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--iters", type=int, default=5)
    ap.add_argument("--cli-iters", type=int, default=3)
    ap.add_argument("--json", dest="json_out", default=None)
    ap.add_argument("--compare", nargs=2, metavar=("BASE_JSON", "PERF_JSON"), default=None)
    args = ap.parse_args()
    if args.compare:
        return _compare(Path(args.compare[0]), Path(args.compare[1]))
    report = run_benchmarks(Path(args.repo), args.iters, args.cli_iters)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for name, rec in report["benchmarks"].items():
        print(f"{name:<32} median={rec['median_ms']:9.3f}ms  min={rec['min_ms']:9.3f}ms  digest={rec['digest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
