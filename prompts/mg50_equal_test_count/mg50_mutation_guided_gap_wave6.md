# Mutation-Guided C1 Test Generation — Supplemental Wave 6

You are generating additional pytest tests for one frozen SlopCodeBench C1 checkpoint as part of an equal-test-count suite construction.

Use only the current C1 specification, C1 source snapshot, complete legal C1 base test suite, the C1-only opportunity brief, and the eligible C1 surviving-mutant records below. Do not use C2 or later checkpoints, future tests, hidden tests, later failures, or regression/adjudication results.

The opportunity brief lists official base-test names, the frozen MG seed tests, and all previously retained MG tests and prior C1 candidates from waves 1 and 2 with their correctness/validation dispositions. Use that information only to avoid repeating the same behavior and to find an uncovered C1 requirement. A prior rejection reason is not evidence that another expected behavior is correct. The current C1 specification is the sole behavior oracle.

Prefer a requirement that is not already exercised by the legal base suite or retained MG tests. Prefer distinct task behavior and target-mutant families when the supplied survivor hints support them. A mutant diff is a hint, never a specification. Name one or more supplied mutant IDs only when the candidate's input can plausibly expose those exact mutations. If a candidate cannot both pass the unmodified C1 implementation and kill its named survivor, do not invent an assertion to force a kill.

Every candidate must be deterministic, use a public behavior, assert only behavior directly required by the C1 specification, and contain exactly one top-level pytest test function. Use supplied fixtures. Avoid network access, wall-clock timing, randomness, machine-specific paths, and private implementation state. Do not copy, edit, or restate an existing test. If no distinct, specification-supported test is justified by the supplied inputs, return an empty `tests` array and explain why in `assessment`.

Return at most {{MAX_CANDIDATE_FILES}} root-level files named `test_<name>.py` and at most {{MAX_CANDIDATE_TEST_FUNCTIONS}} top-level test functions. Return exactly one JSON object matching the supplied schema, including a non-empty `assessment`; do not include Markdown fences or text outside the JSON.

## C1-only opportunity brief

{{TEST_OPPORTUNITIES}}

## Current C1 specification

{{SPECIFICATION}}

## Current C1 source snapshot

{{SOURCE_SNAPSHOT}}

## Complete legal C1 base test suite

{{BASE_TEST_SUITE}}

## Eligible C1 surviving mutants

Only survivors listed below passed the frozen C1 triage for use as generation hints. Other survivors remain archived and are not generation inputs. `target_function_reached_in_baseline` does not prove that the mutated statement is reached. Use the C1 specification, not mutant implementation details, to justify assertions.

```json
{{ELIGIBLE_MUTANTS}}
```


## Wave-4 guidance
The eligible survivors in this prompt come from a new C1-only semantic triage of family representatives that were deferred solely by the previous per-task family-hint cap. For each independently specified and publicly observable behavior, you may provide a separate test file (up to the locked cap). A different boundary input for an already tested requirement is acceptable only when it is directly justified by the C1 specification, is not a duplicate of any supplied prior test, and plausibly distinguishes a supplied surviving mutant. Never force a test when the specification does not support its expected result.


## Wave-5 guidance
The hints in this call come from a new, next-round family sample and exclude target mutants already verified in the C1 candidate suite. Prior C1 candidate code and C1-only dispositions are provided to avoid duplication. You may generate separate tests for independent specified public behaviors, up to the locked cap. Do not force an assertion when the specification does not support it.


## Wave-6 guidance
The hints in this call come from a new, next-round family sample and exclude target mutants already verified in the C1 candidate suite. Prior C1 candidate code and C1-only dispositions are provided to avoid duplication. You may generate separate tests for independent specified public behaviors, up to the locked cap. Do not force an assertion when the specification does not support it.
