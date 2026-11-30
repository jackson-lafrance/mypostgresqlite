# VQL test map

## Scope and commands

These tests check the project's implemented API, using the module documents as a
coverage guide rather than requiring every handout convention. Parameter cases
exercise multiple operators, modes and budgets within one test method.

Current test conventions:
- Table aliases use AS; conditions are structured JSON objects.
- AVG is VARCHAR(16) text with four decimal places, checked in both grouping modes.
- Sort materializes its final merge; the test checks that merge schedule and sorted rows.
- Deleted-row errors must say the row was deleted, without a fixed RID format.
- Filter estimates allow one extra row from upward floating-point rounding;
  selectivities and integer/page-cost formulas are still checked independently.
- New pages are pinned by an explicit fetch, not by allocation.

These are deliberate project conventions, not claims of handout conformance.

```sh
python3 tests/run_all.py       # all local suites; does not stop at the first failure
python3 tests/cli_test.py      # standalone module/library contracts
python3 tests/shell_test.py    # interactive integration
make -C Relasaurus test        # existing 25 Bonus 1 cases, unchanged
```

`run_all.py` builds the ordinary programs and a test-only native observer, runs both
new suites and the existing Bonus 1 suite, and saves `results.json` / `results.txt`.
No failure is marked expected or silently skipped. The normal Makefile's
`make test` stops before the shell suite when the CLI suite fails; the all-suite
runner exists so this does not prevent testing the remaining requirements.

## Engine preparation and shared contracts

| Source requirement | Evidence |
| --- | --- |
| Project §1.3: retain 25 Bonus 1 cases | Existing `Relasaurus/test/required_tests.cc`, run unchanged by all-suite runner |
| Qualified schemas and condition binding | SQL cases 1–3, 8, 11, 12; execution join/schema/invalid-plan cases |
| JSON boundaries and node families | SQL compilation → JSON file → opt → JSON file → exec in `Database.query`; physical templates cover every supported node |
| Projection bags, separate duplicate removal | Execution pipeline, distinct/set cases; SQL cases 4 and bag/distinct test |
| No whole-table scan materialization | Native scan >20B, peak-pin checks, large operator/ANALYZE cases |
| Deterministic counters | Repeated policy trace, execution counters, repeated scan measurements |
| Bounded rows and cleanup | Native fetch/unpin observation and isolated TMPDIR checks; limits below |

The old 25-case suite passing does not by itself prove that the new library meets
every preparation/interface requirement. Source-layer separation and prohibited
parser mechanisms also need code inspection, not only successful result rows.

## M1: StorageTests and native probe

| Module 1 section | Test method / required observation |
| --- | --- |
| §1 file addressing, page bytes and I/O counts | `test_disk_page_io`; raw persisted heap bytes in CSV/schema test |
| §§2–3 encoding, layout example, dead/stable slots, page capacity | `test_page_bytes_and_slots`; `test_csv_schema_persistence_layout_and_record_encoding` |
| §4 insert/get/delete, first directory, 681-entry chaining | `test_heap_delete_all_and_catalog_counts`; native heap case crosses directory capacity with 682 full-page records |
| §§4.1,10 scan >20B, at most one data+directory pin | `test_scan_larger_than_twenty_b_has_two_pin_bound`; native linked-directory scan |
| §§5,9 pinned exhaustion, double unpin, dirty flush | `test_buffer_pinning_dirty_flush_errors` for LRU and CLOCK |
| §5 zeroed/dirty new page; selected fetch-to-pin API | `test_new_page_is_pinned_on_fetch` |
| §5.3 exact LRU/CLOCK worked trace | `test_reference_policy_trace_and_determinism` |
| §§6–7 catalog names/schema/counts, restart, scan/layout JSON | Native heap case; CSV/schema/raw-format test |
| §§6,9 bad INT/VARCHAR, line+column, load stops | `test_csv_errors_stop_at_line_and_column` |
| §9 oversized record names table/row | `test_oversized_record_error_names_table_and_row` |
| §10 deleting every row and scanning | Native heap case; also checks stale-stat invalidation |
| §8 required capacity/policies/500-page scans | `measurements/run.py::storage_measurements`; official policy files are blocked, not invented |

New-page API choice: `new_page()` returns a cached, unpinned page ID;
`fetch_page()` acquires its pin. The test checks this selected lifecycle, including
zero filling, dirty flushing, pinned-frame protection and rejection of double
unpin. It does not claim the handout's pin-on-allocation behavior is implemented.

## M2: ExecutionTests

| Module 2 section | Test method / cases |
| --- | --- |
| §§2.1–3 streaming, bags, bound predicates, comparison count | `test_pipeline_bag_projection_filter_counts_order_limit` |
| §1.3 UTF-8 byte ordering | Same pipeline method: Z, z, é sort |
| §2.4 distinct sort/hash | `test_distinct_both_modes`; large spilling case |
| §2.5 external sort, N=8/B=3 worked variant, 20B, materialized merge schedule | `test_spilling_unary_and_set_operators_at_four_frames`; native sort-only worked input and observed final-merge call assertion |
| §2.6 all five aggregates, types and grouped/global behavior | `test_grouping_both_modes_all_aggregates_and_global`; `test_avg_is_four_decimal_text` |
| §2.6 empty groups and undefined empty aggregates | `test_empty_inputs_through_every_operator` for both modes/all aggregates |
| §§2.7–9 duplicate join example, schemas, equal result bags | `test_three_joins_duplicate_keys_schema_and_comparisons`; also tests ordinary `exec trace` |
| §2.7 BNL inequality and exact pair comparisons | `test_inequality_join`; three-join case |
| §§2.8–9 duplicate run >B, partition overflow, output >both inputs | `test_duplicate_runs_over_budget_hash_overflow_and_large_output` |
| §2.10 UNION ALL bag; UNION/INTERSECT/EXCEPT sets/left names | `test_set_operators_names_types_and_bags`; large spilling and empty-input cases |
| §2.10 LIMIT stops pulling, including LIMIT 0 | Pipeline method checks child tuple counters |
| §4 malformed JSON; unknown node/table/column; missing/wrong fields | `test_invalid_plan_errors_before_execution`: every required field of every physical node; schema/type errors; equality-only join rejection |
| §§2.2,4 structured predicates | `test_structured_predicate_plan` |
| §§1.1,6 close/failure pin and temporary cleanup | Large/empty/join observations; `test_cleanup_after_callback_failure` |
| §1.2 deterministic counts | `test_execution_counters_are_repeatable` |
| §5 join grid, six sort cases, crossovers, 40% skew, peak frames | `measurements/run.py::execution_measurements`; raw observations and both plots |

All execution tests default to the minimum B=4 unless the requirement varies B.
Both grouping/distinct implementations are exercised. No INTERSECT ALL or EXCEPT
ALL syntax is invented: the detailed M2 contract requires their set versions.

## M3: all fifteen required cases

`SQLTests.test_01_...` through `test_15_...` correspond in order to Module 3 §7:

1. Self join with two renames, using AS aliases.
2. SELECT * over three tables with shared names.
3. Ambiguous unqualified name with candidates.
4. UNION versus UNION ALL plans and multiplicities.
5. WHERE below grouping; HAVING above.
6. Non-grouped selected column rejected.
7. Aggregate in WHERE rejected.
8. Aliased FROM subquery joined to a base table.
9. ORDER BY a hidden input column.
10. INT compared with string rejected.
11. Unknown table versus unknown column diagnostics.
12. Duplicate visible table name rejected.
13. COUNT(*) without GROUP BY, empty and nonempty input.
14. Set-input schema/type mismatch rejected.
15. Four-table comma versus JOIN ON predicate placement.

Additional checks belong to explicitly stated requirements, not new features:
`test_grammar_lexical_precedence_associativity_and_diagnostics` covers §§1,2,6,
CREATE/INSERT/schema/type rules and output-alias ORDER BY priority;
`test_canonical_plans_with_structured_conditions` checks all seven §5 examples
(the two UNION forms are separate parameters); and
`test_bags_distinct_grouping_and_fully_resolved_plans` checks §§3–5.
Existing `GRAMMAR_SQL.md` is unchanged, including its documented AS restriction.

## M4: OptimizerTests

| Module 4 section | Test method / evidence |
| --- | --- |
| §1 exact statistics, NDV/bounds/width/pages, equi-depth buckets | `test_statistics_exact_histograms_persistence_idempotence` |
| §1 external sort at small B; configurable buckets; large VARCHAR | `test_large_analyze_uses_external_sort_and_cleans_up` |
| §§2,4 formulas and scalar/DP arithmetic | `test_cost_formulas_and_default_selectivities`; handout discrepancy documented in DESIGN_M4 |
| §3 rewrite example and comma/JOIN equivalence | `test_rewrite_example_and_comma_join_equivalence` |
| §3 seven rules, required columns, alias/union/group guards, LIMIT barrier | `test_rewrite_preconditions_rename_union_grouping_and_required_columns` |
| §5 DP through six relations, every subset, left-deep executable output | `test_dp_up_to_six_relations_and_full_four_relation_table` |
| §6 node estimates/local costs, physical output runs unedited | `test_missing_statistics_explain_and_physical_contract` |
| §8 B changes algorithm | Combined algorithm-choice/SELECT * column-order test removed at user request; no dedicated unit check remains |
| §8 ANALYZE stable, missing stats fallback, invalidation | Statistics tests and missing-statistics method |
| §7 workload q-error/payoff/ablation/correlation | Measurement runner/manifest and seven measurement-only controls; supplied files are still missing |
| §8 four-relation DP output | `REPORT_M4.md` prints all fifteen subsets from a measured generated fixture |

The handout's whole DP worked example is not certified by a scalar cost test.
Its printed 550 alternative conflicts with its own formula (650); base and
intermediate page estimates also need clarification. No engine special case or
incorrect test oracle was inserted to force agreement with inconsistent numbers.

## Integration: ShellTests

The six shell methods cover Project §6's commands and single prompt, SQL execution,
EXPLAIN/EXPLAIN ANALYZE output and metrics, LOAD/errors, SET frames, persistence,
multiline/quoted/comment input, result subsets, and a real PTY prompt/QUIT.
The final 25-query dataset has not been released and remains pending. The supplied
20-query workload will use the local PostgreSQL harness once its files are located;
setup checks saved under `setup_checks` in `measurements/results.json` are not replacement workloads.

## Results and honest limits

The recorded run has **55 new test methods, all passing**, with no failures or
runner errors. The unchanged legacy 25-case suite also passes. See `results.json` for
full IDs and `results.txt` for failures and the original Bonus 1 output.

The combined frame-budget/SELECT * column-order test was removed at user request.
That case no longer checks column positions after join reordering or B-dependent
algorithm choice. The engine behavior and DESIGN_LOG.md were not changed.

Peak pin observation is not a complete allocator/tuple-state memory proof. Exact
instructor traces and the 20-query workload are still missing; hidden queries are
pending release. Local PostgreSQL and ablation controls are now ready. Oral checks,
citation history, checkpoint tags
and the paper journal are human deliverables, not artificial unit tests.
