# Script Guide

This directory contains the reusable experiment tools. Read [the current RQ1 protocol](../docs/rq1_final_three_suite_protocol.md) before running commands. Many runners execute Docker workloads, contact an LLM, or overwrite an output path; inspect their CLI help and use a new output directory before starting an experiment.

## Current workflow entry points

| Stage | Entry points | Purpose |
|---|---|---|
| Package safety | `isolate_checkpoint_tests.py`, `validate_checkpoint_package.py` | Separate raw archive categories and verify sanitized package paths/hashes |
| C1 baseline | `audit_c1_base_suites.py`, `merge_c1_base_suite_audits.py` | Build and reconcile C1 base-test audit records |
| Coverage | `run_c1_coverage_cohort.py`, `audit_c1_coverage_cohort.py` | Run or hash-audit C1 coverage results |
| Mutation analysis | `run_c1_mutmut_cohort.py`, `run_c1_direct_mutant_cohort.py`, `classify_direct_mutants.py`, `merge_direct_mutant_classification.py` | Run mutmut and directly classify mutant outcomes |
| Family triage | `run_mutant_family_triage.py`, `assemble_sanitized_mutant_family_triage.py` | Select C1 survivor representatives and apply the C1 semantic eligibility rubric |
| Final 50-test suite construction | [`mg50_equal_test_count/`](mg50_equal_test_count/README.md) | Cohort-specific Vanilla-50 selection, MG-50 seed/expansion waves, reviews, C1 validation, and final freeze builders; requires prior frozen C1 inputs |
| Shared generation components | `run_guided_c1_cohort.py`, `run_rq1_recovery_v2.py`, `run_rq1_recovery_v2_mg_validation.py`, `run_candidate_review_cohort.py`, `validate_and_freeze_tests.py` | Reusable C1 generation/review/validation components and historical formal/recovery orchestration |
| Final suite integrity | `build_final_three_suite_evaluation_manifest.py`, `build_final_three_suite_longitudinal_inputs.py` | Verify the final 50-addition suite/source/base hashes and prepare the matched task/checkpoint evaluation inputs |
| Longitudinal evaluation | `run_rq1_later_checkpoint_evaluation.py`, `prepare_final_three_suite_regression_adjudication.py`, `prepare_final_three_duplicate_case_adjudication.py`, `adjudicate_regression_cases.py` | Run frozen suites, prepare blinded cases, adjudicate and deduplicate candidate events |
| Final metrics | `run_final_three_suite_coverage.py`, `run_final_three_suite_mutation_score.py`, `build_final_three_suite_metrics.py`, `analyze_final_paper_metrics.py` | Compute C1 auxiliary metrics and summarize the frozen three-suite results |
| MG-specific analyses | `analyze_mg50_generation_effectiveness.py`, `analyze_mg50_rq3_heterogeneity.py` | Analyze candidate funnel and MG test lineage from frozen records |

Use `python scripts/<name>.py --help` where supported. Some audit scripts have fixed defaults and accept only specific result roots; do not infer that every listed script is a generic runner.

## Historical and one-off tools

Files with `v1`, `v2`, `recovery`, `handoff`, `controlled_pairwise`, or a task-specific pilot name usually create or inspect a historical cohort. They are retained when needed to reproduce that record, but they are not the final three-suite protocol. In particular:

- `run_rq1_recovery_v2.py` is the MG-only recovery-stage runner. The final 50-test suite construction code is in `mg50_equal_test_count/`.
- `run_vanilla_generation.py` and `run_vanilla_recovery_v2b.py` describe older Vanilla generation stages; final Vanilla-50 is a frozen sample and must not be regenerated.
- `run_controlled_pairwise_generation.py` is a small method-validation experiment, not the final RQ1 comparison.
- `build_rq1_*_handoff.py` and `build_survivor_only_input.py` are packaging utilities, not evaluation runners.

Do not delete historical source merely because its cohort is no longer active: the scripts may be required to audit past outputs. The current workflow uses the protocol and manifests above; old scripts should not be wired into it implicitly.

## Data and output policy

Checkpoint packages, generated suites, raw model requests/responses, and detailed evaluation outputs are stored outside the ordinary tracked source tree. Reusable prompt templates and locked, non-result run settings are tracked under `prompts/mg50_equal_test_count/` and `config/mg50_equal_test_count/`. The `artifacts/` and `data/` ignore rules are intentional. Before sharing a handoff, check it for hidden/future data, private case mappings, raw model payloads, and environment-specific paths; publish large packages separately with a manifest and SHA-256.
