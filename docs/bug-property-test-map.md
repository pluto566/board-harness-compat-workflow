# Historical Bug-Fix -> Property-Based Test Traceability Map (`15806bc`)

This document maps **100% of historical bug-fix commits** across the full 91-commit git history up to `15806bc` (`origin/main`) to deterministic, pure-Python-3.12-stdlib **property-based tests** with automatic shrinking, and records **6 real live bugs** (5 distinct root causes) uncovered in `15806bc` by generalizing those historical fixes.

> **Branch Policy**: `harness/` production code is intentionally **unmodified** on `exp/20261217-bug-proptests` (`git diff 15806bc -- harness/` is empty). Every live bug discovered is isolated in `tests/test_bug_props_findings.py` (with `@unittest.expectedFailure` so `unittest` proves each bug genuinely reproduces) and reproduced standalone via `tools/repro_proptest_findings.py`.

---

## 1. Summary & Coverage Accounting

| Metric | Count | Notes |
| --- | ---: | --- |
| Total git commits audited (up to `15806bc`) | 91 | Complete `git log` inspection (not just `--grep=fix`) |
| `fix:` / `fix(...):` commits | 25 | **25/25 (100%)** covered by live V2 property tests |
| Non-`fix:` commits containing code bug fixes / guards | 5 | `c84e232` (+ merge `873c0e0`), `61dad15`, `5f8988b`, `599f21a` — **100%** covered |
| Legacy-removed bug-fix commits | 1 | `19a8c5a` (M4 legacy `harness/dialog.py`, `draft.py`, `evaluation/*` deleted in `5433ca8`; V2 equivalents covered) |
| Docs-only / repo-hygiene fix commits | 3 | `1b2d3c8`, `2eaed1b`, `7bec18f` (explicitly classified below) |
| **Total bug-related commits accounted for** | **34** | **0 silently skipped** |
| New pure-stdlib property test engine & generators | 2 | `tests/_proptest.py`, `tests/_proptest_gen.py` (`dependencies = []`, <=450 lines each) |
| New passing property tests | 38 | Across 6 domain modules (`tests/test_bug_props_*.py`) |
| Live-bug finding property tests (`@unittest.expectedFailure`) | 6 | `tests/test_bug_props_findings.py` + `tools/repro_proptest_findings.py` |
| **Total new property tests** | **44** | ~12.5s default runtime; scales via `HARNESS_PROPTEST_EXAMPLES` |

### Running & Scaling Property Tests

```powershell
# Default deterministic run (full repo suite including all 44 new property tests)
E:\Python312\python.exe -m unittest discover -s tests

# New historical-bug property test suite only
E:\Python312\python.exe -m unittest -v tests/test_bug_props_electrical.py tests/test_bug_props_solver.py tests/test_bug_props_recheck.py tests/test_bug_props_evidence.py tests/test_bug_props_adapters.py tests/test_bug_props_order_reporting.py tests/test_bug_props_findings.py

# Scale fuzzing depth and/or override deterministic seed
$env:HARNESS_PROPTEST_EXAMPLES = "120"
$env:HARNESS_PROPTEST_SEED = "20261217"
E:\Python312\python.exe -m unittest -v tests/test_bug_props_electrical.py

# Standalone reproducer for all 6 live bugs against 15806bc (or baseline worktree)
E:\Python312\python.exe tools/repro_proptest_findings.py
```

---

## 2. Pure-Stdlib Property-Testing Harness

- **`tests/_proptest.py`**: Zero-dependency Python 3.12 stdlib engine providing composable `Strategy[T]` generators (`integers`, `booleans`, `sampled_from`, `none_or`, `tuples`, `lists`, `text`, `permutations`, `builds`), ~22% edge-case bias, stable SHA-256 per-property seeds (`HARNESS_PROPTEST_SEED`), depth control (`HARNESS_PROPTEST_EXAMPLES`), `assume()` discard guards, structural pre-image shrinking (`find_counterexample`), and rich `PropertyFailure` diagnostics.
- **`tests/_proptest_gen.py`**: Reusable shrinkable domain builders for mated/unrated/mechanical connector pairs, 2-end & 3-end Y-branch harnesses (with arbitrary host terminal positions), 4-pin/5-pin UART & I2C boards, permission flag subsets, custom end IDs, and random multi-crimp/rho/cycle SOP move graphs.

---

## 3. Complete Commit-to-Property-Test Traceability Matrix

### 3A. All 25 `fix:` / `fix(...):` Commits (Live V2 Codebase — 100% Covered)

| Commit | Date | Summary | Bug Class | Property Test(s) |
| --- | --- | --- | --- | --- |
| `dda9913` | 2026-12-14 | enforce slot-keyed, order-invariant fleet cover and multi-target summary consistency | Fleet set cover, slot non-merging, joint Y overload | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_fleet_cover_slot_keyed_and_order_invariant` |
| `802575a` | 2026-12-14 | keep searching stock Y-branch witnesses when `allow_add_wire` is enabled | Permission monotonicity, Y-branch witness & downgrade | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_permission_monotonicity_never_hides_stock_or_y_witness`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_add_wire_without_stock_witness_downgrades_never_unsat` |
| `e6ef987` | 2026-12-14 | enforce recheck certificate consistency, multi-end UNSAT substantiation, and proof scope | Recheck forgery rejection, 4-stage UNSAT substantiation, L3 optimality refuter | `tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_certificate_field_tampering_always_rejected`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_unsat_stage_substantiation_and_forgery_blocked`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_l3_false_optimality_refuted_by_recheck`<br>*(Also exposed **LIVE-3** in `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_3_recheck_mus_verifier_falsely_rejects_host_empty_lock_unsat`)* |
| `3defc76` | 2026-12-13 | 收紧线束审查的规格、工单和独立复核判定 (mega-fix: ratings, permissions, locks, receipts, dialog, adapters, recheck) | Unverified ratings, native bool flags, unassigned-end bounds, receipt/delivery integrity, lock atomicity, dialog proof safety, pad-order conflict, KiCad rotation, negative power window & unknown logic tolerance | `tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_negative_rail_magnitude_overvoltage_and_power_window`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_logic_level_mismatch_dedup_and_unknown_tolerance`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_board_internal_same_net_and_parallel_current_parity`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_permission_monotonicity_never_hides_stock_or_y_witness`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_mixed_awg_l2_escalation_and_budget_and_unverified_ratings`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_certificate_field_tampering_always_rejected`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_native_boolean_permissions_and_unassigned_end_bounds`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_continuity_receipt_monotonicity_and_multi_harness_isolation`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_jlceda_multipad_conflict_order_independent_and_blank_aux`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_kicad_non_orthogonal_rotation_not_rounded`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_catalog_mechanical_pads_unverified_ratings_and_aliases`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_role_inheritance_strict_tuple_match_invariant`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_write_protection_packaged_script_and_confirm_loader`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_order_roundtrip_and_lock_revision_atomicity`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_dialog_bad_proof_never_publishes_revision` |
| `af03d49` | 2026-12-10 | bind `diff-epro2` exports to project revisions | Export file plan / revision digest scoping | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_cors_origin_strict_loopback_and_eprj_copy_isolation` |
| `5c81a10` | 2026-12-10 | close role-net and mechanical review gaps | Role `net_name` guard, non-PWR source/sink, mechanical pads, KF128/XH/SH aliases, viewer UX | `tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_role_table_net_guard_non_pwr_source_and_true_nc`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_catalog_mechanical_pads_unverified_ratings_and_aliases`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_viewer_unsat_severity_and_roles_editor_export_contract` |
| `74e3ba0` | 2026-12-09 | close round-2 audit bugs and remove dead provider shim | Single-end multi-target isolation, `min_moves` park/weight ordering, L3 host-only park, role inheritance strictness | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_l2_park_host_move_and_min_moves_optimality`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_joint_overload_and_single_end_isolation`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_role_inheritance_strict_tuple_match_invariant`<br>*(Also exposed **LIVE-4** and **LIVE-5** in `tests/test_bug_props_findings.py`)* |
| `4112fb5` | 2026-12-09 | resolve 5 audit bugs and multi-pad net conflict check | Pure power `MISSING_COMMON_GROUND`, rail control-suffix & mV scaling, empty-lock UNSAT, L1 park symmetry, multi-pad conflict | `tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_pure_power_requires_common_ground_and_add_wire_fixes`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_power_rail_inference_control_suffix_and_mv_precision`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_empty_locks_fixed_and_movable_ends`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_jlceda_multipad_conflict_order_independent_and_blank_aux` |
| `9128149` | 2026-12-08 | reject zero `max_tolerant_mv` on positive rails | Positive/negative voltage tolerance zero-sentinel rule | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_voltage_tolerance_sign_magnitude_and_js_parity` |
| `2e71795` | 2026-12-08 | align `roles_editor` export filename and tolerance validation | UI filename `role_confirmations.json`, empty PWR `v_tol`, JS tolerance parity | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_voltage_tolerance_sign_magnitude_and_js_parity`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_viewer_unsat_severity_and_roles_editor_export_contract` |
| `c216f68` | 2026-12-08 | normalize Windows separators in `_derive_board_id` for POSIX CI | Cross-platform path separator invariance | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_derive_board_id_windows_posix_separator_invariance` |
| `0b9f2e2` | 2026-12-08 | escalate L2 park to L3 for host move | L2 -> L3 escalation when `allow_park_wire=True` | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_l2_park_host_move_and_min_moves_optimality` |
| `fbff319` | 2026-12-08 | complete cross-batch findings | Opposite-sign tol rejection, Y `allow_add_wire` downgrade, `LOGIC_LEVEL_MISMATCH` dedup, joint hazard isolation | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_voltage_tolerance_sign_magnitude_and_js_parity`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_logic_level_mismatch_dedup_and_unknown_tolerance`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_add_wire_without_stock_witness_downgrades_never_unsat`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_joint_overload_and_single_end_isolation` |
| `5dadda2` | 2026-12-08 | P0 empty-lock recheck and negative-rail tolerance | Empty-lock UNSAT recheck & negative-rail magnitude overvoltage | `tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_negative_rail_magnitude_overvoltage_and_power_window`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_pin_order_permutation_invariance_same_sign_nets`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_empty_locks_fixed_and_movable_ends`<br>*(Also exposed **LIVE-1a**, **LIVE-1b**, **LIVE-2**, and **LIVE-3** in `tests/test_bug_props_findings.py`)* |
| `13918c8` | 2026-12-08 | F1+F2 (fixed-end empty-lock conflicts & no park on `empty_a`) | Empty-lock fail-closed & parking guard | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_empty_locks_fixed_and_movable_ends`<br>*(Also exposed **LIVE-4** in `tests/test_bug_props_findings.py`)* |
| `8674288` | 2026-12-08 | B2+B3 (empty lock in L1/recheck & shared bulk redline escalation) | Empty-lock enforcement, dual cert, L1/L2 escalation | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_empty_locks_fixed_and_movable_ends`<br>`tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_certificate_field_tampering_always_rejected` |
| `a855bae` | 2026-12-08 | B4+B5+D1 (joint Y-branch hazards, L3 edge, zipimport script materialization) | Joint Y hazard parity, non-PathLike resource extraction | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_joint_overload_and_single_end_isolation`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_write_protection_packaged_script_and_confirm_loader` |
| `ed0ed7c` | 2026-12-08 | B1+B6+D2 (bidir/fan-out logic level, negative rail confirmation) | Logic level parity & dedup, negative rail tolerance | `tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_solver_recheck_net_eval_parity`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_logic_level_mismatch_dedup_and_unknown_tolerance`<br>`tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_voltage_tolerance_sign_magnitude_and_js_parity` |
| `6efff7d` | 2026-12-07 | resolve 5 fuzz-exposed `solve_v2`/`recheck_v2` consistency bugs | Y 2x2 Cartesian overload, multi-crimp lock, board-internal same-net, dual required connectors, host terminal not first | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_joint_overload_and_single_end_isolation`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_permission_monotonicity_never_hides_stock_or_y_witness`<br>`tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_board_internal_same_net_and_parallel_current_parity` |
| `092b85d` | 2026-12-07 | harden EDA adapter export copy/CORS, `UNKNOWN_PCB` guard, scaffold ambiguity | Export allowlist/limits, loopback CORS, `UNKNOWN_PCB` | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_cors_origin_strict_loopback_and_eprj_copy_isolation`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_jlceda_unknown_pcb_always_fails_closed` |
| `57c9845` | 2026-12-07 | align SOP continuity status and schedule multi-crimp rho chains | SOP continuity isolation, multi-crimp/rho/cycle bench state machine | `tests/test_bug_props_recheck.py::RecheckBugPropertyTests::test_prop_continuity_receipt_monotonicity_and_multi_harness_isolation`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_sop_planner_multicrimp_rho_and_cycle_state_machine` |
| `6e3df60` | 2026-12-07 | 修复中文单端限定语与陈述句还是误杀并解除A/B端硬编码 | Chinese single-end qualifiers, declarative `还是`, custom end IDs | `tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_chinese_single_end_qualifiers_and_custom_end_ids`<br>`tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_declarative_vs_interrogative_haishi` |
| `1156d2f` | 2026-12-07 | 统一求解与独立复核多连接器/板内同网/载流/Y分支笛卡尔积/L2混线径与改版位号变更 | Multi-conn matrix, same-net, parallel current, Y Cartesian, mixed AWG L2->L3, `diff_boards` rename | `tests/test_bug_props_electrical.py::ElectricalBugPropertyTests::test_prop_board_internal_same_net_and_parallel_current_parity`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_fleet_cover_slot_keyed_and_order_invariant`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_y_branch_joint_overload_and_single_end_isolation`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_mixed_awg_l2_escalation_and_budget_and_unverified_ratings`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_diff_board_revisions_connector_rename_and_deltas` |
| `ee2ed23` | 2026-12-07 | 修复 Windows cp1252 编码与 8.3 短路径导致的 CI 失败 | Non-UTF-8 stdio reconfiguration & resolved temp paths | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_derive_board_id_windows_posix_separator_invariance` |
| `d0a4c47` | 2026-12-07 | 修复 SOP/EDA/L3 审计缺陷并升级改版 Diff、KiCad PCB 与 14 工具 MCP 闭环 | SOP views mechanical stripping & `x_um` order, L3 `min_moves` vs `min_cost`, KiCad PCB geometry, catalog unique keys | `tests/test_bug_props_order_reporting.py::OrderFlowAndReportingBugPropertyTests::test_prop_sop_views_strip_mechanical_and_order_by_physical_x`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_l2_park_host_move_and_min_moves_optimality`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_mixed_awg_l2_escalation_and_budget_and_unverified_ratings`<br>`tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_diff_board_revisions_connector_rename_and_deltas`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_kicad_non_orthogonal_rotation_not_rounded` |

### 3B. Non-`fix:` Commits Containing Bug Fixes, Guards, or Classified Exclusions (100% Accounted)

| Commit | Date | Summary | Classification | Property Test(s) or Explicit Disposition |
| --- | --- | --- | --- | --- |
| `c84e232` (+ merge `873c0e0`) | 2026-12-06 | validate real EDA boards and fix multi-board, SH1.0, and tracer boundaries | `LIVE_V2_COVERED` | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_tracer_blocks_active_isolators_and_misnamed_leds`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_jlceda_unknown_pcb_always_fails_closed`<br>`tests/test_bug_props_adapters.py::AdapterAndCatalogBugPropertyTests::test_prop_catalog_mechanical_pads_unverified_ratings_and_aliases` |
| `61dad15` | 2026-12-07 | 完成打包解耦、L3 预算语义闭环、连接器扩展与动态安全接入 | `LIVE_V2_COVERED` | `tests/test_bug_props_solver.py::SolverBugPropertyTests::test_prop_mixed_awg_l2_escalation_and_budget_and_unverified_ratings` |
| `5f8988b` (+ `8a91836`) | 2026-12-07 | 统一 CLI 写保护 / evidence write protection | `LIVE_V2_COVERED` | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_write_protection_packaged_script_and_confirm_loader` |
| `599f21a` | 2026-12-08 | sync cross-track wiring for phase2-ux (unified `confirmations_file` loader) | `LIVE_V2_COVERED` | `tests/test_bug_props_evidence.py::EvidenceAndCliBugPropertyTests::test_prop_write_protection_packaged_script_and_confirm_loader` |
| `19a8c5a` | 2026-12-05 | 完成 M4 冻结工单整改与签核复测 | `LEGACY_REMOVED` | Legacy M1–M4 modules (`harness/dialog.py`, `harness/draft.py`, `harness/evaluation/*`) were removed in `5433ca8`. Equivalent V2 order grounding, lock-safety, and dialog-proof invariants are covered by `test_bug_props_order_reporting.py`. |
| `1b2d3c8` | 2026-12-06 | docs: 修复 V2 架构文档 3 处 GitHub 公式渲染瑕疵 | `DOCS_ONLY` | Pure Markdown/KaTeX rendering fix in `docs/v2-architecture.md`; no executable code changed. |
| `2eaed1b` | 2026-12-04 | docs: 修正重建命令（已存在工程需 `--force`） | `DOCS_ONLY` | Pure CLI usage documentation fix in `README.md` and `docs/2026-12-04-首轮验证.md`. |
| `7bec18f` | 2026-12-08 | chore: remove accidentally committed `AGENTS.md` | `REPO_HYGIENE` | Repo hygiene removal of an untracked instruction file; no code logic changed. |

---

## 4. Real Live Bugs Discovered in `15806bc`

Generalizing historical bug-fix commits into universal property-based tests with automatic shrinking uncovered **6 live failures (5 distinct root causes)** still present in `15806bc`. All 6 reproduce deterministically via `E:\Python312\python.exe tools/repro_proptest_findings.py` and via `tests/test_bug_props_findings.py`.

### LIVE-1a (Severity: **Critical / S0 Safety Miss**) — Negative driver into positive-tolerance pin passes BOTH `solve_v2` and `recheck_v2` as `PASS / SAFE`

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_1a_negative_driver_into_positive_tolerance_rated_safe`
- **Originating fixes**: `5dadda2`, `3defc76`
- **Code anchors**: `harness/solver/net_eval.py:22-26` (`_ov_exceeds`), `harness/recheck/rules.py:69-73` (`_rc_ov_exceeds`)
- **Minimal shrunk counterexample**: `drv_mv = -1000 mV`, `rcv_tol = +1000 mV` (`voltage_nom_mv = None` on receiver); end-to-end `-12000 mV` GPIO `out` wired to `+3600 mV`-tolerant GPIO `in` (`voltage_nom_mv = None`) returns `solve_v2 -> verdict='PASS'` AND `recheck_v2 -> passed=True, s0_findings_count=0`!
- **Root cause**: `_ov_exceeds(drv_mv, tol_mv)` checks `abs(drv_mv) > abs(tol_mv)` ONLY when `drv_mv < 0 and tol_mv < 0`, falling back to signed `drv_mv > tol_mv` otherwise (`-12000 > 3600` is `False`). Because `voltage_nom_mv` is `None` on the receiver, `REVERSE_POLARITY` does not fire either.
- **Recommended fix**: When `drv_mv < 0` and `tol_mv > 0` (opposite-sign injection), treat as overvoltage / reverse-polarity violation (unless `tol_mv == 0` sentinel on an explicitly negative-nominal pin).

### LIVE-1b (Severity: **High / Soundness & Determinism**) — Mixed-sign drivers violate pin-order permutation invariance & mask positive overvoltage

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_1b_mixed_sign_drivers_violate_pin_permutation_invariance`
- **Originating fixes**: `5dadda2`, `3defc76`
- **Code anchors**: `harness/solver/net_eval.py:169-174`, `harness/recheck/rules.py:127-130`
- **Minimal shrunk counterexample**: `rail_mag = 5000 mV`, `rcv_tol = 1800 mV`, `perm = (2, 0, 1)` on `[pos_drv(+5000), rcv(tol=+1800), neg_drv(-5000)]`:
  - Original order: `max([5000, 1800, -5000], key=abs)` -> `+5000` -> emits `('S0', 'OVERVOLTAGE_INJECTION')`.
  - Permuted order `(2, 0, 1)`: `max([-5000, 5000, 1800], key=abs)` -> `-5000` -> `_ov_exceeds(-5000, 1800)` is `False` -> **`OVERVOLTAGE_INJECTION` disappears**!
  - Moreover, a `-12000 mV` driver wins `max(..., key=abs)` in *every* order and completely masks a `+5000 mV` driver exceeding a `+3300 mV` tolerance.
- **Root cause**: Collapsing all drivers to a single scalar via `max(driver_maxes, key=abs)` breaks `±V` ties by input order and discards positive extremes whenever a negative extreme has `>=` magnitude.
- **Recommended fix**: Check every `(drv_mv, tol_mv)` pair (or track signed `max_pos_drv` and `min_neg_drv` separately) so overvoltage detection is strictly permutation-invariant and non-masking.

### LIVE-2 (Severity: **High / Electrical Safety**) — Negative-rail logic under-voltage uses signed `<`, missing under-voltage and falsely rejecting valid rails

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_2_negative_rail_logic_under_voltage_sign_inversion`
- **Originating fixes**: `5dadda2`, `ed0ed7c`
- **Code anchors**: `harness/solver/net_eval.py:283`, `harness/recheck/rules.py:172`
- **Minimal shrunk counterexample**: `(-1800 mV UART tx -> -5000 mV UART rx, tol=-6000 mV)`:
  - `min([-1800]) < max([-5000])` evaluates `-1800 < -5000` = `False` -> **0 findings (`SAFE`)** in both solver and recheck despite insufficient drive magnitude (`1800 < 5000`)!
  - Conversely, `-5000 mV tx -> -3300 mV rx` (`tol=-6000 mV`) evaluates `-5000 < -3300` = `True` -> **false `S1 LOGIC_LEVEL_MISMATCH`**!
- **Recommended fix**: For same-sign negative logic nets (`all(v <= 0 ...)`), compare magnitudes (`abs(drv) < abs(rcv)`), mirroring `_ov_exceeds`.

### LIVE-3 (Severity: **High / Solver–Recheck Crash**) — `recheck_v2` falsely rejects valid `SOFT_POLICY` UNSAT certificates on host-end `LOCK_EMPTY:A:*`

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_3_recheck_mus_verifier_falsely_rejects_host_empty_lock_unsat`
- **Originating fixes**: `5dadda2`, `e6ef987`
- **Code anchors**: `harness/recheck/unsat_stage.py:306-312` (`_rc_verify_mus_infeasible`)
- **Minimal shrunk counterexample**: `(cav_num=1, both_movable=False, allow_park=False)` — 5-pin board (`1..4` active + `5=NC`), 5-wire 1:1 harness, `movable_ends={'A'}`, `LockConstraint('empty', end_id='A', cavities=('1',))`:
  - `solve_v2` correctly proves `UNSAT` with `UnsatCertificate(stage='SOFT_POLICY', minimal_unsat_constraints=('LOCK_EMPTY:A:1',))`.
  - `recheck_v2(ws, order, None, res)` raises `RecheckErrorV2: 伪造软策略根因被拦截: 仅保留宣称 MUS 约束时独立匹配存在可行改针`!
- **Root cause**: Line 308 runs `_rc_kuhn_match_end(..., target_end, ..., enforce_soft_policy=True)` which ONLY checks empty locks on `target_end` (`B`) while leaving host terminals (`A`) in place (still occupying `A:1`!). Line 311 checks `compatible_fn` (electrical only) without checking `mus_order.empty_locks_for_end(host_end)` on `cand_topo`.
- **Recommended fix**: Check `not any(t.cavity_id in mus_order.empty_locks_for_end(t.end_id) for c in cand_topo.conductors for t in c.terminals if not t.parked)` before raising on line 312 (and match on `host_end` when only `host_end` is movable).

### LIVE-4 (Severity: **High / False UNSAT & Monotonicity Violation**) — Dual-end L3 omits host-terminal parking, turning REPIN into false UNSAT when widening `movable_ends`

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_4_dual_end_l3_omits_host_park_violating_movable_monotonicity`
- **Originating fixes**: `13918c8` (`F2`), `74e3ba0` (`L3 host-only park`)
- **Code anchor**: `harness/solver/l3_bnb.py:237` (`if order.allow_park_wire and move_a and (not move_b or b0 is None) and not lock_a_w:`)
- **Minimal shrunk counterexample**: `extra_cav = 5` — 5-pin board (`1..4` active + `5=NC`), 5-wire 1:1 harness, `LockConstraint('empty', end_id='A', cavities=('5',))`, `allow_park_wire=True`:
  - With `movable_ends = {'A'}` (fewer permissions): `solve_v2` -> **`REPIN`** (parks `W5` on `A:5`), `recheck_v2` -> **PASS**.
  - With `movable_ends = {'A', 'B'}` (strictly MORE permissions): `solve_v2` -> **FALSE `UNSAT`** (and `recheck_v2` independently catches it: `RecheckErrorV2: 虚假 UNSAT 被拦截: 独立枚举找到 H_EMP 的可行改针`)!
- **Root cause**: Line 237 restricts host-terminal parking `(None, b, ...)` to `not move_b or b0 is None`, so dual-end movable orders (`move_a=True, move_b=True`) never explore parking a terminal on host end `A` even when `A:5` is empty-locked and all other host cavities are full.
- **Recommended fix**: Allow `(None, b, park_cost + mb*cb, 0, mb, mb + 1)` for `b in cand_b` whenever `order.allow_park_wire and move_a and not lock_a_w` (regardless of `move_b`).

### LIVE-5 (Severity: **Medium / Cross-EDA Role-Inheritance Safety Gap**) — KiCad unnamed nets (`Net-(...)`) bypass `is_anonymous_eda_net`

- **Property test**: `tests/test_bug_props_findings.py::LiveBugFindings15806bcTests::test_finding_5_kicad_anonymous_nets_bypass_role_inheritance_guard`
- **Originating fixes**: `c84e232`, `eb16c1c`, `74e3ba0`, `3defc76`
- **Code anchor**: `harness/adapters/parsers.py:28` (`_ANON_NET_RE = re.compile(r"^(?:\$\d*N\d+|NET[A-Za-z0-9]+_[A-Za-z0-9]+)$")`)
- **Minimal shrunk counterexample**: `('J1', 1)` -> `net = "Net-(J1-Pad1)"`:
  - `is_anonymous_eda_net("Net-(J1-Pad1)")` returns `False`.
  - `apply_role_inheritance` silently auto-approves `Net-(J1-Pad1)` as `confirm_status = "CONFIRMED"` across board revisions, violating its contract that anonymous EDA nets must stay pending for human review.
- **Recommended fix**: Extend `_ANON_NET_RE` to also recognize KiCad auto-generated anonymous nets (`^Net-\(.+\)$`, `^unconnected-\(.+\)$`, case-insensitive).
