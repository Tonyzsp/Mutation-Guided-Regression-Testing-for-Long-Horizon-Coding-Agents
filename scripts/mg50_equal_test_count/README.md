# MG-50 Equal-Test-Count Suite Construction Code

This folder contains the cohort-specific Python code used to construct the final 50-addition Vanilla-50 and MG-50 suites. The benchmark data, candidate outputs, model responses, test files, and run logs remain external/local artifacts; this folder versions the **workflow code** only.

## Inputs and outputs

- **C1 packages:** sanitized `data/checkpoints/checkpoint_packages_rq1_full_36x1/`, validated with `scripts/validate_checkpoint_package.py`.
- **Prior frozen inputs:** the C1 Vanilla-65 source pool, MG v1/v2 seed suites, and their hash-verified validation records. These are inputs from earlier frozen artifacts and are not recreated by this directory.
- **Prompts:** `prompts/mg50_equal_test_count/`.
- **Budgets and per-wave locks:** `config/mg50_equal_test_count/`.
- **Working outputs:** ignored `artifacts/results/rq1_equal_test_count_50_20261127/` and wave-specific output roots. Final suite files are written under `artifacts/mg50_final/`.

No C2+ source, future failures, event ledger, or regression adjudication output is a generation input. The generators call GPT-6 Luna medium through the configured Codex service; running them can incur model usage and must follow the recorded per-wave budgets.

## Workflow map

| Step | Scripts | Purpose |
|---|---|---|
| Select Vanilla-50 | `build_vanilla50_selection.py` | Select 50 from the audited retained Vanilla pool using task-stratified sampling and the frozen seed |
| Build MG seed | `build_mg50_seed.py`, `build_mg50_additional11.py` | Assemble the C1-only seed and accepted MG additions from earlier frozen cohorts |
| Initial generation | `run_mg50_generation_batch.py`, `run_mg50_candidate_reviews.py`, `run_mg50_validation_batch.py` | Generate, review, and validate the initial expansion batch |
| Wave 2 | `prepare_mg50_wave2.py`, `run_mg50_generation_wave2.py` | Prepare and generate the next C1-only expansion |
| Wave 3 | `prepare_mg50_wave3.py`, `run_mg50_generation_wave3.py`, `run_mg50_candidate_reviews_wave3.py`, `run_mg50_validation_wave3.py` | Prepare, generate, review, and validate wave 3 |
| Waves 4–6 | `run_mg50_family_triage_wave{4,5,6}.py`, `run_mg50_generation_wave{4,5,6}.py`, corresponding candidate-review and validation scripts | Continue stratified C1 family selection and validate candidates under the recorded wave budget |
| Target audit and freeze | `audit_mg50_seed_targets.py`, `validate_suites_c1.py`, `build_final_equal50_suites.py`, `finalize_equal50_deliverables.py` | Reconcile target-kill evidence, validate C1 suites, build the final equal-count suites, and write manifests/hashes |

`repair_mg50_wave5_task_manifest.py` and `finalize_mg50_wave5_preparation.py` are narrowly scoped recovery utilities for the recorded wave-5 preparation issue; they are not general workflow steps.

## Safe use

1. Read [the final protocol](../../docs/rq1_final_three_suite_protocol.md) and inspect the selected wave budget and prompt before launching any model call.
2. Verify the checkpoint-package hashes and confirm the prior C1 input artifacts are the expected versions.
3. Use the preserved run directories and budget locks. Do not rerun an already captured model request or overwrite a frozen suite; create a new output directory for any new experiment.
4. Run the final C1 validation and hash audit before making a suite available to longitudinal evaluation.

The Python files are adapted to run from this tracked directory. They write experiment outputs only beneath the ignored artifact roots; no frozen tests or evaluation data are included in Git.
