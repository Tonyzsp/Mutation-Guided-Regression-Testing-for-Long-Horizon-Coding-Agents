# Mutation-Guided Regression Testing for Long-Horizon Coding Agents

Research code and reproducibility materials for evaluating whether tests generated with mutation guidance detect behavior regressions introduced by later coding-agent checkpoints.

## Current study snapshot

The current course-project comparison is built from **36 SlopCodeBench task trajectories**, using C1 as the test-generation checkpoint and the same **160 applicable later-checkpoint pairs** for longitudinal evaluation.

| Suite | Contents |
|---|---|
| Original | Legal official C1 base tests, unchanged |
| Vanilla-50 | Same base tests plus 50 frozen Vanilla additions across the full cohort |
| MG-50 | Same base tests plus 50 frozen Mutation-Guided additions across the full cohort |

This is an **equal added-test-count** comparison. Vanilla-50 and MG-50 did not use the same number of generation calls or tokens. Do not describe the final comparison as equal-generation-budget or as a causal estimate of mutation guidance.

## Start here

1. Read [the final three-suite protocol](docs/rq1_final_three_suite_protocol.md) for the current comparison and workflow.
2. Read [the MG-50 method explainer](docs/mg50_methodology_explainer.md) for mutant selection, specification-grounded prompting, validation gates, and a real regression example.
3. Read [the documentation index](docs/README.md) to separate current protocols from historical records.
4. Read [the scripts guide](scripts/README.md) to find the current audit, generation, evaluation, and analysis entry points.
5. Download the checkpoint package asset described in [artifacts/README.md](artifacts/README.md); it is intentionally not stored in Git.

## End-to-end workflow

### 1. Prepare and validate benchmark inputs

Obtain the checkpoint-package release asset, verify its published SHA-256, extract it under `data/checkpoints/`, isolate hidden/future/excluded tests when starting from the raw archive, and validate the sanitized packages.

```powershell
python scripts/isolate_checkpoint_tests.py --apply
python scripts/validate_checkpoint_package.py
```

If using an already sanitized package directory, run the validator and do not apply isolation a second time.

### 2. Run C1 mutation analysis and prepare hints

Run coverage and mutmut against the same sanitized C1 source, legal base-test suite, Docker image, and pinned dependencies. Directly verify mutation outcomes, retain inconclusive statuses separately, group surviving mutants into families, and select specification-grounded representatives. See the final protocol and budget files before launching expensive jobs.

### 3. Generate and validate tests

Generate candidates from C1-only inputs. Guided prompts additionally receive eligible C1 survivor hints. Review candidates without exposing mutation hints to the correctness reviewer, then require safe structure, pytest collection, three stable C1 passes, and three reproducible target-mutant kills for retained MG tests. Freeze suites and hashes before opening any later-checkpoint outcomes.

### 4. Evaluate later checkpoints and adjudicate events

Run the frozen C1 suites unchanged on the 160 applicable target pairs. Repeat eligible failures by exact test ID, classify infrastructure and specification-change cases separately, apply the common adjudication rubric, and deduplicate repeated test/checkpoint observations into unique event episodes.

### 5. Reproduce summaries

Use the analysis scripts listed in [scripts/README.md](scripts/README.md) with the matching frozen manifests and local result artifacts. Do not regenerate tests or rewrite frozen suites to reproduce a report.

## Repository layout

| Path | Purpose |
|---|---|
| `config/` | Locked benchmark, runtime, and experiment budgets |
| `data/` | Local checkpoint packages; ignored by Git because the benchmark asset is distributed separately |
| `docs/` | Current protocols, method notes, and clearly labeled historical records |
| `fixtures/` | Small runtime and toolchain fixtures |
| `manifests/` and `schemas/` | Cohort inventories and machine-readable data contracts |
| `prompts/` | Versioned prompt templates; historical prompts are not automatically current |
| `reports/` | Progress and pilot reports, each scoped to its recorded cohort/date |
| `results/` | Small versioned Part A trajectory summary; large evaluation outputs remain local/release artifacts |
| `scripts/` | Audits, runners, validation, adjudication preparation, and analysis tools |
| `artifacts/` | Local frozen suites and result packages; ignored by Git except for the download guide |
| `handoff/` | Local collaborator handoffs; may contain large or blinded review material and is not part of the public source checkout by default |

## Data and information boundary

The raw checkpoint Release archive contains data that must not be provided to test generators. Use only the sanitized package tree named by its isolation manifest. Hidden tests, future checkpoint content, deferred error tests, reference solutions, and all later regression evidence stay out of generation and candidate-review inputs. A frozen test suite must be hash-verified before longitudinal execution.

## Historical work

The root-level [initial RQ1 implementation plan](RQ1_Research_Implementation_Plan_revised.md), early pilot, controlled-pairwise, MG v1/v2 recovery, and Vanilla v1/v2 protocol files remain for provenance. The old plan and dated status pages are explicitly marked as archived; they are not current instructions or separate comparison cohorts. Current work uses the final three-suite protocol linked above. Historical scripts are retained when needed to reproduce prior records; use the current script map rather than choosing a runner by filename alone.

## Git and artifact policy

Commit reusable source, schemas, current protocol documents, reusable prompt templates, and small reviewable summaries. Do not commit extracted checkpoint packages, raw trajectory archives, model request/response payloads, hidden/future data, Docker outputs, generated candidate suites, or private handoff mappings. Large or blinded materials should be distributed as separately checksummed, access-appropriate archives.
