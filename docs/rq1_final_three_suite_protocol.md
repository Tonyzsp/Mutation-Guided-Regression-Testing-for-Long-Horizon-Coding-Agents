# Final RQ1 Three-Suite Workflow

**Status:** Current protocol for the final course-project comparison. The source checkpoint is C1 for all 36 tasks. Original, Vanilla-50, and MG-50 are frozen suites evaluated on the same 160 applicable later-checkpoint pairs.

## Comparison definition

| Method | Frozen C1 suite |
|---|---|
| Original | Official legal C1 base tests, unchanged |
| Vanilla-50 | C1 base tests plus 50 generated additions across the cohort |
| MG-50 | C1 base tests plus 50 mutation-guided additions across the cohort |

The 50 additions are cohort totals, not per-task counts. This is equal-test-count, not equal-generation-budget. Generation calls, token usage, target-mutant checks, and mutation-analysis cost must be reported separately.

## 1. Package and source integrity

Use the pinned SlopCodeBench revision and sanitized 36-task checkpoint package. Before generation, confirm that package hashes, source hashes, and base-test hashes match the frozen C1 audits. The generator and correctness reviewer may see only the current C1 specification, source, legal base tests, fixtures, and permitted C1-only guidance. Hidden, excluded, future, reference-solution, regression, and adjudication material is outside those inputs.

When starting from the raw Release archive:

```powershell
python scripts/isolate_checkpoint_tests.py --apply
python scripts/validate_checkpoint_package.py
```

When starting from a previously sanitized package, validate it without applying isolation a second time.

## 2. C1 mutation analysis and guidance

Run coverage and mutmut on the exact C1 source and legal base tests in the pinned runtime. Preserve raw outcomes and directly verify that mutant tests import the changed source. Treat execution errors, timeouts, invalid mutants, and not-tested mutants as inconclusive or separately classified; do not silently convert them into survivors.

Group survivors deterministically by task, source file, enclosing function, native operator where available (otherwise an explicitly inferred AST edit family), and normalized edit. Select one stable representative per family, then stratify and round-robin within each task under the locked hint cap. Fixed C1-only semantic triage admits a hint only when it identifies a specification requirement, deterministic public trigger, observable behavior, and expected result. The mutant diff is a test-generation hint, never the correctness oracle.

See [MG-50 method details](mg50_methodology_explainer.md), the locked budget configuration, and the recorded selection manifests.

## 3. Test generation and frozen suites

Vanilla and MG use the same C1 specifications, source, and legal base tests. MG additionally receives eligible survivor hints. Each candidate file contains one top-level pytest test. Generation prompts must exclude future checkpoints and all later regression results.

Each candidate passes through method-blind specification review, structural/safety checks, pytest collection, three C1 baseline runs, and—only for MG—three target-mutant runs. A retained MG test passes on unmodified C1 and produces an assertion failure against its named, exactly applied mutant in all three fresh runs. Timeouts and setup or infrastructure failures never count as kills. Freeze accepted test files and SHA-256 manifests before longitudinal evaluation.

The final comparison uses the 50-test Vanilla sample from the audited retained pool and the final 50-test MG suite. Historical Vanilla-65, MG-25, and MG v1/v2 batches are provenance; they are not separate final comparison conditions.

## 4. Longitudinal execution and event adjudication

For every applicable task/checkpoint pair, run the frozen C1 suite unchanged against the later checkpoint. Repeat each eligible failing test by exact ID three times. A failure is only a candidate regression if it passed at C1 and reproduces at the target. Keep test errors, timeouts, infrastructure failures, intended specification changes, and unresolved judgments separate.

Apply one method-blinded adjudication protocol to all methods using source and target specifications, frozen test, source-to-target code diff, C1 pass evidence, and repeated failure logs. Do not expose method labels, mutant diffs, hidden/future tests, or later checkpoints to generators or correctness reviewers. Preserve raw judgments and confidence; inconclusive cases do not count as confirmed events.

Match observations by task and underlying behavior/code change. Repeated failures at later checkpoints and failures from multiple tests count as one episode. Anchor each event at the earliest applicable failing checkpoint and retain test-to-event lineage.

If reporting detection share, define it as a method's confirmed unique episodes divided by the deduplicated confirmed-event union observed across Original, Vanilla-50, and MG-50. It is not recall over every regression in the benchmark because no exhaustive event oracle exists.

## 5. Secondary metrics

- **Mutation score:** use the same C1 source, classified inventory, environment, and attribution rule. Report inconclusive mutants separately; never silently treat them as killed or survived.
- **Statement and branch coverage:** use identical C1 source, runtime, and coverage configuration for all three suites. Report paired task-level values and deltas.
- **MG lineage:** report candidate files, retained tests, target checks, distinct target mutants, hint families, and linked confirmed events as separate units. Use AST-inferred mutation families only when native mutmut operator metadata is unavailable, and label them inferred.

## 6. Current source files and reproducibility

- [Script entry-point guide](../scripts/README.md)
- [Vanilla-50 / MG-50 construction code](../scripts/mg50_equal_test_count/README.md), with reusable prompts in `../prompts/mg50_equal_test_count/` and locked wave settings in `../config/mg50_equal_test_count/`
- [MG-50 method explainer](mg50_methodology_explainer.md)
- [Checkpoint package and isolation guide](../artifacts/README.md)
- `artifacts/results/rq1_equal_test_count_50_20261127/experiment_protocol.md` — local frozen-run protocol copy
- `artifacts/results/rq1_equal_test_count_50_20261127/final_three_suite_metrics_20261128/` — local result, adjudication, and provenance records
- `artifacts/mg50_final/` and `artifacts/results/rq1_equal_test_count_50_20261127/vanilla_50/` — local frozen generated-suite files

Large checkpoint data, generated suites, raw model calls, and adjudication payloads are not ordinary Git source files. Retrieve or share them as checksummed artifacts with the required access controls. Do not cite a result table until its suite manifest and event-ledger hash are verified.

## Historical documents

`docs/experiment_protocol.md`, `docs/rq1_mutation_guided_unified_protocol.md`, and `docs/rq1_vanilla_final_v2_protocol.md` preserve earlier study stages. They should not override this final three-suite comparison definition. V1/v2 recovery and controlled-pairwise work remain historical evidence, not additional final cohorts.
