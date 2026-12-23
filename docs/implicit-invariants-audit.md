# Implicit Invariants Audit (Track 4)

Original audit on `exp/20261217-invariants` (base `origin/main` 15806bc). Scope: implicit invariants of the deterministic core under `harness/`, checked by scripts in `tools/invariants/`. The original audit left production code unchanged. The integration branch now checks the fixes below.

## Methodology

Each invariant `INV-NN` is checked by one or more of:

- **SMT proof (z3)**: `proof_z3_graph.py`, `proof_z3_electrical_geo.py`, `proof_z3_contracts_order.py`. Proves the algebraic or logical statement, not the production code line by line.
- **Exhaustive oracle**: `proof_exact_algos.py` compares production algorithms with brute force over all small instances (bounded by instance size).
- **Runtime parity / AST checks**: `proof_catalog_evidence.py` runs production functions against the formal model.

Classification:

- **Proved**: SMT proof with no counterexample for the stated formula.
- **Bounded**: exhaustive over a finite domain only (not a proof for all sizes).
- **Conditional**: holds under a stated assumption (e.g. antitone consistency, unkeyed views refused).
- **Refuted**: a verified counterexample exists (see Historical findings).

## Proven invariants (SMT, `proof_z3_*.py`)

| ID | Statement | Proof function |
|---|---|---|
| INV-01 | Bipartite strong duality, complementary slackness, Johnson dual update invariance | `prove_inv01_bipartite_duality_and_johnson` |
| INV-04 | SSP potential update invariance (`mcmf.py:103-105`), no-negative-cycle optimality | `prove_inv04_mcmf_potentials_and_twophase` |
| INV-05 | Set-cover dominance reductions, composite weights, admissible lower bounds | `prove_inv05_set_cover_reductions_and_bounds` |
| INV-07 | `move_cost` parity, non-negativity, zero-iff, identity, monotonicity | `prove_inv07_move_cost_algebra` |
| INV-08 | L1/L2 `min_moves` BIG penalty strictly dominates weighted costs | `prove_inv08_lexicographic_big_dominance` |
| INV-09 | D4 group axioms, L2 isometry, bijection, KiCad B.Cu equivalence | `prove_inv09_rigid_body_d4_and_kicad` |
| INV-22 | PWR voltage-window inclusion monotonicity, `check_voltage_tolerance` sign/magnitude | `prove_inv22_electrical_voltage_algebra` |
| INV-29 | Role-inheritance promotion safety and continuity state machine | `prove_inv29_role_inheritance_and_continuity` |
| INV-30 | LockConstraint tagged-union exclusion; `_merge_intervals`/`_residual_texts` partition | `prove_inv30_tagged_union_and_interval_partition` |

## Lemmas proved (supporting)

| ID | Lemma | Function |
|---|---|---|
| INV-02 | Hall witness |N(S)|<|S| implies no injective matching | `prove_inv02_hall_witness_soundness` |
| INV-03 | Matching on tight edges with v==0 unmatched slots is optimal | `prove_inv03_tight_subgraph_lemma` |
| INV-06 | QuickXplain split preserves MUS invariants under antitone consistency | `prove_inv06_quickxplain_split_lemma` |
| INV-10 | Exact 180-degree symmetric integer set: 2*sum(x) divisible (centroid lemma) | `prove_inv10_centroid_symmetry_lemma` |

## Bounded invariants (exhaustive, `proof_exact_algos.py`)

| ID | Check | Function |
|---|---|---|
| INV-01/02/03 | Matching and Murty ranking vs brute force on all small graphs | `verify_matching_and_murty_exhaustive` |
| INV-04 | `min_cost_max_flow` (lower bounds, negative costs) vs brute force | `verify_mcmf_exhaustive` |
| INV-05 | `exact_set_cover` vs 2^m brute force | `verify_set_cover_exhaustive` |
| INV-06 | `quickxplain` on all 168 monotone Boolean functions, n=4 | `verify_quickxplain_all_monotone_n4` |

Bound: results cover only the enumerated sizes; they are not proofs for larger instances.

## Conditional / runtime-parity invariants (`proof_catalog_evidence.py`)

These rely on running production code, so they hold for the tested code and inputs only.

| ID | Condition | Function |
|---|---|---|
| INV-07, INV-09 | Runtime parity of `move_cost` and D4 transforms with the SMT model | `verify_inv07_and_inv09_runtime` |
| INV-10 | Built-in views exhaustively checked; unkeyed views must be refused | `verify_inv10_builtin_views_exhaustive` |
| INV-22 | Solver and recheck agree on S0 core isolation and PWR window | `verify_inv22_electrical_core_parity` |
| INV-27 | AST isolation holds for the current source; 21/21 single-field PASS/REPIN tamper mutations rejected | `verify_inv27_isolation_and_tamper_resistance` |
| INV-29, INV-30 | role_inherit, continuity, CAS, strict JSON, ReadOnceStore at runtime | `verify_inv29_and_inv30_runtime` |
| INV-06 | SMT lemma requires antitone consistency | `prove_inv06_quickxplain_split_lemma` |

## Fixed regressions on `exp/swarm-20261217`

The 11 historical counterexamples now run as positive checks in `df3a566`.
Their original inputs and the baseline analysis below remain available for review.
A passing regression covers the specified examples, without proving the general case.

| Checks | Fix commits | Required outcome |
|---|---|---|
| INV-14 / LIVE-4 | `7f57ac7` | Both permission sets permit host parking. |
| INV-15, LIVE-3 | `d2ce664` | Matrix and proof use eligible stock. MUS witnesses respect host empty locks. |
| INV-16, INV-17 | `7f57ac7` | Order and top-k preserve feasibility. Reuse takes precedence over cheaper wire additions. |
| INV-18 | `7f57ac7`, `d2ce664` | Reject the fixed-host Hall claim when host moves restore feasibility. Inconclusive searches request confirmation. |
| INV-19, INV-20 | `7f57ac7`, `d2ce664` | Search movable Y hosts and stabilize both target and inventory permutations. |
| INV-21 | `8598e0a` | Count the W1/W3 cycle despite a parallel departure from the same cavity. |
| INV-24 / LIVE-1a, LIVE-1b, LIVE-2 | `1c4e6df` | Detect reversed injection and compare negative logic amplitudes independently of pin order. |
| INV-25, LIVE-5 | `3242ebe` | Round decimal volts to nearest mV (ties to even) and exclude anonymous KiCad nets from inheritance. |
| INV-28 | `7f57ac7`, `d2ce664` | Reject empty confirmation issues and the false cost-500 optimum even when additions are allowed. |

The span fallback sorts nonnumeric labels if geometry is unavailable. It does not establish physical distances.
The optimality search can refute claims with stock-only alternatives within its node budget. It does not certify every possible wire addition.

## Historical findings at `15806bc`

The following line numbers and recommendations refer to the original audit.

### Solver & Recheck Counterexamples (`counterexamples_solver.py`)

| ID (CE) | Subsystem | Formal Statement Violated | `harness/` Anchor | Reproducer | Severity | Recommended Fix |
|---|---|---|---|---|---|---|
| **INV-14** (CE-04) | Solver / `park_wire` | Permission monotonicity: enlarging `movable_ends` (`{'A'}` -> `{'A','B'}`) must not turn SAT into UNSAT | `harness/solver/l3_bnb.py:237` (and `harness/recheck/infeasibility.py` 4096 gate) | `ce_inv14_permission_monotonicity_park_wire` | **High** | Ensure expanding `movable_ends` strictly widens feasible action space; do not drop single-end park/move candidates when both ends are movable. |
| **INV-15** (CE-05) | Solver + Recheck / `empty_lock_screen` | UNSAT soundness: `solve_v2` UNSAT on multi-harness after `screen_empty_lock_harnesses` must pass `recheck_v2` | `harness/solver/order_checks.py:72,95,162`; `harness/solver/engine.py`; `harness/recheck/verifier.py` | `ce_inv15_empty_lock_screen_unsat_recheck_crash` | **High** | Emit UNSAT certificate against the actual screened harness (`H_UNSAT`) or align `recheck_v2` harness selection with `solve_v2`. |
| **INV-16** (CE-06) | Solver / L1 | Permutation invariance & L1 escalation: permuting `stock.conductors` (or `top_k=1->2`) must not flip SAT <-> FALSE UNSAT | `harness/solver/l1_bipartite.py:181`; `harness/solver/engine.py` | `ce_inv16_conductor_permutation_and_l1_escalation` | **High** | Canonicalize conductor order before L1 search or escalate to L2/full search when `top_k` pruning yields UNSAT. |
| **INV-17** (CE-07) | Solver / L2 `prefer_reuse` | Optimality claim soundness: `optimality_proven=True` must not return tier=4 `ADD_WIRE` (cost=10) when legal tier=3 `REPIN_BOTH` exists | `harness/solver/l2_flow.py`; `harness/solver/engine.py:52` | `ce_inv17_l2_prefer_reuse_suboptimal` | **High** | Enforce strict tier lexicographic ordering in L2 or clear `optimality_proven` whenever heuristic/tiered pruning can skip lower-tier feasible solutions. |
| **INV-18** (CE-08) | Solver + Recheck / Hall witness | Hall witness soundness: `HARD_PHYSICAL` UNSAT with `hall_verified=True` must not coexist with a valid `REPIN` (`recheck=PASS`) on the same order | `harness/solver/diagnostics.py:70`; `harness/recheck/certificates.py:203`; `harness/recheck/infeasibility.py` | `ce_inv18_hall_witness_soundness_and_coexistence` | **High** | Restrict `HARD_PHYSICAL` Hall certification to pure physical capacity/pin constraints without soft-policy exclusions. |

### Geometry, Electrical, Parser & Recheck Counterexamples (`counterexamples_other.py`)

| ID (CE) | Subsystem | Formal Statement Violated | `harness/` Anchor | Reproducer | Severity | Recommended Fix |
|---|---|---|---|---|---|---|
| **INV-19** (CE-09) | Solver / Y-branch empty lock | Movable-host Y-branch feasibility: `screen_empty_lock_harnesses` must not block with `EMPTY_LOCK_FIXED_END_CONFLICT` when moving host W2 passes recheck | `harness/solver/order_checks.py:72,95,162` | `ce_inv19_y_branch_movable_host_empty_lock` | **Medium** | Check whether the host wire itself is movable before emitting `EMPTY_LOCK_FIXED_END_CONFLICT`. |
| **INV-20** (CE-10) | Solver / order invariance | Input order invariance: swapping target order flips `cavity_span` UNSAT<->REPIN; swapping inventory flips `HARD_PHYSICAL`<->`SOFT_POLICY` | `harness/solver/cavity_span.py:19`; `harness/solver/diagnostics.py:70` | `ce_inv20_target_and_inventory_order_dependence` | **High** | Sort targets and inventory deterministically by canonical IDs and decouple feasibility/UNSAT stage from iteration order. |
| **INV-21** (CE-11) | Solver + Recheck / multi-crimp | Cycle detection completeness: multi-crimp cavity overwrites displacement map, erasing 2-cycle `W1(1->2)+W3(2->1)` masked by `W2(1->3)` (`cycles=0`) | `harness/solver/common.py:230`; `harness/recheck/actions.py:321` | `ce_inv21_multi_crimp_cycle_erasure` | **Medium** | Track multi-crimp displacements as a multigraph / list of edges per cavity rather than a single-value dict keyed by cavity. |
| **INV-24** (CE-12) | Electrical / S0 net eval | Mixed-sign overvoltage protection: negative driver (-5000 mV) into positive input (+3300 mV, tol +3600 mV) raises 0 `OVERVOLTAGE_INJECTION` | `harness/solver/net_eval.py:22-27,161-180`; `harness/recheck/rules.py:69-74,126-135` | `ce_inv24_mixed_sign_overvoltage` | **Critical** | Compare signed voltage ranges (`v_min < input_min_tol` or `v_max > input_max_tol`) and flag opposite-polarity rail injection explicitly in both solver and recheck. |
| **INV-25** (CE-17) | Adapters / rail parser | Decimal rail parsing accuracy: `_parse_rail_voltage_mv('3V333')==3333` but `'3V3333'==3000` (`1000 // 10**4 == 0`) | `harness/adapters/parsers.py:272-283` | `ce_inv25_rail_voltage_parse_truncation` | **Medium** | Parse fractional rail digits using `Decimal` or fixed-precision scaling (`int((frac + '000')[:3])`) instead of `1000 // 10**len(frac)`. |
| **INV-28** (CE-16) | Recheck / tamper resistance | Recheck tamper soundness: `recheck_v2` must reject empty-issue `NEEDS_CONFIRMATION` on a PASS order and suboptimal `allow_add_wire` claiming `optimality_proven=True` (cost=500 vs true opt=0) | `harness/recheck/verifier.py`; `harness/recheck/solution_check.py:197` | `ce_inv28_recheck_tamper_gaps` | **High** | Require non-empty blocking issues for `NEEDS_CONFIRMATION` and independently verify `optimality_proven` when `allow_add_wire` is enabled. |

## Summary Counts & Reproduction Commands

### Invariant Check Counts (`tools/invariants/run_all.py`)

- **Unique invariant IDs**: **25 unique `INV-*` IDs** — **14 proved / bounded / conditional** (`INV-01`..`INV-10`, `INV-22`, `INV-27`, `INV-29`, `INV-30`) + **11 fixed regressions** (`INV-14`..`INV-21`, `INV-24`, `INV-25`, `INV-28`).
- **Total runner check records** (11 invariants have both SMT and runtime/exhaustive checks):
  - **Stdlib-only mode (`--stdlib-only`)**: **24 check records** — 7 `PROVED`, 2 `BOUNDED_VERIFIED`, 4 `PROVED_UNDER_ASSUMPTIONS`, **11 `REGRESSION`** (24/24 PASS).
  - **Fast-Z3 mode (`--fast-z3`)**: **36 check records** — 15 `PROVED`, 2 `BOUNDED_VERIFIED`, 8 `PROVED_UNDER_ASSUMPTIONS`, **11 `REGRESSION`** (36/36 PASS; skips slow >60s `prove_inv03_tight_subgraph_lemma`, which is exhaustively verified in `proof_exact_algos.py`).

### Reproduction Commands

```powershell
# 1. Pure-stdlib invariant runner (proofs + runtime parity + all 11 regressions)
E:\Python312\python.exe -B tools/invariants/run_all.py --stdlib-only

# 2. All 11 regressions standalone
E:\Python312\python.exe -B tools/invariants/counterexamples.py

# 3. Full Z3 + stdlib runner (fast-z3 profile)
E:\Python312\Scripts\uv.exe run --no-project --with z3-solver python tools/invariants/run_all.py --fast-z3

# 4. Full repository unittest suite
E:\Python312\python.exe -B -m unittest discover -s tests
```
