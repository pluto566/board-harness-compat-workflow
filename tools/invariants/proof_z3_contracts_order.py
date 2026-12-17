"""Z3 SMT formal proofs for role inheritance, continuity receipts, tagged-union locks, and interval partitions.

Proves INV-29 (formal decision-tree models) and INV-30.
Run via: `uv run --no-project --with z3-solver python tools/invariants/proof_z3_contracts_order.py`
"""

from __future__ import annotations

import json
import sys

import z3

from _helpers import CheckOutcome


def _assert_unsat(solver: z3.Solver, label: str) -> None:
    res = solver.check()
    if res != z3.unsat:
        raise AssertionError(f"Z3 proof failed for {label}: got {res}, model={solver.model() if res == z3.sat else None}")


def prove_inv29_role_inheritance_and_continuity() -> CheckOutcome:
    """INV-29: Formal SMT proof of role-inheritance promotion safety and continuity state machine.

    Matches `harness/evidence/role_inherit.py:106-207` and `harness/evidence/continuity.py:218-243`.
    """
    # Part 1: Role inheritance guard (`role_inherit.py:106-207`)
    # Any row that is NOT already CONFIRMED becomes CONFIRMED after apply_role_inheritance
    # ONLY IF all 7 strict invariants hold simultaneously.
    s = z3.Solver()
    row_already_conf, row_auto_safe = z3.Bools("row_already_conf row_auto_safe")
    cand_exists, cand_has_opt = z3.Bools("cand_exists cand_has_opt")
    prev_is_conf, prev_has_todo = z3.Bools("prev_is_conf prev_has_todo")
    prev_has_proto_role = z3.Bool("prev_has_proto_role")
    net_nonempty, net_eq, net_anon = z3.Bools("net_nonempty net_eq net_anon")
    dev_nonempty, dev_eq, series_eq, attr_eq = z3.Bools("dev_nonempty dev_eq series_eq attr_eq")

    # `_load_previous_confirmed` filter (`role_inherit.py:106-109`):
    cand_loaded = z3.And(cand_exists, prev_is_conf, z3.Not(prev_has_todo), prev_has_proto_role)
    # `AUTO_SAFE` pass-through (`role_inherit.py:179-183`):
    auto_safe_skips = z3.And(row_auto_safe, z3.Or(z3.Not(cand_loaded), z3.Not(cand_has_opt)))
    # `strict_match` (`role_inherit.py:190-197`) + `infer_electrical_attr` guard (`role_inherit.py:201-202`):
    strict_match = z3.And(net_nonempty, net_eq, z3.Not(net_anon), dev_nonempty, dev_eq, series_eq)
    promoted = z3.And(
        z3.Not(row_already_conf),
        z3.Not(auto_safe_skips),
        cand_loaded,
        strict_match,
        attr_eq,
    )
    required_7 = z3.And(
        prev_is_conf,
        z3.Not(prev_has_todo),
        net_nonempty,
        net_eq,
        z3.Not(net_anon),
        dev_nonempty,
        dev_eq,
        series_eq,
        attr_eq,
    )
    s.add(z3.And(promoted, z3.Not(required_7)))
    _assert_unsat(s, "INV-29 role_inherit 7-guard promotion safety")

    # Part 2: Continuity receipt tier machine (`continuity.py:218-243`)
    # Prove: (a) tier == 'measured' => bound & all declared pairs verified & 0 opens & 0 shorts & not prev_short;
    #        (b) prev_failed & prev_short => tier == 'failed' (sticky short-fault safety).
    s2 = z3.Solver()
    bound, declared_nonempty = z3.Bools("bound declared_nonempty")
    verified_cnt, expected_cnt = z3.Ints("verified_cnt expected_cnt")
    has_open, has_short, all_passed_false, digest_mismatch = z3.Bools("has_open has_short all_passed_false digest_mismatch")
    prev_failed, prev_has_open, prev_has_short = z3.Bools("prev_failed prev_has_open prev_has_short")
    s2.add(verified_cnt >= 0, expected_cnt >= 0, verified_cnt <= expected_cnt)
    s2.add(declared_nonempty == (expected_cnt > 0))

    opens_1 = z3.Or(has_open, z3.And(all_passed_false, z3.Not(has_short)), digest_mismatch)
    complete = z3.And(bound, declared_nonempty, verified_cnt == expected_cnt)
    opens_2 = z3.Or(
        opens_1,
        z3.And(prev_failed, z3.Not(complete), prev_has_open),
        z3.And(prev_failed, z3.Not(complete), z3.Not(opens_1), z3.Not(has_short)),
    )
    shorts_2 = z3.Or(has_short, z3.And(prev_failed, prev_has_short))
    is_failed = z3.Or(opens_2, shorts_2)
    is_measured = z3.And(z3.Not(is_failed), complete)

    prop_a = z3.Implies(
        is_measured,
        z3.And(
            bound,
            expected_cnt > 0,
            verified_cnt == expected_cnt,
            z3.Not(has_open),
            z3.Not(has_short),
            z3.Not(all_passed_false),
            z3.Not(digest_mismatch),
            z3.Not(z3.And(prev_failed, prev_has_short)),
        ),
    )
    prop_b = z3.Implies(z3.And(prev_failed, prev_has_short), is_failed)
    s2.add(z3.Not(z3.And(prop_a, prop_b)))
    _assert_unsat(s2, "INV-29 continuity receipt state-machine safety")

    return CheckOutcome(
        "INV-29",
        "PROVED_UNDER_ASSUMPTIONS",
        True,
        "Z3 UNSAT proved role-inheritance 7-guard promotion safety and continuity sticky-short / binding state machine",
        {"verified": ["role_inherit_7_guards", "continuity_measured_iff_bound_complete_clean", "continuity_sticky_short"]},
    )


def prove_inv30_tagged_union_and_interval_partition() -> CheckOutcome:
    """INV-30: LockConstraint tagged-union mutual exclusion and _merge_intervals/_residual_texts partition.

    Matches `harness/contracts/order.py:49-87` and `harness/order_flow/audit.py:114-137`.
    """
    # Part 1: Tagged-union mutual exclusion (`contracts/order.py:58-87`)
    s = z3.Solver()
    kind = z3.Int("kind")  # 0=physical, 1=empty, 2=visual, 3=signal
    has_end, has_cav, has_vis, has_sig, has_net = z3.Bools("has_end has_cav has_vis has_sig has_net")
    valid = z3.And(
        kind >= 0,
        kind <= 3,
        z3.Implies(z3.Or(kind == 0, kind == 1), z3.And(has_end, has_cav, z3.Not(has_vis), z3.Not(has_sig), z3.Not(has_net))),
        z3.Implies(kind == 2, z3.And(has_end, z3.Not(has_cav), z3.Not(has_sig), z3.Not(has_net), has_vis)),
        z3.Implies(kind == 3, z3.And(z3.Or(has_sig, has_net), z3.Not(has_cav), z3.Not(has_vis))),
    )
    # Prove: NO valid LockConstraint ever has (has_cav and has_vis), (has_cav and (has_sig or has_net)),
    # or (has_vis and (has_sig or has_net)), AND every valid LockConstraint activates exactly one payload family.
    f_cav = has_cav
    f_vis = has_vis
    f_sig = z3.Or(has_sig, has_net)
    exactly_one = z3.Sum(z3.If(f_cav, 1, 0), z3.If(f_vis, 1, 0), z3.If(f_sig, 1, 0)) == 1
    s.add(valid, z3.Not(exactly_one))
    _assert_unsat(s, "INV-30 LockConstraint tagged-union mutual exclusion")

    # Part 2: Interval merge & residual partition exactness (`order_flow/audit.py:114-137`)
    # For any N >= 0 and sorted merged disjoint intervals [(s0,e0), (s1,e1), (s2,e2)] inside [0, N]
    # with 0 <= s0 < e0 < s1 < e1 < s2 < e2 <= N, the residuals [0,s0), [e0,s1), [e1,s2), [e2,N)
    # (filtering empty ones) cover every integer index p in [0, N) in EXACTLY ONE interval (either covered or residual),
    # and sum of all lengths == N.
    s2 = z3.Solver()
    n, s0, e0, s1, e1, s2v, e2, p = z3.Ints("N s0 e0 s1 e1 s2 e2 p")
    s2.add(0 <= s0, s0 < e0, e0 < s1, s1 < e1, e1 < s2v, s2v < e2, e2 <= n)
    s2.add(0 <= p, p < n)

    cov_intervals = [(s0, e0), (s1, e1), (s2v, e2)]
    res_intervals = [(z3.IntVal(0), s0), (e0, s1), (e1, s2v), (e2, n)]

    def _in_iv(pt: z3.ArithRef, lo: z3.ArithRef, hi: z3.ArithRef) -> z3.BoolRef:
        return z3.And(lo < hi, lo <= pt, pt < hi)

    cov_hits = z3.Sum(*(z3.If(_in_iv(p, a, b), 1, 0) for a, b in cov_intervals))
    res_hits = z3.Sum(*(z3.If(_in_iv(p, a, b), 1, 0) for a, b in res_intervals))
    total_len = z3.Sum(*(b - a for a, b in cov_intervals)) + z3.Sum(*(b - a for a, b in res_intervals))
    s2.add(z3.Or(cov_hits + res_hits != 1, total_len != n))
    _assert_unsat(s2, "INV-30 covered/residual exact partition")

    # Part 3: Merge step monotonicity & coverage preservation: merging (a,b) and (c,d) with a<=c<=b
    # into (a, max(b,d)) covers the exact same integer points as (a,b) U (c,d).
    s3 = z3.Solver()
    a, b, c, d, q = z3.Ints("a b c d q")
    s3.add(a <= b, c <= d, a <= c, c <= b)
    hi = z3.If(b >= d, b, d)
    in_union = z3.Or(z3.And(a <= q, q < b), z3.And(c <= q, q < d))
    in_merged = z3.And(a <= q, q < hi)
    s3.add(in_union != in_merged)
    _assert_unsat(s3, "INV-30 interval merge exact union preservation")

    return CheckOutcome(
        "INV-30",
        "PROVED",
        True,
        "Z3 UNSAT proved LockConstraint tagged-union exclusivity and covered/residual exact interval partition",
        {"verified": ["tagged_union_exactly_one_family", "interval_merge_exact_union", "covered_residual_partition"]},
    )


def run_all() -> list[CheckOutcome]:
    return [
        prove_inv29_role_inheritance_and_continuity(),
        prove_inv30_tagged_union_and_interval_partition(),
    ]


if __name__ == "__main__":
    outcomes = run_all()
    if "--json" in sys.argv:
        print(json.dumps([o.__dict__ for o in outcomes], ensure_ascii=False))
    else:
        for o in outcomes:
            print(f"[{o.inv_id}] {o.kind}: {'PASS' if o.ok else 'FAIL'} - {o.summary}")
